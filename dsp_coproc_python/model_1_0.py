# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""What the processing blocks compute, bit for bit

A stream is two numpy arrays of int64, I and Q, with the 32 bits that the blocks pass to each other.
"""
from typing import NamedTuple

import numpy as np

from dsp_coproc_python.blocks_1_0 import TURN, Fft, Nco
from dsp_coproc_python.packet_1_0 import GAIN_FRACTION_BITS, Gain, MemoryFormat
from dsp_coproc_python.samples_1_0 import pack, unpack

DATA_WIDTH = 27         # inside the blocks
COEFFICIENT_WIDTH = 18
FIR_DATA_WIDTH = 26     # the FIR adds two samples before it multiplies


class Stream(NamedTuple):
    i: np.ndarray
    q: np.ndarray
    saturated: bool = False

    def __len__(self):
        return len(self.i)

    @classmethod
    def from_memory(cls, data: bytes, memory_format: MemoryFormat) -> "Stream":
        """What the DMA makes of samples in memory: they go to the top of the 32 bits"""
        return cls(*(part << (32 - memory_format.sample_bits // 2) for part in unpack(data, memory_format)))

    def to_memory(self, memory_format: MemoryFormat) -> tuple:
        """(samples in memory, saturated): the DMA rounds when it writes them"""
        bits = memory_format.sample_bits // 2
        (i, saturated_i), (q, saturated_q) = (shift_round(part, 32 - bits, bits) for part in (self.i, self.q))
        return pack(i, q, memory_format), self.saturated or saturated_i or saturated_q

    @classmethod
    def from_sc32(cls, data: bytes) -> "Stream":
        return cls.from_memory(data, MemoryFormat.SC32)

    def to_sc32(self) -> bytes:
        return self.to_memory(MemoryFormat.SC32)[0]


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


def _scale_out(values, width: int, headroom: int, gain: Gain) -> tuple:
    return shift_round(values * gain.out_gain, GAIN_FRACTION_BITS - (32 - width) - headroom + gain.out_shift, 32)


def _gain_out(stream: Stream, width: int, headroom: int, gain: Gain) -> Stream:
    i, saturated_i = _scale_out(stream.i, width, headroom, gain)
    q, saturated_q = _scale_out(stream.q, width, headroom, gain)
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


def _random_numbers(seed: int, count: int) -> np.ndarray:
    """Of the dither: a xorshift generator of 64 bits, see pkg_nco_1_0"""
    mask = (1 << 64) - 1
    state = (seed ^ 0x9E3779B9) << 32 | (seed ^ 0x7F4A7C15)
    numbers = np.empty(count, np.uint64)
    for k in range(count):
        numbers[k] = state
        state ^= state << 13 & mask
        state ^= state >> 7
        state ^= state << 17 & mask
    return numbers


def nco_phases(settings: Nco, count: int) -> np.ndarray:
    """The phase of each sample, with its dither, as uint64 modulo TURN"""
    n = np.arange(count, dtype=np.uint64)
    # Modulo 2**64, of which TURN is a divisor. One of n and n - 1 is even.
    pairs = np.where(n % 2 == 0, n // 2 * (n - np.uint64(1)), (n - np.uint64(1)) // 2 * n)
    start, step, growth = (np.uint64(value % TURN) for value in (settings.start_phase, settings.phase_step,
                                                                 settings.step_growth))
    phases = start + n * step + pairs * growth
    if settings.dither:
        numbers = _random_numbers(settings.seed, count) >> np.uint64(16)
        phases += (numbers & np.uint64((1 << settings.dither) - 1)) - np.uint64(1 << (settings.dither - 1))
    return phases % np.uint64(TURN)


_NCO_TABLE_LOG2 = 10
_NCO_FINE_BITS = 17
_NCO_TABLE = np.rint(2 * ((1 << (COEFFICIENT_WIDTH - 1)) - 1)
                     * np.sin((np.arange(1 << _NCO_TABLE_LOG2) + 0.5) * np.pi / 2 / (1 << _NCO_TABLE_LOG2))).astype(np.int64)


def nco_sincos(phases) -> tuple:
    """(cosine, sine) of 18 bits, as nco_sincos makes them"""
    used = (phases >> np.uint64(48 - 2 - _NCO_TABLE_LOG2 - _NCO_FINE_BITS)).astype(np.int64)
    quadrant, rest = used >> (_NCO_TABLE_LOG2 + _NCO_FINE_BITS), used % (1 << (_NCO_TABLE_LOG2 + _NCO_FINE_BITS))
    step, fine = rest >> _NCO_FINE_BITS, rest % (1 << _NCO_FINE_BITS)
    sine, cosine = _NCO_TABLE[step], _NCO_TABLE[(1 << _NCO_TABLE_LOG2) - 1 - step]
    # The distance from the middle of the step, in radians with 27 bits behind the point
    distance = ((2 * fine + 1 - (1 << _NCO_FINE_BITS)) * round(np.pi * (1 << 15)) + (1 << 16)) >> 17
    sine, cosine = ((((value + 1) << 27) + change) >> 28 for value, change in ((sine, cosine * distance),
                                                                               (cosine, -sine * distance)))
    return (np.choose(quadrant, (cosine, -sine, -cosine, sine)), np.choose(quadrant, (sine, cosine, -sine, -cosine)))


def nco(samples: Stream, settings: Nco, gain: Gain) -> Stream:
    """The second output of pkt_nco; the first one is the input"""
    return _gain_out(Stream(*nco_sincos(nco_phases(settings, len(samples))), samples.saturated),
                     COEFFICIENT_WIDTH, 0, gain)


def fft_frames(samples: Stream, settings: Fft) -> tuple:
    """(I, Q) of the frames that the FFT works on, one in each row"""
    new = settings.size - settings.overlap
    count = -(-len(samples) // new)
    index = np.arange(count)[:, None] * new + np.arange(settings.size)
    # Zeros before the first sample, and after the last one
    return tuple(np.concatenate([np.zeros(settings.overlap, np.int64), part,
                                 np.zeros(count * new - len(part), np.int64)])[index]
                 for part in (samples.i, samples.q))


def fft(samples: Stream, settings: Fft, gain: Gain) -> Stream:
    """The output of pkt_fft"""
    samples = _shift_in(samples, gain.in_shift, DATA_WIDTH)
    i, q = fft_frames(samples, settings)
    if settings.inverse:
        i, q = q, i
    frames, size = i.shape
    saturated = samples.saturated

    def narrow(parts, shift):
        nonlocal saturated
        results = [shift_round(part, shift, DATA_WIDTH) for part in parts]
        saturated = saturated or any(result[1] for result in results)
        return tuple(result[0] for result in results)

    for number, shift in enumerate(settings.stage_shifts):
        stage = settings.size_log2 - 1 - number  # it combines values that are 2**stage apart
        delay = 1 << stage
        i, q = (part.reshape(frames, -1, 2, delay) for part in (i, q))
        a_i, a_q, b_i, b_q = i[:, :, 0], q[:, :, 0], i[:, :, 1], q[:, :, 1]
        paired = stage % 2 == 0 and number > 0  # the second stage of a radix 2**2 pair
        if paired:  # the second half of each pair times -j
            b_i, b_q = b_i.copy(), b_q.copy()
            b_i[:, 1::2], b_q[:, 1::2] = b_q[:, 1::2].copy(), -b_i[:, 1::2]
        sign = -1 if settings.input_centered and number == 0 else 1
        i = np.stack([a_i + b_i, sign * (a_i - b_i)], axis=2)
        q = np.stack([a_q + b_q, sign * (a_q - b_q)], axis=2)
        i, q = narrow((i, q), shift)
        if stage % 2 == 0 and stage > 0:
            # Results of a pair come in the order k = 0, 2, 1, 3, those of a single stage k = 0, 1
            orders = (0, 2, 1, 3) if paired else (0, 1)
            exponents = np.concatenate([k * np.arange(delay) for k in orders])
            angles = 2 * np.pi * exponents / (delay * len(orders))
            limit = (1 << (COEFFICIENT_WIDTH - 1)) - 1
            w_i, w_q = np.rint(limit * np.cos(angles)).astype(np.int64), -np.rint(limit * np.sin(angles)).astype(np.int64)
            i, q = (part.reshape(frames, -1, len(exponents)) for part in (i, q))
            i, q = narrow((i * w_i - q * w_q, i * w_q + q * w_i), COEFFICIENT_WIDTH - 1)

    i, q = i.reshape(frames, size), q.reshape(frames, size)
    index = np.arange(size)
    reverse = sum((index >> bit & 1) << (settings.size_log2 - 1 - bit) for bit in range(settings.size_log2))
    if settings.output_centered:
        reverse = reverse[index ^ size // 2]
    part = reverse[settings.first:settings.first + settings.output_count]
    i, q = i[:, part].reshape(-1), q[:, part].reshape(-1)
    if settings.inverse:
        i, q = q, i
    return _gain_out(Stream(i, q, saturated), DATA_WIDTH, 0, gain)


def fir(samples: Stream, half, decimation: int, shift: int, gain_i: Gain, gain_q: Gain) -> Stream:
    """The output of pkt_fir. half is the first half of the coefficients, the second one is its mirror image.

    The results that would need samples from before the packet are dropped, and so is an incomplete block of
    samples at its end. A packet without a result ends with the error flag.
    """
    half = np.asarray(half)
    if not np.issubdtype(half.dtype, np.integer):
        raise TypeError("the coefficients must be whole numbers, see quantize_fir")
    half = half.astype(np.int64)
    taps = np.concatenate([half, half[::-1]])
    first = len(taps) // decimation  # one more than has to be, so that packets overlap by the number of taps
    parts, saturated = [], samples.saturated
    for part, gain in ((samples.i, gain_i), (samples.q, gain_q)):
        part, saturated_in = shift_round(part, 32 - FIR_DATA_WIDTH + gain.in_shift, FIR_DATA_WIDTH)
        part = np.convolve(part, taps)[:len(part)][decimation - 1::decimation][first:]
        part, saturated_sum = shift_round(part, COEFFICIENT_WIDTH - 1 + shift, DATA_WIDTH)
        part, saturated_out = _scale_out(part, DATA_WIDTH, 1, gain)
        parts.append(part)
        saturated = saturated or saturated_in or saturated_sum or saturated_out
    return Stream(*parts, saturated)
