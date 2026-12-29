# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The program for the USRP, with a stand-in for UHD that sends samples, loses some, and fails"""
import os
import resource
import signal
import subprocess
import tempfile
import time
import unittest
from functools import partial
from pathlib import Path
from unittest import mock

import numpy as np

from dsp_coproc_python.channelizer_1_0 import gnss_channelizer
from dsp_coproc_python.gnss import drive_receiver_1_0
from dsp_coproc_python.gnss.front_end_1_0 import BANDS
from dsp_coproc_python.gnss.nmea_1_0 import clock_error, read_positions, sentence
from dsp_coproc_python.gnss.test_track_file_1_0 import nmea, points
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
        self.assertIn("1.000000 MSPS around 1582.500000 MHz, sc8 over USB, gain 50.0 dB, 4080 samples in a packet\n", output)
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
        for name in ("make", "set_clock_source", "set_rx_rate", "get_rx_rate", "set_rx_freq", "get_rx_freq", "set_rx_antenna", "set_rx_bandwidth",
                     "set_rx_agc", "set_rx_gain", "get_rx_gain", "get_rx_stream", "issue_stream_cmd"):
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
                program = self.start("--gps", str(name), "--report", "1000", STAND_IN_GPS=f"200 {sent}", **environment)
                self.assertRegex(program.stderr.readline(), f"^usrp_source: (nothing more from the GPS receiver|GPS): {message}")
                with SampleRing.open(self.file, self.memory) as ring:
                    ring.wait(ring.written + 1, 20)
                self.assertIsNone(program.poll())
                program.send_signal(signal.SIGTERM)
                output, more = program.communicate(timeout=20)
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
    test_the_radio_fails = test_refused_settings = test_options = test_stopped = None
    test_gps_without_a_position = test_gps_fails = None

    def start(self, *options, **environment) -> subprocess.Popen:
        command = [self.program, "--channelizer", "--ring", self.file, "--memory", self.memory, "--bytes", str(1 << 24), *options]
        program = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=os.environ | environment)
        self.addCleanup(program.communicate)
        self.addCleanup(program.kill)
        return program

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
        self.assertIn("61.440000 MSPS around 1582.500000 MHz, three bands of it, sc8 over USB, gain 50.0 dB, 3840 samples in a packet\n", output)
        self.assertRegex(output, "0.1 s: 0 gaps with 0 samples, .* levels -4.. dB -4.. dB .too large!. -4.. dB\n")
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



if __name__ == "__main__":
    unittest.main()
