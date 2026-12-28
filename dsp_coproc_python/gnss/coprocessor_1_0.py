# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The tracking block in the FPGA for the loops of packets_1_0, in the place of its model

    with Coprocessor(dma) as coprocessor:
        tracks = follow_all(samples, jobs, block=coprocessor.load)

This module must work on the board as well as in a simulation, so it does not import cocotb.
"""
import numpy as np

from dsp_coproc_python.blocks_1_0 import route, to_software_hop
from dsp_coproc_python.gnss.packets_1_0 import CHANNELS
from dsp_coproc_python.packet_1_0 import Hop, MemoryFormat, PacketHeader
from dsp_coproc_python.sgdma_1_0 import Sgdma
from dsp_coproc_python.tracker_1_0 import CodeMemory


class Coprocessor:
    """Takes packets through the block, one at a time, with a DMA channel for each direction

    timeout: seconds for one packet
    """

    def __init__(self, dma: Sgdma, from_software: int = 0, to_software: int = 0, timeout: float = 1.0):
        self.channel, self.timeout = to_software, timeout
        self.memory = CodeMemory(dma.hardware)
        if self.memory.channels != CHANNELS:
            raise RuntimeError(f"the tracking block has room for {self.memory.channels} satellites in a packet, and not for {CHANNELS}")
        self.from_software, self.to_software = dma.from_software(from_software), dma.to_software(to_software)

    def __enter__(self) -> "Coprocessor":
        self.to_software.start()
        self.from_software.start()
        return self

    def __exit__(self, *_):
        self.from_software.stop()
        self.to_software.stop()

    def load(self, code_memory: np.ndarray) -> "Coprocessor":
        self.memory.load(0, code_memory)
        return self

    def run(self, data: bytes, hop: Hop) -> bytes:
        """data: samples as SC16. Returns the records"""
        header = PacketHeader(hops=route(hop, to_software_hop(self.channel)), memory_format=MemoryFormat.SC16,
                              memory_format_out=MemoryFormat.SC32).to_bytes(align=16)
        self.from_software.send(header, data, timeout=self.timeout)
        received = self.to_software.receive(self.timeout)
        if received.error:
            raise RuntimeError("the tracking block has refused a packet")
        return received.data[len(header):]
