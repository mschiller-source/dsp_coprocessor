# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
import unittest

import numpy as np

from dsp_coproc_python.gnss.clock_correction_1_0 import EVERY, PIECE, ROOM, SLIP_BITS, ClockCorrection
from dsp_coproc_python.gnss.knowledge_1_0 import Knowledge
from dsp_coproc_python.gnss.live_receiver_1_0 import LiveReceiver
from dsp_coproc_python.gnss.live_tracking_1_0 import LiveTracker
from dsp_coproc_python.gnss.packets_1_0 import Model
from dsp_coproc_python.gnss.samples_1_0 import Samples
from dsp_coproc_python.gnss.signal_generator_1_0 import Sky
from dsp_coproc_python.gnss.signals_1_0 import GPS_L1CA, L1
from dsp_coproc_python.gnss.test_drive_1_0 import POSITION
from dsp_coproc_python.gnss.test_live_tracking_1_0 import found
from dsp_coproc_python.gnss.test_signal_generator_1_0 import START, constellation

RATE = 4e6


def tone(offset: float, seconds, slip) -> np.ndarray:
    """What a radio gets of a tone this far above L1. seconds: when it takes each sample. slip: seconds that its clock is ahead then"""
    return np.exp(2j * np.pi * ((offset * seconds - L1 * slip) % 1.0)).astype(np.complex64)


class Tones(unittest.TestCase):
    def test_constant(self):
        """The result of a tone is the same tone, as good as the filters are"""
        for error in (7e-7, -7e-7, 2e-5):
            for offset in (-1.2e6, 3e5):
                with self.subTest(error=error, offset=offset):
                    seconds = np.arange(1 << 19) / RATE / (1 + error)
                    corrected = ClockCorrection(Samples(tone(offset, seconds, seconds * error), RATE, L1), error)
                    begin = ROOM / RATE / (1 + error)
                    ideal = tone(offset, begin + np.arange(len(corrected)) / RATE, begin * error)
                    self.assertGreater(len(corrected), len(seconds) - 200)
                    self.assertLess(20 * np.log10(np.abs(corrected.read(0, len(corrected)) - ideal).max()), -75)

    def test_wanders(self):
        """An oscillator that gets faster and slower again, by far more than a real one. The phase never runs away"""
        size, period = 2e-7, 0.2
        true = np.arange(1 << 21) / RATE
        ahead = 1e-6 * true + size * period / 2 / np.pi * (1 - np.cos(2 * np.pi * true / period))
        seconds = np.interp(true, true + ahead, true)  # when the clock of the radio shows these times
        corrected = ClockCorrection(Samples(tone(3e5, seconds, true - seconds), RATE, L1),
                                    lambda now: 1e-6 + size * np.sin(2 * np.pi * now / period))
        result = corrected.read(0, len(corrected))
        turns = np.angle(result * tone(3e5, corrected.begin + np.arange(len(result)) / RATE, 0.0).conj() * np.conj(result[0])) / 2 / np.pi
        self.assertLess(np.abs(np.diff(turns)).max(), 0.01)
        self.assertLess(np.abs(turns - turns.mean()).max(), 0.06)

    def test_any_part(self):
        """What comes out does not depend on how it is read"""
        rng = np.random.default_rng(1)
        source = Samples(rng.standard_normal(12 * PIECE, np.float32).view(np.complex64), RATE, L1)
        corrected = ClockCorrection(source, -2e-5)
        whole = corrected.read(0, len(corrected))
        other = ClockCorrection(source, -2e-5)
        for first, count in ((3 * PIECE - 7, 20), (5, 1), (PIECE, PIECE), (100, 3 * PIECE), (len(whole) - 3, 10), (len(whole), 5)):
            np.testing.assert_array_equal(other.read(first, count), whole[first:first + count])

    def test_slip(self):
        corrected = ClockCorrection(Samples(np.ones(1 << 17, np.complex64), RATE, L1), lambda now: 1e-6 if now < 0.011 else -3e-6)
        slip = corrected.slip(0, 5 * EVERY) / (1 << SLIP_BITS)
        np.testing.assert_allclose(np.diff(slip)[[0, 2 * EVERY, 3 * EVERY, 4 * EVERY]], [1e-6, 1e-6, -3e-6, -3e-6], rtol=1e-6)
        with self.assertRaisesRegex(ValueError, "1 ppm"):
            ClockCorrection(Samples(np.ones(1 << 17, np.complex64), RATE, L1), 0.7).read(0, 1)


class Gps(unittest.TestCase):
    """What a receiver sees. Its samples come from an oscillator that is wrong"""
    ERROR = 5e-7  # the code loop can follow the half a chip in each second that this makes

    def sky(self, seconds, error=ERROR, count=2, rate=2.048e6):
        sky = Sky(constellation(), START, POSITION, seconds, rate=rate, center=L1, signals=(GPS_L1CA,), oscillator=error,
                  strength=lambda elevation: 48.0)
        sky.senders = sky.senders[:count]
        return sky

    def follow(self, error=ERROR, **halves) -> tuple:
        """(Hz that the Doppler is too high, chips that the code gains on the carrier in each second), for each satellite"""
        sky = self.sky(2.2, error)
        source = ClockCorrection(sky, error, **halves) if halves else sky
        tracker, results = LiveTracker({GPS_L1CA: source}, Model), []
        off = 0.0 if halves.get("carrier") else -L1 * error
        followed = [tracker.follow(GPS_L1CA, sender.orbit.prn, found(sender, 0.0, off), 0 if source is sky else -ROOM) for sender in sky.senders]
        rows = [[] for _ in followed]
        while tracker.step():
            for satellite, sender, row in zip(followed, sky.senders, rows):
                if tracker.time > 0.7:
                    self.assertTrue(satellite.good)
                    row.append((tracker.time, satellite.doppler - found(sender, tracker.time).doppler, satellite.steps[-1].apart))
        for row in rows:
            time, wrong, apart = np.array(row).T
            results.append((wrong.mean(), np.polyfit(time, apart, 1)[0]))
        return np.array(results)

    def check(self, results, doppler: float, chips: float) -> None:
        np.testing.assert_allclose(results[:, 0], doppler, atol=0.5)
        np.testing.assert_allclose(results[:, 1], chips, atol=0.05)

    def test_nothing(self):
        """The carrier and the code are wrong together, like with a clock that moves away"""
        self.check(self.follow(), -L1 * self.ERROR, 0)

    def test_carrier_alone(self):
        """The Doppler is right, but the code runs away from it"""
        self.check(self.follow(carrier=True, rate=False), 0, -GPS_L1CA.chip_rate * self.ERROR)

    def test_rate_alone(self):
        self.check(self.follow(carrier=False, rate=True), -L1 * self.ERROR, GPS_L1CA.chip_rate * self.ERROR)

    def test_both(self):
        """Only the Doppler of the satellites is left"""
        self.check(self.follow(carrier=True, rate=True), 0, 0)

    def test_both_slow(self):
        self.check(self.follow(-self.ERROR, carrier=True, rate=True), 0, 0)

    def test_position(self):
        """The receiver finds a clock that is right, and the place"""
        sky = self.sky(4.4, 7e-7, 5)
        receiver = LiveReceiver({GPS_L1CA: ClockCorrection(sky, 7e-7)}, Model, knowledge=Knowledge(constellation()))
        there = {sender.key for sender in sky.senders}
        receiver.absent = {key: value for key, value in receiver.absent.items() if key in there}  # do not search for the others
        positions = list(receiver.positions())
        self.assertTrue(positions)
        self.assertLess(np.linalg.norm(positions[-1].place - POSITION), 15)
        self.assertLess(abs(receiver.motion.drift), 5e-9)


if __name__ == "__main__":
    unittest.main()
