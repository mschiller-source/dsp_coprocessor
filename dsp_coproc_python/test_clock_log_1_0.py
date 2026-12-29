# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The log of the clock correction, with a radio that is calculated here: its oscillator is wrong, and it has pulses from GPS"""
import contextlib
import datetime
import io
import math
import random
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path
from unittest import mock

import numpy as np

from dsp_coproc_python.channelizer_1_0 import gnss_channelizer
from dsp_coproc_python.clock_log_1_0 import (CLOCK, FIRST_POSITION, ONE, PERIOD, RATE, TURN, Change, ClockLog, Pulse, main, oscillator_step,
                                             read_logs, resampler_step)
from dsp_coproc_python.gnss.front_end_1_0 import BANDS
from dsp_coproc_python.gnss.nmea_1_0 import sentence
from dsp_coproc_python.resampler_stream_1_0 import resample_stream

CENTER = 1582.5e6
BEGIN = datetime.datetime(2026, 12, 28, 12, 0, 0, tzinfo=datetime.timezone.utc)
LIMIT = ONE * 50 // 10 ** 6  # as the FPGA has it


def changes_of(steps: list) -> list:
    """[(block that it begins with, ppm)]"""
    result = [Change(0, FIRST_POSITION, resampler_step(steps[0][1]), steps[0][1])]
    for block, ppm in steps[1:]:
        last = result[-1]
        result.append(Change(block * PERIOD, last.position + (block * PERIOD - last.first) * last.step, resampler_step(ppm), ppm))
    return result


class Radio:
    """The oscillator is wrong by `ppm`. The correction begins 0.3 s before the first pulse"""

    def __init__(self, ppm: float, steps: list, seconds: int, start: int = 7):
        self.rate = Fraction(RATE) * (1 + Fraction(ppm) / 10 ** 6)
        self.clock = Fraction(200000000) * (1 + Fraction(ppm) / 10 ** 6)
        self.changes, self.start, self.seconds = changes_of(steps), start, dict.fromkeys(range(seconds), Fraction(0))
        self.first, self.end = 5 * PERIOD, "stopped"

    def raw_at(self, second) -> Fraction:
        return self.rate * (Fraction(second) + Fraction(3, 10))

    def text(self) -> str:
        """seconds: when a pulse comes too late, by how much"""
        lines = ["# something for people\n", sentence(f"run,{self.start},{RATE},{CENTER:.0f}," + ",".join(f"{band.center:.0f}" for band in BANDS) +
                                                      ",2026-12-28T11:59:59.700Z")]
        for change in self.changes:
            lines.append(sentence(f"change,{self.start},{change.first},{change.position >> 56},{change.position % ONE},{change.step},{change.ppm!r}"))
        lines.append(sentence(f"first,{self.start},{self.first}"))
        for number, (second, late) in enumerate(self.seconds.items()):
            clock = math.floor(self.clock * (second + late) + 987654321)
            seen = BEGIN + datetime.timedelta(seconds=second + 0.02 + 0.06 * (number % 3 / 2))
            lines.append(sentence(f"pps,{number + 40},{math.floor(self.raw_at(second + late))},{clock // 5},{clock % 5},"
                                  f"{seen.strftime('%Y-%m-%dT%H:%M:%S')}.{seen.microsecond // 1000:03}Z"))
        if self.end is not None:
            lines.append(sentence(f"end,{self.start},{self.end}"))
        return "".join(lines)


def drifting_log(ppm, cycles, without: range, seconds: int = 1800) -> tuple:
    """The pulses of a radio whose oscillator changes, with 30 ns of noise. The log, and what it says about the time minus the real one at any second

    ppm: how wrong the correction takes it to be. cycles: of a right clock with 1 Hz, for a time: the oscillator makes that many. without: no pulses"""
    rng = random.Random(5)
    pulses = []
    for second in range(seconds):
        if second not in without:
            now = cycles(second + rng.gauss(0, 30e-9) + 0.3)
            pulses.append(Pulse(second, int(now * RATE), int(now * CLOCK) + 987654321, BEGIN + datetime.timedelta(seconds=second + 0.05)))
    log = ClockLog(1, RATE, CENTER, (), [Change(0, FIRST_POSITION, resampler_step(ppm), ppm)], pulses)
    return log, lambda second: float(log.time(log.corrected_position(Fraction(cycles(second + 0.3)) * RATE)) + pulses[0].number - second)


class Steps(unittest.TestCase):
    def test_resampler(self):
        self.assertEqual(resampler_step(0), 1 << 56)
        self.assertEqual(resampler_step(-0.0), 1 << 56)
        # Next to the largest numbers that the FPGA takes
        for sign in (1, -1):
            self.assertEqual(resampler_step(sign * 50) - ONE, sign * LIMIT)
        # Halves go to the even number
        half = 15625 * 2.0 ** -51
        self.assertEqual([resampler_step(n * half) - ONE for n in (1, 3, 5, -1, -3, -5)], [0, 2, 2, 0, -2, -2])
        self.assertEqual([resampler_step(n * half * (1 + 2 ** -50)) - ONE for n in (1, 3, 5, -1)], [1, 2, 3, -1])
        # This radio needs 45 results more in a second than it has samples
        self.assertEqual(math.floor(RATE * Fraction(ONE, resampler_step(-0.73)) - RATE), 44)
        self.assertAlmostEqual(float(RATE * Fraction(ONE, resampler_step(-0.73)) - RATE), 44.85, places=2)

    def test_rate_of_the_radio(self):
        """The PLL of the AD9361 cannot make exactly 61.44 MHz"""
        rate = 61440000.048
        self.assertAlmostEqual((resampler_step(-0.73, rate) - ONE) / ONE, rate / RATE * (1 - 0.73e-6) - 1, delta=1e-15)
        self.assertGreater(resampler_step(-0.73, rate), resampler_step(-0.73))

    def test_oscillators(self):
        """Without an error they are those of the channelizer. With one, the center of a band comes out at 0"""
        channelizer = gnss_channelizer()
        self.assertEqual([oscillator_step(CENTER, band.center, 0) for band in BANDS], channelizer.steps)
        for ppm in (0.0, -0.73, 0.73, -50.0, 50.0, 1e-9):
            for center in (CENTER, CENTER + 1.5, 2440000000.25):
                for band in BANDS:
                    with self.subTest(ppm=ppm, center=center, band=band.center):
                        # What the radio makes of a signal at this frequency, in turns for each of its samples, and then for each corrected one
                        oscillator = 1 + Fraction(ppm) / 10 ** 6
                        turns = (Fraction(band.center) - Fraction(center) * oscillator) / (RATE * oscillator)
                        rest = (turns * Fraction(resampler_step(ppm), ONE) + Fraction(oscillator_step(center, band.center, ppm), TURN)) % 1
                        self.assertLess(min(rest, 1 - rest) * RATE, Fraction(1, 10 ** 6))  # Hz


class Log(unittest.TestCase):
    STEPS = [(0, 0.0), (1000, -0.3), (1001, -0.31), (90000, -0.7300123)]

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.file = Path(folder.name) / "clock.log"
        self.radio = Radio(-0.73, self.STEPS, 40)

    def read(self) -> ClockLog:
        self.file.write_text(self.radio.text())
        log, = read_logs(self.file)
        return log

    def test_all_of_it(self):
        log = self.read()
        self.assertEqual((log.start, log.rate, log.center, log.bands, log.first, log.end),
                         (7, RATE, CENTER, tuple(band.center for band in BANDS), 5 * PERIOD, "stopped"))
        self.assertEqual(log.begun, BEGIN - datetime.timedelta(seconds=0.3))
        self.assertEqual(log.changes, self.radio.changes)
        self.assertEqual((len(log.pulses), len(log.seconds)), (40, 40))
        self.assertEqual(log.oscillator_steps(log.changes[-1]), [oscillator_step(CENTER, band.center, -0.7300123) for band in BANDS])

    def test_positions(self):
        """To the bit: as the FPGA does it, which adds a step for each sample"""
        log = self.read()
        position, changes = FIRST_POSITION, iter(self.radio.changes)
        change, following = next(changes), next(changes)
        step = change.step
        for sample in range(1002 * PERIOD):
            if following is not None and sample == following.first:
                self.assertEqual(position, following.position)
                step, following = following.step, next(changes, None)
            if sample % 997 == 0 or sample % PERIOD in (0, 1, PERIOD - 1):
                self.assertEqual(log.raw_position(sample) * ONE, position)
                self.assertEqual(log.corrected_position(Fraction(position, ONE)), sample)
            position += step
        self.assertEqual(log.raw_position(Fraction(1, 2)), 17 + Fraction(1, 2))
        late = 10 ** 12 + 1
        self.assertEqual(log.raw_position(late) * ONE, self.radio.changes[-1].position + (late - 90000 * PERIOD) * resampler_step(-0.7300123))
        for wrong in (lambda: log.raw_position(-1), lambda: log.corrected_position(16)):
            with self.assertRaises(ValueError):
                wrong()

    def test_same_positions_as_the_resampler(self):
        steps = [(0, resampler_step(-0.73)), (PERIOD, resampler_step(-31.7)), (3 * PERIOD, resampler_step(12.345))]
        noise = np.random.default_rng(1).integers(-2000, 2000, (2, 5 * PERIOD))
        changes = [Change(first, position, step, 0.0) for first, position, step in resample_stream(*noise, steps).changes]
        self.assertEqual([(change.first, change.step) for change in changes], steps)
        self.assertEqual(len(ClockLog(1, RATE, CENTER, (), changes, []).changes), 3)  # It takes only those that fit each other

    def test_samples_of_the_rings(self):
        """As channelizer_1_0.py has them: sample n of a channel in block m belongs to the wide sample m * period + n * decimation - 0.5"""
        log = self.read()
        for decimation in (4, 12, 6):
            for n in (0, 1, 100000):
                self.assertEqual(log.sample_of_ring(61.44e6 / decimation, n), 5 * PERIOD + n * decimation - Fraction(1, 2))
                # In a file that begins with sample 10^12 + 4 of the ring
                begin = (10 ** 12 + 4) / (61.44e6 / decimation)
                self.assertEqual(log.sample_of_ring(61.44e6 / decimation, n, begin), 5 * PERIOD + (10 ** 12 + 4 + n) * decimation - Fraction(1, 2))
        log.first = None
        with self.assertRaisesRegex(ValueError, "no samples"):
            log.sample_of_ring(15.36e6, 0)

    def test_times(self):
        """Up to the one sample by which N can be wrong. Also before the first and after the last pulse, and where some are missing"""
        for missing in ((), range(10, 25), (0, 1, 39)):
            for second in missing:
                del self.radio.seconds[second]
            log = self.read()
            begin = min(self.radio.seconds)
            for second in (Fraction(1, 100), 5, Fraction(123, 10), 17, Fraction(222, 7), 40, 43):
                with self.subTest(second=second, missing=missing):
                    sample = log.corrected_position(self.radio.raw_at(second))
                    self.assertLess(abs(log.time(sample) + begin - second), Fraction(12, 10) / RATE)
                    whole, fraction = log.utc(sample)
                    self.assertLess(abs((whole - BEGIN).total_seconds() + fraction - second), Fraction(12, 10) / RATE)
            self.setUp()
        whole, _ = self.read().utc(0, BEGIN + datetime.timedelta(days=1))
        self.assertEqual(whole, BEGIN + datetime.timedelta(days=1, seconds=-1))

    def test_wrong_pulses(self):
        """Also the first one, and more than one in a row. A pulse with little noise stays"""
        for late, bad in (({0: 30e-6, 17: -20e-6}, 2), ({5: 0.1, 6: 0.2, 7: 0.31, 30: 2e-6}, 4), ({3: 100e-9, 20: -100e-9}, 0)):
            with self.subTest(late=late):
                self.radio.seconds |= {second: Fraction(value) for second, value in late.items()}
                log = self.read()
                self.assertEqual(len(log.seconds), 40 - bad)
                if bad:
                    fit = {second.clock for second in log.seconds}
                    self.assertEqual({pulse.number - 40 for pulse in log.pulses if pulse.clock not in fit}, set(late))
                sample = log.corrected_position(self.radio.raw_at(Fraction(25)))
                self.assertLess(abs(log.time(sample) + (0 in late) - 25), 1.2 / RATE)
                self.setUp()

    def test_pause_while_it_drifts(self):
        """An oscillator that gets warm: before the pause it is 0.5 ppm away from what it is most of the time. All pulses count nevertheless"""
        for minutes in (1, 2, 5, 10):
            with self.subTest(minutes=minutes):
                pause = range(300, 300 + 60 * minutes)
                log, error = drifting_log(-0.73, lambda t: t * (1 - 0.5e-6) + 0.8e-6 * 300 * math.expm1(-t / 300), pause)
                self.assertEqual(len(log.seconds), 1800 - len(pause))
                for second in (5, 123, 299, 60 * minutes + 300, 1000, 1799):
                    self.assertLess(abs(error(second)), 0.2e-6)
                self.assertLess(abs(error(300 + 30 * minutes)), 1e-6 * minutes ** 2)  # within the pause nobody knows how it has changed

    def test_wrong_pulse_behind_a_pause(self):
        """A receiver that is not yet right when it has its satellites back. Only that pulse does not count"""
        del self.radio.seconds[39]
        self.radio.seconds |= {second: Fraction(0) for second in range(160, 200)} | {160: Fraction(100, 10 ** 6)}
        log = self.read()
        self.assertEqual((len(log.pulses), len(log.seconds)), (79, 78))
        self.assertLess(abs(log.time(log.corrected_position(self.radio.raw_at(180))) - 180), Fraction(12, 10) / RATE)

    def test_without_pulses_at_an_end(self):
        """The noise of two pulses is 0.04 ppm. That must not go on for minutes"""
        for without, places in ((range(600), (0, 200)), (range(1200, 1800), (1500, 1799))):
            log, error = drifting_log(-0.73, lambda t: t * (1 - 0.73e-6), without)
            self.assertEqual(len(log.seconds), 1200)
            for second in places:
                with self.subTest(second=second):
                    self.assertLess(abs(error(second)), 1.5e-6)

    def test_no_pulses(self):
        for count in (0, 1):
            self.radio.seconds = dict.fromkeys(range(count), Fraction(0))
            log = self.read()
            with self.assertRaisesRegex(ValueError, "no two pulses"):
                log.time(0)
            self.assertEqual(log.errors(), [])
            log.raw_position(0)

    def test_errors(self):
        """What the oscillator was off by, and what was left of it"""
        errors = self.read().errors()
        self.assertEqual([second for second, _, _ in errors], list(range(39)))
        np.testing.assert_allclose([oscillator for _, oscillator, _ in errors], -0.73, atol=0.0051)
        np.testing.assert_allclose([rest for _, _, rest in errors[:10]], -0.42, atol=0.017)  # The last change is 0.05 s before pulse 11
        self.assertLess(abs(np.mean([rest for _, _, rest in errors[11:]])), 0.001)

    def test_more_than_one_start(self):
        """The power went off in the middle of a line, and once right after a start"""
        second = Radio(-0.73, [(0, -0.73)], 3, start=8)
        first = self.radio.text()
        cut = first[:first.rindex("$pps") + 20]
        self.file.write_text(cut + second.text() + sentence("run,9,61440000,1582500000,1,2,3,2026-12-28T12:00:00.000Z") + second.text())
        logs = read_logs(self.file)
        self.assertEqual([log.start for log in logs], [7, 8, 8])
        self.assertEqual((len(logs[0].pulses), logs[0].end, len(logs[1].pulses), logs[1].end), (39, None, 3, "stopped"))
        self.radio.end = "cannot read a register of the radio: a, b"
        self.assertEqual(self.read().end, self.radio.end)

    def test_missing_change(self):
        """Then the positions behind it would be wrong, and nobody would see that"""
        for number, message in ((0, "the first step is missing"), (1, "does not fit the one before"), (2, "does not fit the one before")):
            changes = list(self.radio.changes)
            del self.radio.changes[number]
            with self.subTest(number=number), self.assertRaisesRegex(ValueError, message):
                self.read()
            self.radio.changes = changes

    def test_program(self):
        self.radio.changes = changes_of([(0, 0.0), (1000, -0.73)])
        self.read()
        with mock.patch("sys.argv", ["clock_log", str(self.file)]), contextlib.redirect_stdout(io.StringIO()) as output:
            main()
        self.assertIn("start 7: 1 changes, the last correction -0.7300 ppm, 40 pulses, 40 of them fit each other. End: stopped", output.getvalue())
        self.assertIn("  from 2026-12-28 11:59:59 UTC on, the radio at 1582.500000 MHz and the bands at 1575.420000, 1561.098000, 1601.718750 MHz\n",
                      output.getvalue())
        self.assertRegex(output.getvalue(), r"in the 39 s after the last change the oscillator was -0\.7300 ppm off. There were 6144(0000|39999)\.\d+ ")


if __name__ == "__main__":
    unittest.main()
