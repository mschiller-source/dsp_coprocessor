# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The coefficients of pkt_resampler, how good they are, and how they were found

HALF_BAND and FARROW are the same as in pkg_resampler_1_0.vhd, which says what they are multiplied with.

    python -m dsp_coproc_python.resampler_coefficients_1_0        shows the error, and designs new ones
"""
import numpy as np

HALF_BAND = (83114, -26840, 15109, -9798, 6688, -4633, 3195, -2166, 1429, -908, 550, -313, 164, -77, 30, -9)
FARROW = ((-622, 4363, -17626, 79418),
          (267, -1690, 7752, -82164),
          (710, -4962, 18881, -14626),
          (-211, 1453, -7227, 15876),
          (-97, 627, -1293, 762))
ONE = 1 << 17


def half_band_gain(frequency, half_band) -> np.ndarray:
    """Of the samples in the middle between two others. The frequency is relative to the input rate."""
    return 2 * np.cos(2 * np.pi * np.outer(frequency, np.arange(len(half_band)) + 0.5)) @ np.asarray(half_band) / ONE


def farrow_matrix(frequency, nu, half_band, order: int, pairs: int) -> np.ndarray:
    """[behind an even or an odd sample, nu, frequency, coefficient]: the response is this times the coefficients. 1 is ideal."""
    odd = half_band_gain(frequency, half_band)
    result = np.empty((2, len(nu), len(frequency), (order + 1) * pairs), complex)
    for parity in (0, 1):
        for row, position in enumerate(nu):
            # Sample k is k - (pairs - 1) half input samples after the one before the position
            samples = [(odd if (k - pairs + 1 + parity) % 2 else 1)
                       * np.exp(1j * np.pi * frequency * (k - pairs + 1 - (position + 1) / 2)) for k in range(2 * pairs)]
            result[parity, row] = np.stack([position ** power * (samples[k] + (-1) ** power * samples[2 * pairs - 1 - k])
                                            for power in range(order + 1) for k in range(pairs)], axis=1)
    return result


def largest_error(frequency, half_band=HALF_BAND, farrow=FARROW) -> np.ndarray:
    """For each frequency the largest error of a result, relative to the amplitude of a tone there, over all positions

    It has both kinds of errors in it: the gain that is not 1, and the images of the tone around the multiples of
    the input rate, which alias to other frequencies in the output.
    """
    farrow = np.asarray(farrow)
    matrix = farrow_matrix(np.asarray(frequency), np.linspace(-1, 1, 65), half_band, farrow.shape[0] - 1, farrow.shape[1])
    return np.abs(matrix @ (farrow.ravel() / ONE) - 1).max(axis=(0, 1))


def _minimax(matrix, wanted, allowed, rounds: int) -> np.ndarray:
    """Coefficients whose largest error, relative to the allowed one, is as small as possible (Lawson's method)"""
    weight, best, result = np.ones(len(allowed)), np.inf, None
    for _ in range(rounds):
        scale = np.sqrt(weight) / allowed
        rows, right = matrix * scale[:, None], wanted * scale
        trial = np.linalg.lstsq(np.concatenate([rows.real, rows.imag]), np.concatenate([right, 0 * right]), rcond=None)[0]
        error = np.abs(matrix @ trial - wanted) / allowed
        if error.max() < best:
            best, result = error.max(), trial
        weight = weight * (error / error.max() + 1e-4)
        weight /= weight.sum()
    return result


def design(pairs: int = 16, farrow_pairs: int = 4, order: int = 4) -> tuple:
    """(half band, Farrow), rounded to 18 bits. HALF_BAND and FARROW come from here, with a search for better
    rounding behind it, which gains less than 1 dB."""
    def allowed(frequency, *level):
        return 10 ** (np.interp(frequency, [0, 0.3, 0.4, 0.42], level) / 20)
    frequency = np.linspace(0, 0.42, 300)
    matrix = 2 * np.cos(2 * np.pi * np.outer(frequency, np.arange(pairs) + 0.5))
    half_band = _minimax(matrix, np.ones(300), allowed(frequency, -100, -100, -88, -68), 150)
    half_band = np.rint(half_band * ONE).astype(int)
    frequency, nu = np.linspace(0, 0.42, 86), np.linspace(-1, 1, 33)
    matrix = farrow_matrix(frequency, nu, half_band, order, farrow_pairs).reshape(-1, (order + 1) * farrow_pairs)
    levels = np.tile(allowed(frequency, -90, -90, -82, -57), 2 * len(nu))
    farrow = _minimax(matrix, np.ones(len(matrix)), levels, 80)
    return half_band, np.rint(farrow * ONE).astype(int).reshape(order + 1, farrow_pairs)


if __name__ == "__main__":
    points = np.array([0.1, 0.2, 0.3, 1 / 3, 0.35, 0.375, 0.4, 0.41, 0.42, 0.45])
    grid = np.linspace(0, 0.45, 361)
    new = design()
    print(*(tuple(part.tolist()) for part in new), sep="\n")
    for title, coefficients in (("in use", (HALF_BAND, FARROW)), ("designed now", new)):
        error = 20 * np.log10(largest_error(grid, *coefficients))
        print(title, *(f"up to {point:.3f} {error[grid <= point + 1e-9].max():.1f} dB" for point in points), sep="\n  ")
