# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""What the satellites say about the time: the subframes of GPS and the pages of Galileo

    GPS L1 C/A    LNAV, IS-GPS-200 20.3: every 6 seconds a word with the time
    Galileo E1-B  I/NAV, OS SIS ICD 4.3: a page every 2 seconds, and the time in some of them
    BeiDou B1C    not decoded: the secondary code of the pilot already gives the time, within 18 seconds

The orbits come from a file for now, see orbits_1_0.
"""
from typing import NamedTuple, Optional

import numpy as np

from dsp_coproc_python.gnss.orbits_1_0 import WEEK

GPS_BIT = 20            # periods of the code
GPS_PREAMBLE = (1, 0, 0, 0, 1, 0, 1, 1)
# Which data bits are in each of the six parity bits, and which of the last two bits of the word before
GPS_PARITY = ((0, (1, 2, 3, 5, 6, 10, 11, 12, 13, 14, 17, 18, 20, 23)), (1, (2, 3, 4, 6, 7, 11, 12, 13, 14, 15, 18, 19, 21, 24)),
              (0, (1, 3, 4, 5, 7, 8, 12, 13, 14, 15, 16, 19, 20, 22)), (1, (2, 4, 5, 6, 8, 9, 13, 14, 15, 16, 17, 20, 21, 23)),
              (1, (1, 3, 5, 6, 7, 9, 10, 14, 15, 16, 17, 18, 21, 22, 24)), (0, (3, 5, 6, 8, 9, 10, 11, 13, 15, 19, 22, 23, 24)))
GALILEO_SYNC = (0, 1, 0, 1, 1, 0, 0, 0, 0, 0)
GALILEO_PART = 250      # symbols: half a page
GALILEO_CRC = 0x1864CFB
GALILEO_TIME = {0: 108, 5: 85, 6: 105}  # word type -> first bit of the 20 bits with the time of week
GENERATORS = (0o171, 0o133)


class TimeMark(NamedTuple):
    record: int  # the period of the code that starts at this time
    time: int    # seconds of the week, by the clock of the satellite
    kind: int    # number of the subframe, or type of the word


def number(bits) -> int:
    return int("".join(map(str, bits)), 2)


def gps_word(bits: np.ndarray, before: np.ndarray) -> Optional[np.ndarray]:
    """The 24 data bits of a word of 30, None if its parity is wrong. before: the last two bits of the word before"""
    data = bits[:24] ^ before[1]
    parity = [(before[last] + sum(data[n - 1] for n in used)) % 2 for last, used in GPS_PARITY]
    return data if np.array_equal(parity, bits[24:]) else None


def gps_time(prompts: np.ndarray) -> list:
    """prompts: one sum for each period of the code, turned so that the signal is real. The sign does not matter"""
    values = prompts.real
    edge = max(range(GPS_BIT), key=lambda n: np.abs(_bits(values, n)).sum())
    received = (_bits(values, edge) < 0).astype(int)
    marks = []
    for start in range(2, len(received) - 59):
        for bits in (received, 1 - received):
            if tuple(bits[start:start + 8]) != GPS_PREAMBLE or gps_word(bits[start:start + 30], bits[start - 2:start]) is None:
                continue
            word = gps_word(bits[start + 30:start + 60], bits[start + 28:start + 30])
            if word is None:
                continue
            following, subframe = number(word[:17]) * 6, number(word[19:22])
            if following < WEEK and 1 <= subframe <= 5 and (following // 6 - 1) % 5 + 1 == subframe:
                marks.append(TimeMark(edge + start * GPS_BIT, (following - 6) % WEEK, subframe))
    return marks


def _bits(values: np.ndarray, edge: int) -> np.ndarray:
    count = (len(values) - edge) // GPS_BIT
    return values[edge:edge + count * GPS_BIT].reshape(count, GPS_BIT).sum(axis=1)


def _viterbi_tables() -> tuple:
    """For each state after a bit: the two states before it, and the two symbols from each of them as +1 and -1"""
    after = np.arange(64)
    before = np.stack([2 * (after & 31), 2 * (after & 31) + 1], axis=1)
    register = (after >> 5 << 6)[:, None] | before
    symbols = np.stack([1 - 2 * (np.bitwise_count(register & generator) & 1).astype(int) for generator in GENERATORS], axis=-1)
    return before, symbols * np.array([1, -1])  # the second one is sent inverted


VITERBI = _viterbi_tables()


def viterbi(symbols: np.ndarray) -> np.ndarray:
    """The bits of a convolutional code of rate 1/2 and length 7 that starts and ends with 0. symbols: positive for 0"""
    before, expected = VITERBI
    metric = np.full(64, -1e9)
    metric[0] = 0
    choices = []
    for pair in symbols.reshape(-1, 2):
        candidates = metric[before] + expected @ pair
        choice = candidates.argmax(axis=1)
        metric = candidates[np.arange(64), choice]
        choices.append(before[np.arange(64), choice])
    state, bits = 0, []
    for choice in reversed(choices):
        bits.append(state >> 5)
        state = choice[state]
    return np.array(bits[::-1])


def crc_24q(bits) -> int:
    register = 0
    for bit in [*bits, *[0] * 24]:
        register = register << 1 | int(bit)
        if register >> 24:
            register ^= GALILEO_CRC
    return register


def galileo_pages(symbols: np.ndarray) -> list:
    """(symbol where it starts, 128 bits of the word) of all pages whose checksum is right"""
    sync = 1 - 2 * np.array(GALILEO_SYNC)
    if len(symbols) < 2 * GALILEO_PART:
        return []
    match = np.convolve(symbols, sync[::-1], "valid")
    start = max(range(GALILEO_PART), key=lambda n: np.abs(match[n::GALILEO_PART]).mean())
    parts = []
    for at in range(start, len(symbols) - GALILEO_PART + 1, GALILEO_PART):
        part = symbols[at + len(sync):at + GALILEO_PART] * np.sign(match[at])
        parts.append((at, viterbi(part.reshape(8, 30).T.ravel())))
    pages = []
    for (at, even), (_, odd) in zip(parts, parts[1:]):
        if even[0] == 0 and odd[0] == 1 and even[1] == odd[1] == 0 and crc_24q([*even[:114], *odd[:82]]) == number(odd[82:106]):
            pages.append((at, np.concatenate([even[2:114], odd[2:18]])))
    return pages


def galileo_time(symbols: np.ndarray) -> list:
    """symbols: the data sum of each period of the code, turned so that the signal is real. The sign does not matter"""
    marks = []
    for at, word in galileo_pages(symbols):
        kind = number(word[:6])
        if kind in GALILEO_TIME and (kind != 0 or number(word[6:8]) == 2):
            marks.append(TimeMark(at, number(word[GALILEO_TIME[kind]:][:20]), kind))
    return marks
