# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Checks what inav_1_0 reads in the data of Galileo

    python -m unittest dsp_coproc_python.gnss.test_inav_1_0

The places of the numbers are written here a second time, from tables 42 to 46 of the Galileo OS SIS ICD: bits of the word, from 0 on.
"""
import math
import unittest

import numpy as np

from dsp_coproc_python.gnss import inav_1_0
from dsp_coproc_python.gnss.signals_1_0 import GALILEO_E1
from dsp_coproc_python.gnss.tracking_1_0 import Track

# Name: type of the word, first bit, bits, scale, whether it has a sign
PLACES = {
    "reference_time": (1, 16, 14, 60, False), "m0": (1, 30, 32, math.pi / 2 ** 31, True), "e": (1, 62, 32, 2 ** -33, False),
    "root_a": (1, 94, 32, 2 ** -19, False),
    "omega0": (2, 16, 32, math.pi / 2 ** 31, True), "i0": (2, 48, 32, math.pi / 2 ** 31, True),
    "omega": (2, 80, 32, math.pi / 2 ** 31, True), "i_dot": (2, 112, 14, math.pi / 2 ** 43, True),
    "omega_dot": (3, 16, 24, math.pi / 2 ** 43, True), "delta_n": (3, 40, 16, math.pi / 2 ** 43, True),
    "cuc": (3, 56, 16, 2 ** -29, True), "cus": (3, 72, 16, 2 ** -29, True), "crc": (3, 88, 16, 2 ** -5, True),
    "crs": (3, 104, 16, 2 ** -5, True),
    "svid": (4, 16, 6, 1, False), "cic": (4, 22, 16, 2 ** -29, True), "cis": (4, 38, 16, 2 ** -29, True),
    "clock_time": (4, 54, 14, 60, False), "af0": (4, 68, 31, 2 ** -34, True), "af1": (4, 99, 21, 2 ** -46, True),
    "af2": (4, 120, 6, 2 ** -59, True),
    "delay": (5, 57, 10, 2 ** -32, True), "signal": (5, 69, 2, 1, False), "data": (5, 72, 1, 1, False),
    "week": (5, 73, 12, 1, False), "time": (5, 85, 20, 1, False)}
NOT_IN_ORBIT = ("svid", "signal", "data", "week", "time")
PRN = 21
NAMES = ("clock_time af0 af1 af2 crs delta_n m0 cuc e cus root_a reference_time cic omega0 cis i0 crc omega omega_dot i_dot delay").split()
# PRN, healthy, words 1 to 5 as they were received on 2025-01-17 at 17:41 UTC, and the same orbit in the file of the International GNSS
# Service for that day. E26 went on to its next issue between the words 5 and 2. E23 said that its signal was in test
RECEIVED = (
    (26, True, ("043e80c1a57f9af400cc1abaa813a63f", "0c3effc65b197b0b3d16b70f700e3b6b", "1565ffcf8f01f0fc40296bc813aaaaaa",
                "083fad796fd628772c15c97b1caf04a9", "103f6bffdbffbe03affb0b0600030501", "043f80e9b1a2048400cc072ea813a8a7",
                "0c3fffc655197b0b2316ce0f560e1e6b"),
     """495000 -0.0001512737944722 1.098499069485e-11 0 112.9375 2.329739900161e-09 2.660738036271 5.310401320457e-06 0.0003891525557265
     1.087412238121e-05 5440.614336014 495000 -1.862645149231e-08 -2.025483873259 -3.166496753693e-08 0.9931731953872 122.6875
     -1.338099873825 -5.272719629937e-09 1.064330047904e-10 -6.984919309616e-09"""),
    (23, False, ("043e80c096cf0a3000c7279aa81378f7", "083e580b9b16275914fe42ccbc9d04cd", "0c3effc0ce2772035809cc1e5f04296b",
                 "103e5fffa00002030000426d1fffe501", "1565ffcf8f01ff811e296bc80eaaaaaa"),
     """494400 7.918570190668e-06 -3.836930773105e-13 0 33.28125 3.606578799912e-09 0.9253508956648 1.594424247742e-06 0.0003798573743552
     4.671514034271e-06 5440.608514786 494400 -4.470348358154e-08 2.160957641908 0 0.965744641495 242.96875 1.639512604052
     -5.778097823824e-09 1.096474243982e-10 1.862645149231e-09"""))


def put(word: list, first: int, count: int, value: int):
    word[first:first + count] = map(int, f"{value % (1 << count):0{count}b}")


def numbers(rng, **fixed) -> dict:
    """Any number of the message as it is sent, without its scale"""
    result = {name: int(rng.integers(-(1 << count - 1), 1 << count - 1) if signed else rng.integers(0, 1 << count))
              for name, (_, _, count, _, signed) in PLACES.items()}
    return result | {"svid": PRN, "signal": 0, "data": 0, "time": 432015} | fixed


def word(kind: int, rng, values: dict = None, issue: int = 0) -> list:
    """All that is not given is random"""
    bits = rng.integers(0, 2, 128).tolist()
    put(bits, 0, 6, kind)
    if kind <= 4:
        put(bits, 6, 10, issue)
    for name, (where, first, count, _, _) in PLACES.items():
        if where == kind:
            put(bits, first, count, values[name])
    return bits


def page(bits: list, rng) -> list:
    """The 500 symbols of a word, as 0 and 1"""
    even, odd = [0, 0, *bits[:112]], [1, 0, *bits[112:], *rng.integers(0, 2, 64).tolist()]
    register = 0
    for bit in [*even, *odd, *[0] * 24]:  # the remainder of a division, 5.1.9.4
        register = register << 1 | bit
        if register >> 24:
            register ^= sum(1 << n for n in (24, 23, 18, 17, 14, 11, 10, 7, 6, 5, 4, 3, 1, 0))
    symbols = []
    for part in (even, [*odd, *map(int, f"{register:024b}"), *rng.integers(0, 2, 8).tolist()]):
        memory, coded = [0] * 6, []
        for bit in [*part, *[0] * 6]:
            window = [bit, *memory]
            coded += [sum(window[n] for n in (0, 1, 2, 3, 6)) % 2, 1 - sum(window[n] for n in (0, 2, 3, 5, 6)) % 2]
            memory = window[:6]
        symbols += [0, 1, 0, 1, 1, 0, 0, 0, 0, 0, *(coded[row + column * 8] for row in range(8) for column in range(30))]
    return symbols


def decode(words: list, noise: float = 0.0, prn: int = PRN):
    rng = np.random.default_rng(9)
    symbols = np.array([symbol for bits in words for symbol in page(bits, rng)])
    values = 1.0 - 2 * symbols + noise * rng.normal(size=len(symbols))
    zeros = np.zeros(len(values))
    sums = np.repeat(values[:, None] + 0j, 6, axis=1)
    return inav_1_0.decode(Track(GALILEO_E1, prn, 1e4, np.arange(len(values)) * 40, zeros, zeros, zeros, sums, 0))


class Inav(unittest.TestCase):
    def check(self, orbit, sent: dict):
        for name, (_, _, _, scale, _) in PLACES.items():
            if name not in NOT_IN_ORBIT:
                self.assertAlmostEqual(getattr(orbit, name) / scale, sent[name], delta=1e-5, msg=name)

    def test_all_numbers(self):
        rng = np.random.default_rng(1)
        for _ in range(4):
            sent = numbers(rng)
            message = decode([word(kind, rng, sent, 77) for kind in (2, 4, 1, 3, 5)], 0.4)
            self.assertEqual(message.marks, ((2000, 432015, 5),))
            self.assertEqual((message.week, len(message.orbits)), (sent["week"] + 1024, 1))
            self.assertEqual((message.orbits[0].satellite, message.orbits[0].healthy), ("E21", True))
            self.check(message.orbits[0], sent)

    def test_as_received(self):
        for prn, healthy, words, published in RECEIVED:
            message = decode([list(map(int, f"{int(text, 16):0128b}")) for text in words], prn=prn)
            self.assertEqual((message.week, len(message.orbits), len(message.marks)), (2349, 1, 1))
            orbit, = message.orbits
            self.assertEqual((orbit.satellite, orbit.healthy), (f"E{prn}", healthy))
            for name, expected in zip(NAMES, map(float, published.split())):
                self.assertAlmostEqual(getattr(orbit, name), expected, delta=abs(expected) * 1e-11, msg=name)

    def test_new_issue(self):
        rng = np.random.default_rng(2)
        old, new = numbers(rng), numbers(rng)
        change = [word(kind, rng, *values) for kind, values in ((2, (old, 900)), (4, (old, 900)), (1, (new, 901)), (3, (new, 901)),
                                                                (5, (new,)), (2, (new, 901)), (4, (new, 901)))]
        self.assertEqual(decode(change[:6]).orbits, ())
        orbits = decode(change).orbits
        self.assertEqual(len(orbits), 1)
        self.check(orbits[0], new)
        before = [word(1, rng, old, 900), word(3, rng, old, 900), word(5, rng, old | {"time": 431985})]
        orbits = decode(before + change).orbits
        self.assertEqual(len(orbits), 2)
        self.check(orbits[0], old)  # with the word 5 that is nearer to its word 4
        self.check(orbits[1], new)

    def test_health(self):
        rng = np.random.default_rng(3)
        sent = numbers(rng)
        words = [word(kind, rng, sent, 1) for kind in (1, 2, 3, 4, 5)]
        for change in ({"signal": 1}, {"signal": 3}, {"data": 1}):
            bad = word(5, rng, sent | change | {"time": 432017})
            for both in ([*words, bad], [bad, *words]):
                self.assertEqual([orbit.healthy for orbit in decode(both).orbits], [False])

    def test_health_without_an_orbit(self):
        """One word 5 is enough for it"""
        rng = np.random.default_rng(5)
        for change, healthy in (({}, True), ({"signal": 1}, False), ({"data": 1}, False)):
            message = decode([word(kind, rng, numbers(rng, **change), 1) for kind in (1, 5, 2)])
            self.assertEqual((message.orbits, message.healthy), ((), healthy))
        self.assertIsNone(decode([word(kind, rng, numbers(rng), 1) for kind in (1, 2, 3, 4)]).healthy)

    def test_end_of_the_week(self):
        """A word 6 with a time of the week after the one that word 5 has said"""
        rng = np.random.default_rng(6)
        words = [word(5, rng, numbers(rng, week=1300, time=604797)), word(6, rng)]
        put(words[1], 105, 20, 604799)
        self.assertEqual(decode(words).week, 1300 + 1024)
        put(words[1], 105, 20, 1)
        self.assertEqual((decode(words).marks[-1].time, decode(words).week), (1, 1301 + 1024))

    def test_not_complete(self):
        """Without the group delay and the health, and with the word of another satellite"""
        rng = np.random.default_rng(4)
        sent = numbers(rng)
        self.assertEqual(decode([word(kind, rng, sent, 1) for kind in (1, 2, 3, 4)]).orbits, ())
        self.assertEqual(decode([word(kind, rng, sent | {"svid": 22}, 1) for kind in (1, 2, 3, 4, 5)]).orbits, ())


if __name__ == "__main__":
    unittest.main()
