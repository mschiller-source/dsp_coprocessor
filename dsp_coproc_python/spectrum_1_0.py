# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The spectrum of a tone, and how clean it is"""
import numpy as np

# Blackman-Harris with 7 terms: sidelobes below -160 dB, so that they hide nothing. The tone is 7 bins wide each way.
_WINDOW = (0.27105140069342, -0.43329793923448, 0.21812299954311, -0.06592544638803,
           0.01081174209837, -0.00077658482522, 0.00001388721735)
_TONE_BINS = 8


def spectrum(samples, full_scale: bool = False) -> np.ndarray:
    """The level at each frequency from 0 up, as numpy.fft.fft orders them, in dB to the largest one

    With full_scale in dB to a tone with an amplitude of 1.
    """
    samples = np.asarray(samples)
    angle = 2 * np.pi * np.arange(len(samples)) / len(samples)
    level = np.abs(np.fft.fft(samples * sum(term * np.cos(k * angle) for k, term in enumerate(_WINDOW))))
    return 20 * np.log10(np.maximum(level / (_WINDOW[0] * len(samples) if full_scale else np.max(level)), 1e-15))


def without_tone(levels) -> np.ndarray:
    """The levels, with nothing where the tone is"""
    levels = np.array(levels)
    peak = int(np.argmax(levels))
    levels[np.arange(peak - _TONE_BINS, peak + _TONE_BINS + 1) % len(levels)] = -np.inf
    return levels


def sfdr(samples) -> float:
    """dB from the tone to the largest spur, at any frequency"""
    return -float(np.max(without_tone(spectrum(samples))))


def noise(samples) -> float:
    """All that is not the tone, noise and spurs, in dB to the tone"""
    levels = spectrum(samples)
    rest = without_tone(levels)
    # The window spreads a tone over some bins, by the same factor as it does with noise
    used = np.count_nonzero(np.isfinite(rest))
    return float(10 * np.log10(np.sum(10 ** (rest / 10)) * len(levels) / used / np.sum(10 ** (levels / 10))))
