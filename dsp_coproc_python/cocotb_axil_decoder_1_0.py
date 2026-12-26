# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""axil_decoder: each access reaches the slave that has its window, complete and once, and no other slave sees it

With pauses the address, the data and the answer of an access each wait on their own, at both ends, so any of them can come first.
"""
import random

import cocotb
from cocotb.triggers import ClockCycles, FallingEdge, RisingEdge, with_timeout
from cocotbext.axi import AxiLiteBus, AxiLiteMaster, AxiLiteSlave, AxiResp
from vcst.utils import set_top_level

from dsp_coproc_python.coco_helpers_1_0 import parameterize_test, pause_channels, start_clock_and_reset

set_top_level("axil_decoder_cocotb_1_0", "entity", "dsp_coproc")

OTHERS = -1  # the window of a slave that gets what no other one has


def has_error(address: int) -> bool:
    """Every slave answers a quarter of its addresses with an error"""
    return address & 0x30 == 0x30


class Slave:
    """What is behind one port: other random data than behind the others. It notes each access."""

    def __init__(self, number, bench):
        self.number, self.bench = number, bench
        self.data = bench.rng.randbytes(1 << 16)

    async def write(self, address, data, **_):
        self.bench.written.append((self.number, address, data))
        if has_error(address):
            raise IndexError("an error in the answer")

    async def read(self, address, length, **_):
        self.bench.read.append((self.number, address))
        if has_error(address):
            raise IndexError("an error in the answer")
        return self.data[address:address + length]


class Bench:
    def __init__(self, dut, pause=0.0, master_has_reset=True):
        self.dut = dut
        self.rng = random.Random(cocotb.RANDOM_SEED)
        self.pause = pause
        self.master_reset = dut.i_reset if master_has_reset else None
        self.window_log2 = int(dut.g_window_log2.value)
        self.num_windows = 1 << (16 - self.window_log2)
        others = str(dut.g_others.value).lower() in ("1", "true")
        self.windows = (0, OTHERS if others else 5, self.num_windows - 1)  # as in the wrapper
        self.targets = [Slave(number, self) for number in range(3)]
        self.written, self.read = [], []  # what the slaves have seen

    async def start(self) -> None:
        dut = self.dut
        for name in ("awvalid", "wvalid", "bready", "arvalid", "rready"):
            getattr(dut, f"s_axil_{name}").value = 0
        for name in ("awready", "wready", "bvalid", "arready", "rvalid"):
            for number in range(3):
                getattr(dut, f"m{number}_axil_{name}").value = 0
        await start_clock_and_reset(dut)
        self.slaves = [AxiLiteSlave(AxiLiteBus.from_prefix(dut, f"m{number}_axil"), dut.i_clk, dut.i_reset, target=target)
                       for number, target in enumerate(self.targets)]
        self.master = AxiLiteMaster(AxiLiteBus.from_prefix(dut, "s_axil"), dut.i_clk, self.master_reset)
        for end in (self.master, *self.slaves):
            write, read = end.write_if, end.read_if
            for interface in (write, read):
                interface.log.setLevel("ERROR")  # they report each access, each error, and what a reset ends
            pause_channels(self.pause, self.rng, write.aw_channel, write.w_channel, write.b_channel, read.ar_channel, read.r_channel)

    def addresses(self, count: int) -> list:
        """Most of them in the windows of the slaves and next to them"""
        result = []
        for _ in range(count):
            window = self.rng.choice((self.rng.choice(self.windows) + self.rng.choice((-1, 0, 0, 1)),
                                      self.rng.randrange(self.num_windows))) % self.num_windows
            result.append((window << self.window_log2) + self.rng.randrange(1 << self.window_log2))
        return result

    def expected(self, address: int) -> tuple:
        """Which slave has to see an access, and the response"""
        for window in (address >> self.window_log2, OTHERS):
            if window in self.windows:
                return self.windows.index(window), AxiResp.SLVERR if has_error(address) else AxiResp.OKAY
        return None, AxiResp.DECERR

    async def writes(self, addresses: list) -> None:
        """All at once: the next address and the next data are there before the answer"""
        accesses = [(address, self.rng.randbytes(self.rng.randint(1, 4 - address % 4))) for address in addresses]
        tasks = [cocotb.start_soon(self.master.write(address, data)) for address, data in accesses]
        for task, (address, data) in zip(tasks, accesses):
            slave, response = self.expected(address)
            assert (await task).resp == response, f"write to {address:#06x}"
            assert self.written == ([] if slave is None else [(slave, address, data)]), f"write of {data.hex()} to {address:#06x}"
            self.written.clear()

    async def reads(self, addresses: list) -> None:
        tasks = [cocotb.start_soon(self.master.read(address, 4 - address % 4)) for address in addresses]
        for task, address in zip(tasks, addresses):
            slave, response = self.expected(address)
            result = await task
            assert result.resp == response, f"read of {address:#06x}"
            assert self.read == ([] if slave is None else [(slave, address & ~3)]), f"read of {address:#06x}"
            if response == AxiResp.OKAY:
                assert result.data == self.targets[slave].data[address:(address | 3) + 1], f"read of {address:#06x}"
            elif slave is None:
                assert not any(result.data), f"read of {address:#06x}"
            self.read.clear()

    async def both(self, count: int) -> None:
        """Writes and reads at the same time"""
        for task in [cocotb.start_soon(self.writes(self.addresses(count))), cocotb.start_soon(self.reads(self.addresses(count)))]:
            await with_timeout(task, 100, "us")


async def random_accesses(dut, pause):
    bench = Bench(dut, pause)
    await bench.start()
    await bench.both(250)


async def reads_and_writes_apart(dut):
    """A slave that does not answer a write yet holds up other writes, but no read, and the other way round"""
    bench = Bench(dut)
    await bench.start()
    slave = bench.slaves[0]
    for answers, held, others in ((slave.write_if.b_channel, bench.writes, bench.reads),
                                  (slave.read_if.r_channel, bench.reads, bench.writes)):
        answers.pause = True
        waiting = cocotb.start_soon(held([0]))
        await with_timeout(others(bench.addresses(20)), 10, "us")
        assert not waiting.done()
        answers.pause = False
        await with_timeout(waiting, 10, "us")


async def address_and_data_apart(dut):
    """Each of the two is taken while the other one is not there yet"""
    bench = Bench(dut)
    await bench.start()
    write = bench.master.write_if
    for name, late in (("w", write.aw_channel), ("aw", write.w_channel)):
        valid, ready = getattr(dut, f"s_axil_{name}valid"), getattr(dut, f"s_axil_{name}ready")

        async def taken():
            await RisingEdge(dut.i_clk)
            while not (valid.value and ready.value):
                await RisingEdge(dut.i_clk)
        late.pause = True
        waiting = cocotb.start_soon(bench.writes([0]))
        await with_timeout(taken(), 1, "us")
        late.pause = False
        await with_timeout(waiting, 10, "us")


async def requests_in_reset(dut):
    """The reset can go on after the master is out of its own. What the master asks for then waits, and is not lost."""
    bench = Bench(dut, 0.3, master_has_reset=False)
    await bench.start()
    for _ in range(30):
        dut.i_reset.value = 1
        accesses = cocotb.start_soon(bench.both(2))
        for _ in range(bench.rng.randint(1, 10)):
            await FallingEdge(dut.i_clk)
            assert dut.s_axil_awready.value == 0 and dut.s_axil_wready.value == 0 and dut.s_axil_arready.value == 0
        await RisingEdge(dut.i_clk)
        dut.i_reset.value = 0
        await accesses


async def short_resets(dut):
    """For one clock, at any moment. Nothing of the accesses before it is left."""
    bench = Bench(dut, 0.3)
    await bench.start()
    for _ in range(100):
        for write, read in zip(bench.addresses(3), bench.addresses(3)):
            cocotb.start_soon(bench.master.write(write & ~3, bench.rng.randbytes(4)))
            cocotb.start_soon(bench.master.read(read & ~3, 4))
        await ClockCycles(dut.i_clk, bench.rng.randint(1, 40))
        dut.i_reset.value = 1
        await RisingEdge(dut.i_clk)
        dut.i_reset.value = 0
        bench.written.clear()
        bench.read.clear()
        await bench.both(1)


parameterize_test(random_accesses, "no_pauses", pause=0.0, limit_ms=0.2)
parameterize_test(random_accesses, "pauses", pause=0.5, limit_ms=0.2)
parameterize_test(reads_and_writes_apart, "independent", limit_ms=0.2)
parameterize_test(address_and_data_apart, "data_first_or_last", limit_ms=0.2)
parameterize_test(requests_in_reset, "request_in_reset", limit_ms=0.2)
parameterize_test(short_resets, "reset", limit_ms=0.2)
