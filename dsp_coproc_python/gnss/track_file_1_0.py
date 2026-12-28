# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Where the receiver was, in files: a log while it drives, and from that what Google Earth, Google Maps and others show

    with TrackLog("drive.csv") as log:
        log.add(Point(time, 40.0, -3.7, 700.0, speed=13.2, heading=81.0, satellites=17, accuracy=1.4))
    python -m dsp_coproc_python.gnss.track_file_1_0 drive.csv        makes drive.kml, drive_earth.kml and drive.gpx
    ... drive.csv --reference drive.nmea                             the same, with the way of another receiver beside it

The log is a text file with one line for each position. Each line is given to the system at once, and is on the disk after a second at the
latest. So when the power of the car goes off, only the end is missing. A line that was not written completely is left out when it is read.

drive.kml is the way as plain lines, for Google Maps: in My Maps, "Import". It takes KML files of up to 5 MB, and may leave out folders, lines
of several parts and everything with a time (support.google.com/mymaps/answer/3024836). So there are few points where the way is straight.
drive_earth.kml is for Google Earth: the way coloured by the speed, and with its time control the drive itself. drive.gpx is for all other
programs. Both have every point.

The reference is a file of NMEA sentences, such as usrp_source --gps writes with the receiver on the board of the radio. It is also only right to
some metres, and has an antenna of its own.
"""
import argparse
import datetime
import io
import os
import time
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Iterable, Optional
from xml.sax.saxutils import escape

import numpy as np

SYNC = 1.0      # seconds after which a line is on the disk at the latest
LONGEST_END = 1 << 16  # bytes behind the last whole line. Some file systems leave zeros there
APART = 5.0     # seconds without a position, after which a new line begins: nobody knows the way between them
STRAIGHT = 0.5  # metres that the way in the KML may be beside the points
KMH = 3.6
MILE = 1609.344
EARTH = 6371e3  # metres, good enough for that
TOGETHER = 1.5  # seconds from one position of the reference to the next, between which its way is known
# m/s up to which a colour is used, and the colour as in KML: opacity, blue, green, red
COLOURS = ((1.0, "ffa0a0a0"), (10.0, "fff0a030"), (20.0, "ff50c050"), (30.0, "ff20c0f0"), (np.inf, "ff3040e0"))
REFERENCE_STYLE = '<Style id="reference"><LineStyle><color>ffff00ff</color><width>2</width></LineStyle></Style>'


@dataclass(frozen=True)
class Point:
    time: datetime.datetime    # UTC
    latitude: float            # degrees, WGS 84
    longitude: float
    height: float              # metres above the ellipsoid. That is not the height above the sea: they differ by up to 100 m
    speed: float = 0.0         # m/s over ground
    heading: float = 0.0       # degrees, 0 is north and 90 is east
    satellites: int = 0
    accuracy: float = 0.0      # metres, as the receiver estimates it. 0 if it does not

    def to_line(self) -> str:
        return (f"{self.time.isoformat(timespec='milliseconds')},{self.latitude:.8f},{self.longitude:.8f},{self.height:.2f},{self.speed:.2f},"
                f"{self.heading:.1f},{self.satellites},{self.accuracy:.1f}\n")

    @classmethod
    def from_line(cls, line: str) -> Optional["Point"]:
        """None if it is not a whole line"""
        parts = line.rstrip("\n").split(",")
        if not line.endswith("\n") or len(parts) != len(fields(cls)):
            return None
        try:
            return cls(datetime.datetime.fromisoformat(parts[0]), *map(float, parts[1:6]), int(parts[6]), float(parts[7]))
        except ValueError:
            return None


HEADER = ",".join(field.name for field in fields(Point)) + "\n"


class TrackLog:
    """Writes positions into a file. If there is one already, it goes on behind it"""

    def __init__(self, path: Path):
        self.path, self.synced = Path(path), 0.0
        self.file = open(self.path, "a+b", buffering=0)
        # If the power went off in the middle of a line, that has to go: its last number may look whole
        end = self.file.seek(0, io.SEEK_END)
        self.file.seek(max(0, end - LONGEST_END))
        tail = self.file.read()
        whole = end - len(tail) + tail.rfind(b"\n") + 1
        if whole < end:
            self.file.truncate(whole)
        if not whole:
            self.file.write(HEADER.encode())

    def add(self, point: Point) -> None:
        self.file.write(point.to_line().encode())
        if (now := time.monotonic()) - self.synced >= SYNC:
            os.fdatasync(self.file.fileno())
            self.synced = now

    def close(self) -> None:
        if not self.file.closed:
            os.fdatasync(self.file.fileno())
            self.file.close()

    def __enter__(self) -> "TrackLog":
        return self

    def __exit__(self, *_) -> None:
        self.close()


def read_log(path: Path) -> list:
    """All whole lines"""
    with open(path, encoding="ascii", errors="replace", newline="\n") as file:
        return [point for line in file if (point := Point.from_line(line)) is not None]


def pieces(points: Iterable[Point]) -> list:
    """Lists of points without a gap between them"""
    result = []
    for point in points:
        if not result or not 0 <= (point.time - result[-1][-1].time).total_seconds() <= APART:
            result.append([])
        result[-1].append(point)
    return result


def _flat(points: list) -> np.ndarray:
    """[point, 3] in metres, near the first one"""
    angles = np.radians([[point.latitude, point.longitude] for point in points])
    angles[:, 1] = np.unwrap(angles[:, 1])
    north, east = (EARTH * (angles - angles[0])).T
    return np.stack([north, east * np.cos(angles[0, 0]), [point.height for point in points]], axis=1)


def simplified(points: list, largest: float = STRAIGHT) -> list:
    """Without the points that are less than so many metres beside the line between those that stay: Douglas and Peucker"""
    if len(points) < 3:
        return list(points)
    flat, keep, waiting = _flat(points), {0, len(points) - 1}, [(0, len(points) - 1)]
    while waiting:
        first, last = waiting.pop()
        if last - first < 2:
            continue
        way, along = flat[first + 1:last] - flat[first], flat[last] - flat[first]
        length = along @ along
        part = np.clip(way @ along / length, 0, 1) if length else np.zeros(len(way))
        beside = np.linalg.norm(way - part[:, None] * along, axis=1)
        if beside.max() > largest:
            middle = first + 1 + int(beside.argmax())
            keep.add(middle)
            waiting += [(first, middle), (middle, last)]
    return [points[n] for n in sorted(keep)]


def distance(points: list) -> float:
    """Metres, without the gaps"""
    return float(sum(np.linalg.norm(np.diff(_flat(piece), axis=0), axis=1).sum() for piece in pieces(points)))


def _colour(speed: float) -> str:
    return next(colour for limit, colour in COLOURS if speed <= limit)


def _coordinates(point: Point) -> str:
    return f"{point.longitude:.7f},{point.latitude:.7f},{point.height:.1f}"


def _utc(moment: datetime.datetime) -> str:
    return moment.astimezone(datetime.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _line(points: list) -> str:
    return f"<LineString><tessellate>1</tessellate><coordinates>{' '.join(map(_coordinates, points))}</coordinates></LineString>"


def summary(points: list) -> str:
    seconds = (points[-1].time - points[0].time).total_seconds()
    fastest = max(point.speed for point in points)
    return (f"{distance(points) / 1000:.2f} km ({distance(points) / MILE:.2f} miles) in {datetime.timedelta(seconds=round(seconds))}, "
            f"at most {fastest * KMH:.0f} km/h ({fastest * 3600 / MILE:.0f} mph)")


def beside(points: list, reference: list) -> np.ndarray:
    """How many metres each point is beside where the reference was at this time. Only those for which it says so"""
    reference = sorted(reference, key=lambda point: point.time)
    if not points or len(reference) < 2:
        return np.zeros(0)
    begin = reference[0].time
    now, then = (np.array([(point.time - begin).total_seconds() for point in some]) for some in (points, reference))
    after = np.clip(np.searchsorted(then, now), 1, len(then) - 1)
    known = (now >= then[after - 1]) & (now <= then[after]) & (then[after] - then[after - 1] <= TOGETHER)
    here, there = (np.radians([[point.latitude, point.longitude] for point in some]) for some in (points, reference))
    there[:, 1] = np.unwrap(there[:, 1])
    way = here - np.stack([np.interp(now, then, angles) for angles in there.T], axis=1)
    way[:, 1] = (way[:, 1] + np.pi) % (2 * np.pi) - np.pi
    return EARTH * np.hypot(way[:, 0], way[:, 1] * np.cos(here[:, 0]))[known]


def _reference_lines(reference: list) -> list:
    return [f"<Placemark><name>Reference</name><styleUrl>#reference</styleUrl>{_line(simplified(part))}</Placemark>"
            for part in pieces(reference) if len(part) > 1]


def to_kml(points: list, name: str = "Drive", reference: Iterable[Point] = ()) -> str:
    """The way in one line for each part of it without a gap"""
    lines = ['<?xml version="1.0" encoding="UTF-8"?>', '<kml xmlns="http://www.opengis.net/kml/2.2">', f"<Document><name>{escape(name)}</name>",
             REFERENCE_STYLE, '<Style id="way"><LineStyle><color>ffe07020</color><width>4</width></LineStyle></Style>',
             *_reference_lines(reference)]
    parts = [part for part in pieces(points) if len(part) > 1]
    for number, part in enumerate(parts, 1):
        title = escape(name) + (f", part {number}" if len(parts) > 1 else "")
        lines.append(f"<Placemark><name>{title}</name><description>{summary(part)}</description><styleUrl>#way</styleUrl>"
                     f"{_line(simplified(part))}</Placemark>")
    return "\n".join([*lines, "</Document></kml>", ""])


def to_earth(points: list, name: str = "Drive", reference: Iterable[Point] = ()) -> str:
    """The way coloured by the speed, and the drive with its times"""
    parts, name = pieces(points), escape(name)
    lines = ['<?xml version="1.0" encoding="UTF-8"?>',
             '<kml xmlns="http://www.opengis.net/kml/2.2" xmlns:gx="http://www.google.com/kml/ext/2.2">', f"<Document><name>{name}</name>",
             "<Style id=\"car\"><IconStyle><Icon><href>http://maps.google.com/mapfiles/kml/shapes/cabs.png</href></Icon></IconStyle>"
             "<LineStyle><color>00000000</color></LineStyle></Style>", REFERENCE_STYLE]
    lines += [f'<Style id="{colour}"><LineStyle><color>{colour}</color><width>5</width></LineStyle></Style>' for _, colour in COLOURS]
    if points:
        lines.append(f"<description>{summary(points)}</description><Folder><name>By speed</name>")
        for part in parts:
            begin = 0
            for n in range(1, len(part) + 1):
                if n == len(part) or _colour(part[n].speed) != _colour(part[begin].speed):
                    piece = part[begin:n + 1]  # with the first one of the next colour, so that there is no gap
                    if len(piece) > 1:
                        lines.append(f"<Placemark><styleUrl>#{_colour(part[begin].speed)}</styleUrl>{_line(piece)}</Placemark>")
                    begin = n
        lines.append("</Folder>")
        lines.append('<Placemark><name>Replay</name><styleUrl>#car</styleUrl><gx:MultiTrack><gx:interpolate>0</gx:interpolate>')
        for part in parts:
            lines.append("<gx:Track>" + "".join(f"<when>{_utc(point.time)}</when>" for point in part)
                         + "".join(f"<gx:coord>{_coordinates(point).replace(',', ' ')}</gx:coord>" for point in part) + "</gx:Track>")
        lines.append("</gx:MultiTrack></Placemark>")
    lines += _reference_lines(reference)
    return "\n".join([*lines, "</Document></kml>", ""])


def to_gpx(points: list, name: str = "Drive", reference: Iterable[Point] = ()) -> str:
    lines = ['<?xml version="1.0" encoding="UTF-8"?>',
             '<gpx version="1.1" creator="dsp_coprocessor" xmlns="http://www.topografix.com/GPX/1/1">']
    for title, track in ((name, points), ("Reference", reference)):
        if title != name and not track:
            continue
        lines.append(f"<trk><name>{escape(title)}</name>")
        for part in pieces(track):
            lines.append("<trkseg>")
            lines += [f'<trkpt lat="{point.latitude:.8f}" lon="{point.longitude:.8f}"><ele>{point.height:.2f}</ele><time>{_utc(point.time)}</time>'
                      f"<sat>{point.satellites}</sat></trkpt>" for point in part]
            lines.append("</trkseg>")
        lines.append("</trk>")
    return "\n".join([*lines, "</gpx>", ""])


def main():
    from dsp_coproc_python.gnss.nmea_1_0 import read_positions  # pylint: disable=import-outside-toplevel  # which needs Point from here
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("log", type=Path)
    parser.add_argument("--name", help="for the files. The name of the log if left out")
    parser.add_argument("--reference", type=Path, help="NMEA sentences of another receiver on the same drive")
    arguments = parser.parse_args()
    points, reference = read_log(arguments.log), read_positions(arguments.reference) if arguments.reference else []
    if not points:
        parser.error(f"there are no positions in {arguments.log}")
    for ending, make in ((".kml", to_kml), ("_earth.kml", to_earth), (".gpx", to_gpx)):
        path = arguments.log.with_name(arguments.log.stem + ending)
        path.write_text(make(points, arguments.name or arguments.log.stem, reference), encoding="utf-8")
        print(f"{path}: {path.stat().st_size / 1e6:.2f} MB")
    print(f"{len(points)} positions, {summary(points)}")
    if arguments.reference:
        away = beside(points, reference)
        print(f"{len(reference)} positions of the reference. " + (
            f"Beside it: half of ours less than {np.median(away):.1f} m, 95 % less than {np.percentile(away, 95):.1f} m, all less than "
            f"{away.max():.1f} m, for {len(away)} positions" if len(away) else "None at the same time as ours"))


if __name__ == "__main__":
    main()
