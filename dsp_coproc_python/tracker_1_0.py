# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""What the tracking block pkt_tracker gets with a packet, and what it sends back: ip/pkt_tracker/docs/pkt_tracker_1_0.md

    memory = np.concatenate([code_words(code_a), code_words(code_b)])       # what software loads into the block
    prompt, early = Correlator(0, 0, BOC_1_1), Correlator(-77, 0, BOC_1_1)
    satellite = TrackerChannel.tuned(1200.0, 0.25, 1.023e6, 17.5, 5.12e6, length=4092, base_a=0, base_b=64, correlators=(prompt, early))
    hops = route(tracker_hop(Tracker((satellite,), sum_shift=12)), to_software_hop(0))
    ...
    for channel, records in enumerate(read_records(data_behind_the_header)): ...

A channel follows one satellite: it takes the carrier off the samples, and multiplies them with 8 replicas of up to two codes. Their
sums come back at each end of a record, which is usually a period of the code, and what is left at the end of the packet.

This module must work on the board as well as in a simulation, so it does not import cocotb.
"""
import math
from dataclasses import dataclass
from typing import NamedTuple, Optional

import numpy as np

from dsp_coproc_python.blocks_1_0 import TRACKER, TRACKER_WINDOW, TURN, RegisterWindow, exact
from dsp_coproc_python.packet_1_0 import Gain, Hop, get_bits, put_bits
from dsp_coproc_python.registers import pkt_tracker_regs_1_0 as regs

CHANNELS = 4             # satellites in a packet
CORRELATORS = 8          # of each of them
SHAPES = 8
ONE_CHIP = 1 << 34       # in the code phase and its step
OFFSET_STEPS = 512       # of a correlator, in a chip
WORD_CHIPS = 64          # in a word of the code memory
LONGEST_CODE = (1 << 14) - 1
LONGEST_PATTERN = 33
FEWEST_CHIPS = 64        # in a record: the one before has to be sent until then
FEWEST_LAST_CHIPS = 48   # in the last word of a code: the next word has to come from the memory until then
MOST_SAMPLES = 1 << 20   # in a record, or its sums could be too large for the 48 bits that they have in the block
LARGEST_SUM_SHIFT = 16

COMMON_WORDS = 2 + SHAPES  # with the gain word
CHANNEL_WORDS = 8

# In memory. In C: struct { uint32_t end; uint8_t channel, flags, reserved, kind; int32_t sums[8][2]; }
RECORD = np.dtype([("end", "<u4"), ("channel", "u1"), ("flags", "u1"), ("reserved", "u1"), ("kind", "u1"),
                   ("sums", "<i4", (CORRELATORS, 2))])
KIND_RECORD = 3          # 1 and 2 are those of the CFAR detector
KIND_REST = 4
FLAG_SATURATED = 1


class Correlator(NamedTuple):
    late: int = 0   # by how many 1/512 chips the replica is late, -1024 to 1023
    code: int = 0   # 0 is code A, 1 is code B
    shape: int = 0  # number in Tracker.shapes

    def to_bits(self) -> int:
        return put_bits("late", self.late, 0, 11, signed=True) | put_bits("code", self.code, 12, 1) | put_bits("shape", self.shape, 13, 3)

    @classmethod
    def from_bits(cls, bits: int) -> "Correlator":
        return cls(get_bits(bits, 0, 11, signed=True), get_bits(bits, 12, 1), get_bits(bits, 13, 3))


class Shape(NamedTuple):
    """What the samples are multiplied with during a chip: its sign, times a weight, and times the sign of BOC(1,1) if there is one

    With BOC(6,1) as well the weight depends on whether that has the same sign as BOC(1,1) just now, or the other one. And it can be
    another one in some of the chips, see Pattern. All weights are -1024 to 1023.
    """
    same: int
    other: int
    pattern_same: int
    pattern_other: int
    boc: bool

    @classmethod
    def of(cls, narrow: float, wide: float = 0.0, boc: bool = True, pattern: Optional[tuple] = None) -> "Shape":
        """narrow, wide: how much of BOC(1,1) and of BOC(6,1), and pattern the same two for the chips of the pattern"""
        weights = [round(FULL * (a + sign * b)) for a, b in ((narrow, wide), pattern or (narrow, wide)) for sign in (1, -1)]
        return cls(*weights, boc)

    def to_word(self) -> int:
        word = put_bits("boc", int(self.boc), 48, 1)
        for number, weight in enumerate(self[:4]):
            word |= put_bits("weight", weight, 12 * number, 11, signed=True)
        return word

    @classmethod
    def from_word(cls, word: int) -> "Shape":
        return cls(*(get_bits(word, 12 * number, 11, signed=True) for number in range(4)), bool(get_bits(word, 48, 1)))


FULL = 800  # the weight that means 1, so that the sum of the two parts of CBOC still fits
_NARROW, _WIDE = math.sqrt(10 / 11), math.sqrt(1 / 11)
STANDARD_SHAPES = (
    Shape.of(1, boc=False),                    # no subcarrier: GPS C/A, BeiDou B1I, GLONASS L1OF
    Shape.of(1),                               # BOC(1,1): BeiDou B1C, and all others of its kind if the samples are narrow
    Shape.of(_NARROW, _WIDE),                  # CBOC+: Galileo E1-B
    Shape.of(_NARROW, -_WIDE),                 # CBOC-: Galileo E1-C
    Shape.of(1, pattern=(0, 1)),               # TMBOC: the pilot of GPS L1C, with the pattern below
    Shape.of(0, 1))                            # BOC(6,1): the part of the pilot of B1C that is a quarter turn away
NO_SUBCARRIER, BOC_1_1, CBOC_PLUS, CBOC_MINUS, TMBOC, BOC_6_1 = range(len(STANDARD_SHAPES))


class Pattern(NamedTuple):
    """The chips in which a shape has its other two weights: chip n of a code if n modulo length is one of these"""
    length: int = 1
    chips: tuple = ()

    @property
    def mask(self) -> int:
        return sum(1 << chip for chip in set(self.chips))


L1C_PATTERN = Pattern(33, (0, 4, 6, 29))


@dataclass
class TrackerChannel:
    """One satellite. Sample n of the packet has the carrier phase start + n * step + n * (n - 1) / 2 * growth, modulo TURN, and
    the code phase start + n * step. Both are the phases of the signal itself, so the block turns the samples back by the first one."""
    carrier_step: int
    carrier_phase: int
    code_phase: int     # chips * ONE_CHIP, from the start of the code
    code_step: int      # less than ONE_CHIP
    length: int         # chips, of both codes
    first_chips: int    # until the end of the first record, 1 to 65535. Counts the chip of the first sample as a whole one
    record_chips: int   # in each record behind it, FEWEST_CHIPS to 65535
    base_a: int         # word in the code memory
    base_b: int
    correlators: tuple  # up to 8. The block fills up with Correlator(), and those sums come back too
    carrier_growth: int = 0

    @classmethod
    def tuned(cls, carrier: float, carrier_phase: float, code_rate: float, code_phase: float, sample_rate: float, *, length: int,
              base_a: int, base_b: int, correlators: tuple, record_chips: Optional[int] = None, carrier_rate: float = 0.0) -> "TrackerChannel":
        """From Hz, turns, chips a second, chips, and Hz a second. The records end where the code does, and record_chips is its length if
        it is left out. It may also be a multiple of that: then the first record ends with the period in which the packet begins."""
        rate = exact(sample_rate)
        phase = round(exact(code_phase) * ONE_CHIP) % (length * ONE_CHIP)
        return cls(round(exact(carrier) / rate * TURN) % TURN, round(exact(carrier_phase) * TURN) % TURN, phase,
                   round(exact(code_rate) / rate * ONE_CHIP), length, length - phase // ONE_CHIP, record_chips or length, base_a, base_b,
                   tuple(correlators), round(exact(carrier_rate) / rate ** 2 * TURN) % TURN)

    def check(self, pattern: Pattern) -> None:
        """An error for what the block cannot do, but would not notice"""
        for name, value, lowest, highest in (("the step of the code", self.code_step, 1, ONE_CHIP - 1),
                                             ("the length of the code", self.length, FEWEST_LAST_CHIPS, LONGEST_CODE),
                                             ("the first chip", self.code_phase, 0, self.length * ONE_CHIP - 1),
                                             ("the chips of the first record", self.first_chips, 1, 0xFFFF),
                                             ("the chips of a record", self.record_chips, FEWEST_CHIPS, 0xFFFF),
                                             ("the number of correlators", len(self.correlators), 0, CORRELATORS)):
            if not lowest <= value <= highest:
                raise ValueError(f"{name} has to be {lowest} to {highest}, not {value}")
        if (self.length - 1) % WORD_CHIPS + 1 < FEWEST_LAST_CHIPS:
            raise ValueError(f"a code of {self.length} chips has fewer than {FEWEST_LAST_CHIPS} in its last word")
        if self.length % pattern.length:
            raise ValueError(f"a code of {self.length} chips is no multiple of the pattern of {pattern.length}")
        if max(self.first_chips, self.record_chips) * ONE_CHIP > MOST_SAMPLES * self.code_step:
            raise ValueError(f"a record has more than {MOST_SAMPLES} samples")

    def to_words(self, pattern: Pattern) -> tuple:
        self.check(pattern)
        correlators = [0, 0]
        for number, correlator in enumerate(self.correlators):
            correlators[number // 4] |= correlator.to_bits() << 16 * (number % 4)
        return (self.carrier_step % TURN, self.carrier_phase % TURN, self.carrier_growth % TURN,
                self.code_phase | put_bits("pattern_position", self.code_phase // ONE_CHIP % pattern.length, 48, 6),
                put_bits("code_step", self.code_step, 0, 34) | put_bits("length", self.length, 34, 14),
                put_bits("first_chips", self.first_chips, 0, 16) | put_bits("record_chips", self.record_chips, 16, 16)
                | put_bits("base_a", self.base_a, 32, 16) | put_bits("base_b", self.base_b, 48, 16), *correlators)

    @classmethod
    def from_words(cls, words) -> "TrackerChannel":
        """The opposite of to_words. It always has 8 correlators"""
        step, phase, growth, code_phase, code, chips, *correlators = words
        return cls(step, phase, get_bits(code_phase, 0, 48), get_bits(code, 0, 34), get_bits(code, 34, 14), get_bits(chips, 0, 16),
                   get_bits(chips, 16, 16), get_bits(chips, 32, 16), get_bits(chips, 48, 16),
                   tuple(Correlator.from_bits(get_bits(word, 16 * k, 16)) for word in correlators for k in range(4)), growth)


@dataclass
class Tracker:
    """What the block does with a packet"""
    channels: tuple                    # a TrackerChannel for each satellite, or None for a channel without one
    sum_shift: int = LARGEST_SUM_SHIFT  # the sums come back times 2**-sum_shift, see shift_for()
    shapes: tuple = STANDARD_SHAPES
    pattern: Pattern = Pattern()

    @staticmethod
    def shift_for(samples: float) -> int:
        """The smallest sum_shift with which the sums of so many samples always fit into 32 bits"""
        return min(LARGEST_SUM_SHIFT, max(0, math.ceil(math.log2(max(samples, 1)) + 17 + 10 - 31)))

    def to_words(self, channels: int = CHANNELS) -> tuple:
        """channels: how many the block has"""
        used = [number for number, channel in enumerate(self.channels) if channel is not None]
        if not used or used[-1] >= channels:
            raise ValueError(f"a packet has 1 to {channels} satellites")
        if not 0 <= self.sum_shift <= LARGEST_SUM_SHIFT:
            raise ValueError(f"sum_shift is 0 to {LARGEST_SUM_SHIFT}, not {self.sum_shift}")
        if len(self.shapes) > SHAPES:
            raise ValueError(f"there is room for {SHAPES} shapes")
        length, mask = self.pattern.length, self.pattern.mask
        if not 1 <= length <= LONGEST_PATTERN or mask >> length:
            raise ValueError(f"a pattern has 1 to {LONGEST_PATTERN} chips")
        common = (sum(1 << number for number in used) | put_bits("sum_shift", self.sum_shift, 8, 5)
                  | put_bits("pattern_length", length, 16, 6) | put_bits("pattern", mask, 24, LONGEST_PATTERN))
        words = [common] + [shape.to_word() for shape in self.shapes] + [0] * (SHAPES - len(self.shapes))
        for number in range(channels):
            words += self.channels[number].to_words(self.pattern) if number in used else (0,) * CHANNEL_WORDS
        return tuple(words)

    @classmethod
    def from_words(cls, words) -> "Tracker":
        """The opposite of to_words. It always has 8 shapes"""
        common, shapes, rest = words[0], words[1:1 + SHAPES], words[1 + SHAPES:]
        mask = get_bits(common, 24, LONGEST_PATTERN)
        return cls(tuple(TrackerChannel.from_words(rest[CHANNEL_WORDS * number:][:CHANNEL_WORDS]) if common >> number & 1 else None
                         for number in range(len(rest) // CHANNEL_WORDS)),
                   get_bits(common, 8, 5), tuple(map(Shape.from_word, shapes)),
                   Pattern(get_bits(common, 16, 6), tuple(chip for chip in range(LONGEST_PATTERN) if mask >> chip & 1)))


def tracker_hop(tracker: Tracker, gain: Gain = Gain(), block_id: int = TRACKER, channels: int = CHANNELS) -> Hop:
    """Only the input shift of the gain is used. What comes back is read with read_records()"""
    return Hop(block_id, settings=(gain.to_word(), *tracker.to_words(channels)), ratio=None)


def code_words(chips) -> np.ndarray:
    """A code of zeros and ones as it is in the code memory: 64 chips in a word, the first one in bit 0"""
    chips = np.asarray(chips)
    if not np.isin(chips, (0, 1)).all():
        raise ValueError("the chips of a code are 0 and 1")
    return np.packbits(np.pad(chips.astype(np.uint8), (0, -len(chips) % WORD_CHIPS)), bitorder="little").view("<u8").astype(np.uint64)


class CodeMemory(RegisterWindow):
    """Loads the codes into the block, which reads them while it works. Nothing stops software from changing one that is in use"""

    def __init__(self, hardware, window: int = TRACKER_WINDOW):
        super().__init__(hardware, window)
        info = self.read(regs.ADDR_INFO)
        self.channels = (info & regs.INFO_CHANNELS) >> regs.INFO_CHANNELS_OFFSET
        self.size = 1 << ((info & regs.INFO_WORDS_LOG2) >> regs.INFO_WORDS_LOG2_OFFSET)  # words
        if (count := (info & regs.INFO_CORRELATORS) >> regs.INFO_CORRELATORS_OFFSET) != CORRELATORS:
            raise RuntimeError(f"the tracking block has {count} correlators for each satellite, not {CORRELATORS}")

    @property
    def refused(self) -> int:
        """Words that were outside of the memory, modulo 65536"""
        return self.read(regs.ADDR_REFUSED)

    def load(self, start: int, words) -> None:
        """Words from code_words(), from this place on"""
        if start < 0 or start + len(words) > self.size:
            raise ValueError(f"the code memory has {self.size} words")
        self.write(regs.ADDR_ADDRESS, start)
        for word in words:
            self.write(regs.ADDR_DATA_LOW, int(word) & 0xFFFFFFFF)
            self.write(regs.ADDR_DATA_HIGH, int(word) >> 32)  # writes both, and goes on to the next address


def read_records(data: bytes, channels: int = CHANNELS) -> list:
    """For each channel its records in the order of the samples, the rest at the end of the packet as the last one. Empty without a satellite

    ValueError if a rest is missing: the block has refused its settings, or the packet is incomplete.
    """
    if len(data) % RECORD.itemsize or not data:
        raise ValueError("these are no whole records: the settings were wrong, or the packet is incomplete")
    records = np.frombuffer(data, RECORD)
    result = [records[records["channel"] == number] for number in range(channels)]
    if sum(map(len, result)) != len(records):
        raise ValueError("a record is from a channel that does not exist")
    for own in result:
        if len(own) and not (own["kind"][-1] == KIND_REST and (own["kind"][:-1] == KIND_RECORD).all()):
            raise ValueError("the records of a channel do not end with the rest of the packet")
    return result
