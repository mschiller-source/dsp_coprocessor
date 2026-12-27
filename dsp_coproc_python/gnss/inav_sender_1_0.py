# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Makes the data that a satellite of Galileo sends on E1, I/NAV: the reverse of inav_1_0, for the tests and for signals made here

The places of the numbers are written here a second time, from tables 42 to 46 of the Galileo OS SIS ICD: bits of the word, from 0 on.
"""
import math
from dataclasses import replace

import numpy as np

from dsp_coproc_python.gnss.orbits_1_0 import KeplerOrbit

# Name: type of the word, first bit, bits, scale, whether it has a sign
PLACES = {
    "reference_time": (1, 16, 14, 60, False), "m0": (1, 30, 32, math.pi / 2 ** 31, True), "e": (1, 62, 32, 2 ** -33, False),
    "root_a": (1, 94, 32, 2 ** -19, False),
    "omega0": (2, 16, 32, math.pi / 2 ** 31, True), "i0": (2, 48, 32, math.pi / 2 ** 31, True),
    "omega": (2, 80, 32, math.pi / 2 ** 31, True), "i_dot": (2, 112, 14, math.pi / 2 ** 43, True),
    "omega_dot": (3, 16, 24, math.pi / 2 ** 43, True), "delta_n": (3, 40, 16, math.pi / 2 ** 43, True),
    "cuc": (3, 56, 16, 2 ** -29, True), "cus": (3, 72, 16, 2 ** -29, True), "crc": (3, 88, 16, 2 ** -5, True),
    "crs": (3, 104, 16, 2 ** -5, True),
    "svid": (4, 16, 6, 1, False), "cic": (4, 22, 16, 2 ** -29, True), "cis": (4, 38, 16, 2 ** -29, True),
    "clock_time": (4, 54, 14, 60, False), "af0": (4, 68, 31, 2 ** -34, True), "af1": (4, 99, 21, 2 ** -46, True),
    "af2": (4, 120, 6, 2 ** -59, True),
    "delay": (5, 57, 10, 2 ** -32, True), "signal": (5, 69, 2, 1, False), "data": (5, 72, 1, 1, False),
    "week": (5, 73, 12, 1, False), "time": (5, 85, 20, 1, False)}


def put(word: list, first: int, count: int, value: int):
    word[first:first + count] = map(int, f"{value % (1 << count):0{count}b}")


def word(kind: int, rng, values: dict = None, issue: int = 0) -> list:
    """All that is not given is random"""
    bits = rng.integers(0, 2, 128).tolist()
    put(bits, 0, 6, kind)
    if kind <= 4:
        put(bits, 6, 10, issue)
    for name, (where, first, count, _, _) in PLACES.items():
        if where == kind:
            put(bits, first, count, values[name])
    return bits


def page(bits: list, rng) -> list:
    """The 500 symbols of a word, as 0 and 1"""
    even, odd = [0, 0, *bits[:112]], [1, 0, *bits[112:], *rng.integers(0, 2, 64).tolist()]
    register = 0
    for bit in [*even, *odd, *[0] * 24]:  # the remainder of a division, 5.1.9.4
        register = register << 1 | bit
        if register >> 24:
            register ^= sum(1 << n for n in (24, 23, 18, 17, 14, 11, 10, 7, 6, 5, 4, 3, 1, 0))
    symbols = []
    for part in (even, [*odd, *map(int, f"{register:024b}"), *rng.integers(0, 2, 8).tolist()]):
        memory, coded = [0] * 6, []
        for bit in [*part, *[0] * 6]:
            window = [bit, *memory]
            coded += [sum(window[n] for n in (0, 1, 2, 3, 6)) % 2, 1 - sum(window[n] for n in (0, 2, 3, 5, 6)) % 2]
            memory = window[:6]
        symbols += [0, 1, 0, 1, 1, 0, 0, 0, 0, 0, *(coded[row + column * 8] for row in range(8) for column in range(30))]
    return symbols


# The words of 30 seconds. All that are not orbit, clock or status are words 0 here, which have the time
ORDER = (2, 4, 0, 0, 0, 0, 0, 0, 0, 0, 1, 3, 5, 0, 0)


def exact(orbit: KeplerOrbit) -> KeplerOrbit:
    """The orbit as the message has it, whose numbers have fewer digits"""
    return replace(orbit, **{name: round(getattr(orbit, name) / scale) * scale for name, (_, _, _, scale, _) in PLACES.items()
                             if hasattr(orbit, name)})


def signs(orbit: KeplerOrbit, week: int, time: int, seconds: int, rng) -> np.ndarray:
    """What the code of E1-B is multiplied by, for each period of it: from `time` on, in seconds of this GPS week

    On E1 a page starts at an odd second.
    """
    values = {name: round(getattr(orbit, name) / scale) for name, (_, _, _, scale, _) in PLACES.items() if hasattr(orbit, name)}
    values |= {"svid": orbit.prn, "signal": 0 if orbit.healthy else 1, "data": 0}
    first = time - (time - 1) % 30
    symbols = []
    for n in range(-(-(time - first + seconds) // 2)):
        kind, start = ORDER[n % 15], first + 2 * n
        values |= {"week": (week + start // 604800 - 1024) % 4096, "time": start % 604800}
        bits = word(kind, rng, values, issue=1)
        if kind == 0:
            put(bits, 6, 2, 0b10)
            put(bits, 96, 12, values["week"])
            put(bits, 108, 20, values["time"])
        symbols += page(bits, rng)
    return (1 - 2 * np.array(symbols))[(time - first) * 250:][:seconds * 250]
