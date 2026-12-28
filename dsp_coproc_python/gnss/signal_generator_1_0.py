# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Makes the signals of all GNSS satellites above a place, as one stream of samples: GPS, Galileo, BeiDou and GLONASS around L1

    orbits = Orbits.read(orbit_file(datetime.date(2022, 3, 27)))
    sky = Sky(orbits, datetime.datetime(2022, 3, 27, 11, 48, 7), place, seconds=12)
    samples = sky.read(0, 100000)

The antenna can also move, see drive_1_0, and satellites can be hidden for some time.

A Sky is a Source, as a recording is. There the antenna is never known better than to some decimetres, and the clock of the receiver not at
all. Here both are, so all that the receiver gets wrong is an error of its own. And there is no recording with all four systems in it.

What it makes:
- the carrier and the code of each signal, from the time that it is on its way: orbit, clock, relativity, turning Earth and air
- the data that goes with the orbit, so that a receiver finds the time and the orbit in it. B1C has random data
- the subcarriers of Galileo E1 and BeiDou B1C with their part of 6.138 MHz, which the receiver does not use
- white noise, and an oscillator of the receiver that may be off by a constant part

What it leaves out: reflections, other air than that of the model in position_1_0, which the receiver has as well, satellites whose signals
are not exactly as they should be, and an oscillator that wanders. All of these are in the recordings.

All times are GPS time. The orbits are used as the message can say them, with fewer digits than in a file.
"""
import datetime
from dataclasses import dataclass
from typing import Callable, Iterable, Union

import numpy as np
from scipy.interpolate import CubicSpline

from dsp_coproc_python.gnss import d1_sender_1_0, glonass_sender_1_0, inav_sender_1_0, lnav_sender_1_0
from dsp_coproc_python.gnss.drive_1_0 import Drive
from dsp_coproc_python.gnss.orbits_1_0 import BEHIND_GPS, WEEK, Orbit, Orbits
from dsp_coproc_python.gnss.position_1_0 import look
from dsp_coproc_python.gnss.samples_1_0 import turned
from dsp_coproc_python.gnss.signals_1_0 import (BEIDOU_B1C, BEIDOU_B1I, GALILEO_E1, GLONASS_L1OF, GPS_L1CA, SIGNALS, SPEED_OF_LIGHT, Key,
                                                    Signal)

RATE, CENTER = 61.44e6, 1582.5e6  # Hz. Everything from B1I, 1559 MHz, to the highest channel of GLONASS, 1606 MHz, is in it
LOWEST = np.radians(10)           # satellites below this are left out
SENDERS = {GPS_L1CA.name: lnav_sender_1_0, GALILEO_E1.name: inav_sender_1_0, BEIDOU_B1I.name: d1_sender_1_0,
           GLONASS_L1OF.name: glonass_sender_1_0}
BLOCK = 1 << 15   # samples that are made at once. The noise of each block has its own seed, so any part can be made alone
COUNT = np.arange(BLOCK, dtype=float)
DEGREE = 5        # of the polynomial for the time on the way
NODES = 24        # times at which that is worked out
MOVING = 0.1      # seconds between two times at which the way to a moving antenna is worked out
EARLIER = 2       # seconds before the first sample from which on the data is there. The signal is up to 0.1 s on its way


def strength(elevation: float) -> float:
    """C/N0 in dB-Hz of a usual antenna under the open sky. elevation: radians"""
    return 36 + 11 * np.sin(elevation)


def _subcarrier(halves: int) -> np.ndarray:
    """One chip in 12 parts: +1 and -1 in turn, this many times"""
    return np.repeat([1.0, -1.0] * (halves // 2), 12 // halves)


SLOW, FAST = _subcarrier(2), _subcarrier(12)  # BOC(1,1) and BOC(6,1)


def waveforms(signal: Signal, prn: int) -> np.ndarray:
    """The codes with a power of 1 all together, with 1 or 12 values for each chip: [DATA] and [PILOT] if there is one"""
    codes = [1 - 2 * np.asarray(code(prn), float)[:, None] for code in (signal.data, signal.pilot) if code is not None]
    if signal is GALILEO_E1:    # CBOC(6,1,1/11): OS SIS ICD, 2.3.3
        shapes = [(np.sqrt(10) * SLOW + FAST) / np.sqrt(22), (FAST - np.sqrt(10) * SLOW) / np.sqrt(22)]
    elif signal is BEIDOU_B1C:  # QMBOC(6,1,4/33) on the pilot, which has three quarters of the power: BDS-SIS-ICD-B1C-1.0, 4.2
        shapes = [SLOW / 2, np.sqrt(1 / 11) * FAST + 1j * np.sqrt(29 / 44) * SLOW]
    else:
        shapes = [np.ones(1)]
    result = np.array([(code * shape).ravel() for code, shape in zip(codes, shapes)])
    return result.astype(np.complex64 if np.iscomplexobj(result) else np.float32)


@dataclass(frozen=True)
class Sender:
    """One signal of one satellite"""
    signal: Signal
    orbit: Orbit
    elevation: float  # radians, in the middle of the time. So is the azimuth
    azimuth: float
    strength: float   # C/N0 in dB-Hz
    late: Callable    # seconds since the first sample, in GPS time -> how far the clock of the satellite was behind GPS time when it sent
    signs: np.ndarray  # what the codes are multiplied by: one row for each period, from EARLIER on
    codes: np.ndarray  # see waveforms()

    @property
    def key(self) -> Key:
        return self.signal.key(self.orbit.prn)

    @property
    def carrier(self) -> float:
        return self.signal.carrier_of(self.orbit.prn)

    def wave(self, first: float, step: float, count: int) -> np.ndarray:
        """The code at `count` times. first, step: in periods since EARLIER before the first sample"""
        size = self.codes.shape[1]
        begin = int(first)
        place, end = (first - begin) * size, int((first - begin + step * count) * size) + 1
        # Only the part of the code that is needed, with the signs of each period in it
        start = int(place)
        parts = [self.signs[begin + n] @ self.codes[:, max(0, start - n * size):end - n * size] for n in range(end // size + 1)]
        part = np.concatenate(parts) if len(parts) > 1 else parts[0]
        return part.take((place - start + step * size * COUNT[:count]).astype(np.int32), mode="clip")


class Sky:
    """A Source with the samples as complex numbers. The noise has a power of 1 in each Hz, so of `rate` in all"""
    begin = 0.0

    def __init__(self, orbits: Orbits, start: datetime.datetime, place: Union[np.ndarray, Drive], seconds: float, rate: float = RATE,
                 center: float = CENTER, signals: Iterable[Signal] = tuple(SIGNALS.values()), oscillator: float = 0.0, noise: bool = True,
                 strength: Callable = strength, lowest: float = LOWEST, seed: int = 1, hidden: Callable = None):
        """start: GPS time of the first sample, in whole seconds. place: metres, see position_1_0.from_geodetic, or a Drive

        hidden: (Sender, seconds since the first sample) -> decibels that this signal is weaker then, such as 100 in a tunnel

        oscillator: the part by which that of the receiver runs too fast. Its samples then come too early, and its mixer is too high.
        Only what is in the band of the samples is made.
        """
        if start.microsecond:
            raise ValueError("the first sample has to be at a whole second")
        self.rate, self.center, self.seconds = rate, center, seconds
        self.start, self.place, self.oscillator, self.noise, self.seed = start, place, oscillator, noise, seed
        whole = round((start - datetime.datetime(1980, 1, 6)).total_seconds())
        self.week, self.time = whole // WEEK, whole % WEEK  # of the first sample
        air = tuple(round(number / scale) * scale for number, (_, scale) in zip(orbits.ionosphere, lnav_sender_1_0.IONOSPHERE))
        self.ionosphere = air
        self.hidden = hidden
        self.senders = []
        for signal in signals:
            for name in sorted(orbits.entries):
                orbit = orbits.find(name, self.time)
                if name[0] != signal.system or orbit is None or not orbit.healthy or orbit.prn not in signal.prns:
                    continue
                if abs(signal.carrier_of(orbit.prn) - center) > rate / 2 - signal.chip_rate:
                    continue
                orbit = SENDERS[signal.name].exact(orbit) if signal.name in SENDERS else d1_sender_1_0.exact(orbit)
                _, elevation, azimuth = self._view(signal, orbit, seconds / 2)
                if elevation >= lowest:
                    self.senders.append(self._sender(signal, orbit, elevation, azimuth, strength(elevation)))
        self._blocks = {}

    def __len__(self) -> int:
        return round(self.seconds * self.rate)

    def true_time(self, sample: float) -> float:
        """Seconds of the GPS week, in GPS time"""
        return self.time + sample / self.rate / (1 + self.oscillator)

    def _view(self, signal: Signal, orbit: Orbit, after: float) -> tuple:
        """(how far the clock of the satellite was behind when it sent what arrives `after` seconds after the first sample, elevation, azimuth)"""
        way, place = 0.08, self.place.at(after) if isinstance(self.place, Drive) else self.place
        for _ in range(6):
            view = look(orbit, self.time + after - way, place, self.ionosphere, signal.carrier_of(orbit.prn))
            way = (view.distance + view.delay) / SPEED_OF_LIGHT
        return way - view.clock + orbit.group_delay(signal), view.elevation, view.azimuth

    def _late(self, signal: Signal, orbit: Orbit) -> Callable:
        if isinstance(self.place, Drive):
            times = np.linspace(0, self.seconds, max(4, int(np.ceil(self.seconds / MOVING)) + 1))
            return CubicSpline(times, [self._view(signal, orbit, t)[0] for t in times])
        times = self.seconds / 2 * (1 - np.cos(np.pi * np.arange(NODES) / (NODES - 1)))
        return np.polynomial.Polynomial.fit(times, [self._view(signal, orbit, t)[0] for t in times], DEGREE)

    def _sender(self, signal: Signal, orbit: Orbit, elevation: float, azimuth: float, power: float) -> Sender:
        rng = np.random.default_rng([self.seed, orbit.prn + 100, *signal.name.encode()])
        seconds = int(np.ceil(self.seconds)) + EARLIER
        count = round(seconds / signal.period)
        first = self.time - EARLIER
        if signal is GPS_L1CA:
            signs = [lnav_sender_1_0.signs(orbit, self.week, first, seconds, rng, self.ionosphere)]
        elif signal.name in SENDERS:
            signs = [SENDERS[signal.name].signs(orbit, self.week, first, seconds, rng)]
        else:
            signs = [rng.choice([-1, 1], count)]
        if signal.pilot is not None:
            second = signal.secondary_signs(orbit.prn)
            begin = round((first - BEHIND_GPS.get(signal.system, 0)) / signal.period)
            signs.append(second[(begin + np.arange(count)) % len(second)])
        return Sender(signal, orbit, elevation, azimuth, power, self._late(signal, orbit), np.array(signs, np.float32).T, waveforms(signal, orbit.prn))

    def _make(self, block: int) -> np.ndarray:
        first = block * BLOCK
        begin, end = ((first + n) / self.rate / (1 + self.oscillator) for n in (0, BLOCK))
        if self.noise:
            rng = np.random.default_rng([self.seed, block])
            result = (rng.standard_normal(2 * BLOCK, np.float32) * np.float32(np.sqrt(self.rate / 2))).view(np.complex64)
        else:
            result = np.zeros(BLOCK, np.complex64)
        for sender in self.senders:
            # All of these change so evenly that they are straight lines within a block
            late = sender.late(begin), sender.late(end)
            periods = [(t + EARLIER - behind) / sender.signal.period for t, behind in zip((begin, end), late)]
            wave = sender.wave(periods[0], (periods[1] - periods[0]) / BLOCK, BLOCK)
            per_sample = (sender.carrier / (1 + self.oscillator) - self.center) / self.rate
            turns = [per_sample * n - sender.carrier * behind for n, behind in zip((first, first + BLOCK), late)]
            carrier = turned((turns[0] - turns[1]) / BLOCK, -turns[0] % 1, BLOCK)
            carrier *= wave
            lost = self.hidden(sender, begin) if self.hidden else 0.0
            carrier *= np.float32(10 ** ((sender.strength - lost) / 20))
            result += carrier
        return result

    def read(self, first: int, count: int) -> np.ndarray:
        end = min(first + count, len(self))
        if end <= first:
            return np.zeros(0, np.complex64)
        numbers = range(first // BLOCK, (end - 1) // BLOCK + 1)
        # The last blocks are kept: whoever filters the samples piece by piece needs the end of a piece again
        made = {n: self._blocks[n] if n in self._blocks else self._make(n) for n in numbers}
        self._blocks = {n: made[n] for n in numbers[-2:]}
        return np.concatenate([made[n][max(0, first - n * BLOCK):end - n * BLOCK] for n in numbers])
