# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""sync_reset: a reset of any length on either side resets both, and side a comes out of it last"""
import random

import cocotb
from cocotb.triggers import ClockCycles, FallingEdge, RisingEdge, Timer, ValueChange, with_timeout
from cocotb.utils import get_sim_time
from vcst.utils import set_top_level

from dsp_coproc_python.coco_helpers_1_0 import parameterize_test, random_periods, start_clock

set_top_level("sync_reset_1_0", "entity", "dsp_coproc")


async def random_resets(dut, both):
    """Short and long resets on one side or on both, also while the one before is not over"""
    rng = random.Random(cocotb.RANDOM_SEED)
    periods = random_periods(rng)
    dut._log.info(f"clock periods {periods} ps")
    sides = [(dut.i_clk_a, dut.i_reset_a, dut.o_reset_a), (dut.i_clk_b, dut.i_reset_b, dut.o_reset_b)]
    for (clock, reset, _), period in zip(sides, periods):
        reset.value = 0
        start_clock(clock, period)
    changes = []  # (time, side, value)

    async def watch(side):
        output = sides[side][2]
        while True:
            await ValueChange(output)
            changes.append((get_sim_time("ps"), side, int(output.value)))

    async def running():
        """Both are out of reset, and stay there"""
        while True:
            while dut.o_reset_a.value != 0 or dut.o_reset_b.value != 0:
                await FallingEdge(dut.i_clk_a)
            seen = len(changes)
            await ClockCycles(dut.i_clk_a, 30)
            await ClockCycles(dut.i_clk_b, 30)
            if seen == len(changes) and dut.o_reset_a.value == 0 and dut.o_reset_b.value == 0:
                return

    async def pulse(side):
        clock, reset, output = sides[side]
        await RisingEdge(clock)
        reset.value = 1
        await ClockCycles(clock, rng.choice((1, 2, rng.randint(3, 60))))
        reset.value = 0
        await FallingEdge(clock)
        assert output.value == 1, "it is not in reset"

    for side in range(2):
        cocotb.start_soon(watch(side))
    await Timer(1, unit="ps")
    assert dut.o_reset_a.value == 1 and dut.o_reset_b.value == 1, "it has to start in reset"
    await with_timeout(running(), 1, "us")

    for _ in range(150):
        changes.clear()
        started = [cocotb.start_soon(pulse(side)) for side in ((0, 1) if both else (rng.randrange(2),))]
        for _ in range(rng.choice((0, 0, 1, 3)) if both else 0):
            await Timer(rng.randint(1, 200000), unit="ps")
            for task in started:
                await task
            started.append(cocotb.start_soon(pulse(rng.randrange(2))))
        for task in started:
            await task
        await with_timeout(running(), 1, "us")
        # The last time that each of them was in reset
        starts, ends = ([max(time for time, which, value in changes if which == side and value == wanted)
                         for side in range(2)] for wanted in (1, 0))
        assert ends[1] < ends[0], "a came out before b"
        # Long enough together for all that is behind it: a pointer of a FIFO has two registers on its own side and three on
        # the other one, and one clock is for the phase
        together = min(ends) - max(starts)
        assert together >= 4 * max(periods) + 2 * min(periods), f"only {together} ps together"
        for side, which in ((0, 1), (1, 0)):
            assert starts[side] < ends[which], "one side alone was in reset"


parameterize_test(random_resets, "one_side", both=False)
parameterize_test(random_resets, "both_sides", both=True)
