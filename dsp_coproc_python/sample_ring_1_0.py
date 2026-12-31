# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Samples that never stop, in memory that the FPGA can read: software/sample_ring for Python

    with SampleRing.open("/dev/shm/dsp-coproc-samples", "/dev/dsp-coproc-samples") as ring:
        first = ring.written
        while ring.wait(first + count):
            samples = ring.read(first, count)       or let the FPGA read at ring.address(first)
            first += count

What writes them is a program for a radio, or play_samples with a recording. create() and write() are for tests, and for anything else that has
samples. software/sample_ring/sample_ring_1_0.h describes all of it.
"""
import ctypes
import functools
import itertools
import os
from typing import NamedTuple, Optional, Union

import numpy as np

from dsp_coproc_python.c_library_1_0 import compiled

SOURCES = ("sample_ring/sample_ring_1_0.c", "sample_ring/sample_memory_1_0.c", "dsp_dma/dsp_dma_1_0.c")
RUNS, ENDED, FAILED = range(3)  # the writer
KNOWN_GAPS = 256
_U32, _U64, _POINTER = ctypes.c_uint32, ctypes.c_uint64, ctypes.c_void_p


class Config(ctypes.Structure):
    """sample_ring_config"""
    _fields_ = [("rate", ctypes.c_double), ("center", ctypes.c_double), ("repeat", _U32), ("bits", _U32), ("begin", ctypes.c_double),
                ("connector", _U32)]


class Gap(NamedTuple):
    first: int
    count: int


class _Gap(ctypes.Structure):
    _fields_ = [("first", _U64), ("count", _U64)]


class RingMemory(ctypes.Structure):
    """sample_ring_memory"""
    _fields_ = [("data", _POINTER), ("bytes", _U64), ("address", _U64), ("sync_for_device", _POINTER), ("context", _POINTER)]


class _BoardMemory(ctypes.Structure):
    _fields_ = [("data", _POINTER), ("start", _U64), ("file", ctypes.c_int), ("device_writes", ctypes.c_int), ("is_ring", ctypes.c_int)]


class _Memory(ctypes.Structure):
    _fields_ = [("ring", RingMemory), ("board", _BoardMemory)]


class SamplesOverwritten(Exception):
    """The reader was too slow"""


@functools.cache
def _library() -> ctypes.CDLL:
    library = ctypes.CDLL(str(compiled(*SOURCES)), use_errno=True)
    for name, result, arguments in (
            ("sample_memory_open", ctypes.c_int, (_POINTER, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_int)),
            ("sample_memory_close", None, (_POINTER,)),
            ("sample_ring_create", _POINTER, (ctypes.c_char_p, _POINTER, _POINTER)),
            ("sample_ring_open", _POINTER, (ctypes.c_char_p, _POINTER)),
            ("sample_ring_close", None, (_POINTER,)),
            ("sample_ring_room", _POINTER, (_POINTER, _U32, _POINTER)),
            ("sample_ring_done", None, (_POINTER, _U32)),
            ("sample_ring_lost", None, (_POINTER, _U64)),
            ("sample_ring_lost_somewhere", None, (_POINTER, _U64)),
            ("sample_ring_reserve", ctypes.c_int, (_POINTER, _U64)),
            ("sample_ring_done_by_device", None, (_POINTER, _U64)),
            ("sample_ring_end", None, (_POINTER, ctypes.c_int)),
            ("sample_ring_settings", Config, (_POINTER,)),
            ("sample_ring_connector_name", ctypes.c_char_p, (_U32,)),
            ("sample_ring_capacity", _U64, (_POINTER,)),
            ("sample_ring_written", _U64, (_POINTER,)),
            ("sample_ring_ended", ctypes.c_int, (_POINTER,)),
            ("sample_ring_wait", ctypes.c_int, (_POINTER, _U64, ctypes.c_double)),
            ("sample_ring_address", _U64, (_POINTER, _U64)),
            ("sample_ring_samples", _POINTER, (_POINTER, _U64)),
            ("sample_ring_intact", ctypes.c_int, (_POINTER, _U64)),
            ("sample_ring_gaps", _U64, (_POINTER, _POINTER)),
            ("sample_ring_gap", ctypes.c_int, (_POINTER, _U64, _POINTER)),
            ("sample_ring_unlisted", _U64, (_POINTER,))):
        function = getattr(library, name)
        function.restype, function.argtypes = result, arguments
    return library


def connector_name(number: int) -> Optional[str]:
    """Of the radio, such as B-RX2. None if nobody has said it (0), or if this number is not known"""
    name = _library().sample_ring_connector_name(number)
    return name and name.decode()


@functools.cache
def connector_names() -> tuple:
    """All that there are, in the order of their numbers from 1 on"""
    return tuple(itertools.takewhile(bool, map(connector_name, itertools.count(1))))


def _failed(what: str) -> OSError:
    number = ctypes.get_errno()
    return OSError(number, f"{what}: {os.strerror(number)}")


class SampleRing:
    def __init__(self, file: str, memory: Union[str, RingMemory], config: Optional[Config], offset: int, size: int, cached: bool):
        self.library, self.ring, self.memory = _library(), None, None
        if not isinstance(memory, RingMemory):
            self.memory = _Memory()
            if self.library.sample_memory_open(ctypes.byref(self.memory), os.fsencode(memory), offset + size, cached) < 0:
                raise _failed(f"the memory {memory}")
            memory = self.memory.ring
        if offset or size:
            if offset % 256 or offset + size > memory.bytes or memory.sync_for_device:
                self._close_memory()
                raise ValueError("a part of the memory begins at a multiple of 256 bytes, and the memory is not in the cache")
            memory = RingMemory(memory.data + offset, size or memory.bytes - offset, memory.address + offset, None, None)
        if config is None:
            self.ring = self.library.sample_ring_open(os.fsencode(file), ctypes.byref(memory))
        else:
            self.ring = self.library.sample_ring_create(os.fsencode(file), ctypes.byref(memory), ctypes.byref(config))
        if not self.ring:
            problem = _failed(f"the ring {file}")
            self._close_memory()
            raise problem
        settings = self.library.sample_ring_settings(self.ring)
        self.rate, self.center, self.repeat, self.bits, self.begin, self.connector = (getattr(settings, name) for name, _ in Config._fields_)
        self.capacity = self.library.sample_ring_capacity(self.ring)

    @classmethod
    def create(cls, file: str, memory: Union[str, RingMemory], rate: float, center: float, repeat: int, bits: int = 16, size: int = 0,
               cached: bool = True, begin: float = 0.0, offset: int = 0, connector: int = 0):
        """memory: a device, a file, or what is in this program already
        begin: seconds, the time of sample 0
        size: bytes. It has to be there for a file. For a part of a device it can be, with the offset of this part
        connector: of the radio, see connector_name()"""
        return cls(file, memory, Config(rate, center, repeat, bits, begin, connector), offset, size, cached)

    @classmethod
    def open(cls, file: str, memory: Union[str, RingMemory], cached: bool = True):
        return cls(file, memory, None, 0, 0, cached)

    def __enter__(self) -> "SampleRing":
        return self

    def __exit__(self, *_) -> None:
        self.close()

    def close(self) -> None:
        if self.ring:
            self.library.sample_ring_close(self.ring)
            self._close_memory()
            self.ring = None

    def _close_memory(self) -> None:
        if self.memory is not None:
            self.library.sample_memory_close(ctypes.byref(self.memory))

    def write(self, samples: np.ndarray) -> None:
        """samples: int16, I and Q in turns"""
        samples = np.ascontiguousarray(samples, np.int16)
        done, count, got = 0, len(samples) // 2, _U32()
        while done < count:
            place = self.library.sample_ring_room(self.ring, count - done, ctypes.byref(got))
            ctypes.memmove(place, samples.ctypes.data + 4 * done, 4 * got.value)
            self.library.sample_ring_done(self.ring, got.value)
            done += got.value

    def lost(self, count: int) -> None:
        self.library.sample_ring_lost(self.ring, count)

    def lost_somewhere(self, gaps: int) -> None:
        """So many gaps, whose zeros came as samples"""
        self.library.sample_ring_lost_somewhere(self.ring, gaps)

    def end(self, state: int = ENDED) -> None:
        self.library.sample_ring_end(self.ring, state)

    @property
    def written(self) -> int:
        """The number of the next sample"""
        return self.library.sample_ring_written(self.ring)

    @property
    def state(self) -> int:
        return self.library.sample_ring_ended(self.ring)

    def wait(self, sample: int, seconds: float = 1.0) -> bool:
        """Until all samples before this one are there. False if there will be no more, TimeoutError if they do not come"""
        result = self.library.sample_ring_wait(self.ring, sample, seconds)
        if not result:
            raise TimeoutError(f"no samples for {seconds} s")
        return result > 0

    def address(self, sample: int) -> int:
        """For the DMA. Good for `repeat` samples"""
        return self.library.sample_ring_address(self.ring, sample)

    def intact(self, sample: int) -> bool:
        """This sample and all behind it are still there"""
        return bool(self.library.sample_ring_intact(self.ring, sample))

    def read(self, first: int, count: int) -> np.ndarray:
        """A copy: int16, I and Q in turns"""
        if count > self.repeat:
            raise ValueError(f"only {self.repeat} samples are in one piece")
        samples = np.empty(2 * count, np.int16)
        ctypes.memmove(samples.ctypes.data, self.library.sample_ring_samples(self.ring, first), samples.nbytes)
        if not self.intact(first):
            raise SamplesOverwritten(f"sample {first} is not there any more: the next one is {self.written}, and the ring has room for {self.capacity}")
        return samples

    @property
    def missing(self) -> tuple:
        """The number of gaps, and of samples in all of them"""
        samples = _U64()
        return self.library.sample_ring_gaps(self.ring, ctypes.byref(samples)), samples.value

    @property
    def unlisted(self) -> int:
        """More gaps, whose places the writer does not know"""
        return self.library.sample_ring_unlisted(self.ring)

    def gaps(self, start: int = 0) -> list:
        """From number `start` on, as far as they are still known: only the last KNOWN_GAPS are"""
        number, _ = self.missing
        found, gap = [], _Gap()
        for n in range(max(start, number - KNOWN_GAPS), number):
            if self.library.sample_ring_gap(self.ring, n, ctypes.byref(gap)):
                found.append(Gap(gap.first, gap.count))
        return found
