# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The control socket of the program for the USRP: settings that change while samples come. The radio is the stand-in for UHD"""
import datetime
import fcntl
import os
import re
import select
import shutil
import signal
import socket
import stat
import struct
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path

import numpy as np

from dsp_coproc_python.channelizer_1_0 import gnss_channelizer
from dsp_coproc_python.clock_log_1_0 import FIRST_POSITION, PERIOD, oscillator_step, read_logs, resampler_step
from dsp_coproc_python.gnss.front_end_1_0 import BANDS
from dsp_coproc_python.gnss.test_track_file_1_0 import nmea, points
from dsp_coproc_python.sample_ring_1_0 import ENDED, FAILED, RUNS, SampleRing

FOLDER = Path(__file__).resolve().parent
CHANNELIZER = gnss_channelizer()
CENTERS = [round(band.center) for band in BANDS]
KEYS = ["mode", "center", "rate", "gain", "least_gain", "most_gain", "least_center", "most_center", "bits", "antenna",
        "band0", "band1", "band2", "correct", "correct_there", "power_saving", "power_saving_there",
        "connector", "connectors", "bands_on_b_there", "number", "busy"]
PATIENCE = 60       # seconds. Only a program that hangs needs them


def samples(first: int, count: int) -> np.ndarray:
    """Of the stand-in. Each stream begins with sample 0 again"""
    return ((np.arange(first, first + count, dtype=np.uint64) * 2654435761 % (1 << 32)).astype(np.uint32) | 1).view(np.int16).reshape(-1, 2)


class Client:
    def __init__(self, path: Path):
        self.socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.socket.settimeout(PATIENCE)
        try:
            self.socket.connect(str(path))
        except OSError:
            self.socket.close()
            raise
        self.lines = self.socket.makefile("r", encoding="utf-8", newline="\n")

    def send(self, *lines: str) -> None:
        self.socket.sendall("".join(line + "\n" for line in lines).encode())

    def hear(self) -> str:
        """The next answer, or nothing if there will be no more"""
        try:
            return self.lines.readline()[:-1]
        except ConnectionResetError:
            return ""

    def ask(self, line: str) -> str:
        self.send(line)
        return self.hear()

    def state(self, line: str = "state") -> dict:
        answer = self.ask(line)
        if not answer.startswith("ok "):
            raise AssertionError(f"{line}: {answer}")
        return dict(word.split("=") for word in answer.split()[1:])

    def close(self) -> None:
        self.lines.close()
        self.socket.close()


class Program(unittest.TestCase):
    """What the tests below need. It has none itself"""
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        subprocess.run(["make", "-s", "-C", str(FOLDER), f"BUILD={folder.name}", "UHD=stand_in"], check=True)
        cls.program = str(Path(folder.name) / "usrp_source")

    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir="/dev/shm")
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.ring, self.memory, self.path = self.folder / "ring", self.folder / "memory", self.folder / "control"
        self.hold = self.folder / "hold"        # For STAND_IN_SLOW: something takes as long as this file is there

    def start(self, *options, bands: bool = True, stderr=subprocess.PIPE, **environment) -> subprocess.Popen:
        command = [self.program, "--ring", str(self.ring), "--memory", str(self.memory), "--bytes", str(1 << 24), "--control", str(self.path),
                   "--report", "1e6", *(["--channelizer"] if bands else []), *options]
        program = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=stderr, text=True, env=os.environ | environment)
        self.addCleanup(program.communicate)
        self.addCleanup(program.kill)
        return program

    def client(self, program: subprocess.Popen) -> Client:
        """As soon as the program listens. It answers when its first rings are there"""
        end = time.monotonic() + PATIENCE
        while True:
            if program.poll() is not None:
                self.fail(program.communicate())
            try:
                result = Client(self.path)
                break
            except (FileNotFoundError, ConnectionRefusedError):
                self.assertLess(time.monotonic(), end)
                time.sleep(0.005)
        self.addCleanup(result.close)
        result.state()
        return result

    def stop(self, program: subprocess.Popen, code: int = 0, problems: str = "", said: str = "") -> str:
        """What it said. A real radio would not say it, but give wrong samples, if something was done too early"""
        program.send_signal(signal.SIGTERM)
        return self.finish(program, code, problems, said)

    def finish(self, program: subprocess.Popen, code: int = 0, problems: str = "", said: str = "") -> str:
        """problems: a part of what is on stderr, if a change was refused. Only then the radio was opened again. said: what hear() has read before"""
        output, errors = program.communicate(timeout=PATIENCE)
        return self.check_end(program, said + output, errors, code, problems)

    def check_end(self, program: subprocess.Popen, output: str, errors: str, code: int, problems: str) -> str:
        self.assertEqual(program.returncode, code, output + errors)
        (self.assertIn if problems else self.assertEqual)(problems, errors)
        self.assertNotIn("too early", output)
        self.assertNotIn("the samples wait for a register", output)
        self.assertIn("stand-in for UHD: closed", output)
        self.assertEqual(output.count("master_clock_rate"), 2 if problems else 1)
        self.assertFalse(self.path.exists())
        return output

    def hear(self, program: subprocess.Popen, words: str) -> str:
        """What it says until a line has these words, together with that line"""
        said, end = "", time.monotonic() + PATIENCE
        while words not in (line := program.stdout.readline()):
            said += line
            self.assertIsNone(program.poll())
            self.assertLess(time.monotonic(), end, f"no line with {words}")
        return said + line

    def open(self, name: str) -> SampleRing:
        ring = SampleRing.open(str(self.folder / name), str(self.memory))
        self.addCleanup(ring.close)
        return ring

    def inodes(self) -> list:
        return [file.stat().st_ino for file in sorted(self.folder.glob("ring*"))]

    def check_bands(self, centers: list, state: int = ENDED) -> None:
        """All that is in the three rings of a program that has ended is right, up to the last block, and begins with the first sample of a stream"""
        rings = [self.open(f"ring-{n}") for n in range(3)]
        whole = rings[0].written // CHANNELIZER.counts[0]
        first = max(0, *(-(-(ring.written - ring.capacity) // count) for ring, count in zip(rings, CHANNELIZER.counts)))
        self.assertGreater(whole, first)
        stream, offset = samples(first * CHANNELIZER.samples, (whole - first) * CHANNELIZER.samples).reshape(whole - first, CHANNELIZER.samples, 2), 0
        for ring, count, center in zip(rings, CHANNELIZER.counts, centers):
            self.assertEqual((ring.written, ring.state, ring.begin, round(ring.center), ring.gaps()), (whole * count, state, 0, center, []))
            got = np.concatenate([ring.read(n, min(ring.repeat, whole * count - n)) for n in range(first * count, whole * count, ring.repeat)]).reshape(-1, 2)
            np.testing.assert_array_equal(got, stream[:, offset:offset + count].reshape(-1, 2))
            offset += count

    def check_wide(self, center: float) -> None:
        ring = self.open("ring")
        self.assertEqual((ring.state, ring.center, ring.gaps()), (ENDED, center, []))
        self.assertGreater(ring.written, 0)
        first = max(0, ring.written - ring.capacity + ring.repeat)
        for start in range(first, ring.written, ring.repeat):
            count = min(ring.repeat, ring.written - start)
            np.testing.assert_array_equal(ring.read(start, count).reshape(-1, 2), samples(start, count))

    def steps(self, output: str) -> list:
        """What the oscillators of the bands were set to, for each time, as MHz from the center of the radio"""
        found = [int(step, 16) for step in re.findall("register (?:98|100|102) is ([0-9a-f]+)", output)]
        return [[round(-(step - (step >> 47 << 48)) / 2 ** 48 * 61.44, 6) for step in found[n:n + 3]] for n in range(0, len(found), 3)]


class Control(Program):
    # ------------------------------------------------------------ what it can do

    def test_state(self):
        program = self.start("--gain", "42")
        client = self.client(program)
        state = client.state()
        self.assertEqual(list(state), KEYS)
        self.assertEqual(state, dict(zip(KEYS, map(str, ("bands", 1582500000, 61440000, 42, 0, 76, 50000000, 6000000000, 8, "RX2", *CENTERS, "off", 1, "off", 1,
                                                               "A-RX2", "A-TXRX,A-RX2,B-RX2,B-TXRX", 1, 1, 0)))))
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertTrue(stat.S_ISSOCK(self.path.stat().st_mode))
        self.assertEqual(client.state(), state)
        self.assertNotIn("stopped", self.stop(program).split("s: 0 gaps")[0])
        self.assertEqual(client.hear(), "")

    def test_center(self):
        """The bands move with it. Who has the old rings finds out that they are over, and that new samples come into their memory"""
        program = self.start()
        client = self.client(program)
        old = [self.open(f"ring-{n}") for n in range(3)]
        old[0].wait(100000, PATIENCE)
        inodes = self.inodes()
        state = client.state("set center=2.44e9")
        centers = [center - 1582500000 + 2440000000 for center in CENTERS]
        self.assertEqual((state["center"], state["number"], state["busy"]), ("2440000000", "2", "0"))
        self.assertEqual([int(state[f"band{n}"]) for n in range(3)], centers)
        for ring, before, now, number in zip(old, inodes, self.inodes(), range(3)):
            self.assertEqual(ring.state, ENDED)
            self.assertFalse(ring.intact(ring.written - 1))
            self.assertNotEqual(before, now)
            new = self.open(f"ring-{number}")       # The samples flow already
            self.assertGreater(new.written, 0)
            self.assertEqual(new.state, RUNS)
        output = self.stop(program)
        self.check_bands(centers)
        self.assertEqual(self.steps(output), [[-7.08, -21.402, 19.21875]] * 2)
        self.assertEqual(output.count("channelizer off"), 1)
        self.assertEqual(output.count("channelizer on"), 2)
        self.assertIn("new settings, rings number 2: the bands are at 2432.920000, 2418.598000 and 2459.218750 MHz\n", output)

    def test_bands(self):
        """One alone, all with the center, and one with the center while the others follow it"""
        program = self.start()
        client = self.client(program)
        state = client.state("set band1=1570000000")
        self.assertEqual([state[key] for key in ("center", "band0", "band1", "band2")], ["1582500000", "1575420000", "1570000000", "1601718750"])
        state = client.state("set band0=100e6 band2=90e6 center=1e8 band1=128160000 gain=20")
        self.assertEqual([state[key] for key in ("center", "band0", "band1", "band2", "gain")], ["100000000", "100000000", "128160000", "90000000", "20"])
        state = client.state("set center=200000000 band0=223040000")
        self.assertEqual([state[key] for key in ("center", "band0", "band1", "band2", "number")], ["200000000", "223040000", "228160000", "190000000", "4"])
        self.assertEqual(self.steps(self.stop(program)), [[-7.08, -21.402, 19.21875], [-7.08, -12.5, 19.21875], [0, 28.16, -10], [23.04, 28.16, -10]])
        self.check_bands([223040000, 228160000, 190000000])

    def test_gain(self):
        """The samples go on for that. The radio has only whole dB"""
        program = self.start()
        client = self.client(program)
        inodes, ring = self.inodes(), self.open("ring-0")
        state = client.state("set gain=33.4")
        self.assertEqual((state["gain"], state["number"]), ("33", "1"))
        self.assertEqual(client.state()["gain"], "33")
        ring.wait(ring.written + 100000, PATIENCE)
        self.assertEqual((ring.state, self.inodes()), (RUNS, inodes))
        self.assertEqual(client.state("set center=100e6")["gain"], "33")    # It stays
        output = self.stop(program)
        self.assertIn("\ngain 33.0 dB\n", output)
        self.assertIn("around 100.000000 MHz from A-RX2, three bands of it, sc8 over USB, gain 33.0 dB", output)

    def test_nothing_new(self):
        """Then nobody loses samples for it. Without the channelizer, that is also so for the bands"""
        program = self.start()
        client = self.client(program)
        inodes = self.inodes()
        line = f"set mode=bands center=1582500000 band0={CENTERS[0]} band1={CENTERS[1]} band2={CENTERS[2]} gain=50"
        self.assertEqual((client.state(line)["number"], self.inodes()), ("1", inodes))
        self.assertEqual(client.state("set mode=wide")["number"], "2")
        inodes = self.inodes()
        state = client.state("set band2=1590e6")
        self.assertEqual((state["band2"], state["number"], self.inodes()), ("1590000000", "2", inodes))
        self.assertEqual([client.state("set mode=bands")[key] for key in ("band0", "band2", "number")], [str(CENTERS[0]), "1590000000", "3"])
        self.assertEqual(self.steps(self.stop(program))[-1], [-7.08, -21.402, 7.5])
        self.check_bands([*CENTERS[:2], 1590000000])

    def test_mode(self):
        program = self.start("--format", "sc16")
        client = self.client(program)
        state = client.state("set mode=wide center=2.4e9")
        self.assertEqual((state["mode"], state["center"], state["band0"]), ("wide", "2400000000", str(CENTERS[0] + 2400000000 - 1582500000)))
        self.assertEqual([self.open(f"ring-{n}").state for n in range(3)], [ENDED] * 3)
        wide = self.open("ring")
        self.assertEqual((wide.rate, wide.center, wide.bits, wide.state), (61.44e6, 2.4e9, 16, RUNS))
        wide.wait(wide.capacity + 1, PATIENCE)
        self.assertEqual(client.state("set mode=bands center=1582.5e6")["mode"], "bands")
        self.assertEqual(wide.state, ENDED)
        self.assertEqual(client.state("set mode=wide")["number"], "4")
        output = self.stop(program)
        self.check_wide(1582.5e6)
        self.assertEqual(re.findall(r"stand-in for UHD: (channelizer o\w+|sc16 to sc16, .*|streams|stopped)\n", output), [
            "channelizer on", "sc16 to sc16, spp=3840", "streams", "stopped", "channelizer off", "sc16 to sc16, ", "streams", "stopped",
            "channelizer on", "sc16 to sc16, spp=3840", "streams", "stopped", "channelizer off", "sc16 to sc16, ", "streams", "stopped"])

    def test_begin_with_the_wide_stream(self):
        program = self.start(bands=False)
        client = self.client(program)
        self.assertEqual([client.state()[key] for key in ("mode", "band0", "band1", "band2")], ["wide", *map(str, CENTERS)])
        self.assertEqual(client.state("set mode=bands")["mode"], "bands")
        self.assertIn("spp=4080", self.stop(program))
        self.check_bands(CENTERS)

    def test_other_rate(self):
        """The bands are only for one rate"""
        program = self.start("--rate", "1e6", bands=False)
        client = self.client(program)
        self.assertEqual(client.ask("set mode=bands"), "error the mode bands is only for --rate 61.44e6")
        self.assertEqual(client.state("set center=1e9")["rate"], "1000000")
        self.stop(program)
        self.check_wide(1e9)

    def test_seconds_go_on(self):
        """--seconds and the lines count all samples, also those of the rings that have ended"""
        for seconds in (500, 2000, 8000):   # The stand-in is much faster than a radio, and this test may be too late on a busy computer
            program = self.start("--rate", "1e6", "--seconds", str(seconds), "--report", str(seconds / 25), bands=False)
            try:
                client = self.client(program)
                time.sleep(0.02)
                client.state("set center=1e9")
                self.assertEqual(client.state("set center=2e9")["number"], "3")
                break
            except (AssertionError, OSError):
                if program.wait(PATIENCE) or seconds == 8000:
                    raise
        lines = [float(line) for line in re.findall(r"^([\d.]+) s: 0 gaps", self.finish(program), re.MULTILINE)]
        self.assertEqual(lines, sorted(lines))
        self.assertGreater(len(lines), 20)
        self.assertLess(max(np.diff(lines)), seconds / 25 + 1)
        self.assertAlmostEqual(lines[-1], seconds, delta=0.1)
        self.assertLess(self.open("ring").written, (seconds - 0.001) * 1e6)

    def test_file_of_the_receiver(self):
        """--gps goes on over all changes"""
        sent, log = self.folder / "sent", self.folder / "drive.nmea"
        drive = nmea(points(rate=2)[:80])
        sent.write_text(drive)
        program = self.start("--gps", str(log), STAND_IN_GPS=f"100 {sent}")
        client = self.client(program)
        end = time.monotonic() + PATIENCE
        while drive.splitlines()[-1] not in log.read_text():
            self.assertLess(time.monotonic(), end)
            client.state(f"set center={1e9 + 1e6 * (int(client.state()['number']) % 2):.0f} mode={'bands' if int(client.state()['number']) % 3 else 'wide'}")
        self.assertGreater(int(client.state()["number"]), 5)
        self.stop(program)
        self.assertEqual("".join(line for line in log.read_text().splitlines(True) if not line.startswith("$PDSPC")), drive)

    # ------------------------------------------------------------ what it refuses

    def test_refused_lines(self):
        """Each has one line as an answer, and nothing has changed"""
        program = self.start()
        client = self.client(program)
        before, inodes = client.state(), self.inodes()
        for line, message in (("set center=49999999", "from 50000000 to 6000000000 Hz, and not at 49999999"), ("set center=7e9", "and not at 7000000000"),
                              ("set gain=-1", "from 0 to 76 dB, and not -1"), ("set gain=76.5", "and not 76.5"),
                              ("set band0=1605540001", "band0 at 1605540001 Hz is not inside the wide stream: it can be up to 23040000 Hz from the center"),
                              ("set band1=1554339999", "up to 28160000 Hz"), ("set band2=1608100001", "up to 25600000 Hz"),
                              ("set center=1590e6 band0=1566959999", "center of the radio at 1590000000 Hz"),
                              ("set gain=20 center=1", "and not at 1"), ("set gain=20 mode=narrow", "bands or wide, and not narrow"),
                              ("set", "nothing to set"), ("set ", "nothing to set"), ("set gain", "is no number for gain"),
                              ("set gain=", "is no number for gain"),
                              ("set gain=1x", "1x is no number for gain"), ("set center=nan", "nan is no number"), ("set center=0x5E000000", "is no number"),
                              ("set center=1e999", "is no number"), ("set gain=10 gain=20", "gain is there more than once"),
                              ("set band3=1e9", "band3 cannot be set"), ("set ppm=1", "that is off. correct=gps or correct=fixed in the same line switches it on"),
                              ("set rate=1e6", "rate cannot be set"), ("set =5", "cannot be set"), ("setgain=5", "neither state nor set"),
                              ("", "neither state nor set"),
                              ("STATE", "neither state nor set"), ("state please", "neither state nor set"), ("set \x00\x1b[2J\u00e4=1", "cannot be set")):
            with self.subTest(line=line):
                answer = client.ask(line)
                self.assertRegex(answer, "^error ")
                self.assertIn(message, answer)
                self.assertTrue(answer.isprintable())
        self.assertEqual((client.state(), self.inodes()), (before, inodes))
        self.assertEqual(self.stop(program).count("streams"), 1)

    def test_radio_refuses(self):
        """Then it is opened again and gets the old settings, and the samples come as before"""
        for environment, message in ((dict(STAND_IN_REFUSE="set_rx_freq 2 2"), "cannot set the frequency: set_rx_freq was refused"),
                                     (dict(STAND_IN_REFUSE="set_rx_gain 2 2"), "set_rx_gain was refused"),
                                     (dict(STAND_IN_REFUSE="get_rx_stream 2 2"), "get_rx_stream was refused"),
                                     (dict(STAND_IN_REFUSE="set_rx_rate 2 2"), "set_rx_rate was refused"),
                                     (dict(STAND_IN_REFUSE="issue_stream_cmd 2 2"), "cannot stop the stream"),
                                     (dict(STAND_IN_REFUSE="issue_stream_cmd 3 3"), "cannot start the stream"),
                                     (dict(STAND_IN_REFUSE="poke32 9 9"), "cannot write a register of the radio"),
                                     (dict(STAND_IN_REFUSE="poke32 12 12"), "cannot write a register of the radio"),
                                     (dict(STAND_IN_EVENTS=";0 timeout 0"), "the radio sends nothing"),
                                     (dict(STAND_IN_EVENTS=";0 notime 0"), "the samples have no time")):
            with self.subTest(**environment):
                program = self.start(**environment)
                client = self.client(program)
                before = client.state()
                answer = client.ask("set center=1e9 band1=990000000 gain=10")
                self.assertRegex(answer, "^error ")
                self.assertIn(message, answer)
                after = client.state()
                self.assertGreater(int(after.pop("number")), int(before.pop("number")))
                self.assertEqual(after, before)
                ring = self.open("ring-0")
                ring.wait(ring.written + 10000, PATIENCE)
                self.assertEqual(client.state("set band1=1572500000")["band1"], "1572500000")   # and the next change works
                self.assertIn("new settings refused", self.stop(program, problems=message))
                self.check_bands([CENTERS[0], 1572500000, CENTERS[2]])

    def test_receiver_after_a_refusal(self):
        """Its counters begin at 0 when the radio is opened again. The file goes on, and nothing in it is wrong for that"""
        sent, log = self.folder / "sent", self.folder / "drive.nmea"
        drive = nmea(points(rate=2)[:200])
        sent.write_text(drive)
        program = self.start("--gps", str(log), STAND_IN_GPS=f"100 {sent}", STAND_IN_REFUSE="set_rx_freq 2 2")
        client = self.client(program)
        until = time.monotonic() + PATIENCE
        while log.read_text().count("$PDSPC") < 3:
            self.assertLess(time.monotonic(), until)
            time.sleep(0.01)
        self.assertRegex(client.ask("set center=1e9"), "^error ")
        before = log.read_text().count("$PDSPC")
        while drive.splitlines()[-1] not in log.read_text():
            self.assertLess(time.monotonic(), until)
            time.sleep(0.01)
        self.stop(program, problems="set_rx_freq was refused")
        own = [line for line in log.read_text().splitlines() if line.startswith("$PDSPC")]
        self.assertGreater(len(own), before + 1)
        self.assertTrue(all(",0.7000,10*" in line for line in own), own)
        self.assertLessEqual({line for line in log.read_text().splitlines()} - set(own), set(drive.splitlines()))

    def test_folder_that_has_gone(self):
        """The file of --gps is still open then, also after a refusal. So this is no reason to end"""
        (self.folder / "stick").mkdir()
        (self.folder / "sent").write_text(nmea(points()))
        program = self.start("--gps", str(self.folder / "stick/drive.nmea"), STAND_IN_GPS=f"100 {self.folder / 'sent'}", STAND_IN_REFUSE="set_rx_freq 2 2")
        client = self.client(program)
        shutil.rmtree(self.folder / "stick")
        self.assertRegex(client.ask("set center=1e9"), "^error cannot set the frequency")
        self.assertEqual(client.state("set center=1.5e9")["number"], "3")
        self.stop(program, problems="set_rx_freq was refused")

    def test_gain_refused(self):
        program = self.start(STAND_IN_REFUSE="set_rx_gain 2 2")
        client = self.client(program)
        self.assertEqual(client.ask("set gain=20"), "error cannot set the gain: set_rx_gain was refused")
        self.assertEqual([client.state()[key] for key in ("gain", "number")], ["50", "1"])
        self.assertEqual(client.state("set gain=20")["gain"], "20")
        self.stop(program)

    def test_no_channelizer(self):
        """An FPGA without one: the wide stream goes on"""
        program = self.start(bands=False, STAND_IN_FPGA="none")
        client = self.client(program)
        self.assertIn("the FPGA of this radio has no channelizer of version 1", client.ask("set mode=bands"))
        self.assertEqual(client.state()["mode"], "wide")
        self.stop(program, problems="no channelizer")
        self.check_wide(1582.5e6)

    def test_radio_refuses_all(self):
        """Then the program ends as when the radio fails at any other time, and whoever asked hears it"""
        for environment, message in ((dict(STAND_IN_REFUSE="set_rx_freq 2 9"), "cannot set the frequency"),
                                     (dict(STAND_IN_EVENTS=";0 timeout 0;0 timeout 0"), "sends nothing any more")):
            with self.subTest(**environment):
                program = self.start(**environment)
                client = self.client(program)
                self.assertEqual(client.ask("set center=1e9"), "error the program with the radio ends")
                self.finish(program, 1, message)
                self.assertIn(FAILED, [self.open(f"ring-{n}").state for n in range(3)])

    # ------------------------------------------------------------ while a change is on its way

    def test_others_do_not_wait(self):
        """For one that changes something, or says nothing, or does not read, or has gone"""
        self.hold.touch()
        program = self.start(STAND_IN_SLOW=f"set_rx_freq {self.hold}")
        silent, deaf, first, second, gone = (self.client(program) for _ in range(5))
        self.assertEqual(second.state()["busy"], "0")
        silent.socket.sendall(b"sta")
        deaf.socket.settimeout(0.5)
        with self.assertRaises(TimeoutError):   # It gets no more answers, and then nobody takes its lines
            while True:
                deaf.socket.sendall(b"state\n" * 1000)
        begin = time.monotonic()
        first.send("set center=1e9", "state")
        while (state := second.state())["busy"] == "0":
            self.assertLess(time.monotonic(), begin + PATIENCE)
        self.assertEqual((state["center"], state["number"]), ("1582500000", "1"))   # what still counts
        gone.send("set center=3e9", "state")
        second.send("set gain=100")     # waits, and is refused then
        self.assertEqual(select.select([first.socket, second.socket], [], [], 0.5)[0], [])
        self.hold.unlink()
        self.assertRegex(second.hear(), "^error ")
        self.assertEqual([word for word in first.hear().split() if word.startswith(("center", "number", "busy"))], ["center=1000000000", "number=2", "busy=0"])
        self.assertIn("center=", first.hear())
        gone.close()
        state = second.state("set gain=30")     # Also a change of one that has gone counts
        self.assertEqual((state["center"], state["number"], state["gain"]), ("3000000000", "3", "30"))
        silent.send("te")
        self.assertIn("number=3", silent.hear())
        self.stop(program)

    def test_one_after_the_other(self):
        """Lines that come in one go, and changes right after each other, also of several clients at once"""
        program = self.start()
        clients = [self.client(program) for _ in range(4)]
        for n, client in enumerate(clients):
            client.send(*(f"set center={1000000000 + 1000 * (10 * n + k)}" for k in range(5)), "state")
        answers = [[client.hear() for _ in range(6)] for client in clients]
        for n, several in enumerate(answers):
            centers = [int(re.search(r" center=(\d+)", answer)[1]) for answer in several]
            self.assertEqual(centers[:5], [1000000000 + 1000 * (10 * n + k) for k in range(5)])
        numbers = [int(re.search(r"number=(\d+)", answer)[1]) for several in answers for answer in several[:5]]
        self.assertEqual(sorted(numbers), list(range(2, 22)))
        last = clients[0].state()
        self.assertEqual(self.stop(program).count("stopped"), 21)
        self.check_bands([int(last[f"band{n}"]) for n in range(3)])

    def test_stopped_while_it_changes(self):
        for name in ("set_rx_freq", "get_rx_stream", "issue_stream_cmd"):
            with self.subTest(name=name):
                self.hold.touch()
                program = self.start(STAND_IN_SLOW=f"{name} {self.hold}")
                client, other = self.client(program), self.client(program)
                client.state()
                client.send("set center=1e9")
                said = self.hear(program, "takes long")
                other.send("set center=2e9")
                self.client(program)        # It gets an answer, so the program has the line of the other one too
                program.send_signal(signal.SIGTERM)
                self.hold.unlink()
                self.assertEqual([client.hear(), other.hear()], ["error the program with the radio ends"] * 2)
                output, problems = program.communicate(timeout=PATIENCE)
                self.assertEqual((program.returncode, problems, self.path.exists()), (0, "", False))
                self.assertNotIn("too early", said + output)
                self.assertEqual([self.open(f"ring-{n}").state for n in range(3)], [ENDED] * 3)

    # ------------------------------------------------------------ the lines

    def test_lines(self):
        program = self.start()
        client = self.client(program)
        for byte in b"state\r\n":
            client.socket.sendall(bytes([byte]))
        self.assertRegex(client.hear(), "^ok ")
        client.send("state", "set gain=20", "nonsense", "state")
        self.assertEqual([client.hear().split()[0] for _ in range(4)], ["ok", "ok", "error", "ok"])
        self.assertRegex(client.ask("state" + " " * 994), "^error this is")     # 1000 bytes with the end
        client.socket.sendall(b"x" * 1000)
        self.assertEqual([client.hear(), client.hear()], ["error a line has at most 1000 bytes", ""])
        once = self.client(program)     # as with "echo state | nc"
        once.send("state")
        once.socket.shutdown(socket.SHUT_WR)
        self.assertRegex(once.hear(), "^ok ")
        self.assertEqual(once.hear(), "")
        half = self.client(program)
        half.socket.sendall(b"set gain=1")
        half.close()
        change = self.client(program)
        change.send("set center=1e9")
        change.socket.shutdown(socket.SHUT_WR)
        self.assertRegex(change.hear(), "^ok .* gain=20 .* number=2 ")
        self.stop(program)

    def test_many_clients(self):
        """The newest one always gets an answer, and one that waits for its change is not thrown out"""
        self.hold.touch()
        program = self.start(STAND_IN_SLOW=f"set_rx_freq {self.hold}")
        changes = self.client(program)
        changes.state()
        changes.send("set center=1e9")
        clients = [self.client(program) for _ in range(50)]
        self.assertRegex(clients[-1].ask("state"), "^ok .* busy=1$")
        self.hold.unlink()
        self.assertRegex(changes.hear(), "^ok ")
        self.assertEqual(clients[0].hear(), "")
        self.stop(program)

    def test_idle(self):
        """A client that has gone while its change is on its way costs no time of the processor"""
        self.hold.touch()
        program = self.start("--rate", "1e6", bands=False, STAND_IN_SLOW=f"set_rx_freq {self.hold}")
        first, second = self.client(program), self.client(program)
        first.state()
        first.send("set center=1e9")
        while second.state()["busy"] == "0":
            pass
        first.close()

        def used() -> float:
            fields = Path(f"/proc/{program.pid}/stat").read_text().rsplit(")", 1)[1].split()
            return (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK")
        before = used()
        time.sleep(0.7)     # Everything sleeps now
        self.assertLess(used() - before, 0.2)
        self.hold.unlink()
        self.assertEqual(second.state("set gain=10")["center"], "1000000000")
        self.stop(program)

    # ------------------------------------------------------------ the file

    def refuse_to_start(self, message: str, *options, bands: bool = True, code: int = 1) -> None:
        program = self.start(*options, bands=bands)
        output, problems = program.communicate(timeout=PATIENCE)
        self.assertEqual(program.returncode, code, output)
        self.assertIn(message, problems)

    def test_file(self):
        program = self.start()
        self.client(program).state()
        self.refuse_to_start(f"another program has the control socket {self.path}")
        self.assertEqual(self.client(program).state()["number"], "1")       # This one still has it
        program.kill()
        program.wait(PATIENCE)
        self.assertTrue(self.path.exists())
        program = self.start()      # in the place of the dead one
        self.assertEqual(self.client(program).state()["number"], "1")
        self.path.unlink()
        self.path.write_text("mine")    # Somebody else has put something there in the meantime
        program.send_signal(signal.SIGTERM)
        self.assertEqual((program.wait(PATIENCE), self.path.read_text()), (0, "mine"))
        self.refuse_to_start("is there already, and is no socket")
        self.assertEqual(self.path.read_text(), "mine")

    def test_not_possible(self):
        self.refuse_to_start("--control does not go together with --cached", "--cached", bands=False, code=2)
        self.refuse_to_start("the name of the control socket is too long", "--control", "/dev/shm/" + "x" * 100)
        self.refuse_to_start("cannot make the control socket /nowhere/x: No such file", "--control", "/nowhere/x")

    def test_without_it(self):
        """Nothing is different then"""
        self.path = self.folder / "other"
        program = subprocess.run([self.program, "--ring", str(self.ring), "--memory", str(self.memory), "--bytes", str(1 << 20), "--seconds", "0.1"],
                                 stdout=subprocess.PIPE, text=True, check=True, timeout=PATIENCE)
        self.assertNotIn("enable_user_regs", program.stdout)
        self.assertEqual(sorted(file.name for file in self.folder.iterdir()), ["memory", "ring"])

    def test_random_lines(self):
        """From several clients at the same time. The program lives, and its answers fit its lines"""
        program = self.start()
        generator = np.random.default_rng(5)
        parts = [b"state", b"set", b" ", b"=", b"\n", b"\n", b"\n", b"center", b"gain", b"1e9", b"20", b"mode", b"wide", b"bands", b"band0",
                 b"\xff\xfe", b"\0", b"\r"]
        self.client(program).state()

        def talk(sent: bytes) -> None:
            client = Client(self.path)
            client.socket.sendall(sent)
            client.socket.shutdown(socket.SHUT_WR)
            answers.append((sent.count(b"\n"), client.lines.read().split("\n")[:-1]))
            client.close()
        answers = []
        threads = [threading.Thread(target=talk, args=(b"".join(parts[k] for k in generator.integers(0, len(parts), 300)),)) for _ in range(12)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(PATIENCE)
        self.assertEqual(len(answers), 12)
        for lines, said in answers:
            self.assertEqual(len(said), lines)
            self.assertTrue(all(answer.startswith(("ok ", "error ")) for answer in said))
        self.stop(program)


class WithLog(Program):
    """What the tests of the correction need, here and in test_switched_correction_1_0.py. It has none itself"""
    ON = ["channelizer off", "correction on", "channelizer on", "streams", "stopped", "channelizer off", "correction off"]

    def setUp(self):
        super().setUp()
        self.log = self.folder / "clock.log"

    def until(self, done) -> None:
        """Until something is in the log. If its file was gone, a thread of the program makes it again, and nobody waits for that"""
        end = time.monotonic() + PATIENCE
        while not (self.log.exists() and done(self.log.read_text())):
            self.assertLess(time.monotonic(), end)
            time.sleep(0.01)

    def events(self, output: str) -> list:
        """In their order"""
        return re.findall(r"stand-in for UHD: (channelizer o\w+|correction o\w+|streams|stopped|closed)\n", output)

    def check_log(self, output: str, centers: list) -> list:
        """One run for each start, with the center of the radio and those of its bands. Each has ended because the program wanted that, and its numbers
        fit each other, the settings and what is in the registers"""
        logs = read_logs(self.log)
        self.assertEqual([(log.center, list(log.bands), log.end) for log in logs], [(center, bands, "stopped") for center, bands in centers])
        self.assertTrue(all(0 < (b.start - a.start) % 65536 < 4 for a, b in zip(logs, logs[1:])), "each is another start")
        for log in logs:
            self.assertEqual(log.changes[0][:2], (0, FIRST_POSITION))
            self.assertEqual([change.step for change in log.changes], [resampler_step(change.ppm) for change in log.changes])
            self.assertEqual((log.first or 0) % PERIOD, 0)
        self.assertTrue(all(a.begun < b.begun for a, b in zip(logs, logs[1:])))
        begun = [int(first) for first in re.findall("the first corrected sample is ([0-9]+)", output)]     # of each stream, if somebody took its samples
        self.assertEqual([log.first or first for log, first in zip(logs, begun)], begun)
        found = [int(step, 16) for step in re.findall("register (?:98|100|102) is ([0-9a-f]+)", output)]
        self.assertEqual([found[n:n + 3] for n in range(0, len(found), 3)],
                         [[oscillator_step(center, band, log.changes[0].ppm) for band in bands] for log, (center, bands) in zip(logs, centers)])
        self.assertEqual(output.count("correction of the clock: on"), len(logs))
        return logs

    def lines(self, output: str) -> list:
        """The end of each line about losses and levels, if it is about the correction"""
        return [line.partition("; correction ")[2] for line in re.findall(r"^[\d.]+ s: \d+ gaps .*", output, re.MULTILINE)]

    def clock(self, state: dict) -> tuple:
        """What an answer says about it"""
        return float(state["ppm"]), state["gear"]


class Corrected(WithLog):
    """Together with --correct. Each "on" of the channelizer is a new start: the corrected samples count from 0, and the log has another run"""
    PPM = -0.73

    def start(self, *options, correct: object = PPM, clock: str = "-0.73 0.25", **environment) -> subprocess.Popen:
        return super().start("--correct", str(correct), "--correction-log", str(self.log), *options, **{"STAND_IN_CLOCK": clock} | environment)

    def test_center(self):
        """The old run ends before anything changes, although the radio takes long for that. In the new one, the pulses count from its own start"""
        program = self.start("--gps", str(self.folder / "drive.nmea"), STAND_IN_SLOW="set_rx_freq 500")
        client = self.client(program)
        self.until(lambda text: text.count("$pps") >= 3)
        moment = datetime.datetime.now(datetime.timezone.utc)
        self.assertEqual(client.state("set center=2.44e9 band1=2430000000")["number"], "2")
        self.until(lambda text: text.partition("$end")[2].count("$pps") >= 5)
        output = self.stop(program)
        centers = [CENTERS[0] - 1582500000 + 2440000000, 2430000000, CENTERS[2] - 1582500000 + 2440000000]
        self.check_bands(centers)
        logs = self.check_log(output, [(1582.5e6, CENTERS), (2.44e9, centers)])
        self.assertEqual([log.changes[0].ppm for log in logs], [self.PPM] * 2)
        self.assertTrue(logs[0].begun < moment < logs[1].begun < moment + datetime.timedelta(seconds=PATIENCE))
        for log in logs:    # After the start the radio counts from 0
            self.assertIsNotNone(log.first)
            self.assertLess(log.pulses[0].sample, 2 * 61440000)
            self.assertLess(max(abs(left) for _, _, left in log.errors()), 0.05)
        self.assertEqual(self.events(output), self.ON * 2 + ["closed"])
        self.assertEqual(self.lines(output), ["-0.7300 ppm"] * 2)

    def test_center_with_gps(self):
        """It goes on from the last value, and does not wait for GPS with 0 ppm again"""
        program = self.start(correct="gps", clock="-0.0243 0.9", STAND_IN_SLOW="set_rx_freq 500")
        client = self.client(program)
        self.until(lambda text: text.count("$change") >= 5)
        client.state("set center=1590e6")
        self.until(lambda text: re.search(r"\$change.*,-0\.02[345]\d*\*", text.partition("$end")[2]))
        first, second = self.check_log(self.stop(program), [(1582.5e6, CENTERS), (1590e6, [center + 7500000 for center in CENTERS])])
        self.assertEqual(first.changes[0].ppm, 0)
        self.assertLess(first.changes[-1].ppm, -0.0079)
        self.assertEqual(second.changes[0].ppm, first.changes[-1].ppm)

    def test_often_with_gps(self):
        """The oscillator does not change with the settings. So 10 good seconds are enough, however many changes there are in them"""
        program = self.start(correct="gps", clock="-0.0043 0.9")
        client = self.client(program)
        for number in range(1, 7):
            self.until(lambda text, number=number: text.count("$run") == number and text.rpartition("$run")[2].count("$pps") >= 4)
            client.state(f"set center={1580 + number}e6")
        self.stop(program)
        self.assertAlmostEqual(read_logs(self.log)[-1].changes[-1].ppm, -0.0043, delta=0.0015)

    def test_no_pulses_after_a_change(self):
        """It still goes to the value that it knows, also when the radio was opened again for a refusal"""
        for environment, answer in ((dict(), "^ok "), (dict(STAND_IN_REFUSE="set_rx_freq 2 2"), "^error ")):
            with self.subTest(answer=answer):
                self.log.unlink(missing_ok=True)
                program = self.start(correct="gps", clock="-0.0443 0.9 17 lost 0", **environment)
                client = self.client(program)
                self.until(lambda text: text.count("$change") >= 3)
                self.assertRegex(client.ask("set center=1590e6"), answer)
                self.until(lambda text: re.search(r"\$change.*,-0\.04[345]\d*\*", text.partition("$end")[2]))
                self.stop(program, problems="set_rx_freq was refused" if environment else "")
                first, second = read_logs(self.log)
                self.assertGreater(first.changes[-1].ppm, -0.04)
                self.assertAlmostEqual(second.changes[-1].ppm, -0.0443, delta=0.0015)

    def test_last_step(self):
        """The radio has taken it, but its answer got lost, and then the settings change. It is in the log, and the next start begins with it"""
        program = self.start(correct="gps", clock="-0.0243 0.9 25 unsure 0")
        client = self.client(program)
        output = self.hear(program, "without an answer")
        client.state("set center=1590e6")       # The next round would come after 0.5 s
        program.send_signal(signal.SIGTERM)
        rest, errors = program.communicate(timeout=PATIENCE)
        self.assertEqual((program.returncode, errors), (0, ""))
        first, second = self.check_log(output + rest, [(1582.5e6, CENTERS), (1590e6, [center + 7500000 for center in CENTERS])])
        self.assertIn(int(re.search(r"step (\w+) without", output)[1], 16), [change.step for change in first.changes])
        self.assertEqual(second.changes[0].ppm, first.changes[-1].ppm)

    def test_slow_disk(self):
        """Neither the samples nor other settings wait for it. In its place there is a pipe that is full"""
        os.mkfifo(self.log)
        pipe = os.open(self.log, os.O_RDWR | os.O_NONBLOCK)
        self.addCleanup(os.close, pipe)
        fcntl.fcntl(pipe, fcntl.F_SETPIPE_SZ, 4096)
        program = self.start()
        client = self.client(program)
        for size in (4096, 1):
            try:
                while True:
                    os.write(pipe, b"\n" * size)
            except BlockingIOError:
                pass
        time.sleep(0.5)
        begin = time.monotonic()
        self.assertEqual([client.state(f"set center={center}")["number"] for center in (1590e6, 1582.5e6)], ["2", "3"])
        self.assertLess(time.monotonic() - begin, PATIENCE / 2)
        program.send_signal(signal.SIGTERM)
        written = b""
        while program.poll() is None or written.count(b"$end") < 3:
            try:
                written += os.read(pipe, 4096)
            except BlockingIOError:
                time.sleep(0.01)
        self.log.unlink()
        self.log.write_bytes(written)
        self.check_log(self.finish(program), [(1582.5e6, CENTERS), (1590e6, [center + 7500000 for center in CENTERS]), (1582.5e6, CENTERS)])

    def test_file_fails(self):
        """That does not end the program, also not when the settings change. If the file can be written again, the log goes on with the next start"""
        folder = self.folder / "stick"
        folder.mkdir()
        self.log = folder / "clock.log"
        program = self.start()
        client = self.client(program)
        shutil.rmtree(folder)
        client.state("set center=1590e6")
        self.stop(program)
        folder.mkdir()
        self.log.symlink_to("/dev/full")
        program = self.start("--report", "2")
        client = self.client(program)
        self.assertIn("nothing more about the correction of the clock in its file: No space left on device", program.stderr.readline())
        output = self.hear(program, "-0.7300 ppm; its file has ended: No space left on device\n")
        shutil.rmtree(folder)
        client.state("set center=1590e6")
        self.assertIn("nothing more about the correction of the clock in its file: No such file or directory", program.stderr.readline())
        output += self.hear(program, "-0.7300 ppm; its file has ended: No such file or directory\n")
        folder.mkdir()
        client.state("set center=1582.5e6")
        self.until(lambda text: text.count("$pps") >= 3)
        lines = self.lines(self.stop(program, said=output))
        log, = read_logs(self.log)
        self.assertEqual((log.center, log.end), (1582.5e6, "stopped"))
        self.assertEqual([line for line, before in zip(lines, ["", *lines]) if line != before][-3:], [      # Before that the file may still have been good
            "-0.7300 ppm; its file has ended: No space left on device", "-0.7300 ppm; its file has ended: No such file or directory", "-0.7300 ppm"])

    def test_mode(self):
        """The wide stream is as the radio takes it, and nothing is written about it. Then it is on again, with the same value"""
        program = self.start()
        client = self.client(program)
        self.assertEqual(client.state("set mode=wide")["mode"], "wide")
        self.assertEqual(self.open("ring").state, RUNS)
        self.until(lambda text: "$end" in text)
        written = self.log.read_text()
        self.assertEqual((written.count("$run"), written.count("$end")), (1, 1))
        time.sleep(0.4)     # Some rounds of the thread that writes it
        self.assertEqual(client.state()["number"], "2")
        self.assertEqual(self.log.read_text(), written)
        self.assertEqual(client.state("set mode=bands")["mode"], "bands")
        self.until(lambda text: text.partition("$end")[2].count("$pps") >= 3)
        self.assertEqual(client.state("set mode=wide center=1.6e9")["number"], "4")
        output = self.stop(program)
        self.check_wide(1.6e9)
        logs = self.check_log(output, [(1582.5e6, CENTERS)] * 2)
        self.assertEqual([log.changes[0].ppm for log in logs], [self.PPM] * 2)
        self.assertEqual(self.events(output), [*self.ON, "streams", "stopped"] * 2 + ["closed"])
        self.assertEqual(self.lines(output), ["-0.7300 ppm", "", "-0.7300 ppm", ""])

    def test_mode_with_gps(self):
        """The value stays while there is only the wide stream, also when the radio refuses to go back and is opened again"""
        program = self.start(correct="gps", clock="-0.0143 0.9", STAND_IN_REFUSE="set_rx_freq 3 3")
        client = self.client(program)
        self.until(lambda text: text.count("$change") >= 5)
        client.state("set mode=wide")
        self.assertRegex(client.ask("set mode=bands"), "^error ")
        client.state("set mode=bands")
        self.until(lambda text: text.partition("$end")[2].count("$pps") >= 3)
        first, second = self.check_log(self.stop(program, problems="set_rx_freq was refused"), [(1582.5e6, CENTERS)] * 2)
        self.assertNotEqual(first.changes[-1].ppm, 0)
        self.assertEqual(second.changes[0].ppm, first.changes[-1].ppm)

    def test_refused(self):
        """The radio is opened again, and the correction begins anew with the old settings. What has begun with the new ones is in the log too"""
        new = (1e9, [990000000 if n == 1 else center - 582500000 for n, center in enumerate(CENTERS)])
        for environment, message, begun in ((dict(STAND_IN_REFUSE="set_rx_freq 2 2"), "cannot set the frequency", []),
                                            (dict(STAND_IN_REFUSE="get_rx_stream 2 2"), "get_rx_stream was refused", None),
                                            (dict(STAND_IN_REFUSE="read_pulse_0"), "read_pulse_0 was refused", None),
                                            (dict(STAND_IN_REFUSE="issue_stream_cmd 3 3", STAND_IN_SLOW="make 500"), "cannot start the stream", [new]),
                                            (dict(STAND_IN_EVENTS=";0 timeout 0"), "the radio sends nothing", [new])):
            with self.subTest(**environment):
                self.log.unlink(missing_ok=True)
                program = self.start(**environment)
                client = self.client(program)
                before = client.state()
                self.assertIn(message, client.ask("set center=1e9 band1=990000000"))
                after = client.state()
                self.assertEqual({**after, "number": ""}, {**before, "number": ""})
                self.until(lambda text: text.rpartition("$run")[2].count("$pps") >= 3)
                output = self.stop(program, problems=message)
                self.check_bands(CENTERS)
                if begun is None:   # It was switched on, but no samples and no log belong to it
                    self.assertEqual([(log.center, log.end) for log in read_logs(self.log)], [(1582.5e6, "stopped")] * 2)
                    logs = read_logs(self.log)
                else:
                    logs = self.check_log(output, [(1582.5e6, CENTERS), *begun, (1582.5e6, CENTERS)])
                self.assertEqual([log.changes[0].ppm for log in logs], [self.PPM] * len(logs))
                self.assertIsNotNone(logs[-1].first)
                self.assertLess(logs[-1].pulses[0].sample, 2 * 61440000)
                self.assertEqual(self.events(output)[-8:], [*self.ON, "closed"])
                self.assertEqual(self.lines(output)[-1], "-0.7300 ppm")

    def test_refused_with_gps(self):
        """It goes on from the last value then too"""
        program = self.start(correct="gps", clock="-0.0143 0.9", STAND_IN_REFUSE="set_rx_freq 2 2")
        client = self.client(program)
        self.until(lambda text: text.count("$change") >= 5)
        self.assertRegex(client.ask("set center=1590e6"), "^error ")
        self.until(lambda text: text.partition("$end")[2].count("$pps") >= 5)
        first, second = self.check_log(self.stop(program, problems="set_rx_freq was refused"), [(1582.5e6, CENTERS)] * 2)
        self.assertNotEqual(first.changes[-1].ppm, 0)
        self.assertEqual(second.changes[0].ppm, first.changes[-1].ppm)

    def test_state(self):
        program = self.start()
        state = self.client(program).state()
        place = KEYS.index("power_saving")
        self.assertEqual(list(state), [*KEYS[:place], "ppm", "gear", "gps_seconds", *KEYS[place:]])
        self.assertEqual([state[key] for key in ("correct", "correct_there", "ppm", "gear", "gps_seconds")], ["fixed", "1", "-0.73", "fixed", "0"])
        self.stop(program)

    def test_ppm(self):
        """Another program knows the value. It is right from the first sample of the new rings on, and GPS goes on from there"""
        program = self.start(correct="gps", clock="-0.7302 0.9")
        client = self.client(program)
        self.assertEqual(self.clock(client.state()), (0, "fast"))
        state = client.state("set ppm=-0.73")
        self.assertEqual((state["number"], *self.clock(state)), ("2", -0.73, "slow"))
        self.until(lambda text: text.partition("$end")[2].count("$pps") >= 50)
        self.assertEqual(self.clock(client.state()), (-0.73, "slow"))
        self.assertEqual(client.state("set ppm=-0.73")["number"], "2")      # That is so already
        state = client.state("set center=1590e6 ppm=-0.7311")       # Both are one change
        self.assertEqual((state["number"], state["center"], *self.clock(state)), ("3", "1590000000", -0.7311, "slow"))
        logs = self.check_log(self.stop(program), [(1582.5e6, CENTERS)] * 2 + [(1590e6, [center + 7500000 for center in CENTERS])])
        self.assertEqual([[change.ppm for change in log.changes] for log in logs[1:]], [[-0.73], [-0.7311]])

    def test_wrong_ppm(self):
        """What GPS has measured until then still counts, so it does not take 10 s to say that this is wrong"""
        program = self.start(correct="gps:-0.7", clock="-0.7 0.9")
        client = self.client(program)
        self.until(lambda text: text.count("$pps") >= 20)
        client.state("set ppm=-0.8")
        self.until(lambda text: text.partition("$end")[2].count("$change") >= 3)
        self.assertEqual(client.state()["gear"], "fast")
        self.until(lambda text: re.search(r"\$change.*,-0\.(70|69)\d*\*", text.partition("$end")[2]))
        self.assertAlmostEqual(self.clock(client.state())[0], -0.7, delta=0.01)
        program.send_signal(signal.SIGTERM)
        self.assertEqual(program.communicate(timeout=PATIENCE)[1], "usrp_source: the correction of the clock was wrong: -0.8000 ppm, and GPS says -0.7000\n")
        log = read_logs(self.log)[1]
        self.assertEqual([change.ppm for change in log.changes[:3]], [-0.8, -0.798, -0.796])
        self.assertLess(log.raw_position(log.changes[1].first), 8 * 61440000)

    def test_ppm_while_it_is_fast(self):
        """Also if it is the value that is in use: then nobody has to look for it any more"""
        program = self.start(correct="gps", clock="0 0.9 0.1 lost 0")
        client = self.client(program)
        state = client.state("set ppm=0")
        self.assertEqual((state["number"], *self.clock(state)), ("2", 0, "slow"))
        self.stop(program)

    def test_fixed_ppm(self):
        """The new value stays as the old one did"""
        program = self.start()
        client = self.client(program)
        state = client.state("set ppm=0.25")
        self.assertEqual((state["number"], *self.clock(state)), ("2", 0.25, "fixed"))
        self.assertEqual(client.state("set ppm=0.25 gain=20")["number"], "2")
        self.assertEqual(self.clock(client.state("set center=1590e6")), (0.25, "fixed"))
        logs = self.check_log(self.stop(program), [(1582.5e6, CENTERS)] * 2 + [(1590e6, [center + 7500000 for center in CENTERS])])
        self.assertEqual([[change.ppm for change in log.changes] for log in logs], [[-0.73], [0.25], [0.25]])

    def test_ppm_in_the_wide_stream(self):
        """There is no correction then, so the samples go on. But the value is not forgotten"""
        program = self.start(correct="gps", clock="-0.73 0.9", STAND_IN_REFUSE="set_rx_gain 3 3")
        client = self.client(program)
        self.assertEqual(self.clock(client.state("set mode=wide")), (0, "fast"))
        ring = self.open("ring")
        self.assertRegex(client.ask("set ppm=3 gain=33"), "^error .*set_rx_gain was refused")
        self.assertEqual((client.state()["gain"], *self.clock(client.state())), ("50", 0, "fast"))
        self.assertEqual(client.state("set gain=20")["gain"], "20")
        state = client.state("set ppm=-0.72 band0=1575000000")
        self.assertEqual((state["number"], state["gain"], state["band0"], *self.clock(state)), ("2", "20", "1575000000", -0.72, "slow"))
        state = client.state("set gain=30 ppm=-0.73")
        self.assertEqual((state["number"], state["gain"], *self.clock(state)), ("2", "30", -0.73, "slow"))
        self.assertEqual(ring.state, RUNS)
        ring.wait(ring.written + 100000, PATIENCE)
        self.assertEqual(self.clock(client.state("set center=1590e6 ppm=-0.74")), (-0.74, "slow"))      # That needs a new ring
        self.assertEqual((ring.state, client.state()["number"]), (ENDED, "3"))
        self.assertEqual(self.clock(client.state("set mode=bands")), (-0.74, "slow"))
        output = self.stop(program)
        first, second = self.check_log(output, [(1582.5e6, CENTERS), (1590e6, [1582500000, *(center + 7500000 for center in CENTERS[1:])])])
        self.assertEqual([log.changes[0].ppm for log in (first, second)], [0, -0.74])
        self.assertIn("gain 30.0 dB\ncorrection of the clock: -0.7300 ppm, when the bands are switched on\n", output)

    def test_ppm_refused(self):
        """What is no error of an oscillator changes nothing. If the radio refuses the rest of the line, or the FPGA the value, all is as before"""
        program = self.start(correct="gps:-0.73", clock="-0.73 0.9", STAND_IN_REFUSE="set_rx_freq 2 2")
        client = self.client(program)
        for line, message in (("set ppm=50.1", "ppm can be from -50 to 50, and not 50.1"), ("set ppm=-51", "and not -51"), ("set ppm=nan", "is no number"),
                              ("set ppm=", "is no number for ppm"), ("set ppm=1 ppm=2", "more than once"), ("set gear=fast", "gear cannot be set")):
            with self.subTest(line=line):
                self.assertIn(message, client.ask(line))
        self.assertEqual(client.state()["number"], "1")
        self.until(lambda text: text.count("$pps") >= 3)
        self.assertRegex(client.ask("set center=1590e6 ppm=5"), "^error cannot set the frequency")
        self.assertEqual(self.clock(client.state()), (-0.73, "slow"))
        self.until(lambda text: text.partition("$end")[2].count("$pps") >= 45)
        logs = self.check_log(self.stop(program, problems="set_rx_freq was refused"), [(1582.5e6, CENTERS)] * 2)
        self.assertEqual([[change.ppm for change in log.changes] for log in logs], [[-0.73]] * 2)
        self.log.unlink()
        program = self.start(correct="0.2", STAND_IN_CHANGE="rate 0.024")   # With that rate, 50 ppm are too much
        client = self.client(program)
        self.assertIn("takes no step that is more than 50 ppm away from 1", client.ask("set ppm=50"))
        self.assertEqual(self.clock(client.state()), (0.2, "fixed"))
        self.stop(program, problems="takes no step")

    def test_memory_and_slow_disk(self):
        """Neither the samples nor other settings wait for the file for the next start. A pipe that nobody reads is in the place of the new file"""
        kept = self.folder / "ppm"
        os.mkfifo(self.folder / "ppm.new")
        program = self.start("--correction-memory", str(kept), correct="gps:-0.73", clock="-0.73 0.9")
        client = self.client(program)
        self.until(lambda text: text.count("$pps") >= 45)       # It was measured after 30 s
        begin = time.monotonic()
        self.assertEqual([client.state(f"set center={center}")["number"] for center in (1590e6, 1582.5e6)], ["2", "3"])
        self.assertLess(time.monotonic() - begin, PATIENCE / 2)
        ring = self.open("ring-0")
        ring.wait(ring.written + 100000, PATIENCE)
        self.assertFalse(kept.exists())
        with open(self.folder / "ppm.new") as pipe:     # Now the disk takes it
            self.assertRegex(pipe.read(), r"^\$ppm,-0\.7[23]\d*,3\d,.*\n$")
        self.stop(program)

    def test_with_satellites(self):
        """All threads that use the registers, over a change and a refusal: the program asks for the satellites as before, the file of the receiver has all
        that it says, and the correction goes on"""
        sent, sky, file = (self.folder / name for name in ("sent", "sky", "drive.nmea"))
        drive = nmea(points(rate=2)[:200])
        sent.write_text(drive)
        sky.write_bytes(struct.pack("<IBBxxBBBbhhI", 123456000, 1, 1, 0, 13, 38, 30, 45, -123, 0x591F))
        program = self.start("--gps", str(file), correct="gps", clock="-0.0043 0.9", STAND_IN_GPS=f"30 {sent}", STAND_IN_SATELLITES=str(sky),
                             STAND_IN_REFUSE="set_rx_freq 3 3")
        client = self.client(program)
        for change, answer in (("set center=1590e6", "^ok "), ("set center=1e9", "^error "), ("state", "^ok ")):
            before, end = file.read_text().count("$GPGSV,1,1,01,13,30,045,38,1*"), time.monotonic() + PATIENCE
            while file.read_text().count("$GPGSV,1,1,01,13,30,045,38,1*") < before + 2:
                self.assertLess(time.monotonic(), end)
                time.sleep(0.02)
            self.assertRegex(client.ask(change), answer)
        output = self.stop(program, problems="set_rx_freq was refused")
        self.assertNotIn("a wrong", output)
        moved = (1590e6, [center + 7500000 for center in CENTERS])
        logs = self.check_log(output, [(1582.5e6, CENTERS), moved, moved])
        self.assertEqual([log.changes[0].ppm for log in logs[1:]], [log.changes[-1].ppm for log in logs[:-1]])
        self.assertLessEqual({line for line in file.read_text().splitlines() if not line.startswith(("$PDSPC", "$GPGSV", "$GNGSA"))}, set(drive.splitlines()))

    def test_cannot_be_switched_off(self):
        """Then there is no wide stream, because its samples would go through the correction"""
        program = self.start(STAND_IN_REFUSE="switch_correction_off 1 3")
        client = self.client(program)
        self.assertIn("switch_correction_off was refused", client.ask("set mode=wide"))
        self.assertEqual(client.state()["mode"], "bands")
        self.until(lambda text: text.partition("$end")[2].count("$pps") >= 3)
        output = self.stop(program, problems="switch_correction_off was refused")
        self.check_bands(CENTERS)
        self.check_log(output, [(1582.5e6, CENTERS)] * 2)


if __name__ == "__main__":
    unittest.main()
