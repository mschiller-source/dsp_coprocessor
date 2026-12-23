# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The processing blocks of ip/dsp_coproc: their numbers, their settings, and what software loads into them

    memory = CoeffMemory(hardware)
    memory.load(0, *quantize(reference))
    hops = route(coeff_memory_hop(0, 8192), complex_mult_hop(), to_software_hop(0))
    channel.send(PacketHeader(hops=hops).to_bytes() + samples)
"""
from dataclasses import dataclass
from typing import Optional

from dsp_coproc_python.packet_1_0 import Gain, Hop, connect_in_order, put_bits
from dsp_coproc_python.registers import pkt_coeff_memory_regs_1_0 as regs
from dsp_coproc_python.sgdma_1_0 import Hardware

# Numbers 0 to 7 are the DMA channels to software
COEFF_MEMORY = 8
COMPLEX_MULT = 9
FFT_0 = 10
FFT_1 = 11
TWO_OUTPUTS = (COEFF_MEMORY,)

COEFF_MEMORY_WINDOW = 0x1000


def to_software_hop(channel: int) -> Hop:
    return Hop(channel)


def coeff_memory_hop(coeff_set: int, block_length: int, gain: Gain = Gain(), block_id: int = COEFF_MEMORY) -> Hop:
    """Coefficients 0 to block_length-1 of a set, again and again. The gain is for the coefficients."""
    return Hop(block_id, settings=(gain.to_word(),
                                   put_bits("coeff_set", coeff_set, 0, 16)
                                   | put_bits("block_length", block_length, 32, 16)))


def complex_mult_hop(gain: Gain = Gain(), block_id: int = COMPLEX_MULT) -> Hop:
    return Hop(block_id, settings=(gain.to_word(),))


@dataclass
class Fft:
    """What an FFT block does with a packet. Each of them can do either direction."""
    size_log2: int
    inverse: bool = False
    # How far the values are shifted right behind each stage, 0 to 3, in the order the samples go through
    # them. Every stage can double the values. None: by 1 in each, which cannot overflow as long as no
    # sample has a magnitude above full scale. It makes the result 1/N of the sum, as numpy.fft.ifft does.
    shifts: Optional[tuple] = None
    output_centered: bool = False  # the output starts at the most negative frequency, as with numpy.fft.fftshift
    input_centered: bool = False   # the same for the input, for an inverse transform
    overlap: int = 0               # each frame starts with this many samples of the one before
    first: int = 0                 # the part of each frame that is sent, for overlap/save
    count: Optional[int] = None    # None: up to the end of the frame

    @property
    def size(self) -> int:
        return 1 << self.size_log2

    @property
    def stage_shifts(self) -> tuple:
        shifts = (1,) * self.size_log2 if self.shifts is None else tuple(self.shifts)
        if len(shifts) != self.size_log2:
            raise ValueError(f"{self.size} points have {self.size_log2} stages, not {len(shifts)}")
        return shifts

    @property
    def output_count(self) -> int:
        """Samples that are sent for each frame"""
        return self.size - self.first if self.count is None else self.count

    def to_words(self) -> tuple:
        shifts = 0
        for number, shift in enumerate(self.stage_shifts):
            shifts |= put_bits("shift", shift, 2 * (self.size_log2 - 1 - number), 2)
        return (put_bits("size_log2", self.size_log2, 0, 8)
                | put_bits("inverse", int(self.inverse), 8, 1)
                | put_bits("output_centered", int(self.output_centered), 9, 1)
                | put_bits("input_centered", int(self.input_centered), 10, 1)
                | put_bits("overlap", self.overlap, 16, 16)
                | put_bits("first", self.first, 32, 16)
                | put_bits("count", self.output_count, 48, 16), shifts)


def fft_hop(fft: Fft, gain: Gain = Gain(), block_id: int = FFT_0) -> Hop:
    return Hop(block_id, settings=(gain.to_word(), *fft.to_words()))


def route(*hops) -> list:
    """The hops one after the other. Both outputs of a block that has two go to the next one."""
    return connect_in_order(list(hops), two_outputs=TWO_OUTPUTS)


class CoeffMemory:
    """Loads the coefficient memory"""

    def __init__(self, hardware: Hardware, window: int = COEFF_MEMORY_WINDOW):
        self.hardware = hardware
        self.window = window
        info = self.read(regs.ADDR_INFO)
        self.num_sets = (info & regs.INFO_NUM_SETS) >> regs.INFO_NUM_SETS_OFFSET
        self.set_size = (info & regs.INFO_SET_SIZE) >> regs.INFO_SET_SIZE_OFFSET

    def read(self, register: int) -> int:
        return self.hardware.read_register(self.window + register)

    def write(self, register: int, value: int) -> None:
        self.hardware.write_register(self.window + register, value)

    @property
    def active_set(self):
        """The set that a packet is using now, or None"""
        status = self.read(regs.ADDR_STATUS)
        return (status & regs.STATUS_SET) >> regs.STATUS_SET_OFFSET if status & regs.STATUS_ACTIVE else None

    @property
    def refused(self) -> int:
        """Coefficients not written because a packet was using their set, modulo 65536"""
        return self.read(regs.ADDR_REFUSED)

    def load(self, coeff_set: int, i, q, start: int = 0) -> None:
        """Writes coefficients of 18 bits, I and Q, see model_1_0.quantize. An error if the set is in use."""
        if not 0 <= coeff_set < self.num_sets:
            raise ValueError(f"there is no coefficient set {coeff_set}")
        if len(i) != len(q) or start < 0 or start + len(i) > self.set_size:
            raise ValueError(f"a set has {self.set_size} coefficients")
        words = [(put_bits("i", int(a), 0, regs.DATA_I_VALUE_WIDTH, signed=True),
                  put_bits("q", int(b), 0, regs.DATA_Q_VALUE_WIDTH, signed=True)) for a, b in zip(i, q)]
        refused = self.refused
        self.write(regs.ADDR_ADDRESS, coeff_set * self.set_size + start)
        for word_i, word_q in words:
            self.write(regs.ADDR_DATA_I, word_i)
            self.write(regs.ADDR_DATA_Q, word_q)  # this one writes both, and goes on to the next address
        if count := (self.refused - refused) & regs.REFUSED_COUNT:
            raise RuntimeError(f"{count} coefficients were not written: a packet is using set {coeff_set}")
