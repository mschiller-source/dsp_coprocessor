# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The view of the radio: the spectra of known signals, and what a browser gets when the radio, the settings or other browsers do something unusual"""
import base64
import contextlib
import http.client
import json
import os
import re
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Callable, Optional
from unittest import mock

import numpy as np

from dsp_coproc_python import radio_view_1_0 as radio_view
from dsp_coproc_python.gnss.nmea_1_0 import sentence
from dsp_coproc_python.radio_view_1_0 import (BAND_RATES, BINS, LOW, MOST_VIEWERS, WIDE_RATE, Choice, Control, Refused, Ring, Server, Spectrum, State, View,
                                              Viewer, Zoom, read_arguments)
from dsp_coproc_python.radio_view_demo_1_0 import ANTENNAS, CONNECTORS, OSCILLATOR, PAIR, USUAL_BANDS, USUAL_CENTER, Clock, Connectors, FakeRadio
from dsp_coproc_python.sample_ring_1_0 import ENDED, FAILED, Gap, SampleRing, connector_names
from dsp_coproc_python.zoom_1_0 import Filter, Layout, plan

LONG = 40                                    # seconds that anything may take before it counts as broken
RATES = (1.536e6, 512e3, 1.024e6)            # a tenth of those of the radio, so that a busy computer can write them in real time
NOISE_WIDTH = 2.0044                         # bins: of the window. So much more noise is in a bin than between two of them


def until(true: Callable, seconds: float = LONG) -> None:
    end = time.monotonic() + seconds
    while not true():
        if time.monotonic() > end:
            raise AssertionError("it takes too long")
        time.sleep(0.01)


def tone(rate: float, offset: float, level: float, count: int, first: int = 0) -> np.ndarray:
    """level: dB of full scale. offset: Hz from the center"""
    return 32768 * 10 ** (level / 20) * np.exp(2j * np.pi * (offset / rate * np.arange(first, first + count) % 1))


def long_tone(turns: float, level: float, count: int, first: int = 0) -> np.ndarray:
    """The same for many samples, much faster. turns: in one sample"""
    slow = np.exp(2j * np.pi * (turns * (first + 1024 * np.arange(count // 1024 + 1)) % 1))
    return 32768 * 10 ** (level / 20) * np.outer(slow, np.exp(2j * np.pi * (turns * np.arange(1024) % 1))).reshape(-1)[:count]


def words(samples: np.ndarray) -> np.ndarray:
    return np.rint(np.stack([samples.real, samples.imag], axis=1)).astype(np.int16).reshape(-1)


def levels(event: dict, name: str = "mean") -> np.ndarray:
    values = np.frombuffer(base64.b64decode(event[name]), np.uint8)
    return event["low"] + event["step"] * values


class Folder(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir="/dev/shm")
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.memory = str(self.folder / "memory")


class Spectra(Folder):
    """Without a browser and a clock: the test says when samples come"""
    RATE, CENTER, CAPACITY = 1.024e6, 100e6, 1 << 19

    def make(self, bits: int = 16) -> tuple:
        path = str(self.folder / "ring")
        writer = SampleRing.create(path, self.memory, self.RATE, self.CENTER, 1 << 15, bits, size=4 * (self.CAPACITY + (1 << 15)))
        self.addCleanup(writer.close)
        ring = Ring(path, self.memory)
        self.addCleanup(ring.close)
        return writer, ring

    def look(self, spectrum: Spectrum, ring: Ring) -> dict:
        """At all samples since the last time"""
        ring.look()
        spectrum.cost = 1e-9
        spectrum.take(ring, 1.0)
        data = spectrum.event(spectrum.begun + 1 / spectrum.choice.rate)
        return data and json.loads(data.partition(b"data: ")[2])

    def begin(self, bins: int) -> tuple:
        writer, ring = self.make()
        spectrum = Spectrum(Choice(0, bins, 1))
        self.assertIsNone(self.look(spectrum, ring))
        return writer, ring, spectrum

    def test_tones(self):
        """At the right place, on the right side, and as strong as they are, up to the edges"""
        for bins, places in ((bins, {(place * side + (side < 0) * -1) % bins: level for place, level in (
                (0, -20.0), (5, -31.0), (bins // 4, -50.0), (bins // 2, -40.0), (bins // 2 + 9, -10.0), (bins - 20, -60.0), (bins - 6, -25.0))})
                for bins in BINS for side in (1, -1)):
            with self.subTest(bins=bins, places=places):
                self.assertTrue(0 in places or bins - 1 in places)
                writer, ring, spectrum = self.begin(bins)
                writer.write(words(sum(tone(self.RATE, (place - bins // 2) * self.RATE / bins, level, 90 * bins) for place, level in places.items())))
                event = self.look(spectrum, ring)
                self.assertEqual((event["channel"], event["center"], event["rate"], event["bins"]), (0, self.CENTER, self.RATE, bins))
                self.assertAlmostEqual(event["seconds"], 90 * bins / self.RATE, places=5)
                self.assertLess(abs(event["time"] - time.time()), LONG)
                for name in ("mean", "peak"):
                    found = levels(event, name)
                    self.assertEqual(len(found), bins)
                    for place, level in places.items():
                        self.assertAlmostEqual(found[place], level, delta=0.3)
                    # The window makes a carrier 4 bins wide on each side. All else is far below, also behind the edges, where the frequencies begin again
                    away = np.min([np.abs((np.arange(bins) - place + bins // 2) % bins - bins // 2) for place in places], axis=0) >= 4
                    self.assertLess(found[away].max(), -95)

    def test_full_scale_and_between_two_bins(self):
        writer, ring, spectrum = self.begin(1024)
        writer.write(words(tone(self.RATE, 50e3, -0.001, 1 << 16)))
        self.assertAlmostEqual(levels(self.look(spectrum, ring))[512 + 50], 0, delta=0.3)
        writer.write(words(tone(self.RATE, 50.5e3, -10, 1 << 16)))
        found = levels(self.look(spectrum, ring))
        self.assertAlmostEqual(found[512 + 50], -10.83, delta=0.3)
        self.assertAlmostEqual(found[512 + 51], -10.83, delta=0.3)

    def test_noise(self):
        """Its level in a bin is that of the noise in so many Hz, times the width of the window"""
        random = np.random.default_rng(3)
        for bins, size in ((256, 1000.0), (1024, 100.0), (4096, 3000.0)):
            with self.subTest(bins=bins):
                writer, ring, spectrum = self.begin(bins)
                writer.write(words(size * (random.standard_normal(300000) + 1j * random.standard_normal(300000))))
                event = self.look(spectrum, ring)
                expected = 10 * np.log10(2 * size ** 2 / 32768 ** 2 * NOISE_WIDTH / bins)
                self.assertAlmostEqual(levels(event).mean(), expected, delta=0.2)
                # The largest of so many values that are spread like the power of noise
                self.assertAlmostEqual(levels(event, "peak").mean(), expected + 10 * np.log10(np.log(300000 // bins) + 0.58), delta=0.5)
                ring.measure(random)
                self.assertAlmostEqual(ring.level, 20 * np.log10(size / 32768), delta=0.3)

    def test_burst(self):
        """1 ms in 0.3 s is in the peaks, and hardly in the mean"""
        writer, ring, spectrum = self.begin(256)
        count, start, length = 300 * 1024, 77777, 1024
        samples = tone(self.RATE, -200e3, -40, count)
        samples[start:start + length] += tone(self.RATE, 100e3, -20, length)
        writer.write(words(samples))
        event = self.look(spectrum, ring)
        self.assertAlmostEqual(levels(event, "peak")[128 + 25], -20, delta=0.3)
        self.assertAlmostEqual(levels(event)[128 + 25], -20 + 10 * np.log10(length / count), delta=1.5)
        self.assertAlmostEqual(levels(event)[128 - 50], -40, delta=0.3)

    def test_lost_samples(self):
        """Pieces with zeros in them would show frequencies that are not there"""
        writer, ring, spectrum = self.begin(1024)
        place, lost = 0, 0
        for size, gap in ((10000, 1), (30001, 5000), (1023, 7), (40000, 333), (50000, 0)):
            writer.write(words(tone(self.RATE, 100e3, -10, size, place)))
            writer.lost(gap)
            place, lost = place + size + gap, lost + gap
        event = self.look(spectrum, ring)
        found = levels(event)
        self.assertAlmostEqual(found[612], -10, delta=0.3)
        self.assertLess(np.delete(found, range(608, 617)).max(), -95)
        self.assertLess(np.delete(levels(event, "peak"), range(608, 617)).max(), -95)
        self.assertLess(event["seconds"], (place - lost) / self.RATE)
        self.assertGreater(event["seconds"], 0.8 * (place - lost) / self.RATE)
        self.assertEqual((ring.known, ring.ring.missing), (4, (4, lost)))
        # Nothing but a gap
        writer.lost(100000)
        self.assertIsNone(self.look(spectrum, ring))

    def test_more_gaps_than_the_ring_remembers(self):
        writer, ring, spectrum = self.begin(256)
        place = 0
        for _ in range(400):
            writer.write(words(tone(self.RATE, 100e3, -10, 1000, place)))
            writer.lost(24)
            place += 1024
        event = self.look(spectrum, ring)
        found = levels(event, "peak")
        self.assertAlmostEqual(found[128 + 25], -10, delta=0.3)
        self.assertLess(np.delete(found, range(149, 158)).max(), -90)
        self.assertLess(event["seconds"], 256 * 1000 / self.RATE)
        self.assertGreater(event["seconds"], 0.4 * 256 * 1000 / self.RATE)
        self.assertEqual(ring.known, 400)

    def test_many_gaps_little_by_little(self):
        """More than the view remembers. All pieces are still without them, also those for the level, which go further back"""
        writer, ring, spectrum = self.begin(256)
        for _ in range(9):
            for _ in range(100):
                writer.write(np.full(2 * 400, 1000, np.int16))
                writer.lost(24)
            self.assertAlmostEqual(levels(self.look(spectrum, ring), "peak")[128 + 5:].max(), LOW, delta=3)
        places = ring.pieces(0, 9999, 256, np.random.default_rng(1))
        self.assertGreater(len(places), 200)
        for place in places.tolist():
            self.assertTrue(np.all(ring.ring.read(place, 256) == 1000))
        self.assertLessEqual(len(ring.gaps), 512)

    def test_too_late(self):
        """More samples than the ring has room for. And a program that ends while its samples are read: the next one may write over them"""
        writer, ring, spectrum = self.begin(1024)
        writer.write(words(tone(self.RATE, 100e3, -30, 1 << 18)))
        writer.write(words(tone(self.RATE, 100e3, -10, self.CAPACITY)))
        event = self.look(spectrum, ring)
        self.assertAlmostEqual(levels(event, "peak")[612], -10, delta=0.3)
        self.assertAlmostEqual(event["seconds"], 0.75 * self.CAPACITY / self.RATE, delta=0.01)
        ring.look()
        writer.write(words(tone(self.RATE, 100e3, -10, self.CAPACITY)))
        spectrum.next = ring.written - 100000     # as if they were written over between look() and this
        spectrum.take(ring, 1.0)
        self.assertEqual(spectrum.count, 0)
        writer.write(words(tone(self.RATE, 100e3, -10, 100000)))
        writer.end()
        self.assertIsNone(self.look(spectrum, ring))

    def test_pieces(self):
        """Over all of the time, not at regular distances, and never one over the other"""
        writer, ring, _ = self.begin(256)
        writer.write(np.ones(2 * 400000, np.int16))
        ring.look()
        random = np.random.default_rng(1)
        for count in (1, 7, 300, 1500, 9999):
            places = ring.pieces(1234, count, 256, random)
            self.assertEqual(len(places), min(count, (400000 - 1234) // 256))
            self.assertGreaterEqual(places[0], 1234)
            self.assertLessEqual(places[-1] + 256, 400000)
            if count > 1:
                self.assertGreaterEqual(np.diff(places).min(), 256)
            if count == 300:
                self.assertGreater(np.diff(places).std(), 200)
                parts = np.histogram(places, 10, (1234, 400000))[0]
                self.assertLessEqual(parts.max() - parts.min(), 4)
        self.assertEqual(len(ring.pieces(399900, 5, 256, random)), 0)
        # One behind the other there is only one place for each. Those that a gap has one sample of are missing
        for gap, count, expected in ((512, 256, [0, 256, 768]), (511, 257, [0, 768]), (512, 257, [0, 256]), (0, 1, [256, 512, 768]), (1023, 1, [0, 256, 512])):
            ring.gaps, ring.written = [Gap(gap, count)], 1024
            self.assertEqual(ring.pieces(0, 99, 256, random).tolist(), expected)

    def test_share_of_the_processor(self):
        """Fewer transforms if they cost more"""
        writer, ring, spectrum = self.begin(1024)
        writer.write(np.ones(2 * 300000, np.int16))
        ring.look()
        spectrum.cost = 1e-3
        used = spectrum.take(ring, 0.1)
        self.assertEqual(spectrum.count, 29)    # 0.1 of 0.293 s
        self.assertLess(spectrum.cost, 1e-3)
        self.assertGreater(used, 0)

    def test_the_first_picture(self):
        """Is out of samples that are there already, if the processor may work in advance. Else it takes some time"""
        (writer, ring), clock = self.make(), 1000.0
        writer.write(words(tone(self.RATE, 100e3, -10, 400000)))
        ring.look()
        for spare, now in ((0.2, True), (0.19, False)):
            with self.subTest(spare=spare), mock.patch.object(radio_view, "time", SimpleNamespace(time=time.time, thread_time=time.thread_time, monotonic=lambda: clock)):
                spectrum = Spectrum(Choice(0, 1024, 1))
                used = spectrum.take(ring, 1.0, 1.0, spare)
                self.assertEqual(spectrum.borrowed, used)
                data = spectrum.event(clock)
                self.assertEqual(data is not None, now)
                if now:
                    event = json.loads(data.partition(b"data: ")[2])
                    self.assertAlmostEqual(levels(event)[612], -10, delta=0.3)
                    self.assertGreater(event["seconds"], 0)
                    self.assertLessEqual(event["seconds"], 0.2)
                    self.assertIsNone(spectrum.event(clock + 0.8))
                else:
                    self.assertAlmostEqual(spectrum.begun + 1, clock + 0.2)
                    writer.write(words(tone(self.RATE, 100e3, -10, 4096, 400000)))
                    ring.look()
                    spectrum.take(ring, 1.0, 1.0, spare)
                    self.assertAlmostEqual(levels(json.loads(spectrum.event(clock + 0.3).partition(b"data: ")[2]))[612], -10, delta=0.3)
                spectrum.take(ring, 1.0, 1.0, spare)
                self.assertEqual(spectrum.borrowed, 0.0)

    def test_only_for_reading(self):
        """The view cannot change a sample, not even by mistake"""
        _, ring = self.make()
        self.assertFalse(ring.bytes.flags.writeable)
        lines = Path("/proc/self/maps").read_text().splitlines()
        self.assertEqual(sorted(line.split()[1] for line in lines if line.endswith(self.memory)), ["r--s", "rw-s"])   # ours, and that of the writer


class Zooms(Folder):
    """Without a browser and a clock, as Spectra. How good the filters are is in test_zoom_1_0.py"""
    CENTER = 1575.42e6

    def make(self, rate: float, capacity: int, center: float = CENTER, name: str = "ring") -> tuple:
        path = str(self.folder / name)
        writer = SampleRing.create(path, self.memory + name, rate, center, 1 << 16, 16, size=4 * (capacity + (1 << 16)))
        self.addCleanup(writer.close)
        ring = Ring(path, self.memory + name)
        self.addCleanup(ring.close)
        return writer, ring

    def begin(self, rate: float, bins: int, low: float, high: float, capacity: int = 1 << 22) -> tuple:
        """low and high: Hz from the center"""
        writer, ring = self.make(rate, capacity)
        spectrum = Zoom(Choice(0, bins, 10, round(self.CENTER + low), round(self.CENTER + high)))
        self.assertIsNone(self.look(spectrum, ring))
        return writer, ring, spectrum

    def look(self, spectrum: Zoom, ring: Ring) -> dict:
        ring.look()
        spectrum.take(ring, 1.0)
        data = spectrum.event(spectrum.begun + 1)
        return data and json.loads(data.partition(b"data: ")[2])

    def feed(self, writer: SampleRing, ring: Ring, spectrum: Zoom, tones: dict, seconds: float = 0.02) -> dict:
        """Until there is an event. tones: turns in one sample, and level"""
        for _ in range(100):
            count = int(min(seconds * ring.rate, ring.capacity // 4))
            writer.write(words(sum(long_tone(turns, level, count, writer.written) for turns, level in tones.items())))
            if event := self.look(spectrum, ring):
                return event
        raise AssertionError("no event")

    def test_carriers(self):
        """In all channels, from hardly a zoom to the most that is possible: the right place and level, and nothing else, with strong carriers beside it"""
        kinds = set()
        for rate in (WIDE_RATE, *BAND_RATES):
            for bins, factor, middle in ((256, 1.5, 0.0), (1024, 3, 0.2), (1024, 40, -0.31), (256, 1000, 0.4), (4096, 200, 0.05), (1024, 1e6, -0.123)):
                with self.subTest(rate=rate, bins=bins, factor=factor):
                    low, high = (middle - 0.5 / factor) * rate, (middle + 0.5 / factor) * rate
                    writer, ring, spectrum = self.begin(rate, bins, low, high)
                    layout, half = spectrum.layout, bins // 2
                    kinds.add((len(layout.stages), spectrum.follows))
                    inside = {-half: -30.0, 5 - half: -50.0, 0: -20.0, bins // 5: -60.0, half - 1: -41.0}
                    # Close to the range, and at some multiples of the low rates
                    outside = [half + 7, -half - 9] + [place for place in (layout.points + 37, layout.points * layout.stages[-1].decimation - 60)
                                                       if place < layout.span - 60] if layout.stages else [half + 20]
                    tones = {(layout.shift + place) / layout.span: level for place, level in (*inside.items(), *((place, -14.0) for place in outside))}
                    event = self.feed(writer, ring, spectrum, tones)
                    self.assertEqual((event["bins"], event["zoom"], event["period"]), (bins, True, 0.1))
                    self.assertGreater(event["rate"], 0.9999 * min(high - low, event["rate"]))
                    if factor < 1e6:    # Else it is as narrow as it can be
                        self.assertLessEqual(event["center"] - event["rate"] / 2, self.CENTER + low + 1)
                        self.assertGreaterEqual(event["center"] + event["rate"] / 2, self.CENTER + high - 1)
                        self.assertLess(event["rate"], 1.1 * (high - low))
                    else:
                        self.assertLess(event["narrowest"] / 1.01, event["rate"])
                        self.assertLess(event["rate"], 1.1 * event["narrowest"])
                        self.assertAlmostEqual(event["center"], self.CENTER + middle * rate, delta=event["rate"] / bins)
                    for name in ("mean", "peak"):
                        found = levels(event, name)
                        for place, level in inside.items():
                            # Where a page draws it is where it is
                            wanted = self.CENTER + (layout.shift + place) / layout.span * rate
                            shown = event["center"] + (place + half) * event["rate"] / bins - event["rate"] / 2
                            self.assertAlmostEqual(shown, wanted, delta=0.01 * event["rate"] / bins)
                            self.assertAlmostEqual(found[place + half], level, delta=0.3)
                        places = np.arange(bins) - half
                        away = np.min([np.abs(places - place) for place in (*inside, *outside)], axis=0) >= 5
                        self.assertLess(found[away].max(), -14 - 80)
        self.assertGreaterEqual(kinds, {(0, False), (1, False), (2, False), (3, False), (3, True)})

    def test_two_carriers_that_only_the_zoom_separates(self):
        rate = BAND_RATES[0]
        tones = {(1e6 + offset) / rate: -30.0 for offset in (0, 300)}
        writer, ring = self.make(rate, 1 << 22)
        whole, zoomed = Spectrum(Choice(0, 4096, 10)), Zoom(Choice(0, 256, 10, round(self.CENTER + 995e3), round(self.CENTER + 1005e3)))
        self.assertEqual((self.look(whole, ring), self.look(zoomed, ring)), (None, None))
        found = levels(self.feed(writer, ring, whole, tones), "mean")
        event = self.feed(writer, ring, zoomed, tones)
        self.assertEqual(np.sum((found[1:-1] > -60) & (found[1:-1] >= found[:-2]) & (found[1:-1] > found[2:])), 1)
        found = levels(event)
        peaks = np.flatnonzero((found[1:-1] > -60) & (found[1:-1] >= found[:-2]) & (found[1:-1] > found[2:])) + 1
        places = event["center"] + (peaks / 256 - 0.5) * event["rate"] - self.CENTER
        self.assertEqual(len(places), 2)
        for place, right in zip(places, (1e6, 1e6 + 300)):
            self.assertAlmostEqual(place, right, delta=event["rate"] / 256 * 0.51)
        self.assertLess(found[peaks[0]:peaks[1]].min(), -75)

    def test_noise(self):
        """So much lower as there are more bins in the channel. And below LOW there is still something to see"""
        random, rate = np.random.default_rng(6), 1.024e6
        for size, factor in ((3000.0, 1.5), (3000.0, 30), (1.0, 30)):
            with self.subTest(size=size, factor=factor):
                writer, ring, spectrum = self.begin(rate, 256, 0, rate / 2 / factor)
                writer.write(words(size * (random.standard_normal(500000) + 1j * random.standard_normal(500000))))
                event = self.look(spectrum, ring)
                expected = 10 * np.log10(2 * size ** 2 / 32768 ** 2 * NOISE_WIDTH / spectrum.layout.span)
                self.assertAlmostEqual(10 * np.log10(np.mean(10 ** (levels(event) / 10))), expected, delta=0.5)
                self.assertEqual((event["low"] < LOW, event["step"]), (expected < LOW + 5, 0.5))
        # With a strong carrier in it the steps are a little larger instead
        spectrum.peak[:], spectrum.count = 1.0, 1
        self.assertEqual(spectrum._scale(np.array([-160.0, 0.0])), (-150.0, 0.6))

    def test_it_follows_the_samples(self):
        """If one transform is longer than the time from one event to the next, there is still an event each time, over what is new and some that is not"""
        rate = 1.024e6
        writer, ring, spectrum = self.begin(rate, 1024, 100e3, 101e3)
        self.assertTrue(spectrum.follows)
        self.assertGreater(spectrum.samples, 0.4 * rate)
        self.feed(writer, ring, spectrum, {0.1: -20.0}, 0.1)
        for n in range(12):
            count = round(0.3 * rate)
            writer.write(words(long_tone(100.3e3 / rate, -20.0, count, writer.written)))
            event = self.look(spectrum, ring)
            self.assertIsNotNone(event)
            self.assertLessEqual(event["seconds"], 0.51)
            self.assertLess(ring.written - spectrum.place, 0.05 * rate)
        found = levels(event)
        self.assertAlmostEqual(event["center"] + (found.argmax() / 1024 - 0.5) * event["rate"], self.CENTER + 100.3e3, delta=event["rate"] / 1024)
        self.assertAlmostEqual(found.max(), -20.4, delta=0.7)

    def test_lost_samples(self):
        """No transform has a gap in it. Short ones are between the gaps, and a long one begins again behind each"""
        rate = 1.024e6
        for high, follows, holes in ((200e3, False, ((9000, 1), (30001, 5000), (4000, 7), (100000, 333), (50000, 0))),
                                     (101e3, True, ((99999, 7), (90000, 1), (50000, 60000), (700001, 1), (700000, 0)))):
            with self.subTest(follows=follows):
                writer, ring, spectrum = self.begin(rate, 256 if follows else 1024, 100e3, high)
                self.assertEqual(spectrum.follows, follows)
                events, some = [], []
                for size, gap in holes:
                    for part in (size // 2, size - size // 2):
                        writer.write(words(long_tone(100.5e3 / rate, -10, part, writer.written)))
                        some.append(self.look(spectrum, ring))
                    writer.lost(gap)
                    some.append(self.look(spectrum, ring))
                events = [event for event in some if event]
                self.assertGreater(len(events), 2)
                for event in events:
                    for name in ("mean", "peak"):
                        found = levels(event, name)
                        self.assertAlmostEqual(found.max(), -10.4, delta=0.7)
                        self.assertLess(np.delete(found, range(max(0, found.argmax() - 6), found.argmax() + 7)).max(), -90)

    def test_too_late(self):
        """The ring was written over while the filters worked on it"""
        rate = 1.024e6
        for high in (200e3, 101e3):
            with self.subTest(high=high):
                writer, ring, spectrum = self.begin(rate, 256, 100e3, high, 1 << 21)
                writer.write(words(long_tone(0.09, -10, 1 << 17)))
                spectrum.next = 0
                self.look(spectrum, ring)
                writer.write(words(long_tone(0.09, -10, 200000)))
                ring.look()
                count = spectrum.count
                for _ in range(3):      # after look(), as if this program had to wait
                    writer.write(words(long_tone(0.09, -10, 1 << 20)))
                spectrum.take(ring, 1.0)
                self.assertEqual(spectrum.count, count)
                spectrum._begin()
                event = self.feed(writer, ring, spectrum, {100.5e3 / rate: -10.0}, 0.1)
                event = self.feed(writer, ring, spectrum, {100.5e3 / rate: -10.0}, 0.1)
                self.assertAlmostEqual(levels(event).max(), -10.4, delta=0.7)
                writer.end()
                ring.look()
                spectrum._begin()
                spectrum.take(ring, 1.0)
                self.assertEqual(spectrum.count, 0)

    def test_what_a_transform_may_need(self):
        """Half a second, a quarter of the ring, and what the processor can do in some seconds"""
        rate = 1.024e6
        for capacity, share, speed, samples in ((1 << 22, 1.0, 1e-9, 512000), (1 << 20, 1.0, 1e-9, 1 << 18), (1 << 22, 0.01, 1e-7, 250000)):
            with self.subTest(share=share), mock.patch.object(Zoom, "speed", speed), mock.patch.object(Zoom, "_measure"):
                writer, ring = self.make(rate, capacity)
                spectrum = Zoom(Choice(0, 256, 10, round(self.CENTER), round(self.CENTER) + 1))
                ring.look()
                spectrum.take(ring, share)
                self.assertLessEqual(spectrum.samples, samples)
                self.assertGreater(spectrum.samples, 0.85 * samples)
                narrowest = spectrum._describe()["narrowest"]
                self.assertAlmostEqual(narrowest, 1.05 * 256 * rate / samples, delta=0.01 * narrowest + 1)
                # Who asks for just that gets it
                spectrum = Zoom(Choice(0, 256, 10, round(self.CENTER), round(self.CENTER) + narrowest))
                spectrum.take(ring, share)
                self.assertFalse(spectrum.limited)
                self.assertLessEqual(spectrum._describe()["narrowest"], narrowest)

    def test_less_and_more_time(self):
        """Others come and go: the range gets wider when an update would take too long, and finer again. Small changes do nothing"""
        with mock.patch.object(Zoom, "speed", 2e-7), mock.patch.object(Zoom, "_measure"):
            writer, ring = self.make(1.024e6, 1 << 22)
            spectrum = Zoom(Choice(0, 256, 10, round(self.CENTER), round(self.CENTER) + 10))
            ring.look()
            sizes = []
            for share in (0.012, 0.012, 0.010, 0.014, 0.006, 0.007, 0.012, 0.1):
                spectrum.take(ring, share)
                sizes.append(spectrum.samples)
                self.assertLess(spectrum.samples * 2e-7 / share, 5)
            self.assertEqual(len(set(sizes[:4])), 1)
            self.assertLess(sizes[4], 0.6 * sizes[0])
            self.assertEqual(sizes[4], sizes[5])
            self.assertEqual(sizes[6], sizes[0])
            self.assertGreater(sizes[7], sizes[0])

    def slow(self, seconds: Callable) -> mock.Mock:
        """As on a computer whose filters need `seconds()` for each sample, a plan 20 ms, and nothing else any time. Returns what counts the plans"""
        real, clock = Filter.take, [0.0]

        def take(stages: Filter, samples: np.ndarray, first: int, count: int, out: np.ndarray) -> int:
            clock[0] += count * seconds()
            return real(stages, samples, first, count, out)

        def slow_plan(*arguments) -> Layout:
            clock[0] += 0.02
            return plan(*arguments)
        plans = mock.Mock(side_effect=slow_plan)
        for patch in (mock.patch.object(Filter, "take", take), mock.patch.object(radio_view.time, "thread_time", lambda: clock[0]),
                      mock.patch.object(Zoom, "speed", seconds()), mock.patch.object(radio_view, "plan", plans)):
            patch.start()
            self.addCleanup(patch.stop)
        return plans

    def follow(self, writer: SampleRing, ring: Ring, spectrum: Zoom, share: float, seconds: float) -> list:
        """When there was an event, in seconds from now"""
        count, times = round(0.1 * ring.rate), []
        for n in range(round(10 * seconds)):
            writer.write(np.ones(2 * count, np.int16))
            ring.look()
            spectrum.take(ring, share)
            if spectrum.event(spectrum.begun + 1):
                times.append((n + 1) / 10)
        return times

    def test_others_come_in_the_middle_of_a_transform(self):
        """What was begun comes to its end, unless a new one would be ready sooner"""
        self.slow(lambda: 2e-7)
        for share, goes_on in ((0.025, True), (0.005, False)):
            with self.subTest(share=share):
                writer, ring = self.make(1.024e6, 1 << 22, name=f"ring{share}")
                ring.look()
                spectrum = Zoom(Choice(0, 256, 1, round(self.CENTER), round(self.CENTER) + 10))
                self.assertGreater(len(self.follow(writer, ring, spectrum, 0.1, 5)), 2)
                self.assertGreater(spectrum.samples, 0.4 * ring.rate)
                while spectrum.place is None or not 0.4 < spectrum.got / spectrum.layout.points < 0.7:
                    self.follow(writer, ring, spectrum, 0.1, 0.1)
                samples = spectrum.samples
                self.follow(writer, ring, spectrum, share, 0.1)
                self.assertEqual(spectrum.samples == samples, goes_on)
                times = self.follow(writer, ring, spectrum, share, 12)
                self.assertLess(max(np.diff([0, *times])), 5)
                self.assertLess(spectrum.samples, 0.8 * samples)

    def test_a_restless_computer(self):
        """The filters are three times slower now and then, because of other programs. That is no reason for another range each time, and no update is late"""
        writer, ring = self.make(1.024e6, 1 << 20)
        plans = self.slow(lambda: 3e-8 if writer.written / ring.rate % 1 < 0.5 else 1e-8)
        ring.look()
        spectrum = Zoom(Choice(0, 256, 1, round(self.CENTER), round(self.CENTER) + 10))
        times = self.follow(writer, ring, spectrum, 0.002, 60)
        self.assertLess(plans.call_count, 4)
        self.assertLess(max(np.diff([0, *times])), 5)

    def test_very_slow_filters(self):
        """Fewer samples in one call than are worth it otherwise"""
        self.slow(lambda: 2e-6)
        writer, ring = self.make(1.024e6, 1 << 22)
        ring.look()
        spectrum = Zoom(Choice(0, 256, 1, round(self.CENTER), round(self.CENTER) + 10))
        self.assertGreater(len(self.follow(writer, ring, spectrum, 0.9, 10)), 3)
        self.assertLess(spectrum.part, 1 << 12)

    def test_longer_than_the_repeated_part(self):
        """Of the ring: then a transform without a filter has to be put together at its end"""
        rate = 1.024e6
        path = str(self.folder / "short")
        writer = SampleRing.create(path, self.memory, rate, self.CENTER, 1 << 12, 16, size=4 * (50000 + (1 << 12)))
        self.addCleanup(writer.close)
        ring = Ring(path, self.memory)
        self.addCleanup(ring.close)
        spectrum = Zoom(Choice(0, 4096, 10, round(self.CENTER - 0.2 * rate), round(self.CENTER + 0.2 * rate)))
        for _ in range(60):
            event = self.feed(writer, ring, spectrum, {0.1: -10.0}, 0.01)
            found = levels(event, "peak")
            self.assertAlmostEqual(found.max(), -10.4, delta=0.7)
            self.assertLess(np.delete(found, range(found.argmax() - 6, found.argmax() + 7)).max(), -90)
        self.assertGreater(spectrum.samples, 2 << 12)
        self.assertIsNone(spectrum.filter)

    def test_a_wrong_first_guess(self):
        """The filters seemed to be a million times too slow, or too fast. After the first look at the samples the range is as fine as it can be"""
        writer, ring = self.make(1.024e6, 1 << 22)
        writer.write(np.ones(2 << 20, np.int16))
        ring.look()
        for guess in (1e-3, 1e-15):
            with self.subTest(guess=guess), mock.patch.object(Zoom, "speed", guess):
                spectrum = Zoom(Choice(0, 4096, 10, round(self.CENTER), round(self.CENTER) + 10))
                for _ in range(3):
                    spectrum.take(ring, 0.5)
                self.assertGreater(spectrum.samples, 0.4 * ring.rate)
                self.assertLess(spectrum.speed, 1e-6)

    def test_each_zoom_has_its_own_speed(self):
        """A small zoom needs more time for a sample than a large one, which does not make the range of the large one wider"""
        writer, ring = self.make(1.024e6, 1 << 22)
        writer.write(np.ones(2 << 20, np.int16))
        ring.look()
        large, small = (Zoom(Choice(0, 256, 10, round(self.CENTER), round(self.CENTER) + width)) for width in (10, 30000))
        large.take(ring, 0.1)
        samples, speed = large.samples, large.speed
        with (mock.patch.object(Zoom, "speed", speed), mock.patch.object(Filter, "take", lambda *_: None),
              mock.patch.object(radio_view.time, "thread_time", side_effect=range(99))):
            small.take(ring, 0.1)
        self.assertGreater(small.speed, 1000 * speed)
        writer.write(np.ones(2000, np.int16))
        ring.look()
        large.take(ring, 0.1)
        self.assertEqual(large.samples, samples)
        self.assertLess(large.speed, 100 * speed)       # It measures its own again and again, so it is not just the same

    def test_the_first_picture(self):
        """As without a zoom, also if it needs the samples of half a second. Behind a gap it waits for new ones"""
        rate = 1.024e6
        writer, ring = self.make(rate, 1 << 22)
        writer.write(words(long_tone(100.5e3 / rate, -10, round(0.7 * rate))))
        ring.look()
        for high, follows in ((200e3, False), (101e3, True)):
            with self.subTest(follows=follows), mock.patch.object(Zoom, "speed", 5e-9):
                spectrum = Zoom(Choice(0, 1024, 1, round(self.CENTER + 100e3), round(self.CENTER + high)))
                begin = time.thread_time()
                used = spectrum.take(ring, 1.0, 1.0, 1.0)
                self.assertGreater(used, 0.9 * (time.thread_time() - begin))
                self.assertAlmostEqual(spectrum.borrowed, used, places=9)
                self.assertEqual((spectrum.follows, spectrum.count > 0, spectrum.ahead, spectrum.hurries), (follows, True, 0.0, False))
                self.assertGreaterEqual(spectrum.saved, 0)
                event = json.loads(spectrum.event(time.monotonic()).partition(b"data: ")[2])
                self.assertAlmostEqual(levels(event).max(), -10.4, delta=0.7)
                place = event["center"] + (levels(event).argmax() / 1024 - 0.5) * event["rate"]
                self.assertAlmostEqual(place, self.CENTER + 100.5e3, delta=event["rate"] / 1024)
                # Nothing in advance but the plan: it waits until it can pay for the rest
                spectrum = Zoom(Choice(0, 1024, 1, round(self.CENTER + 100e3), round(self.CENTER + high)))
                used = spectrum.take(ring, 1.0, 1.0, 0.0)
                self.assertEqual((spectrum.count, spectrum.ahead), (0, 0.0))
                self.assertTrue(0 < spectrum.borrowed <= used)
                # Not even that
                spectrum = Zoom(spectrum.choice)
                self.assertEqual((spectrum.take(ring, 1.0, 1.0, -1e-9), spectrum.borrowed, spectrum.ring), (0.0, 0.0, None))
        writer.lost(1000)
        ring.look()
        spectrum = Zoom(Choice(0, 1024, 1, round(self.CENTER + 100e3), round(self.CENTER + 101e3)))
        spectrum.take(ring, 1.0, 1.0, 1.0)
        self.assertEqual((spectrum.count, spectrum.hurries), (0, False))
        self.assertGreater(spectrum.ahead, 0)

    def test_in_turns(self):
        """A first picture that needs much of the processor does not keep the others waiting: it works on it for a moment each time"""
        real, rate = Filter.take, 1.024e6

        def slow(stages: Filter, samples: np.ndarray, first: int, count: int, out: np.ndarray) -> int:
            begin = time.thread_time()
            result = real(stages, samples, first, count, out)
            while time.thread_time() - begin < 4e-7 * count:
                pass
            return result
        writer, ring = self.make(rate, 1 << 22)
        writer.write(words(long_tone(100.5e3 / rate, -10, round(0.7 * rate))))
        ring.look()
        with mock.patch.object(Filter, "take", slow), mock.patch.object(Zoom, "speed", 4e-7):
            spectrum = Zoom(Choice(0, 1024, 1, round(self.CENTER + 100e3), round(self.CENTER + 101e3)))
            spectrum.take(ring, 0.5, 1.0, 1.0)
            looks, borrowed = 1, spectrum.borrowed
            while spectrum.hurries:
                self.assertEqual(spectrum.count, 0)
                self.assertLess(spectrum.take(ring, 0.5, 1.0, 1.0), 0.1)
                looks, borrowed = looks + 1, borrowed + spectrum.borrowed
        self.assertEqual(spectrum.count, 1)
        self.assertGreater(looks, 5)
        self.assertGreater(borrowed, 3.9e-7 * spectrum.samples)

    def test_moved(self):
        """From one end of the channel to the other: always the same width, and each carrier at its place, also right at the ends"""
        rate, bins, width = 1.024e6, 256, 30000
        writer, ring = self.make(rate, 1 << 22)
        places = [(n + 0.5) * 20e3 - rate / 2 for n in range(51)]
        writer.write(words(sum(long_tone(place / rate, -40, 1 << 19) for place in places)))
        ring.look()
        sizes, lowest = set(), round(self.CENTER - rate / 2)
        for low in (*range(lowest, round(lowest + rate - width), 97123), round(lowest + rate - width)):
            with self.subTest(low=low - lowest):
                spectrum = Zoom(Choice(0, bins, 10, low, low + width))
                spectrum.take(ring, 1.0, 1.0, 1.0)
                event = json.loads(spectrum.event(time.monotonic()).partition(b"data: ")[2])
                sizes.add(event["rate"])
                bin_width = event["rate"] / bins
                self.assertLessEqual(event["center"] - event["rate"] / 2, low + 0.5 * bin_width)
                self.assertGreaterEqual(event["center"] + event["rate"] / 2, low + width - 0.5 * bin_width)
                self.assertGreaterEqual(event["center"] - event["rate"] / 2, lowest - 0.01)
                self.assertLessEqual(event["center"] + event["rate"] / 2, lowest + rate + 0.01)
                found = levels(event)
                strong = (found[1:-1] > -50) & (found[1:-1] >= found[:-2]) & (found[1:-1] > found[2:])
                shown = event["center"] - self.CENTER + ((np.flatnonzero(strong) + 1) / bins - 0.5) * event["rate"]
                inside = [place for place in places if low + 2 * bin_width < self.CENTER + place < low + width - 2 * bin_width]
                self.assertGreaterEqual(len(inside), 1)
                for place in inside:
                    self.assertLess(np.abs(shown - place).min(), 0.51 * bin_width)
        self.assertEqual(len(sizes), 1)

    def test_what_is_in_the_channel(self):
        """If the range is not in it, all of the channel is shown. Half a bin beyond its end can come from a picture"""
        rate, bins = 1.024e6, 256
        bin_width = rate / bins
        rings = [self.make(rate, 1 << 18, self.CENTER + moved, f"ring{n}")[1] for n, moved in enumerate((0, 300e3, -700e3))]
        for low, high, inside in ((0, 100e3, (True, True, False)), (-rate / 2 - 0.4 * bin_width, -400e3, (True, False, True)),
                                  (-rate / 2 - 0.6 * bin_width, 0, (False,) * 3), (450e3, rate / 2 + 0.4 * bin_width, (True, True, False)),
                                  (rate / 2, rate / 2 + 0.4 * bin_width, (False, True, False)),
                                  (-1e6, 1e6, (False,) * 3), (-2e9 + rate, 5e9, (False,) * 3)):
            with self.subTest(low=low, high=high):
                spectrum = Zoom(Choice(0, bins, 10, max(0, round(self.CENTER + low)), round(self.CENTER + high)))
                for ring, right in zip(rings, inside):
                    spectrum.take(ring, 1.0)
                    about = spectrum._describe()
                    self.assertEqual(about["zoom"], right)
                    self.assertGreaterEqual(about["center"] - about["rate"] / 2, ring.center - rate / 2 - 0.01)
                    self.assertLessEqual(about["center"] + about["rate"] / 2, ring.center + rate / 2 + 0.01)
                    if right:
                        self.assertAlmostEqual(about["center"], self.CENTER + (max(low, ring.center - self.CENTER - rate / 2)
                                                                              + min(high, ring.center - self.CENTER + rate / 2)) / 2, delta=bin_width)
                    else:
                        self.assertEqual((about["center"], about["rate"], spectrum.samples), (ring.center, rate, bins))


class Radio:
    """Writes a carrier into each ring in real time. The one in ring n is at its center plus (n + 1) / 16 of its rate, with -10 (n + 1) dB"""

    def __init__(self, folder: Path, mode: str = "bands", size: int = 1 << 23, center: float = 0.0, memory: str = "memory", connector: int = 0):
        channels = [(folder / "wide", 6.144e6, USUAL_CENTER)] if mode == "wide" else [(folder / f"bands-{n}", RATES[n], USUAL_BANDS[n]) for n in range(3)]
        self.rings, self.pieces, offset = [], [], 0
        for n, (path, rate, usual) in enumerate(channels):
            part = int(size * rate / sum(rate for _, rate, _ in channels)) // 256 * 256
            self.rings.append(SampleRing.create(str(path), str(folder / memory), rate, usual + center, 1 << 15, 8, size=part, offset=offset,
                                                connector=connector))
            self.pieces.append(words(tone(rate, (n + 1) / 16 * rate, -10 * (n + 1), round(rate / 100) // 16 * 16)))
            offset += part
        self.ends, self.lose = threading.Event(), 0
        self.thread = threading.Thread(target=self._write, daemon=True)
        self.thread.start()

    def _write(self) -> None:
        begin, done = time.monotonic(), 0
        while not self.ends.wait(0.005):
            while done < (time.monotonic() - begin) * 100:
                lose, self.lose = self.lose, 0
                for ring, piece in zip(self.rings, self.pieces):
                    ring.lost(len(piece) // 2 * lose)
                    ring.write(piece)
                done += 1 + lose

    def stop(self, state: Optional[int] = ENDED) -> None:
        """state: None for a program that was killed"""
        if self.ends.is_set():
            return
        self.ends.set()
        self.thread.join()
        for ring in self.rings:
            if state is not None:
                ring.end(state)
            ring.close()


class Page:
    """What a browser does with /events"""

    def __init__(self, port: int, query: str = "channel=0&bins=256&rate=10", problems: Callable = str):
        """problems: gives what the programs have said, for the case that an event does not come"""
        self.problems = problems
        self.connection = http.client.HTTPConnection("127.0.0.1", port, timeout=LONG)
        self.connection.request("GET", "/events?" + query)
        self.answer = self.connection.getresponse()
        self.kinds = []

    def close(self) -> None:
        self.answer.close()
        self.connection.close()

    def next(self, *kinds, true: Callable = lambda event: True) -> dict:
        """The next event of these kinds for which this is true"""
        end, kind = time.monotonic() + LONG, None
        while line := self.answer.readline():
            if time.monotonic() > end:
                raise AssertionError(f"no such event. {self.problems()}")
            name, _, value = line.decode().rstrip("\n").partition(": ")
            if name == "event":
                kind = value
                self.kinds.append(kind)
            elif name == "data" and kind in kinds:
                event = json.loads(value, parse_constant=lambda word: self.fail(word))
                if true(event):
                    return event
        raise EOFError("the server has ended the connection")


class Served(Folder):
    """With a server in this program, at a port that Linux chooses"""

    def serve(self, *options) -> View:
        arguments = read_arguments(["--listen", "127.0.0.1:0", "--memory", self.memory, "--rings", str(self.folder / "bands"),
                                    "--wide", str(self.folder / "wide"), *map(str, options)])
        view = View(arguments)
        self.addCleanup(view.end)
        self.server = Server(arguments.address, arguments.port, view, arguments.name)
        self.addCleanup(self.server.server_close)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.addCleanup(self.server.shutdown)
        return view

    def radio(self, *arguments, **options) -> Radio:
        radio = Radio(self.folder, *arguments, **options)
        self.addCleanup(radio.stop)
        return radio

    def page(self, *arguments) -> Page:
        page = Page(self.port, *arguments)
        self.addCleanup(page.close)
        self.assertEqual(page.answer.status, 200)
        return page

    def ask(self, method: str, path: str, body: Optional[bytes] = None, **headers) -> tuple:
        """(code, headers, body). A header that is None is left out"""
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=LONG)
        with contextlib.closing(connection):
            headers = {name.replace("_", "-"): value for name, value in headers.items()}
            connection.putrequest(method, path, skip_host="Host" in headers)
            if body is not None and "Content-Length" not in headers:
                headers["Content-Length"] = str(len(body))
            for name, value in headers.items():
                if value is not None:
                    connection.putheader(name, value)
            connection.endheaders(body)
            answer = connection.getresponse()
            return answer.status, answer.headers, answer.read()

    def post(self, settings, **headers) -> tuple:
        """(code, what is in the answer)"""
        body = settings if isinstance(settings, bytes) else json.dumps(settings).encode()
        code, _, answer = self.ask("POST", "/set", body, **{"Content-Type": "application/json", **headers})
        return code, json.loads(answer)


class Requests(Served):
    def test_page(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(radio_view, "PAGE", Path(folder)):
            self.serve()
            for path, name, kind in (("/", "radio_view_1_0.html", "text/html"), ("/radio_view_1_0.css", "radio_view_1_0.css", "text/css"),
                                     ("/radio_view_1_0.js?1", "radio_view_1_0.js", "text/javascript")):
                code, _, body = self.ask("GET", path)
                self.assertEqual(code, 404)
                self.assertIn(name, json.loads(body)["error"])
                Path(folder, name).write_text(f"this is {name} \u00e4")
                code, headers, body = self.ask("GET", path)
                self.assertEqual((code, body.decode(), headers["Content-Type"]), (200, f"this is {name} \u00e4", f"{kind}; charset=utf-8"))
                code, headers, body = self.ask("HEAD", path)
                self.assertEqual((code, body, headers["Content-Length"]), (200, b"", str(len(f"this is {name} \u00e4".encode()))))
                self.assertTrue(headers["Content-Security-Policy"].startswith("default-src 'self';"))
                self.assertNotIn("unsafe", headers["Content-Security-Policy"])
                self.assertEqual([headers[name] for name in ("X-Content-Type-Options", "Referrer-Policy", "Cache-Control", "X-Frame-Options")],
                                 ["nosniff", "no-referrer", "no-cache", "DENY"])
                self.assertNotIn("Access-Control-Allow-Origin", headers)

    def test_presets(self):
        """Each button has settings that the radio takes, and the oscillator of the radio, at its center, is not in the middle of a subchannel"""
        html, js = ((radio_view.PAGE / f"radio_view_1_0.{kind}").read_text() for kind in ("html", "js"))
        block = re.search(r"^const PRESETS = \{\n(.*?)^\};", js, re.M | re.S).group(1)
        presets = {name: json.loads("{" + re.sub(r"(\w+):", r'"\1":', values) + "}") for name, values in re.findall(r"^  (\w+): \{(.*)\},$", block, re.M)}
        self.assertEqual(len(presets), block.count("\n"))
        self.assertEqual(re.findall(r'data-preset="(\w+)"', html), list(presets))
        for name, preset in presets.items():
            with self.subTest(name):
                bands = {f"band{n}": rate for n, rate in enumerate((15.36e6, 5.12e6, 10.24e6))} if preset["mode"] == "bands" else {}
                self.assertEqual(set(preset), {"mode", "center", "gain", "waterfall", *bands})
                self.assertIn(preset["waterfall"], ("mean", "peak"))
                self.assertTrue(50e6 <= preset["center"] <= 6e9 and 0 <= preset["gain"] <= 76)
                for band, rate in bands.items():
                    away = abs(preset[band] - preset["center"])
                    self.assertLessEqual(away, (61.44e6 - rate) / 2, band)
                    self.assertGreater(away, 0.35 * rate, band)

    def test_wrong_requests(self):
        self.serve()
        for method, path, code in (("GET", "/other", 404), ("GET", "/radio_view_1_0.html", 404), ("GET", "/../radio_view_1_0.py", 404),
                                   ("GET", "/%2e%2e/x", 404), ("GET", "/set", 405), ("POST", "/", 404), ("PUT", "/set", 501), ("DELETE", "/", 501),
                                   ("OPTIONS", "/set", 501), ("HEAD", "/events", 405)):
            with self.subTest(method=method, path=path):
                found, headers, body = self.ask(method, path, b"" if method == "POST" else None)
                self.assertEqual(found, code)
                self.assertEqual(headers["X-Frame-Options"], "DENY")
                if method != "HEAD":
                    self.assertTrue(json.loads(body)["error"])
        for query in ("channel=3", "channel=-1", "channel=", "channel=x", "channel=0&channel=1", "bins=1000", "bins=8192", "bins=1024.0", "rate=0", "rate=3",
                      "rate=1e1", "rate=%31%30%30", "bins=" + "9" * 5000, "low=5", "high=5", "low=&high=", "low=5&high=", "low=5&high=5", "low=6&high=5",
                      "low=-5&high=5", "low=1.5&high=5", "low=1&high=1e9", "low=1&low=2&high=5", "low=1&high=5&high=6", "low=1&high=" + "9" * 13,
                      "low=+1&high=5", "low=%D9%A3&high=5", "low=1&high=5%0A", "low=nan&high=inf"):
            with self.subTest(query=query[:50]):
                self.assertEqual(self.ask("GET", "/events?" + query)[0], 400)
        self.assertEqual(self.server.view.viewers, [])
        # What is no HTTP, in part or at all. The server lives on
        for data, code in ((b"\r\n\r\n", None), (b"\x16\x03\x01\x02\x00\x01\x00\x01\xfc\x03\x03" * 9 + b"\r\n\r\n", 400), (b"GET / HTTP/9.9\r\n\r\n", 505),
                           (b"GET " + b"/" * 70000 + b" HTTP/1.1\r\n\r\n", 414), (b"GET / HTTP/1.1\r\nHost: localhost\r\n" + b"A: b\r\n" * 200 + b"\r\n", 431)):
            with self.subTest(data=data[:20]), socket.create_connection(("127.0.0.1", self.port), LONG) as connection:
                connection.sendall(data)
                connection.shutdown(socket.SHUT_WR)
                answer = b"".join(iter(lambda: connection.recv(4096), b""))
                self.assertEqual(re.findall(rb"^HTTP/1.1 (\d+)", answer), [] if code is None else [str(code).encode()], answer[:100])
        with mock.patch("sys.stderr") as told:      # Addresses that are none. Nothing is said about who has asked
            for method in ("GET", "POST"):
                self.assertEqual(self.ask(method, "http://[", b"{}" if method == "POST" else None, Host="localhost")[0], 400)
                self.assertEqual(self.ask(method, "/", b"{}" if method == "POST" else None, Origin="http://[")[0], 403)
            told.write.assert_not_called()
        self.assertEqual(self.ask("GET", "/radio_view_1_0.js", Host="localhost")[0] in (200, 404), True)

    def test_other_names_of_this_computer(self):
        self.serve("--name", "Radio.example")
        own = socket.gethostname()
        for host in ("127.0.0.1", f"127.0.0.1:{self.port}", "192.0.2.77:80", "[::1]:8080", "[2001:db8::5]", "localhost", "LOCALHOST:1", own,
                     f"{own.upper()}.local:80", "radio.example", "radio.example.:8080"):
            with self.subTest(host=host):
                self.assertEqual(self.ask("GET", "/other", Host=host)[0], 404)
        for host in ("other.example", "other.example:80", f"127.0.0.1.other.example:{self.port}", "localhost.other.example", "radio.example.other", "",
                     "127.0.0.1:x", "127.1", "::1", "[::1", "[radio.example]", "2130706433", "127.0.0.1 other.example", None):
            with self.subTest(host=host):
                for method, path in (("GET", "/"), ("GET", "/events"), ("POST", "/set"), ("PUT", "/")):
                    self.assertEqual(self.ask(method, path, b"{}" if method == "POST" else None, Host=host)[0], 421)

    def test_other_web_sites(self):
        """A page from elsewhere that the same browser shows can neither change anything nor read along"""
        self.serve()
        host = f"127.0.0.1:{self.port}"
        good = {"Content-Type": "application/json", "Host": host}
        for origin in (f"http://{host}", None):
            self.assertEqual(self.post({}, Origin=origin, **good)[0], 409)      # there is no --control: it was looked at
        for origin in ("http://other.example", f"http://other.example:{self.port}", "http://127.0.0.1", f"http://127.0.0.1:{self.port + 1}", "null", "",
                       f"http://{host}.other.example"):
            with self.subTest(origin=origin):
                self.assertEqual(self.post({}, Origin=origin, **good)[0], 403)
                self.assertEqual(self.ask("GET", "/events", Origin=origin, Host=host)[0], 403)
        for kind in ("text/plain", "application/x-www-form-urlencoded", "multipart/form-data", None, "", "text/plain; application/json"):
            with self.subTest(kind=kind):
                self.assertEqual(self.post({}, Host=host, **{"Content-Type": kind})[0], 415)
        self.assertEqual(self.post({}, Host=host, **{"Content-Type": "application/json; charset=utf-8"})[0], 409)

    def test_wrong_bodies(self):
        self.serve()
        for body, length, code in ((b"{}", None, 411), (b"{}", "x", 411), (b"{}", "-1", 400), (b"x" * 10001, "10001", 413), (b"x" * 300000, "300000", 413),
                                   (b"", "0", 400), (b"[1]", "3", 400), (b"{", "1", 400), (b"[" * 9999, "9999", 400), (b"\xff\xfe", "2", 400),
                                   (b"1" * 9000, "9000", 400)):
            with self.subTest(body=body[:5], length=length):
                self.assertEqual(self.ask("POST", "/set", body, Content_Type="application/json", Content_Length=length)[0], code)

    def test_who_connects_and_says_nothing(self):
        with mock.patch.object(radio_view.Handler, "timeout", 0.3):
            self.serve()
            silent = [socket.create_connection(("127.0.0.1", self.port), LONG) for _ in range(radio_view.MOST_CONNECTIONS + 9)]
            for connection in silent:
                self.addCleanup(connection.close)
            for connection in silent:
                self.assertEqual(connection.recv(100), b"")   # the end
        self.assertEqual(self.ask("GET", "/other")[0], 404)

    def test_who_never_comes_to_an_end(self):
        """The time is for all of a request, and not for each byte"""
        with mock.patch.object(radio_view.Handler, "timeout", 0.5):
            self.serve()
            for start in (b"GET / HTTP/1.1\r\nA: ", b"POST /set HTTP/1.1\r\nHost: localhost\r\nContent-Length: 9999\r\n\r\n"):
                with self.subTest(start=start[:4]), socket.create_connection(("127.0.0.1", self.port), LONG) as connection:
                    connection.sendall(start)
                    end = time.monotonic() + LONG
                    with self.assertRaises(OSError):
                        while time.monotonic() < end:
                            connection.sendall(b"x")
                            time.sleep(0.05)
        self.assertEqual(self.ask("GET", "/other")[0], 404)


class Events(Served):
    def check(self, event: dict, channel: int, center: float = 0.0) -> None:
        """The carrier of Radio"""
        self.assertEqual((event["channel"], event["center"], event["rate"], event["bins"]), (channel, USUAL_BANDS[channel] + center, RATES[channel], 256))
        found = levels(event)
        self.assertEqual(found.argmax(), 128 + 16 * (channel + 1))
        self.assertAlmostEqual(found.max(), -10 * (channel + 1), delta=0.3)

    def test_what_a_page_gets(self):
        radio, wait = self.radio(), SampleRing.wait
        until(lambda: radio.rings[2].written > 20000)
        # It waits a moment for new samples, to know whether somebody writes them. On a busy computer that moment is longer
        patch = mock.patch.object(SampleRing, "wait", lambda ring, written, _: wait(ring, written, LONG))
        patch.start()
        self.addCleanup(patch.stop)
        self.serve()
        page = self.page("channel=1&bins=256&rate=10")
        self.assertEqual(page.answer.headers["Content-Type"], "text/event-stream; charset=utf-8")
        self.assertEqual(page.answer.headers["Cache-Control"], "no-cache")
        first = page.next("radio")
        names = "running", "mode", "center", "gain", "gain_range", "center_range", "bands", "bits", "control", "changing", "problem"
        self.assertEqual({name: first[name] for name in names},
                         {"running": True, "mode": "bands", "center": None, "gain": None, "gain_range": None, "center_range": None, "bands": None, "bits": 8,
                          "control": False, "changing": False, "problem": None})
        self.assertEqual([(each["center"], each["rate"], each["lost"], each["gaps"]) for each in first["channels"]],
                         [(center, rate, 0, 0) for center, rate in zip(USUAL_BANDS, RATES)])
        self.assertGreater(first["seconds"], 0)
        for n, each in enumerate(first["channels"]):   # that of a carrier is 3 dB less, as I and Q alone are counted
            self.assertAlmostEqual(each["level"], -10 * (n + 1) - 3, delta=0.2)
        for _ in range(3):
            event = page.next("spectrum")
            self.check(event, 1)
            self.assertGreater(event["seconds"], 0.001)
        radio.lose = 20
        later = page.next("radio", true=lambda event: all(each["gaps"] for each in event["channels"]))      # They get them one after the other
        self.assertEqual([(each["lost"], each["gaps"]) for each in later["channels"]], [(0.2, 1)] * 3)
        self.check(page.next("spectrum"), 1)
        self.assertNotIn("gps", page.kinds)     # there is no --gps

    def test_how_often(self):
        """As many spectra as asked for, and a word about the radio every 2 s at least"""
        self.radio()
        self.serve()
        pages = [self.page(f"rate={rate}") for rate in (1, 2, 5, 10)]
        times, longest = [[] for _ in pages], [0.0] * len(pages)

        def read(n: int, page: Page) -> None:
            times[n].append(page.next("spectrum")["time"])
            begin = last = time.monotonic()
            while time.monotonic() - begin < 5:
                event = page.next("radio", "spectrum")
                if page.kinds[-1] == "radio":
                    longest[n], last = max(longest[n], time.monotonic() - last), time.monotonic()
                else:
                    times[n].append(event["time"])
        readers = [threading.Thread(target=read, args=each) for each in enumerate(pages)]
        for reader in readers:
            reader.start()
        for reader in readers:
            reader.join()
        for rate, made, pause in zip((1, 2, 5, 10), times, longest):
            # By the time in them, as they can be on their way for a while. One can be late, and the next one comes in time then
            self.assertLessEqual(len(made) - 1, (made[-1] - made[0] + radio_view.TICK / 4 + 0.002) * rate + 0.5)
            self.assertGreater(len(made) - 1, 2.5 * rate)       # on a busy computer some are missing
            self.assertLess(pause, 2.5)

    def test_all_channels_at_once_and_the_same_work_only_once(self):
        self.radio()
        view = self.serve()
        pages = [self.page(f"channel={n % 3}&bins=256&rate=5") for n in range(6)]
        events = [page.next("spectrum") for page in pages]
        for n, event in enumerate(events):
            self.check(event, n % 3)
        self.assertEqual(len(view.spectra), 3)
        times, both = [set(), set()], pages[::3]
        while len(times[0] & times[1]) < 2:
            self.assertLess(len(times[0]), 100)
            for own, page in zip(times, both):
                own.add(page.next("spectrum")["time"])

    def test_the_program_comes_and_goes(self):
        self.serve("--share", "0.5")
        with mock.patch.object(radio_view, "STANDSTILL", LONG):     # A busy computer may write nothing for a while
            page = self.page()
            waits = page.next("radio")
            self.assertEqual((waits["running"], waits["channels"], waits["seconds"]), (False, [], 0))
            self.assertIn("waiting for the program with the radio", waits["problem"])
            self.assertFalse(Path(self.memory).exists())        # the view does not make it, with another size than it should have
            for center, state, text in ((0.0, ENDED, "has ended"), (1e6, FAILED, "because of a problem"), (2e6, None, "stands still, or was killed"),
                                        (3e6, ENDED, "has ended")):
                radio = self.radio(center=center)
                event = page.next("radio", true=lambda event: event["running"])
                self.assertEqual((event["channels"][2]["center"], event["problem"]), (USUAL_BANDS[2] + center, None))
                self.check(page.next("spectrum", true=lambda event: event["center"] == USUAL_BANDS[0] + center), 0, center)
                radio.stop(state)
                with mock.patch.object(radio_view, "STANDSTILL", 0.5 if state is None else LONG):
                    event = page.next("radio", true=lambda event: not event["running"])
                self.assertIn(text, event["problem"])
                self.assertEqual(event["channels"][0]["center"], USUAL_BANDS[0] + center)
            for path in self.folder.iterdir():
                path.unlink()

    def test_all_of_an_event_is_about_the_same_moment(self):
        """The time goes on while an event is made. So the samples must not stand still for its first half only"""
        radio = self.radio()
        until(lambda: radio.rings[2].written > 20000)
        rings = radio_view.RingSet("bands", [str(self.folder / f"bands-{n}") for n in range(3)], self.memory)
        self.addCleanup(rings.close)
        until(lambda: rings.look() or rings.runs)
        with mock.patch.object(radio_view, "STANDSTILL", 0):
            self.assertEqual((rings.runs, rings.trouble), (True, None))
            rings.look()
            self.assertFalse(rings.runs)
            self.assertIn("stands still", rings.trouble)

    def test_another_mode(self):
        """The rings of the other mode stay where they are when a program was killed"""
        self.serve()
        page = self.page("channel=2&bins=256&rate=10")
        for mode, state in (("wide", ENDED), ("bands", None), ("wide", None), ("bands", ENDED)):
            radio = self.radio(mode)
            event = page.next("radio", true=lambda event: event["running"] and event["mode"] == mode)
            self.assertEqual(len(event["channels"]), 1 if mode == "wide" else 3)
            event = page.next("spectrum", true=lambda event: event["channel"] == (0 if mode == "wide" else 2))
            if mode == "wide":
                self.assertEqual((event["center"], event["rate"], levels(event).argmax()), (USUAL_CENTER, 6.144e6, 128 + 16))
            else:
                self.check(event, 2)
            radio.stop(state)

    def test_connector(self):
        """Without --control only the rings say it, or nobody does"""
        self.serve()
        page = self.page()
        for mode, number, name in (("bands", 3, "B-RX2"), ("wide", 1, "A-TXRX"), ("bands", 0, None), ("bands", 9, None), ("wide", 4, "B-TXRX")):
            with self.subTest(mode=mode, number=number):
                radio = self.radio(mode, connector=number)
                event = page.next("radio", true=lambda event, mode=mode: event["running"] and event["mode"] == mode)
                self.assertEqual(event["connector"], name and {"now": name, "all": None, "bands_on_b": None, "connected": {}})
                self.assertEqual(page.next("spectrum", true=lambda event: event["time"] > time.time() - 0.1)["connector"], name)
                radio.stop()
                self.assertIsNone(page.next("radio", true=lambda event: not event["running"])["connector"])

    def test_the_newest_comes_last(self):
        """What a page has not taken yet is replaced. So that nothing about the old radio comes after a spectrum of the new one"""
        viewer = Viewer(Choice(0, 256, 1))
        self.addCleanup(viewer.close)
        for kind, data in (("spectrum", b"old spectrum,"), ("radio", b"old radio,"), ("spectrum", b"new spectrum,")):
            viewer.put(kind, data)
        self.assertEqual(viewer.take(), b"old radio,new spectrum,")

    def test_wrong_memory(self):
        self.serve()
        page = self.page()
        radio = self.radio(memory="other")
        self.assertIn("there is no", page.next("radio", true=lambda event: event["problem"] and "waiting" not in event["problem"])["problem"])
        radio.stop()
        Path(self.memory + ".new").write_bytes(bytes(1000))
        os.replace(self.memory + ".new", self.memory)       # The view looks at it as soon as it is there, so it has to be complete
        radio = self.radio(memory="other")
        self.assertIn("are not in", page.next("radio", true=lambda event: event["problem"] and "there is no" not in event["problem"])["problem"])
        radio.stop()
        Path(self.memory).write_bytes(bytes(1 << 23))
        self.radio(memory="other")
        event = page.next("radio", true=lambda event: event["running"] and event["problem"])
        self.assertIn("all samples are 0", event["problem"])
        self.assertEqual(event["channels"][0]["level"], LOW)

    def test_memory_that_was_deleted(self):
        """The page is open all the time, and the old one is free although some rings in it do not go on"""
        self.serve()
        page = self.page()
        for mode in ("wide", "bands"):
            radio = self.radio(mode, size=1 << 24)
            page.next("radio", true=lambda event, mode=mode: event["running"] and event["mode"] == mode)
            radio.stop()
        Path(self.memory).unlink()
        self.radio()
        page.next("radio", true=lambda event: event["running"])
        until(lambda: f"{self.memory} (deleted)" not in Path("/proc/self/maps").read_text())
        page.next("spectrum")

    def test_who_does_not_read(self):
        """Others get their events in the meantime, nothing piles up, and after a while its place is free"""
        self.radio()
        with mock.patch.object(radio_view, "WAITING", 4096), mock.patch.object(radio_view.Handler, "timeout", 5.0):
            view = self.serve()
            lazy = []
            for _ in range(MOST_VIEWERS - 1):
                connection = socket.socket()
                self.addCleanup(connection.close)
                connection.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 2048)
                connection.connect(("127.0.0.1", self.port))
                connection.sendall(b"GET /events?bins=4096&rate=10 HTTP/1.1\r\nHost: localhost\r\n\r\n")
                lazy.append(connection)
            until(lambda: len(view.viewers) == len(lazy))
            page, most, longest, last = self.page(), 0, 0.0, time.monotonic()
            page.next("spectrum")
            end = time.monotonic() + LONG
            while len(view.viewers) > 1:
                self.assertLess(time.monotonic(), end)
                last = time.monotonic()
                page.next("spectrum")
                longest = max(longest, time.monotonic() - last)
                most = max([most, *(sum(map(len, viewer.events.values())) for viewer in list(view.viewers))])
            self.assertLess(longest, 4.5)   # If it waited for one of them, that would be 5 s
            self.assertLess(most, 20000)    # one spectrum and one event about the radio
            self.assertGreater(most, 10000)

    def test_too_many(self):
        self.radio()
        view = self.serve()
        pages = [self.page() for _ in range(MOST_VIEWERS)]
        code, headers, body = self.ask("GET", "/events")
        self.assertEqual((code, headers["Retry-After"]), (503, "5"))
        self.assertIn("8 pages", json.loads(body)["error"])
        self.assertIn(self.ask("GET", "/")[0], (200, 404))    # all else goes on
        with mock.patch.object(view, "publish"):    # The place is free at once, and not when something cannot be sent there
            pages[3].close()
            until(lambda: len(view.viewers) < MOST_VIEWERS)
        self.page().next("spectrum")

    def test_nobody_looks(self):
        """Then nothing is read, and the memory is not held"""
        self.radio()
        view = self.serve()
        page = self.page()
        page.next("spectrum")
        self.assertTrue(view.sets[0].rings)
        page.close()
        until(lambda: not view.sets[0].rings and not view.viewers)
        with mock.patch.object(radio_view.RingSet, "look") as look:
            time.sleep(0.3)
        look.assert_not_called()
        self.page().next("spectrum")

    def test_after_an_error_of_its_own(self):
        self.radio()
        self.serve()
        page = self.page()
        page.next("spectrum")
        with mock.patch.object(radio_view.traceback, "print_exc") as told:
            with mock.patch.object(Spectrum, "take", side_effect=ArithmeticError):
                until(lambda: told.called)
            page.next("spectrum", true=lambda event: event["time"] > time.time() - 0.5)


class ZoomedPages(Served):
    def query(self, channel: int, low: float, high: float, more: str = "bins=256&rate=10") -> str:
        """low and high: as a part of the rate, from the center of the subchannel of Radio"""
        return f"channel={channel}&{more}&low={USUAL_BANDS[channel] + low * RATES[channel]:.0f}&high={USUAL_BANDS[channel] + high * RATES[channel]:.0f}"

    def carrier(self, event: dict) -> tuple:
        """Hz and dB of the strongest one"""
        found = levels(event)
        return event["center"] + (found.argmax() / event["bins"] - 0.5) * event["rate"], found.max()

    def check(self, event: dict, channel: int) -> None:
        """The carrier of Radio. In a zoom it is hardly ever in the middle of a bin"""
        place, level = self.carrier(event)
        self.assertAlmostEqual(place, USUAL_BANDS[channel] + (channel + 1) / 16 * RATES[channel], delta=0.51 * event["rate"] / event["bins"])
        self.assertAlmostEqual(level, -10 * (channel + 1) - 0.4, delta=0.7)

    def test_many_zooms_at_once(self):
        """Each page gets its own range, the same range is only worked out once, and who has no zoom gets what he got before"""
        self.radio(size=1 << 24)
        view = self.serve("--share", "0.4")
        ranges = [(0, 0.05, 0.08), (0, 0.0624, 0.0626), (1, 0.0, 0.3), (2, 0.18, 0.19), (0, -0.45, 0.45), (0, 0.05, 0.08)]
        pages = [self.page(self.query(*each)) for each in ranges]
        plain, names = self.page(), ["channel", "center", "rate", "connector", "bins", "time", "seconds", "low", "step", "mean", "peak"]
        for page, (channel, low, high) in zip(pages, ranges):
            for _ in range(2):
                event = page.next("spectrum")
                self.assertEqual(list(event), names + ["zoom", "period", "narrowest"])
                self.assertEqual((event["channel"], event["bins"], event["zoom"]), (channel, 256, True))
                self.assertLess(event["rate"], max(1.1 * (high - low) * RATES[channel], 1.1 * event["narrowest"]))
                self.check(event, channel)
        self.assertEqual(len(view.spectra), 6)
        event = plain.next("spectrum")
        self.assertEqual(list(event), names)
        self.check(event, 0)
        self.assertEqual((event["center"], event["rate"]), (USUAL_BANDS[0], RATES[0]))

    def test_little_time(self):
        """On a computer that needs much longer for the filters: updates are as far from each other as the events say, and not more of the processor is used"""
        real, used = Filter.take, []

        def slow(stages: Filter, samples: np.ndarray, first: int, count: int, out: np.ndarray) -> int:
            begin = time.thread_time()
            result = real(stages, samples, first, count, out)
            while time.thread_time() - begin < 5e-7 * count:
                pass
            used.append(time.thread_time() - begin)
            return result
        self.radio(size=1 << 25)
        with mock.patch.object(Filter, "take", slow), mock.patch.object(Zoom, "speed", Zoom.speed):
            self.serve("--share", "0.1")
            page, plain = self.page(self.query(0, 0.0622, 0.0628)), self.page("channel=1&bins=256&rate=5")
            page.next("spectrum")
            times, events = [], []
            begin, before = time.monotonic(), sum(used)
            counting = threading.Thread(target=lambda: [times.append(plain.next("spectrum")["time"]) for _ in range(35)])
            counting.start()
            last = begin
            for _ in range(5):
                events.append(page.next("spectrum"))
                self.assertLess(time.monotonic() - last, 6)
                last = time.monotonic()
            passed = last - begin
            counting.join()
        for event in events:
            self.check(event, 0)
            self.assertGreater(event["period"], 0.4)
        self.assertAlmostEqual(events[-1]["period"], passed / 5, delta=0.5 * passed / 5)
        self.assertLess((sum(used) - before) / passed, 0.11)
        # The other page does not wait for it
        self.assertLess(np.median(np.diff(times)), 0.35)

    def test_moving(self):
        """Somebody pans: one range after the other, each in a new connection. The answers come at once, and nothing of the old ones is left behind. All
        together they may take no more than their share, and what they get in advance"""
        used, real = [], (Spectrum.take, Zoom.take)

        def counted(kind: Callable) -> Callable:
            def take(*arguments) -> float:
                used.append(kind(*arguments))
                return used[-1]
            return take
        self.radio(size=1 << 24)
        view = self.serve("--share", "0.1")
        plain = self.page("channel=1&bins=256&rate=5")
        plain.next("spectrum")
        time.sleep(1.5)     # until it knows its share
        with mock.patch.object(Spectrum, "take", counted(real[0])), mock.patch.object(Zoom, "take", counted(real[1])):
            begin, waits = time.monotonic(), []
            for n in range(60):
                asked, low = time.monotonic(), 0.0621 + 0.0001 * (n % 4)
                page = Page(self.port, self.query(0, low, low + 0.0006, "bins=256&rate=1"))
                event = page.next("spectrum")
                waits.append(time.monotonic() - asked)
                self.check(event, 0)
                time.sleep(0.05)
                page.close()
            passed = time.monotonic() - begin
        # With one update a second, each of them would have waited for longer without the samples from before
        self.assertLess(np.median(waits), 0.15)
        self.assertLess(sum(used), 0.1 * (passed + 5))
        until(lambda: len(view.viewers) == 1 and len(view.spectra) == 1)
        until(lambda: self.server.free._value == radio_view.MOST_CONNECTIONS - 1)
        self.assertLess(view.owed, 0.1 * radio_view.AHEAD * 1.5)
        self.assertEqual(plain.next("spectrum")["channel"], 1)

    def test_ranges_that_nobody_waits_for(self):
        """Each is another one, and is left before there is a picture. Also that is paid back, and does not take more of the processor than the pictures"""
        self.radio(size=1 << 24)
        view = self.serve("--share", "0.05")
        plain = self.page("channel=1&bins=256&rate=5")
        plain.next("spectrum")
        used, real = [], Zoom.take

        def take(*arguments) -> float:
            used.append(real(*arguments))
            return used[-1]
        with mock.patch.object(Zoom, "take", take):
            begin = time.monotonic()
            for n in range(200):
                page = Page(self.port, self.query(0, -0.4, 0.1 + 0.001 * n, "bins=4096&rate=1") if n % 2 else
                            self.query(0, 0.02, 0.0201 + 0.00001 * n, "bins=4096&rate=1"))
                time.sleep(0.02)
                page.close()
            passed = time.monotonic() - begin
        self.assertGreater(len(used), 20)
        self.assertLess(sum(used), 0.05 * (passed + 2))
        until(lambda: len(view.viewers) == 1 and len(view.spectra) == 1)
        # And then the next one gets its turn
        page = self.page(self.query(0, 0.05, 0.08))
        self.check(page.next("spectrum"), 0)

    def test_all_places_taken(self):
        """Who has a place and wants another range leaves it a moment before he comes again, or a moment after"""
        self.radio()
        view = self.serve()
        pages = [self.page() for _ in range(MOST_VIEWERS)]
        begin = time.monotonic()
        self.assertEqual(self.ask("GET", "/events")[0], 503)
        self.assertGreater(time.monotonic() - begin, 0.29)
        timer = threading.Timer(0.1, pages[0].close)
        with mock.patch.object(radio_view, "PLACE_TIME", LONG):
            timer.start()
            self.page(self.query(0, 0.05, 0.08)).next("spectrum")
        timer.join()
        self.assertEqual(len(view.viewers), MOST_VIEWERS)

    def test_another_program_with_the_radio(self):
        """Tuned elsewhere, the range is still there, or not. In the wide stream it is"""
        self.serve()
        page = self.page(self.query(0, 0.05, 0.08))
        middle = USUAL_BANDS[0] + 0.065 * RATES[0]
        for mode, center, zoom in (("bands", 0.0, True), ("bands", 500e3, True), ("bands", 900e3, False), ("bands", -600e3, True), ("wide", 7.1e6 - 3e6, False),
                                   ("wide", -6e6, True), ("bands", 0.0, True)):
            with self.subTest(mode=mode, center=center):
                radio = self.radio(mode, center=center)
                own, rate = (USUAL_CENTER, 6.144e6) if mode == "wide" else (USUAL_BANDS[0], RATES[0])
                event = page.next("spectrum", true=lambda event, zoom=zoom, whole=own + center: (
                    event["rate"] < 100e3 if zoom else (event["rate"], event["center"]) == (rate, whole)))
                self.assertEqual((event["zoom"], event["channel"]), (zoom, 0))
                self.assertAlmostEqual(event["center"], middle if zoom else own + center, delta=event["rate"] / 100)
                if not zoom:
                    self.assertEqual(event["rate"], rate)
                radio.stop()

    def test_small_rings(self):
        """What the ring holds limits the zoom"""
        self.radio(size=5 << 19)
        self.serve()
        event = self.page(self.query(0, 0.0624, 0.0626)).next("spectrum")
        self.check(event, 0)
        self.assertGreater(event["rate"], 0.003 * RATES[0])
        self.assertLessEqual(event["narrowest"], event["rate"])


class Gps(Served):
    PLACE = "GPRMC,{0},A,4807.03800,N,01131.00200,E,9.719,,291226,,,A", "GPGGA,{0},4807.03800,N,01131.00200,E,1,07,0.91,519.4,M,46.9,M,,"
    SKY = "GPGSV,1,1,03,05,41,090,44,07,03,200,,36,30,150,39,1", "GAGSV,1,1,01,11,80,010,48,7", "GNGSA,A,3,05,,,,,,,,,,,,1.2,0.9,0.8,1"

    def test_a_file_that_grows(self):
        path = self.folder / "radio.nmea"
        self.serve("--gps", path)
        page = self.page()
        self.assertEqual(page.next("gps"), {"heard": None, "position": None, "satellites": [], "satellites_age": None, "oscillator": None})
        with open(path, "w", encoding="ascii") as file:
            def say(*texts, end: str = "") -> None:
                file.write("".join(map(sentence, texts)) + end)
                file.flush()
            say("GPRMC,,V,,,,,,,,,", "GPGGA,,,,,,0,00,99.99,,,,,,")
            event = page.next("gps", true=lambda event: event["heard"] is not None)
            self.assertEqual((event["position"], event["satellites"], event["satellites_age"]), (None, [], None))
            self.assertLess(event["heard"], 5)
            say(*(text.format("101500.50") for text in self.PLACE), *self.SKY, "PDSPC,101500.00,-0.6640,10", end="$GPRMC,1015")
            event = page.next("gps", true=lambda event: event["position"])
            self.assertEqual(event["position"], {"latitude": 48.1173, "longitude": 11.5167, "height": 519.4, "hdop": 0.91, "used": 7, "speed": 5.0,
                                                 "time": "2026-12-29T10:15:00.500Z"})
            self.assertEqual(event["satellites"], [
                {"system": "GPS", "name": "G05", "cn0": 44, "elevation": 41, "azimuth": 90, "used": True},
                {"system": "GPS", "name": "G07", "cn0": None, "elevation": 3, "azimuth": 200, "used": False},
                {"system": "Galileo", "name": "E11", "cn0": 48, "elevation": 80, "azimuth": 10, "used": False},
                {"system": "SBAS", "name": "S23", "cn0": 39, "elevation": 30, "azimuth": 150, "used": False}])
            self.assertEqual(event["oscillator"], -0.664)
            self.assertLess(event["satellites_age"], 5)
            # The rest of the sentence that was not complete
            text = sentence("GPRMC,101501.00,V,,,,,,,291226,,")
            file.write(text[len("$GPRMC,1015"):])
            file.flush()
            self.assertEqual(len(page.next("gps", true=lambda event: event["position"] is None)["satellites"]), 4)
        # Another file, as after usrp_source was started with an empty one
        path.unlink()
        path.write_text("".join(sentence(text.format("101600.00")) for text in self.PLACE))
        event = page.next("gps", true=lambda event: event["position"])
        self.assertEqual((event["satellites"], event["oscillator"]), ([], None))

    def test_only_other_sentences(self):
        """A receiver without an antenna still talks. So each thing has an age of its own"""
        path = self.folder / "radio.nmea"
        self.serve("--gps", path)
        page = self.page()
        with open(path, "w", encoding="ascii") as file, mock.patch.multiple(radio_view, SILENT=2.5, OLD=2.5):
            def say(*texts) -> None:
                file.write("".join(map(sentence, texts)))
                file.flush()
            for kept, others in (("satellites", self.SKY), ("oscillator", ["PDSPC,101600.00,-0.6640,10"]),
                                 ("position", [text.format("101700.00") for text in self.PLACE])):
                say(*(text.format("101500.50") for text in self.PLACE), *self.SKY, "PDSPC,101500.00,-0.6640,10")
                kinds = {"position", "satellites", "oscillator"}
                page.next("gps", true=lambda event, kinds=kinds: all(event[kind] for kind in kinds))
                end = time.monotonic() + LONG
                while True:
                    event = page.next("gps")
                    if {kind for kind in kinds if event[kind]} == {kept}:
                        break
                    self.assertLess(time.monotonic(), end)
                    say(*others)

    def test_an_old_file(self):
        """Where somebody was yesterday is not where he is"""
        path = self.folder / "radio.nmea"
        path.write_text("".join(sentence(text.format("101600.00")) for text in (*self.PLACE, *self.SKY)) * 2000)
        os.utime(path, (time.time() - 9000,) * 2)
        self.serve("--gps", path)
        event = self.page().next("gps")
        self.assertAlmostEqual(event["heard"], 9000, delta=LONG)
        self.assertEqual((event["position"], event["satellites"]), (None, []))


class Settings(Served):
    """With the radio of the demonstration, which has a control socket"""

    def setUp(self):
        super().setUp()
        self.fake = FakeRadio(self.folder, 1 << 25, pauses=(0.3, 0.6), seed=1)
        self.addCleanup(lambda: self.fake.ends.is_set() or self.fake.close())

    def serve(self, *options) -> View:
        return super().serve("--rings", self.fake.rings_file, "--wide", self.fake.wide_file, "--control", self.fake.control, *options)

    def hold(self) -> Callable:
        """From now on, the radio needs for a change until somebody calls this. So a page sees what happens meanwhile also if the computer is busy"""
        goes = threading.Event()

        class Pauses:
            def __getitem__(self, _) -> float:
                return 0.0 if goes.wait(LONG) else LONG

        self.fake.pauses = Pauses()
        return goes.set

    def settings(self) -> list:
        return [self.fake.settings[name] for name in ("mode", "center", "band0", "band1", "band2", "gain")]

    def test_changes(self):
        self.serve()
        page = self.page("channel=1&bins=1024&rate=10")
        event = page.next("radio", true=lambda event: event["control"])
        names = "running", "mode", "center", "rate", "gain", "gain_range", "center_range", "bits", "bands", "changing", "problem"
        self.assertEqual([event[name] for name in names],
                         [True, "bands", 1582500000, 61440000, 50, [0, 76], [70000000, 6000000000], 8, list(USUAL_BANDS), False, None])
        # The center alone: the bands move with it
        go_on, first = self.hold(), []
        thread = threading.Thread(target=lambda: first.append(self.post({"center": 1590e6})))
        thread.start()
        self.assertTrue(page.next("radio", true=lambda event: event["changing"])["changing"])
        go_on()
        thread.join()
        self.assertEqual(first, [(200, {"ok": True})])
        self.assertEqual(self.settings(), ["bands", 1590e6, *(band + 7.5e6 for band in USUAL_BANDS), 50])
        event = page.next("radio", true=lambda event: event["running"] and not event["changing"])
        self.assertEqual((event["center"], event["channels"][1]["center"], event["problem"]), (1590000000, 1568598000, None))
        page.next("spectrum", true=lambda event: event["center"] == 1568598000)
        # One band, then the center with another band: what is not given keeps its distance
        self.assertEqual(self.post({"bands": [None, 1570e6, None]})[0], 200)
        self.assertEqual(self.settings(), ["bands", 1590e6, USUAL_BANDS[0] + 7.5e6, 1570e6, USUAL_BANDS[2] + 7.5e6, 50])
        self.assertEqual(self.post({"center": USUAL_CENTER, "bands": [1580e6, None, None], "mode": None})[0], 200)
        self.assertEqual(self.settings(), ["bands", USUAL_CENTER, 1580e6, 1562.5e6, USUAL_BANDS[2], 50])
        # The gain does not end the rings, and what is the same as before changes nothing
        number = self.fake.number
        self.assertEqual(self.post({"gain": 40.5})[0], 200)
        self.assertEqual(self.post({"mode": "bands", "center": USUAL_CENTER, "bands": [1580e6, 1562.5e6, USUAL_BANDS[2]], "gain": 40.5})[0], 200)
        self.assertEqual((self.fake.number, self.fake.settings["gain"]), (number, 40.5))
        page.next("radio", true=lambda event: event["gain"] == 40.5)
        # Everything together
        self.assertEqual(self.post({"mode": "wide", "center": 2440e6, "bands": [2430e6, 2440e6, 2450e6], "gain": 60})[0], 200)
        self.assertEqual((self.settings(), self.fake.number), (["wide", 2440e6, 2430e6, 2440e6, 2450e6, 60], number + 1))
        event = page.next("radio", true=lambda event: event["running"] and event["mode"] == "wide")
        self.assertEqual((event["bands"], len(event["channels"])), ([2430000000, 2440000000, 2450000000], 1))
        self.assertEqual(page.next("spectrum", true=lambda event: event["rate"] == 61.44e6)["center"], 2440e6)

    def test_correction(self):
        """Of the clock: what is chosen gets to the radio and to the pages, and a program that is older than this has no such thing"""
        self.fake.clock.begun -= 9          # GPS knows the oscillator in a second
        self.serve()
        page = self.page()
        first = page.next("radio", true=lambda event: event["control"])["correction"]
        self.assertEqual({name: first[name] for name in ("mode", "there", "ppm", "gear", "seconds", "most")},
                         {"mode": "off", "there": True, "ppm": None, "gear": None, "seconds": None, "most": 50})
        known = page.next("radio", true=lambda event: event["correction"]["known_ppm"])["correction"]
        self.assertEqual((known["mode"], known["ppm"]), ("off", None))
        self.assertAlmostEqual(known["known_ppm"], OSCILLATOR, delta=0.002)
        self.assertGreaterEqual(known["known_seconds"], 10)
        number = self.fake.number
        self.assertEqual(self.post({"correct": "gps"}), (200, {"ok": True}))
        self.assertEqual((self.fake.clock.mode, self.fake.number), ("gps", number + 1))
        event = page.next("radio", true=lambda event: event["correction"]["mode"] == "gps" and event["running"])
        self.assertEqual((event["changing"], event["correction"]["gear"]), (False, "slow"))
        self.assertAlmostEqual(event["correction"]["ppm"], OSCILLATOR, delta=0.002)
        # The seconds go on without anything else that is new
        page.next("radio", true=lambda later: later["correction"]["seconds"] > event["correction"]["seconds"])
        self.assertEqual(self.post({"correct": "fixed", "ppm": 1.5, "gain": 40})[0], 200)
        event = page.next("radio", true=lambda event: event["correction"]["mode"] == "fixed" and event["running"])
        self.assertEqual((event["gain"], event["correction"]["ppm"], event["correction"]["gear"], event["correction"]["seconds"]), (40, 1.5, "fixed", 0))
        self.assertEqual(self.post({"correct": "fixed", "ppm": 1.5})[0], 200)
        self.assertEqual(self.fake.number, number + 2)
        self.assertIn("no value", self.post({"correct": "off", "ppm": 1.5})[1]["error"])
        # Without the bands it is only for later
        self.assertEqual(self.post({"mode": "wide"})[0], 200)
        self.assertEqual(self.post({"correct": "gps", "ppm": -0.6})[0], 200)
        self.assertEqual(self.fake.number, number + 3)
        event = page.next("radio", true=lambda event: event["mode"] == "wide" and event["correction"]["mode"] == "gps")
        self.assertEqual(self.post({"mode": "bands", "correct": "off"})[0], 200)
        page.next("radio", true=lambda event: event["mode"] == "bands" and event["correction"]["mode"] == "off")
        # Another image in the FPGA: the program says why
        self.fake.clock = Clock(there=False)
        self.assertFalse(page.next("radio", true=lambda event: not event["correction"]["there"])["correction"]["there"])
        self.assertEqual(self.post({"correct": "gps"}), (409, {"error": "the image of this FPGA has no correction of the clock"}))
        # An older program: all else works as before
        self.fake.clock = None
        self.assertTrue(page.next("radio", true=lambda event: event["correction"] is None)["control"])
        self.assertEqual(self.post({"correct": "gps"})[0], 409)
        self.assertEqual((self.post({"gain": 30})[0], self.fake.settings["gain"]), (200, 30))
        self.fake.close()
        self.assertIsNone(page.next("radio", true=lambda event: not event["control"])["correction"])

    def test_power_saving(self):
        """In the FPGA, in the same way"""
        self.serve()
        page = self.page()
        self.assertEqual(page.next("radio", true=lambda event: event["control"])["power_saving"], {"on": False, "there": True})
        number = self.fake.number
        self.assertEqual(self.post({"power_saving": True}), (200, {"ok": True}))
        self.assertEqual((self.fake.clock.power_saving, self.fake.number), (True, number + 1))
        event = page.next("radio", true=lambda event: event["power_saving"]["on"] and event["running"])
        self.assertEqual((event["changing"], event["correction"]["mode"]), (False, "off"))
        self.assertEqual(self.post({"power_saving": True, "gain": 40})[0], 200)     # That is so already
        self.assertEqual(self.post({"correct": "fixed", "ppm": 1.5})[0], 200)       # It stays on
        self.assertEqual((self.fake.clock.power_saving, self.fake.clock.mode, self.fake.number), (True, "fixed", number + 2))
        # It is for the wide stream too, unlike the correction
        self.assertEqual(self.post({"mode": "wide", "power_saving": False})[0], 200)
        self.assertEqual(self.post({"correct": "off"})[0], 200)
        self.assertEqual(self.fake.number, number + 3)
        self.assertEqual(self.post({"power_saving": True})[0], 200)
        self.assertEqual(self.fake.number, number + 4)
        page.next("radio", true=lambda event: event["mode"] == "wide" and event["power_saving"]["on"])
        # Another image in the FPGA: the program says why. And a program that has no such word
        self.fake.clock = Clock(power_saving_there=False)
        self.assertEqual(page.next("radio", true=lambda event: not event["power_saving"]["there"])["power_saving"], {"on": False, "there": False})
        self.assertEqual(self.post({"power_saving": True}), (409, {"error": "the FPGA of this radio has no power saving"}))
        self.assertEqual(self.post({"power_saving": False})[0], 200)
        self.fake.clock = Clock(power_saving_there=None)
        self.assertEqual(page.next("radio", true=lambda event: event["power_saving"] is None)["correction"]["mode"], "off")
        self.assertEqual(self.post({"power_saving": True})[0], 409)
        self.fake.close()
        self.assertIsNone(page.next("radio", true=lambda event: not event["control"])["power_saving"])

    def test_connector(self):
        self.serve()
        page = self.page()
        first = page.next("radio", true=lambda event: event["control"])["connector"]
        self.assertEqual(first, {"now": "A-RX2", "all": ["A-TXRX", "A-RX2", "B-RX2", "B-TXRX"], "bands_on_b": True, "connected": {
            "A-TXRX": {"name": "900_MHz", "gain": None}, "A-RX2": {"name": "GNSS", "gain": 40}, "B-RX2": {"name": "2.4_GHz", "gain": None}}})
        for connector in ("B-TXRX", "B-RX2", "A-TXRX", "A-RX2"):
            with self.subTest(connector=connector):
                number = self.fake.number
                self.assertEqual(self.post({"connector": connector}), (200, {"ok": True}))
                self.assertEqual((self.fake.settings["connector"], self.fake.number, self.fake.settings["gain"]), (connector, number + 1, 50))
                self.assertEqual(page.next("spectrum", true=lambda event, connector=connector: event["connector"] == connector)["center"], USUAL_BANDS[0])
                self.assertEqual(page.next("radio")["connector"], first | {"now": connector})
                self.assertEqual(self.post({"connector": connector})[0], 200)       # It is there already
                self.assertEqual(self.fake.number, number + 1)
        self.assertEqual(self.post({"connector": "B-RX2", "mode": "wide", "center": 1590e6, "gain": 30})[0], 200)
        self.assertEqual((self.fake.settings["connector"], self.settings()[:2], self.fake.settings["gain"]), ("B-RX2", ["wide", 1590e6], 30))
        self.assertEqual(page.next("spectrum", true=lambda event: event["rate"] == 61.44e6)["connector"], "B-RX2")
        # An image that makes the bands only from RF A, a radio with one side, and a program that is older than all this
        self.fake.connectors = Connectors(bands_on_b=False)
        self.assertIs(page.next("radio", true=lambda event: not event["connector"]["bands_on_b"])["connector"]["bands_on_b"], False)
        code, answer = self.post({"mode": "bands"})
        self.assertEqual((code, answer["error"][:57]), (409, "the FPGA of this radio makes the bands only from RF A. Th"))
        self.assertEqual(self.post({"mode": "bands", "connector": "A-RX2"})[0], 200)
        self.fake.connectors = Connectors(CONNECTORS[:2], None, "")
        event = page.next("radio", true=lambda event: event["connector"]["all"] == ["A-TXRX", "A-RX2"])
        self.assertEqual(event["connector"], {"now": "A-RX2", "all": ["A-TXRX", "A-RX2"], "bands_on_b": None, "connected": {}})
        self.assertEqual(self.post({"connector": "B-RX2"}), (409, {"error": "this radio has no connector B-RX2. It has A-TXRX and A-RX2"}))
        self.fake.connectors = None
        self.assertEqual(self.post({"center": 1580e6})[0], 200)         # Its new rings do not say it either
        self.assertEqual(page.next("radio", true=lambda event: event["connector"] is None and event["running"])["center"], 1580e6)
        self.assertIsNone(page.next("spectrum", true=lambda event: event["center"] == USUAL_BANDS[0] - 2.5e6)["connector"])
        self.assertEqual(self.post({"connector": "A-RX2"}),
                         (409, {"error": "the program with the radio is too old for that: it knows nothing of connectors"}))

    def test_samples_that_do_not_say_their_connector(self):
        """They came through an older program, or are not from the radio that answers. Then what it says is not about them"""
        view = self.serve()
        page = self.page()
        for number in (0, 9):
            with self.subTest(number=number), mock.patch.object(self.fake, "_connector", return_value=number):
                self.assertEqual(self.post({"center": USUAL_CENTER + 1e6 * (number + 1)})[0], 200)
                center = USUAL_BANDS[0] + 1e6 * (number + 1)
                self.assertIsNone(page.next("spectrum", true=lambda event, center=center: event["center"] == center)["connector"])
                for _ in range(3):
                    event = page.next("radio")
                    self.assertEqual((event["running"], event["control"], event["connector"]), (True, True, None))
                self.assertEqual(view.control.state.connector.now, "A-RX2")
        self.fake.close()
        self.assertIsNone(page.next("radio", true=lambda event: not event["running"] and not event["control"])["connector"])

    def test_connector_that_somebody_else_has_changed(self):
        """Over the socket. The server asks for the state only once a second, but no page may ever see new samples with the name of the old connector"""
        view = self.serve("--share", "0.4")
        old, low, high = "A-RX2", 1577000000, 1577200000
        pages = [self.page("channel=0&bins=1024&rate=10"), self.page(f"channel=0&bins=1024&rate=10&low={low}&high={high}")]
        for page in pages:
            page.next("radio", true=lambda event: event["control"])
        for new in ("B-RX2", "A-TXRX"):
            with mock.patch.object(view.control, "ask", return_value=self.fake.command("state")):        # as if a second took very long
                self.fake.command(f"set connector={new}")
                for page in pages:
                    with self.subTest(new=new, zoom=page is pages[1]):
                        event = page.next("spectrum", true=lambda event, old=old: event["connector"] != old)
                        self.assertEqual((event["connector"], event.get("zoom")), (new, None if page is pages[0] else True))
                        for _ in range(3):
                            event = page.next("radio")
                            self.assertEqual((event["running"], event["connector"]["now"]), (True, new))
                            self.assertEqual(page.next("spectrum")["connector"], new)
                self.assertEqual(view.control.state.connector.now, old)
            old = new
        self.assertEqual(CONNECTORS, connector_names())     # The radio of the demonstration has the numbers of the real one

    def test_tuned_while_zoomed(self):
        """The range stays where it is as long as the subchannel has it. Else the page gets all of the subchannel"""
        self.serve("--share", "0.4")
        low, high = 1577000000, 1577200000
        page = self.page(f"channel=0&bins=1024&rate=10&low={low}&high={high}")
        for center, zoom in ((None, True), (USUAL_CENTER + 5e6, True), (USUAL_CENTER + 60e6, False), (USUAL_CENTER, True)):
            with self.subTest(center=center):
                if center:
                    self.assertEqual(self.post({"center": center})[0], 200)
                begin = time.time()
                event = page.next("spectrum", true=lambda event, begin=begin: event["time"] > begin)
                self.assertEqual(event["zoom"], zoom)
                if zoom:
                    self.assertAlmostEqual(event["center"], (low + high) / 2, delta=300)
                    self.assertLess(event["rate"], 1.1 * (high - low))
                else:
                    self.assertEqual((event["center"], event["rate"]), (USUAL_BANDS[0] + 60e6, 15.36e6))
        self.assertEqual(self.post({"mode": "wide"})[0], 200)
        event = page.next("spectrum", true=lambda event, begin=time.time(): event["time"] > begin)
        self.assertEqual((event["zoom"], event["channel"]), (True, 0))
        self.assertAlmostEqual(event["center"], (low + high) / 2, delta=300)

    def test_refused(self):
        self.serve()
        before = self.settings()
        for wanted, text in (({"center": 60e6}, "from 70 to 6000 MHz, and not 60"), ({"center": "1e9"}, "has to be a number"),
                             ({"center": True}, "has to be a number"), ({"center": float("nan")}, "has to be a number"),
                             ({"center": 1e400}, "has to be a number"),
                             ({"center": 10 ** 400}, "has to be a number"), ({"gain": 77}, "from 0 to 76 dB"),
                             ({"gain": -1}, "from 0 to 76 dB"), ({"mode": "both"}, "bands or wide"), ({"mode": ["wide"]}, "bands or wide"),
                             ({"mode": {}}, "bands or wide"), ({"bands": [1.5e9, None]}, "list of three"), ({"bands": 5}, "list of three"),
                             ({"bands": [None, "x", None]}, "subchannel 1 has to be a number"),
                             ({"bands": [1550e6, None, None]}, "from 1559.460 to 1605.540 MHz while the radio is at 1582.500 MHz, and not 1550.000"),
                             ({"center": 1700e6, "bands": [None, 1582e6, None]}, "subchannel 1 can be from 1671.840"), ({}, "nothing to set"),
                             ({"center": None}, "nothing to set"), ({"antenna": "RX2"}, "no setting 'antenna'"), ({"gain": 40, "x\n": 1}, "no setting")):
            with self.subTest(wanted=wanted):
                code, answer = self.post(wanted)
                self.assertEqual(code, 400)
                self.assertIn(text, answer["error"])
        # By the radio itself
        self.fake.refuse = "the radio has another frequency than it should"
        self.assertEqual(self.post({"center": 1590e6}), (409, {"error": "the radio has another frequency than it should"}))
        self.assertEqual(self.settings(), before)
        page = self.page()
        event = page.next("radio", true=lambda event: event["control"] and event["running"])
        self.assertEqual((event["center"], event["changing"]), (1582500000, False))
        page.next("spectrum", true=lambda event: event["center"] == USUAL_BANDS[0])

    def test_only_one_at_a_time(self):
        self.serve()
        page, first = self.page(), []
        page.next("radio", true=lambda event: event["control"])
        go_on = self.hold()
        thread = threading.Thread(target=lambda: first.append(self.post({"center": 1590e6})))
        thread.start()
        page.next("radio", true=lambda event: event["changing"])
        self.assertEqual(self.post({"gain": 10}), (409, {"error": "another change is on its way"}))
        go_on()
        thread.join()
        self.assertEqual((first, self.fake.settings["gain"]), ([(200, {"ok": True})], 50))
        self.assertEqual(self.post({"gain": 10})[0], 200)

    def test_only_to_look(self):
        self.serve("--view-only")
        event = self.page().next("radio", true=lambda event: event["center"])
        self.assertEqual((event["control"], event["center"], event["gain"]), (False, 1582500000, 50))
        self.assertEqual((event["connector"]["now"], len(event["connector"]["all"]), event["connector"]["connected"]["A-RX2"]["name"]), ("A-RX2", 4, "GNSS"))
        for wanted in ({"gain": 10}, {"connector": "B-RX2"}):
            code, answer = self.post(wanted)
            self.assertEqual((code, self.fake.settings["gain"], self.fake.settings["connector"]), (403, 50, "A-RX2"))
            self.assertIn("--view-only", answer["error"])

    def test_the_socket_goes_away(self):
        self.serve()
        page = self.page()
        page.next("radio", true=lambda event: event["control"])
        self.fake.close()
        event = page.next("radio", true=lambda event: not event["control"])
        self.assertEqual((event["center"], event["channels"][0]["center"]), (None, USUAL_BANDS[0]))
        self.assertEqual(self.post({"gain": 10})[0], 409)
        self.fake = FakeRadio(self.folder, 1 << 25, seed=2)
        self.assertEqual(page.next("radio", true=lambda event: event["control"] and event["running"])["problem"], None)
        self.assertEqual(self.post({"gain": 10})[0], 200)

    def test_without_a_control_socket(self):
        Served.serve(self, "--rings", self.fake.rings_file)
        event = self.page().next("radio")
        self.assertEqual((event["running"], event["control"], event["center"], event["rate"]), (True, False, None, 61.44e6))
        code, answer = self.post({"gain": 10})
        self.assertEqual(code, 409)
        self.assertIn("--control", answer["error"])


class Answers(Folder):
    """Programs at the control socket that do not do what they should"""
    GOOD = ("ok mode=bands center=1582500000 rate=61440000 gain=50 least_gain=0 most_gain=76 least_center=70000000 most_center=6000000000 bits=8 antenna=RX2 "
            "band0=1575420000 band1=1561098000 band2=1601718750 number=3 busy=0 later=more")

    def control(self, *answers) -> Control:
        """answers: bytes for each connection, one after the other. None: nothing, but the connection stays"""
        path, listener = str(self.folder / f"control-{len(list(self.folder.iterdir()))}"), socket.socket(socket.AF_UNIX)
        listener.bind(path)
        listener.listen(4)
        self.addCleanup(listener.close)
        kept = []

        def work() -> None:
            for answer in answers:
                connection, _ = listener.accept()
                kept.append(connection)
                connection.recv(1000)
                if answer is not None:
                    connection.sendall(answer)
                    connection.close()
        threading.Thread(target=work, daemon=True).start()
        self.addCleanup(lambda: [connection.close() for connection in kept])
        return Control(path, lambda: None)

    def test_state(self):
        state = State.of(self.GOOD)
        self.assertEqual((state.mode, state.center, state.bands, state.gain, state.busy), ("bands", 1582500000, [1575420000, 1561098000, 1601718750], 50.0, 0))
        for line in ("", "ok", "error no", self.GOOD.replace("gain=50 ", ""), self.GOOD.replace("center=1582500000", "center=x"),
                     self.GOOD.replace("mode=bands", "mode=x")):
            with self.assertRaises(ValueError):
                State.of(line)

    CLOCK = "correct=gps correct_there=1 ppm=-0.7312 gear=slow gps_seconds=95 known_ppm=-0.7309 known_seconds=120 "

    def test_correction(self):
        """What it says about the correction of the clock. An older program does not have the word, and nonsense is left out"""
        def found(words: str) -> Optional[dict]:
            state = State.of(self.GOOD.replace("number=", words + " number="))
            json.dumps(state.correction, allow_nan=False)
            return state.correction and state.correction._asdict()

        nothing = dict.fromkeys(("there", "ppm", "gear", "seconds", "known_ppm", "known_seconds")) | {"most": 50}
        for words, expected in (
                ("", None), ("ppm=-0.73 gear=slow", None), ("correct=", None), ("correct=on ppm=5", None),
                (self.CLOCK, {"mode": "gps", "there": True, "ppm": -0.7312, "gear": "slow", "seconds": 95, "known_ppm": -0.7309, "known_seconds": 120, "most": 50}),
                ("correct=fixed correct_there=1 ppm=0 gear=fixed gps_seconds=0", nothing | {"mode": "fixed", "there": True, "ppm": 0, "gear": "fixed", "seconds": 0}),
                ("correct=off correct_there=0", nothing | {"mode": "off", "there": False}), ("correct=off", nothing | {"mode": "off"}),
                ("correct=off correct_there=1 ppm=5 gear=slow gps_seconds=9 known_ppm=-0.7 known_seconds=30",
                 nothing | {"mode": "off", "there": True, "known_ppm": -0.7, "known_seconds": 30}),
                ("correct=gps correct_there=x ppm=nan gear=third gps_seconds=-1 known_ppm=1e9 known_seconds=5", nothing | {"mode": "gps"}),
                ("correct=gps ppm=inf gps_seconds=inf known_ppm=x known_seconds", nothing | {"mode": "gps"})):
            with self.subTest(words=words):
                self.assertEqual(found(words), expected)

    def test_words_for_the_correction(self):
        """Only what is another one than now gets to the program, as it begins new rings for each change"""
        state = {name: State.of(self.GOOD + words) for name, words in {
            "old": "", "off": " correct=off correct_there=1", "gps": " " + self.CLOCK, "fast": " " + self.CLOCK.replace("slow", "fast"),
            "fixed": " correct=fixed correct_there=1 ppm=-0.73 gear=fixed gps_seconds=0", "none": " correct=off correct_there=0"}.items()}
        for now, wanted, expected in (
                ("off", {"correct": "gps"}, ["correct=gps"]), ("off", {"correct": "off"}, []), ("gps", {"correct": "gps"}, []),
                ("gps", {"correct": "off"}, ["correct=off"]),
                ("off", {"correct": "gps", "ppm": -0.7}, ["correct=gps", "ppm=-0.7"]), ("off", {"correct": "fixed", "ppm": 0}, ["correct=fixed", "ppm=0"]),
                ("gps", {"correct": "fixed"}, ["correct=fixed"]), ("fixed", {"correct": "fixed", "ppm": -0.73}, []), ("fixed", {"ppm": -0.73}, []),
                ("fixed", {"ppm": -0.74}, ["correct=fixed", "ppm=-0.74"]), ("gps", {"ppm": -0.7312}, []), ("fast", {"ppm": -0.7312}, ["correct=gps", "ppm=-0.7312"]),
                ("gps", {"correct": None, "ppm": 50}, ["correct=gps", "ppm=50"]),
                ("off", {"correct": "fixed", "ppm": 1.23456789e-5}, ["correct=fixed", "ppm=1.23456789e-05"]),
                ("off", {"gain": 10, "correct": "gps", "center": 1590e6, "ppm": None},
                 ["center=1590000000", "band0=1582920000", "band1=1568598000", "band2=1609218750", "gain=10", "correct=gps"]),
                # Whether it is possible is for the program to say: it knows why
                ("none", {"correct": "gps"}, ["correct=gps"]), ("old", {"gain": 10, "correct": None}, ["gain=10"])):
            with self.subTest(now=now, wanted=wanted):
                self.assertEqual(Control.words(wanted, state[now]), expected)
        for now, wanted, code, text in (
                ("off", {"correct": "on"}, 400, "is off, gps or fixed"), ("off", {"correct": True}, 400, "is off, gps or fixed"),
                ("off", {"correct": ["gps"]}, 400, "is off, gps or fixed"), ("off", {"correct": "gps ppm=5"}, 400, "is off, gps or fixed"),
                ("fixed", {"ppm": "1"}, 400, "has to be a number"), ("fixed", {"ppm": True}, 400, "has to be a number"),
                ("fixed", {"ppm": float("nan")}, 400, "has to be a number"), ("gps", {"ppm": 50.1}, 400, "from -50 to 50 ppm, and not 50.1"),
                ("off", {"ppm": 1}, 400, "is off, so there is no value"), ("gps", {"correct": "off", "ppm": 1}, 400, "is off, so there is no value"),
                ("old", {"correct": "gps"}, 409, "too old"), ("old", {"correct": "off"}, 409, "too old"), ("old", {"ppm": 1}, 409, "too old"),
                ("old", {"correct": "x"}, 400, "is off, gps or fixed")):
            with self.subTest(now=now, wanted=wanted), self.assertRaisesRegex(Refused, text) as caught:
                Control.words(wanted, state[now])
            self.assertEqual(caught.exception.code, code)

    def test_words_for_power_saving(self):
        state = {name: State.of(self.GOOD + words) for name, words in {
            "old": " correct=off correct_there=1", "off": " power_saving=off power_saving_there=1", "on": " power_saving=on power_saving_there=1",
            "none": " power_saving=off power_saving_there=0", "unknown": " power_saving=on", "nonsense": " power_saving=yes power_saving_there=1"}.items()}
        self.assertEqual({name: each.power_saving and tuple(each.power_saving) for name, each in state.items()},
                         {"old": None, "off": (False, True), "on": (True, True), "none": (False, False), "unknown": (True, None), "nonsense": None})
        for now, wanted, expected in (
                ("off", {"power_saving": True}, ["power_saving=on"]), ("off", {"power_saving": False}, []), ("on", {"power_saving": True}, []),
                ("on", {"power_saving": False}, ["power_saving=off"]), ("unknown", {"power_saving": False, "gain": 10}, ["gain=10", "power_saving=off"]),
                ("none", {"power_saving": True}, ["power_saving=on"]), ("old", {"power_saving": None, "gain": 10}, ["gain=10"])):
            with self.subTest(now=now, wanted=wanted):
                self.assertEqual(Control.words(wanted, state[now]), expected)
        for now, wanted, code, text in (
                ("off", {"power_saving": "on"}, 400, "is true or false"), ("off", {"power_saving": 1}, 400, "is true or false"),
                ("old", {"power_saving": 0}, 400, "is true or false"), ("old", {"power_saving": True}, 409, "too old"), ("old", {"power_saving": False}, 409, "too old")):
            with self.subTest(now=now, wanted=wanted), self.assertRaisesRegex(Refused, text) as caught:
                Control.words(wanted, state[now])
            self.assertEqual(caught.exception.code, code)

    def test_connector(self):
        """What it says about its connectors. What cannot be is left out, and the rest stays"""
        def found(words: str) -> Optional[tuple]:
            state = State.of(self.GOOD.replace("number=", words + " number="))
            json.dumps(state.connector, allow_nan=False)
            return state.connector and tuple(state.connector)

        everything = ["A-TXRX", "A-RX2", "B-RX2", "B-TXRX"]
        for words, expected in (
                ("", None), ("connector=", None), ("connector=RX2", None), ("connector=C-RX2 connectors=C-RX2", None), ("connectors=A-RX2,B-RX2", None),
                ("connector=B-RX2 connectors=A-TXRX,A-RX2,B-RX2,B-TXRX bands_on_b_there=1 connected=A-RX2:GNSS:30,B-RX2:900_MHz",
                 ("B-RX2", everything, True, {"A-RX2": {"name": "GNSS", "gain": 30}, "B-RX2": {"name": "900_MHz", "gain": None}})),
                ("connector=A-RX2 connectors=A-TXRX,A-RX2 bands_on_b_there=0", ("A-RX2", everything[:2], False, {})),
                ("connector=A-RX2 connectors=B-TXRX,C-RX2,A-RX2 bands_on_b_there=x connected=", ("A-RX2", ["A-RX2", "B-TXRX"], None, {})),
                ("connector=B-TXRX", ("B-TXRX", ["B-TXRX"], None, {})),
                ("connector=A-RX2 connectors=A-RX2 connected=C-RX2:x:1,A-RX2,A-TXRX:,B-RX2:a/b,B-TXRX:" + 21 * "x", ("A-RX2", ["A-RX2"], None, {})),
                ("connector=A-RX2 connectors=A-RX2 connected=A-TXRX:a:nan,A-RX2:b.-:-1,B-RX2:c:30.5:7,B-TXRX:d:x",
                 ("A-RX2", ["A-RX2"], None, {name: {"name": antenna, "gain": gain} for name, antenna, gain in zip(everything, ("a", "b.-", "c", "d"),
                                                                                                                  (None, None, 30.5, None))}))):
            with self.subTest(words=words):
                self.assertEqual(found(words), expected)

    def test_words_for_the_connector(self):
        state = {"old": State.of(self.GOOD), "a": State.of(self.GOOD + " connector=A-RX2 connectors=A-TXRX,A-RX2"), "b": State.of(
            self.GOOD + f" power_saving=off connector=B-RX2 connectors={','.join(CONNECTORS)} bands_on_b_there=0 connected={ANTENNAS}")}
        for now, wanted, expected in (
                ("a", {"connector": "A-TXRX"}, ["connector=A-TXRX"]), ("a", {"connector": "A-RX2"}, []), ("b", {"connector": None, "gain": 10}, ["gain=10"]),
                ("b", {"connector": "A-RX2"}, ["connector=A-RX2"]), ("old", {"connector": None, "gain": 10}, ["gain=10"]),
                ("b", {"power_saving": True, "gain": 40, "connector": "A-RX2", "center": 1590e6, "mode": "wide"},
                 ["mode=wide", "connector=A-RX2", "center=1590000000", "band0=1582920000", "band1=1568598000", "band2=1609218750", "gain=40", "power_saving=on"]),
                # Whether it is there, and whether the image can do it, is for the program to say
                ("a", {"connector": "B-RX2"}, ["connector=B-RX2"]), ("a", {"connector": "B-TXRX", "mode": "bands"}, ["connector=B-TXRX"])):
            with self.subTest(now=now, wanted=wanted):
                self.assertEqual(Control.words(wanted, state[now]), expected)
        for now, wanted, code, text in (
                ("a", {"connector": "RX2"}, 400, "^the connector is one of A-TXRX, A-RX2, B-RX2, B-TXRX$"), ("a", {"connector": ""}, 400, "is one of"),
                ("a", {"connector": 2}, 400, "is one of"), ("a", {"connector": ["B-RX2"]}, 400, "is one of"),
                ("a", {"connector": "B-RX2 gain=70"}, 400, "is one of"), ("old", {"connector": "x"}, 400, "is one of"),
                ("old", {"connector": "A-RX2"}, 409, "too old for that: it knows nothing of connectors")):
            with self.subTest(now=now, wanted=wanted), self.assertRaisesRegex(Refused, text) as caught:
                Control.words(wanted, state[now])
            self.assertEqual(caught.exception.code, code)

    def test_what_it_says(self):
        good = self.GOOD.encode() + b"\n"

        def patience(*answers):
            """Little for the one that never comes"""
            return mock.patch.multiple(radio_view, STATE_TIME=0.3 if answers[0] is None else LONG, CHANGE_TIME=0.3 if None in answers[1:] else LONG)

        for answers, text in (((good, b"error the radio does not like it\n"), "^the radio does not like it$"),
                              ((good, b""), "has ended before it answered"), ((good, b"ok mode"), "has ended before it answered"),
                              ((good, None), "has not answered for"), ((None,), "no program with a radio answers"),
                              ((b"",), "no program with a radio answers"), ((b"x" * 9999,), "no program with a radio answers"),
                              ((good, b"error\n"), "has refused it"), ((good, b"what?\n"), "has refused it")):
            with self.subTest(answers=answers), patience(*answers):
                control = self.control(*answers)
                with self.assertRaisesRegex(Refused, text) as caught:
                    control.change({"gain": 10})
                self.assertEqual((caught.exception.code, control.changing), (409, False))
        control = self.control(good, None)
        control.look()
        self.assertEqual((control.state.center, control.problem), (1582500000, None))
        with patience(None):
            control.look()
        self.assertIsNone(control.state)
        self.assertIn("no program with a radio answers", control.problem)

    @unittest.skipIf(os.geteuid() == 0, "root may do everything")
    def test_socket_of_another_user(self):
        control = self.control(None)
        os.chmod(control.path, 0)       # as if it belonged to somebody else
        control.look()
        self.assertIn("belongs to another user", control.problem)
        with self.assertRaisesRegex(Refused, "belongs to another user"):
            control.change({"gain": 10})


class Program(Folder):
    def start(self, *command) -> subprocess.Popen:
        program = subprocess.Popen([sys.executable, "-u", "-m", *map(str, command)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                   env=os.environ | {"OPENBLAS_NUM_THREADS": "1"}, cwd=Path(__file__).resolve().parents[1])
        self.addCleanup(program.communicate)
        self.addCleanup(program.kill)
        return program

    @staticmethod
    def port(program: subprocess.Popen) -> int:
        for line in program.stdout:
            if found := re.search(r"http://127\.0\.0\.1:(\d+)/", line):
                return int(found[1])
        raise AssertionError(program.stderr.read())

    def test_areas_of_memory(self):
        """Many threads, and only two areas that they get memory from"""
        code = """if True:
            import ctypes, sys, threading
            from dsp_coproc_python.radio_view_1_0 import keep_memory_together
            library, all_there = ctypes.CDLL(None), threading.Barrier(16)
            library.malloc.restype = library.fopen.restype = ctypes.c_void_p
            if not hasattr(library, "mallopt"):
                sys.exit(7)
            keep_memory_together()
            threads = [threading.Thread(target=lambda: (all_there.wait(), library.malloc(100000), all_there.wait())) for _ in range(16)]
            for thread in threads: thread.start()
            for thread in threads: thread.join()
            library.malloc_info(0, ctypes.c_void_p(library.fopen(b"/dev/stdout", b"w")))
            library.fflush(None)"""
        found = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=LONG)
        if found.returncode == 7:
            self.skipTest("this is not glibc")
        self.assertEqual(found.returncode, 0, found.stderr)
        self.assertIn(found.stdout.count("<heap nr="), (1, 2))

    def test_it_ends(self):
        radio = Radio(self.folder)
        self.addCleanup(radio.stop)
        for number in (signal.SIGTERM, signal.SIGINT):
            view = self.start("dsp_coproc_python.radio_view_1_0", "--listen", "127.0.0.1:0", "--memory", self.memory, "--rings", self.folder / "bands")
            port = self.port(view)
            page = Page(port)
            self.addCleanup(page.close)
            page.next("spectrum")
            self.assertEqual(os.getpriority(os.PRIO_PROCESS, view.pid), min(19, os.getpriority(os.PRIO_PROCESS, 0) + 10))
            second = self.start("dsp_coproc_python.radio_view_1_0", "--listen", f"127.0.0.1:{port}", "--memory", self.memory)
            _, problems = second.communicate(timeout=LONG)
            self.assertEqual(second.returncode, 1)
            self.assertIn("cannot listen", problems)
            view.send_signal(number)
            _, problems = view.communicate(timeout=LONG)
            self.assertEqual((view.returncode, problems), (0, ""))
            with self.assertRaises((EOFError, OSError)):
                page.next("nothing")

    def test_two_signals_at_once(self):
        """As with Ctrl+C on the demonstration. The second one may get to another thread while Python has not handled the first one"""
        views = [self.start("dsp_coproc_python.radio_view_1_0", "--listen", "127.0.0.1:0", "--memory", self.memory) for _ in range(8)]
        for view in views:
            self.port(view)
            view.send_signal(signal.SIGINT)
            view.send_signal(signal.SIGTERM)
        for view in views:
            _, problems = view.communicate(timeout=LONG)
            self.assertEqual((view.returncode, problems), (0, ""))

    def test_without_a_compiler(self):
        """It says so at once, and not when somebody opens the page"""
        for compiler in ("false", "/nothing/here"):
            with mock.patch.dict(os.environ, CC=compiler):
                view = self.start("dsp_coproc_python.radio_view_1_0", "--listen", "127.0.0.1:0", "--memory", self.memory)
            output, problems = view.communicate(timeout=LONG)
            self.assertEqual((view.returncode, output), (1, ""))
            self.assertRegex(problems, "^radio_view: cannot compile the code that reads the samples: .*\n$")

    def test_benchmark(self):
        """It needs nothing else, and says something about each channel"""
        program = self.start("dsp_coproc_python.radio_view_1_0", "--benchmark")
        output, problems = program.communicate(timeout=LONG)
        self.assertEqual((program.returncode, problems), (0, ""))
        for rate in (WIDE_RATE, *BAND_RATES):
            self.assertGreaterEqual(len(re.findall(rf"^ +{rate / 1e6:.2f} ", output, re.MULTILINE)), 5)

    def test_wrong_options(self):
        for listen in ("8080", "localhost:8080", "127.0.0.1", "127.0.0.1:x", "127.0.0.1:70000", "::1", ":8080"):
            with self.subTest(listen=listen), mock.patch("sys.stderr"), self.assertRaises(SystemExit) as caught:
                read_arguments(["--listen", listen, "--memory", "x"])
            self.assertEqual(caught.exception.code, 2)
        self.assertEqual(vars(read_arguments(["--listen", "[::1]:80", "--memory", "x"]))["address"], "::1")

    def test_demonstration(self):
        """It starts with one command, has something of everything, and leaves nothing behind"""
        demo = self.start("dsp_coproc_python.radio_view_demo_1_0", "--listen", "127.0.0.1:0", "--bytes", 1 << 25)
        port = self.port(demo)
        page = Page(port, "channel=0&bins=1024&rate=5")
        self.addCleanup(page.close)
        view, = Path(f"/proc/{demo.pid}/task/{demo.pid}/children").read_text().split()
        options = Path(f"/proc/{view}/cmdline").read_text().split("\0")
        folder = Path(options[options.index("--memory") + 1]).parent
        self.assertTrue(folder.exists())
        self.assertTrue(page.next("radio", true=lambda event: event["running"] and event["control"])["seconds"])
        spectrum = page.next("spectrum")
        self.assertGreater(levels(spectrum).max(), levels(spectrum)[512 - 400:512 + 400].min() + 8)
        self.assertLess(levels(spectrum)[[0, -1]].max(), levels(spectrum)[512] - 8)      # the shape of the filter
        # What the zoom is for: one carrier in the spectrum of the subchannel, and two in a part of it
        middle, distance = USUAL_BANDS[0] + PAIR[0] * 15.36e6, PAIR[1]

        def carriers(event: dict) -> list:
            found = levels(event)
            strong = (found[1:-1] > np.median(found) + 15) & (found[1:-1] >= found[:-2]) & (found[1:-1] > found[2:])
            places = event["center"] + ((np.flatnonzero(strong) + 1) / 1024 - 0.5) * event["rate"] - middle
            return places[np.abs(places) < max(2 * distance, event["rate"] / 1024)].tolist()
        self.assertEqual(len(carriers(spectrum)), 1)
        zoomed = Page(port, f"channel=0&bins=1024&rate=5&low={middle - 20e3:.0f}&high={middle + 20e3:.0f}")
        self.addCleanup(zoomed.close)
        for _ in range(2):
            low, high = carriers(zoomed.next("spectrum"))
            self.assertAlmostEqual(low, -distance / 2, delta=30)
            self.assertAlmostEqual(high, distance / 2, delta=30)
        self.assertEqual(page.next("radio")["connector"]["connected"]["A-RX2"], {"name": "GNSS", "gain": 40})
        event = page.next("gps", true=lambda event: event["position"] and event["satellites"] and event["oscillator"])
        self.assertAlmostEqual(event["position"]["latitude"], 48.1173, delta=1e-3)
        self.assertEqual({satellite["system"] for satellite in event["satellites"]}, {"GPS", "GLONASS", "Galileo", "BeiDou", "QZSS", "SBAS"})
        demo.send_signal(signal.SIGTERM)
        _, problems = demo.communicate(timeout=LONG)
        self.assertEqual((demo.returncode, problems), (0, ""))
        self.assertFalse(folder.exists())
        self.assertFalse(Path(f"/proc/{view}").exists())


if __name__ == "__main__":
    unittest.main()
