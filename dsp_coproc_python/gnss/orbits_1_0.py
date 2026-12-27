# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Where the satellites are, from what they broadcast

    orbits = Orbits.read(orbit_file(datetime.date(2022, 3, 27)))
    orbit = orbits.find("E21", time)      # the entry that is valid at this time
    position, clock = orbit.at(time)

All times are seconds of the GPS week. BeiDou counts 14 seconds less; that difference is only inside this module and in
Orbit.system_time. The formulas are those of IS-GPS-200, 20.3.3.4.3, which Galileo and the BeiDou satellites in medium and
inclined orbits share. The stationary satellites of BeiDou have others, so they are left out.
"""
import datetime
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import numpy as np

from dsp_coproc_python.gnss.codes_1_0 import data_folder
from dsp_coproc_python.gnss.signals_1_0 import SPEED_OF_LIGHT

WEEK = 604800
BEIDOU_BEHIND_GPS = 14  # seconds
GRAVITY = {"G": 3.986005e14, "E": 3.986004418e14, "C": 3.986004418e14}
EARTH_RATE = {"G": 7.2921151467e-5, "E": 7.2921151467e-5, "C": 7.292115e-5}
VALID = {"G": 7200, "E": 14400, "C": 7200}  # seconds from the reference time
LINES = {"G": 8, "E": 8, "C": 8, "J": 8, "I": 8, "S": 4}  # of an entry in RINEX 3. GLONASS has 4 or 5
BEIDOU_STATIONARY = {f"C{prn:02d}" for prn in (1, 2, 3, 4, 5, 59, 60, 61, 62, 63)}


def orbit_file(day: datetime.date) -> Path:
    return data_folder() / f"BRDC00IGS_R_{day:%Y%j}0000_01D_MN.rnx"


def week_difference(a: float, b: float) -> float:
    """a - b, when the week may have ended between them"""
    return (a - b + WEEK / 2) % WEEK - WEEK / 2


@dataclass(frozen=True)
class Orbit:
    satellite: str
    clock_time: float   # what af0 to af2 count from, in the time of the system
    values: tuple       # in the order of RINEX

    @property
    def system(self) -> str:
        return self.satellite[0]

    @property
    def reference_time(self) -> float:
        return self.values[11]

    @property
    def healthy(self) -> bool:
        health = int(self.values[24])
        return health & 0b111 == 0 if self.system == "E" else health == 0  # Galileo: the lowest three bits are those of E1-B

    @property
    def usable(self) -> bool:
        """Galileo has two messages with different clocks: only the one that is on E1 fits a receiver of E1"""
        return self.system != "E" or int(self.values[20]) & 0b101 != 0

    @property
    def group_delay(self) -> float:
        """Seconds. For Galileo that of E1 against E5b, which belongs to the clock in I/NAV. For BeiDou that of B1I: the one of B1C is
        only in the message of B1C, and differs by a few nanoseconds"""
        return self.values[26 if self.system == "E" else 25]

    def system_time(self, time: float) -> float:
        return time - BEIDOU_BEHIND_GPS if self.system == "C" else time

    def at(self, time: float) -> tuple:
        """Position in metres, in the frame that turns with the Earth, and how many seconds the clock is ahead for a user of L1"""
        (af0, af1, af2, _, crs, delta_n, m0, cuc, e, cus, root_a, toe, cic, omega0, cis, i0, crc, omega, omega_dot, i_dot) = self.values[:20]
        time = self.system_time(time)
        earth = EARTH_RATE[self.system]
        gravity = GRAVITY[self.system]
        a = root_a ** 2
        t = week_difference(time, toe)
        mean = m0 + (np.sqrt(gravity / a ** 3) + delta_n) * t
        anomaly = mean
        for _ in range(12):
            anomaly = mean + e * np.sin(anomaly)
        argument = np.arctan2(np.sqrt(1 - e * e) * np.sin(anomaly), np.cos(anomaly) - e) + omega
        s, c = np.sin(2 * argument), np.cos(2 * argument)
        u = argument + cus * s + cuc * c
        r = a * (1 - e * np.cos(anomaly)) + crs * s + crc * c
        i = i0 + i_dot * t + cis * s + cic * c
        node = omega0 + (omega_dot - earth) * t - earth * toe
        x, y = r * np.cos(u), r * np.sin(u)
        position = np.array([x * np.cos(node) - y * np.cos(i) * np.sin(node),
                             x * np.sin(node) + y * np.cos(i) * np.cos(node), y * np.sin(i)])
        relativity = -2 * np.sqrt(gravity) / SPEED_OF_LIGHT ** 2 * e * root_a * np.sin(anomaly)
        t = week_difference(time, self.clock_time)
        return position, af0 + af1 * t + af2 * t * t + relativity - self.group_delay


@dataclass
class Orbits:
    entries: dict      # satellite -> [Orbit]
    ionosphere: tuple  # the eight numbers of GPS, alpha and beta

    @classmethod
    def read(cls, path: Path) -> "Orbits":
        """A RINEX 3 file of navigation data"""
        header, _, body = Path(path).read_text().partition("END OF HEADER")
        numbers = {line[:4]: [_number(line[a:a + 12]) for a in range(5, 53, 12)] for line in header.splitlines()
                   if line[60:].startswith("IONOSPHERIC CORR") and line[:4] in ("GPSA", "GPSB")}
        ionosphere = tuple(numbers.get("GPSA", [0] * 4) + numbers.get("GPSB", [0] * 4))
        entries = {}
        lines = body.splitlines()[1:]
        at = 0
        while at < len(lines):
            count = LINES.get(lines[at][:1], 1)
            if lines[at][:1] == "R":
                count = 5 if lines[at + 4:at + 5] and lines[at + 4].startswith(" ") else 4
            satellite = lines[at][:3].replace(" ", "0")
            if satellite[:1] in GRAVITY and satellite not in BEIDOU_STATIONARY:
                fields = [line.ljust(80)[a:a + 19] for n, line in enumerate(lines[at:at + count])
                          for a in range(23 if n == 0 else 4, 80, 19)]
                year, month, day, hour, minute, second = map(int, lines[at][3:23].split())
                since = datetime.datetime(year, month, day, hour, minute, second) - datetime.datetime(1980, 1, 6)
                orbit = Orbit(satellite, since.total_seconds() % WEEK, tuple(map(_number, fields)))
                if orbit.usable:
                    entries.setdefault(satellite, []).append(orbit)
            at += count
        return cls(entries, ionosphere)

    def find(self, satellite: str, time: float) -> Optional[Orbit]:
        """The entry whose reference time is nearest, None if there is no valid one"""
        def age(orbit):
            return abs(week_difference(orbit.system_time(time), orbit.reference_time))
        best = min(self.entries.get(satellite, []), key=age, default=None)
        return best if best is not None and age(best) <= VALID[best.system] else None


def _number(text: str) -> float:
    text = text.strip().replace("D", "E")
    return float(text) if text else 0.0
