# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Checks the parts of the GNSS receiver with signals made here, so without a recording and without the codes of Galileo

    python -m unittest dsp_coproc_python.gnss.test_gnss_1_0

The receiver as a whole is in test_receiver_1_0, and each decoder has a file of its own.
"""
import datetime
import hashlib
import json
import os
import pickle
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

import numpy as np

from dsp_coproc_python.gnss import codes_1_0 as codes
from dsp_coproc_python.gnss import inav_1_0, lnav_1_0, orbits_1_0, samples_1_0, search_1_0, tracking_1_0
from dsp_coproc_python.gnss.inav_1_0 import crc_24q, words
from dsp_coproc_python.gnss.lnav_1_0 import GPS_PARITY
from dsp_coproc_python.gnss.orbits_1_0 import EARTH_RATE, KeplerOrbit, Orbits, orbit_file, orbit_files
from dsp_coproc_python.gnss.position_1_0 import TROPOSPHERE, Fix, Sent, from_geodetic, geodetic, ionosphere, look, solve
from dsp_coproc_python.gnss.recordings_1_0 import RECORDINGS
from dsp_coproc_python.gnss.samples_1_0 import SC8, SC16, SIGN_SIZE, Recording, Samples, real_bits, real_nibbles
from dsp_coproc_python.gnss.search_1_0 import Found, Search, false_chance
from dsp_coproc_python.gnss.signals_1_0 import (BEIDOU_B1C, BEIDOU_B1I, DATA, GALILEO_E1, GLONASS_L1OF, GPS_L1CA, L1, PILOT, PROMPT,
                                                    SIGNALS, SPEED_OF_LIGHT, Key)
from dsp_coproc_python.gnss.tracking_1_0 import Channel, follow, follow_all

RATE = 5.12e6
DATA_FOLDER = Path(__file__).resolve().parents[2] / "test_data"
MEASURED = json.loads((DATA_FOLDER / "gnss_measured.json").read_text())  # in the recording, see test_data/README.md
PLACE = np.array(MEASURED["place"])


def bits_of(value: int, count: int) -> list:
    return [value >> n & 1 for n in range(count - 1, -1, -1)]


def octal(chips) -> str:
    return "".join(str(4 * a + 2 * b + c) for a, b, c in np.reshape(chips, (-1, 3)))


class Codes(unittest.TestCase):
    def test_beidou_against_the_tables(self):
        """The first and the last 24 chips, from tables 5-2, 5-3 and 5-4 of the ICD"""
        for code, first, last in ((codes.beidou_b1c("data", 1), "53773116", "42711657"),
                                  (codes.beidou_b1c("data", 63), "27571255", "47160627"),
                                  (codes.beidou_b1c("pilot", 1), "71676756", "13053205"),
                                  (codes.beidou_b1c("pilot", 34), "37137206", "47647044"),
                                  (codes.beidou_b1c_secondary(1), "27516364", "67377026"),
                                  (codes.beidou_b1c_secondary(49), "02226642", "74310663")):
            self.assertEqual((octal(code[:24]), octal(code[-24:])), (first, last))

    def test_beidou_checksum(self):
        """Made when the first and the last 24 chips of all codes had been compared with the tables"""
        checksum = hashlib.sha256()
        for code in (lambda prn: codes.beidou_b1c("data", prn), lambda prn: codes.beidou_b1c("pilot", prn), codes.beidou_b1c_secondary):
            for prn in range(1, 64):
                checksum.update(bytes(code(prn)))
        self.assertEqual(checksum.hexdigest(), "437d8ac21ffacd5368d181d2c873986eb4983e4fe33e73967e8ffe9a5cb9db4d")

    def test_galileo_secondary(self):
        self.assertEqual(int("".join(map(str, codes.galileo_e1_secondary(1))) + "000", 2), 0x380AD90)

    def test_galileo_file(self):
        rng = np.random.default_rng(1)
        table = {(c, prn): rng.integers(0, 2, 4092) for c in "BC" for prn in range(1, 51)}
        lines = [f"E1{c}__Code_No_{prn:02d};" + "".join(f"{int(''.join(map(str, nibble)), 2):X}" for nibble in chips.reshape(-1, 4))
                 for (c, prn), chips in table.items()]
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, GNSS_DATA=folder):
            with self.assertRaisesRegex(FileNotFoundError, "fetch_gnss_data"):
                codes.galileo_e1("B", 1)
            Path(folder, codes.GALILEO_FILE).write_text("\n".join(lines) + "\n")
            np.testing.assert_array_equal(codes.galileo_e1("C", 36), table["C", 36])
            np.testing.assert_array_equal(codes.galileo_e1("B", 1), table["B", 1])


class Table(unittest.TestCase):
    def test_signals(self):
        self.assertEqual([(s.system, min(s.prns), max(s.prns), s.period) for s in (GPS_L1CA, GALILEO_E1, BEIDOU_B1C)],
                         [("G", 1, 32, 1e-3), ("E", 1, 36, 4e-3), ("C", 19, 50, 10e-3)])
        with mock.patch.object(codes, "_galileo_table", return_value={("B", 5): np.array([0, 1]), ("C", 5): np.array([1, 0])}):
            np.testing.assert_array_equal(GALILEO_E1.replicas(5), [[1, -1, -1, 1], [-1, 1, 1, -1]])  # data, pilot
        np.testing.assert_array_equal(GPS_L1CA.replicas(1)[0, :8], [-1, -1, -1, -1, 1, 1, 1, 1])

    def test_names(self):
        """Two signals of a satellite have different keys, and the same satellite. The keys also hold in another process"""
        self.assertEqual(set(SIGNALS), {signal.name for signal in SIGNALS.values()})
        self.assertNotEqual(BEIDOU_B1I.key(24), BEIDOU_B1C.key(24))
        self.assertEqual((BEIDOU_B1I.satellite(24), BEIDOU_B1C.satellite(24)), ("C24", "C24"))
        self.assertEqual(pickle.loads(pickle.dumps(BEIDOU_B1C)).key(24), Key("BeiDou B1C", 24))
        self.assertEqual([signal.clock_name for signal in SIGNALS.values()], ["G", "E", "C", "B1I", "R"])

    def test_carriers(self):
        self.assertEqual([GLONASS_L1OF.carrier_of(channel) for channel in (-7, 0, 6)], [1598.0625e6, 1602e6, 1605.375e6])
        self.assertEqual([GLONASS_L1OF.satellite(channel) for channel in (-7, 0, 6)], ["R-7", "R+0", "R+6"])
        self.assertEqual({GPS_L1CA.carrier_of(1), GPS_L1CA.carrier_of(32)}, {L1})

    def test_glonass_code(self):
        """The ICD says how it starts. As a sequence of maximum length it is unlike itself at all other places"""
        code = codes.glonass_l1of()
        self.assertEqual("".join(map(str, code[:9])), "111111100")
        signs = 1 - 2 * code.astype(int)
        self.assertEqual({int(signs @ np.roll(signs, n)) for n in range(1, 511)}, {-1})


class Files(unittest.TestCase):
    def test_lower_rate(self):
        """Sample n is sample 3 n of the file, also across the blocks and with half a sample too many"""
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(samples_1_0, "BLOCK", 1000):
            path = Path(folder, "tone.sc16")
            tone = 20000 * np.exp(2j * np.pi * 400e3 / 15.36e6 * np.arange(9000))
            path.write_bytes(np.stack([tone.real, tone.imag], axis=1).round().astype("<i2").tobytes() + b"12")
            samples = Samples.from_sc16(path, 15.36e6, 3)
            self.assertEqual((len(samples), samples.rate), (3000, 5.12e6))
            np.testing.assert_allclose(samples.values[30:-30], tone[::3][30:-30], atol=20)
            np.testing.assert_allclose(Samples.from_sc16(path, 15.36e6).values, tone, atol=1)

    def test_piece_by_piece(self):
        """A Recording gives the same as all of it in memory, and keeps only a few blocks"""
        rng = np.random.default_rng(8)
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(samples_1_0, "BLOCK", 1000):
            path = Path(folder, "noise.sc8")
            path.write_bytes(rng.integers(0, 256, 2 * 24001, np.uint8).tobytes())
            for decimation, tune in ((1, None), (4, None), (4, L1 + 1.2e6), (1, L1 - 1e6)):
                with self.subTest(decimation=decimation, tune=tune):
                    source = Recording(path, SC8, 10e6, decimation, tune=tune)
                    whole = source.load()
                    self.assertEqual((len(whole), whole.rate, whole.center), (24001 // decimation, 10e6 / decimation, tune or L1))
                    for first, count in ((0, 10), (995, 10), (2100, 2500), (10, 5), (len(source) - 5, 100), (len(source), 5)):
                        np.testing.assert_array_equal(source.read(first, count), whole.values[first:first + count])
                        self.assertLessEqual(len(source.blocks), samples_1_0.KEPT)
            self.assertEqual(len(Recording(path, SC8, 10e6, seconds=1e-3)), 10000)

    def test_real_samples(self):
        """Two bands in the bits of one file, below a mixer of 1590 MHz and above it, as in the recording of NTLab"""
        rate = 53e6
        time = np.arange(60000) / rate
        low = np.cos(2 * np.pi * (-14.58e6 + 3000) * time + 0.4) + 0.1   # 3 kHz above L1
        high = np.cos(2 * np.pi * (12e6 + 562.5e3) * time - 1.0) + 0.1   # channel 1 of GLONASS
        packed = sum(((np.abs(x) > 0.6) * 2 + (x < 0)).astype(np.uint8) << shift for x, shift in ((low, 6), (high, 4)))
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(samples_1_0, "BLOCK", 5000):
            path = Path(folder, "two.bin")
            path.write_bytes(packed.tobytes())
            for shift, tune, tone, phase in ((6, L1, L1 + 3000, 0.4), (4, 1602e6, 1602.5625e6, -1.0)):
                samples = Recording(path, real_bits(shift, 2, SIGN_SIZE), rate, 5, center=1590e6, tune=tune).load()
                time = np.arange(len(samples)) / samples.rate
                turned = samples.values * np.exp(-2j * np.pi * (tone - samples.center) * time)
                self.assertGreater(abs(turned.mean()), 0.8)
                self.assertAlmostEqual(np.angle(turned.mean()), phase, delta=0.02)
                for part in turned[50:-50].reshape(-1, 100):
                    self.assertAlmostEqual(np.angle(part.mean()), phase, delta=0.1)

    def test_formats(self):
        raw = np.array([0x8F, 0x71], np.uint8)
        np.testing.assert_array_equal(real_nibbles(True).unpack(raw), [-1, -8, 1, 7])
        np.testing.assert_array_equal(real_nibbles(False).unpack(raw), [-8, -1, 7, 1])
        np.testing.assert_array_equal(real_bits(4, 2, SIGN_SIZE).unpack(np.array([0x00, 0x1F, 0x20, 0xF0], np.uint8)), [1, -1, 3, -3])
        np.testing.assert_array_equal(SC8.unpack(np.array([1, 255], np.uint8)), [1 - 1j])
        np.testing.assert_array_equal(SC16.unpack(np.array([1, 0, 0, 128], np.uint8)), [1 - 32768j])

    def test_known_recordings(self):
        """Each signal gets the band that it is in, wide enough and with a whole number of samples in a period of the code"""
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "recording")
            path.write_bytes(bytes(1000000))
            for name, known in RECORDINGS.items():
                sources = known.sources(path, skip=0.001)
                for signal, source in sources.items():
                    with self.subTest(name, signal=signal.name):
                        self.assertAlmostEqual(source.rate * signal.period % 1, 0)
                        self.assertEqual(source.skipped, round(known.bands[0].rate * 0.001))
                        far = max(abs(signal.carrier_of(prn) - source.center) for prn in (signal.prns[0], signal.prns[-1]))
                        # The channel 7 of GLONASS is not in use, and -7 the farthest one
                        self.assertLess(far + signal.chip_rate, 0.5 * source.rate)

    def test_known_layouts(self):
        """What two bytes of each recording mean, how far each signal is moved, and what is left out at the start"""
        for name, raw, signal, values, shift, skipped in (
                ("test-data", [1, 0, 255, 255], GPS_L1CA, [1 - 1j], 0, 0), ("links", [1, 255], GALILEO_E1, [1 - 1j], 0, 10_000_000),
                ("ntlab", [0xC0, 0x40], GPS_L1CA, [-3, -1], -14.58e6, 0), ("ntlab", [0xC0, 0x20], GLONASS_L1OF, [1, 3], 12e6, 0),
                ("sjtu-b1", [0x1F, 0x78], BEIDOU_B1I, [-1, 1, -8, 7], 6.25e6, 0)):
            with self.subTest(name, signal=signal.name), tempfile.TemporaryDirectory() as folder:
                path = Path(folder, "recording")
                path.touch()
                os.truncate(path, 150_000_000)
                source = RECORDINGS[name].sources(path)[signal]
                np.testing.assert_array_equal(source.form.unpack(np.array(raw, np.uint8)), values)
                self.assertEqual((round(source.shift * source.rate * source.decimation), source.skipped), (shift, skipped))

    def test_git_lfs(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "x.sc16")
            path.write_text("version https://git-lfs.github.com/spec/v1\noid sha256:00\nsize 1\n")
            with self.assertRaisesRegex(ValueError, "git lfs pull"):
                Samples.from_sc16(path, 15.36e6)


class Signals(unittest.TestCase):
    """From samples to code phase and carrier phase"""

    @staticmethod
    def make(signal, prn, seconds, carrier, start, secondary=0, cn0=48.0, seed=1, center=None, rate=RATE):
        """(samples, chips sent since a start of the secondary code at each sample)"""
        rng = np.random.default_rng(seed)
        n = np.arange(int(seconds * rate))
        time = n / rate
        turns = carrier * time + 0.2 * time ** 2  # the frequency grows by 0.4 Hz each second
        chips = secondary * signal.chips + start + signal.chip_rate * time + turns * signal.chip_rate / signal.carrier_of(prn)
        half = np.floor(chips * 2).astype(np.int64)
        replicas = signal.replicas(prn)
        period = half // replicas.shape[1]
        codes_now = replicas[:, half % replicas.shape[1]]
        data = rng.choice([-1, 1], 1000)[(period // 20 if signal.period == 1e-3 else period) % 1000]
        baseband = codes_now[DATA] * data
        if signal.pilot is not None:
            signs = signal.secondary_signs(prn)
            baseband = 0.5 * baseband + 0.87j * codes_now[PILOT] * signs[period % len(signs)]
        noise = np.sqrt(rate / 10 ** (cn0 / 10) / 2)
        center = center or signal.carrier_of(prn)
        x = baseband * np.exp(2j * np.pi * (0.3 + turns + (signal.carrier_of(prn) - center) * time))
        x += noise * (rng.standard_normal(len(n)) + 1j * rng.standard_normal(len(n)))
        return Samples(x, rate, center), chips

    def check(self, track, chips, limit):
        for part in (0.6, 0.9):
            sample = round(part * len(chips))
            error = track.chips(sample) - chips[sample]
            whole = round(error / track.signal.chips) * track.signal.chips  # which period the first record is, is not known
            self.assertLess(abs(error - whole), limit)

    def test_gps(self):
        samples, chips = self.make(GPS_L1CA, 7, 1.5, -2345.0, 700.3)
        search = Search(samples, GPS_L1CA, 0.02)
        found = search.find(7)
        self.assertLess(abs(found.doppler + 2345), 3)
        self.assertLess(abs(found.code_phase - 700.3), 0.2)
        self.assertIsNone(search.find(8))
        track = follow(samples, GPS_L1CA, 7, found)
        self.assertGreater(track.locks.min(), 0.9)
        self.assertLess(abs(track.cn0 - 48), 1)
        self.check(track, chips, 0.03)

    def test_beidou_with_its_secondary_code(self):
        signal = BEIDOU_B1C
        samples, chips = self.make(signal, 30, 5.0, 1510.0, 9000.2, secondary=1650)
        found = Search(samples, signal, 0.2).find(30, 1500, 100)
        self.assertLess(abs(found.doppler - 1510), 3)
        track = follow(samples, signal, 30, found)
        self.assertEqual(track.secondary, 1651)  # the first record starts with the next period
        # With the secondary code the sign is known as well
        self.assertGreater(track.sums[20:, PROMPT].real.min(), 0)
        self.assertLess(abs(track.cn0 - 48 - 20 * np.log10(0.87)), 0.7)
        self.check(track, chips, 0.02)

    def test_side_peak(self):
        """Half a chip away BOC(1,1) has a peak too, which the loops have to leave"""
        signal = BEIDOU_B1C
        samples, chips = self.make(signal, 30, 5.0, 1510.0, 9000.2, secondary=3)
        for wrong in (-0.5, 0.5):
            with self.subTest(wrong=wrong):
                track = follow(samples, signal, 30, Found(99.0, 9000.2 + wrong, 1511.0))
                self.check(track, chips, 0.03)

    def test_loops_from_a_wrong_start(self):
        samples, chips = self.make(GPS_L1CA, 7, 4.0, -2345.0, 700.3, cn0=60)
        track = follow(samples, GPS_L1CA, 7, Found(99.0, 700.3 + 0.15, -2335.0))
        self.assertLess(abs(track.doppler[-1] + 2345 - 0.4 * 4), 0.5)
        # What is measured is right long before the loops are there
        time = track.first / RATE
        error = track.code_phase + (np.arange(len(time)) + 1) * 1023 - chips[track.first]
        self.assertLess(abs(np.mean(error[50:150])), 0.02)
        for second in (2.5, 3.5):
            sample = round(second * RATE)
            error = track.chips(sample) - chips[sample]
            self.assertLess(abs((error + 511) % 1023 - 511), 0.006)

    def test_all_bits(self):
        """The sums have 32 bits. The loops must not round what they add up to that"""
        samples, chips = self.make(GPS_L1CA, 7, 3.0, 4500.0, 700.3, cn0=90)
        track = follow(samples, GPS_L1CA, 7, Found(99.0, 700.3, 4500.0))
        time = track.first / RATE
        error = track.turns - (4500 * time + 0.2 * time ** 2)
        self.assertLess(np.ptp(error[1500:]), 0.01)
        self.check(track, chips, 0.0005)

    def test_search_follows_the_code(self):
        """In half a second at +5000 Hz it moves by 1.6 chips"""
        samples, _ = self.make(GPS_L1CA, 7, 1.0, 5000.0, 700.3, cn0=36)
        self.assertLess(abs(Search(samples, GPS_L1CA, 0.5).find(7, 5000, 500).code_phase - 700.3), 0.5)

    def test_weak_beidou(self):
        signal = BEIDOU_B1C
        for seed in range(4):
            samples, _ = self.make(signal, 30, 1.1, 1510.0, 9000.2, secondary=3, cn0=27, seed=seed)
            self.assertLess(abs(Search(samples, signal, 0.5).find(30, 1530, 50).doppler - 1510), 4)

    def test_false_chance(self):
        """Against drawn powers: noise in each block, and a part that is the same in all blocks and as random over the places"""
        rng = np.random.default_rng(5)
        count = 400000
        for blocks, other in ((20, 0.0), (20, 0.1), (100, 0.0), (100, 0.09), (200, 0.3)):
            steady = np.sqrt(other * rng.exponential(size=count))
            powers = np.zeros(count)
            for _ in range(blocks):
                powers += (steady + rng.normal(0, np.sqrt(0.5), count)) ** 2 + rng.normal(0, np.sqrt(0.5), count) ** 2
            powers /= powers.mean()
            for part in (1e-2, 1e-3):
                with self.subTest(blocks=blocks, other=other, part=part):
                    self.assertLess(abs(false_chance(np.quantile(powers, 1 - part), powers.std(), blocks, 1) / part - 1), 0.2)
        # What a strong satellite does to its own spread hides neither itself nor gives a number that is none
        self.assertLess(false_chance(130.0, 1.7, 100, 10 ** 7), 1e-40)
        self.assertEqual(false_chance(1000.0, 0.0, 500, 10 ** 7), 0)

    def test_strong_neighbours(self):
        """Their codes fit a little to each other one, at the same place in each block. That is no satellite, but a weak one still is"""
        rate, strong = 2.048e6, {3: 4100.0, 9: -2900.0}
        values = self.make(GPS_L1CA, 7, 0.5, 1700.0, 700.3, cn0=40, rate=rate)[0].values
        for prn, carrier in strong.items():
            values = values + self.make(GPS_L1CA, prn, 0.5, carrier, 31.7 * prn, cn0=150, rate=rate, seed=prn)[0].values * 10 ** (13 / 20)
        search = Search(Samples(values, rate), GPS_L1CA, 0.1)
        self.assertLess(abs(search.find(7).doppler - 1700), 5)
        others = [prn for prn in range(1, 21) if prn != 7 and prn not in strong]
        self.assertEqual([prn for prn in others if search.find(prn)], [])
        with mock.patch.object(search_1_0, "ALLOWED", np.inf):  # in standard deviations they are as strong as a satellite
            self.assertGreater(max(search.find(prn).strength for prn in others), 9)

    def test_pulse(self):
        """A strong one in a few blocks does not hide a satellite that is in all of them"""
        samples, _ = self.make(GPS_L1CA, 7, 1.0, -2345.0, 700.3, cn0=42)
        pulse = np.random.default_rng(6).normal(size=(2, int(3e-3 * RATE))) * 10 * samples.values.std()
        values = samples.values.copy()
        values[:pulse.shape[1]] += pulse[0] + 1j * pulse[1]
        self.assertLess(abs(Search(Samples(values, RATE), GPS_L1CA, 0.02).find(7).doppler + 2345), 5)

    def test_data_and_pilot(self):
        """Both count: a satellite is found by either of them, here because the other one has the code of another PRN"""
        signal = BEIDOU_B1C
        samples, _ = self.make(signal, 30, 1.0, 1510.0, 9000.2, secondary=3, cn0=42)
        for name in ("data", "pilot"):
            with self.subTest(name):
                other = replace(signal, **{name: lambda prn, code=getattr(signal, name): code(prn + 1)})
                self.assertLess(abs(Search(samples, other, 0.2).find(30, 1500, 100).code_phase - 9000.2), 0.2)

    def test_late_sums(self):
        """Later than the FPGA will give them: 60 ms. With the usual bandwidth, for which loops that correct the
        same error again until the next sums come would be far too fast"""
        samples, chips = self.make(GPS_L1CA, 7, 4.0, -2345.0, 700.3)
        track = follow(samples, GPS_L1CA, 7, Found(99.0, 700.25, -2343.0), late=59)
        self.assertGreater(track.locks.min(), 0.95)
        self.check(track, chips, 0.03)
        samples, chips = self.make(BEIDOU_B1C, 30, 5.0, 1510.0, 9000.2, secondary=1650)
        track = follow(samples, BEIDOU_B1C, 30, Found(99.0, 9000.2 + 0.5, 1511.0), late=5)
        self.assertEqual(track.secondary, 1651)
        self.assertGreater(track.sums[-300:, PROMPT].real.min(), 0)
        self.check(track, chips, 0.03)

    def test_beside_the_centre(self):
        """Two satellites of GLONASS with the same code on different channels, in a recording of the whole band"""
        signal = GLONASS_L1OF
        a, chips_a = self.make(signal, 3, 1.5, -1800.0, 300.3, center=1602e6)
        b, chips_b = self.make(signal, -2, 1.5, 2500.0, 77.7, center=1602e6, seed=2)
        samples = Samples(a.values + b.values, RATE, 1602e6)
        search = Search(samples, signal, 0.02)
        found = {prn: search.find(prn) for prn in (3, -2, 1)}
        self.assertIsNone(found.pop(1))
        self.assertLess(abs(found[3].doppler + 1800), 3)
        self.assertLess(abs(found[-2].doppler - 2500), 3)
        tracks = follow_all(samples, [(signal, prn, f) for prn, f in found.items()])
        for track, chips in zip(tracks, (chips_a, chips_b)):
            self.check(track, chips, 0.02)
        self.assertEqual([track.key for track in tracks], [("GLONASS L1OF", 3), ("GLONASS L1OF", -2)])

    def test_wider_carrier_loop(self):
        """A signal with a long period of the code gets less than asked for"""
        samples = Samples(np.zeros(1000), RATE)
        widths = [Channel(signal, 20, samples, Found(9.0, 0.0, 0.0), 40).bandwidth for signal in (GPS_L1CA, BEIDOU_B1C)]
        np.testing.assert_allclose(widths, [40, 12])

    def test_side_by_side(self):
        """Many satellites through a file block by block, or each one alone in memory: the same, to the last bit"""
        samples, _ = self.make(GPS_L1CA, 7, 1.0, -2345.0, 700.3)
        values = np.stack([samples.values.real, samples.values.imag], axis=1)
        jobs = [(GPS_L1CA, 7, Found(99.0, 700.3, -2345.0)), (BEIDOU_B1C, 30, Found(9.0, 5.0, 100.0)), (GPS_L1CA, 8, Found(9.0, 9.0, 0.0))]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "x.sc16")
            path.write_bytes((values * 1000).round().astype("<i2").tobytes())
            memory = Samples.from_sc16(path, RATE)
            for late in (0, 7):
                with mock.patch.object(samples_1_0, "BLOCK", 60000), mock.patch.object(tracking_1_0, "BLOCK", 60000):
                    tracks = follow_all(Recording(path, SC16, RATE), jobs, late)
                for track, job in zip(tracks, jobs):
                    alone = follow(memory, *job, late)
                    for name in ("first", "code_phase", "doppler", "turns", "sums"):
                        np.testing.assert_array_equal(getattr(track, name), getattr(alone, name))

    def test_false_find(self):
        """Without a satellite the loops give up after the first second that counts, and nothing of it is used"""
        rate = 2.048e6
        rng = np.random.default_rng(3)
        noise = Samples(rng.normal(size=int(7.5 * rate)) + 1j * rng.normal(size=int(7.5 * rate)), rate)
        track = follow(noise, GPS_L1CA, 7, Found(8.0, 700.3, -2345.0))
        self.assertEqual(len(track.first), 3000)
        self.assertEqual(track.good, slice(1000, 1000))
        self.assertFalse(track.follows(2.5 * rate))
        self.assertEqual(track.cn0, 0)

    def test_lost(self):
        """Noise, zeros, or 100 ms that are missing: the satellite is good until then, and no longer"""
        rate = 2.048e6
        samples, _ = self.make(GPS_L1CA, 7, 8.0, -2345.0, 700.3, rate=rate)
        half = len(samples) // 2
        noise = self.make(GPS_L1CA, 8, 4.0, 3000.0, 1.0, cn0=30, rate=rate)[0].values
        for name, values in (("noise", np.concatenate([samples.values[:half], noise])),
                             ("zeros", np.concatenate([samples.values[:half], 0 * noise])),
                             ("gap", np.concatenate([samples.values[:half], samples.values[half + int(0.1 * rate):]]))):
            with self.subTest(name):
                track = follow(Samples(values, rate, samples.center), GPS_L1CA, 7, Found(99.0, 700.3, -2345.0))
                self.assertTrue(track.follows(2.5 * rate))
                self.assertFalse(track.follows(4.5 * rate))
                with self.assertRaisesRegex(ValueError, "not followed"):
                    track.chips(6 * rate)
        values = samples.values.copy()
        values[half:half + 4096] = 0  # two records without anything
        self.assertTrue(follow(Samples(values, rate, samples.center), GPS_L1CA, 7, Found(99.0, 700.3, -2345.0)).follows(6 * rate))


def gps_words(time: int, subframes: int, rng) -> list:
    bits = [0, 0]
    for n in range(subframes):
        count = (time // 6 + n + 1) % 100800
        for word in range(10):
            data = rng.integers(0, 2, 24).tolist()
            if word == 0:
                data[:8] = [1, 0, 0, 0, 1, 0, 1, 1]
            if word == 1:
                data[:22] = [*bits_of(count, 17), 0, 0, *bits_of((time // 6 + n) % 100800 % 5 + 1, 3)]
            before = bits[-2:]
            bits += [bit ^ before[1] for bit in data]
            bits += [(before[last] + sum(data[k - 1] for k in used)) % 2 for last, used in GPS_PARITY]
    return bits[2:]


def galileo_part(bits: list) -> list:
    """114 bits and 6 of 0 to 250 symbols"""
    register, symbols = 0, []
    for bit in [*bits, *[0] * 6]:
        register = register >> 1 | bit << 6
        a, b = ((register & generator).bit_count() & 1 for generator in (0o171, 0o133))
        symbols += [a, 1 - b]
    return [0, 1, 0, 1, 1, 0, 0, 0, 0, 0, *np.reshape(symbols, (30, 8)).T.ravel()]


class Navigation(unittest.TestCase):
    def test_gps_time(self):
        rng = np.random.default_rng(3)
        bits = gps_words(345600, 3, rng)[250:]  # the recording starts within a subframe
        sums = np.repeat(1 - 2 * np.array(bits), 20)[7:] + rng.normal(0, 0.5, len(bits) * 20 - 7)
        for sign in (1, -1):
            marks = lnav_1_0.time_marks(sign * sums)
            self.assertIn((50 * 20 - 7, 345606), [mark[:2] for mark in marks])
            self.assertEqual({mark.time * 1000 - mark.record for mark in marks}, {345606000 - 993})

    def test_galileo_time(self):
        rng = np.random.default_rng(4)
        symbols = []
        for second in (100001, 100003, 100005):
            word = rng.integers(0, 2, 128)
            word[:6] = bits_of(5, 6)
            word[85:105] = bits_of(second, 20)
            even, odd = [0, 0, *word[:112]], [1, 0, *word[112:], *rng.integers(0, 2, 64)]
            check = bits_of(crc_24q([*even, *odd]), 24)
            symbols += galileo_part(even) + galileo_part([*odd, *check, *rng.integers(0, 2, 8)])
        soft = 1 - 2 * np.array(symbols[77:]) + rng.normal(0, 0.4, len(symbols) - 77)
        for sign in (1, -1):
            self.assertEqual([mark[:2] for mark in inav_1_0.time_marks(words(sign * soft))], [(423, 100003), (923, 100005)])
        soft[500:560] *= -1  # more errors than the code can correct
        self.assertEqual([mark.time for mark in inav_1_0.time_marks(words(soft))], [100005])

    def test_as_received(self):
        """Messages from the recording: these say whether the constants are right, which the tests above also use"""
        sums = np.repeat(1 - 2 * np.array(list(map(int, MEASURED["gps"]["bits"]))), 20)
        self.assertEqual([mark[:2] for mark in lnav_1_0.time_marks(sums)], [(40, MEASURED["gps"]["time"])])
        self.assertEqual({page["kind"] for page in MEASURED["galileo"]}, {0, 5, 6})
        for page in MEASURED["galileo"]:
            symbols = 1.0 - 2 * np.array(list(map(int, page["symbols"])))
            self.assertEqual(inav_1_0.time_marks(words(symbols)), [(0, page["time"], page["kind"])])

    def test_wrong_subframe(self):
        """A time and a number of the subframe that do not go together, with right parity"""
        words = gps_words(345600, 1, np.random.default_rng(3))
        self.assertEqual(len(lnav_1_0.time_marks(np.repeat(1 - 2 * np.array([0, 0, *words]), 20))), 1)
        before = words[28:30]
        data = [*bits_of(345606 // 6, 17), 0, 0, *bits_of(4, 3), 0, 0]
        words[30:60] = [bit ^ before[1] for bit in data] + [(before[last] + sum(data[k - 1] for k in used)) % 2 for last, used in GPS_PARITY]
        self.assertEqual(lnav_1_0.time_marks(np.repeat(1 - 2 * np.array([0, 0, *words]), 20)), [])

    def test_nothing(self):
        noise = np.random.default_rng(5).normal(size=3000)
        self.assertEqual((lnav_1_0.time_marks(noise), words(noise), words(noise[:100])), ([], [], []))


def orbit(satellite: str, node: float, start: float, time: float = 1000.0, health: int = 0) -> KeplerOrbit:
    values = [0.0] * 28
    values[0], values[1] = 1e-4 * (1 + node), 1e-11
    values[6], values[8], values[10], values[11] = start, 0.01, 5153.6, time - (14 if satellite[0] == "C" else 0)
    values[13], values[15], values[17], values[18] = node, 0.96, 0.5, -8e-9
    values[20], values[24], values[25] = 517.0, health, 5e-9
    return KeplerOrbit.from_rinex(satellite, values[11], tuple(values))


SIGNAL_OF = {"G": GPS_L1CA, "E": GALILEO_E1, "C": BEIDOU_B1C}


class Positions(unittest.TestCase):
    IONOSPHERE = (1e-8, 1e-8, -6e-8, -6e-8, 9e4, 1e5, -7e4, -5e5)

    def test_three_systems(self):
        """Also on a Saturday, when the seconds of the week are large numbers, and over the end of the week"""
        rng = np.random.default_rng(6)
        for arrival in (1500.0, 600000.0, 604800.03):
            sent = []
            late = {"G": 0.0, "E": 1e-8, "C": -3e-8}
            while len(sent) < 14:
                system = "GEC"[len(sent) % 3]
                entry = orbit(f"{system}{len(sent) + 20}", *rng.uniform(0, 2 * np.pi, 2), time=arrival - 500)
                before = 0.08  # seconds
                for _ in range(6):
                    view = look(entry, arrival - before, PLACE, self.IONOSPHERE)
                    before = (view.distance + view.delay) / SPEED_OF_LIGHT - late[system]
                if view.elevation > 0.2:
                    sent.append(Sent(SIGNAL_OF[system], entry, arrival - before + view.clock - entry.group_delay(SIGNAL_OF[system])))
            fix = solve(sent, self.IONOSPHERE)
            self.assertLess(np.linalg.norm(fix.position - PLACE), 0.1)
            self.assertLess(max(map(abs, fix.residuals.values())), 0.1)
            for system, time in fix.times.items():
                self.assertAlmostEqual(time, arrival + late[system], delta=5e-10)
        with self.assertRaisesRegex(ValueError, "not enough"):
            solve(sent[:5])

    def test_measured(self):
        """The place of the antenna is known from its owner. A mistake in the formulas for the orbits, the clocks, the turning Earth
        or the air moves the position away from there"""
        sent = [Sent(SIGNAL_OF[s["name"][0]], KeplerOrbit.from_rinex(s["name"], s["clock_time"], tuple(s["orbit"])), s["sent"])
                for s in MEASURED["satellites"]]
        for systems, count, error, residual, dilution in (("G", 6, 2, 5, 3.449), ("E", 6, 9, 5, 3.146), ("C", 9, 14, 15, 1.585),
                                                          ("GEC", 21, 8, 13, 1.173)):
            with self.subTest(systems):
                chosen = [s for s in sent if s.orbit.system in systems]
                fix = solve(chosen, MEASURED["ionosphere"])
                self.assertEqual(len(chosen), count)
                self.assertLess(np.linalg.norm(fix.position - PLACE), error)
                self.assertLess(max(map(abs, fix.residuals.values())), residual)
                self.assertAlmostEqual(fix.dilution, dilution, places=2)
        # The systems keep nearly the same time
        self.assertLess(max(fix.times.values()) - min(fix.times.values()), 40e-9)

    def test_neighbours(self):
        """Two messages of a satellite, one after the other, say the same between their times"""
        for name, entries in MEASURED["neighbours"].items():
            with self.subTest(name):
                a, b = (KeplerOrbit.from_rinex(name, entry["clock_time"], tuple(entry["orbit"])) for entry in entries)
                time = (a.reference_time + b.reference_time) / 2
                (place_a, clock_a), (place_b, clock_b) = a.at(time), b.at(time)
                self.assertLess(np.linalg.norm(place_a - place_b), 0.5)
                self.assertLess(abs(clock_a - clock_b) * SPEED_OF_LIGHT, 0.2)

    def test_group_delay(self):
        values = tuple(range(28))
        entries = [KeplerOrbit.from_rinex(name, 0.0, values[:20] + (517,) + values[21:]) for name in ("G01", "E01", "C24")]
        self.assertEqual([entry.group_delay(SIGNAL_OF[entry.system]) for entry in entries], [25, 26, 25])
        self.assertEqual(entries[2].group_delay(BEIDOU_B1I), 25)
        with self.assertRaisesRegex(ValueError, "does not send"):
            entries[0].group_delay(GALILEO_E1)

    def test_two_signals_of_a_satellite(self):
        """B1I and B1C of the same satellites, side by side. They come through different filters, so one is 40 ns later, and have different
        carriers, so the ionosphere is not the same"""
        rng = np.random.default_rng(9)
        arrival, sent = 1500.0, []
        while len(sent) < 10:
            entry = orbit(f"C{len(sent) + 20}", *rng.uniform(0, 2 * np.pi, 2), time=arrival - 500)
            pair = []
            for signal, late in ((BEIDOU_B1C, 0.0), (BEIDOU_B1I, 40e-9)):
                before = 0.08
                for _ in range(6):
                    view = look(entry, arrival - before, PLACE, self.IONOSPHERE, signal.carrier)
                    before = (view.distance + view.delay) / SPEED_OF_LIGHT - late
                pair.append(Sent(signal, entry, arrival - before + view.clock - entry.group_delay(signal)))
            if view.elevation > 0.2:
                sent += pair
        fix = solve(sent, self.IONOSPHERE)
        self.assertEqual(len(fix.residuals), 10)
        self.assertEqual(set(fix.residuals), {s.key for s in sent})
        self.assertLess(np.linalg.norm(fix.position - PLACE), 0.1)
        self.assertAlmostEqual(fix.times["B1I"] - fix.times["C"], 40e-9, delta=1e-9)
        self.assertEqual(fix.time, fix.times["C"])

    def test_other_kinds_of_orbits(self):
        """All that solve() and Orbits use of an Orbit is in the protocol. Here one that stands still, with a channel in place of a PRN"""
        class Still:
            system, healthy, reference_time = "R", True, 1000.0

            def __init__(self, slot, channel, place):
                self.satellite, self.prn, self.place = f"R{slot:02d}", channel, place

            def valid(self, time):
                return abs(time - self.reference_time) < 900

            def at(self, time):
                return self.place, 1e-5

            def group_delay(self, signal):
                return 0.0

        rng = np.random.default_rng(10)
        orbits, sent = Orbits(), []
        for slot in range(1, 8):
            toward = PLACE / np.linalg.norm(PLACE) + rng.uniform(-0.6, 0.6, 3)
            entry = Still(slot, slot - 4, 25.5e6 * toward / np.linalg.norm(toward))
            orbits.add(entry)
            before = 0.08
            for _ in range(6):
                view = look(entry, 1000 - before, PLACE, (0,) * 8, GLONASS_L1OF.carrier_of(entry.prn))
                before = (view.distance + view.delay) / SPEED_OF_LIGHT
            sent.append(Sent(GLONASS_L1OF, entry, 1000 - before + view.clock))
        fix = solve(sent)
        self.assertLess(np.linalg.norm(fix.position - PLACE), 0.1)
        self.assertEqual(set(fix.residuals), {Key("GLONASS L1OF", channel) for channel in range(-3, 4)})
        orbits.add(Still(20, -3, PLACE))
        self.assertEqual([entry.satellite for entry in orbits.sending("R", -3, 1000)], ["R01", "R20"])
        self.assertEqual(orbits.sending("R", -3, 5000), [])
        self.assertEqual(orbits.sending("C", -3, 1000), [])

    def test_beidou_time(self):
        """An orbit from just after the start of the week of GPS is from the end of that of BeiDou"""
        values = [0.0] * 28
        values[8], values[10], values[11] = 0.01, 5153.6, 604790.0
        after, before = (KeplerOrbit.from_rinex("C24", time, (*values[:11], time, *values[12:])) for time in (604790.0, 604780.0))
        self.assertEqual((after.reference_time, after.clock_time, before.reference_time), (4.0, 4.0, 604794.0))
        # With the same place on the ellipse at both times the nodes differ by the turn of the Earth in 10 seconds
        (a, _), (b, _) = after.at(4.0), before.at(604794.0)
        self.assertAlmostEqual(np.arctan2(b[1], b[0]) - np.arctan2(a[1], a[0]), 10 * 7.292115e-5, places=9)

    def test_ionosphere(self):
        """Straight up at 14:00 of the local time, on the equator, it is 5 ns and the amplitude"""
        numbers = (2e-8, 0, 0, 0, 1e5, 0, 0, 0)
        self.assertAlmostEqual(ionosphere(numbers, 0, 0, np.pi / 2, 0, 50400), SPEED_OF_LIGHT * 25e-9, places=2)
        self.assertAlmostEqual(ionosphere(numbers, 0, 0, np.pi / 2, 0, 0), SPEED_OF_LIGHT * 5e-9, places=2)
        # At the horizon it is 3.4 times as much, and to the east it is later there
        slant = 1 + 16 * (0.53 - 5 / 180) ** 3
        self.assertAlmostEqual(ionosphere(numbers, 0, 0, np.radians(5), 0, 0), SPEED_OF_LIGHT * slant * 5e-9, places=2)
        early = 40000
        self.assertGreater(ionosphere(numbers, 0, 0, np.radians(20), np.pi / 2, early),
                           ionosphere(numbers, 0, 0, np.radians(20), -np.pi / 2, early))

    def test_ionosphere_and_carrier(self):
        """It goes with one over the square of the frequency, and the troposphere does not change"""
        entry = orbit("C24", 1.0, 0.3)
        # Straight below it, more or less
        place = from_geodetic(*geodetic(entry.at(1000)[0])[:2], 0)
        one, half = (look(entry, 1000, place, (2e-8, 0, 0, 0, 1e5, 0, 0, 0), carrier) for carrier in (L1, L1 / 2))
        dry = TROPOSPHERE / np.sin(one.elevation)
        self.assertGreater(one.elevation, 1)
        self.assertAlmostEqual((half.delay - dry) / (one.delay - dry), 4, places=6)

    def test_turning_earth(self):
        """Each system has its own number for it, and BeiDou and GLONASS leave out the last digits. At the end of the week that is 20 m"""
        for name, rate in (("G24", 7.2921151467e-5), ("E24", 7.2921151467e-5), ("C24", 7.2921150e-5)):
            late, early = (orbit(name, 0.0, 0.0, time) for time in (500014.0, 14.0))
            turned = [np.arctan2(*entry.at(entry.reference_time)[0][1::-1]) for entry in (early, late)]
            self.assertAlmostEqual((turned[0] - turned[1] - rate * 500000 + np.pi) % (2 * np.pi) - np.pi, 0, delta=1e-9)
        self.assertEqual(EARTH_RATE["R"], 7.292115e-5)

    def test_fix(self):
        """What it knows about itself: satellites to spare, whether it is on the Earth, and which residuals are too large"""
        sent = [Sent(SIGNAL_OF[s["name"][0]], KeplerOrbit.from_rinex(s["name"], s["clock_time"], tuple(s["orbit"])), s["sent"])
                for s in MEASURED["satellites"]]
        fix = solve(sent, MEASURED["ionosphere"])
        self.assertEqual((fix.spare, fix.on_earth), (21 - 6, True))
        for key, limit in fix.limits.items():
            self.assertLess(2 * abs(fix.residuals[key]), limit)
        self.assertTrue(all(27 <= limit < 42 for limit in fix.limits.values()))
        self.assertGreater(min(solve(sent).limits.values()), 35)  # without numbers for the ionosphere more is usual
        for height, good in ((-2000, False), (-400, True), (9000, True), (20000, False)):
            self.assertEqual(Fix(from_geodetic(0.7, 1.0, height), {}, {}, 1.0).on_earth, good)

    def test_orbit_is_an_ellipse(self):
        entry = orbit("G01", 1.0, 0.3)
        distances = [np.linalg.norm(entry.at(1000.0 + t)[0]) for t in range(0, 43200, 100)]
        self.assertAlmostEqual(min(distances) / 5153.6 ** 2, 0.99, places=4)
        self.assertAlmostEqual(max(distances) / 5153.6 ** 2, 1.01, places=4)

    def test_geodetic(self):
        latitude, longitude, height = geodetic(np.array([6378137.0 + 100, 0, 0]))
        self.assertAlmostEqual(latitude, 0)
        self.assertAlmostEqual(height, 100, places=3)
        latitude, longitude, height = geodetic(PLACE)
        self.assertAlmostEqual(np.degrees(latitude), 40.5958, places=3)
        self.assertAlmostEqual(np.degrees(longitude), -3.6990, places=3)

    def test_from_geodetic(self):
        for place in (PLACE, -PLACE, np.array([1e6, 2e6, -5.9e6])):
            np.testing.assert_allclose(from_geodetic(*geodetic(place)), place, rtol=0, atol=1e-3)

    def test_names_of_the_file(self):
        """In 2017 the archive has it under another name"""
        day = datetime.date(2017, 10, 16)
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(orbits_1_0, "data_folder", lambda: Path(folder)):
            usual, other = orbit_files(day)
            self.assertEqual(usual.name, "BRDC00IGS_R_20172890000_01D_MN.rnx")
            self.assertEqual(orbit_file(day), usual)
            other.touch()
            self.assertEqual(orbit_file(day), other)
            usual.touch()
            self.assertEqual(orbit_file(day), usual)

    def test_file(self):
        def entry(satellite, *changes, lines=8):
            values = list(range(1, 32))
            for place, value in changes:
                values[place] = value
            text = [satellite + " 2022 03 27 12 00 00" + "".join(f"{v:19.12E}" for v in values[:3])]
            text += ["    " + "".join(f"{v:19.12E}" for v in values[n:n + 4]) for n in range(3, 4 * lines - 1, 4)]
            return "\n".join(text) + "\n"

        header = ("GPSA   1.0000E-08  2.0000E-08 -3.0000E-08 -4.0000E-08       IONOSPHERIC CORR\n"
                  "GPSB   9.0000E+04  1.0000E+05 -7.0000E+04 -5.0000E+05       IONOSPHERIC CORR\n"
                  f"{'':60}END OF HEADER\n")
        body = (entry("G05", (11, 43200), (24, 0)) + entry("R03", lines=4) + entry("S20", lines=4)
                + entry("G05", (11, 36000), (24, 63))
                + entry("C30", (11, 86000), (24, 0)).replace("03 27 12 00 00", "03 26 23 59 44")
                + entry("E11", (11, 43200), (20, 517), (24, 0)) + entry("E11", (7, 99), (11, 43200), (20, 258), (24, 0))
                + entry("C30", (11, 43200), (24, 0)) + entry("C03", (11, 43200)))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "orbits.rnx")
            path.write_text(header + body)
            orbits = Orbits.read(path)
        self.assertEqual(orbits.ionosphere, (1e-8, 2e-8, -3e-8, -4e-8, 9e4, 1e5, -7e4, -5e5))
        self.assertEqual({name: len(entries) for name, entries in orbits.entries.items()}, {"G05": 2, "E11": 1, "C30": 2})
        self.assertEqual(orbits.entries["E11"][0].cuc, 8)  # the one with 517
        self.assertEqual(orbits.entries["G05"][0].clock_time, 43200)  # that day was a Sunday
        self.assertEqual(orbits.day, datetime.date(2022, 3, 27))      # what most entries say
        self.assertTrue(orbits.find("G05", 43000).healthy)
        self.assertFalse(orbits.find("G05", 37000).healthy)
        self.assertIsNone(orbits.find("G05", 60000))
        self.assertIsNone(orbits.find("G06", 43000))


if __name__ == "__main__":
    unittest.main()
