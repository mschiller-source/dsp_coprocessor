# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The data of BeiDou B1I from satellites in medium and inclined orbits, D1: BDS-SIS-ICD-B1I-3.0, 5.2

A bit has 20 periods of the code, each times a chip of the second code NH. That also shows where a bit starts. A subframe has 300 bits,
takes 6 seconds, and says the second of the week at its start. Subframes 1 to 3 of 5 have the clock and the orbit, so it takes 18 to
30 seconds to get them.

A block of 15 bits has 4 of parity, BCH(15,11,1). They put any single error right, but for that very reason they cannot show that there
were more: whatever arrives is at most one bit away from something valid. So a time is only taken from blocks without an error, and an
orbit from subframes with one error at most.

The stationary satellites send D2, ten times as fast and without NH. It is not read, and their Message is empty.
"""
from dataclasses import fields
from typing import NamedTuple, Optional

import numpy as np

from dsp_coproc_python.gnss.navigation_1_0 import Item, Message, TimeMark, number, read_items, week_later
from dsp_coproc_python.gnss.orbits_1_0 import BEHIND_GPS, BEIDOU_STATIONARY, WEEK, KeplerOrbit
from dsp_coproc_python.gnss.signals_1_0 import PROMPT
from dsp_coproc_python.gnss.tracking_1_0 import Track

NH = "00000100110101001110"  # one chip for each period of the code
BIT = len(NH)                # periods of the code
PREAMBLE = (1, 1, 1, 0, 0, 0, 1, 0, 0, 1, 0)
SUBFRAME, SUBFRAME_SECONDS = 300, 6
SUPERFRAME = 720             # seconds. What subframes 1 to 3 say changes only when one starts: 5.2.4.9 and 5.2.4.12
MOST_ERRORS = 1              # in a subframe with a part of an orbit
FIRST_WEEK = 1356            # that of GPS in which BeiDou began to count
SEMICIRCLE = 3.1415926535898
BEIDOU_BEHIND = BEHIND_GPS["C"]

# What is in the bits of a subframe after the second of the week, without the parity: figures 5-8 to 5-10, tables 5-5, 5-7 and 5-10. The
# names are those of KeplerOrbit if it has them. The reference time begins in subframe 2 and ends in subframe 3. TGD2 is that of B2I
CONTENT = {
    1: (Item("health", 1), Item("aodc", 5), Item("accuracy", 4), Item("week", 13), Item("clock_time", 17, 8),
        Item("delay", 10, 1e-10, True), Item("tgd2", 10, 1e-10, True),
        *(Item(f"alpha{n}", 8, 2.0 ** power, True) for n, power in enumerate((-30, -27, -24, -24))),
        *(Item(f"beta{n}", 8, 2.0 ** power, True) for n, power in enumerate((11, 14, 16, 16))),
        Item("af2", 11, 2 ** -66, True), Item("af0", 24, 2 ** -33, True), Item("af1", 22, 2 ** -50, True), Item("aode", 5)),
    2: (Item("delta_n", 16, SEMICIRCLE * 2 ** -43, True), Item("cuc", 18, 2 ** -31, True), Item("m0", 32, SEMICIRCLE * 2 ** -31, True),
        Item("e", 32, 2 ** -33), Item("cus", 18, 2 ** -31, True), Item("crc", 18, 2 ** -6, True), Item("crs", 18, 2 ** -6, True),
        Item("root_a", 32, 2 ** -19), Item("toe_high", 2, 8 * 2 ** 15)),
    3: (Item("toe_low", 15, 8), Item("i0", 32, SEMICIRCLE * 2 ** -31, True), Item("cic", 18, 2 ** -31, True),
        Item("omega_dot", 24, SEMICIRCLE * 2 ** -43, True), Item("cis", 18, 2 ** -31, True), Item("i_dot", 14, SEMICIRCLE * 2 ** -43, True),
        Item("omega0", 32, SEMICIRCLE * 2 ** -31, True), Item("omega", 32, SEMICIRCLE * 2 ** -31, True))}
COMMON = 38  # bits before that: the preamble, 4 spare ones, 3 with the number of the subframe, 20 with the second of the week

# What an error in each bit of a block leaves behind: the rest of x^14 to x^0 divided by x^4 + x + 1
_RESTS = [1]
for _ in range(14):
    _RESTS.insert(0, _RESTS[0] << 1 ^ (0b10011 if _RESTS[0] & 8 else 0))


class Subframe(NamedTuple):
    record: int            # the period of the code in which it starts
    time: int              # seconds of the week of BeiDou at that moment
    number: int            # 1 to 5
    bits: Optional[tuple]  # all 224 without the parity, or None if it is cut off or has too many errors
    errors: int            # that were put right in them


def block(received) -> tuple:
    """(the 11 bits of a block of 15, whether one of the 15 was wrong)"""
    bits, rest = [int(bit) for bit in received], 0
    for bit, value in zip(bits, _RESTS):
        rest ^= bit * value
    if rest:
        bits[_RESTS.index(rest)] ^= 1
    return bits[:11], rest != 0


def word(received, first: bool) -> tuple:
    """(the bits of a word of 30 without the parity, how many of its blocks had an error). The first word of a subframe has 15 bits
    without any protection, and one block. The others have two blocks that take turns"""
    blocks = [received[15:]] if first else [received[0::2], received[1::2]]
    decoded = [block(b) for b in blocks]
    return [int(bit) for bit in received[:15] if first] + sum((bits for bits, _ in decoded), []), sum(wrong for _, wrong in decoded)


def subframes(prompts: np.ndarray) -> list:
    """prompts: one sum for each period of the code, turned so that the signal is real. The sign does not matter"""
    signs = np.array([1 - 2 * int(chip) for chip in NH])

    def bits(edge: int) -> np.ndarray:
        count = max(0, len(prompts) - edge) // BIT
        return prompts.real[edge:edge + count * BIT].reshape(count, BIT) @ signs

    edge = max(range(BIT), key=lambda n: np.abs(bits(n)).sum())
    either = (bits(edge) < 0).astype(int)
    found = []
    for start in range(len(either) - 59):
        received = either[start:start + SUBFRAME + len(PREAMBLE)] ^ either[start] ^ PREAMBLE[0]
        if tuple(received[:len(PREAMBLE)]) != PREAMBLE:
            continue
        words = [word(received[n:n + 30], n == 0) for n in range(0, min(len(received), SUBFRAME) // 30 * 30, 30)]
        data = sum((content for content, _ in words), [])
        kind, time = number(data[15:18]), number(data[18:COMMON])
        if words[0][1] + words[1][1] or time >= WEEK or time % SUBFRAME_SECONDS or time // SUBFRAME_SECONDS % 5 + 1 != kind:
            continue
        errors = sum(wrong for _, wrong in words)
        # If the carrier loop has slipped by half a turn, all that follows is inverted, and inverted blocks are valid too
        after = received[SUBFRAME:]
        whole = len(words) == 10 and errors <= MOST_ERRORS and sum(a != b for a, b in zip(after, PREAMBLE)) <= 1
        found.append(Subframe(edge + start * BIT, time, kind, tuple(data) if whole else None, errors))
    return found


def values(subframe: Subframe) -> dict:
    """What a whole subframe 1, 2 or 3 says, in seconds, metres and radians. The times are those of BeiDou"""
    return read_items(subframe.bits[COMMON:], CONTENT[subframe.number])


def health(found: list) -> Optional[bool]:
    """found: from subframes(). It may change at any time. Whoever was unhealthy once is not used"""
    said = [values(subframe)["health"] for subframe in found if subframe.bits is not None and subframe.number == 1]
    return not any(said) if said else None


def orbits(found: list, satellite: str) -> tuple:
    """found: from subframes(). The three parts of an orbit may come from different frames of a superframe"""
    whole = [subframe for subframe in found if subframe.bits is not None and subframe.number in CONTENT]
    parts, result = {}, []
    for subframe in whole:
        own = parts.setdefault(subframe.time // SUPERFRAME, {})
        if subframe.number not in own or subframe.errors < own[subframe.number].errors:
            own[subframe.number] = subframe
    for own in parts.values():
        if len(own) < len(CONTENT):
            continue
        said = {name: value for subframe in own.values() for name, value in values(subframe).items()}
        said["reference_time"] = (said["toe_high"] + said["toe_low"] + BEIDOU_BEHIND) % WEEK
        said["clock_time"] = (said["clock_time"] + BEIDOU_BEHIND) % WEEK
        said.update(satellite=satellite, healthy=health(found))
        orbit = KeplerOrbit(**{field.name: said[field.name] for field in fields(KeplerOrbit)})
        if orbit not in result:
            result.append(orbit)
    return tuple(result)


def week(found: list) -> Optional[int]:
    """found: from subframes(). The week of GPS at the last of them, None without a whole subframe 1"""
    for subframe in reversed(found):
        if subframe.bits is not None and subframe.number == 1:
            last = found[-1].time
            return week_later(values(subframe)["week"], subframe.time, last) + FIRST_WEEK + (last + BEIDOU_BEHIND) // WEEK
    return None


def decode(track: Track) -> Message:
    if track.satellite in BEIDOU_STATIONARY:
        return Message()
    found = subframes(track.sums[:track.good.stop, PROMPT])
    marks = tuple(TimeMark(subframe.record, (subframe.time + BEIDOU_BEHIND) % WEEK, subframe.number) for subframe in found)
    return Message(marks, orbits(found, track.satellite), week=week(found), healthy=health(found))
