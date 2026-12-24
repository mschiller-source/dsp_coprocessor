# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""What the testbenches of designs with the DMA share: a memory, the registers, and the driver"""
import random

import cocotb
from cocotb.task import bridge, resume
from cocotb.triggers import Timer
from cocotbext.axi import AxiLiteBus, AxiLiteMaster

from dsp_coproc_python.coco_axi_memory_1_0 import AxiMemory
from dsp_coproc_python.coco_hardware_1_0 import SimHardware
from dsp_coproc_python.coco_helpers_1_0 import start_clock_and_reset
from dsp_coproc_python.packet_1_0 import Hop, MemoryFormat, PacketHeader
from dsp_coproc_python.samples_1_0 import pack, unpack
from dsp_coproc_python.sgdma_1_0 import Sgdma


@resume
async def sleep(seconds: float) -> None:
    await Timer(round(seconds * 1e9), unit="ns")


def refused(error: type, call, *args, **kwargs) -> None:
    """The call raises this error"""
    try:
        result = call(*args, **kwargs)
    except error:
        return
    raise AssertionError(f"{call} accepts {args} {kwargs} and gives {result}")


def random_memory(rng, count, memory_format) -> bytes:
    """Random samples as they are in memory"""
    data = rng.randbytes(memory_format.data_bytes(count))
    return pack(*unpack(data, memory_format), memory_format)  # what fills up the last bytes is 0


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
        self.hardware = SimHardware(dut, self.memory, self.registers)
        self.dma = await bridge(Sgdma)(self.hardware)
        return self

    def packet(self, channel=0, samples=None, memory_format=None, max_settings=5, **fields) -> bytes:
        """A packet to this channel to software, with random settings and samples"""
        rng = self.rng
        self.tag += 1
        memory_format = rng.choice(list(MemoryFormat)) if memory_format is None else memory_format
        samples = rng.choice((1, 2, 3, 4, 5, rng.randint(6, 700))) if samples is None else samples
        settings = tuple(rng.getrandbits(64) for _ in range(rng.randint(0, max_settings)))
        header = PacketHeader(hops=[Hop(channel, settings=settings)], memory_format=memory_format, tag=self.tag, **fields)
        return header.to_bytes() + random_memory(rng, samples, memory_format)


def check(received, sent: bytes, error=False, saturated=False) -> None:
    assert received.data == sent
    assert (received.error, received.saturated) == (error, saturated)
