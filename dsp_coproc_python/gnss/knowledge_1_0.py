# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""What a receiver knows when it follows no satellite: their orbits, where it is, and how fast its clock runs. It can be kept on the disk

With it the next start is a warm one: the satellites that must be up are looked for first, where they must be, and nobody has to wait for
their orbits, which take half a minute.
"""
import datetime
import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Optional

import numpy as np

from dsp_coproc_python.gnss.glonass_1_0 import GlonassOrbit
from dsp_coproc_python.gnss.orbits_1_0 import LEAP_SECONDS, WEEK, KeplerOrbit, Orbit, Orbits
from dsp_coproc_python.gnss.position_1_0 import look

GPS_BEGIN = datetime.datetime(1980, 1, 6, tzinfo=datetime.timezone.utc)
KINDS = {"kepler": KeplerOrbit, "glonass": GlonassOrbit}
OLDEST = 6 * 3600.0  # seconds: orbits that are older are of no use, and a week later they would seem to be valid again


def gps_seconds(moment: datetime.datetime) -> float:
    """Since GPS began"""
    return (moment - GPS_BEGIN).total_seconds() + LEAP_SECONDS


def write_whole(path: Path, text: str) -> None:
    """Whenever the power goes off, the file is either the old one or the new one"""
    new = Path(f"{path}.new")
    with open(new, "w", encoding="ascii") as file:
        file.write(text)
        file.flush()
        os.fsync(file.fileno())
    os.replace(new, path)


@dataclass
class Knowledge:
    orbits: Orbits = field(default_factory=Orbits)   # from a file, or an earlier run
    decoded: Orbits = field(default_factory=Orbits)  # from the satellites
    unhealthy: set = field(default_factory=set)      # (system, PRN)
    place: Optional[np.ndarray] = None               # metres, where it was the last time
    drift: float = 0.0                               # seconds that the clock of the receiver loses in a second
    time: Optional[float] = None                     # gps_seconds() of the last position

    @property
    def ionosphere(self) -> tuple:
        return self.decoded.ionosphere if any(self.decoded.ionosphere) else self.orbits.ionosphere

    def orbit(self, system: str, prn: int, time: float, place: Optional[np.ndarray] = None) -> Optional[Orbit]:
        """The satellite that sends with this number: of the two on a channel of GLONASS the one that is up"""
        found = self.decoded.sending(system, prn, time) or self.orbits.sending(system, prn, time)
        if len(found) < 2:
            return found[0] if found else None
        return None if place is None else max(found, key=lambda orbit: look(orbit, time, place, self.ionosphere).elevation)

    def forget_old(self, now: float) -> None:
        """now: gps_seconds(), once it is known for sure"""
        if self.time is not None and not -OLDEST < now - self.time < OLDEST:
            self.orbits = Orbits()

    def to_text(self) -> str:
        """With the newest orbit of each satellite"""
        orbits = {}
        for source in (self.orbits, self.decoded):
            for satellite, entries in source.entries.items():
                newest = entries[-1]
                kind = next(name for name, kind in KINDS.items() if isinstance(newest, kind))
                orbits[satellite] = {"kind": kind, **asdict(newest)}
        content = {"time": self.time, "drift": self.drift, "place": None if self.place is None else list(map(float, self.place)),
                   "ionosphere": list(self.ionosphere), "orbits": orbits}
        return json.dumps(content, default=float)

    def save(self, path: Path) -> None:
        write_whole(path, self.to_text())

    @classmethod
    def load(cls, path: Path) -> "Knowledge":
        """An empty one if there is no file, or if nobody can read it"""
        try:
            content = json.loads(Path(path).read_text(encoding="ascii"))
            knowledge = cls(place=None if content["place"] is None else np.array(content["place"], float), drift=content["drift"], time=content["time"])
            knowledge.orbits.ionosphere = tuple(content["ionosphere"])
            for entry in content["orbits"].values():
                values = {name: tuple(value) if isinstance(value, list) else value for name, value in entry.items() if name != "kind"}
                knowledge.orbits.add(KINDS[entry["kind"]](**values))
            return knowledge
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return cls()

    def visible(self, system: str, prn: int, now: float, lowest: float) -> Optional[Orbit]:
        """Of the satellite with this number, if it is up at the last place. now: gps_seconds(), which may be wrong by minutes"""
        if self.place is None or self.time is None or not -OLDEST < now - self.time < OLDEST:
            return None
        orbit = self.orbit(system, prn, now % WEEK, self.place)
        return orbit if orbit is not None and orbit.healthy and look(orbit, now % WEEK, self.place, (0,) * 8).elevation >= lowest else None
