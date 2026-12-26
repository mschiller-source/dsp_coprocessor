# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The platform for the driver sgdma_1_0 in a simulation

The driver blocks, as it does on the board. Run it with "await bridge(function)(...)" of cocotb.task.
"""
import random

import cocotb
from cocotb.task import resume
from cocotb.triggers import ClockCycles, First, RisingEdge, Timer
from cocotb.utils import get_sim_time

from dsp_coproc_python.blocks_1_0 import COEFF_MEMORY_WINDOW
from dsp_coproc_python.coco_axi_memory_1_0 import AxiMemory


class SimBuffer:
    """Memory for the DMA. The model reports an error when the hardware uses a part that it does not own, and when software
    does. On the board software would find old data in the cache then, and only sometimes.

    shared: both use it at the same time. What software writes there arrives with the next sync of any buffer, as late as possible.
    """

    def __init__(self, memory: AxiMemory, size: int, alignment: int, device_writes: bool, shared: bool):
        self.memory = memory
        self.address = memory.allocate(size, alignment)
        self.device_writes = device_writes
        self.shared = shared

    def write(self, offset: int, data: bytes) -> None:
        if self.shared:
            self.memory.on_their_way.append((self.address + offset, data))
        else:
            self.memory.check_software(self.address + offset, len(data), write=True)
            self.memory.write(self.address + offset, data)

    def read(self, offset: int, size: int) -> bytes:
        if not self.shared:
            self.memory.check_software(self.address + offset, size, write=False)
        return self.memory.read(self.address + offset, size)

    def sync_for_device(self, offset: int, size: int) -> None:
        self.memory.barrier()
        self.memory.allow(self.address + offset, size, read=True, write=self.device_writes)

    def sync_for_cpu(self, offset: int, size: int) -> None:
        self.memory.barrier()
        self.memory.allow(self.address + offset, size)


class SimHardware:
    def __init__(self, dut, memory: AxiMemory, registers):
        """registers is an AxiLiteMaster of cocotbext-axi"""
        self.dut = dut
        self.memory = memory
        rng = random.Random(cocotb.RANDOM_SEED)

        async def read_register(offset):
            return await registers.read_dword(offset)

        async def write_register(offset, value):
            await registers.write_dword(offset, value)
            # In a simulation software takes no time. Without a pause the hardware would also see what comes too late for it on the board,
            # such as a descriptor that is written after TAIL. That can only happen with the DMA, whose registers are below the others.
            if memory is not None and offset < COEFF_MEMORY_WINDOW and rng.random() < 0.5:
                await ClockCycles(dut.i_clk, 30)

        async def wait_interrupt(seconds):
            if dut.o_irq.value == 0:
                await First(RisingEdge(dut.o_irq), Timer(max(1, round(seconds * 1e9)), unit="ns"))
            return dut.o_irq.value == 1

        self.read_register = resume(read_register)
        self.write_register = resume(write_register)
        self.wait_interrupt = resume(wait_interrupt)

    def allocate(self, size: int, alignment: int, device_writes: bool, shared: bool = False) -> SimBuffer:
        return SimBuffer(self.memory, size, alignment, device_writes, shared)

    def now(self) -> float:
        return get_sim_time("ns") * 1e-9
