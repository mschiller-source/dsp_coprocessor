# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""axil_async: a master and a slave with clocks of any ratio. A response means that the slave has done its work."""
import random

import cocotb
from cocotb.triggers import ClockCycles
from cocotbext.axi import AxiLiteBus, AxiLiteMaster, AxiLiteSlave, AxiResp
from vcst.utils import set_top_level

from dsp_coproc_python.coco_helpers_1_0 import parameterize_test, random_pauses, random_periods, start_clocks_and_resets

set_top_level("axil_async_cocotb_1_0", "entity", "dsp_coproc")

SIZE = 256  # of the slave in bytes. It answers any other address with an error.


class Target:
    """What is behind the slave"""

    def __init__(self):
        self.data = bytearray(SIZE)
        self.writes = 0

    async def write(self, address, data, **_):
        if address >= SIZE:
            raise IndexError("no such address")
        self.data[address:address + len(data)] = data
        self.writes += 1

    async def read(self, address, length, **_):
        if address >= SIZE:
            raise IndexError("no such address")
        return bytes(self.data[address:address + length])


async def start(dut, periods, pause) -> tuple:
    rng = random.Random(cocotb.RANDOM_SEED)
    periods = periods or random_periods(rng)
    dut._log.info(f"clock periods {periods} ps")
    for name in ("s_axil_awvalid", "s_axil_wvalid", "s_axil_bready", "s_axil_arvalid", "s_axil_rready",
                 "m_axil_awready", "m_axil_wready", "m_axil_bvalid", "m_axil_arready", "m_axil_rvalid"):
        getattr(dut, name).value = 0
    dut.i_reset_master.value = 1
    dut.i_reset_slave.value = 1
    target = Target()
    slave = AxiLiteSlave(AxiLiteBus.from_prefix(dut, "m_axil"), dut.i_clk_slave, dut.i_reset_slave, target=target)
    for interface in (slave.write_if, slave.read_if):
        interface.log.setLevel("ERROR")  # it reports each access, and each wrong address
    for channel in (slave.write_if.aw_channel, slave.write_if.w_channel, slave.write_if.b_channel,
                    slave.read_if.ar_channel, slave.read_if.r_channel):
        channel.set_pause_generator(random_pauses(pause, rng))
    # The clock of the slave first, so the master is out of reset last or not: both have to work
    await start_clocks_and_resets(dut, {(dut.i_clk_master, dut.i_reset_master): periods[0],
                                        (dut.i_clk_slave, dut.i_reset_slave): periods[1]}, cycles=12)
    master = AxiLiteMaster(AxiLiteBus.from_prefix(dut, "s_axil"), dut.i_clk_master, dut.i_reset_master)
    for channel in (master.write_if.aw_channel, master.write_if.w_channel, master.write_if.b_channel,
                    master.read_if.ar_channel, master.read_if.r_channel):
        channel.set_pause_generator(random_pauses(pause, rng))
    return rng, target, master


async def one_after_the_other(dut, periods=None):
    """As software does it. When a write has its response, the slave has the value."""
    rng, target, master = await start(dut, periods, 0.3)
    model = bytearray(SIZE)
    for number in range(300):
        address = rng.randrange(SIZE + 32)
        size = rng.randint(1, 4 - address % 4)  # inside one word, so it is one access, with some of the strobes
        good = address < SIZE
        if rng.random() < 0.5:
            data = rng.randbytes(size)
            assert (await master.write(address, data)).resp == (AxiResp.OKAY if good else AxiResp.SLVERR), number
            if good:
                model[address:address + size] = data
            assert target.data == model, number
        else:
            result = await master.read(address, size)
            assert result.resp == (AxiResp.OKAY if good else AxiResp.SLVERR), number
            assert not good or result.data == model[address:address + size], number


async def many_at_once(dut, pause, periods=None):
    """More accesses than fit into the crossing, reads and writes at the same time. Each happens once, in order."""
    rng, target, master = await start(dut, periods, pause)
    half = SIZE // 2
    before = rng.randbytes(half)
    target.data[half:] = before

    async def write():
        for _ in range(12):
            data = rng.randbytes(half)
            assert (await master.write(0, data)).resp == AxiResp.OKAY
            assert target.data[:half] == data

    async def read():
        for _ in range(12):
            assert (await master.read(half, half)).data == before

    for task in [cocotb.start_soon(write()), cocotb.start_soon(read())]:
        await task
    await ClockCycles(dut.i_clk_slave, 20)
    assert target.writes == 12 * half // 4


parameterize_test(one_after_the_other, "single_accesses")
parameterize_test(one_after_the_other, "single_accesses_same_clock", periods=(3000, 3000))
parameterize_test(many_at_once, "many_accesses", pause=0.0)
parameterize_test(many_at_once, "many_accesses_with_pauses", pause=0.5)
parameterize_test(many_at_once, "many_accesses_slave_slow", pause=0.0, periods=(2000, 6000))
parameterize_test(many_at_once, "many_accesses_master_slow", pause=0.0, periods=(6000, 2000))
