# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""A digital down converter of the processing blocks: NCO, multiplier and decimating FIR

    converter = DownConverter(17.3e6, 125e6, decimation=16)
    FirFilter(hardware).load(0, *converter.coefficients)
    header = PacketHeader(hops=converter.hops(coeff_set=0, channel=0))
    from_software.send(header.to_bytes() + samples)

It moves a frequency to 0, keeps the band around it, and lowers the sample rate. The filter drops the results
that would need samples from before the packet. So a long signal goes in packets that overlap:

    # new: a multiple of the decimation. A packet gives new // decimation samples, the last one maybe fewer.
    for start in range(0, len(signal) - converter.taps - converter.decimation + 1, new):
        hops = converter.hops(coeff_set=0, channel=0, start=start)
        samples = signal[start:start + converter.taps + new]

The result is that of one long packet, bit for bit. With dither only the noise of the oscillator differs, because its
random numbers start again in each packet.
"""
from typing import Optional

import numpy as np

from dsp_coproc_python.blocks_1_0 import Nco, complex_mult_hop, fir_hop, nco_hop, route, to_software_hop
from dsp_coproc_python.fir_coefficients_1_0 import low_pass, quantize_fir
from dsp_coproc_python.model_1_0 import Stream, complex_mult, fir, nco
from dsp_coproc_python.packet_1_0 import Gain


class DownConverter:
    def __init__(self, frequency, sample_rate, decimation: int, filter_taps=None, num_dsps: int = 32,
                 gain_i: Gain = Gain(), gain_q: Optional[Gain] = None, mixer_gain: Gain = Gain(), **nco_options):
        """filter_taps None: a low pass for this decimation. gain_i and gain_q are for the filter, None: the same as gain_i.

        If I and Q can both be close to full scale, the multiplier needs mixer_gain=Gain(out_shift=1). An out_shift of -1
        in the filter makes up for it.
        """
        self.decimation = decimation
        self.taps = 2 * num_dsps * decimation
        self.filter_taps = low_pass(decimation, num_dsps) if filter_taps is None else np.asarray(filter_taps)
        self.half, self.shift = quantize_fir(self.filter_taps, decimation, num_dsps)
        self.oscillator = Nco.tuned(-frequency, sample_rate, **nco_options)
        self.gains = gain_i, gain_i if gain_q is None else gain_q
        self.mixer_gain = mixer_gain

    @property
    def coefficients(self) -> tuple:
        """What FirFilter.load needs"""
        return self.decimation, self.half, self.shift

    def hops(self, coeff_set: int, channel: int, start: int = 0) -> list:
        """The route of a packet that goes back to software on this channel. start: its first sample in the signal"""
        return route(nco_hop(self.oscillator.after(start)), complex_mult_hop(self.mixer_gain),
                     fir_hop(coeff_set, *self.gains),
                     to_software_hop(channel))

    def model(self, samples: Stream, start: int = 0) -> Stream:
        """What the hardware makes of a packet, bit for bit"""
        shifted = complex_mult(samples, nco(samples, self.oscillator.after(start), Gain()), self.mixer_gain)
        return fir(shifted, self.half, self.decimation, self.shift, *self.gains)

    def input_time(self, number):
        """The position in the packet, in samples, that result number of the output belongs to"""
        return self.taps + (np.asarray(number) + 1) * self.decimation - 1 - (self.taps - 1) / 2
