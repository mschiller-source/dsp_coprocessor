# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""fifo_sync: compared with a Python deque in every clock, under random and extreme traffic"""
import random
from collections import deque

import cocotb
from cocotb.triggers import FallingEdge, RisingEdge
from vcst.utils import set_top_level

from dsp_coproc_python.coco_helpers_1_0 import parameterize_test, start_clock_and_reset
from dsp_coproc_python.coco_timing_1_0 import Timing, bit, label

set_top_level("fifo_sync_1_0", "entity", "dsp_coproc")


class Bench:
    """Drives both sides, and compares the FIFO with a model in every clock"""

    def __init__(self, dut):
        self.dut = dut
        self.rng = random.Random(cocotb.RANDOM_SEED)
        self.model = deque()
        self.slow_ram = bool(int(dut.g_slow_ram.value))
        self.depth = 2 ** int(dut.g_depth_log2.value) + 1 + 16 * self.slow_ram

    async def start(self):
        self.dut.i_valid.value = 0
        self.dut.i_ready.value = 0
        self.dut.i_data.value = 0
        await start_clock_and_reset(self.dut)
        await FallingEdge(self.dut.i_clk)

    async def clock(self, write, read) -> tuple:
        """One clock with these requests. Returns whether a word went in, and whether one came out."""
        dut = self.dut
        data = self.rng.getrandbits(32)
        dut.i_data.value = data
        dut.i_valid.value = int(write)
        dut.i_ready.value = int(read)
        # All outputs are registered: what they show now is what the next rising edge acts on
        written = bool(write and dut.o_ready.value == 1)
        taken = bool(read and dut.o_valid.value == 1)
        if dut.o_valid.value == 1:
            assert self.model, "a word came out of an empty FIFO"
            assert dut.o_data.value.to_unsigned() == self.model[0]
        assert dut.o_count.value.to_unsigned() == len(self.model)
        await FallingEdge(dut.i_clk)
        if taken:
            self.model.popleft()
        if written:
            self.model.append(data)
        return written, taken


async def random_traffic(dut, write_probability, read_probability):
    bench = Bench(dut)
    await bench.start()
    for _ in range(3000):
        await bench.clock(bench.rng.random() < write_probability, bench.rng.random() < read_probability)
    for _ in range(bench.depth + 10):
        await bench.clock(False, True)
    assert not bench.model, "words are left in the FIFO"


async def capacity_and_rate(dut):
    """Holds what it says, then moves a word in and out in every clock

    The full rate needs two words inside, because a word takes two clocks from input to output, or six with g_slow_ram.
    """
    bench = Bench(dut)
    await bench.start()
    for _ in range(bench.depth + 10):
        await bench.clock(True, False)
    assert len(bench.model) == bench.depth
    assert dut.o_ready.value == 0
    for _ in range(1 + bench.slow_ram):
        await bench.clock(False, True)
    for _ in range(200):
        assert await bench.clock(True, True) == (True, True)
    while len(bench.model) > (6 if bench.slow_ram else 2):
        await bench.clock(False, True)
    for _ in range(200):
        assert await bench.clock(True, True) == (True, True)


async def reset_empties(dut):
    bench = Bench(dut)
    await bench.start()
    for _ in range(bench.depth + 10):
        await bench.clock(True, False)
    dut.i_valid.value = 0
    dut.i_reset.value = 1
    await FallingEdge(dut.i_clk)
    dut.i_reset.value = 0
    bench.model.clear()
    for _ in range(10):
        await bench.clock(False, True)
    for _ in range(100):
        await bench.clock(bench.rng.random() < 0.5, bench.rng.random() < 0.5)


async def record_timing(dut):
    """Records docs/fifo_sync_timing.json: from empty to full and back to empty"""
    dut.i_valid.value = 0
    dut.i_ready.value = 0
    dut.i_data.value = 0
    await start_clock_and_reset(dut)
    wave = Timing(dut.i_clk, {
        "i_valid": bit(dut.i_valid),
        "i_data": label(dut.i_data, lambda value: f"D{value.to_unsigned()}", bit(dut.i_valid)),
        "o_ready (not full)": bit(dut.o_ready),
        " ": None,
        "o_valid (not empty)": bit(dut.o_valid),
        "o_data": label(dut.o_data, lambda value: f"D{value.to_unsigned()}", bit(dut.o_valid)),
        "i_ready": bit(dut.i_ready),
        "  ": None,
        "o_count": label(dut.o_count, lambda value: str(value.to_unsigned()))})
    word, words = 0, 6
    while wave.clocks < 19:
        await FallingEdge(dut.i_clk)
        accepted = dut.i_valid.value == 1 and dut.o_ready.value == 1
        await RisingEdge(dut.i_clk)
        word += accepted
        dut.i_valid.value = int(word < words)
        dut.i_data.value = word
        dut.i_ready.value = int(wave.clocks >= 9)
    wave.finish("fifo_sync", "fifo_sync_timing", "Filling and emptying a FIFO with g_depth_log2 = 2: 4 words and one more")


for name, probabilities in {"balanced": (0.5, 0.5), "mostly_full": (0.9, 0.3), "mostly_empty": (0.3, 0.9)}.items():
    parameterize_test(random_traffic, name, *probabilities)
parameterize_test(capacity_and_rate, "capacity_and_full_rate")
parameterize_test(reset_empties, "reset")
parameterize_test(record_timing, "timing")
