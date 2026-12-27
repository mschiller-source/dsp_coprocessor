# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Recordings with which the receiver was tried: how the samples are in the file, and what is known about them

    known = RECORDINGS["ntlab"]
    receiver = Receiver(known.sources("NTLab_Bands_GPS_GLONASS_L12.bin", seconds=60), oscillator=known.oscillator)

The recordings are not in this repository, except the first one. docs/gnss_receiver.md says where they come from.
"""
import datetime
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple, Optional

from dsp_coproc_python.gnss.samples_1_0 import SC8, SC16, SIGN_SIZE, Format, Recording, real_bits, real_nibbles
from dsp_coproc_python.gnss.signals_1_0 import (BEIDOU_B1C, BEIDOU_B1I, GALILEO_E1, GLONASS_L1OF, GPS_L1CA, L1)
from dsp_coproc_python.gnss.tracking_1_0 import CARRIER_BANDWIDTH


class Band(NamedTuple):
    """One stream of samples, and the signals in it. The other fields are those of Recording"""
    signals: tuple
    form: Format
    rate: float
    decimation: int = 1
    center: float = L1
    tune: Optional[float] = None


@dataclass(frozen=True)
class Known:
    bands: tuple                     # that begin at the same moment. The first signal of the first one has to be enough for a position
    day: datetime.date               # in GPS time, as the satellites say. The descriptions of two of the recordings have another one
    place: Optional[tuple] = None    # of the antenna: latitude and longitude in degrees, height in metres
    oscillator: float = 0.0          # see Receiver
    bandwidth: float = CARRIER_BANDWIDTH
    skip: float = 0.0                # seconds at the beginning that are of no use

    def sources(self, path: Path, seconds: Optional[float] = None, skip: Optional[float] = None) -> dict:
        """Signal -> Source, as Receiver takes it. skip: in place of the one above"""
        sources = {}
        for band in self.bands:
            source = Recording(path, band.form, band.rate, band.decimation, band.center, band.tune, seconds,
                               self.skip if skip is None else skip)
            sources.update(dict.fromkeys(band.signals, source))
        return sources


NTLAB_RATE, NTLAB_MIXER = 53e6, 1590e6  # GPS is below the mixer, and GLONASS above it
B1 = BEIDOU_B1I.carrier

RECORDINGS = {
    "test-data": Known((Band((GPS_L1CA, GALILEO_E1, BEIDOU_B1C), SC16, 15.36e6, 3),), datetime.date(2022, 3, 27),
                     (40.59581413, -3.69902449, 775.147)),
    # The oscillator of the recorder wanders by some 10 Hz within a second. In the first milliseconds there is a strong pulse
    "links": Known((Band((GPS_L1CA, GALILEO_E1, BEIDOU_B1C), SC8, 10e6),), datetime.date(2025, 1, 17), oscillator=2e-6, bandwidth=40.0,
                   skip=1.0),
    # The channels of GLONASS need 8 MHz
    "ntlab": Known((Band((GPS_L1CA,), real_bits(6, 2, SIGN_SIZE), NTLAB_RATE, 10, NTLAB_MIXER, L1),
                    Band((GLONASS_L1OF,), real_bits(4, 2, SIGN_SIZE), NTLAB_RATE, 5, NTLAB_MIXER, GLONASS_L1OF.carrier)),
                   datetime.date(2017, 10, 16), (53.92647361, 27.59077398, 260.339)),
    "sjtu-b1": Known((Band((BEIDOU_B1I,), real_nibbles(True), 25e6, 4, B1 - 6.25e6, B1),), datetime.date(2017, 8, 28),
                     (31.025035, 121.439447, 36.31)),
}
