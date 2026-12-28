# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
import unittest
from unittest import mock
from dataclasses import replace

import numpy as np

from dsp_coproc_python.gnss.drive_1_0 import MPH, Drive, Leg
from dsp_coproc_python.gnss.motion_1_0 import Heard, Motion
from dsp_coproc_python.gnss.position_1_0 import Sent, solve
from dsp_coproc_python.gnss.signal_generator_1_0 import Sky
from dsp_coproc_python.gnss.signals_1_0 import BEIDOU_B1C, GPS_L1CA, SPEED_OF_LIGHT
from dsp_coproc_python.gnss.test_drive_1_0 import PLACE
from dsp_coproc_python.gnss.test_signal_generator_1_0 import START, constellation

DRIVE = Drive(PLACE, [Leg(10, 0), Leg(8, 50 * MPH), Leg(10, 50 * MPH, 90), Leg(20, 100 * MPH), Leg(12, 100 * MPH, -40), Leg(12, 20 * MPH),
                      Leg(5, 20 * MPH, 90), Leg(13, 40 * MPH), Leg(5, 0), Leg(5, 0)], heading=20)
DRIFT = 2.3e-7   # seconds that the clock loses in a second
EVERY = 0.2


class Filter(unittest.TestCase):
    """With distances and Doppler shifts out of the simulator, without any samples"""

    @classmethod
    def setUpClass(cls):
        cls.sky = Sky(constellation(), START, DRIVE, DRIVE.seconds, signals=(GPS_L1CA, BEIDOU_B1C), rate=8.192e6, center=GPS_L1CA.carrier)

    def heard(self, now: float, senders: list, rng, slow: dict) -> list:
        """The error of the code is that of a mean over 4 s, so it changes slowly"""
        result = []
        for sender in senders:
            error = slow[sender.key] = 0.95 * slow.get(sender.key, rng.normal(0, 1.5)) + rng.normal(0, 1.5 * np.sqrt(1 - 0.95 ** 2))
            time = self.sky.time + now - sender.late(now) - error / np.sin(sender.elevation) / SPEED_OF_LIGHT
            rate = SPEED_OF_LIGHT * (sender.late(now) - sender.late(now - 0.1)) / 0.1 + DRIFT * SPEED_OF_LIGHT + rng.normal(0, 0.05)
            result.append(Heard(Sent(sender.signal, sender.orbit, time), rate, 40))
        return result

    def drive(self, choose, begin=1.0, end=DRIVE.seconds - 0.5, seed=1) -> tuple:
        """choose: seconds -> list of Sender. Returns the moments, the errors along the ground, what the filter says of them, and strange ones"""
        rng, slow, motion, rows, strange = np.random.default_rng(seed), {}, None, [], []
        for now in np.arange(begin, end, EVERY):
            seconds = now * (1 + DRIFT) + 0.001  # of the samples
            heard = self.heard(now, choose(now), rng, slow)
            if motion is None:
                motion = Motion(seconds, solve([entry.sent for entry in heard], self.sky.ionosphere), None, 0.0)
                continue
            motion.go_on(seconds)
            strange.append((now, motion.take(heard, self.sky.ionosphere)))
            error, up = motion.position - DRIVE.at(now), motion._up()
            rows.append((now, np.linalg.norm(error - up * (up @ error)), motion.accuracy, np.linalg.norm(motion.velocity - velocity(now))))
        self.assertAlmostEqual(motion.drift, DRIFT, delta=2e-9)
        self.assertAlmostEqual(motion.time, self.sky.time + now, delta=5e-8)
        return np.array(rows).T, strange

    def test_all_satellites(self):
        """Up to 100 mph, with turns and braking"""
        for seed in (1, 2):
            (_, error, says, speed), strange = self.drive(lambda now: self.sky.senders, seed=seed)
            self.assertFalse(set().union(*(keys for _, keys in strange)))
            self.assertLess(error[25:].max(), 6)
            self.assertLess(np.sqrt(np.mean(error[50:] ** 2)), 3.5)
            self.assertLess((error / says)[25:].max(), 3.5)
            self.assertLess(speed[25:].max(), 0.6)
            self.assertLess(np.sqrt(np.mean(speed[25:] ** 2)), 0.25)

    def test_weak_satellite(self):
        """High up, but 14 dB weaker than the others, and its signal comes a way that is 10 m longer. So it was in a real recording, G29 in
        test-data. It must not pull the position as if it were one of the good ones"""
        weak, errors = self.sky.senders[2].key, {}
        clean = self.heard

        for strength in (45.0, 31.0):
            def heard(now, senders, rng, slow, strength=strength):
                return [entry._replace(sent=entry.sent._replace(time=entry.sent.time - 10 / SPEED_OF_LIGHT), strength=strength)
                        if entry.sent.key == weak and now > 20 else entry for entry in clean(now, senders, rng, slow)]

            with mock.patch.object(self, "heard", heard):
                (_, error, _, _), _ = self.drive(lambda now: self.sky.senders[:6], end=50)
            errors[strength] = np.sqrt(np.mean(error[150:] ** 2))
        self.assertGreater(errors[45.0], 2 * errors[31.0])
        self.assertLess(errors[31.0], 3.5)

    def test_three_satellites(self):
        """For 40 s, in which the car turns and brakes: the clock and the height are known well enough. They are 50 to 60 degrees up, in
        three directions. If all of them were straight above, they would say little about the place, and the filter would say so"""
        few = [next(s for s in self.sky.senders if s.key == signal.key(prn)) for signal, prn in ((GPS_L1CA, 3), (BEIDOU_B1C, 20), (BEIDOU_B1C, 21))]
        (now, error, says, _), _ = self.drive(lambda now: few if 20 <= now < 60 else self.sky.senders)
        self.assertLess(error.max(), 15)
        self.assertLess((error / says)[25:].max(), 3)

    def test_tunnel(self):
        """The filter goes on, and says how much it can be wrong. Afterwards it is right again at once"""
        (now, error, says, _), strange = self.drive(lambda now: [] if 30 <= now < 40 else self.sky.senders)
        inside = (now >= 30) & (now < 40)
        self.assertGreater(says[inside][-1], 40)
        self.assertLess((error / says)[inside].max(), 3)
        self.assertLess(error[now > 41].max(), 5)
        self.assertFalse(set().union(*(keys for _, keys in strange)))

    def test_wrong_satellite(self):
        """One jumps away by 300 m, as if its signal came from a wall. The filter does not use it"""
        jump = 300 / SPEED_OF_LIGHT
        senders = list(self.sky.senders)
        honest = senders[3].late
        wrong = senders[3] = replace(senders[3], late=lambda t: honest(t) + jump * (t > 40))
        (now, error, _, _), strange = self.drive(lambda now: senders)
        self.assertLess(error[25:].max(), 6)
        for moment, keys in strange:
            self.assertEqual(keys, {wrong.key} if moment > 40.1 else keys & {wrong.key})

    def test_another_system(self):
        """BeiDou begins later, with a time of its own that is 30 ns away"""
        gps, beidou = ([s for s in self.sky.senders if s.signal is signal] for signal in (GPS_L1CA, BEIDOU_B1C))
        beidou = [replace(sender, late=lambda t, late=sender.late: late(t) + 30e-9) for sender in beidou]
        (now, error, _, _), strange = self.drive(lambda now: gps if now < 30 else gps + beidou)
        self.assertLess(error[25:].max(), 10)
        self.assertLess(error[now > 35].max(), 5)
        self.assertFalse(set().union(*(keys for _, keys in strange)))


def velocity(now: float) -> np.ndarray:
    return (DRIVE.at(now) - DRIVE.at(now - 0.1)) / 0.1


if __name__ == "__main__":
    unittest.main()
