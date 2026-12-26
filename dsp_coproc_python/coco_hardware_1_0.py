# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The platform for the driver sgdma_1_0 in a simulation

The driver blocks, as it does on the board. Run it with "await bridge(function)(...)" of cocotb.task.
"""
from cocotb.task import resume
from cocotb.triggers import First, RisingEdge, Timer
from cocotb.utils import get_sim_time

from dsp_coproc_python.coco_axi_memory_1_0 import AxiMemory


class SimBuffer:
    """Memory for the DMA. The model reports an error when the hardware uses a part it does not own."""

    def __init__(self, memory: AxiMemory, size: int, alignment: int, device_writes: bool):
        self.memory = memory
        self.address = memory.allocate(size, alignment)
        self.device_writes = device_writes

    def write(self, offset: int, data: bytes) -> None:
        self.memory.write(self.address + offset, data)

    def read(self, offset: int, size: int) -> bytes:
        return self.memory.read(self.address + offset, size)

    def sync_for_device(self, offset: int, size: int) -> None:
        self.memory.allow(self.address + offset, size, read=True, write=self.device_writes)

    def sync_for_cpu(self, offset: int, size: int) -> None:
        self.memory.allow(self.address + offset, size)


class SimHardware:
    def __init__(self, dut, memory: AxiMemory, registers):
        """registers is an AxiLiteMaster of cocotbext-axi"""
        self.dut = dut
        self.memory = memory

        async def read_register(offset):
            return await registers.read_dword(offset)

        async def write_register(offset, value):
            await registers.write_dword(offset, value)

        async def wait_interrupt(seconds):
            if dut.o_irq.value == 0:
                await First(RisingEdge(dut.o_irq), Timer(max(1, round(seconds * 1e9)), unit="ns"))
            return dut.o_irq.value == 1

        self.read_register = resume(read_register)
        self.write_register = resume(write_register)
        self.wait_interrupt = resume(wait_interrupt)

    def allocate(self, size: int, alignment: int, device_writes: bool, shared: bool = False) -> SimBuffer:
        return SimBuffer(self.memory, size, alignment, device_writes)

    def now(self) -> float:
        return get_sim_time("ns") * 1e-9
