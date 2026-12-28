# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""A part of the samples in a ring, for the receiver, also while they are written"""
from typing import Optional

import numpy as np

from dsp_coproc_python.gnss.samples_1_0 import Source
from dsp_coproc_python.sample_ring_1_0 import SampleRing, SamplesOverwritten


class RingSamples(Source):
    """They are numbered from 0 on again. read() and address() wait until the samples are there

    first: the one of the ring to begin with, a multiple of 4. None: the next one
    timeout: seconds to wait
    """

    def __init__(self, ring: SampleRing, seconds: float, first: Optional[int] = None, timeout: float = 1.0):
        self.ring, self.timeout = ring, timeout
        self.first = -(-ring.written // 4) * 4 if first is None else first
        if self.first % 4:
            raise ValueError("the DMA begins at a multiple of 4 samples")
        self.rate, self.center, self.count = ring.rate, ring.center, round(seconds * ring.rate)
        self.begin = ring.begin + self.first / ring.rate

    def __len__(self) -> int:
        return self.count

    @property
    def seconds(self) -> float:
        return self.count / self.rate

    @property
    def newest(self) -> float:
        """The time of the next sample that comes, in seconds"""
        return self.ring.begin + self.ring.written / self.rate

    def _wait(self, first: int, count: int) -> int:
        """The number of the first one in the ring"""
        if not self.ring.wait(self.first + first + count, self.timeout):
            raise EOFError(f"the samples have ended at {self.ring.begin + self.ring.written / self.rate:.3f} s")
        return self.first + first

    def read(self, first: int, count: int) -> np.ndarray:
        count = max(0, min(count, self.count - first))
        place = self._wait(first, count)
        parts = [self.ring.read(place + n, min(self.ring.repeat, count - n)) for n in range(0, count, self.ring.repeat)]
        return np.concatenate(parts).astype(np.float32).view(np.complex64) if parts else np.zeros(0, np.complex64)

    def address(self, first: int, count: int) -> int:
        """Where the DMA finds up to `repeat` samples. Afterwards, check() says if they were still there"""
        count = min(count, self.count - first)
        if count > self.ring.repeat:
            raise ValueError(f"only {self.ring.repeat} samples are in one piece")
        return self.ring.address(self._wait(first, count))

    def check(self, first: int) -> None:
        if not self.ring.intact(self.first + first):
            raise SamplesOverwritten(f"the samples of second {self.begin + first / self.rate:.3f} were written over before they were used")
