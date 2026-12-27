# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The data of GLONASS L1OF, and its orbits: GLONASS ICD L1, L2, edition 5.1, chapters 3.3 and 4 and appendix 3

- A string takes 2 seconds: 85 bits of 20 ms, each times a meander of 10 + 10 ms, and then a time mark of 30 chips of 10 ms.
  Each bit is sent as the difference to the one before, so the sign of the signal does not matter. A Hamming code protects them.
- A frame has 15 strings, 30 seconds. The first four have the orbit, the clock and the number n of the satellite, its slot.
- String 1 has the time of day, string 4 the day in an interval of four years, and string 5 the number of this interval. Only all three
  give the time of the GPS week. So 32 seconds without errors are always enough for that, and 38 for an orbit; with luck it is 10.

The time of GLONASS is that of Moscow: UTC and 3 hours. GPS time is LEAP_SECONDS ahead of UTC.

The orbits are in PZ-90. Since the end of 2013 that is the version PZ-90.11, which is within centimetres of WGS 84. So its coordinates are
taken as they are. A recording from before that, with PZ-90.02, would be wrong by about 0.4 m.
"""
import datetime
import functools
from collections import Counter
from dataclasses import dataclass
from typing import NamedTuple, Optional

import numpy as np

from dsp_coproc_python.gnss.navigation_1_0 import Message, TimeMark, number
from dsp_coproc_python.gnss.orbits_1_0 import EARTH_RATE, LEAP_SECONDS, VALID, WEEK, week_difference, week_seconds
from dsp_coproc_python.gnss.signals_1_0 import PROMPT, Signal
from dsp_coproc_python.gnss.tracking_1_0 import Track

CHIP = 10                  # records of 1 ms in a half of the meander, and in a chip of the time mark
BITS, STRING = 85, 2000    # bits in a string, and records with the time mark
FRAME = 15                 # strings
TIME_MARK = 1 - 2 * np.array([int(chip) for chip in "111110001101110101000010010110"])
WRONG_CHIPS = 3            # that a time mark may have
DAY = 86400
MOSCOW = 3 * 3600          # seconds ahead of UTC
FIRST_YEAR = 1996          # of the first interval of four years
INTERVAL_DAYS = 1461       # in one of them

# The places in the string that each checksum adds up, besides its own bit: C1 to C7 of table 4.13
CHECKS = ((9, 10, 12, 13, 15, 17, 19, 20, 22, 24, 26, 28, 30, 32, 34, *range(35, 66, 2), *range(66, 85, 2)),
          (9, 11, 12, 14, 15, 18, 19, 21, 22, 25, 26, 29, 30, 33, 34, *(n for a in (*range(36, 65, 4), *range(67, 84, 4)) for n in (a, a + 1))),
          (*range(10, 13), *range(16, 20), *range(23, 27), *range(31, 35), *range(38, 42), *range(46, 50), *range(54, 58), *range(62, 66),
           *range(69, 73), *range(77, 81), 85),
          (*range(13, 20), *range(27, 35), *range(42, 50), *range(58, 66), *range(73, 81)),
          (*range(20, 35), *range(50, 66), *range(81, 86)), tuple(range(35, 66)), tuple(range(66, 86)))
# Which checksums a wrong bit changes -> its place
WRONG_BIT = {tuple(int(place == n + 1 or place in check) for n, check in enumerate(CHECKS)): place for place in (*range(1, 8), *range(9, 86))}

GRAVITY = 398600.4418e9    # of PZ-90, m^3/s^2
EARTH_RADIUS = 6378136.0   # m
FLATTENING = 1082625.75e-9  # J2, the second zonal harmonic of the field of gravity
STEP = 60                  # seconds, of the integration. The ICD finds no difference between 60 and 150
ORBIT_RADIUS = (24e6, 27e6)  # metres. Data that puts a satellite elsewhere is wrong


class SystemTime(NamedTuple):
    """The words of string 5 about the time, as they were sent"""
    interval: int    # N4, of four years, the first one from 1996
    day: int         # N^A, in this interval, from 1. That of the almanac: not always today
    to_utc: float    # tau_c, seconds: UTC of Russia is so much ahead of the time of GLONASS, without the three hours
    to_gps: float    # tau_GPS, seconds: GPS time is so much ahead of the time of GLONASS, without whole seconds


class String:
    """The 85 bits of a string whose checksums are right. The places are those of the ICD, which counts from the last bit that is sent"""

    def __init__(self, bits: np.ndarray):
        self.bits = bits  # in the order in which they are sent

    def word(self, first: int, last: int) -> int:
        return number(self.bits[BITS - last:BITS - first + 1])

    def signed(self, first: int, last: int) -> int:
        """The highest bit is the sign, and the others the size"""
        size = self.word(first, last - 1)
        return -size if self.word(last, last) else size

    @property
    def number(self) -> int:
        return self.word(81, 84)


@dataclass(frozen=True)
class GlonassOrbit:
    """An Orbit from a place, a speed and an acceleration at one time, see orbits_1_0"""
    satellite: str            # "R" and the slot, as in RINEX
    prn: int                  # the frequency channel
    reference_time: float     # seconds of the GPS week: t_b
    healthy: bool
    position: tuple           # metres, in the frame that turns with the Earth, PZ-90
    velocity: tuple           # metres a second
    acceleration: tuple       # metres a second squared, of the Moon and the Sun only
    clock: float              # seconds that the satellite is ahead: -tau_n
    clock_rate: float         # gamma_n

    @property
    def system(self) -> str:
        return "R"

    @property
    def possible(self) -> bool:
        return ORBIT_RADIUS[0] < np.linalg.norm(self.position) < ORBIT_RADIUS[1]

    @classmethod
    def from_rinex(cls, satellite: str, epoch: datetime.datetime, values: tuple) -> Optional["GlonassOrbit"]:
        """epoch: in UTC. values: all numbers after it, in the order of RINEX 3. None if no satellite can be there"""
        clock, clock_rate, _, x, vx, ax, health, y, vy, ay, channel, z, vz, az = values[:14]
        orbit = cls(satellite, int(channel), (week_seconds(epoch) + LEAP_SECONDS) % WEEK, health == 0, (x * 1e3, y * 1e3, z * 1e3),
                    (vx * 1e3, vy * 1e3, vz * 1e3), (ax * 1e3, ay * 1e3, az * 1e3), clock, clock_rate)
        return orbit if orbit.possible else None

    def valid(self, time: float) -> bool:
        return abs(week_difference(time, self.reference_time)) <= VALID["R"]

    def at(self, time: float) -> tuple[np.ndarray, float]:
        """The equations of motion of the ICD, A.3.1.2, integrated from the reference time. Relativity is in the clock already"""
        after = week_difference(time, self.reference_time)
        steps = int(after / STEP)
        state = _step(_whole_steps(self, steps), after - steps * STEP, np.array(self.acceleration))
        return state[:3], self.clock + self.clock_rate * after

    def group_delay(self, signal: Signal) -> float:
        """The clock is that of L1OF"""
        return 0.0


def _motion(state: np.ndarray, outside: np.ndarray) -> np.ndarray:
    """What the position and the velocity change in a second, in the frame that turns with the Earth. outside: of the Moon and the Sun"""
    x, y, z, vx, vy, _ = state
    turn = EARTH_RATE["R"]
    square = x * x + y * y + z * z
    pull = GRAVITY / square ** 1.5
    flat = 1.5 * FLATTENING * pull * EARTH_RADIUS ** 2 / square
    across = turn ** 2 - pull - flat * (1 - 5 * z * z / square)
    return np.array([*state[3:], across * x + 2 * turn * vy + outside[0], across * y - 2 * turn * vx + outside[1],
                     -(pull + flat * (3 - 5 * z * z / square)) * z + outside[2]])


def _step(state: np.ndarray, seconds: float, outside: np.ndarray) -> np.ndarray:
    """Runge and Kutta, fourth order"""
    a = _motion(state, outside)
    b = _motion(state + seconds / 2 * a, outside)
    c = _motion(state + seconds / 2 * b, outside)
    d = _motion(state + seconds * c, outside)
    return state + seconds / 6 * (a + 2 * b + 2 * c + d)


@functools.lru_cache(maxsize=256)
def _whole_steps(orbit: GlonassOrbit, steps: int) -> np.ndarray:
    """Kept, because a position asks for the same satellite at nearly the same time again and again"""
    state, outside = np.array(orbit.position + orbit.velocity), np.array(orbit.acceleration)
    for _ in range(abs(steps)):
        state = _step(state, np.copysign(STEP, steps), outside)
    return state


def checked(bits: np.ndarray) -> Optional[np.ndarray]:
    """The 85 bits of a string, with one wrong bit put right. None if more are wrong: 4.7 of the ICD"""
    at = np.array([0, *bits[::-1]])  # by the places of the ICD
    sums = tuple(int(at[n + 1] + at[list(check)].sum()) % 2 for n, check in enumerate(CHECKS))
    odd = int(at.sum()) % 2
    if not any(sums) and not odd:
        return bits
    if not odd or sums not in WRONG_BIT:
        return None
    bits = bits.copy()
    bits[BITS - WRONG_BIT[sums]] ^= 1
    return bits


def strings(prompts: np.ndarray) -> list:
    """[(record in which it starts, String)] of all that are complete and right. prompts: one sum for each period of the code, turned so that
    the signal is real. The sign does not matter"""
    total = np.concatenate([[0.0], np.cumsum(prompts.real, dtype=float)])
    chips = total[CHIP:] - total[:-CHIP]  # the sum of the 10 records from each one on
    length = len(TIME_MARK) * CHIP
    places = len(prompts) - length + 1
    if places < 1:
        return []
    match = sum(sign * chips[n * CHIP:n * CHIP + places] for n, sign in enumerate(TIME_MARK))
    # All time marks are at the same place in their 2 seconds
    folded = np.zeros(-(-places // STRING) * STRING)
    folded[:places] = np.abs(match)
    mark = int(folded.reshape(-1, STRING).sum(axis=0).argmax())
    found = []
    for start in range(mark - BITS * 2 * CHIP, places, STRING):
        end = start + BITS * 2 * CHIP
        if start < 0 or end >= places:
            continue
        agree = np.count_nonzero(np.sign(chips[end:end + length:CHIP]) == TIME_MARK * np.sign(match[end]))
        if agree < len(TIME_MARK) - WRONG_CHIPS:
            continue
        halves = chips[start:end:CHIP].reshape(BITS, 2)
        sent = (halves[:, 0] < halves[:, 1]).astype(int)
        bits = checked(np.concatenate([[0], sent[1:] ^ sent[:-1]]))  # the first bit is always 0
        if bits is not None:
            found.append((start, String(bits)))
    if not found:
        return []
    # A string whose number does not go with the others is wrong, whatever its checksums say
    begins = [(start // STRING - string.number) % FRAME for start, string in found]
    usual = Counter(begins).most_common(1)[0][0]
    return [entry for entry, begin in zip(found, begins) if begin == usual]


def frames(prompts: np.ndarray) -> dict:
    """Record in which the frame starts, which may be before the first one -> {number: String}"""
    result = {}
    for start, string in strings(prompts):
        if string.number:
            result.setdefault(start - (string.number - 1) * STRING, {})[string.number] = string
    return result


def system_time(string: String) -> SystemTime:
    """Of string 5"""
    return SystemTime(string.word(32, 36), string.word(70, 80), string.signed(38, 69) * 2 ** -31, string.signed(10, 31) * 2 ** -30)


def frame_times(found: dict) -> dict:
    """The key of frames() -> its GPS time, for those that say the time of day. None of them without a string 4 and a string 5"""
    def time_of_day(frame: dict) -> int:
        return frame[1].word(72, 76) * 3600 + frame[1].word(66, 71) * 60 + frame[1].word(65, 65) * 30

    numbered = [(start, interval) for start, frame in found.items() if 5 in frame and (interval := system_time(frame[5]).interval)]
    timed = [start for start, frame in found.items() if 1 in frame]
    dated = [start for start, frame in found.items() if 4 in frame and frame[4].word(16, 26)]
    if not numbered or not timed or not dated:
        return {}
    # The frame with the day and the one with the time of day may be different ones, and midnight between them
    start, other = min(((d, t) for d in dated for t in timed), key=lambda pair: abs(pair[0] - pair[1]))
    seconds = (time_of_day(found[other]) + (start - other) // 1000) % DAY
    number_of_day = found[start][4].word(16, 26)
    # The number of the interval may also be from another frame, and the end of four years between them
    fifth, interval = numbered[0]
    if number_of_day == 1 and seconds < (start - fifth) // 1000:
        interval += 1
    elif number_of_day == INTERVAL_DAYS and seconds + (fifth - start) // 1000 >= DAY:
        interval -= 1
    day = datetime.datetime(FIRST_YEAR + 4 * (interval - 1), 1, 1) + datetime.timedelta(number_of_day - 1)
    base = week_seconds(day) + seconds - MOSCOW + LEAP_SECONDS
    times = {}
    for frame in timed:
        expected = base + (frame - start) // 1000
        # What it says itself, also if that is not what is expected: then the receiver sees that something is wrong
        times[frame] = int(expected + _day_difference(time_of_day(found[frame]) + LEAP_SECONDS - MOSCOW, expected)) % WEEK
    return times


def _day_difference(a: float, b: float) -> float:
    return (a - b + DAY / 2) % DAY - DAY / 2


def health(found: dict) -> Optional[bool]:
    """found: from frames(). Each string 2 has it, the highest bit of B_n, and each string 3, l_n. Whoever was unhealthy once is not used"""
    said = [frame[n].word(place, place) for frame in found.values() for n, place in ((2, 80), (3, 65)) if n in frame]
    return not any(said) if said else None


def orbit(frame: dict, time: float, channel: int, healthy: bool) -> Optional[GlonassOrbit]:
    """From strings 1 to 4 of one frame, None if one is missing. time: GPS time at which the frame starts"""
    if not all(n in frame for n in (1, 2, 3, 4)):
        return None
    slot = frame[4].word(11, 15)
    axes = [frame[n] for n in (1, 2, 3)]
    # t_b is a time of day in quarters of an hour. It is never far from now
    reference = time + _day_difference(frame[2].word(70, 76) * 900 - MOSCOW + LEAP_SECONDS, time)
    result = GlonassOrbit(f"R{slot:02d}", channel, float(reference % WEEK), healthy,
                          tuple(string.signed(9, 35) * 2 ** -11 * 1e3 for string in axes),
                          tuple(string.signed(41, 64) * 2 ** -20 * 1e3 for string in axes),
                          tuple(string.signed(36, 40) * 2 ** -30 * 1e3 for string in axes),
                          -frame[4].signed(59, 80) * 2 ** -30, frame[3].signed(69, 79) * 2 ** -40)
    return result if slot and result.possible else None


def decode(track: Track) -> Message:
    found = frames(track.sums[:track.good.stop, PROMPT])
    times = frame_times(found)
    marks = [TimeMark(start + (n - 1) * STRING, (time + 2 * (n - 1)) % WEEK, n) for start, time in times.items() for n in found[start]]
    healthy = health(found)
    orbits = [orbit(found[start], time, track.prn, healthy) for start, time in times.items()]
    return Message(tuple(sorted(marks)), tuple(dict.fromkeys(entry for entry in orbits if entry is not None)), healthy=healthy)
