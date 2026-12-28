# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The processing blocks of ip/dsp_coproc: their numbers, their settings, and what software loads into them

    memory = CoeffMemory(hardware)
    memory.load(0, *quantize(reference))
    hops = route(coeff_memory_hop(0, 8192), complex_mult_hop(), to_software_hop(0))
    channel.send(PacketHeader(hops=hops).to_bytes() + samples)
"""
import math
import operator
from dataclasses import dataclass, replace
from fractions import Fraction
from typing import Optional

from dsp_coproc_python.packet_1_0 import Gain, Hop, connect_in_order, get_bits, put_bits
from dsp_coproc_python.registers import pkt_coeff_memory_regs_1_0 as regs
from dsp_coproc_python.registers import pkt_fir_regs_1_0 as fir_regs
from dsp_coproc_python.sgdma_1_0 import Hardware

# Numbers 0 to 7 are the DMA channels to software
COEFF_MEMORY = 8
COMPLEX_MULT_0 = 9
FFT_0 = 10
FFT_1 = 11
NCO = 12
FIR = 13
CFAR = 14
RESAMPLER = 15
COMPLEX_MULT_1 = 16
TRACKER = 17  # its settings are in tracker_1_0
TWO_OUTPUTS = (COEFF_MEMORY, NCO)

COEFF_MEMORY_WINDOW = 0x1000
FIR_WINDOW = 0x2000
TRACKER_WINDOW = 0x3000


def exact(value) -> Fraction:
    """The number as a Fraction. Integers of numpy become those of Python, which do not overflow."""
    return Fraction(value.item() if hasattr(value, "item") else value)


def to_software_hop(channel: int) -> Hop:
    return Hop(channel)


def coeff_memory_hop(coeff_set: int, block_length: int, gain: Gain = Gain(), block_id: int = COEFF_MEMORY, delay: int = 0) -> Hop:
    """Coefficients 0 to block_length-1 of a set, again and again. The gain is for the coefficients.

    delay is only for Flow, the block does not use it: by how many samples the filter is late whose spectrum these
    coefficients are. For the reference of a correlator that is its length - 1.
    """
    return Hop(block_id, settings=(gain.to_word(),
                                   put_bits("coeff_set", coeff_set, 0, 16)
                                   | put_bits("delay", delay, 16, 16)
                                   | put_bits("block_length", block_length, 32, 16)))


def complex_mult_hop(gain: Gain = Gain(), block_id: int = COMPLEX_MULT_0) -> Hop:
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

    @classmethod
    def from_words(cls, words) -> "Fft":
        """The opposite of to_words"""
        first, shifts = words
        size_log2 = get_bits(first, 0, 8)
        return cls(size_log2, bool(get_bits(first, 8, 1)),
                   tuple(get_bits(shifts, 2 * stage, 2) for stage in reversed(range(size_log2))),
                   bool(get_bits(first, 9, 1)), bool(get_bits(first, 10, 1)), get_bits(first, 16, 16), get_bits(first, 32, 16),
                   get_bits(first, 48, 16))


def fft_hop(fft: Fft, gain: Gain = Gain(), block_id: int = FFT_0) -> Hop:
    new, sent = fft.size - fft.overlap, fft.output_count
    return Hop(block_id, settings=(gain.to_word(), *fft.to_words()), needs=new,
               ratio=Fraction(sent, new) if sent > 0 and new > 0 else None)


TURN = 1 << 48  # a full turn of the phase of the NCO


@dataclass
class Nco:
    """What the NCO makes for a packet: exp(2j * pi * phase / TURN) for each sample

    Sample n has the phase start_phase + n * phase_step + n * (n - 1) / 2 * step_growth. All of them are
    taken modulo TURN, so they can be negative.
    """
    phase_step: int = 0
    start_phase: int = 0
    step_growth: int = 0  # for a chirp
    # 0: none. n: a random number of n bits is added to the phase of each sample, which turns spurs into
    # noise. 29 is a good value: it helps where spurs are largest, and adds only 1 dB of noise.
    dither: int = 0
    seed: int = 0         # of the random numbers, 32 bits

    @classmethod
    def tuned(cls, frequency, sample_rate, start_phase=0, chirp_rate=0, **others) -> "Nco":
        """From Hz, turns, and Hz per second. Give a Fraction or an int where a float is not exact."""
        rate = exact(sample_rate)
        return cls(round(exact(frequency) / rate * TURN), round(exact(start_phase) * TURN),
                   round(exact(chirp_rate) / rate ** 2 * TURN), **others)

    def after(self, count: int, **others) -> "Nco":
        """For the next packet, to go on where one with this many samples ends. Give it another seed too."""
        count = operator.index(count)  # the numbers get too large for the integers of numpy
        return replace(self, start_phase=(self.start_phase + count * self.phase_step
                                          + count * (count - 1) // 2 * self.step_growth) % TURN,
                       phase_step=(self.phase_step + count * self.step_growth) % TURN, **others)

    def to_words(self) -> tuple:
        return (self.phase_step % TURN, self.start_phase % TURN, self.step_growth % TURN,
                put_bits("dither", self.dither, 0, 6) | put_bits("seed", self.seed, 32, 32))

    @classmethod
    def from_words(cls, words) -> "Nco":
        """The opposite of to_words"""
        phase_step, start_phase, step_growth, noise = words
        return cls(phase_step, start_phase, step_growth, get_bits(noise, 0, 6), get_bits(noise, 32, 32))


def nco_hop(nco: Nco, gain: Gain = Gain(), block_id: int = NCO) -> Hop:
    """The gain is for the output of the oscillator"""
    return Hop(block_id, settings=(gain.to_word(), *nco.to_words()))


def fir_hop(coeff_set: int, gain_i: Gain = Gain(), gain_q: Optional[Gain] = None, block_id: int = FIR, decimation: int = 0,
            num_dsps: int = 0) -> Hop:
    """The coefficients and the decimation are those that the set was loaded with. gain_q None: as for I.

    decimation and num_dsps are only for Flow. The block does not use them, but writes the right numbers over them: the
    decimation of the set, or 0 if it was not loaded, and its number of DSPs. So they are right in the header that comes back
    with the results. Give them here to use Flow before the packet is sent.
    """
    return Hop(block_id, settings=(gain_i.to_word(), (gain_i if gain_q is None else gain_q).to_word(),
                                   put_bits("coeff_set", coeff_set, 0, 16)
                                   | put_bits("decimation", decimation, 16, 8)
                                   | put_bits("num_dsps", num_dsps, 32, 16)), ratio=None)


ONE_SAMPLE = 1 << 56  # in the positions of the resampler


@dataclass
class Resampler:
    """What the resampler needs for a packet. Positions and steps are in input samples, times ONE_SAMPLE.

    Result m of a packet is the signal at the position 17 + start + m * step, where 0 is the first sample of the
    packet. It needs the samples from 17 before that position to 18 behind it.

    A long signal goes in packets that overlap by OVERLAP samples. Then their results are those of one long packet:

        resampler = Resampler.between(30.72e6, 20.46e6)
        for first in range(0, len(signal) - OVERLAP, new):
            packet = signal[first:first + new + OVERLAP], with the settings resampler.after(first)

    The number of results changes from packet to packet. For packets with the same number of results:

        for number in range(0, resampler.count(len(signal)) - results + 1, results):
            first, samples, settings = resampler.part(number, results)
            packet = signal[first:first + samples], with these settings
    """
    step: int          # at least ONE_SAMPLE / 2: the sample rate can get up to twice as high
    start: int = 0
    results: int = 0   # a packet gets exactly this many, and the error flag if it is too short for them. 0: all there are

    BEFORE = 17     # samples that a result needs before its position, and behind it
    BEHIND = 18
    OVERLAP = BEFORE + BEHIND

    @classmethod
    def between(cls, input_rate, output_rate, start=0) -> "Resampler":
        """From two sample rates, and a start in samples. Give a Fraction or an int where a float is not exact.

        The step is rounded to 2**-56 samples. After an hour at 450 MHz that adds up to less than 1/80000 of a sample.
        """
        step = round(exact(input_rate) / exact(output_rate) * ONE_SAMPLE)
        # 125e6 / 3 is not exact, and means the same rate as a third of 125 MHz
        if 0 < ONE_SAMPLE - step < ONE_SAMPLE >> 50:
            step = ONE_SAMPLE
        return cls(step, round(exact(start) * ONE_SAMPLE))

    def after(self, count: int) -> "Resampler":
        """For a packet that starts this many samples later in the signal: its results are at the same positions"""
        count = operator.index(count) * ONE_SAMPLE
        skipped = max(0, -(-(count - self.start) // self.step))  # results that come before the first one of that packet
        return replace(self, start=self.start + skipped * self.step - count)

    def count(self, samples: int) -> int:
        """The number of results of a packet with this many samples. The block drops results that need others."""
        room = (operator.index(samples) - self.OVERLAP) * ONE_SAMPLE - self.start
        count = max(0, -(-room // self.step))
        return min(count, self.results) if self.results else count

    def is_short(self, samples: int) -> bool:
        """A packet with this many samples gets the error flag"""
        return self.count(samples) < max(1, self.results)

    def samples(self, results: int) -> int:
        """The fewest samples that a packet needs for this many results"""
        return (self.start + (operator.index(results) - 1) * self.step) // ONE_SAMPLE + self.OVERLAP + 1

    def part(self, first: int, results: int, multiple: int = 1) -> tuple:
        """(first sample, number of samples, settings) of a packet with these results of a long signal, and no others

        first: number of the first result in the signal. The packet starts at a multiple of this many samples, up to 255.
        """
        first, results = operator.index(first), operator.index(results)
        position = self.start + first * self.step
        sample = position // ONE_SAMPLE // multiple * multiple
        settings = replace(self, start=position - sample * ONE_SAMPLE, results=results)
        return sample, settings.samples(results), settings

    def input_time(self, number):
        """The position in the packet, in samples, that result number of the output belongs to. Also for an array."""
        return self.BEFORE + self.start / ONE_SAMPLE + number * (self.step / ONE_SAMPLE)

    def to_words(self) -> tuple:
        if self.step < ONE_SAMPLE // 2:
            raise ValueError("the resampler can make the sample rate at most twice as high")
        return put_bits("step", self.step, 0, 64), put_bits("start", self.start, 0, 64), put_bits("results", self.results, 0, 32)

    @classmethod
    def from_words(cls, words) -> "Resampler":
        """The opposite of to_words"""
        return cls(*words)


def resampler_hop(resampler: Resampler, gain: Gain = Gain(), block_id: int = RESAMPLER) -> Hop:
    return Hop(block_id, settings=(gain.to_word(), *resampler.to_words()), ratio=None)


# The CFAR detector sees the upper 27 bits of a sample. Its levels are relative to an amplitude of 1 there.
CFAR_FULL_SCALE_DB = 20 * math.log10(1 << 26)
CFAR_SHIFT_DB = 20 * math.log10(2)  # for each step of the input shift


@dataclass
class Cfar:
    """What the CFAR detector looks for in a packet

    A sample is a crossing if its power is more than alpha times the mean power of the averaging cells: the
    given numbers of samples before (earlier) and after it, without the guard cells next to it. At the ends of
    a packet only the cells that exist are averaged.

    Crossings close to each other are one group, and only the highest one of a group is a detection. A group
    ends when there is no crossing for more than distance samples.
    """
    alpha: float                    # see alpha_for
    cells_before: int = 16          # 0 to 256
    cells_after: int = 16
    guard_before: int = 2           # 0 to 8
    guard_after: int = 2
    # Samples with fewer averaging cells than this are not tested. None: one whole side is enough.
    fewest_cells: Optional[int] = None
    # Weaker samples are no detections, in dB of full scale at the input of the detector. A correlator fills up its
    # last frame with zeros. Behind them there is only rounding noise, which is not like noise at all.
    smallest: float = -math.inf
    distance: int = 2               # 0: every crossing is a detection
    longest: int = 0                # a group ends after this many samples. 0: no limit
    # False: counts distance from the highest crossing of the group so far, not from the latest one. This can tell
    # targets closer to each other apart, but a pulse that falls slowly can give more than one detection, and a weak
    # target just before a strong one is lost more easily than one behind it.
    chain: bool = True

    @staticmethod
    def alpha_for(false_alarms: float, cells: int) -> float:
        """For this probability of a crossing per sample of noise, with this many averaging cells in all

        It is exact for white noise and with all averaging cells. Behind a filter or a correlator with a window
        neighbours are similar, and there are more: for 1e-4, 2 + 2 guard cells and 64 to 16 averaging cells 2 to 5
        times as many behind a correlator with a Hamming window for a pulse over 0.8 of the sample rate, and 3 to 7 times
        for one over 0.4. There are also more at the ends of a packet, where fewer cells are averaged.
        """
        return cells * math.expm1(-math.log(false_alarms) / cells)

    @property
    def alpha_steps(self) -> int:
        """alpha as the hardware gets it, in 1/256 dB"""
        return round(2560 * math.log10(self.alpha))

    @property
    def fewest(self) -> int:
        """Averaging cells that a sample must have to be tested"""
        if self.fewest_cells is None:
            return min(self.cells_before or self.cells_after, self.cells_after or self.cells_before)
        return self.fewest_cells

    def smallest_steps(self, in_shift: int = 0) -> int:
        """smallest as the hardware gets it, in 1/256 dB above an amplitude of 1 in the 27 bits of the detector"""
        return max(0, round(256 * (max(self.smallest, -1000) + CFAR_FULL_SCALE_DB - in_shift * CFAR_SHIFT_DB)))

    def to_words(self, in_shift: int = 0) -> tuple:
        cells = self.cells_before + self.cells_after
        for name, value, limit in (("cells_before", self.cells_before, 256), ("cells_after", self.cells_after, 256),
                                   ("guard_before", self.guard_before, 8), ("guard_after", self.guard_after, 8)):
            if not 0 <= value <= limit:
                raise ValueError(f"{name} is 0 to {limit}, not {value}")
        if not 1 <= self.fewest <= cells:
            raise ValueError(f"a test needs 1 to {cells} averaging cells, not {self.fewest}")
        return (put_bits("cells_before", self.cells_before, 0, 16)
                | put_bits("cells_after", self.cells_after, 16, 16)
                | put_bits("guard_before", self.guard_before, 32, 8)
                | put_bits("guard_after", self.guard_after, 40, 8)
                | put_bits("fewest_cells", self.fewest, 48, 16),
                put_bits("alpha in 1/256 dB", self.alpha_steps, 0, 16)
                | put_bits("smallest in 1/256 dB", self.smallest_steps(in_shift), 16, 16),
                put_bits("distance", self.distance, 0, 16)
                | put_bits("longest", self.longest, 16, 16)
                | put_bits("chain", int(self.chain), 32, 1))


def cfar_hop(cfar: Cfar, gain: Gain = Gain(), block_id: int = CFAR) -> Hop:
    """Only the input shift of the gain is used. What comes back is read with detections_1_0."""
    return Hop(block_id, settings=(gain.to_word(), *cfar.to_words(gain.in_shift)), ratio=None)


def route(*hops) -> list:
    """The hops one after the other. Both outputs of a block that has two go to the next one."""
    return connect_in_order(list(hops), two_outputs=TWO_OUTPUTS)


class RegisterWindow:
    """The registers of a block"""

    def __init__(self, hardware: Hardware, window: int):
        self.hardware = hardware
        self.window = window

    def read(self, register: int) -> int:
        return self.hardware.read_register(self.window + register)

    def write(self, register: int, value: int) -> None:
        self.hardware.write_register(self.window + register, value)


class CoeffMemory(RegisterWindow):
    """Loads the coefficient memory"""

    def __init__(self, hardware: Hardware, window: int = COEFF_MEMORY_WINDOW):
        super().__init__(hardware, window)
        info = self.read(regs.ADDR_INFO)
        self.num_sets = (info & regs.INFO_NUM_SETS) >> regs.INFO_NUM_SETS_OFFSET
        self.set_size = (info & regs.INFO_SET_SIZE) >> regs.INFO_SET_SIZE_OFFSET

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


class FirFilter(RegisterWindow):
    """Loads the coefficient sets of the FIR

    A set is for one decimation, and has 2 * num_dsps * decimation taps. The second half of them is the
    mirror image of the first half, so only that is loaded: from the outermost coefficient to the middle.
    """

    def __init__(self, hardware: Hardware, window: int = FIR_WINDOW):
        super().__init__(hardware, window)
        info = self.read(fir_regs.ADDR_INFO)
        self.num_dsps = (info & fir_regs.INFO_NUM_DSPS) >> fir_regs.INFO_NUM_DSPS_OFFSET
        self.num_sets = (info & fir_regs.INFO_NUM_SETS) >> fir_regs.INFO_NUM_SETS_OFFSET
        self.max_decimation = (info & fir_regs.INFO_MAX_DECIMATION) >> fir_regs.INFO_MAX_DECIMATION_OFFSET

    @property
    def active_set(self):
        """The set that a packet is using now, or None"""
        status = self.read(fir_regs.ADDR_STATUS)
        return (status & fir_regs.STATUS_SET) >> fir_regs.STATUS_SET_OFFSET if status & fir_regs.STATUS_ACTIVE else None

    @property
    def loaded_sets(self) -> list:
        """The sets that packets can use"""
        loaded = (self.read(fir_regs.ADDR_STATUS) & fir_regs.STATUS_LOADED) >> fir_regs.STATUS_LOADED_OFFSET
        return [number for number in range(self.num_sets) if loaded >> number & 1]

    @property
    def refused(self) -> int:
        """Writes that had no effect, modulo 65536"""
        return self.read(fir_regs.ADDR_REFUSED)

    def load(self, coeff_set: int, decimation: int, half, shift: int = 0) -> None:
        """Writes the first half of the coefficients, 18 bits each. An error if a packet is using the set.

        shift is for coefficients that are 2**shift times as large as the filter should have them.
        """
        if not 0 <= coeff_set < self.num_sets:
            raise ValueError(f"there is no coefficient set {coeff_set}")
        if not 1 <= decimation <= self.max_decimation:
            raise ValueError(f"the decimation is 1 to {self.max_decimation}, not {decimation}")
        if len(half) != self.num_dsps * decimation:
            raise ValueError(f"half of the coefficients for a decimation of {decimation} are "
                             f"{self.num_dsps * decimation}, not {len(half)}")
        if not 0 <= shift <= 15:
            raise ValueError(f"the shift is 0 to 15, not {shift}")
        words = [put_bits("coefficient", operator.index(value), 0, fir_regs.COEFFICIENT_VALUE_WIDTH, signed=True)
                 | coeff_set << fir_regs.COEFFICIENT_SET_OFFSET for value in half]
        refused = self.refused
        self.write(fir_regs.ADDR_SETUP, put_bits("coeff_set", coeff_set, fir_regs.SETUP_SET_OFFSET, fir_regs.SETUP_SET_WIDTH)
                   | put_bits("decimation", decimation, fir_regs.SETUP_DECIMATION_OFFSET, fir_regs.SETUP_DECIMATION_WIDTH)
                   | put_bits("shift", shift, fir_regs.SETUP_SHIFT_OFFSET, fir_regs.SETUP_SHIFT_WIDTH))
        for word in words:
            self.write(fir_regs.ADDR_COEFFICIENT, word)
        if self.refused != refused or coeff_set not in self.loaded_sets:
            raise RuntimeError(f"set {coeff_set} was not loaded: a packet is using it, or another program loads a set")
