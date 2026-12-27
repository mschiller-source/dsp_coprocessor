# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Checks the codes of BeiDou B1I and the decoder of its data with signals made here

    python -m unittest dsp_coproc_python.gnss.test_d1_1_0

The numbers of the ICD, BDS-SIS-ICD-B1I-3.0, are written here a second time and not taken from the decoder.
"""
import hashlib
import unittest
from dataclasses import replace
from unittest import mock

import numpy as np

from dsp_coproc_python.gnss import codes_1_0 as codes
from dsp_coproc_python.gnss import d1_1_0
from dsp_coproc_python.gnss.navigation_1_0 import Message
from dsp_coproc_python.gnss.orbits_1_0 import KeplerOrbit
from dsp_coproc_python.gnss.receiver_1_0 import Receiver
from dsp_coproc_python.gnss.samples_1_0 import Samples
from dsp_coproc_python.gnss.search_1_0 import Found, Search
from dsp_coproc_python.gnss.signals_1_0 import BEIDOU_B1I
from dsp_coproc_python.gnss.tracking_1_0 import Track, follow

NH = [0, 0, 0, 0, 0, 1, 0, 0, 1, 1, 0, 1, 0, 1, 0, 0, 1, 1, 1, 0]
PI = 3.1415926535898
# Figures 5-8 to 5-10: for each subframe name -> (first bit, number of bits) of each piece, where the first bit of the subframe is 1
PLACES = {
    1: {"SatH1": [(43, 1)], "AODC": [(44, 5)], "URAI": [(49, 4)], "WN": [(61, 13)], "toc": [(74, 9), (91, 8)], "TGD1": [(99, 10)],
        "TGD2": [(109, 4), (121, 6)], "a2": [(215, 11)], "a0": [(226, 7), (241, 17)], "a1": [(258, 5), (271, 17)], "AODE": [(288, 5)]},
    2: {"dn": [(43, 10), (61, 6)], "Cuc": [(67, 16), (91, 2)], "M0": [(93, 20), (121, 12)], "e": [(133, 10), (151, 22)],
        "Cus": [(181, 18)], "Crc": [(199, 4), (211, 14)], "Crs": [(225, 8), (241, 10)], "rootA": [(251, 12), (271, 20)],
        "toe": [(291, 2)]},
    3: {"toe": [(43, 10), (61, 5)], "i0": [(66, 17), (91, 15)], "Cic": [(106, 7), (121, 11)], "OmegaDot": [(132, 11), (151, 13)],
        "Cis": [(164, 9), (181, 9)], "IDOT": [(190, 13), (211, 1)], "Omega0": [(212, 21), (241, 11)], "omega": [(252, 11), (271, 21)]}}
# Tables 5-7, 5-10 and 5.2.4.10: field of KeplerOrbit, name above, number of bits, unit
SCALES = (("af0", "a0", 24, 2**-33), ("af1", "a1", 22, 2**-50), ("af2", "a2", 11, 2**-66), ("delay", "TGD1", 10, 0.1e-9),
          ("root_a", "rootA", 32, 2**-19), ("e", "e", 32, 2**-33), ("m0", "M0", 32, PI * 2**-31), ("delta_n", "dn", 16, PI * 2**-43),
          ("omega0", "Omega0", 32, PI * 2**-31), ("omega_dot", "OmegaDot", 24, PI * 2**-43), ("i0", "i0", 32, PI * 2**-31),
          ("i_dot", "IDOT", 14, PI * 2**-43), ("omega", "omega", 32, PI * 2**-31), ("cuc", "Cuc", 18, 2**-31), ("cus", "Cus", 18, 2**-31),
          ("crc", "Crc", 18, 2**-6), ("crs", "Crs", 18, 2**-6), ("cic", "Cic", 18, 2**-31), ("cis", "Cis", 18, 2**-31))
# What the satellite of these tests says, as whole numbers: signs and highest bits of all kinds
SAID = {"SatH1": 0, "AODC": 1, "URAI": 0, "WN": 991, "toc": 45000 // 8, "TGD1": -123, "TGD2": 77, "a2": -3, "a0": -3088123, "a1": 1234567,
        "AODE": 1, "dn": -9999, "Cuc": -100001, "M0": -2000000001, "e": 0x80000001 // 64, "Cus": 99999, "Crc": 130000, "Crs": -130001,
        "rootA": round(5282.6 * 2**19), "toe": 0b01 << 15 | 1234, "i0": 657000001, "Cic": -77, "OmegaDot": -765432, "Cis": 78,
        "IDOT": -4321,
        "Omega0": 1999999999, "omega": -1777777777}

# Subframes 1 to 3 as C08 sent them on 2017-08-28 at 08:12:00, with their parity, and the numbers for it in the broadcast file of the
# International GNSS Service for that day, in the order of RINEX 3
RECEIVED = ("e2404734828808a021f0041c4555b7a2a1605fe30d6247b61866601141c61ffa28ad3daa3d8"
            "e240873c82c8ef858cbf29378e42640aa0d939938e8461d1f74ac455bf0ccb1379e1e9f72e5"
            "e240c700978ac021046379af88880c55ff7df4ca828711b89d2b86065aaa60738d690ea84a3")
IN_THE_FILE = (-5.913117201999e-04, 2.533617760037e-11, 0.0,
               1.0, -1.329218750000e+02, 7.807468069526e-10, -9.584968888999e-01,
               -4.622153937817e-06, 3.078141249716e-03, 1.683598384261e-05, 6.492927549362e+03,
               1.152000000000e+05, 5.727633833885e-08, 1.689045488781e+00, 5.448237061501e-08,
               1.010316092223e+00, -2.540937500000e+02, -2.819084333058e+00, -1.865434845706e-09,
               4.671623163285e-10, 0.0, 6.08e+02, 0.0,
               2.0, 0.0, 1.07e-08, -9.0e-10,
               1.152e+05, 0.0)


def parity(bits: list) -> list:
    """The rest of a long division by x^4 + x + 1"""
    rest = [*bits, 0, 0, 0, 0]
    for n in range(11):
        if rest[n]:
            for place in (0, 3, 4):
                rest[n + place] ^= 1
    return rest[11:]


def subframe(time: int, said: dict, rng) -> list:
    """300 bits. time: seconds of the week of BeiDou. What this subframe does not know is random"""
    kind = time // 6 % 5 + 1
    bits = rng.integers(0, 2, 301).tolist()  # bits[1] is the first one

    def put(value: int, pieces: list):
        digits = [value >> n & 1 for n in range(sum(count for _, count in pieces) - 1, -1, -1)]
        for first, count in pieces:
            bits[first:first + count], digits = digits[:count], digits[count:]

    put(0b11100010010, [(1, 11)])
    put(kind, [(16, 3)])
    put(time, [(19, 8), (31, 12)])
    for name, pieces in PLACES.get(kind, {}).items():
        value = said[name]
        if name == "toe":  # 17 bits, of which the first two are in subframe 2
            value = value >> 15 if kind == 2 else value & 0x7FFF
        put(value, pieces)
    bits = bits[1:]
    bits[26:30] = parity(bits[15:26])
    for start in range(30, 300, 30):
        one, two = bits[start:start + 11], bits[start + 11:start + 22]
        for n, block in enumerate((one, two)):
            bits[start + n:start + 30:2] = block + parity(block)
    return bits


def message(time: int, count: int, said: dict = SAID, seed: int = 1) -> list:
    rng = np.random.default_rng(seed)
    return sum((subframe((time + 6 * n) % 604800, said, rng) for n in range(count)), [])


def signs(bits: list) -> np.ndarray:
    """One value for each period of the code"""
    return (1.0 - 2 * np.array(bits)[:, None]) @ (1.0 - 2 * np.array([NH])) if len(bits) else np.zeros(0)


def track(values, prn: int = 24) -> Track:
    """As if the loops had held it from the first record on"""
    count = len(values)
    sums = np.repeat(np.asarray(values, np.complex64)[:, None], 4, axis=1)
    result = Track(BEIDOU_B1I, prn, 5e6, np.arange(count) * 5000, np.zeros(count), np.zeros(count), np.zeros(count), sums, None)
    result.__dict__["good"] = slice(0, count)
    return result


def decode(bits: list, prn: int = 24) -> Message:
    return d1_1_0.decode(track(signs(bits).ravel(), prn))


class Codes(unittest.TestCase):
    def test_checksum(self):
        """Of all 63, from another program that took table 4-1 out of the text of the ICD"""
        checksum = hashlib.sha256(b"".join(bytes(codes.beidou_b1i(prn)) for prn in range(1, 64)))
        self.assertEqual(checksum.hexdigest(), "10267957569fad2b8c18b466797c6b021ffefde466b048094a8a9b25473cfd53")

    def test_by_hand(self):
        """Both registers begin with 01010101010, stage 1 on the left. A chip of PRN 1 is stage 11 of the first and 1 and 3 of the second"""
        # First 0 ^ 0 ^ 0. After a step stage 11 has the 1 of stage 10, stage 3 the 1 of stage 2, and stage 1 the sum of the taps, 1
        self.assertEqual(codes.beidou_b1i(1)[:2].tolist(), [0, 1 ^ 1 ^ 1])

    def test_far_from_each_other(self):
        spectra = [np.fft.fft(1.0 - 2 * codes.beidou_b1i(prn)) for prn in (6, 7, 24, 38, 58)]
        for n, a in enumerate(spectra):
            for m, b in enumerate(spectra):
                match = np.abs(np.fft.ifft(a * np.conj(b)).real)
                self.assertAlmostEqual(match[0] if n == m else 2046, 2046, places=6)
                self.assertLess(match[1 if n == m else 0:].max(), 200)

    def test_signal(self):
        """From samples to the first bits"""
        rate, rng = 4.096e6, np.random.default_rng(2)
        time = np.arange(int(1.5 * rate)) / rate
        turns = -1234.0 * time
        chips = 1000.3 + 2.046e6 * (time + turns / 1561.098e6)
        period = np.floor(chips / 2046).astype(int)
        bits = rng.integers(0, 2, 100)
        x = 1 - 2.0 * (codes.beidou_b1i(33)[np.floor(chips).astype(int) % 2046] ^ np.array(NH)[period % 20] ^ bits[period // 20])
        x = x * np.exp(2j * np.pi * turns) + np.sqrt(rate / 10**4.5 / 2) * (rng.normal(size=len(x)) + 1j * rng.normal(size=len(x)))
        samples = Samples(x, rate, 1561.098e6)
        found = Search(samples, BEIDOU_B1I, 0.02).find(33)
        self.assertLess(abs(found.doppler + 1234), 3)
        self.assertLess(abs(found.code_phase - 1000.3), 0.3)
        result = follow(samples, BEIDOU_B1I, 33, found)
        self.assertLess(abs(result.cn0 - 45), 1)
        sums = result.sums[19:19 + 1400, 1].real.reshape(-1, 20) @ (1 - 2 * np.array(NH))  # record 0 is period 1
        received = (sums < 0).astype(int)
        self.assertIn(received[10:].tolist(), [bits[11:71].tolist(), (1 - bits[11:71]).tolist()])


class Decoder(unittest.TestCase):
    def test_table_of_errors(self):
        """Table 5-2: what D3 D2 D1 D0 say about the place of an error"""
        table = {1: "000000000000001", 2: "000000000000010", 3: "000000000010000", 4: "000000000000100", 5: "000000100000000",
                 6: "000000000100000", 7: "000010000000000", 8: "000000000001000", 9: "100000000000000", 10: "000001000000000",
                 11: "000000010000000", 12: "000000001000000", 13: "010000000000000", 14: "000100000000000", 15: "001000000000000"}
        data = [1, 0, 1, 1, 0, 0, 1, 1, 1, 0, 1]
        right = data + parity(data)
        self.assertEqual(d1_1_0.block(right), (data, False))
        for error in table.values():
            wrong = [a ^ int(b) for a, b in zip(right, error)]
            self.assertEqual(d1_1_0.block(wrong), (data, True))
        for rest, error in table.items():  # the parity of an error in the data is its rest, and an error in the parity its own
            digits = list(map(int, error))
            self.assertEqual(int("".join(str(a ^ b) for a, b in zip(parity(digits[:11]), digits[11:])), 2), rest)

    def test_time(self):
        """In the middle of a bit and of a subframe, with noise, and with both signs"""
        values = signs(message(345600, 3)).ravel()[1007:]
        values = values + np.random.default_rng(3).normal(0, 1.0, len(values))
        for sign in (1, -1):
            result = d1_1_0.decode(track(sign * values))
            self.assertEqual([mark[:3] for mark in result.marks], [(6000 - 1007, 345606 + 14, 2), (12000 - 1007, 345612 + 14, 3)])
            self.assertEqual((result.orbits, result.week, result.ionosphere), ((), None, None))

    def test_orbit(self):
        result = decode(message(43200, 3))
        self.assertEqual(result.week, 991 + 1356)
        self.assertEqual(len(result.orbits), 1)
        orbit = result.orbits[0]
        self.assertEqual((orbit.satellite, orbit.healthy, orbit.clock_time), ("C24", True, 45014))
        self.assertEqual(orbit.reference_time, (2**15 + 1234) * 8 + 14)
        for field, name, _, unit in SCALES:
            self.assertAlmostEqual(getattr(orbit, field) / unit, SAID[name], places=4, msg=field)
        # Every bit counts
        for field, name, count, unit in SCALES:
            for bit in range(count):
                raw = (SAID[name] ^ 1 << bit) & (1 << count) - 1
                if name not in ("rootA", "e") and raw >> count - 1:
                    raw -= 1 << count
                if bit in (0, count - 1):
                    other = decode(message(43200, 3, {**SAID, name: raw})).orbits[0]
                    self.assertAlmostEqual(getattr(other, field) / unit, raw, places=4, msg=field)
        self.assertFalse(decode(message(43200, 3, {**SAID, "SatH1": 1})).orbits[0].healthy)

    def test_as_received(self):
        """This says whether the numbers are right that are the same here and in the decoder"""
        result = decode([int(bit) for digit in RECEIVED for bit in f"{int(digit, 16):04b}"], 8)
        self.assertEqual([mark.time for mark in result.marks], [86400 + 8 * 3600 + 12 * 60 + 14 + n for n in (0, 6, 12)])
        self.assertEqual(result.week, 608 + 1356)
        sent, file = result.orbits[0], KeplerOrbit.from_rinex("C08", 86400 + 8 * 3600, IN_THE_FILE)
        self.assertEqual((sent.healthy, sent.clock_time, sent.reference_time), (True, file.clock_time, file.reference_time))
        for field, _, _, _ in SCALES:
            self.assertAlmostEqual(getattr(sent, field), getattr(file, field), delta=1e-11 * abs(getattr(file, field)), msg=field)
        self.assertLess(np.linalg.norm(sent.at(116000)[0] - file.at(116000)[0]), 0.001)

    def test_from_different_frames(self):
        """Subframes 2 and 3, and 1 of the next frame. In another superframe it would be of another orbit"""
        self.assertEqual(decode(message(43206, 5)).orbits, decode(message(43200, 3)).orbits)
        late = message(43200 + 720 - 24, 2) + message(43200 + 720 - 12, 2) + message(43200 + 720, 1)
        self.assertEqual(len(decode(late).marks), 5)
        self.assertEqual(decode(late).orbits, ())
        # Two issues, and each one is given once
        both = message(43200 + 720 - 30, 5) + message(43200 + 720, 8, {**SAID, "toe": 6000, "toc": 6000})
        self.assertEqual([orbit.reference_time for orbit in decode(both).orbits], [(2**15 + 1234) * 8 + 14, 48014])

    def test_unhealthy_later(self):
        """And also if it is healthy again"""
        for first, second in ((0, 1), (1, 0)):
            result = decode(message(43200, 5, {**SAID, "SatH1": first}) + message(43230, 3, {**SAID, "SatH1": second}))
            self.assertEqual([orbit.healthy for orbit in result.orbits], [False])
            self.assertIs(result.healthy, False)

    def test_health_without_an_orbit(self):
        """One subframe 1 is enough for it"""
        for ill, healthy in ((0, True), (1, False)):
            result = decode(message(43200, 2, {**SAID, "SatH1": ill}))
            self.assertEqual((result.orbits, result.healthy), ((), healthy))
        self.assertIsNone(decode(message(43206, 4)).healthy)

    def test_errors(self):
        right = message(43200, 3)
        expected = decode(right)

        def wrong(*places) -> Message:
            return decode([bit ^ (n in places) for n, bit in enumerate(right)])

        self.assertEqual(wrong(100, 400, 899), expected)           # one in each subframe is put right
        self.assertEqual(wrong(100, 200).orbits, ())               # two blocks of one subframe are too many
        self.assertEqual(wrong(100, 200).marks, expected.marks)
        self.assertEqual(wrong(17), Message(expected.marks[1:]))   # neither the time nor the health from a word with an error
        self.assertEqual(wrong(3).marks, expected.marks[1:])
        # A good copy goes before one with an error
        twice = message(43200, 8)
        twice[130] ^= 1
        twice[128] ^= 1  # with these two in one block it is put right to something wrong
        self.assertEqual(decode(twice).orbits, expected.orbits)

    def test_slip(self):
        """Half a turn between two words, after which all is inverted. The parity of that is right"""
        bits = message(43200, 6)
        slipped = decode(bits[:360] + [1 - bit for bit in bits[360:]])
        self.assertEqual(slipped.marks, decode(bits).marks)
        self.assertEqual(slipped.orbits, ())
        self.assertEqual(len(decode(bits[:300] + [1 - bit for bit in bits[300:]]).orbits), 1)  # just between two subframes

    def test_wrong_subframe(self):
        """A time and a number of the subframe that do not go together, with right parity"""
        bits = message(43200, 1)
        self.assertEqual(len(decode(bits).marks), 1)
        bits[15:18] = [0, 1, 0]
        bits[26:30] = parity(bits[15:26])
        self.assertEqual(decode(bits).marks, ())

    def test_end_of_the_week(self):
        """The week of GPS ends 14 seconds before that of BeiDou, and week 990 of BeiDou has 991 after it"""
        rng = np.random.default_rng(4)
        said = {**SAID, "toc": 0, "toe": 0}
        bits = subframe(604788, said, rng) + subframe(604794, said, rng) + message(0, 3, said)
        result = decode(bits)
        self.assertEqual([mark.time for mark in result.marks], [2, 8, 14, 20, 26])
        self.assertEqual(result.week, 991 + 1356)
        before = decode(subframe(604782, said, rng) + bits)
        self.assertEqual((before.marks[0].time, before.week), (604796, 991 + 1356))  # that of the last subframe 1
        # The last subframe 1 of a week ends before that of GPS does. The week is that of the last mark
        last = message(604770, 5, {**said, "WN": 990})
        self.assertEqual((decode(last).marks[-1].time, decode(last).week), (8, 991 + 1356))
        self.assertEqual((decode(last[:600]).marks[-1].time, decode(last[:600]).week), (604790, 990 + 1356))
        broken = message(604770, 6, {**said, "WN": 990})
        broken[1600] ^= 1
        broken[1650] ^= 1  # the new week of BeiDou has begun, but its subframe 1 only gives the time
        self.assertEqual((decode(broken).marks[-1].time, decode(broken).week), (14, 991 + 1356))
        self.assertEqual((result.orbits[0].reference_time, result.orbits[0].clock_time), (14, 14))

    def test_stationary(self):
        """D2: 500 bits a second and no NH, but the same preamble and the same first words"""
        self.assertFalse({1, 2, 3, 4, 5, 59, 60, 61, 62, 63} & set(BEIDOU_B1I.prns))
        fast = np.repeat(1.0 - 2 * np.array(message(43200, 20)), 2)
        self.assertEqual(d1_1_0.decode(track(fast, 3)), Message())
        self.assertEqual(decode(message(43200, 3), 59), Message())
        self.assertEqual(d1_1_0.decode(track(fast, 17)), Message())  # one that nobody knows to be stationary
        signal = replace(BEIDOU_B1I, prns=(3,))
        receiver = Receiver({signal: Samples(np.zeros(20000), 2000.0, signal.carrier)})
        with (mock.patch("dsp_coproc_python.gnss.receiver_1_0.Search") as search,
              mock.patch("dsp_coproc_python.gnss.receiver_1_0.follow_all", return_value=[track(fast, 3)])):
            search.return_value.find.return_value = Found(99.0, 0.0, 0.0)
            with self.assertRaisesRegex(ValueError, "C03: no time"):
                receiver.run()

    def test_nothing(self):
        noise = np.random.default_rng(5).normal(size=60000)
        for count in (0, 5, 30, 1000, 60000):
            self.assertEqual(d1_1_0.decode(track(noise[:count])), Message())


if __name__ == "__main__":
    unittest.main()
