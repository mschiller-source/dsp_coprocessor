# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Coefficients for pkt_fir: from the ideal ones to what the hardware is loaded with

    half, shift = quantize_fir(low_pass(decimation), decimation)
"""
import numpy as np

COEFFICIENT_WIDTH = 18
MAX_DECIMATION = 16
MAX_SHIFT = 15


def quantize_fir(taps, decimation: int, num_dsps: int = 32) -> tuple:
    """(first half of the coefficients as integers of 18 bits, shift), from real numbers below 1

    A filter shorter than 2 * num_dsps * decimation gets zeros at both ends, so the delay does not depend on its
    length. The shift is the largest one that fits: coefficient k is taps[k] * 2**(17 + shift), and the hardware
    divides the sum by 2**(17 + shift). So the gain stays that of the taps.
    """
    if not 1 <= decimation <= MAX_DECIMATION:
        raise ValueError(f"the decimation is {decimation}, not 1 to {MAX_DECIMATION}")
    taps = np.asarray(taps)
    if taps.ndim != 1 or len(taps) == 0 or np.iscomplexobj(taps) or not np.all(np.isfinite(taps)):
        raise ValueError("the coefficients must be a list of real numbers")
    if len(taps) % 2:
        raise ValueError(f"{len(taps)} coefficients: the hardware needs an even number. "
                         "Design the filter with one more or one less")
    size = num_dsps * decimation
    if len(taps) > 2 * size:
        raise ValueError(f"{len(taps)} coefficients: decimation {decimation} has {2 * size} at most")
    half, mirrored = taps[:len(taps) // 2].astype(float), taps[:len(taps) // 2 - 1:-1].astype(float)
    # Filter design leaves errors of rounding, far below one step of 18 bits
    if np.max(np.abs(half - mirrored)) > 1e-6 * np.max(np.abs(taps)):
        raise ValueError("the coefficients are not symmetric: coefficient k must equal the one k before the end")
    half = np.concatenate([np.zeros(size - len(half)), (half + mirrored) / 2])
    for shift in range(MAX_SHIFT, -1, -1):
        rounded = np.rint(half * 2.0 ** (COEFFICIENT_WIDTH - 1 + shift))
        if np.max(np.abs(rounded)) < 1 << (COEFFICIENT_WIDTH - 1):
            return rounded.astype(np.int64), shift
    raise ValueError(f"the largest coefficient is {np.max(np.abs(half))}, and must be below 1. "
                     "Divide all of them, and make up for it with the output gain of the block")


def low_pass(decimation: int, num_dsps: int = 32, attenuation: float = 100, cutoff=None,
             stop=None) -> np.ndarray:
    """A low pass with a gain of 1 that uses all taps. Nothing that folds into its pass band is above -attenuation dB.

    cutoff is the frequency where half of the amplitude is left, in cycles per input sample. None: the widest that
    folds nothing into the pass band. With stop the cutoff is moved down, if needed, so that the stop band starts at this
    frequency at the latest.

    With 32 DSPs and 100 dB the pass band is 90 % of the output rate, and 80 % for decimation 1. More than 100 dB
    makes it narrower for nothing: 18 bit coefficients leave the stop band at -86 to -96 dB.
    """
    if attenuation < 50:
        raise ValueError(f"the attenuation is {attenuation} dB, and must be at least 50")
    size = 2 * num_dsps * decimation
    # Kaiser's formulas for the width from pass band to stop band, in cycles per input sample, and for the window
    width = (attenuation - 7.95) / (2.285 * 2 * np.pi * (size - 1))
    beta = 0.1102 * (attenuation - 8.7)
    # The middle is at half the output rate, so only what is outside of the pass band folds onto itself. Without
    # decimation nothing folds, and the stop band has to start at half the rate at the latest.
    if cutoff is None:
        cutoff = 0.5 / decimation if decimation > 1 else 0.5 - width / 2
    elif not 0 < cutoff <= 0.5:
        raise ValueError(f"the cutoff is {cutoff}, and must be above 0 and at most 0.5 cycles per input sample")
    if stop is not None:
        cutoff = min(cutoff, stop - width / 2)
    if width / 2 >= cutoff:
        raise ValueError(f"{size} coefficients are not enough for {attenuation} dB: there would be no pass band")
    taps = np.sinc(2 * cutoff * (np.arange(size) - (size - 1) / 2)) * np.kaiser(size, beta)
    return taps / np.sum(taps)
