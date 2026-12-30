# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The analysis of recorded files: the pictures against the same with numpy, and what a browser gets when it goes, when others ask, and when somebody records"""
import collections
import contextlib
import errno
import functools
import gc
import http.client
import json
import math
import os
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import weakref
from pathlib import Path
from types import SimpleNamespace
from typing import Iterator, Optional
from unittest import mock

import numpy as np

from dsp_coproc_python import analysis_1_0 as analysis
from dsp_coproc_python import radio_view_1_0 as radio_view
from dsp_coproc_python import recordings_1_0 as recordings
from dsp_coproc_python.analysis_1_0 import Analysis, Kernel, Plan, Question, window_of
from dsp_coproc_python.c_library_1_0 import SOFTWARE
from dsp_coproc_python.radio_view_1_0 import read_arguments
from dsp_coproc_python.radio_view_demo_1_0 import BITS, GAP, HOME, PACKETS, RECORDED, SECONDS, SHIFT, WIDE, make_recording
from dsp_coproc_python.recordings_1_0 import File, Place, Reader, Refused, Traffic, merged
from dsp_coproc_python.test_radio_view_1_0 import LONG, until
from dsp_coproc_python.test_recordings_1_0 import Program, entry, make
from dsp_coproc_python.test_recordings_1_0 import Recorded as WithRadio

RATE, CENTER = 1.536e6, 100e6                # of most files here
FULL = {2: 128.0, 4: 32768.0}                # full scale, by the bytes of a sample
FLOOR = 1e-30
# If filters go first, they are not flat, so the window sees what is slightly smeared. Measured: 2 % at the edges of what is shown and nothing in the middle,
# both rms, and 7 % for the worst of 20000 values
FILTERED = 0.1


def decibel(power) -> np.ndarray:
    return 10 * np.log10(np.asarray(power, float) + FLOOR)


def carrier(count: int, offset: float, level: float = 0.0, rate: float = RATE, first: int = 0) -> np.ndarray:
    """1 is full scale. offset: Hz from the center. level: dB"""
    return 10 ** (level / 20) * np.exp(2j * np.pi * (offset / rate * np.arange(first, first + count) % 1))


def noise(count: int, level: float, seed: int = 1) -> np.ndarray:
    """level: dB, of all of it"""
    return 10 ** (level / 20) * math.sqrt(0.5) * np.random.default_rng(seed).normal(size=(count, 2)).view(complex)[:, 0]


def words(samples: np.ndarray, size: int = 2) -> np.ndarray:
    values = np.rint(samples.astype(complex).view(float) * FULL[size])
    return np.clip(values, -FULL[size], FULL[size] - 1).astype(np.int8 if size == 2 else np.int16)


def file_of(data: np.ndarray, rate: float = RATE, center: float = CENTER) -> File:
    size = 2 * data.itemsize
    return File(f"samples-0.{'sc8' if size == 2 else 'sc16'}", size, rate, center, len(data) // 2, "")


def query(first: int, count: int, rows: int = 50, columns: int = 64, points: int = 0, **others) -> str:
    return "&".join(f"{name}={value}" for name, value in (dict(first=first, count=count, rows=rows, columns=columns, points=points) | others).items())


def levels(about: dict, values: np.ndarray) -> np.ndarray:
    return about["low_level"] + about["step"] * values.astype(float)


def pictures(stream) -> Iterator[tuple]:
    """(about, mean, peak) of each, in dB. stream: has read()"""
    while head := stream.read(4):
        about = json.loads(stream.read(int.from_bytes(head, "little")))
        size = about["rows"] * about["columns"]
        values = [np.frombuffer(stream.read(size), np.uint8).reshape(about["rows"], about["columns"]) for _ in range(2)]
        yield about, *(levels(about, each) for each in values)


class Pieces:
    """What Analysis.picture() yields, as a file"""

    def __init__(self, parts):
        self.data, self.place = b"".join(parts), 0

    def read(self, count: int) -> bytes:
        self.place += count
        return self.data[self.place - count:self.place]


class Nobody:
    """In the place of Recordings, if nobody records"""
    recorded, job, others = False, None, False

    def __init__(self):
        self.traffic = Traffic(10.0)


# ------------------------------------------------------------- the same with numpy -------------------------------------------------------------

@functools.lru_cache(maxsize=8)
def window(points: int) -> np.ndarray:
    turns = 2 * np.pi * np.arange(points) / points
    values = 0.35875 - 0.48829 * np.cos(turns) + 0.14128 * np.cos(2 * turns) - 0.01168 * np.cos(3 * turns)
    return values / values.sum()


def expected_places(count: int, gaps: list, about: dict) -> list:
    """(first sample, points) of all transforms of each row, straight from the description of the picture"""
    points, rows, half, short = about["points"], about["rows"], about["points"] // 2, about["points"] // 4
    edges = [about["first"] + about["count"] * n // rows for n in range(rows + 1)]
    if about["count"] <= rows * half or rows == 1 and about["count"] == points:
        return [[(about["first"] + about["count"] * (2 * n + 1) // (2 * rows) - half, points)] for n in range(rows)]
    present = np.ones(count + 1, np.int8)
    for first, number in gaps:
        present[first:first + number] = 0
    present[-1] = 0
    borders, places = np.flatnonzero(np.diff(present, prepend=0)).reshape(-1, 2).tolist(), []
    for low, high in borders:
        if high - low >= points:
            firsts = list(range(low, high - points + 1, half))
            places += [(first, points) for first in firsts] + ([(high - points, points)] if firsts[-1] != high - points else [])
        elif high - low >= short:
            places.append((low, high - low))
        if high - low >= half:
            places += [(low, short), (high - short, short)]
    found = []
    for begin, end in zip(edges, edges[1:]):
        own = [(first, size) for first, size in places if begin <= first + size // 2 < end]
        if all(size == short for _, size in own) and present[begin:end].any():
            low, high = max(borders, key=lambda piece: min(end, piece[1]) - max(begin, piece[0]))
            size, middle = min(points, high - low), (max(begin, low) + min(end, high)) // 2
            nearest = min(max(middle - size // 2, low), high - size), size
            own += [nearest] if nearest not in own else []
        found.append(own)
    return found


def expected(data: np.ndarray, rate: float, center: float, gaps: list, about: dict) -> tuple:
    """(mean, peak) in dB"""
    samples = data.astype(float).view(complex) / FULL[2 * data.itemsize]
    points, transform = about["points"], about["transform"]
    samples = np.concatenate([np.zeros(points), samples, np.zeros(points)])
    frequencies = center + (np.arange(transform) - transform // 2) * rate / transform
    low = about["frequency"] - about["column"] / 2
    column = np.floor((frequencies - low) / about["column"] + 1e-6).astype(int)
    own = [np.flatnonzero(column == n) for n in range(about["columns"])]
    own = [found if len(found) else [np.abs(frequencies - about["frequency"] - n * about["column"]).argmin()] for n, found in enumerate(own)]
    mean, peak = np.zeros((2, about["rows"], about["columns"]))
    for row, places in enumerate(expected_places(len(data) // 2, gaps, about)):
        if not places:
            continue
        power = []
        for size in {size for _, size in places}:       # A shorter one has the same noise
            firsts = np.array([first for first, each in places if each == size])
            part = samples[firsts[:, None] + points + np.arange(size)] * window(size) * math.sqrt(size / points)
            power.append(np.square(np.abs(np.fft.fftshift(np.fft.fft(part, transform, axis=1), axes=1))))
        power = np.concatenate(power)
        for result, values in ((mean, power.mean(axis=0)), (peak, power.max(axis=0))):
            result[row] = [values[found].max() for found in own]
    return decibel(mean), decibel(peak)


# -------------------------------------------------------------- the transforms --------------------------------------------------------------

class Transforms(unittest.TestCase):
    """The C code alone"""

    def kernel(self, points: int, transform: int, size: int) -> tuple:
        library = analysis._library()
        shape = window_of(points, 1.0)
        kernel = library.waterfall_create(points, transform, size, shape.ctypes.data, None)
        self.assertTrue(kernel)
        self.addCleanup(library.waterfall_free, kernel)
        return library, kernel

    def test_against_numpy(self):
        """All sizes and types, with zeros behind the window, and with samples that begin too late or end too early"""
        random = np.random.default_rng(1)
        for bits in range(6, 19):
            for zeros, kind in ((0, np.int8), (1, np.int16), (3, np.int8), (0, np.float32)):
                transform = 1 << bits
                points = max(5, transform >> zeros)
                with self.subTest(transform=transform, points=points, kind=kind):
                    data = random.normal(0, 40, 2 * (2 * points + 7)).astype(kind)
                    library, kernel = self.kernel(points, transform, 2 * data.itemsize)
                    first, distance = -(points // 2), points // 2 + 1
                    library.waterfall_add(kernel, data.ctypes.data, len(data) // 2, first, distance, 6)
                    low, bins = -transform // 2 + 3, transform - 8
                    total, peak = np.full(bins + 1, 7.0), np.zeros(bins + 1, np.float32)
                    library.waterfall_take(kernel, low, bins, total.ctypes.data, peak.ctypes.data)
                    samples = np.concatenate([np.zeros(points), data.astype(float).view(complex), np.zeros(4 * points)])
                    parts = [samples[points + first + n * distance:][:points] * window(points) for n in range(6)]
                    power = np.square(np.abs(np.fft.fftshift(np.fft.fft(parts, transform, axis=1), axes=1)))[:, 3:3 + bins]
                    limit = 2e-6 * math.sqrt(power.sum(axis=0).max())
                    self.assertLess(np.abs(np.sqrt(total[:-1] - 7) - np.sqrt(power.sum(axis=0))).max(), limit * 30)      # 30: the 7 has cost some digits
                    self.assertLess(np.abs(np.sqrt(peak[:-1]) - np.sqrt(power.max(axis=0))).max(), limit)
                    self.assertEqual((total[-1], peak[-1]), (7, 0))
                    # And all begins anew
                    library.waterfall_take(kernel, low, bins, total.ctypes.data, peak.ctypes.data)
                    self.assertLess(np.abs(np.sqrt(total[:-1] - 7) - np.sqrt(power.sum(axis=0))).max(), limit * 30)

    def test_short_ones(self):
        """With a window of its own that is shorter, among the others"""
        random = np.random.default_rng(1)
        for points, transform, kind in ((64, 64, np.int8), (1024, 4096, np.int16), (512, 1024, np.float32), (32768, 32768, np.int8)):
            data = random.normal(0, 40, 2 * points).astype(kind)
            samples, (library, kernel) = data.astype(float).view(complex), self.kernel(points, transform, 2 * data.itemsize)
            total, peak = np.zeros(transform), np.zeros(transform, np.float32)
            library.waterfall_add(kernel, data.ctypes.data, points, 0, 0, 1)
            wanted = [np.square(np.abs(np.fft.fft(samples * window(points), transform)))]
            for count in (points // 4, 5, points // 2 + 3, points):
                shape = window_of(count, 1.0)
                self.assertEqual(library.waterfall_add_short(kernel, data.ctypes.data, count, shape.ctypes.data), 0)
                wanted.append(np.square(np.abs(np.fft.fft(samples[:count] * window(count), transform))))
            self.assertEqual(library.waterfall_add_short(kernel, data.ctypes.data, points + 1, shape.ctypes.data), -1)
            library.waterfall_take(kernel, 0, transform, total.ctypes.data, peak.ctypes.data)
            limit = 2e-6 * math.sqrt(np.sum(wanted, axis=0).max())
            self.assertLess(np.abs(np.sqrt(total) - np.sqrt(np.sum(wanted, axis=0))).max(), limit)
            self.assertLess(np.abs(np.sqrt(peak) - np.sqrt(np.max(wanted, axis=0))).max(), limit)

    def test_wrong_use(self):
        shape = window_of(1 << 10, 1.0)
        for points, transform, size in ((64, 32, 2), (64, 96, 2), (128, 64, 2), (0, 64, 2), (64, 64, 3), (64, 1 << 21, 2)):
            self.assertFalse(analysis._library().waterfall_create(points, transform, size, shape.ctypes.data, None))
        library, kernel = self.kernel(256, 512, 2)
        for wrong in ((255, 512, 2), (256, 1024, 2), (256, 512, 4)):       # the tables of one that is different
            self.assertFalse(library.waterfall_create(*wrong, None, kernel))

    def test_threads_with_the_same_tables(self):
        """They do not disturb each other, and it does not matter which one ends first"""
        plan = plan_of(1 << 20, query(0, 1 << 20, 4, 1000, 8192))
        data, first = words(noise(1 << 18, -20)), Kernel(plan)
        kernels, results = [first, Kernel(plan, first)], {}
        kernels.append(Kernel(plan, kernels[1]))

        def work(n: int) -> None:
            for _ in range(20):
                results[n] = np.zeros(plan.bins), np.zeros(plan.bins, np.float32)
                kernels[n].add(data[4000 * n:], 100000, 0, 4096, 20)
                kernels[n].take(*results[n])

        for alone in (True, False):
            threads = [threading.Thread(target=work, args=(n,)) for n in range(3)]
            for thread in threads:
                thread.start()
                if alone:
                    thread.join()
            for thread in threads:
                thread.join()
            if alone:
                expected_results = dict(results)
        for n, each in results.items():
            np.testing.assert_array_equal(each, expected_results[n])
        del first, kernels[0], kernels[0]                   # The last one still has the tables of the first one
        kernels.insert(0, None), kernels.insert(0, None)
        work(2)
        np.testing.assert_array_equal(results[2], expected_results[2])

    def test_a_carrier_of_long_transforms(self):
        """Nothing appears elsewhere: what the arithmetic adds is less than 120 dB below the carrier"""
        for bits in (10, 13, 18):
            points = 1 << bits
            library, kernel = self.kernel(points, points, 8)
            data = carrier(points, 5 / points, rate=1.0).astype(np.complex64)
            total, peak = np.zeros(points), np.zeros(points, np.float32)
            library.waterfall_add(kernel, data.ctypes.data, points, 0, 0, 1)
            library.waterfall_take(kernel, 0, points, total.ctypes.data, peak.ctypes.data)
            self.assertAlmostEqual(decibel(total[5]), 0, delta=1e-3)
            self.assertLess(decibel(np.delete(total, range(2, 9))).max(), -120)


# ---------------------------------------------------------------- the plan ----------------------------------------------------------------

def plan_of(samples: int, text: str, gaps: Optional[list] = None, size: int = 2, rate: float = RATE) -> Plan:
    file = File("samples-0.sc8", size, rate, CENTER, samples, "")
    return Plan(Question.of(text, file), file, merged(gaps or [], samples))


def places_of(plan: Plan, row: int) -> list:
    """(first sample, points) of each transform"""
    return [(run.first + n * plan.half, run.points) for run in plan.runs(row) for n in range(run.transforms)]


class Plans(unittest.TestCase):
    def test_wrong_questions(self):
        file = File("samples-0.sc8", 2, RATE, CENTER, 100000, "")
        good = dict(first=0, count=100000, rows=10, columns=100, points=0)

        def ask(**change) -> Question:
            return Question.of("&".join(f"{name}={value}" for name, value in (good | change).items() if value is not None), file)

        self.assertEqual(ask(), Question(0, 100000, CENTER - RATE / 2, CENTER + RATE / 2, 10, 100, 0))
        self.assertEqual(ask(points=None).points, 0)
        self.assertEqual(ask(low=0, high=100000000)[2:4], (CENTER - RATE / 2, CENTER))      # cut to the channel
        self.assertEqual(ask(low=99900000)[2:4], (99.9e6, CENTER + RATE / 2))
        for change in (dict(first=-1), dict(first=99937), dict(first="x"), dict(first="1.0"), dict(first=""), dict(first=None), dict(first="1&first=2"), dict(first="+1"),
                       dict(first="\u0661"), dict(count=63), dict(count=100001), dict(first=1), dict(count=None), dict(count="1" * 30), dict(rows=0), dict(rows=2049),
                       dict(rows=None), dict(columns=15), dict(columns=4097), dict(columns=None), dict(points=1), dict(points=32), dict(points=100), dict(points=1 << 19),
                       dict(points=-64), dict(low=100000000, high=100000000), dict(low=100000001, high=100000000), dict(low=200000000), dict(high=0), dict(low="nan"),
                       dict(low="1e6"), dict(low="99900000.5")):
            with self.subTest(change=change), self.assertRaises(Refused) as caught:
                ask(**change)
            self.assertEqual(caught.exception.code, 400)
            self.assertRegex(str(caught.exception), "^(first|count|rows|columns|points|low) has to be ")
        with self.assertRaises(Refused):
            Question.of(query(0, 64), file._replace(samples=63))
        # One row can be as short as those of a picture, up to both ends of the file
        for first, count in ((0, 1), (99999, 1), (99990, 10)):
            self.assertEqual(ask(first=first, count=count, rows=1)[:2], (first, count))
            with self.assertRaises(Refused):
                ask(first=first, count=count, rows=2)
        self.assertEqual(plan_of(100000, query(777, 3, 1, 64, 512)).middle_of(0), 778)

    def test_points(self):
        """If the server chooses them: a bin for each column, but not if one could not see any more when something was"""
        wide = 15.36e6
        for seconds, low, high, points in ((20, None, None, 1024), (3600, None, None, 1024), (0.02, None, None, 1024), (0.001, None, None, 256),
                                           (20, 99900000, 100100000, 131072), (0.01, 99900000, 100100000, 4096), (0.0001, 99900000, 100100000, 512)):
            with self.subTest(seconds=seconds, low=low):
                ends = {} if low is None else dict(low=low, high=high)
                plan = plan_of(int(3600 * wide), query(0, int(seconds * wide), 800, 1000, **ends), rate=wide)
                self.assertEqual(plan.points, points)
                part = (plan.question.high - plan.question.low) / wide
                self.assertGreaterEqual(plan.transform * part, min(1000, 8 * points * part))
        self.assertEqual(plan_of(1000, query(0, 1000, 1, 4096, low=99999999, high=100000000)).points, 512)       # not longer than the file
        self.assertEqual(plan_of(64, query(0, 64, 1, 4096)).points, 64)

    def test_columns(self):
        """Each shown bin is in one column, in the right one, and no column is without a bin"""
        random = np.random.default_rng(3)
        for _ in range(200):
            columns, width = int(random.integers(16, 4097)), 10 ** random.uniform(1, math.log10(RATE))
            low = CENTER + random.uniform(-RATE / 2, RATE / 2 - width)
            points = int(random.choice([0, 64, 1024, 1 << 18]))
            plan = plan_of(1 << 22, query(0, 1 << 22, 5, columns, points, low=int(low), high=int(low + width) + 1))
            with self.subTest(plan=plan.question):
                edges, bin_width = np.arange(columns + 1) * plan.column + plan.question.low - CENTER, RATE / plan.transform
                firsts, ends = plan.firsts.astype(int), plan.ends.astype(int)
                self.assertTrue((ends > firsts).all() and ends.max() <= plan.bins <= plan.transform)
                places, own, little = (plan.lowest + np.arange(plan.bins)) * bin_width, np.zeros(plan.bins, int), 1e-5 * plan.column
                for n in range(columns):
                    inside = places[firsts[n]:ends[n]]
                    if inside[0] >= edges[n] - little and inside[-1] < edges[n + 1] + little:
                        own[firsts[n]:ends[n]] += 1
                    else:                                   # It has none of its own, but the next one. At the ends of the channel there may be none so near
                        self.assertEqual(len(inside), 1)
                        self.assertTrue(abs(inside[0] - edges[n:n + 2].mean()) <= bin_width * 0.51 or inside[0] in (-RATE / 2, RATE / 2 - bin_width))
                self.assertTrue((own[(places >= edges[0] + little) & (places < edges[-1] - little)] == 1).all())
                if plan.layout:
                    self.assertGreaterEqual(plan.transform / plan.decimation, analysis.SLOPE * plan.bins)
                    self.assertGreaterEqual(plan.points / plan.decimation, analysis.LEAST_SHORT)

    def test_gaps(self):
        self.assertEqual(merged([], 100).tolist(), [])
        self.assertEqual(merged([[5, 0], [90, 20], [10, 5], [15, 5], [12, 2], [30, 1], [200, 5]], 100).tolist(), [[10, 20], [30, 31], [90, 100]])
        plan = plan_of(1000, query(0, 1000, 10, 16, 64), [[0, 100], [150, 149], [400, 350], [999, 5]])
        self.assertEqual(plan.missing(), [[0, 1], [4, 3]])
        self.assertEqual(plan_of(1000, query(0, 1000, 10, 16, 64), [[0, 1000]]).missing(), [[0, 10]])
        self.assertEqual(list(plan_of(1000, query(0, 1000, 10, 16, 64), [[0, 1000]]).tasks()), [])
        self.assertEqual(list(plan_of(1000, query(0, 1000, 1000, 16, 64), [[0, 1000]]).tasks()), [])

    def random_plans(self, long: bool) -> Iterator[tuple]:
        random = np.random.default_rng(4)
        for _ in range(60):
            samples, points = int(random.integers(3000, 60000)), int(2 ** random.integers(6, 10))
            rows = int(random.integers(1, 40)) if long else 300
            gaps = [[int(random.integers(samples)), int(random.exponential(random.choice([50, 1500])))] for _ in range(random.integers(0, 7))]
            first = int(random.choice([0, random.integers(samples - 2000)]))
            count = int(random.choice([samples - first, random.integers(1000, samples - first + 1)]))
            if long == (count > rows * points // 2):
                yield plan_of(samples, query(first, count, rows, 16, points), gaps), gaps

    def test_no_sample_is_missed(self):
        """In rows that are longer than half a transform: each transform in the row in which its middle is, half over the next one, no gap in any, and none twice"""
        for plan, gaps in self.random_plans(True):
            with self.subTest(question=plan.question, gaps=gaps):
                samples, points, places, pieces = plan.file.samples, plan.points, [], plan.pieces.tolist()
                self.assertTrue(plan.long)
                for row in np.flatnonzero(~plan.absent).tolist():
                    found = places_of(plan, row)
                    self.assertTrue(found and all(any(low <= first and first + size <= high for low, high in pieces) for first, size in found))
                    self.assertEqual(len(set(found)), len(found))
                    own = [(first, size) for first, size in found if plan.edges[row] <= first + size // 2 < plan.edges[row + 1]]
                    self.assertLessEqual(len(found) - len(own), 1)          # If there is too little of it, it has one of the next row too
                    places += own
                self.assertEqual(len(set(places)), len(places))
                there, seen = np.zeros((2, samples), bool)
                for low, high in pieces:
                    there[low:high] = high - low >= points // 4             # Shorter ones are only looked at if the row has nothing else
                for first, size in places:
                    seen[first:first + size] = True
                # Of what is shown, but for half a transform at both ends, which belongs to rows that are not shown
                begin, end = plan.question.first, plan.question.first + plan.question.count
                shown = slice(begin + plan.half if begin else 0, end - plan.half if end < samples else samples)
                self.assertTrue((seen | ~there)[shown].all())

    def test_the_same_as_described(self):
        for long in (True, False):
            for plan, gaps in self.random_plans(long):
                with self.subTest(question=plan.question, gaps=gaps):
                    found = expected_places(plan.file.samples, gaps, plan.about())
                    for row in np.flatnonzero(~plan.absent).tolist():
                        self.assertEqual(sorted(found[row]), sorted(places_of(plan, row)) if long else [(plan.middle_of(row) - plan.half, plan.points)])

    def test_the_work_is_complete(self):
        """All transforms of a row are in its parts, once. The first pieces are some of them"""
        with mock.patch.multiple(analysis, PART=1 << 12, QUICK=4e3):
            quick = 0
            for plan, gaps in self.random_plans(True):
                parts = {}                                  # of each Row. The one of the first look at a row is another one than that of all of it
                for task in plan.tasks():
                    self.assertLessEqual(task.transforms, plan.most)
                    parts.setdefault(task.row, []).extend((task.first + n * plan.half, task.points) for n in range(task.transforms))
                for row in np.flatnonzero(~plan.absent).tolist():
                    wanted = sorted(places_of(plan, row))
                    found = [sorted(places) for each, places in parts.items() if each.number == row]
                    self.assertIn(wanted, found)
                    for each in found:
                        self.assertLessEqual(set(each), set(wanted))
                        self.assertEqual(len(set(each)), len(each))
                    quick += len(found) > 1
            self.assertGreater(quick, 20)
            for plan, _ in self.random_plans(False):
                rows = [row for group in plan.tasks() for row in group.rows]
                self.assertEqual(len(set(rows)), len(rows))
                self.assertLessEqual(set(np.flatnonzero(~plan.absent).tolist()), set(rows))


# --------------------------------------------------------------- the pictures ---------------------------------------------------------------

class Pictures(unittest.TestCase):
    """All of it but for HTTP"""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "samples"
        patch = mock.patch.object(analysis, "give_way")     # With the right priority they would get nothing while other programs need all of the computer
        patch.start()
        self.addCleanup(patch.stop)

    def analysis(self, data: np.ndarray, text: str, gaps: Optional[list] = None, rate: float = RATE, center: float = CENTER, threads: int = 3, **others) -> Analysis:
        data.tofile(self.path)
        file = file_of(data, rate, center)
        rung = threading.Event()
        found = Analysis(others.get("recordings") or Nobody(), Reader(Place("here", str(self.path.parent), None)), open(self.path, "rb", buffering=0),
                         Plan(Question.of(text, file), file, merged(gaps or [], file.samples)), rung.set)
        self.addCleanup(found.end)
        found.start(threads)
        found.rung = rung
        return found

    def picture(self, *arguments, **options) -> tuple:
        """(about, mean, peak) when it is done"""
        found = self.analysis(*arguments, **options)
        self.assertTrue(found.rung.wait(LONG))
        if found.problem:
            raise found.problem
        self.assertTrue(found.finished and found.file.closed)
        result, = pictures(Pieces(found.picture(True)))
        return result

    def compare(self, data: np.ndarray, text: str, gaps: Optional[list] = None, little: float = 1e-3, **options) -> dict:
        """With numpy. Each value may be wrong by what it takes to make it a byte, and by this part of what is in the row"""
        about, mean, peak = self.picture(data, text, gaps, **options)
        wanted = expected(data, options.get("rate", RATE), options.get("center", CENTER), gaps or [], about)
        there = np.ones(about["rows"], bool)
        for first, count in about["missing"]:
            there[first:first + count] = False
        least, most, rounding = about["low_level"], about["low_level"] + 255 * about["step"], 10 ** (about["step"] / 2 / 20) - 1
        for name, found, right in zip(("mean", "peak"), (mean, peak), wanted):
            found, right = (10 ** (np.clip(values[there], least, most) / 20) for values in (found, right))
            limit = (rounding * 1.01 + 1e-3) * right + little * np.sqrt(np.square(right).mean(axis=1))[:, None]
            self.assertLess((np.abs(found - right) / limit).max(), 1, name)
            row = np.sqrt(np.square(right).mean(axis=1))[:, None]
            self.assertLess(np.sqrt(np.square((found - right) / row).mean()), rounding + little / 5, name)
        return about

    def something(self, count: int) -> np.ndarray:
        """Noise, a carrier, and a short piece of another one now and then"""
        samples = noise(count, -30) + carrier(count, 0.21 * RATE, -20)
        for begin in range(count // 20, count - 700, count // 7):
            samples[begin:begin + 700] += carrier(700, -0.12 * RATE + begin, -12)
        return samples

    def test_against_numpy(self):
        """Few and many transforms in a row, all lengths, both formats, and columns that are wider or narrower than a bin"""
        count = 60000
        for size in (2, 4):
            data = words(self.something(count), size)
            for text in (query(0, count), query(0, count, 1, 700, 1024), query(1234, 40000, 7, 100, 64), query(0, count, 200, 256, 256), query(0, count, 300, 64, 2048),
                         query(777, 5000, 333, 90, 512), query(59936, 64, 20, 64, 64), query(0, 64, 100, 33, 1024), query(30000, 200, 2048, 16, 8192),
                         query(0, count, 3, 4096, 64), query(11, 50001, 13, 77, 32768), query(0, count, 5, 300, 262144),
                         query(5000, 64, 1, 100, 64), query(5000, 640, 10, 100, 64), query(0, count, 160, 64, 512), query(0, count, 100, 64, 1024),
                         query(0, 5, 1, 64, 256), query(count - 1, 1, 1, 64, 256)):
                with self.subTest(size=size, text=text):
                    self.compare(data, text)

    def test_a_part_of_the_frequencies(self):
        """The filters of the zoom go first if the part is small. That changes nothing"""
        count, seen = 200000, set()
        data = words(self.something(count))
        for middle, width in ((0.21 * RATE, 40e3), (0.21 * RATE, 5e3), (-0.12 * RATE, 200e3), (-0.12 * RATE, 600e3), (0.45 * RATE, 0.1 * RATE), (-0.49 * RATE, 0.02 * RATE)):
            ends = dict(low=int(CENTER + middle - width / 2), high=int(CENTER + middle + width / 2))
            for text in (query(0, count, 20, 200, **ends), query(50000, 30000, 100, 200, **ends), query(0, count, 40, 100, 16384, **ends),
                         query(0, count, 9, 100, 2048, **ends), query(0, 20000, 64, 50, 65536, **ends), query(count - 9000, 9000, 64, 50, **ends)):
                with self.subTest(text=text):
                    seen.add(plan_of(count, text).decimation)
                    about = self.compare(data, text, little=FILTERED)
                    self.assertTrue(about["done"])
        self.assertGreater(len(seen), 4)
        self.assertIn(1, seen)

    def test_gaps(self):
        """Rows that are missing are named. In the others, there is nothing that is not in the samples: a border inside of a transform would be seen everywhere"""
        count, gaps = 120000, [[30000, 9000], [70000, 100], [70300, 50], [110000, 10000]]
        samples = carrier(count, 0.21 * RATE, -6) + noise(count, -60)
        for first, number in gaps:
            samples[first:first + number] = 0
        data = words(samples, 4)
        about = self.compare(data, query(0, count, 40, 64, 512), [gaps[0], gaps[2], gaps[1], gaps[3]])
        self.assertEqual(about["missing"], [[10, 3], [37, 3]])
        _, mean, peak = self.picture(data, query(0, count, 40, 64, 512), gaps)
        self.assertTrue((mean[10:13] == about["low_level"]).all() and (peak[37:] == about["low_level"]).all())
        away = np.abs(np.arange(64) - (0.21 + 0.5) * 64) > 3
        there = [row for row in range(37) if row not in (10, 11, 12)]
        self.assertLess(peak[there][:, away].max(), -65)
        self.assertGreater(self.picture(data, query(0, count, 40, 64, 512))[2][there][:, away].max(), -45)     # So it matters that they are known
        about = self.compare(data, query(25000, 20000, 400, 64, 512), gaps)        # Rows that are shorter than a transform
        self.assertEqual(about["missing"], [[100, 180]])
        about, mean, _ = self.picture(data, query(31000, 5000, 20, 64, 64), gaps)
        self.assertEqual((about["missing"], about["done"], mean.max()), ([[0, 20]], True, about["low_level"]))

    def test_a_gap_alone_is_no_picture(self):
        """Gaps are known at once. But that is no reason to show all else as if it were empty"""
        found = self.analysis(words(noise(100000, -20)), query(0, 100000, 100), [[2000, 95000]], threads=0)
        self.addCleanup(found.file.close)
        self.assertGreater(found.looked.mean(), 0.9)
        self.assertFalse(found.begun or found.shows)
        found.looked[0] = 0.5
        self.assertTrue(found.begun and found.shows)

    def test_many_gaps(self):
        count = 100000
        gaps = [[n, 40] for n in range(100, count, 300)]    # A transform has no room between them
        samples = carrier(count, 0.1 * RATE, -10)
        for first, number in gaps:
            samples[first:first + number] = 0
        for points in (64, 256, 1024):
            about = self.compare(words(samples), query(0, count, 30, 64, points), gaps)
            self.assertEqual(about["missing"], [])

    def test_gaps_and_filters(self):
        """The same if the filters of the zoom go first"""
        count, gaps = 200000, [[30000, 9000], [70000, 100], [78000, 50], [190000, 10000]]
        samples = carrier(count, 0.21 * RATE, -20) + noise(count, -40)
        for first, number in gaps:
            samples[first:first + number] = 0
        for points in (2048, 8192, 16384):
            text = query(0, count, 20, 64, points, low=int(CENTER + 0.2 * RATE), high=int(CENTER + 0.22 * RATE))
            self.assertGreater(plan_of(count, text).decimation, 1)
            self.compare(words(samples, 4), text, gaps, little=FILTERED)

    def test_nothing_gets_lost(self):
        """A short burst has nearly the same level wherever it is: in a row or between two of them, however long they are, and beside a gap"""
        points, offset = 2048, 0.2 * RATE

        def level(count: int, first: int, length: int, rows: int, gaps: list) -> float:
            samples = noise(count, -70)
            samples[first:first + length] += carrier(length, offset, -10)
            for begin, number in gaps:
                samples[begin:begin + number] = 0
            about, _, peak = self.picture(words(samples, 4), query(0, count, rows, 64, points), gaps)
            own = slice(max(0, (first - points) * rows // count), (first + length + points) * rows // count + 1)
            return peak[own, int((0.2 + 0.5) * 64)].max()

        for part in (0.3, 0.51, 0.67, 0.76, 0.91, 1.0, 1.1, 2.3):
            rows, high = 20, round(part * points)
            found = [level(rows * high, 8 * high + high * n // 8 - 50, 100, rows, []) for n in range(9)]
            self.assertLess(max(found) - min(found), 13.6, part)            # Between the middles of two windows, both have 13.3 dB less than there
        count, first, length = 40 * points, 20 * points, points // 8
        best = level(count, first, length, 10, [])
        for what, begin, gaps in (("first", 0, []), ("last", count - length, []), ("behind a gap", first, [[first - 300, 300]]),
                                  ("before a gap", first, [[first + length, 300]]), ("between two", first, [[first - 600, 300], [first + 900, 300]]), ("between two, close", first, [[first - 300, 100], [first + 400, 100]])):
            self.assertGreater(level(count, begin, length, 10, gaps), best - 5, what)

    def test_carriers(self):
        """Where they are and as strong as they are, up to both ends of the channel, whatever is shown"""
        count = 50000
        for offset, low, high in ((-0.48, -0.5, 0.5), (0.48, -0.5, 0.5), (0.0, -0.5, 0.5), (0.2501, 0.2, 0.3), (0.2501, 0.25, 0.2503), (-0.4999, -0.5, -0.499),
                                  (0.4999, 0.49, 0.5), (0.31, 0.3099, 0.3102)):
            for size in (2, 4):
                data = words(carrier(count, offset * RATE, -0.1), size)
                for rows, first, part in ((10, 0, count), (100, 20000, 3000)):
                    ends = {} if high - low == 1 else dict(low=int(CENTER + low * RATE), high=int(CENTER + high * RATE))
                    with self.subTest(offset=offset, low=low, size=size, rows=rows):
                        about, mean, peak = self.picture(data, query(first, part, rows, 500, **ends))
                        middle = first + part * (np.arange(rows) + 0.5) / rows
                        inside = (middle >= about["points"] / 2) & (middle <= count - about["points"] / 2)      # Else there are zeros in its transform
                        self.assertTrue(inside.any())
                        for found in (mean[inside], peak[inside]):
                            strongest = found == found.max(axis=1)[:, None]         # Some are next to each other, as zeros make a line wide
                            place = (strongest * np.arange(500)).sum(axis=1) / strongest.sum(axis=1)
                            place = about["frequency"] + about["column"] * place - CENTER
                            self.assertLess(np.abs(place - offset * RATE).max(), max(about["column"], RATE / about["transform"]) * 1.01)
                            self.assertLess(np.abs(found.max(axis=1) + 0.1).max(), 1.15)            # between two bins it is 0.8 dB weaker

    def test_packets(self):
        """A short one is in the row and column in which it is, in no other row, and as strong as it is in the peak of any row, however many samples this has"""
        count, length = 3000000, 3000
        samples, offset = noise(count, -40), -0.3141 * RATE
        begins = [0, 500123, 1234567, 2999999 - length]
        for begin in begins:
            samples[begin:begin + length] += carrier(length, offset, -10)
        data = words(samples)
        for ends in ({}, dict(low=int(CENTER + offset - 20000), high=int(CENTER + offset + 30000))):
            for points in (0, 256, 1024):
                with self.subTest(ends=ends, points=points):
                    about, mean, peak = self.picture(data, query(0, count, 1000, 300, points, **ends))
                    if about["points"] > length:            # It is spread over the window then
                        continue
                    column = round((CENTER + offset - about["frequency"]) / about["column"])
                    strong = np.flatnonzero(peak[:, column] > -11.5)
                    wanted = sorted({row for begin in begins for row in range((begin + 600) // 3000, (begin + length - 600) // 3000 + 1)})
                    self.assertLessEqual(set(wanted), set(strong.tolist()))
                    self.assertLessEqual(len(strong), len(wanted) + 5)
                    self.assertLess(np.delete(peak, [row + n for row in strong for n in (-1, 0, 1) if row + n < 1000], axis=0).max(), -40)
        for begin in begins:                                # And closer: the ends of the packet are where they are
            first = max(0, min(count - 9000, begin - 3000))
            about, mean, peak = self.picture(data, query(first, 9000, 900, 100, 256, low=int(CENTER + offset - 50000), high=int(CENTER + offset + 50000)))
            np.testing.assert_array_equal(mean, peak)       # One transform for each row
            strong = np.flatnonzero(mean.max(axis=1) > -16) * 10 + 5 + first       # 6 dB less, where half of the window is in it
            self.assertAlmostEqual(strong[0], begin, delta=25)
            self.assertAlmostEqual(strong[-1], begin + length, delta=25)

    def test_as_in_the_live_view(self):
        """The same samples have the same level there"""
        self.assertEqual(analysis.WINDOW, radio_view.WINDOW)
        spectrum = radio_view.Spectrum(radio_view.Choice(0, 1024, 1))
        data = words(self.something(1024), 4)
        spectrum._add(data.astype(np.float32).view(np.complex64)[None])
        about, mean, _ = self.picture(np.concatenate([data, data]), query(256, 512, 1, 1024, 1024, low=int(CENTER - RATE / 2), high=int(CENTER + RATE / 2)))
        self.assertEqual((about["each"], about["points"], about["transform"]), (1, 1024, 1024))
        there = decibel(np.fft.fftshift(spectrum.sum))
        self.assertLess(np.abs(mean[0] - there)[there > -90].max(), 0.4)

    def test_better_and_better(self):
        """Each picture is about all rows, and what comes later is nearer to the last one"""
        count = 1500000
        data = words(noise(count, -20) + carrier(count, 0.1 * RATE, -20))
        for text, decimated in ((query(0, count, 100, 128, 256), False), (query(0, count, 300, 64, 1024, low=int(CENTER), high=int(CENTER + RATE / 8)), True),
                                (query(0, count, 1, 128, 1024), False), (query(0, count, 1000, 64, 2048), False)):
            with self.subTest(text=text), mock.patch.multiple(analysis, QUICK=2e5, PART=1 << 14):
                self.assertEqual(plan_of(count, text).layout is not None, decimated)
                steps, found = [], None
                do = Analysis._do

                def step(own: Analysis, *arguments) -> None:
                    do(own, *arguments)
                    if own.looked.any():
                        steps.append(next(pictures(Pieces(own.picture(False)))))

                with mock.patch.object(Analysis, "_do", step):
                    found = self.analysis(data, text, threads=1)
                    self.assertTrue(found.rung.wait(LONG))
                _, mean, peak = last = next(pictures(Pieces(found.picture(True))))
                self.assertEqual((last[0]["seen"], last[0]["done"]), (1, True))
                self.assertGreater(len(steps), 20)
                seen = [about["seen"] for about, _, _ in steps]
                self.assertEqual(seen, sorted(seen))
                self.assertLess(seen[-1], 1)
                place = np.argmax(mean.mean(axis=0))
                for about, some_mean, some_peak in steps[len(steps) // 8::len(steps) // 8]:
                    self.assertFalse(about["done"])
                    self.assertTrue((some_peak >= some_mean).all())
                    self.assertGreater(some_mean[:, place].min(), mean[:, place].mean() - 4)        # no row is empty
                self.compare(data, text, little=FILTERED if decimated else 1e-3)

    def test_fast_for_all_rows(self):
        """The first pieces are for all rows, before anything else is done"""
        plan = plan_of(1 << 28, query(0, 1 << 28, 500, 100, 1024))
        tasks = plan.tasks()
        first = [next(tasks) for _ in range(500)]
        self.assertEqual({task.row.number for task in first}, set(range(500)))
        self.assertLess(sum(task.transforms for task in first) * 1024, 1.2 * analysis.QUICK)
        places = {(task.first + plan.half - plan.edges[task.row.number]) // 10000 for task in first}
        self.assertGreater(len(places), 30)                 # not at the same place in each
        # If there is less to do, there is no first look, but each fourth row comes first
        plan = plan_of(1 << 25, query(0, 1 << 25, 500, 100, 1024))
        rows = [task.row.number for task in plan.tasks()]
        self.assertEqual(sorted(set(rows)), list(range(500)))
        self.assertLessEqual(np.diff(sorted(set(rows[:len(rows) // 4])), prepend=-1, append=500).max(), 5)

    def test_a_file_that_gets_shorter(self):
        data = words(noise(3000000, -20))
        found = Analysis._read

        def cut(*arguments):
            os.truncate(self.path, 100000)
            return found(*arguments)

        with mock.patch.object(Analysis, "_read", cut), self.assertRaises(Refused) as caught:
            self.picture(data, query(0, 3000000))
        self.assertEqual(caught.exception.code, 409)

    def test_memory(self):
        """What one analysis needs is a few times its picture, however long the file and its transforms are"""
        plan = plan_of(1 << 34, query(0, 1 << 34, 2048, 4096, 1 << 18))
        tasks = plan.tasks()
        largest = max((next(tasks) for _ in range(200)), key=lambda task: task.transforms)
        self.assertLessEqual(plan.span(largest)[1] * plan.file.size, 1 << 21)
        count = 1 << 24
        data = np.zeros(2 * count, np.int8)
        with mock.patch.object(Analysis, "_sums", autospec=True, side_effect=Analysis._sums) as made:
            found = self.analysis(data, query(0, count, 40, 64, 1 << 18), threads=4)
            self.assertTrue(found.rung.wait(LONG))
        self.assertGreaterEqual(made.call_count, 40)
        self.assertLessEqual(len(found.free), 8)            # and not one for each row


# ------------------------------------------------------------------ the server ------------------------------------------------------------------

class Browser(Program):
    """What the tests with a server need"""
    URL = "/analysis/NAS/one/samples-0.sc8"

    def recording(self, data: np.ndarray, name: str = "one", gaps: Optional[list] = None, **others) -> None:
        folder = self.nas / name
        form = "sc8" if data.itemsize == 1 else "sc16"
        make(folder, entry(0, 1, form), **others)
        data.tofile(folder / f"samples-0.{form}")
        about = json.loads((folder / "recording.json").read_text())
        about["files"] = [entry(0, len(data) // 2, form, RATE, CENTER, lost_by_radio=gaps or [])]
        stamp = os.stat(folder / "recording.json").st_mtime
        (folder / "recording.json").write_text(json.dumps(about))
        os.utime(folder / "recording.json", (stamp, stamp))

    def large(self, count: int = 1 << 27) -> None:
        """A file with a hole, which takes no room"""
        self.recording(words(noise(4096, -20)))
        os.truncate(self.nas / "one" / "samples-0.sc8", 2 * count)
        path = self.nas / "one" / "recording.json"
        stamp = os.stat(path).st_mtime
        path.write_text(path.read_text().replace('"samples": 4096', f'"samples": {count}'))
        os.utime(path, (stamp, stamp))

    def open(self, text: str, url: str = URL) -> http.client.HTTPResponse:
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=LONG)
        self.addCleanup(connection.close)
        connection.request("GET", f"{url}?{text}")
        answer = connection.getresponse()
        answer.connection = connection
        return answer

    def hold(self, text: str = query(0, 1 << 27)) -> socket.socket:
        """Somebody who has asked, and does not read. It goes on until he goes"""
        connection = socket.create_connection(("127.0.0.1", self.port), LONG)
        self.addCleanup(connection.close)
        before = len(self.running)
        connection.sendall(f"GET {self.URL}?{text} HTTP/1.1\r\nHost: localhost\r\n\r\n".encode())
        until(lambda: len(self.running) > before)
        return connection

    def serve(self, *options, **others):
        view = super().serve(*options, **others)
        self.running, start, end = [], Analysis.start, Analysis.end

        def begins(own: Analysis, threads: int) -> None:
            start(own, threads)
            self.running.append(own)

        def ends(own: Analysis) -> None:
            end(own)
            with contextlib.suppress(ValueError):
                self.running.remove(own)

        for patch in (mock.patch.object(Analysis, "start", begins), mock.patch.object(Analysis, "end", ends)):
            patch.start()
            self.addCleanup(patch.stop)
        return view

    def slow(self, seconds: float = 1.0) -> SimpleNamespace:
        """Reading takes so long, until the analysis is stopped or somebody changes `seconds` of what this returns. So nothing ends before a test has looked at it"""
        read, now = Analysis._read, SimpleNamespace(seconds=seconds)

        def slowly(own: Analysis, *arguments):
            own.stop.wait(now.seconds)
            return read(own, *arguments)

        patch = mock.patch.object(Analysis, "_read", slowly)
        patch.start()
        self.addCleanup(patch.stop)
        return now


class Asked(Browser):
    """What a browser gets"""

    def test_answer(self):
        self.serve()
        data, gaps = words(noise(100000, -25) + carrier(100000, 0.2 * RATE, -20)), [[50000, 10000]]
        data[100000:120000] = 0
        self.recording(data, gaps=gaps)
        answer = self.open(query(0, 100000, 40, 100, 256))
        self.assertEqual((answer.status, answer.headers["Content-Type"], answer.headers["Content-Length"], answer.headers["Connection"]),
                         (200, "application/octet-stream", None, "close"))
        *_, (about, mean, peak) = pictures(answer)          # to the end of the connection
        self.assertEqual({name: about[name] for name in about if name not in ("low_level", "step")}, {
            "first": 0, "count": 100000, "rows": 40, "columns": 100, "frequency": CENTER - RATE / 2 + RATE / 200, "column": RATE / 100, "points": 256, "transform": 256,
            "each": 20, "missing": [[20, 4]], "seen": 1.0, "done": True, "slow": False})
        wanted = expected(data, RATE, CENTER, gaps, about)
        there = [row for row in range(40) if not 20 <= row < 24]
        self.assertLess(np.abs(mean - wanted[0])[there].max(), 0.3)
        self.assertLess(np.abs(peak - wanted[1])[there].max(), 0.3)
        until(lambda: not self.view.recordings.analysing and not self.running)

    def test_priority(self):
        """All that reads, computes or sends a picture is the last of all for the processor"""
        self.enterContext(mock.patch.object(analysis, "give_way", self.give_way))
        self.serve("--analysis-threads", "2")
        self.recording(words(noise(10000, -20)))
        found, do, picture = set(), Analysis._do, Analysis.picture

        def does(*arguments) -> None:
            found.add(("computes", os.sched_getscheduler(0)))
            do(*arguments)

        def shows(*arguments):
            found.add(("sends", os.sched_getscheduler(0)))
            return picture(*arguments)

        with mock.patch.multiple(Analysis, _do=does, picture=shows):
            *_, (about, _, _) = pictures(self.open(query(0, 10000)))
        self.assertTrue(about["done"])
        self.assertEqual(found, {("computes", os.SCHED_IDLE), ("sends", os.SCHED_IDLE)})

    def test_16_bits(self):
        self.serve()
        data = words(noise(50000, -70) + carrier(50000, -0.2 * RATE, -50), 4)
        self.recording(data)
        *_, (about, mean, _) = pictures(self.open(query(0, 50000, 10, 100), "/analysis/NAS/one/samples-0.sc16"))
        self.assertAlmostEqual(mean.max(), -50, delta=1)
        self.assertLess(np.abs(mean - expected(data, RATE, CENTER, [], about)[0]).max(), 0.35)

    def test_wrong_requests(self):
        self.serve()
        self.recording(words(noise(10000, -20)))
        (self.nas / "one" / "radio.nmea").write_text("where somebody has been")
        (self.disk / "secret").write_text("secret" * 100)
        good = query(0, 10000)
        for text in ("", "first=0", good + "&rows=5", good.replace("rows=50", "rows=5000"), good.replace("count=10000", "count=10001"), good + "&low=x"):
            code, headers, body = self.ask("GET", f"{self.URL}?{text}")
            self.assertEqual((code, headers["Content-Type"]), (400, "application/json"))
            self.assertIn(" has to be ", json.loads(body)["error"])
        for url in ("/analysis/NAS/one/radio.nmea", "/analysis/NAS/one/recording.json", "/analysis/NAS/one/samples-1.sc8", "/analysis/NAS/two/samples-0.sc8",
                    "/analysis/other/one/samples-0.sc8", "/analysis/NAS/one", "/analysis/NAS/one/samples-0.sc8/", "/analysis/", "/analysis", "/analysis/NAS/one/../../secret",
                    "/analysis/NAS/%2e%2e/secret", "/analysis/NAS/one/%2e%2e%2f%2e%2e%2fsecret", "/analysis/NAS/%ff/samples-0.sc8"):
            code, _, body = self.ask("GET", f"{url}?{good}")
            self.assertEqual(code, 404, url)
            self.assertNotIn(str(self.disk).encode(), body)
        self.assertEqual(self.ask("HEAD", f"{self.URL}?{good}")[0], 405)
        self.assertEqual(self.ask("POST", f"{self.URL}?{good}", b"")[0], 404)
        self.assertEqual(self.ask("GET", f"{self.URL}?{good}", Host="other.example")[0], 421)
        make(self.nas / "runs", entry(), state="running", written=time.time())
        self.assertEqual(self.ask("GET", f"/analysis/NAS/runs/samples-0.sc8?{good}")[0], 409)
        os.truncate(self.nas / "one" / "samples-0.sc8", 100)
        self.assertEqual(self.ask("GET", f"{self.URL}?{good}")[0], 409)
        until(lambda: not self.view.recordings.analysing)
        self.assertEqual(self.view.recordings.traffic.line, [])

    def test_without_places(self):
        self.places = {}
        self.serve()
        self.assertEqual(self.ask("GET", f"{self.URL}?{query(0, 100)}")[0], 404)

    def test_only_to_look(self):
        """Nothing is changed by an analysis"""
        self.serve("--view-only")
        self.recording(words(noise(10000, -20)))
        self.assertEqual(self.ask("GET", f"{self.URL}?{query(0, 10000)}")[0], 200)

    def test_one_after_the_other(self):
        """Pictures until all is done, some time apart"""
        self.serve("--analysis-threads", "2")
        self.large(1 << 25)
        self.slow(0.005)
        times, picture = [], Analysis.picture       # times: when each of them was begun, and not when it was here

        def noted(own: Analysis, done: bool):
            times.append(time.monotonic())
            return picture(own, done)

        with mock.patch.multiple(analysis, QUICK=1e6, FIRST=0.1), mock.patch.object(Analysis, "picture", noted):
            seen = [about["seen"] for about, _, _ in pictures(self.open(query(0, 1 << 25, 200, 100, 1024)))]
            self.assertEqual(len(times), len(seen))
            self.assertGreater(len(times), 2)
            self.assertGreaterEqual(min(np.diff(times[:-1]), default=1), 0.1)
            self.assertEqual((seen, seen[-1]), (sorted(seen), 1))

    def test_the_processor(self):
        """What an analysis uses does not count for the spectra"""
        self.serve("--analysis-threads", "2")
        self.large(1 << 29)
        traffic, used, own = self.view.recordings.traffic, time.process_time(), self.view._used()
        *_, (about, _, _) = pictures(self.open(query(0, 1 << 25, 200, 100, 1024)))
        until(lambda: not self.running)
        used = time.process_time() - used
        self.assertTrue(about["done"])
        self.assertTrue(0.6 * used < traffic.used <= used, (traffic.used, used))
        self.assertAlmostEqual(self.view._used() - own, used - traffic.used, delta=0.1)
        # And not only when one is over: a long one would slow down the spectra until then
        connection, before = self.hold(query(0, 1 << 29)), traffic.used
        until(lambda: traffic.used > before + 0.2)
        self.assertTrue(self.running[0].running)
        connection.close()
        until(lambda: not self.running)

    def test_threads(self):
        self.assertEqual(read_arguments(["--listen", "127.0.0.1:0", "--memory", "x", "--analysis-threads", "3"]).analysis_threads, 3)
        for wrong in ("0", "5", "x"):
            with mock.patch("sys.stderr"), self.assertRaises(SystemExit):
                read_arguments(["--listen", "127.0.0.1:0", "--memory", "x", "--analysis-threads", wrong])
        for processors, threads in ((1, 1), (2, 1), (3, 2), (4, 3), (5, 4), (64, 4)):
            with mock.patch.object(os, "sched_getaffinity", lambda _, count=processors: set(range(count))):
                self.assertEqual(analysis.Analyses(None).threads, threads)

    def test_two_at_once(self):
        """A third one waits for its place, but not for ever"""
        self.serve()
        self.large()
        slow = self.slow()
        with mock.patch.object(analysis, "PATIENCE", 0.4):
            both = [self.hold(), self.hold()]
            begin = time.monotonic()
            code, headers, body = self.ask("GET", f"{self.URL}?{query(0, 5000)}")
            self.assertEqual((code, headers["Retry-After"], json.loads(body)["error"]), (503, "5", "2 analyses are on their way already"))
            self.assertGreater(time.monotonic() - begin, 0.35)
            self.assertEqual(self.ask("GET", "/recordings/NAS/one/recording.json")[0], 200)     # They are no downloads
        third = []
        thread = threading.Thread(target=lambda: third.append(self.ask("GET", f"{self.URL}?{query(0, 5000)}")[0]))
        thread.start()
        time.sleep(0.2)
        self.assertEqual(third, [])
        slow.seconds = 0
        both[0].close()
        thread.join(LONG)
        self.assertEqual(third, [200])

    def test_a_browser_that_goes(self):
        """The work ends at once, while it reads, while it computes, while it sends to somebody who does not take it, and while it waits for a place"""
        self.serve("--analysis-threads", "2")
        self.large(1 << 29)
        threads = threading.active_count()
        for text in (query(0, 1 << 29, 100), query(0, 1 << 29, 100, points=262144), query(0, 1 << 29, 2000, 4096, 64), query(0, 1 << 29, 1)):
            took = []
            for wait in (0.0, 0.4):
                with self.subTest(text=text, wait=wait):
                    connection = self.hold(text)
                    own, = self.running
                    time.sleep(wait)
                    self.assertTrue(own.running and not own.finished)
                    connection.close()
                    begin, used = time.monotonic(), time.process_time()
                    until(lambda: not self.running and own.file.closed)
                    took.append(time.monotonic() - begin)
                    self.assertLess(time.process_time() - used, 0.6)
                    self.assertFalse(own.running)
            # Usually 0.01 to 0.1 s. Other programs or the disk can hold up one of them for longer, but not both
            self.assertLess(min(took), 2.5, text)
        self.slow()
        both = [self.hold(), self.hold()]
        took = []
        with mock.patch.object(analysis, "PATIENCE", 3 * LONG):     # So nothing but the end of the connection ends this in time
            for _ in range(2):
                third = socket.create_connection(("127.0.0.1", self.port), LONG)
                third.sendall(f"GET {self.URL}?{query(0, 5000)} HTTP/1.1\r\nHost: localhost\r\n\r\n".encode())
                until(lambda: self.view.recordings.analysing["NAS", "one"] == 3 if self.view.recordings.analysing else False)
                begin = time.monotonic()
                third.close()
                until(lambda: self.view.recordings.analysing["NAS", "one"] == 2)
                took.append(time.monotonic() - begin)
        self.assertLess(min(took), 2.5)
        for each in both:
            each.close()
        until(lambda: not self.view.recordings.analysing and threading.active_count() <= threads)

    def test_a_browser_that_is_slow(self):
        """It takes one picture for so long that nobody has read anything from the file for some time, as there was nothing left to read"""
        self.serve()
        self.large(1 << 25)
        self.slow(0.001)
        with mock.patch.object(analysis, "ANSWER", 0.3):
            answer = self.open(query(0, 1 << 25, 2048, 4096, 1024))
            until(lambda: self.running and self.running[0].finished)
            time.sleep(0.5)
            self.assertTrue(self.running)                   # It still sends
            self.assertEqual(answer.read().count(b'"done":true'), 1)

    def test_browsers_that_take_nothing(self):
        """Only the work counts, and not how long somebody needs for his picture: others get theirs, and the recording can be deleted"""
        self.serve()
        self.recording(words(noise(100000, -20)))
        most, sent = 2 * 2048 * 4096, []
        for _ in range(3):
            connection = socket.socket()
            self.addCleanup(connection.close)
            connection.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
            connection.connect(("127.0.0.1", self.port))
            connection.sendall(f"GET {self.URL}?{query(0, 100000, 2048, 4096)} HTTP/1.1\r\nHost: localhost\r\n\r\n".encode())
            sent.append(connection)
        until(lambda: len(self.running) == 3 and all(own.finished for own in self.running))
        # If it waited for them, it would be refused after PATIENCE: they stay for STALL, which is longer
        self.assertLess(analysis.PATIENCE, analysis.STALL)
        self.assertEqual(self.ask("GET", f"{self.URL}?{query(0, 5000)}")[0], 200)
        self.assertEqual(self.ask("DELETE", "/recordings/NAS/one")[0], 200)
        self.assertEqual(len(self.running), 3)
        got = bytearray()
        while data := sent[0].recv(1 << 20):                # Its picture is complete all the same
            got += data
        self.assertGreater(len(got), most)

    def test_who_takes_nothing_at_all(self):
        with mock.patch.object(analysis, "STALL", 0.3):
            self.serve()
            self.recording(words(noise(100000, -20)))
            connection = self.hold(query(0, 100000, 2048, 4096))
            until(lambda: not self.running)
            connection.close()

    def test_the_line(self):
        """Those that wait for a place have connections that the pages need. So not all of them wait"""
        self.serve()
        self.large()
        self.slow()
        with mock.patch.object(analysis, "PATIENCE", 4.0):
            both, codes = [self.hold(), self.hold()], []
            begin = time.monotonic()

            def ask() -> None:
                codes.append((self.ask("GET", f"{self.URL}?{query(0, 5000)}")[0], time.monotonic() - begin < 3.5))

            threads = [threading.Thread(target=ask) for _ in range(analysis.MOST_WAITING + 5)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(LONG)
            self.assertEqual(collections.Counter(codes), {(503, True): 5, (503, False): analysis.MOST_WAITING})
            for each in both:
                each.close()

    def test_a_disk_that_fails(self):
        self.serve()
        self.recording(words(noise(10000, -20)))
        made, begin = [], Analysis.__init__

        def makes(own: Analysis, *arguments) -> None:
            begin(own, *arguments)
            made.append(weakref.ref(own))

        def fails(*_) -> None:
            raise OSError(errno.EIO, "Input/output error")

        gc.collect()
        gc.disable()                                        # It must not need this: it comes only now and then
        self.addCleanup(gc.enable)
        with mock.patch.object(os, "preadv", fails), mock.patch.object(Analysis, "__init__", makes):
            for _ in range(3):
                code, _, body = self.ask("GET", f"{self.URL}?{query(0, 10000)}")
                self.assertEqual((code, json.loads(body)["error"]), (503, "NAS: Input/output error"))
        until(lambda: [own() for own in made] == [None] * 3)
        self.assertEqual(self.ask("GET", f"{self.URL}?{query(0, 10000)}")[0], 200)

    def test_the_gaps_are_read_once(self):
        """recording.json can have hundreds of thousands of them, and somebody who zooms asks for many pictures"""
        self.serve()
        data = words(noise(20000, -20))
        self.recording(data, gaps=[[5000, 100]])
        self.recording(data, "two", gaps=[[6000, 100]])
        self.recording(data, "three")
        reads, read, about = [], recordings.Place._over, lambda text: next(pictures(self.open(text)))[0]["missing"]

        def counted(place, name: str, folder: int) -> tuple:
            reads.append(name)
            time.sleep(0.1)
            return read(place, name, folder)

        text = query(0, 20000, 200)
        with mock.patch.object(recordings.Place, "_over", counted):
            threads = [threading.Thread(target=self.ask, args=("GET", f"{self.URL}?{text}")) for _ in range(6)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(LONG)
            self.assertEqual(reads, ["one"])
            self.assertEqual(about(text), [[50, 1]])
            self.assertEqual(next(pictures(self.open(text, self.URL.replace("one", "two"))))[0]["missing"], [[60, 1]])
            self.assertEqual(about(text), [[50, 1]])
            self.assertEqual(reads, ["one", "two"])
            # Not those of a file that is another one now
            path = self.nas / "one" / "recording.json"
            path.write_text(path.read_text().replace("5000", "7000"))
            self.assertEqual(about(text), [[70, 1]])
            for name in ("two", "three", "one"):
                self.assertEqual(self.ask("GET", f"{self.URL.replace('one', name)}?{text}")[0], 200)
            self.assertEqual(reads, ["one", "two", "one", "three", "one"])
            self.assertEqual(self.ask("DELETE", "/recordings/NAS/one")[0], 200)
            self.assertEqual(self.ask("GET", f"{self.URL}?{text}")[0], 404)

    def test_deleting(self):
        """Not while somebody looks at it. But who has just left it can delete it at once"""
        self.serve()
        self.large()
        self.slow()
        connection = self.hold()
        with mock.patch.object(recordings, "GIVEN_UP", 0.2):
            code, _, body = self.ask("DELETE", "/recordings/NAS/one")
            self.assertEqual((code, json.loads(body)["error"]), (409, "somebody analyzes this recording at the moment"))
        connection.close()
        with mock.patch.object(recordings, "GIVEN_UP", LONG / 2):     # A busy computer may need longer than usual
            self.assertEqual(self.ask("DELETE", "/recordings/NAS/one")[::2], (200, b'{"ok": true, "kept": false}'))
        self.assertEqual(self.ask("GET", f"{self.URL}?{query(0, 5000)}")[0], 404)

    def test_a_place_that_hangs(self):
        """As a file server that does not answer any more while somebody reads. The others do not wait, and threads that hang are not more and more"""
        self.serve("--analysis-threads", "4")
        self.large()
        make(self.places["SD card"] / "two", entry(count=5000))
        answers, read, hanging = threading.Event(), os.preadv, os.stat(self.nas / "one" / "samples-0.sc8").st_ino
        self.addCleanup(answers.set)

        def slow(file: int, *arguments):
            if os.fstat(file).st_ino == hanging:
                answers.wait(LONG)
            return read(file, *arguments)

        other = f"/analysis/SD%20card/two/samples-0.sc8?{query(0, 5000)}"
        with mock.patch.object(os, "preadv", slow), mock.patch.object(analysis, "ANSWER", 0.5), mock.patch.object(Analysis, "end", lambda own: own.stop.set()):
            before = threading.active_count()
            for _ in range(5):
                begin = time.monotonic()
                code, _, body = self.ask("GET", f"{self.URL}?{query(0, 1 << 27)}")
                self.assertEqual((code, json.loads(body)["error"]), (503, "NAS does not answer"))
                self.assertLess(time.monotonic() - begin, LONG / 2)
                self.assertEqual(self.ask("GET", other)[0], 200)
                self.assertEqual(len(self.list()["recordings"]), 2)
            until(lambda: not self.view.recordings.analysing)
            until(lambda: threading.active_count() <= before + recordings.READERS + 2)      # The others only need a moment to end
            answers.set()
            until(lambda: threading.active_count() <= before)
        *_, (about, _, _) = pictures(self.open(query(0, 5000)))
        self.assertTrue(about["done"])

    def test_the_demonstration(self):
        """Its recording is one that the list and the analysis know, and the packets in it are where they are said to be"""
        self.serve()
        make_recording(self.nas)
        found, = self.list()["recordings"]
        self.assertEqual((found["state"], found["seconds"], found["problem"], found["gaps"], [file["rate"] for file in found["files"]]),
                         ("complete", SECONDS, None, 1, [WIDE / decimation for _, decimation in RECORDED]))
        for file, (center, _) in zip(found["files"], RECORDED):
            rate, count = file["rate"], file["bytes"] // 2
            url, rows = file["url"].replace("/recordings/", "/analysis/"), 1000        # of 2 ms
            *_, (about, _, peak) = pictures(self.open(query(0, count, rows, 1000), url))
            self.assertEqual(about["missing"], [[round(GAP[0] * 500), int(GAP[1] * 500)]])
            for which, frequency in enumerate(HOME):
                packets = [(begin, seconds) for begin, own, seconds in PACKETS if own == which]
                if abs(frequency - center) > rate / 2:
                    continue
                places = about["frequency"] + about["column"] * np.arange(1000)
                own = peak[:, np.abs(places - frequency) < SHIFT].max(axis=1)
                strong = set(np.flatnonzero(own > np.median(own) + 8).tolist())
                wanted = {row for begin, seconds in packets for row in range(int(begin * 500), int((begin + seconds) * 500) + 1)}
                self.assertLessEqual(len(strong ^ wanted), len(packets))        # A row that has only the edge of one
            # The bits in turns at the beginning are three lines, half of the bits a second away from each other
            begin, which, _ = PACKETS[0]
            *_, (about, mean, _) = pictures(self.open(query(int((begin + 2e-4) * rate), int(4e-4 * rate), 1, 400, 4096 if rate > 1e7 else 1024,
                                                            low=int(HOME[which] - 100e3), high=int(HOME[which] + 100e3)), url))
            lines = [mean[0][abs(about["frequency"] + about["column"] * np.arange(400) - HOME[which] - offset * BITS / 2) < 3e3].max() for offset in (-1, -0.5, 0, 0.5, 1)]
            self.assertGreater(min(lines[::2]), max(lines[1::2]) + 6)


class DuringARecording(Browser):
    """The recording comes first"""
    radio = WithRadio.radio

    def setUp(self):
        super().setUp()
        patch = mock.patch.object(recordings, "BEHIND", 60)     # as in the tests of the recordings
        patch.start()
        self.addCleanup(patch.stop)

    def test_it_waits(self):
        """Only one thread, slowly, also if the recording begins in the middle. Afterwards all of them again"""
        self.radio()
        self.serve("--analysis-threads", "3", "--download-rate", "4")
        self.large()
        slow = self.slow()                                  # Else it is over before the recording has begun
        answer, busy, most = self.open(query(0, 1 << 27, 100, 100, 1024)), [0], [0]
        turn, waits = Traffic.turn, threading.Lock()

        def counted(own: Traffic, *arguments):
            with waits:
                busy[0] += 1
                most[0] = max(most[0], busy[0])
            try:
                return turn(own, *arguments)
            finally:
                with waits:
                    busy[0] -= 1

        with mock.patch.object(Traffic, "turn", counted):
            stream = pictures(answer)
            self.assertFalse(next(stream)[0]["slow"])
            self.record({"place": "SD card", "channels": [0, 1, 2]})
            slow.seconds = 0
            read, own, taken = os.preadv, self.running[0], []
            with mock.patch.object(os, "preadv", lambda file, *others: taken.append(read(file, *others)) or taken[-1]), self.turns() as found:
                begin = time.monotonic()
                until(lambda: len(taken) > 60)              # 1 s
                bytes_read, passed = sum(taken), time.monotonic() - begin
            large = [size for size in taken if size > recordings.SMALL_PIECE]       # Each thread can have had one before it was so
            self.assertLessEqual(len(large), 3)
            self.assertLess(bytes_read - sum(large), 4e6 * passed + 5 * recordings.SMALL_PIECE)
            self.check_turns(found, 4, 50)
            self.assertEqual(most[0], 1)
            about = next(about for about, _, _ in stream if about["slow"] or about["done"])
            self.assertFalse(about["done"])
            self.record({"stop": True})
            until(lambda: not self.view.recordings.job)
            *_, (about, _, _) = stream
            self.assertEqual((about["done"], about["slow"], about["seen"]), (True, False, 1))
            self.assertFalse(own.alone.locked())
        self.assertEqual(self.view.recordings.last["lost_by_recorder"], 0)

    def test_none_at_all(self):
        """With --download-rate 0. One that has begun ends, and does not say that it was done"""
        self.radio()
        self.serve("--download-rate", "0")
        self.large(1 << 26)
        slow = self.slow(0.1)
        answer = self.open(query(0, 1 << 26, 100, 100, 1024))
        stream = pictures(answer)
        self.assertFalse(next(stream)[0]["done"])
        slow.seconds = 1.0                                  # It must not be over before the recording has begun
        self.record({"place": "SD card", "channels": [0]})
        until(lambda: not self.running)
        self.assertFalse(any(about["done"] for about, _, _ in stream))
        code, _, body = self.ask("GET", f"{self.URL}?{query(0, 5000)}")
        self.assertEqual((code, json.loads(body)["error"]), (503, "an analysis has to wait until the recording has ended"))
        self.record({"stop": True})
        until(lambda: not self.view.recordings.job)
        slow.seconds = 0
        self.assertEqual(self.ask("GET", f"{self.URL}?{query(0, 5000)}")[0], 200)


class Compilers(unittest.TestCase):
    def test_no_wrong_access(self):
        """All that uses the C code once more, with checks for each access to memory and for what C does not define"""
        compiler = shlex.split(os.environ.get("CC", "cc"))
        library = subprocess.run([*compiler, "-print-file-name=libasan.so"], capture_output=True, text=True).stdout.strip()
        if not os.path.isabs(library):
            self.skipTest("this compiler has no address sanitizer")
        code = ("import unittest; from dsp_coproc_python import analysis_1_0, zoom_1_0; "
                "analysis_1_0.FAST = zoom_1_0.FAST = zoom_1_0.FAST + ('-g', '-fsanitize=address,undefined', '-fno-sanitize-recover=all'); "
                "unittest.main('dsp_coproc_python.test_analysis_1_0', argv=['x', 'Transforms', 'Pictures.test_against_numpy', 'Pictures.test_gaps', "
                "'Pictures.test_a_part_of_the_frequencies'])")
        result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=Path(__file__).resolve().parents[1],
                                env=os.environ | {"LD_PRELOAD": library, "ASAN_OPTIONS": "detect_leaks=0", "OPENBLAS_NUM_THREADS": "1"})
        self.assertEqual(result.returncode, 0, result.stderr[-3000:])
        self.assertIn("Ran 8 tests", result.stderr)

    def test_for_the_boards(self):
        """Only that it compiles there, without a warning"""
        compiler = shutil.which("aarch64-linux-gnu-gcc")
        if not compiler:
            self.skipTest("there is no compiler for aarch64")
        with tempfile.TemporaryDirectory() as folder:
            for tuned in ("cortex-a53", "cortex-a72"):
                subprocess.run([compiler, *analysis.FAST, f"-mtune={tuned}", "-o", f"{folder}/waterfall.so", str(SOFTWARE / analysis.SOURCE)], check=True)


del Program, WithRadio                       # Their tests belong to test_recordings_1_0

if __name__ == "__main__":
    unittest.main()
