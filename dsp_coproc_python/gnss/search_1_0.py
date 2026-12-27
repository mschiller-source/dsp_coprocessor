# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Finds a satellite: its code phase and its frequency

The spectrum of the samples, moved by a number of bins, times the one of the code. Each block has two periods of samples and
one of the code, so that a data bit or a secondary code, which may change the sign at each period, takes nothing away.
"""
from typing import NamedTuple, Optional

import numpy as np
from scipy import fft

from dsp_coproc_python.gnss.correlator_1_0 import Settings, correlate
from dsp_coproc_python.gnss.samples_1_0 import Samples
from dsp_coproc_python.gnss.signals_1_0 import Signal, Tap

DETECTED = 8.0  # standard deviations of the noise


class Found(NamedTuple):
    strength: float    # of the peak, in standard deviations of the noise
    code_phase: float  # chips, at sample 0
    doppler: float     # Hz, next to the carrier of the signal


class Search:
    """The spectra of the first periods of a recording, which all satellites of a system share"""

    def __init__(self, samples: Samples, signal: Signal, seconds: float):
        self.samples, self.signal = samples, signal
        self.size = round(samples.rate * signal.period)
        if abs(self.size - samples.rate * signal.period) > 1e-6:
            raise ValueError("a period of the code has to be a whole number of samples")
        blocks = min(round(seconds / signal.period), len(samples) // self.size - 1)
        if blocks < 1:
            raise ValueError("the recording is shorter than two periods of the code")
        self.spectra = np.array([fft.fft(samples.values[n * self.size:(n + 2) * self.size]) for n in range(blocks)])

    def find(self, prn: int, expected: float = 0.0, width: float = 6000.0) -> Optional[Found]:
        """Looks for a Doppler shift of expected +- width Hz. None if nothing is there"""
        signal, size, rate = self.signal, self.size, self.samples.rate
        replica = signal.replicas(prn)[signal.tracked]
        code = replica[np.floor((np.arange(size) + 0.5) * 2 * signal.chips / size).astype(int)]
        code = np.conj(fft.fft(code, 2 * size))
        step = rate / (2 * size)
        offset = signal.carrier - self.samples.center
        best = (0.0, 0, 0.0)
        for shift in range(int(np.floor((offset + expected - width) / step)),
                           int(np.ceil((offset + expected + width) / step)) + 1):
            doppler = shift * step - offset
            power = np.zeros(size)
            for n, spectrum in enumerate(self.spectra):
                lags = fft.ifft(np.roll(spectrum, -shift) * code)[:size]
                # The code moves with the carrier: back to where it was at sample 0
                power += np.roll(np.abs(lags) ** 2, round(doppler / signal.carrier * n * size))
            peak = int(power.argmax())
            noise = np.delete(power, np.arange(peak - 8, peak + 9) % size)
            strength = (power[peak] - noise.mean()) / noise.std()
            if strength > best[0]:
                best = (strength, peak, doppler)
        strength, peak, doppler = best
        if strength < DETECTED:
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
        code_rate = signal.chip_rate * (1 + doppler / signal.carrier)
        carrier = signal.carrier - self.samples.center + doppler
        sums = np.array([correlate(self.samples, replicas, (Tap(signal.tracked, 0.0),),
                                   Settings(n * count, count, code_phase + code_rate / rate * n * count, code_rate,
                                            carrier / rate * n * count % 1, carrier))[0] for n in range(pieces)])
        size = 1 << 15
        line = np.abs(fft.fft(sums ** 2, size))
        frequencies = fft.fftfreq(size, count / rate) / 2
        line[np.abs(frequencies) > 0.8 * step] = 0
        return float(doppler + frequencies[line.argmax()])
