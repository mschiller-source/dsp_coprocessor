# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Samples as if the oscillator of the radio had been right

    corrected = ClockCorrection(source, 7e-7)       # it was 0.7 ppm too fast. A Source like the one that it takes

An oscillator that is too fast does two things: the radio listens a bit too high, and it takes its samples too early. A receiver for navigation
satellites does not mind, because this is just what the clock of a receiver that moves away does: the carrier and the code get slower
together. For other signals the frequency and the rate are wrong. An oscillator (NCO) for the frequency alone is not enough. It leaves the wrong rate, and
the carrier does not fit the code any more.

Here both come from one number, the slip: how many samples the radio has made too many since the first one. Sample m of a radio that is right
is where this one has m + slip. That is between two samples, where the filters of pkt_resampler get it from. And the radio listened too high for
all of this time, so the carrier is behind by center / rate * slip turns. The error may change at any time: both parts always fit each other.
"""
from collections import OrderedDict
from fractions import Fraction
from typing import Callable, Union

import numpy as np

from dsp_coproc_python.blocks_1_0 import TURN, Resampler
from dsp_coproc_python.gnss.samples_1_0 import Source
from dsp_coproc_python.model_1_0 import RESAMPLER_DATA_WIDTH, between_samples, nco_sincos, shift_round

SLIP_BITS = 44         # behind the point of the slip, of 64. A step of the error is 6e-14
EVERY = 1 << 14        # samples with the same error
LEVEL = 1 << 17        # that the usual size of a sample gets, of 24 bits
MEASURED = 1 << 16     # samples from which the size is known
PIECE = 1 << 16        # samples at once
KEPT = 32              # pieces that stay in memory: the search goes through the same samples again for each satellite
ROOM = 64              # samples that are left out at both ends, so that the filter has what it needs
LARGEST = 5e-5         # error. Radios have less than half of it


class ClockCorrection:
    """error: by how much the oscillator was too fast, such as 7e-7. Or for each time in seconds, if it changes

    carrier, rate: only for tests. False leaves this half of the error as it was

    The slip has room for 500000 samples: at 0.7 ppm and 15.36 MSPS these are 13 hours.
    """

    def __init__(self, source: Source, error: Union[float, Callable[[float], float]], carrier: bool = True, rate: bool = True):
        self.source, self.error = source, error if callable(error) else lambda _: error
        self.rate, self.center = source.rate, source.center
        self.begin = source.begin + ROOM / self.rate
        self.carrier, self.resamples = carrier, rate
        some = source.read(0, MEASURED)
        self.scale = LEVEL / np.sqrt(np.mean(np.abs(some) ** 2) / 2)
        self.turns = Fraction(self.center) / Fraction(self.rate)  # of the carrier, for a slip of one sample
        self.slips = [0]       # at the beginning of each EVERY samples
        self.steps = []
        self.pieces = OrderedDict()

    def __len__(self) -> int:
        """As the largest error that a radio has would leave it"""
        return max(0, int((len(self.source) - 2 * ROOM) * (1 - LARGEST)))

    @property
    def seconds(self) -> float:
        return len(self) / self.rate

    def slip(self, first: int, count: int) -> np.ndarray:
        """Of these samples, times 2**SLIP_BITS"""
        numbers = np.arange(first, first + count)
        begin, end = first // EVERY, (first + count - 1) // EVERY + 1
        while len(self.steps) < end:
            error = self.error(self.begin + (len(self.steps) + 0.5) * EVERY / self.rate)
            if not abs(error) <= LARGEST:
                raise ValueError(f"an error of {error} is not possible, give 1e-6 for 1 ppm")
            self.steps.append(round(error * (1 << SLIP_BITS)))
            self.slips.append(self.slips[-1] + EVERY * self.steps[-1])
        slips, steps = (np.array(part[begin:end], np.int64) for part in (self.slips, self.steps))
        return slips[numbers // EVERY - begin] + numbers % EVERY * steps[numbers // EVERY - begin]

    def _piece(self, first: int, count: int) -> np.ndarray:
        slip = self.slip(first, count)
        whole = np.arange(first, first + count) + (slip >> SLIP_BITS if self.resamples else 0)
        fraction = slip >> SLIP_BITS - 19 & 0x7FFFF if self.resamples else np.zeros(count, np.int64)
        begin = int(whole[0]) + ROOM - Resampler.BEFORE
        values = self.source.read(begin, int(whole[-1] - whole[0]) + 1 + Resampler.OVERLAP) * self.scale
        parts = [shift_round(np.rint(part).astype(np.int64), 0, RESAMPLER_DATA_WIDTH)[0] for part in (values.real, values.imag)]
        i, q = between_samples(parts, whole - whole[0], fraction)
        if self.carrier:
            # Turns of a whole sample, and those of the rest of the slip. Full turns do not matter, and drop out when 64 bits are not enough
            rest = np.rint((slip & (1 << SLIP_BITS) - 1) / (1 << SLIP_BITS) * float(self.turns) % 1.0 * TURN).astype(np.int64)
            phases = ((slip >> SLIP_BITS) * (round(self.turns * TURN) % TURN) + rest).astype(np.uint64) % np.uint64(TURN)
            cosine, sine = nco_sincos(phases)
            i, q = (shift_round(part, 17, 26)[0] for part in (i * cosine - q * sine, i * sine + q * cosine))
        return ((i + 1j * q) / self.scale).astype(np.complex64)

    def read(self, first: int, count: int) -> np.ndarray:
        end = min(first + count, len(self))
        if end <= first:
            return np.zeros(0, np.complex64)
        parts = []
        for number in range(first // PIECE, (end - 1) // PIECE + 1):
            if number not in self.pieces:
                self.pieces[number] = self._piece(number * PIECE, min(PIECE, len(self) - number * PIECE))
            self.pieces.move_to_end(number)
            while len(self.pieces) > KEPT:
                self.pieces.popitem(last=False)
            parts.append(self.pieces[number][max(0, first - number * PIECE):end - number * PIECE])
        return np.concatenate(parts)
