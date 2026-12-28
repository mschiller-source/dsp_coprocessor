# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""A drive that is made up: where the antenna is at each moment, for the signals of signal_generator_1_0

    drive = Drive((40.0, -3.7, 700.0), [Leg(5, 0), Leg(12, 44.7), Leg(20, 44.7, turn=90), Leg(8, 0)])
    sky = Sky(orbits, start, drive, seconds=45)

The speed and the direction change smoothly within a leg, and so does the acceleration nearly everywhere. The height stays the same.
"""
from typing import Iterable, NamedTuple, Union

import numpy as np
from scipy.interpolate import CubicHermiteSpline

from dsp_coproc_python.gnss.position_1_0 import EARTH_FLATNESS, EARTH_RADIUS, from_geodetic

MPH = 0.44704   # m/s
STEP = 0.01     # seconds, of the sum over the speed


class Leg(NamedTuple):
    seconds: float
    speed: float       # m/s, at its end
    turn: float = 0.0  # degrees to the right, from its beginning to its end


class Drive:
    """place: latitude and longitude in degrees, and height in metres. heading: degrees, 0 is north and 90 is east. speed: m/s, both at the start

    Behind the last leg it goes straight on, with the speed at its end.
    """

    def __init__(self, place: tuple, legs: Iterable[Leg], heading: float = 0.0, speed: float = 0.0):
        self.latitude, self.longitude, self.height = np.radians(place[0]), np.radians(place[1]), place[2]
        self.legs = tuple(legs)
        self.seconds = sum(leg.seconds for leg in self.legs)
        times, speeds, headings, begin = [np.zeros(1)], [np.full(1, float(speed))], [np.full(1, float(heading))], 0.0
        for leg in self.legs:
            part = np.arange(1, max(2, round(leg.seconds / STEP) + 1)) / max(1, round(leg.seconds / STEP))
            smooth = part ** 2 * (3 - 2 * part)
            times.append(begin + part * leg.seconds)
            speeds.append(speeds[-1][-1] + (leg.speed - speeds[-1][-1]) * smooth)
            headings.append(headings[-1][-1] + leg.turn * smooth)
            begin += leg.seconds
        times, speeds, headings = map(np.concatenate, (times, speeds, headings))
        headings = np.radians(headings)
        self._last = times[-1]
        velocity = np.stack([speeds * np.cos(headings), speeds * np.sin(headings)], axis=1)  # north and east
        steps = np.diff(times)[:, None] * (velocity[1:] + velocity[:-1]) / 2
        way = np.concatenate([np.zeros((1, 2)), np.cumsum(steps, axis=0)])
        self._way = CubicHermiteSpline(times, way, velocity)
        across = EARTH_RADIUS / np.sqrt(1 - EARTH_FLATNESS * np.sin(self.latitude) ** 2)
        along = across * (1 - EARTH_FLATNESS) / (1 - EARTH_FLATNESS * np.sin(self.latitude) ** 2)
        self._radii = np.array([along + self.height, (across + self.height) * np.cos(self.latitude)])

    def _flat(self, seconds: np.ndarray, derivative: int = 0) -> np.ndarray:
        """[time, north and east] in metres"""
        inside = np.clip(seconds, 0, self._last)
        after = seconds - inside
        if derivative:
            return self._way(inside, derivative) * (1 if derivative == 1 else (after == 0)[:, None])
        return self._way(inside) + self._way(inside, 1) * after[:, None]

    def geodetic(self, seconds: Union[float, np.ndarray]) -> np.ndarray:
        """[time, latitude and longitude in degrees and height in metres]"""
        flat = self._flat(np.atleast_1d(np.asarray(seconds, float)))
        angles = np.degrees([self.latitude, self.longitude] + flat / self._radii)
        return np.column_stack([angles, np.full(len(angles), float(self.height))])

    def at(self, seconds: Union[float, np.ndarray]) -> np.ndarray:
        """The position in metres, in the frame that turns with the Earth: 3 numbers for one time, [time, 3] for several"""
        latitude, longitude, height = self.geodetic(seconds).T
        result = from_geodetic(np.radians(latitude), np.radians(longitude), height).T
        return result if np.ndim(seconds) else result[0]

    def speed(self, seconds: Union[float, np.ndarray]) -> np.ndarray:
        """m/s"""
        return np.linalg.norm(self._flat(np.atleast_1d(np.asarray(seconds, float)), 1), axis=1)

    @property
    def acceleration(self) -> float:
        """The largest one, m/s^2"""
        return float(np.linalg.norm(self._flat(np.arange(0, self._last, STEP), 2), axis=1).max())
