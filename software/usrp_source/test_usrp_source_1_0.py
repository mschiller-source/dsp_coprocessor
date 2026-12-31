# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The program for the USRP, with a stand-in for UHD that sends samples, loses some, and fails"""
import datetime
import itertools
import os
import random
import re
import resource
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import unittest
from fractions import Fraction
from functools import partial
from pathlib import Path
from unittest import mock

import numpy as np

from dsp_coproc_python.channelizer_1_0 import gnss_channelizer
from dsp_coproc_python.clock_log_1_0 import FIRST_POSITION, ONE, PERIOD, ClockLog, oscillator_step, read_logs, resampler_step
from dsp_coproc_python.gnss import drive_receiver_1_0
from dsp_coproc_python.gnss.front_end_1_0 import BANDS
from dsp_coproc_python.gnss.nmea_1_0 import clock_error, read_positions, sentence, sentences
from dsp_coproc_python.gnss.test_track_file_1_0 import nmea, points
from dsp_coproc_python.sample_ring_1_0 import ENDED, FAILED, Gap, SampleRing

FOLDER = Path(__file__).resolve().parent
RATE = 1e6
CAPACITY, REPEAT = 1 << 18, 8192
LINES = "0.2"   # seconds of samples from one line to the next: some milliseconds, so that a state which lasts a second is in one, also if the computer is busy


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
        self.readers = {}

    def start(self, *options, **environment) -> subprocess.Popen:
        command = [self.program, "--ring", self.file, "--memory", self.memory, "--bytes", str(4 * (CAPACITY + REPEAT)), "--repeat", str(REPEAT),
                   "--rate", str(RATE), *options]
        return self.begin(command, environment)

    def begin(self, command: list, environment: dict) -> subprocess.Popen:
        """It ends after some time, so that no test waits forever for a line that does not come"""
        program = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=os.environ | environment)
        self.addCleanup(program.communicate)
        self.addCleanup(program.kill)
        end = threading.Timer(60, program.kill)
        end.start()
        self.addCleanup(end.cancel)
        return program

    def lines(self, program: subprocess.Popen) -> list:
        """What it has said until now. A thread reads that from here on, because somebody has to: the faster the computer, the more samples the stand-in sends in a
        second, and the more lines about them there are. If nobody takes them, the program stands still after 64 KB"""
        if program not in self.readers:
            lines = []

            def read() -> None:
                for line in program.stdout:
                    lines.append(line)
            self.readers[program] = threading.Thread(target=read, daemon=True), lines
            self.readers[program][0].start()
        return self.readers[program][1]

    def says(self, program: subprocess.Popen, *patterns, seconds: float = 40) -> None:
        """Waits until a line has the first one of these, a later line the second one, and so on"""
        lines, place, end = self.lines(program), 0, time.monotonic() + seconds
        for pattern in patterns:
            while place == len(lines) or not re.search(pattern, lines[place]):
                if place < len(lines):
                    place += 1
                    continue
                self.assertIsNone(program.poll())
                self.assertLess(time.monotonic(), end, f"no line with {pattern}")
                time.sleep(0.01)
            place += 1

    def rest(self, program: subprocess.Popen) -> tuple:
        """What it has said, when it has ended"""
        if program not in self.readers:
            return program.communicate(timeout=20)
        thread, lines = self.readers[program]
        problems = program.stderr.read()
        thread.join(20)
        program.wait(20)
        return "".join(lines), problems

    def run_it(self, *options, code: int = 0, **environment) -> tuple:
        program = self.start(*options, **environment)
        output, problems = program.communicate(timeout=20)
        self.assertEqual(program.returncode, code, output + problems)
        if environment.get("STAND_IN_REFUSE") != "make":
            self.assertIn("stand-in for UHD: closed", output)
        return output, problems

    def check(self, gaps: list) -> SampleRing:
        """All that is still in the ring is right: zeros where samples are missing, and the others in their places"""
        ring = SampleRing.open(self.file, self.memory)
        self.addCleanup(ring.close)
        self.assertEqual(ring.gaps(), gaps)
        first = max(0, ring.written - ring.capacity)
        if not ring.intact(first):  # it was stopped while it waited for samples, which would have been written over these
            first += REPEAT
        count = ring.written - first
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
        self.assertLess(ring.written, 1.7e6 + 4080)
        self.assertEqual((ring.rate, ring.center, ring.bits, ring.state), (RATE, 1582.5e6, 8, ENDED))
        self.assertEqual(problems, "")
        self.assertIn("stand-in for UHD: type=b200,num_recv_frames=1000,recv_frame_size=8176,master_clock_rate=1000000\n", output)
        self.assertIn("stand-in for UHD: sc8 to sc16, spp=4080\n", output)
        self.assertIn("1.000000 MSPS around 1582.500000 MHz from A-RX2, sc8 over USB, gain 50.0 dB, 4080 samples in a packet\n", output)
        self.assertEqual(output.count(": 0 gaps with 0 samples, 0 of all; 0 overflows, 0 bad packets; level -4.8 dB\n"), 4)

    def test_other_formats(self):
        for name, bits in (("sc12", 12), ("sc16", 16)):
            with self.subTest(format=name):
                output, _ = self.run_it("--seconds", "0.1", "--format", name)
                self.assertEqual(self.check([]).bits, bits)
                self.assertIn(f"stand-in for UHD: {name} to sc16, \n", output)
                self.assertIn("num_recv_frames=1000,recv_frame_size=16360,", output)

    def test_frames(self):
        """What --device does not say is added, and a packet is never larger than a frame"""
        for given, taken, packet in (("type=b200,fpga=x.bin", "type=b200,fpga=x.bin,num_recv_frames=1000,recv_frame_size=8176", 4080),
                                     ("type=b200,recv_frame_size=16360,num_recv_frames=7", "type=b200,recv_frame_size=16360,num_recv_frames=7", 4090),
                                     ("type=b200,recv_frame_size=4096", "type=b200,recv_frame_size=4096,num_recv_frames=1000", 2040),
                                     ("type=n200,xrecv_frame_size=99", "type=n200,xrecv_frame_size=99", 4090)):
            with self.subTest(given=given):
                output, _ = self.run_it("--seconds", "0.01", "--device", given)
                self.assertIn(f"stand-in for UHD: {taken},master_clock_rate=1000000\n", output)
                self.assertIn(f"stand-in for UHD: sc8 to sc16, spp={packet}\n", output)

    def test_lost_samples(self):
        """With a word from UHD and without, also more than a packet, more than one time in a row, and where the ring begins again"""
        around = CAPACITY - 100
        events = f"8160 overflow 500,12000 jump 1,12000 jump 5000,30000 bad 4090,50000 overflow 0,60000 overflow 3,60000 overflow 9,{around} jump 60"
        output, _ = self.run_it("--seconds", "0.4", STAND_IN_EVENTS=events)
        ring = SampleRing.open(self.file, self.memory)
        self.addCleanup(ring.close)
        gaps = ring.gaps()
        self.assertEqual([gap.count for gap in gaps], [500, 1, 5000, 4090, 12, 60])
        self.assertEqual(gaps[0], Gap(8160, 500))
        self.assertGreaterEqual(gaps[-1].first, around)
        self.check(gaps)
        self.assertIn("6 gaps with 9663 samples", output)
        self.assertIn("4 overflows, 1 bad packets", output)

    def test_around_the_end_after_a_gap(self):
        self.run_it("--seconds", "0.3", STAND_IN_EVENTS=f"204000 to {CAPACITY - 2000}")
        self.check([Gap(204000, CAPACITY - 2000 - 204000)])

    def test_lost_more_than_the_ring(self):
        self.run_it("--seconds", "3", STAND_IN_EVENTS=f"300000 overflow {5 * CAPACITY},1700000 jump {CAPACITY + 1}")
        ring = SampleRing.open(self.file, self.memory)
        self.addCleanup(ring.close)
        self.assertEqual([gap.count for gap in ring.gaps()], [5 * CAPACITY, CAPACITY + 1])
        self.check(ring.gaps())

    def test_the_radio_fails(self):
        for events, message in (("20000 timeout 0", "the radio sends nothing any more (code 1 of UHD)"), ("20000 ended 0", "the stream has ended (code 4 of UHD)"),
                                ("20000 usb 0", "cannot receive samples: the cable is not there any more"),
                                ("20000 back 7", "the time of the radio went back by 7 samples"), ("20000 notime 0", "the samples have no time")):
            with self.subTest(events=events):
                output, problems = self.run_it("--seconds", "1", code=1, STAND_IN_EVENTS=events)
                self.assertIn(message, problems)
                self.assertIn("stand-in for UHD: stopped", output)
                ring = self.check([])  # what came before that is good
                self.assertEqual((ring.written, ring.state), (5 * 4080, FAILED))

    def test_refused_settings(self):
        for name in ("make", "set_clock_source", "get_rx_num_channels", "get_rx_antennas", "set_rx_rate", "get_rx_rate", "set_rx_freq", "get_rx_freq",
                     "set_rx_antenna", "set_rx_bandwidth", "set_rx_agc", "set_rx_gain", "get_rx_gain", "get_rx_stream", "issue_stream_cmd"):
            with self.subTest(name=name):
                _, problems = self.run_it(code=1, STAND_IN_REFUSE=name)
                self.assertIn(f"{name} was refused", problems)
                if name == "issue_stream_cmd":
                    with SampleRing.open(self.file, self.memory) as ring:
                        self.assertEqual((ring.written, ring.state), (0, FAILED))
                else:
                    self.assertFalse(Path(self.file).exists())
        for change, message in (("rate 1.5", "the radio has a rate of 1000001.500 Hz"),
                                ("freq -200", "a frequency of 1582499800.000 Hz, and not what was asked for")):
            with self.subTest(change=change):
                self.assertIn(message, self.run_it(code=1, STAND_IN_CHANGE=change)[1])
        _, problems = self.run_it("--seconds", "0.1", STAND_IN_REFUSE="set_thread_priority")  # it only says so
        self.assertIn("no real-time priority", problems)
        self.assertEqual(self.run_it("--seconds", "0.1", STAND_IN_CHANGE="freq 1.5")[1], "")
        self.assertEqual(self.check([]).center, 1582.5e6 + 1.5)  # what the radio has really made
        # The clock of a real B210 is 0.048 Hz too fast at 61.44 MHz. The ring has the rate that was asked for
        self.assertEqual(self.run_it("--seconds", "0.1", STAND_IN_CHANGE="rate 0.048")[1], "")
        self.assertEqual(self.check([]).rate, 1e6)

    def test_radio_in_use(self):
        """This may be the memory of the program that has the radio. So nothing changes there"""
        samples = b"\x55" * (1 << 24)
        Path(self.memory).write_bytes(samples)
        self.run_it(code=1, STAND_IN_REFUSE="make")
        self.assertTrue(Path(self.memory).read_bytes() == samples)

    def test_options(self):
        for options in (("--format", "sc32"), ("--rate", "1000000.5"), ("--rate", "0"), ("--gain", "x"), ("--repeat", "0"), ("more",)):
            with self.subTest(options=options):
                program = self.start(*options)
                self.assertIn("usrp_source", program.communicate(timeout=20)[1])
                self.assertEqual(program.returncode, 2)

    def test_gps(self):
        """All good sentences of the receiver on the board are in the file, and by how much the oscillator is wrong. The samples are as without it"""
        drive = nmea(points(rate=2)[:40])
        noise = "\xff$GPGGA,1\r\n$GPRMC,101010.00,V*00\r\n\r\n$" + "x" * 300 + "\r\n"  # damaged, not whole, and much too long
        text = noise + drive[:3000].replace("\n", "\r\n") + noise + drive[3000:].replace("\n", "\r\n")
        sent, log = Path(self.memory).with_name("sent"), Path(self.memory).with_name("drive.nmea")
        sent.write_text(text, encoding="latin-1", newline="")
        for step in (1500, 137, 256):  # bytes in 30 ms. With the first number most are written over before they can be read
            with self.subTest(step=step):
                log.write_text("before\n")
                program = self.start("--gps", str(log), "--report", "1000", STAND_IN_GPS=f"{step} {sent}")
                end = time.monotonic() + 15
                while drive.splitlines()[-1] not in log.read_text() and time.monotonic() < end:
                    self.assertIsNone(program.poll())
                    time.sleep(0.02)
                with SampleRing.open(self.file, self.memory) as ring:
                    ring.wait(1, 20)
                program.send_signal(signal.SIGTERM)
                output, problems = program.communicate(timeout=20)
                self.assertEqual((program.returncode, problems), (0, ""))
                self.check([])
                lines = log.read_text().splitlines()
                self.assertEqual(lines[0], "before")
                own = [line for line in lines if line.startswith("$PDSPC")]
                if step == 1500:
                    self.assertLess(set(lines[1:]) - set(own), set(drive.splitlines()))
                    continue
                cut = drive[:3000].splitlines()[-1] + drive[3000:].splitlines()[0]  # the noise is in the middle of this one
                self.assertEqual([line for line in lines[1:] if line not in own], [line for line in drive.splitlines() if line != cut])
                self.assertEqual(len(read_positions(log)), 39)
                # The stand-in makes 5 seconds of its clock each time, and 0.7 ppm too many
                self.assertEqual(len(own), sum("RMC" in line for line in lines) // 2)
                self.assertTrue(all(",0.7000,10*" in line for line in own), own)
                self.assertAlmostEqual(clock_error(log), 0.7e-6, places=12)
                self.assertIn("dB; GPS: 12 satellites, oscillator +0.700 ppm\n", output)
                self.assertIn("master_clock_rate=1000000,enable_user_regs=1\n", output)

    def test_gps_without_a_position(self):
        """As without an antenna, and with a receiver that says nothing: the samples come all the same, and it says so"""
        sent, log = Path(self.memory).with_name("sent"), Path(self.memory).with_name("drive.nmea")
        for text, state in ((sentence("GPRMC,,V,,,,,,,,,") + sentence("GPGGA,,,,,,0,00,99.99,,,,,,"), "GPS: no position"), ("", "GPS: silent")):
            with self.subTest(state=state):
                sent.write_text(text)
                log.unlink(missing_ok=True)
                program = self.start("--gps", str(log), "--report", "1000", STAND_IN_GPS=f"100 {sent}")
                while not log.exists() or len(log.read_text()) < len(text):
                    self.assertIsNone(program.poll())
                    time.sleep(0.02)
                with SampleRing.open(self.file, self.memory) as ring:
                    ring.wait(1, 20)
                program.send_signal(signal.SIGTERM)
                output, problems = program.communicate(timeout=20)
                self.assertEqual((program.returncode, problems, log.read_text()), (0, "", text))
                self.assertIn(f"dB; {state}\n", output)
                self.check([])

    def test_gps_fails(self):
        """While samples come, that only ends the log. Before that it is a mistake in how the program was started"""
        sent, log = Path(self.memory).with_name("sent"), Path(self.memory).with_name("drive.nmea")
        sent.write_text(nmea(points()[:9]))
        for name, environment, message in ((log, dict(STAND_IN_GPS_GONE="4"), "cannot read a register of the radio: the radio does not answer"),
                                           ("/dev/full", {}, "cannot write its file: No space")):
            with self.subTest(message=message):
                program = self.start("--gps", str(name), "--report", "100", STAND_IN_GPS=f"200 {sent}", **environment)
                self.assertRegex(program.stderr.readline(), f"^usrp_source: (nothing more from the GPS receiver|GPS): {message}")
                self.says(program, f"dB; GPS: {message}")
                with SampleRing.open(self.file, self.memory) as ring:
                    ring.wait(ring.written + 1, 20)
                self.assertIsNone(program.poll())
                program.send_signal(signal.SIGTERM)
                output, more = self.rest(program)
                self.assertEqual((program.returncode, more), (0, ""))   # It has said that only once
                self.assertRegex(output, f"dB; GPS: {message}.*\n")
                self.check([])
        for path, environment, message in ((str(log), {}, "no registers for a GPS receiver"), (str(log), dict(STAND_IN_GPS=f"9 {sent}", STAND_IN_FPGA="old"),
                                           "no registers for a GPS receiver"), ("/nowhere/x", dict(STAND_IN_GPS=f"9 {sent}"), "cannot write /nowhere/x: No such")):
            self.assertIn(message, self.run_it("--gps", path, "--seconds", "0.1", code=1, **environment)[1])

    def test_disk_that_is_full_for_a_while(self):
        """Only what came in this time is missing. In place of a full disk there is a limit for the size of a file. Python has switched the signal for it off"""
        sent, log = Path(self.memory).with_name("sent"), Path(self.memory).with_name("drive.nmea")
        drive = nmea(points(rate=2)[:200])
        sent.write_text(drive)
        with mock.patch("subprocess.Popen", partial(subprocess.Popen, restore_signals=False)):
            program = self.start("--gps", str(log), "--report", "1000", STAND_IN_GPS=f"100 {sent}")
        while not log.exists() or log.stat().st_size < 1000:
            self.assertIsNone(program.poll())
            time.sleep(0.01)
        most = resource.prlimit(program.pid, resource.RLIMIT_FSIZE)
        resource.prlimit(program.pid, resource.RLIMIT_FSIZE, (log.stat().st_size + 10, most[1]))
        self.assertEqual(program.stderr.readline(), "usrp_source: GPS: cannot write its file: File too large\n")
        time.sleep(0.1)
        size = log.stat().st_size
        resource.prlimit(program.pid, resource.RLIMIT_FSIZE, most)
        end = time.monotonic() + 40
        while drive.splitlines()[-1] not in log.read_text():
            self.assertLess(time.monotonic(), end)
            time.sleep(0.02)
        program.send_signal(signal.SIGTERM)
        output, problems = program.communicate(timeout=20)
        self.assertEqual((program.returncode, problems), (0, ""))
        self.assertIn("GPS: 12 satellites, oscillator +0.700 ppm\n", output)
        self.assertGreater(log.stat().st_size, size + 5000)
        there, before = read_positions(log), read_positions(sent)
        self.assertEqual((there[0], there[-1]), (before[0], before[-1]))
        self.assertLess(set(there), set(before))

    def test_too_little_memory(self):
        """It says so at once, before it uses the radio, and leaves no file"""
        with open(self.file, "wb") as other:       # Whatever other programs do meanwhile, there is less room than this
            os.posix_fallocate(other.fileno(), 0, 1 << 25)
            program = self.start("--bytes", str(shutil.disk_usage("/dev/shm").total - (1 << 24)))
            program.wait(20)
        output, problems = program.communicate(timeout=20)
        self.assertEqual((program.returncode, output), (1, ""))
        self.assertRegex(problems, f"^usrp_source: {self.memory} with \\d+ MB: No space left on device\n$")
        self.assertFalse(Path(self.memory).exists())

    def test_nobody_reads_the_lines(self):
        """As when a terminal stands still: the samples go on, the program can be stopped, and of the lines the last ones are there"""
        program = self.start("--report", "0.0005")
        while not Path(self.file).exists():
            self.assertIsNone(program.poll())
        time.sleep(0.5)
        with SampleRing.open(self.file, self.memory) as ring:
            before, end = ring.written, time.monotonic() + 20  # The lines of 0.5 s, when the pipe is full, are for 250,000 samples
            while ring.written < before + 5e6:
                self.assertIsNone(program.poll())
                self.assertLess(time.monotonic(), end, "the samples wait for somebody who reads the lines")
                time.sleep(0.01)
        program.send_signal(signal.SIGTERM)
        self.assertEqual(program.wait(10), 0)
        output, problems = program.communicate(timeout=20)
        self.assertEqual(problems, "")
        self.assertGreater(len(output), 60_000)
        self.check([])

    def test_lines_that_are_left_out(self):
        """If somebody reads again, a line says how many are missing"""
        program = self.start("--report", "0.0005")
        while not Path(self.file).exists():
            self.assertIsNone(program.poll())
        with SampleRing.open(self.file, self.memory) as ring:
            ring.wait(int(1e7), 20)     # A line for each packet, and the pipe has room for 800 of them
        left_out = 0
        while left_out <= 100:          # If this computer was busy when the program began, there may be some already before the pipe was full
            line = program.stdout.readline()
            self.assertIsNone(program.poll())
            if found := re.match(r"(\d+) lines are left out here, because nobody has taken them\n", line):
                left_out = int(found[1])
        program.send_signal(signal.SIGTERM)
        output, problems = program.communicate(timeout=20)
        self.assertEqual((program.returncode, problems), (0, ""))
        self.assertRegex(output.split("stand-in for UHD: stopped")[0].splitlines()[-1], r"^\d.* s: 0 gaps ")

    def test_stopped(self):
        program = self.start()
        while not program.stdout.readline().startswith("stand-in for UHD: streams"):
            self.assertIsNone(program.poll())
        while not Path(self.file).exists():
            self.assertIsNone(program.poll())
        with SampleRing.open(self.file, self.memory) as ring:
            ring.wait(1, 20)
        program.send_signal(signal.SIGTERM)
        self.assertEqual(program.wait(20), 0)
        self.assertEqual(self.check([]).state, ENDED)


class Bands(Source):
    """With the channelizer: each packet is a block, and has the samples of band 0, then those of 1 and of 2"""
    CHANNELIZER = gnss_channelizer()
    BLOCK = CHANNELIZER.samples

    # Those of the wide stream are not for this one
    test_all_samples = test_gps = test_other_formats = test_frames = test_lost_samples = test_around_the_end_after_a_gap = test_lost_more_than_the_ring = None
    test_the_radio_fails = test_refused_settings = test_options = test_stopped = test_nobody_reads_the_lines = test_lines_that_are_left_out = None
    test_too_little_memory = None
    test_gps_without_a_position = test_gps_fails = None

    def start(self, *options, **environment) -> subprocess.Popen:
        command = [self.program, "--channelizer", "--ring", self.file, "--memory", self.memory, "--bytes", str(1 << 24), *options]
        return self.begin(command, environment)

    def check(self, gaps: list, blocks: int = None, state: int = ENDED) -> list:
        """gaps: (first, count) of samples of the stream over USB. All samples of every ring that are still there are right"""
        rings = [SampleRing.open(f"{self.file}-{number}", self.memory) for number in range(3)]
        for ring in rings:
            self.addCleanup(ring.close)
        whole = rings[0].written // self.CHANNELIZER.counts[0]
        if blocks is not None:
            self.assertEqual(whole, blocks)
        first = max(-(-(ring.written - ring.capacity) // count) for ring, count in zip(rings, self.CHANNELIZER.counts))
        first = max(0, first)
        self.assertGreater(whole, first)
        stream = samples(first * self.BLOCK, (whole - first) * self.BLOCK).copy()
        for start, count in gaps:
            stream[max(0, start - first * self.BLOCK):max(0, start + count - first * self.BLOCK)] = 0
        stream, offset = stream.reshape(whole - first, self.BLOCK, 2), 0
        for ring, count, band, channel in zip(rings, self.CHANNELIZER.counts, BANDS, self.CHANNELIZER.channels):
            self.assertEqual((ring.written, ring.state, ring.begin), (whole * count, state, 0))
            self.assertEqual((ring.rate, ring.center), (61.44e6 / channel.decimation, band.center))
            begin, end = first * count, whole * count
            got = np.concatenate([ring.read(n, min(ring.repeat, end - n)) for n in range(begin, end, ring.repeat)]).reshape(-1, 2)
            np.testing.assert_array_equal(got, stream[:, offset:offset + count].reshape(-1, 2))
            offset += count
        return rings

    def test_all_blocks(self):
        """More than the rings have room for, with bands that do not fit into the end of theirs"""
        output, problems = self.run_it("--seconds", "0.2", "--report", "0.1")
        rings = self.check([], 1600)
        self.assertGreater(rings[0].written, rings[0].capacity)
        self.assertEqual([ring.bits for ring in rings], [8] * 3)
        self.assertEqual(problems, "")
        self.assertIn("recv_frame_size=8176,master_clock_rate=61440000,enable_user_regs=1\n", output)
        self.assertIn("stand-in for UHD: oscillator in the FPGA at 0.0 Hz\n", output)
        self.assertIn("stand-in for UHD: sc8 to sc16, spp=3840\n", output)
        self.assertIn("61.440000 MSPS around 1582.500000 MHz from A-RX2, three bands of it, sc8 over USB, gain 50.0 dB, 3840 samples in a packet\n", output)
        # The second line says it if the thread with the sensors had the registers at the time of the first one
        self.assertRegex(output, "0.[12] s: 0 gaps with 0 samples, .* levels -4.. dB -4.. dB .too large!. -4.. dB\n")
        # The frequencies are those of the model, and it is on before the stream begins
        for number, step in enumerate(self.CHANNELIZER.steps):
            self.assertIn(f"stand-in for UHD: register {98 + 2 * number} is {step:012x}\n", output)
        self.assertLess(output.index("register 102 is"), output.index("channelizer on"))
        self.assertLess(output.index("channelizer on"), output.index("streams"))

    def test_with_gps(self):
        """Both use the registers of the radio, from two threads"""
        sent, log = Path(self.memory).with_name("sent"), Path(self.memory).with_name("drive.nmea")
        sent.write_text(nmea(points()[:60]))
        program = self.start("--gps", str(log), "--report", "0.001", STAND_IN_GPS=f"200 {sent}")
        while not log.exists() or len(read_positions(log)) < 60:
            self.assertIsNone(program.poll())
            program.stdout.readline()  # there are so many that it would have to wait
        program.send_signal(signal.SIGTERM)
        output, problems = program.communicate(timeout=20)
        self.assertEqual((program.returncode, problems), (0, ""))
        self.check([])
        self.assertRegex(output, r"levels -4.. dB -4.. dB .too large!. -4.. dB; GPS: 12 satellites, oscillator \+0.700 ppm\n")

    def test_same_bands_as_the_front_end(self):
        self.assertEqual([band.center for band in BANDS], [1582.5e6 + channel.frequency for channel in self.CHANNELIZER.channels])

    def test_frequency_of_the_radio(self):
        """The bands are where they should be, also if the radio is not exactly where it should be"""
        output, _ = self.run_it("--seconds", "0.01", STAND_IN_CHANGE="freq 1.5")
        self.check([])
        step = round((1582.5e6 + 1.5 - 1575.42e6) / 61.44e6 * 2 ** 48)
        self.assertIn(f"register 98 is {step:012x}\n", output)

    def test_another_center(self):
        """The bands move with it, and the oscillators stay as they are"""
        output, _ = self.run_it("--seconds", "0.01", "--center", "2.44e9")
        for number, (band, step) in enumerate(zip(BANDS, self.CHANNELIZER.steps)):
            with SampleRing.open(f"{self.file}-{number}", self.memory) as ring:
                self.assertAlmostEqual(ring.center, band.center + 2.44e9 - 1582.5e6, places=3)
            self.assertIn(f"stand-in for UHD: register {98 + 2 * number} is {step:012x}\n", output)

    def test_16_bits(self):
        output, _ = self.run_it("--seconds", "0.01", "--format", "sc16")
        self.assertEqual([ring.bits for ring in self.check([], 80)], [16] * 3)
        self.assertIn("recv_frame_size=16360,", output)

    def test_block_too_large_for_a_frame(self):
        for options in (("--format", "sc12", "--device", "type=b200,recv_frame_size=8176"), ("--device", "type=b200,recv_frame_size=4096")):
            with self.subTest(options=options):
                self.assertIn("fit into recv_frame_size", self.run_it(*options, code=1)[1])

    def test_lost_blocks(self):
        block = self.BLOCK
        lost = [(3, 2), (20, 1), (22, 700), (1500, 5)]  # first block and how many
        events = ",".join(f"{first * block} {kind} {count * block}" for (first, count), kind in zip(lost, ("overflow", "jump", "jump", "overflow")))
        output, _ = self.run_it("--seconds", "0.2", STAND_IN_EVENTS=events)
        rings = self.check([(first * block, count * block) for first, count in lost], 1600)
        for ring, count in zip(rings, self.CHANNELIZER.counts):
            self.assertEqual(ring.gaps(), [Gap(first * count, many * count) for first, many in lost])
        self.assertIn(f"4 gaps with {708 * 1920} samples", output)
        self.assertIn("2 overflows, 0 bad packets", output)

    def test_packets_that_end_early(self):
        """As when the memory of the radio is full: in each of the bands, between two of them, and with the next blocks missing"""
        block = self.BLOCK
        for length in (1, 1000, 1919, 1920, 1921, 2560, 3000, 3839):
            for missing in (0, 4):
                with self.subTest(length=length, missing=missing):
                    events = f"{5 * block} short {length},{6 * block} overflow {missing * block}"
                    self.run_it("--seconds", "0.01", STAND_IN_EVENTS=events)
                    self.check([(5 * block + length, block - length + missing * block)], 80)

    def test_failures(self):
        block = self.BLOCK
        for events, message in ((f"{9 * block} timeout 0", "the radio sends nothing any more (code 1 of UHD)"),
                                (f"{9 * block} usb 0", "cannot receive samples: the cable is not there any more"),
                                (f"{9 * block} back {2 * block}", "the time of the radio went back by 2 blocks"),
                                (f"{9 * block} jump 100", "a packet does not begin with a block")):
            with self.subTest(events=events):
                self.assertIn(message, self.run_it("--seconds", "1", code=1, STAND_IN_EVENTS=events)[1])
                self.check([], 9, FAILED)

    def test_without_a_channelizer(self):
        for environment, message in ((dict(STAND_IN_FPGA="none"), "has no channelizer of version 1"), (dict(STAND_IN_FPGA="size"), "blocks of another size"),
                                     (dict(STAND_IN_FPGA="stuck"), "does not keep what was written"),
                                     (dict(STAND_IN_REFUSE="get_user_settings_iface"), "get_user_settings_iface was refused"),
                                     (dict(STAND_IN_REFUSE="peek64"), "peek64 was refused"), (dict(STAND_IN_REFUSE="poke32"), "poke32 was refused")):
            with self.subTest(**environment):
                self.assertIn(message, self.run_it(code=1, **environment)[1])
                self.assertFalse(Path(f"{self.file}-0").exists())

    def test_names_of_the_rings(self):
        """The program for a drive looks for the same ones"""
        text = subprocess.run([self.program, "--help"], stdout=subprocess.PIPE, text=True, check=True).stdout
        self.assertIn(f"{drive_receiver_1_0.RING} if not given, and {drive_receiver_1_0.RADIO} with --channelizer", text)

    def test_what_does_not_go_together(self):
        for options in (("--rate", "56e6"), ("--repeat", "4096"), ("--stream", "spp=100"), ("--cached",)):
            with self.subTest(options=options):
                program = self.start(*options)
                self.assertIn("--channelizer is for 61.44e6", program.communicate(timeout=20)[1])
                self.assertEqual(program.returncode, 2)


class Corrected(Bands):
    """With --correct. The clock of the stand-in goes on by some time with each question for the state, see stand_in/clock_correction_1_0.hpp"""
    test_all_blocks = test_with_gps = test_same_bands_as_the_front_end = test_frequency_of_the_radio = test_another_center = test_16_bits = None
    test_packets_that_end_early = test_failures = test_without_a_channelizer = test_names_of_the_rings = test_what_does_not_go_together = None
    test_radio_in_use = test_disk_that_is_full_for_a_while = test_block_too_large_for_a_frame = None

    def setUp(self):
        super().setUp()
        self.log = Path(self.memory).with_name("clock.log")
        self.remembered = Path(self.memory).with_name("ppm")

    def logged(self) -> ClockLog:
        """Its positions fit each other to the bit, and the steps are those of the errors"""
        log = read_logs(self.log)[-1]
        self.assertEqual([change.step for change in log.changes], [resampler_step(change.ppm, log.rate) for change in log.changes])
        self.assertTrue(all(change.first % PERIOD == 0 for change in log.changes))
        self.assertEqual(log.first % PERIOD, 0)
        return log

    def until(self, program: subprocess.Popen, done, seconds: float = 40) -> None:
        """Until something is in the log"""
        self.lines(program)
        end = time.monotonic() + seconds
        while not self.log.exists() or not done(self.log.read_text()):
            self.assertIsNone(program.poll())
            if time.monotonic() > end:
                self.fail(self.log.read_text() if self.log.exists() else "there is no log")
            time.sleep(0.02)

    def stop(self, program: subprocess.Popen, code: int = 0) -> tuple:
        program.send_signal(signal.SIGTERM)
        output, problems = self.rest(program)
        self.assertEqual(program.returncode, code, output + problems)
        self.assertNotIn("the samples wait for a register", output)
        return output, problems

    @staticmethod
    def gears(output: str) -> list:
        """What the lines on the screen say about the correction, one after the other, without the seconds"""
        said = [re.sub(r"\d+ s", "N s", text) for text in re.findall(r"; correction [+-][\d.]+ ppm, (.*)\n", output)]
        return [text for text, before in zip(said, [None, *said]) if text != before]

    def with_gps(self, clock: str, pulses: int, *options, correct: str = "gps", said: str = "") -> tuple:
        """The changes until so many pulses are in the log, how many were there before each of them, and what the program has said. said: on stderr"""
        self.log.unlink(missing_ok=True)
        program = self.start("--correct", correct, "--correction-log", str(self.log), "--report", LINES, *options, STAND_IN_CLOCK=clock)
        self.until(program, lambda text: text.count("$pps") >= pulses)
        output, problems = self.stop(program)
        self.assertEqual(problems, said)
        before = [text.count("$pps") for text in itertools.accumulate(self.log.read_text().split("$change")[:-1])]
        return [change.ppm for change in self.logged().changes], before, output

    def test_fixed(self):
        """The registers get their numbers in the right order, and it is off again at the end"""
        output, problems = self.run_it("--seconds", "0.2", "--correct", "-0.73", "--correction-log", str(self.log), STAND_IN_FPGA="left")
        self.assertEqual(problems, "")
        self.check([], 1600)
        places = [output.index(f"stand-in for UHD: {text}\n") for text in ("channelizer off", "correction off", "correction on", "channelizer on", "streams",
                                                                         "stopped")]
        self.assertEqual(places, sorted(places))
        self.assertRegex(output[places[-1]:], "stopped\n(?:.*\n)*.*channelizer off\n.*correction off\n.*closed\n$")
        for number, band in enumerate(BANDS):
            step = oscillator_step(1582.5e6, band.center, -0.73)
            self.assertIn(f"stand-in for UHD: register {98 + 2 * number} is {step:012x}\n", output[places[1]:places[2]])
            self.assertNotEqual(step, self.CHANNELIZER.steps[number])
        self.assertIn("correction of the clock: on, -0.7300 ppm\n", output)
        self.assertRegex(output, r"0\.2 s: 0 gaps .* levels -4.. dB -4.. dB .*; correction -0\.7300 ppm\n")
        self.assertNotIn("the samples wait for a register", output)
        log = self.logged()
        self.assertEqual(log.changes, [(0, FIRST_POSITION, resampler_step(-0.73), -0.73)])
        self.assertEqual((log.start, log.rate, log.center, log.bands, log.end), (0, 61.44e6, 1582.5e6, tuple(band.center for band in BANDS), "stopped"))
        self.assertIn(f"stand-in for UHD: the first corrected sample is {log.first}\n", output)

    def test_example(self):
        """In the README. All lines are read, so their sums are right too"""
        log, = read_logs(FOLDER / "README.md")
        self.assertEqual((log.start, log.changes, log.first, len(log.pulses), log.end),
                         (7, [(0, FIRST_POSITION, resampler_step(-0.73), -0.73)], 16 * PERIOD, 1, "stopped"))

    def test_steps_to_the_bit(self):
        """The same as in Python: errors where the last bit matters, and what a real radio says about its rate and its frequency"""
        half, chance = 15625 * 2.0 ** -51, random.Random(5)
        errors = [0.0, 50.0, -50.0, half, 3 * half, 5 * half, -half, -3 * half, 3 * half * (1 + 2 ** -50), 1e-30, 1 / 3]
        errors += [chance.uniform(-50, 50) for _ in range(6)] + [chance.uniform(-1, 1) for _ in range(6)]
        for number, error in enumerate(errors):
            rate, center, change = ((61.44e6, 1582.5e6, ""), (61440000.048, 1582.5e6, "rate 0.024"), (61.44e6, 1582.5e6 + 1.734, "freq 1.734"))[number % 3]
            if abs(error) == 50:  # With the other rate it would be too much
                rate, center, change = 61.44e6, 1582.5e6, ""
            with self.subTest(error=error, change=change):
                output, _ = self.run_it("--seconds", "0.001", "--correct", repr(error), "--correction-log", str(self.log), STAND_IN_CHANGE=change)
                log = self.logged()
                self.assertEqual(log.changes[0].ppm, error)
                self.assertEqual((log.rate, log.center), (30.72e6 + 0.024 + 30.72e6 + 0.024 if rate != 61.44e6 else rate, center))
                self.assertEqual(log.oscillator_steps(log.changes[0]), [int(value, 16) for value in re.findall(r"register \d+ is (\w+)", output)])
        # That is why a double is not enough for the step
        self.assertNotEqual(int((1 + errors[-1] * 1e-6) * 2.0 ** 56), resampler_step(errors[-1]))

    def test_gps(self):
        """The value of the GPS receiver gets there in small steps, whatever the radio refuses, without a gap in the samples"""
        ppm = -0.0483
        # At first there are a pulse that is a bit wrong, one that is very wrong and has none behind it that would make up for it, and one second that is much
        # too long
        clock = f"{ppm} 0.9 4 shift 0.5,8 shift 30,9.1 lost 0,11.5 found 0,15 shift 120,24 slow 4,30 refuse 0,40 busy 0,50 ignore 0,60 saturated 0"
        program = self.start("--correct", "gps", "--correction-log", str(self.log), "--report", LINES, STAND_IN_CLOCK=clock)
        self.until(program, lambda text: ",-0.048" in text)
        settled = self.log.read_text().count("$pps")
        self.until(program, lambda text: text.count("$pps") > settled + 45)     # 30 s of them, and the last small steps in the slow gear
        output, problems = self.stop(program)
        self.assertEqual(problems.count("the radio has refused a correction"), 2, problems)
        self.assertEqual(len(problems.splitlines()), 2, problems)
        self.assertEqual(sorted(re.findall("stand-in for UHD: (slow|refuse|busy|ignore|shift|saturated) at", output)),
                         ["busy", "ignore", "refuse", "saturated"] + ["shift"] * 3 + ["slow"])
        self.check([])
        log = self.logged()
        errors = [change.ppm for change in log.changes]
        self.assertEqual(errors[:2], [0, -0.002])
        self.assertLess(max(abs(b - a) for a, b in zip(errors, errors[1:])), 0.002 + 1e-9)
        self.assertLess(abs(errors[-1] - ppm), 0.0009)  # 0.0005 is too little for a change, and 10 ns in 30 s are 0.0003
        self.assertEqual(log.end, "stopped")
        self.assertRegex(output, r"; correction \+0\.0000 ppm, fast, waits for GPS\n")
        self.assertRegex(output, rf"; correction {errors[-1]:.4f} ppm, slow, from \d+ s of GPS\n")
        # The samples of full scale while the stream opens do not count, only what comes later
        self.assertRegex(output, r"ppm \(too large!\)")
        self.assertGreater(output.index("ppm (too large!)"), output.index("stand-in for UHD: saturated at"))
        # From one pulse to the next there are 61.44e6 corrected samples. N and its place are whole numbers, so over more seconds it gets better
        good = [second for second in log.seconds if second.sample > log.raw_position(log.changes[-1].first)]
        self.assertGreater(len(good), 9)
        count = good[-1].number - good[0].number
        self.assertLess(abs(log.corrected_position(good[-1].sample) - log.corrected_position(good[0].sample) - count * 61440000), 1 + 0.0009 * 61.44 * count)
        self.assertEqual({pulse.number for pulse in log.pulses[-9:]}, {(log.pulses[-1].number - n) % 2 ** 32 for n in range(9)})

    def test_gears(self):
        """Without a value it goes there fast, soon after the first pulses. Then it is slow and stays so, although the noise of the pulses is larger than with
        a real receiver"""
        noise = random.Random(3)
        noise = ",".join(f"{second}.5 shift {noise.gauss(0, 0.04):.3f}" for second in range(200))
        errors, before, output = self.with_gps(f"0.1 0.9 {noise}", 150)
        steps = np.abs(np.diff(errors)).round(6)
        self.assertEqual(steps[:40].tolist(), [0.002] * 40, errors)
        self.assertTrue(9 < before[1] < 20, before)
        self.assertEqual(self.gears(output), ["fast, waits for GPS", "fast, from N s of GPS", "slow, from N s of GPS"])
        slow = output[output.index(" ppm, slow"):]
        found = [float(ppm) for ppm in re.findall(r"; correction (\S+) ppm", slow)]
        self.assertLess(max(abs(ppm - 0.1) for ppm in found), 0.01)
        self.assertGreater(int(re.search(r"slow, from (\d+) s", slow)[1]), 29)
        self.assertAlmostEqual(errors[-1], 0.1, delta=0.003)

    def test_precharge(self):
        """A value that somebody knows is there from the first sample on. If it is right, nothing changes. If it is a bit wrong, it changes slowly after 30 s"""
        errors, _, output = self.with_gps("0.7003 0.9", 60, correct="gps:0.7")
        self.assertEqual(errors, [0.7])
        for number, band in enumerate(BANDS):
            self.assertIn(f"register {98 + 2 * number} is {oscillator_step(1582.5e6, band.center, 0.7):012x}\n", output)
        self.assertLess(output.index("register 102 is"), output.index("stand-in for UHD: streams"))
        self.assertEqual(self.gears(output), ["slow, waits for GPS", "slow, from N s of GPS"])
        errors, before, output = self.with_gps("0.7 0.9", 80, correct="gps:0.7204")
        self.assertEqual(errors[:3], [0.7204, 0.7194, 0.7184])
        self.assertGreater(before[1], 29)
        self.assertLess(np.abs(np.diff(errors)).max(), 0.001 + 1e-9)
        self.assertAlmostEqual(errors[-1], 0.7, delta=0.0009)
        self.assertEqual(self.gears(output), ["slow, waits for GPS", "slow, from N s of GPS"])

    def test_wrong_precharge(self):
        """GPS says so after 10 s, and then it goes to the right value as fast as without a precharge. One line says that the value was wrong"""
        wrong = "usrp_source: the correction of the clock was wrong: "
        errors, before, output = self.with_gps("-0.7 0.9", 110, correct="gps:-0.8", said=wrong + "-0.8000 ppm, and GPS says -0.7000\n")
        self.assertEqual(errors[:3], [-0.8, -0.798, -0.796])
        self.assertTrue(9 < before[1] < 20, before)
        self.assertAlmostEqual(errors[-1], -0.7, delta=0.0009)
        self.assertEqual(self.gears(output), ["slow, waits for GPS", "fast, from N s of GPS", "slow, from N s of GPS"])
        self.with_gps("-0.7 0.9", 25, correct="gps:0.7", said=wrong + "+0.7000 ppm, and GPS says -0.7000. Is its sign right?\n")

    def test_time_of_gps_that_is_wrong_for_a_while(self):
        """A value that GPS has measured over a long time does not get lost when the pulses are 80 ns later each second for 12 s, as in a tunnel"""
        errors, _, output = self.with_gps("0.7 0.9 60.4 error 0.78,72.4 error 0.7", 130, correct="gps:0.7")
        self.assertEqual(output.count("error at"), 2)
        self.assertEqual(self.gears(output), ["slow, waits for GPS", "slow, from N s of GPS"])
        self.assertGreater(len(errors), 1)
        self.assertLess(max(abs(ppm - 0.7) for ppm in errors), 0.015)

    def test_one_wrong_pulse(self):
        """It is not so far off that it does not count, and moves the mean of 10 s by 0.09 ppm. But that is no reason to go fast"""
        errors, _, output = self.with_gps("0.7 0.9 14.5 shift 0.9,35.5 shift -0.9,60.5 shift 0.9", 90, correct="gps:0.7")
        self.assertEqual(output.count("shift at"), 3)
        self.assertEqual(self.gears(output), ["slow, waits for GPS", "slow, from N s of GPS"])
        self.assertLess(max(abs(ppm - 0.7) for ppm in errors), 0.02)

    def test_after_a_time_without_pulses(self):
        """The oscillator is far from where it was. When GPS has said so for some 30 s, the seconds from before do not count any more"""
        errors, _, output = self.with_gps("0.7 0.9 45 lost 0,46 error 0.85,80 found 0", 160, correct="gps:0.7")
        steps = np.diff(errors).round(6).tolist()
        self.assertGreater(steps.count(0.002), 40, errors)
        self.assertGreater(self.logged().changes[steps.index(0.002) + 1].first, (80 + 20) * 61440000)
        self.assertAlmostEqual(errors[-1], 0.85, delta=0.0009)
        self.assertIn("no pulses from GPS", self.gears(output))
        self.assertEqual(self.gears(output)[-2:], ["fast, from N s of GPS", "slow, from N s of GPS"])
        self.assertLess(int(re.search(r"fast, from (\d+) s", output)[1]), 45)

    def kept(self) -> list:
        """The one line of the file for the next start: ppm and seconds"""
        (kind, ppm, seconds, moment), = sentences(self.remembered)
        self.assertEqual((kind, self.remembered.read_text().count("\n")), ("ppm", 1))
        age = datetime.datetime.now(datetime.timezone.utc) - datetime.datetime.fromisoformat(moment.replace("Z", "+00:00"))
        self.assertLess(abs(age.total_seconds()), 90)
        return [float(ppm), int(seconds)]

    def test_memory(self):
        """What GPS has measured is there for the next start, also if the program is killed. It is written soon, then not all the time, and at the end"""
        options = "--correct", "gps", "--correction-log", str(self.log), "--correction-memory", str(self.remembered)
        program = self.start(*options, STAND_IN_CLOCK="-0.0353 0.9")
        self.until(program, lambda text: self.remembered.exists())
        first = self.kept()
        self.assertAlmostEqual(first[0], -0.0353, delta=0.0009)
        self.assertGreaterEqual(first[1], 30)
        pulses = self.log.read_text().count("$pps")
        self.until(program, lambda text: text.count("$pps") > pulses + 25)
        self.assertEqual(self.kept(), first)
        self.until(program, lambda text: self.kept() != first)
        second = self.kept()
        self.assertGreater(second[1], first[1])
        program.kill()
        self.assertIn(f"correction of the clock: there is no value in {self.remembered} yet\n", self.rest(program)[0])
        self.assertEqual(self.kept(), second)
        errors, _, output = self.with_gps("-0.0353 0.9", 60, *options[4:])
        self.assertEqual(errors, second[:1])
        self.assertRegex(output, rf"correction of the clock: -0\.03\d\d ppm from {self.remembered}, a mean of {second[1]} s until 20\d\d-.*Z\n")
        self.assertEqual(self.gears(output), ["slow, waits for GPS", "slow, from N s of GPS"])
        self.assertGreater(self.kept()[1], 40)  # The first one had 30 s. There were more after it, and the last of them is in the file
        self.assertEqual([file.name for file in self.remembered.parent.glob("ppm*")], ["ppm"])

    def test_what_is_not_kept(self):
        """Only what GPS has measured in the slow gear. A value that somebody has said counts more than the file, but it is not measured"""
        before = sentence("ppm,-0.5,120,2026-12-29T10:03:11.250Z")
        wrong = "usrp_source: the correction of the clock was wrong: +0.9000 ppm, and GPS says +0.7000\n"
        for correct, pulses, begin, said in (("gps", 5, -0.5, ""), ("gps:0.7", 25, 0.7, ""), ("gps:0.9", 25, 0.9, wrong)):
            with self.subTest(correct=correct):
                self.remembered.write_text(before)
                self.assertEqual(self.with_gps("0.7 0.9", pulses, "--correction-memory", str(self.remembered), correct=correct, said=said)[0][0], begin)
                self.assertEqual(self.remembered.read_text(), before)

    def test_memory_that_is_damaged(self):
        """Then it begins without it, and says why"""
        good = sentence("ppm,-0.5,120,2026-12-29T10:03:11.250Z")
        for content, reason in ((b"", "it is damaged"), (good[:-4].encode(), "it is damaged"), (good.replace("0.5", "0.6").encode(), "it is damaged"),
                                (b"\0" * 60, "it is damaged"), (b"-0.5\n", "it is damaged"), (bytes(range(56, 256)), "it is damaged"),
                                (sentence("ppm,-0.5").encode(), "it is damaged"), (sentence("pps,-0.5,120,x").encode(), "it is damaged"),
                                (sentence("ppm,,120,x").encode(), "it is damaged"), (sentence("ppm,nan,120,x").encode(), "it is damaged"),
                                (sentence("ppm,-49.5,120,x").encode(), "no oscillator is wrong by -49.5 ppm"),
                                (sentence("ppm,1e99,120,x").encode(), "no oscillator is wrong by 1e99 ppm")):
            with self.subTest(content=content[:60]):
                self.remembered.write_bytes(content)
                output, problems = self.run_it("--seconds", "0.01", "--correct", "gps", "--correction-memory", str(self.remembered), STAND_IN_CLOCK="0.7 0.9")
                self.assertEqual(problems, f"usrp_source: the correction of the clock begins without {self.remembered}: {reason}\n")
                self.assertIn("correction of the clock: on, +0.0000 ppm until the GPS receiver knows more\n", output)
                self.assertEqual(self.remembered.read_bytes(), content)
        self.remembered.write_text(good)      # And so it is right
        output, _ = self.run_it("--seconds", "0.01", "--correct", "gps", "--correction-memory", str(self.remembered), STAND_IN_CLOCK="0.7 0.9")
        self.assertIn("on, -0.5000 ppm", output)

    def test_file_of_somebody_else(self):
        """What is in it stays: a log of yesterday, or the positions of a drive. Nor is it the same file as another option has, also if that is not there yet"""
        yesterday = Path(self.memory).with_name("yesterday")
        yesterday.write_text(nmea(points()[:3]))
        before = yesterday.read_bytes()
        for correct in ("gps", "gps:0.7"):
            _, problems = self.start("--correct", correct, "--correction-memory", str(yesterday), STAND_IN_CLOCK="0.7 0.9").communicate(timeout=20)
            self.assertEqual(problems, f"usrp_source: cannot keep the correction of the clock in {yesterday}: there is something else in this file\n")
        self.assertEqual(yesterday.read_bytes(), before)
        here, there = Path(self.memory).with_name("new.log"), Path(self.memory).with_name("link")
        there.symlink_to(here.parent)
        for option in ("--correction-log", "--gps"):
            for name in (here, os.path.relpath(here), here.parent / "." / "x" / ".." / here.name, there / here.name):
                with self.subTest(option=option, name=str(name)):
                    program = self.start("--correct", "gps", option, str(here), "--correction-memory", str(name), STAND_IN_CLOCK="0.7 0.9")
                    self.assertIn("needs a file of its own", program.communicate(timeout=20)[1])
                    self.assertEqual((program.returncode, here.exists()), (2, False))

    def test_memory_fails(self):
        """The samples and the correction go on. It is said once, and that at the start and not only when there is something to write"""
        folder = self.remembered.with_name("stick")
        said = f"usrp_source: the correction of the clock is not kept for the next start in {folder}/ppm: No such file or directory\n"
        self.assertEqual(self.run_it("--seconds", "0.01", "--correct", "gps", "--correction-memory", str(folder / "ppm"), STAND_IN_CLOCK="0.7 0.9 0 lost 0")[1],
                         said)
        program = self.start("--correct", "gps:0.7", "--correction-log", str(self.log), "--correction-memory", str(folder / "ppm"), STAND_IN_CLOCK="0.7 0.9")
        self.assertEqual(program.stderr.readline(), said)
        self.until(program, lambda text: text.count("$pps") > 115)      # It has tried it twice
        folder.mkdir()
        self.assertEqual(self.stop(program)[1], "")
        self.check([])
        self.assertTrue((folder / "ppm").exists())
        for path in ("/dev/null", str(folder)):    # A new file would take the place of the first one, if it is root
            self.assertIn(f"cannot keep the correction of the clock in {path}: it is no ordinary file",
                          self.start("--correct", "gps", "--correction-memory", path, STAND_IN_CLOCK="0.7 0.9").communicate(timeout=20)[1])

    def test_gps_lost(self):
        """It still goes to the last value, and stays there. And without any pulse it stays at 0"""
        program = self.start("--correct", "gps", "--correction-log", str(self.log), "--report", LINES, STAND_IN_CLOCK="0.0245 0.9 26 lost 0,27 error 3")
        self.until(program, lambda text: text.count("$change") >= 14)
        self.says(program, "no pulses from GPS")        # after 3 s
        output, problems = self.stop(program)
        self.assertEqual(problems, "")
        errors = [change.ppm for change in self.logged().changes]
        self.assertEqual((len(errors), errors[:3]), (14, [0, 0.002, 0.004]))
        self.assertAlmostEqual(errors[-1], 0.0245, delta=0.001)
        self.assertTrue(output.splitlines()[-5].endswith(f"; correction {errors[-1]:+.4f} ppm, no pulses from GPS"), output[-1000:])
        for clock in ("0.7 0.9 0.1 lost 0", "60 0.9", "-150 0.9"):  # nothing, and what no oscillator is wrong by
            with self.subTest(clock=clock):
                program = self.start("--correct", "gps", "--correction-log", str(self.log), STAND_IN_CLOCK=clock)
                time.sleep(4.5)
                output, problems = self.stop(program)
                self.assertEqual((problems, len(self.logged().changes)), ("", 1))

    def test_with_the_file_of_the_receiver(self):
        """Both threads want the same registers. The file still says how wrong the oscillator itself is"""
        sent, nmea_log = Path(self.memory).with_name("sent"), Path(self.memory).with_name("drive.nmea")
        sent.write_text(nmea(points()))
        program = self.start("--correct", "gps", "--gps", str(nmea_log), "--correction-log", str(self.log), "--report", LINES, STAND_IN_CLOCK="-0.0021 0.9",
                             STAND_IN_GPS=f"200 {sent}")
        self.until(program, lambda text: text.count("$pps") >= 50)
        self.says(program, r"; GPS: 12 satellites, oscillator -0\.00\d ppm; correction -0\.00[12]\d ppm, slow, from \d+ s of GPS\n")
        output, problems = self.stop(program)
        self.assertEqual(problems, "")
        self.check([])
        there = read_positions(nmea_log)
        self.assertGreater(len(there), 60)
        self.assertEqual(there, read_positions(sent)[:len(there)])
        self.assertAlmostEqual(clock_error(nmea_log), -0.0021e-6, delta=0.0011e-6)

    def test_lost_blocks(self):
        """The time is the number of the corrected sample, and says how many are missing"""
        block = self.BLOCK
        events = f"{3 * block} overflow {2 * block},{20 * block} jump {700 * block},{1000 * block} short 1000,{1001 * block} overflow {block}"
        for change, clock in (("", "0.5 0.9"), ("rate 0.024", "0.5 100")):  # With 100 s some samples are missing if the rate is rounded
            with self.subTest(change=change):
                self.run_it("--seconds", "0.2", "--correct", "0.5", "--correction-log", str(self.log), STAND_IN_EVENTS=events, STAND_IN_CHANGE=change,
                            STAND_IN_CLOCK=clock)
                first = self.logged().first
                self.assertGreater(first, 100 * 61440000 if change else 0)
                self.check([(3 * block, 2 * block), (20 * block, 700 * block), (1000 * block + 1000, block - 1000 + block)])

    def test_somebody_else(self):
        """Then nobody knows any more which time the samples have"""
        for event, message in (("start 0", "somebody else has switched the correction of the clock or the channelizer"),
                               ("apply 0.3", "somebody else has changed the correction of the clock"),
                               ("fifo 0", "a FIFO in the FPGA was full")):
            for error in ("0.2", "gps"):
                with self.subTest(event=event, error=error):
                    output, problems = self.run_it("--correct", error, "--correction-log", str(self.log), code=1, STAND_IN_CLOCK=f"0.2 0.9 12 {event}")
                    self.assertEqual(problems.count("usrp_source: "), 1, problems)
                    self.assertIn(message, problems)
                    self.assertIn("stand-in for UHD: stopped", output)
                    self.assertIn(message, self.logged().end)
                    with SampleRing.open(f"{self.file}-0", self.memory) as ring:
                        self.assertEqual(ring.state, FAILED)
                        self.assertGreater(ring.written, 0)

    def test_slow_registers(self):
        """An answer that takes 4 s holds up neither the samples nor the lines about them"""
        program = self.start("--correct", "0.2", "--report", LINES, "--correction-log", str(self.log), STAND_IN_CLOCK="0.2 0.9 12 hang 4000")
        while "hang at" not in program.stdout.readline():
            self.assertIsNone(program.poll())
        begin, times, seconds = time.monotonic(), [], []
        with SampleRing.open(f"{self.file}-0", self.memory) as ring:
            pulses = self.log.read_text().count("$pps")
            while time.monotonic() < begin + 1.5:
                line = program.stdout.readline()
                self.assertRegex(line, r"^\d.* s: 0 gaps .*; correction \+0\.2000 ppm\n")
                times.append(time.monotonic())
                seconds.append(float(line.partition(" s:")[0]))     # of samples, to a tenth. If this computer was busy, some lines are here at once
                self.assertGreater(ring.written, (seconds[-1] - 0.06) * ring.rate)
            self.assertLessEqual(self.log.read_text().count("$pps"), pulses + 1)  # It really did not get an answer
        self.assertLess(max(np.diff([begin, *times])), 2)       # Whoever waits for the answer waits for 4 s
        self.assertGreater(min(np.diff(seconds)), 0)
        self.until(program, lambda text: text.count("$pps") > pulses + 4)
        self.assertEqual(self.stop(program)[1], "")
        self.check([])

    def test_registers_fail(self):
        """The radio goes on with the correction that it has"""
        program = self.start("--correct", "0.2", "--correction-log", str(self.log), "--report", LINES, STAND_IN_CLOCK="0.2 0.9 12 gone 5,20 gone 1000000")
        self.lines(program)
        silent = "the correction of the clock stays as it is until the radio answers: cannot read a register of the radio: the radio does not answer"
        for message in (silent, "the radio answers again", silent):
            self.assertIn(message, program.stderr.readline())
        self.says(program, "it stays as it is", r"\+0\.2000 ppm\n", "it stays as it is")
        self.assertGreater(self.log.read_text().count("$pps"), 10)  # There were 6 before it was silent for the first time
        output, problems = self.stop(program)
        self.assertIn("cannot stop" if "cannot stop" in problems else "is still on: cannot write a register", problems)
        self.assertIn("ppm; it stays as it is: cannot read a register of the radio: the radio does not answer\n", output)
        self.assertEqual(self.logged().end, "cannot read a register of the radio: the radio does not answer")
        self.check([])

    def test_radio_refuses(self):
        """Five times one after the other, and then it takes the step after all"""
        refuse = ",".join(f"{second} refuse 0" for second in range(5, 60))
        program = self.start("--correct", "gps", "--correction-log", str(self.log), "--report", "1", STAND_IN_CLOCK=f"0.0035 0.9 {refuse}")
        self.lines(program)
        for _ in range(5):
            self.assertIn("has refused a correction of +0.0020 ppm: it is too large", program.stderr.readline())
        self.until(program, lambda text: text.count("$change") >= 3)
        output, problems = self.stop(program)
        self.assertEqual((problems, [change.ppm for change in self.logged().changes[:2]]), ("", [0, 0.002]))
        self.assertRegex(output, r"; correction \+0\.0000 ppm, fast, from \d+ s of GPS; it stays as it is: the radio refuses to change it\n")
        self.assertRegex(output, r"; correction \+0\.00[34]\d ppm, \w+, from \d+ s of GPS\n")

    def test_slow_apply(self):
        """One that needs 2 s, and one whose answer gets lost. The program waits for them, and asks for nothing else until then"""
        program = self.start("--correct", "gps", "--correction-log", str(self.log), STAND_IN_CLOCK="0.0243 0.9 8 slow 25,8 unsure 0,45 unsure 0")
        self.until(program, lambda text: text.count("$change") >= 13)
        output, problems = self.stop(program)
        self.assertEqual(problems, "usrp_source: the radio takes very long for a change of the correction of the clock\n")
        self.assertEqual(output.count("unsure at"), 2)
        self.assertEqual([change.ppm for change in self.logged().changes][:5], [0, 0.002, 0.004, 0.006, 0.008])
        self.check([])

    def test_registers_fail_for_a_short_time(self):
        """Also between an APPLY and its answer: nothing gets lost, and nothing is there twice"""
        gone = ",".join(f"{second} gone {1 + number % 2}" for number, second in enumerate(range(13, 50, 5)))
        program = self.start("--correct", "gps", "--correction-log", str(self.log), STAND_IN_CLOCK=f"0.0283 0.9 {gone}")
        self.until(program, lambda text: text.count("$change") >= 15 and text.rpartition("$change")[2].count("$pps") > 15)
        output, problems = self.stop(program)
        self.assertEqual(problems, "")
        self.assertGreater(output.count("gone at"), 5)
        self.check([])
        self.assertAlmostEqual(self.logged().changes[-1].ppm, 0.0283, delta=0.0009)

    def test_file_fails(self):
        program = self.start("--correct", "0.2", "--correction-log", "/dev/full", "--report", LINES, STAND_IN_CLOCK="0.2 0.9")
        self.assertIn("nothing more about the correction of the clock in its file: No space", program.stderr.readline())
        self.says(program, "its file has ended")
        output, problems = self.stop(program)
        self.assertEqual(problems, "")
        self.assertIn("; correction +0.2000 ppm; its file has ended: No space left on device\n", output)
        self.check([])
        output, problems = self.run_it("--correct", "0.2", "--correction-log", "/nowhere/x", code=1)
        self.assertIn("cannot write /nowhere/x: No such", problems)
        self.assertLess(output.index("correction on"), output.index("correction off"))

    def test_not_possible(self):
        """What --correct needs in the FPGA. And if something fails before the samples come, the correction is off again"""
        for error, environment, message in (("0.2", dict(STAND_IN_FPGA="uncorrected"), "has no correction of the clock of version 1, so --correct is not possible"),
                                            ("0.2", dict(STAND_IN_FPGA="none"), "has no channelizer of version 1"),
                                            ("0.2", dict(STAND_IN_FPGA="stuck"), "does not keep what was written|does not take the new settings"),
                                            ("gps", {}, "no registers for a GPS receiver"),
                                            ("gps", dict(STAND_IN_FPGA="old", STAND_IN_CLOCK="1 1"), "no registers for a GPS receiver"),
                                            ("50", dict(STAND_IN_CHANGE="rate 0.024"), "takes no step that is more than 50 ppm away from 1"),
                                            ("0.2", dict(STAND_IN_REFUSE="get_rx_stream"), "get_rx_stream was refused"),
                                            ("0.2", dict(STAND_IN_REFUSE="issue_stream_cmd"), "issue_stream_cmd was refused")):
            with self.subTest(error=error, **environment):
                output, problems = self.run_it("--correct", error, code=1, **environment)
                self.assertRegex(problems, message)
                if "correction on" in output:
                    self.assertEqual(re.findall("(?:channelizer|correction) (?:on|off)", output)[-2:], ["channelizer off", "correction off"], output)
        for options in (("--correct", "50.001"), ("--correct", "-51"), ("--correct", "nan"), ("--correct", "GPS"), ("--correct", ""), ("--correct",),
                        ("--correct", "gps:"), ("--correct", "gps:51"), ("--correct", "gps:nan"), ("--correct", "gps0.7"), ("--correct", "gps:gps:1"),
                        ("--correction-log", "x"), ("--correction-memory", "x"), ("--correct", "0.7", "--correction-memory", "x"),
                        ("--correct", "gps", "--correction-memory", "x", "--correction-log", "x")):
            with self.subTest(options=options):
                program = self.start(*options)
                self.assertIn("correct", program.communicate(timeout=20)[1])
                self.assertEqual(program.returncode, 2)
        program = subprocess.run([self.program, "--memory", self.memory, "--correct", "0.1"], capture_output=True, text=True)
        self.assertEqual((program.returncode, "--correct is only for --channelizer" in program.stderr), (2, True))

    def test_without_it(self):
        """The same samples and steps as ever, with an image that can correct the clock and with one that cannot. What a killed program has left on goes off"""
        for fpga in ("", "uncorrected", "left"):
            with self.subTest(fpga=fpga):
                output, problems = self.run_it("--seconds", "0.2", STAND_IN_FPGA=fpga)
                self.check([], 1600)
                self.assertEqual(problems, "")
                self.assertEqual([int(value, 16) for value in re.findall(r"register \d+ is (\w+)", output)], self.CHANNELIZER.steps)
                self.assertNotIn("correction on", output)
                self.assertNotRegex(output, "correction [+-]")
                self.assertEqual("correction off" in output, fpga == "left")
                self.assertLess(output.index("register 102 is"), output.index("channelizer on"))


class Registers(unittest.TestCase):
    """The registers of the stand-in are as the document of clock_correction says"""

    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.program = str(Path(folder.name) / "registers")
        subprocess.run(["g++", "-std=c++17", "-o", cls.program, FOLDER / "stand_in/registers_1_0.cpp", FOLDER / "stand_in/clock_correction_1_0.cpp"], check=True)

    def run_it(self, commands: str, clock: str = "0 0.5") -> list:
        """All that was read"""
        result = subprocess.run([self.program, clock], input=commands, stdout=subprocess.PIPE, text=True, check=True, timeout=20).stdout
        return [int(line) for line in result.splitlines() if line.isdigit()]

    @staticmethod
    def step(value: int) -> str:
        return f"write 113 {value % 2 ** 32} write 114 {value >> 32} "

    def test_limit(self):
        """What is 50 ppm away is good, and one more is not. Neither for APPLY nor for switching it on"""
        limit = ONE * 50 // 10 ** 6
        for difference, good in ((limit, True), (-limit, True), (limit + 1, False), (-limit - 1, False), (-ONE, False)):
            with self.subTest(difference=difference):
                state, = self.run_it(self.step(ONE + difference) + "write 112 1 read 113")
                self.assertEqual(state & 0xFF, 1 if good else 4)
                *states, step, cleared = self.run_it(self.step(ONE) + "write 112 1 write 96 1 " + self.step(ONE + difference) +
                                                     "write 115 1 read 113 read 113 read 114 write 117 1 read 113")
                self.assertEqual([state & 0xFF for state in states], [3, 1] if good else [5, 5])
                self.assertEqual((states[1] >> 32, step), (1, ONE + difference) if good else (0, ONE))
                self.assertEqual(cleared & 0xFF, 1)

    def test_positions(self):
        """S0 is the beginning of a block, and P0 the exact sum of all steps before it"""
        one, two = resampler_step(-31.4159), resampler_step(27.18)
        read = "read 113 read 114 read 115 read 116 read 117 "
        values = self.run_it(self.step(one) + "write 112 1 write 96 1 " + read + self.step(two) + "write 115 1 " + read * 2 + self.step(ONE) + "write 115 1 " +
                             read * 2)
        values = [values[n:n + 5] for n in range(0, len(values), 5)]
        self.assertEqual([state >> 32 for state, *_ in values], [0, 0, 1, 1, 2])
        self.assertEqual(values[0][1:], [one, 0, 17, 0])
        (_, step, first, whole, fraction), last = values[2], values[4]
        self.assertEqual((step, first % PERIOD), (two, 0))
        self.assertGreater(first, 0)
        self.assertEqual((whole << 56) + fraction, FIRST_POSITION + first * one)
        self.assertEqual((last[3] << 56) + last[4], FIRST_POSITION + first * one + (last[2] - first) * two)

    def test_refused(self):
        begin = self.step(ONE + 5) + "write 112 1 write 96 1 "
        states = self.run_it(begin + "run 1 write 112 0 read 113 write 117 1 run 0 write 112 0 read 113")
        self.assertEqual([state & 0xFF for state in states], [0x21, 0])  # not while a stream runs
        self.assertEqual((states[1] >> 16) % 2 ** 16, ((states[0] >> 16) + 1) % 2 ** 16)  # Each time it begins again
        states = self.run_it(begin + "write 115 1 write 115 1 read 113 read 113", "0 0.5")
        self.assertEqual([state & 0xFF for state in states], [0x83, 0x81])  # The first one still happens
        self.assertEqual(states[1] >> 32, 1)

    def test_in_force(self):
        """A start uses the step of the last APPLY, or that with which it was switched on, and not one that was only written. It can always be switched off"""
        begin, start = self.step(ONE + 5) + "write 112 1 read 114 ", "write 96 1 read 113 read 114 read 116 write 96 0 "
        values = self.run_it(begin + self.step(ONE + 6) + start + "write 115 1 read 113 read 114 " + self.step(0) + start + "write 115 1 write 112 0 read 113 read 114")
        self.assertEqual([value & 0xFFFFFFFF000000FF if number in (1, 4, 6, 9) else value for number, value in enumerate(values)],
                         [ONE + 5, 1, ONE + 5, 17, 1, ONE + 6, 1, ONE + 6, 17, 4, ONE])

    def test_counters(self):
        """S, N and T at the same moment, and a pulse with N and T"""
        s, n, t, number, first, clock = self.run_it(self.step(resampler_step(-40)) + "write 112 1 write 96 1 " + "read 113 " * 9 +
                                                    "write 116 1 read 118 read 119 read 120 read 123 read 121 read 122", "-40 0.5")[9:]
        self.assertLess(abs((n - 17) / Fraction(resampler_step(-40), ONE) - s), 1)
        self.assertAlmostEqual(n, 4.5 * 61.44e6 * (1 - 40e-6), delta=1)
        self.assertAlmostEqual((clock + (number >> 32) / 5 - t) / 40e6, (first - n) / 61.44e6, delta=2e-8)

    def test_time_of_the_computer(self):
        """With 0 seconds for each question the pulses come as with a real radio"""
        program = subprocess.Popen([self.program, "0 0"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        program.stdin.write("read 113 read 123 read 113 read 123\n")
        program.stdin.flush()
        before = [int(program.stdout.readline()) % 2 ** 32 for _ in range(4)][3]
        time.sleep(2.5)
        after = [int(line) % 2 ** 32 for line in program.communicate("read 113 read 123\n", timeout=20)[0].split()][1]
        self.assertGreaterEqual(after - before, 2)

    def test_without_the_correction(self):
        """Step 1 and zeros. The steps of the oscillators are used as ever"""
        self.assertEqual(self.run_it("write 96 1 read 113 read 114 read 115 read 116 read 117 write 98 5 read 98 write 99 7 read 98")[1:],
                         [ONE, 0, 0, 0, 0, 7 << 32 | 5])


if __name__ == "__main__":
    unittest.main()
