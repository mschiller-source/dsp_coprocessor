# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
import tempfile
import unittest

import numpy as np

from dsp_coproc_python.gnss.drive_1_0 import Drive, Leg
from dsp_coproc_python.gnss.live_tracking_1_0 import CODE_WORDS, GIVE_UP, STEP, CodeMemory, LiveTracker
from dsp_coproc_python.gnss.packets_1_0 import Model
from dsp_coproc_python.gnss.ring_samples_1_0 import RingSamples
from dsp_coproc_python.gnss.search_1_0 import Found
from dsp_coproc_python.gnss.signal_generator_1_0 import Sky
from dsp_coproc_python.gnss.signals_1_0 import BEIDOU_B1C, BEIDOU_B1I, GLONASS_L1OF, GPS_L1CA, L1
from dsp_coproc_python.gnss.test_drive_1_0 import PLACE
from dsp_coproc_python.gnss.test_signal_generator_1_0 import START, constellation
from dsp_coproc_python.sample_ring_1_0 import SampleRing


def found(sender, time: float, wrong: float = 0.0) -> Found:
    """Where the code of this Sender is at that time. wrong: Hz"""
    late, step = sender.late(time), 1e-3
    return Found(99.0, (time - late) * sender.signal.chip_rate % sender.signal.chips, -sender.carrier * (sender.late(time + step) - late) / step + wrong)


def periods_and_metres(satellite, sender, time: float, sample: float) -> tuple:
    """(whole periods of the code between its first one and the first one that was made, what is left of it in metres)"""
    signal = sender.signal
    chips = (time - sender.late(time)) * signal.chip_rate - satellite.chips(sample)
    periods = round(chips / signal.chips)
    return periods, (chips - periods * signal.chips) * signal.chip_length


class Follow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.orbits = constellation()

    def sky(self, place, seconds, signals=(GPS_L1CA,), rate=2.048e6, **settings):
        sky = Sky(self.orbits, START, place, seconds, rate=rate, center=L1, signals=signals, **settings)
        sky.senders = sky.senders[:2] if len(signals) == 1 else sky.senders
        return sky

    def test_comes_and_goes(self):
        """One is there all the time, in a car that accelerates. The other one begins later, is hidden for a second, and is found again"""
        drive = Drive(PLACE, [Leg(1, 20), Leg(3, 44.7), Leg(3, 20, 40)], heading=60, speed=20)
        sky = self.sky(drive, 6.0, hidden=lambda sender, t: 100.0 if sender is sky.senders[1] and 2.0 <= t < 3.0 else 0.0,
                       strength=lambda elevation: 45.0)
        first, second = sky.senders
        tracker = LiveTracker({GPS_L1CA: sky}, Model)
        self.assertEqual(tracker.next_sample(GPS_L1CA), 0)
        tracker.follow(GPS_L1CA, first.orbit.prn, found(first, 0.0, 5.0), 0)
        numbers, good, lost_at = {}, {first.key: [], second.key: []}, None
        for step in range(58):
            now = step * STEP
            if step in (7, 32):  # with where it was 0.1 s ago, as after a search that has taken this long
                before = round((now - 0.1) * sky.rate)
                tracker.follow(GPS_L1CA, second.orbit.prn, found(second, before / sky.rate, -8.0), before)
            self.assertTrue(tracker.step())
            self.assertAlmostEqual(tracker.time, now + STEP - 0.01, places=9)
            for sender in (first, second):
                satellite = tracker.satellites.get(sender.key)
                if satellite is None:
                    continue
                if satellite.good:
                    good[sender.key].append(step)
                    periods, metres = periods_and_metres(satellite, sender, tracker.time, tracker.sample(GPS_L1CA, tracker.time))
                    # With the satellite itself, or a later one could get the id of one that is gone
                    self.assertEqual(numbers.setdefault(id(satellite), (periods, satellite))[0], periods)
                    self.assertLess(abs(metres), 12)  # with 2 MSPS and not much time to average
                    self.assertLess(abs(satellite.doppler - found(sender, tracker.time - STEP / 2).doppler), 1.5)
                    if len(satellite.steps) > 10:
                        self.assertLess(abs(satellite.strength - 45), 1.5)
                if satellite.lost:
                    self.assertIsNone(lost_at)
                    lost_at = now + STEP
                    tracker.drop(sender.key)
        self.assertEqual(good[first.key], list(range(3, 58)))
        self.assertAlmostEqual(lost_at, 2.0 + GIVE_UP + STEP, delta=0.11)
        self.assertEqual(good[second.key], [*range(10, 20), *range(35, 58)])
        self.assertFalse(tracker.finished)  # nothing waits for its last packets
        self.assertEqual([place[2] for place in tracker.codes.places.values()], [1, 1])

    def test_not_there(self):
        """A false find gets one second"""
        sky = self.sky(Drive(PLACE, [Leg(1, 0)]), 2.0)
        tracker = LiveTracker({GPS_L1CA: sky}, Model)
        absent = next(prn for prn in GPS_L1CA.prns if all(prn != sender.orbit.prn for sender in sky.senders))
        satellite = tracker.follow(GPS_L1CA, absent, Found(9.0, 100.0, 1000.0), 0)
        states = []
        while tracker.step():
            states.append((satellite.good, satellite.lost))
        self.assertNotIn(True, [good for good, _ in states])
        self.assertEqual([lost for _, lost in states].index(True), 9)

    def test_end(self):
        """The samples end in the middle of a step"""
        sky = self.sky(Drive(PLACE, [Leg(1, 0)]), 0.25, noise=False)
        tracker = LiveTracker({GPS_L1CA: sky}, Model)
        self.assertEqual([tracker.step() for _ in range(3)], [True, True, False])
        self.assertFalse(tracker.waiting)
        with self.assertRaisesRegex(ValueError, "already"):
            for _ in range(2):
                tracker.follow(GPS_L1CA, 3, Found(9.0, 100.0, 1000.0), 0)

    def test_data(self):
        """The sums of the data without a gap, also when the first ones had to go. They are the bits that were sent"""
        sky = self.sky(Drive(PLACE, [Leg(1, 0)]), 1.5, strength=lambda elevation: 50.0)
        sender = sky.senders[0]
        tracker = LiveTracker({GPS_L1CA: sky}, Model)
        satellite = tracker.follow(GPS_L1CA, sender.orbit.prn, found(sender, 0.0), 0)
        satellite.prompts = np.zeros(800, np.complex64)  # 0.4 s
        for _ in range(14):
            tracker.step()
            begin, sums = satellite.data
            self.assertEqual(begin + len(sums), satellite.taken)
            self.assertGreaterEqual(len(sums), min(satellite.taken, 400))
        periods, _ = periods_and_metres(satellite, sender, tracker.time, tracker.sample(GPS_L1CA, tracker.time))
        signs = sender.signs[2000 + periods + begin:][:len(sums), 0]  # they begin 2 seconds before the first sample
        self.assertGreater(abs(np.mean(np.sign(sums.real) * signs)), 0.99)


class Codes(unittest.TestCase):
    def test_places(self):
        """B1C and the others do not fit all at once. Nobody writes over a code that is in use, and each one is where the memory says"""
        written = np.zeros(CODE_WORDS, np.uint64)

        def load(first, words):
            for place in (place for place in codes.places.values() if place[2]):
                self.assertTrue(first + len(words) <= place[0] or first >= place[0] + place[1])
            written[first:first + len(words)] = words

        codes, rng, used = CodeMemory(load), np.random.default_rng(3), []
        keys = [(signal, prn) for signal in (GPS_L1CA, BEIDOU_B1C, BEIDOU_B1I, GLONASS_L1OF) for prn in signal.prns] * 3
        right = {}
        for signal, prn in (keys[n] for n in rng.permutation(len(keys))):
            if len(used) > 40:
                codes.release(*used.pop(int(rng.integers(len(used)))))
            data, pilot = codes.take(signal, prn)
            used.append((signal, prn))
            self.assertEqual(data == pilot, signal.pilot is None)
            size = {GPS_L1CA: 16, BEIDOU_B1C: 160, BEIDOU_B1I: 32, GLONASS_L1OF: 8}[signal]
            words = written[data:data + size].tobytes(), written[pilot:pilot + size].tobytes()
            self.assertEqual(right.setdefault((signal.name, prn), words), words)
        self.assertEqual(len({words for (name, _), words in right.items() if name == GLONASS_L1OF.name}), 1)

    def test_full(self):
        codes = CodeMemory(lambda *_: None, 50)
        for prn in (1, 2, 3):
            codes.take(GPS_L1CA, prn)
        with self.assertRaises(MemoryError):
            codes.take(GPS_L1CA, 4)
        codes.release(GPS_L1CA, 2)
        self.assertEqual(codes.take(GPS_L1CA, 4), (16, 16))


class Ring(unittest.TestCase):
    def test_waits_without_satellites(self):
        """Its time must not run ahead of the samples, also while it follows nobody"""
        with tempfile.TemporaryDirectory(dir="/dev/shm") as folder, \
                SampleRing.create(f"{folder}/ring", f"{folder}/memory", 2.048e6, GPS_L1CA.carrier, 1 << 14, size=1 << 22) as ring:
            tracker = LiveTracker({GPS_L1CA: RingSamples(ring, 100, 0, timeout=0.05)}, Model)
            ring.write(np.zeros(2 * 204800, np.int16))
            self.assertTrue(tracker.step())
            with self.assertRaises(TimeoutError):
                tracker.step()
            ring.end()
            with self.assertRaises(EOFError):
                tracker.step()


if __name__ == "__main__":
    unittest.main()
