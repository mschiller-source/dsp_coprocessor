# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The front end in the FPGA: from the ring with the samples of a radio to one ring for each band, with the C code in software/front_end

    front_end = FrontEnd(source.rate, source.center, bits=source.bits)
    rings = make_rings(front_end, source, "/dev/shm/dsp-coproc-band", "/dev/dsp-coproc-bands", first)
    with LiveFrontEnd(Sgdma(hardware), front_end, source, rings, first) as live:
        while live.run(1.0):
            ...

The samples of the bands are those of FrontEnd.packet(), bit for bit.
"""
import ctypes
import functools
from typing import NamedTuple, Union

import numpy as np

from dsp_coproc_python.blocks_1_0 import FirFilter
from dsp_coproc_python.c_library_1_0 import compiled
from dsp_coproc_python.fast_dma_1_0 import Access, ChannelStruct, HardwareStruct
from dsp_coproc_python.gnss.front_end_1_0 import FrontEnd
from dsp_coproc_python.packet_1_0 import COMMON_WORDS, MemoryFormat, PacketHeader
from dsp_coproc_python.sample_ring_1_0 import RingMemory, SampleRing
from dsp_coproc_python.sgdma_1_0 import Sgdma

SOURCES = ("front_end/front_end_1_0.c", "sample_ring/sample_ring_1_0.c", "dsp_dma/dsp_dma_1_0.c")
HEADER_BYTES = 256  # a whole buffer of the DMA, so that the results begin in the next one
BLOCK = 256
_U32, _U64, _POINTER = ctypes.c_uint32, ctypes.c_uint64, ctypes.c_void_p


class _Band(ctypes.Structure):
    _fields_ = [("header", _POINTER), ("phase_step", _U64), ("start", _U32), ("count", _U32), ("results", _U32), ("ring", _POINTER)]


class _Config(ctypes.Structure):
    _fields_ = [("hardware", HardwareStruct), ("from_software", ChannelStruct), ("to_software", ChannelStruct), ("source", _POINTER),
                ("bands", _POINTER), ("number", _U32), ("header_words", _U32), ("phase_word", _U32), ("samples", _U32), ("packets", _U32),
                ("first", _U64), ("timeout", ctypes.c_double)]


class _Counts(ctypes.Structure):
    _fields_ = [("packets", _U64), ("lost", _U64), ("saturated", _U64)]


class Counts(NamedTuple):
    packets: int    # that are done
    lost: int       # packets of one band that came too late, so the results are zeros
    saturated: int  # packets of one band with samples that were too large


@functools.cache
def _library() -> ctypes.CDLL:
    library = ctypes.CDLL(str(compiled(*SOURCES)))
    for name, result, arguments in (("front_end_new", _POINTER, (_POINTER,)), ("front_end_free", None, (_POINTER,)),
                                    ("front_end_run", ctypes.c_int, (_POINTER, ctypes.c_double)), ("front_end_done", _Counts, (_POINTER,))):
        function = getattr(library, name)
        function.restype, function.argtypes = result, arguments
    return library


def make_rings(front_end: FrontEnd, source: SampleRing, file: str, memory: Union[str, RingMemory], first: int = 0, size: int = 0,
               milliseconds: float = 20.0) -> list:
    """One for each band, all in one memory, each with the part of it that its rate needs. So all of them reach back equally far

    file: the names of the rings are this with -0, -1 and so on
    first: the packet that LiveFrontEnd begins with. For a source that runs already: first_packet()
    size: bytes to use. 0 for all of a device. milliseconds: the longest piece that a reader takes
    """
    if not size:
        with open(f"/sys/class/u-dma-buf/{str(memory).rsplit('/', maxsplit=1)[-1]}/size", encoding="ascii") as entry:
            size = int(entry.read(), 0)
    weights = [1 / band.decimation for band in front_end.bands]
    rings, offset = [], 0
    try:
        for n, (band, begin, weight) in enumerate(zip(front_end.bands, front_end.times, weights)):
            part = int(size * weight / sum(weights)) // BLOCK * BLOCK
            rate = front_end.rate / band.decimation
            # In whole blocks, so that the last one also ends in front of the next ring
            repeat = -(-round(rate * milliseconds / 1000) // (BLOCK // 4)) * (BLOCK // 4)
            rings.append(SampleRing.create(f"{file}-{n}", memory, rate, band.center, repeat, size=part, cached=False, offset=offset,
                                           begin=source.begin + begin + first * front_end.new / front_end.rate))
            offset += part
    except BaseException:
        for ring in rings:
            ring.close()
        raise
    return rings


def first_packet(front_end: FrontEnd, source: SampleRing) -> int:
    """The first one that has only samples that are still to come"""
    return -(-source.written // front_end.new)


class LiveFrontEnd:
    """Only one program may write to the rings of the bands. The DMA channels belong to it inside of the with statement

    packets: that can be on their way. More only help if something else keeps this program from running
    timeout: seconds until something has to come back from the FPGA
    """
    PROBLEMS = {-1: "the FPGA has not answered in time", -2: "a DMA channel has stopped", -3: "a block has refused a packet",
                -4: "what has come back is not the answer to the oldest packet"}
    ENDED, TIMEOUT, STOPPED = 1, -1, -2
    EMPTY = 2e-6        # seconds without a packet in the filter, after which there is none in front of it either. Between two it is far less
    STOP_TIMEOUT = 1.0  # seconds

    def __init__(self, dma: Sgdma, front_end: FrontEnd, source: SampleRing, rings: list, first: int = 0, from_software: int = 1,
                 to_software: int = 1, packets: int = 4, timeout: float = 1.0):
        if (source.rate, source.center) != (front_end.rate, front_end.center):
            raise ValueError("the front end is for another rate or another frequency than the samples")
        self.front_end, self.source, self.rings, self.first, self.packets, self.timeout = front_end, source, rings, first, packets, timeout
        jobs = packets * len(front_end.bands)
        self.from_software = dma.from_software(from_software, 2 * jobs + 1, HEADER_BYTES)
        self.to_software = dma.to_software(to_software, 3 * jobs + 1, HEADER_BYTES)
        self.library, self.pointer = _library(), None
        self.access = Access(dma.hardware, self.library)
        self.fir, self.channel = FirFilter(dma.hardware), to_software

    def __enter__(self) -> "LiveFrontEnd":
        for number, converter in enumerate(self.front_end.converters):
            self.fir.load(number, *converter.coefficients)
        self.to_software.start(buffers=False)
        self.from_software.start()
        headers = [self._header(number) for number in range(len(self.rings))]
        bands = (_Band * len(headers))(*(
            _Band(header.ctypes.data, converter.oscillator.to_words()[0], start, converter.overlap + self.front_end.new,
                  self.front_end.new // converter.decimation, ring.ring)
            for header, converter, start, ring in zip(headers, self.front_end.converters, self.front_end.starts, self.rings)))
        config = _Config(self.access.hardware, self.access.channel(self.from_software), self.access.channel(self.to_software), self.source.ring,
                         ctypes.addressof(bands), len(bands), HEADER_BYTES // 8, self.phase_word, self.front_end.new, self.packets, self.first,
                         self.timeout)
        self.pointer = self.library.front_end_new(ctypes.byref(config))
        if not self.pointer:
            self._stop()
            raise ValueError("the C code does not take these settings: the rings may be too small, or in the cache")
        return self

    def __exit__(self, *_) -> None:
        try:
            self._stop()
        finally:
            self.library.front_end_free(self.pointer)
            self.pointer = None

    def _stop(self) -> None:
        # What is still in the blocks has to get out of them, also if this channel has stopped by itself. Else the other one could not stop
        self.to_software.stop(discard=True)
        self.from_software.stop()
        # Both have stopped before the last packets are out of the blocks. Whoever comes next could not load the filter, or would get their rest
        now = self.fir.hardware.now
        end, free = now() + self.STOP_TIMEOUT, now()
        while now() - free < self.EMPTY:
            if self.fir.active_set in range(len(self.rings)):
                free = now()
            if now() > end:
                raise TimeoutError("the filter does not get to the end of a packet, which Sgdma.reset() ends")

    def _header(self, number: int) -> np.ndarray:
        converter, start = self.front_end.converters[number], self.front_end.starts[number]
        hops = converter.hops(number, self.channel, start)
        # Behind the common words, one for each hop, and the gain and the step of the oscillator, whose hop is the first one
        self.phase_word = COMMON_WORDS + len(hops) + 2
        header = np.frombuffer(PacketHeader(hops=hops, memory_format=MemoryFormat.SC16).to_bytes(align=HEADER_BYTES), np.uint64)
        assert header.nbytes == HEADER_BYTES and header[self.phase_word] == converter.oscillator.after(start).to_words()[1]
        return header

    def run(self, seconds: float) -> bool:
        """Works for so long. False when the source has ended, and all that it had is done"""
        state = self.library.front_end_run(self.pointer, seconds)
        self.access.check()
        if state == self.STOPPED:
            for channel in (self.from_software, self.to_software):
                channel.check_running()  # this knows more
        if state < 0:
            raise (TimeoutError if state == self.TIMEOUT else RuntimeError)(self.PROBLEMS[state])
        return state != self.ENDED

    @property
    def counts(self) -> Counts:
        counts = self.library.front_end_done(self.pointer)
        return Counts(counts.packets, counts.lost, counts.saturated)
