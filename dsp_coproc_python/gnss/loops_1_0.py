# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The loops in C for packets_1_0, in the place of those in Python

    tracks = follow_all(samples, jobs, loops=FastFollower)

The C code is in software/gnss_loops, and does all that has to be done for each packet. c_library_1_0 compiles it.
"""
import ctypes
from functools import lru_cache

import numpy as np

from dsp_coproc_python.c_library_1_0 import OPTIONS, compiled
from dsp_coproc_python.fast_dma_1_0 import ChannelStruct, HardwareStruct
from dsp_coproc_python.gnss.tracking_1_0 import Channel, Track
from dsp_coproc_python.tracker_1_0 import NO_SUBCARRIER, OFFSET_STEPS, BOC_1_1, RECORD, Correlator, TrackerChannel

SOURCES = ("gnss_loops/gnss_loops_1_0.c", "gnss_loops/gnss_packets_1_0.c", "dsp_dma/dsp_dma_1_0.c")
TAPS = 6
MOST_PERIODS = 256  # in a packet
PERIOD = np.dtype([("first", "<f8"), ("code_phase", "<f8"), ("doppler", "<f8"), ("turns", "<f8"), ("sums", "<f4", (TAPS, 2))])
NOT_KNOWN = -1


class PacketsConfig(ctypes.Structure):
    """gnss_packets_config"""
    _fields_ = [("hardware", HardwareStruct), ("from_software", ChannelStruct), ("to_software", ChannelStruct), ("header", ctypes.c_void_p),
                *((name, ctypes.c_uint32) for name in ("header_words", "common", "first", "most_packets", "most_records"))]


class _Config(ctypes.Structure):
    _fields_ = [(name, ctypes.c_double) for name in ("rate", "chip_rate", "carrier", "offset", "bandwidth", "spacing", "slope")] + [
        ("correlators", ctypes.c_uint64 * 2), ("secondary", ctypes.c_void_p), ("secondary_chips", ctypes.c_int32), ("chips", ctypes.c_int32),
        ("taps", ctypes.c_int32), ("base_a", ctypes.c_uint16), ("base_b", ctypes.c_uint16), ("stop", ctypes.c_int32)]


@lru_cache
def library(options: tuple = OPTIONS) -> ctypes.CDLL:
    loops = ctypes.CDLL(str(compiled(*SOURCES, options=options)))
    pointer, words = ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint64)
    for name, result, *arguments in (("new", pointer, ctypes.POINTER(_Config), *(ctypes.c_double,) * 3),
                                     ("free", None, pointer),
                                     ("settings", ctypes.c_int, pointer, ctypes.c_uint32, words),
                                     ("take", ctypes.c_int, pointer, pointer, ctypes.c_uint32, ctypes.c_uint8, ctypes.c_double, pointer, ctypes.c_uint32),
                                     ("hopeless", ctypes.c_int, pointer),
                                     ("secondary", ctypes.c_int32, pointer, ctypes.POINTER(ctypes.c_int32)),
                                     ("packets_new", pointer, ctypes.POINTER(PacketsConfig)),
                                     ("packets_free", None, pointer),
                                     ("packets_send", ctypes.c_int, pointer, pointer, ctypes.c_uint32, ctypes.c_uint64, ctypes.c_uint32, ctypes.c_double),
                                     ("packets_take", ctypes.c_int, pointer, ctypes.c_double, pointer, ctypes.c_uint32, pointer, ctypes.c_double)):
        function = getattr(loops, f"gnss_{name}")
        function.restype, function.argtypes = result, arguments
    return loops


class FastFollower:
    """One satellite, as Follower of packets_1_0. It begins where this Channel does, and only uses it to make the Track"""

    def __init__(self, channel: Channel, bases: tuple, stop: bool):
        self.channel, self.loops = channel, library()
        signal = channel.signal
        shape = BOC_1_1 if signal.boc else NO_SUBCARRIER
        words = [0, 0]
        for number, tap in enumerate(signal.taps):
            words[number // 4] |= Correlator(round(tap.offset * OFFSET_STEPS), tap.code, shape).to_bits() << 16 * (number % 4)
        signs = None if channel.signs is None else np.asarray(channel.signs, np.int8)
        config = _Config(channel.rate, signal.chip_rate, channel.carrier, channel.offset, channel.bandwidth, signal.spacing, signal.slope,
                         tuple(words), None if signs is None else signs.ctypes.data, 0 if signs is None else len(signs), signal.chips,
                         len(signal.taps), *bases, stop)
        self.satellite = self.loops.gnss_new(config, channel.first, channel.code_phase, channel.doppler)
        if not self.satellite:
            raise ValueError("the loops in C do not take this signal")
        self.words = (ctypes.c_uint64 * 8)()
        self.periods = np.zeros(MOST_PERIODS, PERIOD)
        self.measured = []

    def __del__(self):
        if getattr(self, "satellite", None):
            self.loops.gnss_free(self.satellite)
            self.satellite = None

    @property
    def hopeless(self) -> bool:
        return bool(self.loops.gnss_hopeless(self.satellite))

    def settings(self, count: int) -> TrackerChannel:
        """For the next packet, with so many samples"""
        if self.loops.gnss_settings(self.satellite, count, self.words):
            raise RuntimeError("the loops in C have no settings: too many packets wait, or the block cannot work with them")
        return TrackerChannel.from_words(list(self.words))

    def take(self, records: np.ndarray, scale: float) -> None:
        """The records of the oldest packet that has none yet. scale: from a sum to that of the samples as they were"""
        records = np.ascontiguousarray(records, RECORD)
        channel = int(records["channel"][0]) if len(records) else 0
        count = self.loops.gnss_take(self.satellite, records.ctypes.data, len(records), channel, scale, self.periods.ctypes.data, MOST_PERIODS)
        if count < 0:
            raise RuntimeError("the loops in C do not take these records")
        self.add(self.periods[:count])

    def add(self, periods: np.ndarray) -> None:
        """What the loops in C have measured. It is copied"""
        self.measured.append(periods.copy())

    def track(self) -> Track:
        """The same as that of the Channel in Python"""
        channel, sign = self.channel, ctypes.c_int32()
        measured = np.concatenate([np.zeros(0, PERIOD), *self.measured])
        sums = measured["sums"][:, :len(channel.signal.taps)].astype("<f4").copy()
        channel.measured.extend(np.stack([measured[name] for name in ("first", "code_phase", "doppler", "turns")], axis=1).ravel().tolist())
        channel.sums.frombytes(sums.tobytes())
        channel.taken += len(measured)
        place = self.loops.gnss_secondary(self.satellite, sign)
        channel.secondary, channel.sign = None if place == NOT_KNOWN else place, sign.value
        self.measured = []
        return channel.track()
