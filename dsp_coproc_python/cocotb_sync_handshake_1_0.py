# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""sync_handshake: each word arrives once and complete, with clocks of any ratio that can stop, and with resets at any time

The registers between the clocks take a bit that has just changed at random, see sync_bits.
"""
import random

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge, RisingEdge, Timer
from vcst.utils import set_top_level

from dsp_coproc_python.coco_handshake_1_0 import Ports, StoppableClock, Traffic, any_periods
from dsp_coproc_python.coco_helpers_1_0 import CLOCK_NS, parameterize_test
from dsp_coproc_python.coco_timing_1_0 import Timing, bit, label

set_top_level("sync_handshake_1_0", "entity", "dsp_coproc")


class Bench:
    def __init__(self, dut, periods=None, separate_resets=False):
        self.dut = dut
        self.rng = random.Random(cocotb.RANDOM_SEED)
        self.periods = periods or any_periods(self.rng)
        dut._log.info(f"clock periods {self.periods} ps")
        dut.i_reset_in.value = 0  # it works without a reset after the FPGA is configured
        dut.i_reset_out.value = 0
        self.clocks = tuple(StoppableClock(signal, period, self.rng) for signal, period in zip((dut.i_clk_in, dut.i_clk_out), self.periods))
        self.sides = [(dut.i_reset_in, dut.i_clk_in), (dut.i_reset_out, dut.i_clk_out)]
        self.traffic = Traffic(
            Ports(self.clocks[0], dut.i_reset_in, dut.i_data, dut.i_valid, dut.o_ready,
                  self.clocks[1], dut.i_reset_out, dut.o_data, dut.o_valid), dut, self.rng, separate_resets)

    async def round_trips(self, number):
        """About as long as so many words take, and some part of one"""
        await Timer(self.rng.randint(1, round(6 * number * sum(self.periods))), "ps")

    async def set_reset(self, reset, clock, value):
        """Synchronous to its clock"""
        await RisingEdge(clock)
        reset.value = value


async def random_words(dut, periods=None):
    """Without resets and pauses. Every word arrives, and none takes longer than the document says."""
    bench = Bench(dut, periods)
    traffic = bench.traffic
    time = 1200 * max(bench.periods)
    for offer in (1.0, 0.5, 0.05):
        traffic.offer = offer
        before = traffic.taken
        await Timer(time, "ps")
        if offer == 1.0:
            words, longest = traffic.taken - before, 7 * bench.periods[0] + 6 * bench.periods[1]
            assert words >= time // longest, f"only {words} words"
        await traffic.drain()
    assert traffic.lost == 0 and traffic.arrived == traffic.taken > 150


async def words_with_stops(dut):
    """One clock or both stop for some time, at any moment. Nothing gets lost or comes twice, and everything goes on after it."""
    bench = Bench(dut)
    rng, traffic = bench.rng, bench.traffic
    for _ in range(150):
        traffic.offer = rng.choice((0.1, 0.5, 1.0))
        await bench.round_trips(2)
        stopped = rng.choice(((0,), (1,), (0, 1)))
        for side in stopped:
            bench.clocks[side].stop()
            await Timer(rng.randint(1, 2 * max(bench.periods)), "ps")
        await bench.round_trips(4)
        for side in rng.sample(stopped, len(stopped)):
            bench.clocks[side].go_on()
            await Timer(rng.randint(1, 2 * max(bench.periods)), "ps")
    await traffic.drain()
    assert traffic.lost == 0 and traffic.arrived == traffic.taken > 100


async def resets_of_both(dut):
    """Both are in reset together for as short as the document allows, and go in and out of it in any order. Nothing from before it comes
    out after it, and nothing that is taken after it gets lost."""
    bench = Bench(dut, separate_resets=True)
    rng, traffic = bench.rng, bench.traffic
    for _ in range(200):
        traffic.offer = rng.choice((0.1, 0.5, 1.0))
        await bench.round_trips(2)
        for reset, clock in rng.sample(bench.sides, 2):
            await Timer(rng.randint(1, rng.choice((1, 1, 12)) * max(bench.periods)), "ps")
            await bench.set_reset(reset, clock, 1)
        await Timer(6 * max(bench.periods), "ps")
        for reset, clock in rng.sample(bench.sides, 2):
            await Timer(rng.randint(1, rng.choice((1, 1, 12)) * max(bench.periods)), "ps")
            await bench.set_reset(reset, clock, 0)
    await Timer(6 * max(bench.periods), "ps")
    await traffic.drain()
    dut._log.info(f"{traffic.taken} words taken, {traffic.lost} lost by resets")
    assert traffic.arrived > 100


async def resets_of_any(dut):
    """Resets of one side alone or of both, of any length, also with a clock that stands still. Words can get lost, but none
    comes twice or damaged, and it always goes on."""
    bench = Bench(dut)
    rng, traffic = bench.rng, bench.traffic

    async def pulses(side):
        reset, clock = bench.sides[side]
        for _ in range(100):
            await bench.round_trips(rng.choice((0.2, 1, 5)))
            await bench.set_reset(reset, clock, 1)
            await ClockCycles(clock, rng.choice((1, 2, rng.randint(3, 40))))
            reset.value = 0

    async def pauses():
        while True:
            await bench.round_trips(20)
            clock = rng.choice(bench.clocks)
            clock.stop()
            await bench.round_trips(3)
            clock.go_on()

    tasks = [cocotb.start_soon(pulses(side)) for side in range(2)]
    pausing = cocotb.start_soon(pauses())
    while not all(task.done() for task in tasks):
        traffic.offer = rng.choice((0.1, 0.5, 1.0))
        await bench.round_trips(2)
    for task in tasks:
        await task
    pausing.cancel()
    for clock in bench.clocks:
        clock.go_on()
    await Timer(8 * max(bench.periods), "ps")
    await traffic.drain()
    dut._log.info(f"{traffic.taken} words taken, {traffic.lost} lost by resets")
    before = traffic.arrived
    traffic.offer = 1.0
    await bench.round_trips(1)
    await Timer(60 * sum(bench.periods), "ps")
    await traffic.drain()
    assert traffic.arrived > before + 3


async def record_timing(dut):
    """Records docs/sync_handshake_timing.json: two words, with the same clock on both sides"""
    dut.i_valid.value = 0
    dut.i_data.value = 0
    dut.i_reset_in.value = 1
    dut.i_reset_out.value = 1
    Clock(dut.i_clk_in, CLOCK_NS, unit="ns").start()
    Clock(dut.i_clk_out, CLOCK_NS, unit="ns").start()
    await ClockCycles(dut.i_clk_in, 8)
    dut.i_reset_in.value = 0
    dut.i_reset_out.value = 0
    await ClockCycles(dut.i_clk_in, 8)

    def word(value):
        return f"D{value.to_unsigned()}" if value.to_unsigned() else "0"

    wave = Timing(dut.i_clk_in, {
        "i_valid": bit(dut.i_valid),
        "i_data": label(dut.i_data, word, bit(dut.i_valid)),
        "o_ready": bit(dut.o_ready),
        "word that stands still": label(dut.held, word),
        "flag": bit(dut.sent),
        " ": None,
        "flag as i_clk_out sees it": bit(dut.sent_out),
        "o_valid": bit(dut.o_valid),
        "o_data": label(dut.o_data, word),
        "  ": None,
        "flag back at i_clk_in": bit(dut.received_in)})
    number = 0
    while wave.clocks < 24:
        await FallingEdge(dut.i_clk_in)
        accepted = dut.i_valid.value == 1 and dut.o_ready.value == 1
        await RisingEdge(dut.i_clk_in)
        number += accepted or (number == 0)
        dut.i_valid.value = int(number in (1, 2))
        dut.i_data.value = number
    wave.finish("sync_handshake", "sync_handshake_timing", "Two words, one right after the other. Both sides have the same clock.")


parameterize_test(random_words, "words", limit_ms=20)
for name, clock_periods in {"same_clock": (5000, 5000), "almost_the_same": (5000, 5001), "from_radio": (16276, 5000),
                            "to_radio": (5000, 16276), "to_slow_radio": (5000, 200000)}.items():
    parameterize_test(random_words, f"words_{name}", clock_periods, limit_ms=20)
parameterize_test(words_with_stops, "stopped_clocks", limit_ms=20)
parameterize_test(resets_of_both, "resets_of_both_sides", limit_ms=20)
parameterize_test(resets_of_any, "resets_of_any_side", limit_ms=20)
parameterize_test(record_timing, "timing")
