# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Makes the data that a satellite of GLONASS sends on L1OF: the reverse of glonass_1_0, for the tests and for signals made here

The numbers of the interface document are written here a second time, and not taken from the decoder.
"""
import datetime
from dataclasses import replace
from typing import TYPE_CHECKING

import numpy as np

if TYPE_CHECKING:
    from dsp_coproc_python.gnss.glonass_1_0 import GlonassOrbit

# Table 4.13, as it is printed
PRINTED = ("9, 10, 12, 13, 15, 17, 19, 20, 22, 24, 26, 28, 30, 32, 34, 35, 37, 39, 41, 43, 45, 47, 49, 51, 53, 55, 57, 59, 61, 63, 65, 66, "
           "68, 70, 72, 74, 76, 78, 80, 82, 84",
           "9, 11, 12, 14, 15, 18, 19, 21, 22, 25, 26, 29, 30, 33, 34, 36, 37, 40, 41, 44, 45, 48, 49, 52, 53, 56, 57, 60, 61, 64, 65, 67, "
           "68, 71, 72, 75, 76, 79, 80, 83, 84",
           "10-12, 16-19, 23-26, 31-34, 38-41, 46-49, 54-57, 62-65, 69-72, 77-80, 85", "13-19, 27-34, 42-49, 58-65, 73-80",
           "20-34, 50-65, 81-85", "35-65", "66-85")
MARK = "111110001101110101000010010110"
# What is where in strings 1 to 5: first and last place, and a sign or not. Table 4.6 and 4.11
WORDS = {"m": (81, 84, False), "hour": (72, 76, False), "minute": (66, 71, False), "half": (65, 65, False), "tb": (70, 76, False),
         "place": (9, 35, True), "speed": (41, 64, True), "pull": (36, 40, True), "bad": (80, 80, False), "ill": (65, 65, False),
         "gamma": (69, 79, True), "tau": (59, 80, True), "slot": (11, 15, False), "day": (16, 26, False), "interval": (32, 36, False),
         "almanac": (70, 80, False), "utc": (38, 69, True), "gps": (10, 31, True)}


def places(text: str) -> list:
    parts = [part.split("-") for part in text.split(", ")]
    return [n for part in parts for n in range(int(part[0]), int(part[-1]) + 1)]


def encoded(**words) -> list:
    """The 85 bits of a string, the first one sent first"""
    at = [0] * 86
    for name, value in words.items():
        first, last, signed = WORDS[name]
        size, bits = abs(value), last - first + 1 - signed
        assert size < 1 << bits, name
        for n in range(bits):
            at[first + n] = size >> n & 1
        if signed:
            at[last] = int(value < 0)
    for n, text in enumerate(PRINTED):
        at[n + 1] = sum(at[place] for place in places(text)) % 2
    at[8] = sum(at) % 2
    return at[:0:-1]


def received(strings: list) -> np.ndarray:
    """One value for each millisecond"""
    values = []
    for bits in strings:
        level = 0
        for bit in bits:
            level ^= bit
            values += [1 - 2 * level] * 10 + [2 * level - 1] * 10
        values += [1 - 2 * int(chip) for chip in MARK for _ in range(10)]
    return np.array(values, float)


def exact(orbit: "GlonassOrbit") -> "GlonassOrbit":
    """The orbit as the message has it, whose numbers have fewer digits"""
    def rounded(values: tuple, scale: float) -> tuple:
        return tuple(round(value / scale) * scale for value in values)

    return replace(orbit, position=rounded(orbit.position, 1e3 / 2 ** 11), velocity=rounded(orbit.velocity, 1e3 / 2 ** 20),
                   acceleration=rounded(orbit.acceleration, 1e3 / 2 ** 30), clock=round(orbit.clock * 2 ** 30) / 2 ** 30,
                   clock_rate=round(orbit.clock_rate * 2 ** 40) / 2 ** 40)


def signs(orbit: "GlonassOrbit", week: int, time: int, seconds: int, rng) -> np.ndarray:
    """What the code is multiplied by, for each period of it: from `time` on, in seconds of this GPS week

    The almanac in strings 6 to 15 is left out: they have only their number. So rng has nothing to do.
    """
    moscow = datetime.datetime(1980, 1, 6) + datetime.timedelta(weeks=week, seconds=time - 18 + 3 * 3600)
    before = moscow.second % 30
    start = moscow - datetime.timedelta(seconds=before)
    after = (orbit.reference_time - time + 302400) % 604800 - 302400
    middle = moscow + datetime.timedelta(seconds=after)  # t_b
    axes = [{"place": round(place / 1e3 * 2 ** 11), "speed": round(speed / 1e3 * 2 ** 20), "pull": round(pull / 1e3 * 2 ** 30)}
            for place, speed, pull in zip(orbit.position, orbit.velocity, orbit.acceleration)]
    strings = []
    for n in range(-(-(before + seconds) // 30)):
        frame = start + datetime.timedelta(seconds=30 * n)
        interval = (frame.year - 1996) // 4
        day = (frame - datetime.datetime(1996 + 4 * interval, 1, 1)).days + 1
        said = [axes[0] | {"hour": frame.hour, "minute": frame.minute, "half": frame.second // 30},
                axes[1] | {"tb": (middle.hour * 60 + middle.minute) // 15, "bad": int(not orbit.healthy)},
                axes[2] | {"ill": int(not orbit.healthy), "gamma": round(orbit.clock_rate * 2 ** 40)},
                {"tau": round(-orbit.clock * 2 ** 30), "slot": int(orbit.satellite[1:]), "day": day},
                {"almanac": day, "interval": interval + 1, "utc": 0, "gps": 0}, *({} for _ in range(10))]
        strings += [encoded(m=number + 1, **words) for number, words in enumerate(said)]
    return received(strings).astype(int)[before * 1000:][:seconds * 1000]
