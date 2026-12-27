# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The position of the antenna from the times at which the satellites sent what arrives at one moment"""
from dataclasses import dataclass
from typing import NamedTuple

import numpy as np

from dsp_coproc_python.gnss.orbits_1_0 import EARTH_RATE, Orbit, week_difference
from dsp_coproc_python.gnss.signals_1_0 import SPEED_OF_LIGHT

EARTH_RADIUS, EARTH_FLATNESS = 6378137.0, 6.69437999014e-3  # WGS 84: the larger half axis, and the square of the eccentricity
TROPOSPHERE = 2.4  # metres, straight up


class Sent(NamedTuple):
    orbit: Orbit
    time: float  # seconds of the GPS week, by the clock of the satellite


class View(NamedTuple):
    """A satellite from a place"""
    distance: float   # metres
    toward: np.ndarray  # unit vector
    elevation: float  # radians
    azimuth: float
    clock: float      # seconds that the satellite is ahead
    delay: float      # metres that the air adds


def geodetic(position: np.ndarray) -> tuple:
    """Latitude and longitude in radians, and height in metres"""
    x, y, z = position
    across = np.hypot(x, y)
    latitude = np.arctan2(z, across * (1 - EARTH_FLATNESS))
    for _ in range(6):
        radius = EARTH_RADIUS / np.sqrt(1 - EARTH_FLATNESS * np.sin(latitude) ** 2)
        height = across * np.cos(latitude) + z * np.sin(latitude) - EARTH_RADIUS ** 2 / radius
        latitude = np.arctan2(z, across * (1 - EARTH_FLATNESS * radius / (radius + height)))
    return latitude, np.arctan2(y, x), height


def ionosphere(numbers: tuple, latitude: float, longitude: float, elevation: float, azimuth: float, time: float) -> float:
    """Metres on L1, by the model that GPS broadcasts: IS-GPS-200, 20.3.3.5.2.5"""
    e = elevation / np.pi
    angle = 0.0137 / (e + 0.11) - 0.022
    phi = np.clip(latitude / np.pi + angle * np.cos(azimuth), -0.416, 0.416)
    lam = longitude / np.pi + angle * np.sin(azimuth) / np.cos(phi * np.pi)
    magnetic = phi + 0.064 * np.cos((lam - 1.617) * np.pi)
    local = (43200 * lam + time) % 86400
    powers = magnetic ** np.arange(4)
    amplitude = max(0.0, np.dot(numbers[:4], powers))
    period = max(72000.0, np.dot(numbers[4:], powers))
    x = 2 * np.pi * (local - 50400) / period
    slant = 1 + 16 * (0.53 - e) ** 3
    return SPEED_OF_LIGHT * slant * (5e-9 + (amplitude * (1 - x * x / 2 + x ** 4 / 24) if abs(x) < 1.57 else 0))


def look(orbit: Orbit, time: float, position: np.ndarray, numbers: tuple) -> View:
    """time: when the satellite sends, in GPS time"""
    satellite, clock = orbit.at(time)
    distance = np.linalg.norm(satellite - position)
    for _ in range(2):  # the Earth turns while the signal is on its way
        turn = EARTH_RATE[orbit.system] * distance / SPEED_OF_LIGHT
        seen = np.array([satellite[0] * np.cos(turn) + satellite[1] * np.sin(turn),
                         satellite[1] * np.cos(turn) - satellite[0] * np.sin(turn), satellite[2]])
        distance = np.linalg.norm(seen - position)
    toward = (seen - position) / distance
    if np.linalg.norm(position) < 6e6:  # not on the Earth yet, while solve() looks for it
        return View(distance, toward, np.pi / 2, 0.0, clock, 0.0)
    latitude, longitude, _ = geodetic(position)
    up = np.array([np.cos(latitude) * np.cos(longitude), np.cos(latitude) * np.sin(longitude), np.sin(latitude)])
    east = np.array([-np.sin(longitude), np.cos(longitude), 0])
    elevation = np.arcsin(toward @ up)
    azimuth = np.arctan2(toward @ east, toward @ np.cross(up, east))
    low = max(elevation, 0.05)
    delay = TROPOSPHERE / np.sin(low) + ionosphere(numbers, latitude, longitude, low, azimuth, time)
    return View(distance, toward, elevation, azimuth, clock, delay)


@dataclass
class Fix:
    position: np.ndarray  # metres, in the frame that turns with the Earth
    times: dict           # system -> GPS time of the moment, as this system has it
    residuals: dict       # satellite -> metres
    dilution: float       # how many times larger the error of the position is than that of a distance

    @property
    def time(self) -> float:
        return next(iter(self.times.values()))


def solve(sent: list, numbers: tuple = (0,) * 8) -> Fix:
    """sent: one Sent for each satellite, all of one moment. Each system has a time of its own, because they differ by some nanoseconds"""
    systems = sorted({s.orbit.system for s in sent}, key="GEC".index)
    if len(sent) < 3 + len(systems):
        raise ValueError(f"{len(sent)} satellites of {len(systems)} systems are not enough for a position")
    position = np.zeros(3)
    # Times count from a moment near all of them: a second of the week as a number of 64 bits has steps of up to 35 mm
    base = sent[0].time
    offsets = np.array([week_difference(s.time, base) for s in sent])
    times = np.full(len(systems), offsets.max() + 0.07)
    column = np.array([systems.index(s.orbit.system) for s in sent])
    for _ in range(12):
        rows, misses, weights = [], [], []
        for s, n, offset in zip(sent, column, offsets):
            view = look(s.orbit, s.time - s.orbit.at(s.time)[1], position, numbers)
            misses.append(SPEED_OF_LIGHT * (times[n] - offset + view.clock) - view.distance - view.delay)
            rows.append([*view.toward, *(np.arange(len(systems)) == n)])
            weights.append(np.sin(max(view.elevation, 0.05)))
        rows, misses, weights = np.array(rows, float), np.array(misses), np.array(weights)
        # A step along `toward` makes the distance shorter, one of the time in metres makes it longer
        step = np.linalg.lstsq(rows * weights[:, None], -misses * weights, rcond=None)[0]
        position += step[:3]
        times += step[3:] / SPEED_OF_LIGHT
        if np.linalg.norm(step) < 1e-3:
            break
    else:
        raise ValueError("no position fits these times")
    after = misses + rows @ step
    dilution = np.sqrt(np.trace(np.linalg.inv(rows.T @ rows)[:3, :3]))
    return Fix(position, dict(zip(systems, base + times)), {s.orbit.satellite: float(r) for s, r in zip(sent, after)}, float(dilution))
