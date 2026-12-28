# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The top level for the KR260, with models of the processor system and the clock manager

Everything goes through the ports of the primitive PS8, so these tests also see a wire that is wrong there: each one that the
top level uses is checked, but for the bits of the addresses above the memory of the model.
"""
import logging
import random
from types import SimpleNamespace

import cocotb
from cocotb.task import bridge
from cocotb.triggers import ClockCycles, FallingEdge, ReadOnly, RisingEdge, Timer, with_timeout
from cocotb.utils import get_sim_time
from cocotbext.axi import AxiBus, AxiMaster, AxiResp
from vcst.utils import set_top_level

from dsp_coproc_python.coco_axi_memory_1_0 import AxiMemory
from dsp_coproc_python.coco_hardware_1_0 import SimHardware
from dsp_coproc_python.coco_helpers_1_0 import parameterize_test
from dsp_coproc_python.fpga_version_1_0 import WINDOW, FpgaVersion
from dsp_coproc_python.packet_1_0 import Hop, MemoryFormat, PacketHeader
from dsp_coproc_python.registers import axi_sgdma_channel_regs_1_0 as channel_regs
from dsp_coproc_python.self_test_1_0 import SelfTest
from dsp_coproc_python.sgdma_1_0 import ChannelError, DmaError, Sgdma
from dsp_coproc_python.tb_kr260_1_0 import TEXT, VERSION

set_top_level("kr260_1_0", "entity", "dsp_coproc")

REGISTERS = 0xA000_0000  # where the processor sees them
CLOCK_NS, FLOW_CLOCK_NS = 4.125 / 1.35, 3 / 1.35


class Registers:
    """The AXI master of the processor, with the address of the registers. An error in an answer to a write would stop Linux."""

    def __init__(self, master: AxiMaster):
        self.master = master

    async def read_dword(self, offset: int) -> int:
        answer = await self.master.read(REGISTERS + offset, 4, size=2)
        assert answer.resp == AxiResp.OKAY, f"read of {offset:#x}: {answer.resp!r}"
        return int.from_bytes(answer.data, "little")

    async def write_dword(self, offset: int, value: int) -> None:
        answer = await self.master.write(REGISTERS + offset, value.to_bytes(4, "little"), size=2)
        assert answer.resp == AxiResp.OKAY, f"write to {offset:#x}: {answer.resp!r}"


class Board:
    def __init__(self, dut):
        self.dut = dut
        self.ps = dut.ps

    async def start(self) -> "Board":
        """Until the clocks run and the resets are over"""
        await with_timeout(FallingEdge(self.dut.reset), 100, "us")
        return self.start_after_reset()

    def start_after_reset(self) -> "Board":
        master = AxiMaster(AxiBus.from_prefix(self.ps, "regs"), self.ps.regs_clk)
        for interface in (master.write_if, master.read_if):
            interface.log.setLevel(logging.WARNING)
        self.registers = Registers(master)
        self.connect_memory()
        return self

    def connect_memory(self) -> None:
        ports = {name: getattr(self.ps, f"m_axi_{name}") for name in (
            *(f"{channel}{signal}" for channel in ("aw", "ar") for signal in ("addr", "len", "size", "burst", "valid", "ready")),
            "wdata", "wstrb", "wlast", "wvalid", "wready", "bresp", "bvalid", "bready",
            "rdata", "rresp", "rlast", "rvalid", "rready")}
        view = SimpleNamespace(i_clk=self.ps.m_axi_clk, i_reset=self.dut.reset, o_irq=self.ps.irq,
                               **{f"m_axi_{name}": signal for name, signal in ports.items()})
        self.memory = AxiMemory(view, latency=92, rng=random.Random(cocotb.RANDOM_SEED))
        cocotb.start_soon(self.memory.run())
        cocotb.start_soon(self.watch_kind_of_access())
        self.hardware = SimHardware(view, self.memory, self.registers)

    async def watch_kind_of_access(self) -> None:
        """Normal memory, not cached, and not for programs with special rights only. The model of the memory does not look."""
        kinds = [(getattr(self.ps, f"m_axi_{way}valid"), getattr(self.ps, f"m_axi_{way}cache"), getattr(self.ps, f"m_axi_{way}prot"))
                 for way in ("aw", "ar")]
        while True:
            await RisingEdge(self.ps.m_axi_clk)
            for valid, cache, prot in kinds:
                assert not valid.value or (cache.value == 0b0011 and prot.value == 0), f"{cache.value}, {prot.value}"


async def software(dut):
    """The self test that also runs on the board, with small blocks"""
    board = await Board(dut).start()
    led = set()
    cocotb.start_soon(watch_led(dut, led))

    def run():
        bus_errors(board.hardware, board.memory)
        leave_in_the_middle(board.hardware)
        version = FpgaVersion.read(board.hardware)
        assert (version.commit, version.release, version.text) == ("89abcdef", (1, 2, 3), TEXT)
        SelfTest(board.hardware, seed=cocotb.RANDOM_SEED, fft_log2=int(dut.g_fft_max_log2.value), samples=400,
                 descriptors=4, buffer_bytes=2048, report=dut._log.info).run()

    for offset in (0x0C0, 0x4000, 0xE000):  # no block has these windows
        await board.registers.write_dword(offset, 0xFFFFFFFF)
        assert await board.registers.read_dword(offset) == 0xFFFFFFFF
    for number, word in enumerate(VERSION):  # as in the file, and nobody can change it
        await board.registers.write_dword(WINDOW + 4 * number, ~word & 0xFFFFFFFF)
        assert await board.registers.read_dword(WINDOW + 4 * number) == word, number
    await bridge(run)()
    assert led == {0, 1}


async def watch_led(dut, seen: set) -> None:
    """The second LED shows the interrupt"""
    while True:
        await dut.ps.irq.value_change
        await ReadOnly()
        assert dut.o_leds.value[1] == dut.ps.irq.value
        seen.add(int(dut.o_leds.value[1]))


def bus_errors(hardware, memory: AxiMemory) -> None:
    """An error of the memory port comes to the right side of the DMA"""
    dma = Sgdma(hardware)
    to_software, from_software = dma.to_software(0, 4, 2048), dma.from_software(0, 4, 2048)
    packet = PacketHeader(hops=[Hop(0)], memory_format=MemoryFormat.SC32).to_bytes() + bytes(800)
    for errors, address, channel, reason in (
            (memory.read_errors, from_software.buffers.address, from_software, ChannelError.BUS_READ),
            (memory.write_errors, to_software.buffers.address, to_software, ChannelError.BUS_WRITE)):
        dma.stop_all()
        for each in (to_software, from_software):
            each.stop()
            each.start()
        errors.add(address)
        from_software.send(packet)
        try:
            channel.wait_for(lambda: False, 20e-6)
        except (DmaError, TimeoutError):
            pass
        assert channel.error == reason, f"{channel.error!r}, not {reason!r}"
        errors.clear()
    dma.stop_all()
    for each in (to_software, from_software):
        each.stop()


def leave_in_the_middle(hardware) -> None:
    """A program that ends while both channels run, one with a packet that has no end. Then stop_all() of the next one."""
    dma = Sgdma(hardware)
    channels = dma.to_software(0, 4, 2048), dma.from_software(1, 4, 2048)
    for channel in channels:
        channel.start()
    start = PacketHeader(hops=[Hop(0)], memory_format=MemoryFormat.SC32).to_bytes() + bytes(1600)
    channels[1].send(start + bytes(-len(start) % 16), end=False)
    assert all(channel.status & channel_regs.STATUS_ACTIVE for channel in channels)
    Sgdma(hardware).stop_all()
    assert not any(channel.status & channel_regs.STATUS_ACTIVE for channel in channels)
    for channel in channels:  # the memory model reports it if the DMA still uses one of these
        channel.ring.sync_for_cpu(0, 4 * 32)
        channel.buffers.sync_for_cpu(0, 4 * 2048)


async def period(clock) -> float:
    """In ns, over many clocks"""
    await RisingEdge(clock)
    start = get_sim_time("fs")
    await ClockCycles(clock, 200)
    return (get_sim_time("fs") - start) / 200e6


async def clocks_and_resets(dut):
    """The right clocks, the resets after them, and all of it again when software has stopped the 100 MHz

    The memory goes on where it was, as that of the processor does. No burst is open here: one that the reset cuts short would
    need a reset of the memory port, which only the overlay can do (see Known issues in kr260_1_0.md).
    """
    ps = dut.ps
    board = Board(dut)
    await Timer(1, "ns")
    for stopped in (False, True, True):
        if stopped:
            ps.pl_clk_runs.value = False
            await with_timeout(RisingEdge(dut.reset), 1, "us")
            await Timer(1, "ns")
            assert ps.clocks_run.value == 0
            await Timer(random.randint(1, 50), "us")
            ps.pl_clk_runs.value = True
        else:
            assert dut.reset.value == 1 and dut.reset_flow.value == 1 and ps.clocks_run.value == 0
        # The clock manager is reset again when it has not locked for 2**15 clocks of 100 MHz
        await with_timeout(FallingEdge(dut.reset), 700, "us")
        if dut.reset_flow.value == 1:
            await with_timeout(FallingEdge(dut.reset_flow), 100, "ns")
        assert abs(await period(dut.clk) - CLOCK_NS) < 1e-3
        assert ps.clocks_run.value == 1  # what software sees
        assert abs(await period(dut.clk_flow) - FLOW_CLOCK_NS) < 1e-3
        if not stopped:
            board.start_after_reset()
        await bridge(one_packet)(board.hardware)


def one_packet(hardware) -> None:
    dma = Sgdma(hardware)
    dma.stop_all()
    to_software, from_software = dma.to_software(0, 4, 2048), dma.from_software(0, 4, 2048)
    for channel in (to_software, from_software):
        channel.start()
    packet = PacketHeader(hops=[Hop(0)], memory_format=MemoryFormat.SC32).to_bytes() + random.randbytes(800)
    from_software.send(packet)
    assert to_software.receive().data == packet
    from_software.flush()
    for channel in (from_software, to_software):
        channel.stop()


async def pins(dut):
    """The processor controls the fan, also without a clock. The first LED shows that the clocks run.

    Also the wires that are the same in every access of the other tests. No access uses them here.
    """
    fan = dut.ps.fan_pwm
    wires = [f"{way}{signal}" for signal in ("len", "size", "burst") for way in ("aw", "ar")]
    for shift in range(3):
        for number, wire in enumerate(wires):
            getattr(dut.ps, f"regs_{wire}").value = (number + shift) % 3 + 1
        await Timer(1, "ns")
        for number, wire in enumerate(wires):
            assert getattr(dut.registers, f"s_axi_{wire}").value == (number + shift) % 3 + 1, wire
    assert dut.o_leds.value[0] == 0
    for value in (1, 0, 1):
        fan.value = value
        await Timer(10, "ns")
        assert dut.o_fan_n.value == value
    await with_timeout(FallingEdge(dut.reset), 100, "us")
    await Timer(10, "ns")
    assert dut.o_leds.value[0] == 1 and dut.o_leds.value[1] == 0
    dut.ps.pl_clk_runs.value = False
    await with_timeout(RisingEdge(dut.reset), 1, "us")
    for value in (0, 1, 0):
        fan.value = value
        await Timer(10, "ns")
        assert dut.o_fan_n.value == value and dut.o_leds.value == 0


parameterize_test(software, "self_test", limit_ms=1)  # it takes 0.2 ms, which is a minute or two
parameterize_test(clocks_and_resets, "clocks_stop_and_come_back")
parameterize_test(pins, "fan_and_leds")
