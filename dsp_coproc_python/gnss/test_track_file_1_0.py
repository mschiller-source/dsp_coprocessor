# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
import contextlib
import datetime
import io
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock
from xml.etree import ElementTree

import numpy as np

from dsp_coproc_python.gnss import track_file_1_0
from dsp_coproc_python.gnss.drive_1_0 import MPH, Drive, Leg
from dsp_coproc_python.gnss.nmea_1_0 import sentence
from dsp_coproc_python.gnss.track_file_1_0 import (APART, EARTH, HEADER, Point, TrackLog, beside, distance, pieces, read_log, simplified, to_earth, to_gpx,
                                                   to_kml)

START = datetime.datetime(2026, 12, 31, 23, 59, 50, tzinfo=datetime.timezone.utc)  # over the end of the year
DRIVE = Drive((40.0, -3.7, 700.0), [Leg(5, 0), Leg(12, 100 * MPH), Leg(20, 100 * MPH, 90), Leg(10, 12, -30), Leg(5, 0)])
KML, GX, GPX = "{http://www.opengis.net/kml/2.2}", "{http://www.google.com/kml/ext/2.2}", "{http://www.topografix.com/GPX/1/1}"


def points(drive=DRIVE, rate=5, begin=0.0, end=None) -> list:
    times = np.arange(begin, drive.seconds if end is None else end, 1 / rate)
    return [Point(START + datetime.timedelta(seconds=float(t)), *place, speed=float(speed), heading=90.0, satellites=12, accuracy=1.5)
            for t, place, speed in zip(times, drive.geodetic(times).tolist(), drive.speed(times))]


def nmea(drive: list, sea: float = 50.0) -> str:
    """What a receiver would say in these places, with a time in steps of 0.01 s"""
    def angle(value: float, digits: int, sides: str) -> str:
        minutes = round(abs(value) * 60e5)
        return f"{minutes // 6000000:0{digits}}{minutes % 6000000 / 1e5:08.5f},{sides[value < 0]}"

    result = []
    for point in drive:
        place = f"{angle(point.latitude, 2, 'NS')},{angle(point.longitude, 3, 'EW')}"
        clock = f"{point.time:%H%M%S}.{point.time.microsecond // 10000:02}"
        result += [sentence(f"GPRMC,{clock},A,{place},{point.speed * 3600 / 1852:.3f},{point.heading:.2f},{point.time:%d%m%y},,"),
                   sentence(f"GPGGA,{clock},{place},1,{point.satellites:02},0.90,{point.height - sea:.1f},M,{sea:.1f},M,,")]
    return "".join(result)


def numbers(text: str) -> np.ndarray:
    """Of the coordinates of a LineString"""
    return np.array([list(map(float, place.split(","))) for place in text.split()])


class Log(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name, "drive.csv")

    def test_same_again(self):
        drive = points()
        with TrackLog(self.path) as log:
            for point in drive:
                log.add(point)
        found = read_log(self.path)
        self.assertEqual(len(found), len(drive))
        for a, b in zip(found, drive):
            self.assertLess(abs((a.time - b.time).total_seconds()), 1e-3)
            self.assertLess(abs(a.latitude - b.latitude) + abs(a.longitude - b.longitude), 2e-8)
            self.assertEqual((a.satellites, a.accuracy, a.heading), (12, 1.5, 90.0))

    def test_every_line_is_there_at_once(self):
        """Nothing waits in this program: whoever reads the file while it is written sees each position"""
        with TrackLog(self.path) as log:
            for number, point in enumerate(points()[:20], 1):
                log.add(point)
                self.assertEqual(len(read_log(self.path)), number)

    def test_on_the_disk_in_time(self):
        with mock.patch.object(track_file_1_0.os, "fdatasync") as sync, mock.patch.object(track_file_1_0.time, "monotonic") as clock:
            log = TrackLog(self.path)
            for number, point in enumerate(points()[:50]):
                clock.return_value = 100 + number / 5
                log.add(point)
            self.assertEqual(sync.call_count, 10)  # once a second
            log.close()

    def test_power_goes_off(self):
        """At any place in the last line. What was before is there, and the next drive goes on in the same file"""
        drive = points()[:6]
        with TrackLog(self.path) as log:
            for point in drive:
                log.add(point)
        whole = self.path.read_bytes()
        last = len(drive[-1].to_line())
        for missing in range(1, last):
            self.path.write_bytes(whole[:-missing])
            self.assertEqual(len(read_log(self.path)), 5)
            with TrackLog(self.path) as log:
                log.add(drive[-1])
            self.assertEqual(self.path.read_bytes(), whole)
        with TrackLog(self.path) as log:  # and after a good end
            log.add(drive[0])
        self.assertEqual(self.path.read_bytes(), whole + drive[0].to_line().encode())

    def test_zeros_at_the_end(self):
        """Some file systems have them after the power was off"""
        with TrackLog(self.path) as log:
            log.add(points()[0])
        self.path.write_bytes(self.path.read_bytes() + bytes(500))
        with TrackLog(self.path) as log:
            log.add(points()[1])
        self.assertEqual(len(read_log(self.path)), 2)


class Files(unittest.TestCase):
    def test_pieces(self):
        """A tunnel makes a new line. So does a clock that goes back"""
        drive = points(end=10) + points(begin=10 + APART + 1, end=30) + points(end=2)
        self.assertEqual([len(piece) for piece in pieces(drive)], [50, 70, 10])
        self.assertEqual(pieces([]), [])

    def test_distance(self):
        times = np.arange(0, DRIVE.seconds, 0.01)
        true = DRIVE.speed(times).sum() * 0.01
        self.assertAlmostEqual(distance(points()) / true, 1, delta=0.003)  # EARTH is a ball there

    def test_simplified(self):
        """Few points on straight ways and more in turns, and nowhere more than the limit beside the way"""
        drive = points(rate=20)
        for limit in (0.2, 0.5, 5.0):
            few = simplified(drive, limit)
            self.assertLess(len(few), len(drive) / 10)
            self.assertEqual((few[0], few[-1]), (drive[0], drive[-1]))
            flat = track_file_1_0._flat(drive)
            corners = track_file_1_0._flat([drive[0], *few])[1:]
            for place in flat:
                begins, ways = corners[:-1], np.diff(corners, axis=0)
                part = np.clip(((place - begins) * ways).sum(axis=1) / np.maximum((ways ** 2).sum(axis=1), 1e-12), 0, 1)
                self.assertLess(np.linalg.norm(begins + part[:, None] * ways - place, axis=1).min(), limit + 1e-6)
        self.assertEqual(len(simplified(drive[:2])), 2)
        self.assertEqual(len(simplified([drive[0]] * 9)), 2)  # it stands

    def test_kml(self):
        """For Google Maps: only plain lines, a longitude first, and a name that has to be escaped"""
        drive = points(end=20) + points(begin=30)
        root = ElementTree.fromstring(to_kml(drive, "Home & <back>"))
        names = {element.tag for element in root.iter()}
        self.assertFalse(names & {KML + "Folder", KML + "MultiGeometry", KML + "when", GX + "Track"})
        self.assertEqual(root.find(f"{KML}Document/{KML}name").text, "Home & <back>")
        lines = [numbers(line.text) for line in root.iter(KML + "coordinates")]
        self.assertEqual(len(lines), 2)
        np.testing.assert_allclose(lines[0][0], [-3.7, 40.0, 700.0], atol=1e-6)
        self.assertIn("100 mph", next(root.iter(KML + "description")).text)

    def test_small_enough_for_google_maps(self):
        """A drive of 8 hours with turns all the time: 5 MB are allowed"""
        legs = [leg for n in range(240) for leg in (Leg(60, 30, 80 * (-1) ** n), Leg(60, 15 + n % 20, -60 * (-1) ** n))]
        drive = points(Drive((40.0, -3.7, 700.0), legs), rate=5)
        self.assertEqual(len(drive), 8 * 3600 * 5)
        self.assertLess(len(to_kml(drive)), 1.5e6)

    def test_earth(self):
        drive = points(end=20) + points(begin=30)
        root = ElementTree.fromstring(to_earth(drive))
        tracks = list(root.iter(GX + "Track"))
        self.assertEqual([len(list(track.iter(KML + "when"))) for track in tracks], [100, 110])
        self.assertEqual([len(list(track.iter(GX + "coord"))) for track in tracks], [100, 110])
        self.assertEqual(next(root.iter(KML + "when")).text, "2026-12-31T23:59:50.000Z")
        styles = {style.get("id") for style in root.iter(KML + "Style")}
        used = [style.text for style in root.iter(KML + "styleUrl")]
        self.assertTrue({style[1:] for style in used} <= styles)
        self.assertGreater(len(set(used)), 5)  # slow and fast parts, and the car
        # The coloured parts have no gaps between them
        lines = [numbers(line.text) for line in root.iter(KML + "coordinates")]
        gaps = sum(not np.array_equal(a[-1], b[0]) for a, b in zip(lines, lines[1:]))
        self.assertEqual(gaps, 1)

    def test_gpx(self):
        root = ElementTree.fromstring(to_gpx(points(end=20) + points(begin=30)))
        self.assertEqual([len(segment) for segment in root.iter(GPX + "trkseg")], [100, 110])
        first = next(root.iter(GPX + "trkpt"))
        self.assertAlmostEqual(float(first.get("lat")), 40.0, places=7)
        self.assertEqual(first.find(GPX + "time").text, "2026-12-31T23:59:50.000Z")

    def test_beside(self):
        """Another way 3 m to the north and 4 m to the east, with times of its own, over the end of the longitudes, and with a gap"""
        for longitude in (-3.7, 179.9999):
            drive = Drive((40.0, longitude, 700.0), DRIVE.legs)
            ours = points(drive)
            other = [replace(point, latitude=point.latitude + np.degrees(3 / EARTH), longitude=(point.longitude + np.degrees(
                4 / EARTH / np.cos(np.radians(40))) + 180) % 360 - 180) for point in points(drive, rate=10, begin=0.05)]
            away = beside(ours, other)
            self.assertEqual(len(away), len(ours) - 1)  # the first one of ours is earlier
            np.testing.assert_allclose(away, 5.0, atol=0.05)
        there = [point for point in other if not 10 < (point.time - START).total_seconds() < 13]
        self.assertEqual(len(beside(ours, there)), len(ours) - 1 - 16)  # from 10.0 to 13.0 s
        for nothing in (([], other), (ours, []), (ours, other[:1]), (ours[:1], other)):
            self.assertEqual(len(beside(*nothing)), 0)

    def test_reference(self):
        """Its way is in all files, and ours is as without it"""
        drive, reference = points(end=20) + points(begin=30), points(rate=2, end=25)
        few = ElementTree.fromstring(to_kml(drive, "A", reference))
        for make, tag in ((to_kml, KML + "coordinates"), (to_earth, KML + "coordinates")):
            alone, both = ([line.text for line in ElementTree.fromstring(make(drive, "A", other)).iter(tag)] for other in ((), reference))
            self.assertEqual((len(both), set(alone) <= set(both)), (len(alone) + 1, True))
        self.assertEqual([name.text for name in few.iter(KML + "name")][1], "Reference")
        for root in (few, ElementTree.fromstring(to_earth(drive, "A", reference))):
            styles = {style.get("id") for style in root.iter(KML + "Style")}
            self.assertTrue({style.text[1:] for style in root.iter(KML + "styleUrl")} <= styles)
        tracks = ElementTree.fromstring(to_gpx(drive, "A", reference)).findall(GPX + "trk")
        self.assertEqual([(track.find(GPX + "name").text, len(list(track.iter(GPX + "trkpt")))) for track in tracks], [("A", 210), ("Reference", 50)])

    def test_nothing(self):
        for make in (to_kml, to_earth, to_gpx):
            ElementTree.fromstring(make([]))
            ElementTree.fromstring(make([], "A", points()))
            ElementTree.fromstring(make(points()[:1]))

    def test_program(self):
        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder, "drive.csv")
            with TrackLog(log) as file:
                for point in points():
                    file.add(point)
            with mock.patch.object(sys, "argv", ["track_file", str(log)]), contextlib.redirect_stdout(io.StringIO()) as output:
                track_file_1_0.main()
            self.assertEqual({path.name for path in Path(folder).iterdir()}, {"drive.csv", "drive.kml", "drive_earth.kml", "drive.gpx"})
            self.assertIn("260 positions", output.getvalue())
            self.assertNotIn("reference", output.getvalue())
            for text, expected in ((nmea(points(rate=2)), "104 positions of the reference. Beside it: half of ours less than 0.1 m, 95 % less than 0.2 m"),
                                   ("", "0 positions of the reference. None at the same time as ours")):
                other = Path(folder, "drive.nmea")
                other.write_text(text)
                with mock.patch.object(sys, "argv", ["track_file", str(log), "--reference", str(other)]), \
                        contextlib.redirect_stdout(io.StringIO()) as output:
                    track_file_1_0.main()
                self.assertIn(expected, output.getvalue())
            log.write_text(HEADER)
            with mock.patch.object(sys, "argv", ["track_file", str(log)]), contextlib.redirect_stderr(io.StringIO()) as output:
                self.assertRaises(SystemExit, track_file_1_0.main)
            self.assertIn("no positions", output.getvalue())


if __name__ == "__main__":
    unittest.main()
