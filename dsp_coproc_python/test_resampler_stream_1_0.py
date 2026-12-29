# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The model of resampler_stream: its positions are exact, and its results are the values of the signal there"""
import unittest
from unittest import mock

import numpy as np

from dsp_coproc_python import resampler_stream_1_0
from dsp_coproc_python.blocks_1_0 import ONE_SAMPLE, Resampler
from dsp_coproc_python.model_1_0 import Stream, resample
from dsp_coproc_python.packet_1_0 import Gain
from dsp_coproc_python.resampler_coefficients_1_0 import largest_error
from dsp_coproc_python.resampler_stream_1_0 import (BEFORE, BEHIND, MORE_BITS, ONE, filtered_stream, positions, resample_stream,
                                                    segments)

LIMIT = ONE * 50 // 1_000_000  # the largest correction of a radio, 50 ppm
HIGHEST = 0.386                # of the sample rate: the highest frequency of a radio with 61.44 MSPS around 1582.5 MHz that is used


def whole_numbers(signal) -> tuple:
    return tuple(np.rint(part).astype(np.int64) for part in (signal.real, signal.imag))


def turns(frequency: float, whole, fraction) -> np.ndarray:
    """The phase of a tone at these positions. A product of a frequency and a large position would not be exact enough"""
    return np.outer(whole, frequency) % 1 + np.outer(fraction / ONE, frequency)


class ResamplerStreamTest(unittest.TestCase):
    def setUp(self):
        self.rng = np.random.default_rng(1)

    def step(self, limit: int = LIMIT) -> int:
        return ONE + int(self.rng.integers(-limit, limit + 1))

    def test_positions(self):
        """The same as sums of whole numbers in Python"""
        for position, step in ((BEFORE * ONE, ONE - 1), (BEFORE * ONE, ONE + 1), (BEFORE * ONE + 1, ONE - LIMIT), (5 * ONE, 1),
                               ((1 << 40) * ONE - 1, ONE + LIMIT), ((1 << 45) * ONE + 12345, 254 * ONE + ONE - 1),
                               *((k * ONE, self.step()) for k in range(5))):
            whole, fraction = positions(position, step, 3000)
            for number in range(3000):
                self.assertEqual((int(whole[number]), int(fraction[number])), divmod(position + number * step, ONE))
        whole, fraction = positions(BEFORE * ONE, ONE - LIMIT, resampler_stream_1_0.CHUNK)  # the last one is as exact as the first
        last = resampler_stream_1_0.CHUNK - 1
        self.assertEqual((int(whole[last]), int(fraction[last])), divmod(BEFORE * ONE + last * (ONE - LIMIT), ONE))

    def test_segments(self):
        """All results for which the samples are there, and P0 of each change is the sum of all steps before it"""
        for _ in range(200):
            limit = int(self.rng.choice([LIMIT, ONE // 3]))
            numbers = [0, *np.unique(self.rng.integers(1, 400, self.rng.integers(0, 6))).tolist()]
            changes = [(number, self.step(limit)) for number in numbers]
            samples = int(self.rng.integers(0, 500))
            position, number, wanted, steps, step = BEFORE * ONE, 0, [], dict(changes), 0
            while position // ONE + BEHIND < samples:
                step = steps.get(number, step)
                if number in steps:
                    wanted.append((number, position, step))
                position, number = position + step, number + 1
            found = segments(samples, changes)
            self.assertEqual(sum(count for *_, count in found), number)
            self.assertEqual([part[:3] for part in found], wanted or [(0, BEFORE * ONE, changes[0][1])])

    def test_in_parts(self):
        """The number of results that are worked out at a time does not matter"""
        i, q = self.rng.integers(-32768, 32768, (2, 3000))
        changes = [(0, self.step()), (1000, self.step(ONE // 9)), (1001, self.step(ONE // 9)), (2000, self.step())]
        whole = resample_stream(i, q, changes)
        with mock.patch.object(resampler_stream_1_0, "CHUNK", 77):
            parts = resample_stream(i, q, changes)
        for a, b in zip(whole, parts):
            self.assertTrue(np.array_equal(a, b))
        self.assertEqual([change[0] for change in whole.changes], [0, 1000, 1001, 2000])

    def test_as_in_packets(self):
        """The resampler for packets has the same filters with 24 bits. Its results are the same but for the rounding"""
        self.assertEqual((ONE, BEFORE, BEHIND), (ONE_SAMPLE, Resampler.BEFORE, Resampler.BEHIND))
        i, q = (part // 3 for part in self.rng.integers(-32768, 32768, (2, 5000)))
        step = self.step(ONE // 50)
        packet = resample(Stream(i << 16, q << 16), Resampler(step), Gain())
        found = resample_stream(i, q, [(0, step)])
        self.assertEqual(len(packet), len(found.i))
        for exact, part in ((packet.i, found.i), (packet.q, found.q)):
            self.assertLess(np.abs(exact / (1 << 16) - part).max(), 0.5 + 0.25)

    def test_wrong_input(self):
        good = np.zeros(100, np.int64)
        for i, q, changes in ((good, good[1:], [(0, ONE)]), (good + 32768, good, [(0, ONE)]), (good, good - 32769, [(0, ONE)]), (good, good, []),
                              (good, good, [(1, ONE)]), (good, good, [(0, ONE), (0, ONE)]), (good, good, [(0, ONE), (9, ONE), (5, ONE)]),
                              (good, good, [(0, 0)])):
            self.assertRaises(ValueError, resample_stream, i, q, changes)

    def test_too_few_samples(self):
        for count, results in ((0, 0), (BEFORE + BEHIND, 0), (BEFORE + BEHIND + 1, 1)):
            found = resample_stream(np.zeros(count), np.zeros(count), [(0, ONE)])
            self.assertEqual((len(found.i), len(found.saturated), found.changes), (results, results, [(0, BEFORE * ONE, ONE)]))

    def test_saturated(self):
        """The marked results are those that would be larger than 16 bits can say, or smaller"""
        i, q = self.rng.integers(0, 2, (2, 20000)) * 65535 - 32768
        changes = [(0, ONE - LIMIT)]
        found, (part_i, part_q, _) = resample_stream(i, q, changes), filtered_stream(i, q, changes)
        rounded = [np.rint(part / (1 << MORE_BITS)) for part in (part_i, part_q)]  # also to the even one
        wanted = [part.clip(-32768, 32767) for part in rounded]
        self.assertTrue(np.array_equal(found.i, wanted[0]) and np.array_equal(found.q, wanted[1]))
        self.assertTrue(np.array_equal(found.saturated, (wanted[0] != rounded[0]) | (wanted[1] != rounded[1])))
        self.assertGreater(found.saturated.sum(), 100)
        self.assertGreater((~found.saturated).sum(), 100)

    def test_tones(self):
        """Up to HIGHEST the error is that of the filters, and the rounding. With 50 ppm these results are at all places between two samples"""
        count, amplitude, step = 21000, 30000, ONE - LIMIT
        whole, fraction = positions(BEFORE * ONE, step, len(resample_stream(np.zeros(count), np.zeros(count), [(0, step)]).i))
        self.assertLess(fraction.min(), ONE // 1000)
        self.assertGreater(fraction.max(), ONE - ONE // 1000)
        worst = 0
        for frequency in (0, 0.05, -0.11, 0.2, 0.3, -1 / 3, 0.35, 0.37, -0.38, HIGHEST):
            given = amplitude * np.exp(2j * np.pi * (turns(frequency, np.arange(count), np.zeros(count))[:, 0] + 0.1))
            exact = amplitude * np.exp(2j * np.pi * (turns(frequency, whole, fraction)[:, 0] + 0.1))
            i, q = whole_numbers(given)
            found = resample_stream(i, q, [(0, step)])
            inside = filtered_stream(i, q, [(0, step)])
            filters = amplitude * largest_error([frequency])[0]
            # The samples have been rounded to 16 bits, which is up to half a step in I and in Q, and the filters can make that larger
            error = np.abs((inside[0] + 1j * inside[1]) / (1 << MORE_BITS) - exact)
            self.assertLess(error.max(), filters * 1.05 + 1.6)
            error = np.abs(found.i + 1j * found.q - exact)
            self.assertLess(error.max(), filters * 1.05 + 1.6 + 0.75)
            self.assertFalse(found.saturated.any())
            worst = max(worst, filters / amplitude)
        self.assertLess(20 * np.log10(worst), -79)

    def test_noise(self):
        """Noise from 0 to HIGHEST: 1000 tones, whose sum is known at every position. The error is far below that of a converter with 12 bits"""
        count, step, level = 21000, ONE + LIMIT, 6000
        frequencies, phases = self.rng.uniform(-HIGHEST, HIGHEST, 1000), self.rng.uniform(0, 1, 1000)

        def values(whole, fraction):
            parts = [np.exp(2j * np.pi * (turns(frequencies, whole[k:k + 2000], fraction[k:k + 2000]) + phases)).sum(axis=1)
                     for k in range(0, len(whole), 2000)]
            return np.concatenate(parts) * level * np.sqrt(2 / 1000)
        i, q = whole_numbers(values(np.arange(count), np.zeros(count)))
        found = resample_stream(i, q, [(0, step)])
        exact = values(*positions(BEFORE * ONE, step, len(found.i)))
        self.assertFalse(found.saturated.any())
        error = found.i + 1j * found.q - exact
        deviation = np.sqrt(np.mean(np.abs(error) ** 2) / 2)  # of I, and of Q
        self.assertLess(deviation, 0.6)
        self.assertLess(deviation, 16 / np.sqrt(12) / 7)
        self.assertLess(abs(error.mean()), 0.03)

    def test_rounding_in_the_filters(self):
        """20 bits in the filters and 22 between them: the rounding there is a small part of the one at the output"""
        i, q = self.rng.integers(-10000, 10001, (2, 21000))
        changes = [(0, ONE - LIMIT)]
        narrow = filtered_stream(i, q, changes)[0] / (1 << MORE_BITS)
        with mock.patch.object(resampler_stream_1_0, "MORE_BITS", 20):  # as good as exact
            exact = filtered_stream(i, q, changes)[0] / (1 << 20)
        self.assertLess(np.std(narrow - exact), 0.03)
        self.assertLess(np.abs(narrow - exact).max(), 0.25)


if __name__ == "__main__":
    unittest.main()
