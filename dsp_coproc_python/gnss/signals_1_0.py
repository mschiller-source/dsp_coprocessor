# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The GNSS signals on L1 that the receiver knows, in one table

Everything that differs from one signal to another is here, so that the search, the loops and the correlators have no numbers
of a certain system in them. A new signal is a new entry, and a decoder for its data.

A satellite may send several of them, as BeiDou does with B1I and B1C. So what is received is known by its Key, the signal and the
PRN, and not by the name of the satellite. In place of a PRN GLONASS has the number of the frequency channel, -7 to 7: all its
satellites have the same code, and the channel is what a receiver sees. Two satellites on opposite sides of the Earth share it.
Which satellite it is, is in the data, and so in the orbit.
"""
from dataclasses import dataclass
from functools import partial
from typing import Callable, NamedTuple, Optional

import numpy as np

from dsp_coproc_python.gnss import codes_1_0 as codes
from dsp_coproc_python.gps_1_0 import ca_code

SPEED_OF_LIGHT = 299792458.0
L1 = 1575.42e6
DATA, PILOT = 0, 1  # the two codes of a satellite


class Key(NamedTuple):
    """One signal of one satellite"""
    signal: str  # Signal.name
    prn: int     # for GLONASS the frequency channel

    def __str__(self) -> str:
        return f"{self.signal} {self.prn}"


class Tap(NamedTuple):
    """One correlator: which code it uses, and by how many chips its replica is late"""
    code: int
    offset: float


@dataclass(frozen=True)
class Signal:
    name: str
    system: str              # the letter of RINEX: G is GPS, E Galileo, C BeiDou, R GLONASS
    carrier: float           # Hz, of PRN 0 if each satellite has its own: see carrier_of()
    chip_rate: float         # Hz
    chips: int               # in a period of the code
    boc: bool                # each chip has a second half with the other sign: BOC(1,1)
    prns: tuple
    data: Callable           # PRN -> chips, 0 or 1
    pilot: Optional[Callable] = None      # the same for the part without data
    # PRN -> one chip for each period of the pilot. Only for a pilot: a second code on the data, as in B1I, is for the decoder
    secondary: Optional[Callable] = None
    search: float = 0.02     # seconds of the recording that a search adds up
    channels: float = 0.0    # Hz from the carrier of one PRN to that of the next
    # Signals with the same word here share a receiver clock in the position. It is the system if left out. A signal at another
    # frequency than the rest of its system needs its own one, because it comes through another filter with another delay
    clock: str = ""

    def carrier_of(self, prn: int) -> float:
        """Hz"""
        return self.carrier + self.channels * prn

    def key(self, prn: int) -> Key:
        return Key(self.name, prn)

    @property
    def clock_name(self) -> str:
        return self.clock or self.system

    @property
    def period(self) -> float:
        """Seconds"""
        return self.chips / self.chip_rate

    @property
    def chip_length(self) -> float:
        """Metres"""
        return SPEED_OF_LIGHT / self.chip_rate

    @property
    def tracked(self) -> int:
        """The code that the loops follow"""
        return DATA if self.pilot is None else PILOT

    @property
    def spacing(self) -> float:
        """Chips from the prompt correlator to the early and to the late one. The peak of BOC(1,1) is three times as narrow"""
        return 0.15 if self.boc else 0.25

    @property
    def slope(self) -> float:
        """How fast the correlation falls beside its peak, for each chip"""
        return 3.0 if self.boc else 1.0

    @property
    def taps(self) -> tuple:
        """Early, prompt and late, the prompt one of the data, and very early and very late if there are side peaks"""
        code, spacing = self.tracked, self.spacing
        taps = [Tap(code, -spacing), Tap(code, 0.0), Tap(code, spacing), Tap(DATA, 0.0)]
        return tuple(taps + [Tap(code, -0.5), Tap(code, 0.5)] if self.boc else taps)

    def replicas(self, prn: int) -> np.ndarray:
        """The codes with their subcarrier as +1 and -1, two values for each chip: [DATA] and [PILOT] if there is one"""
        sources = [self.data] if self.pilot is None else [self.data, self.pilot]
        chips = 1 - 2 * np.array([source(prn) for source in sources]).astype(np.float32)
        return np.stack([chips, -chips if self.boc else chips], axis=-1).reshape(len(sources), -1)

    def secondary_signs(self, prn: int) -> np.ndarray:
        return 1 - 2 * self.secondary(prn).astype(int)

    def satellite(self, prn: int) -> str:
        """As in RINEX. For GLONASS, where the channel does not say which satellite it is, R+5 or R-4, which is no name of RINEX"""
        return f"{self.system}{prn:+d}" if self.channels else f"{self.system}{prn:02d}"


EARLY, PROMPT, LATE, PROMPT_DATA, VERY_EARLY, VERY_LATE = range(6)  # places in Signal.taps

GPS_L1CA = Signal("GPS L1 C/A", "G", L1, 1.023e6, 1023, False, tuple(range(1, 33)), ca_code)
GALILEO_E1 = Signal("Galileo E1", "E", L1, 1.023e6, codes.GALILEO_CHIPS, True, tuple(range(1, 37)),
                    partial(codes.galileo_e1, "B"), partial(codes.galileo_e1, "C"), codes.galileo_e1_secondary, search=0.4)
# Only the satellites of the third generation in medium and inclined orbits send B1C
BEIDOU_B1C = Signal("BeiDou B1C", "C", L1, 1.023e6, codes.B1C_CHIPS, True, tuple(range(19, 51)),
                    partial(codes.beidou_b1c, "data"), partial(codes.beidou_b1c, "pilot"), codes.beidou_b1c_secondary, search=0.5)
# The satellites that are not here are the stationary ones. They send other data, D2, and their orbits have other formulas
BEIDOU_B1I = Signal("BeiDou B1I", "C", 1561.098e6, 2.046e6, 2046, False, tuple(range(6, 59)), codes.beidou_b1i, clock="B1I")
GLONASS_L1OF = Signal("GLONASS L1OF", "R", 1602e6, 0.511e6, 511, False, tuple(range(-7, 8)), codes.glonass_l1of, channels=562.5e3)
SIGNALS = {signal.name: signal for signal in (GPS_L1CA, GALILEO_E1, BEIDOU_B1C, BEIDOU_B1I, GLONASS_L1OF)}
