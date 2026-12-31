# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The view of the radio without a radio: samples that look like something, a control socket and a GPS receiver, all made here

    python -m dsp_coproc_python.radio_view_demo_1_0 --listen 127.0.0.1:8080

Then http://127.0.0.1:8080/ has the page. It ends with Ctrl+C, and leaves nothing behind: recordings go into two folders that are deleted then, one of which
takes no more than an SD card. FakeRadio takes the place of usrp_source: the same rings, the same
lines at the control socket, the same kind of file as --gps. The signals of navigation satellites are drawn far above the noise. Real ones are below it, and
nobody sees them in a spectrum. Each connector of the radio has carriers of its own beside them. PAIR is what the zoom is for: in the spectrum of a whole
channel it is one carrier, with any number of bins. In a zoom to some 100 kHz around it there are two.

One recording is there from the beginning, for the analysis: PACKETS, as devices for the home send them, and a gap.
"""
import argparse
import contextlib
import copy
import datetime
import functools
import json
import math
import random
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Optional
from urllib.parse import quote

import numpy as np

from dsp_coproc_python.c_library_1_0 import SOFTWARE
from dsp_coproc_python.gnss.nmea_1_0 import sentence
from dsp_coproc_python.sample_ring_1_0 import FAILED, SampleRing

WIDE = 61.44e6                             # samples a second
DECIMATIONS = (4, 12, 6)                   # of the bands
USUAL_CENTER, USUAL_BANDS = 1582.5e6, (1575.42e6, 1561.098e6, 1601.71875e6)
BLOCK = 0.01                               # seconds of samples that are made in one go. All carriers go through it a whole number of times
STEPS = 8                                  # places of the carrier that moves
PAIR = (0.31, 400.0, 30.0)                 # two carriers: where, as a part of the rate from the center, how many Hz from each other, and dB as in carriers()
GAINS, CENTERS = (0, 76), (70e6, 6000e6)
# The recording that is there. Its packets are like those of Z-Wave, but there is nothing in them: a frequency that jumps by SHIFT, up for a 1 and down for a 0,
# so many times a second at most. A packet begins with SAME bits in turns, by which a receiver finds its beginning
RECORDED, SECONDS = ((912.0e6, 4), (908.4e6, 12)), 2.0          # (center, decimation) of its files
BITS, SHIFT, SAME = 100e3, 58e3, 80
PACKET_LEVEL = 25.0                        # dB above the noise in 100 kHz
HOME = 908.42e6, 916.0e6                   # Hz
PACKETS = ((0.3012, 0, 0.0042), (0.3097, 0, 0.0018), (0.4425, 1, 0.0061), (0.4532, 1, 0.0018), (0.8031, 0, 0.0083), (0.8154, 0, 0.0018),
           (0.9250, 1, 0.0042), (1.2806, 0, 0.0025), (1.2871, 0, 0.0025), (1.6518, 1, 0.0096), (1.6655, 1, 0.0018))    # begin, frequency, seconds
GAP = 1.4, 0.0256                          # seconds: where it begins, and how long it is
KEYS = ("mode", "connector", "center", "band0", "band1", "band2", "gain", "correct", "ppm", "power_saving")
FPGA = ("correct", "ppm", "power_saving")  # those of Clock
OSCILLATOR = -0.664                        # ppm: how wrong that of the radio is
CONNECTORS = ("A-TXRX", "A-RX2", "B-RX2", "B-TXRX")          # The first one has the number 1 in a ring
ANTENNAS = "A-TXRX:900_MHz,A-RX2:GNSS:40,B-RX2:2.4_GHz"     # as usrp_source says them, one with the gain that it needs


def _hump(frequency: np.ndarray, center: float, width: float, strength: float) -> np.ndarray:
    """The spectrum of a code with so many chips a second"""
    return strength * np.sinc((frequency - center) / width) ** 2


def air(frequency: np.ndarray) -> np.ndarray:
    """How strong the noise is at these frequencies, 1 without anything else"""
    power = np.ones(len(frequency))
    glonass = [(1602e6 + n * 562.5e3, 511e3, 1.5) for n in range(-7, 7)]
    for center, width, strength in ((1575.42e6, 1.023e6, 4.0), (1561.098e6, 2.046e6, 2.5), *glonass):
        power += _hump(frequency, center, width, strength)
    return power


def carriers(low: float, high: float, connector: int) -> list:
    """(frequency, dB above the noise in 1 kHz): with the same connector always the same ones at the same places, over all that a radio can do"""
    found = []
    for n in range(math.floor(low / 3.1e6), math.ceil(high / 3.1e6)):
        maker = random.Random(n + 10000 * connector)
        found.append(((n + maker.random()) * 3.1e6, maker.uniform(5, 35)))
    return [(frequency, level) for frequency, level in found if low < frequency < high]


@functools.lru_cache(maxsize=4)     # It takes longer than all else in a block, and is the same in all blocks of a channel
def shape_of(center: float, decimation: int) -> np.ndarray:
    """How much of the noise is left at each frequency of a channel, in the order of the FFT"""
    rate = WIDE / decimation
    offset = np.fft.fftfreq(round(rate * BLOCK), 1 / rate)
    # What the filter of a channel leaves: 90 % of it. The levels are those of the channelizer: +6 dB for a decimation of 4 or 6, +12 dB for 12
    edge = np.clip((np.abs(offset) / rate - 0.45) / 0.05, 0, 1)
    return np.sqrt(air(center + offset)) * np.maximum(np.cos(edge * np.pi / 2), 1e-3) * {1: 1, 4: 2, 6: 2, 12: 4}[decimation]


class Signal:
    """The samples of one channel, int16, I and Q in turns, that go on for ever without a line in the spectrum that comes from a repetition"""

    def __init__(self, center: float, decimation: int, gain: float, bits: int, maker: np.random.Generator, connector: int = 0):
        """connector: its number in the ring"""
        rate, shape = WIDE / decimation, shape_of(center, decimation)
        self.count, self.maker, self.least = len(shape), maker, 1 << 16 - bits
        # -33 dB of full scale in the wide stream, if I and Q alone are counted, with a gain of 50 dB
        density = 2 * 10 ** ((gain - 50 - 33) / 10) / WIDE                                 # a Hz

        def lines(those: list) -> np.ndarray:
            spectrum = np.zeros(self.count, complex)
            for frequency, level in those:
                place = round((frequency - center) * BLOCK) % self.count
                spectrum[place] += shape[place] * np.sqrt(density * 1e3 * 10 ** (level / 10)) * np.exp(2j * np.pi * (frequency * 1e-3 % 1))
            return np.fft.ifft(spectrum) * self.count
        place, distance, level = PAIR
        fixed = lines(carriers(center - rate / 2, center + rate / 2, connector) + [(center + place * rate + side * distance / 2, level) for side in (-1, 1)])
        # One carrier moves, and one comes and goes. All of them fit into a block a whole number of times, so blocks can follow each other
        steps = [fixed + lines([(center + (0.13 + 0.01 * step) * rate, 24.0), (center - 0.21 * rate, 20.0)][:2 if step & 2 else 1]) for step in range(STEPS)]
        # 0.6 ms of something that is 1 MHz wide
        length = round(0.6e-3 * rate)
        turns = np.cumsum(np.repeat(maker.choice([-0.25e6, 0.25e6], length), max(1, round(rate / 1e6)))[:length]) / rate + np.arange(length) * 0.2
        burst = np.sqrt(density * 1e6 * 10 ** 2.5) * np.exp(2j * np.pi * turns) * np.sin(np.pi * np.arange(length) / length) ** 0.25
        # The noise is equally strong in every block, and begins at another place in each. It is there twice, so that all of a block is in one piece
        noise = np.fft.ifft(np.exp(2j * np.pi * maker.random(self.count)) * np.sqrt(density / BLOCK) * shape) * self.count
        limit = 32767 - self.least // 2
        self.steps, self.burst = [self._words(step, limit) for step in steps], self._words(burst, limit)
        # What is too strong is cut off here, so that no sum goes beyond 16 bits
        most = max(int(np.abs(step).max()) for step in self.steps) + int(np.abs(self.burst).max())
        self.noise = np.tile(self._words(noise, max(0, limit - most)), 2)
        self.chosen, self.start, self.begin = self.steps[0], 0, None

    @staticmethod
    def _words(samples: np.ndarray, limit: int) -> np.ndarray:
        return np.clip(np.rint(np.stack([samples.real, samples.imag], axis=1).reshape(-1) * 32768), -limit, limit).astype(np.int16)

    def next_block(self, step: int, burst: bool) -> None:
        self.chosen, self.start = self.steps[step], int(self.maker.integers(self.count))
        self.begin = int(self.maker.integers(self.count - len(self.burst) // 2)) if burst else None

    def part(self, first: int, count: int) -> np.ndarray:
        """Of this block"""
        samples = self.noise[2 * (self.start + first):2 * (self.start + first + count)] + self.chosen[2 * first:2 * (first + count)]
        if self.begin is not None:
            begin, end = max(first, self.begin), min(first + count, self.begin + len(self.burst) // 2)
            if begin < end:
                samples[2 * (begin - first):2 * (end - first)] += self.burst[2 * (begin - self.begin):2 * (end - self.begin)]
        # Rounded to the bits of the radio, which has to come last: a weak carrier is only there because of the noise
        samples += self.least // 2
        samples &= -self.least
        return samples


def packet(rate: float, offset: float, seconds: float, maker: np.random.Generator) -> np.ndarray:
    """The samples of one packet, 1 at its strongest. offset: Hz from the center"""
    bits = maker.integers(0, 2, math.ceil(seconds * BITS))
    bits[:SAME] = np.arange(len(bits[:SAME])) % 2
    time_of = np.arange(int(seconds * rate)) / rate
    turns = np.cumsum(offset + SHIFT * (bits[(time_of * BITS).astype(int)] - 0.5)) / rate
    edge = np.clip(np.minimum(time_of, seconds - time_of) / 20e-6, 0, 1)        # What begins at once is seen at all frequencies. No transmitter does so
    return (np.exp(2j * np.pi * (turns % 1)) * np.sin(np.pi / 2 * edge) ** 2).astype(np.complex64)


def _recorded(center: float, rate: float, decimation: int) -> np.ndarray:
    """All samples of a file of the recording, int8, I and Q in turns"""
    noise, block = Signal(center, decimation, 50.0, 16, np.random.default_rng(decimation)), round(rate * BLOCK)
    parts = []
    for n in range(round(SECONDS / BLOCK)):
        noise.next_block(n // 25 % STEPS, False)
        parts.append(noise.part(0, block))
    samples = np.concatenate(parts)
    # As those of a carrier in Signal: `shape_of` is what the channel does to it
    level = 32768 * float(shape_of(center, decimation)[0]) * math.sqrt(2 * 10 ** ((PACKET_LEVEL - 33) / 10) / WIDE * 100e3)
    for number, (begin, which, seconds) in enumerate(PACKETS):
        if abs(HOME[which] - center) < 0.45 * rate:
            values, first = packet(rate, HOME[which] - center, seconds, np.random.default_rng(number)) * level, 2 * round(begin * rate)
            samples[first:first + 2 * len(values)] += np.rint(values.view(np.float32)).astype(np.int16)
    samples += 128
    samples >>= 8
    return samples.astype(np.int8)


def make_recording(place: Path) -> Path:
    """PACKETS and the usual noise, as record_samples leaves a recording. Returns its folder"""
    begun = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(seconds=SECONDS + 1)
    folder, files = place / begun.strftime("%Y-%m-%d_%H%M%SZ"), []
    folder.mkdir()
    for n, (center, decimation) in enumerate(RECORDED):
        rate = WIDE / decimation
        samples, (first, count) = _recorded(center, rate, decimation), (round(value * rate) for value in GAP)
        samples[2 * first:2 * (first + count)] = 0
        samples.tofile(folder / f"samples-{n}.sc8")
        files.append({"name": f"samples-{n}.sc8", "format": "sc8", "rate": rate, "center": center, "bits": 8, "begin": 1.0, "samples": len(samples) // 2,
                      "lost_by_radio": [[first, count]], "unlisted_gaps_of_radio": 0, "lost_by_recorder": []})
    (folder / "recording.json").write_text(json.dumps({
        "program": "record_samples", "version": 1, "state": "complete", "reason": "the time is over", "seconds": SECONDS,
        "utc": begun.isoformat(timespec="milliseconds").replace("+00:00", "Z"), "utc_remark": "The clock of the computer. The samples were made by the demonstration",
        "clock_correction": {"mode": "gps", "ppm_first": -0.6632, "ppm_last": -0.6635}, "power_saving": False,
        "connector": "A-TXRX", "antenna": "900_MHz",
        "files": files}, indent=1))
    return folder


class Sky:
    """A GPS receiver that does not move, with satellites that do"""

    def __init__(self, latitude: float = 48.1173, longitude: float = 11.5167):
        self.place = latitude, longitude
        maker = random.Random(5)
        # talker, system and signal ID, and the number in NMEA
        systems = (("GP", 1, 1, (2, 5, 7, 13, 15, 18, 20, 26, 29, 36)), ("GL", 2, 1, (66, 67, 76, 77, 82, 83)), ("GA", 3, 7, (4, 9, 11, 19, 27, 36)),
                   ("GB", 4, 1, (6, 12, 19, 24, 35, 44)), ("GQ", 5, 1, (2, 3)))
        self.satellites = [(talker, system, signal_id, number, maker.uniform(3, 85), maker.uniform(0, 360), maker.random())
                           for talker, system, signal_id, numbers in systems for number in numbers]
        self.begun = time.time()

    def position(self) -> str:
        now, maker = datetime.datetime.now(datetime.timezone.utc), random.Random()
        clock, parts = now.strftime("%H%M%S.") + f"{now.microsecond // 10000:02d}", []
        for value, digits, sides in zip(self.place, (2, 3), ("NS", "EW")):
            value += maker.gauss(0, 5e-6)
            whole = int(abs(value))
            parts += [f"{whole:0{digits}d}{(abs(value) - whole) * 60:08.5f}", sides[value < 0]]
        place = ",".join(parts)
        return (sentence(f"GPRMC,{clock},A,{place},{abs(maker.gauss(0, 0.05)):.3f},,{now:%d%m%y},,,A")
                + sentence(f"GPGGA,{clock},{place},1,{min(12, len(self.used()))},0.71,{519.4 + maker.gauss(0, 0.4):.1f},M,46.9,M,,"))

    def used(self) -> list:
        return [satellite for satellite in self.now() if satellite[3] is not None and satellite[3] > 25 and satellite[0][3] != 36]

    def now(self) -> list:
        """(as in self.satellites, elevation, azimuth, C/N0) of each"""
        passed, found = time.time() - self.begun, []
        for satellite in self.satellites:
            _, _, _, _, elevation, azimuth, luck = satellite
            strength = 24 + 22 * math.sin(math.radians(elevation)) + 6 * luck + 1.5 * math.sin(passed / 7 + 9 * luck) - (12 if luck < 0.12 else 0)
            found.append((satellite, round(elevation), round(azimuth + passed / 60) % 360, round(strength) if elevation > 6 else None))
        return found

    def sky(self) -> str:
        text = ""
        for talker in dict.fromkeys(satellite[0] for satellite in self.satellites):
            own = [satellite for satellite in self.now() if satellite[0][0] == talker]
            parts = [own[n:n + 4] for n in range(0, len(own), 4)]
            for n, part in enumerate(parts):
                fields = [f"{what[3]:02d},{elevation:02d},{azimuth:03d},{'' if strength is None else strength}" for what, elevation, azimuth, strength in part]
                text += sentence(",".join([f"{talker}GSV,{len(parts)},{n + 1},{len(own):02d}", *fields, str(own[0][0][2])]))
        for system in range(1, 6):
            numbers = [f"{what[3]:02d}" for what, *_ in self.used() if what[1] == system]
            for n in range(0, len(numbers), 12):
                text += sentence(",".join(["GNGSA,A,3", *(numbers[n:n + 12] + [""] * 12)[:12], "1.21,0.71,0.98", str(system)]))
        return text


class Board:
    """The sensors of the radio, which move a little, and the version of its FPGA: the answers of usrp_source to `sensors` and `version`"""
    VERSION = ("v1.2.3-4-g89abcdef\ncommit 89abcdef0123456789abcdef0123456789abcdef\nmade 2026-12-28 12:34:56 UTC by hand\n"
               "a radio that is not there\nno Vivado either\n")
    REGISTERS = {"date": 2026 << 16 | 28 << 8 | 12, "time": 12 << 16 | 34 << 8 | 56, "release": 1 << 16 | 2 << 8 | 3, "options": 0, "commit": 0x89ABCDEF}
    USUAL = {"fpga": (47.0, 3.0), "vccint": (1.008, 0.004), "vccaux": (1.803, 0.006), "vccbram": (1.009, 0.004)}    # the mean, and how far it goes from there
    AT_FIRST = {"vccint": 1.048, "vccbram": 1.048}      # Before the samples come, the FPGA has little to do, and the board gives it more

    def __init__(self, new_image: bool = True):
        """new_image: False for an FPGA from before there was all this. Then only the radio chip has a temperature"""
        self.new_image, self.begun, self.lowest, self.highest = new_image, time.time(), {}, dict(self.AT_FIRST)

    def sensors(self) -> str:
        def wave(period: float) -> float:
            return 0.8 * math.sin(passed / period) + 0.2 * math.sin(passed / period * 7.3)
        passed = time.time() - self.begun
        words = [f"ok opened=1 radio_there=1 radio={39 + 2 * wave(80):.2f} radio_age={passed % 5:.1f} fpga_there={self.new_image:d}"]
        for n, (name, (usual, most)) in enumerate(self.USUAL.items() if self.new_image else ()):
            now = usual + most * wave(60 + 7 * n)
            self.lowest[name] = min(now, self.lowest.get(name, usual - most / 3))
            self.highest[name] = max(now, self.highest.get(name, usual + most / 3))
            words += [f"{name}{end}={value:.4f}" for end, value in (("", now), ("_lowest", self.lowest[name]), ("_highest", self.highest[name]))]
        return " ".join(words + [f"fpga_age={passed % 5:.1f}"] * self.new_image)

    def version(self) -> str:
        if not self.new_image:
            return "ok there=0"
        return " ".join(["ok there=1", *(f"{name}={value:08x}" for name, value in self.REGISTERS.items()), f"text={quote(self.VERSION)}"])


class Refused(Exception):
    """The answer is an error"""


class Clock:
    """The correction of the clock of the radio, and power saving in its FPGA, as usrp_source says it. Nothing happens to the samples"""
    FIRST, MOST, SPEED, NEAR = 10, 120, 0.02, 0.05          # seconds of GPS, ppm a second in the fast gear, and ppm that are no reason for it

    def __init__(self, there: bool = True, power_saving_there: Optional[bool] = True):
        """power_saving_there: None as a program that is older than that"""
        self.power_saving_there, self.power_saving = power_saving_there and there, False
        self.there, self.begun = there, time.monotonic()    # begun: since when GPS measures the oscillator
        self.mode, self.start, self.since = "off", 0.0, 0.0  # with which ppm the correction has begun, and when

    def known(self) -> Optional[tuple]:
        """What GPS says about the oscillator: ppm, and out of how many seconds"""
        passed = time.monotonic() - self.begun
        return (OSCILLATOR + 0.001 * math.sin(passed / 30), int(min(passed, self.MOST))) if passed >= self.FIRST else None

    def now(self) -> tuple:
        """(ppm, gear, seconds of GPS)"""
        known = self.known()
        if self.mode == "fixed":
            return self.start, "fixed", 0
        if known is None:
            return self.start, "slow" if self.start else "fast", 0
        way, done = known[0] - self.start, self.SPEED * (time.monotonic() - max(self.since, self.begun + self.FIRST))
        if abs(way) < self.NEAR or done >= abs(way):
            return known[0], "slow", known[1]
        return self.start + math.copysign(done, way), "fast", known[1]

    def changed(self, mode: Optional[str], ppm: Optional[float]) -> "Clock":
        new, mode = copy.copy(self), mode or self.mode
        if mode not in ("off", "gps", "fixed"):
            raise Refused("correct is off, gps or fixed")
        if mode == "off":
            if ppm is not None:
                raise Refused("the correction of the clock is off, so there is no ppm to set")
        elif not self.there:
            raise Refused("the image of this FPGA has no correction of the clock")
        elif ppm is None:
            ppm, gear, _ = self.now()
            if self.mode == "off" or gear == "fast":
                ppm, _ = self.known() or (None, 0)
            if ppm is None and mode == "fixed":
                raise Refused("nobody knows yet how wrong the oscillator is, so correct=fixed needs a value for ppm")
        elif not abs(ppm) <= 50:
            raise Refused("ppm can be from -50 to 50")
        new.mode, new.start, new.since = mode, ppm or 0.0, time.monotonic()
        return new

    def with_power_saving(self, wanted: str) -> "Clock":
        if wanted not in ("on", "off"):
            raise Refused("power_saving is on or off")
        if wanted == "on" and not self.power_saving_there:
            raise Refused("the FPGA of this radio has no power saving")
        new = copy.copy(self)
        new.power_saving = wanted == "on"
        return new

    def words(self) -> str:
        known, words = self.known(), [f"correct={self.mode} correct_there={self.there:d}"]
        if self.mode != "off":
            words.append("ppm={:.6g} gear={} gps_seconds={}".format(*self.now()))
        if known:
            words.append("known_ppm={:.6g} known_seconds={}".format(*known))
        if self.power_saving_there is not None:
            words.append(f"power_saving={'on' if self.power_saving else 'off'} power_saving_there={self.power_saving_there:d}")
        return " ".join(words)


class Connectors:
    """Those of the radio, and which antennas are there, as usrp_source says it"""

    def __init__(self, there: tuple = CONNECTORS, bands_on_b: Optional[bool] = True, antennas: str = ANTENNAS):
        """bands_on_b: whether the FPGA can make the bands from RF B. None: nobody knows"""
        self.there, self.bands_on_b, self.antennas = there, bands_on_b, antennas

    def check(self, settings: dict) -> None:
        now = settings["connector"]
        if now not in CONNECTORS:
            raise Refused(f"connector is one of {', '.join(CONNECTORS[:-1])} and {CONNECTORS[-1]}, and not {now}")
        if now not in self.there:
            raise Refused(f"this radio has no connector {now}. It has {' and '.join(self.there)}")
        if now[0] == "B" and settings["mode"] == "bands" and not self.bands_on_b:
            raise Refused("the FPGA of this radio makes the bands only from RF A. The wide stream works with this connector too, and the bands with another "
                          "image: fpga= in --device")

    def words(self, now: str) -> str:
        return " ".join([f"connector={now} connectors={','.join(self.there)}", *([] if self.bands_on_b is None else [f"bands_on_b_there={self.bands_on_b:d}"]),
                         *([f"connected={self.antennas}"] if self.antennas else [])])


class FakeRadio:
    """In the place of usrp_source. folder: gets the rings radio-0 to radio-2 and samples, the memory, the socket control, and radio.nmea"""

    def __init__(self, folder: Path, size: int = 1 << 27, mode: str = "bands", pauses: tuple = (0.2, 2.0), lose: float = 0, bits: int = 8,
                 seed: Optional[int] = None):
        """size: bytes of the memory. pauses: seconds for a change of a frequency, and of the mode. lose: seconds from one gap to the next, 0 for none"""
        self.memory, self.rings_file, self.wide_file = folder / "memory", folder / "radio", folder / "samples"
        self.control, self.nmea = folder / "control", folder / "radio.nmea"
        self.size, self.pauses, self.lose, self.bits = size, pauses, lose, bits
        self.maker = np.random.default_rng(seed)
        self.board: Optional[Board] = Board()                   # None: as a program that is older than these requests
        self.clock: Optional[Clock] = Clock()                   # None: the same
        self.connectors: Optional[Connectors] = Connectors()    # None: the same
        self.connections = []
        self.settings = {"mode": mode, "connector": "A-RX2", "center": USUAL_CENTER, "gain": 50.0, **{f"band{n}": band for n, band in enumerate(USUAL_BANDS)}}
        self.number, self.busy, self.refuse = 0, False, None    # refuse: the next change ends with this text
        self.rings, self.signals = [], []
        self.ends, self.changes = threading.Event(), threading.Lock()
        self.writing = threading.Lock()
        self._begin()
        self.listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.listener.bind(str(self.control))
        self.control.chmod(0o600)
        self.listener.listen(8)
        self.threads = [threading.Thread(target=target, daemon=True) for target in (self._write, self._listen, self._gps)]
        for thread in self.threads:
            thread.start()

    def close(self, state: Optional[int] = None) -> None:
        """state: of the rings, None for the usual end"""
        self.ends.set()
        self.listener.shutdown(socket.SHUT_RDWR)
        for thread in self.threads:
            thread.join()
        self.listener.close()
        for connection in self.connections:
            with contextlib.suppress(OSError):                  # Most have ended already
                connection.shutdown(socket.SHUT_RDWR)
        self.control.unlink(missing_ok=True)
        self._end(state)

    def __enter__(self) -> "FakeRadio":
        return self

    def __exit__(self, *_) -> None:
        self.close()

    def _end(self, state: Optional[int] = None) -> None:
        for ring in self.rings:
            ring.end() if state is None else ring.end(state)
            ring.close()
        self.rings = []

    def _channels(self) -> list:
        """(file, center, decimation)"""
        if self.settings["mode"] == "wide":
            return [(self.wide_file, self.settings["center"], 1)]
        return [(f"{self.rings_file}-{n}", self.settings[f"band{n}"], decimation) for n, decimation in enumerate(DECIMATIONS)]

    def _connector(self) -> int:
        """Its number in the ring, 0 if this program does not say it"""
        return CONNECTORS.index(self.settings["connector"]) + 1 if self.connectors else 0

    def _make_signals(self) -> list:
        return [Signal(center, decimation, self.settings["gain"], self.bits, np.random.default_rng(self.maker.integers(1 << 32)), self._connector())
                for _, center, decimation in self._channels()]

    def _begin(self) -> None:
        signals, channels, offset, rings = self._make_signals(), self._channels(), 0, []
        for file, center, decimation in channels:
            part = int(self.size / decimation / sum(1 / decimation for _, _, decimation in channels)) // 256 * 256
            repeat = 65536 if decimation == 1 else math.ceil(WIDE / decimation * 0.020 / 64) * 64
            rings.append(SampleRing.create(str(file), str(self.memory), WIDE / decimation, center, repeat, self.bits, size=part, offset=offset,
                                           connector=self._connector()))
            offset += part
        with self.writing:
            self.rings, self.signals = rings, signals
            self.number += 1
            self.start, self.written, self.next_loss = time.monotonic(), 0, self.lose

    def _write(self) -> None:
        """In real time, a quarter of a block at once"""
        parts, order = 4, random.Random()
        while not self.ends.wait(BLOCK / parts / 2):
            with self.writing:
                if not self.rings:
                    continue
                passed = time.monotonic() - self.start
                if passed - self.written * BLOCK / parts > 0.2:   # this computer had no time
                    self.start += passed - self.written * BLOCK / parts
                while self.written * BLOCK / parts < passed and self.rings:
                    part = self.written % parts
                    if not part:
                        place, burst = int(passed / 1.5) % (2 * STEPS - 2), order.random() < 0.05
                        for each in self.signals:
                            each.next_block(min(place, 2 * STEPS - 2 - place), burst)
                    lost = bool(self.lose) and passed > self.next_loss
                    for ring, each in zip(self.rings, self.signals):
                        size = each.count // parts
                        if lost:
                            ring.lost(size)
                        else:
                            ring.write(each.part(part * size, size))
                    if lost:
                        self.next_loss += self.lose
                    self.written += 1

    def _gps(self) -> None:
        sky, begun = Sky(), time.monotonic()
        with open(self.nmea, "a", encoding="ascii") as file:
            for n in range(1 << 62):
                text = sky.position() + (sky.sky() if n % 4 == 0 else "")
                if n % 20 == 0:
                    text += sentence(f"PDSPC,{datetime.datetime.now(datetime.timezone.utc):%H%M%S.00},{random.gauss(OSCILLATOR, 0.002):.4f},10")
                file.write(text)
                file.flush()
                if self.ends.wait(max(0.0, begun + (n + 1) / 2 - time.monotonic())):
                    return

    def _listen(self) -> None:
        while True:
            try:
                connection, _ = self.listener.accept()
            except OSError:
                return
            self.connections = [each for each in self.connections if each.fileno() >= 0] + [connection]
            threading.Thread(target=self._answer, args=(connection,), daemon=True).start()

    def _answer(self, connection: socket.socket) -> None:
        try:
            with connection, connection.makefile("rw", encoding="utf-8", newline="\n") as file:
                for line in file:
                    try:
                        answer = self.command(line)
                    except Refused as problem:
                        answer = f"error {problem}"
                    file.write(answer + "\n")
                    file.flush()
        except OSError:
            pass

    def command(self, line: str) -> str:
        word, *rest = line.split()
        if self.board and line.strip() in ("sensors", "version"):
            return getattr(self.board, word)()
        if word == "set":
            self._set(rest)
        elif word != "state" or rest:
            raise Refused(f"unknown command {word}")
        now = self.settings
        return (f"ok mode={now['mode']} center={now['center']:.0f} rate={WIDE:.0f} gain={now['gain']:g} least_gain={GAINS[0]} most_gain={GAINS[1]} "
                f"least_center={CENTERS[0]:.0f} most_center={CENTERS[1]:.0f} bits={self.bits} antenna=RX2 "
                f"band0={now['band0']:.0f} band1={now['band1']:.0f} band2={now['band2']:.0f} "
                f"{self.clock.words() + ' ' if self.clock else ''}{self.connectors.words(now['connector']) + ' ' if self.connectors else ''}"
                f"number={self.number} busy={self.busy:d}")

    def _set(self, words: list) -> None:
        wanted = {}
        for word in words:
            key, _, value = word.partition("=")
            if key not in KEYS or key in FPGA and not self.clock or key == "power_saving" and self.clock.power_saving_there is None or (
                    key == "connector" and not self.connectors):
                raise Refused(f"unknown setting {key}")
            wanted[key] = value if key in ("mode", "connector", "correct", "power_saving") else float(value)
        if not wanted:
            raise Refused("nothing to set")
        with self.changes:
            clock, others = self.clock, {key: value for key, value in wanted.items() if key not in FPGA}
            if "correct" in wanted or "ppm" in wanted:
                clock = clock.changed(wanted.get("correct"), wanted.get("ppm"))
            if "power_saving" in wanted:
                clock = clock.with_power_saving(wanted["power_saving"])
            new = self.settings | others
            if "center" in wanted:
                new |= {f"band{n}": self.settings[f"band{n}"] + wanted["center"] - self.settings["center"] for n in range(3) if f"band{n}" not in wanted}
            if new["mode"] not in ("bands", "wide") or not CENTERS[0] <= new["center"] <= CENTERS[1] or not GAINS[0] <= new["gain"] <= GAINS[1]:
                raise Refused("the radio cannot do that")
            if self.connectors:
                self.connectors.check(new)
            for n, decimation in enumerate(DECIMATIONS):
                if abs(new[f"band{n}"] - new["center"]) + WIDE / decimation / 2 > WIDE / 2:
                    raise Refused(f"band {n} is not inside the wide stream")
            self.busy = True
            try:
                # In the mode `wide`, the correction is only for later
                old, saves = self.settings, clock is not None and clock.power_saving != self.clock.power_saving
                again = bool(set(others) - {"gain"}) or saves or clock is not self.clock and new["mode"] == "bands"
                if again:
                    with self.writing:
                        self._end()
                    self.ends.wait(self.pauses[new["mode"] != old["mode"]])
                refused, self.refuse = self.refuse, None
                if not refused:
                    self.settings, self.clock = new, clock
                if again:
                    self._begin()
                else:
                    self.signals = self._make_signals()
                if refused:
                    raise Refused(refused)
            finally:
                self.busy = False


@contextlib.contextmanager
def places():
    """The options of the view for recordings, if there is what makes record_samples"""
    try:
        subprocess.run(["make", "-s", "-C", str(SOFTWARE / "sample_ring")], check=True)
    except (OSError, subprocess.CalledProcessError) as problem:
        print(f"no recordings: {problem}", file=sys.stderr)
        yield []
        return
    # Not in /tmp, which can be in memory
    with tempfile.TemporaryDirectory(prefix="radio-view-demo-", dir="/var/tmp") as name:
        options = []
        for place, rate in (("Small card", 33), ("Large disk", 200)):
            folder = Path(name) / place
            folder.mkdir()
            options += ["--records", f"{place}={folder},{rate}"]
        make_recording(folder)
        yield options


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--listen", default="127.0.0.1:8080", help="ADDRESS:PORT of the page. Default: %(default)s")
    parser.add_argument("--mode", choices=("bands", "wide"), default="bands", help="to begin with. Default: %(default)s")
    parser.add_argument("--lose", type=float, default=0, metavar="S", help="lose a few milliseconds of samples every S seconds")
    parser.add_argument("--fail", type=float, default=0, metavar="S", help="the radio fails after S seconds, and comes again after 5")
    parser.add_argument("--bytes", type=int, default=1 << 27, help="memory for the samples. Default: %(default)s")
    arguments, others = parser.parse_known_args()   # the others are for the view, such as --view-only
    ends = threading.Event()
    for number in (signal.SIGINT, signal.SIGTERM):
        signal.signal(number, lambda *_: ends.set())
    own = contextlib.nullcontext([]) if any(word.startswith("--records") for word in others) else places()
    with tempfile.TemporaryDirectory(prefix="radio-view-demo-", dir="/dev/shm") as name, own as records:
        folder = Path(name)
        print("making samples", flush=True)
        radio = FakeRadio(folder, arguments.bytes, arguments.mode, lose=arguments.lose)
        paths = {"memory": radio.memory, "rings": radio.rings_file, "wide": radio.wide_file, "gps": radio.nmea, "control": radio.control}
        view = subprocess.Popen([sys.executable, "-m", "dsp_coproc_python.radio_view_1_0", "--listen", arguments.listen,
                                 *(word for name, path in paths.items() for word in (f"--{name}", str(path))), *records, *others])
        fails = time.monotonic() + arguments.fail if arguments.fail else math.inf
        try:
            while not ends.wait(0.2) and view.poll() is None:
                if time.monotonic() > fails:
                    radio.close(FAILED)
                    ends.wait(5)
                    radio = FakeRadio(folder, arguments.bytes, arguments.mode, lose=arguments.lose)
                    fails = time.monotonic() + arguments.fail
        finally:
            view.terminate()
            code = view.wait()
            radio.close()
    return code


if __name__ == "__main__":
    sys.exit(main())
