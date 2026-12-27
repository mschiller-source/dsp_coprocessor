# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Where the satellites are, from what they broadcast

    orbits = Orbits.read(orbit_file(datetime.date(2022, 3, 27)))
    orbit = orbits.find("E21", time)      # the entry that is valid at this time
    position, clock = orbit.at(time)

All times are seconds of the GPS week. BeiDou counts 14 seconds less, and GLONASS has UTC and 3 hours: whoever makes an Orbit, from a
file or from the signal, converts them. The rest of the receiver only knows what is in the protocol Orbit.

The formulas of KeplerOrbit are those of IS-GPS-200, 20.3.3.4.3, which Galileo and the BeiDou satellites in medium and inclined orbits
share. The stationary satellites of BeiDou have others, so they are left out. The orbits of GLONASS are in glonass_1_0.
"""
import datetime
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional, Protocol

import numpy as np

from dsp_coproc_python.gnss.codes_1_0 import data_folder
from dsp_coproc_python.gnss.signals_1_0 import SPEED_OF_LIGHT, Signal

WEEK = 604800
BEHIND_GPS = {"C": 14}  # seconds that the time of a system counts less. GLONASS has no weeks, see LEAP_SECONDS
LEAP_SECONDS = 18       # GPS time - UTC, since 2017
GRAVITY = {"G": 3.986005e14, "E": 3.986004418e14, "C": 3.986004418e14}
EARTH_RATE = {"G": 7.2921151467e-5, "E": 7.2921151467e-5, "C": 7.292115e-5, "R": 7.292115e-5}
VALID = {"G": 7200, "E": 14400, "C": 7200, "R": 1800}  # seconds from the reference time
LINES = {"G": 8, "E": 8, "C": 8, "J": 8, "I": 8, "S": 4}  # of an entry in RINEX 3. GLONASS has 4 or 5
BEIDOU_STATIONARY = {f"C{prn:02d}" for prn in (1, 2, 3, 4, 5, 59, 60, 61, 62, 63)}


def orbit_files(day: datetime.date) -> list:
    """The names it may have. In 2017 the archive only has it under the second one, without the numbers for the ionosphere"""
    return [data_folder() / f"BRDC00{source}_R_{day:%Y%j}0000_01D_MN.rnx" for source in ("IGS", "WRD")]


def orbit_file(day: datetime.date) -> Path:
    """The one that is there, or else the usual one"""
    files = orbit_files(day)
    return next((file for file in files if file.exists()), files[0])


def week_difference(a: float, b: float) -> float:
    """a - b, when the week may have ended between them"""
    return (a - b + WEEK / 2) % WEEK - WEEK / 2


def week_seconds(moment: datetime.datetime) -> float:
    """Since the start of the GPS week, in the same kind of time"""
    return (moment - datetime.datetime(1980, 1, 6)).total_seconds() % WEEK


class Orbit(Protocol):
    """What the receiver needs of an orbit. KeplerOrbit and GlonassOrbit have it"""

    @property
    def satellite(self) -> str:
        """As in RINEX: G05, E21, C24, or R and the slot"""

    @property
    def system(self) -> str:
        """The letter of it"""

    @property
    def prn(self) -> int:
        """The number in the Key of its signals, for GLONASS the frequency channel"""

    @property
    def healthy(self) -> bool:
        """The satellite says that it may be used"""

    @property
    def reference_time(self) -> float:
        """When it is most exact, in seconds of the GPS week"""

    def valid(self, time: float) -> bool:
        """time: here and below in seconds of the GPS week"""

    def at(self, time: float) -> tuple[np.ndarray, float]:
        """Position in metres, in the frame that turns with the Earth, and how many seconds the clock is ahead, relativity included. The
        group delay is not in it"""

    def group_delay(self, signal: Signal) -> float:
        """Seconds that this signal leaves the satellite later than its clock says. So its clock seems to be ahead by so much less"""


@dataclass(frozen=True)
class KeplerOrbit:
    """Of GPS, Galileo and BeiDou. The names are those of the interface documents, the units metres, seconds and radians"""
    satellite: str
    reference_time: float   # toe, in seconds of the GPS week
    clock_time: float       # toc, the same: what af0 to af2 count from
    healthy: bool
    delay: float            # TGD of GPS, BGD(E1,E5b) of Galileo, TGD1 of BeiDou
    af0: float
    af1: float
    af2: float
    root_a: float           # square root of the half axis
    e: float
    m0: float
    delta_n: float
    omega0: float
    omega_dot: float
    i0: float
    i_dot: float
    omega: float
    cuc: float
    cus: float
    crc: float
    crs: float
    cic: float
    cis: float

    @classmethod
    def from_rinex(cls, satellite: str, clock_time: float, values: tuple) -> Optional["KeplerOrbit"]:
        """clock_time: in the time of the system. values: all numbers after it, in the order of RINEX 3. None if they do not fit L1"""
        system = satellite[0]
        (af0, af1, af2, _, crs, delta_n, m0, cuc, e, cus, root_a, toe, cic, omega0, cis, i0, crc, omega, omega_dot, i_dot) = values[:20]
        # Galileo has two messages with different clocks: only the one that is on E1 fits a receiver of E1
        if system == "E" and int(values[20]) & 0b101 == 0:
            return None
        health = int(values[24])
        healthy = health & 0b111 == 0 if system == "E" else health == 0  # Galileo: the lowest three bits are those of E1-B
        delay = values[26 if system == "E" else 25]
        behind = BEHIND_GPS.get(system, 0)
        return cls(satellite, (toe + behind) % WEEK, (clock_time + behind) % WEEK, healthy, delay, af0, af1, af2, root_a, e, m0, delta_n,
                   omega0, omega_dot, i0, i_dot, omega, cuc, cus, crc, crs, cic, cis)

    @property
    def system(self) -> str:
        return self.satellite[0]

    @property
    def prn(self) -> int:
        return int(self.satellite[1:])

    def valid(self, time: float) -> bool:
        return abs(week_difference(time, self.reference_time)) <= VALID[self.system]

    def group_delay(self, signal: Signal) -> float:
        """For BeiDou always that of B1I: the one of B1C is only in the message of B1C, and differs by a few nanoseconds"""
        if signal.system != self.system:
            raise ValueError(f"{self.satellite} does not send {signal.name}")
        return self.delay

    def at(self, time: float) -> tuple[np.ndarray, float]:
        e = self.e
        earth = EARTH_RATE[self.system]
        gravity = GRAVITY[self.system]
        a = self.root_a ** 2
        t = week_difference(time, self.reference_time)
        anomaly = mean = self.m0 + (np.sqrt(gravity / a ** 3) + self.delta_n) * t
        for _ in range(12):
            anomaly = mean + e * np.sin(anomaly)
        argument = np.arctan2(np.sqrt(1 - e * e) * np.sin(anomaly), np.cos(anomaly) - e) + self.omega
        s, c = np.sin(2 * argument), np.cos(2 * argument)
        u = argument + self.cus * s + self.cuc * c
        r = a * (1 - e * np.cos(anomaly)) + self.crs * s + self.crc * c
        i = self.i0 + self.i_dot * t + self.cis * s + self.cic * c
        # omega0 belongs to the start of the week of the system
        node = self.omega0 + (self.omega_dot - earth) * t - earth * ((self.reference_time - BEHIND_GPS.get(self.system, 0)) % WEEK)
        x, y = r * np.cos(u), r * np.sin(u)
        position = np.array([x * np.cos(node) - y * np.cos(i) * np.sin(node),
                             x * np.sin(node) + y * np.cos(i) * np.cos(node), y * np.sin(i)])
        relativity = -2 * np.sqrt(gravity) / SPEED_OF_LIGHT ** 2 * e * self.root_a * np.sin(anomaly)
        t = week_difference(time, self.clock_time)
        return position, self.af0 + self.af1 * t + self.af2 * t * t + relativity


def nearest(entries: Iterable, time: float) -> Optional[Orbit]:
    """Of several orbits of a satellite the one whose reference time is nearest, None if there is no valid one"""
    best = min(entries, key=lambda orbit: abs(week_difference(time, orbit.reference_time)), default=None)
    return best if best is not None and best.valid(time) else None


@dataclass
class Orbits:
    entries: dict = field(default_factory=dict)  # satellite -> [Orbit]
    ionosphere: tuple = (0,) * 8                 # the eight numbers of GPS, alpha and beta
    day: Optional[datetime.date] = None          # of the file: the orbits themselves do not know their week

    @classmethod
    def read(cls, path: Path) -> "Orbits":
        """A RINEX 3 file of navigation data"""
        from dsp_coproc_python.gnss.glonass_1_0 import GlonassOrbit  # which itself needs this module

        header, _, body = Path(path).read_text().partition("END OF HEADER")
        numbers = {line[:4]: [_number(line[a:a + 12]) for a in range(5, 53, 12)] for line in header.splitlines()
                   if line[60:].startswith("IONOSPHERIC CORR") and line[:4] in ("GPSA", "GPSB")}
        ionosphere = tuple(numbers.get("GPSA", [0] * 4) + numbers.get("GPSB", [0] * 4))
        orbits = cls({}, ionosphere)
        lines = body.splitlines()[1:]
        days = Counter()  # there are also entries of the day before
        at = 0
        while at < len(lines):
            count = LINES.get(lines[at][:1], 1)
            if lines[at][:1] == "R":
                count = 5 if lines[at + 4:at + 5] and lines[at + 4].startswith(" ") else 4
            satellite = lines[at][:3].replace(" ", "0")
            if satellite[:1] in VALID and satellite not in BEIDOU_STATIONARY:
                fields = [line.ljust(80)[a:a + 19] for n, line in enumerate(lines[at:at + count])
                          for a in range(23 if n == 0 else 4, 80, 19)]
                year, month, day, hour, minute, second = map(int, lines[at][3:23].split())
                epoch = datetime.datetime(year, month, day, hour, minute, second)
                days[epoch.date()] += 1
                values = tuple(map(_number, fields))
                if satellite[0] == "R":
                    orbit = GlonassOrbit.from_rinex(satellite, epoch, values)
                else:
                    orbit = KeplerOrbit.from_rinex(satellite, week_seconds(epoch), values)
                if orbit is not None:
                    orbits.add(orbit)
            at += count
        orbits.day = max(days, key=days.get, default=None)
        return orbits

    def add(self, orbit: Orbit):
        self.entries.setdefault(orbit.satellite, []).append(orbit)

    def has(self, system: str) -> bool:
        return any(satellite[0] == system for satellite in self.entries)

    def find(self, satellite: str, time: float) -> Optional[Orbit]:
        """The entry whose reference time is nearest, None if there is no valid one"""
        return nearest(self.entries.get(satellite, []), time)

    def sending(self, system: str, prn: int, time: float) -> list:
        """The valid Orbit of each satellite with this number in its Key. Only for GLONASS there may be more than one, see Key"""
        names = [name for name, entries in self.entries.items() if name[0] == system and any(orbit.prn == prn for orbit in entries)]
        return [orbit for name in names if (orbit := self.find(name, time)) is not None and orbit.prn == prn]


def _number(text: str) -> float:
    text = text.strip().replace("D", "E")
    return float(text) if text else 0.0
