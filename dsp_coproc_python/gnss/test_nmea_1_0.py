# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
import datetime
import tempfile
import unittest
from pathlib import Path

from dsp_coproc_python.gnss.nmea_1_0 import Latest, Satellite, checksum, clock_error, read_positions, sentence, sentences
from dsp_coproc_python.gnss.test_track_file_1_0 import nmea, points


class Sentences(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name, "drive.nmea")

    def positions(self, text: str) -> list:
        self.path.write_text(text, encoding="latin-1", newline="")
        return read_positions(self.path)

    def test_known_sentences(self):
        """The usual examples, with the checksums that they have everywhere"""
        self.assertEqual(checksum("GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,"), "47")
        self.assertEqual(checksum("GPRMC,123519,A,4807.038,N,01131.000,E,022.4,084.4,230394,003.1,W"), "6A")
        point, = self.positions("$GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,*47\r\n"
                                "$GPRMC,123519,A,4807.038,N,01131.000,E,022.4,084.4,230394,003.1,W*6A\r\n")
        self.assertEqual(point.time.replace(year=1994), datetime.datetime(1994, 3, 23, 12, 35, 19, tzinfo=datetime.timezone.utc))
        self.assertAlmostEqual(point.latitude, 48.1173, places=9)
        self.assertAlmostEqual(point.longitude, 11 + 31 / 60, places=9)
        self.assertAlmostEqual(point.height, 592.3)
        self.assertAlmostEqual(point.speed, 22.4 * 1852 / 3600)
        self.assertEqual((point.heading, point.satellites, point.accuracy), (84.4, 8, 0))

    def test_a_drive(self):
        """Over the end of the year, on all sides of the Earth"""
        for north, east in ((1, 1), (-1, 1), (1, -1), (-1, -1)):
            drive = [type(point)(point.time, north * point.latitude, east * point.longitude, point.height, point.speed, point.heading, 9) for point in points()]
            found = self.positions(nmea(drive))
            self.assertEqual(len(found), len(drive))
            for a, b in zip(found, drive):
                self.assertLess(abs((a.time - b.time).total_seconds()), 0.0101)
                self.assertLess(max(abs(a.latitude - b.latitude), abs(a.longitude - b.longitude)), 1e-7)
                self.assertAlmostEqual(a.height, b.height, delta=0.051)
                self.assertAlmostEqual(a.speed, b.speed, delta=0.001)

    def test_other_receivers(self):
        """Other names, other sentences between them, GGA first, and the longer sentences of newer standards"""
        lines = nmea(points()[:6]).splitlines()
        text = "".join(sentence(line[1:-3].replace("GPRMC", "GNRMC").replace("GPGGA", "GNGGA") + (",A,V" if "RMC" in line else "")) + sentence("GNGSA,A,3")
                       for pair in zip(lines[1::2], lines[::2]) for line in pair)
        self.assertEqual(self.positions(text), self.positions("\n".join([*lines, ""])))

    def test_without_a_position(self):
        """As without an antenna: with a time and without. A position that was only calculated from the last speed does not count either"""
        self.assertEqual(self.positions(sentence("GPRMC,,V,,,,,,,,,") + sentence("GPGGA,,,,,,0,00,99.99,,,,,,")), [])
        self.assertEqual(self.positions(sentence("GPRMC,101010.00,V,,,,,,,281226,,") + sentence("GPGGA,101010.00,,,,,0,00,99.99,,,,,,")), [])
        lines = nmea(points()[:3]).splitlines()
        dead = "".join(sentence(line[1:-3].replace(",1,12,", ",6,12,")) for line in lines)
        self.assertEqual(len(list(self.sentences(dead))), 6)
        self.assertEqual(self.positions(dead), [])

    def sentences(self, text: str):
        self.path.write_text(text)
        return sentences(self.path)

    def test_damaged(self):
        """Where the power went off, at any place, and with zeros behind it. Only the sentences that this hits are missing"""
        good = nmea(points()[:4])
        lines = good.splitlines(keepends=True)
        for length in range(len(good)):
            whole = sum(len("".join(lines[:n + 1]).rstrip("\n")) <= length for n in range(8))  # the end of the line may be missing
            with self.subTest(length=length):
                self.assertEqual(len(list(self.sentences(good[:length]))), whole)
                self.assertEqual(len(self.positions(good[:length])), whole // 2)
                # Then the next drive goes on in the same file. What was the last sentence without its end of the line is not worth more work
                found = len(list(self.sentences(good[:length] + "\0" * 9 + good)))
                self.assertIn(found, (8 + whole, 7 + whole))
        self.assertEqual(len(self.positions(good.replace(",4000.0", ",4100.0", 1))), 3)
        self.assertEqual(self.positions("*00\n$*\n$*00\n\n\xff\xfe*\n"), [])

    def test_clock(self):
        """The last one counts, also in a long file that is being written"""
        self.assertIsNone(clock_error(self.path))
        for text, expected in (("", None), (nmea(points()[:9]), None), (sentence("PDSPC,101010.00,0.7000,10"), 0.7e-6),
                               (sentence("PDSPC,101010.00,0.7000,10") + nmea(points()[:9]) + sentence("PDSPC,101020.00,-1.2500,10") + "$PDSPC,1010", -1.25e-6),
                               (nmea(points()) * 5 + sentence("PDSPC,101010.00,0.7000,10") + nmea(points()[:9]), 0.7e-6),
                               (sentence("PDSPC,101010.00,150.0000,10"), None)):  # no radio is that wrong
            self.path.write_text(text)
            if expected is None:
                self.assertIsNone(clock_error(self.path))
            else:
                self.assertAlmostEqual(clock_error(self.path), expected, places=12)


class Newest(unittest.TestCase):
    """What a file that grows says about now"""
    PLACE = "GPRMC,101500.50,A,4807.03800,N,01131.00200,W,9.719,,291226,,,A", "GPGGA,101500.50,4807.03800,N,01131.00200,W,1,07,0.91,519.4,M,46.9,M,,"

    def setUp(self):
        self.latest = Latest()

    def take(self, *texts) -> list:
        for text in texts:
            self.assertTrue(self.latest.take(sentence(text).rstrip("\n")), text)
        return self.latest.satellites

    def names(self, *texts) -> str:
        return " ".join(satellite.name + "+" * satellite.used for satellite in self.take(*texts))

    def test_place(self):
        self.take(*self.PLACE)
        fix = self.latest.fix
        self.assertEqual(fix.time, datetime.datetime(2026, 12, 29, 10, 15, 0, 500000, tzinfo=datetime.timezone.utc))
        self.assertAlmostEqual(fix.latitude, 48.1173, places=9)
        self.assertAlmostEqual(fix.longitude, -11.5167, places=9)
        self.assertEqual((fix.height, fix.hdop, fix.used), (519.4, 0.91, 7))     # above the sea, not as in Point
        self.assertAlmostEqual(fix.speed, 5.0, places=3)
        # The next one is only known when both sentences are there, and until then the last one counts
        self.take(self.PLACE[1].replace("500.50", "501.00").replace("519.4", "521.0"))
        self.assertEqual(self.latest.fix, fix)
        self.take(self.PLACE[0].replace("500.50", "501.00"))
        self.assertEqual(self.latest.fix.height, 521.0)
        for lost in ("GPGGA,101501.50,,,,,0,00,99.99,,,,,,", "GPRMC,101501.50,V,,,,,,,291226,,", "GPGGA,,,,,,,,,,,,,,",
                     "GPGGA,101501.50,4807.038,N,01131.002,E,6,07,0.9,519.4,M,46.9,M,,"):
            self.take(*self.PLACE)
            self.assertIsNotNone(self.latest.fix)
            self.take(lost)
            self.assertIsNone(self.latest.fix)

    def test_satellites(self):
        """The example of the standard for the numbers, with a signal ID and without, and what comes from which system"""
        self.assertEqual(self.take("GPGSV,1,1,04,01,40,083,46,02,17,308,41,12,07,344,39,14,22,228,45"), [
            Satellite("GPS", "G01", 46, 40, 83, False), Satellite("GPS", "G02", 41, 17, 308, False), Satellite("GPS", "G12", 39, 7, 344, False),
            Satellite("GPS", "G14", 45, 22, 228, False)])
        self.latest = Latest()
        found = self.take("GPGSV,2,1,05,07,,,31,32,17,308,,33,07,344,39,64,22,228,45,1", "GPGSV,2,2,05,01,40,083,46,1", "GLGSV,1,1,02,65,40,083,46,96,1,2,3,1",
                          "GAGSV,1,1,02,01,40,083,46,36,1,2,3,7", "GBGSV,1,1,02,01,40,083,46,63,1,2,3,1", "GQGSV,1,1,02,01,40,083,46,10,1,2,,1",
                          "GNGSA,A,3,07,33,,,,,,,,,,,1.2,0.9,0.8,1", "GNGSA,A,3,96,,,,,,,,,,,,1.2,0.9,0.8,2", "GNGSA,A,3,01,,,,,,,,,,,,1.2,0.9,0.8,3",
                          "GNGSA,A,3,63,,,,,,,,,,,,1.2,0.9,0.8,4", "GNGSA,A,3,10,,,,,,,,,,,,1.2,0.9,0.8,5")
        self.assertEqual([(satellite.system, satellite.name, satellite.used) for satellite in found], [
            ("GPS", "G01", False), ("GPS", "G07", True), ("GPS", "G32", False), ("GLONASS", "R01", False), ("GLONASS", "R32", True), ("Galileo", "E01", True),
            ("Galileo", "E36", False), ("BeiDou", "C01", False), ("BeiDou", "C63", True), ("QZSS", "J01", False), ("QZSS", "J10", True), ("SBAS", "S20", True),
            ("SBAS", "S51", False)])
        self.assertEqual(found[1], Satellite("GPS", "G07", 31, None, None, True))
        self.assertEqual(found[2], Satellite("GPS", "G32", None, 17, 308, False))

    def test_more_signals_of_a_satellite(self):
        self.assertEqual(self.take("GPGSV,1,1,02,05,40,083,41,07,17,308,,1", "GPGSV,1,1,02,05,40,083,46,07,17,308,22,8"),
                         [Satellite("GPS", "G05", 46, 40, 83, False), Satellite("GPS", "G07", 22, 17, 308, False)])

    def test_used_without_a_system(self):
        """As receivers of several systems did before NMEA 4.10. And more than 12 of one system"""
        self.assertEqual(self.names("GNGSA,A,3,05,33,,,,,,,,,,,1.2,0.9,0.8", "GNGSA,A,3,70,,,,,,,,,,,,1.2,0.9,0.8", "GPGSV,1,1,02,05,40,083,41,33,17,308,40",
                                    "GLGSV,1,1,02,70,40,083,41,71,17,308,"), "G05+ R06+ R07 S20+")
        self.latest = Latest()
        view = [f"GPGSV,4,{n + 1},14," + ",".join(f"{4 * n + k:02d},10,20,30" for k in range(1, 5) if 4 * n + k < 15) + ",1" for n in range(4)]
        used = "GNGSA,A,3,01,02,03,04,05,06,07,08,09,10,11,12,1.2,0.9,0.8,1", "GNGSA,A,3,13,,,,,,,,,,,,1.2,0.9,0.8,1"
        self.assertEqual(self.names(*view, *used), " ".join(f"G{n:02d}+" for n in range(1, 14)) + " G14")

    def test_one_list_after_the_other(self):
        """Whatever comes first, GSV or GSA. A list with something missing does not count"""
        first = "GPGSV,1,1,02,05,40,083,41,07,17,308,30,1", "GLGSV,1,1,01,70,40,083,41,1", "GNGSA,A,3,05,07,,,,,,,,,,,1.2,0.9,0.8,1"
        second = "GPGSV,1,1,01,08,40,083,41,1", "GNGSA,A,3,08,,,,,,,,,,,,1.2,0.9,0.8,1"
        for order in (1, -1):
            self.latest = Latest()
            for _ in range(3):
                self.assertEqual(self.names(self.PLACE[0], *first[::order]), "G05+ G07+ R06")
                before = dict(self.latest.news)
                self.assertEqual(self.names(self.PLACE[0], *second[::order]), "G08+")
                self.assertEqual(self.latest.news, before | {"satellites": before["satellites"] + 1})
        before = dict(self.latest.news)
        self.assertEqual(self.names(self.PLACE[0], "GPGSV,2,2,05,09,40,083,41,1", "GNGSA,A,3,08,,,,,,,,,,,,1.2,0.9,0.8,1"), "G08+")
        self.assertEqual(self.latest.news, before)
        # None is used any more, so there is no GSA
        self.names(self.PLACE[0], second[0])
        self.assertEqual(self.names(self.PLACE[0], second[0]), "G08")

    def test_clock_and_nonsense(self):
        self.take("PDSPC,101010.00,-0.6640,10")
        self.assertEqual((self.latest.clock, self.latest.news), (-0.664, {"satellites": 0, "fix": 0, "clock": 1}))
        self.take(*self.PLACE, "GPGSV,1,1,01,08,40,083,41,1")
        before = self.latest.fix, self.latest.satellites
        self.assertFalse(self.latest.take("$GPGGA,101501.50,,,,,0,00,99.99,,,,,,*00"))
        self.assertFalse(self.latest.take("\0\0"))
        for text in ("GPGSV", "GPGSV,1", "GPGSV,x,y,z", "GPGSV,1,1,01,xx,40,083,41,1", "GPGSV,1,1,01,00,40,083,41,1", "GPGSV,2,1,08", "GPGSA",
                     "GPGSA,A,3,xx", "GPGGA", "GPRMC", "", "PDSPC", "PDSPC,1,x", "GPTXT,01,01,02,hello"):
            self.take(text)
            self.assertEqual((self.latest.fix, self.latest.clock), (before[0], -0.664), text)
        self.take("PDSPC,101010.00,150.0000,10")    # no radio is that wrong
        self.assertIsNone(self.latest.clock)


if __name__ == "__main__":
    unittest.main()
