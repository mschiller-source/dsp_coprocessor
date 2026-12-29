# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The model of clock_correction: where the settings change, and that a radio with a wrong oscillator gives what one with a right oscillator would"""
import unittest

import numpy as np

from dsp_coproc_python.channelizer_1_0 import gnss_channelizer
from dsp_coproc_python.clock_correction_1_0 import LIMIT, MARK, NEXT, ClockCorrection, Settings, is_allowed, marks
from dsp_coproc_python.resampler_stream_1_0 import BEFORE, BEHIND, ONE


class ClockCorrectionTest(unittest.TestCase):
    def setUp(self):
        self.rng = np.random.default_rng(1)
        self.correction = ClockCorrection(64)
        self.period = self.correction.period

    def noise(self, count: int) -> np.ndarray:
        return self.rng.integers(-2048, 2048, (2, count)) * 16

    def settings(self, correct: bool = True) -> Settings:
        steps = tuple(self.rng.integers(0, 1 << 48, 3).tolist())
        return Settings(steps, ONE + int(self.rng.integers(-LIMIT, LIMIT + 1)) if correct else None)

    def test_limit(self):
        self.assertEqual(LIMIT, 3602879701896)
        for step, allowed in ((ONE - LIMIT, True), (ONE + LIMIT, True), (ONE - LIMIT - 1, False), (ONE + LIMIT + 1, False), (0, False)):
            self.assertEqual(is_allowed(step), allowed)

    def test_marks(self):
        """A word waits until the one before it has been used. All that is written until then goes with it"""
        a, b, c, d = (self.settings() for _ in range(4))
        self.assertEqual(marks([]), [])
        self.assertEqual(marks([(10, a)]), [(11 + MARK, a)])
        self.assertEqual(marks([(10, a), (11, b), (100, c), (5000, d)]), [(11 + MARK, a), (11 + NEXT + MARK, c), (5001 + MARK, d)])

    def test_without_correction(self):
        """The channelizer alone, with new frequencies from the first block on that begins behind the mark"""
        start, other = self.settings(False), self.settings(False)
        i, q = self.noise(5 * self.period)
        channelizer = gnss_channelizer(64)
        channelizer.steps = list(start.steps)
        for write, first in ((2 * self.period - MARK - 1, 2 * self.period), (2 * self.period - MARK, 3 * self.period)):
            stream = self.correction.model(i, q, start, [(write, other)])
            self.assertEqual(stream.first, [(0, list(start.steps)), (first, list(other.steps))])
            self.assertTrue(np.array_equal(stream.blocks, channelizer.model(i, q, [(first, other.steps)])))
            self.assertEqual(stream.numbers.tolist(), [self.period * number for number in range(1, len(stream.blocks) + 1)])

    def test_first_corrected(self):
        """The last corrected sample of a block that needs the raw sample with the mark decides. Against a loop"""
        for _ in range(200):
            step, number = self.settings().step, int(self.rng.integers(0, 3)) * self.period
            position = BEFORE * ONE + number * ONE + int(self.rng.integers(0, ONE))
            mark = position // ONE + int(self.rng.integers(-20, 1.5 * self.period))
            found = number + self.period
            while (position + (found - 1 - number) * step) // ONE + BEHIND < mark:
                found += self.period
            self.assertEqual(self.correction.first_corrected(mark, number, position, step), found)

    def test_changes(self):
        """P0 is the exact sum of all steps before it"""
        start, one, two = (self.settings() for _ in range(3))
        i, q = self.noise(7 * self.period)
        stream = self.correction.model(i, q, start, [(300, one), (3000, two)])
        (_, first, _), (s1, p1, _), (s2, p2, _) = stream.changes
        self.assertEqual((s1, s2), (self.period, 4 * self.period))
        self.assertEqual((first, p1 - first, p2 - p1), (BEFORE * ONE, s1 * start.step, (s2 - s1) * one.step))
        self.assertEqual([number for number, _ in stream.first], [0, s1, s2])
        self.assertRaises(ValueError, self.correction.model, i, q, start, [(300, self.settings(False))])

    def test_oscillator(self):
        """Tones, as a radio takes them whose oscillator is wrong by 30 ppm. With the correction they are what a right one would give"""
        channelizer, error = self.correction.channelizer, -30e-6
        rate, center = channelizer.rate, 1582.5e6
        count = 12 * self.period
        steps = tuple(round(-(channel.frequency - center * error) / rate * 2**48) % 2**48 for channel in channelizer.channels)
        settings = Settings(steps, round((1 + error) * ONE))
        for number, channel in enumerate(channelizer.channels):
            offset = 0.3 * rate / channel.decimation
            # In time, both radios hear the same. The wrong one is tuned to center * (1 + error), and takes its samples with rate * (1 + error)
            heard = channel.frequency + offset
            tone = 8000 * np.exp(2j * np.pi * (heard - center * error) / (rate * (1 + error)) * np.arange(count))
            blocks = self.correction.model(np.rint(tone.real).astype(int), np.rint(tone.imag).astype(int), settings).blocks
            found = np.array([channelizer.split(block)[number] for block in blocks])
            times = self.period * np.arange(1, len(blocks) + 1)[:, None] + channel.decimation * np.arange(found.shape[1]) - 0.5
            turned = found * np.exp(-2j * np.pi * offset / rate * times)
            self.assertLess(np.abs(turned - turned[0, 0]).max(), 8)  # the phase stands still over all blocks


if __name__ == "__main__":
    unittest.main()
