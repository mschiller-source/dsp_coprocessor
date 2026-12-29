# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""What another GPS receiver says, in the sentences of NMEA 0183 that nearly all of them send

    reference = read_positions("drive.nmea")
    error = clock_error("drive.nmea")

usrp_source --gps writes such a file with the receiver on the board of the radio. Its positions show how good ours are, but nothing here needs
them. For the clock of the radio there are sentences of our own in it, as described at gps_log in usrp_source_1_0.cpp:

    $PDSPC,123519.00,-0.6640,10*6D      at 12:35:19 UTC the oscillator was 0.664 ppm too slow, over 10 seconds

Latest is for a file that grows, and also knows the satellites of the sentences GSV and GSA.
"""
import datetime
from functools import reduce
from pathlib import Path
from typing import Iterator, NamedTuple, Optional

from dsp_coproc_python.gnss.track_file_1_0 import Point

KNOT = 1852 / 3600    # m/s
CLOCK = "PDSPC"
MEASURED = "12345"    # the kinds of a position in GGA. Others are none, or are calculated from the last speed
NEWEST = 65536        # bytes at the end of a file, in which the last sentence about the clock is
WORST_CLOCK = 20e-6   # that a radio may have. If it is more, something else is wrong
SYSTEMS = ("GPS", "GLONASS", "Galileo", "BeiDou", "QZSS", "SBAS")
# Who sends a sentence, and the system ID at the end of GSA in NMEA 4.10 and later
TALKERS = {"GP": "GPS", "GL": "GLONASS", "GA": "Galileo", "GB": "BeiDou", "BD": "BeiDou", "GQ": "QZSS", "QZ": "QZSS",
           "1": "GPS", "2": "GLONASS", "3": "Galileo", "4": "BeiDou", "5": "QZSS"}
# The letters are those of RINEX, and the numbers too: what is taken from a number of NMEA. (system, lowest, highest, less, letter of RINEX, its system)
NUMBERS = (("GPS", 1, 32, 0, "G", "GPS"), ("GPS", 33, 64, 13, "S", "SBAS"),              # 33 is PRN 120, and S20
           ("GLONASS", 65, 96, 64, "R", "GLONASS"), ("GLONASS", 33, 64, 13, "S", "SBAS"),
           ("Galileo", 1, 36, 0, "E", "Galileo"), ("BeiDou", 1, 63, 0, "C", "BeiDou"),
           ("QZSS", 1, 10, 0, "J", "QZSS"), ("QZSS", 193, 202, 192, "J", "QZSS"))


def checksum(text: str) -> str:
    """Of all characters between $ and *"""
    return f"{reduce(int.__xor__, text.encode('ascii', 'replace'), 0):02X}"


def sentence(text: str) -> str:
    return f"${text}*{checksum(text)}\n"


def _fields(line: str) -> Optional[list]:
    """None if it is not a whole and right sentence. When the power went off, the first one of the next drive is behind a part of one"""
    text, star, given = line[line.rfind("$") + 1:].rstrip("\r\n").partition("*")
    return text.split(",") if star and given.upper() == checksum(text) and "$" in line else None


def sentences(path: Path) -> Iterator[list]:
    with open(path, encoding="ascii", errors="replace", newline="\n") as file:
        for line in file:
            if (fields := _fields(line)) is not None:
                yield fields


def _angle(value: str, side: str) -> float:
    """4807.03800, N: 48 degrees and 7.038 minutes"""
    whole = value.index(".") - 2
    return (int(value[:whole] or 0) + float(value[whole:]) / 60) * (-1 if side in "SW" else 1)


def _point(place: list, movement: list) -> Optional[Point]:
    """Of GGA, which has no date, and RMC, which has no height"""
    if place[6] not in MEASURED or not place[6] or movement[2] != "A":
        return None
    clock, date = movement[1], movement[9]
    midnight = datetime.datetime(2000 + int(date[4:6]), int(date[2:4]), int(date[:2]), tzinfo=datetime.timezone.utc)
    moment = midnight + datetime.timedelta(hours=int(clock[:2]), minutes=int(clock[2:4]), seconds=float(clock[4:]))
    # The height is given above the sea, and next to it how far the sea is above the ellipsoid
    return Point(moment, _angle(place[2], place[3]), _angle(place[4], place[5]), float(place[9]) + float(place[11] or 0),
                 float(movement[7] or 0) * KNOT, float(movement[8] or 0), int(place[7]))


def read_positions(path: Path) -> list:
    """The points of a file. How accurate they are the sentences do not say"""
    result, moment, parts = [], None, {}
    for fields in sentences(path):
        kind = fields[0][2:]
        if kind not in ("GGA", "RMC") or len(fields) < (12 if kind == "GGA" else 10):
            continue
        if fields[1] != moment:
            moment, parts = fields[1], {}
        parts[kind] = fields
        if len(parts) == 2:
            if (point := _point(parts["GGA"], parts["RMC"])) is not None:
                result.append(point)
            parts = {}
    return result


def clock_error(path: Path) -> Optional[float]:
    """By how much the oscillator of the radio ran too fast when it was last measured, such as 7e-7. None if nobody knows

    It also works while the file is written. Without an antenna the receiver on the board has no time, and there is nothing in the file."""
    try:
        with open(path, "rb") as file:
            file.seek(max(0, file.seek(0, 2) - NEWEST))
            lines = file.read().decode("ascii", "replace").split("\n")
    except OSError:
        return None
    for line in reversed(lines):
        fields = _fields(line)
        if fields is not None and fields[0] == CLOCK and len(fields) > 2:
            error = float(fields[2]) * 1e-6
            return error if abs(error) <= WORST_CLOCK else None
    return None


class Satellite(NamedTuple):
    system: str               # one of SYSTEMS
    name: str                 # as in RINEX, such as G05
    cn0: Optional[int]        # dB-Hz, None if there is no signal
    elevation: Optional[int]  # degrees, None if it is not known
    azimuth: Optional[int]
    used: bool                # for the position


class Fix(NamedTuple):
    time: datetime.datetime   # UTC
    latitude: float           # degrees
    longitude: float
    height: float             # metres above the sea. That of Point is above the ellipsoid
    hdop: Optional[float]
    used: int                 # satellites
    speed: float              # m/s


def _name(system: Optional[str], number: str) -> Optional[tuple]:
    """(system, name) of a satellite. system: None if the sentence does not say it, as GSA before NMEA 4.10. Then GPS comes first"""
    if number.isdigit():
        for own, lowest, highest, less, letter, result in NUMBERS:
            if system in (own, None) and lowest <= int(number) <= highest:
                return result, f"{letter}{int(number) - less:02d}"
    return None


def _whole(value: str) -> Optional[int]:
    return round(float(value)) if value else None


class Latest:
    """What the newest sentences say. The satellites are those of NMEA 4.11, and of older standards, which have no signal ID at the end of GSV

    A receiver sends GSV and GSA for all its satellites in one go, and other sentences in between. So the next ones after another sentence are a new
    list. It counts as soon as nothing is missing in it. `news` says how often there was something new of each kind, so that one sees how old the rest is.
    """

    def __init__(self):
        self.fix: Optional[Fix] = None
        self.clock: Optional[float] = None       # ppm, how much too fast the oscillator of the radio is
        self.news = {"satellites": 0, "fix": 0, "clock": 0}
        self._moment, self._parts = None, {}
        self._seen, self._has, self._missing = {}, {}, set()   # the list that is not complete yet
        self._used, self._begins, self._without = set(), set(), 0   # _begins: the kinds that begin a new list. _without: lists since the last GSA
        self._complete = {}

    def take(self, line: str) -> bool:
        """Whether this was a whole and right sentence"""
        fields = _fields(line)
        if fields is None:
            return False
        try:
            self._understand(fields)
        except (ValueError, IndexError):   # Its checksum is right, but not what is in it. The next one may be better
            pass
        return True

    @property
    def satellites(self) -> list:
        """By system and number"""
        found = [Satellite(system, name, *values, name in self._used) for (system, name), values in self._complete.items()]
        return sorted(found, key=lambda satellite: (SYSTEMS.index(satellite.system), satellite.name))

    def _understand(self, fields: list) -> None:
        kind = fields[0] if fields[0] == CLOCK else fields[0][2:]
        if kind == "GSV":
            self._take_view(fields)
        elif kind == "GSA":
            self._take_used(fields)
        else:
            self._begins = {"GSV", "GSA"}
        if kind == CLOCK:
            error = float(fields[2])
            self.clock = error if abs(error) <= WORST_CLOCK * 1e6 else None
            self.news["clock"] += 1
        elif kind in ("GGA", "RMC") and len(fields) >= (12 if kind == "GGA" else 10):
            self._take_place(kind, fields)

    def _take_place(self, kind: str, fields: list) -> None:
        if fields[1] != self._moment:
            self._moment, self._parts = fields[1], {}
        self._parts[kind] = fields
        if kind == "GGA" and (not fields[6] or fields[6] not in MEASURED) or kind == "RMC" and fields[2] != "A":
            self.fix = None
        elif len(self._parts) == 2 and (point := _point(self._parts["GGA"], self._parts["RMC"])) is not None:
            place = self._parts["GGA"]
            self.fix = Fix(point.time, point.latitude, point.longitude, float(place[9]), float(place[8]) if place[8] else None, point.satellites, point.speed)
            self.news["fix"] += 1

    def _take_view(self, fields: list) -> None:
        if "GSV" in self._begins:
            self._begins.remove("GSV")
            self._seen, self._has, self._missing = {}, {}, set()
            self._without += 1
            if self._without > 1:   # there was no GSA with the list before this one, so no satellite is used
                self._used = set()
        system, total, number = TALKERS.get(fields[0][:2]), int(fields[1]), int(fields[2])
        rest = len(fields) - 4
        signal = fields[-1] if rest % 4 == 1 else ""
        group = self._has.setdefault((fields[0], signal), set())
        group.add(number)
        self._missing.discard((fields[0], signal))
        if group != set(range(1, total + 1)):
            self._missing.add((fields[0], signal))
        for n in range(4, 4 + rest // 4 * 4, 4):
            name = _name(system, fields[n])
            if name is None:
                continue
            elevation, azimuth, strength = map(_whole, fields[n + 1:n + 4])
            _, _, before = self._seen.get(name, (None, None, None))    # the same one with another signal
            self._seen[name] = elevation, azimuth, max((value for value in (strength, before) if value is not None), default=None)
        if not self._missing:
            self._complete = {name: (strength, elevation, azimuth) for name, (elevation, azimuth, strength) in self._seen.items()}
            self.news["satellites"] += 1

    def _take_used(self, fields: list) -> None:
        if "GSA" in self._begins:
            self._begins.remove("GSA")
            self._used, self._without = set(), 0
        system = TALKERS.get(fields[18]) if len(fields) > 18 else TALKERS.get(fields[0][:2])
        self._used |= {name[1] for number in fields[3:15] if (name := _name(system, number)) is not None}
