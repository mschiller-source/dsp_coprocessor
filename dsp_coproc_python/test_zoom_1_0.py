# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The filters of the zoom: that the shown part is the wanted one, and that nothing else is in it. test_radio_view_1_0.py has the zoom of the server"""
import functools
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

from dsp_coproc_python import zoom_1_0 as zoom
from dsp_coproc_python.c_library_1_0 import SOFTWARE
from dsp_coproc_python.radio_view_1_0 import BAND_RATES, BINS, WIDE_RATE, WINDOW
from dsp_coproc_python.zoom_1_0 import QUIET, WIDER, Filter, Layout, Stage, folded, plan

RATES = (WIDE_RATE, *BAND_RATES)
ZOOMS = (1.5, 2.6, 3, 5, 10, 30, 100, 300, 1000)


@functools.lru_cache(maxsize=8)
def window(points: int) -> np.ndarray:
    n = 2 * np.pi * np.arange(points) / points
    values = sum(factor * np.cos(k * n) for k, factor in enumerate(WINDOW))
    return (values / values.sum() / 32768).astype(np.float32)


def power(layout: Layout, samples: np.ndarray) -> np.ndarray:
    """Of the shown bins, from the lowest up, 1 for a carrier of full scale. One transform"""
    if layout.stages:
        points = np.empty((1, layout.points), np.complex64)
        Filter(layout).pieces(samples, np.zeros(1, np.int64), points)
    else:
        points = samples[:2 * layout.points].astype(np.float32).view(np.complex64)[None]
    result = np.fft.fft(points * window(layout.points), axis=1)[0, layout.order()]
    return np.fft.fftshift((np.square(result.real) + np.square(result.imag)) * layout.correction())


def decibel(value) -> np.ndarray:
    return 10 * np.log10(np.asarray(value) + 1e-20)


def carrier(layout: Layout, place: float, size: float = 32767.0) -> np.ndarray:
    """place: in bins from the middle of what is shown"""
    turns = (layout.shift + place) / layout.span * np.arange(layout.samples)
    return size * np.exp(2j * np.pi * (turns % 1))


def words(samples: np.ndarray, bits: int = 16, noise: float = 0.0, random=None) -> np.ndarray:
    """int16, I and Q in turns. noise: in steps of a radio with so many bits"""
    values, step = np.stack([samples.real, samples.imag], axis=1).reshape(-1), 1 << 16 - bits
    if noise:
        values = values + random.normal(0, noise * step, len(values))
    return (np.clip(np.rint(values / step), -32768 // step, 32767 // step) * step).astype(np.int16)


def some_layouts(bins: int = 256) -> list:
    """Of all kinds: in the middle of the channel, beside it, and at both ends"""
    return [plan(bins, 1.0, max(-0.5, middle - 0.5 / factor), min(0.5, middle + 0.5 / factor), 1 << 21)
            for factor, middle in zip(ZOOMS, (-0.1, 0.0, -0.3, 0.1371, 0.45, -0.4833333, 0.137, 0.0, -0.31))]


class Layouts(unittest.TestCase):
    def check(self, bins: int, rate: float, low: float, high: float, longest: float) -> Layout:
        layout = plan(bins, rate, low, high, longest)
        bin_width, wanted = rate / layout.span, high - low
        middle, width = layout.shift * bin_width, bins * bin_width
        self.assertEqual(len(set(layout.order())), bins)
        self.assertGreaterEqual(middle - width / 2, -rate / 2 * (1 + 1e-12))
        self.assertLessEqual(middle + width / 2, rate / 2 * (1 + 1e-12))
        if (bins - 1) * rate / wanted <= zoom.narrowest_span(longest):
            self.assertLessEqual(middle - width / 2, low + 1e-6 * bin_width)
            self.assertGreaterEqual(middle + width / 2, high - 1e-6 * bin_width)
            self.assertLessEqual(width, WIDER * wanted * bins / (bins - 1) * 1.0001)
        else:   # as narrow as it can be, around the same middle
            narrowest = bins * rate / zoom.narrowest_span(longest)
            self.assertGreaterEqual(width, min(rate, narrowest))
            self.assertLessEqual(width, min(rate, WIDER * narrowest * bins / (bins - 1)) * 1.0001)
            if width < rate / 2:
                self.assertAlmostEqual(middle, max(width / 2 - rate / 2, min(rate / 2 - width / 2, (low + high) / 2)), delta=bin_width)
        self.assertLessEqual(layout.samples, max(longest, bins))
        for stage in layout.stages:
            self.assertGreaterEqual(folded(*stage), QUIET)
        self.assertLess(decibel(layout.correction()).max(), 26)
        return layout

    def test_ranges(self):
        random = np.random.default_rng(1)
        for bins in BINS:
            for rate in RATES:
                for factor in np.exp(random.uniform(0, np.log(rate / 200), 25)):     # beyond the narrowest one too
                    width = rate / factor
                    low = random.uniform(-rate / 2, rate / 2 - width)
                    with self.subTest(bins=bins, rate=rate, low=low, width=width):
                        self.check(bins, rate, low, low + width, random.choice([rate / 2, rate / 10, 1 << 17]))

    def test_ends_of_the_channel(self):
        for bins in BINS:
            for factor in ZOOMS:
                for low, high in ((-0.5, -0.5 + 1 / factor), (0.5 - 1 / factor, 0.5)):
                    with self.subTest(bins=bins, low=low, high=high):
                        self.check(bins, 1.0, low, high, 1 << 24)
        for low, high in ((-0.5, 0.5), (-0.499, 0.499)):
            self.assertEqual(self.check(256, 1.0, low, high, 1 << 24), Layout(256, 256, (), 0))
        # No room for a zoom
        self.assertEqual(plan(256, 1.0, 0.1, 0.101, 200), Layout(256, 256, (), 0))
        self.assertGreater(self.check(256, 1.0, 0.1, 0.1 + 1e-9, 1000).span, 800)

    def test_the_narrowest(self):
        """There is always a way to it, whatever the ring holds and the processor can do. With 256 bins and all of 0.5 s it is the longest one"""
        for bins in BINS:
            for longest in np.exp(np.linspace(np.log(1.1 * bins), np.log(WIDE_RATE / 2), 40)):
                with self.subTest(bins=bins, longest=longest):
                    self.check(bins, WIDE_RATE, 1e6, 1e6 + 1, longest)

    def test_averages(self):
        """Enough of them, and not one too many, although the search begins with what was enough for a narrower part"""
        for decimation in (2, 3, 4, 5, 8, 20, 64):
            for width in (0.01, 0.11, 0.5, 0.74, 0.9):
                with self.subTest(decimation=decimation, width=width):
                    count = zoom.averages(decimation, width)
                    self.assertGreaterEqual(folded(decimation, count, width), QUIET)
                    if count > 2 and decimation in (2, 3, 4, 8):
                        self.assertLess(folded(decimation, count - 1, width), QUIET)


class Samples(unittest.TestCase):
    """The C code against the same with double precision"""

    def reference(self, layout: Layout, samples: np.ndarray) -> np.ndarray:
        values, coefficients = samples[0::2] + 1j * samples[1::2], layout.coefficients().astype(float)
        for stage in layout.stages:
            taps = coefficients[:stage.taps] + 1j * coefficients[stage.taps:2 * stage.taps]
            coefficients = coefficients[2 * stage.taps:]
            values = np.convolve(values, taps[::-1], "valid")[::stage.decimation]
        return values

    def setUp(self):
        self.random = np.random.default_rng(2)
        self.layouts = [layout for layout in some_layouts() if 0 < layout.samples < 100000 and layout.stages]
        self.assertGreaterEqual(len({len(layout.stages) for layout in self.layouts}), 3)

    def noise(self, count: int) -> np.ndarray:
        return self.random.integers(-32768, 32768, 2 * count).astype(np.int16)

    def test_parts_of_any_size(self):
        """Over the end of the ring too"""
        for layout in self.layouts:
            with self.subTest(layout=layout):
                ring = self.noise(2 * layout.samples + 77)
                size, first = len(ring) // 2, 5 * (len(ring) // 2) - layout.samples
                expected = self.reference(layout, np.roll(ring, 2 * layout.samples))
                stages, found, done = Filter(layout), [], 0
                while done < size:
                    count = min(size - done, int(np.exp(self.random.uniform(0, np.log(size)))))
                    room = np.full(count // layout.decimation + 2, 9e9, np.complex64)
                    points = stages.take(ring, first + done, count, room[:-1])
                    self.assertEqual(room[-1], np.complex64(9e9))
                    found.append(room[:points])
                    done += count
                    self.assertEqual(sum(map(len, found)), stages.library.zoom_points(stages.zoom, done))
                found = np.concatenate(found)
                self.assertEqual(len(found), len(expected))
                self.assertLess(np.abs(found - expected).max(), 3e-6 * 32768)

    def test_pieces(self):
        """Each one is as if there was nothing before it, and has exactly what a transform needs"""
        for layout in self.layouts:
            with self.subTest(layout=layout):
                ring = self.noise(3 * layout.samples)
                firsts, points = np.array([7, 2 * layout.samples + 5, 10 ** 12]), np.empty((3, layout.points), np.complex64)
                Filter(layout).pieces(ring, firsts, points)
                for first, row in zip(firsts.tolist(), points):
                    piece = np.roll(ring, -2 * (first % (len(ring) // 2)))[:2 * layout.samples]
                    self.assertLess(np.abs(row - self.reference(layout, piece)).max(), 3e-6 * 32768)
                self.assertEqual(len(self.reference(layout, ring[:2 * layout.samples - 2])), layout.points - 1)

    def test_to_begin_again(self):
        layout = self.layouts[-1]
        ring, stages = self.noise(layout.samples), Filter(layout)
        first, second = np.zeros((2, layout.samples // layout.decimation + 1), np.complex64)
        stages.take(ring, 0, layout.samples // 2, second)
        stages.begin()
        self.assertEqual(stages.take(ring, 0, layout.samples, first), layout.points)
        self.assertEqual(Filter(layout).take(ring, 0, layout.samples, second), layout.points)
        self.assertTrue(np.array_equal(first[:layout.points], second[:layout.points]))

    def test_wrong_use(self):
        layout = self.layouts[0]
        stages, ring = Filter(layout), self.noise(layout.samples)
        with self.assertRaises(ValueError):
            stages.take(ring, 0, layout.samples, np.empty(layout.samples // layout.decimation, np.complex64))
        for room in (np.empty((2, layout.points), np.complex64), np.empty((1, layout.points), complex), np.empty((1, 2 * layout.points), np.complex64)[:, ::2]):
            with self.assertRaises(ValueError):
                stages.pieces(ring, np.zeros(1, np.int64), room)
        for wrong in ((Stage(1, 4, 0.1),), (Stage(2, 9, 0.7),) * 9):
            with self.assertRaises(OSError):
                Filter(Layout(256, 512, wrong, 0))


class Quality(unittest.TestCase):
    def test_carriers(self):
        """Where they are and as strong as they are, up to both ends, and nothing elsewhere: no line of an oscillator"""
        for layout in some_layouts():
            for place in (-128, -127, -70, 0, 1, 99, 127):
                with self.subTest(layout=layout, place=place):
                    found = decibel(power(layout, words(carrier(layout, place))))
                    self.assertEqual(found.argmax(), 128 + place)
                    self.assertAlmostEqual(found.max(), 0, delta=0.02)
                    away = np.abs((np.arange(256) - 128 - place + layout.points // 2) % layout.points - layout.points // 2) >= 5
                    self.assertLess(found[away].max(), -95)

    def test_between_two_bins(self):
        for layout in some_layouts():
            found = decibel(power(layout, words(carrier(layout, 40.5))))
            self.assertAlmostEqual(found[168], -0.83, delta=0.2)
            self.assertAlmostEqual(found[169], -0.83, delta=0.2)
            self.assertLess(np.delete(found, range(163, 175)).max(), -90)

    def outside(self, layout: Layout) -> list:
        """Places from which a carrier could fold into the shown part: all near it, and those that come to every part of it from the multiples of all rates"""
        places, rate = [128 + 5, -128 - 6, 128 + 30.4, layout.points / 2, -layout.points / 2 + 0.5], layout.points
        for stage in reversed(layout.stages):
            places += [n * rate + offset for n in {1, -1, 2, -2, stage.decimation // 2, stage.decimation - 1} for offset in (-128, -55.5, 3, 127)]
            rate *= stage.decimation
        # In a channel there are only `span` of them. What is near is outside, but its foot is not
        places = [(place + layout.span / 2) % layout.span - layout.span / 2 for place in places]
        return [place for place in places if not -128 - 5 < place < 128 + 4]

    def test_what_folds(self):
        """Carriers of full scale outside of the shown part"""
        for layout in some_layouts():
            for place in self.outside(layout):
                with self.subTest(layout=layout, place=place):
                    found = decibel(power(layout, words(carrier(layout, place))))
                    near = np.abs((np.arange(256) - 128 - place + layout.span / 2) % layout.span - layout.span / 2) < 6
                    self.assertLess(found[~near].max(), -QUIET + 1)

    def test_with_8_bits(self):
        """The same with the samples of a radio, that has noise of its own: a strong carrier outside changes nothing inside"""
        random = np.random.default_rng(3)
        for layout in some_layouts():
            with self.subTest(layout=layout):
                places = [place for place in self.outside(layout) if min(abs(place + 128), abs(place - 128)) > 8]
                quiet = np.array([power(layout, words(np.zeros(layout.samples), 8, 0.7, random)) for _ in range(24)])
                loud = np.array([power(layout, words(carrier(layout, place, 28000), 8, 0.7, random)) for place in (places * 24)[::len(places) // 12 or 1][:24]])
                # 256 values of noise are up to 7.5 dB above their mean, and hardly ever 13 dB
                self.assertLess(decibel(loud.max()), decibel(quiet.mean()) + 14)
                self.assertAlmostEqual(decibel(loud.mean()), decibel(quiet.mean()), delta=0.7)

    def test_flat(self):
        """Noise has the same level in all bins, and it is the right one"""
        random, size, transforms = np.random.default_rng(4), 3000.0, 600
        for layout in some_layouts():
            if layout.samples > 20000:
                continue
            with self.subTest(layout=layout):
                samples, points = words(random.normal(0, size, 2 * 40 * layout.samples).view(complex)), np.empty((40, layout.points), np.complex64)
                stages, total, order = Filter(layout) if layout.stages else None, np.zeros(256), layout.order()
                for _ in range(transforms // 40):
                    # Other places each time are enough for other noise, and much faster than to make it
                    firsts = random.integers(0, 40 * layout.samples, 40)
                    if stages:
                        stages.pieces(samples, firsts, points)
                    else:
                        places = (2 * firsts[:, None] + np.arange(2 * layout.points)) % len(samples)
                        points = samples[places].astype(np.float32).view(np.complex64)
                    total += np.square(np.abs(np.fft.fft(points * window(layout.points), axis=1)[:, order])).sum(axis=0) * layout.correction()
                found = np.fft.fftshift(total).reshape(8, 32).mean(axis=1) / transforms
                # The mean of so many values, of which about 40 pieces are independent, is right to 0.1 dB
                expected = 2 * (size / 32768) ** 2 * 2.0044 / layout.span
                self.assertLess(np.abs(decibel(found / expected)).max(), 0.45)

    def test_response(self):
        """The filters are what the correction says, to 0.01 dB at every place"""
        for layout in some_layouts():
            if not layout.stages:
                self.assertTrue(np.all(layout.correction() == 1))
                continue
            coefficients, left = layout.coefficients().astype(float), layout.span
            places = np.arange(-128, 128)
            gain = np.ones(256, complex)
            for stage in layout.stages:
                taps = coefficients[:stage.taps] + 1j * coefficients[stage.taps:2 * stage.taps]
                coefficients = coefficients[2 * stage.taps:]
                gain *= np.exp(2j * np.pi * np.outer((layout.shift + places) / left % 1, np.arange(stage.taps))) @ taps
                left //= stage.decimation
            self.assertLess(np.abs(decibel(np.abs(gain) ** 2 * np.fft.fftshift(layout.correction()))).max(), 0.01)


class Compilers(unittest.TestCase):
    def test_no_wrong_access(self):
        """All that uses the C code once more, with checks for each access to memory and for what C does not define"""
        compiler = shlex.split(os.environ.get("CC", "cc"))
        library = subprocess.run([*compiler, "-print-file-name=libasan.so"], capture_output=True, text=True).stdout.strip()
        if not os.path.isabs(library):
            self.skipTest("this compiler has no address sanitizer")
        code = ("import unittest; from dsp_coproc_python import zoom_1_0; "
                "zoom_1_0.FAST += ('-g', '-fsanitize=address,undefined', '-fno-sanitize-recover=all'); "
                "unittest.main('dsp_coproc_python.test_zoom_1_0', argv=['x', 'Samples', 'Quality.test_between_two_bins'])")
        result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=Path(__file__).resolve().parents[1],
                                env=os.environ | {"LD_PRELOAD": library, "ASAN_OPTIONS": "detect_leaks=0", "OPENBLAS_NUM_THREADS": "1"})
        self.assertEqual(result.returncode, 0, result.stderr[-3000:])
        self.assertIn("Ran 5 tests", result.stderr)

    def test_for_the_boards(self):
        """Only that it compiles there, without a warning"""
        compiler = shutil.which("aarch64-linux-gnu-gcc")
        if not compiler:
            self.skipTest("there is no compiler for aarch64")
        with tempfile.TemporaryDirectory() as folder:
            for tuned in ("cortex-a53", "cortex-a72"):
                subprocess.run([compiler, *zoom.FAST, f"-mtune={tuned}", "-o", f"{folder}/zoom.so", str(SOFTWARE / zoom.SOURCE)], check=True)


if __name__ == "__main__":
    unittest.main()
