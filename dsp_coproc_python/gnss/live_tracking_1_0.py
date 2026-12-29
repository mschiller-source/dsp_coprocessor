# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Follows satellites that come and go, for as long as there are samples

    tracker = LiveTracker({signal: source, ...}, Model)     sources: such as RingSamples, one for each band
    tracker.follow(GPS_L1CA, 7, Found(99, 512.3, 1200.0), sample)
    while True:
        tracker.step()                                      0.1 s of all bands
        for satellite in tracker.satellites.values():
            if satellite.good: satellite.at(tracker.time) ...

The loops are those of packets_1_0, in C. What is new is that each satellite begins and ends when it wants to, that only the last seconds of
what it measured are kept, and that every step says if it is still there. All bands take turns in the same tracking block.

A satellite that is lost is not followed any further: its loops would run away. Whoever finds it again begins a new one.
"""
import math
from collections import deque
from typing import Callable, NamedTuple, Optional

import numpy as np

from dsp_coproc_python.gnss.loops_1_0 import FastFollower
from dsp_coproc_python.gnss.packets_1_0 import LEVEL, PACKET, UNITY
from dsp_coproc_python.gnss.ring_samples_1_0 import RingSamples
from dsp_coproc_python.gnss.samples_1_0 import Source
from dsp_coproc_python.gnss.search_1_0 import Found
from dsp_coproc_python.gnss.signals_1_0 import PROMPT, PROMPT_DATA, Key, Signal
from dsp_coproc_python.gnss.tracking_1_0 import CARRIER_BANDWIDTH, Channel
from dsp_coproc_python.tracker_1_0 import Tracker, code_words

STEP = 0.1          # seconds
LATE = 2            # pieces of each band that have their settings already when the sums of one come back
CODE_WORDS = 1 << 14  # of the code memory
KEPT = 40.0         # seconds of sums that a decoder gets. The longest it has to wait for all parts of an orbit are 36
SMOOTHING = 4.0     # seconds over which the code is averaged against the carrier
WEAKEST = 28.0      # dBHz: a weaker signal may count as lost
LOCK_STEPS = 3      # steps that decide together if a satellite is there
BEGIN = 0.3         # seconds until a new one can be good: until then the loops have pulled the carrier in
SLIPS = 0.25        # seconds without a signal after which the carrier may be wrong by many turns
GIVE_UP = 0.5       # seconds without a signal until a satellite counts as lost
FIRST_CHANCE = 1.0  # seconds that a new one has until its signal has to be there


class Measured(NamedTuple):
    """One step of a satellite"""
    records: int      # periods of the code in it
    apart: float      # chips that the code says more than the carrier, in the mean
    lock: float       # 1 when all of the power is where the carrier loop puts it, about 0 without a signal
    doppler: float    # Hz, in the mean
    power: float      # of the prompt sums, in the mean, and of its square: for C/N0
    square: float


class LiveSatellite(FastFollower):
    """One signal of one satellite, from when it is found until it is lost. All sample numbers are those of the source"""

    def __init__(self, signal: Signal, prn: int, source: Source, found: Found, sample: int, bases: tuple, bandwidth: float = CARRIER_BANDWIDTH):
        """found: where the code is at `sample`, with which its first packet begins"""
        super().__init__(Channel(signal, prn, source, found, bandwidth), bases, False)
        self.signal, self.prn, self.source, self.start, self.bases = signal, prn, source, sample, bases
        self.taken = 0                 # periods of the code
        self.first_begin = None        # sample at which the first period begins, from `start` on
        self.last = None               # the newest period: the first five numbers of PERIOD
        self.new = []                  # that no step has looked at yet
        self.steps = deque(maxlen=round(SMOOTHING / STEP))  # only those with a signal
        self.locks = deque(maxlen=LOCK_STEPS)
        self.prompts = np.zeros(2 * round(KEPT / signal.period), np.complex64)  # those of the data
        self.kept = 0                  # in self.prompts
        self.good, self.lost = False, False
        self.missing = 0.0             # seconds
        self.ever_good = False
        ratio = 10 ** (WEAKEST / 10) * signal.period
        self.threshold = ratio / (1 + ratio) / 2

    @property
    def key(self) -> Key:
        return self.signal.key(self.prn)

    # ------------------------------------------------------------ from the block ------------------------------------------------------------

    def add(self, periods: np.ndarray) -> None:
        """What the loops in C have measured"""
        if len(periods):
            self.new.append(periods.copy())

    def _moved(self, periods: np.ndarray) -> np.ndarray:
        """Chips since the first period, as the carrier says"""
        return self.signal.chip_rate * ((periods["first"] - self.first_begin) / self.source.rate + periods["turns"] / self.channel.carrier)

    def step(self) -> None:
        """Looks at all that has come since the last time"""
        self.missing += STEP
        if self.new:
            periods, self.new = np.concatenate(self.new), []
            if self.first_begin is None:
                self.first_begin = float(periods["first"][0])
            numbers = np.arange(self.taken, self.taken + len(periods))
            apart = numbers * self.signal.chips + periods["code_phase"] - self._moved(periods)
            prompts = periods["sums"][:, PROMPT, :].astype(float)
            power = (prompts ** 2).sum(axis=1)
            self.locks.append(self._lock(prompts))
            # A strong signal that ends early in this step would hide the noise behind it. So it has to be in both halves
            half = len(prompts) // 2
            there = min(self.locks[-1], float(np.mean(self.locks))) > self.threshold and (
                not half or min(self._lock(prompts[:half]), self._lock(prompts[half:])) > self.threshold / 2)
            self.taken += len(periods)
            self.last = periods[-1]
            self._keep(periods["sums"][:, PROMPT_DATA if self.signal.pilot is not None else PROMPT])
            age = (float(self.last["first"]) - self.first_begin) / self.source.rate
            self.good = there and age >= BEGIN
            if self.good:
                if self.missing > SLIPS:  # the carrier may have gone on wrongly: the mean from before does not count any more
                    self.steps.clear()
                self.steps.append(Measured(len(periods), float(apart.mean()), self.locks[-1], self._slope(periods), float(power.mean()),
                                           float((power ** 2).mean())))
            if there:
                self.missing = 0.0
            self.ever_good |= self.good
        else:
            self.good = False
        self.lost = self.missing > (GIVE_UP if self.ever_good else FIRST_CHANCE) - STEP / 2

    @staticmethod
    def _lock(prompts: np.ndarray) -> float:
        real, imaginary = (prompts ** 2).sum(axis=0)
        return float((real - imaginary) / (real + imaginary)) if real + imaginary else 0.0

    def _slope(self, periods: np.ndarray) -> float:
        """The Doppler from the turns of the carrier. That of the loop is behind when the car accelerates: 2 Hz at 8 m/s^2"""
        if len(periods) < 2:
            return float(periods["doppler"].mean())
        seconds = (periods["first"] - periods["first"].mean()) / self.source.rate
        return float(seconds @ periods["turns"] / (seconds @ seconds))

    def _keep(self, sums: np.ndarray) -> None:
        count, room = len(sums), len(self.prompts)
        if self.kept + count > room:  # half of it stays, so each one moves once
            stay = room // 2 - count
            self.prompts[:stay] = self.prompts[self.kept - stay:self.kept].copy()
            self.kept = stay
        self.prompts[self.kept:self.kept + count] = sums[:, 0] + 1j * sums[:, 1]
        self.kept += count

    # ------------------------------------------------------------ for the position ------------------------------------------------------------

    @property
    def data(self) -> tuple:
        """(the number of the first period, the sums of the data from there on), for a decoder"""
        return self.taken - self.kept, self.prompts[:self.kept]

    def chips(self, sample: float) -> float:
        """That were sent since the start of the first period, at a sample near the newest one"""
        last = self.last
        after = (sample - self.start - float(last["first"])) / self.source.rate
        moved = float(self._moved(last)) + self.signal.chip_rate * after * (1 + float(last["doppler"]) / self.channel.carrier)
        weights = [step.records for step in self.steps]
        return moved + float(np.average([step.apart for step in self.steps], weights=weights))

    @property
    def doppler(self) -> float:
        """Hz, in the mean of the last step"""
        return self.steps[-1].doppler

    @property
    def strength(self) -> float:
        """C/N0 in dBHz, right to some 2 dB after a second. From the second and the fourth moment of the power, which the noise of the carrier loop does not touch"""
        weights = [step.records for step in self.steps]
        power, square = (float(np.average([getattr(step, name) for step in self.steps], weights=weights)) for name in ("power", "square"))
        signal = math.sqrt(max(0.0, 2 * power ** 2 - square))
        if not 0 < signal < power:
            return 0.0
        return max(0.0, 10 * math.log10(signal / (power - signal) / self.signal.period))


class CodeMemory:
    """Gives places in the code memory of the block to the codes that are needed. There are more codes than room

    load: (first word, words) -> writes them. A code that a satellite uses stays where it is.
    """

    def __init__(self, load: Callable, words: int = CODE_WORDS):
        self.load, self.words = load, words
        self.places = {}  # (Signal.name, PRN, or 0 if all have the same code) -> [first word, words, users, when it was used last]
        self.clock = 0

    def _name(self, signal: Signal, prn: int) -> tuple:
        return signal.name, 0 if signal.channels else prn

    def take(self, signal: Signal, prn: int) -> tuple:
        """The places of the data and the pilot, or twice the data. Until release() nobody else gets them"""
        name = self._name(signal, prn)
        self.clock += 1
        if name not in self.places:
            codes = [code_words(code(prn)) for code in (signal.data, signal.pilot) if code is not None]
            words = np.concatenate(codes)
            first = self._room(len(words))
            self.load(first, words)
            self.places[name] = [first, len(words), 0, self.clock]
        place = self.places[name]
        place[2], place[3] = place[2] + 1, self.clock
        return place[0], place[0] + (place[1] // 2 if signal.pilot is not None else 0)

    def release(self, signal: Signal, prn: int) -> None:
        self.places[self._name(signal, prn)][2] -= 1

    def _room(self, count: int) -> int:
        while True:
            end = 0
            for first, words, *_ in sorted(self.places.values()):
                if first - end >= count:
                    return end
                end = first + words
            if self.words - end >= count:
                return end
            unused = [(used, name) for name, (_, _, users, used) in self.places.items() if not users]
            if not unused:
                raise MemoryError("all codes in the code memory are in use")
            del self.places[min(unused)[1]]


class Band:
    """A Source, and where the tracker is in it"""

    def __init__(self, source: Source, seconds: float):
        self.source, self.count = source, round(seconds * source.rate)
        if self.count % 4:
            raise ValueError("a packet has to be a multiple of 4 samples, or the DMA cannot read them")
        self.sample = 0           # the first one that has not been sent yet
        self.satellites = []


class LiveTracker:
    """sources: Signal -> Source. Those of one band have the same one. Their first samples belong to nearly the same time

    block: makes the Block from the contents of the code memory, such as Model
    load: (first word, words) -> puts a code into the memory of the block. None if the block looks at the array that it got
    levels: Source -> what its samples are multiplied with, so that their noise has the size LEVEL. 1 if they come from the front end
    """

    def __init__(self, sources: dict, block: Callable, load: Optional[Callable] = None, seconds: float = PACKET,
                 bandwidth: float = CARRIER_BANDWIDTH, begin: float = 0.0):
        """begin: seconds of the sources that are left out"""
        self.bands, self.of_signal, self.bandwidth = [], {}, bandwidth
        for signal, source in sources.items():
            band = next((band for band in self.bands if band.source is source), None)
            if band is None:
                band = Band(source, seconds)
                band.sample = round(begin * source.rate) // band.count * band.count
                self.bands.append(band)
            self.of_signal[signal] = band
        words = np.zeros(CODE_WORDS, np.uint64)

        def into_memory(first, codes):
            words[first:first + len(codes)] = codes
            if load is not None:
                load(first, codes)

        self.codes, self.block = CodeMemory(into_memory), block(words)
        self.seconds, self.satellites = seconds, {}  # Key -> LiveSatellite
        fastest = max(band.source.rate for band in self.bands)
        self.shift = Tracker.shift_for(1.001 * fastest * min(seconds, max(signal.period for signal in sources)))
        self.levels = [1.0 if isinstance(band.source, RingSamples) else self._level(band) for band in self.bands]
        self.waiting = deque()  # (band, first sample, its satellites) of the pieces that are on their way
        self.finished = []      # satellites that were taken away. Their codes stay as long as a piece with them is on its way
        self.time = max(self._time(band) for band in self.bands)

    @staticmethod
    def _level(band: Band) -> float:
        """From the first 0.1 s that has samples. Zeros are those that are missing"""
        count = round(band.source.rate / 10)
        for first in range(band.sample, len(band.source), count):
            power = np.abs(band.source.read(first, count)) ** 2
            if power.any():
                return LEVEL / math.sqrt(np.mean(power[power > 0]))
        return 1.0

    @staticmethod
    def _time(band: Band) -> float:
        return band.source.begin + band.sample / band.source.rate

    def sample(self, signal: Signal, time: float) -> float:
        """The number of the sample at this time, in seconds of the sources"""
        source = self.of_signal[signal].source
        return (time - source.begin) * source.rate

    def next_sample(self, signal: Signal) -> int:
        """With which a satellite that is added now begins"""
        return self.of_signal[signal].sample

    def follow(self, signal: Signal, prn: int, found: Found, sample: float) -> LiveSatellite:
        """found: where the code was at `sample`. The loops begin with the next packet, so it should not be too long ago"""
        band, key = self.of_signal[signal], signal.key(prn)
        if key in self.satellites:
            raise ValueError(f"{key} is followed already")
        code_rate = signal.chip_rate * (1 + found.doppler / signal.carrier_of(prn))
        phase = (found.code_phase + code_rate * (band.sample - sample) / band.source.rate) % signal.chips
        satellite = LiveSatellite(signal, prn, band.source, found._replace(code_phase=phase), band.sample, self.codes.take(signal, prn),
                                  self.bandwidth)
        self.satellites[key] = satellite
        band.satellites.append(satellite)
        return satellite

    def drop(self, key: Key) -> None:
        satellite = self.satellites.pop(key)
        self.of_signal[satellite.signal].satellites.remove(satellite)
        self.finished.append(satellite)

    def jump(self, seconds: float) -> None:
        """Goes on with the samples of this time, after some were written over. It gives up all satellites"""
        for key in list(self.satellites):
            self.drop(key)
        while self.waiting:
            self._take(check=False)
        for band in self.bands:
            band.sample = -(-round((seconds - band.source.begin) * band.source.rate) // band.count) * band.count
        self.time = max(self._time(band) for band in self.bands)

    def step(self) -> bool:
        """The next STEP of all bands. Afterwards all satellites have their measurements up to `time`. False if a source has ended"""
        for _ in range(round(STEP / self.seconds)):
            if any(band.sample + band.count > len(band.source) for band in self.bands):
                self._take_all()
                return False
            for number, band in enumerate(self.bands):
                self._send(band, self.levels[number])
                if len(self.waiting) > LATE * len(self.bands):
                    self._take()
        self.time = min(self._time(band) for band in self.bands) - LATE * self.seconds
        for satellite in self.satellites.values():
            satellite.step()
        return True

    def _send(self, band: Band, level: float) -> None:
        satellites = list(band.satellites)
        # Also without satellites: this waits until the samples are there, and time must not run ahead of them
        address = band.source.address(band.sample, band.count) if isinstance(band.source, RingSamples) else None
        if satellites:
            if address is not None:
                self.block.send_from(satellites, address, band.count, self.shift)
            else:
                values = band.source.read(band.sample, band.count)
                values = np.clip(np.rint(values.view(np.float32) * level), -(1 << 15), (1 << 15) - 1).astype("<i2")
                self.block.send(satellites, values, self.shift)
        self.waiting.append((band, band.sample, satellites, level))
        band.sample += band.count

    def _take(self, check: bool = True) -> None:
        band, first, satellites, level = self.waiting.popleft()
        if satellites:
            self.block.take(2 ** self.shift / UNITY / level)
        if self.finished:
            busy = {id(satellite) for _, _, others, _ in self.waiting for satellite in others}
            for satellite in [satellite for satellite in self.finished if id(satellite) not in busy]:
                self.finished.remove(satellite)
                self.codes.release(satellite.signal, satellite.prn)
        if check and satellites and isinstance(band.source, RingSamples):
            band.source.check(first)

    def _take_all(self) -> None:
        while self.waiting:
            self._take()
