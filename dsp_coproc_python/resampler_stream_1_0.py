# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The model of resampler_stream_1_0.vhd, bit for bit: a resampler for a stream that never ends, with a step that is very close to 1 and can change

    result = resample_stream(i, q, [(0, ONE + 41123), (7680, ONE - 52000)])
    result.i, result.q                 # what comes out, 16 bits
    result.changes                     # [(S0, P0, step), ...]: from result S0 on, result S is the signal at P0 + (S - S0) * step

Steps and positions are whole numbers in 1 / ONE samples: 56 bits behind the point. Position 0 is the first sample after the reset. Nothing is
rounded in them. The samples have 16 bits, 20 in the filters, 22 between them, and the results 16 again.
"""
from typing import NamedTuple, Sequence

import numpy as np

from dsp_coproc_python.model_1_0 import between_samples, shift_round

ONE = 1 << 56
WIDTH = 16
MORE_BITS = 4           # behind the point, in the filters and of their result
BEFORE, BEHIND = 17, 18  # samples that a result needs before its position, and behind it. The first result is at BEFORE
LOW = 28                # the positions are worked out in two parts of this many bits
CHUNK = 1 << 18         # results at a time


class StreamResult(NamedTuple):
    i: np.ndarray          # int64
    q: np.ndarray
    saturated: np.ndarray  # bool, I or Q
    changes: list          # [(S0, P0, step), ...], the first one with S0 = 0, and then those whose first result is there


def segments(samples: int, changes: Sequence) -> list:
    """[(S0, P0, step, number of results), ...]: the results with one step after the other, as far as this many samples reach"""
    changes = [(int(first), int(step)) for first, step in changes]
    if not changes or changes[0][0] != 0 or any(a[0] >= b[0] for a, b in zip(changes, changes[1:])):
        raise ValueError("the changes have to begin with result 0, and to be in order")
    if any(not 0 < step < 255 * ONE for _, step in changes):
        raise ValueError("a step is 0 or too large")
    result, position, end = [], BEFORE * ONE, (samples - BEHIND) * ONE  # the first position that needs a sample more
    for (first, step), (following, _) in zip(changes, [*changes[1:], (None, None)]):
        there = max(0, -((position - end) // step))
        count = there if following is None else min(there, following - first)
        if count or not result:
            result.append((first, position, step, count))
        if following is None or count < following - first:
            break
        position += count * step
    return result


def positions(position: int, step: int, count: int) -> tuple:
    """(whole samples, 56 bits behind the point) of this many results from a position on, exactly. Up to CHUNK of them"""
    number, mask = np.arange(count, dtype=np.int64), (1 << LOW) - 1
    whole, fraction = divmod(position, ONE)
    low = (fraction & mask) + number * (step & mask)
    high = (fraction >> LOW) + number * (step >> LOW) + (low >> LOW)
    return whole + (high >> LOW), (high & mask) << LOW | low & mask


def filtered_stream(i, q, changes: Sequence) -> tuple:
    """(I, Q, segments) with MORE_BITS bits behind the point: what the filters give, before it is rounded"""
    inputs = [np.asarray(part, np.int64) for part in (i, q)]
    if inputs[0].ndim != 1 or inputs[0].shape != inputs[1].shape:
        raise ValueError("I and Q have to be as long as each other")
    limit = 1 << (WIDTH - 1)
    if any(len(part) and (part.min() < -limit or part.max() >= limit) for part in inputs):
        raise ValueError(f"a sample does not fit into {WIDTH} bits")
    parts, found = ([np.zeros(0, np.int64)], [np.zeros(0, np.int64)]), segments(len(inputs[0]), changes)
    for _, position, step, count in found:
        for done in range(0, count, CHUNK):
            whole, fraction = positions(position + done * step, step, min(CHUNK, count - done))
            first = int(whole[0]) - BEFORE
            needed = [part[first:int(whole[-1]) + BEHIND + 1] << MORE_BITS for part in inputs]
            for part, result in zip(parts, between_samples(needed, whole - whole[0], fraction >> 37)):
                part.append(result)
    return (*(np.concatenate(part) for part in parts), found)


def resample_stream(i, q, changes: Sequence) -> StreamResult:
    """All results for which the samples are there. i, q: whole numbers of 16 bits, from the first sample after the reset on

    changes: [(S0, step), ...], the first S0 is 0: step is in use from result S0 on. The hardware only changes it at multiples of g_period.
    """
    *parts, found = filtered_stream(i, q, changes)
    limit = 1 << (WIDTH + MORE_BITS - 1)
    # The largest and the smallest number that are not saturated, after they are rounded to the even one from the middle
    half = 1 << (MORE_BITS - 1)
    saturated = [(part >= limit - half) | (part < -limit - half) for part in parts]
    rounded = [shift_round(part, MORE_BITS, WIDTH)[0] for part in parts]
    return StreamResult(*rounded, saturated[0] | saturated[1], [change[:3] for change in found])
