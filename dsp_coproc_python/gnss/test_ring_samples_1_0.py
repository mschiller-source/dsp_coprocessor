# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The receiver takes its samples out of a ring"""
import tempfile
import threading
import unittest

import numpy as np

from dsp_coproc_python.gnss.ring_samples_1_0 import RingSamples
from dsp_coproc_python.sample_ring_1_0 import SampleRing, SamplesOverwritten

RATE, CENTER, REPEAT = 1e6, 1575.42e6, 1024


class InARing(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir="/dev/shm")
        self.addCleanup(folder.cleanup)
        self.ring = SampleRing.create(f"{folder.name}/ring", f"{folder.name}/memory", RATE, CENTER, REPEAT, size=4 * (8192 + REPEAT), begin=2.0)
        self.addCleanup(self.ring.close)
        self.values = np.random.default_rng(1).integers(-30000, 30000, 2 * 30000).astype(np.int16)

    def write(self, first: int, end: int) -> None:
        self.ring.write(self.values[2 * first:2 * end])

    def expected(self, first: int, count: int) -> np.ndarray:
        return self.values[2 * first:2 * (first + count)].astype(np.float32).view(np.complex64)

    def test_part(self):
        self.write(0, 7001)
        samples = RingSamples(self.ring, 0.005)
        self.assertEqual((samples.first, samples.begin, samples.rate, samples.center, len(samples), samples.seconds),
                         (7004, 2.007004, RATE, CENTER, 5000, 0.005))
        self.write(7001, 12500)
        np.testing.assert_array_equal(samples.read(0, 3000), self.expected(7004, 3000))  # longer than a piece, and around the end
        np.testing.assert_array_equal(samples.read(4900, 3000), self.expected(11904, 100))
        self.assertEqual(len(samples.read(5000, 10)), 0)
        self.assertEqual(samples.address(1024, REPEAT), 4 * ((7004 + 1024) % self.ring.capacity))
        self.assertEqual(samples.address(4992, REPEAT), 4 * ((7004 + 4992) % self.ring.capacity))  # only the last 8
        with self.assertRaisesRegex(ValueError, "1024 samples are in one piece"):
            samples.address(0, REPEAT + 1)
        with self.assertRaisesRegex(ValueError, "multiple of 4"):
            RingSamples(self.ring, 0.005, 7001)

    def test_waits(self):
        samples = RingSamples(self.ring, 0.02, 0, 60)
        writer = threading.Timer(0.05, self.write, (0, 500))
        writer.start()
        np.testing.assert_array_equal(samples.read(100, 400), self.expected(100, 400))
        writer.join()
        samples.timeout = 0.01
        with self.assertRaises(TimeoutError):
            samples.address(100, 401)
        self.ring.end()
        with self.assertRaisesRegex(EOFError, "ended at 2.001 s"):
            samples.read(100, 401)

    def test_too_slow(self):
        samples = RingSamples(self.ring, 0.02, 1000)
        self.write(0, 1000 + self.ring.capacity)
        samples.check(0)
        self.write(1000 + self.ring.capacity, 1100 + self.ring.capacity)
        samples.check(100)
        with self.assertRaisesRegex(SamplesOverwritten, "second 2.001 "):
            samples.check(0)
        with self.assertRaises(SamplesOverwritten):
            samples.read(99, 100)


if __name__ == "__main__":
    unittest.main()
