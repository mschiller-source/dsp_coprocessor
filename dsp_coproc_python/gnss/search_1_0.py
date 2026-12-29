# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Finds a satellite: its code phase and its frequency

The spectrum of the samples times the one of the code, moved by a number of bins. Each block has two periods of samples and
one of the code, so that a data bit or a secondary code, which may change the sign at each period, takes nothing away.
The powers of all blocks are added up, and those of data and pilot, which are at the same place.

What is not the satellite is not only noise. The code also fits a little to those of all strong satellites, of any system, and at the
same places in each block, so adding up more blocks does not take that away. Such false peaks grow with the number of places looked at.
So there is no fixed limit: false_chance() says from the spread of the powers how often there would be such a peak without the satellite.
"""
from typing import NamedTuple, Optional

import numpy as np
from scipy import fft
from scipy.special import gammainc, gammaincc

from dsp_coproc_python.gnss.correlator_1_0 import Settings, correlate
from dsp_coproc_python.gnss.samples_1_0 import Source
from dsp_coproc_python.gnss.signals_1_0 import Signal, Tap

ALLOWED = 1e-3  # false finds in a search for one satellite that is not there


class Found(NamedTuple):
    strength: float    # of the peak, in standard deviations of all that is not the satellite
    code_phase: float  # chips, at sample 0
    doppler: float     # Hz, next to the carrier of the signal


def false_chance(peak: float, spread: float, blocks: int, places: int) -> float:
    """How many of so many places have such a peak or a higher one, without the satellite. If it is far below 1, this is the chance of one

    peak: the power of the peak. spread: the standard deviation of all others. Both next to the mean power of the others
    blocks: how many powers were added up

    The power of noise in one block is exponential, with a mean of 1 here. What the other satellites add is a complex number which is the
    same in all blocks but for its phase, and over the places it is as random as noise, with a mean power of p. Then the sum has the same
    distribution as (1 + other) * E + G, with other = blocks * p, E exponential and G gamma with blocks - 1. So its mean is
    blocks + other and its variance blocks - 1 + (1 + other)^2, which gives `other` from the spread. Several satellites have other
    phases against each other in each block, so for the same spread the high peaks are rarer than this says.
    """
    # Above 1 the spread is that of the satellite itself, beside its peak
    variance = min(spread ** 2, 0.99)
    more = max(variance * blocks - 1, 1e-9)
    other = (more + np.sqrt(more * (blocks - 1))) / (1 - variance)
    power = peak * (blocks + other)
    with np.errstate(divide="ignore"):
        tail = np.log(gammainc(blocks - 1, power * other / (1 + other))) - power / (1 + other) + (blocks - 1) * np.log1p(1 / other)
    # The first one is for noise alone. It is also right where the logarithm above is one of 0
    return float(places * max(gammaincc(blocks, power), gammaincc(blocks - 1, power) + np.exp(tail)))


class Search:
    """The spectra of the first periods of a recording, which all satellites with this signal share"""

    def __init__(self, samples: Source, signal: Signal, seconds: float):
        self.samples, self.signal = samples, signal
        self.size = round(samples.rate * signal.period)
        if abs(self.size - samples.rate * signal.period) > 1e-6:
            raise ValueError("a period of the code has to be a whole number of samples")
        blocks = min(round(seconds / signal.period), len(samples) // self.size - 1)
        if blocks < 1:
            raise ValueError("the recording is shorter than two periods of the code")
        self.spectra = np.array([fft.fft(samples.read(n * self.size, 2 * self.size)) for n in range(blocks)])
        # All blocks count the same. Otherwise one with a strong pulse in it would hide the satellites in the others
        size = np.sqrt(np.mean(np.abs(self.spectra) ** 2, axis=1, keepdims=True))
        self.spectra /= np.where(size > 0, size, 1)

    def find(self, prn: int, expected: float = 0.0, width: float = 6000.0) -> Optional[Found]:
        """Looks for a Doppler shift of expected +- width Hz. None if nothing is there"""
        if not self.spectra.any():  # all of these samples are missing
            return None
        signal, size, rate = self.signal, self.size, self.samples.rate
        replicas = signal.replicas(prn)[:, np.floor((np.arange(size) + 0.5) * 2 * signal.chips / size).astype(int)]
        replicas = np.conj(fft.fft(replicas, 2 * size))
        step = rate / (2 * size)
        offset = signal.carrier_of(prn) - self.samples.center
        best = (0.0, 0, 0.0, 0.0, 0.0)
        shifts = range(int(np.floor((offset + expected - width) / step)), int(np.ceil((offset + expected + width) / step)) + 1)
        for shift in shifts:
            doppler = shift * step - offset
            moved = np.roll(replicas, shift, axis=1)
            power = np.zeros(size)
            for n, spectrum in enumerate(self.spectra):
                lags = fft.ifft(spectrum * moved)[:, :size]
                # The code moves with the carrier: back to where it was at sample 0
                power += np.roll((np.abs(lags) ** 2).sum(axis=0), round(doppler / signal.carrier_of(prn) * n * size))
            peak = int(power.argmax())
            others = np.delete(power, np.arange(peak - 8, peak + 9) % size)
            mean, spread = others.mean(), others.std()
            strength = (power[peak] - mean) / spread
            if strength > best[0]:
                best = (strength, peak, doppler, power[peak] / mean, spread / mean)
        strength, peak, doppler, *relative = best
        # Neighbours are alike, so there are really fewer places than this
        if strength == 0 or false_chance(*relative, len(self.spectra) * len(replicas), len(shifts) * size) > ALLOWED:
            return None
        # The replica above has the middle of each sample, which is half a sample late
        code_phase = (0.5 - peak) / size * signal.chips % signal.chips
        return Found(float(strength), float(code_phase), self._refine(prn, code_phase, doppler, step))

    def _refine(self, prn: int, code_phase: float, doppler: float, step: float, seconds: float = 1.0) -> float:
        """The frequency to about 1 Hz: the square of short sums has no data and no secondary code in it, and is a line at twice the error"""
        signal, rate = self.signal, self.samples.rate
        # The longer the sums, the weaker a satellite may be. A quarter of a period still covers the allowed error twice
        count = round(rate * max(0.5e-3, signal.period / 4))
        pieces = int(min(seconds, self.samples.seconds) * rate) // count
        replicas = signal.replicas(prn)
        code_rate = signal.chip_rate * (1 + doppler / signal.carrier_of(prn))
        carrier = signal.carrier_of(prn) - self.samples.center + doppler
        sums = np.array([correlate(self.samples, replicas, (Tap(signal.tracked, 0.0),),
                                   Settings(n * count, count, code_phase + code_rate / rate * n * count, code_rate,
                                            carrier / rate * n * count % 1, carrier))[0] for n in range(pieces)])
        size = 1 << 15
        line = np.abs(fft.fft(sums ** 2, size))
        frequencies = fft.fftfreq(size, count / rate) / 2
        line[np.abs(frequencies) > 0.8 * step] = 0
        return float(doppler + frequencies[line.argmax()])
