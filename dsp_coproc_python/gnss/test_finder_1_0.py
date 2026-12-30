# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
import multiprocessing
import time
import unittest
from unittest import mock

import numpy as np

from dsp_coproc_python.gnss import finder_1_0
from dsp_coproc_python.gnss.finder_1_0 import BackgroundFinder, Finder, length, slower, together
from dsp_coproc_python.gnss.samples_1_0 import Samples
from dsp_coproc_python.gnss.signal_generator_1_0 import Sky
from dsp_coproc_python.gnss.signals_1_0 import BEIDOU_B1C, BEIDOU_B1I, GALILEO_E1, GLONASS_L1OF, GPS_L1CA, L1
from dsp_coproc_python.gnss.test_drive_1_0 import POSITION
from dsp_coproc_python.gnss.test_signal_generator_1_0 import START, constellation
from dsp_coproc_python.sample_ring_1_0 import SamplesOverwritten


def right(test: unittest.TestCase, sky: Sky, result: tuple) -> None:
    signal, prn, found, sample = result
    sender = next(sender for sender in sky.senders if sender.key == signal.key(prn))
    now = sample / sky.rate
    code = (now - sender.late(now)) * signal.chip_rate % signal.chips
    test.assertIsNotNone(found, sender.key)
    test.assertLess(abs((found.code_phase - code + signal.chips / 2) % signal.chips - signal.chips / 2), 0.3, sender.key)
    middle = now + length(sky, signal) / sky.rate / 2
    doppler = -sender.carrier * (sender.late(middle + 0.01) - sender.late(middle - 0.01)) / 0.02
    test.assertLess(abs(found.doppler - doppler), 8, sender.key)


class Find(unittest.TestCase):
    def test_rates(self):
        """Those of the bands behind the front end"""
        for signal, rate, count in ((GPS_L1CA, 14e6, 5), (GPS_L1CA, 15.36e6, 6), (GALILEO_E1, 14e6, 2), (BEIDOU_B1C, 15.36e6, 3), (BEIDOU_B1I, 5.6e6, 1),
                                    (GLONASS_L1OF, 11.2e6, 10), (GPS_L1CA, 2.048e6, 1)):
            source = Samples(np.zeros(0), rate, signal.carrier)
            self.assertEqual(together(source, signal), count, (signal.name, rate))

    def test_all_signals(self):
        """Also GLONASS, whose satellites have carriers of their own"""
        for signals, rate, center in (((GPS_L1CA, BEIDOU_B1C), 10.24e6, L1), ((GLONASS_L1OF,), 10.24e6, GLONASS_L1OF.carrier)):
            sky = Sky(constellation(count=3), START, POSITION, 0.6, rate=rate, center=center, signals=signals)
            finder = Finder(dict.fromkeys(signals, sky))
            for signal in signals:
                windows = {}
                for sender in (sender for sender in sky.senders if sender.signal is signal):
                    expected = -sender.carrier * (sender.late(0.1) - sender.late(0.0)) / 0.1
                    windows[sender.orbit.prn] = expected + 60, 150.0
                finder.look(signal, windows, 4096)
                results = finder.results()
                self.assertEqual([prn for _, prn, _, _ in results], list(windows))
                for result in results:
                    right(self, sky, result)
            self.assertEqual(finder.results(), [])

    def test_little_is_lost(self):
        """By the lower rate: the strength of the signal next to the noise in the band of the code, against the full rate"""
        sky = Sky(constellation(count=1), START, POSITION, 0.1, rate=14e6, center=L1, signals=(GPS_L1CA,), noise=False)
        values = sky.read(0, 1400000)
        sender = sky.senders[0]
        noise = (np.random.default_rng(1).normal(size=(1400000, 2)) @ np.array([1, 1j])).astype(np.complex64)
        losses = []
        for wave in (values, noise):
            slow = slower(wave, sky, GPS_L1CA, sender.orbit.prn)
            self.assertEqual((slow.rate, slow.center, len(slow)), (2.8e6, L1, 280000))
            losses.append(np.mean(np.abs(slow.values) ** 2) * slow.rate ** -1 / (np.mean(np.abs(wave) ** 2) * sky.rate ** -1))
        self.assertAlmostEqual(losses[1], 1, delta=0.02)  # of the noise in each Hz
        self.assertGreater(np.mean(np.abs(slower(values, sky, GPS_L1CA, 1).values) ** 2) / np.mean(np.abs(values) ** 2), 0.8)  # less than 1 dB


class Background(unittest.TestCase):
    def test_same(self):
        """In a process of its own, while this one does something else"""
        sky = Sky(constellation(count=2), START, POSITION, 0.5, rate=2.048e6, center=L1, signals=(GPS_L1CA,))
        samples = Samples(sky.read(0, len(sky)), sky.rate)
        goes, search = multiprocessing.get_context("fork").Event(), finder_1_0.search
        with mock.patch.object(finder_1_0, "search", side_effect=lambda *arguments: goes.wait(30) and search(*arguments)):  # the other process inherits it
            finders = Finder({GPS_L1CA: samples}), BackgroundFinder({GPS_L1CA: samples})
        self.addCleanup(finders[1].close)
        windows = {sender.orbit.prn: (0.0, 6000.0) for sender in sky.senders}
        for finder in finders:
            finder.look(GPS_L1CA, windows, 1000)
        self.assertTrue(finders[1].busy)
        self.assertEqual(finders[1].results(), [])
        goes.set()
        end = time.monotonic() + 30
        while finders[1].busy and time.monotonic() < end:
            time.sleep(0.01)
        self.assertEqual(*(finder.results() for finder in finders))
        self.assertEqual((finders[1].busy, finders[1].results()), (False, []))

    def test_too_late(self):
        """The samples were written over before the search could read them: nothing was looked for, and nothing breaks"""
        with mock.patch.object(finder_1_0, "search", side_effect=SamplesOverwritten("late")):  # the other process inherits it
            finder = BackgroundFinder({GPS_L1CA: Samples(np.zeros(8), 2e6)})
        self.addCleanup(finder.close)
        finder.look(GPS_L1CA, {1: (0.0, 100.0)}, 0)
        end = time.monotonic() + 30
        while finder.busy and time.monotonic() < end:
            time.sleep(0.01)
        self.assertEqual((finder.results(), finder.late), ([], 1))


if __name__ == "__main__":
    unittest.main()
