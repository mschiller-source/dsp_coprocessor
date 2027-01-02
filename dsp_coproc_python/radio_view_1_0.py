# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The radio in a web browser: spectrum and waterfall, its settings, and what its GPS receiver says. See docs/radio_view.md

    python -m dsp_coproc_python.radio_view_1_0 --listen 192.0.2.1:8080 --memory /dev/shm/bands --gps radio.nmea --control /dev/shm/radio-control

It runs beside usrp_source on the same computer, and only reads the rings that this one writes. There is no password: whoever can reach the port sees where
the antenna is and can tune the radio, unless it is started with --view-only. So this is only for a network where you trust everybody.
"""
import argparse
import base64
import collections
import contextlib
import ctypes
import errno
import io
import ipaddress
import json
import math
import mmap
import os
import re
import select
import signal
import socket
import socketserver
import stat
import subprocess
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Callable, NamedTuple, Optional
from urllib.parse import parse_qs, quote, urlsplit

import numpy as np

from dsp_coproc_python import analysis_1_0 as analysis
from dsp_coproc_python.c_library_1_0 import compiled
from dsp_coproc_python.gnss.nmea_1_0 import NEWEST, Latest
from dsp_coproc_python.radio_lease_1_0 import Leases
from dsp_coproc_python.radio_status_1_0 import Status
from dsp_coproc_python.radio_status_1_0 import number as said_number
from dsp_coproc_python.recordings_1_0 import ANTENNA, Recordings, RecordingsHandler, Refused
from dsp_coproc_python.sample_ring_1_0 import FAILED, KNOWN_GAPS, RUNS, SOURCES, RingMemory, SampleRing, connector_name, connector_names
from dsp_coproc_python.zoom_1_0 import Filter, Layout, benchmark, narrowest_span, plan, prepare

PAGE = Path(__file__).resolve().parent / "radio_view"
FILES = {"/": ("radio_view_1_0.html", "text/html"), "/radio_view_1_0.css": ("radio_view_1_0.css", "text/css"),
         "/radio_view_1_0.js": ("radio_view_1_0.js", "text/javascript"),
         "/recordings_1_0.css": ("recordings_1_0.css", "text/css"), "/recordings_1_0.js": ("recordings_1_0.js", "text/javascript"),
         "/analysis_1_0.css": ("analysis_1_0.css", "text/css"), "/analysis_1_0.js": ("analysis_1_0.js", "text/javascript"),
         "/status_1_0.css": ("status_1_0.css", "text/css"), "/status_1_0.js": ("status_1_0.js", "text/javascript")}
# Nothing on the page may come from another computer, and no other page may show this one inside itself
HEADERS = {"Content-Security-Policy": "default-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'", "X-Content-Type-Options": "nosniff",
           "Referrer-Policy": "no-referrer", "Cache-Control": "no-cache", "X-Frame-Options": "DENY"}

WIDE_RATE = 61.44e6                        # of the stream that the channelizer makes the bands of
BAND_RATES = (15.36e6, 5.12e6, 10.24e6)
MOST_PPM = 50                              # that the correction of the clock can do
BINS, RATES = (256, 512, 1024, 2048, 4096), (1, 2, 5, 10)
FULL_SCALE = 32768.0
LOW, STEP = -120.0, 0.5                    # dB: of the value 0 in a spectrum, and from one value to the next
WINDOW = (0.35875, -0.48829, 0.14128, -0.01168)  # Blackman-Harris: what is beside a carrier is 92 dB below it, and between two bins it is 0.8 dB too weak
SHARE = 0.12                               # of one core, for all of this program. The transforms get what the rest does not need
BATCH = 32768                              # samples that are transformed in one go. More would not fit into the cache of a small processor
TICK = 0.1                                 # seconds: the samples of so much time are looked at together
# Of a zoom, seconds: the longest time of samples in one transform, how old the samples may be that are filtered, the time of one call of the filter while
# others wait, and what is planned from one update to the next at most. That can get 1.5 times longer, if others come, before the shown part is made wider, and
# 1 / PAID times longer for a while. And STEADY: the speed of the filters is a mean over so many, because it changes with what else the computer does
LONGEST_TRANSFORM, LATE, CALL, SLOWEST, STEADY = 0.5, 0.25, 4e-3, 2.5, 10.0
# Who has just chosen a range should see it at once. So its first picture is out of samples that are in the ring already, of so many seconds at least. The
# processor does that in advance, and also chooses the filters: for all together what they get in so many seconds, and for one of them so many seconds before
# the others have a turn. Until that is paid back, all get only this part of their share
FIRST, AHEAD, TURN, PAID = 0.2, 4.0, 0.02, 0.75
STAY = 1.0                                 # seconds that all is kept after the last page has gone. Often it only comes again with another range
FLOOR = -150.0                             # dB: the lowest value of a zoom, where noise is spread over more bins. Without a zoom it is LOW
STANDSTILL = 2.0                           # seconds without a sample, after which the program with the radio does not run
SILENT = 10.0                              # seconds without a sentence, after which the last position is none any more
OLD = 30.0                                 # seconds, also for the satellites and the oscillator, which come less often

MOST_VIEWERS, MOST_CONNECTIONS = 8, 64
PLACE_TIME = 0.3                           # seconds that a new viewer waits for a place. Who wants another range comes again just when he has left his own
PATIENCE = 10.0                            # seconds that a browser has to send its request, or to take an event
WAITING = 1 << 16                          # bytes of events that wait for a viewer, in Linux. The rest is only ever the newest event of each kind
LONGEST = 10000                            # bytes in a request with settings
STATE_TIME, CHANGE_TIME = 3.0, 60.0        # seconds for an answer of the program with the radio


def event(kind: str, content: dict) -> bytes:
    return f"event: {kind}\ndata: {json.dumps(content, allow_nan=False, separators=(',', ':'))}\n\n".encode()


# ---------------------------------------------------------------- samples ----------------------------------------------------------------

class Ring:
    """One ring, only for reading"""

    def __init__(self, path: str, memory: str):
        self.identity = self.identity_of(path)
        if stat.S_ISCHR(os.stat(memory).st_mode):
            self.ring = SampleRing.open(path, memory, cached=False)     # What another program writes there is not in our part of the cache
        else:
            # Only for reading, so a mistake here cannot change a sample. And it does not make the file if there is none yet
            with open(memory, "rb") as file:
                self.bytes = np.frombuffer(mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ), np.uint8)
            self.ring = SampleRing.open(path, RingMemory(self.bytes.ctypes.data, len(self.bytes), 0, None, None))
        # Without those that are there twice
        count = 2 * self.ring.capacity
        self.samples = np.frombuffer((ctypes.c_int16 * count).from_address(self.ring.library.sample_ring_samples(self.ring.ring, 0)), np.int16)
        self.rate, self.center, self.bits, self.capacity = self.ring.rate, self.ring.center, self.ring.bits, self.ring.capacity
        self.connector = connector_name(self.ring.connector)               # None: the program that writes there has not said it
        self.written = self.ring.written
        self.gaps, self.known, self.unsure = collections.deque(), 0, 0     # unsure: before this sample there can be other gaps
        self.level: Optional[float] = None
        self.look()

    @staticmethod
    def identity_of(path: str) -> tuple:
        """Another program that begins makes another file"""
        info = os.stat(path)
        return info.st_dev, info.st_ino, info.st_ctime_ns

    def close(self) -> None:
        self.samples = None
        self.ring.close()

    def look(self) -> None:
        """First what is written, then the gaps: so all gaps before the last sample are known"""
        self.written = self.ring.written
        number, _ = self.ring.missing
        if number != self.known:
            new = self.ring.gaps(self.known)
            if len(new) < number - self.known:    # There were more than the ring remembers. Zeros can be anywhere before those that it knows
                self.unsure = new[0].first if new else self.written
            self.gaps.extend(new)
            self.known = number
        while self.gaps and (len(self.gaps) > 2 * KNOWN_GAPS or self.gaps[0].first + self.gaps[0].count < self.written - self.capacity):
            gap = self.gaps.popleft()
            self.unsure = max(self.unsure, gap.first + gap.count)

    def pieces(self, first: int, count: int, size: int, random: np.random.Generator) -> np.ndarray:
        """Where up to `count` pieces of this size begin, over all of the samples from `first` on, but not in gaps. Not at regular distances: something
        that comes every millisecond would be in all of them, or in none"""
        first = max(first, self.unsure)
        count = min(count, (self.written - first) // size)
        if count < 1:
            return np.zeros(0, np.int64)
        part = (self.written - first) / count
        places = first + (np.arange(count) * part + random.random(count) * (part - size)).astype(np.int64)
        for gap in self.gaps:
            places = places[(places + size <= gap.first) | (places >= gap.first + gap.count)]
        return places

    def copy(self, places: np.ndarray, buffer: np.ndarray) -> bool:
        """Pieces of the size of the buffer's rows. False if they were not there any more. buffer: of any type of numbers, I and Q in turns"""
        size = buffer.shape[1]
        for row, place in zip(buffer, (2 * (places % self.capacity)).tolist()):
            part = self.samples[place:place + size]
            row[:len(part)], row[len(part):] = part, self.samples[:size - len(part)]     # The end of the ring can be in it
        return self.still(int(places[0]))

    def still(self, place: int) -> bool:
        """This sample and those behind it were there until now. To ask after they were read"""
        # Another program may write into the same memory after this one has ended
        return self.ring.intact(place) and self.ring.state == RUNS

    def gap_from(self, place: int) -> tuple:
        """The first gap from here on, or that this sample is in: where it begins and ends"""
        if place < self.unsure:
            return place, self.unsure
        return next(((gap.first, gap.first + gap.count) for gap in self.gaps if gap.first + gap.count > place), (math.inf, math.inf))

    def measure(self, random: np.random.Generator) -> None:
        """The level as usrp_source says it: of I and Q alone. A carrier of full scale has -3 dB"""
        buffer = np.empty((32, 512), np.float32)
        places = self.pieces(self.written - int(min(self.written, self.capacity / 2, self.rate)), len(buffer), buffer.shape[1] // 2, random)
        buffer = buffer[:len(places)]
        if len(places) and self.copy(places, buffer):
            self.level = max(LOW, 10 * math.log10(float(np.mean(np.square(buffer))) / FULL_SCALE ** 2 + 1e-20))


class RingSet:
    """The rings that go together: those of the three bands, or that of the wide stream"""

    def __init__(self, mode: str, paths: list, memory: str):
        self.mode, self.paths, self.memory = mode, paths, memory
        self.rings, self.identities, self.file, self.problem = [], None, None, None     # file: which one the memory was
        self.moved, self.written = -math.inf, 0     # when there were new samples the last time
        self.runs = False                           # as look() found it, so that all that is said about one look fits together

    def close(self) -> None:
        for ring in self.rings:
            ring.close()
        self.rings, self.identities, self.file, self.runs = [], None, None, False

    def look(self) -> None:
        try:
            identities = [Ring.identity_of(path) for path in self.paths]
        except OSError:                 # Those that somebody has deleted can still be written
            identities = self.identities
        try:
            file = Ring.identity_of(self.memory)[:2]
        except OSError:
            file = self.file
        # Another memory than before: the old one was deleted, and is only free when nobody has it open any more, also for rings that are not in use now
        if identities is not None and (identities, file) != (self.identities, self.file):
            self._open(identities, file)
        for ring in self.rings:
            ring.look()
        if self.rings and self.rings[0].written != self.written:
            self.moved, self.written = time.monotonic(), self.rings[0].written
        self.runs = self.states == {RUNS} and time.monotonic() - self.moved < STANDSTILL

    def _open(self, identities: list, file: Optional[tuple]) -> None:
        self.close()
        self.moved, self.problem = -math.inf, None
        try:
            for path in self.paths:
                self.rings.append(Ring(path, self.memory))
        except (OSError, ValueError) as problem:
            self.close()
            self.identities, self.file = identities, file    # not again before there are others
            if getattr(problem, "errno", None) == errno.EPROTO:
                self.problem = f"the samples of {self.paths[0]} are not in {self.memory}: see --memory"
            elif not os.path.exists(self.memory):
                self.problem = f"there is no {self.memory} with the samples: see --memory"
            else:
                self.problem = str(problem)
            return
        self.identities, self.file = [ring.identity for ring in self.rings], file
        self.written = self.rings[0].written
        with contextlib.suppress(TimeoutError):    # So that it is known at once if somebody writes there
            self.rings[0].ring.wait(self.written + 1, 0.1)

    @property
    def states(self) -> set:
        return {ring.ring.state for ring in self.rings}

    @property
    def age(self) -> tuple:
        """The larger, the better: samples that come, or else what was made last"""
        return self.runs, max((made for _, _, made in self.identities or []), default=0)

    @property
    def trouble(self) -> Optional[str]:
        if self.runs:
            return None
        if not self.rings:
            return self.problem
        if FAILED in self.states:
            return "the program with the radio has ended because of a problem with the radio"
        if self.states != {RUNS}:
            return "the program with the radio has ended"
        return "no new samples come: the program with the radio stands still, or was killed"


class Choice(NamedTuple):
    channel: int
    bins: int
    rate: int
    low: Optional[int] = None              # Hz: the range for a zoom
    high: Optional[int] = None


class Spectrum:
    """What all viewers with the same choice see. mean and peak are of single transforms that are spread over the time from one event to the next"""
    borrowed, hurries = 0.0, False           # by take(): seconds of the processor in advance, and whether it only stopped to let the others go on

    def __init__(self, choice: Choice):
        self.choice = choice
        self.random = np.random.default_rng()
        self.ring: Optional[Ring] = None
        self.begun, self.next = 0.0, 0
        self.sum, self.peak, self.count, self.looked = np.zeros(choice.bins), np.zeros(choice.bins, np.float32), 0, 0     # looked: samples
        self._transform_of(choice.bins, choice.bins, max(1, BATCH // choice.bins))

    def _transform_of(self, points: int, samples: int, rows: int) -> None:
        """samples: that one transform needs. rows: transforms in one go"""
        n = 2 * np.pi * np.arange(points) / points
        window = sum(factor * np.cos(k * n) for k, factor in enumerate(WINDOW))
        self.window = (window / (window.sum() * FULL_SCALE)).astype(np.float32)
        self.buffer, self.samples = np.empty((rows, points), np.complex64), samples
        self.cost = 5e-8 * points                # seconds of the processor for one transform. It is measured all the time

    def _begin(self) -> None:
        self.sum[:], self.peak[:], self.count, self.looked = 0, 0, 0, 0

    def _join(self, ring: Ring, now: bool) -> None:
        """now: begin with the newest samples that are there. If these are enough, it is time for the first event at once"""
        past = min(FIRST, ring.written / ring.rate) if now else 0.0
        self.ring, self.next, self.begun = ring, ring.written - int(past * ring.rate), time.monotonic() - 1 / self.choice.rate + FIRST - past
        self._begin()

    def take(self, ring: Ring, share: float, part: float = 1.0, spare: float = 0.0) -> float:
        """The samples since the last time, as many as this share of a core can do. Returns the seconds that this took of the processor. part: of the share
        that it gets now. spare: seconds of the processor that it may use in advance"""
        begin, new = time.thread_time(), ring is not self.ring
        if new:
            self._join(ring, FIRST * share <= spare)
        first, self.next = max(self.next, ring.written - ring.capacity * 3 // 4), ring.written
        done = self._pieces(ring, first, max(1, int(share * part * (ring.written - first) / ring.rate / self.cost)))
        used = time.thread_time() - begin
        if done:
            self.cost += 0.2 * (used / done - self.cost)
        self.borrowed = used if new else 0.0
        return used

    def _pieces(self, ring: Ring, first: int, count: int) -> int:
        """Up to so many transforms, of samples from `first` on. Returns how many"""
        before, places = self.count, ring.pieces(first, count, self.samples, self.random)
        for start in range(0, len(places), len(self.buffer)):
            part = places[start:start + len(self.buffer)]
            buffer = self.buffer[:len(part)]
            if not self._read(ring, part, buffer):
                break
            self._add(buffer)
            self.looked += len(part) * self.samples
        return self.count - before

    def _read(self, ring: Ring, places: np.ndarray, buffer: np.ndarray) -> bool:
        return ring.copy(places, buffer.view(np.float32))

    def _shown(self, result: np.ndarray) -> np.ndarray:
        """The power of the bins, out of the results of transforms"""
        return np.square(result.real) + np.square(result.imag)

    def _add(self, points: np.ndarray) -> None:
        power = self._shown(np.fft.fft(points * self.window, axis=1))
        self.sum += power.sum(axis=0)
        np.maximum(self.peak, power.max(axis=0), out=self.peak)
        self.count += len(points)

    def _describe(self) -> dict:
        """What an event has besides the values"""
        return {"channel": self.choice.channel, "center": self.ring.center, "rate": self.ring.rate}

    def _scale(self, mean: np.ndarray) -> tuple:
        return LOW, STEP

    def event(self, now: float) -> Optional[bytes]:
        """If it is time for one, and there were samples"""
        period, result = 1 / self.choice.rate, None
        if self.ring is None or now - self.begun < period - TICK / 4:
            return None
        if self.count:
            mean, peak = (10 * np.log10(np.fft.fftshift(power) + 1e-20) for power in (self.sum / self.count, self.peak))
            low, step = self._scale(mean)
            about = self._describe()
            result = event("spectrum", {
                **{name: about.pop(name) for name in ("channel", "center", "rate")}, "connector": self.ring.connector, "bins": self.choice.bins,
                "time": round(time.time(), 3),
                "seconds": round(self.looked / self.ring.rate, 6), "low": low, "step": step,
                **{name: base64.b64encode(np.clip(np.rint((level - low) / step), 0, 255).astype(np.uint8).tobytes()).decode()
                   for name, level in (("mean", mean), ("peak", peak))}, **about})
        self.begun = max(self.begun + period, now - period / 2)
        self._begin()
        return result


class Zoom(Spectrum):
    """A part of a channel, with a finer resolution. If one transform needs few samples, they are in pieces as without a zoom. If it needs many, a filter runs
    over the samples as they come, a part at each look, and what it leaves is transformed again and again. When it cannot keep up, it leaves out the samples in
    between two transforms, never some inside of one"""
    # Seconds of the processor for one sample in the filters. Each zoom measures its own, and this one is the last of any, for the plan of the next one
    speed = 5e-9

    def take(self, ring: Ring, share: float, part: float = 1.0, spare: float = 0.0) -> float:
        begin, self.hurries, self.borrowed = time.thread_time(), False, 0.0
        if ring is not self.ring:
            self._begin()
            if spare < 0:        # Somebody asks for one range after the other. All of them together have to wait, or their plans would take the processor
                return 0.0
            self.ring, self.last, self.distance = ring, None, None       # when the last event was, and the usual time from one to the next
            self.seen, self.saved = ring.written, 0.0                    # saved: seconds of the processor that it may use. Less than 0 after it had to use more
            self._plan(share, True)
            # What it may use in advance, for all of the first picture or not at all. 0 as soon as there is one
            needed = max(self.cost, FIRST * share)
            self.ahead = 1.5 * needed if needed <= spare else 0.0
            self._join(ring, self.ahead > 0)
        elif spare >= 0 and self._needs_another_plan(share):
            self._plan(share)
        planned, begin = time.thread_time() - begin, time.thread_time()
        self.share, ahead = share * part, self.ahead
        self.saved += self.share * (ring.written - self.seen) / ring.rate
        self.saved = min(self.saved, max(2 * TICK * share, 0 if self.follows else 1.5 * self.cost))     # Nothing piles up while there is nothing to do
        self.seen = ring.written
        if self.follows:
            self._follow(ring, self.share, begin)
        else:
            count, first = int((self.saved + self.ahead) / self.cost), max(self.next, ring.written - ring.capacity * 3 // 4)
            if count > 0 and ring.written - first >= self.samples:
                self.next, start = ring.written, time.thread_time()
                if done := self._pieces(ring, first, count):
                    self.ahead = 0.0
                    self.cost += 0.2 * ((time.thread_time() - start) / done - self.cost)
        used = time.thread_time() - begin
        more = min(ahead, max(0.0, used - self.saved))
        self.saved, self.ahead = self.saved + more - used, max(0.0, self.ahead - more)
        self.borrowed = planned + more             # A plan is always in advance, so that it is paid back also if nobody waits for the picture
        return planned + used

    def _longest(self, share: float, ring: Ring) -> float:
        """How many samples one transform may take"""
        # With 65536 there always is a filter. So a first guess of its speed that was far too low cannot stay, because it is measured
        return min(LONGEST_TRANSFORM * ring.rate, ring.capacity / 4, max(1 << 16, SLOWEST * share / self.speed))

    def _needs_another_plan(self, share: float) -> bool:
        """If one transform may take many more or less samples than before, because pages have come or gone, or other programs"""
        longest, rest = self._longest(share, self.ring), 0
        if self.longest / 1.5 < longest < self.longest * 1.5:
            return False
        if not self.limited and self.samples <= longest:
            self.longest = longest
            return False
        # What has begun comes to its end first, if all of a new transform would not be ready before the rest of it
        if self.place is not None:
            rest = max(0, self.layout.points - self.got) * self.layout.decimation
        return rest > longest or not rest and not self.count

    def _plan(self, share: float, measures: bool = False) -> None:
        bins, ring, self.share = self.choice.bins, self.ring, share
        end, low, high = ring.rate / 2, self.choice.low - ring.center, self.choice.high - ring.center
        # In a picture of the channel the first and the last bin go beyond its ends by half a bin
        beyond, low, high = max(-end - low, high - end), max(low, -end), min(high, end)
        inside = beyond <= ring.rate / bins / 2 and low < high
        for _ in range(2):      # The first time may only show how fast the filters are
            self.longest = self._longest(share, ring)
            self.layout = plan(bins, ring.rate, low, high, self.longest) if inside else Layout(bins, bins, (), 0)
            self.limited = inside and bins * ring.rate / (high - low) > narrowest_span(self.longest)
            self.filter = Filter(self.layout) if self.layout.stages else None
            if measures and self.filter:
                self._measure()
            if self.longest <= 1.2 * self._longest(share, ring):
                break
        samples, points = self.layout.samples, self.layout.points
        self.order, self.correction = self.layout.order(), self.layout.correction().astype(np.float32)
        self.follows = self.filter is not None and (samples * self.speed > CALL or samples > ring.rate * TICK / 2)
        self._transform_of(points, samples, 1 if self.follows else max(1, min(BATCH // points, int(CALL / (samples * self.speed)))))
        self.cost += samples * self.speed if self.filter else 0
        self._begin()
        self.place = None                        # of the next sample for the filter, while there is one that follows the samples
        # What goes through the filter in one go: half of a transform at most, because there is one after each half
        self.part = int(min(CALL / self.speed, points // 2 * self.layout.decimation))
        self.points = np.empty(points + self.part // self.layout.decimation + 1, np.complex64)

    def _measure(self) -> None:
        """How fast the filters are, with samples of this ring: they can be in memory without a cache"""
        # So many samples that it takes about 1 ms, if the last guess was right
        count = min(self.layout.samples, self.ring.written, self.ring.capacity // 2, max(1 << 14, min(1 << 18, int(CALL / 4 / self.speed))))
        if count >= 1 << 12:
            room, begin = np.empty(count // self.layout.decimation + 1, np.complex64), time.thread_time()
            self.filter.take(self.ring.samples, self.ring.written - count, count, room)
            self.speed = Zoom.speed = (time.thread_time() - begin) / count

    def _read(self, ring: Ring, places: np.ndarray, buffer: np.ndarray) -> bool:
        if self.filter is None:
            return super()._read(ring, places, buffer)
        self.filter.pieces(ring.samples, places, buffer)
        return ring.still(int(places[0]))

    def _shown(self, result: np.ndarray) -> np.ndarray:
        return super()._shown(result[:, self.order]) * self.correction

    def _follow(self, ring: Ring, share: float, begin: float) -> None:
        """As many of the next samples as there is time for. begin: when this look began, in time of the processor"""
        points, decimation = self.layout.points, self.layout.decimation
        least = min(self.part, max(4 * decimation, 1 << 12))     # less than that is not worth a call
        while True:
            used = time.thread_time() - begin
            left = self.saved + self.ahead - used
            if self.ahead and used > TURN:
                self.hurries = True
                return
            if self.place is None:
                if left <= 0:
                    return
                # So that the last sample of the first transform has just come when it is its turn. Which is now, if it may work in advance
                early = self.samples + least if self.ahead else self.samples * max(0.0, 1 - self.speed * ring.rate / share)
                self._start(max(0, ring.written - int(min(early, ring.capacity / 2))))
                while (gap := ring.gap_from(self.place))[1] <= ring.written:
                    self.place = gap[1]
            gap, end = ring.gap_from(self.place)
            if gap - self.place < least:
                self._start(end)
                continue
            behind = ring.written - self.place
            # What is half a ring behind has to go on, also if there is no time for it. Else it would be written over, and all was for nothing
            count = int(min(behind, gap - self.place, self.part, max(left / self.speed, behind - ring.capacity / 2)))
            if count < least:
                return
            now = time.thread_time()
            new = self.filter.take(ring.samples, self.place, count, self.points[points:])
            now = time.thread_time() - now
            self.speed += min(1.0, now / (STEADY * share)) * (now / count - self.speed)
            if not ring.still(self.place):
                self.place = None
                return
            self.place += count
            self.got, self.fresh = self.got + new, self.fresh + new
            self.points[:points] = self.points[new:new + points]
            due = not self.count and self.fresh >= points // 16 and time.monotonic() - self.begun >= 1 / self.choice.rate - TICK / 4
            if self.got >= points and (self.fresh >= points // 2 or due):
                self._add(self.points[None, :points])
                self.looked += min(self.fresh * decimation, self.samples)
                self.fresh = 0
                # If it cannot keep up, there is nothing to do after a picture in advance until it is time to begin the next one
                waits, self.ahead = self.ahead and self.speed * ring.rate > share, 0.0
                if waits or ring.written - self.place > min(LATE * ring.rate, ring.capacity / 4):
                    self.place = None

    def _start(self, place: int) -> None:
        self.place, self.got, self.fresh = place, 0, 0      # got: points that follow each other. fresh: those that were in no transform yet
        self.filter.begin()

    def event(self, now: float) -> Optional[bytes]:
        """As soon as there is a transform, if there was none when it was time"""
        result = super().event(now) if self.count else None
        if result:
            if self.last is not None:
                self.distance = now - self.last if self.distance is None else self.distance + 0.3 * (now - self.last - self.distance)
            self.last = now
        return result

    def _scale(self, mean: np.ndarray) -> tuple:
        """Without a strong carrier the steps are as fine as without a zoom"""
        low = max(FLOOR, min(LOW, 10.0 * math.floor(mean.min() / 10)))
        return low, max(STEP, math.ceil((10 * math.log10(self.peak.max() + 1e-20) - low) / 25.5) / 10)

    def _describe(self) -> dict:
        width, period = self.ring.rate / self.layout.span, 1 / self.choice.rate
        # Seconds for one more update, with this share of the processor. If the filters can keep up with the samples, any number of updates is possible
        needed, load = self.cost / self.share, self.speed * self.ring.rate / self.share
        if self.follows:
            needed = self.samples * self.speed / self.share if load > 1 else 0.0
        if self.distance is not None and (needed > period or self.follows and load > 0.6):    # So that nothing jumps when it only just keeps up
            needed = self.distance if self.distance > 1.2 * period else 0.0
        period = max(period, needed)
        narrowest = self.choice.bins * self.ring.rate / narrowest_span(self.longest)
        digits = 10 ** max(0, math.floor(math.log10(narrowest)) - 2)
        return {"channel": self.choice.channel, "center": round(self.ring.center + self.layout.shift * width, 3), "rate": round(self.choice.bins * width, 3),
                "zoom": self.layout.span > self.choice.bins, "period": round(period, 2), "narrowest": math.ceil(narrowest / digits) * digits}


# ------------------------------------------------------------- settings and GPS -------------------------------------------------------------

CORRECTIONS, GEARS = ("off", "gps", "fixed"), ("fixed", "fast", "slow")


class Correction(NamedTuple):
    """Of the clock, as the program with the radio says it. None: not known, or not there"""
    mode: str                              # off, gps or fixed. While the radio is in the mode `wide`, it is for later
    there: Optional[bool]                  # whether this radio can do it
    ppm: Optional[float]                   # in use
    gear: Optional[str]
    seconds: Optional[int]                 # of GPS that ppm stands on
    known_ppm: Optional[float]             # what GPS has said about the oscillator, also while the correction is off
    known_seconds: Optional[int]
    most: int = MOST_PPM

    @classmethod
    def of(cls, values: dict) -> Optional["Correction"]:
        """None if the program is older than this"""
        if values.get("correct") not in CORRECTIONS:
            return None
        now = {} if values["correct"] == "off" else values
        ppm, known = (said_number(words, name, -MOST_PPM, MOST_PPM) for words, name in ((now, "ppm"), (values, "known_ppm")))
        seconds, known_seconds = (said_number(words, name, 0, 1e9, 0) for words, name in ((now, "gps_seconds"), (values, "known_seconds")))
        return cls(values["correct"], {"1": True, "0": False}.get(values.get("correct_there")), ppm, now["gear"] if now.get("gear") in GEARS else None,
                   None if seconds is None else int(seconds), known, None if known is None or known_seconds is None else int(known_seconds))


class PowerSaving(NamedTuple):
    """In the FPGA of the radio, as the program with the radio says it"""
    on: bool
    there: Optional[bool]                  # whether this radio can do it. None: not known

    @classmethod
    def of(cls, values: dict) -> Optional["PowerSaving"]:
        """None if the program is older than this"""
        if values.get("power_saving") not in ("on", "off"):
            return None
        return cls(values["power_saving"] == "on", {"1": True, "0": False}.get(values.get("power_saving_there")))


class Connector(NamedTuple):
    """Where the samples come into the radio, as the program with the radio says it. The names are those of connector_names()"""
    now: str
    all: list                              # that this radio has
    bands_on_b: Optional[bool]             # whether its FPGA can make the bands from RF B. None: not known
    connected: dict                        # connector -> the name of its antenna, and the gain in dB that this one needs, or None

    @classmethod
    def of(cls, values: dict) -> Optional["Connector"]:
        """None if the program is older than this"""
        known, connected = connector_names(), {}
        if values.get("connector") not in known:
            return None
        for part in values.get("connected", "").split(","):
            connector, antenna, gain = (part.split(":") + ["", ""])[:3]
            if connector in known and ANTENNA.fullmatch(antenna):
                connected[connector] = {"name": antenna, "gain": said_number({"gain": gain}, "gain", 0, 200)}
        there = values.get("connectors", "").split(",")
        return cls(values["connector"], [name for name in known if name in there or name == values["connector"]],
                   {"1": True, "0": False}.get(values.get("bands_on_b_there")), connected)


class State(NamedTuple):
    """What the program with the radio says about itself"""
    mode: str
    center: int
    rate: int
    gain: float
    least_gain: float
    most_gain: float
    least_center: int
    most_center: int
    bits: int
    band0: int
    band1: int
    band2: int
    busy: int
    correction: Optional[Correction] = None        # not from a program that is older than this, as the next two
    power_saving: Optional[PowerSaving] = None
    connector: Optional[Connector] = None

    @classmethod
    def of(cls, line: str) -> "State":
        """ValueError if it is not a state"""
        word, *rest = line.split()
        values, names = dict(part.partition("=")[::2] for part in rest), [name for name in cls._fields if name not in cls._field_defaults]
        if word != "ok" or not set(names) <= set(values) or values["mode"] not in ("bands", "wide"):
            raise ValueError(f"no state: {line[:200]}")
        kinds = cls.__annotations__
        numbers = {name: values[name] if kinds[name] is str else kinds[name](float(values[name])) for name in names}
        return cls(**numbers, correction=Correction.of(values), power_saving=PowerSaving.of(values), connector=Connector.of(values))

    @property
    def bands(self) -> list:
        return [self.band0, self.band1, self.band2]


class Control:
    """The settings of the radio, over the socket of usrp_source --control"""

    def __init__(self, path: Optional[str], changed: Callable):
        self.path, self.changed = path, changed
        self.state: Optional[State] = None
        self.problem: Optional[str] = None
        self.changing, self.changes = False, 0
        self.one = threading.Lock()   # change at a time

    def ask(self, line: str, seconds: float) -> str:
        """A connection for each question, so it does not matter if the program was started again. OSError if there is no answer"""
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(seconds)
            connection.connect(self.path)
            connection.sendall(line.encode() + b"\n")
            answer, end = b"", time.monotonic() + seconds
            while not answer.endswith(b"\n"):
                part = connection.recv(4096)
                if not part or len(answer) > 4096 or time.monotonic() > end:
                    raise OSError("the answer has no end")
                answer += part
            return answer.decode("utf-8", "replace").strip()

    def reason(self, problem: Exception) -> str:
        if isinstance(problem, PermissionError):
            return f"the settings cannot be changed: {self.path} belongs to another user. Start both programs as the same one"
        return f"the settings cannot be changed: no program with a radio answers at {self.path}"

    def look(self) -> None:
        """In a thread of its own, because an answer can take long"""
        if self.path is None:
            return
        before, changes = (self.state, self.problem), self.changes
        try:
            now = State.of(self.ask("state", STATE_TIME)), None
        except (OSError, ValueError) as problem:
            now = None, self.reason(problem)
        if self.changing or self.changes != changes:   # Then change() knows better
            return
        self.state, self.problem = now
        if now != before:
            self.changed()

    def settings(self) -> Optional[dict]:
        """Asked now, in the words of change(). None if no radio answers"""
        try:
            state = State.of(self.ask("state", STATE_TIME))
        except (OSError, ValueError, TypeError):
            return None
        return {"mode": state.mode, "center": state.center, "bands": state.bands, "gain": state.gain,
                **({"connector": state.connector.now} if state.connector else {})}

    def change(self, wanted: dict) -> None:
        """What POST /set gets. Refused if it does not work"""
        if self.path is None:
            raise Refused(409, "the settings cannot be changed: the view was started without --control")
        if not self.one.acquire(blocking=False):
            raise Refused(409, "another change is on its way")
        try:
            try:
                state = State.of(self.ask("state", STATE_TIME))
            except (OSError, ValueError) as problem:
                raise Refused(409, self.reason(problem)) from None
            words = self.words(wanted, state)
            if not words:   # Nobody has to lose samples for that
                return
            self.changing = True
            self.changed()
            try:
                answer = self.ask("set " + " ".join(words), CHANGE_TIME)
            except TimeoutError:
                raise Refused(409, f"the program with the radio has not answered for {CHANGE_TIME:.0f} s") from None
            except OSError:
                raise Refused(409, "the program with the radio has ended before it answered") from None
            word, _, text = answer.partition(" ")
            if word != "ok":
                raise Refused(409, text or "the program with the radio has refused it")
            with contextlib.suppress(ValueError):
                self.state = State.of(answer)
        finally:
            self.changes += 1
            was, self.changing = self.changing, False
            self.one.release()
            if was:
                self.changed()

    @staticmethod
    def words(wanted: dict, state: State) -> list:
        """What is different from now, for the line to the program"""
        def number(value, what: str, least: float, most: float, unit: str, scale: float = 1) -> float:
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not abs(value) < 1e15:
                raise Refused(400, f"{what} has to be a number")
            if not least <= value <= most:
                raise Refused(400, f"{what} can be from {least / scale:g} to {most / scale:g} {unit}, and not {value / scale:g}")
            return value

        unknown = set(wanted) - {"mode", "connector", "center", "bands", "gain", "correct", "ppm", "power_saving"}
        if unknown:
            raise Refused(400, f"there is no setting {sorted(unknown)[0][:50]!r}")
        wanted = {name: value for name, value in wanted.items() if value is not None}
        if not wanted:
            raise Refused(400, "there is nothing to set")
        mode, bands = wanted.get("mode", state.mode), wanted.get("bands", [None] * 3)
        if mode not in ("bands", "wide"):
            raise Refused(400, "the mode is bands or wide")
        connector = []
        if "connector" in wanted:
            if wanted["connector"] not in connector_names():
                raise Refused(400, f"the connector is one of {', '.join(connector_names())}")
            if state.connector is None:
                raise Refused(409, "the program with the radio is too old for that: it knows nothing of connectors")
            # Whether the radio has it, and can make the bands from there, is for the program to say: it knows why not
            if wanted["connector"] != state.connector.now:
                connector = [f"connector={wanted['connector']}"]
        if not isinstance(bands, list) or len(bands) != 3:
            raise Refused(400, "bands has to be a list of three numbers, with null for those that stay")
        center = round(number(wanted.get("center", state.center), "the center", state.least_center, state.most_center, "MHz", 1e6))
        # The bands keep their distance to the center, but for those that are given
        places = [round(old + center - state.center if band is None else number(band, f"the center of subchannel {n}", 0, 1e11, "MHz", 1e6))
                  for n, (band, old) in enumerate(zip(bands, state.bands))]
        for n, (band, place, rate) in enumerate(zip(bands, places, BAND_RATES)):
            room = (WIDE_RATE - rate) / 2
            if band is not None and abs(place - center) > room:
                raise Refused(400, f"the center of subchannel {n} can be from {(center - room) / 1e6:.3f} to {(center + room) / 1e6:.3f} MHz while the "
                                   f"radio is at {center / 1e6:.3f} MHz, and not {place / 1e6:.3f}")
        gain = number(wanted.get("gain", state.gain), "the gain", state.least_gain, state.most_gain, "dB")
        correction = []
        if "correct" in wanted or "ppm" in wanted:
            now, ppm = state.correction, wanted.get("ppm")
            correct = wanted.get("correct", now and now.mode)
            if "correct" in wanted and correct not in CORRECTIONS:
                raise Refused(400, "the correction of the clock is off, gps or fixed")
            if ppm is not None:
                number(ppm, "the correction of the clock", -MOST_PPM, MOST_PPM, "ppm")
            if now is None:
                raise Refused(409, "the program with the radio is too old for that: it can only choose the correction of the clock when it starts")
            if ppm is not None and correct == "off":
                raise Refused(400, "the correction of the clock is off, so there is no value for it: choose gps or fixed too")
            # In the fast gear the value is only on its way to another one
            if correct != now.mode or ppm is not None and (ppm != now.ppm or now.gear == "fast"):
                correction = [f"correct={correct}"] + ([f"ppm={ppm:.10g}"] if ppm is not None else [])
        power_saving = []
        if "power_saving" in wanted:
            if not isinstance(wanted["power_saving"], bool):
                raise Refused(400, "power saving is true or false")
            if state.power_saving is None:
                raise Refused(409, "the program with the radio is too old for that: it knows nothing of power saving")
            if wanted["power_saving"] != state.power_saving.on:
                power_saving = [f"power_saving={'on' if wanted['power_saving'] else 'off'}"]
        moved = center != state.center
        return ([f"mode={mode}"] if mode != state.mode else []) + connector + ([f"center={center}"] if moved else []) + [
            f"band{n}={place}" for n, (place, old) in enumerate(zip(places, state.bands)) if moved or place != old] + (
            [f"gain={gain:g}"] if gain != state.gain else []) + correction + power_saving


class Gps:
    """What the GPS receiver on the board of the radio says, out of the file of usrp_source --gps, which grows"""

    def __init__(self, path: str):
        self.path = path
        self._begin(None)

    def _begin(self, identity: Optional[tuple]) -> None:
        self.identity, self.place, self.rest = identity, None, b""
        self.latest, self.looked = Latest(), -math.inf
        self.times = {}     # when there was something new, of any kind ("heard") and of each kind of Latest.news

    def look(self) -> None:
        try:
            with open(self.path, "rb") as file:
                info, now = os.fstat(file.fileno()), time.monotonic()
                identity = info.st_dev, info.st_ino
                if identity != self.identity or info.st_size < self.place:
                    self._begin(identity)
                if self.place is None or info.st_size - self.place > NEWEST:
                    self.place, self.rest = max(0, info.st_size - NEWEST), b""
                file.seek(self.place)
                data = file.read(NEWEST)
        except OSError:
            return
        self.place += len(data)
        *lines, self.rest = (self.rest + data).split(b"\n")
        self.rest = self.rest[-1000:]
        before = dict(self.latest.news)
        right = [self.latest.take(line.decode("ascii", "replace")) for line in lines]
        # What nobody has looked at for a while may be old. Else the time of the file is not needed: it can be that of a file server, with a clock of its own
        moment = now if now - self.looked < 3 else now - max(0.0, time.time() - info.st_mtime)
        self.looked = now
        if any(right):
            self.times["heard"] = moment
        self.times |= {kind: moment for kind, number in self.latest.news.items() if number != before[kind]}

    def event(self) -> bytes:
        self.look()
        now = time.monotonic()
        ages = {kind: now - self.times[kind] if kind in self.times else math.inf for kind in ("heard", *self.latest.news)}
        speaks, fix, position = ages["heard"] < SILENT, self.latest.fix, None
        if fix is not None and ages["fix"] < SILENT:
            position = {"latitude": round(fix.latitude, 7), "longitude": round(fix.longitude, 7), "height": fix.height, "hdop": fix.hdop, "used": fix.used,
                        "speed": round(fix.speed, 3), "time": fix.time.replace(tzinfo=None).isoformat(timespec="milliseconds") + "Z"}
        heard, age = (round(ages[kind], 1) if kind in self.times else None for kind in ("heard", "satellites"))
        satellites = self.latest.satellites if speaks and ages["satellites"] < OLD else []
        return event("gps", {"heard": heard, "position": position, "satellites": [each._asdict() for each in satellites], "satellites_age": age,
                             "oscillator": self.latest.clock if speaks and ages["clock"] < OLD else None})


# ----------------------------------------------------------------- viewers -----------------------------------------------------------------

class Viewer:
    """One page. It has room for the newest event of each kind, so one that reads slowly misses some, and one that does not read costs nothing"""

    def __init__(self, choice: Choice, spectra: bool = True):
        self.choice, self.spectra, self.new = choice, spectra, True
        self.lock, self.events = threading.Lock(), {}
        self.signal = os.eventfd(0, os.EFD_NONBLOCK | os.EFD_CLOEXEC)   # so that one poll() can wait for this and for the browser

    def put(self, kind: str, data: bytes) -> None:
        with self.lock:
            if self.signal >= 0:
                self.events.pop(kind, None)     # The new one comes last: what is said about the radio must not be older than the spectrum before it
                self.events[kind] = data
                os.eventfd_write(self.signal, 1)

    def take(self) -> bytes:
        with self.lock:
            with contextlib.suppress(BlockingIOError):
                os.eventfd_read(self.signal)
            data, self.events = b"".join(self.events.values()), {}
            return data

    def close(self) -> None:
        with self.lock:
            os.close(self.signal)
            self.signal = -1


class View:
    """All that the pages show. It does nothing while there are none"""

    def __init__(self, arguments: argparse.Namespace, recordings: Optional[Recordings] = None):
        self.view_only, self.share = arguments.view_only, arguments.share
        self.sets = [RingSet("bands", [f"{arguments.rings}-{n}" for n in range(len(BAND_RATES))], arguments.memory),
                     RingSet("wide", [arguments.wide], arguments.memory)]
        self.waits_for = f"waiting for the program with the radio: there are no samples at {arguments.rings}-0 and {arguments.wide}"
        self.gps = Gps(arguments.gps) if arguments.gps else None
        self.lock, self.viewers = threading.Lock(), []
        self.ended, self.recordings = False, recordings
        self.analyses = analysis.Analyses(recordings, arguments.analysis_threads) if recordings else None
        self.wake = {name: threading.Event() for name in ("samples", "control", "gps", "ask", "status")}
        self.control = Control(arguments.control, self.wake["samples"].set)
        self.leases = Leases(self.control.change, self.control.settings, lambda: recordings is not None and (recordings.job is not None or recordings.others), Refused,
                             lambda content: self.publish("lease", event("lease", content)), arguments.leases) if arguments.leases else None
        self.random = np.random.default_rng()
        self.looked, self.owed = -math.inf, 0.0     # when it looked at the samples the last time, and what zooms have used in advance until now
        self._close()
        self.threads = [threading.Thread(target=self._samples, daemon=True)]
        if arguments.control:
            self.threads.append(threading.Thread(target=self._every_second, args=("control", self.control.look), daemon=True))
        if self.gps:
            self.threads.append(threading.Thread(target=self._every_second, args=("gps", lambda: self.publish("gps", self.gps.event())), daemon=True))
        self.status = Status(arguments.control)
        for name, function in (("ask", self.status.ask), ("status", lambda: self.status.tell(list(self.viewers), self._send_status))):
            self.threads.append(threading.Thread(target=self._every_second, args=(name, function), daemon=True))
        if self.leases:
            self.threads.append(threading.Thread(target=self._leases, daemon=True))
        for thread in self.threads:
            thread.start()
        if recordings:
            recordings.begin(lambda content: self.publish("recording", event("recording", content)), lambda: self.viewers, self.sources)

    def sources(self) -> tuple:
        """For a recording: the mode, and (file, rate) of each ring that gets samples now. (None, []) if none does. Not with the rings of the thread with the
        spectra, which rests while no page is open"""
        for each in [RingSet(own.mode, own.paths, own.memory) for own in self.sets]:
            try:
                each.look()
                if each.runs:
                    return each.mode, [(path, ring.rate) for path, ring in zip(each.paths, each.rings)]
            finally:
                each.close()
        return None, []

    def end(self) -> None:
        if self.recordings:
            self.recordings.end()
        self.ended = True
        self._wake_all()
        for thread in self.threads:
            thread.join(STATE_TIME)
        self.status.close()

    @staticmethod
    def _send_status(viewer: Viewer, content: dict) -> None:
        viewer.put("status", event("status", content))

    def _wake_all(self) -> None:
        for each in self.wake.values():
            each.set()

    def join(self, choice: Choice, spectra: bool = True) -> Optional[Viewer]:
        """None if there are too many. spectra: False if this page needs none, because something else is in front of them"""
        with self.lock:
            if len(self.viewers) >= MOST_VIEWERS:
                return None
            viewer = Viewer(choice, spectra)
            self.viewers.append(viewer)
        self._wake_all()
        if self.recordings:
            self.recordings.greet(lambda content: viewer.put("recording", event("recording", content)))
        if self.leases:
            viewer.put("lease", event("lease", self.leases.for_pages()))
        return viewer

    def leave(self, viewer: Viewer) -> None:
        with self.lock:
            self.viewers.remove(viewer)
        viewer.close()

    def publish(self, kind: str, data: bytes, viewers: Optional[list] = None) -> None:
        if viewers is None:
            with self.lock:
                viewers = list(self.viewers)
        for viewer in viewers:
            viewer.put(kind, data)

    def _leases(self) -> None:
        """Also while nobody looks"""
        while not self.ended:
            try:
                self.leases.look()
            except Exception:   # as in _every_second()
                traceback.print_exc()
            time.sleep(1)

    def _every_second(self, name: str, function: Callable) -> None:
        """While somebody looks. Files and sockets can keep one waiting, so each has a thread"""
        while not self.ended:
            self.wake[name].clear()
            if self.viewers:
                try:
                    function()
                except Exception:   # that nobody has thought of. The next second may be better, and the rest of the page goes on
                    traceback.print_exc()
            self.wake[name].wait(1.0 if self.viewers else None)

    def _samples(self) -> None:
        """The only thread that touches the rings"""
        wake = self.wake["samples"]
        while not self.ended:
            wake.clear()
            with self.lock:
                viewers = list(self.viewers)
            pause = 1.0
            try:
                if viewers:
                    pause = self._look(viewers)
                elif time.monotonic() - self.looked > STAY:
                    self._close()
                    pause = None
            except Exception:   # as in _every_second()
                traceback.print_exc()
                self._close()
            wake.wait(pause)
        self._close()

    def _close(self) -> None:
        for each in self.sets:
            each.close()
        self.spectra, self.told, self.told_at, self.measured_at = {}, None, -math.inf, -math.inf
        # Of the processor, since one second or less: when that began, what all threads had used then, and what the transforms have used since then
        self.room, self.counted, self.transforms = self.share / 2, (time.monotonic(), self._used()), 0.0

    def _used(self) -> float:
        """Seconds of the processor. Without those of downloads and analyses, which only get what is left over: they come on top of `share`"""
        return time.process_time() - (self.recordings.traffic.used if self.recordings else 0.0)

    def _share_out(self, now: float) -> None:
        """How much of a core the transforms may take, so that all together take `share`"""
        begin, used = self.counted
        if now - begin >= 1:
            total = self._used()
            others = (total - used - self.transforms) / (now - begin)
            self.room += 0.5 * (max(self.share / 4, self.share - others) - self.room)
            self.counted, self.transforms = (now, total), 0.0

    def _look(self, viewers: list) -> float:
        """At the samples since the last time. Returns the seconds until the next one"""
        for each in self.sets:
            each.look()
        rings, now = max(self.sets, key=lambda each: each.age), time.monotonic()
        passed, self.looked = now - self.looked, now
        wanted = {viewer: viewer.choice if rings.mode == "bands" else viewer.choice._replace(channel=0) for viewer in viewers if viewer.spectra}
        # All together pay it back, because those that have used it may be gone: who pans leaves many ranges behind
        self.owed = max(0.0, self.owed - passed * self.room * (1 - PAID))
        self.spectra = {choice: self.spectra.get(choice) or (Spectrum if choice.low is None else Zoom)(choice) for choice in wanted.values()}
        self._share_out(now)
        part = PAID if self.owed else 1.0
        if rings.runs:
            # What may take longest comes last, so nobody waits for it
            for choice, spectrum in sorted(self.spectra.items(), key=lambda each: each[1].samples):
                self.transforms += spectrum.take(rings.rings[choice.channel], self.room / len(self.spectra), part, AHEAD * self.share - self.owed)
                self.owed += spectrum.borrowed
                if (data := spectrum.event(time.monotonic())) is not None:
                    self.publish("spectrum", data, [viewer for viewer in viewers if wanted.get(viewer) == choice])
            if now - self.measured_at >= 1 or any(ring.level is None for ring in rings.rings):
                self.measured_at = now
                for ring in rings.rings:
                    ring.measure(self.random)
        settled, moving = self._describe(rings)
        if settled != self.told or now - self.told_at >= 1:
            self.told, self.told_at = settled, now
            who = viewers
        else:
            who = [viewer for viewer in viewers if viewer.new]
        if who:
            self.publish("radio", event("radio", settled | moving), who)
        for viewer in viewers:
            viewer.new = False
        if any(spectrum.hurries for spectrum in self.spectra.values()):
            return 0.0
        # Several times before a ring is written over. All ticks are parts of the same second, so that events come at regular times
        holds = min((ring.capacity / ring.rate for ring in rings.rings), default=math.inf)
        tick = TICK / max(1, math.ceil(4 * TICK / holds))
        return tick - time.monotonic() % tick

    def _describe(self, rings: RingSet) -> tuple:
        """The event about the radio in two parts: what is worth an event of its own when it changes, and what changes all the time"""
        state, changing = self.control.state, self.control.changing
        changing = changing or bool(state and state.busy)
        problem = rings.trouble if rings.rings or rings.problem else self.waits_for
        if problem is None and all(ring.level is not None and ring.level <= LOW for ring in rings.rings):
            problem = f"all samples are 0: is {rings.memory} the memory of the program with the radio? See --memory"
        mode = rings.mode if rings.runs or not state else state.mode
        channels = [{"center": ring.center, "rate": ring.rate, "level": None if ring.level is None else round(ring.level, 1),
                     "lost": round(ring.ring.missing[1] / ring.rate, 6), "gaps": ring.known + ring.ring.unlisted} for ring in rings.rings]
        correction = state.correction._asdict() if state and state.correction else None
        # That of the samples, also if they do not say it: they can be from another program than the state, which can be older too, and is only there with --control
        connector = rings.rings[0].connector if rings.runs else state and state.connector and state.connector.now
        about = state.connector._asdict() if state and state.connector else {"all": None, "bands_on_b": None, "connected": {}}
        settled = {
            "running": rings.runs, "mode": mode, "connector": {**about, "now": connector} if connector else None, "center": state and state.center,
            "rate": rings.rings[0].rate if rings.rings and rings.mode == "wide" else WIDE_RATE,
            "gain": state and state.gain, "gain_range": state and [state.least_gain, state.most_gain],
            "center_range": state and [state.least_center, state.most_center], "bands": state and state.bands,
            "bits": rings.rings[0].bits if rings.rings else state and state.bits, "control": state is not None and not self.view_only, "changing": changing,
            "correction": correction and {name: correction[name] for name in ("mode", "there")},
            "power_saving": state.power_saving._asdict() if state and state.power_saving else None,
            "problem": None if changing else problem or self.control.problem}
        return settled, {"channels": channels, "seconds": round(rings.rings[0].written / rings.rings[0].rate, 3) if rings.rings else 0, "correction": correction}


# ------------------------------------------------------------------- HTTP -------------------------------------------------------------------

class Request(io.RawIOBase):
    """What a browser sends. It has so many seconds for all of it: the timeout of a socket would begin anew with every byte"""

    def __init__(self, connection: socket.socket, seconds: float):
        self.connection, self.seconds, self.end = connection, seconds, time.monotonic() + seconds

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int:
        self.connection.settimeout(max(1e-3, self.end - time.monotonic()))
        try:
            return self.connection.recv_into(buffer)
        finally:
            self.connection.settimeout(self.seconds)


class Handler(RecordingsHandler, analysis.AnalysisHandler, BaseHTTPRequestHandler):
    """One request, in a thread of its own. Then the connection ends"""
    protocol_version, timeout, disable_nagle_algorithm = "HTTP/1.1", PATIENCE, True     # An event should not wait for the answer to the one before

    def setup(self) -> None:
        super().setup()
        self.rfile.close()
        self.rfile = io.BufferedReader(Request(self.connection, self.timeout))

    def log_message(self, *_) -> None:
        """Nothing: who looks at the page is nobody else's business"""

    def version_string(self) -> str:
        return "radio_view"

    def handle_expect_100(self) -> bool:
        return True     # Who asks first if it may send its settings does so after a second without an answer

    def end_headers(self) -> None:
        for name, value in HEADERS.items():
            self.send_header(name, value)
        self.send_header("Connection", "close")
        super().end_headers()

    def answer(self, code: int, kind: str, body: bytes, **headers) -> None:
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        for name, value in headers.items():
            self.send_header(name.replace("_", "-"), value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_error(self, code: int, message: Optional[str] = None, explain: Optional[str] = None) -> None:
        """Also for what the base class finds wrong"""
        self.close_connection = True
        if self.request_version == "HTTP/0.9":  # That is also what the base class believes until it has understood the first line
            self.request_version = "HTTP/1.0"
        text = message or self.responses.get(code, ("wrong request",))[0]
        headers = ({"Retry_After": "5"} if code == 503 else {}) | ({"Problem": quote(text)} if self.command == "HEAD" else {})
        self.answer(code, "application/json", json.dumps({"error": text}).encode(), **headers)
        # If a connection ends while something in it was not read, the answer can get lost
        self.connection.shutdown(socket.SHUT_WR)
        self.connection.settimeout(0.5)
        for _ in range(16):
            if not self.connection.recv(1 << 16):
                break

    def parse_request(self) -> bool:
        """Every request goes through here. No other web site that a browser shows may use this one"""
        if not super().parse_request():
            return False
        self.close_connection = True
        hosts, origins = (self.headers.get_all(name, []) for name in ("Host", "Origin"))
        if len(hosts) != 1 or not self.server.is_own(hosts[0]):
            self.send_error(421, "this is not the name of this computer: use its address, or start the view with --name")
            return False
        if any(origin.partition("://")[2].lower() != hosts[0].strip().lower() for origin in origins):
            self.send_error(403, "this request comes from another web site")
            return False
        try:
            self.parts = urlsplit(self.path)
        except ValueError:
            self.send_error(400)
            return False
        return True

    def do_GET(self) -> None:
        path = self.parts.path
        if path == "/events" and self.command == "GET":
            self._events(self.parts.query)
        elif path in FILES:
            name, kind = FILES[path]
            try:
                body = (PAGE / name).read_bytes()
            except OSError:
                return self.send_error(404, f"the file {name} of the page is missing")
            self.answer(200, f"{kind}; charset=utf-8", body)
        elif path.startswith("/recordings"):
            self.send_recordings(path)
        elif path.startswith("/analysis/"):
            self.send_analysis(path, self.parts.query)
        elif path == "/leases" and self.server.view.leases:
            self.answer(200, "application/json", json.dumps(self.server.view.leases.describe(), separators=(",", ":")).encode())
        else:
            self.send_error(405 if path in ("/set", "/events", "/record", "/lease", "/take-back") else 404)

    do_HEAD = do_GET

    def do_POST(self) -> None:
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            return self.send_error(411)
        if not 0 <= length <= LONGEST:
            return self.send_error(413 if length > 0 else 400)
        body, answer = self.rfile.read(length), {"ok": True}
        path, leases = self.parts.path, self.server.view.leases
        if not (path == "/set" or path == "/record" and self.server.view.recordings or path in ("/lease", "/take-back") and leases):
            return self.send_error(404)
        if self.headers.get_content_type() != "application/json" or "Content-Type" not in self.headers:
            return self.send_error(415, "the settings have to come as application/json")
        if self.server.view.view_only:
            return self.send_error(403, "nothing can be changed or recorded: the view was started with --view-only")
        try:
            wanted = json.loads(body)
        except (ValueError, RecursionError):
            wanted = None
        if not isinstance(wanted, dict):
            return self.send_error(400, "the settings are not JSON")
        try:
            if path == "/lease":
                answer = leases.ask(wanted)
            elif path == "/take-back":
                leases.take_back()
            else:
                with leases.page("set the radio" if path == "/set" else "used the recorder") if leases else contextlib.nullcontext():
                    if path == "/record":
                        answer = self.server.view.recordings.record(wanted)
                    else:
                        self.server.view.control.change(wanted)
        except Refused as problem:
            return self.send_error(problem.code, str(problem))
        self.answer(200, "application/json", json.dumps(answer, separators=(",", ":")).encode())

    def _events(self, query: str) -> None:
        wanted = parse_qs(query, keep_blank_values=True)
        spectra, values = wanted.get("spectra", ["1"]), []
        if spectra not in (["0"], ["1"]):
            return self.send_error(400, "spectra is one of 0, 1")
        for name, possible in (("channel", range(len(BAND_RATES))), ("bins", BINS), ("rate", RATES)):
            given = wanted.get(name, [str(1024 if name == "bins" else possible[0])])
            if len(given) != 1 or given[0] not in map(str, possible):
                return self.send_error(400, f"{name} is one of {', '.join(map(str, possible))}")
            values.append(int(given[0]))
        ends = [wanted[name] for name in ("low", "high") if name in wanted]
        if ends:
            if [len(given) for given in ends] != [1, 1] or not all(re.fullmatch("[0-9]{1,12}", given[0]) for given in ends):
                return self.send_error(400, "low and high are whole numbers of Hz, and both have to be there")
            values += [int(given[0]) for given in ends]
            if values[-2] >= values[-1]:
                return self.send_error(400, "low has to be less than high")
        until = time.monotonic() + PLACE_TIME
        while (viewer := self.server.view.join(Choice(*values), spectra == ["1"])) is None and time.monotonic() < until:
            time.sleep(0.02)
        if viewer is None:
            return self.send_error(503, f"{MOST_VIEWERS} pages are open already")
        try:
            self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, WAITING)
            self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_USER_TIMEOUT, 30000)   # a phone that has gone out of the house
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"retry: 2000\n\n")
            poll = select.poll()
            poll.register(self.connection, select.POLLIN)
            poll.register(viewer.signal, select.POLLIN)
            while not self.server.view.ended:
                ready = [file for file, _ in poll.poll(1000)]
                if self.connection.fileno() in ready and not self.connection.recv(4096):
                    return
                if data := viewer.take():
                    self.wfile.write(data)       # for PATIENCE at most
        except OSError:
            pass
        finally:
            self.server.view.leave(viewer)


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address, daemon_threads, request_queue_size = True, True, 32

    def __init__(self, address: str, port: int, view: View, names: list):
        self.address_family = socket.AF_INET6 if ":" in address else socket.AF_INET
        self.view, self.free = view, threading.BoundedSemaphore(MOST_CONNECTIONS)
        own = {"localhost", socket.gethostname(), socket.gethostname().partition(".")[0]}
        self.names = {name.lower().rstrip(".") for name in (*own, *(f"{name}.local" for name in own), *names)}
        super().__init__((address, port), Handler)

    def is_own(self, host: str) -> bool:
        """An address, or a name of this computer. If somebody makes a name of his own lead here, a browser would let his web site read all of this"""
        host = host.strip().lower()
        name, colon, port = host.rpartition(":") if not host.endswith("]") else (host, "", "")
        name = name if colon else host
        if colon and not (port.isascii() and port.isdigit()):
            return False
        try:
            ipaddress.IPv6Address(name[1:-1]) if name[:1] == "[" and name[-1:] == "]" else ipaddress.IPv4Address(name)
            return True
        except ValueError:
            return name.rstrip(".") in self.names

    def process_request(self, request: socket.socket, client_address: tuple) -> None:
        if not self.free.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.free.release()
            raise

    def process_request_thread(self, request: socket.socket, client_address: tuple) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.free.release()

    def handle_error(self, request: socket.socket, client_address: tuple) -> None:
        if not isinstance(sys.exc_info()[1], OSError):   # the browser has gone
            super().handle_error(request, client_address)


class Benchmark(argparse.Action):
    """Like --help: it needs no other option"""

    def __call__(self, parser, *_) -> None:
        benchmark((WIDE_RATE, *BAND_RATES), SHARE)
        parser.exit()


def read_arguments(words: Optional[list] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="radio_view", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--listen", required=True, metavar="ADDRESS:PORT", help="an address of this computer, as a number. [ADDRESS]:PORT for IPv6")
    parser.add_argument("--memory", required=True, metavar="PATH", help="with the samples, as given to usrp_source")
    parser.add_argument("--rings", default="/dev/shm/dsp-coproc-radio", metavar="FILE", help="of the three bands, without -0, -1 and -2. Default: %(default)s")
    parser.add_argument("--wide", default="/dev/shm/dsp-coproc-samples", metavar="FILE", help="the ring of the wide stream. Default: %(default)s")
    parser.add_argument("--gps", metavar="FILE", help="that usrp_source --gps writes")
    parser.add_argument("--control", metavar="PATH", help="the socket of usrp_source --control. Without it, the settings cannot be changed")
    parser.add_argument("--leases", metavar="FILE", help="let other programs borrow the radio, see radio_lease_1_0.py. This file keeps what it goes back to")
    parser.add_argument("--view-only", action="store_true", help="nobody can change the settings here, but they are shown")
    parser.add_argument("--name", action="append", default=[], metavar="NAME", help="another name of this computer for browsers. More than once if needed")
    parser.add_argument("--benchmark", action=Benchmark, nargs=0, help="only measure what a zoom costs on this computer, which takes some seconds")
    parser.add_argument("--share", type=float, default=SHARE, metavar="X", help="how much of one core this program may take. Default: %(default)s")
    Recordings.add_options(parser)
    analysis.Analyses.add_options(parser)
    arguments = parser.parse_args(words)
    address, _, port = arguments.listen.rpartition(":")
    try:
        arguments.address, arguments.port = str(ipaddress.ip_address(address[1:-1] if address[:1] == "[" else address)), int(port)
    except ValueError:
        parser.error(f"{arguments.listen} is no ADDRESS:PORT, such as 192.0.2.1:8080")
    if not 0 <= arguments.port < 65536 or not 0 < arguments.share <= 1 or not 0 <= arguments.download_rate <= 1e6:
        parser.error("the port is from 0 to 65535, the share from 0 to 1, and --download-rate a number from 0 on")
    if arguments.leases and not arguments.control:
        parser.error("--leases needs --control")
    if arguments.recorder_buffer is not None and not 0 <= arguments.recorder_buffer <= 1e6:
        parser.error("--recorder-buffer is a number of MB from 0 on")
    return arguments


def keep_memory_together() -> None:
    """glibc gives new threads areas of memory of their own, up to 8 for each processor, and hardly gives back what was freed there. Here each request is a new
    thread, and an analysis has some more. After thousands of them these areas had hundreds of MB. Two areas are enough"""
    with contextlib.suppress(AttributeError):           # Another C library does not have this
        ctypes.CDLL(None).mallopt(-8, 2)                # M_ARENA_MAX


def main() -> int:
    keep_memory_together()                              # before the first thread
    arguments = read_arguments()
    try:
        # What reads the rings and the filters, if they are needed for the first time. Better now than when somebody opens the page
        compiled(*SOURCES)
        prepare()
        analysis.prepare()
    except (OSError, subprocess.CalledProcessError) as problem:
        print(f"radio_view: cannot compile the code that reads the samples: {problem}", file=sys.stderr)
        return 1
    try:
        recordings = Recordings.of(arguments)       # before nice(): what this one starts comes before the spectra
    except ValueError as problem:
        print(f"radio_view: {problem}", file=sys.stderr)
        return 1
    # Linux may give a signal to any thread, and Python runs its function only in this one, which may wait for ever then. But all threads write it into a pipe
    signals, into = os.pipe()
    os.set_blocking(into, False)
    signal.set_wakeup_fd(into)
    for number in (signal.SIGINT, signal.SIGTERM):
        signal.signal(number, lambda *_: None)
    os.nice(10)     # The samples come first
    view = View(arguments, recordings)
    try:
        server = Server(arguments.address, arguments.port, view, arguments.name)
    except OSError as problem:
        print(f"radio_view: cannot listen at {arguments.listen}: {problem.strerror}", file=sys.stderr)
        view.end()
        return 1
    with server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        address = f"[{arguments.address}]" if ":" in arguments.address else arguments.address
        print(f"http://{address}:{server.server_address[1]}/ has the page. There is no password", flush=True)
        os.read(signals, 1)
        view.end()
        server.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
