# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""cordic_phase, and the function of the same name in model_1_0, against atan2"""
import cocotb
import numpy as np
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge
from vcst.utils import set_top_level

from dsp_coproc_python.coco_helpers_1_0 import CLOCK_NS
from dsp_coproc_python.model_1_0 import cordic_phase

set_top_level("cordic_phase_1_0", "entity", "dsp_coproc")

LATENCY = 23


def vectors(rng, width) -> np.ndarray:
    """I and Q: small ones, the axes and diagonals and what is next to them, full scale, and random ones of any size"""
    small = np.stack(np.meshgrid(np.arange(-6, 7), np.arange(-6, 7)), axis=-1).reshape(-1, 2)
    largest = (1 << (width - 1)) - 1
    sizes = np.array([0, 1, 5, 1 << 10, (1 << 17) - 1, largest // 3, largest])
    corners = np.array([(a * x + dx, b * y + dy) for x in sizes for y in sizes for a in (-1, 1) for b in (-1, 1)
                        for dx in (-1, 0, 1) for dy in (-1, 0, 1)])
    size, angle = 2 ** rng.uniform(0, width - 1, 5000), rng.uniform(0, 2 * np.pi, 5000)
    anywhere = np.rint(np.stack([size * np.cos(angle), size * np.sin(angle)], axis=-1)).astype(np.int64)
    worst = np.array([(-245985, -16798660), (-largest - 1, -largest - 1), (-largest - 1, 0), (0, -largest - 1)])
    return np.clip(np.concatenate([small, corners, anywhere, worst]), -largest - 1, largest)


@cocotb.test()
async def phases(dut):
    """A new vector in every clock. No phase is further from the exact one than 0.001 degree."""
    values = vectors(np.random.default_rng(cocotb.RANDOM_SEED), len(dut.i_i))
    expected = cordic_phase(values[:, 0], values[:, 1])
    exact = np.degrees(np.arctan2(values[:, 1], values[:, 0]))
    error = np.abs((expected * (360 / (1 << 32)) - exact + 180) % 360 - 180)
    dut._log.info(f"{len(values)} vectors, largest error {error.max():.6f} degree")
    assert error.max() < 0.001

    Clock(dut.i_clk, CLOCK_NS, unit="ns").start()
    values = values.tolist()
    for number in range(len(values) + LATENCY):
        await FallingEdge(dut.i_clk)
        if number >= LATENCY:
            assert dut.o_phase.value.to_signed() == expected[number - LATENCY], values[number - LATENCY]
        if number < len(values):
            dut.i_i.value, dut.i_q.value = values[number]
