# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
import unittest

import numpy as np

from dsp_coproc_python.gnss.correlator_1_0 import Settings, correlate
from dsp_coproc_python.gnss.drive_1_0 import MPH, Drive, Leg
from dsp_coproc_python.gnss.position_1_0 import from_geodetic, geodetic
from dsp_coproc_python.gnss.signal_generator_1_0 import Sky
from dsp_coproc_python.gnss.signals_1_0 import GPS_L1CA, L1, SPEED_OF_LIGHT, Tap
from dsp_coproc_python.gnss.test_gnss_1_0 import PLACE as POSITION
from dsp_coproc_python.gnss.test_signal_generator_1_0 import START, constellation

_angles = geodetic(POSITION)
PLACE = (*np.degrees(_angles[:2]), _angles[2])


class Drives(unittest.TestCase):
    def test_straight(self):
        """To the north with 100 miles an hour, and further on behind the last leg"""
        drive = Drive(PLACE, [Leg(10, 100 * MPH), Leg(10, 100 * MPH)])
        way = np.linalg.norm(drive.at(20.0) - drive.at(0.0))
        self.assertAlmostEqual(way, 15 * 100 * MPH, delta=0.01)  # the speed is half as high in the mean of the first leg
        self.assertAlmostEqual(np.linalg.norm(drive.at(25.0) - drive.at(20.0)), 5 * 100 * MPH, delta=0.01)
        latitude, longitude, height = drive.geodetic(20.0)[0]
        self.assertGreater(latitude, PLACE[0])
        self.assertAlmostEqual(longitude, PLACE[1], places=12)
        self.assertEqual(height, PLACE[2])
        self.assertAlmostEqual(drive.acceleration, 1.5 * 100 * MPH / 10, delta=0.02)

    def test_circle(self):
        """Once around, with the start and the end at the same place. The speeds of both are the same as at the beginning"""
        drive = Drive(PLACE, [Leg(1, 20), *[Leg(10, 20, 90)] * 4, Leg(1, 20)], heading=90, speed=20)
        points = drive.at(np.array([1.0, 41.0]))
        self.assertLess(np.linalg.norm(points[1] - points[0]), 0.1)
        np.testing.assert_allclose(drive.speed(np.arange(0, 42, 0.5)), 20, atol=1e-6)
        self.assertGreater(drive.geodetic(3.0)[0, 1], PLACE[1])  # to the east at first
        self.assertLess(drive.geodetic(20.0)[0, 0], PLACE[0])    # and it turns to the right

    def test_speed_is_that_of_the_position(self):
        drive = Drive(PLACE, [Leg(3, 0), Leg(8, 40, 50), Leg(5, 10, -120), Leg(4, 0)])
        times = np.arange(0.5, 21, 0.25)
        steps = np.linalg.norm(drive.at(times + 0.005) - drive.at(times - 0.005), axis=1) / 0.01
        np.testing.assert_allclose(drive.speed(times), steps, atol=2e-3)


class MovingSky(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.orbits = constellation()

    def sky(self, place, **settings):
        return Sky(self.orbits, START, place, 6.0, rate=2.048e6, center=L1, signals=(GPS_L1CA,), noise=False, **settings)

    def test_one_that_stands(self):
        """It is the same as a place"""
        still = self.sky(from_geodetic(*np.radians(PLACE[:2]), PLACE[2]))
        drive = self.sky(Drive(PLACE, [Leg(1, 0)]))
        self.assertEqual([sender.key for sender in still.senders], [sender.key for sender in drive.senders])
        for a, b in zip(still.senders, drive.senders):
            for t in (0.0, 1.234, 5.99):
                self.assertLess(abs(a.late(t) - b.late(t)) * SPEED_OF_LIGHT, 1e-4)

    def test_way(self):
        """In hard turns the carrier is right to a thousandth of a turn's length"""
        sky = self.sky(Drive(PLACE, [Leg(1, 30), Leg(2, 44.7, 25), Leg(2, 30, -25)], speed=30))
        self.assertGreater(sky.place.acceleration, 10)
        for sender in sky.senders:
            for t in (1.05, 2.013, 3.33, 4.987):
                self.assertLess(abs(sender.late(t) - sky._view(GPS_L1CA, sender.orbit, t)[0]) * SPEED_OF_LIGHT, 2e-4)

    def test_hidden(self):
        """A satellite is gone while it is hidden, and is there with the right phase before and after it"""
        sky = self.sky(from_geodetic(*np.radians(PLACE[:2]), PLACE[2]), hidden=lambda sender, t: 200.0 if 2 <= t < 3 else 0.0)
        sender = max(sky.senders, key=lambda sender: sender.strength)
        powers = []
        for t in (1.5, 2.5, 3.5):
            first = round(t * sky.rate)
            late = sender.late(t)
            chips = (t - late) * GPS_L1CA.chip_rate % GPS_L1CA.chips
            doppler = -sender.carrier * (sender.late(t + 1e-3) - late) / 1e-3
            sums = correlate(sky, GPS_L1CA.replicas(sender.orbit.prn), (Tap(0, 0.0),),
                             Settings(first, 2048, chips, GPS_L1CA.chip_rate * (1 + doppler / L1), 0.0, doppler))
            powers.append(abs(sums[0]))
        self.assertGreater(min(powers[0], powers[2]), 20 * powers[1])


if __name__ == "__main__":
    unittest.main()
