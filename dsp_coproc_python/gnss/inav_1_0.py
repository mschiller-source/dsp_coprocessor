# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The data of Galileo E1-B, I/NAV: OS SIS ICD, 4.3

A page with one word every 2 seconds, and the time in some of them. Words 1 to 4 are the orbit and the clock, word 5 has the group delay
and the health. They come again every 30 seconds.
"""
from typing import Optional

import numpy as np

from dsp_coproc_python.gnss.navigation_1_0 import Item, Message, TimeMark, number, read_items, week_later
from dsp_coproc_python.gnss.orbits_1_0 import KeplerOrbit
from dsp_coproc_python.gnss.signals_1_0 import PROMPT_DATA
from dsp_coproc_python.gnss.tracking_1_0 import Track

GALILEO_SYNC = (0, 1, 0, 1, 1, 0, 0, 0, 0, 0)
GALILEO_PART = 250      # symbols: half a page
GALILEO_CRC = 0x1864CFB
GALILEO_TIME = {0: 108, 5: 85, 6: 105}  # word type -> first bit of the 20 bits with the time of week
GENERATORS = (0o171, 0o133)
FIRST_WEEK = 1024       # of GPS, when Galileo began to count
SEMICIRCLE = np.pi
# What is in the words after their type: tables 42 to 46, 70, 73 and 75. The names are those of KeplerOrbit
WORDS = {
    1: (Item("issue", 10), Item("reference_time", 14, 60), Item("m0", 32, 2 ** -31 * SEMICIRCLE, True), Item("e", 32, 2 ** -33),
        Item("root_a", 32, 2 ** -19)),
    2: (Item("issue", 10), Item("omega0", 32, 2 ** -31 * SEMICIRCLE, True), Item("i0", 32, 2 ** -31 * SEMICIRCLE, True),
        Item("omega", 32, 2 ** -31 * SEMICIRCLE, True), Item("i_dot", 14, 2 ** -43 * SEMICIRCLE, True)),
    3: (Item("issue", 10), Item("omega_dot", 24, 2 ** -43 * SEMICIRCLE, True), Item("delta_n", 16, 2 ** -43 * SEMICIRCLE, True),
        Item("cuc", 16, 2 ** -29, True), Item("cus", 16, 2 ** -29, True), Item("crc", 16, 2 ** -5, True),
        Item("crs", 16, 2 ** -5, True)),
    4: (Item("issue", 10), Item("prn", 6), Item("cic", 16, 2 ** -29, True), Item("cis", 16, 2 ** -29, True),
        Item("clock_time", 14, 60), Item("af0", 31, 2 ** -34, True), Item("af1", 21, 2 ** -46, True), Item("af2", 6, 2 ** -59, True))}
STATUS = (Item("", 11 + 11 + 14 + 5 + 10), Item("delay", 10, 2 ** -32, True), Item("", 2), Item("signal", 2), Item("", 1),
          Item("data", 1), Item("week", 12))  # word 5. The delay is BGD(E1,E5b), signal and data are the health of E1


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


def words(symbols: np.ndarray) -> list:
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


def time_marks(found: list) -> list:
    """found: from words()"""
    marks = []
    for at, word in found:
        kind = number(word[:6])
        if kind in GALILEO_TIME and (kind != 0 or number(word[6:8]) == 2):
            marks.append(TimeMark(at, number(word[GALILEO_TIME[kind]:][:20]), kind))
    return marks


def health(found: list) -> Optional[bool]:
    """found: from words(). It is in word 5 and belongs to no issue. Whoever was unhealthy once is not used"""
    said = [read_items(word[6:], STATUS) for _, word in found if number(word[:6]) == 5]
    return not any(values["signal"] or values["data"] for values in said) if said else None


def orbits(found: list, prn: int) -> tuple:
    """found: from words(). One orbit for each issue of which words 1 to 4 are there, if there is also a word 5. That takes up to 30 s"""
    issues = {}  # number of the issue -> type of the word -> (where it starts, what it says)
    status = []
    for at, word in found:
        kind = number(word[:6])
        if kind == 5:
            status.append((at, read_items(word[6:], STATUS)))
        elif kind in WORDS:
            values = read_items(word[6:], WORDS[kind])
            issue = values.pop("issue")
            if values.pop("prn", prn) == prn:  # another one if this is a strong satellite that is heard with the wrong code
                issues.setdefault(issue, {}).setdefault(kind, (at, values))
    result = []
    for sent in issues.values():
        if len(sent) < len(WORDS) or not status:
            continue
        values = {name: value for _, part in sent.values() for name, value in part.items()}
        _, nearest = min(status, key=lambda entry: abs(entry[0] - sent[4][0]))
        result.append(KeplerOrbit(satellite=f"E{prn:02d}", healthy=health(found), delay=nearest["delay"], **values))
    return tuple(result)


def week(found: list) -> Optional[int]:
    """found: from words(). That of GPS, at the last of time_marks()"""
    marks = time_marks(found)
    for mark in reversed(marks):
        if mark.kind == 5:
            return week_later(read_items(dict(found)[mark.record][6:], STATUS)["week"] + FIRST_WEEK, mark.time, marks[-1].time)
    return None


def decode(track: Track) -> Message:
    found = words(track.sums[:track.good.stop, PROMPT_DATA].real)
    return Message(tuple(time_marks(found)), orbits(found, track.prn), week=week(found), healthy=health(found))
