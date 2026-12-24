# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""A digital down converter of the processing blocks: NCO, multiplier, decimating FIR, and the resampler if it is needed

    converter = DownConverter(17.3e6, 125e6, decimation=16)
    FirFilter(hardware).load(0, *converter.coefficients)
    header = PacketHeader(hops=converter.hops(coeff_set=0, channel=0))
    from_software.send(header.to_bytes() + samples)

It moves a frequency to 0, keeps the band around it, and lowers the sample rate by a whole number. With an output_rate
the resampler makes any rate from that, for example 20.46 MSPS from 122.88:

    converter = DownConverter(17.3e6, 122.88e6, decimation=4, output_rate=20.46e6)

The filter and the resampler drop the results that would need samples from before the packet. So a long signal goes in
packets that overlap:

    # new: a multiple of the decimation. A packet gives new // decimation samples, the last one maybe fewer.
    # With the resampler the number changes from packet to packet, and the last packet may have none.
    for start in range(0, len(signal) - converter.overlap - converter.decimation + 1, new):
        samples = signal[start:start + converter.overlap + new]
        if converter.count(len(samples), start):
            hops = converter.hops(coeff_set=0, channel=0, start=start)

A packet without a result would come back with one empty word and the error flag. The result is that of one long packet, bit for bit. With dither only the noise of the oscillator differs, because its
random numbers start again in each packet.
"""
from typing import Optional

import numpy as np

from dsp_coproc_python.blocks_1_0 import (Nco, Resampler, complex_mult_hop, exact, fir_hop, nco_hop, resampler_hop, route,
                                          to_software_hop)
from dsp_coproc_python.fir_coefficients_1_0 import low_pass, quantize_fir
from dsp_coproc_python.model_1_0 import Stream, complex_mult, fir, nco, resample
from dsp_coproc_python.packet_1_0 import Gain

RESAMPLER_EDGE = 0.42  # of its input rate: above this the images of the resampler get strong


class DownConverter:
    def __init__(self, frequency, sample_rate, decimation: int, filter_taps=None, num_dsps: int = 32,
                 gain_i: Gain = Gain(), gain_q: Optional[Gain] = None, mixer_gain: Gain = Gain(), output_rate=None,
                 **nco_options):
        """filter_taps None: a low pass for this decimation and output rate. gain_i and gain_q are for the filter, None: the same as gain_i.

        If I and Q can both be close to full scale, the multiplier needs mixer_gain=Gain(out_shift=1). An out_shift of -1
        in the filter makes up for it.

        The output_rate can be up to sample_rate / decimation. The band that is kept is 80 to 86 % of it, and less if it
        is above 0.8 * sample_rate / decimation, down to 64 %. Decimate less for more. The resampler does not filter:
        with taps of your own, the filter has to remove what would alias at the output rate, and also everything above
        RESAMPLER_EDGE * sample_rate / decimation, because the resampler makes images of that.
        """
        self.decimation = decimation
        self.taps = 2 * num_dsps * decimation
        self.resampler, cutoff, stop = None, None, None
        if output_rate is not None:
            self.resampler = Resampler.between(exact(sample_rate) / decimation, output_rate)
            self.resampler.to_words()  # an error here if the output rate is too high
            cutoff = min(float(output_rate) / float(sample_rate), 1) / 2
            stop = RESAMPLER_EDGE / decimation
        self.filter_taps = (low_pass(decimation, num_dsps, cutoff=cutoff, stop=stop) if filter_taps is None
                            else np.asarray(filter_taps))
        self.half, self.shift = quantize_fir(self.filter_taps, decimation, num_dsps)
        self.oscillator = Nco.tuned(-frequency, sample_rate, **nco_options)
        self.gains = gain_i, gain_i if gain_q is None else gain_q
        self.mixer_gain = mixer_gain

    @property
    def coefficients(self) -> tuple:
        """What FirFilter.load needs"""
        return self.decimation, self.half, self.shift

    @property
    def overlap(self) -> int:
        """Samples that a packet has to have in common with the one before it"""
        return self.taps + (self.resampler.OVERLAP * self.decimation if self.resampler else 0)

    def count(self, samples: int, start: int = 0) -> int:
        """The number of results of a packet with this many samples. start: as for hops"""
        results = max(0, (samples - self.taps) // self.decimation)
        return self._resampler_at(start).count(results) if self.resampler else results

    def _resampler_at(self, start: int) -> Resampler:
        if start % self.decimation:
            raise ValueError(f"with the resampler packets have to start at a multiple of {self.decimation} samples")
        return self.resampler.after(start // self.decimation)

    def blocks(self, coeff_set: int, start: int = 0) -> list:
        """The hops of a packet, for a route that goes on to other blocks. start: its first sample in the signal"""
        return [nco_hop(self.oscillator.after(start)), complex_mult_hop(self.mixer_gain), fir_hop(coeff_set, *self.gains),
                *([resampler_hop(self._resampler_at(start))] if self.resampler else [])]

    def hops(self, coeff_set: int, channel: int, start: int = 0) -> list:
        """The route of a packet that goes back to software on this channel"""
        return route(*self.blocks(coeff_set, start), to_software_hop(channel))

    def model(self, samples: Stream, start: int = 0) -> Stream:
        """What the hardware makes of a packet, bit for bit"""
        shifted = complex_mult(samples, nco(samples, self.oscillator.after(start), Gain()), self.mixer_gain)
        result = fir(shifted, self.half, self.decimation, self.shift, *self.gains)
        return resample(result, self._resampler_at(start), Gain()) if self.resampler else result

    def input_time(self, number, start: int = 0):
        """The position in the packet, in samples, that result number of the output belongs to. start: as for hops"""
        number = np.asarray(number)
        if self.resampler:
            number = self._resampler_at(start).input_time(number)
        return self.taps + (number + 1) * self.decimation - 1 - (self.taps - 1) / 2
