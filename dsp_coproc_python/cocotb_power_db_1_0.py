# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""power_db, and the function of the same name in model_1_0, against 10*log10"""
import math
import random

import cocotb
import numpy as np
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge
from vcst.utils import set_top_level

from dsp_coproc_python.coco_helpers_1_0 import CLOCK_NS
from dsp_coproc_python.model_1_0 import power_db

set_top_level("power_db_1_0", "entity", "dsp_coproc")

LATENCY = 6


@cocotb.test()
async def levels(dut):
    """Two new numbers in every clock: all powers of two and their neighbours, every word of the table, and random ones"""
    rng = random.Random(cocotb.RANDOM_SEED)
    width = len(dut.i_a)
    values = [0] + [(1 << bit) + n for bit in range(width) for n in (-1, 0, 1)] + [(1 << width) - 1]
    values += [(2048 + word << 11) + rng.getrandbits(11) for word in range(2048)]
    values += [rng.getrandbits(rng.randint(1, width)) for _ in range(3000)]
    rng.shuffle(values)
    values += values[:len(values) % 2]
    levels = power_db(values)
    exact = [10 * math.log10(value) if value else 0 for value in values]
    assert np.abs(levels / 4096 - exact).max() < 0.0014

    Clock(dut.i_clk, CLOCK_NS, unit="ns").start()
    pairs = list(zip(values[::2], values[1::2]))
    expected = list(zip(levels[::2].tolist(), levels[1::2].tolist()))
    for number in range(len(pairs) + LATENCY):
        await FallingEdge(dut.i_clk)
        if number >= LATENCY:
            got = dut.o_a.value.to_unsigned(), dut.o_b.value.to_unsigned()
            assert got == expected[number - LATENCY], pairs[number - LATENCY]
        if number < len(pairs):
            dut.i_a.value, dut.i_b.value = pairs[number]
