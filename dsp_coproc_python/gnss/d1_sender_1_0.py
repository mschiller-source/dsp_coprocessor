# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Makes the data that a satellite of BeiDou sends on B1I, D1: the reverse of d1_1_0, for the tests and for signals made here

The numbers of the ICD, BDS-SIS-ICD-B1I-3.0, are written here a second time and not taken from the decoder.
"""
from dataclasses import replace

import numpy as np

from dsp_coproc_python.gnss.orbits_1_0 import KeplerOrbit

NH = [0, 0, 0, 0, 0, 1, 0, 0, 1, 1, 0, 1, 0, 1, 0, 0, 1, 1, 1, 0]
PI = 3.1415926535898
# Figures 5-8 to 5-10: for each subframe name -> (first bit, number of bits) of each piece, where the first bit of the subframe is 1
PLACES = {
    1: {"SatH1": [(43, 1)], "AODC": [(44, 5)], "URAI": [(49, 4)], "WN": [(61, 13)], "toc": [(74, 9), (91, 8)], "TGD1": [(99, 10)],
        "TGD2": [(109, 4), (121, 6)], "a2": [(215, 11)], "a0": [(226, 7), (241, 17)], "a1": [(258, 5), (271, 17)], "AODE": [(288, 5)]},
    2: {"dn": [(43, 10), (61, 6)], "Cuc": [(67, 16), (91, 2)], "M0": [(93, 20), (121, 12)], "e": [(133, 10), (151, 22)],
        "Cus": [(181, 18)], "Crc": [(199, 4), (211, 14)], "Crs": [(225, 8), (241, 10)], "rootA": [(251, 12), (271, 20)],
        "toe": [(291, 2)]},
    3: {"toe": [(43, 10), (61, 5)], "i0": [(66, 17), (91, 15)], "Cic": [(106, 7), (121, 11)], "OmegaDot": [(132, 11), (151, 13)],
        "Cis": [(164, 9), (181, 9)], "IDOT": [(190, 13), (211, 1)], "Omega0": [(212, 21), (241, 11)], "omega": [(252, 11), (271, 21)]}}
# Tables 5-7, 5-10 and 5.2.4.10: field of KeplerOrbit, name above, number of bits, unit
SCALES = (("af0", "a0", 24, 2**-33), ("af1", "a1", 22, 2**-50), ("af2", "a2", 11, 2**-66), ("delay", "TGD1", 10, 0.1e-9),
          ("root_a", "rootA", 32, 2**-19), ("e", "e", 32, 2**-33), ("m0", "M0", 32, PI * 2**-31), ("delta_n", "dn", 16, PI * 2**-43),
          ("omega0", "Omega0", 32, PI * 2**-31), ("omega_dot", "OmegaDot", 24, PI * 2**-43), ("i0", "i0", 32, PI * 2**-31),
          ("i_dot", "IDOT", 14, PI * 2**-43), ("omega", "omega", 32, PI * 2**-31), ("cuc", "Cuc", 18, 2**-31), ("cus", "Cus", 18, 2**-31),
          ("crc", "Crc", 18, 2**-6), ("crs", "Crs", 18, 2**-6), ("cic", "Cic", 18, 2**-31), ("cis", "Cis", 18, 2**-31))


def parity(bits: list) -> list:
    """The rest of a long division by x^4 + x + 1"""
    rest = [*bits, 0, 0, 0, 0]
    for n in range(11):
        if rest[n]:
            for place in (0, 3, 4):
                rest[n + place] ^= 1
    return rest[11:]


def subframe(time: int, said: dict, rng) -> list:
    """300 bits. time: seconds of the week of BeiDou. What this subframe does not know is random"""
    kind = time // 6 % 5 + 1
    bits = rng.integers(0, 2, 301).tolist()  # bits[1] is the first one

    def put(value: int, pieces: list):
        digits = [value >> n & 1 for n in range(sum(count for _, count in pieces) - 1, -1, -1)]
        for first, count in pieces:
            bits[first:first + count], digits = digits[:count], digits[count:]

    put(0b11100010010, [(1, 11)])
    put(kind, [(16, 3)])
    put(time, [(19, 8), (31, 12)])
    for name, pieces in PLACES.get(kind, {}).items():
        value = said[name]
        if name == "toe":  # 17 bits, of which the first two are in subframe 2
            value = value >> 15 if kind == 2 else value & 0x7FFF
        put(value, pieces)
    bits = bits[1:]
    bits[26:30] = parity(bits[15:26])
    for start in range(30, 300, 30):
        one, two = bits[start:start + 11], bits[start + 11:start + 22]
        for n, block in enumerate((one, two)):
            bits[start + n:start + 30:2] = block + parity(block)
    return bits


def with_code(bits: list) -> np.ndarray:
    """What the code is multiplied by, for each period of it: each bit takes 20 of them, and has the code NH on it"""
    return (1.0 - 2 * np.array(bits)[:, None]) @ (1.0 - 2 * np.array([NH])) if len(bits) else np.zeros(0)


def exact(orbit: KeplerOrbit) -> KeplerOrbit:
    """The orbit as the message has it, whose numbers have fewer digits"""
    return replace(orbit, **{name: round(getattr(orbit, name) / scale) * scale for name, _, _, scale in SCALES})


def signs(orbit: KeplerOrbit, week: int, time: int, seconds: int, rng) -> np.ndarray:
    """What the code is multiplied by, for each period of it: from `time` on, in seconds of this GPS week"""
    said = {word: round(getattr(orbit, name) / scale) for name, word, _, scale in SCALES}
    # BeiDou counts 14 seconds less than GPS, and its weeks from the 1356th one of GPS on
    said |= {"toe": round((orbit.reference_time - 14) % 604800 / 8), "toc": round((orbit.clock_time - 14) % 604800 / 8),
             "SatH1": int(not orbit.healthy), "AODC": 1, "AODE": 1, "URAI": 0, "TGD2": 0}
    first = (time - 14) // 6 * 6
    bits = []
    for start in range(first, time - 14 + seconds, 6):
        bits += subframe(start % 604800, said | {"WN": week - 1356 + start // 604800}, rng)
    return with_code(bits).ravel()[(time - 14 - first) * 1000:][:seconds * 1000]
