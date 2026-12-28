# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The position of the antenna from the times at which the satellites sent what arrives at one moment"""
from dataclasses import dataclass, field
from typing import NamedTuple, Optional

import numpy as np

from dsp_coproc_python.gnss.orbits_1_0 import EARTH_RATE, Orbit, week_difference
from dsp_coproc_python.gnss.signals_1_0 import L1, SPEED_OF_LIGHT, Key, Signal

EARTH_RADIUS, EARTH_FLATNESS = 6378137.0, 6.69437999014e-3  # WGS 84: the larger half axis, and the square of the eccentricity
TROPOSPHERE = 2.4  # metres, straight up
# A residual that no good satellite has: so many metres, and more for each time that the air is as thick as straight up. The largest ones in
# the recordings of docs/gnss_receiver.md are 12 m at 33 degrees and 21 m at 4 degrees
LIMIT, LIMIT_AIR, LIMIT_AIR_UNKNOWN = 25.0, 2.0, 10.0  # the last one is for when there are no numbers for the ionosphere
HEIGHTS = (-1000.0, 10000.0)  # metres, where an antenna may be
SYSTEMS = "GECR"  # the first one that is there gives Fix.time


class Sent(NamedTuple):
    signal: Signal
    orbit: Orbit
    time: float  # seconds of the GPS week, by the clock of the satellite

    @property
    def key(self) -> Key:
        return self.signal.key(self.orbit.prn)


class View(NamedTuple):
    """A satellite from a place"""
    distance: float   # metres
    toward: np.ndarray  # unit vector
    elevation: float  # radians
    azimuth: float
    clock: float      # seconds that the satellite is ahead, without the group delay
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


def from_geodetic(latitude: float, longitude: float, height: float) -> np.ndarray:
    """The position in metres. Latitude and longitude in radians"""
    radius = EARTH_RADIUS / np.sqrt(1 - EARTH_FLATNESS * np.sin(latitude) ** 2)
    across = (radius + height) * np.cos(latitude)
    return np.array([across * np.cos(longitude), across * np.sin(longitude), (radius * (1 - EARTH_FLATNESS) + height) * np.sin(latitude)])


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


def look(orbit: Orbit, time: float, position: np.ndarray, numbers: tuple, carrier: float = L1) -> View:
    """time: when the satellite sends, in GPS time. numbers: for the ionosphere. carrier: Hz, which changes its delay"""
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
    elevation = np.arcsin(np.clip(toward @ up, -1, 1))  # rounding may make it more
    azimuth = np.arctan2(toward @ east, toward @ np.cross(up, east))
    low = max(elevation, 0.05)
    delay = TROPOSPHERE / np.sin(low) + ionosphere(numbers, latitude, longitude, low, azimuth, time) * (L1 / carrier) ** 2
    return View(distance, toward, elevation, azimuth, clock, delay)


@dataclass
class Fix:
    position: np.ndarray  # metres, in the frame that turns with the Earth
    times: dict           # Signal.clock_name -> GPS time of the moment, as these signals have it
    residuals: dict       # Key -> metres
    dilution: float       # how many times larger the error of the position is than that of a distance
    limits: dict = field(default_factory=dict)  # Key -> metres that a residual should not have

    @property
    def spare(self) -> int:
        """Satellites more than needed. Without any there are no residuals, and nothing shows if one of them is wrong"""
        return len(self.residuals) - 3 - len(self.times)

    @property
    def on_earth(self) -> bool:
        return bool(HEIGHTS[0] < geodetic(self.position)[2] < HEIGHTS[1])

    @property
    def time(self) -> float:
        return next(iter(self.times.values()))


def solve(sent: list, numbers: tuple = (0,) * 8, near: Optional[np.ndarray] = None) -> Fix:
    """sent: one Sent for each signal, all of one moment. Two signals of one satellite may be there side by side
    near: a position within some kilometres, which saves half of the work

    Each system has a time of its own, because they differ by some nanoseconds, and so have signals with a Signal.clock.
    If no position fits these times, the residuals show it.
    """
    clocks = list(dict.fromkeys(s.signal.clock_name for s in sorted(sent, key=lambda s: SYSTEMS.index(s.signal.system))))
    if len(sent) < 3 + len(clocks):
        raise ValueError(f"{len(sent)} satellites with {len(clocks)} clocks are not enough for a position")
    position = np.zeros(3) if near is None else np.array(near, float)
    # Times count from a moment near all of them: a second of the week as a number of 64 bits has steps of up to 35 mm
    base = sent[0].time
    offsets = np.array([week_difference(s.time, base) for s in sent])
    times = np.full(len(clocks), offsets.max() + 0.07)
    column = np.array([clocks.index(s.signal.clock_name) for s in sent])
    for _ in range(12):
        rows, misses, lows = [], [], []
        for s, n, offset in zip(sent, column, offsets):
            delay = s.orbit.group_delay(s.signal)
            view = look(s.orbit, s.time - s.orbit.at(s.time)[1] + delay, position, numbers, s.signal.carrier_of(s.orbit.prn))
            misses.append(SPEED_OF_LIGHT * (times[n] - offset + view.clock - delay) - view.distance - view.delay)
            rows.append([*view.toward, *(np.arange(len(clocks)) == n)])
            lows.append(np.sin(max(view.elevation, 0.05)))
        rows, misses, weights = np.array(rows, float), np.array(misses), np.array(lows)
        # A step along `toward` makes the distance shorter, one of the time in metres makes it longer
        step = np.linalg.lstsq(rows * weights[:, None], -misses * weights, rcond=None)[0]
        position += step[:3]
        times += step[3:] / SPEED_OF_LIGHT
        if np.linalg.norm(step) < 1e-3:
            break
    after = misses + rows @ step
    spread = np.trace(np.linalg.inv(rows.T @ rows)[:3, :3])
    dilution = np.sqrt(spread) if spread > 0 else np.inf  # less than 0 is what rounding makes of satellites that nearly are in a row
    limits = LIMIT + (LIMIT_AIR if any(numbers) else LIMIT_AIR_UNKNOWN) / weights
    keys = [s.key for s in sent]
    return Fix(position, dict(zip(clocks, base + times)), dict(zip(keys, map(float, after))), float(dilution),
               dict(zip(keys, map(float, limits))))
