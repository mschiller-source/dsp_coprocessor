# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The model of clock_correction_1_0.vhd, bit for bit: the raw samples of a radio through the resampler, or past it, and through the channelizer

    correction = ClockCorrection()
    stream = correction.model(i, q, Settings(steps, step), [(n, Settings(other_steps, other_step))])
    stream.blocks                          # what comes out from block 1 on, one in each row
    stream.numbers                         # S of the first sample of each block
    stream.changes                         # [(S0, P0, step), ...], as in the registers

Raw sample 0 is the first one after a start of the path. A command counts by the number of the raw sample in the clock in which software writes it, so
what comes out only depends on the samples and on these numbers:

- correction off: the write to the upper half of the step of an oscillator
- correction on: APPLY

The radio sends the settings to the other clock as one word, and marks the raw sample MARK samples after it. The oscillators and the resampler take them
over at the next beginning of a block: the first raw sample with a number that is a multiple of `period`, from the one with the mark on. With the
correction: the first corrected sample with such a number, if the one before it needs the raw sample with the mark, or one behind it.
"""
from typing import NamedTuple, Optional, Sequence

import numpy as np

from dsp_coproc_python.channelizer_1_0 import gnss_channelizer
from dsp_coproc_python.resampler_stream_1_0 import BEFORE, BEHIND, ONE, resample_stream

LIMIT = 50 * ONE // 10**6  # so far from ONE a step may be
MARK = 16                  # raw samples from a word with settings to the one with its mark. The word goes one clock after the write
NEXT = 128                 # raw samples from one word to the next one


class Settings(NamedTuple):
    steps: Sequence[int]        # of the oscillators, 48 bits. 2**48 is a full turn for each corrected sample
    step: Optional[int] = None  # raw samples for each corrected one, times ONE. None: the correction is off


class Stream(NamedTuple):
    blocks: np.ndarray   # complex numbers with parts of 16 bits, one block in each row
    numbers: np.ndarray  # S of the first sample of each block. Sample k of a block has 2 * k more
    changes: list        # [(S0, P0 times ONE, step), ...] with the correction. The first one is that of the start
    first: list          # [(number of a wide sample, the steps of the oscillators from it on), ...]


def is_allowed(step: int) -> bool:
    return abs(step - ONE) <= LIMIT


def marks(commands: Sequence) -> list:
    """[(number of the raw sample with the mark, Settings), ...] for [(number of the raw sample in the clock of a write, Settings), ...]

    What is written while a word is on its way goes with the next one, all of it together"""
    result, sent, waiting = [], None, sorted(commands, key=lambda command: command[0])
    while waiting:
        now = waiting[0][0] + 1 if sent is None else max(waiting[0][0] + 1, sent + NEXT)
        while waiting and waiting[0][0] < now:
            settings = waiting.pop(0)[1]
        result.append((now + MARK, settings))
        sent = now
    return result


class ClockCorrection:
    def __init__(self, block: int = 640):
        self.channelizer = gnss_channelizer(block)
        self.period = self.channelizer.period
        self.delay = self.channelizer.delay  # o_time is S + (i_time - N) + delay without the correction

    def first_corrected(self, mark: int, number: int, position: int, step: int) -> int:
        """S0 of a change. number, position, step: S0, P0 and the step of the change before it"""
        # The first sample that needs raw sample `mark` or one behind it. It can be the last one of a block
        last = number + max(0, -((position - (mark - BEHIND) * ONE) // step))
        return max(-(-(last + 1) // self.period) * self.period, number + self.period)

    def changes(self, start: Settings, commands: Sequence = ()) -> list:
        """[(number of the first wide sample, Settings), ...]: where the settings change, the start included"""
        result, position = [(0, start)], BEFORE * ONE
        for mark, settings in marks(commands):
            number, before = result[-1]
            if (settings.step is None) != (start.step is None):
                raise ValueError("the correction can only be switched with a new start")
            if start.step is None:
                first = -(-mark // self.period) * self.period
            else:
                first = self.first_corrected(mark, number, position, before.step)
                position += (first - number) * before.step
            if first == number:  # Two words for the same block: the second one is used
                result.pop()
            result.append((first, settings))
        return result

    def model(self, i, q, start: Settings, commands: Sequence = ()) -> Stream:
        """i, q: raw samples from number 0 on. commands: [(number of the raw sample in the clock of the write, Settings), ...]"""
        changes, resampled = self.changes(start, commands), []
        if start.step is not None:
            wide = resample_stream(i, q, [(number, settings.step) for number, settings in changes])
            i, q, resampled = wide.i, wide.q, wide.changes
        first = [(number, list(settings.steps)) for number, settings in changes]
        blocks = self.channelizer.model(i, q, [change for change in first if change[0] < len(i)])
        return Stream(blocks, self.period * np.arange(1, len(blocks) + 1), resampled, first)
