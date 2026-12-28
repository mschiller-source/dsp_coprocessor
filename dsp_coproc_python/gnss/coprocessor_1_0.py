# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The tracking block in the FPGA for the loops of packets_1_0, in the place of its model

    with FastCoprocessor(dma) as coprocessor:
        tracks = follow_all(samples, jobs, block=coprocessor.load, loops=FastFollower)

FastCoprocessor does all the work for a packet in C, with software/gnss_loops and software/dsp_dma, and has some packets on their way at a
time. Coprocessor does the same in Python, one packet at a time, and works with both kinds of loops.

This module must work on the board as well as in a simulation, so it does not import cocotb.
"""
import ctypes
import random

import numpy as np

from dsp_coproc_python.blocks_1_0 import route, to_software_hop
from dsp_coproc_python.fast_dma_1_0 import Access
from dsp_coproc_python.gnss.loops_1_0 import MOST_PERIODS, PERIOD, PacketsConfig, library
from dsp_coproc_python.gnss.packets_1_0 import CHANNELS, LATE, Block
from dsp_coproc_python.packet_1_0 import COMMON_WORDS, Hop, MemoryFormat, PacketHeader
from dsp_coproc_python.sgdma_1_0 import Sgdma
from dsp_coproc_python.tracker_1_0 import ONE_CHIP, SHAPES, CodeMemory, Correlator, Tracker, TrackerChannel, tracker_hop

# The header is not right without any satellite
NOBODY = TrackerChannel(0, 0, 0, ONE_CHIP // 8, 1023, 1023, 1023, 0, 0, (Correlator(),))


class _Hardware(Block):
    """What both have in common: the code memory, and channels that run inside of a with statement"""

    def __init__(self, dma: Sgdma, channel: int):
        super().__init__()
        self.channel = channel  # to software
        self.memory = CodeMemory(dma.hardware)
        if self.memory.channels != CHANNELS:
            raise RuntimeError(f"the tracking block has room for {self.memory.channels} satellites in a packet, and not for {CHANNELS}")

    def __enter__(self):
        self._start()
        try:
            self._empty_the_block()
        except BaseException:
            self._stop()
            raise
        # The C code needs channels that have not been used yet
        self._stop()
        self._start()
        return self

    def __exit__(self, *_):
        self._stop()

    def _start(self):
        self.to_software.start()
        self.from_software.start()

    def _stop(self):
        # What is on its way has to get out of the block, or the other channel could not stop
        self.to_software.stop(discard=True)
        self.from_software.stop()

    def _empty_the_block(self):
        """A run that has ended in the middle must not leave packets in the block: they would be the first answers of this run. In
        simulations at 72 different moments the DMA has thrown all of them away, but that depends on how long each part takes. Packets do not
        overtake each other, so all are out when one with a mark of its own comes back"""
        mark = random.getrandbits(32)
        self.from_software.send(self.header(tracker_hop(Tracker((NOBODY,), 0)), mark), bytes(64), timeout=self.timeout)
        while self.to_software.receive(self.timeout).header.tag != mark:
            pass

    def load(self, code_memory: np.ndarray) -> "_Hardware":
        self.memory.load(0, code_memory)
        return self

    def header(self, hop: Hop, tag: int = 0) -> bytes:
        return PacketHeader(hops=route(hop, to_software_hop(self.channel)), memory_format=MemoryFormat.SC16,
                            memory_format_out=MemoryFormat.SC32, tag=tag).to_bytes(align=16)


class Coprocessor(_Hardware):
    """Takes packets through the block, one at a time, with a DMA channel for each direction

    timeout: seconds for one packet
    """

    def __init__(self, dma: Sgdma, from_software: int = 0, to_software: int = 0, timeout: float = 1.0):
        super().__init__(dma, to_software)
        self.timeout = timeout
        self.from_software, self.to_software = dma.from_software(from_software), dma.to_software(to_software)

    def run(self, data: bytes, hop: Hop) -> bytes:
        """data: samples as SC16. Returns the records"""
        header = self.header(hop)
        self.from_software.send(header, data, timeout=self.timeout)
        received = self.to_software.receive(self.timeout)
        if received.error:
            raise RuntimeError("the tracking block has refused a packet")
        return received.data[len(header):]


class FastCoprocessor(_Hardware):
    """Takes pieces of the samples through the block with the C code. Only for the satellites of FastFollower

    timeout: seconds until something moves on
    pieces: how many can be on their way or wait for take(). Each has its samples in the memory of the DMA, once for all satellites
    most_samples, most_satellites: in a piece
    descriptors: for each direction. A packet needs two on its way in, and one or more on its way out
    """
    PROBLEMS = {-1: "the tracking block has not answered in time", -2: "a DMA channel has stopped",
                -3: "the tracking block has refused a packet", -4: "what has come back is not the answer to the oldest packet, so one may be lost",
                -5: "too many pieces wait, or none does", -6: "the loops have no settings for the block",
                -7: "the DMA cannot send so many samples"}
    TIMEOUT, STOPPED = -1, -2
    MOST_RECORDS = MOST_PERIODS  # in a packet

    def __init__(self, dma: Sgdma, from_software: int = 0, to_software: int = 0, timeout: float = 1.0, pieces: int = LATE + 1,
                 most_samples: int = 1 << 17, most_satellites: int = 64, descriptors: int = 32):
        super().__init__(dma, to_software)
        self.timeout, self.pieces, self.most_samples, self.most_satellites = timeout, pieces, most_samples, most_satellites
        self.from_software = dma.from_software(from_software, descriptors, 1024)  # these buffers are only for headers
        self.to_software = dma.to_software(to_software, descriptors, 4096)
        self.piece_bytes = -(-4 * most_samples // 256) * 256
        self.samples = dma.hardware.allocate(pieces * self.piece_bytes, 256, device_writes=False)
        self.library = library()
        self.access = Access(dma.hardware, self.library)
        self.packets, self.sum_shift = None, None
        self.number = 0  # of the next piece

    def __exit__(self, *_):
        try:
            super().__exit__()
        finally:
            self.library.gnss_packets_free(self.packets)
            self.packets = None
            self.sent.clear()

    def send(self, followers: list, samples: np.ndarray, sum_shift: int) -> None:
        count = len(samples) // 2
        if count > self.most_samples:
            raise ValueError(f"there is room for {self.most_samples} samples")
        self._check_room(followers)
        offset = self.number % self.pieces * self.piece_bytes
        self.samples.sync_for_cpu(offset, self.piece_bytes)
        self.samples.write(offset, samples.tobytes())
        self.samples.sync_for_device(offset, 4 * count)
        self.send_from(followers, self.samples.address + offset, count, sum_shift)

    def send_from(self, followers: list, address: int, count: int, sum_shift: int) -> None:
        """As send(), for samples that are in memory for the DMA already, such as in a ring. They have to stay there until take()

        address: a multiple of 16
        """
        self._check_room(followers)
        if self.packets is None:
            self._begin(sum_shift)
        if sum_shift != self.sum_shift:
            raise ValueError("sum_shift has to stay the same")
        satellites = (ctypes.c_void_p * len(followers))(*(follower.satellite for follower in followers))
        self._check(self.library.gnss_packets_send(self.packets, satellites, len(followers), address, count, self.timeout))
        self.number += 1
        self.sent.append(followers)

    def _check_room(self, followers: list) -> None:
        if len(followers) > self.most_satellites:
            raise ValueError(f"there is room for {self.most_satellites} satellites")
        if len(self.sent) == self.pieces:
            raise RuntimeError(f"{self.pieces} pieces wait for take(), and there is no memory for another one")

    def take(self, scale: float) -> None:
        followers = self.sent.popleft()
        periods, counts = np.zeros((len(followers), MOST_PERIODS), PERIOD), np.zeros(len(followers), np.uint32)
        self._check(self.library.gnss_packets_take(self.packets, scale, periods.ctypes.data, MOST_PERIODS, counts.ctypes.data, self.timeout))
        for follower, own, count in zip(followers, periods, counts.tolist()):
            follower.add(own[:count])

    def _begin(self, sum_shift: int) -> None:
        # The C code puts in the satellites
        header = np.frombuffer(self.header(tracker_hop(Tracker((NOBODY,), sum_shift))), np.uint64)
        common = COMMON_WORDS + 2 + 1  # behind two hops and the gain
        config = PacketsConfig(self.access.hardware, self.access.channel(self.from_software), self.access.channel(self.to_software),
                               header.ctypes.data, len(header), common, common + 1 + SHAPES,
                               self.pieces * -(-self.most_satellites // CHANNELS), self.MOST_RECORDS)
        self.packets, self.sum_shift = self.library.gnss_packets_new(config), sum_shift
        if not self.packets:
            raise RuntimeError("the C code does not take these settings, or there is no memory")

    def _check(self, status: int) -> None:
        self.access.check()
        if status == self.STOPPED:
            for channel in (self.from_software, self.to_software):
                channel.check_running()  # this knows more
        if status:
            raise (TimeoutError if status == self.TIMEOUT else RuntimeError)(self.PROBLEMS[status])
