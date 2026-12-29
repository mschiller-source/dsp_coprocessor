# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""sync_handshake with sync_reset, which makes its resets: a handshake in each direction, clocks of any ratio that can stop, and
resets of any length on either side at any time"""
import random

import cocotb
from cocotb.triggers import ClockCycles, FallingEdge, RisingEdge, Timer
from vcst.utils import set_top_level

from dsp_coproc_python.coco_handshake_1_0 import Ports, StoppableClock, Traffic, any_periods
from dsp_coproc_python.coco_helpers_1_0 import parameterize_test

set_top_level("sync_handshake_cocotb_1_0", "entity", "dsp_coproc")


async def random_resets(dut, stops, periods=None):
    rng = random.Random(cocotb.RANDOM_SEED)
    periods = periods or any_periods(rng)
    dut._log.info(f"clock periods {periods} ps")
    dut.i_reset_a.value = 0
    dut.i_reset_b.value = 0
    clock_a, clock_b = StoppableClock(dut.i_clk_a, periods[0], rng), StoppableClock(dut.i_clk_b, periods[1], rng)
    ways = [
        Traffic(Ports(clock_a, dut.o_reset_a, dut.i_ab_data, dut.i_ab_valid, dut.o_ab_ready,
                      clock_b, dut.o_reset_b, dut.o_ab_data, dut.o_ab_valid), dut.a_to_b, rng, separate_resets=True),
        Traffic(Ports(clock_b, dut.o_reset_b, dut.i_ba_data, dut.i_ba_valid, dut.o_ba_ready,
                      clock_a, dut.o_reset_a, dut.o_ba_data, dut.o_ba_valid), dut.b_to_a, rng, separate_resets=True)]

    async def some_time(most):
        await Timer(rng.randint(1, round(most * 6 * sum(periods))), "ps")

    async def pulse(clock, reset):
        await RisingEdge(clock)
        reset.value = 1
        await ClockCycles(clock, rng.choice((1, 1, 2, rng.randint(3, 60))))
        reset.value = 0

    for _ in range(100):
        for way in ways:
            way.offer = rng.choice((0.1, 0.5, 1.0))
        await some_time(rng.choice((0.3, 2, 6)))
        sides = [(dut.i_clk_a, dut.i_reset_a), (dut.i_clk_b, dut.i_reset_b)]
        pulses = []
        for side in rng.choice((sides[:1], sides[1:], sides, sides[::-1])):
            pulses.append(cocotb.start_soon(pulse(*side)))
            await some_time(rng.choice((0.05, 0.5)))
        if stops and rng.random() < 0.5:
            clock = rng.choice((clock_a, clock_b))
            clock.stop()
            await some_time(4)
            clock.go_on()
        for task in pulses:
            await task
    while True:  # until both have been out of reset for some time
        await some_time(1)
        quiet = True
        for _ in range(20):
            await FallingEdge(dut.i_clk_a if periods[0] > periods[1] else dut.i_clk_b)
            quiet = quiet and dut.o_reset_a.value == 0 and dut.o_reset_b.value == 0
        if quiet:
            break
    for way in ways:
        await way.drain()
    before = [way.arrived for way in ways]
    for way in ways:
        way.offer = 1.0
    await Timer(20 * 7 * sum(periods), "ps")  # a word takes less than 7 clocks of each side
    for name, way, resets in zip(("a to b", "b to a"), ways, before):
        await way.drain()
        dut._log.info(f"{name}: {way.taken} words taken, {way.lost} lost by resets, {resets} arrived between them, {way.arrived - resets} after them")
        assert resets > 5  # how many it are depends on the resets, which can take most of the time
        assert way.arrived >= resets + 18  # it goes on after them, as fast as always


parameterize_test(random_resets, "resets", stops=False, limit_ms=20)
parameterize_test(random_resets, "resets_and_stopped_clocks", stops=True, limit_ms=20)
parameterize_test(random_resets, "resets_from_radio", stops=False, periods=(16276, 5000), limit_ms=20)
parameterize_test(random_resets, "resets_from_slow_radio", stops=False, periods=(200000, 5000), limit_ms=20)
parameterize_test(random_resets, "resets_same_clock", stops=False, periods=(5000, 5000), limit_ms=20)
