# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
import datetime
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

import numpy as np

from dsp_coproc_python.gnss.drive_1_0 import Drive, Leg
from dsp_coproc_python.gnss.knowledge_1_0 import Knowledge, gps_seconds
from dsp_coproc_python.gnss.live_receiver_1_0 import FIRST_AGAIN, WARM_WIDTH, LiveReceiver
from dsp_coproc_python.gnss.orbits_1_0 import LEAP_SECONDS, Orbits
from dsp_coproc_python.gnss.packets_1_0 import Model
from dsp_coproc_python.gnss.position_1_0 import from_geodetic
from dsp_coproc_python.gnss.receiver_1_0 import CLOCK_KNOWN_WIDTH, WIDTH
from dsp_coproc_python.gnss.signal_generator_1_0 import Sky
from dsp_coproc_python.gnss.signals_1_0 import BEIDOU_B1C, GPS_L1CA, L1, SPEED_OF_LIGHT
from dsp_coproc_python.gnss.test_drive_1_0 import PLACE, POSITION
from dsp_coproc_python.gnss.test_signal_generator_1_0 import START, constellation


class Drives(unittest.TestCase):
    """The orbits are from a file: to read them out of the data takes half a minute. The time comes from the data"""

    def follow(self, drive: Drive, positions) -> list:
        """(seconds, metres away, how fast the speed is wrong, Position) for each one"""
        rows = []
        for position in positions:
            now = position.seconds
            speed = (drive.at(now) - drive.at(now - 0.1)) / 0.1
            rows.append((now, np.linalg.norm(position.place - drive.at(now)), np.linalg.norm(position.velocity - speed), position))
        self.assertTrue(rows)
        return rows

    def test_tunnel(self):
        """GPS alone. After the tunnel, in which the car brakes, it is there again within 2.5 s, without waiting for the time in the data"""
        drive = Drive(PLACE, [Leg(6, 30), Leg(2, 22), Leg(8, 22, 50)], heading=30, speed=30)
        sky = Sky(constellation(), START, drive, 11.5, rate=2.048e6, center=L1, signals=(GPS_L1CA,),
                  hidden=lambda sender, now: 100.0 if 5.5 <= now < 7.5 else 0.0)
        receiver = LiveReceiver({GPS_L1CA: sky}, Model, knowledge=Knowledge(constellation()))
        rows = self.follow(drive, receiver.positions())
        used = np.array([row[3].satellites for row in rows])
        now, away, slow = np.array([row[:3] for row in rows]).T
        self.assertLess(now[0], 4.5)  # the time comes every 6 s, and it takes a moment to find all
        self.assertTrue((used[(now > 5) & (now < 5.4)] == 7).all())
        self.assertTrue((used[(now > 5.8) & (now < 7.5)] == 0).all())
        self.assertLess(now[(now > 7.5) & (used >= 4)][0], 10)
        self.assertLess(away[used > 0].max(), 12)
        self.assertLess(away.max(), 25)
        self.assertLess(slow[used == 7][2:].max(), 1.0)
        for followed in receiver.followed.values():  # these times are from the position
            self.assertFalse(followed.checked)

    def test_two_systems(self):
        """BeiDou B1C comes later, as its search needs the position. So does its time. One of its satellites is wrong by 300 m, and is given up"""
        drive = Drive(PLACE, [Leg(1, 40), Leg(9, 40)], heading=200, speed=40)
        sky = Sky(constellation(count=5), START, drive, 6.8, rate=3.072e6, center=L1, signals=(GPS_L1CA, BEIDOU_B1C))
        del sky.senders[8:]  # 5 of GPS and 3 of BeiDou
        honest = sky.senders[6].late
        wrong = sky.senders[6] = replace(sky.senders[6], late=lambda now: honest(now) + 300 / SPEED_OF_LIGHT)
        self.assertEqual(wrong.signal, BEIDOU_B1C)
        receiver = LiveReceiver({GPS_L1CA: sky, BEIDOU_B1C: sky}, Model, knowledge=Knowledge(constellation(count=5)), blind=False)
        rows = self.follow(drive, receiver.positions())
        now, away, slow = np.array([row[:3] for row in rows]).T
        self.assertEqual(rows[0][3].satellites, 5)
        self.assertGreaterEqual(rows[-1][3].satellites, 7)
        self.assertLess(away[now > 6].max(), 10)
        self.assertLess(slow[now > 6].max(), 0.5)
        given_up = receiver.absent[wrong.key].wait > FIRST_AGAIN
        self.assertTrue(given_up or receiver.followed[wrong.key].wrong > 0)
        self.assertFalse([key for key, followed in receiver.followed.items() if followed.wrong and key != wrong.key])

    def test_warm_start(self):
        """With what an earlier run has left on the disk, and a clock that is wrong by a minute. All satellites are followed after a second,
        and the position is there as soon as they have said the time"""
        sky = Sky(constellation(), START, Drive(PLACE, [Leg(9, 15)], speed=15), 4.4, rate=2.048e6, center=L1, signals=(GPS_L1CA,), oscillator=1.5e-6)
        true = gps_seconds(START.replace(tzinfo=datetime.timezone.utc)) - LEAP_SECONDS  # START is GPS time
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "state.json")
            Knowledge(constellation(), place=from_geodetic(*np.radians(PLACE[:2]), PLACE[2]) + 2000.0, drift=1.4e-6, time=true - 1800).save(path)
            knowledge = Knowledge.load(path)
        receiver = LiveReceiver({GPS_L1CA: sky}, Model, knowledge=knowledge, now=true + 60)
        wide = []
        search = receiver.finder.look
        receiver.finder.look = lambda signal, windows, first: (wide.extend(width for _, width in windows.values()), search(signal, windows, first))
        followed, first = {}, None
        for position in receiver.positions():
            first = first or position
            followed.setdefault(len(receiver.followed), position.seconds)
        self.assertEqual(len(receiver.followed), 7)
        self.assertTrue(all(live.live.start < 1.2 * sky.rate for live in receiver.followed.values()))
        self.assertEqual(wide[:7], [WARM_WIDTH] * 7)
        self.assertLess(first.seconds, 3.5)

    def test_measured_clock(self):
        """An oscillator that is 6 ppm too fast moves all satellites by -9.5 kHz, to the edge of the usual search. If somebody has measured it,
        they are found in the first search, which takes half as long. If that was measured wrong, they are found as without it in the next one"""
        for real, measured, first, where in ((6e-6, 6e-6, CLOCK_KNOWN_WIDTH, -6e-6 * L1), (1e-6, 1e-5, WIDTH, 0.0), (1e-6, None, WIDTH, 0.0)):
            with self.subTest(real=real, measured=measured):
                sky = Sky(constellation(), START, POSITION, 6.0, rate=2.048e6, center=L1, signals=(GPS_L1CA,), oscillator=real)
                receiver = LiveReceiver({GPS_L1CA: sky}, Model, measured=lambda value=measured: value)
                looks, search = [], receiver.finder.look

                def look(signal, windows, begin, looks=looks, search=search):
                    looks.append(windows)
                    search(signal, windows, begin)

                receiver.finder.look, found = look, {}
                for _ in receiver.each_step():
                    for key, followed in receiver.followed.items():
                        if followed.live.ever_good and key.prn not in found:
                            found[key.prn] = next(windows[key.prn] for windows in reversed(looks) if key.prn in windows)
                    if len(found) >= 3:
                        break
                self.assertGreaterEqual(len(found), 3)
                for middle, width in found.values():
                    self.assertEqual(width, first)
                    self.assertAlmostEqual(middle, where, delta=1e-6)
                if measured is not None:  # each is looked for this way only once
                    self.assertEqual(looks[0], {1: (-measured * L1, CLOCK_KNOWN_WIDTH)})

    def test_nothing(self):
        """Only noise: no positions, and nothing is followed for long"""
        sky = Sky(Orbits(), START, POSITION, 3.0, rate=2.048e6, center=L1, signals=(GPS_L1CA,))
        receiver = LiveReceiver({GPS_L1CA: sky}, Model)
        self.assertEqual(list(receiver.positions()), [])
        self.assertLess(len(receiver.followed), 2)
        tried = [absent for key, absent in receiver.absent.items() if absent.tried > 0 and key not in receiver.followed]
        self.assertGreater(len(tried), 20)
        self.assertTrue(all(absent.wait > FIRST_AGAIN for absent in tried))


if __name__ == "__main__":
    unittest.main()
