# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Where a car is, how fast it moves and what time it is: a Kalman filter over the distances and Doppler shifts of all satellites

A position from solve() needs four satellites at the same moment. This one also knows how a car moves and how steady the clock is, so in a
street with high houses three are enough for a long time, and two or one for some seconds. It begins with a position of solve().

The numbers for the noise are for a car and for the oscillator of a USRP B205mini. They are guesses: see the table in docs/live_samples.md
for what they give in simulations.
"""
from typing import NamedTuple, Optional

import numpy as np

from dsp_coproc_python.gnss.orbits_1_0 import week_difference
from dsp_coproc_python.gnss.position_1_0 import Fix, Sent, geodetic, look
from dsp_coproc_python.gnss.signals_1_0 import SPEED_OF_LIGHT

# How fast each one changes, as a power density
ALONG, UP = 15.0, 0.3           # m^2/s^3: the speed along the ground changes by 12 m/s in 10 s of lively driving, up and down much less
CLOCK, DRIFT = 0.1, 0.02        # m^2/s and m^2/s^3, of the oscillator
APART = 1e-4                    # m^2/s, of the times of two systems against each other
# Standard deviations of what is measured
CODE = 6.0                      # metres straight up: 1.5, but the mean over 4 s makes 20 of them in a row nearly the same
CODE_NEW = 12.0                 # metres of a single step, before there is a mean
RATE = 0.2                      # m/s. The noise is less, but the measurement is 0.05 s old
STRONG = 45.0                   # dB-Hz: a signal that is weaker than this has something in its way, or comes from a wall. 10 dB less make its noise
                                # sqrt(10) times as large, as is usual for receivers in cars
STRANGE = 5.0                   # standard deviations from what is expected: not used
POSITION, SPEED, FREQUENCY = slice(0, 3), slice(3, 6), 6


class Heard(NamedTuple):
    """What one signal of a satellite says at one moment"""
    sent: Sent
    rate: float   # m/s by which the way gets longer, from the Doppler shift
    steps: int    # that the mean of its code has
    strength: float = STRONG  # dB-Hz


class Motion:
    """The state at `seconds`, those of the samples: the position, the velocity, the drift of the clock in m/s, and for each
    Signal.clock_name how many metres it is away from self.base"""

    def __init__(self, seconds: float, fix: Fix, velocity: Optional[np.ndarray], drift: float):
        """drift: seconds that the clock loses in a second"""
        self.seconds, self.names = seconds, list(fix.times)
        self.base = {name: time - seconds for name, time in fix.times.items()}
        self.x = np.zeros(7 + len(self.names))
        self.x[POSITION] = fix.position
        self.x[FREQUENCY] = drift * SPEED_OF_LIGHT
        spread = (2 * CODE * max(1.0, fix.dilution)) ** 2
        self.p = np.diag([spread] * 3 + [30.0 ** 2] * 3 + [100.0 ** 2] + [spread] * len(self.names))
        if velocity is not None:
            self.x[SPEED] = velocity
            self.p[SPEED, SPEED] = np.eye(3) * fix.dilution ** 2
            self.p[FREQUENCY, FREQUENCY] = fix.dilution ** 2

    # ------------------------------------------------------------ what it says ------------------------------------------------------------

    @property
    def position(self) -> np.ndarray:
        return self.x[POSITION].copy()

    @property
    def velocity(self) -> np.ndarray:
        return self.x[SPEED].copy()

    @property
    def drift(self) -> float:
        return float(self.x[FREQUENCY] / SPEED_OF_LIGHT)

    @property
    def time(self) -> float:
        """GPS time, or that of the first system that is there"""
        return self.time_of(self.names[0])

    def time_of(self, name: str) -> float:
        return self.seconds + self.base[name] + self.x[7 + self.names.index(name)] / SPEED_OF_LIGHT

    @property
    def accuracy(self) -> float:
        """Metres along the ground, one standard deviation"""
        up = self._up()
        spread = self.p[POSITION, POSITION]
        return float(np.sqrt(max(0.0, np.trace(spread) - up @ spread @ up)))

    def _up(self) -> np.ndarray:
        latitude, longitude, _ = geodetic(self.x[POSITION])
        return np.array([np.cos(latitude) * np.cos(longitude), np.cos(latitude) * np.sin(longitude), np.sin(latitude)])

    # ------------------------------------------------------------ what it does ------------------------------------------------------------

    def go_on(self, seconds: float) -> None:
        """To a later moment"""
        dt = seconds - self.seconds
        size = len(self.x)
        step = np.eye(size)
        step[POSITION, SPEED] = np.eye(3) * dt
        step[7:, FREQUENCY] = -dt  # what the way seems to get longer by, the clock loses
        up = self._up()
        shake = ALONG * (np.eye(3) - np.outer(up, up)) + UP * np.outer(up, up)
        noise = np.zeros((size, size))
        noise[POSITION, POSITION], noise[SPEED, SPEED] = shake * dt ** 3 / 3, shake * dt
        noise[POSITION, SPEED] = noise[SPEED, POSITION] = shake * dt ** 2 / 2
        noise[7:, 7:] = CLOCK * dt + DRIFT * dt ** 3 / 3 + np.eye(size - 7) * APART * dt
        noise[7:, FREQUENCY] = noise[FREQUENCY, 7:] = -DRIFT * dt ** 2 / 2
        noise[FREQUENCY, FREQUENCY] = DRIFT * dt
        self.x = step @ self.x
        self.p = step @ self.p @ step.T + noise
        self.seconds = seconds

    def _begin_clock(self, name: str, metres: float) -> None:
        """A system that was not there before. metres: how far its first satellite is away from the clock of the first one"""
        self.names.append(name)
        self.base[name] = self.base[self.names[0]] + self.x[7] / SPEED_OF_LIGHT - metres / SPEED_OF_LIGHT
        size = len(self.x)
        self.x = np.append(self.x, 0.0)
        larger = np.zeros((size + 1, size + 1))
        larger[:size, :size] = self.p
        larger[size, size] = 1e4 ** 2
        self.p = larger

    def take(self, heard: list, numbers: tuple) -> set:
        """What was measured at self.seconds. numbers: for the ionosphere. Returns the Key of each one that is too far from what the filter
        expects. If these are most of them, it is the filter that is wrong"""
        strange = set()
        for entry in sorted(heard, key=lambda entry: entry.sent.time):  # the nearest ones first, which are high up
            signal, orbit, sent = entry.sent.signal, entry.sent.orbit, entry.sent.time
            delay = orbit.group_delay(signal)
            view = look(orbit, sent - orbit.at(sent)[1] + delay, self.x[POSITION], numbers, signal.carrier_of(orbit.prn))
            low = np.sin(max(view.elevation, 0.05))
            weak = 10 ** (max(0.0, STRONG - entry.strength) / 10)

            def miss(name: str) -> float:
                return SPEED_OF_LIGHT * (week_difference(self.time_of(name), sent) + view.clock - delay) - view.distance - view.delay

            if signal.clock_name not in self.names:
                self._begin_clock(signal.clock_name, miss(self.names[0]))
            row = np.zeros(len(self.x))
            row[POSITION], row[7 + self.names.index(signal.clock_name)] = view.toward, 1.0
            if not self._use(row, -miss(signal.clock_name), (CODE ** 2 + CODE_NEW ** 2 / entry.steps) * weak / low ** 2):
                strange.add(entry.sent.key)
                continue
            before, after = (look(orbit, sent + side, self.x[POSITION], (0,) * 8) for side in (-0.5, 0.5))
            still = after.distance - before.distance - SPEED_OF_LIGHT * (after.clock - before.clock)
            row = np.zeros(len(self.x))
            row[SPEED], row[FREQUENCY] = -view.toward, 1.0
            if not self._use(row, entry.rate - still - row @ self.x, RATE ** 2 * weak / low):
                strange.add(entry.sent.key)
        return strange

    def _use(self, row: np.ndarray, difference: float, noise: float) -> bool:
        """difference: how much more than expected was measured"""
        toward = self.p @ row
        spread = row @ toward + noise
        if difference ** 2 > STRANGE ** 2 * spread:
            return False
        gain = toward / spread
        self.x = self.x + gain * difference
        self.p = self.p - np.outer(gain, toward)
        self.p = (self.p + self.p.T) / 2
        return True
