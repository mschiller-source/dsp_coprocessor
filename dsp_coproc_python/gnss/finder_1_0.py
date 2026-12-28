# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Looks for satellites in the newest samples, for the live receiver: at once, or in a process of its own while the receiver goes on

A search at the full rate of a band would take several times as long, and finds hardly more. So the carrier of the satellite is moved to 0 first,
and the means of some samples in a row make a lower rate, which is still enough for the code.
"""
import multiprocessing
import os
from concurrent.futures import ProcessPoolExecutor
from signal import SIG_IGN, SIGINT, SIGTERM
from signal import signal as on_signal
from typing import Optional

import numpy as np

from dsp_coproc_python.gnss.ring_samples_1_0 import RingSamples
from dsp_coproc_python.gnss.samples_1_0 import Samples, Source, turned
from dsp_coproc_python.gnss.search_1_0 import Search
from dsp_coproc_python.gnss.signals_1_0 import Signal
from dsp_coproc_python.sample_ring_1_0 import SamplesOverwritten

SECONDS = 0.3  # of samples for a search: with them the frequency is right to some Hz


def length(source: Source, signal: Signal) -> int:
    """Samples that a search needs"""
    return round(max(SECONDS, signal.search + 2 * signal.period) * source.rate)


def together(source: Source, signal: Signal) -> int:
    """How many samples make one: as many as leave the main part of the spectrum, and a whole number of them in a period of the code"""
    period, needed = round(source.rate * signal.period), 2 * signal.chip_rate * (2 if signal.boc else 1)
    return max(count for count in range(1, max(2, int(source.rate / needed) + 1)) if period % count == 0)


def slower(values: np.ndarray, source: Source, signal: Signal, prn: int) -> Samples:
    """Sample n of the result belongs to the middle of the samples from n * together() on"""
    count, carrier = together(source, signal), signal.carrier_of(prn)
    if carrier != source.center:
        values = values * turned((carrier - source.center) / source.rate, 0.0, len(values))
    return Samples(values[:len(values) // count * count].reshape(-1, count).mean(axis=1), source.rate / count, carrier)


def search(source: Source, signal: Signal, windows: dict, first: int) -> list:
    """windows: PRN -> (expected Doppler shift, how far to each side). Returns (signal, PRN, Found or None, the sample to which it belongs)"""
    values = source.read(first, length(source, signal)).copy()
    if isinstance(source, RingSamples):
        source.check(first)
    results, prepared = [], {}
    for prn, window in windows.items():
        carrier = signal.carrier_of(prn)
        if carrier not in prepared:
            prepared = {carrier: Search(slower(values, source, signal, prn), signal, signal.search)}
        results.append((signal, prn, prepared[carrier].find(prn, *window), first + (together(source, signal) - 1) / 2))
    return results


class Finder:
    """At once, while the receiver waits. For recordings and simulations"""

    def __init__(self, sources: dict):
        """sources: Signal -> Source"""
        self.sources, self.done = sources, []
        self.late = 0  # searches whose samples were written over before they could be read

    @property
    def busy(self) -> bool:
        return False

    def look(self, signal: Signal, windows: dict, first: int) -> None:
        try:
            self.done += search(self.sources[signal], signal, windows, first)
        except SamplesOverwritten:
            self.late += 1

    def results(self) -> list:
        """What was found since the last time, and what was not"""
        done, self.done = self.done, []
        return done

    def close(self) -> None:
        pass


_sources = {}  # of the process that searches


def _share(sources: dict) -> None:
    _sources.update({signal.name: source for signal, source in sources.items()})
    for number in (SIGINT, SIGTERM):  # both go to all processes of a program, but the receiver ends this one
        on_signal(number, SIG_IGN)
    os.nice(10)  # the receiver goes first


def _search(signal: Signal, windows: dict, first: int) -> Optional[list]:
    try:
        return search(_sources[signal.name], signal, windows, first)
    except SamplesOverwritten:
        return None


class BackgroundFinder(Finder):
    """In a process of its own, one search at a time. The sources have to be there for that process too, as a RingSamples is"""

    def __init__(self, sources: dict):
        super().__init__(sources)
        self.pool = ProcessPoolExecutor(1, multiprocessing.get_context("fork"), _share, (sources,))
        self.pool.submit(int).result()  # begin now, before this process has much memory of its own
        self.running = None

    @property
    def busy(self) -> bool:
        return self.running is not None and not self.running.done()

    def look(self, signal: Signal, windows: dict, first: int) -> None:
        self.running = self.pool.submit(_search, signal, windows, first)

    def results(self) -> list:
        if self.running is None or not self.running.done():
            return []
        found, self.running = self.running.result(), None
        self.late += found is None
        return found or []

    def close(self) -> None:
        self.pool.shutdown(cancel_futures=True)
