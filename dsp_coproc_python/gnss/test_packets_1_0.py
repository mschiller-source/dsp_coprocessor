# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The loops with the bit-exact model of the tracking block, against those with sums in floating point"""
import unittest
from unittest import mock

import numpy as np

from dsp_coproc_python.gnss import packets_1_0, receiver_1_0, test_gnss_1_0
from dsp_coproc_python.gnss.correlator_1_0 import Settings, correlate
from dsp_coproc_python.gnss.packets_1_0 import CHANNELS, Codes, Follower, Model, Part, follow_all
from dsp_coproc_python.gnss.samples_1_0 import Samples
from dsp_coproc_python.gnss.search_1_0 import Found
from dsp_coproc_python.gnss.signals_1_0 import BEIDOU_B1C, BEIDOU_B1I, GLONASS_L1OF, GPS_L1CA, PROMPT
from dsp_coproc_python.gnss.tracking_1_0 import Channel, Forecast, follow
from dsp_coproc_python.tracker_1_0 import KIND_RECORD, KIND_REST, RECORD

RATE = test_gnss_1_0.RATE
make = test_gnss_1_0.Signals.make


class Packets(unittest.TestCase):
    def same(self, track, other, chips: float, turns: float):
        """In the last second, next to the loops in floating point"""
        count = min(len(track.first), len(other.first))
        self.assertGreater(count, 0.95 * len(other.first))
        last = slice(count - round(1 / track.signal.period), count)
        self.assertLess(np.abs(track.first[last] - other.first[last]).max(), 2)
        moved = track.code_phase[last] - other.code_phase[last] - (track.first[last] - other.first[last]) * track.signal.chip_rate / track.rate
        self.assertLess(abs(np.mean(moved)), chips)
        apart = track.turns[last] - other.turns[last]
        self.assertLess(np.std(apart), turns)
        self.assertLess(abs(track.cn0 - other.cn0), 0.1)
        self.assertGreater(track.locks.min(), other.locks.min() - 0.02)

    def test_against_floating_point(self):
        """With the same bandwidth of the loops, and sums that come up to three packets late"""
        for signal, prn, carrier, start, more, seconds in ((GPS_L1CA, 7, -2345.0, 700.3, {}, 3.0),
                                                           (BEIDOU_B1I, 12, 3100.0, 1999.9, {"center": BEIDOU_B1I.carrier}, 3.0),
                                                           (GLONASS_L1OF, -4, 1200.0, 300.3, {"center": 1602e6}, 3.0)):
            with self.subTest(signal.name):
                samples, _ = make(signal, prn, seconds, carrier, start, cn0=45, **more)
                found = Found(99.0, start + 0.1, carrier + 2)
                track, = follow_all(samples, [(signal, prn, found)])
                self.same(track, follow(samples, signal, prn, found), 0.003, 0.02)

    def test_pilot(self):
        """On a side peak at first, and with a secondary code"""
        samples, _ = make(BEIDOU_B1C, 30, 5.0, 1510.0, 9000.2, secondary=1650)
        track, = follow_all(samples, [(BEIDOU_B1C, 30, Found(99.0, 9000.2 + 0.5, 1511.0))])
        self.assertEqual(track.secondary, 1651)
        self.assertGreater(track.sums[-300:, PROMPT].real.min(), 0)
        self.same(track, follow(samples, BEIDOU_B1C, 30, Found(99.0, 9000.2 + 0.5, 1511.0)), 0.002, 0.02)

    def test_groups(self):
        """More satellites than a packet has channels, in packets of any length. The one that is not there is given up"""
        rate, seconds = 2.048e6, 7.2
        sent = {prn: (-3000.0 + 1300 * prn, 170.3 * prn) for prn in range(1, 6)}
        values = sum(make(GPS_L1CA, prn, seconds, *place, cn0=60, rate=rate, seed=prn)[0].values for prn, place in sent.items())
        samples = Samples(values, rate)
        jobs = [(GPS_L1CA, 9, Found(9.0, 5.0, 300.0))] + [(GPS_L1CA, prn, Found(99.0, *place[::-1])) for prn, place in sent.items()]
        sizes = []

        class Counting(Model):
            def run(self, data, hop):
                sizes.append(bin(hop.settings[1] & 0xFF).count("1"))
                return super().run(data, hop)

        tracks = follow_all(samples, jobs, seconds=0.0171, block=Counting)
        self.assertEqual(len(tracks[0].first), 3000)
        self.assertEqual((sizes[:2], sizes[-2:]), ([CHANNELS, 2], [CHANNELS, 1]))
        for (_, prn, found), track in list(zip(jobs, tracks))[1:]:
            self.same(track, follow(samples, GPS_L1CA, prn, found), 0.004, 0.02)

    def test_wandering_oscillator(self):
        """About as bad as that of LINKS. Because the sums are turned to what the loops know by the time that they come, it does not matter how
        long the packets are. As they are sent, those of 10 ms would have a lock of 0.85, and those of 40 ms one of 0"""
        rate = 2.048e6
        samples, _ = make(GPS_L1CA, 7, 3.0, -2345.0, 700.3, cn0=60, rate=rate)
        time = np.arange(len(samples)) / rate
        turns = 10 / (2 * np.pi) * np.sin(2 * np.pi * time)  # the frequency goes up and down by 10 Hz, once a second
        samples = Samples(samples.values * np.exp(2j * np.pi * turns), rate)
        job = GPS_L1CA, 7, Found(99.0, 700.4, -2345.0 + 10)
        expected = follow(samples, *job, bandwidth=40.0)
        for seconds in (0.002, 0.01, 0.04):
            with self.subTest(seconds):
                track, = follow_all(samples, [job], 40.0, seconds)
                self.assertGreater(track.locks.min(), 0.98)
                count = min(len(track.turns), len(expected.turns))
                self.assertLess(np.abs((track.turns[:count] - expected.turns[:count])[1000:]).max(), 0.02)

    def test_no_samples(self):
        self.assertEqual(follow_all(Samples(np.zeros(100000), RATE), []), [])
        track, = follow_all(Samples(np.zeros(100000), RATE), [(GPS_L1CA, 7, Found(9.0, 5.0, 300.0))])
        self.assertEqual(np.abs(track.sums).max(), 0)


class Parts(unittest.TestCase):
    def test_two_replicas(self):
        """A period in two parts with different replicas gives the sums that it has with one of them"""
        samples, _ = make(GPS_L1CA, 7, 0.01, 1000.0, 0.0, cn0=99)
        replicas, taps = GPS_L1CA.replicas(7), GPS_L1CA.taps
        whole = Settings(100, 5120, 20.0, 1.023e6, 0.2, 1010.0)
        cut, time = 3000, 3000 / RATE
        first = whole._replace(count=cut)
        # A third of a turn further, 5 Hz more, and 0.01 chips
        second = Settings(100 + cut, 5120 - cut, 20.0 + 1.023e6 * time + 0.01, 1.023e6, (0.2 + 1010.0 * time + 1 / 3) % 1, 1015.0)
        parts = [Part(settings, Forecast(n, n), correlate(samples, replicas, taps, settings) * settings.count)
                 for n, settings in enumerate((first, second))]
        joined = parts[0].joined(parts[1], RATE)
        expected = correlate(samples, replicas, taps, whole) * whole.count
        self.assertLess(np.abs(joined.sums - expected).max(), 0.02 * np.abs(expected).max())
        # The sums of the second part are turned to the carrier of the first one, but its code stays where it was
        self.assertEqual(joined.forecast, Forecast(0, (5120 - cut) / 5120))
        self.assertEqual((joined.settings.first, joined.settings.count), (100, 5120))
        self.assertAlmostEqual(joined.settings.code_phase, 20.0 + 0.01 * (5120 - cut) / 5120)

    def test_edges(self):
        """A correction of the code moves the end of a period over that of a packet: no period is there twice, and none is missing"""
        for move in (-0.3, 0.0, 0.3):
            channel = Channel(GPS_L1CA, 7, Samples(np.zeros(10), RATE), Found(9.0, 0.0, 0.0))
            follower = Follower(channel, (0, 0), False)
            taken = []
            channel.add = lambda settings, forecast, sums, taken=taken: taken.append((settings.first, settings.count, settings.code_phase))
            for number, end in enumerate((5120 * 3 + 1, 5120 * 3 - 1, 5120 * 4)):  # the packets end near the end of a period
                settings = follower.settings(end)
                self.assertLess(settings.code_phase, 1023 << 34)
                phase = settings.code_phase + settings.code_step * np.arange(end + 1)
                ends = np.flatnonzero(np.diff(phase // (1023 << 34))) + 1
                records = np.zeros(len(ends) + 1, RECORD)
                records["end"], records["kind"] = [*ends, end], [KIND_RECORD] * len(ends) + [KIND_REST]
                follower.take(records, 1.0)
                channel.code_phase += move * (-1) ** number
            firsts = np.array([first for first, _, _ in taken])
            self.assertGreater(len(taken), 8)
            np.testing.assert_allclose(np.diff(firsts), 5120, atol=3)
            self.assertLess(max(abs(count - 5120) for _, count, _ in taken), 4)
            self.assertLess(max(abs(phase) for _, _, phase in taken), 0.7)

    def test_codes(self):
        codes = Codes()
        self.assertEqual(codes.bases(GLONASS_L1OF, 3), (0, 0))
        self.assertEqual(codes.bases(GLONASS_L1OF, -7), (0, 0))
        self.assertEqual(codes.bases(BEIDOU_B1C, 30), (8, 168))
        self.assertEqual(codes.bases(GPS_L1CA, 1), (328, 328))
        self.assertEqual(len(codes.memory), 344)


class InTheReceiver(unittest.TestCase):
    def test_choice(self):
        """--tracker takes this in place of the loops in floating point, in one process and in several"""
        samples = Samples(np.zeros(1000), RATE)
        found = {7: Found(9.0, 0.0, 0.0), 8: Found(9.0, 0.0, 0.0)}
        for tracker, processes in ((False, 1), (True, 1), (False, 2), (True, 2)):
            with self.subTest(tracker=tracker, processes=processes):
                receiver = receiver_1_0.Receiver(samples, processes=processes, bandwidth=9.0, tracker=tracker)
                right, wrong = (packets_1_0, receiver_1_0) if tracker else (receiver_1_0, packets_1_0)
                with (mock.patch.object(right, "follow_all", side_effect=NotImplementedError) as used,
                      mock.patch.object(wrong, "follow_all", side_effect=AssertionError)):
                    self.assertRaises(NotImplementedError, receiver._follow_all, GPS_L1CA, found)
                    if processes == 1:
                        self.assertIs(used.call_args.args[0], samples)
                        self.assertEqual(used.call_args.kwargs, {"bandwidth": 9.0})


if __name__ == "__main__":
    unittest.main()
