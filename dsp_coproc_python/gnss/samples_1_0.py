# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The samples of a recording, at a lower rate if the signals need less

The rest of the receiver takes them from a Source, which gives any part of them. There are two:

    Samples      all of them in memory
    Recording    a file of any length, of which only the last few blocks are in memory

    source = Recording(path, SC8, rate=10e6)
    source = Recording("recording.gz", SC8, rate=10e6, seconds=90)
    source = Recording(path, real_bits(6, 2, SIGN_SIZE), rate=53e6, decimation=5, center=1590e6, tune=1575.42e6)

The search needs a whole number of samples in a period of the code. All periods are whole milliseconds, so a rate of whole kHz will do.
"""
import gzip
import os
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable, NamedTuple, Optional, Protocol

import numpy as np
from scipy import fft
from scipy.signal import firwin

from dsp_coproc_python.gnss.signals_1_0 import L1

BLOCK = 1 << 18  # samples at the lower rate
KEPT = 48        # blocks of a Recording in memory, 100 MB. The search goes through the first second again for each satellite
PIECE = 1 << 11  # samples at the lower rate that one transform gives. Much longer ones do not fit in the cache
GROUP = 8        # transforms at once, which is faster than one by one
SIDE = 32        # samples at the lower rate that the filter needs on each side
CUTOFF = 0.93    # of half the lower rate. No loss up to 0.86 of it, and more than 70 dB from 1.0 on
SIGN_SIZE = (1, -1, 3, -3)  # what two bits mean: the lower one is the sign, the upper one the size


class Source(Protocol):
    rate: float    # Hz
    center: float  # Hz: the frequency that is at 0 in the samples
    begin: float   # seconds: the time of sample 0. It differs between sources that come from the same wider stream

    def __len__(self) -> int:
        """Number of samples"""

    @property
    def seconds(self) -> float:
        """How long it is"""

    def read(self, first: int, count: int) -> np.ndarray:
        """Complex samples of 64 bits, not to be written to. Fewer than count at the end of the recording"""


class Format(NamedTuple):
    """How the samples are in a file"""
    size: int         # bytes of a group, the smallest part of the file with whole samples
    samples: int      # in a group
    unpack: Callable  # groups as an array of bytes -> samples, real or complex


def _complex(kind: str) -> Callable:
    def unpack(raw: np.ndarray) -> np.ndarray:
        return raw.view(kind).astype(np.float32).view(np.complex64)
    return unpack


SC16 = Format(4, 1, _complex("<i2"))  # I and Q of 16 bits each
SC8 = Format(2, 1, _complex("i1"))    # of 8 bits each


def real_bits(shift: int, bits: int, levels: tuple) -> Format:
    """Real samples, one in each byte: the bits from `shift` on. levels: what each value of them means. Other bits may be another band"""
    table = np.array([levels[byte >> shift & (1 << bits) - 1] for byte in range(256)], np.float32)
    return Format(1, 1, table.take)


def real_nibbles(low_first: bool) -> Format:
    """Real samples of 4 bits, two in each byte, as two's complement"""
    pair = np.array([[(nibble ^ 8) - 8 for nibble in (byte & 15, byte >> 4)] for byte in range(256)], np.float32)
    table = pair if low_first else pair[:, ::-1]
    return Format(1, 2, lambda raw: table.take(raw, axis=0).ravel())


class Samples:
    """Complex samples, all of them in memory"""

    def __init__(self, values: np.ndarray, rate: float, center: float = L1, begin: float = 0.0):
        self.values = np.asarray(values, np.complex64)
        self.rate = rate      # Hz
        self.center = center  # Hz: the frequency that is at 0 in the samples
        self.begin = begin    # seconds: the time of sample 0

    def __len__(self) -> int:
        return len(self.values)

    @property
    def seconds(self) -> float:
        return len(self) / self.rate

    def read(self, first: int, count: int) -> np.ndarray:
        return self.values[first:first + count]

    @classmethod
    def from_sc16(cls, path: Path, rate: float, decimation: int = 1, seconds: float = None,
                  center: float = L1) -> "Samples":
        """A file with I and Q of 16 bits each. Sample n of the result belongs to the time of sample n * decimation of the file"""
        return Recording(path, SC16, rate, decimation, center, seconds=seconds).load()


def turned(turns: float, start: float, count: int) -> np.ndarray:
    """A carrier with -turns for each sample, from the phase -start on: a table of the first 1024 samples, times the start of each 1024"""
    fine = np.exp(-2j * np.pi * turns * np.arange(1024)).astype(np.complex64)
    coarse = np.exp(-2j * np.pi * ((start + turns * 1024 * np.arange(-(-count // 1024))) % 1)).astype(np.complex64)
    return np.outer(coarse, fine).ravel()[:count]


class _Gzip:
    """The contents of a gzip file. It can only be unpacked from its beginning, so going back takes long, but not within the last piece"""

    def __init__(self, path: Path):
        self.path, self.file, self.process = path, None, None
        self.first, self.piece = 0, b""

    def read(self, first: int, count: int) -> np.ndarray:
        if first < self.first or self.process != os.getpid():
            # A process that has inherited an open file would move the place in it for the others too
            self.file, self.process = gzip.open(self.path), os.getpid()
            self.first, self.piece = 0, b""
        end = self.first + len(self.piece)
        try:
            if first > end:
                self.file.seek(first)
                end = first
            old = self.piece[first - self.first:]
            self.piece = old + self.file.read(max(0, first + count - end))
        except EOFError as error:
            raise ValueError(f"{self.path} is not complete") from error
        self.first = first
        if len(self.piece) < count:
            raise ValueError(f"{self.path} ends after {self.file.tell()} bytes, which is less than the seconds asked for")
        return np.frombuffer(self.piece, np.uint8, count)


class Recording:
    """A file that is read piece by piece. Sample n belongs to the time of sample n * decimation of the file, after what is skipped

    If the name ends with .gz, it is unpacked on the way. That says nothing about its length, so `seconds` has to be there.

    rate, center: of the samples in the file. For real samples center is the frequency that was mixed down to 0. If a signal is upside
    down in the file, it is right on the other side of 0: samples from below a mixer of 1590 MHz have GPS at -14.58 MHz.
    tune: the frequency to move to 0 before the filter, which then is the center of what comes out.
    skip: seconds at the beginning to leave out. seconds: how much to use after that.
    """
    begin = 0.0

    def __init__(self, path: Path, form: Format, rate: float, decimation: int = 1, center: float = L1, tune: Optional[float] = None,
                 seconds: Optional[float] = None, skip: float = 0.0):
        with open(path, "rb") as file:
            if file.read(20).startswith(b"version https://git"):
                raise ValueError(f"{path} is not here yet, only its entry of Git LFS. Get it with git lfs pull, see test_data/README.md")
        self.path, self.form, self.decimation = path, form, decimation
        self.rate = rate / decimation
        self.center = center if tune is None else tune
        self.shift = (self.center - center) / rate  # turns for each sample of the file
        self.skipped = round(skip * rate)  # samples of the file
        self.gzip = _Gzip(path) if Path(path).suffix == ".gz" else None
        if self.gzip and seconds is None:
            raise ValueError(f"how many seconds of {path} to use has to be given: a gzip file does not say how long it is")
        # Samples of the file to use
        self.available = round(seconds * rate) if self.gzip else \
            max(0, Path(path).stat().st_size // form.size * form.samples - self.skipped)
        if seconds is not None:
            self.available = min(self.available, round(seconds * rate))
        if decimation > 1:
            self._make_filter()
        self.blocks = OrderedDict()  # number -> samples, the last used one at the end

    def __len__(self) -> int:
        return self.available // self.decimation

    @property
    def seconds(self) -> float:
        return len(self) / self.rate

    def _make_filter(self):
        """A low pass around `tune`, as a spectrum. Only the part that goes through it is transformed back, which gives the lower rate"""
        self.half = SIDE * self.decimation  # samples of the file on each side
        self.size = fft.next_fast_len(PIECE + 2 * SIDE, real=True)
        size = self.size * self.decimation
        n = np.arange(-self.half, self.half + 1)
        taps = np.zeros(size, complex)
        taps[n] = firwin(len(n), CUTOFF / self.decimation, window=("kaiser", 7.0)) * np.exp(2j * np.pi * self.shift * n)
        # The middle bin goes to 0, which moves the signal by nearly the right frequency. self.rest is what is missing, in turns
        middle = round(self.shift * size)
        self.rest = self.shift * self.decimation - middle / self.size
        bins = (middle + fft.ifftshift(np.arange(self.size) - self.size // 2)) % size
        self.low_pass = (fft.fft(taps)[bins] / self.decimation).astype(np.complex64)
        # Real samples have only the lower half of the spectrum. The rest of it is the mirror image
        self.mirrored = bins > size // 2 if np.isrealobj(self.form.unpack(np.zeros(self.form.size, np.uint8))) else None
        self.bins = bins if self.mirrored is None else np.where(self.mirrored, size - bins, bins)

    def _unpacked(self, first: int, end: int) -> np.ndarray:
        """Samples of the file"""
        size, group = self.form.size, self.form.samples
        first, end = first + self.skipped, end + self.skipped
        start, stop = first // group, -(-end // group)
        if self.gzip:
            raw = self.gzip.read(start * size, (stop - start) * size)
        else:
            raw = np.fromfile(self.path, np.uint8, (stop - start) * size, offset=start * size)
        return self.form.unpack(raw)[first - start * group:end - start * group]

    def _make(self, block: int) -> np.ndarray:
        start = block * BLOCK
        count = min(BLOCK, len(self) - start)
        if self.decimation == 1:
            values = self._unpacked(start, start + count).astype(np.complex64, copy=False)
            return values * turned(self.shift, self.shift * start, count) if self.shift else values
        pieces, step, length = -(-count // PIECE), PIECE * self.decimation, self.size * self.decimation
        begin = start * self.decimation - self.half
        first, end = max(0, begin), min(self.available, (start + count) * self.decimation + self.half)
        values = self._unpacked(first, end)
        padded = np.zeros((pieces - 1) * step + length, values.dtype)
        padded[first - begin:end - begin] = values  # samples before the beginning and after the end are 0
        result = np.empty((pieces, PIECE), np.complex64)
        parts = np.lib.stride_tricks.sliding_window_view(padded, length)[::step]
        for group in range(0, pieces, GROUP):
            part = parts[group:group + GROUP]
            if self.mirrored is None:
                spectra = fft.fft(part)[:, self.bins]
            else:
                spectra = fft.rfft(part)[:, self.bins]
                np.conjugate(spectra, out=spectra, where=self.mirrored)
            spectra *= self.low_pass
            result[group:group + GROUP] = fft.ifft(spectra, overwrite_x=True)[:, SIDE:SIDE + PIECE]
        if self.shift:
            # Each transform begins SIDE samples before its piece, and has turned by whole bins since then
            turns = self.shift * self.decimation
            starts = turns * (start + PIECE * np.arange(pieces)) - (turns - self.rest) * SIDE
            result *= turned(self.rest, 0.0, PIECE)
            result *= np.exp(-2j * np.pi * (starts % 1)).astype(np.complex64)[:, None]
        return result.ravel()[:count]

    def _block(self, block: int) -> np.ndarray:
        if block not in self.blocks:
            while len(self.blocks) >= KEPT:
                self.blocks.popitem(last=False)
            self.blocks[block] = self._make(block)
        self.blocks.move_to_end(block)
        return self.blocks[block]

    def read(self, first: int, count: int) -> np.ndarray:
        end = min(first + count, len(self))
        if end <= first:
            return np.zeros(0, np.complex64)
        parts = [self._block(block)[max(0, first - block * BLOCK):end - block * BLOCK]
                 for block in range(first // BLOCK, (end - 1) // BLOCK + 1)]
        return parts[0] if len(parts) == 1 else np.concatenate(parts)

    def load(self) -> Samples:
        """All of it in memory"""
        values = np.empty(len(self), np.complex64)

        def fill(block):
            values[block * BLOCK:(block + 1) * BLOCK] = self._make(block)

        with ThreadPoolExecutor(1 if self.gzip else 4) as pool:
            list(pool.map(fill, range(-(-len(self) // BLOCK))))
        return Samples(values, self.rate, self.center)
