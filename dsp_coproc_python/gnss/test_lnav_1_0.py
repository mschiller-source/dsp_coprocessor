# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Checks what lnav_1_0 reads in the data of GPS

    python -m unittest dsp_coproc_python.gnss.test_lnav_1_0

The places of the numbers are written here a second time, as IS-GPS-200 has them in figure 20-1: bits of the subframe, from 1 on.
"""
import math
import unittest

import numpy as np

from dsp_coproc_python.gnss import lnav_1_0
from dsp_coproc_python.gnss.signals_1_0 import GPS_L1CA
from dsp_coproc_python.gnss.tracking_1_0 import Track

PARITY = ((29, "1 2 3 5 6 10 11 12 13 14 17 18 20 23"), (30, "2 3 4 6 7 11 12 13 14 15 18 19 21 24"),
          (29, "1 3 4 5 7 8 12 13 14 15 16 19 20 22"), (30, "2 4 5 6 8 9 13 14 15 16 17 20 21 23"),
          (30, "1 3 5 6 7 9 10 14 15 16 17 18 21 22 24"), (29, "3 5 6 8 9 10 11 13 15 19 22 23 24"))  # table 20-XIV
# Name: subframe, (first bit, last bit) of each part, scale, whether it has a sign
PLACES = {
    "week": (1, ((61, 70),), 1, False), "health": (1, ((77, 82),), 1, False), "delay": (1, ((197, 204),), 2 ** -31, True),
    "iodc": (1, ((83, 84), (211, 218)), 1, False), "clock_time": (1, ((219, 234),), 2 ** 4, False),
    "af2": (1, ((241, 248),), 2 ** -55, True), "af1": (1, ((249, 264),), 2 ** -43, True), "af0": (1, ((271, 292),), 2 ** -31, True),
    "iode2": (2, ((61, 68),), 1, False), "crs": (2, ((69, 84),), 2 ** -5, True), "delta_n": (2, ((91, 106),), math.pi / 2 ** 43, True),
    "m0": (2, ((107, 114), (121, 144)), math.pi / 2 ** 31, True), "cuc": (2, ((151, 166),), 2 ** -29, True),
    "e": (2, ((167, 174), (181, 204)), 2 ** -33, False), "cus": (2, ((211, 226),), 2 ** -29, True),
    "root_a": (2, ((227, 234), (241, 264)), 2 ** -19, False), "reference_time": (2, ((271, 286),), 2 ** 4, False),
    "cic": (3, ((61, 76),), 2 ** -29, True), "omega0": (3, ((77, 84), (91, 114)), math.pi / 2 ** 31, True),
    "cis": (3, ((121, 136),), 2 ** -29, True), "i0": (3, ((137, 144), (151, 174)), math.pi / 2 ** 31, True),
    "crc": (3, ((181, 196),), 2 ** -5, True), "omega": (3, ((197, 204), (211, 234)), math.pi / 2 ** 31, True),
    "omega_dot": (3, ((241, 264),), math.pi / 2 ** 43, True), "iode3": (3, ((271, 278),), 1, False),
    "i_dot": (3, ((279, 292),), math.pi / 2 ** 43, True)}
IONOSPHERE = ((69, 2 ** -30), (77, 2 ** -27), (91, 2 ** -24), (99, 2 ** -24), (107, 2 ** 11), (121, 2 ** 14), (129, 2 ** 16),
              (137, 2 ** 16))
# Two bits before them, and subframes 1 to 3 of G16 as they were received on 2025-01-17 at 17:41 UTC
RECEIVED = int("8b04b4d285669004b50005e273a172ae7176de42abfd4a049e9274a1ad60000052ec2792d888b04b4d28568adc2d024c78de90dee7cc84c5008e41dd93b"
               "99fa030c287df29b3399e529f508b04b4d2856ab54ff6a58382930ac5ffa7d850724f6f2220d23a9a0f2080ffa3627f480423c", 16)
NAMES = ("clock_time af0 af1 af2 crs delta_n m0 cuc e cus root_a reference_time cic omega0 cis i0 crc omega omega_dot i_dot delay").split()
# The same orbit in the file of the International GNSS Service for that day
PUBLISHED = """496800 -7.54809007049e-05 9.32232069317e-12 0 18.375 5.08735476589e-09 1.36186645703 1.05984508991e-06 0.0144979469478
    5.8114528656e-06 5153.67421722 496800 -2.79396772385e-07 2.16083221278 1.63912773132e-07 0.959943850932 272.40625 0.869022776938
    -8.46820987779e-09 -2.39295681911e-11 -1.07102096081e-08"""
# The same of page 18 of subframe 4, 11 minutes later. The numbers are those in the file of the day after
RECEIVED_PAGE = int("8b04b4d28634c70781e03bbf80529d09fffd9ffffff09ffffff58083cb801289073fb7fff5c", 16)
PUBLISHED_PAGE = (2.7940e-08, 2.2352e-08, -1.1921e-07, 5.9605e-08, 1.5155e+05, -1.6384e+05, 0, 1.3107e+05)
NOT_IN_ORBIT = ("week", "health", "iodc", "iode2", "iode3")


def put(bits: list, parts: tuple, value: int):
    places = [n for first, last in parts for n in range(first, last + 1)]
    for n, bit in zip(places, f"{value % (1 << len(places)):0{len(places)}b}"):
        bits[n - 1] = int(bit)


def numbers(rng, issue: int, **fixed) -> dict:
    """Any number of the message as it is sent, without its scale"""
    result = {}
    for name, (_, parts, _, signed) in PLACES.items():
        count = sum(last - first + 1 for first, last in parts)
        result[name] = int(rng.integers(-(1 << count - 1), 1 << count - 1) if signed else rng.integers(0, 1 << count))
    return result | {"iodc": 0x300 | issue, "iode2": issue, "iode3": issue, "health": 0} | fixed


def subframe(kind: int, rng, values: dict = None, ionosphere: tuple = None, page: int = 56) -> list:
    """300 bits. All that is not given is random. The time and the parity come in stream()"""
    bits = rng.integers(0, 2, 300).tolist()
    put(bits, ((1, 8),), 0b10001011)
    put(bits, ((50, 52),), kind)
    for name, value in (values or {}).items():
        if PLACES[name][0] == kind:
            put(bits, PLACES[name][1], value)
    if ionosphere:
        put(bits, ((61, 68),), 0b01 << 6 | page)
        for (first, _), value in zip(IONOSPHERE, ionosphere):
            put(bits, ((first, first + 7),), value)
    return bits


def stream(subframes: list, time: int) -> np.ndarray:
    """What is sent, 0 or 1, with two bits before it. time: when the first subframe starts, which has to fit its number"""
    sent = [0, 0]
    for n, bits in enumerate(subframes):
        put(bits, ((31, 47),), (time // 6 + n + 1) % 100800)
        for word in range(0, 300, 30):
            data, d29, d30 = bits[word:word + 24], *sent[-2:]
            sent += [bit ^ d30 for bit in data]
            sent += [({29: d29, 30: d30}[last] + sum(data[int(n) - 1] for n in used.split())) % 2 for last, used in PARITY]
    return np.array(sent)


def decode(bits: np.ndarray, prn: int = 7, noise: float = 0.0, signs=1.0):
    values = np.repeat((1.0 - 2 * bits) * signs, 20)
    values = values + noise * np.random.default_rng(1).normal(size=len(values))
    zeros = np.zeros(len(values))
    track = Track(GPS_L1CA, prn, 1e4, np.arange(len(values)) * 10, zeros, zeros, zeros, np.repeat(values[:, None] + 0j, 4, axis=1), None)
    return lnav_1_0.decode(track)


class Lnav(unittest.TestCase):
    def check(self, orbit, sent: dict):
        for name, (_, _, scale, _) in PLACES.items():
            if name not in NOT_IN_ORBIT:
                self.assertAlmostEqual(getattr(orbit, name) / scale, sent[name], delta=1e-5, msg=name)

    def test_all_numbers(self):
        rng = np.random.default_rng(1)
        for prn in range(1, 6):
            sent = numbers(rng, 17 * prn)
            bits = stream([subframe(kind, rng, sent) for kind in (3, 4, 5, 1, 2)], 345612)
            signs = np.where(np.arange(len(bits)) < 700, 1, -1)  # the carrier loop has slipped
            message = decode(bits, prn, 0.5, signs)
            self.assertEqual([mark.kind for mark in message.marks], [3, 4, 5, 1, 2])
            self.assertEqual(message.marks[0][:2], (40, 345612))
            self.assertEqual((message.week, message.ionosphere, len(message.orbits)), (sent["week"], None, 1))
            self.assertEqual((message.orbits[0].satellite, message.orbits[0].healthy), (f"G{prn:02d}", True))
            self.check(message.orbits[0], sent)

    def test_as_received(self):
        message = decode(np.array(list(map(int, f"{RECEIVED:0902b}"))), 16)
        self.assertEqual([mark[1:] for mark in message.marks], [(495660, 1), (495666, 2), (495672, 3)])
        self.assertEqual((message.week, len(message.orbits)), (2349 % 1024, 1))
        orbit, = message.orbits
        self.assertTrue(orbit.healthy)
        for name, expected in zip(NAMES, map(float, PUBLISHED.split())):
            self.assertAlmostEqual(getattr(orbit, name), expected, delta=abs(expected) * 1e-11, msg=name)

    def test_new_issue(self):
        """The orbit changes between subframes 2 and 3: nothing may be mixed"""
        rng = np.random.default_rng(2)
        old, new = numbers(rng, 40), numbers(rng, 41)
        change = [subframe(kind, rng, values) for kind, values in ((1, old), (2, old), (3, new), (4, None), (5, None), (1, new), (2, new))]
        self.assertEqual(decode(stream(change[:6], 345600)).orbits, ())
        orbits = decode(stream(change, 345600)).orbits
        self.assertEqual(len(orbits), 1)
        self.check(orbits[0], new)
        before = [subframe(kind, rng, old) for kind in (3, 4, 5)]
        orbits = decode(stream(before + change, 345600 - 18)).orbits
        self.assertEqual(len(orbits), 2)
        self.check(orbits[0], old)
        self.check(orbits[1], new)

    def test_health(self):
        """It may change without a new issue"""
        rng = np.random.default_rng(3)
        for health in (0b100000, 0b000001):
            good = numbers(rng, 5)
            bad = good | {"health": health}
            for both in ((good, bad), (bad, good)):
                message = decode(stream([subframe(kind, rng, values) for values in both for kind in (1, 2, 3, 4, 5)], 345600))
                self.assertEqual(([orbit.healthy for orbit in message.orbits], message.healthy), ([False], False))

    def test_health_and_a_new_issue(self):
        """It then counts for the old one too, also if only subframe 1 of the new one has come, and without any complete orbit"""
        rng = np.random.default_rng(7)
        for health, healthy in ((0, True), (63, False)):
            old, new = numbers(rng, 40), numbers(rng, 41, health=health)
            sent = [subframe(kind, rng, values) for values in (old, new) for kind in (1, 2, 3, 4, 5)]
            message = decode(stream(sent, 345600))
            self.assertEqual(([orbit.healthy for orbit in message.orbits], message.healthy), ([healthy] * 2, healthy))
            message = decode(stream(sent[:6], 345600))
            self.assertEqual(([orbit.healthy for orbit in message.orbits], message.healthy), ([healthy], healthy))
            message = decode(stream(sent[3:6], 345618))
            self.assertEqual((message.orbits, message.healthy), ((), healthy))
        self.assertIsNone(decode(stream(sent[1:5], 345606)).healthy)

    def test_end_of_the_week(self):
        """The week is that of the last mark, not that of the subframe that says it. It has 10 bits"""
        rng = np.random.default_rng(8)
        for said, following in ((154, 155), (1023, 0)):
            bits = stream([subframe(kind, rng, numbers(rng, 7, week=said)) for kind in (1, 2, 3, 4, 5, 1)], 604770)
            bits[2 + 5 * 300 + 200] ^= 1  # so the one that starts the new week only gives a time
            before, after = decode(bits[:-300]), decode(bits)
            self.assertEqual([(m.marks[-1].time, m.week) for m in (before, after)], [(604794, said), (0, following)])

    def test_errors(self):
        """A wrong bit makes a subframe useless, and an error that the parity does not see is overruled by the other copies"""
        rng = np.random.default_rng(4)
        sent, other = numbers(rng, 6), numbers(rng, 6)
        bits = stream([subframe(kind, rng, sent) for kind in (1, 2, 3)], 345600)
        self.assertEqual(len(decode(bits).orbits), 1)
        bits[2 + 300 + 200] ^= 1
        message = decode(bits)
        self.assertEqual((message.orbits, len(message.marks)), ((), 3))
        copies = [subframe(kind, rng, other if n == 0 and kind == 2 else sent) for n in range(3) for kind in (1, 2, 3, 4, 5)]
        orbits = decode(stream(copies, 345600)).orbits
        self.assertEqual(len(orbits), 1)
        self.check(orbits[0], sent)

    def test_start_in_the_middle(self):
        """Words 8 and 9 look like words 1 and 2 of another time, as in a subframe 5 that G15 and G26 sent on 2025-01-17"""
        rng = np.random.default_rng(6)
        sent = numbers(rng, 7)
        subframes = [subframe(kind, rng, sent) for kind in (4, 5, 1, 2, 3)]
        put(subframes[1], ((211, 218),), 0b10001011)
        put(subframes[1], ((241, 257),), 561078 // 6)
        put(subframes[1], ((260, 262),), 3)
        message = decode(stream(subframes, 345618))
        self.assertEqual([mark.time for mark in message.marks], [345618, 345624, 345630, 345636, 345642])
        self.assertEqual(len(message.orbits), 1)

    def test_ionosphere(self):
        rng = np.random.default_rng(5)
        sent = (28, -128, -1, 127, 45, -3, 0, -128)
        message = decode(stream([subframe(4, rng, ionosphere=sent)], 345618))
        self.assertEqual(message.ionosphere, tuple(value * scale for value, (_, scale) in zip(sent, IONOSPHERE)))
        self.assertIsNone(decode(stream([subframe(4, rng, ionosphere=sent, page=55)], 345618)).ionosphere)
        message = decode(np.array(list(map(int, f"{RECEIVED_PAGE:0302b}"))), 16)
        self.assertEqual(message.marks[0].time, 496278)
        np.testing.assert_allclose(message.ionosphere, PUBLISHED_PAGE, rtol=5e-5)


if __name__ == "__main__":
    unittest.main()
