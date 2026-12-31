# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The channelizer against its model in channelizer_1_0, bit for bit and clock for clock"""
import random

import cocotb
import numpy as np
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge, RisingEdge
from vcst.utils import set_top_level

from dsp_coproc_python.channelizer_1_0 import PIPELINE, gnss_channelizer
from dsp_coproc_python.coco_helpers_1_0 import parameterize_test
from dsp_coproc_python.coco_timing_1_0 import Timing

set_top_level("channelizer_1_0", "entity", "dsp_coproc")

CLOCK_NS = 16  # about 61.44 MHz


class Bench:
    """Gives a sample in every clock, and keeps what comes out with the number of the clock. Sample 0 is in the first clock without reset"""

    def __init__(self, dut):
        self.dut, self.channelizer = dut, gnss_channelizer(int(dut.g_block.value))
        self.found = []  # (clock, first, channel, i, q, saturated)
        self.clock = 0
        dut.i_reset.value, dut.i_run.value, dut.i_i.value, dut.i_q.value = 1, 0, 0, 0
        Clock(dut.i_clk, CLOCK_NS, unit="ns").start()

    async def reset(self, clocks: int = 40):
        self.dut.i_reset.value = 1
        for number in range(clocks):
            await FallingEdge(self.dut.i_clk)
            assert number == 0 or self.dut.o_valid.value == 0
        self.dut.i_reset.value = 0
        self.clock = 0
        self.found = []

    async def send(self, i, q, run=None):
        """run: {clock: value of i_run from this clock on}"""
        dut, run = self.dut, run or {}
        for part_i, part_q in zip((np.asarray(i) & 0xFFFF).tolist(), (np.asarray(q) & 0xFFFF).tolist()):
            if self.clock in run:
                dut.i_run.value = run[self.clock]
            dut.i_i.value, dut.i_q.value = part_i, part_q
            await FallingEdge(dut.i_clk)
            self.clock += 1
            if dut.o_valid.value:
                self.found.append((self.clock, int(dut.o_first.value), int(dut.o_channel.value), dut.o_i.value.to_signed(), dut.o_q.value.to_signed(),
                                   int(dut.o_saturated.value)))

    def expected(self, i, q) -> np.ndarray:
        return self.channelizer.model(i, q)

    def check_blocks(self, i, q, numbers, found=None) -> None:
        """What came out are exactly these blocks. Block 1 is the first one"""
        channelizer, found = self.channelizer, self.found if found is None else found
        expected = self.expected(i, q)
        assert len(found) == len(numbers) * channelizer.samples, f"{len(found)} samples, not {len(numbers)} blocks"
        channels = np.repeat(np.arange(len(channelizer.counts)), channelizer.counts)
        for place, number in enumerate(numbers):
            block = np.array(found[place * channelizer.samples:(place + 1) * channelizer.samples])
            clocks = channelizer.delay + number * channelizer.period + channelizer.total_decimation * np.arange(channelizer.samples)
            assert np.array_equal(block[:, 0], clocks), f"block {number} begins in clock {block[0, 0]}, not {clocks[0]}"
            assert np.array_equal(block[:, 1], np.arange(channelizer.samples) == 0)
            assert np.array_equal(block[:, 2], channels)
            different = np.flatnonzero(block[:, 3] + 1j * block[:, 4] != expected[number - 1])
            assert not len(different), f"block {number}: {len(different)} samples are different, the first one is {different[0]}"


class PausedBench(Bench):
    """The same with pauses between the samples, and with i_change, i_ready and o_overrun. Without a sample the inputs have anything"""

    def __init__(self, dut):
        super().__init__(dut)
        self.pace, self.rng = int(dut.g_pace.value), random.Random(cocotb.RANDOM_SEED)
        slowest = max(channel.decimation for channel in self.channelizer.channels)
        self.last = self.channelizer.period + self.channelizer.num_dsps * slowest - 1  # the wide sample that ends block 0, as counted from its first one
        self.sent, self.ready, self.overruns = [], [], []  # clock of each wide sample, i_ready in each clock, clocks with o_overrun
        dut.i_valid.value, dut.i_change.value, dut.i_ready.value = 0, 0, 1

    def set_fast(self, fast: bool):
        """From the next reset on. Without effect if g_pace is not larger than what i_fast brings"""
        slow, total = int(self.dut.g_pace.value), self.channelizer.total_decimation
        self.dut.i_fast.value = int(fast and slow > total)
        self.pace = total if fast and slow > total else slow

    async def reset(self, clocks: int = 40):
        """The steps at the end of the reset are the first ones"""
        dut = self.dut
        dut.i_reset.value = 1
        for number in range(clocks):
            self._anything()
            dut.i_change.value = 0
            if number == clocks - 1:
                dut.i_phase_steps.value = self._port(self.channelizer.steps)
            await FallingEdge(dut.i_clk)
            assert number == 0 or (dut.o_valid.value == 0 and dut.o_overrun.value == 0)
        dut.i_reset.value = 0
        self.clock, self.found, self.sent, self.ready, self.overruns = 0, [], [], [], []

    @staticmethod
    def _port(steps) -> int:
        return sum(step << 48 * number for number, step in enumerate(steps))

    def _anything(self):
        """At the inputs, without a meaning"""
        self.dut.i_valid.value, self.dut.i_change.value = self.rng.getrandbits(1), self.rng.getrandbits(1)
        self.dut.i_i.value, self.dut.i_q.value = self.rng.getrandbits(16), self.rng.getrandbits(16)
        self.dut.i_phase_steps.value = self.rng.getrandbits(144)

    async def next(self, sample=None, steps=None, ready=1):
        """One clock. sample: (I, Q). steps: for all oscillators, from this sample on"""
        dut = self.dut
        if self.sent[-1:] == [self.clock - 1] or self.rng.random() < 0.1:  # not in every clock, as simulation is slow then
            self._anything()
        dut.i_ready.value = ready
        dut.i_valid.value = int(sample is not None)
        if sample is not None:
            dut.i_i.value, dut.i_q.value = sample[0] & 0xFFFF, sample[1] & 0xFFFF
            dut.i_change.value = int(steps is not None)
            if steps is not None:
                dut.i_phase_steps.value = self._port(steps)
            self.sent.append(self.clock)
        self.ready.append(ready)
        await FallingEdge(dut.i_clk)
        self.clock += 1
        if dut.o_overrun.value != 0:
            self.overruns.append(self.clock)
        if dut.o_valid.value != 0:
            self.found.append((self.clock, int(dut.o_first.value), int(dut.o_channel.value), dut.o_i.value.to_signed(), dut.o_q.value.to_signed(),
                               int(dut.o_saturated.value)))

    async def send_at(self, i, q, times, changes=None, ready=None):
        """times: the clock of each wide sample, in rising order. changes: {number of a sample: steps}. ready(clock): i_ready"""
        changes = changes or {}
        for number, (sample, time) in enumerate(zip(zip(np.asarray(i).tolist(), np.asarray(q).tolist()), times)):
            while self.clock < time:
                await self.next(ready=ready(self.clock) if ready else 1)
            await self.next(sample, changes.get(number), ready(self.clock) if ready else 1)

    def begins(self, number: int) -> int:
        """The clock in which the first sample of a block could be read"""
        return self.sent[number * self.channelizer.period + self.last] + PIPELINE - 4

    def check(self, i, q, numbers, changes=None) -> None:
        """What came out are exactly these blocks. Each sample comes 5 clocks after the first one in which it can be read: `pace` clocks after
        the one before it, and when i_ready is high. The last block does not have to be whole"""
        channelizer, times = self.channelizer, []
        expected = channelizer.model(i, q, sorted((changes or {}).items()))
        for number in numbers:
            clock = self.begins(number)
            for _ in range(channelizer.samples):
                while clock < len(self.ready) and not self.ready[clock]:
                    clock += 1
                times.append(clock + 5)
                clock += self.pace
        found, whole = np.array(self.found), np.concatenate([expected[number - 1] for number in numbers])
        times = np.array(times)
        whole, times = whole[times <= self.clock], times[times <= self.clock]
        assert len(times) > (len(numbers) - 1) * channelizer.samples, "there are not enough wide samples"
        assert len(found) == len(times), f"{len(found)} samples, not {len(times)}"
        different = np.flatnonzero(found[:, 0] != times)
        assert not len(different), f"sample {different[0]} comes in clock {found[different[0], 0]}, not {times[different[0]]}"
        places = np.arange(len(found)) % channelizer.samples
        assert np.array_equal(found[:, 1], places == 0)
        assert np.array_equal(found[:, 2], np.repeat(np.arange(len(channelizer.counts)), channelizer.counts)[places])
        different = np.flatnonzero(found[:, 3] + 1j * found[:, 4] != whole)
        assert not len(different), f"{len(different)} samples are different, the first one is {different[0]}"
        assert not self.overruns, f"o_overrun in clock {self.overruns[0]}"


def clocks_for(channelizer, blocks: int) -> int:
    """Until the last sample of so many blocks has come out, from block 1 on"""
    return channelizer.delay + (blocks + 1) * channelizer.period - channelizer.total_decimation + 1


def signal(channelizer, count: int, seed: int) -> tuple:
    """Noise, and a tone in each channel. As from an ADC with 12 bits: the lowest 4 are 0"""
    rng = np.random.default_rng(seed)
    n = np.arange(count)
    samples = 1500 * (rng.standard_normal(count) + 1j * rng.standard_normal(count))
    for channel in channelizer.channels:
        frequency = channel.frequency + rng.uniform(-0.4, 0.4) * channelizer.rate / channel.decimation
        samples += 2000 * np.exp(2j * np.pi * (frequency / channelizer.rate * n + rng.random()))
    return tuple((np.rint(part / 16).astype(np.int64) * 16).clip(-32768, 32752) for part in (samples.real, samples.imag))


async def samples(dut):
    bench = Bench(dut)
    await bench.reset()
    blocks = 2 if bench.channelizer.block > 100 else 5
    i, q = signal(bench.channelizer, clocks_for(bench.channelizer, blocks), cocotb.RANDOM_SEED)
    await bench.send(i, q, {0: 1})
    bench.check_blocks(i, q, range(1, blocks + 1))
    assert not any(sample[-1] for sample in bench.found)


async def full_scale(dut):
    """The largest samples there are, turning with the first channel, so that its results do not fit into 16 bits. The others see little of it"""
    bench = Bench(dut)
    await bench.reset()
    channelizer = bench.channelizer
    count = clocks_for(channelizer, 2)
    turning = np.exp(2j * np.pi * channelizer.channels[0].frequency / channelizer.rate * np.arange(count))
    i, q = (np.where(part >= 0, 32767, -32768) for part in (turning.real, turning.imag))
    await bench.send(i, q, {0: 1})
    bench.check_blocks(i, q, (1, 2))
    saturated = [any(sample[-1] for sample in bench.found if sample[2] == channel) for channel in range(len(channelizer.channels))]
    assert saturated == [result[2] for result in channelizer.results(i, q)] and saturated[0]


async def start_and_stop(dut):
    """i_run changes at any time. Out come whole blocks from the next one on, and the rest of a block does not"""
    bench, rng = Bench(dut), random.Random(cocotb.RANDOM_SEED)
    await bench.reset()
    channelizer = bench.channelizer
    period, begin = channelizer.period, channelizer.delay
    i, q = signal(channelizer, clocks_for(channelizer, 13), cocotb.RANDOM_SEED)
    # On in the middle of block 1, off in that of block 4, on again in block 6, and off and on in the same block from 8 to 12
    on, off, again = (begin + period * number + rng.randrange(period // 4, period * 3 // 4) for number in (1, 4, 6))
    changes, ends = {on: 1, off: 0, again: 1}, {4: off}
    # A few clocks, so that samples are on their way out of the memory when it is on again. These come in every 2nd clock, so begin with either one
    for number, (pause, odd) in enumerate(((1, 0), (1, 1), (2, 0), (3, 1), (rng.randrange(1, 20), rng.randrange(2))), 8):
        ends[number] = begin + period * number + 2 * rng.randrange(10, period // 4) + odd
        changes |= {ends[number]: 0, ends[number] + pause: 1}
    await bench.send(i, q, changes)
    parts = {number: [sample for sample in bench.found if begin + number * period <= sample[0] < begin + (number + 1) * period] for number in range(16)}
    whole = [number for number, part in parts.items() if len(part) == channelizer.samples]
    assert whole == [2, 3, 7, 13]
    bench.check_blocks(i, q, whole, [sample for number in whole for sample in parts[number]])
    for number, end in ends.items():
        assert 0 < len(parts[number]) < channelizer.samples and parts[number][-1][0] <= end + 1
    assert not any(parts[number] for number in (0, 1, 5, 6))


async def reset_at_any_time(dut):
    """Everything begins again, whatever was going on. The oscillators too"""
    bench, rng = Bench(dut), random.Random(cocotb.RANDOM_SEED)
    dut.i_run.value = 1
    for _ in range(3):
        await bench.reset(rng.randrange(1, 60))
        i, q = signal(bench.channelizer, clocks_for(bench.channelizer, 1) + rng.randrange(bench.channelizer.period), rng.randrange(1 << 32))
        await bench.send(i, q)
        bench.check_blocks(i, q, [1], bench.found[:bench.channelizer.samples])


async def other_frequencies(dut):
    """The steps of the oscillators from the outside"""
    bench, rng = Bench(dut), random.Random(cocotb.RANDOM_SEED)
    bench.channelizer.steps = [rng.randrange(1 << 48) for _ in bench.channelizer.steps]
    dut.i_phase_steps.value = sum(step << 48 * number for number, step in enumerate(bench.channelizer.steps))
    await bench.reset()
    i, q = signal(bench.channelizer, clocks_for(bench.channelizer, 1), cocotb.RANDOM_SEED)
    await bench.send(i, q, {0: 1})
    bench.check_blocks(i, q, [1])


def random_steps(rng) -> list:
    return [rng.randrange(1 << 48) for _ in range(3)]


def times_with_pauses(rng, channelizer, pace: int, count: int) -> list:
    """The clocks of wide samples that come out of a FIFO with 64 words: some at once, then none for a while. Now and then it is a long while"""
    clocks = pace / channelizer.total_decimation  # for each sample, on average
    while channelizer.spare_clocks(pace, clocks) < 64 * clocks + 5:
        clocks += 0.01
    times, late, begin = [], 0, rng.randrange(3)
    for number in range(count):
        if rng.random() < 0.02:
            late = rng.uniform(0, 64 * clocks)
        if rng.random() < 0.0003:
            begin += rng.randrange(6000)
        times.append(max(round(begin + number * clocks + late), times[-1] + 1 if times else 0))
    return times


async def pauses(dut):
    """Samples come when they want, and the steps of the oscillators change at any of them, also at two in a row"""
    bench = PausedBench(dut)
    channelizer, rng = bench.channelizer, bench.rng
    dut.i_run.value = 1
    for blocks in (2, 5):
        channelizer.steps = random_steps(rng)
        bench.set_fast(blocks == 5)
        await bench.reset(rng.randrange(2, 60))  # the very first edge of the clock comes before the inputs have a value
        count = (blocks + 2) * channelizer.period + bench.last
        i, q = signal(channelizer, count, rng.randrange(1 << 32))
        numbers = [rng.randrange(count) for _ in range(20)] + [0] * rng.randrange(2) + [number * channelizer.period for number in (1, 3)]
        changes = {number + more: random_steps(rng) for number in numbers for more in range(rng.randrange(1, 4))}
        await bench.send_at(i, q, times_with_pauses(rng, channelizer, bench.pace, count), changes)
        bench.check(i, q, range(1, blocks + 2), changes)


async def in_every_clock(dut):
    """New steps at any sample, without a pause between the samples"""
    bench = PausedBench(dut)
    channelizer, rng = bench.channelizer, bench.rng
    dut.i_run.value = 1
    await bench.reset()
    count = 4 * channelizer.period + bench.last
    i, q = signal(channelizer, count, cocotb.RANDOM_SEED)
    changes = {number + more: random_steps(rng) for number in rng.sample(range(count), 15) for more in range(rng.randrange(1, 4))}
    await bench.send_at(i, q, range(count), changes)
    bench.check(i, q, range(1, 4), changes)


async def radio(dut):
    """As in a radio: the block has 200 MHz, the samples come with the clock of the radio, and those that come out go into a FIFO with 64 words that
    it empties, one word in each clock. i_ready is low when only 8 places are left. The clock of the radio stops twice."""
    bench = PausedBench(dut)
    channelizer, rng = bench.channelizer, bench.rng
    dut.i_run.value = 1
    for rate, blocks in ((61.44, 1),) if channelizer.block > 100 else ((61.44, 3), (40, 2), (5, 1)):
        await bench.reset()
        count = (blocks + 1) * channelizer.period + bench.last + 1
        i, q = signal(channelizer, count, rng.randrange(1 << 32))
        clocks, stops = 200 / rate, {rng.randrange(count): rng.randrange(300, 3000) for _ in range(2)}
        edges, stopped = [], 0
        for number in range(count + channelizer.period):
            stopped += stops.get(number, 0)
            edges.append(int(number * clocks + stopped))
        times, taken, in_fifo, most = iter(zip(edges, zip(i.tolist(), q.tolist()))), iter(edges), 0, 0
        time, sample = next(times)
        take = next(taken)
        while take is not None:
            came = len(bench.found)
            ready = int(in_fifo <= 56)
            if bench.clock == time:
                await bench.next(sample, None, ready)
                time, sample = next(times, (None, None))
            else:
                await bench.next(None, None, ready)
            if bench.clock > take:
                in_fifo = max(0, in_fifo - 1)
                take = next(taken, None)
            in_fifo += len(bench.found) - came
            most = max(most, in_fifo)
        assert most <= 64 and (most > 56 or rate > 33.4), f"{most} words in the FIFO"
        assert len(bench.found) == (blocks + 1) * channelizer.samples
        bench.check(i, q, range(1, blocks + 2))


async def just_in_time(dut, fast=False):
    """i_ready is low so long that each sample is read just before it is too late, and then a clock longer. That is what Channelizer.spare_clocks says"""
    bench = PausedBench(dut)
    bench.set_fast(fast)
    channelizer, rng, pace = bench.channelizer, bench.rng, bench.pace
    dut.i_run.value = 1
    await bench.reset()
    clocks = 2 * pace
    first = np.cumsum([0, *channelizer.counts])[:-1].tolist()
    places = [0, first[1] - 1, first[1], first[2], rng.randrange(channelizer.samples), channelizer.samples - 1]
    count = (2 * len(places) + 3) * channelizer.period + bench.last
    i, q = signal(channelizer, count, cocotb.RANDOM_SEED)
    low, late = [], {}
    for number, place in enumerate(places):
        spare = channelizer.spare_clocks(pace, clocks, place)
        for block, longer in ((2 * number + 1, 0), (2 * number + 2, 1)):
            begin = (block * channelizer.period + bench.last) * clocks + PIPELINE - 4 + place * pace
            low.append((begin, begin + spare + longer))
        late[2 * number + 2] = place
    await bench.send_at(i, q, range(0, count * clocks, clocks), ready=lambda clock: int(not any(begin <= clock < end for begin, end in low)))
    expected = channelizer.model(i, q)
    found = np.split(np.array(bench.found), np.flatnonzero([sample[1] for sample in bench.found])[1:])
    lost, written_over = 0, 0
    for number, block in enumerate(found[:len(low)], 1):
        clock = (number * channelizer.period + bench.last) * clocks
        overruns = [overrun for overrun in bench.overruns if clock + PIPELINE < overrun <= clock + PIPELINE + channelizer.period * clocks]
        values = block[:, 3] + 1j * block[:, 4]
        right = expected[number - 1, :len(values)] == values
        if number not in late:
            assert len(values) == channelizer.samples and right.all() and not overruns, f"block {number}"
        elif len(values) == channelizer.samples - 1:
            assert right.all() and len(overruns) == 1 and found[number][0, 0] - overruns[0] >= 3, f"block {number}"
            lost += 1
        else:
            wrong = np.flatnonzero(~right)
            assert len(wrong) == 1 and len(overruns) == 1 and block[wrong[0], 0] - overruns[0] >= 3, f"block {number}"
            channel = block[wrong[0], 2]
            place = wrong[0] - first[channel] + sum(channelizer.counts[:channel])
            assert values[wrong[0]] == expected[number + 1, place]  # that of the next block but one
            written_over += 1
    assert lost and written_over and lost + written_over == len(places) == len(bench.overruns)


async def nobody_listens(dut):
    """While i_run is low i_ready does not matter, and nothing gets lost. i_run can go low while a sample waits"""
    bench = PausedBench(dut)
    channelizer, rng = bench.channelizer, bench.rng
    dut.i_run.value = 1
    await bench.reset()
    clocks, blocks = pace_clocks(channelizer, bench.pace), 7
    count = blocks * channelizer.period + bench.last + channelizer.period
    i, q = signal(channelizer, count, cocotb.RANDOM_SEED)
    begin = [int((number * channelizer.period + bench.last) * clocks) + PIPELINE for number in range(blocks + 1)]
    length = begin[1] - begin[0]
    low, high = begin[2] + rng.randrange(length // 4, length // 2), begin[5] + rng.randrange(length // 4, length // 2)

    def ready(clock):
        dut.i_run.value = int(not low <= clock < high)
        return int(not low - 50 <= clock < high)
    await bench.send_at(i, q, [int(number * clocks) for number in range(count)], ready=ready)
    assert not bench.overruns
    found = np.array(bench.found)
    assert not any(low < clock <= begin[6] for clock in found[:, 0])
    after = found[found[:, 0] > begin[6]]
    before = found[found[:, 0] <= low]
    expected = channelizer.model(i, q)
    assert len(before) > channelizer.samples
    assert np.array_equal(before[:, 3] + 1j * before[:, 4], np.concatenate(expected[:2])[:len(before)])
    assert len(after) > channelizer.samples and after[0, 1] == 1
    assert np.array_equal(after[:, 3] + 1j * after[:, 4], np.concatenate(expected[5:7])[:len(after)])


def pace_clocks(channelizer, pace: int) -> float:
    """Clocks for each wide sample, with some to spare"""
    return pace / channelizer.total_decimation + 0.3


async def reset_in_a_pause(dut):
    """Nothing from before a reset is left, also if it lasts only one clock and the first sample comes right after it"""
    bench = PausedBench(dut)
    channelizer, rng = bench.channelizer, bench.rng
    dut.i_run.value = 1
    for number in range(4):
        channelizer.steps = random_steps(rng)
        bench.set_fast(number % 2 == 1)
        await bench.reset(rng.randrange(1, 4) if number else 40)
        # The next reset comes while block 2 is read. Its first sample comes PIPELINE + 1 clocks after the wide sample that ends it
        count = 2 * channelizer.period + bench.last + rng.randrange(PIPELINE + 2, channelizer.period)
        i, q = signal(channelizer, count, rng.randrange(1 << 32))
        begin, clocks = rng.randrange(3), pace_clocks(channelizer, bench.pace)
        changes = {} if number % 2 else {rng.randrange(count): random_steps(rng)}
        await bench.send_at(i, q, [begin + int(place * clocks) for place in range(count)], changes)
        bench.check(i, q, (1, 2), changes)
    # Nobody takes samples, until one is written over. The second time the reset comes between this and the message
    written_over = None
    for _ in range(2):
        await bench.reset()
        while not bench.overruns and bench.clock != written_over:
            await bench.next((0, 0), ready=0)
        if bench.overruns:
            written_over = bench.clock - 2
    await bench.reset(1)
    for _ in range(8):
        await bench.next()
    assert written_over and not bench.overruns


async def record_timing(dut):
    """Records docs/channelizer_timing.json: i_run goes high, and a block begins"""
    bench = Bench(dut)
    await bench.reset()
    channelizer = bench.channelizer
    dut.i_i.value, dut.i_q.value = 8000, 0
    begin = channelizer.delay + 2 * channelizer.period
    await ClockCycles(dut.i_clk, begin - 7)
    sample = lambda port: lambda: str(port.value.to_signed()) if dut.o_valid.value else None  # noqa: E731
    wave = Timing(dut.i_clk, {
        "i_run": lambda: int(dut.i_run.value),
        " ": None,
        "o_valid": lambda: int(dut.o_valid.value),
        "o_first": lambda: int(dut.o_first.value) if dut.o_valid.value else None,
        "o_channel": lambda: str(int(dut.o_channel.value)) if dut.o_valid.value else None,
        "o_i": sample(dut.o_i), "o_q": sample(dut.o_q)})
    while wave.clocks < 14:
        await RisingEdge(dut.i_clk)
        if wave.clocks == 1:
            dut.i_run.value = 1
    wave.finish("channelizer", "channelizer_timing", "The beginning of a block")


async def record_waiting(dut):
    """Records docs/channelizer_ready_timing.json: i_ready is low for a while"""
    bench = PausedBench(dut)
    dut.i_run.value = 1
    await bench.reset()
    count = bench.channelizer.period + bench.last + 1
    for number in range(4 * count):  # a sample in each 4th clock
        await bench.next((8000, 0) if number % 4 == 0 else None)
    while not dut.o_first.value or not dut.o_valid.value:
        await bench.next()
    sample = lambda port: lambda: str(port.value.to_signed()) if dut.o_valid.value else None  # noqa: E731
    wave = Timing(dut.i_clk, {
        "i_ready": lambda: int(dut.i_ready.value),
        " ": None,
        "o_valid": lambda: int(dut.o_valid.value),
        "o_channel": lambda: str(int(dut.o_channel.value)) if dut.o_valid.value else None,
        "o_i": sample(dut.o_i), "o_q": sample(dut.o_q)})
    while wave.clocks < 26:
        await RisingEdge(dut.i_clk)
        dut.i_ready.value = int(not 3 <= wave.clocks < 14)
    wave.finish("channelizer", "channelizer_ready_timing", "The reading waits, with g_pace = 6")


async def record(dut):
    await (record_timing if int(dut.g_pace.value) == gnss_channelizer().total_decimation else record_waiting)(dut)


parameterize_test(record, "timing")
parameterize_test(samples, "blocks")
parameterize_test(full_scale, "too_large")
parameterize_test(start_and_stop, "run")
parameterize_test(reset_at_any_time, "reset")
parameterize_test(other_frequencies, "frequencies")
parameterize_test(pauses, "with_pauses")
parameterize_test(in_every_clock, "new_steps")
parameterize_test(radio, "radio_clocks")
parameterize_test(just_in_time, "overrun")
parameterize_test(just_in_time, "overrun_fast", fast=True)
parameterize_test(nobody_listens, "run_and_ready")
parameterize_test(reset_in_a_pause, "short_reset")
