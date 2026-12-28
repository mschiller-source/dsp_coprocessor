# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Checks the signals that signal_generator_1_0 makes, the front end behind it, and what the receiver finds in them

    python -m unittest dsp_coproc_python.gnss.test_signal_generator_1_0
"""
import datetime
import unittest
from dataclasses import replace

import numpy as np

from dsp_coproc_python.gnss import codes_1_0 as codes
from dsp_coproc_python.gnss import d1_1_0, glonass_1_0, inav_1_0, lnav_1_0
from dsp_coproc_python.gnss.front_end_1_0 import BANDS, RADIO_BANDS, FrontEnd
from dsp_coproc_python.gnss.glonass_1_0 import GlonassOrbit
from dsp_coproc_python.gnss.orbits_1_0 import Orbits
from dsp_coproc_python.gnss.position_1_0 import look
from dsp_coproc_python.gnss.receiver_1_0 import Receiver
from dsp_coproc_python.gnss.samples_1_0 import Samples
from dsp_coproc_python.gnss.signal_generator_1_0 import CENTER, RATE, SENDERS, Sky, waveforms
from dsp_coproc_python.gnss.signals_1_0 import (BEIDOU_B1C, BEIDOU_B1I, DATA, GALILEO_E1, GLONASS_L1OF, GPS_L1CA, PILOT, SIGNALS,
                                                    SPEED_OF_LIGHT)
from dsp_coproc_python.gnss.simulation_1_0 import Comparison
from dsp_coproc_python.gnss.test_gnss_1_0 import PLACE, orbit
from dsp_coproc_python.gnss.tracking_1_0 import Track

# One second before a frame of GLONASS, whose strings 1, 4 and 5 are needed for the time
START = datetime.datetime(2022, 3, 27, 11, 48, 17)
TIME = 11 * 3600 + 48 * 60 + 17
HAVE_GALILEO = (codes.data_folder() / codes.GALILEO_FILE).exists()  # its codes are not in the repository
DECODERS = {GPS_L1CA: lnav_1_0, GALILEO_E1: inav_1_0, BEIDOU_B1I: d1_1_0, GLONASS_L1OF: glonass_1_0}


def glonass(slot: int, channel: int, node: float, start: float, time: float = TIME) -> GlonassOrbit:
    """A circle, in the frame that turns with the Earth"""
    radius, tilt, earth = 25.5e6, np.radians(64.8), 7.292115e-5
    speed = np.sqrt(398600.4418e9 / radius ** 3)
    along = np.array([np.cos(node), np.sin(node), 0])
    across = np.array([-np.sin(node) * np.cos(tilt), np.cos(node) * np.cos(tilt), np.sin(tilt)])
    position = radius * (np.cos(start) * along + np.sin(start) * across)
    velocity = radius * speed * (np.cos(start) * across - np.sin(start) * along) - np.cross([0, 0, earth], position)
    # t_b is a multiple of 15 minutes of Moscow, and GPS time is 18 seconds ahead
    return GlonassOrbit(f"R{slot:02d}", channel, round((time - 18) / 900) * 900 + 18.0, True, tuple(position), tuple(velocity),
                        (9.3e-7, -1.9e-6, 2.8e-6), 3.1e-5 * (channel + 0.5), 1.8e-12)


def constellation(seed: int = 5, count: int = 7) -> Orbits:
    """So many satellites of each system, 25 degrees up or more"""
    rng = np.random.default_rng(seed)
    orbits = Orbits(ionosphere=(1.1e-8, 1.5e-8, -6e-8, -1.2e-7, 9e4, 3.3e4, -1.3e5, -1.3e5))
    for system, first in (("G", 1), ("E", 1), ("C", 19), ("R", 1)):
        found = 0
        while found < count:
            angles = rng.uniform(0, 2 * np.pi, 2)
            entry = glonass(first + found, found - 3, *angles) if system == "R" else \
                orbit(f"{system}{first + found:02d}", *angles, time=float(TIME // 960 * 960 + (14 if system == "C" else 0)))
            if look(entry, TIME, PLACE, orbits.ionosphere).elevation > np.radians(25):
                orbits.add(entry)
                found += 1
    return orbits


def track(signal, prn: int, signs: np.ndarray) -> Track:
    zeros = np.zeros(len(signs))
    sums = np.repeat(signs[:, None].astype(np.complex64), 6, axis=1)
    samples = np.arange(len(signs)) * round(signal.period * 1e4)
    result = Track(signal, prn, 1e4, samples, zeros, zeros, zeros, sums, None if signal.pilot is None else 0)
    result.__dict__["good"] = slice(0, len(signs))
    return result


class Data(unittest.TestCase):
    """What the senders make goes through the decoders, which were written with other tables and tried with real satellites"""

    def check(self, week: int, time: int, orbits: Orbits):
        for signal, decoder in DECODERS.items():
            for entries in orbits.entries.values():
                if entries[0].system != signal.system:
                    continue
                with self.subTest(signal=signal.name, satellite=entries[0].satellite):
                    sender = SENDERS[signal.name]
                    entry = sender.exact(entries[0])
                    more = (orbits.ionosphere,) if signal is GPS_L1CA else ()
                    signs = sender.signs(entry, week, time, 66, np.random.default_rng(entry.prn + 9), *more)
                    self.assertEqual(len(signs), round(66 / signal.period))
                    message = decoder.decode(track(signal, entry.prn, signs))
                    for mark in message.marks:
                        self.assertAlmostEqual(mark.time, (time + mark.record * signal.period) % 604800, 6)
                    self.assertGreater(len(message.marks), 5)
                    found, = message.orbits
                    self.assertEqual((found.satellite, found.healthy), (entry.satellite, entry.healthy))
                    for n in (0, 1000):
                        (place, clock), (same_place, same_clock) = found.at(time + n), entry.at(time + n)
                        self.assertLess(np.linalg.norm(place - same_place), 1e-3)
                        self.assertLess(abs(clock - same_clock), 1e-12)
                    if signal is not GLONASS_L1OF:  # GPS sends 10 bits of it
                        self.assertIn((message.week - week) % 1024, (0, 1))

    def test_data(self):
        self.check(2203, TIME, constellation(count=2))

    def test_unhealthy(self):
        orbits = constellation(count=1)
        self.check(2203, TIME, Orbits({name: [replace(entries[0], healthy=False)] for name, entries in orbits.entries.items()}))

    def test_end_of_the_week(self):
        time = 604800 - 31
        late = Orbits({"G05": [orbit("G05", 1.0, 2.0, time=604784.0)], "E05": [orbit("E05", 1.0, 2.0, time=604200.0)],
                       "C25": [orbit("C25", 1.0, 2.0, time=604784.0 + 6)], "R05": [glonass(5, 1, 1.0, 2.0, time)]})
        self.check(2203, time, late)


class Generator(unittest.TestCase):
    def test_waveforms(self):
        for signal in SIGNALS.values():
            if signal is GALILEO_E1 and not HAVE_GALILEO:
                continue
            with self.subTest(signal=signal.name):
                prn = signal.prns[-1]
                made, used = waveforms(signal, prn), signal.replicas(prn)
                self.assertAlmostEqual(float(np.sum(np.mean(np.abs(made) ** 2, axis=1))), 1, 5)
                used = np.repeat(used, max(1, made.shape[1] // used.shape[1]), axis=1)[:, ::1 if signal.boc else 2]
                for code in range(len(made)):
                    # The receiver only has BOC(1,1), so it does not get the part with 6.138 MHz
                    part = {GALILEO_E1: (10 / 22, 10 / 22), BEIDOU_B1C: (1 / 4, 29 / 44)}.get(signal, (1, 1))[code]
                    self.assertAlmostEqual(float(abs(np.mean(made[code] * used[code]))), np.sqrt(part), 5)
                if signal is GALILEO_E1:  # the pilot is subtracted from the data
                    self.assertGreater(np.mean(made[DATA] * used[DATA]), 0)
                    self.assertLess(np.mean(made[PILOT] * used[PILOT]), 0)

    def test_samples(self):
        """Single samples, next to the same worked out for each of them from the orbit, without straight lines and polynomials"""
        orbits = constellation(count=1)
        for signal in SIGNALS.values():
            if signal is GALILEO_E1 and not HAVE_GALILEO:
                continue
            with self.subTest(signal=signal.name):
                sky = Sky(orbits, START, PLACE, 20, 8.192e6, signal.carrier + 1e6, (signal,), 3e-7, noise=False)
                sender, = sky.senders
                numbers = np.random.default_rng(3).integers(0, len(sky), 60)
                times = numbers / sky.rate / (1 + sky.oscillator)
                late = np.array([sky._view(signal, sender.orbit, t)[0] for t in times])
                turns = sender.carrier * (times - late) - sky.center * (numbers / sky.rate)
                places = (times - late + 2) * signal.chip_rate * sender.codes.shape[1] / signal.chips
                period, place = np.divmod(np.floor(places).astype(int), sender.codes.shape[1])
                # At the edge of a chip rounding may decide on either side
                inside = np.abs(places % 1 - 0.5) < 0.49
                wave = np.sum(sender.signs[period] * sender.codes[:, place].T, axis=1)
                expected = 10 ** (sender.strength / 20) * wave * np.exp(2j * np.pi * turns)
                found = np.array([sky.read(n, 1)[0] for n in numbers])
                self.assertGreater(inside.sum(), 50)
                np.testing.assert_allclose(found[inside], expected[inside], atol=1e-3 * abs(expected[0]))

    def test_time_of_the_code(self):
        """The first chips of the secondary codes, and of the data, are where the time of the system says"""
        orbits = constellation(count=1)
        sky = Sky(orbits, START, PLACE, 6, 4.096e6, BEIDOU_B1C.carrier, (BEIDOU_B1C,), noise=False)
        second = BEIDOU_B1C.secondary_signs(sky.senders[0].orbit.prn)
        begin = round((sky.time - 2 - 14) * 100)
        np.testing.assert_array_equal(sky.senders[0].signs[:800, PILOT], second[(begin + np.arange(800)) % 1800])

    def test_any_part(self):
        sky = Sky(constellation(count=1), START, PLACE, 1, 8.192e6, GPS_L1CA.carrier, (GPS_L1CA, BEIDOU_B1C))
        whole = sky.read(0, 200000)
        self.assertAlmostEqual(float(np.mean(np.abs(whole) ** 2)) / sky.rate, 1, 1)
        for first, count in ((150000, 7), (32760, 20), (5, 131072), (0, 1)):
            np.testing.assert_array_equal(sky.read(first, count), whole[first:first + count])
        self.assertEqual(len(sky.read(len(sky) - 10, 100)), 10)
        self.assertEqual(len(sky.read(len(sky), 100)), 0)

    def test_what_is_in_the_band(self):
        orbits = constellation(count=2)
        galileo = {GALILEO_E1.name: 2} if HAVE_GALILEO else {}
        signals = [signal for signal in SIGNALS.values() if signal is not GALILEO_E1 or HAVE_GALILEO]
        sky = Sky(orbits, START, PLACE, 1, signals=signals)
        names = [sender.signal.name for sender in sky.senders]
        self.assertEqual({name: names.count(name) for name in names},
                         {GPS_L1CA.name: 2, BEIDOU_B1C.name: 2, BEIDOU_B1I.name: 2, GLONASS_L1OF.name: 2} | galileo)
        sky = Sky(orbits, START, PLACE, 1, 10e6, GPS_L1CA.carrier, [signal for signal in signals if signal is not GALILEO_E1])
        self.assertEqual({sender.signal.name for sender in sky.senders}, {GPS_L1CA.name, BEIDOU_B1C.name})


class Front(unittest.TestCase):
    def test_time_and_frequency(self):
        """One tone in each band. Its phase says at which time a result is"""
        for rate, bands in ((RATE, BANDS), (56e6, RADIO_BANDS)):
            front_end = FrontEnd(rate, CENTER)
            count = np.arange(200000)
            tones = [(band.center - CENTER + offset, offset) for band, offset in zip(bands, (1.1e6, -0.7e6, 2.3e6))]
            wide = sum(np.exp(2j * np.pi * (tone / rate * count % 1)) for tone, _ in tones)
            sources = front_end.run(Samples(wide, rate, CENTER))
            for band, (_, offset) in zip(bands, tones):
                with self.subTest(rate=rate, band=band.signals[0].name):
                    samples = sources[band.signals[0]]
                    self.assertEqual((samples.rate, samples.center), (rate / band.decimation, band.center))
                    self.assertTrue((samples.rate / 1000).is_integer())
                    times = samples.begin + np.arange(len(samples)) / samples.rate
                    rest = samples.values * np.exp(-2j * np.pi * offset * times)
                    np.testing.assert_allclose(rest / abs(rest[0]), 1, atol=2e-3)

    def test_for_the_dma(self):
        """Each packet begins where the DMA can read, and its results end where those of the next packet can begin"""
        for rate in (RATE, 56e6):
            front_end = FrontEnd(rate, CENTER)
            sources = front_end.run(Samples(np.ones(2 * front_end.new + front_end.longest), rate, CENTER))
            starts = [sources[band.signals[0]].begin for band in front_end.bands]
            with self.subTest(rate=rate):
                self.assertEqual([start % 4 for start in (front_end.new, *front_end.starts)], [0, 0, 0, 0])
                self.assertEqual([front_end.new // band.decimation % 64 for band in front_end.bands], [0, 0, 0])
                self.assertEqual([len(sources[band.signals[0]]) for band in front_end.bands],
                                 [2 * front_end.new // band.decimation for band in front_end.bands])
                self.assertLessEqual(max(starts) - min(starts), 4 / rate)

    def test_rates(self):
        self.assertEqual(FrontEnd(RATE, CENTER).bands, BANDS)
        self.assertEqual(FrontEnd(56e6, CENTER).bands, RADIO_BANDS)
        for rate, center in ((56.001e6, CENTER), (40e6, CENTER), (56e6, 1575.42e6)):  # no whole numbers, too narrow, and GLONASS is outside
            with self.subTest(rate=rate, center=center), self.assertRaisesRegex(ValueError, "no bands"):
                FrontEnd(rate, center)
        self.assertEqual(len(FrontEnd(56.001e6, CENTER, RADIO_BANDS).bands), 3)

    def test_few_bits(self):
        """What a radio with 8 bits sends is a multiple of 256 in 16 bits, and the results change by little more than that adds as noise"""
        parts = np.random.default_rng(1).standard_normal((2, 100000))
        samples = Samples(parts[0] + 1j * parts[1], 56e6, CENTER)
        seen = []

        class Watched(FrontEnd):
            def packet(self, samples, start):
                seen.append(samples)
                return super().packet(samples, start)

        few, all_bits = Watched(56e6, CENTER, bits=8).run(samples), FrontEnd(56e6, CENTER).run(samples)
        self.assertTrue(all(((part % 256) == 0).all() for samples in seen for part in (samples.real, samples.imag)))
        for band in RADIO_BANDS:
            a, b = (sources[band.signals[0]].values for sources in (few, all_bits))
            noise = np.mean(np.abs(a - b) ** 2) / np.mean(np.abs(b) ** 2)  # calculated: 256 ** 2 / 12 / 1000 ** 2 = 0.0055
            self.assertAlmostEqual(noise, 0.0055, delta=0.0015)

    def test_packets(self):
        """The packets of the stream make the same as one long one"""
        parts = np.random.default_rng(1).integers(-3000, 3000, (2, 120000))
        samples = parts[0] + 1j * parts[1]
        for rate in (RATE, 56e6):
            front_end = FrontEnd(rate, CENTER)
            whole = front_end.packet(samples, 0)
            first, second = front_end.packet(samples[:60000 + front_end.longest], 0), front_end.packet(samples[60000:], 60000)
            for one, a, b in zip(whole, first, second):
                np.testing.assert_array_equal(one, np.concatenate([a, b]))

    def test_too_large(self):
        with self.assertRaisesRegex(ValueError, "16 bits"):
            FrontEnd(RATE, CENTER).packet(np.full(5000, 40000.0 + 0j), 0)


class Whole(unittest.TestCase):
    def test_position(self):
        """GPS, B1I and GLONASS for 12 seconds, each in a narrow stream of its own, which is faster than one wide stream"""
        orbits = constellation(count=5)
        bands = ((GPS_L1CA, 2.048e6, GPS_L1CA.carrier), (BEIDOU_B1I, 4.096e6, BEIDOU_B1I.carrier),
                 (GLONASS_L1OF, 4.096e6, GLONASS_L1OF.carrier_of(-1)))
        options = {"seconds": 12.0, "oscillator": 2e-7}
        sources = {signal: Sky(orbits, START, PLACE, rate=rate, center=center, signals=(signal,), **options)
                   for signal, rate, center in bands}
        # They do not begin at the same time, as those of the front end, but by much more: 3 samples of GLONASS are 220 m
        receiver = Receiver({signal: Samples(sky.read(late, len(sky)), sky.rate, sky.center, late / sky.rate)
                             for (signal, sky), late in zip(sources.items(), (0, 1000, 3))}, orbits, 4)
        receiver.run()
        everything = Sky(orbits, START, PLACE, signals=tuple(sources), **options)
        comparison = Comparison(everything, receiver)
        text = comparison.report()
        errors = comparison.errors()
        self.assertEqual(len(errors), 15, text)
        for fix in receiver.fixes.values():
            self.assertLess(np.linalg.norm(fix.position - PLACE), 6, text)
        for key, error in errors.items():
            self.assertLess(abs(error.mean), 3, (key, text))
            self.assertLess(error.scatter, 3, (key, text))
        for name, (mean, _) in comparison.clocks().items():
            self.assertLess(abs(mean) * 1e-9 * SPEED_OF_LIGHT, 4, (name, text))


if __name__ == "__main__":
    unittest.main()
