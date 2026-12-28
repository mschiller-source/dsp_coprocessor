# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The program for the USRP, with a stand-in for UHD that sends samples, loses some, and fails"""
import os
import signal
import subprocess
import tempfile
import unittest
from pathlib import Path

import numpy as np

from dsp_coproc_python.sample_ring_1_0 import ENDED, FAILED, Gap, SampleRing

FOLDER = Path(__file__).resolve().parent
RATE = 1e6
CAPACITY, REPEAT = 1 << 18, 8192


def samples(first: int, count: int) -> np.ndarray:
    return ((np.arange(first, first + count, dtype=np.uint64) * 2654435761 % (1 << 32)).astype(np.uint32) | 1).view(np.int16).reshape(-1, 2)


class Source(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        subprocess.run(["make", "-s", "-C", str(FOLDER), f"BUILD={folder.name}", "UHD=stand_in"], check=True)
        cls.program = str(Path(folder.name) / "usrp_source")

    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir="/dev/shm")
        self.addCleanup(folder.cleanup)
        self.file, self.memory = str(Path(folder.name) / "ring"), str(Path(folder.name) / "memory")

    def start(self, *options, **environment) -> subprocess.Popen:
        command = [self.program, "--ring", self.file, "--memory", self.memory, "--bytes", str(4 * (CAPACITY + REPEAT)), "--repeat", str(REPEAT),
                   "--rate", str(RATE), *options]
        program = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=os.environ | environment)
        self.addCleanup(program.communicate)
        self.addCleanup(program.kill)
        return program

    def run_it(self, *options, code: int = 0, **environment) -> tuple:
        program = self.start(*options, **environment)
        output, problems = program.communicate(timeout=20)
        self.assertEqual(program.returncode, code, output + problems)
        self.assertIn("stand-in for UHD: closed", output)
        return output, problems

    def check(self, gaps: list) -> SampleRing:
        """All that is still in the ring is right: zeros where samples are missing, and the others in their places"""
        ring = SampleRing.open(self.file, self.memory)
        self.addCleanup(ring.close)
        self.assertEqual(ring.gaps(), gaps)
        first, count = max(0, ring.written - ring.capacity), min(ring.written, ring.capacity)
        expected = samples(first, count).copy()
        for gap in gaps:
            expected[max(0, gap.first - first):max(0, gap.first + gap.count - first)] = 0
        got = np.concatenate([ring.read(start, min(REPEAT, first + count - start)) for start in range(first, first + count, REPEAT)])
        np.testing.assert_array_equal(got.reshape(-1, 2), expected)
        return ring

    def test_all_samples(self):
        """More than the ring has room for, with packets that do not fit into its end"""
        output, problems = self.run_it("--seconds", "1.7", "--report", "0.5")
        ring = self.check([])
        self.assertGreaterEqual(ring.written, 1.7e6)
        self.assertLess(ring.written, 1.7e6 + 4090)
        self.assertEqual((ring.rate, ring.center, ring.bits, ring.state), (RATE, 1582.5e6, 8, ENDED))
        self.assertEqual(problems, "")
        self.assertIn("stand-in for UHD: type=b200,num_recv_frames=1000,master_clock_rate=1000000\n", output)
        self.assertIn("stand-in for UHD: sc8 to sc16, spp=4090\n", output)
        self.assertIn("1.000000 MSPS around 1582.500000 MHz, sc8 over USB, gain 50.0 dB, 4090 samples in a packet\n", output)
        self.assertEqual(output.count(": 0 gaps with 0 samples, 0 of all; 0 overflows, 0 bad packets; level -4.8 dB\n"), 4)

    def test_other_formats(self):
        for name, bits in (("sc12", 12), ("sc16", 16)):
            with self.subTest(format=name):
                output, _ = self.run_it("--seconds", "0.1", "--format", name)
                self.assertEqual(self.check([]).bits, bits)
                self.assertIn(f"stand-in for UHD: {name} to sc16, \n", output)

    def test_lost_samples(self):
        """With a word from UHD and without, also more than a packet, more than one time in a row, and where the ring begins again"""
        around = CAPACITY - 100
        events = f"8180 overflow 500,12000 jump 1,12000 jump 5000,30000 bad 4090,50000 overflow 0,60000 overflow 3,60000 overflow 9,{around} jump 60"
        output, _ = self.run_it("--seconds", "0.4", STAND_IN_EVENTS=events)
        ring = SampleRing.open(self.file, self.memory)
        self.addCleanup(ring.close)
        gaps = ring.gaps()
        self.assertEqual([gap.count for gap in gaps], [500, 1, 5000, 4090, 12, 60])
        self.assertEqual(gaps[0], Gap(8180, 500))
        self.assertGreaterEqual(gaps[-1].first, around)
        self.check(gaps)
        self.assertIn("6 gaps with 9663 samples", output)
        self.assertIn("4 overflows, 1 bad packets", output)

    def test_around_the_end_after_a_gap(self):
        self.run_it("--seconds", "0.3", STAND_IN_EVENTS=f"204500 to {CAPACITY - 2000}")
        self.check([Gap(204500, CAPACITY - 2000 - 204500)])

    def test_lost_more_than_the_ring(self):
        self.run_it("--seconds", "3", STAND_IN_EVENTS=f"300000 overflow {5 * CAPACITY},1700000 jump {CAPACITY + 1}")
        ring = SampleRing.open(self.file, self.memory)
        self.addCleanup(ring.close)
        self.assertEqual([gap.count for gap in ring.gaps()], [5 * CAPACITY, CAPACITY + 1])
        self.check(ring.gaps())

    def test_the_radio_fails(self):
        for events, message in (("20000 timeout 0", "the radio sends nothing any more (code 1 of UHD)"), ("20000 ended 0", "the stream has ended (code 4 of UHD)"),
                                ("20000 usb 0", "cannot receive samples: the cable is not there any more (error 21 of UHD)"),
                                ("20000 back 7", "the time of the radio went back by 7 samples"), ("20000 notime 0", "the samples have no time")):
            with self.subTest(events=events):
                output, problems = self.run_it("--seconds", "1", code=1, STAND_IN_EVENTS=events)
                self.assertIn(message, problems)
                self.assertIn("stand-in for UHD: stopped", output)
                ring = self.check([])  # what came before that is good
                self.assertEqual((ring.written, ring.state), (5 * 4090, FAILED))

    def test_refused_settings(self):
        for name in ("make", "set_clock_source", "set_rx_rate", "get_rx_rate", "set_rx_freq", "get_rx_freq", "set_rx_antenna", "set_rx_bandwidth",
                     "set_rx_agc", "set_rx_gain", "get_rx_gain", "get_rx_stream", "issue_stream_cmd"):
            with self.subTest(name=name):
                _, problems = self.run_it(code=1, STAND_IN_REFUSE=name)
                self.assertIn(f"{name} was refused (error 41 of UHD)", problems)
                self.assertFalse(Path(self.file).exists())
        for change, message in (("rate 0.5", "the radio makes 1000000.500 Hz at"), ("freq -200", "at 1582499800.000 Hz of what was asked for")):
            with self.subTest(change=change):
                self.assertIn(message, self.run_it(code=1, STAND_IN_CHANGE=change)[1])
        _, problems = self.run_it("--seconds", "0.1", STAND_IN_REFUSE="set_thread_priority")  # it only says so
        self.assertIn("no real-time priority", problems)
        self.assertEqual(self.run_it("--seconds", "0.1", STAND_IN_CHANGE="freq 1.5")[1], "")
        self.assertEqual(self.check([]).center, 1582.5e6 + 1.5)  # what the radio has really made

    def test_options(self):
        for options in (("--format", "sc32"), ("--rate", "1000000.5"), ("--rate", "0"), ("--gain", "x"), ("--repeat", "0"), ("more",)):
            with self.subTest(options=options):
                program = self.start(*options)
                self.assertIn("usrp_source", program.communicate(timeout=20)[1])
                self.assertEqual(program.returncode, 2)

    def test_stopped(self):
        program = self.start()
        while not program.stdout.readline().startswith("stand-in for UHD: streams"):
            self.assertIsNone(program.poll())
        while not Path(self.file).exists():
            self.assertIsNone(program.poll())
        program.send_signal(signal.SIGTERM)
        self.assertEqual(program.wait(20), 0)
        self.assertEqual(self.check([]).state, ENDED)


if __name__ == "__main__":
    unittest.main()
