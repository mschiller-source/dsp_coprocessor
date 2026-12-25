# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The packet header: the blocks a packet goes through, the settings of each, and the capture metadata.

The same definition as ip/pkg_dsp_coproc/hdl/pkg_dsp_coproc_1_0.vhd, which is the place to look for
what each field means. docs/requirements.md explains it with an example.

This module must work on the board as well as in a simulation, so it does not import cocotb.
Time and frequency are encoded as in VITA 49.2; the packet as a whole is not VITA 49.2.
"""
import operator
from dataclasses import dataclass, field
from enum import IntEnum
from fractions import Fraction
from typing import NamedTuple, Optional

WORD_BYTES = 8
HEADER_MAGIC = 0xD5C0
HEADER_VERSION = 1
MAX_HOPS = 16
COMMON_WORDS = 8
MAX_HEADER_WORDS = (1 << 16) - 1

FREQUENCY_FRACTION_BITS = 20
GAIN_FRACTION_BITS = 16
UNITY_GAIN = 1 << GAIN_FRACTION_BITS

# So many samples always fit into the FIFOs between two blocks. The fewest do behind the second output of the NCO, if they come
# slowly: 38 in the block and 12 in the router.
BUFFERED_SAMPLES = 32


class Tsi(IntEnum):
    """What time_integer counts, with the codes of VITA 49.2."""
    NONE = 0
    UTC = 1
    GPS = 2
    OTHER = 3


class Tsf(IntEnum):
    """What time_fraction counts, with the codes of VITA 49.2."""
    NONE = 0
    SAMPLE_COUNT = 1
    PICOSECONDS = 2
    FREE_RUNNING = 3


class MemoryFormat(IntEnum):
    """Samples in memory: this many bits for I, and then for Q. samples_1_0 converts them.

    SC18 and SC24 are packed, without unused bits between samples. Every packet fills up its last 4 bytes with 0.
    """
    SC16 = 0
    SC32 = 1
    SC18 = 2
    SC24 = 3

    @property
    def sample_bits(self) -> int:
        """Bits of a complex sample"""
        return (32, 64, 36, 48)[self]

    def data_bytes(self, count: int) -> int:
        """Bytes in memory for this many samples"""
        return -(-count * self.sample_bits // 32) * 4


def hz_to_fixed(hertz) -> int:
    """A frequency as the header holds it. Give a Fraction or an int where a float is not exact."""
    return round(Fraction(hertz) * (1 << FREQUENCY_FRACTION_BITS))


def fixed_to_hz(value: int) -> float:
    return value / (1 << FREQUENCY_FRACTION_BITS)


def put_bits(name: str, value: int, low: int, width: int, signed: bool = False) -> int:
    """value in the bits low+width-1 to low of a word; an error if it does not fit"""
    value = operator.index(value)  # numpy integers are too narrow for what follows
    lowest, highest = (-(1 << (width - 1)), (1 << (width - 1)) - 1) if signed else (0, (1 << width) - 1)
    if not lowest <= value <= highest:
        raise ValueError(f"{name}={value} is not in the range {lowest} to {highest}")
    return (value & ((1 << width) - 1)) << low


def get_bits(word: int, low: int, width: int, signed: bool = False) -> int:
    value = (word >> low) & ((1 << width) - 1)
    return value - (1 << width) if signed and value >> (width - 1) else value


@dataclass
class Gain:
    """Gain control. A block that has it puts this word first in its settings."""
    in_shift: int = 0
    in_shift_2: int = 0
    out_shift: int = 0
    out_gain: int = UNITY_GAIN

    def to_word(self) -> int:
        return (put_bits("in_shift", self.in_shift, 0, 8, signed=True)
                | put_bits("in_shift_2", self.in_shift_2, 8, 8, signed=True)
                | put_bits("out_shift", self.out_shift, 16, 8, signed=True)
                | put_bits("out_gain", self.out_gain, 32, 18, signed=True))


class Destination(NamedTuple):
    """Where an output of a block goes: a position in the list of hops, and which input there"""
    hop: int
    second_input: bool = False

    def to_bits(self) -> int:
        return put_bits("hop", self.hop, 0, 4) | put_bits("second_input", int(self.second_input), 4, 1) | 1 << 5


def _destination(bits: int) -> Optional[Destination]:
    return Destination(get_bits(bits, 0, 4), bool(get_bits(bits, 4, 1))) if get_bits(bits, 5, 1) else None


@dataclass
class Hop:
    """One block on the route of a packet, its settings, and where its outputs go (None: nowhere)

    The settings are 64-bit words. How many there are and what they mean is up to each block.

    needs and ratio are not in the header. They tell check_route when a stream comes out of the block. The functions in
    blocks_1_0 fill them in. The defaults are for a block that gives a result for each sample, without waiting for the next one.
    """
    block_id: int
    settings: tuple = ()
    first_output: Optional[Destination] = None
    second_output: Optional[Destination] = None
    needs: int = field(default=0, compare=False, repr=False)  # samples that the block takes before it gives a result
    # Results for each sample. None: not known before, or some results are missing at the ends of a packet.
    ratio: Optional[Fraction] = field(default=Fraction(1), compare=False, repr=False)

    def to_word(self, settings_start: int) -> int:
        return (put_bits("block_id", self.block_id, 0, 8)
                | (self.first_output.to_bits() if self.first_output else 0) << 8
                | (self.second_output.to_bits() if self.second_output else 0) << 16
                | put_bits("settings_start", settings_start, 32, 16)
                | put_bits("settings_words", len(self.settings), 48, 16))


def connect_in_order(hops: list, two_outputs=()) -> list:
    """Connect each hop to the next one, the usual route.

    two_outputs has the numbers of the blocks with two outputs, such as the NCO and the coefficient
    memory. Both of their outputs go to the next hop, the second one to its second input.
    """
    for index, hop in enumerate(hops[:-1]):
        hop.first_output = Destination(index + 1)
        hop.second_output = Destination(index + 1, True) if hop.block_id in two_outputs else None
    return hops


@dataclass
class PacketHeader:
    hops: list = field(default_factory=list)
    memory_format: MemoryFormat = MemoryFormat.SC16                # samples from software
    # Samples to software. None: the same. This is decided here, so whoever changes memory_format later changes both.
    memory_format_out: Optional[MemoryFormat] = None
    source_is_beam: bool = False
    source_id: int = 0
    tag: int = 0
    tsi: Tsi = Tsi.NONE
    tsf: Tsf = Tsf.NONE
    time_integer: int = 0
    time_fraction: int = 0
    frequency: int = 0      # see hz_to_fixed
    sample_rate: int = 0    # see hz_to_fixed
    num_samples: int = 0
    entry: Destination = Destination(0)

    def __post_init__(self):
        if self.memory_format_out is None:
            self.memory_format_out = self.memory_format

    def check_route(self) -> None:
        """An error for a route the hardware cannot run"""
        if not 1 <= len(self.hops) <= MAX_HOPS:
            raise ValueError(f"a packet goes through 1 to {MAX_HOPS} blocks, not {len(self.hops)}")
        blocks = [hop.block_id for hop in self.hops]
        for block in blocks:
            if blocks.count(block) > 1:
                raise ValueError(f"block {block} is on the route more than once")
        if not 0 <= self.entry.hop < len(self.hops):
            raise ValueError(f"the packet enters at hop {self.entry.hop}, but there are {len(self.hops)}")
        taken = {self.entry}
        for index, hop in enumerate(self.hops):
            for destination in filter(None, (hop.first_output, hop.second_output)):
                if not index < destination.hop < len(self.hops):
                    raise ValueError(f"hop {index} goes to hop {destination.hop}, which is not a later one")
                if destination in taken:
                    raise ValueError(f"two streams go to the same input: {destination}")
                taken.add(destination)
        self._check_that_streams_meet()

    def _check_that_streams_meet(self) -> None:
        """An error if two streams that part meet again, but one of them is held back too long

        Then the other one fills up the buffers on its way and stops the block where they part. So the one that is held
        back never gets the samples it needs, and only a reset of the hardware ends this. It is the same with two packets that
        meet in two blocks.
        """
        # Blocks with a connection between them are in one group, first each block is alone. For each block: the samples that
        # come to it for each one at the first block of the group, and how many samples of that one they are late.
        groups = [{index: (Fraction(1), Fraction(0))} for index in range(len(self.hops))]
        ways = [(index, output.hop) for index, hop in enumerate(self.hops) for output in (hop.first_output, hop.second_output) if output]
        # First those where the numbers are known. The others can only connect groups that have no connection yet.
        for index, later in sorted(ways, key=lambda way: self.hops[way[0]].ratio is None):
            hop = self.hops[index]
            before, behind = (next(group for group in groups if number in group) for number in (index, later))
            rate, late = before[index]
            if hop.ratio is not None:
                late += hop.needs / rate
                rate *= hop.ratio
            other_rate, other_late = behind[later]
            if before is not behind:
                scale = rate / other_rate
                before.update({number: (scale * its_rate, late + (its_late - other_late) / scale)
                               for number, (its_rate, its_late) in behind.items()})
                groups.remove(behind)
            elif hop.ratio is None or rate != other_rate or abs(late - other_late) * rate > BUFFERED_SAMPLES:
                waiting = [str(hop.block_id) for hop in self.hops if hop.needs or hop.ratio is None]
                raise ValueError("this route can hang: two streams part and meet again, but one of them comes much later or has another "
                                 f"number of samples. These blocks can do that: {', '.join(waiting)}")

    def to_words(self, multiple: int = 1) -> list:
        """The header words. Unused ones at the end make their number a multiple of this."""
        self.check_route()
        hop_words = []
        settings = []
        for hop in self.hops:
            hop_words.append(hop.to_word(COMMON_WORDS + len(self.hops) + len(settings) if hop.settings else 0))
            settings += [put_bits("settings", word, 0, 64) for word in hop.settings]
        settings += [0] * (-(COMMON_WORDS + len(hop_words) + len(settings)) % multiple)
        common = [0] * COMMON_WORDS
        header_words = len(common) + len(hop_words) + len(settings)
        common[0] = (HEADER_MAGIC
                     | put_bits("version", HEADER_VERSION, 16, 8)
                     | put_bits("num_hops", len(self.hops), 24, 8)
                     | put_bits("header_words", header_words, 32, 16)
                     | put_bits("memory_format", int(self.memory_format), 48, 2)
                     | put_bits("tsi", int(self.tsi), 50, 2)
                     | put_bits("tsf", int(self.tsf), 52, 2)
                     | put_bits("memory_format_out", int(self.memory_format_out), 54, 2)
                     | put_bits("entry_hop", self.entry.hop, 56, 4)
                     | put_bits("entry_second", int(self.entry.second_input), 60, 1)
                     | put_bits("source_is_beam", int(self.source_is_beam), 61, 1))
        common[1] = put_bits("tag", self.tag, 0, 32) | put_bits("time_integer", self.time_integer, 32, 32)
        common[2] = put_bits("time_fraction", self.time_fraction, 0, 64)
        common[3] = put_bits("frequency", self.frequency, 0, 64, signed=True)
        common[4] = put_bits("sample_rate", self.sample_rate, 0, 64, signed=True)
        common[5] = put_bits("num_samples", self.num_samples, 0, 64)
        common[6] = put_bits("source_id", self.source_id, 0, 16)
        return common + hop_words + settings

    @classmethod
    def from_words(cls, words) -> "PacketHeader":
        """The header at the start of words. Samples may follow it."""
        first = words[0]
        if get_bits(first, 0, 16) != HEADER_MAGIC or get_bits(first, 16, 8) != HEADER_VERSION:
            raise ValueError(f"not a version {HEADER_VERSION} packet header: first word is {first:#018x}")
        num_hops = get_bits(first, 24, 8)
        header_words = get_bits(first, 32, 16)
        if not 1 <= num_hops <= MAX_HOPS or not COMMON_WORDS + num_hops <= header_words <= len(words):
            raise ValueError(f"header of {header_words} words with {num_hops} hops, in {len(words)} words of data")
        hops = []
        for word in words[COMMON_WORDS:COMMON_WORDS + num_hops]:
            start, count = get_bits(word, 32, 16), get_bits(word, 48, 16)
            if count and not COMMON_WORDS + num_hops <= start <= header_words - count:
                raise ValueError(f"settings of block {get_bits(word, 0, 8)} are not inside the header")
            hops.append(Hop(block_id=get_bits(word, 0, 8),
                            settings=tuple(words[start:start + count]),
                            first_output=_destination(get_bits(word, 8, 6)),
                            second_output=_destination(get_bits(word, 16, 6))))
        return cls(hops=hops,
                   memory_format=MemoryFormat(get_bits(first, 48, 2)),
                   memory_format_out=MemoryFormat(get_bits(first, 54, 2)),
                   source_is_beam=bool(get_bits(first, 61, 1)),
                   source_id=get_bits(words[6], 0, 16),
                   tag=get_bits(words[1], 0, 32),
                   tsi=Tsi(get_bits(first, 50, 2)),
                   tsf=Tsf(get_bits(first, 52, 2)),
                   time_integer=get_bits(words[1], 32, 32),
                   time_fraction=words[2],
                   frequency=get_bits(words[3], 0, 64, signed=True),
                   sample_rate=get_bits(words[4], 0, 64, signed=True),
                   num_samples=words[5],
                   entry=Destination(get_bits(first, 56, 4), bool(get_bits(first, 60, 1))))

    def to_bytes(self, align: int = WORD_BYTES) -> bytes:
        """The header as it is in memory in front of the samples, for a DMA buffer

        With align=16 it gets an unused word at its end if needed, so that it can have a buffer of its own.
        """
        return b"".join(word.to_bytes(WORD_BYTES, "little") for word in self.to_words(align // WORD_BYTES))

    @staticmethod
    def length_of(data: bytes) -> Optional[int]:
        """Bytes of the header at the start of data, or None if there is too little of it to tell"""
        if len(data) < WORD_BYTES:
            return None
        return get_bits(int.from_bytes(data[:WORD_BYTES], "little"), 32, 16) * WORD_BYTES

    @classmethod
    def from_bytes(cls, data: bytes) -> "PacketHeader":
        """The header at the start of a DMA buffer"""
        end = min(len(data) // WORD_BYTES, MAX_HEADER_WORDS) * WORD_BYTES
        return cls.from_words([int.from_bytes(data[at:at + WORD_BYTES], "little")
                               for at in range(0, end, WORD_BYTES)])
