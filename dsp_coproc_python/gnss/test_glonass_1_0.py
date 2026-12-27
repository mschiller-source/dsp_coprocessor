# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Checks the decoder and the orbits of GLONASS with data made here, and with strings that satellites have sent

    python -m unittest dsp_coproc_python.gnss.test_glonass_1_0

The numbers of the interface document are written here a second time, and not taken from the module.
"""
import datetime
import tempfile
import unittest
from pathlib import Path

import numpy as np

from dsp_coproc_python.gnss import glonass_1_0 as glonass
from dsp_coproc_python.gnss.orbits_1_0 import Orbits
from dsp_coproc_python.gnss.signals_1_0 import GLONASS_L1OF
from dsp_coproc_python.gnss.tracking_1_0 import Track

# Table 4.13, as it is printed
PRINTED = ("9, 10, 12, 13, 15, 17, 19, 20, 22, 24, 26, 28, 30, 32, 34, 35, 37, 39, 41, 43, 45, 47, 49, 51, 53, 55, 57, 59, 61, 63, 65, 66, "
           "68, 70, 72, 74, 76, 78, 80, 82, 84",
           "9, 11, 12, 14, 15, 18, 19, 21, 22, 25, 26, 29, 30, 33, 34, 36, 37, 40, 41, 44, 45, 48, 49, 52, 53, 56, 57, 60, 61, 64, 65, 67, "
           "68, 71, 72, 75, 76, 79, 80, 83, 84",
           "10-12, 16-19, 23-26, 31-34, 38-41, 46-49, 54-57, 62-65, 69-72, 77-80, 85", "13-19, 27-34, 42-49, 58-65, 73-80",
           "20-34, 50-65, 81-85", "35-65", "66-85")
MARK = "111110001101110101000010010110"

# What is where in strings 1 to 5: first and last place, and a sign or not. Table 4.6 and 4.11
WORDS = {"m": (81, 84, False), "hour": (72, 76, False), "minute": (66, 71, False), "half": (65, 65, False), "tb": (70, 76, False),
         "place": (9, 35, True), "speed": (41, 64, True), "pull": (36, 40, True), "bad": (80, 80, False), "ill": (65, 65, False),
         "gamma": (69, 79, True), "tau": (59, 80, True), "slot": (11, 15, False), "day": (16, 26, False), "interval": (32, 36, False),
         "almanac": (70, 80, False), "utc": (38, 69, True), "gps": (10, 31, True)}

SLOT, CHANNEL = 14, -7
PLACE, SPEED, PULL = (-2622982.910, 25245592.773, -2606450.195), (118.961, 382.077, 3552.096), (2.8e-6, 0.93e-6, -0.93e-6)
NEXT = (-2312280.76172, 25128427.73440, 3805470.21484)  # half an hour later, as this satellite, R14, sent it then
TB = datetime.datetime(2017, 10, 24, 14, 15)            # in Moscow
START = datetime.datetime(2017, 10, 24, 14, 17, 0)      # of a frame

# Strings 1 to 5 that R10 and R03 sent on 2017-10-16, as hexadecimal numbers of 85 bits, from a recording: channel, strings
SENT = ((-7, ("010631253bbd8cd8889d5c", "021620a2ae5104fb8c9cc7", "0300068109e19ad44f9d2b", "048097092000026147a90f",
              "0551e00000008300001825")),
        (5, ("01063198840b2a5bd16dea", "021620897a5d816ad3ead4", "03001630afb8897751fbcc", "04876e6260711241478d80",
             "0551e00000008300001825")))
# What the International GNSS Service has of them: satellite, clock, its rate, kilometres, km/s and km/s^2 in x, y and z
FILE = (("R10", 9.002164006233e-06, 0.0, (-6.929076660156e+03, -8.049576171875e+03, 2.317795166016e+04),
         (2.327084541321e+00, -2.167557716370e+00, -6.491184234619e-02), (-9.313225746155e-10, 0.0, -2.793967723846e-09)),
        ("R03", 1.133903861046e-04, 9.094947017729e-13, (1.932217822266e+04, 1.161048925781e+04, 1.201024755859e+04),
         (-1.532237052917e+00, -5.923738479614e-01, 3.042900085449e+00), (4.656612873077e-09, 0.0, -9.313225746155e-10)))


def places(text: str) -> list:
    parts = [part.split("-") for part in text.split(", ")]
    return [n for part in parts for n in range(int(part[0]), int(part[-1]) + 1)]


def encoded(**words) -> list:
    """The 85 bits of a string, the first one sent first"""
    at = [0] * 86
    for name, value in words.items():
        first, last, signed = WORDS[name]
        size, bits = abs(value), last - first + 1 - signed
        assert size < 1 << bits, name
        for n in range(bits):
            at[first + n] = size >> n & 1
        if signed:
            at[last] = int(value < 0)
    for n, text in enumerate(PRINTED):
        at[n + 1] = sum(at[place] for place in places(text)) % 2
    at[8] = sum(at) % 2
    return at[:0:-1]


def frame(start: datetime.datetime, slot=SLOT, tb=TB, **changes) -> list:
    """All 15 strings, of which the last ten have only their number"""
    day = (start - datetime.datetime(2016, 1, 1)).days + 1
    said = [{"hour": start.hour, "minute": start.minute, "half": start.second // 30}, {"tb": (tb.hour * 60 + tb.minute) // 15, "bad": 0},
            {"ill": 0, "gamma": round(1e-12 * 2 ** 40)}, {"tau": round(-2.186e-5 * 2 ** 30), "slot": slot, "day": day},
            {"almanac": day, "interval": 6, "utc": round(3e-8 * 2 ** 31), "gps": round(-1.1e-8 * 2 ** 30)}, *({} for _ in range(10))]
    for axis in range(3):
        said[axis].update(place=round(PLACE[axis] / 1e3 * 2 ** 11), speed=round(SPEED[axis] / 1e3 * 2 ** 20),
                          pull=round(PULL[axis] / 1e3 * 2 ** 30))
    for words in said:
        words.update({name: value for name, value in changes.items() if name in words})
    return [encoded(m=n + 1, **words) for n, words in enumerate(said)]


def received(strings: list) -> np.ndarray:
    """One value for each millisecond"""
    values = []
    for bits in strings:
        level = 0
        for bit in bits:
            level ^= bit
            values += [1 - 2 * level] * 10 + [2 * level - 1] * 10
        values += [1 - 2 * int(chip) for chip in MARK for _ in range(10)]
    return np.array(values, float)


def track(values: np.ndarray, channel: int = CHANNEL) -> Track:
    zeros = np.zeros(len(values))
    sums = np.repeat(values[:, None].astype(np.complex64), 4, axis=1)
    return Track(GLONASS_L1OF, channel, 1e4, np.arange(len(values)) * 10, zeros, zeros, zeros, sums, None)


def gps_time(moscow: datetime.datetime) -> float:
    return (moscow - datetime.timedelta(hours=3) - datetime.datetime(1980, 1, 6)).total_seconds() % 604800 + 18


class Strings(unittest.TestCase):
    def test_checksums(self):
        self.assertEqual([sorted(check) for check in glonass.CHECKS], [places(text) for text in PRINTED])

    def test_wrong_bits(self):
        """Each single one is put right as the formula of the ICD says, and two are always seen"""
        rng = np.random.default_rng(1)
        bits = np.array(encoded(m=4, tau=-12345, slot=21, day=663))
        np.testing.assert_array_equal(glonass.checked(bits), bits)
        for place in range(1, 86):
            wrong = bits.copy()
            wrong[85 - place] ^= 1
            if place == 8:  # not one of those that can be put right
                self.assertIsNone(glonass.checked(wrong))
            else:
                np.testing.assert_array_equal(glonass.checked(wrong), bits)
        for _ in range(300):
            wrong = bits.copy()
            wrong[rng.choice(85, 2, replace=False)] ^= 1
            self.assertIsNone(glonass.checked(wrong))

    def test_message(self):
        """A frame from its middle on and the next one, upside down, with noise and with half a turn of the carrier inside a string"""
        rng = np.random.default_rng(2)
        both = received(frame(START) + frame(START + datetime.timedelta(seconds=30)))
        values = -both[13217:]
        values[21040:] *= -1
        message = glonass.decode(track(values + rng.normal(0, 1.0, len(values))))
        # String 8 is the first complete one
        self.assertEqual([mark.kind for mark in message.marks], [*range(1, 16)])
        for mark in message.marks:
            self.assertEqual(mark.record, 30000 - 13217 + (mark.kind - 1) * 2000)
            self.assertEqual(mark.time, gps_time(START) + 30 + (mark.kind - 1) * 2)
        self.assertEqual(len(message.orbits), 1)
        orbit = message.orbits[0]
        self.assertEqual((orbit.satellite, orbit.prn, orbit.system, orbit.healthy), ("R14", -7, "R", True))
        self.assertEqual(orbit.reference_time, gps_time(TB))
        np.testing.assert_allclose(orbit.position, PLACE, rtol=0, atol=0.25)
        np.testing.assert_allclose(orbit.velocity, SPEED, rtol=0, atol=5e-4)
        np.testing.assert_allclose(orbit.acceleration, PULL, rtol=0, atol=5e-7)
        self.assertAlmostEqual(orbit.clock, 2.186e-5, delta=5e-10)
        self.assertAlmostEqual(orbit.clock_rate, 1e-12, delta=5e-13)

    def test_from_the_sky(self):
        for (channel, sent), (satellite, clock, rate, *axes) in zip(SENT, FILE):
            message = glonass.decode(track(received([[int(string, 16) >> n & 1 for n in range(84, -1, -1)] for string in sent]), channel))
            # 12:24:30 in Moscow, on a Monday
            self.assertEqual([mark.time for mark in message.marks], [86400 + 9 * 3600 + 24 * 60 + 30 + 18 + 2 * n for n in range(5)])
            orbit, = message.orbits
            self.assertEqual((orbit.satellite, orbit.prn, orbit.healthy), (satellite, channel, True))
            self.assertEqual(orbit.reference_time, 86400 + 9 * 3600 + 15 * 60 + 18)
            for measured, expected in zip((orbit.position, orbit.velocity, orbit.acceleration), axes):
                np.testing.assert_allclose(measured, np.array(expected) * 1e3, rtol=1e-11, atol=1e-15)
            self.assertAlmostEqual(orbit.clock, clock, delta=1e-15)
            self.assertAlmostEqual(orbit.clock_rate, rate, delta=1e-20)

    def test_parts(self):
        """Without the day there is no time, and without one of its four strings no orbit"""
        whole = received(frame(START))
        self.assertEqual(glonass.decode(track(np.zeros(100))).marks, ())
        self.assertEqual(glonass.decode(track(np.random.default_rng(3).normal(size=20000))).marks, ())
        self.assertEqual(glonass.decode(track(whole[:8500])).marks, ())
        short = glonass.decode(track(whole[:10000]))
        self.assertEqual([mark.kind for mark in short.marks], [1, 2, 3, 4, 5])
        self.assertEqual(len(short.orbits), 1)
        broken = whole.copy()
        broken[4200:4220] *= -1  # one bit of string 3 as the opposite, so two wrong differences
        message = glonass.decode(track(broken))
        self.assertEqual((len(message.marks), message.orbits), (14, ()))

    def test_health_and_slot(self):
        for change in ({"bad": 1}, {"ill": 1}):
            self.assertFalse(glonass.decode(track(received(frame(START, **change)))).orbits[0].healthy)
        self.assertEqual(glonass.decode(track(received(frame(START, slot=0)))).orbits, ())
        self.assertEqual(glonass.decode(track(received(frame(START, place=0)))).orbits, ())

    def test_unhealthy_later(self):
        """Whoever was unhealthy once is not used, whichever came first, and also if that frame gives no orbit"""
        half = datetime.timedelta(seconds=30)
        for change in ({"bad": 1}, {"ill": 1}):
            good, bad = frame(START), frame(START + half, **change)
            for strings in (good + bad, frame(START, **change) + frame(START + half), good + bad[:3]):
                message = glonass.decode(track(received(strings)))
                self.assertEqual(([orbit.healthy for orbit in message.orbits], message.healthy), ([False], False))
        self.assertIs(glonass.decode(track(received(good + good))).healthy, True)

    def test_health_without_an_orbit(self):
        for change, healthy in (({}, True), ({"bad": 1}, False)):
            message = glonass.decode(track(received(frame(START, **change)[1:3])))
            self.assertEqual((message.marks, message.orbits, message.healthy), ((), (), healthy))
        self.assertIsNone(glonass.decode(track(received(frame(START)[3:7]))).healthy)

    def test_end_of_four_years(self):
        """The day and the number of the interval may come from different frames, one on each side of that midnight"""
        start = datetime.datetime(2027, 12, 31, 23, 59, 30)
        after = start + datetime.timedelta(seconds=30)
        tb = datetime.datetime(2027, 12, 31, 23, 45)
        values = received(frame(start, tb=tb, day=1461, almanac=1461, interval=8) + frame(after, tb=tb, day=1, almanac=1, interval=9)
                          + frame(after + datetime.timedelta(seconds=30), tb=tb, day=1, almanac=1, interval=9))
        first, others = values.copy(), values.copy()  # without string 5 of the first frame, or of the two others
        first[8200:8220] *= -1
        others[38200:38220] *= -1
        others[68200:68220] *= -1
        for name, sent, cut in (*((f"{cut} s cut off", values, cut) for cut in (0, 1, 3, 7, 9, 11)),
                                ("interval of the second one", first, 0),
                                ("interval of the first one", others, 1)):
            with self.subTest(name):
                for part in (len(values), 45000):
                    message = glonass.decode(track(sent[cut * 1000:part]))
                    self.assertGreater(len(message.marks), 5)
                    self.assertEqual({(mark.time - mark.record / 1000) % 604800 for mark in message.marks},
                                     {(gps_time(start) + cut) % 604800})

    def test_midnight(self):
        """In Moscow, from a Saturday to a Sunday, and at the end of the GPS week, which is 18 seconds before three o'clock there"""
        for start, seconds in ((datetime.datetime(2017, 10, 28, 23, 59, 30), 21), (datetime.datetime(2017, 10, 29, 2, 59, 30), 3)):
            after = start + datetime.timedelta(seconds=30)
            tb = after + datetime.timedelta(minutes=15)
            both = frame(start, tb=after - datetime.timedelta(minutes=15)) + frame(after, tb=tb)
            message = glonass.decode(track(received(both)[seconds * 1000:]))
            first = gps_time(after) % 604800
            self.assertEqual({(mark.time - mark.record // 1000) % 604800 for mark in message.marks}, {(first - 30 + seconds) % 604800})
            self.assertLess(max(mark.time for mark in message.marks), 604800)
            self.assertEqual([orbit.reference_time for orbit in message.orbits], [gps_time(tb) % 604800])

    def test_system_time(self):
        bits = np.array(encoded(m=5, almanac=663, interval=6, utc=-64, gps=-12))
        time = glonass.system_time(glonass.String(bits))
        self.assertEqual(time, (6, 663, -64 / 2 ** 31, -12 / 2 ** 30))


class Loops(unittest.TestCase):
    def test_noise_of_the_code(self):
        """The code of a weak satellite may move by 17 m in a second, but not by the 57 m of a missing sample at 5.3 MSPS"""
        for metres, kept in ((17, True), (57, False)):
            values = track(np.ones(10000))
            values.code_phase[5000:] = metres / 586.7
            self.assertEqual(values.good.stop == 10000, kept)


class Orbit(unittest.TestCase):
    @staticmethod
    def orbit(**changes):
        values = dict(satellite="R14", prn=-7, reference_time=1000.0, healthy=True, position=PLACE, velocity=SPEED, acceleration=PULL,
                      clock=1e-5, clock_rate=1e-10)
        return glonass.GlonassOrbit(**{**values, **changes})

    def test_half_an_hour(self):
        """As far as the satellite itself says where it is then"""
        orbit = self.orbit()
        np.testing.assert_allclose(orbit.at(1000)[0], PLACE, rtol=0, atol=1e-6)
        position, clock = orbit.at(2800)
        self.assertLess(np.linalg.norm(position - NEXT), 6)
        self.assertAlmostEqual(clock, 1e-5 + 1.8e-7, delta=1e-15)
        # Smooth where one more whole step is made, also before the reference time
        for edge in (1060, 940, 1000):
            before, after = orbit.at(edge - 1e-3)[0], orbit.at(edge + 1e-3)[0]
            speed = (after - before) / 2e-3
            self.assertAlmostEqual(np.linalg.norm(speed), np.linalg.norm(SPEED), delta=2)

    def test_there_and_back(self):
        """Without the flat Earth, energy and angular momentum of the unturned frame stay the same. With it, energy and the part along
        the axis do"""
        orbit = self.orbit(acceleration=(0.0, 0.0, 0.0))

        def kept(time):
            r = orbit.at(time)[0]
            v = (orbit.at(time + 0.5)[0] - orbit.at(time - 0.5)[0]) + np.cross([0, 0, 7.292115e-5], r)
            d = np.linalg.norm(r)
            flat = 398600.4418e9 / d * 1082625.75e-9 * (6378136 / d) ** 2 * (1.5 * (r[2] / d) ** 2 - 0.5)
            return v @ v / 2 - 398600.4418e9 / d + flat, np.cross(r, v)[2]

        first = kept(1000)
        for time in (100, 2700):
            np.testing.assert_allclose(kept(time), first, rtol=1e-8)

    def test_valid(self):
        orbit = self.orbit(reference_time=604000.0)
        self.assertTrue(orbit.valid(500))
        self.assertFalse(orbit.valid(604000 - 1801))
        self.assertEqual(orbit.group_delay(GLONASS_L1OF), 0)

    def test_file(self):
        """Two entries of a RINEX file, with four and with five lines, and one of a satellite that is not where it says"""
        lines = ["R14 2017 10 24 11 15 00 2.186000347140e-05 0.000000000000e+00 4.137000000000e+04",
                 "    -2.622982910160e+03 1.189613342290e-01 2.793967723850e-09 0.000000000000e+00",
                 "     2.524559277340e+04 3.820772171020e-01 9.313225746150e-10-7.000000000000e+00",
                 "    -2.606450195310e+03 3.552096366880e+00-9.313225746150e-10 0.000000000000e+00"]
        ill = [lines[0].replace("R14", "R15"), lines[1][:-19] + " 1.000000000000e+00", *lines[2:], "     0.0"]
        nowhere = [lines[0].replace("R14", "R16"), *("    " + " 0.000000000000e+00" * 4 for _ in range(3))]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "orbits.rnx")
            path.write_text("\n".join([f"{'':60}END OF HEADER", *ill, *nowhere, *lines]) + "\n")
            orbits = Orbits.read(path)
        self.assertEqual(set(orbits.entries), {"R14", "R15"})
        orbit = orbits.entries["R14"][0]
        self.assertEqual((orbit.prn, orbit.healthy, orbit.reference_time), (-7, True, gps_time(TB)))
        np.testing.assert_allclose(orbit.position, PLACE, rtol=0, atol=0.01)
        np.testing.assert_allclose(orbit.velocity, SPEED, rtol=0, atol=1e-3)
        np.testing.assert_allclose(orbit.acceleration, PULL, rtol=0, atol=1e-8)
        self.assertEqual(orbit.clock, 2.186000347140e-05)
        self.assertFalse(orbits.entries["R15"][0].healthy)


if __name__ == "__main__":
    unittest.main()
