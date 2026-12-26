# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""fifo_async: compared with a Python deque, with clocks of any ratio, under random and extreme traffic, and with resets

The registers between the clocks take a bit that has just changed at random, see sync_bits.
"""
import random
from collections import deque

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge, RisingEdge, Timer
from vcst.utils import set_top_level

from dsp_coproc_python.coco_helpers_1_0 import CLOCK_NS, parameterize_test, random_periods, start_clock
from dsp_coproc_python.coco_timing_1_0 import Timing, bit, label

set_top_level("fifo_async_1_0", "entity", "dsp_coproc")


class Bench:
    """A writer and a reader, each with its own clock. The model has the words that have not been taken."""

    def __init__(self, dut, periods=None):
        self.dut = dut
        self.rng = random.Random(cocotb.RANDOM_SEED)
        self.model = deque()
        self.depth = 2 ** int(dut.g_depth_log2.value)
        self.write, self.read = 0.0, 0.0  # how probable it is in each clock
        self.written, self.taken = 0, 0
        self.checking = True
        self.periods = random_periods(self.rng) if periods is None else periods
        dut._log.info(f"clock periods {self.periods} ps")
        self.slower = dut.i_clk_in if self.periods[0] >= self.periods[1] else dut.i_clk_out

    async def start(self):
        dut = self.dut
        dut.i_valid.value = 0
        dut.i_ready.value = 0
        dut.i_data.value = 0
        dut.i_reset_in.value = 1
        dut.i_reset_out.value = 1
        start_clock(dut.i_clk_in, self.periods[0])
        start_clock(dut.i_clk_out, self.periods[1])
        await self.end_resets()
        cocotb.start_soon(self._writer())
        cocotb.start_soon(self._reader())

    async def end_resets(self):
        """Both are in reset together for as short as the document allows. They end in any order, some time apart."""
        dut = self.dut
        await Timer(6 * max(self.periods), "ps")
        sides = [(dut.i_reset_in, dut.i_clk_in), (dut.i_reset_out, dut.i_clk_out)]
        self.rng.shuffle(sides)
        for reset, clock in sides:
            reset.value = 0
            await ClockCycles(clock, self.rng.randint(1, 12))

    async def _writer(self):
        dut = self.dut
        while True:
            await FallingEdge(dut.i_clk_in)
            if self.checking:
                count = dut.o_count.value.to_unsigned()
                assert len(self.model) <= count <= self.depth, "fewer words than there are, or more than there can be"
            data = self.rng.getrandbits(32)
            valid = dut.i_reset_in.value == 0 and self.rng.random() < self.write
            dut.i_data.value = data
            dut.i_valid.value = int(valid)
            await RisingEdge(dut.i_clk_in)
            if valid and dut.o_ready.value == 1:
                self.model.append(data)
                self.written += 1

    async def _reader(self):
        dut = self.dut
        while True:
            await FallingEdge(dut.i_clk_out)
            ready = dut.i_reset_out.value == 0 and self.rng.random() < self.read
            dut.i_ready.value = int(ready)
            if dut.o_valid.value == 1 and self.checking:
                assert self.model, "a word came out of an empty FIFO"
                assert dut.o_data.value.to_unsigned() == self.model[0]
            await RisingEdge(dut.i_clk_out)
            if ready and dut.o_valid.value == 1:
                self.model.popleft()
                self.taken += 1

    async def drain(self):
        """Everything comes out, and the input side hears of it"""
        self.write, self.read = 0.0, 1.0
        for clock in (self.dut.i_clk_in, self.dut.i_clk_out, self.dut.i_clk_in):
            await ClockCycles(clock, 3 * self.depth + 12)
        assert not self.model and self.dut.o_count.value == 0 and self.dut.o_valid.value == 0


async def random_traffic(dut, write, read):
    bench = Bench(dut)
    await bench.start()
    for _ in range(3):
        bench.write, bench.read = write, read
        await ClockCycles(bench.slower, 2000)
        await bench.drain()
    assert bench.written == bench.taken > 500


async def fill_up(dut):
    """It holds what it says, takes no word more, and loses none"""
    bench = Bench(dut)
    await bench.start()
    bench.write = 1.0
    await ClockCycles(dut.i_clk_in, bench.depth + 30)
    assert bench.written == bench.depth and dut.o_ready.value == 0
    await bench.drain()


async def full_rate(dut, periods):
    """A word in every clock of the slower side, once it runs"""
    bench = Bench(dut, periods)
    await bench.start()
    bench.write = bench.read = 1.0
    await ClockCycles(bench.slower, 60)
    await FallingEdge(bench.slower)
    start = bench.written, bench.taken
    clocks = 3000
    await ClockCycles(bench.slower, clocks)
    await FallingEdge(bench.slower)
    moved = bench.written - start[0] if bench.slower is dut.i_clk_in else bench.taken - start[1]
    assert moved == clocks, f"{moved} words in {clocks} clocks of the slower side"


async def random_resets(dut):
    """Resets in the middle of the traffic. Nothing is left of the words before, and none after it is lost."""
    bench = Bench(dut)
    await bench.start()
    rng = bench.rng
    for _ in range(40):
        bench.write, bench.read = rng.choice(((0.9, 0.3), (0.5, 0.5), (0.3, 0.9), (1.0, 0.0), (1.0, 1.0)))
        await ClockCycles(dut.i_clk_in, rng.randint(1, 80))
        sides = [(dut.i_reset_in, dut.i_clk_in), (dut.i_reset_out, dut.i_clk_out)]
        rng.shuffle(sides)
        # Between the two starts of the reset old words can come out again: whoever takes them is reset too
        bench.write = bench.read = 0.0
        await FallingEdge(dut.i_clk_in)
        await FallingEdge(dut.i_clk_out)
        bench.checking = False
        for reset, clock in sides:
            await RisingEdge(clock)
            reset.value = 1
        ending = cocotb.start_soon(bench.end_resets())
        await RisingEdge(dut.i_clk_in)
        await RisingEdge(dut.i_clk_out)
        bench.model.clear()
        bench.checking = True
        bench.write, bench.read = 1.0, 1.0  # one side can start while the other one is still in reset
        await ending
    await bench.drain()


async def record_timing(dut):
    """Records docs/fifo_async_timing.json: from empty to full and back to empty, with the same clock on both sides"""
    dut.i_valid.value = 0
    dut.i_ready.value = 0
    dut.i_data.value = 0
    dut.i_reset_in.value = 1
    dut.i_reset_out.value = 1
    Clock(dut.i_clk_in, CLOCK_NS, unit="ns").start()
    Clock(dut.i_clk_out, CLOCK_NS, unit="ns").start()
    await ClockCycles(dut.i_clk_in, 8)
    dut.i_reset_in.value = 0
    dut.i_reset_out.value = 0
    wave = Timing(dut.i_clk_in, {
        "i_valid": bit(dut.i_valid),
        "i_data": label(dut.i_data, lambda value: f"D{value.to_unsigned()}", bit(dut.i_valid)),
        "o_ready (not full)": bit(dut.o_ready),
        "o_count": label(dut.o_count, lambda value: str(value.to_unsigned())),
        " ": None,
        "o_valid (not empty)": bit(dut.o_valid),
        "o_data": label(dut.o_data, lambda value: f"D{value.to_unsigned()}", bit(dut.o_valid)),
        "i_ready": bit(dut.i_ready)})
    word, words = 0, 5
    while wave.clocks < 24:
        await FallingEdge(dut.i_clk_in)
        accepted = dut.i_valid.value == 1 and dut.o_ready.value == 1
        await RisingEdge(dut.i_clk_in)
        word += accepted
        dut.i_valid.value = int(word < words)
        dut.i_data.value = word
        dut.i_ready.value = int(wave.clocks >= 8)
    wave.finish("fifo_async", "fifo_async_timing", "Filling and emptying a FIFO with g_depth_log2 = 2: 4 words. "
                "Both sides have the same clock.")


for name, probabilities in {"balanced": (0.5, 0.5), "mostly_full": (0.9, 0.3), "mostly_empty": (0.3, 0.9),
                            "both_always": (1.0, 1.0)}.items():
    parameterize_test(random_traffic, name, *probabilities)
parameterize_test(fill_up, "capacity")
for name, clock_periods in {"same_clock": (3000, 3000), "output_faster": (3333, 2857), "input_faster": (2857, 3333),
                            "output_much_faster": (6000, 2000), "input_much_faster": (2000, 6000),
                            "almost_the_same": (3000, 3001)}.items():
    parameterize_test(full_rate, f"full_rate_{name}", clock_periods)
parameterize_test(random_resets, "resets")
parameterize_test(record_timing, "timing")
