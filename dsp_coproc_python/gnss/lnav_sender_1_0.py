# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Makes the data that a satellite of GPS sends, LNAV: the reverse of lnav_1_0, for the tests and for signals made here

The places of the numbers are written here a second time, as IS-GPS-200 has them in figure 20-1: bits of the subframe, from 1 on.
"""
import math
from dataclasses import replace

import numpy as np

from dsp_coproc_python.gnss.orbits_1_0 import KeplerOrbit

PARITY = ((29, "1 2 3 5 6 10 11 12 13 14 17 18 20 23"), (30, "2 3 4 6 7 11 12 13 14 15 18 19 21 24"),
          (29, "1 3 4 5 7 8 12 13 14 15 16 19 20 22"), (30, "2 4 5 6 8 9 13 14 15 16 17 20 21 23"),
          (30, "1 3 5 6 7 9 10 14 15 16 17 18 21 22 24"), (29, "3 5 6 8 9 10 11 13 15 19 22 23 24"))  # table 20-XIV
# Name: subframe, (first bit, last bit) of each part, scale, whether it has a sign
PLACES = {
    "week": (1, ((61, 70),), 1, False), "health": (1, ((77, 82),), 1, False), "delay": (1, ((197, 204),), 2 ** -31, True),
    "iodc": (1, ((83, 84), (211, 218)), 1, False), "clock_time": (1, ((219, 234),), 2 ** 4, False),
    "af2": (1, ((241, 248),), 2 ** -55, True), "af1": (1, ((249, 264),), 2 ** -43, True), "af0": (1, ((271, 292),), 2 ** -31, True),
    "iode2": (2, ((61, 68),), 1, False), "crs": (2, ((69, 84),), 2 ** -5, True), "delta_n": (2, ((91, 106),), math.pi / 2 ** 43, True),
    "m0": (2, ((107, 114), (121, 144)), math.pi / 2 ** 31, True), "cuc": (2, ((151, 166),), 2 ** -29, True),
    "e": (2, ((167, 174), (181, 204)), 2 ** -33, False), "cus": (2, ((211, 226),), 2 ** -29, True),
    "root_a": (2, ((227, 234), (241, 264)), 2 ** -19, False), "reference_time": (2, ((271, 286),), 2 ** 4, False),
    "cic": (3, ((61, 76),), 2 ** -29, True), "omega0": (3, ((77, 84), (91, 114)), math.pi / 2 ** 31, True),
    "cis": (3, ((121, 136),), 2 ** -29, True), "i0": (3, ((137, 144), (151, 174)), math.pi / 2 ** 31, True),
    "crc": (3, ((181, 196),), 2 ** -5, True), "omega": (3, ((197, 204), (211, 234)), math.pi / 2 ** 31, True),
    "omega_dot": (3, ((241, 264),), math.pi / 2 ** 43, True), "iode3": (3, ((271, 278),), 1, False),
    "i_dot": (3, ((279, 292),), math.pi / 2 ** 43, True)}
IONOSPHERE = ((69, 2 ** -30), (77, 2 ** -27), (91, 2 ** -24), (99, 2 ** -24), (107, 2 ** 11), (121, 2 ** 14), (129, 2 ** 16),
              (137, 2 ** 16))


def put(bits: list, parts: tuple, value: int):
    places = [n for first, last in parts for n in range(first, last + 1)]
    for n, bit in zip(places, f"{value % (1 << len(places)):0{len(places)}b}"):
        bits[n - 1] = int(bit)


def subframe(kind: int, rng, values: dict = None, ionosphere: tuple = None, page: int = 56) -> list:
    """300 bits. All that is not given is random. The time and the parity come in stream()"""
    bits = rng.integers(0, 2, 300).tolist()
    put(bits, ((1, 8),), 0b10001011)
    put(bits, ((50, 52),), kind)
    for name, value in (values or {}).items():
        if PLACES[name][0] == kind:
            put(bits, PLACES[name][1], value)
    if ionosphere:
        put(bits, ((61, 68),), 0b01 << 6 | page)
        for (first, _), value in zip(IONOSPHERE, ionosphere):
            put(bits, ((first, first + 7),), value)
    return bits


def stream(subframes: list, time: int) -> np.ndarray:
    """What is sent, 0 or 1, with two bits before it. time: when the first subframe starts, which has to fit its number"""
    sent = [0, 0]
    for n, bits in enumerate(subframes):
        put(bits, ((31, 47),), (time // 6 + n + 1) % 100800)
        for word in range(0, 300, 30):
            data, d29, d30 = bits[word:word + 24], *sent[-2:]
            sent += [bit ^ d30 for bit in data]
            sent += [({29: d29, 30: d30}[last] + sum(data[int(n) - 1] for n in used.split())) % 2 for last, used in PARITY]
    return np.array(sent)


def exact(orbit: KeplerOrbit) -> KeplerOrbit:
    """The orbit as the message has it, whose numbers have fewer digits"""
    return replace(orbit, **{name: round(getattr(orbit, name) / scale) * scale for name, (_, _, scale, _) in PLACES.items()
                             if hasattr(orbit, name)})


def signs(orbit: KeplerOrbit, week: int, time: int, seconds: int, rng, ionosphere: tuple = (0,) * 8) -> np.ndarray:
    """What the code is multiplied by, for each period of it: from `time` on, in seconds of this GPS week

    Each subframe 4 is page 18, the one with the ionosphere, which in reality is only one of 25. Subframe 5 is random.
    """
    values = {name: round(getattr(orbit, name) / scale) for name, (_, _, scale, _) in PLACES.items() if hasattr(orbit, name)}
    values |= {"week": week % 1024, "health": 0 if orbit.healthy else 0b100000, "iodc": 1, "iode2": 1, "iode3": 1}
    air = tuple(round(number / scale) for number, (_, scale) in zip(ionosphere, IONOSPHERE))
    before = time % 30
    frames = [subframe(n % 5 + 1, rng, values, air if n % 5 == 3 else None) for n in range(-(-(before + seconds) // 6))]
    bits = stream(frames, time - before)[2:]
    return np.repeat(1 - 2 * bits, 20)[before * 1000:][:seconds * 1000]
