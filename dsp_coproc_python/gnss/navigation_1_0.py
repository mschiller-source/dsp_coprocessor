# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""What a decoder gives: what a satellite has said about the time and about its orbit

Each kind of data has a module of its own with a function decode(track) -> Message:

    GPS L1 C/A     lnav_1_0
    Galileo E1-B   inav_1_0
    BeiDou B1I     d1_1_0
    GLONASS L1OF   glonass_1_0
    BeiDou B1C     none yet. The secondary code of its pilot gives the time, within 18 seconds

decode() gets the sums of all records in Track.sums, one for each period of the code, turned so that the signal is real. Without a pilot
nobody knows the sign, and it may change where the carrier loop has slipped. It uses only the records before track.good.stop, and
returns an empty Message if there is nothing. All times that leave a decoder are GPS time.
"""
from dataclasses import dataclass
from typing import NamedTuple, Optional

from dsp_coproc_python.gnss.orbits_1_0 import Orbit


class TimeMark(NamedTuple):
    record: int  # the period of the code, a place in Track.first, that starts at this time
    time: int    # seconds of the GPS week, by the clock of the satellite
    kind: int    # number of the subframe or string, or type of the word


@dataclass(frozen=True)
class Message:
    marks: tuple = ()                    # of TimeMark, in the order of their records
    # Of Orbit, in the order in which they came: complete ones only, with all parts from the same issue, and each one once
    orbits: tuple[Orbit, ...] = ()
    ionosphere: Optional[tuple] = None   # the eight numbers of GPS, alpha and beta, as in Orbits.ionosphere
    week: Optional[int] = None           # of GPS, at the last of the marks. GPS itself only gives the lowest 10 bits of it
    # What it says about itself, in all that was read, also without a complete orbit: False if it was unhealthy once, None if nothing came
    healthy: Optional[bool] = None


def week_later(week: int, said: float, now: float) -> int:
    """The week at `now`, when it was `week` at `said`. Both are seconds of the week, and `now` is less than a week later"""
    return week + (now < said)


def number(bits) -> int:
    """Without a sign, the highest bit first"""
    return int("".join(map(str, bits)), 2)


class Item(NamedTuple):
    """One number in a message"""
    name: str            # "" if nobody needs it
    bits: int
    scale: float = 1
    signed: bool = False  # two's complement


def read_items(bits, items: tuple) -> dict:
    """The numbers by their names. bits: they are in there one after the other, from the first bit on"""
    values, at = {}, 0
    for item in items:
        if item.name:
            value = number(bits[at:at + item.bits])
            if item.signed and value >> item.bits - 1:
                value -= 1 << item.bits
            values[item.name] = value * item.scale
        at += item.bits
    return values
