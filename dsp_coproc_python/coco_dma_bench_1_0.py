# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""What the testbenches of designs with the DMA share: a memory, the registers, and the driver"""
import os
import random

import cocotb
from cocotb.task import bridge
from cocotb.triggers import Timer
from cocotbext.axi import AxiLiteBus, AxiLiteMaster

from dsp_coproc_python.coco_axi_memory_1_0 import AxiMemory
from dsp_coproc_python.coco_hardware_1_0 import SimHardware
from dsp_coproc_python.coco_helpers_1_0 import start_clock_and_reset
from dsp_coproc_python.packet_1_0 import Hop, PacketHeader
from dsp_coproc_python.sgdma_1_0 import Sgdma

LONG = os.environ.get("DSP_COPROC_LONG_TESTS") == "1"


class Bench:
    def __init__(self, dut):
        self.dut = dut
        self.rng = random.Random(cocotb.RANDOM_SEED)
        self.tag = 0

    async def start(self, **memory_options) -> "Bench":
        dut = self.dut
        for channel in ("aw", "w", "ar"):
            getattr(dut, f"s_axil_{channel}valid").value = 0
        dut.s_axil_bready.value = 0
        dut.s_axil_rready.value = 0
        self.memory = AxiMemory(dut, rng=self.rng, **memory_options)
        await start_clock_and_reset(dut)
        self.registers = AxiLiteMaster(AxiLiteBus.from_prefix(dut, "s_axil"), dut.i_clk, dut.i_reset)
        cocotb.start_soon(self.memory.run())
        cocotb.start_soon(self._watchdog())
        self.hardware = SimHardware(dut, self.memory, self.registers)
        self.dma = await bridge(Sgdma)(self.hardware)
        return self

    async def _watchdog(self, milliseconds=5 if LONG else 2):
        """The driver waits much longer than a test takes"""
        await Timer(milliseconds, unit="ms")
        raise TimeoutError("the test does not end")

    def packet(self, channel=0, samples=None, sc32=None, max_settings=5, **fields) -> bytes:
        """A packet to this channel to software, with random settings and samples"""
        rng = self.rng
        self.tag += 1
        sc32 = rng.random() < 0.3 if sc32 is None else sc32
        samples = rng.choice((1, 2, 3, 4, 5, rng.randint(6, 700))) if samples is None else samples
        settings = tuple(rng.getrandbits(64) for _ in range(rng.randint(0, max_settings)))
        header = PacketHeader(hops=[Hop(channel, settings=settings)], memory_sc32=sc32, tag=self.tag, **fields)
        return header.to_bytes() + rng.randbytes(samples * (8 if sc32 else 4))


def check(received, sent: bytes, error=False, saturated=False) -> None:
    assert received.data == sent
    assert (received.error, received.saturated) == (error, saturated)
