# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""A correlator of the processing blocks: FFT, coefficient memory, multiplier and inverse FFT

    correlator = Correlator(lfm(4096, 0.8))
    CoeffMemory(hardware).load(0, *correlator.coefficients)
    header = PacketHeader(hops=correlator.hops(coeff_set=0, channel=0))
    from_software.send(header.to_bytes() + samples)

It works with overlap/save. Sample n of the output is the reference compared with the input up to and
with sample n, so an echo that starts at sample d has its peak at d + len(reference) - 1.
"""
import numpy as np

from dsp_coproc_python.blocks_1_0 import (COMPLEX_MULT_1, FFT_0, FFT_1, Fft, coeff_memory_hop, complex_mult_hop, fft_hop, route,
                                          to_software_hop)
from dsp_coproc_python.model_1_0 import Stream, coeff_memory, complex_mult, fft, quantize
from dsp_coproc_python.packet_1_0 import GAIN_FRACTION_BITS, Gain


def lfm(length: int, bandwidth: float) -> np.ndarray:
    """A pulse with linear frequency modulation, across this part of the sample rate, around 0"""
    n = np.arange(length) - (length - 1) / 2
    return np.exp(1j * np.pi * bandwidth / length * n ** 2)


def response(pulse, factor: int = 16) -> dict:
    """The quality of a compressed pulse: its position and width in samples, and the largest sidelobe in dB

    pulse is the output for one echo without noise. It is interpolated, because the samples can miss the
    peaks of the lobes.
    """
    fine = np.fft.fft(pulse)
    middle = (len(pulse) + 1) // 2
    fine = np.fft.ifft(np.concatenate([fine[:middle], np.zeros((factor - 1) * len(pulse)), fine[middle:]]))
    level = 20 * np.log10(np.abs(fine) / np.max(np.abs(fine)) + 1e-15)
    peak = int(np.argmax(level))
    rising = np.diff(level) > 0
    right = peak + int(np.argmax(rising[peak:]))              # the first minimum on each side
    left = peak - int(np.argmax(~rising[:peak][::-1]))
    above = level[left:right] > 10 * np.log10(0.5)
    return dict(position=peak / factor, width=np.count_nonzero(above) / factor,
                sidelobe=max(np.max(level[:left]), np.max(level[right:])))


class Correlator:
    """The FFTs halve the values in every stage, so they cannot overflow. gain, at the end, makes up for it."""

    def __init__(self, reference, size_log2: int = 13, gain: Gain = Gain()):
        self.reference = np.asarray(reference, dtype=complex)
        self.gain = gain
        overlap = len(self.reference) - 1
        self.forward = Fft(size_log2, overlap=overlap)
        self.inverse = Fft(size_log2, inverse=True, first=overlap)
        self.new_samples = self.forward.size - overlap  # in each frame
        spectrum = np.fft.fft(np.conj(self.reference[::-1]), self.forward.size)
        largest = np.max(abs(spectrum))
        self.coefficients = quantize(spectrum / largest)
        # From the sum of input * conj(reference) to the output
        self.scale = (gain.out_gain / (1 << GAIN_FRACTION_BITS) * 2.0 ** -gain.out_shift
                      / largest / self.forward.size)

    def hops(self, coeff_set: int, channel: int, forward_block: int = FFT_0, inverse_block: int = FFT_1, before=(), then=()) -> list:
        """The route of a packet that goes back to software on this channel

        before and then are the hops in front of the correlator and behind it. It has the second multiplier, so the
        first one, which a DownConverter uses, can be on the same route.
        """
        return route(*before, fft_hop(self.forward, block_id=forward_block),
                     coeff_memory_hop(coeff_set, self.forward.size, delay=self.delay), complex_mult_hop(block_id=COMPLEX_MULT_1),
                     fft_hop(self.inverse, self.gain, inverse_block), *then, to_software_hop(channel))

    @property
    def delay(self) -> int:
        """Samples from the start of an echo to its peak in the output. Flow takes it off, so its times are those of the start."""
        return len(self.reference) - 1

    def model(self, samples: Stream) -> Stream:
        """What the hardware makes of the samples, bit for bit"""
        spectrum = fft(samples, self.forward, Gain())
        coefficients = coeff_memory(spectrum, self.coefficients, self.forward.size, Gain())
        return fft(complex_mult(spectrum, coefficients, Gain()), self.inverse, self.gain)

    def ideal(self, samples) -> np.ndarray:
        """The same without any rounding: complex numbers in and out, where full scale is 1"""
        samples = np.asarray(samples, dtype=complex)
        count = -(-len(samples) // self.new_samples) * self.new_samples
        size = count + len(self.reference)
        spectrum = np.fft.fft(samples, size) * np.fft.fft(np.conj(self.reference[::-1]), size)
        return np.fft.ifft(spectrum)[:count] * self.scale
