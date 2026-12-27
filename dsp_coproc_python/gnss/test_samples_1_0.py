# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Checks how recordings are read: gzip, parts of a file, and the filter that lowers the rate, with files made here

    python -m unittest dsp_coproc_python.gnss.test_samples_1_0
"""
import gzip
import multiprocessing
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
from scipy.signal import firwin

from dsp_coproc_python.gnss import samples_1_0
from dsp_coproc_python.gnss.samples_1_0 import SC8, SC16, SIGN_SIZE, Recording, real_bits, real_nibbles
from dsp_coproc_python.gnss.search_1_0 import Search
from dsp_coproc_python.gnss.signals_1_0 import GLONASS_L1OF


def glonass_code() -> np.ndarray:
    """511 chips as +1 and -1, from the ICD: x^9 + x^5 + 1, all ones at the start, out of the seventh stage"""
    register, chips = 0b111111111, []  # stage 1 is the lowest bit
    for _ in range(511):
        chips.append(1 - 2 * (register >> 6 & 1))
        register = (register << 1 | (register >> 4 ^ register >> 8) & 1) & 0b111111111
    return np.array(chips)


def tone(frequency: float, rate: float, count: int) -> np.ndarray:
    """Turns are counted first, so that a long tone stays exact"""
    return np.exp(2j * np.pi * (frequency / rate * np.arange(count) % 1))


def sc16(values: np.ndarray) -> bytes:
    return np.stack([values.real, values.imag], axis=1).round().astype("<i2").tobytes()


def _far(source: Recording, queue):
    queue.put(source.read(0, 500))


class Folder(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.rng = np.random.default_rng(3)

    def write(self, name: str, content: bytes) -> Path:
        path = self.folder / name
        path.write_bytes(gzip.compress(content, 1) if name.endswith(".gz") else content)
        return path


class Filter(Folder):
    def gain(self, frequency: float, decimation: int) -> complex:
        """Of a tone at so many times the lower rate, against the tone itself at the times that are left"""
        count = 700 * decimation
        wave = 30000 * tone(frequency / decimation, 1.0, count)
        samples = Recording(self.write("tone.sc16", sc16(wave)), SC16, 1000.0 * decimation, decimation).load().values
        return np.mean((samples / wave[::decimation])[40:-40])

    def test_loss_and_delay(self):
        """No loss and no delay up to 0.43 of the lower rate, and what would be folded back into the band is gone"""
        for decimation in (3, 4, 5, 10):
            for frequency in (0.0, 0.1, -0.25, 0.38, -0.43):
                with self.subTest(decimation=decimation, frequency=frequency):
                    self.assertAlmostEqual(self.gain(frequency, decimation), 1, delta=0.002)
            for frequency in (0.5, -0.5, 0.58, 0.9, -1.2):
                if abs(frequency) < decimation / 2:
                    with self.subTest(decimation=decimation, frequency=frequency):
                        wave = 30000 * tone(frequency / decimation, 1.0, 700 * decimation)
                        path = self.write("tone.sc16", sc16(wave))
                        samples = Recording(path, SC16, 1000.0 * decimation, decimation).load().values[40:-40]
                        self.assertLess(np.abs(samples).max() / 30000, 10 ** (-70 / 20))

    def test_against_a_sum(self):
        """The same as the plain sum over the taps after the mixer, for noise, over the ends of the pieces and of the blocks"""
        rate, center, tune, count = 25e6, 1561.098e6 - 6.25e6, 1561.098e6 + 1234.5, 60000
        raw = self.rng.integers(0, 256, count // 2, np.uint8)
        real = np.stack([raw & 15, raw >> 4], axis=1).ravel().astype(int)
        real = np.where(real > 7, real - 16, real)
        values = self.rng.integers(-128, 128, (count, 2), np.int8)
        files = ((real_nibbles(True), raw.tobytes(), real), (SC8, values.tobytes(), values[:, 0] + 1j * values[:, 1]))
        with mock.patch.object(samples_1_0, "BLOCK", 5000):
            for form, content, wave in files:
                source = Recording(self.write("noise", content), form, rate, 4, center, tune)
                mixed = wave * tone(-(tune - center), rate, count)
                whole = np.convolve(mixed, firwin(257, 0.93 / 4, window=("kaiser", 7.0)), "same")[::4]
                # The sum folds back what is left above the lower rate, 74 dB down. The module leaves that out
                np.testing.assert_allclose(source.load().values, whole, atol=2e-4 * np.abs(wave).std())


class Files(Folder):
    def test_gzip(self):
        """The same as the plain file: in order, back to the beginning and in another process"""
        content = self.rng.integers(0, 256, 2 * 24000, np.uint8).tobytes()
        plain, packed = self.write("a.sc8", content), self.write("a.gz", content)
        with mock.patch.object(samples_1_0, "BLOCK", 1000), mock.patch.object(samples_1_0, "KEPT", 2):
            for decimation, skip in ((1, 0.0), (4, 0.0), (4, 3e-4)):
                with self.subTest(decimation=decimation, skip=skip):
                    a, b = (Recording(path, SC8, 10e6, decimation, seconds=2e-3, skip=skip) for path in (plain, packed))
                    self.assertEqual((len(a), len(b)), (20000 // decimation, 20000 // decimation))
                    for first, count in ((0, 1500), (1500, 2500), (3990, 20), (4600, 300), (0, 3000), (2500, 9)):
                        np.testing.assert_array_equal(a.read(first, count), b.read(first, count))
                    context = multiprocessing.get_context("fork")
                    queue = context.SimpleQueue()
                    child = context.Process(target=_far, args=(b, queue))
                    child.start()
                    np.testing.assert_array_equal(queue.get(), a.read(0, 500))
                    child.join()
                    np.testing.assert_array_equal(b.load().values, a.load().values)

    def test_gzip_goes_through_the_file_once(self):
        """Unpacking is slow, so blocks in order must not begin again, although the filter needs some samples twice"""
        packed = self.write("a.gz", self.rng.integers(0, 256, 2 * 24000, np.uint8).tobytes())
        with mock.patch.object(samples_1_0, "BLOCK", 1000), mock.patch.object(gzip, "open", wraps=gzip.open) as opened:
            Recording(packed, SC8, 10e6, 4, seconds=2.4e-3).load()
        self.assertEqual(opened.call_count, 1)

    def test_gzip_too_short(self):
        content = self.rng.integers(0, 256, 20000, np.uint8).tobytes()
        packed = self.write("a.gz", content)
        with self.assertRaisesRegex(ValueError, "seconds"):
            Recording(packed, SC8, 10e6)
        with self.assertRaisesRegex(ValueError, "ends after 20000 bytes"):
            Recording(packed, SC8, 10e6, seconds=1.1e-3).load()
        packed.write_bytes(packed.read_bytes()[:-3000])
        with self.assertRaisesRegex(ValueError, "not complete"):
            Recording(packed, SC8, 10e6, seconds=1e-3).load()

    def test_skip(self):
        """What is skipped is gone: also half a byte, and time 0 is after it"""
        raw = self.rng.integers(0, 256, 5000, np.uint8)
        path = self.write("a.dat", raw.tobytes())
        whole = Recording(path, real_nibbles(True), 1e6).load().values
        part = Recording(path, real_nibbles(True), 1e6, skip=1001e-6, seconds=2e-3)
        np.testing.assert_array_equal(part.load().values, whole[1001:3001])
        self.assertEqual(len(Recording(path, real_nibbles(True), 1e6, skip=9.5e-3)), 500)
        self.assertEqual(len(Recording(path, real_nibbles(True), 1e6, skip=1.0)), 0)

    def test_mixer_without_decimation(self):
        wave = 20000 * tone(1.2345e6, 10e6, 5000)
        source = Recording(self.write("a.sc16", sc16(wave)), SC16, 10e6, center=1600e6, tune=1601.2345e6)
        np.testing.assert_allclose(source.read(0, 5000), np.full(5000, 20000), atol=2)


class Satellites(Folder):
    def test_glonass_in_two_bits(self):
        """Two channels in the bits of a real file at 53 MHz, at the frequency and the place in the code where they were put"""
        rate, code, count = 53e6, glonass_code(), int(0.03 * 53e6)
        time = np.arange(count) / rate
        wave = self.rng.normal(size=count)
        for channel, doppler, phase in ((-7, 2500.0, 100.25), (5, -1700.0, 400.5)):
            carrier = 1602e6 + 562.5e3 * channel
            chips = phase + 511e3 * (1 + doppler / carrier) * time
            wave += 0.05 * code[chips.astype(int) % 511] * np.cos(2 * np.pi * (carrier + doppler - 1590e6) * time)
        packed = ((np.abs(wave) > 1) * 2 + (wave < 0)).astype(np.uint8) << 4
        path = self.write("a.bin", packed.tobytes())
        source = Recording(path, real_bits(4, 2, SIGN_SIZE), rate, 5, center=1590e6, tune=1602e6)
        search = Search(source, GLONASS_L1OF, 0.02)
        for channel, doppler, phase in ((-7, 2500.0, 100.25), (5, -1700.0, 400.5)):
            found = search.find(channel)
            self.assertAlmostEqual(found.code_phase, phase, delta=0.1)
            self.assertAlmostEqual(found.doppler, doppler, delta=15)
        self.assertIsNone(search.find(0))


if __name__ == "__main__":
    unittest.main()
