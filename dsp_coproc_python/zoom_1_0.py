# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The spectrum of a part of a channel, with a finer resolution: for the zoom of radio_view_1_0. See docs/radio_view.md

    layout = plan(1024, 61.44e6, -1e6, 1e6, 30_000_000)
    points = Filter(layout).pieces(samples, capacity, firsts)
    spectrum = np.fft.fft(points * window)[:, layout.bins_of_fft()] ...

A long transform of all samples would do the same, but would take most of the time for frequencies that nobody wants to see. So the wanted part is filtered,
only every so many samples of it is kept, and the transform is a short one. software/sample_ring/zoom_1_0.c does the first two.
"""
import ctypes
import functools
import math
import time
from typing import NamedTuple

import numpy as np

from dsp_coproc_python.c_library_1_0 import OPTIONS, compiled

SOURCE = "sample_ring/zoom_1_0.c"
# Here it is speed that counts, and no two processors have to get the same last bit
FAST = tuple(option for option in OPTIONS if not option.startswith(("-O", "-ffp-contract"))) + ("-O3", "-ffp-contract=fast")
QUIET = 90.0                               # dB: so much weaker is at least what folds into the shown part
LANES = 4                                  # the number of coefficients of a filter is a multiple of this
WIDER = 1.1                                # the shown part is at most so much wider than the wanted one
LARGEST = 64                               # decimation of one stage. The first stage has to fit into a small cache, with some thousand samples
SMALL = (1, 2, 3, 4, 5, 6, 8, 12, 16, 24, 40)  # decimations of the other stages. All together have to reach 0.5 s of the full radio with 256 bins: 85000
# So many times longer than the shown part is a transform behind filters, at least. These are at most 25 dB weaker at the ends of this part than in its middle
# then. With less, much of what the window of the transform leaves elsewhere would be lifted there
SLOPE = 1.34
# How long things take, in complex coefficients for one sample. The transform is that of numpy: 25 on a PC, and more on a small processor
LOAD, TRANSFORM = 2.0, 60.0


def zeros(count: int, width: float) -> np.ndarray:
    """Where a filter lets nothing through, around each multiple of its low rate and in units of it, if `width` of this rate is wanted: spread like those of a
    Chebyshev polynomial, so that all of what folds into the wanted part is equally weak"""
    return width / 2 * np.cos(np.pi * (2 * np.arange(count) + 1) / (2 * count))


def response(frequency: np.ndarray, decimation: int, count: int, width: float) -> np.ndarray:
    """Of such a filter, 1 at 0. frequency: in units of its low rate, up to 0.5"""
    def gain(value) -> np.ndarray:
        distance = np.asarray(value, float)[..., None] - zeros(count, width)
        return np.prod(np.sinc(distance) / np.sinc(distance / decimation), axis=-1)
    return gain(frequency) / gain(0.0)


def folded(decimation: int, count: int, width: float) -> float:
    """dB: how much weaker the strongest of what folds into the wanted part is than what belongs there"""
    place = np.linspace(-width / 2, width / 2, 101)[:, None, None]
    # The multiples of the low rate that are next to 0 are the worst ones, on both sides
    others = np.unique([n for n in (1, 2, decimation - 2, decimation - 1) if 0 < n < decimation])[None, :, None]
    distance = place - zeros(count, width)
    ratio = np.sin(np.pi * distance / decimation) / np.sin(np.pi * (distance + others) / decimation)
    return -20 * math.log10(np.abs(ratio.prod(axis=-1)).max())


@functools.lru_cache(maxsize=None)
def _averages(kind: int, step: int) -> int:
    # A wider part never needs fewer. To begin with those of the one before saves most of the time, which counts on a small processor
    return next(count for count in range(_averages(kind, step - 1) if step > 1 else 2, 99) if folded(kind, count, step / 100) >= QUIET)


def averages(decimation: int, width: float) -> int:
    """How many moving averages, one after the other, are enough. A filter of n of them has n times as many coefficients as its decimation"""
    # A larger decimation never needs more of them than a smaller one, so a few are enough to know
    return _averages(decimation if decimation < 4 else 8 if decimation >= 8 else 4, math.ceil(100 * width))


def prepare() -> None:
    """What takes long, but only once. Better at the start of a program than when somebody wants to see something. As compiled(), if that does not work"""
    compiled(SOURCE, options=FAST)
    for decimation in (2, 3, 4, 8):
        averages(decimation, 1 / SLOPE)


class Stage(NamedTuple):
    decimation: int
    count: int                             # of its moving averages
    width: float                           # of the wanted part, in units of its low rate

    @property
    def taps(self) -> int:
        return math.ceil((self.count * (self.decimation - 1) + 1) / LANES) * LANES


class Layout(NamedTuple):
    """How a part of the spectrum is made: each stage in turn, then a transform of `points`, of which `bins` in the middle are shown"""
    bins: int
    points: int
    stages: tuple
    shift: int                             # bins from the middle of the channel to that of the shown part

    @property
    def decimation(self) -> int:
        return math.prod(stage.decimation for stage in self.stages)

    @property
    def span(self) -> int:
        """Samples in one transform. The rate divided by this is the distance of two bins"""
        return self.points * self.decimation

    @property
    def samples(self) -> int:
        """That one transform needs, with those that the filters look ahead"""
        return self.samples_for(self.points)

    def samples_for(self, points: int) -> int:
        """That go into the filters until so many points have come out"""
        for stage in reversed(self.stages):
            points = (points - 1) * stage.decimation + stage.taps
        return points

    @property
    def delay(self) -> float:
        """The first point that comes out belongs to the time of this sample, which is in the middle of what the filters have looked at"""
        found, distance = 0.0, 1
        for stage in self.stages:
            found, distance = found + distance * stage.count * (stage.decimation - 1) / 2, distance * stage.decimation
        return found

    def order(self) -> np.ndarray:
        """Which results of the transform are shown, in the order that a transform of them alone would have: first 0 Hz, then up, then from the lowest up"""
        offset = np.arange(self.bins)
        return (np.where(offset < self.bins // 2, offset, offset - self.bins) + self.shift) % self.points

    def correction(self) -> np.ndarray:
        """What the power of each of them has to be multiplied with, because the filters are not flat"""
        offset, part = np.fft.fftfreq(self.bins, 1 / self.bins), self.points
        gain = np.ones(self.bins)
        for stage in reversed(self.stages):
            gain *= response(offset / part, *stage)
            part *= stage.decimation
        return gain ** -2

    def coefficients(self) -> np.ndarray:
        """For zoom_create(). Each filter is moved to where the wanted part is at its input"""
        parts, left = [], self.span
        for stage in self.stages:
            taps = np.ones(1, complex)
            for zero in zeros(stage.count, stage.width):
                taps = np.convolve(taps, np.exp(2j * np.pi * zero * (np.arange(stage.decimation) - (stage.decimation - 1) / 2) / stage.decimation))
            taps = np.append(taps.real / taps.real.sum(), np.zeros(stage.taps - len(taps)))
            # With whole numbers, so that not even a large shift has an error
            taps = taps * np.exp(-2j * np.pi * (self.shift * np.arange(len(taps)) % left) / left)
            parts += [taps.real, taps.imag]
            left //= stage.decimation
        return np.concatenate(parts).astype(np.float32)


@functools.lru_cache(maxsize=None)
def _lengths(bins: int) -> tuple:
    """Of transforms that are quick, for so many bins: even numbers without large factors. If they were closer to each other, a plan would take much longer, and
    the filters would have the same work"""
    def smooth(number: int) -> bool:
        for factor in (2, 3, 5, 7):
            while number % factor == 0:
                number //= factor
        return number == 1
    found = [bins]
    for number in range(bins, 3 * bins + 1, 2):
        if smooth(number) and number >= 1.03 * found[-1]:
            found.append(number)
    return tuple(found)


def _ways(decimation: int) -> list:
    """To reach such a decimation, or a little less, with up to three stages"""
    if decimation == 1:
        return [()]
    small = [n for n in SMALL if n <= decimation]
    # It never is less work if the third one is larger than the second
    ways = [(decimation // (middle * last), middle, last) for last in small for middle in small
            if middle >= last and 2 <= decimation // (middle * last) <= LARGEST]
    return [tuple(n for n in way if n > 1) for way in ways]


def _work(points: int, bins: int, way: tuple) -> float:
    """For each sample that comes in"""
    share = 1 / math.prod(way)
    total, rate = LOAD + share * TRANSFORM, points
    for n in reversed(way):
        total += share * (n * averages(n, bins / rate) + LOAD)
        share, rate = share * n, rate * n
    return total


@functools.lru_cache(maxsize=64)
def _best(bins: int, least: int, most: int) -> tuple:
    """(points, stages) with the least work, for a span from least to most"""
    found = []
    for points in _lengths(bins):
        if points <= most and (most < 2 * points or SLOPE * bins <= points <= 2 * bins):
            # A part that is wider than wanted has to be a good deal less work
            found += [(_work(points, bins, way) * (most / span) ** 2, points, way) for way in _ways(most // points)
                      for span in (points * math.prod(way),) if span >= least]
    _, points, way = min(found)
    return points, _stages(points, bins, way)


def _stages(points: int, bins: int, way: tuple) -> tuple:
    stages, rate = [], points
    for n in reversed(way):
        stages.append(Stage(n, averages(n, bins / rate), bins / rate))
        rate *= n
    return tuple(reversed(stages))


@functools.lru_cache(maxsize=64)
def stages_for(points: int, bins: int, decimation: int) -> tuple:
    """With the least work, for exactly this decimation, if there is a way to it. All powers of 2 up to 16384 have one"""
    return _stages(points, bins, min((way for way in _ways(decimation) if math.prod(way) == decimation), key=lambda way: _work(points, bins, way)))


def plan(bins: int, rate: float, low: float, high: float, longest: float) -> Layout:
    """For what is from low to high, in Hz from the middle of the channel. longest: samples that one transform may take. If that is too few for this part, the
    layout is for the narrowest one that is possible, with the same middle. The part never goes beyond the ends of the channel"""
    # One bin more than wanted, because the middle has to be on a bin
    most = max(bins, int(min((bins - 1) * rate / (high - low), narrowest_span(longest))))
    points, stages = _best(bins, math.ceil(most / WIDER), most)
    span = points * math.prod(stage.decimation for stage in stages)
    room = (span - bins) // 2
    return Layout(bins, points, stages, max(-room, min(room, round((low + high) / 2 * span / rate))))


def narrowest_span(longest: float) -> float:
    """Of a transform and its filters together, the part of the transform. The filters look at most so far ahead"""
    return longest / 1.05


# ------------------------------------------------------------------ the filter -------------------------------------------------------------------

@functools.cache
def _library() -> ctypes.CDLL:
    library = ctypes.CDLL(str(compiled(SOURCE, options=FAST)), use_errno=True)
    pointer, number, size = ctypes.c_void_p, ctypes.c_uint64, ctypes.c_size_t
    for name, result, arguments in (
            ("zoom_create", pointer, (ctypes.c_uint32, pointer, pointer, pointer)),
            ("zoom_free", None, (pointer,)),
            ("zoom_begin", None, (pointer,)),
            ("zoom_points", number, (pointer, number)),
            ("zoom_take", size, (pointer, pointer, number, number, number, pointer)),
            ("zoom_take_pieces", None, (pointer, pointer, number, pointer, size, number, pointer))):
        function = getattr(library, name)
        function.restype, function.argtypes = result, arguments
    return library


class Filter:
    """The stages of a layout, in C. Python goes on with other threads while it runs"""
    zoom = None

    def __init__(self, layout: Layout):
        self.layout, self.library = layout, _library()
        decimations, taps = (np.array(values, np.uint32) for values in zip(*((stage.decimation, stage.taps) for stage in layout.stages)))
        coefficients = layout.coefficients()
        self.zoom = self.library.zoom_create(len(layout.stages), decimations.ctypes.data, taps.ctypes.data, coefficients.ctypes.data)
        if not self.zoom:
            raise OSError(ctypes.get_errno(), "the filters for the zoom")

    def __del__(self):
        if self.zoom:
            self.library.zoom_free(self.zoom)

    def begin(self) -> None:
        """What comes next does not follow the samples before"""
        self.library.zoom_begin(self.zoom)

    def take(self, samples: np.ndarray, first: int, count: int, out: np.ndarray) -> int:
        """samples: a ring, int16. The next samples of it, from number `first` on. How many points are in `out` then, which is complex64"""
        if len(out) < count // self.layout.decimation + 1:
            raise ValueError("there is not enough room for the points")
        return self.library.zoom_take(self.zoom, samples.ctypes.data, len(samples) // 2, first, count, out.ctypes.data)

    def pieces(self, samples: np.ndarray, firsts: np.ndarray, out: np.ndarray) -> None:
        """A transform's worth of samples from each of these places on, into the rows of `out`"""
        if out.shape != (len(firsts), self.layout.points) or out.dtype != np.complex64 or not out.flags.c_contiguous:
            raise ValueError("this is no room for the points")
        firsts = np.ascontiguousarray(firsts, np.uint64)
        self.library.zoom_take_pieces(self.zoom, samples.ctypes.data, len(samples) // 2, firsts.ctypes.data, len(firsts), self.layout.samples, out.ctypes.data)


# ----------------------------------------------------------------- the benchmark -----------------------------------------------------------------

def benchmark(rates: tuple, share: float, bins: int = 1024) -> None:
    """Prints what a zoom takes of one core, with samples that are in memory and not in a cache, as in a ring"""
    count = 1 << 24                        # samples, 64 MB
    # As those of a radio with 8 bits
    samples = np.tile((np.random.default_rng(1).normal(0, 8, 1 << 17).round().clip(-128, 127) * 256).astype(np.int16), 2 * count >> 17)
    print(f"{bins} bins, one thread\n"
          "filter, all: ns for each sample that comes in, for the filters alone and with the transform\n"
          "ms:          for one transform with its filters\n"
          "core:        part of one core, if the filters take all samples of the channel\n"
          f"update:      seconds from one to the next, if one page may take {100 * share:.0f} % of a core, and wants 10 a second\n\n"
          "     MSPS    zoom  Hz a bin  stages       filter     all        ms    core  update")
    for rate in rates:
        for zoom in (2, 3, 10, 100, 1000, 10000):
            layout = plan(bins, rate, -rate / zoom / 2, rate / zoom / 2, min(rate / 2, count))
            rows = max(1, min(32768 // layout.points, (1 << 20) // layout.samples))
            firsts, points, window = np.arange(rows) * layout.samples, np.empty((rows, layout.points), np.complex64), np.ones(layout.points, np.float32)
            stages, order, correction = Filter(layout) if layout.stages else None, layout.order(), layout.correction().astype(np.float32)
            filtering, everything, begin, tries = math.inf, math.inf, time.monotonic(), 0
            while tries < 3 or time.monotonic() - begin < 0.05:
                start, tries = time.thread_time(), tries + 1
                if stages:
                    stages.pieces(samples, firsts, points)
                else:
                    points.view(np.float32)[:] = samples[:2 * rows * layout.samples].reshape(rows, -1)
                filtered = time.thread_time()
                result = np.fft.fft(points * window, axis=1)[:, order]
                power = (np.square(result.real) + np.square(result.imag)) * correction
                np.maximum(power.max(axis=0), power.sum(axis=0))
                filtering, everything = min(filtering, filtered - start), min(everything, time.thread_time() - start)
            for_one, for_sample = everything / rows, filtering / rows / layout.samples
            core, ways = for_sample * rate, "+".join(str(stage.decimation) for stage in layout.stages) or "none"
            update = 0.1 if core < share else max(0.1, for_one / share)
            print(f"{rate / 1e6:9.2f} {layout.span / bins:7.0f} {rate / layout.span:9.1f}  {ways:10} {for_sample * 1e9:8.2f}"
                  f" {for_one / layout.samples * 1e9:7.2f} {for_one * 1e3:9.3f} {core:7.3f} {update:7.2f}", flush=True)
