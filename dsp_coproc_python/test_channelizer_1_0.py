# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The model of the channelizer: the time of its samples, and against the front end that the receiver was tested with"""
import unittest
from pathlib import Path

import numpy as np

from dsp_coproc_python.channelizer_1_0 import Channel, Channelizer, gnss_channelizer, vhdl_package
from dsp_coproc_python.gnss.front_end_1_0 import BANDS, FrontEnd

PACKAGE = Path(__file__).resolve().parent.parent / "ip/channelizer/hdl/pkg_channelizer_1_0.vhd"


class ChannelizerTest(unittest.TestCase):
    def test_package(self):
        self.assertEqual(PACKAGE.read_text(), vhdl_package(gnss_channelizer()), "run scripts/generate_channelizer.py")

    def test_rates(self):
        channelizer = gnss_channelizer()
        self.assertEqual((channelizer.total_decimation, channelizer.period, channelizer.samples), (2, 7680, 3840))
        self.assertEqual(channelizer.counts, [1920, 640, 1280])

    def test_time(self):
        """Sample n of block m belongs to the wide sample m * period + n * decimation - 0.5, in all channels"""
        channelizer = gnss_channelizer(64)
        n = np.arange(6 * channelizer.period)
        for number, channel in enumerate(channelizer.channels):
            offset = 0.31 * channelizer.rate / channel.decimation  # Hz, from the center of the channel
            tone = 8000 * np.exp(2j * np.pi * (channel.frequency + offset) / channelizer.rate * n)
            blocks = channelizer.model(np.rint(tone.real), np.rint(tone.imag))
            self.assertGreaterEqual(len(blocks), 3)
            for m, block in enumerate(blocks, 1):
                found = channelizer.split(block)[number]
                times = m * channelizer.period + channel.decimation * np.arange(len(found)) - 0.5
                expected = 8000 * 2 ** channel.gain * np.exp(2j * np.pi * offset / channelizer.rate * times)
                self.assertLess(np.abs(found - expected).max(), 3)

    def test_against_front_end(self):
        """The channels of the KR260's front end, which have the same time where its packets begin at a multiple of the decimation"""
        channelizer, front_end = gnss_channelizer(), FrontEnd(61.44e6, 1582.5e6, BANDS)
        rng = np.random.default_rng(1)
        count = 5 * channelizer.period
        samples = np.rint(1000 * (rng.standard_normal(count) + 1j * rng.standard_normal(count)))
        blocks = channelizer.model(samples.real, samples.imag)
        packet = front_end.packet(samples, 0)
        compared = 0
        for number, (channel, begin) in enumerate(zip(channelizer.channels, front_end.times)):
            first = round(begin * channelizer.rate + 0.5)  # wide sample
            if first % channel.decimation:
                continue
            found = np.concatenate([channelizer.split(block)[number] for block in blocks])
            theirs = packet[number][(channelizer.period - first) // channel.decimation:][:len(found)]
            self.assertGreater(len(theirs), len(found) // 2)
            # Two that round their results to 16 bits: each has an error of up to half a step
            self.assertLessEqual(np.abs(np.round(found[:len(theirs)] - theirs)).max(), 1.5)
            compared += 1
        self.assertGreaterEqual(compared, 2)

    def test_changes(self):
        """The phase goes on where it was, with the new step. Against whole numbers of Python"""
        channelizer, rng = gnss_channelizer(64), np.random.default_rng(2)
        count = 4 * channelizer.period
        random_steps = lambda: [int(step) for step in rng.integers(0, 1 << 48, 3)]  # noqa: E731
        changes = [(1700, random_steps()), (0, random_steps()), (1701, random_steps()), (count - 1, random_steps())]
        for channel, phases in enumerate(channelizer.phases(count, changes)):
            phase, step, new = 0, channelizer.steps[channel], dict(changes)
            for number in range(count):
                step = new[number][channel] if number in new else step
                self.assertEqual(phases[number], phase)
                phase = (phase + step) % (1 << 48)
        i, q = np.rint(rng.normal(0, 2000, (2, count)))
        self.assertTrue(np.array_equal(channelizer.model(i, q), channelizer.model(i, q, [(1700, channelizer.steps)])))
        others = random_steps()
        changed = channelizer.model(i, q, [(0, others)])
        self.assertFalse(np.array_equal(channelizer.model(i, q), changed))
        channelizer.steps = others
        self.assertTrue(np.array_equal(channelizer.model(i, q), changed))

    def test_time_to_read(self):
        """The buffers are read in time: with a sample in every clock, and with 200 MHz and every clock that the radio can have. Samples that waited in a
        FIFO of 64 can come at once, which takes time from a block. A radio with a slow clock takes only one sample in each of its clocks"""
        channelizer = gnss_channelizer()
        self.assertEqual(channelizer.spare_clocks(channelizer.total_decimation, 1), 1)
        self.assertLess(channelizer.spare_clocks(channelizer.total_decimation + 1, 1), 0)
        for rate in np.arange(5, 61.45, 0.01):
            clocks = 200 / rate
            self.assertGreater(channelizer.spare_clocks(max(6, clocks), clocks), 5 * 64 * clocks)
        self.assertEqual(channelizer.spare_clocks(6, 200 / 61.44), 1965)
        self.assertLess(channelizer.spare_clocks(7, 200 / 61.44), 0)

    def test_what_fits(self):
        self.assertEqual(Channelizer(61.44e6, [Channel(1e6, 4), Channel(2e6, 12)]).total_decimation, 3)
        for channels, block in (([Channel(1e6, 4), Channel(2e6, 10), Channel(3e6, 5)], 640),   # as with 56 MSPS
                                ([Channel(1e6, 4), Channel(2e6, 8)], 640),                     # 3/8 of the rate
                                ([Channel(1e6, 4), Channel(2e6, 12), Channel(3e6, 6)], 16)):   # written over before it is read
            with self.subTest(channels=channels, block=block):
                self.assertRaises(ValueError, Channelizer, 61.44e6, channels, block)


if __name__ == "__main__":
    unittest.main()
