# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""A waterfall of any part of a recorded file, for the page of the radio in a web browser. See docs/radio_view.md

    with analyses.begin("NAS", "2026-12-29_122807Z", "samples-0.sc8", "first=0&count=307200000&rows=800&columns=1200", signal, gone) as analysis:
        about, rows = analysis.picture()        now, and better ones later

The picture has rows (times) and columns (frequencies), however long the shown time is. All transforms with their middle in the time of a row make this row:
their mean, and the highest one of each frequency. software/sample_ring/waterfall_1_0.c does the transforms. For a narrow range the filters of the zoom
(zoom_1_0.py) go first, which gives the same and is much less work than long transforms of which hardly anything is shown.

Many samples are not all looked at in one go. A first picture is made of a short piece for each row. Then row after row gets all of its samples, in the
order in which they are in the file, as a file server or an SD card wants it. A row that is complete takes the place of its first piece, so nothing is
counted twice.
"""
import argparse
import collections
import contextlib
import ctypes
import functools
import itertools
import json
import math
import os
import re
import select
import threading
import time
from typing import Callable, Iterator, NamedTuple, Optional
from urllib.parse import parse_qs

import numpy as np

from dsp_coproc_python.c_library_1_0 import compiled
from dsp_coproc_python.recordings_1_0 import ANSWER, ASK, HANGS, File, Reader, Recordings, Refused, Stopped, give_way, wait_for
from dsp_coproc_python.zoom_1_0 import FAST, SLOPE, Filter, Layout, stages_for

SOURCE = "sample_ring/waterfall_1_0.c"
WINDOW = (0.35875, -0.48829, 0.14128, -0.01168)  # as in radio_view_1_0
MOST_ROWS, COLUMNS = 2048, (16, 4096)
LEAST_COUNT, POINTS, MOST_ZEROS = 64, (64, 1 << 18), 8      # samples that can be shown, of one transform, and how many times longer the zeros can make it
SCALES = {2: (-120.0, 0.5), 4: (-150.0, 0.6)}   # by the bytes of a sample: level of the byte 0 in dBFS, and from one to the next. The last one is above 3 dB

MOST_ANALYSES, PATIENCE = 2, 5.0           # at a time, and seconds that another one waits for its place
MOST_WAITING = 16                          # that wait for it. Each has one of the connections of the server, and others need some too
STALL, PACKET = 10.0, 1 << 16              # seconds that a browser may need for so many bytes of a picture
MOST_THREADS = 4
FIRST, LATER = 0.3, 1.7                    # seconds until the first picture, and how many times later each of the others comes
# Work is counted in points of transforms, of which one core does 40 (Raspberry Pi 4) to 300 million a second. What takes longer than SEVERAL times QUICK
# gets a first picture of so much. PART: of one piece of the work, and the most bytes that it reads. After each of them a thread looks if it has to stop
QUICK, SEVERAL, PART, PART_BYTES = 24e6, 3, 1 << 20, 1 << 21
FILTER = 0.5                               # the work of the filters for one sample
LONG = 1 << 15                             # points: from here on they do not fit into the caches, and take twice as long
PIECE = 1 << 20                            # bytes of one read
AHEAD, MOST_AHEAD = 1 << 23, 64            # bytes and pieces that Linux is asked to read before they are needed
LEAST_SHORT = 128                          # points that a window has to have behind the filters. These look at some 9 of them for each one
SHORTEST = 4                               # A transform beside a gap can have this part of the points of the others. A line is so many times wider then


# ------------------------------------------------------------- what is asked for -------------------------------------------------------------

class Question(NamedTuple):
    first: int
    count: int
    low: float                             # Hz, as low_edge of the first column
    high: float
    rows: int
    columns: int
    points: int                            # 0: chosen here

    @classmethod
    def of(cls, query: str, file: File) -> "Question":
        """Refused if it cannot be answered"""
        given = parse_qs(query, keep_blank_values=True)

        def number(name: str, least: int, most: int, usual: Optional[int] = None) -> int:
            text = given.get(name, [] if usual is None else [str(usual)])
            if len(text) != 1 or not re.fullmatch("-?[0-9]{1,18}", text[0], re.ASCII) or not least <= int(text[0]) <= most:
                raise Refused(400, f"{name} has to be a whole number from {least} to {most}")
            return int(text[0])

        if file.samples < LEAST_COUNT:
            raise Refused(400, f"there are only {file.samples} samples in this file, and an analysis needs {LEAST_COUNT}")
        rows, columns, points = number("rows", 1, MOST_ROWS), number("columns", *COLUMNS), number("points", 0, POINTS[1], 0)
        least = LEAST_COUNT if rows > 1 else 1          # Who asks for one row of a picture once more needs exactly this one
        first = number("first", 0, file.samples - least)
        count = number("count", least, file.samples - first)
        if points and (points < POINTS[0] or points & (points - 1)):
            raise Refused(400, f"points has to be 0, or a power of 2 from {POINTS[0]} to {POINTS[1]}")
        ends = [file.center - file.rate / 2, file.center + file.rate / 2]
        wanted = [number(name, -10 ** 17, 10 ** 17) if name in given else end for name, end in zip(("low", "high"), ends)]
        low, high = max(wanted[0], ends[0]), min(wanted[1], ends[1])
        if not wanted[0] < wanted[1] or not low < high:
            raise Refused(400, f"low has to be less than high, and a part of what is between them has to be from {ends[0]:.0f} to {ends[1]:.0f} Hz")
        return cls(first, count, low, high, rows, columns, points)


class Row:
    """What came together for a row so far. transforms: that it has when it is complete. parts: that are still to come"""

    def __init__(self, number: int, transforms: int, parts: int):
        self.number, self.transforms, self.parts = number, transforms, parts
        self.lock, self.done, self.sums = threading.Lock(), 0, None


class Run(NamedTuple):
    """Transforms that begin half of their points after each other"""
    first: int                             # sample with which the first one begins
    transforms: int
    points: int                            # samples of each. Fewer than the plan has: there is only one, for a piece between two gaps, or for the end of one


class Part(NamedTuple):
    """Some transforms of one row"""
    row: Row
    first: int
    transforms: int
    points: int


class Group(NamedTuple):
    """Rows with one transform each"""
    rows: range


class Plan:
    """Which transforms a picture needs, and what each of them does"""

    def __init__(self, question: Question, file: File, gaps: np.ndarray):
        """gaps: as from merged()"""
        self.question, self.file = question, file
        first, count, low, high, rows, columns, points = question
        self.column, self.length = (high - low) / columns, count / rows      # Hz, and samples of a row
        self.points = points or self.best(file.rate / self.column, self.length, file.samples)
        self.transform = self.points
        while self.transform * (high - low) / file.rate < columns and self.transform < min(MOST_ZEROS * self.points, POINTS[1]):
            self.transform *= 2
        self._choose_bins(low - file.center)
        self.edges = [first + count * n // rows for n in range(rows + 1)]
        # With one transform for each of these rows, two of them would be too far from each other: what is between their middles nearly disappears.
        # But one row that is as long as one transform is what this transform sees, and no mean with what the next one would see
        self.half = self.points // 2
        self.long = self.length > self.half and not (rows == 1 and self.length == self.points)
        self.gaps = gaps
        self.absent = self._absent()
        # What there is between the gaps
        borders = np.concatenate([[0], self.gaps.reshape(-1), [file.samples]]).reshape(-1, 2)
        self.pieces = borders[borders[:, 1] > borders[:, 0]]
        self.random = np.random.default_rng(1)

    @staticmethod
    def best(most: float, length: float, samples: int) -> int:
        """Points of a transform. most: with so many, there is a bin for each column. With more than the balance, one would see worse when something was than
        at which frequency: there, the window is as many rows long as it is columns wide, and it lets through what comes over 2 bins"""
        balance = math.sqrt(2 * length * most)
        bits = min(math.ceil(math.log2(most) - 1e-6), round(math.log2(balance)), POINTS[1].bit_length() - 1)
        points = max(POINTS[0], 1 << max(0, bits))
        while points > max(samples, POINTS[0]):
            points //= 2
        return points

    def _choose_bins(self, low: float) -> None:
        """Which bins are in which column, and how they are made. low: Hz from the center"""
        columns, bin_width = self.question.columns, self.file.rate / self.transform
        borders = np.ceil((low + self.column * np.arange(columns + 1)) / bin_width - 1e-6).astype(np.int64)
        firsts, ends = borders[:-1], borders[1:]
        # Where a column has no bin of its own, the next one
        nearest = np.rint((low + self.column * (np.arange(columns) + 0.5)) / bin_width).astype(np.int64)
        nearest = np.clip(nearest, -self.transform // 2, self.transform // 2 - 1)
        empty = firsts >= ends
        firsts, ends = np.where(empty, nearest, firsts), np.where(empty, nearest + 1, ends)
        self.lowest = int(firsts.min())
        self.bins = min(self.transform, (int(ends.max()) - self.lowest + 1) // 2 * 2)
        self.firsts, self.ends = (firsts - self.lowest).astype(np.uint32), (ends - self.lowest).astype(np.uint32)
        self.decimation = 1
        while self.points // self.decimation >= 2 * LEAST_SHORT and self.transform // self.decimation >= max(2 * POINTS[0], 2 * SLOPE * self.bins):
            self.decimation *= 2
        self.layout, self.correction = None, np.ones(self.bins, np.float32)
        if self.decimation > 1:
            points = self.transform // self.decimation
            self.layout = Layout(self.bins, points, stages_for(points, self.bins, self.decimation), self.lowest + self.bins // 2)
            self.correction = np.fft.fftshift(self.layout.correction()).astype(np.float32)

    def _absent(self) -> np.ndarray:
        """Rows that are in a gap from their beginning to their end"""
        begins = np.array(self.edges[:-1], np.int64)
        ends = np.maximum(np.array(self.edges[1:], np.int64), begins + 1)
        if not len(self.gaps):
            return np.zeros(len(begins), bool)
        gap = np.searchsorted(self.gaps[:, 0], begins, "right") - 1
        return (gap >= 0) & (self.gaps[gap, 1] >= ends)

    def missing(self) -> list:
        """[first row, count]"""
        changes = np.flatnonzero(np.diff(np.concatenate([[False], self.absent, [False]]).astype(np.int8)))
        return [[int(first), int(end - first)] for first, end in changes.reshape(-1, 2)]

    # ---- where the transforms are ----

    def middle_of(self, row: int) -> int:
        return self.question.first + self.question.count * (2 * row + 1) // (2 * self.question.rows)

    def runs(self, row: int) -> list:
        """Of a row that is longer than half a transform. Each transform overlaps half of the next one, and there is one more in front of each gap. They begin
        anew behind it, so none has a border in it, where there would be frequencies that do not exist.
        At its ends a transform sees nearly nothing. So both ends of each piece between two gaps get a short one too, and a piece that is too short for the
        others gets one of its own length. Shorter than `shortest` they would show a strong signal all over the row, so that is only done if it has nothing else"""
        begin, end, half, points, shortest = self.edges[row], self.edges[row + 1], self.half, self.points, self.points // SHORTEST
        here = slice(int(np.searchsorted(self.pieces[:, 1], begin, "right")), int(np.searchsorted(self.pieces[:, 0], end)))
        pieces, found = self.pieces[here].tolist(), []
        for low, high in pieces:
            others = []
            if high - low >= points:
                most, rest = divmod(high - low - points, half)
                first, last = max(0, -((low + half - begin) // half)), min(most, -((low + half - end) // half) - 1)
                if first <= last:
                    found.append(Run(low + first * half, last - first + 1, points))
                if rest:
                    others.append(Run(high - points, 1, points))
            elif high - low >= shortest:
                others.append(Run(low, 1, high - low))
            if high - low >= half:
                others += [Run(low, 1, shortest), Run(high - shortest, 1, shortest)]
            found += [run for run in others if begin <= run.first + run.points // 2 < end]
        if all(run.points == shortest for run in found):
            # Too little is there for a longer one. So it gets the nearest one, which is in the next row too
            low, high = max(pieces, key=lambda piece: min(end, piece[1]) - max(begin, piece[0]))
            size = min(points, high - low)
            nearest = Run(max(low, min(high - size, (max(begin, low) + min(end, high)) // 2 - size // 2)), 1, size)
            if nearest not in found:
                found.append(nearest)
        return found

    # ---- the work ----

    @functools.cached_property
    def cost(self) -> float:
        """Of one transform, without the filters"""
        points = self.transform / self.decimation
        return points * (2 if points > LONG else 1)

    @functools.cached_property
    def work(self) -> float:
        """All of it"""
        rows, count = self.question.rows, self.question.count
        transforms = count / self.half if self.long else rows
        return transforms * self.cost + (FILTER * (count + (0 if self.long else self.points)) if self.layout else 0)

    @functools.cached_property
    def most(self) -> int:
        """Transforms of a long row in one part"""
        samples = min(PART, PART_BYTES // self.file.size)
        return max(1, min(int(PART / (self.cost + (FILTER * self.half if self.layout else 0))), samples // self.half - 1))

    def parts(self, row: int, runs: list) -> Iterator[Part]:
        """Not from the beginning to the end, but all over the row: if it is a very long one, there are pictures of a part of it"""
        found = [(first + n * self.half, min(self.most, count - n), points) for first, count, points in runs for n in range(0, count, self.most)]
        step = round(0.618 * len(found))
        while math.gcd(step, len(found)) != 1:
            step += 1
        together = Row(row, sum(run.transforms for run in runs), len(found))
        return (Part(together, *found[n * step % len(found)]) for n in range(len(found)))

    def tasks(self) -> Iterator:
        rows = [row for row in range(self.question.rows) if not self.absent[row]]
        if not self.long:
            return iter(self._groups())
        first = self._quick(rows) if self.work > SEVERAL * QUICK else ()
        if not first:                       # Then each fourth row is soon there, and the others fill the picture
            rows = [row for n in (1, 3, 0, 2) for row in rows[n::4]]
        return itertools.chain(first, (part for row in rows for part in self.parts(row, self.runs(row))))

    def _groups(self) -> list:
        """Neighbours have most of their samples together, so they are made together. The groups are not in order: what is there first is all over the picture"""
        rows, length = self.question.rows, max(1e-9, self.length)
        size = max(1, min(int(PART / self.cost), int(max(PART_BYTES // self.file.size - self.points, 2 * self.points) / length)))
        groups = [range(first, min(rows, first + size)) for first in range(0, rows, size)]
        groups = [Group(group) for group in groups if not self.absent[group.start:group.stop].all()]
        bits = len(groups).bit_length()
        return [groups[n] for n in sorted(range(len(groups)), key=lambda n: f"{n:0{bits}b}"[::-1])]

    def _quick(self, rows: list) -> Iterator[Part]:
        """One piece of each row, not at the same place in each, or several of a very long one"""
        budget = max(1, int(QUICK / len(rows) / (self.cost + (FILTER * self.half if self.layout else 0)))) if rows else 0
        step = min(16, max(1, math.ceil(len(rows) * self.cost / QUICK)))        # If one transform for each row is too much, only some rows
        rows = rows[step // 2::step]
        for row in rows[1::4] + [row for n, row in enumerate(rows) if n % 4 != 1]:      # The first ones are all over the picture, and each time in order
            runs = self.runs(row)
            first, count, points = max(runs, key=lambda run: (run.transforms, run.points))
            number = min(count, budget)
            pieces = math.ceil(number / self.most)
            number = max(1, number // pieces)
            together = Row(row, sum(run.transforms for run in runs), pieces)
            for n in range(pieces):
                room = count // pieces - number
                yield Part(together, first + (n * (count // pieces) + int((row * 0.618034 + 0.5) % 1 * (room + 1))) * self.half, number, points)

    def span(self, task) -> tuple:
        """(first, count) of the samples that it needs, without what the filters need. A part of them can be outside of the file"""
        if isinstance(task, Part):
            return task.first, (task.transforms - 1) * self.half + task.points
        first, last = (self.middle_of(row) - self.half for row in (task.rows[0], task.rows[-1]))
        return first, last - first + self.points

    def about(self) -> dict:
        question = self.question
        return {"first": question.first, "count": question.count, "rows": question.rows, "columns": question.columns,
                "frequency": round(question.low + self.column / 2, 6), "column": self.column, "points": self.points, "transform": self.transform,
                **dict(zip(("low_level", "step"), SCALES[self.file.size])), "each": max(2, round(self.length / self.half)) if self.long else 1,
                "missing": self.missing()}


# -------------------------------------------------------------- the transforms --------------------------------------------------------------

class Columns(ctypes.Structure):
    """waterfall_view of waterfall_1_0.h"""
    _fields_ = [("low", ctypes.c_int64), ("bins", ctypes.c_size_t), ("columns", ctypes.c_size_t), ("firsts", ctypes.c_void_p), ("ends", ctypes.c_void_p),
                ("correction", ctypes.c_void_p), ("low_level", ctypes.c_float), ("step", ctypes.c_float)]


@functools.cache
def _library() -> ctypes.CDLL:
    library = ctypes.CDLL(str(compiled(SOURCE, options=FAST)), use_errno=True)
    pointer, number, size = ctypes.c_void_p, ctypes.c_int64, ctypes.c_size_t
    for name, result, arguments in (
            ("waterfall_create", pointer, (size, size, size, pointer, pointer)),
            ("waterfall_free", None, (pointer,)),
            ("waterfall_add", None, (pointer, pointer, number, number, number, size)),
            ("waterfall_add_short", ctypes.c_int, (pointer, pointer, size, pointer)),
            ("waterfall_take", None, (pointer, number, size, pointer, pointer)),
            ("waterfall_row", None, (pointer, pointer, pointer, ctypes.c_double, pointer, pointer)),
            ("waterfall_rows", ctypes.c_int, (pointer, pointer, pointer, number, pointer, pointer, size, pointer, pointer))):
        function = getattr(library, name)
        function.restype, function.argtypes = result, arguments
    return library


def prepare() -> None:
    """What takes long, but only once. As compiled(), if that does not work"""
    compiled(SOURCE, options=FAST)


@functools.lru_cache(maxsize=2)
def short_window(points: int, others: int, full_scale: float) -> np.ndarray:
    """For fewer points than the others have. Noise has the same level in both, or else there would be a bright line beside each gap. A carrier is weaker"""
    return window_of(points, full_scale) * np.float32(math.sqrt(points / others))


def window_of(points: int, full_scale: float) -> np.ndarray:
    """In pieces, as a long one would need much memory otherwise. Its sum is known: that of each cosine is 0"""
    window, factors = np.empty(points, np.float32), np.array(WINDOW) / (WINDOW[0] * points * full_scale)
    for first in range(0, points, 4096):
        turns = 2 * np.pi / points * np.arange(first, min(points, first + 4096))
        window[first:first + 4096] = sum(factor * np.cos(k * turns) for k, factor in enumerate(factors))
    return window


class Kernel:
    """The transforms of a plan, in C, for one thread. Python goes on with other threads while it runs"""
    waterfall = None

    def __init__(self, plan: Plan, other: Optional["Kernel"] = None):
        """other: of the same plan. Long transforms have large tables, and one of each is enough for all threads"""
        self.plan, self.library, self.other = plan, _library(), other       # so that the other one stays as long as this one
        size, decimation = plan.file.size, plan.decimation
        self.points, self.full_scale = plan.points // decimation, 128.0 if size == 2 else 32768.0
        window = None if other else window_of(self.points, self.full_scale)
        self.waterfall = self.library.waterfall_create(self.points, plan.transform // decimation, 8 if plan.layout else size,
                                                       None if other else window.ctypes.data, other and other.waterfall)
        if not self.waterfall:
            raise OSError(ctypes.get_errno(), "the transforms of the analysis")
        self.filter = Filter(plan.layout) if plan.layout else None
        self.columns = Columns(plan.lowest, plan.bins, plan.question.columns, plan.firsts.ctypes.data, plan.ends.ctypes.data, plan.correction.ctypes.data,
                               *SCALES[size])
        self.alone = False                                  # its thread is the only one that does something, while somebody records
        self.rooms = {}

    def __del__(self):
        if self.waterfall:
            self.library.waterfall_free(self.waterfall)

    def room(self, name: str, count: int, kind) -> np.ndarray:
        """Memory that is there until somebody asks for this name again. With new one for each read, Linux has to clear it each time, and it takes more in the end"""
        found = self.rooms.get(name)
        if found is None or len(found) < count:
            found = self.rooms[name] = np.empty(count, kind)
        return found[:count]

    def lead(self) -> int:
        """So many samples before the first transform have to go into the filters"""
        return round(self.plan.layout.delay) if self.filter else 0

    def needed(self, count: int) -> int:
        """Samples from there on, for so many from the first transform to the end of the last one"""
        return self.plan.layout.samples_for(max(1, count // self.plan.decimation)) if self.filter else count

    def filtered(self, samples: np.ndarray) -> np.ndarray:
        """samples: int16, I and Q in turns, without a gap at the beginning or the end of the file"""
        points = self.room("points", len(samples) // 2 // self.plan.decimation + 1, np.complex64)
        self.filter.begin()
        return points[:self.filter.take(samples, 0, len(samples) // 2, points)]

    def add(self, samples: np.ndarray, count: int, first: int, distance: int, transforms: int) -> None:
        self.library.waterfall_add(self.waterfall, samples.ctypes.data, count, first, distance, transforms)

    def add_short(self, samples: np.ndarray, count: int) -> None:
        """One transform of all these samples, which are fewer than the others have"""
        window = short_window(count, self.points, self.full_scale)
        if self.library.waterfall_add_short(self.waterfall, samples.ctypes.data, count, window.ctypes.data):
            raise MemoryError

    def take(self, total: np.ndarray, peak: np.ndarray) -> None:
        """Adds what came together to these"""
        self.library.waterfall_take(self.waterfall, self.plan.lowest, self.plan.bins, total.ctypes.data, peak.ctypes.data)

    def draw(self, total: np.ndarray, peak: np.ndarray, transforms: int, mean_row: np.ndarray, peak_row: np.ndarray) -> None:
        self.library.waterfall_row(ctypes.byref(self.columns), total.ctypes.data, peak.ctypes.data, 1 / transforms, mean_row.ctypes.data, peak_row.ctypes.data)

    def rows(self, samples: np.ndarray, count: int, firsts: np.ndarray, rows: np.ndarray, mean: np.ndarray, peak: np.ndarray) -> None:
        """One transform for each of these rows of a picture"""
        firsts, rows = np.ascontiguousarray(firsts, np.int64), np.ascontiguousarray(rows, np.uint32)
        if self.library.waterfall_rows(self.waterfall, ctypes.byref(self.columns), samples.ctypes.data, count, firsts.ctypes.data, rows.ctypes.data, len(rows),
                                       mean.ctypes.data, peak.ctypes.data):
            raise MemoryError


# ---------------------------------------------------------------- the threads ----------------------------------------------------------------

class Analysis:
    """The threads that make one picture, better and better"""

    def __init__(self, recordings: Recordings, reader: Reader, file, plan: Plan, signal: Callable):
        """file: it gets closed with the last thread. signal: called after that, so when all is done, or nothing will come any more"""
        self.recordings, self.reader, self.file, self.plan, self.signal = recordings, reader, file, plan, signal
        self.mean, self.peak = np.zeros((2, plan.question.rows, plan.question.columns), np.uint8)
        self.looked = plan.absent.astype(float)             # The part of each row that is in the picture. All of a gap
        self.tasks, self.coming, self.advised = plan.tasks(), collections.deque(), 0
        self.lock, self.drawing, self.alone = threading.Lock(), threading.Lock(), threading.Lock()
        self.stop, self.moved, self.running = threading.Event(), time.monotonic(), 0     # moved: when something was read the last time
        self.finished, self.problem, self.answers = False, None, []
        self.kernel: Optional[Kernel] = None                # the last one that was made. Each of them keeps the one before it
        self.free = []                                      # sums that no row needs now

    def start(self, threads: int) -> None:
        """Refused if the place has no thread left. With fewer than wanted it takes longer"""
        for n in range(threads):
            with self.lock:
                self.running += 1
            try:
                self.answers.append(self.reader.place.start(self._work, time.monotonic() + (0.0 if n else 1.0), self.reader.place.readers))
            except Refused:
                self._leave()
                if not n:
                    raise
                break

    def end(self) -> None:
        """If the place answers, no thread has the file open afterwards"""
        self.stop.set()
        end = time.monotonic() + 1.0
        for answer in self.answers:
            answer.done.wait(max(0.0, end - time.monotonic()))
        self.problem = None                                 # It knows where it happened, and so this analysis with all of its memory

    # ---- in the threads ----

    def _work(self) -> None:
        own = Reader(self.reader.place)                     # only for the time of the processor
        try:
            give_way()
            with self.drawing:                              # The first thread makes the tables
                kernel = self.kernel = Kernel(self.plan, self.kernel)
            while not self.stop.is_set() and (task := self._next()) is not None:
                try:
                    self._do(kernel, task)
                finally:
                    if kernel.alone:
                        kernel.alone = False
                        self.alone.release()
                self.recordings.traffic.count(own)
        except Stopped:
            pass
        except Exception as problem:
            if not self.stop.is_set():
                self.problem = problem
            self.stop.set()
        finally:
            self.recordings.traffic.count(own)
            self._leave()

    def _leave(self) -> None:
        with self.lock:
            self.running -= 1
            last = not self.running
        if last:
            self.file.close()
            self.kernel = None                              # A browser that is slow needs nothing but the picture
            self.free.clear()
            self.finished = not self.stop.is_set()
            self.signal()

    def _next(self):
        """The next task. Linux begins to read what those behind it need, so that no thread has to wait for the disk or the network"""
        new, room = [], 0 if self.recordings.recorded else AHEAD
        with self.lock:
            while not self.coming or self.advised < room and len(self.coming) < MOST_AHEAD:
                task = next(self.tasks, None)
                if task is None:
                    break
                self.coming.append(task)
                self.advised += self._bytes(task)[1]
                new.append(task)
            task = self.coming.popleft() if self.coming else None
            if task is not None:
                self.advised -= self._bytes(task)[1]
        if room:
            for each in new:
                if each is not task:
                    os.posix_fadvise(self.file.fileno(), *self._bytes(each), os.POSIX_FADV_WILLNEED)
        return task

    def _bytes(self, task) -> tuple:
        """(place in the file, number)"""
        first, count = self.plan.span(task)
        begin, end = max(0, first), min(self.plan.file.samples, first + count)
        return begin * self.plan.file.size, (end - begin) * self.plan.file.size

    def _read(self, kernel: "Kernel", begin: int, end: int) -> np.ndarray:
        """These samples of the file. While somebody records, only one thread does anything, and it reads whenever it is its turn"""
        size, recordings = self.plan.file.size, self.recordings
        data, done, place = kernel.room("bytes", (end - begin) * size, np.uint8), 0, begin * size
        while done < len(data):
            part = PIECE
            if recordings.recorded:
                if not recordings.traffic.rate:
                    raise Refused(503, "an analysis has to wait until the recording has ended")
                if not kernel.alone:
                    kernel.alone = self.alone.acquire(timeout=ASK)
                    part, pause = 0, 0.0
                else:
                    part, pause = recordings.traffic.turn(self.reader, recordings.job, recordings.others)
                    self.moved = time.monotonic()
                if not part:
                    if self.stop.wait(pause):
                        raise Stopped
                    continue
            try:
                got = os.preadv(self.file.fileno(), [memoryview(data)[done:done + part]], place + done)
            except OSError as problem:
                raise Refused(503, f"{self.reader.place.name}: {problem.strerror}") from problem
            if not got:
                raise Refused(409, "the file has become shorter")
            done, self.moved = done + got, time.monotonic()
            if self.stop.is_set():
                raise Stopped
        return data.view(np.int8 if size == 2 else np.int16)

    def _load(self, kernel: "Kernel", first: int, count: int) -> tuple:
        """What the transforms are made of, for these samples: (points, how many, number of the first one, counted from `first`)"""
        samples, begin, end = self.plan.file.samples, max(0, first), min(self.plan.file.samples, first + count)
        if not kernel.filter:
            return self._read(kernel, begin, end), end - begin, begin - first
        first, count = first - kernel.lead(), kernel.needed(count)
        begin, end = max(0, first), min(samples, first + count)
        data = kernel.room("samples", 2 * count, np.int16)
        data[:2 * (begin - first)] = data[2 * (end - first):] = 0
        data[2 * (begin - first):2 * (end - first)] = self._read(kernel, begin, end)
        points = kernel.filtered(data)
        return points, len(points), 0

    def _do(self, kernel: "Kernel", task) -> None:
        plan, (first, count) = self.plan, self.plan.span(task)
        points, number, offset = self._load(kernel, first, count)
        if isinstance(task, Group):
            rows = np.array([row for row in task.rows if not plan.absent[row]])
            places = np.array([plan.middle_of(row) - plan.half - first for row in rows.tolist()])
            kernel.rows(points, number, (places + plan.decimation // 2) // plan.decimation - offset, rows, self.mean, self.peak)
            self.looked[rows] = 1
            return
        if task.points < plan.points:       # It is between two gaps, so all of its samples are there
            kernel.add_short(points, max(1, task.points // plan.decimation))
        else:
            kernel.add(points, number, -offset, plan.half // plan.decimation, task.transforms)
        row = task.row
        with row.lock:
            if row.sums is None:
                row.sums = self._sums()
            kernel.take(*row.sums)
            row.done += task.transforms
            row.parts -= 1
            self._draw(kernel, row, *row.sums)
            if not row.parts:
                self.free.append(row.sums)
                row.sums = None

    def _sums(self) -> tuple:
        """(sum, peak) for a row, all 0. Those of rows that are complete are used again, so there are only as many as there are rows on their way"""
        try:
            found = self.free.pop()
        except IndexError:
            return np.zeros(self.plan.bins), np.zeros(self.plan.bins, np.float32)
        for each in found:
            each[:] = 0
        return found

    def _draw(self, kernel: "Kernel", row: Row, total: np.ndarray, peak: np.ndarray) -> None:
        """Only if this is more than what the picture has already"""
        with self.drawing:
            if row.done > self.looked[row.number] * row.transforms:
                kernel.draw(total, peak, row.done, self.mean[row.number], self.peak[row.number])
                self.looked[row.number] = row.done / row.transforms

    # ---- for the browser ----

    @property
    def begun(self) -> bool:
        """There is more to show than gaps, which are known from the beginning"""
        return bool(self.looked[~self.plan.absent].any())

    @property
    def shows(self) -> bool:
        """There is something near every row"""
        looked = self.looked.copy()         # numpy does not like it if another thread changes it meanwhile
        known, rows = np.flatnonzero(looked), len(looked)
        return self.begun and np.diff(known, prepend=-1, append=rows).max() <= max(2, rows // 16)

    @property
    def sketched(self) -> bool:
        """There is something in every row, but it is not all"""
        return 0 < self.looked.min() < 1

    def hangs(self) -> bool:
        if self.finished:                   # It only looks so, because the browser took a long time for the picture before the last one
            return False
        quiet, place = time.monotonic() - self.moved, self.reader.place
        return quiet > ANSWER or quiet > HANGS and place.hangs

    def picture(self, done: bool) -> Iterator[bytes]:
        """In parts. Where nothing was looked at yet, there is what is next to it"""
        looked = self.looked.copy()
        rows, known = np.arange(len(looked)), np.flatnonzero((looked > 0) & ~self.plan.absent)
        if len(known):
            above, below = (known[np.clip(np.searchsorted(known, rows) - n, 0, len(known) - 1)] for n in (1, 0))
            rows = np.where(self.plan.absent, rows, np.where(np.abs(rows - above) <= np.abs(below - rows), above, below))
        seen = 1.0 if done else min(0.999, math.floor(float(looked.mean()) * 1e4) / 1e4)
        text = json.dumps(self.plan.about() | {"seen": seen, "done": done, "slow": not done and self.recordings.recorded}, separators=(",", ":")).encode()
        yield len(text).to_bytes(4, "little") + text
        step = max(1, PACKET // self.mean.shape[1])
        for values in (self.mean, self.peak):
            for first in range(0, len(rows), step):
                yield values[rows[first:first + step]].tobytes()


class Bell:
    """So that one poll() can wait for this and for the browser"""

    def __init__(self):
        self.lock, self.file = threading.Lock(), os.eventfd(0, os.EFD_NONBLOCK | os.EFD_CLOEXEC)

    def ring(self) -> None:
        with self.lock:
            if self.file >= 0:
                os.eventfd_write(self.file, 1)

    def close(self) -> None:
        with self.lock:
            os.close(self.file)
            self.file = -1


BUSY = f"{MOST_ANALYSES} analyses are on their way already"


class Analyses:
    """All of them. There are not many at a time, because each takes what is left of the processor and of the disk"""

    def __init__(self, recordings: Recordings, threads: Optional[int] = None):
        self.recordings, self.free, self.waiting = recordings, threading.BoundedSemaphore(MOST_ANALYSES), threading.BoundedSemaphore(MOST_WAITING)
        # One processor stays free for the radio. The live view may lose something meanwhile. While somebody records, only one thread does anything
        self.threads = threads or max(1, min(MOST_THREADS, len(os.sched_getaffinity(0)) - 1))

    @staticmethod
    def add_options(parser: argparse.ArgumentParser) -> None:
        parser.add_argument("--analysis-threads", type=int, choices=range(1, MOST_THREADS + 1), metavar="N",
                            help=f"for each analysis of a recording, 1 to {MOST_THREADS}. If not given, all processors but one")

    @contextlib.contextmanager
    def begin(self, place: str, folder: str, file: str, query: str, signal: Callable, gone: Callable):
        """gone(): the browser is not there any more. Refused if it does not work, and Stopped if the browser goes while this waits for the others"""
        needs, first = contextlib.ExitStack(), threading.Lock()

        def give_back() -> None:
            """The recording, and the place among the few. With the last thread, as nobody else should wait for a browser that takes a picture slowly. But if
            the thread hangs, when the browser has gone"""
            if first.acquire(blocking=False):
                needs.close()

        def over() -> None:
            give_back()
            signal()

        try:
            with self._line():
                reader, about, source, gaps = needs.enter_context(self.recordings.analysis(place, folder, file, gone))
                try:
                    question = Question.of(query, about)
                    if not wait_for(self.free, PATIENCE, gone):
                        raise Refused(503, BUSY)
                    needs.callback(self.free.release)
                    analysis = Analysis(self.recordings, reader, source, Plan(question, about, gaps), over)
                except BaseException:
                    source.close()          # Else its threads close it
                    raise
            try:
                analysis.start(self.threads)
                yield analysis
            finally:
                analysis.end()
        finally:
            give_back()

    @contextlib.contextmanager
    def _line(self):
        if not self.waiting.acquire(blocking=False):
            raise Refused(503, BUSY)
        try:
            yield
        finally:
            self.waiting.release()


# ------------------------------------------------------------------- HTTP -------------------------------------------------------------------

class AnalysisHandler:
    """What the handler of a request does with /analysis. The rest is in radio_view_1_0.Handler, which has looked already who asks"""

    def send_analysis(self, path: str, query: str) -> None:
        analyses: Optional[Analyses] = self.server.view.analyses
        if analyses is None or self.command != "GET":
            return self.send_error(405 if analyses else 404)
        poll, self.begun = select.poll(), False
        poll.register(self.connection, select.POLLRDHUP)
        bell = Bell()
        try:
            with analyses.begin(*self._names(path, 3), query, bell.ring, lambda: poll.poll(0)) as analysis:
                give_way()                  # Also here: the samples in the rings come first
                self.connection.settimeout(STALL)
                poll.register(bell.file, select.POLLIN)
                self._send_pictures(analysis, poll)
        except Stopped:
            pass
        except Refused as problem:
            if not self.begun:              # Else the connection ends before a picture has said that it is the last one
                self.send_error(problem.code, str(problem))
        finally:
            bell.close()

    def _send_pictures(self, analysis: Analysis, poll: select.poll) -> None:
        own = Reader(analysis.reader.place)
        own.used, begin = time.thread_time(), time.monotonic()
        due = begin + FIRST
        while True:
            done, now = analysis.finished, time.monotonic()
            if analysis.problem:
                raise analysis.problem
            if done or (now >= due and (self.begun or analysis.shows or now >= begin + 1 and analysis.begun)) or not self.begun and analysis.sketched:
                if not self.begun:
                    self.begun = True
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.end_headers()
                for part in analysis.picture(done):
                    self.wfile.write(part)
                if done:
                    return
                # A browser that takes them slowly gets fewer
                after = time.monotonic()
                due = after + max(FIRST, (LATER - 1) * (after - begin), 2 * (after - now))
            if analysis.hangs():
                raise Refused(503, f"{analysis.reader.place.name} does not answer")
            analysis.recordings.traffic.count(own)
            pause = min(due - time.monotonic(), 0.25) if self.begun else 0.03
            if self.connection.fileno() in [file for file, _ in poll.poll(max(0.0, 1000 * pause))]:
                return
