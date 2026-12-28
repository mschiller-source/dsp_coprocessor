# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The channelizer against its model in channelizer_1_0, bit for bit and clock for clock"""
import random

import cocotb
import numpy as np
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge, RisingEdge
from vcst.utils import set_top_level

from dsp_coproc_python.channelizer_1_0 import gnss_channelizer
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


parameterize_test(record_timing, "timing")
parameterize_test(samples, "blocks")
parameterize_test(full_scale, "too_large")
parameterize_test(start_and_stop, "run")
parameterize_test(reset_at_any_time, "reset")
parameterize_test(other_frequencies, "frequencies")
