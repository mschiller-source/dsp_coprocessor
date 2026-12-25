# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""shift_round, and the function of the same name in model_1_0, against exact arithmetic"""
import random
from fractions import Fraction

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge, RisingEdge
from vcst.utils import set_top_level

from dsp_coproc_python.coco_helpers_1_0 import CLOCK_NS, parameterize_test
from dsp_coproc_python.coco_timing_1_0 import Timing
from dsp_coproc_python.model_1_0 import shift_round

set_top_level("shift_round_1_0", "entity", "dsp_coproc")

LATENCY = 5


def exact(value: int, shift: int, width: int) -> tuple:
    result = round(Fraction(value) / Fraction(2) ** shift)  # to the even one in the middle
    limited = min(max(result, -(1 << (width - 1))), (1 << (width - 1)) - 1)
    return limited, result != limited


def interesting_values(rng, width, out_width, shift, count) -> list:
    """Random ones of all sizes, and those next to where rounding and saturation change"""
    low, high = -(1 << (width - 1)), (1 << (width - 1)) - 1
    values = [low, low + 1, -1, 0, 1, high - 1, high]
    while len(values) < count:
        kind = rng.randrange(4)
        if kind == 0:
            value = rng.randint(low, high)
        elif kind == 1:
            value = rng.randint(low, high) >> rng.randrange(width)
        else:
            # Close to the middle between two results. kind 3: at the ends of the output range
            result = rng.randint(low, high) / Fraction(2) ** shift if kind == 2 else rng.choice((-1, 1)) << out_width - 1
            value = round((round(result) + Fraction(rng.choice((-1, 1)), 2)) * Fraction(2) ** shift) + rng.randint(-1, 1)
        if low <= value <= high:
            values.append(value)
    return values


async def every_shift(dut):
    rng = random.Random(cocotb.RANDOM_SEED)
    in_width, out_width = len(dut.i_data), len(dut.o_data)
    base_shift = int(dut.g_base_shift.value)
    if base_shift >= 1 << 31:  # GHDL gives a negative integer without its sign
        base_shift -= 1 << 32
    variable = bool(dut.g_variable.value)
    Clock(dut.i_clk, CLOCK_NS, unit="ns").start()
    saturated = 0
    for i_shift in range(-16, 16):
        shift = base_shift + (i_shift if variable else 0)
        dut.i_shift.value = i_shift  # when not variable it must have no effect
        await ClockCycles(dut.i_clk, 2)
        values = interesting_values(rng, in_width, out_width, shift, 300)
        for number in range(len(values) + LATENCY):
            await FallingEdge(dut.i_clk)
            if number >= LATENCY:
                value = values[number - LATENCY]
                expected = exact(value, shift, out_width)
                got = dut.o_data.value.to_signed(), bool(dut.o_saturated.value)
                assert got == expected, f"{value} * 2**-{shift}"
                model, model_saturated = shift_round([value], shift, out_width)
                assert (int(model[0]), model_saturated) == expected, f"model: {value} * 2**-{shift}"
                saturated += expected[1]
            if number < len(values):
                dut.i_data.value = values[number]
    assert saturated or shift >= in_width - out_width


async def record_timing(dut):
    """Records docs/shift_round_timing.json: divide by 2, then multiply by 2"""
    Clock(dut.i_clk, CLOCK_NS, unit="ns").start()
    #         i_shift, i_data
    clocks = [(1, None), (1, 10), (1, 11), (1, 13), (-1, None), (-1, 50), (-1, 100)]
    known = [False] * LATENCY  # for each number on its way: whether it is one of these
    dut.i_data.value = 0
    dut.i_shift.value = 1
    await ClockCycles(dut.i_clk, 10)
    now = {"i_data": None}
    wave = Timing(dut.i_clk, {
        "i_shift": lambda: str(dut.i_shift.value.to_signed()),
        "i_data": lambda: now["i_data"],
        " ": None,
        "o_data": lambda: str(dut.o_data.value.to_signed()) if known[0] else None,
        "o_saturated": lambda: int(dut.o_saturated.value) if known[0] else None})
    while wave.clocks < 12:
        await RisingEdge(dut.i_clk)
        shift, data = clocks[wave.clocks] if wave.clocks < len(clocks) else (-1, None)
        known.append(now["i_data"] is not None)
        known.pop(0)
        dut.i_shift.value = shift
        dut.i_data.value = data or 0
        now["i_data"] = None if data is None else str(data)
    wave.finish("shift_round", "shift_round_timing", "8 bits to 8 bits: i_data / 2, then i_data * 2")


parameterize_test(every_shift, "all_shifts")
parameterize_test(record_timing, "timing")
