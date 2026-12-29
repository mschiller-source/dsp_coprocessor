# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The satellites that the GPS receiver on the board of the radio hears, in the file of --gps: how they are asked for, and the sentences about them"""
import os
import random
import shlex
import signal
import struct
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from dsp_coproc_python.gnss.nmea_1_0 import read_positions, sentence
from dsp_coproc_python.gnss.test_track_file_1_0 import nmea, points

FOLDER = Path(__file__).resolve().parent
GPS, SBAS, GALILEO, BEIDOU, QZSS, GLONASS = 0, 1, 2, 3, 5, 6     # of UBX
UNKNOWN = -91


def satellite(system: int, number: int, strength: int, elevation: int, azimuth: int, used: bool = False, others: int = 0x5917) -> bytes:
    """others: the other bits of the flags, which nobody needs here"""
    return struct.pack("<BBBbhhI", system, number, strength, elevation, azimuth, -123, others & ~8 | used << 3)


def payload(*satellites: bytes) -> bytes:
    return struct.pack("<IBBxx", 123456000, 1, len(satellites)) + b"".join(satellites)


def message(content: bytes, kind: bytes = b"\x01\x35") -> bytes:
    """Of UBX, with its checksum"""
    a = b = 0
    body = kind + struct.pack("<H", len(content)) + content
    for byte in body:
        a = (a + byte) & 255
        b = (b + a) & 255
    return b"\xb5\x62" + body + bytes((a, b))


SKY = payload(satellite(GPS, 13, 38, 30, 45, True), satellite(GPS, 5, 45, 67, 120, True), satellite(GPS, 14, 0, 5, 310), satellite(GPS, 30, 0, -12, 80),
              satellite(GPS, 22, 17, UNKNOWN, 0), satellite(GPS, 9, 0, UNKNOWN, 0), satellite(SBAS, 131, 35, 28, 225), satellite(SBAS, 158, 35, 28, 225),
              satellite(GALILEO, 36, 41, 90, 360, True), satellite(BEIDOU, 63, 9, 0, 1), satellite(GLONASS, 1, 40, 55, 359, True),
              satellite(GLONASS, 255, 28, UNKNOWN, 0),
              satellite(QZSS, 10, 102, -1, 200), satellite(7, 3, 40, 40, 40))
IN_THE_FILE = "".join(map(sentence, (
    # A satellite that is below the horizon and not heard is left out, and so is one that has no number in NMEA
    "GPGSV,2,1,05,05,67,120,45,13,30,045,38,14,05,310,,22,,,17,1", "GPGSV,2,2,05,44,28,225,35,1",
    "GLGSV,1,1,01,65,55,359,40,1", "GAGSV,1,1,01,36,90,000,41,7", "GBGSV,1,1,01,63,00,001,09,0", "GQGSV,1,1,01,10,00,200,99,1",
    "GNGSA,A,3,05,13,,,,,,,,,,,,,,1", "GNGSA,A,3,65,,,,,,,,,,,,,,,2", "GNGSA,A,3,36,,,,,,,,,,,,,,,3",
    "GNGSA,A,3,,,,,,,,,,,,,,,,4", "GNGSA,A,3,,,,,,,,,,,,,,,,5")))


class Sentences(unittest.TestCase):
    """What comes out for the bytes of a receiver"""
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.program = str(Path(folder.name) / "satellites")
        subprocess.run([os.environ.get("CXX", "g++"), "-std=c++17", "-Wall", "-Wextra", "-Werror",
                        *shlex.split(os.environ.get("CXXFLAGS", "-O2")), "-o", cls.program,
                        str(FOLDER / "satellites_1_0.cpp"), str(FOLDER / "stand_in/satellites_1_0_main.cpp")], check=True)

    def say(self, received: bytes) -> str:
        return subprocess.run([self.program], input=received, stdout=subprocess.PIPE, check=True, timeout=60).stdout.decode()

    def test_all_systems(self):
        self.assertEqual(self.say(message(SKY)), IN_THE_FILE)
        for line in IN_THE_FILE.splitlines():
            self.assertLessEqual(len(line), 80)     # and two for the end of the line: that is what the standard allows

    def test_many(self):
        """More than fit into a sentence, and all that there can be"""
        said = self.say(message(payload(*(satellite(GPS, number, 40, 45, 90, True) for number in range(1, 33))))).splitlines()
        self.assertEqual([line[:13] for line in said[:8]], [f"$GPGSV,8,{n},32" for n in range(1, 9)])
        self.assertEqual([line.split("*")[0] for line in said[8:]], [
            "$GNGSA,A,3," + ",".join(f"{n:02d}" if n < 33 else "" for n in range(first, first + 12)) + ",,,,1" for first in (1, 13, 25)])
        everything = payload(*(satellite(random.Random(n).choice((0, 1, 2, 3, 5, 6)), n, 40, 45, 90, True) for n in range(255)))
        said = [line.split("*")[0].split(",") for line in self.say(message(everything)).splitlines()]
        most = {0: range(1, 33), 1: range(120, 152), 2: range(1, 37), 3: range(1, 64), 5: range(1, 11), 6: range(1, 33)}
        right = sum(everything[8 + 12 * n + 1] in most[everything[8 + 12 * n]] for n in range(255))
        self.assertGreater(right, 30)
        self.assertEqual(sum((len(line) - 5) // 4 for line in said if line[0].endswith("GSV")), right)
        self.assertEqual(sum(bool(number) for line in said if line[0] == "$GNGSA" for number in line[3:15]), right)

    def test_no_satellites(self):
        """The old ones are gone then, so there has to be something"""
        self.assertEqual(self.say(message(payload())), sentence("GPGSV,1,1,00,1"))
        self.assertEqual(self.say(message(payload(satellite(GPS, 1, 0, UNKNOWN, 0)))), sentence("GPGSV,1,1,00,1"))

    def test_kind_of_position(self):
        for used, kind in ((0, 1), (1, 2), (3, 2), (4, 3), (12, 3)):
            said = self.say(message(payload(*(satellite(GALILEO, n + 1, 40, 45, 90, n < used) for n in range(12)))))
            self.assertEqual(said.count(f"$GNGSA,A,{kind},"), 1)
            self.assertEqual(said.count("GSA"), 1)

    def test_between_other_things(self):
        """Sentences, other messages, half ones and damaged ones come in between"""
        good, chance = message(SKY), random.Random(1)
        damaged = bytearray(good)
        damaged[40] ^= 4
        noise = bytes(chance.randrange(256) for _ in range(5000))
        for name, received, count in (("sentences", b"$GPGGA,1*22\r\n" + good + b"$GPGGA,1*22\r\n" + good, 2),
                                      ("other messages", message(b"\x01\x35", b"\x05\x01") + good, 1),
                                      ("half of one", good[:77] + good, 1), ("damaged", bytes(damaged) + good, 1), ("noise", noise + good, 1),
                                      ("beginnings", b"\xb5" + b"\xb5\x62" * 9 + good, 1), ("too long", b"\xb5\x62\x01\x35\xff\xff" + good, 1),
                                      ("too short", message(b"\0" * 7) + good, 1), ("only a half", good[:-1], 0)):
            with self.subTest(name=name):
                # What follows is longer than all that a wrong length can take with it
                self.assertEqual(self.say(received + b"$GPGGA,1*22\r\n" * 300), IN_THE_FILE * count)

    def test_wrong_number_of_satellites(self):
        """What is there counts, and not what the message says about it"""
        self.assertEqual(self.say(message(SKY + b"\0" * 11)), IN_THE_FILE)
        self.assertEqual(self.say(message(SKY[:5] + b"\xff" + SKY[6:])), IN_THE_FILE)


class InTheProgram(unittest.TestCase):
    """How it asks. The stand-in for the radio has a receiver that answers, or does not, and it says if the program sends when it should not"""
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        subprocess.run(["make", "-s", "-C", str(FOLDER), f"BUILD={folder.name}", "UHD=stand_in"], check=True)
        cls.program = str(Path(folder.name) / "usrp_source")
        cls.drive = nmea(points(rate=2)[:120])      # 17 kB

    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir="/dev/shm")
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.log = self.folder / "drive.nmea"
        (self.folder / "sent").write_text(self.drive.replace("\n", "\r\n"), newline="")
        (self.folder / "nothing").write_text("")
        (self.folder / "sky").write_bytes(SKY)

    def start(self, name: str = "", **environment) -> subprocess.Popen:
        """The receiver has sent 100 bytes more each time that the program looks, which is every 30 ms"""
        command = [self.program, "--ring", str(self.folder / f"ring{name}"), "--memory", str(self.folder / f"memory{name}"), "--bytes", "1000000",
                   "--rate", "1e6", "--repeat", "4096", "--report", "1000", "--gps", str(self.log) + name]
        program = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                   env=os.environ | dict(STAND_IN_GPS=f"100 {self.folder / 'sent'}") | environment)
        self.addCleanup(program.communicate)
        self.addCleanup(program.kill)
        return program

    def wait_for(self, program: subprocess.Popen, condition) -> None:
        end = time.monotonic() + 40
        while not condition(self.log.read_text() if self.log.exists() else ""):
            self.assertIsNone(program.poll())
            self.assertLess(time.monotonic(), end)
            time.sleep(0.02)

    def stop(self, program: subprocess.Popen) -> str:
        program.send_signal(signal.SIGTERM)
        output, problems = program.communicate(timeout=20)
        self.assertEqual((program.returncode, problems), (0, ""))
        for wrong in ("a wrong pin", "a wrong question", "other settings"):
            self.assertNotIn(wrong, output)
        return output

    def others(self) -> str:
        """The file without the sentences about satellites and the clock"""
        return "".join(line for line in self.log.read_text().splitlines(True) if line[3:6] not in ("GSV", "GSA") and not line.startswith("$PDSPC"))

    def test_answers(self):
        """Also when the FPGA has counted all edges that it can, as after some weeks"""
        program = self.start(STAND_IN_SATELLITES=str(self.folder / "sky"))
        self.wait_for(program, lambda text: text.count("$GPGSV,2,1") >= 2 and self.drive.splitlines()[-1] in text)
        output = self.stop(program)
        text = self.log.read_text()
        self.assertEqual(text.count(IN_THE_FILE), text.count("$GPGSV,2,1"))     # each answer is in one piece
        self.assertEqual(self.others(), self.drive)                             # and between two sentences, all of which are still there
        self.assertEqual(read_positions(self.log), read_positions(self.folder / "sent"))
        self.assertGreaterEqual(output.count("a question"), 2)

    def test_damaged_answers(self):
        for how in ("damaged", "short"):
            with self.subTest(how=how):
                self.log.unlink(missing_ok=True)
                program = self.start(STAND_IN_SATELLITES=f"{how} {self.folder / 'sky'}")
                self.wait_for(program, lambda text: IN_THE_FILE in text)
                output = self.stop(program)
                self.assertGreaterEqual(output.count("a question"), 2)
                self.assertTrue(self.drive.startswith(self.others()))

    def test_no_answer(self):
        """Everything else goes on as if nobody had asked"""
        program = self.start()
        self.wait_for(program, lambda text: self.drive.splitlines()[-1] in text)
        self.assertIn("a question", self.stop(program))
        self.assertEqual(self.others(), self.drive)
        self.assertNotIn("GSV", self.log.read_text())

    def test_not_safe_to_ask(self):
        """If something else may drive the pin, or the receiver is silent, the program never sends"""
        programs = [self.start(str(n), STAND_IN_SATELLITES=str(self.folder / "sky"), **environment) for n, environment in enumerate((
            dict(STAND_IN_GPS=f"60 {self.folder / 'nothing'}"), dict(STAND_IN_PIN="unknown"), dict(STAND_IN_PIN="moves"), dict(STAND_IN_PIN="low"),
            dict(STAND_IN_PIN="full")))]
        time.sleep(5)   # It would have asked twice
        for program in programs:
            self.assertNotIn("a question", self.stop(program))
        self.assertEqual([len(Path(f"{self.log}{n}").read_text()) > 1000 for n in range(5)], [False, True, True, True, True])


if __name__ == "__main__":
    unittest.main()
