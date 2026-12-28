# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The loops in C against those in Python, with the bit-exact model of the tracking block"""
import unittest
from unittest import mock

import numpy as np

from dsp_coproc_python.gnss import codes_1_0 as codes
from dsp_coproc_python.gnss import test_gnss_1_0
from dsp_coproc_python.gnss.loops_1_0 import FastFollower
from dsp_coproc_python.gnss.packets_1_0 import Block, Model, follow_all
from dsp_coproc_python.gnss.samples_1_0 import Samples
from dsp_coproc_python.gnss.search_1_0 import Found
from dsp_coproc_python.gnss.signals_1_0 import BEIDOU_B1C, BEIDOU_B1I, GALILEO_E1, GLONASS_L1OF, GPS_L1CA
from dsp_coproc_python.gnss.tracking_1_0 import Channel
from dsp_coproc_python.tracker_1_0 import KIND_RECORD, KIND_REST, RECORD

RATE = test_gnss_1_0.RATE
make = test_gnss_1_0.Signals.make


class Loops(unittest.TestCase):
    def same(self, samples: Samples, jobs: list, **settings) -> list:
        """Follows them with both. Returns the tracks of the loops in Python

        The model works only once, because it takes long: the loops in C get its records if they have asked for the same.
        """
        packets = []

        class Keep(Model):
            def run(self, data, hop):
                packets.append((hop.settings, super().run(data, hop)))
                return packets[-1][1]

        class Play(Block):
            def __init__(self, code_memory):
                super().__init__()
                self.packets = iter(packets)

            def run(self, data, hop):
                words, records = next(self.packets)
                # The last bit of a sine may depend on the processor
                assert len(hop.settings) == len(words) and max(abs(a - b) for a, b in zip(hop.settings, words)) <= 2
                return records

        tracks = follow_all(samples, jobs, block=Keep, **settings)
        with mock.patch.object(Channel, "add", side_effect=AssertionError("this is for the loops in C")):
            others = follow_all(samples, jobs, block=Play, loops=FastFollower, **settings)
        for track, other in zip(tracks, others, strict=True):
            self.assertEqual((track.key, track.secondary), (other.key, other.secondary))
            np.testing.assert_array_equal(track.first, other.first)
            for name, allowed in (("code_phase", 1e-9), ("doppler", 1e-6), ("turns", 1e-8)):
                np.testing.assert_allclose(getattr(other, name), getattr(track, name), rtol=0, atol=allowed, err_msg=name)
            np.testing.assert_allclose(other.sums, track.sums, rtol=0, atol=1e-6 * np.abs(track.sums).max())
        return tracks

    def test_signals(self):
        """One with each length of the code, in packets of any length"""
        for signal, prn, carrier, start, more in ((GPS_L1CA, 7, -2345.0, 700.3, {}),
                                                  (BEIDOU_B1I, 12, 3100.0, 1999.9, {"center": BEIDOU_B1I.carrier}),
                                                  (GLONASS_L1OF, -4, 1200.0, 300.3, {"center": 1602e6})):
            with self.subTest(signal.name):
                samples, _ = make(signal, prn, 1.5, carrier, start, cn0=45, **more)
                track, = self.same(samples, [(signal, prn, Found(99.0, start + 0.1, carrier + 2))], seconds=0.0071)
                self.assertGreater(len(track.first), 1400)

    def test_pilot(self):
        """On a side peak at first, and with a secondary code"""
        samples, _ = make(BEIDOU_B1C, 30, 5.0, 1510.0, 9000.2, secondary=1650)
        track, = self.same(samples, [(BEIDOU_B1C, 30, Found(99.0, 9000.2 + 0.5, 1511.0))])
        self.assertEqual(track.secondary, 1651)

    @unittest.skipUnless((codes.data_folder() / codes.GALILEO_FILE).exists(), "the codes of Galileo are not in the repository")
    def test_galileo(self):
        samples, _ = make(GALILEO_E1, 11, 2.5, -1800.0, 2000.2, secondary=7)
        track, = self.same(samples, [(GALILEO_E1, 11, Found(99.0, 2000.2 - 0.5, -1799.0))])
        self.assertIsNotNone(track.secondary)

    def test_groups(self):
        """More satellites than a packet has channels. The first one is not there, and is given up"""
        rate, seconds = 2.048e6, 7.2
        sent = {prn: (-3000.0 + 1300 * prn, 170.3 * prn) for prn in range(1, 6)}
        values = sum(make(GPS_L1CA, prn, seconds, *place, cn0=60, rate=rate, seed=prn)[0].values for prn, place in sent.items())
        jobs = [(GPS_L1CA, 9, Found(9.0, 5.0, 300.0))] + [(GPS_L1CA, prn, Found(99.0, *place[::-1])) for prn, place in sent.items()]
        tracks = self.same(Samples(values, rate), jobs, seconds=0.0171)
        self.assertEqual([len(track.first) > 3000 for track in tracks], [False] + [True] * 5)

    def test_no_samples(self):
        self.same(Samples(np.zeros(100000), RATE), [(GPS_L1CA, 7, Found(9.0, 5.0, 300.0))])

    def follower(self) -> FastFollower:
        return FastFollower(Channel(GPS_L1CA, 7, Samples(np.zeros(10), RATE), Found(9.0, 100.0, 0.0)), (0, 0), False)

    def test_waiting(self):
        follower = self.follower()
        self.assertRaises(RuntimeError, follower.take, np.zeros(1, RECORD), 1.0)
        follower = self.follower()
        for _ in range(16):
            follower.settings(5120)
        self.assertRaises(RuntimeError, follower.settings, 5120)
        self.assertFalse(follower.hopeless)

    def test_wrong_records(self):
        """Without all of its records a packet ends the satellite, and does nothing worse"""
        right = [(1000, KIND_RECORD), (6120, KIND_RECORD), (10240, KIND_REST)]
        for wrong in ([], right[:-1], right[::-1], right + right[-1:], [(1000, KIND_RECORD), (10239, KIND_REST)], [(20000, KIND_RECORD)] + right[1:],
                      [(1000, 7)] + right[1:], [(n, KIND_RECORD) for n in range(1, 300)] + right[-1:]):
            with self.subTest(wrong[:3]):
                follower = self.follower()
                for _ in range(2):
                    follower.settings(10240)
                records = np.zeros(len(wrong), RECORD)
                records["end"], records["kind"] = [end for end, _ in wrong], [kind for _, kind in wrong]
                self.assertRaises(RuntimeError, follower.take, records, 1.0)
                self.assertTrue(follower.hopeless)
                records = np.zeros(len(right), RECORD)
                records["end"], records["kind"] = zip(*right)
                follower.take(records, 1.0)
                self.assertEqual(len(follower.track().first), 0)


if __name__ == "__main__":
    unittest.main()
