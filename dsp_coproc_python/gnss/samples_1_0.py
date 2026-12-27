# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The samples of a recording, at a lower rate if the signals need less"""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
from scipy.signal import firwin, upfirdn

from dsp_coproc_python.gnss.signals_1_0 import L1

BLOCK = 1 << 20  # samples at the lower rate


class Samples:
    """Complex samples from time 0 on, all of them in memory"""

    def __init__(self, values: np.ndarray, rate: float, center: float = L1):
        self.values = np.asarray(values, np.complex64)
        self.rate = rate      # Hz
        self.center = center  # Hz: the frequency that is at 0 in the samples

    def __len__(self) -> int:
        return len(self.values)

    @property
    def seconds(self) -> float:
        return len(self) / self.rate

    @classmethod
    def from_sc16(cls, path: Path, rate: float, decimation: int = 1, seconds: float = None,
                  center: float = L1) -> "Samples":
        """A file with I and Q of 16 bits each. Sample n of the result belongs to the time of sample n * decimation of the file"""
        with open(path, "rb") as file:
            if file.read(20).startswith(b"version https://git"):
                raise ValueError(f"{path} is not here yet, only its entry of Git LFS. Get it with git lfs pull, see test_data/README.md")
        raw = np.memmap(path, "<i2", "r")
        raw = raw[:len(raw) // 2 * 2].reshape(-1, 2)
        if seconds is not None:
            raw = raw[:int(seconds * rate)]
        if decimation == 1:
            return cls(raw[:, 0] + 1j * raw[:, 1].astype(np.float32), rate, center)
        half = 20 * decimation
        low_pass = firwin(2 * half + 1, 0.8 / decimation, window=("kaiser", 7.0)).astype(np.float32)
        result = np.empty(len(raw) // decimation, np.complex64)

        def fill(start):
            count = min(BLOCK, len(result) - start)
            first = max(0, start * decimation - half)
            part = raw[first:(start + count) * decimation + half].astype(np.float32)
            missing = first - (start * decimation - half)  # samples before the beginning of the file are 0
            part = np.pad(part, ((missing, 2 * half), (0, 0)))
            filtered = upfirdn(low_pass, part[:, 0] + 1j * part[:, 1], 1, decimation)
            result[start:start + count] = filtered[2 * half // decimation:][:count]

        with ThreadPoolExecutor(4) as pool:
            list(pool.map(fill, range(0, len(result), BLOCK)))
        return cls(result, rate / decimation, center)
