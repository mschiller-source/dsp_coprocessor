# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""axis_skidbuffer: nothing lost, added or reordered under any stalls, and one beat per clock"""
import random

import cocotb
from cocotb.triggers import ClockCycles, FallingEdge, RisingEdge, with_timeout
from cocotbext.axi import AxiStreamBus, AxiStreamFrame, AxiStreamSink, AxiStreamSource
from vcst.utils import set_top_level

from dsp_coproc_python.coco_helpers_1_0 import (CLOCK_NS, parameterize_test, random_pauses,
                                                start_clock_and_reset)
from dsp_coproc_python.coco_timing_1_0 import Timing, bit, label

set_top_level("axis_skidbuffer_1_0", "entity", "dsp_coproc")

BYTES = 8


async def make_bench(dut):
    dut.s_axis_tvalid.value = 0
    dut.m_axis_tready.value = 0
    await start_clock_and_reset(dut)
    # tdata is one 64-bit lane: these streams have no TKEEP
    source = AxiStreamSource(AxiStreamBus.from_prefix(dut, "s_axis"), dut.i_clk, dut.i_reset, byte_lanes=1)
    sink = AxiStreamSink(AxiStreamBus.from_prefix(dut, "m_axis"), dut.i_clk, dut.i_reset, byte_lanes=1)
    return source, sink


async def random_stalls(dut, source_pause, sink_pause):
    rng = random.Random(cocotb.RANDOM_SEED)
    source, sink = await make_bench(dut)
    source.set_pause_generator(random_pauses(source_pause, rng))
    sink.set_pause_generator(random_pauses(sink_pause, rng))

    packets = []
    for _ in range(60):
        length = rng.choice((1, 2, 3, rng.randint(4, 60)))
        packets.append(([rng.getrandbits(64) for _ in range(length)],
                        [rng.getrandbits(3) for _ in range(length)]))
    for data, user in packets:
        source.send_nowait(AxiStreamFrame(data, tuser=user))
    for data, user in packets:
        frame = await with_timeout(sink.recv(compact=False), 1000 * 1000, "ns")
        assert list(frame.tdata) == data
        assert list(frame.tuser) == user
    await ClockCycles(dut.i_clk, 20)
    assert sink.empty(), "a beat came out that did not go in"


async def full_rate(dut):
    """Without stalls every clock moves a beat"""
    source, sink = await make_bench(dut)
    await ClockCycles(dut.i_clk, 5)
    length = 500
    source.send_nowait(AxiStreamFrame(list(range(length))))
    while dut.m_axis_tvalid.value != 1:
        await FallingEdge(dut.i_clk)
    for beat in range(length):
        assert dut.m_axis_tvalid.value == 1, f"a gap before beat {beat}"
        assert dut.m_axis_tdata.value.to_unsigned() == beat
        await FallingEdge(dut.i_clk)
    assert dut.m_axis_tvalid.value == 0


async def reset_empties(dut):
    """Beats held while in reset are gone, and none appears that was never sent"""
    source, sink = await make_bench(dut)
    sink.pause = True
    source.send_nowait(AxiStreamFrame([1, 2, 3, 4]))
    await ClockCycles(dut.i_clk, 10)
    assert dut.m_axis_tvalid.value == 1 and dut.s_axis_tready.value == 0
    dut.i_reset.value = 1
    await ClockCycles(dut.i_clk, 5)
    source.clear()
    sink.clear()
    sink.pause = False
    dut.i_reset.value = 0
    for _ in range(20):
        await FallingEdge(dut.i_clk)
        assert dut.m_axis_tvalid.value == 0
    source.send_nowait(AxiStreamFrame([5, 6]))
    frame = await with_timeout(sink.recv(compact=False), 100 * CLOCK_NS, "ns")
    assert list(frame.tdata) == [5, 6]


async def record_timing(dut):
    """Records docs/axis_skidbuffer_timing.json: the output stalls for three clocks"""
    dut.s_axis_tvalid.value = 0
    dut.s_axis_tdata.value = 0
    dut.s_axis_tuser.value = 0
    dut.s_axis_tlast.value = 0
    dut.m_axis_tready.value = 1
    await start_clock_and_reset(dut)
    lines = {}
    for prefix in ("s_axis", "m_axis"):
        valid = bit(getattr(dut, f"{prefix}_tvalid"))
        lines |= {f"{prefix}_tvalid": valid,
                  f"{prefix}_tdata": label(getattr(dut, f"{prefix}_tdata"), lambda value: f"D{value.to_unsigned()}", valid),
                  f"{prefix}_tready": bit(getattr(dut, f"{prefix}_tready")),
                  " " * len(lines): None}
    lines.popitem()
    wave = Timing(dut.i_clk, lines)
    beat = 0
    while wave.clocks < 14:
        await FallingEdge(dut.i_clk)
        accepted = dut.s_axis_tvalid.value == 1 and dut.s_axis_tready.value == 1
        await RisingEdge(dut.i_clk)
        beat += accepted
        dut.s_axis_tvalid.value = int(beat < 7)
        dut.s_axis_tdata.value = beat
        dut.m_axis_tready.value = int(not 4 <= wave.clocks <= 6)
    wave.finish("axis_skidbuffer", "axis_skidbuffer_timing", "The output stalls for three clocks")


for name, pauses in {"no_stalls": (0, 0), "slow_input": (0.7, 0.1), "slow_output": (0.1, 0.7),
                     "both_stall": (0.5, 0.5)}.items():
    parameterize_test(random_stalls, name, *pauses)
parameterize_test(full_rate, "one_beat_per_clock")
parameterize_test(reset_empties, "reset")
parameterize_test(record_timing, "timing")
