# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Checks of a radio with whatever is in the air, from the ring that usrp_source writes

    python -m dsp_coproc_python.radio_check_1_0 spectrum RING MEMORY --save wide.npz
    python -m dsp_coproc_python.radio_check_1_0 compare wide.npz band0.npz band1.npz band2.npz
    python -m dsp_coproc_python.radio_check_1_0 bluetooth RING MEMORY --channel 38

spectrum: how strong the samples are at each frequency
compare: whether the bands of the channelizer in the radio look like the same frequencies of its wide stream, only stronger by what they should be
bluetooth: how many advertising packets of Bluetooth LE there are, and how many have the right checksum. That is only so if the frequency, the
rate and the order of the samples are right. Such packets come from devices of all people around: they are counted, and nothing of them is kept.
"""
import argparse
import time
from pathlib import Path
from typing import NamedTuple

import numpy as np

from dsp_coproc_python.gnss.ring_samples_1_0 import RingSamples
from dsp_coproc_python.sample_ring_1_0 import SampleRing, SamplesOverwritten

BIN = 40e3              # Hz: all rates of the wide stream and of its bands are a multiple
FULL_SCALE = 32768.0
PIECE = 0.05            # seconds that are read in one go
EDGE = 0.45             # of the rate: the filters keep 90 % of it

ADVERTISING = {37: 2402e6, 38: 2426e6, 39: 2480e6}  # Hz: the channels of Bluetooth LE for advertising
RATE = 5.12e6           # samples a second in which the packets are looked for: the lowest of the bands
SYMBOL = RATE / 1e6     # samples
ACCESS_ADDRESS = 0x8E89BED6
LONGEST = 37            # bytes behind the header


class Spectrum(NamedTuple):
    frequency: np.ndarray  # Hz, of each bin
    mean: np.ndarray       # dB of full scale in each bin
    median: np.ndarray     # the same without what is there only for less than half of the time

    @classmethod
    def of(cls, pieces: list, rate: float, center: float) -> "Spectrum":
        """pieces: complex samples, of the size of 16 bits"""
        size = round(rate / BIN)
        if size * BIN != rate:
            raise ValueError(f"the rate has to be a multiple of {BIN / 1e3} kHz")
        window = np.hanning(size + 1)[:-1]
        scale = 1 / (np.sum(window) * FULL_SCALE)
        powers = np.concatenate([np.abs(np.fft.fft(piece[:len(piece) // size * size].reshape(-1, size) * window) * scale) ** 2 for piece in pieces])
        # The median of the power of noise is its mean times ln 2
        mean, median = (np.fft.fftshift(10 * np.log10(power + 1e-20)) for power in (powers.mean(axis=0), np.median(powers, axis=0) / np.log(2)))
        return cls(center + (np.arange(size) - size // 2) * BIN, mean, median)


class Difference(NamedTuple):
    gain: float     # dB: how much stronger the band is, over all its frequencies
    spread: float   # dB: how much this is different from one frequency to the other
    largest: float  # dB: the largest one of these


def compare(wide: Spectrum, band: Spectrum) -> Difference:
    """By the medians, as what is there for a short time is not the same in both"""
    width = len(band.frequency) * BIN
    inside = np.abs(band.frequency - band.frequency.mean()) < EDGE * width
    # The bins of the two are not at the same frequencies
    difference = band.median[inside] - np.interp(band.frequency[inside], wide.frequency, wide.median)
    middle = float(np.median(difference))
    return Difference(middle, float(np.std(difference)), float(np.abs(difference - middle).max()))


def whitening(channel: int, count: int) -> np.ndarray:
    """Bits that every packet is mixed with"""
    register, bits = [1] + [channel >> n & 1 for n in range(5, -1, -1)], []
    for _ in range(count):
        out = register[6]
        bits.append(out)
        register = [out, *register[:3], register[3] ^ out, *register[4:6]]
    return np.array(bits, np.uint8)


def checksum(bits: np.ndarray) -> np.ndarray:
    """24 bits in the order in which they are sent"""
    state = 0x555555
    for bit in bits.tolist():
        feedback = state >> 23 ^ bit
        state = state << 1 & 0xFFFFFF ^ (0x00065B if feedback else 0)
    return np.array([state >> n & 1 for n in range(23, -1, -1)], np.uint8)


def to_bits(data: bytes) -> np.ndarray:
    return np.unpackbits(np.frombuffer(data, np.uint8), bitorder="little")


# The first bits of each packet: always the same ones
SYNC = np.concatenate([np.array([0, 1] * 4, np.uint8), to_bits(ACCESS_ADDRESS.to_bytes(4, "little"))])


def tune(samples: np.ndarray, rate: float, offset: float) -> np.ndarray:
    """1.6 MHz around this frequency, with RATE"""
    decimation = round(rate / RATE)
    if decimation * RATE != rate:
        raise ValueError(f"the rate has to be a multiple of {RATE / 1e6} MSPS")
    half = 8 * decimation
    n = np.arange(-half, half + 1)
    taps = np.sinc(1.6e6 / rate * n) * np.hamming(len(n))
    mixed = samples * np.exp(-2j * np.pi * offset / rate * np.arange(len(samples)))
    windows = np.lib.stride_tricks.sliding_window_view(mixed, len(taps))[::decimation]
    return np.concatenate([part @ (taps / taps.sum()) for part in np.array_split(windows, max(1, len(windows) // 65536))])


class Found(NamedTuple):
    first: int      # sample of the packet's beginning
    offset: float   # Hz, of the sender's frequency
    data: bytes     # header and what follows
    right: bool     # the checksum is


def packets(samples: np.ndarray, channel: int, similar: float = 0.85) -> list:
    """samples: those of tune(), whose filter the last bit of a packet needs. similar: how much of what has the right beginning, from 0 to 1"""
    turn = np.angle(samples[1:] * np.conj(samples[:-1]))  # frequency, in radians for each sample
    turn = np.convolve(turn, np.ones(5) / 5, "valid")     # over one symbol
    places = np.round(np.arange(len(SYNC) + 8 * (2 + LONGEST + 3)) * SYMBOL).astype(int)
    starts = len(turn) - places[len(SYNC) + 40]
    if starts < 3:
        return []
    sync = 2.0 * SYNC - 1
    sync -= sync.mean()
    product, total, squares = np.zeros((3, starts))
    for bit, place in zip(sync, places):
        part = turn[place:place + starts]
        product += bit * part
        total += part
        squares += part * part
    variance = np.maximum(squares - total * total / len(sync), 1e-12)
    match = product / np.sqrt(variance * np.sum(sync * sync))
    peaks = np.flatnonzero((match[1:-1] > similar) & (match[1:-1] >= match[:-2]) & (match[1:-1] > match[2:])) + 1
    found, free = [], 0
    for start in peaks.tolist():
        if start < free:
            continue
        # The frequency between a 0 and a 1
        level = total[start] / len(sync) - product[start] / np.sum(sync * sync) * (2 * SYNC.mean() - 1)
        behind = start + places[len(SYNC):]
        bits = (turn[behind[behind < len(turn)]] > level).astype(np.uint8)
        bits ^= whitening(channel, len(bits))
        header = np.packbits(bits[:16], bitorder="little")
        size = 8 * (2 + int(header[1]))
        if len(bits) < size + 24 or not 6 <= header[1] <= LONGEST:
            continue
        right = bool(np.array_equal(checksum(bits[:size]), bits[size:size + 24]))
        found.append(Found(start, level * RATE / (2 * np.pi), np.packbits(bits[:size], bitorder="little").tobytes(), right))
        free = start + (places[len(SYNC) + size + 23] if right else 1)
    return found


def pieces_of(ring: SampleRing, seconds: float):
    """Pieces of the newest samples, `seconds` of them together. Those between them are left out if this computer is too slow"""
    done, piece = 0.0, min(PIECE, seconds, 0.5 * ring.capacity / ring.rate)
    while done < seconds:
        source = RingSamples(ring, piece)
        try:
            yield source.read(0, len(source))
        except SamplesOverwritten:
            continue
        done += piece


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("spectrum", "bluetooth"):
        command = commands.add_parser(name)
        command.add_argument("ring", help="file with the numbers of the ring, such as /dev/shm/dsp-coproc-samples")
        command.add_argument("memory", help="with the samples: a device or a file")
        command.add_argument("--seconds", type=float, default=1.0, help="of samples. Default: %(default)s")
    commands.choices["spectrum"].add_argument("--save", type=Path, help="for compare")
    commands.choices["bluetooth"].add_argument("--channel", type=int, choices=ADVERTISING, help="Default: all that are in the samples")
    command = commands.add_parser("compare")
    command.add_argument("wide", type=Path)
    command.add_argument("bands", type=Path, nargs="+")
    arguments = parser.parse_args()
    if arguments.command == "compare":
        wide, *bands = (Spectrum(**np.load(path)) for path in (arguments.wide, *arguments.bands))
        for band in bands:
            print(f"{band.frequency.mean() / 1e6:.3f} MHz: {compare(wide, band)}")
        return
    with SampleRing.open(arguments.ring, arguments.memory) as ring:
        print(f"{ring.rate / 1e6:.3f} MSPS around {ring.center / 1e6:.3f} MHz, {ring.bits} bits; gaps and missing samples: {ring.missing}")
        if arguments.command == "spectrum":
            pieces = list(pieces_of(ring, arguments.seconds))
            level = 10 * np.log10(np.mean([np.mean(np.abs(piece) ** 2) for piece in pieces]) / 2 / FULL_SCALE ** 2)
            spectrum = Spectrum.of(pieces, ring.rate, ring.center)
            print(f"level {level:.1f} dB. MHz, mean and median of the strongest in each 1/16 of the band:")
            for part in np.array_split(np.arange(len(spectrum.frequency)), 16):
                print(f"{spectrum.frequency[part].mean() / 1e6:10.3f} {spectrum.mean[part].max():7.1f} {spectrum.median[part].max():7.1f}")
            if arguments.save:
                np.savez(arguments.save, **spectrum._asdict())
            return
        channels = [arguments.channel] if arguments.channel else [
            channel for channel, frequency in ADVERTISING.items() if abs(frequency - ring.center) + 1e6 <= EDGE * ring.rate]
        begin, count = time.monotonic(), {channel: [] for channel in channels}
        for piece in pieces_of(ring, arguments.seconds):
            for channel, found in count.items():
                found += packets(tune(piece, ring.rate, ADVERTISING[channel] - ring.center), channel)
        for channel, found in count.items():
            right = [packet.offset for packet in found if packet.right]
            print(f"channel {channel}: {len(found)} packets, {len(right)} of them with the right checksum"
                  + (f", {np.median(right) / 1e3:.0f} kHz from where they should be" if right else ""))
        print(f"{arguments.seconds} s of samples in {time.monotonic() - begin:.1f} s")


if __name__ == "__main__":
    main()
