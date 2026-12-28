# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The loops that follow one satellite

    channel = Channel(signal, prn, samples, found)
    while (settings := channel.settings()).first + settings.count <= len(samples):
        channel.take(settings, correlate(samples, channel.replicas, signal.taps, settings))
    track = channel.track()

One record of correlator sums for each period of the code. settings() may be asked for several records ahead, and take() then gets
their sums later, in the same order: what it finds goes into the records from then on. The replica is only a forecast then, but the loops
know what it was. They turn the sums to where they expect the carrier by now, so they work as if the replica had been corrected after
each period. packets_1_0 does it for whole packets.

The code loop gets the speed from the carrier, so it can be slow. A signal with a pilot is followed on its pilot: until the place
in the secondary code is known like one with data, where half a turn makes no difference, and after that over the whole turn.

follow_all() does this for many satellites side by side, and so goes only once through a recording that does not fit in memory.
"""
from array import array
from collections import deque
from dataclasses import dataclass
from functools import cached_property
from typing import Iterator, NamedTuple, Optional

import numpy as np

from dsp_coproc_python.gnss.correlator_1_0 import Settings, correlate
from dsp_coproc_python.gnss.samples_1_0 import BLOCK, Source
from dsp_coproc_python.gnss.search_1_0 import Found
from dsp_coproc_python.gnss.signals_1_0 import EARLY, LATE, PROMPT, VERY_EARLY, VERY_LATE, Key, Signal

CARRIER_BANDWIDTH = 12.0  # Hz
LARGEST_BANDWIDTH = 0.12  # for each second of the period of the code: a wider loop has old errors and is not stable
CODE_BANDWIDTH = 1.0      # Hz
DAMPING = 0.7071
SIDE_PEAK = 0.5           # chips from the peak of BOC(1,1) to the ones beside it, about
SIDE_RECORDS = 50         # until the loops know if they are on one of those
SETTLING = 0.5            # seconds until the loops are good enough for the secondary code
SECONDARY_SIGMAS = 7.0    # how far the best place in the secondary code has to stand out
LOCKED = 0.3              # of the lock in one second. Without a signal it is below 0.2, and noise lowers that of a weak one
SETTLED = 2               # seconds that the loops get until the first one that counts
LONG = 3 * SETTLED + 1    # seconds of a recording. In a shorter one other seconds count, see Track
LARGEST_JUMP = 15.0       # metres that the code may move against the carrier from one second to the next
LARGEST_JUMP_CHIPS = 0.05  # or so many chips, if that is more: the noise of the long chips of GLONASS alone makes jumps of 17 m


@dataclass
class Track:
    """What the loops have measured, one value for each period of the code"""
    signal: Signal
    prn: int                  # for GLONASS the frequency channel, see Key
    rate: float               # of the samples
    first: np.ndarray         # sample number
    code_phase: np.ndarray    # chips at that sample, as measured. Chips of the periods before are not in it
    doppler: np.ndarray       # Hz
    turns: np.ndarray         # of the Doppler shift since the first record
    sums: np.ndarray          # [record, tap], turned so that the signal is real
    secondary: Optional[int]  # chip of the secondary code in the first record
    begin: float = 0.0        # seconds: the time of sample 0

    def sample_at(self, second: float) -> float:
        return (second - self.begin) * self.rate

    def second_of(self, sample: float) -> float:
        return self.begin + sample / self.rate

    @property
    def key(self) -> Key:
        return self.signal.key(self.prn)

    @property
    def satellite(self) -> str:
        return self.signal.satellite(self.prn)

    @property
    def carrier(self) -> float:
        """Hz, without the Doppler shift"""
        return self.signal.carrier_of(self.prn)

    @cached_property
    def _moved(self) -> np.ndarray:
        """Chips since the first record, as the carrier says"""
        return self.signal.chip_rate * ((self.first - self.first[0]) / self.rate + self.turns / self.carrier)

    @cached_property
    def _apart(self) -> np.ndarray:
        """Chips that the code says more than the carrier. Nearly constant, with the noise of the code"""
        return np.arange(len(self.first)) * self.signal.chips + self.code_phase - self._moved

    @cached_property
    def _seconds(self) -> np.ndarray:
        """[second, record] of the time after the loops have settled, without what is left at the end"""
        size = round(1 / self.signal.period)
        start = min(SETTLED * size, len(self.first) // 3)
        count = (len(self.first) - start) // size
        return start + np.arange(count * size).reshape(count, size)

    @cached_property
    def locks(self) -> np.ndarray:
        """For each second: 1 when all of the power is where the carrier loop puts it, 0 without a signal. Noise makes it smaller"""
        return _lock(self.sums[self._seconds, PROMPT])

    @cached_property
    def good(self) -> slice:
        """The records from when the loops have settled until the satellite is lost, or until samples are missing"""
        seconds = self._seconds
        bad = self.locks < LOCKED
        largest = max(LARGEST_JUMP / self.signal.chip_length, LARGEST_JUMP_CHIPS)
        jumps = np.abs(np.diff(self._apart[seconds].mean(axis=1))) > largest
        bad[1:] |= jumps
        if not bad.any():
            return slice(seconds[0, 0], len(self.first)) if len(seconds) else slice(0, 0)
        # It may have begun in the second before
        return slice(seconds[0, 0], seconds[max(0, int(bad.argmax()) - 1), 0])

    def follows(self, sample: float) -> bool:
        good = self.first[self.good]
        return len(good) > 0 and good[0] <= sample <= good[-1] + self.rate

    @property
    def cn0(self) -> float:
        """Carrier to noise density in dBHz

        From the second and the fourth moment of the magnitude, which the noise of the carrier loop does not touch.
        """
        power = np.abs(self.sums[self.good, PROMPT]) ** 2
        if not len(power):
            return 0.0
        signal = np.sqrt(max(0.0, 2 * np.mean(power) ** 2 - np.mean(power ** 2)))
        ratio = signal / (np.mean(power) - signal) / self.signal.period if signal < np.mean(power) else np.inf
        return float(10 * np.log10(max(ratio, 1.0)))

    def chips(self, sample: float, smoothing: float = 4.0) -> float:
        """Chips sent since the start of the period in the first record, at a sample number

        The carrier says how the code moves, far better than the code itself. So the difference of the two is averaged over some
        seconds around the sample, as far as there are any.
        """
        if not self.follows(sample):
            raise ValueError(f"{self.satellite} was not followed at sample {sample}")
        first = self.first[self.good]
        half = smoothing / 2 * self.rate
        near = slice(np.searchsorted(first, sample - half), np.searchsorted(first, sample + half, "right"))
        nearest = self.good.start + near.start + int(np.abs(first[near] - sample).argmin())
        after = (sample - self.first[nearest]) / self.rate
        return float(self._moved[nearest] + self.signal.chip_rate * after * (1 + self.doppler[nearest] / self.carrier)
                     + np.mean(self._apart[self.good][near]))


def _lock(prompts: np.ndarray) -> np.ndarray:
    """prompts: [second, record]"""
    power = np.mean(np.abs(prompts) ** 2, axis=1)
    return np.mean(prompts.real ** 2 - prompts.imag ** 2, axis=1) / np.where(power > 0, power, 1)


class Forecast(NamedTuple):
    """What the loops expected when they made the settings for some samples"""
    turns: float  # of the Doppler shift since the first record, at the first one of these samples
    moves: float  # chips, all corrections of the code until then


class Channel:
    def __init__(self, signal: Signal, prn: int, samples: Source, found: Found, bandwidth: float = CARRIER_BANDWIDTH):
        self.signal, self.prn, self.rate, self.begin = signal, prn, samples.rate, samples.begin
        self.carrier = signal.carrier_of(prn)
        self.offset = self.carrier - samples.center
        self.bandwidth = min(bandwidth, LARGEST_BANDWIDTH / signal.period)
        self.replicas = signal.replicas(prn)
        self.signs = None if signal.secondary is None else signal.secondary_signs(prn)
        self.secondary = None  # chip of the secondary code in the first record
        self.sign = 1          # -1 if the carrier loop holds the pilot half a turn away
        # What the loops expect at the sample `first`, the next one that has no settings yet. That is where a period of the code begins
        self.doppler = found.doppler
        code_rate = self._code_rate()
        self.first = int(np.ceil(-found.code_phase % signal.chips / code_rate * self.rate))
        phase = (found.code_phase + code_rate / self.rate * self.first) % signal.chips
        self.code_phase = phase - signal.chips if phase > signal.chips / 2 else phase
        self.carrier_phase = 0.0
        self.turns = 0.0
        self.moves = 0.0         # chips, all corrections of the code together
        self.waiting = deque()   # the forecasts of the records whose sums have not come yet
        # What take() has measured. 20 minutes have 1.2 million of them, so they are not objects
        self.taken = 0           # records
        self.measured = array("d")
        self.sums = array("f")
        self.sides = np.zeros(3)
        self.side_records = 0    # in self.sides
        self.moved_at = 0        # sample from which on the replica is on another peak

    def _code_rate(self) -> float:
        return self.signal.chip_rate * (1 + self.doppler / self.carrier)

    def expect(self, count: int) -> tuple:
        """(Settings, Forecast) for so many samples from `first` on, which then is the one behind them. It may be a negative number"""
        code_rate, carrier = self._code_rate(), self.offset + self.doppler
        result = Settings(self.first, count, self.code_phase, code_rate, self.carrier_phase, carrier), Forecast(self.turns, self.moves)
        time = count / self.rate
        self.first += count
        self.code_phase += code_rate * time
        self.carrier_phase = (self.carrier_phase + carrier * time) % 1
        self.turns += self.doppler * time
        return result

    def settings(self) -> Settings:
        """For the next record, up to the end of the period"""
        count = int(np.ceil((self.signal.chips - self.code_phase) / self._code_rate() * self.rate))
        settings, forecast = self.expect(count)
        self.code_phase -= self.signal.chips
        self.waiting.append(forecast)
        return settings

    def take(self, settings: Settings, sums: np.ndarray):
        """The sums of the oldest record that has none yet"""
        self.add(settings, self.waiting.popleft(), sums)

    def add(self, settings: Settings, forecast: Forecast, sums: np.ndarray):
        """The sums of the next record, and what the loops expected at its first sample"""
        signal, period = self.signal, self.signal.period
        sums = np.asarray(sums, np.complex128)  # with fewer bits all that follows would be rounded to those
        # The sums are next to the forecast. What the loops have learned since then, from the records before this one, is not an error any
        # more. So the sums are turned to where they expect the carrier now, as if that had been the replica. Nothing is lost by that as
        # long as the forecast was right to some 100 Hz, for a period of 1 ms
        half = settings.count / 2 / self.rate
        behind = (self.first - settings.first - settings.count) / self.rate
        turns = self.turns - self.doppler * (half + behind)  # in the middle of the record
        moved = turns - (forecast.turns + (settings.carrier - self.offset) * half)
        sums = sums * np.exp(-2j * np.pi * moved)
        prompt = sums[PROMPT]
        if prompt == 0:
            carrier_error = 0.0
        elif self.secondary is not None:
            sign = self.signs[(self.taken + self.secondary) % len(self.signs)] * self.sign
            carrier_error = np.angle(prompt * sign) / (2 * np.pi)
        else:
            carrier_error = np.arctan(prompt.imag / prompt.real) / (2 * np.pi) if prompt.real else 0.25
        early, late = abs(sums[EARLY]), abs(sums[LATE])
        code_error = (early - late) / (early + late) * (1 - signal.slope * signal.spacing) / signal.slope if early + late else 0.0
        self.measured.extend((settings.first, settings.code_phase + code_error, self.doppler, turns - self.doppler * half))
        self.sums.frombytes(sums.astype(np.complex64).tobytes())
        self.taken += 1
        code_error -= self.moves - forecast.moves
        # The carrier: a loop of second order. A change of the frequency counts from the end of the record on
        natural = self.bandwidth * 8 * DAMPING / (4 * DAMPING ** 2 + 1)
        change = natural ** 2 * period * carrier_error
        correction = 2 * DAMPING * natural * period * carrier_error + change * behind
        self.carrier_phase = (self.carrier_phase + correction) % 1
        self.turns += correction
        self.doppler += change
        # The code: first order
        move = 4 * CODE_BANDWIDTH * period * code_error
        self.code_phase += move
        self.moves += move
        if signal.boc and settings.first >= self.moved_at:
            self._leave_side_peak(sums)
        if self.signs is not None and self.secondary is None:
            self._find_secondary()

    def _leave_side_peak(self, sums: np.ndarray):
        """BOC(1,1) has peaks of half the height beside the right one. On one of them, the right one is what a neighbour sees"""
        self.sides += 0.02 * (np.abs(sums[[VERY_EARLY, PROMPT, VERY_LATE]]) - self.sides)
        self.side_records += 1
        if self.side_records < SIDE_RECORDS:
            return
        for side, move in ((0, SIDE_PEAK), (2, -SIDE_PEAK)):
            if self.sides[side] > 1.3 * self.sides[1]:
                self.code_phase += move  # not in self.moves: the errors of the records before are next to the wrong peak
                self.sides[:] = 0
                self.side_records, self.moved_at = 0, self.first
                return

    def _find_secondary(self):
        """Tries again and again, with all the prompt sums there are"""
        period, length = self.signal.period, len(self.signs)
        skip = int(SETTLING / period)
        count = self.taken - skip
        if count < 2 * min(length, 100) or count % 25:
            return
        prompts = self._sums()[skip:, PROMPT].real.astype(float)
        prompts = prompts / np.sqrt(np.mean(prompts ** 2) or 1)
        # Where the first of these sums is in the code, for all places at once
        match = np.zeros(length)
        np.add.at(match, np.arange(count) % length, prompts)
        match = np.fft.ifft(np.fft.fft(self.signs) * np.conj(np.fft.fft(match))).real / np.sqrt(count)
        best = int(np.abs(match).argmax())
        others = np.abs(np.delete(match, best)).max()
        if abs(match[best]) < SECONDARY_SIGMAS or abs(match[best]) < 1.5 * others:
            return
        self.secondary = (best - skip) % length
        self.sign = -1 if match[best] < 0 else 1

    @property
    def hopeless(self) -> bool:
        """The first second that counts is over just now, and there was no satellite in it: a false find of the search"""
        size = round(1 / self.signal.period)
        return self.taken == (SETTLED + 1) * size and _lock(self._sums()[None, -size:, PROMPT])[0] < LOCKED

    def _sums(self) -> np.ndarray:
        """[record, tap]"""
        return np.array(self.sums).view(np.complex64).reshape(-1, len(self.signal.taps))

    def track(self) -> Track:
        first, code_phase, doppler, turns = np.array(self.measured).reshape(-1, 4).T.copy()
        first, sums = first.astype(np.int64), self._sums()
        if self.secondary is not None:
            sums *= self.sign
            tracked = [n for n, tap in enumerate(self.signal.taps) if tap.code == self.signal.tracked]
            sums[:, tracked] *= self.signs[(np.arange(len(sums)) + self.secondary) % len(self.signs)][:, None]
        return Track(self.signal, self.prn, self.rate, first, code_phase, doppler, turns, sums, self.secondary, self.begin)


def _steps(samples: Source, channel: Channel, late: int) -> Iterator[int]:
    """Before each record: up to which sample it needs the recording"""
    waiting = deque()
    while (end := (settings := channel.settings()).first + settings.count) <= len(samples):
        yield end
        waiting.append((settings, correlate(samples, channel.replicas, channel.signal.taps, settings)))
        if len(waiting) > late:
            channel.take(*waiting.popleft())
            if samples.seconds > LONG and channel.hopeless:
                return


def follow_all(samples: Source, jobs: list, late: int = 0, bandwidth: float = CARRIER_BANDWIDTH) -> list:
    """The Track of each satellite, to the end of the samples, or shorter if there was none. jobs: (signal, prn, found) for each of them

    bandwidth: Hz, of the carrier loop. A signal with a long code may get less, see LARGEST_BANDWIDTH
    late: how many records are on their way when the sums of one come back, as from hardware.
    All of them are followed through a block of samples before the next one is read.
    """
    channels = [Channel(signal, prn, samples, found, bandwidth) for signal, prn, found in jobs]
    steps = [_steps(samples, channel, late) for channel in channels]
    needed = [next(step, np.inf) for step in steps]
    for end in range(BLOCK, len(samples) + BLOCK, BLOCK):
        for n, step in enumerate(steps):
            while needed[n] <= end:
                needed[n] = next(step, np.inf)
    return [channel.track() for channel in channels]


def follow(samples: Source, signal: Signal, prn: int, found: Found, late: int = 0, bandwidth: float = CARRIER_BANDWIDTH) -> Track:
    """One satellite, see follow_all()"""
    return follow_all(samples, [(signal, prn, found)], late, bandwidth)[0]
