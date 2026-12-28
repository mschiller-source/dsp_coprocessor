# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""From one wide stream with all of L1 to one narrow stream for each group of signals, as the blocks of the FPGA do it

    sources = FrontEnd(sky.rate, sky.center).run(sky, processes=8)
    Receiver(sources).run()

The stream goes through the NCO, the multiplier and the FIR once for each band. The results are those of the hardware, bit for bit: they
come from the models that the blocks are tested against. The samples go in as 16 bits for I and Q each, as an ADC gives them.

The bands come from the rate: see bands_for(). `bits` is for a radio that sends fewer than 16.

The filters of the bands have different lengths. So that sample n of all bands belongs to the same time, a band with a longer filter
starts earlier in the stream: see Band and FrontEnd.first_time.
"""
import math
import multiprocessing
from concurrent.futures import ProcessPoolExecutor
from typing import NamedTuple, Optional

import numpy as np

from dsp_coproc_python.down_converter_1_0 import DownConverter
from dsp_coproc_python.gnss.samples_1_0 import Samples, Source
from dsp_coproc_python.gnss.signals_1_0 import BEIDOU_B1C, BEIDOU_B1I, GALILEO_E1, GLONASS_L1OF, GPS_L1CA, L1
from dsp_coproc_python.model_1_0 import Stream
from dsp_coproc_python.packet_1_0 import Gain


class Band(NamedTuple):
    signals: tuple
    center: float    # Hz
    decimation: int
    gain: int = 0    # bits by which the filter makes its results larger: the noise gets less with the bandwidth


def _bands(*decimations: int) -> tuple:
    # The channels -7 to 6 of GLONASS are not even around 1602 MHz
    plan = (((GPS_L1CA, GALILEO_E1, BEIDOU_B1C), L1, 1), ((BEIDOU_B1I,), BEIDOU_B1I.carrier, 2), ((GLONASS_L1OF,), GLONASS_L1OF.carrier - 281250, 1))
    return tuple(Band(signals, center, decimation, gain) for (signals, center, gain), decimation in zip(plan, decimations))


# The filters keep 90 % of each rate
BANDS = _bands(4, 12, 6)        # from 61.44 MSPS: 15.36, 5.12 and 10.24 MSPS
RADIO_BANDS = _bands(4, 10, 5)  # from 56 MSPS, the most that Ettus recommends for a USRP B205mini: 14, 5.6 and 11.2 MSPS
LEVEL = 1000    # of the samples of 16 bits: their usual size, for I and for Q
PACKET = 3 << 13  # samples of the wide stream that are new in each packet, or a few less
PACKETS = 64    # that one process does in one go
MEASURED = 1 << 16  # samples from which the level is known


def bands_for(rate: float, center: float) -> tuple:
    """Those that are in the stream, and have a whole number of samples in each millisecond, which the search needs"""
    for bands in (BANDS, RADIO_BANDS):
        if all((rate / band.decimation / 1000).is_integer() and abs(band.center - center) + 0.45 * rate / band.decimation <= rate / 2
               for band in bands):
            return bands
    raise ValueError(f"there are no bands for {rate / 1e6} MSPS around {center / 1e6} MHz: use 61.44 or 56 around 1582.5, or give your own")


class FrontEnd:
    def __init__(self, rate: float, center: float, bands: Optional[tuple] = None, bits: int = 16):
        """bits: what the radio sends for I and for Q each. They are the upper ones of 16, and the rest is 0"""
        self.rate, self.bands, self.step = rate, bands or bands_for(rate, center), 1 << 16 - bits
        # A multiple of 4 samples also keeps the packets at whole words of the DMA
        whole = math.lcm(4, *(band.decimation for band in self.bands))
        self.new, bands = PACKET // whole * whole, self.bands
        self.converters = [DownConverter(band.center - center, rate, band.decimation, gain_i=Gain(out_shift=-band.gain)) for band in bands]
        # The first result of a packet belongs to the middle of its filter, (taps + 1) * decimation / 2 - 1/2 samples after the first one
        middles = [converter.taps // 2 + converter.decimation for converter in self.converters]
        self.starts = [max(middles) - middle for middle in middles]
        self.longest = max(start + converter.overlap for start, converter in zip(self.starts, self.converters))
        self.middle = max(middles)

    @property
    def first_time(self) -> float:
        """Seconds from the first sample of the wide stream to that of all bands"""
        return (self.middle - 0.5) / self.rate

    def packet(self, samples: np.ndarray, start: int) -> list:
        """Of a part of the wide stream that begins at sample `start` what comes out for each band. samples: whole numbers of 16 bits"""
        words = [np.rint(part).astype(np.int64) for part in (samples.real, samples.imag)]
        if any(np.abs(part).max() > 32767 for part in words):
            raise ValueError("the samples need more than 16 bits")
        results = []
        for first, converter in zip(self.starts, self.converters):
            end = first + converter.overlap + (len(samples) - self.longest) // converter.decimation * converter.decimation
            result = converter.model(Stream(*(part[first:end] << 16 for part in words)), start + first)
            if result.saturated:
                raise ValueError("the samples are too large for a filter")
            results.append((result.i.astype(np.float32) + 1j * result.q.astype(np.float32)).astype(np.complex64) / 65536)
        return results

    def _packets(self, job: tuple) -> list:
        source, scale, numbers = _shared["source"], _shared["scale"], range(*job)
        parts = [self.packet(np.rint(source.read(n * self.new, self.new + self.longest) * scale / self.step) * self.step, n * self.new)
                 for n in numbers]
        return [np.concatenate(band) for band in zip(*parts)]

    def run(self, source: Source, processes: int = 1) -> dict:
        """Signal -> Samples, as Receiver takes it"""
        packets = (len(source) - self.longest) // self.new
        if packets < 1:
            raise ValueError(f"the front end needs at least {self.new + self.longest} samples")
        some = source.read(0, MEASURED)
        _shared.update(source=source, scale=LEVEL / np.sqrt(np.mean(np.abs(some) ** 2) / 2))
        jobs = [(n, min(n + PACKETS, packets)) for n in range(0, packets, PACKETS)]
        if processes == 1:
            results = list(map(self._packets, jobs))
        else:
            # The processes inherit the source, so nobody has to copy it
            with ProcessPoolExecutor(processes, multiprocessing.get_context("fork")) as pool:
                results = list(pool.map(self._packets, jobs))
        _shared.clear()
        sources = {}
        for band, parts in zip(self.bands, zip(*results)):
            samples = Samples(np.concatenate(parts), self.rate / band.decimation, band.center)
            sources.update(dict.fromkeys(band.signals, samples))
        return sources


_shared = {}  # what the processes of FrontEnd.run() inherit
