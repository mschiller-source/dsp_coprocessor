# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""What the processing blocks compute, bit for bit

A stream is two numpy arrays of int64, I and Q, with the 32 bits that the blocks pass to each other.
"""
from typing import NamedTuple

import numpy as np

from dsp_coproc_python.packet_1_0 import GAIN_FRACTION_BITS, Gain

DATA_WIDTH = 27         # inside the blocks
COEFFICIENT_WIDTH = 18


class Stream(NamedTuple):
    i: np.ndarray
    q: np.ndarray
    saturated: bool = False

    def __len__(self):
        return len(self.i)

    @classmethod
    def from_sc32(cls, data: bytes) -> "Stream":
        """From samples as they are in memory with memory_sc32"""
        values = np.frombuffer(data, dtype="<i4").astype(np.int64)
        return cls(values[0::2], values[1::2])

    @classmethod
    def from_sc16(cls, data: bytes) -> "Stream":
        """From samples as they are in memory without memory_sc32"""
        values = np.frombuffer(data, dtype="<i2").astype(np.int64) << 16
        return cls(values[0::2], values[1::2])

    def to_sc32(self) -> bytes:
        return np.stack([self.i, self.q], axis=1).astype("<i4").tobytes()

    def to_sc16(self) -> tuple:
        """(samples in memory, saturated): the DMA rounds when it writes them"""
        values, saturated = shift_round(np.stack([self.i, self.q], axis=1), 16, 16)
        return values.astype("<i2").tobytes(), self.saturated or saturated


def shift_round(values, shift: int, width: int) -> tuple:
    """(values * 2**-shift rounded to the nearest, or the even one, in this many bits; any saturated)"""
    values = np.asarray(values, dtype=np.int64)
    if shift <= 0:
        rounded = values << -shift
    else:
        shift = min(shift, 62)
        rounded = values >> shift
        rest = values - (rounded << shift)
        half = 1 << (shift - 1)
        rounded = rounded + ((rest > half) | ((rest == half) & (rounded & 1 == 1)))
    limit = 1 << (width - 1)
    result = np.clip(rounded, -limit, limit - 1)
    return result, bool(np.any(result != rounded))


def quantize(coefficients) -> tuple:
    """(I, Q) as integers of 18 bits, from complex numbers with parts from -1 to 1"""
    coefficients = np.asarray(coefficients, dtype=complex)
    limit = 1 << (COEFFICIENT_WIDTH - 1)
    parts = [np.rint(part * limit).astype(np.int64) for part in (coefficients.real, coefficients.imag)]
    if any(np.any(np.abs(part) > limit) for part in parts):
        raise ValueError("a coefficient is larger than 1")
    return tuple(np.minimum(part, limit - 1) for part in parts)


def _shift_in(stream: Stream, shift: int, width: int) -> Stream:
    i, saturated_i = shift_round(stream.i, 32 - width + shift, width)
    q, saturated_q = shift_round(stream.q, 32 - width + shift, width)
    return Stream(i, q, stream.saturated or saturated_i or saturated_q)


def _gain_out(stream: Stream, width: int, headroom: int, gain: Gain) -> Stream:
    shift = GAIN_FRACTION_BITS - (32 - width) - headroom + gain.out_shift
    i, saturated_i = shift_round(stream.i * gain.out_gain, shift, 32)
    q, saturated_q = shift_round(stream.q * gain.out_gain, shift, 32)
    return Stream(i, q, stream.saturated or saturated_i or saturated_q)


def complex_mult(first: Stream, second: Stream, gain: Gain) -> Stream:
    """The output of pkt_complex_mult. The longer input is cut."""
    count = min(len(first), len(second))
    a = _shift_in(Stream(first.i[:count], first.q[:count], first.saturated), gain.in_shift, DATA_WIDTH)
    b = _shift_in(Stream(second.i[:count], second.q[:count], second.saturated), gain.in_shift_2, COEFFICIENT_WIDTH)
    i, saturated_i = shift_round(a.i * b.i - a.q * b.q, COEFFICIENT_WIDTH, DATA_WIDTH)
    q, saturated_q = shift_round(a.i * b.q + a.q * b.i, COEFFICIENT_WIDTH, DATA_WIDTH)
    return _gain_out(Stream(i, q, a.saturated or b.saturated or saturated_i or saturated_q), DATA_WIDTH, 1, gain)


def coeff_memory(samples: Stream, coefficients: tuple, block_length: int, gain: Gain) -> Stream:
    """The second output of pkt_coeff_memory; the first one is the input. coefficients is (I, Q) of the set."""
    index = np.arange(len(samples)) % block_length
    return _gain_out(Stream(np.asarray(coefficients[0])[index], np.asarray(coefficients[1])[index],
                            samples.saturated), COEFFICIENT_WIDTH, 0, gain)
