# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""What the testbenches of designs with the DMA share: a memory, the registers, and the driver"""
import random
import threading

import cocotb
from cocotb.task import bridge, resume
from cocotb.triggers import ClockCycles, Timer
from cocotbext.axi import AxiLiteBus, AxiLiteMaster

from dsp_coproc_python.coco_axi_memory_1_0 import AxiMemory
from dsp_coproc_python.coco_hardware_1_0 import SimHardware
from dsp_coproc_python.coco_helpers_1_0 import (CLOCK_NS, DMA_CLOCK_PS, FLOW_CLOCK_PS, random_periods,
                                                start_clocks_and_resets)
from dsp_coproc_python.packet_1_0 import Hop, MemoryFormat, PacketHeader
from dsp_coproc_python.registers import axi_sgdma_channel_regs_1_0 as regs
from dsp_coproc_python.samples_1_0 import pack, unpack
from dsp_coproc_python.sgdma_1_0 import INTERRUPT, LAST, Sgdma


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
    """One design with the DMA. It has one clock, or a second one for the router and the blocks: i_clk_flow."""
    periods = DMA_CLOCK_PS, FLOW_CLOCK_PS  # of the two clocks. A test can set others before it calls start().

    def __init__(self, dut):
        self.dut = dut
        self.rng = random.Random(cocotb.RANDOM_SEED)
        self.tag = 0
        self.one_at_a_time = threading.Lock()
        two_clocks = hasattr(dut, "i_clk_flow")
        if not two_clocks:
            self.periods = (CLOCK_NS * 1000,) * 2
        self.clocks = {(dut.i_clk, dut.i_reset): self.periods[0]}
        self.flow_clock = dut.i_clk
        if two_clocks:
            self.clocks[dut.i_clk_flow, dut.i_reset_flow] = self.periods[1]
            self.flow_clock = dut.i_clk_flow
        self.clock_ns, self.flow_clock_ns = (period / 1000 for period in self.periods)

    async def start(self, **memory_options) -> "Bench":
        dut = self.dut
        for channel in ("aw", "w", "ar"):
            getattr(dut, f"s_axil_{channel}valid").value = 0
        dut.s_axil_bready.value = 0
        dut.s_axil_rready.value = 0
        self.memory = AxiMemory(dut, rng=self.rng, **memory_options)
        await start_clocks_and_resets(dut, self.clocks)
        self.registers = AxiLiteMaster(AxiLiteBus.from_prefix(dut, "s_axil"), dut.i_clk, dut.i_reset)
        self.memory_task = cocotb.start_soon(self.memory.run())
        self.hardware = SimHardware(dut, self.memory, self.registers)
        await self.find_dma()
        return self

    async def find_dma(self) -> None:
        self.dma = await bridge(Sgdma)(self.hardware, clock_hz=1e9 / self.clock_ns)

    async def reset(self, cycles=5, with_memory=False) -> None:
        """In the middle of the work. With two clocks one of the resets is enough for all of the design.

        with_memory: the memory port starts again too, so there can be open bursts. All DMA memory is free again.
        """
        clock, reset = self.rng.choice(list(self.clocks))
        reset.value = 1
        if with_memory:
            self.memory_task.cancel()
            for signal in ("awready", "wready", "bvalid", "arready", "rvalid"):
                getattr(self.dut, f"m_axi_{signal}").value = 0
        await ClockCycles(clock, cycles)
        reset.value = 0
        if clock is not self.dut.i_clk or with_memory:
            # This one needs some clocks to get to i_clk, and a register access in this time would get no answer
            await ClockCycles(self.dut.i_clk, 10)
        if with_memory:
            self.memory.next_free = 0
            self.memory.allow(self.memory.base, len(self.memory.data))
            self.memory_task = cocotb.start_soon(self.memory.run())
        await self.find_dma()

    def packet(self, channel=0, samples=None, memory_format=None, max_settings=5, **fields) -> bytes:
        """A packet to this channel to software, with random settings and samples"""
        rng = self.rng
        with self.one_at_a_time:  # threads that go on in the same clock run at the same time, and no two packets may have the same tag
            self.tag += 1
            tag = self.tag
        memory_format = rng.choice(list(MemoryFormat)) if memory_format is None else memory_format
        samples = rng.choice((1, 2, 3, 4, 5, rng.randint(6, 700))) if samples is None else samples
        settings = tuple(rng.getrandbits(64) for _ in range(rng.randint(0, max_settings)))
        header = PacketHeader(hops=[Hop(channel, settings=settings)], memory_format=memory_format, tag=tag, **fields)
        return header.to_bytes() + random_memory(rng, samples, memory_format)


def queue(channel, packets) -> None:
    """Gives a channel from software many packets at once, each in one buffer. It has to be idle and have room for all."""
    assert len(packets) < channel.descriptors
    for packet in packets:
        offset = channel.next * channel.buffer_bytes
        assert len(packet) <= channel.buffer_bytes
        channel.buffers.write(offset, packet)
        channel.buffers.sync_for_device(offset, len(packet))
        channel._write_descriptor(channel.next, channel.buffers.address + offset, len(packet), INTERRUPT | LAST)
        channel.next = channel.after(channel.next)
    channel.write(regs.ADDR_TAIL, channel.next)


async def with_clocks(dut, test, periods=None, **options) -> None:
    """This test with these periods of i_clk and i_clk_flow in ps, or with random ones"""
    if periods is None:
        periods = random_periods(random.Random(cocotb.RANDOM_SEED + 1))
    Bench.periods = periods
    dut._log.info(f"clock periods {periods} ps")
    await test(dut, **options)


def check(received, sent: bytes, error=False, saturated=False) -> None:
    assert received.data == sent
    assert (received.error, received.saturated) == (error, saturated)
