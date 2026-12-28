# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

import numpy as np

from dsp_coproc_python.channelizer_1_0 import gnss_channelizer
from dsp_coproc_python.radio_check_1_0 import (ADVERTISING, BIN, FULL_SCALE, RATE, SYNC, Spectrum, checksum, compare, packets, to_bits, tune,
                                               whitening)
from dsp_coproc_python.sample_ring_1_0 import SampleRing

WIDE = 61.44e6


def packet_bits(data: bytes, channel: int) -> np.ndarray:
    bits = to_bits(data)
    bits = np.concatenate([bits, checksum(bits)])
    return np.concatenate([SYNC, bits ^ whitening(channel, len(bits))])


def sent(data: bytes, channel: int, rate: float = WIDE, frequency: float = 0.0) -> np.ndarray:
    """The signal of a sender, of size 1: a frequency of +-250 kHz with soft steps, as Bluetooth LE has it"""
    bits = 2.0 * packet_bits(data, channel) - 1
    symbol = rate / 1e6
    steps = bits[np.minimum((np.arange(int(len(bits) * symbol)) / symbol).astype(int), len(bits) - 1)]
    width = 0.265 * symbol  # of a Gaussian filter with BT = 0.5
    n = np.arange(-int(4 * width), int(4 * width) + 1)
    soft = np.exp(-0.5 * (n / width) ** 2)
    turns = np.cumsum(np.convolve(steps, soft / soft.sum(), "same") * 250e3 + frequency) / rate
    return np.exp(2j * np.pi * turns)


def noise(count: int, size: float, seed: int = 1) -> np.ndarray:
    return size * np.random.default_rng(seed).normal(size=(count, 2)).view(np.complex128)[:, 0]


class Bluetooth(unittest.TestCase):
    PACKETS = [bytes([0x42, 6 + n]) + bytes(range(n, 2 * n + 6)) for n in (0, 9, 20, 31)]

    def test_known_numbers(self):
        """From others, because what is sent here is made with the same functions"""
        # The catalogue of CRC algorithms has CRC-24/BLE with 0xC25A56 for these characters, the first bit sent being the lowest one
        self.assertEqual(int("".join(map(str, checksum(to_bits(b"123456789"))[::-1])), 2), 0xC25A56)
        # The beginning of the usual table for channel 37
        self.assertEqual(np.packbits(whitening(37, 128), bitorder="little").tobytes().hex(), "8dd257a13da766b0753111489677f8e3")

    def test_packets(self):
        """At the edge of the wide stream, with a sender that is off by 60 kHz"""
        for channel in ADVERTISING:
            samples = noise(300000, 0.05, channel)
            for n, data in enumerate(self.PACKETS):
                signal = sent(data, channel, frequency=20e6 + 60e3)
                samples[5000 + 70001 * n:][:len(signal)] += signal
            found = packets(tune(samples, WIDE, 20e6), channel)
            self.assertEqual([(packet.data, packet.right) for packet in found], [(data, True) for data in self.PACKETS])
            for packet in found:
                self.assertLess(abs(packet.offset - 60e3), 15e3)

    def test_wrong_ones(self):
        """Another channel, a bit that is wrong, noise alone, and samples in the wrong order"""
        signal = sent(self.PACKETS[2], 38, RATE)
        samples = noise(4000, 0.05)
        samples[500:500 + len(signal)] += signal
        samples = tune(samples, RATE, 0.0)  # 8 samples shorter in front
        self.assertEqual([packet.right for packet in packets(samples, 38)], [True])
        self.assertNotIn(True, [packet.right for packet in packets(samples, 37)])
        broken = samples.copy()
        broken[492 + round(100 * RATE / 1e6):][:5] = np.conj(broken[492 + round(100 * RATE / 1e6):][:5])
        self.assertNotIn(True, [packet.right for packet in packets(broken, 38)])
        swapped = samples.copy()
        swapped[1000:1010], swapped[1010:1020] = samples[1010:1020], samples[1000:1010]
        self.assertNotIn(True, [packet.right for packet in packets(swapped, 38)])
        self.assertEqual(packets(noise(500000, 1.0), 38), [])
        self.assertEqual(packets(noise(100, 1.0), 38), [])


class Channelized(unittest.TestCase):
    """The same air as a wide stream, and in the bands of the channelizer"""

    @classmethod
    def setUpClass(cls):
        cls.channelizer, cls.center = gnss_channelizer(), 2426e6
        cls.count, cls.size = 60 * cls.channelizer.period, 1000.0
        # A floor that is not flat, so that a band at the wrong place would be noticed
        shape = 1 + 0.5 * np.sin(2 * np.pi * np.fft.fftfreq(cls.count) * 9)
        cls.air = np.fft.ifft(np.fft.fft(noise(cls.count, 0.3)) * shape)

    def through(self, air: np.ndarray) -> list:
        """Of each band, all of its samples"""
        samples = np.rint(air * self.size)
        blocks = self.channelizer.model(samples.real.astype(int), samples.imag.astype(int))
        return [band.reshape(-1) for band in self.channelizer.split(blocks)]

    def test_packets_in_every_band(self):
        for number, channel in enumerate(self.channelizer.channels):
            air = self.air.copy()
            for n, data in enumerate(Bluetooth.PACKETS):
                signal = sent(data, 38, frequency=channel.frequency - 40e3)
                air[30000 + 100003 * n:][:len(signal)] += 4 * signal
            band = self.through(air)[number]
            found = packets(tune(band, WIDE / channel.decimation, 0.0), 38)
            self.assertEqual([packet.data for packet in found if packet.right], Bluetooth.PACKETS)

    def test_spectra(self):
        wide = Spectrum.of([self.air * self.size], WIDE, self.center)
        self.assertEqual((len(wide.frequency), wide.frequency[1] - wide.frequency[0]), (1536, BIN))
        for band, channel, gain in zip(self.through(self.air), self.channelizer.channels, (6.02, 12.04, 6.02)):
            rate, center = WIDE / channel.decimation, self.center + channel.frequency
            # A bin of the band has the same width as one of the wide stream, so the noise in it is only stronger by the channel's gain
            right = compare(wide, Spectrum.of([band], rate, center))
            self.assertAlmostEqual(right.gain, gain, delta=0.3)
            self.assertLess(right.spread, 0.8)
            wrong = compare(wide, Spectrum.of([band], rate, center + 5e6 if channel.frequency < 0 else center - 5e6))
            self.assertGreater(wrong.spread, 1.5 * right.spread)

    def test_level(self):
        """A tone of full scale is 0 dB, wherever it is"""
        tone = FULL_SCALE * np.exp(2j * np.pi * 3e6 / WIDE * np.arange(153600))
        spectrum = Spectrum.of([tone], WIDE, self.center)
        self.assertAlmostEqual(spectrum.mean.max(), 0.0, places=3)
        self.assertEqual(spectrum.frequency[spectrum.mean.argmax()], self.center + 3e6)


class Program(unittest.TestCase):
    """With a ring that runs"""

    def test_all(self):
        with tempfile.TemporaryDirectory(dir="/dev/shm") as folder:
            ring = SampleRing.create(f"{folder}/ring", f"{folder}/memory", RATE, 2426.1e6, 1 << 14, 8, 1 << 23)
            self.addCleanup(ring.close)
            signal = noise(10240, 0.02)
            packet = sent(Bluetooth.PACKETS[3], 38, RATE, -100e3)
            signal[100:100 + len(packet)] += packet
            values = np.rint(signal * 8000).view(float).astype(np.int16)
            stop = threading.Event()

            def write():
                while not stop.wait(0.002):  # 1 packet each time
                    ring.write(values)

            thread = threading.Thread(target=write)
            thread.start()
            try:
                def run(*arguments):
                    return subprocess.run([sys.executable, "-m", "dsp_coproc_python.radio_check_1_0", *arguments], stdout=subprocess.PIPE, text=True,
                                          check=True, timeout=60).stdout

                output = run("bluetooth", f"{folder}/ring", f"{folder}/memory", "--seconds", "0.2")
                self.assertRegex(output, r"channel 38: \d\d+ packets, \d\d+ of them with the right checksum, -?\d kHz from")
                output = run("spectrum", f"{folder}/ring", f"{folder}/memory", "--seconds", "0.2", "--save", f"{folder}/one.npz")
                self.assertIn("5.120 MSPS around 2426.100 MHz, 8 bits", output)
            finally:
                stop.set()
                thread.join()
            output = run("compare", f"{folder}/one.npz", f"{folder}/one.npz")
            self.assertIn("2426.080 MHz: Difference(gain=0.0, spread=0.0, largest=0.0)", output)
            self.assertTrue(Path(f"{folder}/one.npz").exists())


if __name__ == "__main__":
    unittest.main()
