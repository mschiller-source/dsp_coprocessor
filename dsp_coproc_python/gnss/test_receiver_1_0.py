# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Checks the GNSS receiver as a whole: which satellites it looks for and uses, with which orbits, and what it reports

    python -m unittest dsp_coproc_python.gnss.test_receiver_1_0

Most tests give it satellites whose loops have already done their work, so they need no samples. test_recording needs the long recording,
the codes of Galileo and a file with orbits, and is left out without them.
"""
import contextlib
import datetime
import io
import sys
import tempfile
import unittest
from dataclasses import replace
from functools import partial
from pathlib import Path
from unittest import mock

import numpy as np

from dsp_coproc_python.gnss import codes_1_0 as codes
from dsp_coproc_python.gnss import lnav_1_0, receiver_1_0
from dsp_coproc_python.gnss.glonass_1_0 import GlonassOrbit
from dsp_coproc_python.gnss.navigation_1_0 import Message, TimeMark
from dsp_coproc_python.gnss.orbits_1_0 import Orbits, orbit_file
from dsp_coproc_python.gnss.position_1_0 import Fix, look
from dsp_coproc_python.gnss.receiver_1_0 import Receiver, Satellite, _worst, report
from dsp_coproc_python.gnss.samples_1_0 import Samples
from dsp_coproc_python.gnss.search_1_0 import Found
from dsp_coproc_python.gnss.signals_1_0 import BEIDOU_B1C, BEIDOU_B1I, GALILEO_E1, GLONASS_L1OF, GPS_L1CA, SPEED_OF_LIGHT, Key
from dsp_coproc_python.gnss.test_gnss_1_0 import DATA_FOLDER, PLACE, RATE, gps_words, orbit
from dsp_coproc_python.gnss.tracking_1_0 import Track, follow

RECORDING = DATA_FOLDER / "GPS-L1-2022-03-27_15M36.sc16"
FOUND = Found(99.0, 0.0, 0.0)
NO_IONOSPHERE = (0,) * 8


def gps_track(prn: int, time: int, seconds: int = 26) -> Track:
    """What the loops give for a satellite of GPS that says that it is `time` in the first record"""
    words = gps_words(time - time % 6, seconds // 6 + 2, np.random.default_rng(prn))[time % 6 * 50:]
    values = np.repeat(1.0 - 2 * np.array(words), 20)[:seconds * 1000]
    count = np.arange(len(values))
    zeros = np.zeros(len(values))
    return Track(GPS_L1CA, prn, 1e4, count * 10, zeros, zeros, zeros, np.repeat(values[:, None] + 0j, 4, axis=1), None)


class Sky:
    """Satellites, 20 degrees up or more, and the tracks of a recording that begins at 1500 s of the week. Each says the time once, and its
    orbit. A test may change `messages` before run()"""
    RATES = {GPS_L1CA: 1e4, BEIDOU_B1I: 2e4}

    def __init__(self, gps: int, beidou: int = 0, seconds: int = 8, place: np.ndarray = PLACE, seed: int = 11):
        rng = np.random.default_rng(seed)
        self.seconds, self.place = seconds, place
        self.messages, self.tracks = {}, {}
        for signal, count in ((GPS_L1CA, gps), (BEIDOU_B1I, gps + beidou)):
            while len(self.tracks) < count:
                entry = orbit(signal.satellite(20 + len(self.tracks)), *rng.uniform(0, 2 * np.pi, 2), time=1500.0)
                if self.sent(signal, entry, 1504)[1] >= 0.35:
                    self.add(signal, entry)

    def sent(self, signal, entry, arrival: float) -> tuple:
        """(when the satellite sent what arrives then, by its clock, elevation)"""
        before = 0.08
        for _ in range(6):
            view = look(entry, arrival - before, self.place, NO_IONOSPHERE, signal.carrier)
            before = (view.distance + view.delay) / SPEED_OF_LIGHT
        return arrival - before + view.clock - entry.group_delay(signal), view.elevation

    def add(self, signal, entry):
        records = self.seconds * 1000
        seconds = np.arange(records) / 1000
        whole = range(self.seconds + 1)
        late = np.polyfit(whole, [self.sent(signal, entry, 1500 + t)[0] - 1500 - t for t in whole], 4)
        mark = int(np.ceil(1500 + np.polyval(late, 0)))  # record 5 starts at this time
        turns = signal.carrier * (np.polyval(late, seconds) - np.polyval(late, 0))
        chips = (1500 - mark + 0.005 + seconds + np.polyval(late, seconds)) * signal.chip_rate
        key = signal.key(entry.prn)
        self.messages[key] = Message((TimeMark(5, mark, 1),), (entry,), week=2203)
        self.tracks[key] = Track(signal, entry.prn, self.RATES[signal], seconds * self.RATES[signal],
                                 chips - np.arange(records) * signal.chips, 0 * turns, turns, np.ones((records, 4), np.complex64), None)

    def change(self, key: Key, **changes):
        self.messages[key] = replace(self.messages[key], **changes)

    def wrong_clock(self, key: Key, metres: float):
        entry, = self.messages[key].orbits
        self.change(key, orbits=(replace(entry, af0=entry.af0 + metres / SPEED_OF_LIGHT),))

    def file(self, day=None) -> Orbits:
        """As if all of the orbits were in one"""
        return Orbits({entry.satellite: [entry] for message in self.messages.values() for entry in message.orbits}, day=day)

    def run(self, orbits: Orbits = None, **more) -> Receiver:
        signals = {signal: rate for signal, rate in self.RATES.items() if any(key.signal == signal.name for key in self.tracks)}
        receiver = Receiver({signal: Samples(np.zeros(int(self.seconds * rate)), rate, signal.carrier) for signal, rate in signals.items()},
                            orbits, **more)

        def follow_all(signal, _found):
            chosen = [Satellite(track, FOUND) for key, track in self.tracks.items() if key.signal == signal.name]
            receiver.satellites.update({satellite.key: satellite for satellite in chosen})
            return chosen

        decoder = ("test", lambda track: self.messages[track.key])
        with (mock.patch.object(receiver_1_0, "Search") as search, mock.patch.object(receiver, "_follow_all", follow_all),
              mock.patch.dict(receiver_1_0.DECODERS, {GPS_L1CA.name: decoder, BEIDOU_B1I.name: decoder})):
            search.return_value.find.return_value = None
            receiver.run()
        return receiver


def followed(**fields) -> mock.Mock:
    """A Track that is only good for the times of its samples"""
    track = mock.Mock(**fields, begin=0.0)
    track.sample_at, track.second_of = partial(Track.sample_at, track), partial(Track.second_of, track)
    return track


def problems(receiver: Receiver) -> dict:
    return {key.prn: satellite.problem for key, satellite in receiver.satellites.items() if satellite.problem}


def error(receiver: Receiver) -> float:
    """Of the worst position, in metres"""
    return max(np.linalg.norm(fix.position - PLACE) for fix in receiver.fixes.values())


class Whole(unittest.TestCase):
    def test_end_of_the_week(self):
        receiver = Receiver(Samples(np.zeros(260000), 1e4), Orbits())
        # The first one has said the time before the end of the week, the second one only says it after that
        tracks = {5: gps_track(5, 604790), 6: gps_track(6, 604796)}

        def follow_all(signal, prns):
            receiver.satellites = {t.key: Satellite(t, FOUND) for t in tracks.values()}
            return list(receiver.satellites.values())

        with (mock.patch.object(receiver_1_0, "Search") as search, mock.patch.object(receiver, "_follow_all", follow_all)):
            search.return_value.find.return_value = None
            receiver._find(GPS_L1CA)
        times = [satellite.sent(10 * 1e4) for satellite in receiver.satellites.values()]
        np.testing.assert_allclose(times, [604800, 604806], rtol=0, atol=1e-6)
        self.assertEqual({satellite.orbit for satellite in receiver.satellites.values()}, {None})

    def test_orbits_from_the_signal(self):
        """Two signals in recordings with different rates, and decoders that also give the orbits, so without a file"""
        sky = Sky(6, 6)
        receiver = sky.run()
        self.assertEqual(problems(receiver), {})
        for found, count in ((receiver.alone, 6), (receiver.fixes, 12)):
            self.assertEqual(list(found), [4, 5, 6, 7])
            for second, fix in found.items():
                self.assertEqual(len(fix.residuals), count)
                self.assertLess(np.linalg.norm(fix.position - PLACE), 0.2)
                self.assertAlmostEqual(fix.time, 1500 + second, delta=1e-8)
        self.assertEqual(set(receiver.fix(5, (BEIDOU_B1I,)).times), {"B1I"})
        self.assertTrue(all(receiver.has_sent(satellite.orbit) for satellite in receiver.satellites.values()))
        self.assertEqual(receiver.begin, datetime.datetime(2022, 3, 27, 0, 24, 42))  # 1500 - 18 seconds after the start of the week
        text = report(receiver, PLACE)
        self.assertRegex(text, r"BeiDou B1I +6 +6 ")
        self.assertRegex(text, r"All signals +12 +12 ")
        self.assertIn("next to G: B1I", text)
        self.assertNotRegex(text, "contradict|to spare|No satellite has said")
        # With the orbits of a file, and those of the satellites are not used: here they are missing for one of them
        other = sky.file()
        del other.entries["G21"]
        for own_orbits, missing in ((True, {}), (False, {21: "no orbit"})):
            receiver = sky.run(other, own_orbits=own_orbits)
            self.assertEqual(problems(receiver), missing)
            self.assertEqual({receiver.has_sent(s.orbit) for s in receiver.satellites.values() if s.orbit}, {own_orbits})
            self.assertLess(error(receiver), 0.2)

    def test_too_short_for_an_orbit(self):
        message = lnav_1_0.decode(gps_track(5, 0, 12))
        self.assertEqual((message.orbits, message.ionosphere), ((), None))
        self.assertGreater(len(message.marks), 0)

    def test_no_position(self):
        rng = np.random.default_rng(7)
        orbits = Orbits()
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
        self.assertEqual(receiver.satellites[Key("GPS L1 C/A", 11)].problem, "unhealthy")
        used = [satellite.name for satellite in receiver.satellites.values() if not satellite.problem]
        self.assertGreaterEqual(min(sum(name[0] == system for name in used) for system in "GEC"), 6)
        self.assertFalse({"its data has another time", "does not fit the others"} & {s.problem for s in receiver.satellites.values()})
        self.assertLess(np.linalg.norm(np.mean([fix.position for fix in fixes.values()], axis=0) - PLACE), 10)
        text = report(receiver, PLACE)
        self.assertIn("unhealthy", text)
        self.assertIn("begins at 2022-03-27 11:32:0", text)
        self.assertNotIn("contradict", text)


class Health(unittest.TestCase):
    """What a satellite says about itself counts wherever its orbit comes from"""

    def test_without_an_orbit_of_its_own(self):
        """In a short recording, with a file that does not know it yet"""
        sky = Sky(7)
        file = sky.file()
        sky.change(GPS_L1CA.key(22), healthy=False, orbits=())
        for own_orbits in (True, False):
            receiver = sky.run(file, own_orbits=own_orbits)
            self.assertEqual(problems(receiver), {22: "unhealthy"})
            self.assertEqual(len(receiver.fixes[5].residuals), 6)
        # Without a file there is no orbit, but that is not the reason
        self.assertEqual(problems(sky.run()), {22: "unhealthy"})

    def test_another_signal(self):
        """B1C has no decoder. What B1I says about the satellite is true for both, also if it comes later"""
        receiver = prepared(seconds=8)
        entry = overhead("C24")
        receiver.orbits, receiver.sources[BEIDOU_B1I] = Orbits({"C24": [entry]}), None
        for signal, message in ((BEIDOU_B1C, Message()), (BEIDOU_B1I, Message((TimeMark(0, 1500, 1),), healthy=False))):
            track = followed(signal=signal, prn=24, key=signal.key(24), secondary=0, rate=1e3, first=np.arange(8000))
            with (mock.patch.object(receiver_1_0, "Search") as search,
                  mock.patch.object(receiver, "_time_from_secondary", self.set_time),
                  mock.patch.object(receiver, "_follow_all", partial(self.follow, receiver, track)),
                  mock.patch.dict(receiver_1_0.DECODERS, {BEIDOU_B1I.name: ("test", mock.Mock(return_value=message))})):
                search.return_value.find.return_value = None
                receiver._find(signal)
            self.assertEqual({s.problem for s in receiver.satellites.values()}, {"" if signal is BEIDOU_B1C else "unhealthy"})

    @staticmethod
    def follow(receiver, track, *_):
        receiver.satellites[track.key] = Satellite(track, FOUND)
        return [receiver.satellites[track.key]]

    @staticmethod
    def set_time(satellite):
        satellite.reference = (0.0, 1500.0)
        return True

    def test_the_file_says_it(self):
        sky = Sky(7)
        file = sky.file()
        file.entries["G22"] = [replace(file.entries["G22"][0], healthy=False)]
        self.assertEqual(problems(sky.run(file, own_orbits=False)), {22: "unhealthy"})


class Contradictions(unittest.TestCase):
    """Satellites whose orbit or clock is wrong, though they say that they are healthy"""

    def test_wrong_clock(self):
        for key, metres in ((GPS_L1CA.key(22), 100), (GPS_L1CA.key(22), -3000), (BEIDOU_B1I.key(28), 1e6)):
            with self.subTest(metres=metres, key=key):
                sky = Sky(7, 4)
                sky.wrong_clock(key, metres)
                receiver = sky.run()
                self.assertEqual(problems(receiver), {key.prn: "does not fit the others"})
                self.assertLess(error(receiver), 0.2)
                self.assertLess(max(np.linalg.norm(fix.position - PLACE) for fix in receiver.alone.values()), 0.2)
                text = report(receiver)
                self.assertRegex(text, rf"contradict those of the others: {receiver.satellites[key].name}\n")
                self.assertNotIn("WARNING", text)

    def test_two_wrong_clocks(self):
        sky = Sky(9)
        sky.wrong_clock(GPS_L1CA.key(22), 700)
        sky.wrong_clock(GPS_L1CA.key(25), -900)
        receiver = sky.run()
        self.assertEqual(problems(receiver), dict.fromkeys((22, 25), "does not fit the others"))
        self.assertLess(error(receiver), 0.2)

    def test_part_of_the_time(self):
        """It is then left out for the whole recording, and does not come and go"""
        sky = Sky(8, seconds=45)
        entry, = sky.messages[GPS_L1CA.key(23)].orbits
        # From 1532.5 on the second one is nearer in time. It is the same ellipse, with a clock that is 200 m wrong
        later = mock.Mock(wraps=entry, satellite="G23", system="G", prn=23, healthy=True, reference_time=1565.0)
        later.at = lambda time: (entry.at(time)[0], entry.at(time)[1] + 200 / SPEED_OF_LIGHT)
        sky.change(GPS_L1CA.key(23), orbits=(entry, later))
        receiver = sky.run()
        self.assertEqual(problems(receiver), {23: "does not fit the others"})
        self.assertEqual({len(fix.residuals) for fix in receiver.fixes.values()}, {7})
        self.assertLess(error(receiver), 0.2)

    def test_too_few(self):
        """With one to spare it shows that something is wrong, but not what. Without any nothing shows"""
        sky = Sky(5)
        sky.wrong_clock(GPS_L1CA.key(22), 3000)
        receiver = sky.run()
        self.assertEqual((problems(receiver), receiver.contradiction), ({}, True))
        self.assertIn("WARNING: the satellites contradict each other", report(receiver))
        # Here without either of two satellites the others fit, and without both of them there is none to spare
        sky = Sky(6)
        sky.wrong_clock(GPS_L1CA.key(22), 150)
        receiver = sky.run()
        self.assertEqual((problems(receiver), receiver.contradiction), ({}, True))
        sky = Sky(4)
        receiver = sky.run()
        self.assertFalse(receiver.contradiction)
        self.assertIn("4 of 4 positions have no satellite to spare", report(receiver))

    def test_two_with_a_clock_of_their_own(self):
        """Nobody can say which of them is right, so none of them is used"""
        sky = Sky(7, 2)
        sky.wrong_clock(BEIDOU_B1I.key(27), 500)
        receiver = sky.run()
        self.assertEqual(problems(receiver), dict.fromkeys((27, 28), "does not fit the others"))
        self.assertLess(error(receiver), 0.2)

    def test_more_signals_help(self):
        """GPS alone cannot say which of its satellites is wrong. With the others it is clear, and then GPS alone is right too"""
        sky = Sky(5, 7)
        sky.wrong_clock(GPS_L1CA.key(22), 300)
        receiver = sky.run()
        self.assertEqual((problems(receiver), receiver.contradiction), ({22: "does not fit the others"}, False))
        self.assertLess(error(receiver), 0.2)
        self.assertEqual({len(fix.residuals) for fix in receiver.alone.values()}, {4})

    def test_too_large(self):
        """One residual over its limit, or many that are only near it, for some seconds and not in a single one"""
        def fix(*ratios):
            keys = [GPS_L1CA.key(prn) for prn in range(len(ratios))]
            return Fix(PLACE, {"G": 0.0}, {key: 40.0 * ratio for key, ratio in zip(keys, ratios)}, 1.0, dict.fromkeys(keys, 40.0))

        good = fix(*[0.1] * 20)
        self.assertLess(_worst(dict.fromkeys(range(20), good))[0], 0.3)
        for bad in (fix(1.2, *[0.1] * 19), fix(*[-0.6] * 20)):
            self.assertGreater(_worst(dict.fromkeys(range(20), bad))[0], 1)
            self.assertLess(_worst(dict.fromkeys(range(20), good) | {5: bad})[0], 0.3)
            worst, seconds = _worst(dict.fromkeys(range(40), good) | dict.fromkeys(range(20, 30), bad))
            self.assertGreater(worst, 1)
            self.assertEqual(seconds, list(range(20, 30)))
        self.assertEqual(_worst({}), (0.0, []))

    def test_not_on_the_earth(self):
        with self.assertRaisesRegex(ValueError, "near the surface of the Earth. The satellites are: G20: good"):
            Sky(6, place=PLACE * 1.1).run()


class Days(unittest.TestCase):
    def test_file_of_another_day(self):
        """Its orbits would seem to fit, if it is the same day of another week. The satellites say 2022-03-27"""
        sky = Sky(6)
        for day, own_orbits in (((2022, 3, 20), False), ((2022, 4, 3), True), ((2022, 3, 28), True), ((2022, 3, 25), True)):
            with self.subTest(day=day), self.assertRaisesRegex(ValueError, f"{datetime.date(*day)}.*2022-03-27"):
                sky.run(sky.file(datetime.date(*day)), own_orbits=own_orbits)
        # 25 minutes after midnight the last orbits of the day before are still good
        for day in ((2022, 3, 27), (2022, 3, 26)):
            self.assertLess(error(sky.run(sky.file(datetime.date(*day)))), 0.2)

    def test_day_not_known(self):
        sky = Sky(6)
        for key in sky.messages:
            sky.change(key, week=None)
        receiver = sky.run(sky.file(datetime.date(2022, 3, 20)))
        self.assertIsNone(receiver.begin)
        self.assertIn("No satellite has said on which day the recording begins, so the day of the file", report(receiver))

    def test_most_of_them(self):
        """One satellite with another week does not matter, and one without a usable orbit also says the day"""
        sky = Sky(6)
        sky.change(GPS_L1CA.key(20), week=2204)
        for key in list(sky.messages)[1:]:
            sky.change(key, orbits=())
        receiver = prepared()
        receiver.satellites = {key: Satellite(sky.tracks[key], FOUND, message, problem="no orbit") for key, message in sky.messages.items()}
        self.assertEqual(receiver.begin, datetime.datetime(2022, 3, 27, 0, 24, 42))

    def test_ten_bits(self):
        """All that GPS says of the week. The full number of another system goes before it"""
        receiver = prepared()
        satellites = [Satellite(mock.Mock(signal=signal, prn=5, key=signal.key(5)), FOUND, Message((TimeMark(0, 1500, 1),), week=week))
                      for signal, week in ((GPS_L1CA, 2203 % 1024), (GALILEO_E1, 1100))]
        receiver.satellites = {satellites[0].key: satellites[0]}
        self.assertEqual(receiver.begin, datetime.datetime(2022, 3, 27, 0, 24, 42))
        receiver.satellites[satellites[1].key] = satellites[1]
        self.assertEqual(receiver.begin, datetime.datetime(1980, 1, 6) + datetime.timedelta(weeks=1100, seconds=1482))


def prepared(late=lambda second: 0.0, seconds: int = 8, **more) -> Receiver:
    """One that knows its position from the first signal already. late: second of the recording -> error of its clock"""
    receiver = Receiver(Samples(np.zeros(seconds * 1000), 1e3), **more)
    receiver.start = 1500.0
    receiver.alone = {s: Fix(PLACE, {"G": 1500 + s + late(s)}, {}, 1.0) for s in range(4, seconds)}
    return receiver


def overhead(name: str, up: bool = True, seed: int = 1, **more):
    """An orbit of a satellite that is well above the horizon at 1500 s, or well below it"""
    rng = np.random.default_rng(seed)
    while True:
        entry = orbit(name, *rng.uniform(0, 2 * np.pi, 2), **{"time": 1500.0, **more})
        elevation = look(entry, 1500, PLACE, NO_IONOSPHERE).elevation
        if elevation > 0.3 if up else elevation < -0.3:
            return entry


def slot(number: int, channel: int, up: bool = True) -> GlonassOrbit:
    """A satellite of GLONASS straight above the place, or on the other side of the Earth"""
    place = (1 if up else -1) * PLACE / np.linalg.norm(PLACE) * 25.5e6
    return GlonassOrbit(f"R{number:02d}", channel, 1500.0, True, tuple(place), (0.0,) * 3, (0.0,) * 3, 0.0, 0.0)


class WhereToLook(unittest.TestCase):
    def test_arrival(self):
        """The clock of the receiver may change its rate. Only the positions around a time count for it"""
        receiver = prepared(lambda s: 1e-6 * s if s < 50 else 5e-5 - 2e-6 * (s - 50), 100)
        self.assertAlmostEqual(receiver._arrival(1.0), 1501 + 1e-6, delta=1e-10)
        self.assertAlmostEqual(receiver._arrival(99.0), 1599 + 5e-5 - 98e-6, delta=1e-10)

    def test_order(self):
        """B1C sends no orbits that the receiver can read, so it comes behind B1I of the same satellites"""
        receiver, asked = Receiver(dict.fromkeys((GPS_L1CA, BEIDOU_B1C, BEIDOU_B1I, GLONASS_L1OF), Samples(np.zeros(1000), 100.0))), []
        with (mock.patch.object(receiver, "_find", side_effect=asked.append), mock.patch.object(receiver, "_fitting", return_value={5: None}),
              mock.patch.object(receiver_1_0, "_on_earth", side_effect=dict)):
            receiver.run()
        self.assertEqual(asked, [GPS_L1CA, BEIDOU_B1I, GLONASS_L1OF, BEIDOU_B1C])

    def test_first_signal(self):
        receiver = prepared(oscillator=2e-6)
        receiver.alone = {}
        self.assertAlmostEqual(receiver._window(GPS_L1CA, 1)[0], 3150.84)

    def test_without_orbits(self):
        """Only the clock of the receiver is known"""
        receiver = prepared(lambda s: 3e-6 * s)
        expected, width = receiver._window(BEIDOU_B1I, 24)
        self.assertAlmostEqual(expected, 3e-6 * BEIDOU_B1I.carrier, delta=0.1)
        self.assertEqual(width, 5000)
        self.assertIsNone(receiver._window(BEIDOU_B1C, 24))  # nobody could tell where it is
        self.assertEqual(receiver.not_searched, {BEIDOU_B1C: [24]})

    def test_with_orbits(self):
        """The Doppler shift is the change of the distance in a second. It does not matter where the orbit comes from"""
        entry = overhead("C24")
        away = [look(entry, 1500 + t, PLACE, NO_IONOSPHERE).distance for t in (0, 1)]
        shift = (3e-6 + entry.af1 - (away[1] - away[0]) / SPEED_OF_LIGHT) * BEIDOU_B1C.carrier
        for source in ("decoded", "orbits"):
            receiver = prepared(lambda s: 3e-6 * s)
            getattr(receiver, source).add(entry)
            getattr(receiver, source).add(overhead("C25", False))
            expected, width = receiver._window(BEIDOU_B1C, 24)
            self.assertAlmostEqual(expected, shift, delta=2)
            self.assertEqual(width, 50)
            self.assertIsNone(receiver._window(BEIDOU_B1C, 25))
            self.assertEqual(receiver.not_searched, {})  # that it is not there is no gap

    def test_missing_in_the_file(self):
        """It is looked for all the same if the recording is long enough for an orbit of its own. If not, the report names it"""
        for seconds, own_orbits, looked_for in ((30, True, True), (30, False, False), (8, True, False)):
            with self.subTest(seconds=seconds, own_orbits=own_orbits):
                receiver = prepared(seconds=seconds, orbits=Orbits({"C24": [overhead("C24")]}), own_orbits=own_orbits)
                self.assertEqual(receiver._window(BEIDOU_B1I, 24)[1], 50)
                window = receiver._window(BEIDOU_B1I, 30)
                self.assertEqual(window and window[1], 5000 if looked_for else None)
                self.assertEqual("Not looked for with BeiDou B1I, because their orbits are not known: C30" in report(receiver),
                                 not looked_for)

    def test_missing_on_a_channel(self):
        """The file only has the satellite of GLONASS that has the same channel on the other side of the Earth"""
        receiver = prepared(seconds=30, orbits=Orbits({"R06": [slot(6, -4, False)]}))
        self.assertEqual(receiver._window(GLONASS_L1OF, -4)[1], 5000)
        receiver.orbits.add(slot(2, -4))
        self.assertEqual(receiver._window(GLONASS_L1OF, -4)[1], 50)
        receiver.orbits = Orbits({"R06": [slot(6, -4, False)], "R02": [slot(2, -4, False)]})
        self.assertIsNone(receiver._window(GLONASS_L1OF, -4))
        self.assertEqual(receiver.not_searched, {})


class WhichOrbit(unittest.TestCase):
    @staticmethod
    def satellite(own=(), signal=GPS_L1CA, prn=5) -> Satellite:
        """Followed from second 0 to the end"""
        track = followed(signal=signal, prn=prn, key=signal.key(prn), rate=1e3, first=np.arange(8000), satellite=signal.satellite(prn))
        return Satellite(track, FOUND, Message(orbits=tuple(own)), (0.0, 1500.0))

    def chosen(self, own, file=(), seconds=8) -> Satellite:
        receiver = prepared(seconds=seconds)
        receiver.orbits, receiver.decoded = Orbits({"G05": list(file)}), Orbits({"G05": list(own)} if own else {})
        satellite = self.satellite(own)
        receiver._set_orbit(satellite)
        return satellite

    def test_nearest(self):
        near, far, old = (overhead("G05", time=time) for time in (1600.0, 8000.0, 20000.0))
        self.assertEqual(self.chosen([far, near]).used, (near,))
        self.assertEqual(self.chosen([near, far]).used, (near,))
        self.assertEqual(self.chosen([far], [near]).used, (far,))  # its own goes before that of a file
        self.assertEqual(self.chosen([old], [near]).used, (near,))  # but not if it is not valid
        self.assertEqual(self.chosen([old]).problem, "no orbit")
        self.assertEqual(self.chosen([overhead("G05", health=1)]).problem, "unhealthy")

    def test_long_recording(self):
        """At each second the nearest one, and none when none is valid"""
        first, second = overhead("G05", time=1400.0), overhead("G05", time=8000.0)
        satellite = self.chosen([first, second], seconds=5000)
        self.assertEqual(satellite.used, (first, second))
        self.assertEqual([satellite.orbit_at(time) for time in (1500, 4690, 4710, 15100, 15300)], [first, first, second, second, None])
        self.assertEqual(self.chosen([first, replace(second, healthy=False)], seconds=5000).problem, "unhealthy")
        # A gap that the file fills
        between = overhead("G05", time=11000.0)
        satellite = self.chosen([overhead("G05", time=200.0), overhead("G05", time=20000.0)], [between], seconds=20000)
        self.assertEqual([entry.reference_time for entry in satellite.used], [200, 11000, 20000])

    def test_no_orbit_any_more(self):
        """The satellite is then left out of the position of that second"""
        receiver = prepared()
        satellites = [self.satellite(prn=prn) for prn in (5, 6)]
        for satellite, time in zip(satellites, (1500.0, 1500.0 - 7203)):
            satellite.track.chips.side_effect = lambda sample: sample * 1023
            satellite.orbits = ((overhead(f"G{satellite.track.prn:02d}", time=time),),)
        receiver.satellites = {satellite.key: satellite for satellite in satellites}
        with mock.patch.object(receiver_1_0, "solve", lambda sent, _: [s.orbit.satellite for s in sent]):
            self.assertEqual([receiver.fix(second) for second in (-4, 5)], [["G05", "G06"], ["G05"]])

    def test_signal_before_file(self):
        """Also for another signal of the satellite"""
        receiver, sent, file = prepared(), overhead("C24", seed=2), overhead("C24", seed=3)
        receiver.decoded, receiver.orbits = Orbits({"C24": [sent]}), Orbits({"C24": [file]})
        self.assertIs(receiver._find_orbit(BEIDOU_B1C, 24, 1500.0), sent)
        satellite = self.satellite(signal=BEIDOU_B1C, prn=24)
        receiver._set_orbit(satellite)
        self.assertEqual(satellite.used, (sent,))

    def test_two_on_a_channel(self):
        """On opposite sides of the Earth. The one above the horizon is meant"""
        for up in ((True, False), (False, True)):
            receiver = prepared()
            for number, above in enumerate(up, 1):
                receiver.orbits.add(slot(number, 3, above))
            self.assertEqual(receiver._find_orbit(GLONASS_L1OF, 3, 1500.0).satellite, f"R{up.index(True) + 1:02d}")
            satellite = self.satellite(signal=GLONASS_L1OF, prn=3)
            receiver._set_orbit(satellite)
            self.assertEqual({entry.satellite for entry in satellite.used}, {f"R{up.index(True) + 1:02d}"})

    def test_numbers_for_the_ionosphere(self):
        receiver = prepared()
        receiver.orbits.ionosphere = (1,) * 8
        self.assertEqual(receiver.ionosphere, (1,) * 8)
        receiver.decoded.ionosphere = (2,) * 8
        self.assertEqual(receiver.ionosphere, (2,) * 8)

    def test_only_the_file(self):
        """Then the ionosphere is not that of the signal either"""
        receiver = Receiver(Samples(np.zeros(8000), 1e3), own_orbits=False)
        decoder = ("test", lambda track: Message(orbits=(overhead("G05"),), ionosphere=(2,) * 8))
        with (mock.patch.object(receiver_1_0, "Search"), mock.patch.dict(receiver_1_0.DECODERS, {GPS_L1CA.name: decoder}),
              mock.patch.object(receiver, "_follow_all", lambda *_: [Satellite(gps_track(5, 0, 12), FOUND)])):
            receiver._find(GPS_L1CA)
        self.assertEqual((receiver.ionosphere, receiver.decoded.entries), (NO_IONOSPHERE, {}))


class Times(unittest.TestCase):
    def test_different_times(self):
        for time, problem in ((1506, ""), (1512, "different times")):
            satellite = Satellite(mock.Mock(signal=GPS_L1CA, prn=5), FOUND, Message((TimeMark(0, 1500, 1), TimeMark(6000, time, 2))))
            prepared()._set_time(satellite)
            self.assertEqual(satellite.problem, problem)

    def test_secondary_code(self):
        """The data has to say the same time as the secondary code"""
        def from_secondary(satellite):
            satellite.reference = (0.0, 1500.0)
            return True

        for time, problem in ((1500, ""), (1502, "its data has another time")):
            satellite = Satellite(mock.Mock(signal=GALILEO_E1, prn=5, secondary=0), FOUND, Message((TimeMark(0, time, 5),)))
            receiver = prepared()
            with mock.patch.object(receiver, "_time_from_secondary", from_secondary):
                receiver._set_time(satellite)
            self.assertEqual(satellite.problem, problem)

    def test_from_the_secondary_code(self):
        """Its start is a multiple of its length in the time of the system, and that of BeiDou is 14 s behind. The place says which one"""
        receiver, entry = prepared(seconds=8), overhead("C24")
        receiver.orbits = Orbits({"C24": [entry]})
        before = 0.08
        for _ in range(6):
            view = look(entry, 1500 - before, PLACE, NO_IONOSPHERE)
            before = (view.distance + view.delay) / SPEED_OF_LIGHT
        sent = 1500 - before + view.clock - entry.group_delay(BEIDOU_B1C)
        records = np.arange(100, 700) * 0.01  # seconds of the recording
        chip, inside = divmod((sent - 14) % 18, 0.01)
        track = followed(signal=BEIDOU_B1C, prn=24, secondary=int(chip), rate=1e3, first=records * 1e3, good=slice(0, 600))
        track.chips.side_effect = lambda sample: (inside + sample / 1e3) * BEIDOU_B1C.chip_rate
        satellite = Satellite(track, FOUND)
        self.assertTrue(receiver._time_from_secondary(satellite))
        self.assertAlmostEqual(satellite.sent(0), sent, delta=1e-6)


class Following(unittest.TestCase):
    def test_processes(self):
        """One or two of them give the same as follow(), for all satellites and with the bandwidth that was asked for"""
        rng = np.random.default_rng(1)
        samples = Samples(rng.normal(size=2048000) + 1j * rng.normal(size=2048000), 2.048e6)
        found = {7: Found(9.0, 700.3, -2345.0), 8: Found(9.0, 5.0, 100.0), 9: Found(9.0, 9.0, 0.0)}
        expected = [follow(samples, GPS_L1CA, prn, f, bandwidth=30.0).doppler for prn, f in found.items()]
        for processes in (1, 2):
            satellites = Receiver(samples, processes=processes, bandwidth=30.0)._follow_all(GPS_L1CA, found)
            self.assertEqual([satellite.key.prn for satellite in satellites], [7, 8, 9])
            self.assertEqual({satellite.problem for satellite in satellites}, {"not locked"})  # there is only noise
            for satellite, doppler in zip(satellites, expected):
                np.testing.assert_array_equal(satellite.track.doppler, doppler)

    def test_lost(self):
        """A satellite that is lost does not take the position with it"""
        receiver = prepared()
        for prn, follows in ((5, True), (6, False)):
            satellite = WhichOrbit.satellite(prn=prn)
            satellite.track.follows.return_value = follows
            satellite.track.chips.side_effect = None if follows else ValueError("not followed")
            satellite.track.chips.return_value = 0.0
            satellite.orbits = ((overhead(f"G{prn:02d}"),),)
            receiver.satellites[satellite.key] = satellite
        with mock.patch.object(receiver_1_0, "solve", lambda sent, _: len(sent)):
            self.assertEqual(receiver.fix(5), 1)

    def test_shortest(self):
        """The bands of a recording may have different lengths"""
        receiver = Receiver({GPS_L1CA: Samples(np.zeros(8000), 1e3), GLONASS_L1OF: Samples(np.zeros(12000), 2e3)})
        self.assertEqual(receiver.seconds, 6)


class Main(unittest.TestCase):
    @staticmethod
    def main(*arguments):
        """What the Receiver gets: (samples, orbits, processes, oscillator, own_orbits, bandwidth, tracker)"""
        with (tempfile.TemporaryDirectory() as folder, mock.patch.object(receiver_1_0, "Receiver") as receiver,
              mock.patch.object(receiver_1_0, "report", return_value=""), contextlib.redirect_stdout(io.StringIO()),
              mock.patch.object(receiver_1_0.Orbits, "read", return_value="file")):
            path = Path(folder, "recording")
            path.write_bytes(bytes(40000))
            with (mock.patch.object(receiver_1_0, "orbit_file", return_value=path),
                  mock.patch.object(sys, "argv", ["receiver", str(path), *arguments])):
                receiver_1_0.main()
            return receiver.call_args.args

    def test_layout(self):
        """All that is known about a recording gets to the receiver"""
        samples, *rest = self.main("--layout", "links", "--skip", "0", "--tracker")
        self.assertEqual(rest, [None, 4, 2e-6, True, 40, True])
        self.assertEqual(set(samples), {GPS_L1CA, GALILEO_E1, BEIDOU_B1C})

    def test_orbits(self):
        """--day alone means both sources"""
        for arguments, expected in (((), (None, True)), (("--day", "2022-03-27"), ("file", True)),
                                    (("--day", "2022-03-27", "--orbits", "file"), ("file", False)),
                                    (("--day", "2022-03-27", "--orbits", "signal"), (None, True))):
            _, orbits, _, _, own_orbits, _, tracker = self.main("--rate", "1e6", *arguments)
            self.assertEqual((orbits, own_orbits), expected)
            self.assertFalse(tracker)


if __name__ == "__main__":
    unittest.main()
