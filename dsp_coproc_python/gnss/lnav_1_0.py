# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The data of GPS L1 C/A, LNAV: IS-GPS-200, 20.3

Every 6 seconds a subframe of 10 words, whose second one says the time. Subframes 1 to 3 are the orbit and the clock, and come again
every 30 seconds. Subframe 4 has 25 pages, so the one with the ionosphere comes every 12.5 minutes.
"""
from typing import NamedTuple, Optional

import numpy as np

from dsp_coproc_python.gnss.navigation_1_0 import Item, Message, TimeMark, number, read_items, week_later
from dsp_coproc_python.gnss.orbits_1_0 import WEEK, KeplerOrbit
from dsp_coproc_python.gnss.signals_1_0 import PROMPT
from dsp_coproc_python.gnss.tracking_1_0 import Track

GPS_BIT = 20            # periods of the code
GPS_SECOND = 1000       # the same
GPS_PREAMBLE = (1, 0, 0, 0, 1, 0, 1, 1)
# Which data bits are in each of the six parity bits, and which of the last two bits of the word before
GPS_PARITY = ((0, (1, 2, 3, 5, 6, 10, 11, 12, 13, 14, 17, 18, 20, 23)), (1, (2, 3, 4, 6, 7, 11, 12, 13, 14, 15, 18, 19, 21, 24)),
              (0, (1, 3, 4, 5, 7, 8, 12, 13, 14, 15, 16, 19, 20, 22)), (1, (2, 4, 5, 6, 8, 9, 13, 14, 15, 16, 17, 20, 21, 23)),
              (1, (1, 3, 5, 6, 7, 9, 10, 14, 15, 16, 17, 18, 21, 22, 24)), (0, (3, 5, 6, 8, 9, 10, 11, 13, 15, 19, 22, 23, 24)))
SEMICIRCLE = np.pi
# What is in the 192 data bits of words 3 to 10: figure 20-1, tables 20-I, 20-III and 20-X. The names are those of KeplerOrbit
SUBFRAMES = {
    1: (Item("week", 10), Item("", 6), Item("health", 6), Item("", 2 + 24 + 24 + 24 + 16), Item("delay", 8, 2 ** -31, True),
        Item("issue", 8),  # the lowest bits of the IODC. The two others are in word 3
        Item("clock_time", 16, 16), Item("af2", 8, 2 ** -55, True), Item("af1", 16, 2 ** -43, True), Item("af0", 22, 2 ** -31, True)),
    2: (Item("issue", 8), Item("crs", 16, 2 ** -5, True), Item("delta_n", 16, 2 ** -43 * SEMICIRCLE, True),
        Item("m0", 32, 2 ** -31 * SEMICIRCLE, True), Item("cuc", 16, 2 ** -29, True), Item("e", 32, 2 ** -33),
        Item("cus", 16, 2 ** -29, True), Item("root_a", 32, 2 ** -19), Item("reference_time", 16, 16)),
    3: (Item("cic", 16, 2 ** -29, True), Item("omega0", 32, 2 ** -31 * SEMICIRCLE, True), Item("cis", 16, 2 ** -29, True),
        Item("i0", 32, 2 ** -31 * SEMICIRCLE, True), Item("crc", 16, 2 ** -5, True), Item("omega", 32, 2 ** -31 * SEMICIRCLE, True),
        Item("omega_dot", 24, 2 ** -43 * SEMICIRCLE, True), Item("issue", 8), Item("i_dot", 14, 2 ** -43 * SEMICIRCLE, True))}
IONOSPHERE_PAGE = 56  # what page 18 of subframe 4 has in place of a satellite: table 20-V
IONOSPHERE = (Item("data", 2), Item("page", 6),
              *(Item(f"alpha{n}", 8, 2.0 ** power, True) for n, power in enumerate((-30, -27, -24, -24))),
              *(Item(f"beta{n}", 8, 2.0 ** power, True) for n, power in enumerate((11, 14, 16, 16))))


class Subframe(NamedTuple):
    record: int  # the period of the code that it starts with
    time: int    # seconds of the GPS week when it starts
    kind: int    # 1 to 5
    data: Optional[np.ndarray]  # the 192 data bits of words 3 to 10, None if one of them is wrong or not there

    @property
    def mark(self) -> TimeMark:
        return TimeMark(self.record, self.time, self.kind)


def gps_word(bits: np.ndarray, before: np.ndarray) -> Optional[np.ndarray]:
    """The 24 data bits of a word of 30, None if its parity is wrong. before: the last two bits of the word before

    With all 32 bits inverted the result is the same, so nobody has to know the sign.
    """
    data = bits[:24] ^ before[1]
    parity = [(before[last] + sum(data[n - 1] for n in used)) % 2 for last, used in GPS_PARITY]
    return data if np.array_equal(parity, bits[24:]) else None


def subframes(prompts: np.ndarray) -> list:
    """prompts: one sum for each period of the code, turned so that the signal is real. The sign does not matter, and may change"""
    values = prompts.real
    edge = max(range(GPS_BIT), key=lambda n: np.abs(_bits(values, n)).sum())
    received = (_bits(values, edge) < 0).astype(int)
    inverted = tuple(1 - bit for bit in GPS_PREAMBLE)
    found = []
    for start in range(2, len(received) - 59):
        if tuple(received[start:start + 8]) not in (GPS_PREAMBLE, inverted):
            continue
        words = [gps_word(received[at:at + 30], received[at - 2:at]) if at + 30 <= len(received) else None
                 for at in range(start, start + 300, 30)]
        if words[0] is None or words[1] is None:
            continue
        following, kind = number(words[1][:17]) * 6, number(words[1][19:22])
        if following < WEEK and 1 <= kind <= 5 and (following // 6 - 1) % 5 + 1 == kind:
            data = None if any(word is None for word in words) else np.concatenate(words[2:])
            found.append(Subframe(edge + start * GPS_BIT, (following - 6) % WEEK, kind, data))
    # Two words in the middle of an almanac may look like a start, with right parity. Only the real starts agree with each other
    begins = [(subframe.time * GPS_SECOND - subframe.record) % (WEEK * GPS_SECOND) for subframe in found]
    most = max(map(begins.count, begins), default=0)
    return [subframe for subframe, begin in zip(found, begins) if begins.count(begin) == most]


def _bits(values: np.ndarray, edge: int) -> np.ndarray:
    count = (len(values) - edge) // GPS_BIT
    return values[edge:edge + count * GPS_BIT].reshape(count, GPS_BIT).sum(axis=1)


def time_marks(prompts: np.ndarray) -> list:
    """prompts: as for subframes()"""
    return [subframe.mark for subframe in subframes(prompts)]


def health(found: list) -> Optional[bool]:
    """found: from subframes(). It may change with or without a new issue. Whoever was unhealthy once is not used"""
    said = [read_items(subframe.data, SUBFRAMES[1])["health"] for subframe in found if subframe.kind == 1 and subframe.data is not None]
    return not any(said) if said else None


def orbits(found: list, prn: int) -> tuple:
    """found: from subframes(). One orbit for each issue of which subframes 1 to 3 are there. That takes 18 to 30 seconds"""
    issues = {}  # number of the issue -> number of the subframe -> what each copy of it says
    for subframe in found:
        if subframe.kind in SUBFRAMES and subframe.data is not None:
            values = read_items(subframe.data, SUBFRAMES[subframe.kind])
            issues.setdefault(values.pop("issue"), {}).setdefault(subframe.kind, []).append(values)
    result = []
    for sent in issues.values():
        if len(sent) < len(SUBFRAMES):
            continue
        # The parity misses some errors. So with several copies, the one that comes most often
        values = {name: value for copies in sent.values() for name, value in max(copies, key=copies.count).items()}
        del values["week"], values["health"]
        result.append(KeplerOrbit(satellite=f"G{prn:02d}", healthy=health(found), **values))
    return tuple(result)


def ionosphere(found: list) -> Optional[tuple]:
    """found: from subframes(). The eight numbers of the last page 18 of subframe 4"""
    for subframe in reversed(found):
        if subframe.kind == 4 and subframe.data is not None:
            data, page, *numbers = read_items(subframe.data, IONOSPHERE).values()
            if data == 1 and page == IONOSPHERE_PAGE:
                return tuple(numbers)
    return None


def week(found: list) -> Optional[int]:
    """found: from subframes(). The lowest 10 bits, at the last of them"""
    for subframe in reversed(found):
        if subframe.kind == 1 and subframe.data is not None:
            return week_later(read_items(subframe.data, SUBFRAMES[1])["week"], subframe.time, found[-1].time) % 1024
    return None


def decode(track: Track) -> Message:
    found = subframes(track.sums[:track.good.stop, PROMPT])
    return Message(tuple(subframe.mark for subframe in found), orbits(found, track.prn), ionosphere(found), week(found),
                   health(found))
