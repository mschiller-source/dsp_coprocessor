# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The C/A codes of GPS satellites, and a route of dsp_coproc that finds one of them in a recording

    finder = CodeFinder(12, carrier=-240)
    header = PacketHeader(hops=finder.hops(coeff_set, coeff_set, channel))

The code of a satellite has 1023 chips and repeats every millisecond, so there is one detection for each
millisecond of the recording. The bits of its data are 20 ms long. Each of them turns the phase of the
detections by 0 or 180 degrees.
"""
import numpy as np

from dsp_coproc_python.blocks_1_0 import Cfar, cfar_hop
from dsp_coproc_python.correlator_1_0 import Correlator
from dsp_coproc_python.down_converter_1_0 import DownConverter
from dsp_coproc_python.model_1_0 import Stream, cfar
from dsp_coproc_python.packet_1_0 import Gain

L1 = 1575.42e6
CHIP_RATE = 1.023e6
CHIPS = 1023
BIT_CODES = 20  # code periods in a bit of the data
# IS-GPS-200, table 3-Ia: the chips by which the second register is late, for PRN 1 to 32
G2_DELAY = (5, 6, 7, 8, 17, 18, 139, 140, 141, 251, 252, 254, 255, 256, 257, 258,
            469, 470, 471, 472, 473, 474, 509, 512, 513, 514, 515, 516, 859, 860, 861, 862)


def _register(taps) -> np.ndarray:
    """1023 chips of a shift register of 10 bits that starts with ones"""
    state, chips = [1] * 10, []
    for _ in range(CHIPS):
        chips.append(state[-1])
        state = [sum(state[tap - 1] for tap in taps) % 2, *state[:-1]]
    return np.array(chips)


def ca_code(prn: int) -> np.ndarray:
    """The 1023 chips of a satellite, 0 or 1"""
    return _register((3, 10)) ^ np.roll(_register((2, 3, 6, 8, 9, 10)), G2_DELAY[prn - 1])


class CodeFinder:
    """Down converter to 4 samples per chip, correlator with one period of the code, and detector, on one route"""
    OVERSAMPLING = 4
    PERIOD = CHIPS * OVERSAMPLING  # samples of the correlator for a code period

    def __init__(self, prn: int, carrier: float, sample_rate: float = 15.36e6, decimation: int = 3):
        """carrier: how far the satellite is from the middle of the recording, in Hz. 250 Hz more or less do not matter much."""
        self.prn, self.carrier = prn, carrier
        self.converter = DownConverter(carrier, sample_rate, decimation, output_rate=self.OVERSAMPLING * CHIP_RATE,
                                       gain_i=Gain(out_shift=-2), dither=29, seed=1)
        self.correlator = Correlator(np.repeat(1 - 2 * ca_code(prn), self.OVERSAMPLING), gain=Gain(out_shift=-6))
        # The peak of a code is 2 chips wide at its foot. That is what the guard cells are for.
        self.detector = Cfar(Cfar.alpha_for(1e-7, 128), 64, 64, 8, 8, distance=16)

    def hops(self, filter_set: int, coeff_set: int, channel: int) -> list:
        return self.correlator.hops(coeff_set, channel, before=self.converter.blocks(filter_set), then=(cfar_hop(self.detector),))

    def correlation(self, samples: Stream) -> Stream:
        """What comes to the detector, bit for bit"""
        return self.correlator.model(self.converter.model(samples))

    def detect(self, correlation: Stream) -> Stream:
        """What the detector makes of it: the words that come to software behind the header"""
        return cfar(correlation, self.detector, Gain())

    def model(self, samples: Stream) -> Stream:
        """What comes to software for these samples, bit for bit"""
        return self.detect(self.correlation(samples))

    def input_time(self, number):
        """The sample of the packet at which a code starts that has its peak at this sample of the correlator"""
        return self.converter.input_time(self.correlator.input_time(number))


def phase_steps(found, period: int = CodeFinder.PERIOD) -> tuple:
    """How the phase changes from one code to the next, without the part that is the same everywhere because of the carrier

    found: the Detections. Returns the number of the second code of each pair, counted from the first detection, and the step
    in degrees: close to 0, or to 180 where a new bit of the data has the other sign.
    """
    codes = np.rint((found.samples - found.samples[0]) / period).astype(int)
    neighbours = np.diff(codes) == 1
    steps = np.exp(1j * np.radians(np.diff(found.phase)))[neighbours]
    # Squared, steps of 0 and 180 degrees are the same. Half of that phase is the carrier, or 180 degrees beside it.
    carrier = np.exp(0.5j * np.angle(np.sum(steps ** 2)))
    if np.count_nonzero((steps / carrier).real < 0) > len(steps) / 2:  # a bit has 20 codes, so most steps are 0
        carrier = -carrier
    return codes[1:][neighbours], np.degrees(np.angle(steps / carrier))
