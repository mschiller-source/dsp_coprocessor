# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""axil_fpga_version: software reads what is in the file, or zeros without one, and cannot change it"""
import random

import cocotb
from cocotb.triggers import ClockCycles, FallingEdge, RisingEdge
from cocotbext.axi import AxiLiteBus, AxiLiteMaster, AxiResp
from vcst.utils import set_top_level

from dsp_coproc_python.coco_helpers_1_0 import parameterize_test, pause_channels, start_clock_and_reset
from dsp_coproc_python.tb_axil_fpga_version_1_0 import RANDOM, WORDS

set_top_level("axil_fpga_version_cocotb_1_0", "entity", "dsp_coproc")


async def read(dut, number: int) -> int:
    """One word, without a model of a master"""
    dut.s_axil_araddr.value = 4 * number
    dut.s_axil_arvalid.value = 1
    dut.s_axil_rready.value = 1
    while True:
        await FallingEdge(dut.i_clk)
        if dut.s_axil_arready.value:
            await RisingEdge(dut.i_clk)
            dut.s_axil_arvalid.value = 0
        if dut.s_axil_rvalid.value:
            word = dut.s_axil_rdata.value.to_unsigned()
            await RisingEdge(dut.i_clk)
            return word


async def start(dut) -> tuple:
    rng = random.Random(cocotb.RANDOM_SEED)
    for name in ("awaddr", "awvalid", "wdata", "wstrb", "wvalid", "bready", "araddr", "arvalid", "rready"):
        getattr(dut, f"s_axil_{name}").value = 0
    await start_clock_and_reset(dut)
    return rng, RANDOM if dut.g_file.value else (0,) * WORDS


def master(dut, rng, pause: float) -> AxiLiteMaster:
    result = AxiLiteMaster(AxiLiteBus.from_prefix(dut, "s_axil"), dut.i_clk, dut.i_reset)
    pause_channels(pause, rng, result.write_if.aw_channel, result.write_if.w_channel, result.write_if.b_channel,
                   result.read_if.ar_channel, result.read_if.r_channel)
    return result


async def watch(dut, waiting: dict) -> None:
    """Counts what has been taken on each channel and has no answer yet. No answer may come before that, or change before the master takes it."""
    def moves(channel: str) -> bool:
        return bool(getattr(dut, f"s_axil_{channel}valid").value and getattr(dut, f"s_axil_{channel}ready").value)

    open_answers = dict(b=None, r=None)
    while True:
        await FallingEdge(dut.i_clk)
        for channel, data in (("b", dut.s_axil_bresp), ("r", dut.s_axil_rdata)):
            answer = data.value if getattr(dut, f"s_axil_{channel}valid").value else None
            assert open_answers[channel] in (None, answer), "an answer has changed before it was taken"
            open_answers[channel] = None if moves(channel) else answer
        assert not dut.s_axil_bvalid.value or (waiting["aw"] and waiting["w"]), "the answer to a write without address or data"
        assert not dut.s_axil_rvalid.value or waiting["ar"], "the answer to a read without an address"
        for channel, answer in (("aw", "b"), ("w", "b"), ("ar", "r")):
            waiting[channel] += moves(channel) - moves(answer)


async def accesses(dut, pause):
    """Every word, in any order, while writes of all kinds go on. They are answered, and do nothing."""
    rng, words = await start(dut)
    window = b"".join(word.to_bytes(4, "little") for word in words) * 2  # it has 4 KB, and the 2 KB are there twice
    registers = master(dut, rng, pause)
    waiting = dict(aw=0, w=0, ar=0)
    cocotb.start_soon(watch(dut, waiting))

    async def write():
        for _ in range(100):
            address = rng.randrange(len(window) - 32)
            assert (await registers.write(address, rng.randbytes(rng.randint(1, 32)))).resp == AxiResp.OKAY

    writing = cocotb.start_soon(write())
    # The master makes an access of each word, and the address of the next one is there before the last one has its answer
    places = [0, *sorted(rng.sample(range(1, len(window)), 200)), len(window)]
    for first, end in rng.sample(list(zip(places, places[1:])), 201):
        result = await registers.read(first, end - first)
        assert result.resp == AxiResp.OKAY and result.data == window[first:end], (first, end)
    await writing
    assert not any(waiting.values())


async def reset_in_an_access(dut):
    """In the middle of an access. It is never answered then, and the next one is right."""
    rng, words = await start(dut)
    for _ in range(200):
        dut.s_axil_araddr.value = rng.randrange(0, 0x1000, 4)
        dut.s_axil_arvalid.value = 1
        dut.s_axil_awvalid.value = dut.s_axil_wvalid.value = 1
        dut.s_axil_rready.value = dut.s_axil_bready.value = 0
        await ClockCycles(dut.i_clk, rng.randint(1, 8))
        dut.i_reset.value = 1
        dut.s_axil_arvalid.value = dut.s_axil_awvalid.value = dut.s_axil_wvalid.value = 0
        await ClockCycles(dut.i_clk, rng.randint(1, 3))
        dut.i_reset.value = 0
        dut.s_axil_rready.value = dut.s_axil_bready.value = 1
        for _ in range(rng.randint(1, 8)):
            await FallingEdge(dut.i_clk)
            assert not (dut.s_axil_rvalid.value or dut.s_axil_bvalid.value or dut.s_axil_arready.value or dut.s_axil_awready.value)
        await RisingEdge(dut.i_clk)
        number = rng.randrange(WORDS)
        assert await read(dut, number) == words[number], number


# They take less than 0.04 ms. An answer that never comes should not take long to be found.
parameterize_test(accesses, "reads_and_writes", pause=0.0, limit_ms=0.2)
parameterize_test(accesses, "reads_and_writes_with_pauses", pause=0.5, limit_ms=0.2)
parameterize_test(reset_in_an_access, "resets", limit_ms=0.2)
