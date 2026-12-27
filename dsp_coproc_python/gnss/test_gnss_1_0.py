# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Checks the GNSS receiver with signals made here, so without a recording and without the codes of Galileo

    python -m unittest dsp_coproc_python.gnss.test_gnss_1_0
"""
import datetime
import hashlib
import json
import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

import numpy as np

from dsp_coproc_python.gnss import codes_1_0 as codes
from dsp_coproc_python.gnss import receiver_1_0, samples_1_0
from dsp_coproc_python.gnss.navigation_1_0 import GPS_PARITY, crc_24q, galileo_time, gps_time
from dsp_coproc_python.gnss.orbits_1_0 import Orbit, Orbits, orbit_file
from dsp_coproc_python.gnss.position_1_0 import Sent, geodetic, ionosphere, look, solve
from dsp_coproc_python.gnss.receiver_1_0 import Receiver, report
from dsp_coproc_python.gnss.samples_1_0 import Samples
from dsp_coproc_python.gnss.search_1_0 import Found, Search
from dsp_coproc_python.gnss.signals_1_0 import BEIDOU_B1C, DATA, GALILEO_E1, GPS_L1CA, PILOT, PROMPT, SPEED_OF_LIGHT
from dsp_coproc_python.gnss.tracking_1_0 import Track, follow

RATE = 5.12e6
DATA_FOLDER = Path(__file__).resolve().parents[2] / "test_data"
RECORDING = DATA_FOLDER / "GPS-L1-2022-03-27_15M36.sc16"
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

    def test_git_lfs(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "x.sc16")
            path.write_text("version https://git-lfs.github.com/spec/v1\noid sha256:00\nsize 1\n")
            with self.assertRaisesRegex(ValueError, "git lfs pull"):
                Samples.from_sc16(path, 15.36e6)


class Signals(unittest.TestCase):
    """From samples to code phase and carrier phase"""

    @staticmethod
    def make(signal, prn, seconds, carrier, start, secondary=0, cn0=48.0, seed=1, center=None):
        """(samples, chips sent since a start of the secondary code at each sample)"""
        rng = np.random.default_rng(seed)
        n = np.arange(int(seconds * RATE))
        time = n / RATE
        turns = carrier * time + 0.2 * time ** 2  # the frequency grows by 0.4 Hz each second
        chips = secondary * signal.chips + start + signal.chip_rate * time + turns * signal.chip_rate / signal.carrier
        half = np.floor(chips * 2).astype(np.int64)
        replicas = signal.replicas(prn)
        period = half // replicas.shape[1]
        codes_now = replicas[:, half % replicas.shape[1]]
        data = rng.choice([-1, 1], 1000)[(period // 20 if signal is GPS_L1CA else period) % 1000]
        baseband = codes_now[DATA] * data
        if signal.pilot is not None:
            signs = signal.secondary_signs(prn)
            baseband = 0.5 * baseband + 0.87j * codes_now[PILOT] * signs[period % len(signs)]
        noise = np.sqrt(RATE / 10 ** (cn0 / 10) / 2)
        center = center or signal.carrier
        x = baseband * np.exp(2j * np.pi * (0.3 + turns + (signal.carrier - center) * time)) + noise * (rng.standard_normal(len(n)) + 1j * rng.standard_normal(len(n)))
        return Samples(x, RATE, center), chips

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

    def test_late_sums(self):
        """As the FPGA will give them: 20 records at a time, two packets later"""
        samples, chips = self.make(GPS_L1CA, 7, 4.0, -2345.0, 700.3)
        track = follow(samples, GPS_L1CA, 7, Found(99.0, 700.25, -2343.0), late=59, bandwidth=6.0)
        self.assertGreater(track.locks.min(), 0.95)
        self.check(track, chips, 0.03)
        samples, chips = self.make(BEIDOU_B1C, 30, 5.0, 1510.0, 9000.2, secondary=1650)
        track = follow(samples, BEIDOU_B1C, 30, Found(99.0, 9000.2 + 0.5, 1511.0), late=5, bandwidth=6.0)
        self.assertEqual(track.secondary, 1651)
        self.assertGreater(track.sums[-300:, PROMPT].real.min(), 0)
        self.check(track, chips, 0.03)

    def test_beside_the_centre(self):
        """As a channel of GLONASS in a recording of the whole band"""
        signal = replace(GPS_L1CA, carrier=1602e6 + 3 * 562.5e3)
        samples, chips = self.make(signal, 7, 1.5, -1800.0, 300.3, center=1602e6)
        found = Search(samples, signal, 0.02).find(7)
        self.assertLess(abs(found.doppler + 1800), 3)
        self.check(follow(samples, signal, 7, found), chips, 0.03)

    def test_lost(self):
        """Noise, zeros, or 100 ms that are missing: the satellite is good until then, and no longer"""
        samples, _ = self.make(GPS_L1CA, 7, 8.0, -2345.0, 700.3)
        half = len(samples) // 2
        noise = self.make(GPS_L1CA, 8, 4.0, 3000.0, 1.0, cn0=30)[0].values
        for name, values in (("noise", np.concatenate([samples.values[:half], noise])),
                             ("zeros", np.concatenate([samples.values[:half], 0 * noise])),
                             ("gap", np.concatenate([samples.values[:half], samples.values[half + int(0.1 * RATE):]]))):
            with self.subTest(name):
                track = follow(Samples(values, RATE, samples.center), GPS_L1CA, 7, Found(99.0, 700.3, -2345.0))
                self.assertTrue(track.follows(2.5 * RATE))
                self.assertFalse(track.follows(4.5 * RATE))
                with self.assertRaisesRegex(ValueError, "not followed"):
                    track.chips(6 * RATE)
        values = samples.values.copy()
        values[half:half + 10240] = 0  # two records without anything
        self.assertTrue(follow(Samples(values, RATE, samples.center), GPS_L1CA, 7, Found(99.0, 700.3, -2345.0)).follows(6 * RATE))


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
            marks = gps_time(sign * sums)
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
            self.assertEqual([mark[:2] for mark in galileo_time(sign * soft)], [(423, 100003), (923, 100005)])
        soft[500:560] *= -1  # more errors than the code can correct
        self.assertEqual([mark.time for mark in galileo_time(soft)], [100005])

    def test_as_received(self):
        """Messages from the recording: these say whether the constants are right, which the tests above also use"""
        sums = np.repeat(1 - 2 * np.array(list(map(int, MEASURED["gps"]["bits"]))), 20)
        self.assertEqual([mark[:2] for mark in gps_time(sums)], [(40, MEASURED["gps"]["time"])])
        self.assertEqual({page["kind"] for page in MEASURED["galileo"]}, {0, 5, 6})
        for page in MEASURED["galileo"]:
            symbols = 1.0 - 2 * np.array(list(map(int, page["symbols"])))
            self.assertEqual(galileo_time(symbols), [(0, page["time"], page["kind"])])

    def test_wrong_subframe(self):
        """A time and a number of the subframe that do not go together, with right parity"""
        words = gps_words(345600, 1, np.random.default_rng(3))
        self.assertEqual(len(gps_time(np.repeat(1 - 2 * np.array([0, 0, *words]), 20))), 1)
        before = words[28:30]
        data = [*bits_of(345606 // 6, 17), 0, 0, *bits_of(4, 3), 0, 0]
        words[30:60] = [bit ^ before[1] for bit in data] + [(before[last] + sum(data[k - 1] for k in used)) % 2 for last, used in GPS_PARITY]
        self.assertEqual(gps_time(np.repeat(1 - 2 * np.array([0, 0, *words]), 20)), [])

    def test_nothing(self):
        noise = np.random.default_rng(5).normal(size=3000)
        self.assertEqual((gps_time(noise), galileo_time(noise), galileo_time(noise[:100])), ([], [], []))


def orbit(satellite: str, node: float, start: float, time: float = 1000.0, health: int = 0) -> Orbit:
    values = [0.0] * 28
    values[0], values[1] = 1e-4 * (1 + node), 1e-11
    values[6], values[8], values[10], values[11] = start, 0.01, 5153.6, time - (14 if satellite[0] == "C" else 0)
    values[13], values[15], values[17], values[18] = node, 0.96, 0.5, -8e-9
    values[20], values[24], values[25] = 517.0, health, 5e-9
    return Orbit(satellite, values[11], tuple(values))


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
                    sent.append(Sent(entry, arrival - before + view.clock))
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
        sent = [Sent(Orbit(s["name"], s["clock_time"], tuple(s["orbit"])), s["sent"]) for s in MEASURED["satellites"]]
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
                a, b = (Orbit(name, entry["clock_time"], tuple(entry["orbit"])) for entry in entries)
                time = (a.reference_time + b.reference_time) / 2 + (14 if name[0] == "C" else 0)
                (place_a, clock_a), (place_b, clock_b) = a.at(time), b.at(time)
                self.assertLess(np.linalg.norm(place_a - place_b), 0.5)
                self.assertLess(abs(clock_a - clock_b) * SPEED_OF_LIGHT, 0.2)

    def test_group_delay(self):
        values = tuple(range(28))
        self.assertEqual([Orbit(name, 0.0, values).group_delay for name in ("G01", "E01", "C24")], [25, 26, 25])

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
                + entry("E11", (11, 43200), (20, 517), (24, 0)) + entry("E11", (11, 43200), (20, 258), (24, 0))
                + entry("C30", (11, 43200), (24, 0)) + entry("C03", (11, 43200)))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "orbits.rnx")
            path.write_text(header + body)
            orbits = Orbits.read(path)
        self.assertEqual(orbits.ionosphere, (1e-8, 2e-8, -3e-8, -4e-8, 9e4, 1e5, -7e4, -5e5))
        self.assertEqual({name: len(entries) for name, entries in orbits.entries.items()}, {"G05": 2, "E11": 1, "C30": 1})
        self.assertEqual(orbits.entries["E11"][0].values[20], 517)
        self.assertEqual(orbits.entries["G05"][0].clock_time, 43200)  # that day was a Sunday
        self.assertTrue(orbits.find("G05", 43000).healthy)
        self.assertFalse(orbits.find("G05", 37000).healthy)
        self.assertIsNone(orbits.find("G05", 60000))
        self.assertIsNone(orbits.find("G06", 43000))


class Whole(unittest.TestCase):
    @staticmethod
    def track(prn, time, seconds=26):
        """What the loops give for a satellite of GPS that says that it is `time` in the first record"""
        words = gps_words(time - time % 6, seconds // 6 + 2, np.random.default_rng(prn))[time % 6 * 50:]
        values = np.repeat(1.0 - 2 * np.array(words), 20)[:seconds * 1000]
        count = np.arange(len(values))
        zeros = np.zeros(len(values))
        return Track(GPS_L1CA, prn, 1e4, count * 10, zeros, zeros, zeros, np.repeat(values[:, None] + 0j, 4, axis=1), None)

    def test_end_of_the_week(self):
        receiver = Receiver(Samples(np.zeros(260000), 1e4), Orbits({}, (0,) * 8))
        found = Found(99.0, 0.0, 0.0)
        # The first one has said the time before the end of the week, the second one only says it after that
        tracks = {5: self.track(5, 604790), 6: self.track(6, 604796)}

        def follow_all(signal, prns):
            receiver.satellites = {t.satellite: receiver_1_0.Satellite(t, found) for t in tracks.values()}

        with (mock.patch.object(receiver_1_0, "Search") as search, mock.patch.object(receiver, "_follow_all", follow_all)):
            search.return_value.find.return_value = None
            receiver._find_gps()
        times = [satellite.sent(10 * 1e4) for satellite in receiver.satellites.values()]
        np.testing.assert_allclose(times, [604800, 604806], rtol=0, atol=1e-6)
        self.assertEqual({satellite.problem for satellite in receiver.satellites.values()}, {"no orbit"})

    def test_no_position(self):
        rng = np.random.default_rng(7)
        orbits = Orbits({}, (0,) * 8)
        with self.assertRaisesRegex(ValueError, "at least 5"):
            Receiver(Samples(np.zeros(1000), RATE), orbits).run()
        noise = Samples(rng.normal(size=int(5.1 * 1.024e6)) + 0j, 1.024e6)
        with self.assertRaisesRegex(ValueError, "none found"):
            Receiver(noise, orbits).run()

    @unittest.skipUnless(RECORDING.exists() and RECORDING.stat().st_size > 1000 and orbit_file(datetime.date(2022, 3, 27)).exists()
                         and (codes.data_folder() / codes.GALILEO_FILE).exists(), "needs the long recording, see docs/gnss_receiver.md")
    def test_recording(self):
        samples = Samples.from_sc16(RECORDING, 15.36e6, 3, seconds=10)
        receiver = Receiver(samples, Orbits.read(orbit_file(datetime.date(2022, 3, 27))), 4)
        fixes = receiver.run()
        self.assertEqual(list(fixes), [4, 5, 6, 7, 8, 9])
        self.assertEqual(receiver.satellites["G11"].problem, "unhealthy")
        used = [name for name, satellite in receiver.satellites.items() if not satellite.problem]
        self.assertGreaterEqual(min(sum(name[0] == system for name in used) for system in "GEC"), 6)
        self.assertNotIn("its data has another time", [satellite.problem for satellite in receiver.satellites.values()])
        self.assertLess(np.linalg.norm(np.mean([fix.position for fix in fixes.values()], axis=0) - PLACE), 10)
        self.assertIn("unhealthy", report(receiver, PLACE))


if __name__ == "__main__":
    unittest.main()
