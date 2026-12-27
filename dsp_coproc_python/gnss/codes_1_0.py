# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The spreading codes of the GNSS signals on L1, as chips of 0 and 1

    GPS L1 C/A    gps_1_0.ca_code      IS-GPS-200, table 3-Ia
    Galileo E1    galileo_e1           tables of the Galileo OS SIS ICD, annex C. Not part of this repository, see below
    BeiDou B1C    beidou_b1c           BDS-SIS-ICD-B1C-1.0, chapter 5: Weil codes, made here from two numbers each
    BeiDou B1I    beidou_b1i           BDS-SIS-ICD-B1I-3.0, chapter 4: two shift registers
    GLONASS L1OF  glonass_l1of         GLONASS ICD L1, L2, edition 5.1, 3.3.2.1: one shift register, for all satellites

The codes of Galileo have no formula, and the terms of the document that has them do not go with the licence of this
repository. So scripts/fetch_gnss_data.py gets them from that document, for whoever runs it, into the folder data_folder().
"""
import functools
import os
import re
from pathlib import Path

import numpy as np

GALILEO_FILE = "galileo_e1_codes.txt"
GALILEO_CHIPS = 4092
GALILEO_SECONDARY = "0011100000001010110110010"  # CS25, the same for all satellites: 380AD90 hexadecimal, 25 chips
B1C_CHIPS, B1C_PRIME = 10230, 10243
B1C_SECONDARY_CHIPS, B1C_SECONDARY_PRIME = 1800, 3607

# Phase difference w and truncation point p for PRN 1 to 63: tables 5-2, 5-3 and 5-4
B1C_DATA = (
    (2678, 699), (4802, 694), (958, 7318), (859, 2127), (3843, 715), (2232, 6682), (124, 7850), (4352, 5495), (1816, 1162),
    (1126, 7682), (1860, 6792), (4800, 9973), (2267, 6596), (424, 2092), (4192, 19), (4333, 10151), (2656, 6297), (4148, 5766),
    (243, 2359), (1330, 7136), (1593, 1706), (1470, 2128), (882, 6827), (3202, 693), (5095, 9729), (2546, 1620), (1733, 6805),
    (4795, 534), (4577, 712), (1627, 1929), (3638, 5355), (2553, 6139), (3646, 6339), (1087, 1470), (1843, 6867), (216, 7851),
    (2245, 1162), (726, 7659), (1966, 1156), (670, 2672), (4130, 6043), (53, 2862), (4830, 180), (182, 2663), (2181, 6940),
    (2006, 1645), (1080, 1582), (2288, 951), (2027, 6878), (271, 7701), (915, 1823), (497, 2391), (139, 2606), (3693, 822),
    (2054, 6403), (4342, 239), (3342, 442), (2592, 6769), (1007, 2560), (310, 2502), (4203, 5072), (455, 7268), (4318, 341),
)
B1C_PILOT = (
    (796, 7575), (156, 2369), (4198, 5688), (3941, 539), (1374, 2270), (1338, 7306), (1833, 6457), (2521, 6254), (3175, 5644),
    (168, 7119), (2715, 1402), (4408, 5557), (3160, 5764), (2796, 1073), (459, 7001), (3594, 5910), (4813, 10060), (586, 2710),
    (1428, 1546), (2371, 6887), (2285, 1883), (3377, 5613), (4965, 5062), (3779, 1038), (4547, 10170), (1646, 6484),
    (1430, 1718), (607, 2535), (2118, 1158), (4709, 526), (1149, 7331), (3283, 5844), (2473, 6423), (1006, 6968), (3670, 1280),
    (1817, 1838), (771, 1989), (2173, 6468), (740, 2091), (1433, 1581), (2458, 1453), (3459, 6252), (2155, 7122), (1205, 7711),
    (413, 7216), (874, 2113), (2463, 1095), (1106, 1628), (1590, 1713), (3873, 6102), (4026, 6123), (4272, 6070), (3556, 1115),
    (128, 8047), (1200, 6795), (130, 2575), (4494, 53), (1871, 1729), (3073, 6388), (4386, 682), (4098, 5565), (1923, 7160),
    (1176, 2277),
)
B1C_SECONDARY = (
    (269, 1889), (1448, 1268), (1028, 1593), (1324, 1186), (822, 1239), (5, 1930), (155, 176), (458, 1696), (310, 26),
    (959, 1344), (1238, 1271), (1180, 1182), (1288, 1381), (334, 1604), (885, 1333), (1362, 1185), (181, 31), (1648, 704),
    (838, 1190), (313, 1646), (750, 1385), (225, 113), (1477, 860), (309, 1656), (108, 1921), (1457, 1173), (149, 1928),
    (322, 57), (271, 150), (576, 1214), (1103, 1148), (450, 1458), (399, 1519), (241, 1635), (1045, 1257), (164, 1687),
    (513, 1382), (687, 1514), (422, 1), (303, 1583), (324, 1806), (495, 1664), (725, 1338), (780, 1111), (367, 1706),
    (882, 1543), (631, 1813), (37, 228), (647, 2871), (1043, 2884), (24, 1823), (120, 75), (134, 11), (136, 63), (158, 1937),
    (214, 22), (335, 1768), (340, 1526), (661, 1402), (889, 1445), (929, 1680), (1002, 1290), (1149, 1245),
)
B1I_CHIPS = 2046
# Which stages of the second register are added for PRN 1 to 63: table 4-1
B1I_STAGES = (
    (1, 3), (1, 4), (1, 5), (1, 6), (1, 8), (1, 9), (1, 10), (1, 11), (2, 7), (3, 4), (3, 5), (3, 6), (3, 8), (3, 9), (3, 10), (3, 11),
    (4, 5), (4, 6), (4, 8), (4, 9), (4, 10), (4, 11), (5, 6), (5, 8), (5, 9), (5, 10), (5, 11), (6, 8), (6, 9), (6, 10), (6, 11), (8, 9),
    (8, 10), (8, 11), (9, 10), (9, 11), (10, 11), (1, 2, 7), (1, 3, 4), (1, 3, 6), (1, 3, 8), (1, 3, 10), (1, 3, 11), (1, 4, 5),
    (1, 4, 9), (1, 5, 6), (1, 5, 8), (1, 5, 10), (1, 5, 11), (1, 6, 9), (1, 8, 9), (1, 9, 10), (1, 9, 11), (2, 3, 7), (2, 5, 7),
    (2, 7, 9), (3, 4, 5), (3, 4, 9), (3, 5, 6), (3, 5, 8), (3, 5, 10), (3, 5, 11), (3, 6, 9),
)


def data_folder() -> Path:
    """Where the files are that are not part of the repository: $GNSS_DATA, or build/gnss in the repository"""
    return Path(os.environ.get("GNSS_DATA") or Path(__file__).resolve().parents[2] / "build" / "gnss")


@functools.lru_cache
def _legendre(prime: int) -> np.ndarray:
    chips = np.zeros(prime, np.uint8)
    chips[np.arange(1, prime, dtype=np.int64) ** 2 % prime] = 1
    return chips


def weil_code(prime: int, chips: int, difference: int, start: int) -> np.ndarray:
    """A Legendre sequence, exclusive or itself moved by `difference`, from chip `start` on, which counts from 1"""
    legendre = _legendre(prime)
    k = np.arange(chips) + start - 1
    return legendre[k % prime] ^ legendre[(k + difference) % prime]


def beidou_b1c(channel: str, prn: int) -> np.ndarray:
    """channel: "data" or "pilot" """
    return weil_code(B1C_PRIME, B1C_CHIPS, *{"data": B1C_DATA, "pilot": B1C_PILOT}[channel][prn - 1])


def beidou_b1c_secondary(prn: int) -> np.ndarray:
    """1800 chips, one for each period of the pilot. The first one is sent at a multiple of 18 seconds of BeiDou time"""
    return weil_code(B1C_SECONDARY_PRIME, B1C_SECONDARY_CHIPS, *B1C_SECONDARY[prn - 1])


@functools.lru_cache
def _galileo_table(path: Path) -> dict:
    if not path.exists():
        raise FileNotFoundError(f"{path} is missing. scripts/fetch_gnss_data.py gets the codes of Galileo")
    codes = {}
    for channel, prn, digits in re.findall(r"^E1([BC])\D*(\d+);([0-9A-F]+)$", path.read_text(), re.MULTILINE):
        bits = np.unpackbits(np.frombuffer(bytes.fromhex(digits + "0"), np.uint8))
        codes[channel, int(prn)] = bits[:GALILEO_CHIPS]
    if len(codes) != 100:
        raise ValueError(f"{path} has {len(codes)} codes instead of 100")
    return codes


def galileo_e1(channel: str, prn: int) -> np.ndarray:
    """channel: "B" for the data, "C" for the pilot"""
    return _galileo_table(data_folder() / GALILEO_FILE)[channel, prn]


def galileo_e1_secondary(_prn: int) -> np.ndarray:
    return np.array([int(chip) for chip in GALILEO_SECONDARY], np.uint8)


def beidou_b1i(prn: int) -> np.ndarray:
    """2046 chips, the first one sent at the start of a millisecond. The 20 chips of the second code, NH, are not in it: they are for
    the decoder in d1_1_0"""
    first, second, chips = [0, 1] * 5 + [0], [0, 1] * 5 + [0], []  # stage 1 is on the left
    for _ in range(B1I_CHIPS):
        chips.append((first[10] + sum(second[stage - 1] for stage in B1I_STAGES[prn - 1])) % 2)
        first = [sum(first[tap - 1] for tap in (1, 7, 8, 9, 10, 11)) % 2, *first[:-1]]
        second = [sum(second[tap - 1] for tap in (1, 2, 3, 4, 5, 8, 9, 11)) % 2, *second[:-1]]
    return np.array(chips, np.uint8)


def glonass_l1of(_prn: int = 0) -> np.ndarray:
    """511 chips, the same for all satellites: 1 + x^5 + x^9, out of stage 7"""
    stages, chips = [1] * 9, []
    for _ in range(511):
        chips.append(stages[6])
        stages = [stages[4] ^ stages[8], *stages[:-1]]
    return np.array(chips, np.uint8)
