# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""What another GPS receiver says, in the sentences of NMEA 0183 that nearly all of them send

    reference = read_positions("drive.nmea")
    error = clock_error("drive.nmea")

usrp_source --gps writes such a file with the receiver on the board of the radio. Its positions show how good ours are, but nothing here needs
them. For the clock of the radio there are sentences of our own in it, as described at gps_log in usrp_source_1_0.cpp:

    $PDSPC,123519.00,-0.6640,10*6D      at 12:35:19 UTC the oscillator was 0.664 ppm too slow, over 10 seconds
"""
import datetime
from functools import reduce
from pathlib import Path
from typing import Iterator, Optional

from dsp_coproc_python.gnss.track_file_1_0 import Point

KNOT = 1852 / 3600    # m/s
CLOCK = "PDSPC"
MEASURED = "12345"    # the kinds of a position in GGA. Others are none, or are calculated from the last speed
NEWEST = 65536        # bytes at the end of a file, in which the last sentence about the clock is
WORST_CLOCK = 20e-6   # that a radio may have. If it is more, something else is wrong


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
