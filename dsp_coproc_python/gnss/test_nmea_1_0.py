# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
import datetime
import tempfile
import unittest
from pathlib import Path

from dsp_coproc_python.gnss.nmea_1_0 import checksum, clock_error, read_positions, sentence, sentences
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


if __name__ == "__main__":
    unittest.main()
