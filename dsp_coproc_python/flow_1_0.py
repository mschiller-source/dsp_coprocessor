# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The sample rate, the time and the frequency of what comes out of a route

No block changes the common words of the header, so with the results it still has the sample rate, the time and the
frequency of the samples that went in. This works out those of the results:

    flow = Flow(received.header)
    flow.output.sample_rate       # Hz
    flow.output.first_time        # seconds from the first sample of the packet to the time that the first result belongs to
    flow.output.seconds(numbers)  # the same for any results, also for the sample numbers of detections
    flow.output.timestamp(number) # seconds and picoseconds on the clock of the header
    flow.output.center_frequency  # what is at 0 Hz in the results
    flow.output.count             # how many results there are

All it needs is in the settings of the blocks. Some of these are only there for this: the FIR writes the decimation that it
had into the header as it goes by, and the driver of the correlator puts the length of its reference there. The drivers fill in
the decimation as well, so the header of a packet that has not been sent does too.

The time of a result is that of the signal in it, without the delays of the filters. When the result comes out of the
hardware is something else, and depends on how busy it is.

This module must work on the board as well as in a simulation, so it does not import cocotb.
"""
import operator
from dataclasses import dataclass, field, replace
from fractions import Fraction
from typing import NamedTuple, Optional

import numpy as np

from dsp_coproc_python.blocks_1_0 import (CFAR, COEFF_MEMORY, COMPLEX_MULT_0, COMPLEX_MULT_1, FFT_0, FFT_1, FIR, NCO, ONE_SAMPLE,
                                          RESAMPLER, TRACKER, TURN, Fft, Nco, Resampler)
from dsp_coproc_python.packet_1_0 import FREQUENCY_FRACTION_BITS, Destination, PacketHeader, Tsf, Tsi, get_bits

PICOSECONDS = 10 ** 12
SOFTWARE_CHANNELS = range(8)
NUMBERS = ("time_integer", "time_fraction", "frequency", "sample_rate", "num_samples")  # of the header, used here


def _integers(number) -> np.ndarray:
    """Sample numbers with a sign: those of numpy without one have no result below 0"""
    return np.asarray(number).astype(np.int64)


@dataclass(frozen=True)
class _Stream:
    header: PacketHeader = field(repr=False)
    first: Fraction      # position of the first sample, or frame: in samples at the input of the route, from the first one of the packet
    step: Fraction       # input samples from one sample to the next one
    count: Optional[int]  # samples in the stream, None if the length of the packet is not known
    # What the oscillators on the way have added to the frequency, in turns for each input sample. None: it is not constant.
    mixed: Optional[Fraction] = Fraction(0)

    @property
    def _input_rate(self) -> Fraction:
        if self.header.sample_rate <= 0:
            raise ValueError("the header has no sample rate")
        return Fraction(self.header.sample_rate, 1 << FREQUENCY_FRACTION_BITS)

    @property
    def center_frequency(self) -> Optional[float]:
        """What is at 0 Hz in this stream, in Hz: the frequency in the header, moved by the oscillators. None with a chirp."""
        if self.mixed is None:
            return None
        return float(Fraction(self.header.frequency, 1 << FREQUENCY_FRACTION_BITS) - self.mixed * self._input_rate)

    @property
    def first_time(self) -> float:
        """Time of the first sample in seconds, from the first sample of the packet"""
        return float(self.first / self._input_rate)

    def input_time(self, number):
        """The position at the input of the route, in samples of the packet, that this sample belongs to. Also for an array."""
        raise NotImplementedError

    def seconds(self, number):
        """Time of a sample in seconds, from the first sample of the packet. Also for an array."""
        return self.input_time(number) / float(self._input_rate)

    def _position(self, number: int) -> Fraction:
        raise NotImplementedError

    def timestamp(self, number: int = 0) -> tuple:
        """Whole seconds and picoseconds of a sample, on the clock of the header. Exact, where a float has too few digits."""
        header = self.header
        if header.tsi == Tsi.NONE or header.tsf not in (Tsf.PICOSECONDS, Tsf.SAMPLE_COUNT):
            raise ValueError(f"the time in the header has no seconds with a known fraction: {header.tsi!r}, {header.tsf!r}")
        fraction = (Fraction(header.time_fraction, PICOSECONDS) if header.tsf == Tsf.PICOSECONDS
                    else header.time_fraction / self._input_rate)
        time = header.time_integer + fraction + self._position(operator.index(number)) / self._input_rate
        return divmod(round(time * PICOSECONDS), PICOSECONDS)


@dataclass(frozen=True)
class Samples(_Stream):
    """Samples with the same time between them"""

    @property
    def sample_rate(self) -> float:
        """In Hz"""
        return float(self._input_rate / self.step)

    def _position(self, number: int) -> Fraction:
        return self.first + number * self.step

    def input_time(self, number):
        return float(self.first) + _integers(number) * float(self.step)


@dataclass(frozen=True)
class Spectrum(_Stream):
    """What a forward FFT makes: frame after frame, each with the same frequencies

    The time of a value is that of the first sample in its frame. The first frame starts before the packet if
    frames overlap, because it has zeros there.
    """
    fft: Fft = None
    frames: Optional[int] = None

    @property
    def frame_step(self) -> int:
        """Samples from the start of a frame to that of the next one, at the input of the FFT"""
        return self.fft.size - self.fft.overlap

    @property
    def frame_rate(self) -> float:
        """Frames in a second"""
        return float(self._input_rate / self.step / self.frame_step)

    @property
    def bin_width(self) -> float:
        """Hz from one frequency to the next one"""
        return float(self._input_rate / self.step / self.fft.size)

    def _position(self, number: int) -> Fraction:
        return self.first + number // self.fft.output_count * self.frame_step * self.step

    def input_time(self, number):
        return float(self.first) + _integers(number) // self.fft.output_count * float(self.frame_step * self.step)

    def frequency(self, number):
        """In Hz, from -1/2 to 1/2 of the sample rate around center_frequency. Also for an array."""
        if self.mixed is None:
            raise ValueError("there is no center frequency: the samples come from a chirp, or from two signals")
        half = self.fft.size // 2
        index = self.fft.first + _integers(number) % self.fft.output_count
        if not self.fft.output_centered:
            index = (index + half) % self.fft.size
        return self.center_frequency + (index - half) * self.bin_width


class _Factor(NamedTuple):
    """What the second output of a block has: something for a multiplier"""
    oscillator: Optional[Nco] = None
    delay: int = 0  # of the filter, if these are coefficients


class Flow:
    """The streams on the route of a packet

    samples: length of the packet. None: num_samples of the header, if it is there. Only for the counts.

    Two packets from software can meet in a multiplier. They have to belong to the same times, and this can only check
    it if both come from the same packet.
    """

    def __init__(self, header: PacketHeader, samples: Optional[int] = None):
        header.check_route()
        # Fractions of numpy integers overflow
        self.header = header = replace(header, **{name: operator.index(getattr(header, name)) for name in NUMBERS})
        self.inputs = {}   # what comes to the first input of each block, by its number: Samples or Spectrum
        count = (header.num_samples or None) if samples is None else operator.index(samples)
        waiting = {header.entry: (Samples(header, Fraction(0), Fraction(1), count), None)}
        for index, hop in enumerate(header.hops):
            first, second = waiting.get(Destination(index)), waiting.get(Destination(index, True))
            if first is None and second is None:
                continue  # this block is only for the other one of two packets that meet
            if first is None and hop.block_id not in (COMPLEX_MULT_0, COMPLEX_MULT_1):
                raise ValueError(f"nothing comes to the first input of block {hop.block_id}")
            self.inputs[hop.block_id] = (first or second)[0]
            outputs = self._block(hop, first, second)
            for destination, output in zip((hop.first_output, hop.second_output), outputs):
                if destination is not None:
                    waiting[destination] = output

    @property
    def outputs(self) -> dict:
        """What comes back to software, by the DMA channel"""
        return {block: stream for block, stream in self.inputs.items() if block in SOFTWARE_CHANNELS}

    @property
    def output(self):
        """What comes back to software. Behind a CFAR detector: the samples that the numbers in its detections count.

        The same behind the tracking block, for the ends of its records."""
        if len(self.outputs) != 1:
            raise ValueError(f"the route has {len(self.outputs)} ends: use outputs")
        return next(iter(self.outputs.values()))

    def _block(self, hop, first: Optional[tuple], second: Optional[tuple]) -> tuple:
        """What comes out of a block at both of its outputs"""
        block, settings = hop.block_id, hop.settings
        if block in SOFTWARE_CHANNELS:
            return ()
        if block in (COMPLEX_MULT_0, COMPLEX_MULT_1):
            if first is None or second is None:  # another packet comes to the other input
                return ((replace((first or second)[0], mixed=None), None),)
            return ((self._multiply(first, second), None),)
        stream, factor = first
        if block == NCO:
            return first, (stream, _Factor(oscillator=Nco.from_words(settings[1:])))
        if block == COEFF_MEMORY:
            return first, (stream, _Factor(delay=get_bits(settings[1], 16, 16)))
        if block in (CFAR, TRACKER):  # their results have the numbers of samples at their input
            return (first,)
        if block in (FFT_0, FFT_1):
            fft = Fft.from_words(settings[1:])
            return ((self._inverse(stream, fft) if fft.inverse else self._forward(stream, fft), factor),)
        if block not in (FIR, RESAMPLER):
            raise ValueError(f"block {block} is unknown")
        if not isinstance(stream, Samples):
            raise ValueError(f"block {block} gets a spectrum, and not samples in the order of time")
        return ((self._fir(stream, get_bits(settings[2], 16, 8), get_bits(settings[2], 32, 16)) if block == FIR
                 else self._resample(stream, Resampler.from_words(settings[1:])), factor),)

    @staticmethod
    def _multiply(first: tuple, second: tuple):
        """Samples or a spectrum times an oscillator, coefficients, or another stream"""
        (stream, factor), (other, other_factor) = first, second
        if factor is not None:  # a product does not depend on the order
            (stream, factor), (other, other_factor) = second, first
        if type(stream) is not type(other) or (stream.first, stream.step) != (other.first, other.step):
            raise ValueError("the streams that a multiplier gets do not belong to the same times")
        if factor is not None or other_factor is None:
            return replace(stream, mixed=None)  # neither of them is the signal alone
        nco, delay = other_factor
        if isinstance(stream, Spectrum):
            if nco is not None:
                raise ValueError("a spectrum times an oscillator has no time")
            return replace(stream, first=stream.first - delay * stream.step)
        if nco is None or stream.mixed is None:  # a window
            return stream
        if nco.step_growth % TURN:
            return replace(stream, mixed=None)
        turns = nco.phase_step % TURN
        return replace(stream, mixed=stream.mixed + Fraction(turns - TURN if turns >= TURN // 2 else turns, TURN) / stream.step)

    @staticmethod
    def _fir(stream: Samples, decimation: int, num_dsps: int) -> Samples:
        if not decimation or not num_dsps:
            raise ValueError("the header has no decimation for the FIR. In one that was not sent fir_hop has to have it. In one that "
                             "came back the coefficient set was not loaded.")
        # It drops 2 * num_dsps results. The delay of the filter is half of its length, always between two samples.
        first = (num_dsps + 1) * decimation - Fraction(1, 2)
        return replace(stream, first=stream.first + first * stream.step, step=stream.step * decimation,
                       count=None if stream.count is None else max(0, stream.count // decimation - 2 * num_dsps))

    @staticmethod
    def _resample(stream: Samples, resampler: Resampler) -> Samples:
        first = resampler.BEFORE + Fraction(resampler.start, ONE_SAMPLE)
        return replace(stream, first=stream.first + first * stream.step, step=stream.step * Fraction(resampler.step, ONE_SAMPLE),
                       count=None if stream.count is None else resampler.count(stream.count))

    @staticmethod
    def _forward(stream, fft: Fft) -> Spectrum:
        if not isinstance(stream, Samples) or fft.input_centered:
            raise ValueError("a forward FFT needs samples in the order of time")
        frames = None if stream.count is None else -(-stream.count // (fft.size - fft.overlap))
        return Spectrum(stream.header, stream.first - fft.overlap * stream.step, stream.step,
                        None if frames is None else frames * fft.output_count, stream.mixed, fft, frames)

    @staticmethod
    def _inverse(stream, fft: Fft) -> Samples:
        """The samples of all frames, one after the other, as with overlap/save"""
        if not isinstance(stream, Spectrum):
            raise ValueError("an inverse FFT needs the spectrum that a forward one makes")
        forward = stream.fft
        if (fft.size, fft.input_centered, fft.overlap, forward.output_count) != (forward.size, forward.output_centered, 0, forward.size):
            raise ValueError("the inverse FFT does not get the spectrum as it needs it: of another size, order, or only a part, or "
                             "with an overlap. For overlap/save only the forward one has an overlap.")
        if fft.output_count != stream.frame_step or fft.output_centered:
            raise ValueError(f"the frames move on by {stream.frame_step} samples, but the inverse FFT sends {fft.output_count} "
                             "of each, or in another order: the results have not the same time between them")
        return Samples(stream.header, stream.first + fft.first * stream.step, stream.step,
                       None if stream.frames is None else stream.frames * fft.output_count, stream.mixed)
