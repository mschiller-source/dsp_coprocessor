# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""axi_to_axil: bursts of every kind become single accesses to registers, each once and in the order of the AXI standard

The bursts are made here and not by AxiMaster, which knows neither bursts that wrap nor strobes with gaps.
"""
import random
from dataclasses import dataclass

import cocotb
from cocotb.triggers import ClockCycles, with_timeout
from cocotb.utils import get_sim_time
from cocotbext.axi import AxiBurstType, AxiBus, AxiLiteBus, AxiLiteSlave, AxiMaster, AxiResp
from cocotbext.axi.axi_channels import (AxiARBus, AxiARSource, AxiAWBus, AxiAWSource, AxiBBus, AxiBSink, AxiRBus, AxiRSink,
                                        AxiWBus, AxiWSource)
from vcst.utils import set_top_level

from dsp_coproc_python.coco_helpers_1_0 import CLOCK_NS, parameterize_test, random_pauses, start_clock_and_reset

set_top_level("axi_to_axil_cocotb_1_0", "entity", "dsp_coproc")

SIZE = 0x8000  # of the registers in bytes. The slave answers any other address with an error.
FIXED, INCR, WRAP = AxiBurstType.FIXED, AxiBurstType.INCR, AxiBurstType.WRAP


class Registers:
    """What is behind the slave. It notes every access: reading a register can change it, so none may be read for nothing."""

    def __init__(self, rng):
        self.data = bytearray(rng.randbytes(SIZE))
        self.written = []  # (address, value) of each byte
        self.read_words = []

    async def write(self, address, data, **_):
        self.written += [(address + k, value) for k, value in enumerate(data)]
        if address >= SIZE:
            raise IndexError("no such address")
        self.data[address:address + len(data)] = data

    async def read(self, address, length, **_):
        self.read_words.append(address)
        if address >= SIZE:
            raise IndexError("no such address")
        return bytes(self.data[address:address + length])


@dataclass(frozen=True)
class Burst:
    address: int
    beats: int
    size: int  # a beat has 2**size bytes
    kind: AxiBurstType
    id: int

    def lanes(self) -> list:
        """The addresses of the bytes of each beat"""
        step = 1 << self.size
        aligned = self.address // step * step
        result = []
        for beat in range(self.beats):
            if self.kind == FIXED or beat == 0:
                start, first = aligned, self.address
            elif self.kind == INCR:
                start = first = aligned + beat * step
            else:
                total = self.beats * step
                start = first = self.address // total * total + (self.address + beat * step) % total
            result.append(list(range(first, start + step)))
        return result

    def words(self) -> list:
        """The addresses of the registers of each beat"""
        return [sorted({address & ~3 for address in beat}) for beat in self.lanes()]


def random_burst(rng: random.Random, width: int, top: int) -> Burst:
    """As the standard allows it: no burst crosses a multiple of 4 KB"""
    size = rng.randint(0, (width // 8).bit_length() - 1)
    step = 1 << size
    kind = rng.choice((FIXED, INCR, INCR, WRAP))
    page = rng.randrange(top // 0x1000) * 0x1000
    if kind == WRAP:
        beats = rng.choice((2, 4, 8, 16))
        address = page + rng.randrange(0x1000 // step) * step
    elif kind == FIXED:
        beats = rng.randint(1, 16)
        address = page + rng.randrange(0x1000)
    else:
        beats = rng.choice((1, 1, 2, rng.randint(1, 16), rng.randint(1, 256)))
        beats = min(beats, 0x1000 // step)
        address = page + rng.randrange(0x1000 // step - beats + 1) * step + rng.randrange(step)
    return Burst(address, beats, size, kind, rng.getrandbits(16))


class Bench:
    def __init__(self, dut, pause):
        self.dut = dut
        self.rng = random.Random(cocotb.RANDOM_SEED)
        self.pause = pause
        self.width = int(dut.g_data_width.value)
        self.bytes = self.width // 8
        self.report = str(dut.g_report_errors.value).lower() in ("1", "true")
        self.registers = Registers(self.rng)

    def pauses(self, *channels) -> None:
        for channel in channels:
            channel.set_pause_generator(random_pauses(self.pause, self.rng))

    async def start(self) -> None:
        dut = self.dut
        for name in ("s_axi_awvalid", "s_axi_wvalid", "s_axi_bready", "s_axi_arvalid", "s_axi_rready",
                     "m_axil_awready", "m_axil_wready", "m_axil_bvalid", "m_axil_arready", "m_axil_rvalid"):
            getattr(dut, name).value = 0
        await start_clock_and_reset(dut)
        slave = AxiLiteSlave(AxiLiteBus.from_prefix(dut, "m_axil"), dut.i_clk, dut.i_reset, target=self.registers)
        for interface in (slave.write_if, slave.read_if):
            interface.log.setLevel("ERROR")  # it reports each access, and each wrong address
        self.pauses(slave.write_if.aw_channel, slave.write_if.w_channel, slave.write_if.b_channel,
                    slave.read_if.ar_channel, slave.read_if.r_channel)

    def channels(self) -> None:
        clock = (self.dut.i_clk, self.dut.i_reset)
        self.aw = AxiAWSource(AxiAWBus.from_prefix(self.dut, "s_axi"), *clock)
        self.w = AxiWSource(AxiWBus.from_prefix(self.dut, "s_axi"), *clock)
        self.b = AxiBSink(AxiBBus.from_prefix(self.dut, "s_axi"), *clock)
        self.ar = AxiARSource(AxiARBus.from_prefix(self.dut, "s_axi"), *clock)
        self.r = AxiRSink(AxiRBus.from_prefix(self.dut, "s_axi"), *clock)
        self.pauses(self.aw, self.w, self.b, self.ar, self.r)

    async def write(self, burst: Burst) -> tuple:
        """Sends a burst with random data and strobes. Returns what the registers have to see, and the answer."""
        address = self.aw._transaction_obj()
        address.awid, address.awaddr, address.awlen = burst.id, burst.address, burst.beats - 1
        address.awsize, address.awburst = burst.size, burst.kind
        beats, expected = [], []
        for number, lanes in enumerate(burst.lanes()):
            beat = self.w._transaction_obj()
            data = self.rng.randbytes(self.bytes)
            strobed = lanes if self.rng.random() < 0.7 else [lane for lane in lanes if self.rng.random() < 0.5]
            beat.wdata = int.from_bytes(data, "little")
            beat.wstrb = sum(1 << lane % self.bytes for lane in strobed)
            beat.wlast = number == burst.beats - 1
            beats.append(beat)
            expected += [(lane, data[lane % self.bytes]) for lane in strobed]
        if self.rng.random() < 0.5:  # the data may come before the address
            await self.aw.send(address)
        else:
            cocotb.start_soon(self.send_later(address))
        for beat in beats:
            await self.w.send(beat)
        return expected, await self.b.recv()

    async def send_later(self, address) -> None:
        await ClockCycles(self.dut.i_clk, 10)
        await self.aw.send(address)

    async def read(self, burst: Burst) -> list:
        """The beats that come back"""
        address = self.ar._transaction_obj()
        address.arid, address.araddr, address.arlen = burst.id, burst.address, burst.beats - 1
        address.arsize, address.arburst = burst.size, burst.kind
        await self.ar.send(address)
        beats = [await self.r.recv() for _ in range(burst.beats)]
        assert [int(beat.rlast) for beat in beats] == [0] * (burst.beats - 1) + [1], burst
        assert all(int(beat.rid) == burst.id for beat in beats), burst
        return beats


async def random_bursts(dut, pause, number):
    """Writes and reads at the same time, in two halves of the registers"""
    bench = Bench(dut, pause)
    await bench.start()
    bench.channels()
    registers = bench.registers

    async def write():
        for _ in range(number):
            burst = random_burst(bench.rng, bench.width, SIZE // 2)
            before = len(registers.written)
            expected, answer = await bench.write(burst)
            assert registers.written[before:] == expected, burst  # all there when the answer comes, and nothing else
            assert int(answer.bid) == burst.id and int(answer.bresp) == AxiResp.OKAY, burst

    async def read():
        for _ in range(number):
            burst = random_burst(bench.rng, bench.width, SIZE // 2)
            burst = Burst(burst.address + SIZE // 2, burst.beats, burst.size, burst.kind, burst.id)
            before = len(registers.read_words)
            beats = await bench.read(burst)
            assert registers.read_words[before:] == [word for words in burst.words() for word in words], burst
            for beat, lanes in zip(beats, burst.lanes()):
                data = int(beat.rdata).to_bytes(bench.bytes, "little")
                assert [data[lane % bench.bytes] for lane in lanes] == [registers.data[lane] for lane in lanes], burst
                assert int(beat.rresp) == AxiResp.OKAY, burst

    for task in [cocotb.start_soon(write()), cocotb.start_soon(read())]:
        await task


async def error_answers(dut):
    """Behind the last register: ones to read, and no error for the processor but with g_report_errors"""
    bench = Bench(dut, 0.2)
    await bench.start()
    bench.channels()
    bad = AxiResp.DECERR if bench.report else AxiResp.OKAY
    step = bench.bytes
    size = step.bit_length() - 1
    for _ in range(20):
        burst = Burst(SIZE + bench.rng.randrange(0x100) * 16, bench.rng.randint(1, 4), size, INCR, bench.rng.getrandbits(16))
        assert int((await bench.write(burst))[1].bresp) in (bad, AxiResp.OKAY)  # okay if it had no strobes at all
        for beat in await bench.read(burst):
            assert int(beat.rresp) == bad and int(beat.rdata) == (1 << bench.width) - 1
        good = Burst(bench.rng.randrange(0x100) * 16, 2, size, INCR, 1)
        assert int((await bench.write(good))[1].bresp) == AxiResp.OKAY  # an error is gone with its burst
        assert all(int(beat.rresp) == AxiResp.OKAY for beat in await bench.read(good))


async def accesses(dut):
    """Single registers, and blocks of them, with an AXI master as a processor has it"""
    bench = Bench(dut, 0.0)
    await bench.start()
    master = AxiMaster(AxiBus.from_prefix(dut, "s_axi"), dut.i_clk, dut.i_reset)
    for interface in (master.write_if, master.read_if):
        interface.log.setLevel("WARNING")
    clocks = []
    for _ in range(100):
        address, data = bench.rng.randrange(SIZE // 4) * 4, bench.rng.randbytes(4)
        start = get_sim_time("ns")
        assert (await master.write(address, data, size=2)).resp == AxiResp.OKAY
        middle = get_sim_time("ns")
        result = await master.read(address, 4, size=2)
        assert result.data == data and result.resp == AxiResp.OKAY
        clocks.append((middle - start, get_sim_time("ns") - middle))
    dut._log.info(f"clocks for a write and a read: {[max(times) / CLOCK_NS for times in zip(*clocks)]}")
    for _ in range(5):
        size = bench.rng.randint(1, 3000)
        address, data = bench.rng.randrange(SIZE - size), bench.rng.randbytes(size)
        assert (await master.write(address, data)).resp == AxiResp.OKAY
        assert (await master.read(address, size)).data == data


async def resets(dut):
    """After a reset at any time the next access works, and nothing is left of the one before"""
    bench = Bench(dut, 0.3)
    await bench.start()
    bench.channels()
    for number in range(30):
        tasks = [cocotb.start_soon(bench.write(Burst(0x100, 8, 2, INCR, 1))),
                 cocotb.start_soon(bench.read(Burst(0x200, 8, 2, INCR, 2)))]
        await ClockCycles(dut.i_clk, bench.rng.randint(1, 100))
        dut.i_reset.value = 1
        for task in tasks:
            task.cancel()
        await ClockCycles(dut.i_clk, 12)  # the address of a write can be 10 clocks late
        for channel in (bench.aw, bench.w, bench.b, bench.ar, bench.r):
            channel.clear()
        dut.i_reset.value = 0
        await ClockCycles(dut.i_clk, 3)
        bench.registers.written.clear()
        bench.registers.read_words.clear()
        burst = Burst(0x300, 2, 2, INCR, 5)
        expected, answer = await with_timeout(bench.write(burst), 10, "us")
        assert bench.registers.written == expected and int(answer.bid) == 5, number
        await with_timeout(bench.read(burst), 10, "us")
        assert bench.registers.read_words == [0x300, 0x304], number


parameterize_test(accesses, "as_software")
parameterize_test(random_bursts, "bursts", pause=0.0, number=60)
parameterize_test(random_bursts, "bursts_with_pauses", pause=0.4, number=30)
parameterize_test(error_answers, "errors")
parameterize_test(resets, "reset_while_busy")
