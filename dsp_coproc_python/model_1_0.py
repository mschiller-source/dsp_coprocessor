# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""What the processing blocks compute, bit for bit

A stream is two numpy arrays of int64, I and Q, with the 32 bits that the blocks pass to each other.
"""
import math
from typing import NamedTuple

import numpy as np

from dsp_coproc_python.blocks_1_0 import ONE_SAMPLE, TURN, Cfar, Fft, Nco, Resampler
from dsp_coproc_python.detections_1_0 import KIND_DETECTION, KIND_SHIFT, KIND_TRAILER, RECORD
from dsp_coproc_python.packet_1_0 import GAIN_FRACTION_BITS, Gain, MemoryFormat
from dsp_coproc_python.resampler_coefficients_1_0 import FARROW, HALF_BAND
from dsp_coproc_python.samples_1_0 import pack, unpack
from dsp_coproc_python.tracker_1_0 import (CORRELATORS, FLAG_SATURATED, KIND_RECORD, KIND_REST, Correlator, Pattern, Shape,
                                           Tracker)
from dsp_coproc_python.tracker_1_0 import RECORD as TRACKER_RECORD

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


def _filtered(part: np.ndarray, taps: np.ndarray, decimation: int) -> np.ndarray:
    """np.convolve(part, taps)[:len(part)][decimation - 1::decimation], without the work for the results in between"""
    count = len(part) // decimation
    if count == 0:
        return np.zeros(0, np.int64)
    # numpy is much faster with real numbers, and they are exact as long as no sum needs more than 53 bits
    exact = int(np.abs(taps).sum()) << (FIR_DATA_WIDTH - 1) < 1 << 53
    kind = np.float64 if exact else np.int64
    rows, taps = part[:count * decimation].reshape(count, decimation).astype(kind), taps.astype(kind)
    result = np.zeros(count, kind)
    for n in range(min(decimation, len(taps))):
        result += np.convolve(rows[:, decimation - 1 - n], taps[n::decimation])[:count]
    return result.astype(np.int64)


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
        part = _filtered(part, taps, decimation)[first:]
        part, saturated_sum = shift_round(part, COEFFICIENT_WIDTH - 1 + shift, DATA_WIDTH)
        part, saturated_out = _scale_out(part, DATA_WIDTH, 1, gain)
        parts.append(part)
        saturated = saturated or saturated_in or saturated_sum or saturated_out
    return Stream(*parts, saturated)


RESAMPLER_DATA_WIDTH = 24
RESAMPLER_RESULT_WIDTH = 26


def resample(samples: Stream, settings: Resampler, gain: Gain) -> Stream:
    """The output of pkt_resampler. A packet that is too short for a result ends with the error flag."""
    shift = 32 - RESAMPLER_DATA_WIDTH + gain.in_shift
    inputs = [shift_round(part, shift, RESAMPLER_DATA_WIDTH) for part in (samples.i, samples.q)]
    saturated = samples.saturated or inputs[0][1] or inputs[1][1]
    count = settings.count(len(samples))
    if not count:
        return Stream(np.zeros(0, np.int64), np.zeros(0, np.int64), saturated)
    positions = [settings.start + number * settings.step for number in range(count)]  # too large for numpy
    whole = np.array([position // ONE_SAMPLE for position in positions])
    fraction = np.array([position % ONE_SAMPLE for position in positions])
    parts = []
    for result in between_samples([part for part, _ in inputs], whole, fraction >> 37):
        result, saturated_out = _scale_out(result, RESAMPLER_RESULT_WIDTH, RESAMPLER_RESULT_WIDTH - RESAMPLER_DATA_WIDTH, gain)
        parts.append(result)
        saturated = saturated or saturated_out
    return Stream(*parts, saturated)


def between_samples(inputs: list, whole: np.ndarray, fraction: np.ndarray) -> list:
    """The two filters of pkt_resampler, for each array of 24 bits. Its results are at the positions Resampler.BEFORE + whole + fraction / 2**19"""
    half = fraction >> 18
    nu = (fraction & 0x3FFFF) - (1 << 17)

    def round_17(values):
        """To the nearest, and up from the middle"""
        return (values + (1 << 16)) >> 17

    results, pairs = [], len(HALF_BAND)
    for part in inputs:
        # Twice the rate: sample 2 * k is input sample k + pairs - 1, and 2 * k + 1 the one in the middle behind it
        size = len(part) - 2 * pairs + 1
        doubled = np.empty(2 * size, np.int64)
        doubled[0::2] = part[pairs - 1:pairs - 1 + size]
        doubled[1::2] = round_17(sum(coefficient * (part[pairs - 1 - k:][:size] + part[pairs + k:][:size])
                                     for k, coefficient in enumerate(HALF_BAND)))
        # The 4th of 8 samples is the one before the position
        first = 2 * (whole + Resampler.BEFORE - (pairs - 1)) + half - 3
        window = [doubled[first + k] for k in range(8)]
        result = 0
        for power in range(len(FARROW) - 1, -1, -1):
            sign = -1 if power % 2 else 1
            result = round_17(result * nu + sum(coefficient * (window[k] + sign * window[7 - k])
                                                for k, coefficient in enumerate(FARROW[power])))
        results.append(result)
    return results


# 10 * log10 in steps of 1/4096 dB, from tables as in ip/power_db: of 2**e, of 1 + (m + 1/2) / 2048, and of n
_DB_EXPONENT = np.array([round(e * 40960 * math.log10(2)) for e in range(64)], dtype=np.int64)
_DB_FRACTION = np.array([round(40960 * math.log10(1 + (m + 0.5) / 2048)) for m in range(2048)], dtype=np.int64)
_DB_COUNT = np.array([0] + [round(40960 * math.log10(n)) for n in range(1, 513)], dtype=np.int64)


def power_db(values) -> np.ndarray:
    """10 * log10 of numbers with up to 64 bits, in 1/4096 dB. 0 for 0."""
    values = np.asarray(values, dtype=np.uint64)
    exponent = np.zeros(values.shape, dtype=np.uint64)
    for step in (32, 16, 8, 4, 2, 1):
        exponent += np.where(values >> exponent >= np.uint64(1 << step), np.uint64(step), np.uint64(0))
    fraction = (values << (np.uint64(63) - exponent)) >> np.uint64(52) & np.uint64(2047)
    return np.where(values == 0, 0, _DB_EXPONENT[exponent.astype(int)] + _DB_FRACTION[fraction.astype(int)])


_CORDIC_STEPS = 18          # k = 0 to 17, turns by atan(2**-k)
_CORDIC_X_STEPS = 7         # the first ones, which change x
_CORDIC_IN_BITS = 21        # of I and Q that are used, without the sign
_CORDIC_PHASE_BITS = 22     # of a full turn that are used
_CORDIC_TABLE_STEPS = 6     # directions that are the address of a table

_CORDIC_ANGLES = np.array([[round(sum(math.atan(2.0**-(first + k)) * (-1 if n >> k & 1 else 1) for k in range(_CORDIC_TABLE_STEPS))
                          / (2 * math.pi) * 2**_CORDIC_PHASE_BITS) for n in range(2**_CORDIC_TABLE_STEPS)]
                   for first in range(0, _CORDIC_STEPS, _CORDIC_TABLE_STEPS)], dtype=np.int64)


def cordic_phase(i, q) -> np.ndarray:
    """Phase of i + jq as a signed 32 bit fraction of a turn. i and q are integers of up to 32 bits."""
    i, q = np.broadcast_arrays(np.asarray(i, dtype=np.int64), np.asarray(q, dtype=np.int64))
    # Up together, until the larger one has no more than its sign in front of its leading bit
    larger = np.maximum(i ^ (i >> 63), q ^ (q >> 63))       # -1 needs no more bits than 0
    bits = np.frexp(larger.astype(np.float64))[1].astype(np.int64)
    x = (i << (32 - bits)) >> (32 - _CORDIC_IN_BITS)
    y = (q << (32 - bits)) >> (32 - _CORDIC_IN_BITS)

    address = np.zeros(i.shape, dtype=np.int64)
    for k in range(_CORDIC_STEPS):
        negative = (x < 0) != (y < 0)
        address |= negative.astype(np.int64) << k
        if k < _CORDIC_STEPS - 1:
            half = (1 << k) >> 1
            sign = np.where(negative, -1, 1)
            x, y = (x + sign * ((y + half) >> k) if k < _CORDIC_X_STEPS else x), y - sign * ((x + half) >> k)

    phase = np.where(x < 0, 1 << (_CORDIC_PHASE_BITS - 1), 0)
    for n, table in enumerate(_CORDIC_ANGLES):
        phase = phase + table[(address >> (n * _CORDIC_TABLE_STEPS)) & (2**_CORDIC_TABLE_STEPS - 1)]
    phase = np.where((i == 0) & (q == 0), 0, phase) << (32 - _CORDIC_PHASE_BITS)
    return ((phase + 2**31) & (2**32 - 1)) - 2**31


def cfar_crossings(samples: Stream, settings: Cfar, in_shift: int = 0) -> tuple:
    """For each sample: (its power, its level, the level of the noise around it, whether it is a crossing), levels in 1/4096 dB"""
    samples = _shift_in(samples, in_shift, DATA_WIDTH)
    power = samples.i ** 2 + samples.q ** 2
    count = len(power)
    # Modulo 2**64, which is enough for the difference of two of them
    total = np.concatenate([np.zeros(1, np.uint64), np.cumsum(power.astype(np.uint64), dtype=np.uint64)])
    position = np.arange(count)
    noise = np.zeros(count, np.uint64)
    cells = np.zeros(count, np.int64)
    for first, length in ((position - settings.guard_before - settings.cells_before, settings.cells_before),
                          (position + settings.guard_after + 1, settings.cells_after)):
        start, end = np.clip(first, 0, count), np.clip(first + length, 0, count)
        noise += total[end] - total[start]
        cells += end - start
    level = power_db(power)
    noise_level = np.maximum(power_db(noise) - _DB_COUNT[cells], 0)  # else single steps between zeros stand out
    crossing = ((power > 0) & (cells >= settings.fewest) & (level - noise_level > 16 * settings.alpha_steps)
                & (level >= 16 * settings.smallest_steps(in_shift)))
    return power, level, noise_level, crossing


def cfar_groups(power, crossing, settings: Cfar) -> list:
    """The positions of the crossings that are sent"""
    sent = []
    best = first = latest = None
    for at in np.flatnonzero(crossing).tolist():
        if best is not None:
            if (at - (latest if settings.chain else best) > settings.distance
                    or settings.longest and at - first >= settings.longest):
                sent.append(best)
                best = None
        if best is None:
            best = first = at
        elif power[at] > power[best]:
            best = at
        latest = at
    return sent if best is None else sent + [best]


def cfar(samples: Stream, settings: Cfar, gain: Gain) -> Stream:
    """The words behind the header, bits 31:0 in i and 63:32 in q"""
    narrow = _shift_in(samples, gain.in_shift, DATA_WIDTH)
    power, level, noise_level, crossing = cfar_crossings(samples, settings, gain.in_shift)
    sent = np.array(cfar_groups(power, crossing, settings), dtype=np.int64)
    records = np.zeros(len(sent) + 1, RECORD)
    records["sample"][:-1] = sent | KIND_DETECTION << KIND_SHIFT
    records["magnitude"][:-1] = (level[sent] + 8) >> 4
    records["noise"][:-1] = np.maximum(noise_level[sent] + 8, 0) >> 4
    records["phase"][:-1] = cordic_phase(narrow.i[sent], narrow.q[sent])
    trailer = np.array([len(sent) | KIND_TRAILER << KIND_SHIFT, len(samples)], "<u8")
    words = Stream.from_sc32(records[:-1].tobytes() + trailer.tobytes())
    return Stream(words.i, words.q, narrow.saturated)


def _shape_table(chips: np.ndarray, shape: Shape, pattern: Pattern) -> np.ndarray:
    """The replica of a code, one value for each twelfth of a chip, with those of two chips more before it and three behind it"""
    number = np.arange(-2, len(chips) + 3)
    special = np.isin(number % pattern.length, pattern.chips).astype(int)
    twelfth = np.arange(12)
    half = twelfth // 6
    weights = np.array(shape[:4], dtype=np.int64)[2 * special[:, None] + ((twelfth & 1) ^ half)]
    signs = (1 - 2 * chips[number % len(chips)].astype(np.int64))[:, None] * (1 - 2 * half * int(shape.boc))
    return (signs * weights).astype(np.float64).ravel()


def tracker_records(samples: Stream, settings: Tracker, code_memory, gain: Gain) -> np.ndarray:
    """What pkt_tracker sends, in the order in which the records end. The block may mix those of different channels in another way"""
    narrow = _shift_in(samples, gain.in_shift, COEFFICIENT_WIDTH)
    count = len(samples)
    code_memory = np.asarray(code_memory, dtype="<u8")
    results = []
    for number, channel in enumerate(settings.channels):
        if channel is None:
            continue
        cosine, sine = nco_sincos(nco_phases(Nco(channel.carrier_step, channel.carrier_phase, channel.carrier_growth), count))
        half = 1 << (COEFFICIENT_WIDTH - 1)  # rounds up from the middle, as a DSP does it. Half of full scale, so nothing saturates
        # The sums have less than 53 bits, so they are exact as floating point numbers, and that is much faster
        i = ((narrow.i * cosine + narrow.q * sine + half) >> COEFFICIENT_WIDTH).astype(np.float64)
        q = ((narrow.q * cosine - narrow.i * sine + half) >> COEFFICIENT_WIDTH).astype(np.float64)

        phase = channel.code_phase + np.arange(count + 1, dtype=np.int64) * channel.code_step
        chip = phase >> 34
        fraction = (phase[:-1] >> 14 & 0xFFFFF).astype(np.int32)  # 20 bits of it are used
        start = ((chip[:-1] % channel.length + 2) * 12).astype(np.int32)
        limits = np.arange(channel.first_chips, chip[-1] - chip[0] + 1, channel.record_chips)
        ends = [*np.searchsorted(chip - chip[0], limits).tolist(), count]  # each record ends with the last sample of a chip

        words = -(-channel.length // 64)
        codes = [np.unpackbits(code_memory[base:base + words].view(np.uint8), bitorder="little")[:channel.length]
                 for base in (channel.base_a, channel.base_b)]
        records = np.zeros(len(ends), TRACKER_RECORD)
        records["end"], records["channel"], records["kind"] = ends, number, KIND_RECORD
        records["kind"][-1] = KIND_REST
        done = {}
        # Those that software does not give have the setting 0, and the block works with that too
        for place, correlator in enumerate((*channel.correlators, *(Correlator(),) * (CORRELATORS - len(channel.correlators)))):
            if correlator not in done:
                table = _shape_table(codes[correlator.code], settings.shapes[correlator.shape], settings.pattern)
                replica = table[start + ((fraction - (correlator.late << 11)) * 12 >> 20)]
                sums = [[np.dot(part[a:b], replica[a:b]) for part in (i, q)] for a, b in zip([0] + ends, ends)]
                done[correlator] = [shift_round(row, settings.sum_shift, 32) for row in np.array(sums).astype(np.int64)]
            for record, (values, saturated) in zip(records, done[correlator]):
                record["sums"][place] = values
                record["flags"] |= FLAG_SATURATED * saturated
        results.append(records)
    results = np.concatenate(results)
    return results[np.lexsort((results["channel"], results["end"]))]


def tracker(samples: Stream, settings: Tracker, code_memory, gain: Gain) -> Stream:
    """The words behind the header, bits 31:0 in i and 63:32 in q"""
    words = Stream.from_sc32(tracker_records(samples, settings, code_memory, gain).tobytes())
    return Stream(words.i, words.q, _shift_in(samples, gain.in_shift, COEFFICIENT_WIDTH).saturated)
