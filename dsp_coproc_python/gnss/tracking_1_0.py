# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The loops that follow one satellite

    channel = Channel(signal, prn, samples, found)
    while (settings := channel.settings()).first + settings.count <= len(samples):
        channel.take(settings, correlate(samples, channel.replicas, signal.taps, settings))
    track = channel.track()

One record of correlator sums for each period of the code. settings() may be asked for several records ahead, and take() then gets
their sums later, in the same order: what it finds goes into the records from then on. The later the sums come, the slower the
carrier loop has to be: 6 Hz are right for sums that are 40 ms late.

The code loop gets the speed from the carrier, so it can be slow. A signal with a pilot is followed on its pilot: until the place
in the secondary code is known like one with data, where half a turn makes no difference, and after that over the whole turn.
"""
from collections import deque
from dataclasses import dataclass
from functools import cached_property
from typing import Optional

import numpy as np

from dsp_coproc_python.gnss.correlator_1_0 import Settings, correlate
from dsp_coproc_python.gnss.samples_1_0 import Samples
from dsp_coproc_python.gnss.search_1_0 import Found
from dsp_coproc_python.gnss.signals_1_0 import EARLY, LATE, PROMPT, VERY_EARLY, VERY_LATE, Signal

CARRIER_BANDWIDTH = 12.0  # Hz
CODE_BANDWIDTH = 1.0      # Hz
DAMPING = 0.7071
SIDE_PEAK = 0.5           # chips from the peak of BOC(1,1) to the ones beside it, about
SETTLING = 0.5            # seconds until the loops are good enough for the secondary code
SECONDARY_SIGMAS = 7.0    # how far the best place in the secondary code has to stand out
LOCKED = 0.3              # of the lock in one second. Without a signal it is below 0.2, and noise lowers that of a weak one
LARGEST_JUMP = 15.0       # metres that the code may move against the carrier from one second to the next


@dataclass
class Track:
    """What the loops have measured, one value for each period of the code"""
    signal: Signal
    prn: int
    rate: float               # of the samples
    first: np.ndarray         # sample number
    code_phase: np.ndarray    # chips at that sample, as measured. Chips of the periods before are not in it
    doppler: np.ndarray       # Hz
    turns: np.ndarray         # of the Doppler shift since the first record
    sums: np.ndarray          # [record, tap], turned so that the signal is real
    secondary: Optional[int]  # chip of the secondary code in the first record

    @property
    def satellite(self) -> str:
        return self.signal.satellite(self.prn)

    @cached_property
    def _moved(self) -> np.ndarray:
        """Chips since the first record, as the carrier says"""
        return self.signal.chip_rate * ((self.first - self.first[0]) / self.rate + self.turns / self.signal.carrier)

    @cached_property
    def _apart(self) -> np.ndarray:
        """Chips that the code says more than the carrier. Nearly constant, with the noise of the code"""
        return np.arange(len(self.first)) * self.signal.chips + self.code_phase - self._moved

    @cached_property
    def _seconds(self) -> np.ndarray:
        """[second, record] of the time after the loops have settled, without what is left at the end"""
        size = round(1 / self.signal.period)
        start = min(2 * size, len(self.first) // 3)
        count = (len(self.first) - start) // size
        return start + np.arange(count * size).reshape(count, size)

    @cached_property
    def locks(self) -> np.ndarray:
        """For each second: 1 when all of the power is where the carrier loop puts it, 0 without a signal. Noise makes it smaller"""
        prompt = self.sums[self._seconds, PROMPT]
        power = np.mean(np.abs(prompt) ** 2, axis=1)
        return np.mean(prompt.real ** 2 - prompt.imag ** 2, axis=1) / np.where(power > 0, power, 1)

    @cached_property
    def good(self) -> slice:
        """The records from when the loops have settled until the satellite is lost, or until samples are missing"""
        seconds = self._seconds
        bad = self.locks < LOCKED
        jumps = np.abs(np.diff(self._apart[seconds].mean(axis=1))) * self.signal.chip_length > LARGEST_JUMP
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
        near = np.abs(first - sample) <= smoothing / 2 * self.rate
        nearest = self.good.start + int(np.abs(first - sample).argmin())
        after = (sample - self.first[nearest]) / self.rate
        return float(self._moved[nearest] + self.signal.chip_rate * after * (1 + self.doppler[nearest] / self.signal.carrier)
                     + np.mean(self._apart[self.good][near]))


class Channel:
    def __init__(self, signal: Signal, prn: int, samples: Samples, found: Found, bandwidth: float = CARRIER_BANDWIDTH):
        self.signal, self.prn, self.rate = signal, prn, samples.rate
        self.offset = signal.carrier - samples.center
        self.bandwidth = bandwidth
        self.replicas = signal.replicas(prn)
        self.signs = None if signal.secondary is None else signal.secondary_signs(prn)
        self.secondary = None  # chip of the secondary code in the first record
        self.half_turn = 0     # records before the carrier loop was turned round
        # Of the next record: it begins with the first sample of a period of the code
        self.doppler = found.doppler
        code_rate = self._code_rate()
        self.first = int(np.ceil(-found.code_phase % signal.chips / code_rate * self.rate))
        phase = (found.code_phase + code_rate / self.rate * self.first) % signal.chips
        self.code_phase = phase - signal.chips if phase > signal.chips / 2 else phase
        self.carrier_phase = 0.0
        self.turns = 0.0
        self.waiting = deque()  # the turns of the records whose sums have not come yet
        self.records = []
        self.sides = np.zeros(3)
        self.sides_from = 50    # record from which on self.sides means something

    @property
    def _next(self) -> int:
        """Number of the next record"""
        return len(self.records) + len(self.waiting)

    def _code_rate(self) -> float:
        return self.signal.chip_rate * (1 + self.doppler / self.signal.carrier)

    def settings(self) -> Settings:
        """For the next record, up to the end of the period"""
        code_rate, carrier = self._code_rate(), self.offset + self.doppler
        count = int(np.ceil((self.signal.chips - self.code_phase) / code_rate * self.rate))
        settings = Settings(self.first, count, self.code_phase, code_rate, self.carrier_phase, carrier)
        self.waiting.append(self.turns)
        time = count / self.rate
        self.first += count
        self.code_phase += code_rate * time - self.signal.chips
        self.carrier_phase = (self.carrier_phase + carrier * time) % 1
        self.turns += self.doppler * time
        return settings

    def take(self, settings: Settings, sums: np.ndarray):
        """The sums of the oldest record that has none yet"""
        signal, period = self.signal, self.signal.period
        sums = np.asarray(sums, np.complex128)  # with fewer bits all that follows would be rounded to those
        number = len(self.records)
        prompt = sums[PROMPT]
        if prompt == 0:
            carrier_error = 0.0
        elif self.secondary is not None:
            sign = self.signs[(number + self.secondary) % len(self.signs)] * (-1 if number < self.half_turn else 1)
            carrier_error = np.angle(prompt * sign) / (2 * np.pi)
        else:
            carrier_error = np.arctan(prompt.imag / prompt.real) / (2 * np.pi) if prompt.real else 0.25
        early, late = abs(sums[EARLY]), abs(sums[LATE])
        code_error = (early - late) / (early + late) * (1 - signal.slope * signal.spacing) / signal.slope if early + late else 0.0
        self.records.append((settings.first, settings.code_phase + code_error, settings.carrier - self.offset,
                             self.waiting.popleft(), sums))
        # The carrier: a loop of second order
        natural = self.bandwidth * 8 * DAMPING / (4 * DAMPING ** 2 + 1)
        correction = 2 * DAMPING * natural * period * carrier_error
        self.carrier_phase = (self.carrier_phase + correction) % 1
        self.turns += correction
        self.doppler += natural ** 2 * period * carrier_error
        # The code: first order
        self.code_phase += 4 * CODE_BANDWIDTH * period * code_error
        if signal.boc:
            self._leave_side_peak(sums)
        if self.signs is not None and self.secondary is None:
            self._find_secondary()

    def _leave_side_peak(self, sums: np.ndarray):
        """BOC(1,1) has peaks of half the height beside the right one. On one of them, the right one is what a neighbour sees"""
        self.sides += 0.02 * (np.abs(sums[[VERY_EARLY, PROMPT, VERY_LATE]]) - self.sides)
        if len(self.records) < self.sides_from:
            return
        for side, move in ((0, SIDE_PEAK), (2, -SIDE_PEAK)):
            if self.sides[side] > 1.3 * self.sides[1]:
                self.code_phase += move
                self.sides[:] = 0
                self.sides_from = self._next + 50
                return

    def _find_secondary(self):
        """Tries again and again, with all the prompt sums there are"""
        period, length = self.signal.period, len(self.signs)
        skip = int(SETTLING / period)
        count = len(self.records) - skip
        if count < 2 * min(length, 100) or count % 25:
            return
        prompts = np.array([record[4][PROMPT] for record in self.records[skip:]]).real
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
        if match[best] < 0:  # the loop holds the carrier half a turn away
            self.carrier_phase = (self.carrier_phase + 0.5) % 1
            self.half_turn = self._next

    def track(self) -> Track:
        first, code_phase, doppler, turns, sums = map(np.array, zip(*self.records))
        if self.secondary is not None:
            sums[:self.half_turn] *= -1
            tracked = [n for n, tap in enumerate(self.signal.taps) if tap.code == self.signal.tracked]
            sums[:, tracked] *= self.signs[(np.arange(len(sums)) + self.secondary) % len(self.signs)][:, None]
        return Track(self.signal, self.prn, self.rate, first, code_phase, doppler, turns, sums, self.secondary)


def follow(samples: Samples, signal: Signal, prn: int, found: Found, late: int = 0, bandwidth: float = CARRIER_BANDWIDTH) -> Track:
    """To the end of the samples. late: how many records are on their way when the sums of one come back, as from hardware"""
    channel = Channel(signal, prn, samples, found, bandwidth)
    waiting = deque()
    while (settings := channel.settings()).first + settings.count <= len(samples):
        waiting.append((settings, correlate(samples, channel.replicas, signal.taps, settings)))
        if len(waiting) > late:
            channel.take(*waiting.popleft())
    return channel.track()
