# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""resampler_stream against its model in resampler_stream_1_0.py, bit for bit, with a step that changes at any time

In every clock: what belongs together changes together, and the counters are right. The positions are compared with sums of whole numbers
in Python, which are exact.
"""
import math
import random

import cocotb
import numpy as np
from cocotb.clock import Clock
from cocotb.triggers import RisingEdge, Timer
from vcst.utils import set_top_level

from dsp_coproc_python.coco_helpers_1_0 import parameterize_test, set_counter
from dsp_coproc_python.coco_timing_1_0 import Timing, bit, label
from dsp_coproc_python.resampler_coefficients_1_0 import FARROW, HALF_BAND
from dsp_coproc_python.resampler_stream_1_0 import BEFORE, BEHIND, MORE_BITS, ONE, resample_stream

set_top_level("resampler_stream_1_0", "entity", "dsp_coproc")

CLOCK_NS = 5
RATE = 61.44e6
LIMIT = ONE * 50 // 1_000_000  # how far a step can be from ONE in a radio
LATENCY = 46                   # clocks from the one in which the last sample that a result needs is taken to the one with the result
ON_THE_WAY = LATENCY // 2 + 2  # results that can be on their way through the filters, or are already decided


class Bench:
    """Gives samples, and keeps what comes out. All signals are looked at, and then change, just after a clock has begun"""

    def __init__(self, dut):
        self.dut, self.rng = dut, random.Random(cocotb.RANDOM_SEED)
        self.period = int(dut.g_period.value)
        self.clock = 0
        self.valid = False        # what i_valid is
        self.change = None        # (step, number of results before it was given)
        self.low_after = None     # clocks until i_change goes low. None: it is low
        self.release = (1, 4)     # it goes low so many clocks after o_changed
        self.junk = True          # i_step is something else while i_change is low
        self.number_offset = self.whole_offset = 0  # see counters_with_64_bits
        for signal in ("i_valid", "i_change", "i_i", "i_q", "i_step"):
            getattr(dut, signal).value = 0
        dut.i_reset.value = 1
        Clock(dut.i_clk, CLOCK_NS, unit="ns").start()

    async def next_clock(self):
        await RisingEdge(self.dut.i_clk)
        await Timer(1, unit="ns")

    async def reset(self, step: int, clocks: int = 5, change: bool = False):
        """change: i_change is already high when the reset ends. The same step is then taken again, at result g_period"""
        dut = self.dut
        dut.i_reset.value, dut.i_valid.value, dut.i_change.value = 1, 0, 0
        for number in range(clocks):
            dut.i_step.value = self.rng.getrandbits(64) if self.junk else step
            await self.next_clock()
            assert dut.o_ready.value == 0 and dut.o_valid.value == 0 and dut.o_changed.value == 0 and dut.o_new_step.value == 0
        dut.i_reset.value = 0
        self.valid = False
        dut.i_step.value = step  # in this clock, the first one without a reset, it has to be taken
        self.steps, self.positions = [(0, step)], [(0, BEFORE * ONE)]
        self.found, self.times, self.taken, self.taken_at = [], [], 0, []
        self.change, self.low_after = (step, 0) if change else None, None
        dut.i_change.value = int(change)
        self.before = None
        self.last_valid = 0
        self.first = True

    def give(self, step: int):
        """A new step waits from this clock on"""
        assert self.free
        self.dut.i_step.value, self.dut.i_change.value = step, 1
        self.change = (step, len(self.found))

    @property
    def free(self) -> bool:
        """A new step can be given: i_change has been low for a clock, and the first step has been taken"""
        return self.change is None and self.low_after is None and not self.first

    async def tick(self) -> bool:
        """The rest of this clock. True if the sample at the input was taken"""
        dut = self.dut
        took = self.valid and dut.o_ready.value == 1
        if took:
            self.taken_at.append(self.clock)
            self.taken += 1
        await self.next_clock()
        self.clock += 1
        if self.first:  # the first step has been taken
            self.first = False
            if self.junk and self.change is None:
                dut.i_step.value = self.rng.getrandbits(64)
        self.look()
        return took

    def look(self):
        """Everything at the output, in every clock"""
        dut = self.dut
        valid, changed = int(dut.o_valid.value), int(dut.o_changed.value)
        assert not (valid and self.last_valid), "two results in a row"
        self.last_valid = valid
        assert int(dut.o_new_step.value) == changed and (valid or not changed)
        assert dut.o_count.value.to_unsigned() == len(self.found) + self.number_offset
        if changed:
            step, before = self.change
            number = len(self.found)
            assert (number + self.number_offset) % self.period == 0, f"a change at result {number}"
            # The next boundary after what had already been decided when the change was given
            latest = -(-(before + ON_THE_WAY) // self.period) * self.period
            assert max(before, 1) <= number <= latest, f"given after {before} results, and in use from {number} on"
            first, position = self.positions[-1]
            self.positions.append((number, position + (number - first) * self.steps[-1][1]))
            self.steps.append((number, step))
            self.change, self.low_after = None, self.rng.randint(*self.release)
        elif self.low_after == 0:
            self.low_after = None
        elif self.low_after:
            self.low_after -= 1
        if self.low_after == 0:
            dut.i_change.value = 0
            if self.junk:
                dut.i_step.value = self.rng.getrandbits(64)
        together = tuple(signal.value.to_unsigned() for signal in (dut.o_change_number, dut.o_change_whole, dut.o_change_fraction, dut.o_step))
        if self.before != together:
            assert changed or self.before is None, "the values that belong together changed without o_changed"
            (first, position), (_, step) = self.positions[-1], self.steps[-1]
            number = first + self.number_offset if first else 0
            whole = position // ONE + (self.whole_offset if first else 0)
            assert together == (number, whole, position % ONE, step), f"S0, P0 and step are {together}"
            self.before = together
        else:
            assert not changed or self.steps[-1][1] == self.steps[-2][1]
        if valid:
            self.found.append((dut.o_i.value.to_signed(), dut.o_q.value.to_signed(), int(dut.o_saturated.value)))
            self.times.append(self.clock)

    async def send(self, i, q, valid, actions=None):
        """valid: a function that says in each clock if there is a sample. actions: one that can give a new step"""
        dut = self.dut
        parts = list(zip(np.asarray(i).tolist(), np.asarray(q).tolist()))
        number, there = 0, False
        while number < len(parts):
            if actions:
                actions()
            if not there and valid():
                there = True
            self.valid = there
            dut.i_valid.value = int(there)
            sample = parts[number] if there else (self.rng.randrange(-32768, 32768), self.rng.randrange(-32768, 32768))
            dut.i_i.value, dut.i_q.value = sample
            if await self.tick():
                number, there = number + 1, False
        self.valid = False
        dut.i_valid.value = 0
        for _ in range(LATENCY + max(20, 5 * ONE // self.steps[-1][1])):  # with a small step the last samples have many results
            await self.tick()

    def check(self, i, q, name=""):
        """All results, and nothing more, from the samples since the reset"""
        expected = resample_stream(i, q, self.steps)
        found = np.array(self.found).reshape(-1, 3)
        assert len(found) == len(expected.i), f"{name}: {len(found)} results, not {len(expected.i)}"
        wrong = np.flatnonzero((found[:, 0] != expected.i) | (found[:, 1] != expected.q) | (found[:, 2] != expected.saturated))
        assert not len(wrong), (f"{name}: {len(wrong)} of {len(found)} results are different. The first one is {wrong[0]}: {found[wrong[0]]}, not "
                                f"{expected.i[wrong[0]], expected.q[wrong[0]], expected.saturated[wrong[0]]}. Changes: {expected.changes}")
        assert expected.changes == [(first, position, step) for (first, step), (_, position) in zip(self.steps, self.positions)]
        return expected


def noise(rng, count: int, unit: int = 1) -> tuple:
    return tuple(np.array([rng.randrange(-32768, 32768) // unit * unit for _ in range(count)], dtype=np.int64) for _ in range(2))


def random_step(rng) -> int:
    """All that a radio can need, and much larger ones, so that samples without a result and with two come often"""
    return ONE + rng.choice((0, 1, -1, LIMIT, -LIMIT, *(rng.randint(-limit, limit) for limit in (LIMIT, LIMIT, ONE // 50, ONE // 50)),
                             rng.randint(-ONE // 2, ONE), ONE * 7 // 2, -ONE * 2 // 3))


async def random_changes(dut, pause):
    """New steps at any time, with any pauses of the samples"""
    bench = Bench(dut)
    rng = bench.rng
    changes = wholes = 0
    for number in range(4):
        await bench.reset(random_step(rng), rng.randint(2, 20))
        i, q = noise(rng, rng.randint(1500, 2500))

        def actions():
            if bench.free and rng.random() < rng.choice((0.5, 0.02)):
                bench.give(random_step(rng))
        # The pauses change too: long ones, so that all waits, and none
        level = [pause]

        def valid():
            if pause and rng.random() < 0.01:
                level[0] = rng.choice((0, pause, 0.98))
            return rng.random() >= level[0]
        await bench.send(i, q, valid, actions)
        expected = bench.check(i, q, f"part {number}")
        changes += len(expected.changes) - 1
        wholes += len(expected.i)
    dut._log.info(f"{changes} changes of the step in {wholes} results")
    assert changes >= 20


async def change_near_a_boundary(dut):
    """i_change goes high in each clock around the last result before a boundary. The step is used from this boundary on, or from the next one"""
    bench = Bench(dut)
    rng = bench.rng
    bench.release = (1, 1)
    chosen = {}
    boundary = 2 * bench.period
    i, q = noise(rng, 5 * bench.period + BEFORE + BEHIND)
    for slots in (False, True):  # a sample in every slot, and pauses between them
        for offset in range(-6, 5):
            await bench.reset(ONE - ONE // 100 * int(slots), 3)
            begin = bench.clock
            # With a sample in each slot the clocks of all results are known: this one is that of the first one from the boundary on
            wanted = begin + 1 + 2 * (BEFORE + BEHIND + boundary) + offset
            given = []

            def actions():
                now = bench.taken >= BEFORE + BEHIND + boundary if slots else bench.clock >= wanted
                if now and not given:
                    given.append(bench.clock)
                if given and bench.free and len(bench.steps) == 1 and bench.clock >= given[0] + (offset + 6 if slots else 0):
                    bench.give(ONE + ONE // 7)
            await bench.send(i, q, (lambda: rng.random() < 0.4) if slots else (lambda: True), actions)
            assert len(bench.steps) == 2
            assert bench.steps[1][0] in (boundary, boundary + bench.period), f"clock {offset}: from result {bench.steps[1][0]} on"
            chosen[slots, offset] = bench.steps[1][0]
            bench.check(i, q, f"clock {offset}")
    # Without pauses one of these clocks is the last one in which the change still comes in time
    order = [chosen[False, offset] for offset in range(-6, 5)]
    dut._log.info(f"in use from {order} on")
    assert order == sorted(order) and set(order) == {boundary, boundary + bench.period}


async def results_at_samples(dut):
    """Results exactly at a sample, and 2**-56 before and behind it: the last bit decides which samples they need"""
    bench = Bench(dut)
    rng = bench.rng
    bench.release = (1, 1)
    steps = [ONE - 1, ONE + 1]
    for _ in range(12):  # the way back is as long as the way there
        there = rng.choice((1, 2, LIMIT, rng.randint(1, LIMIT), ONE // 64, ONE // 64 * 3, rng.randint(1, ONE // 3), (1 << 28) - 1, 1 << 28,
                            1 << 27)) * rng.choice((-1, 1))
        steps += [ONE + there, ONE - there, *rng.choice(([], [ONE], [ONE - 1, ONE + 1], [ONE + 1, ONE - 1]))]
    i, q = noise(rng, (len(steps) + 1) * bench.period)
    await bench.reset(steps[0])
    left = steps[1:]

    def actions():
        if left and bench.free:
            bench.give(left.pop(0))
    await bench.send(i, q, lambda: rng.random() < 0.7, actions)
    bench.check(i, q)
    assert [first for first, _ in bench.steps] == [bench.period * number for number in range(len(bench.steps))]
    assert len(bench.steps) >= len(steps) - 1
    exact = sum(position % ONE == 0 for _, position in bench.positions[1:])
    dut._log.info(f"{exact} of {len(bench.positions) - 1} changes at a position that is exactly a sample")
    assert exact >= 12


async def every_second_clock(dut):
    """A sample in every 2nd clock, and one more slot for a second result from the same sample"""
    bench = Bench(dut)
    for step, count in (*((step, 900) for step in (ONE, ONE - 1, ONE + 1, ONE - LIMIT, ONE + LIMIT, ONE - ONE // 40, ONE + ONE // 40, ONE // 2)),
                        (3 * ONE + 12345, 900), (254 * ONE + ONE - 1, 1500), (ONE // 50, 80)):
        await bench.reset(step)
        i, q = noise(bench.rng, count)
        await bench.send(i, q, lambda: True)
        expected = bench.check(i, q, f"step {step / ONE}")
        slots = sorted({position // ONE for position in (BEFORE * ONE + number * step for number in range(len(expected.i)))})
        more = len(expected.i) - len(slots)  # results from the same sample as the one before
        clocks = bench.taken_at[-1] - bench.taken_at[0]
        # The last sample can go in when the second results from it, and from the one before it, are not yet decided
        least, most = (2 * (count - 1 + more - late) for late in (2 * max(1, round(ONE / step)), 0))
        assert least <= clocks <= most, f"step {step / ONE}: {clocks} clocks for {count} samples and {more} second results"
        # The latency: the last sample that a result needs is there LATENCY clocks before it. A second result comes 2 clocks later
        first = bench.times[0] - bench.taken_at[BEFORE + BEHIND]
        assert first == LATENCY, f"{first} clocks"


async def as_in_a_radio(dut):
    """As in a radio: 61.44 MSPS from a FIFO with 64 words, 200 MHz, and steps up to the limit"""
    bench = Bench(dut)
    rng = bench.rng
    for steps in ((ONE - LIMIT, ONE + LIMIT, ONE - 52596, ONE - LIMIT), (ONE + LIMIT, ONE - LIMIT)):
        await bench.reset(steps[0])
        left = list(steps[1:])
        count = (len(steps) + 1) * bench.period + 100
        n = np.arange(count)
        signal = 9000 * np.exp(2j * np.pi * 0.31 * n) + 9000 * np.exp(-2j * np.pi * 0.17 * n)
        i, q = (np.rint(part + np.random.default_rng(rng.getrandbits(32)).normal(0, 3000, count)).clip(-32768, 32767).astype(np.int64)
                for part in (signal.real, signal.imag))
        early = rng.randint(0, 100)  # the FIFO may already have some
        begin, words, most = bench.clock - early, [0], [0]
        after = [rng.choice((1, bench.period // 2, bench.period - 40))]

        def valid():
            words[0] = min(count, int((bench.clock - begin) * CLOCK_NS * 1e-9 * RATE)) - bench.taken
            most[0] = max(most[0], words[0])
            return words[0] > 0

        def actions():
            # Not only just before a boundary, but at any time in a period
            if left and bench.free and len(bench.found) >= bench.period * (len(bench.steps) - 1) + after[0]:
                bench.give(left.pop(0))
                after[0] = rng.choice((1, bench.period // 2, bench.period - 40))
        await bench.send(i, q, valid, actions)
        bench.check(i, q)
        assert len(bench.steps) == len(steps)
        before = int(early * CLOCK_NS * 1e-9 * RATE)
        dut._log.info(f"{len(bench.found)} results from {count} samples, at most {most[0]} words in the FIFO, {before} at the reset")
        assert most[0] <= before + 2


def result_weights(fraction: int) -> list:
    """How the 36 samples around a result with this part behind the point go into: the result, and the pairs in front of the Farrow filter"""
    half, nu = fraction >> 55, ((fraction >> 37 & 0x3FFFF) - (1 << 17)) / (1 << 17)
    doubled = []
    for k in range(8):
        row, place = np.zeros(BEFORE + BEHIND + 1), 2 * BEFORE + half - 3 + k
        if place % 2 == 0:
            row[place // 2] = 1
        else:
            for pair, coefficient in enumerate(HALF_BAND):
                row[place // 2 - pair] += coefficient / (1 << 17)
                row[place // 2 + 1 + pair] += coefficient / (1 << 17)
        doubled.append(row)
    result = sum(nu ** power * row[min(k, 7 - k)] / (1 << 17) * (-1 if power % 2 and k > 3 else 1) * doubled[k]
                 for power, row in enumerate(FARROW) for k in range(8))
    return [result, result, *(doubled[k] + sign * doubled[7 - k] for k in range(4) for sign in (1, -1)),
            *(sum(row[k] / (1 << 17) * (doubled[k] + (-1) ** power * doubled[7 - k]) for k in range(4)) for power, row in enumerate(FARROW))]


async def largest_values(dut):
    """The signals with the largest values there are, in the results and inside of the filters. Only the results saturate"""
    bench = Bench(dut)
    rng = bench.rng
    step, count = ONE + ONE // 97, 6000
    i, q = np.zeros(count, np.int64), np.zeros(count, np.int64)
    largest, number = 0, 0
    while True:
        position = BEFORE * ONE + number * step
        first = position // ONE - BEFORE
        if first + BEFORE + BEHIND >= count:
            break
        for part in (i, q):
            weights = rng.choice(result_weights(position % ONE)) * rng.choice((1, -1))
            part[first:first + BEFORE + BEHIND + 1] = np.where(weights > 0, 32767, -32768)
            largest = max(largest, np.abs(weights).sum())
        number += -(-(BEFORE + BEHIND + 1) * ONE // step)
    await bench.reset(step)
    await bench.send(i, q, lambda: rng.random() < 0.8)
    expected = bench.check(i, q)
    dut._log.info(f"{expected.saturated.sum()} of {len(expected.i)} results are saturated")
    assert expected.saturated.sum() > 30 and expected.i.max() == expected.q.max() == 32767 and expected.i.min() == expected.q.min() == -32768
    # Without a saturated one in I the bit comes from Q, and the other way round
    only_i, only_q = (np.abs(part + 0.5).max() < 32767 for part in (expected.i[expected.saturated], expected.q[expected.saturated]))
    assert not only_i and not only_q


def middle_sums(rng, count: int) -> np.ndarray:
    """Samples for which each sum of the Farrow filter ends in the middle between two numbers at least a few times, at a step of 1/2

    Such a sum is rare, so they are searched in many random samples: the 36 around each result that has one are taken, one after the other.
    There are about 37 of each kind in 600,000 samples. Less than 8 come once in 30 million runs.
    """
    size, blocks = BEFORE + BEHIND + 1, []
    given = np.random.default_rng(rng.getrandbits(32)).integers(-1, 1, 600_000) * 32768
    part = given.astype(np.int64) << MORE_BITS
    doubled = np.empty(2 * (len(part) - 31), np.int64)
    doubled[0::2] = part[15:-16]
    doubled[1::2] = (sum(coefficient * (part[15 - k:][:len(part) - 31] + part[16 + k:][:len(part) - 31])
                         for k, coefficient in enumerate(HALF_BAND)) + (1 << 16)) >> 17
    # At these positions nu is -1, so what comes from the power above ends with 17 zeros
    window = [doubled[1 + k:][:2 * (len(part) - size)] for k in range(8)]  # of the results at samples and halfway between them
    for power, row in enumerate(FARROW):
        total = sum(coefficient * (window[k] + (-1) ** power * window[7 - k]) for k, coefficient in enumerate(row))
        places = np.flatnonzero(total & 0x1FFFF == 0x10000)
        assert len(places) >= count, f"power {power}: only {len(places)} sums in the middle"
        blocks += [given[place // 2:place // 2 + size] for place in rng.sample(places.tolist(), count)]
    rng.shuffle(blocks)
    return np.concatenate(blocks)


async def sums_in_the_middle(dut):
    """Sums that end exactly in the middle between two numbers: both filters round them up. Random samples hardly ever give one"""
    bench = Bench(dut)
    rng = bench.rng
    for unit, step in ((1 << 10, ONE), (1 << 12, ONE + ONE // 4)):  # these often have one in the half-band filter
        await bench.reset(step)
        i, q = noise(rng, 900, unit)
        await bench.send(i, q, lambda: True)
        bench.check(i, q, f"multiples of {unit}")
    await bench.reset(ONE // 2)
    i, q = middle_sums(rng, 8), middle_sums(rng, 8)     # only about one of 20 can still be seen after the results are rounded to 16 bits
    await bench.send(i, q, lambda: True)
    bench.check(i, q, "in the Farrow filter")


async def reset_at_any_time(dut):
    """Everything begins again, and nothing of before is left: also after a reset of one clock, and in the middle of a sample or of a change"""
    bench = Bench(dut)
    rng = bench.rng
    await bench.reset(random_step(rng))
    for number in range(40):
        i, q = noise(rng, rng.randint(1, 250))

        def actions():
            if bench.free and rng.random() < 0.1:
                bench.give(random_step(rng))
        task = cocotb.start_soon(bench.send(i, q, lambda: rng.random() < 0.9, actions))
        for _ in range(rng.randint(1, 600)):
            if task.done():
                break
            await bench.next_clock()
        task.cancel()
        await bench.next_clock()
        await bench.reset(random_step(rng), rng.choice((1, 1, 2, 3, 10)), rng.random() < 0.3)
        if number % 2:
            i, q = noise(rng, rng.randint(30, 300))
            await bench.send(i, q, lambda: rng.random() < 0.9, actions)
            bench.check(i, q, f"after reset {number}")
            await bench.reset(random_step(rng), rng.choice((1, 1, 2, 3, 10)), rng.random() < 0.3)


async def counters_with_64_bits(dut):
    """The counters have 64 bits: they go on past 2**32, and past 2**48"""
    bench = Bench(dut)
    rng = bench.rng
    for bits in (32, 48):
        await bench.reset(ONE - ONE // 300)
        for _ in range(3):
            await bench.tick()
        # As if so many samples and results had been there before. The filters are empty, so nothing else is different.
        # An even number of results, as set_counter() wants it after a reset. The next change is at a multiple of the period
        multiple = math.lcm(bench.period, 2)
        bench.number_offset = ((1 << bits) - 200) // multiple * multiple
        bench.whole_offset = (1 << bits) - 300
        set_counter(dut.count, bench.number_offset)
        set_counter(dut.whole, bench.whole_offset - 1 - BEHIND)
        i, q = noise(rng, 2000)     # At least 440 results, also if all steps are the largest one of random_step()

        def actions():
            if bench.free and rng.random() < 0.05:
                bench.give(random_step(rng))
        await bench.send(i, q, lambda: rng.random() < 0.8, actions)
        bench.check(i, q)
        assert len(bench.steps) > 2 and bench.number_offset + len(bench.found) > (1 << bits) + 100
        bench.number_offset = bench.whole_offset = 0


async def record_timing(dut):
    """Records docs/resampler_stream_timing.json"""
    bench = Bench(dut)
    bench.junk, bench.release = False, (1, 1)
    step, other = ONE * 3 // 4, ONE + ONE // 4
    await bench.reset(step)
    taken = [0]

    def sample():
        if dut.i_valid.value != 1:
            return None
        taken[0] += int(dut.o_ready.value)
        return f"x{taken[0] - int(dut.o_ready.value)}"
    valid = bit(dut.o_valid)
    wave = Timing(dut.i_clk, {
        "i_valid": bit(dut.i_valid), "i_i, i_q": sample, "o_ready": bit(dut.o_ready), "i_change": bit(dut.i_change), " ": None,
        "o_valid": valid, "o_i, o_q": label(dut.o_count, lambda value: f"y{value.to_unsigned()}", when=valid), "o_changed": bit(dut.o_changed),
        "o_change_number": label(dut.o_change_number, lambda value: f"{value.to_unsigned()}"),
        "o_step": label(dut.o_step, lambda value: f"{value.to_unsigned() / ONE:g}")})
    i, q = noise(bench.rng, 48)

    def actions():
        if bench.free and len(bench.steps) == 1 and bench.taken >= 37:
            bench.give(other)
    await bench.send(i, q, lambda: True, actions)
    bench.check(i, q)
    assert bench.steps == [(0, step), (4, other)]
    wave.finish("pkt_resampler", "resampler_stream_timing", "A step of 0.75, and 1.25 from result 4 on. The period is 4 results here",
                [(3, 68), (89, 115), (139, 250)])


parameterize_test(random_changes, "no_pauses", 0)
parameterize_test(random_changes, "pauses", 0.6)
parameterize_test(change_near_a_boundary, "at_the_boundary")
parameterize_test(results_at_samples, "exact_positions")
parameterize_test(every_second_clock, "full_rate")
parameterize_test(as_in_a_radio, "clock_correction")
parameterize_test(largest_values, "largest_signals")
parameterize_test(sums_in_the_middle, "middle_values")
parameterize_test(reset_at_any_time, "resets")
parameterize_test(counters_with_64_bits, "large_counters")
parameterize_test(record_timing, "timing")
