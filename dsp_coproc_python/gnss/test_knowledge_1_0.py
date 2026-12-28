# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
import datetime
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from dsp_coproc_python.gnss import knowledge_1_0
from dsp_coproc_python.gnss.knowledge_1_0 import OLDEST, Knowledge, gps_seconds
from dsp_coproc_python.gnss.orbits_1_0 import LEAP_SECONDS, WEEK, Orbits
from dsp_coproc_python.gnss.test_signal_generator_1_0 import PLACE, START, constellation

NOW = gps_seconds(START.replace(tzinfo=datetime.timezone.utc)) - LEAP_SECONDS


class Disk(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name, "state.json")

    def test_same_again(self):
        """Every number of every orbit, of all systems"""
        orbits = constellation(count=3)
        self.assertEqual(len(orbits.entries), 12)
        Knowledge(orbits, place=PLACE, drift=1.25e-6, time=NOW).save(self.path)
        found = Knowledge.load(self.path)
        self.assertEqual(found.orbits.entries, orbits.entries)
        self.assertEqual((found.ionosphere, found.drift, found.time), (orbits.ionosphere, 1.25e-6, NOW))
        np.testing.assert_array_equal(found.place, PLACE)

    def test_newest(self):
        """What the satellites have sent goes before what came from a file"""
        file, sent = constellation(seed=5, count=2), constellation(seed=6, count=1)
        Knowledge(file, decoded=sent).save(self.path)
        found = Knowledge.load(self.path).orbits.entries
        self.assertEqual(found, {**file.entries, **sent.entries})

    def test_no_file(self):
        """Or one that is not complete: then the receiver begins without"""
        self.assertEqual(Knowledge.load(self.path).orbits.entries, {})
        Knowledge(constellation(count=1), place=PLACE, time=NOW).save(self.path)
        whole = self.path.read_bytes()
        for part in range(0, len(whole), 97):
            self.path.write_bytes(whole[:part])
            found = Knowledge.load(self.path)
            self.assertEqual((found.orbits.entries, found.place), ({}, None))
        self.path.write_text("[1, 2]")
        self.assertIsNone(Knowledge.load(self.path).place)

    def test_power_goes_off(self):
        """While the new file is written the old one is still there"""
        Knowledge(place=PLACE, time=NOW).save(self.path)
        with mock.patch.object(knowledge_1_0.os, "fsync", side_effect=OSError("off")), self.assertRaises(OSError):
            Knowledge(place=PLACE + 1, time=NOW).save(self.path)
        np.testing.assert_array_equal(Knowledge.load(self.path).place, PLACE)


class Old(unittest.TestCase):
    def test_visible(self):
        """Only with a time and a place, and only if both are not old. A week later the same orbits would seem to be valid"""
        knowledge = Knowledge(constellation(), place=PLACE, time=NOW - 600)
        self.assertEqual(knowledge.visible("G", 1, NOW, np.radians(5)).satellite, "G01")
        self.assertIsNone(knowledge.visible("G", 30, NOW, np.radians(5)))
        self.assertIsNone(knowledge.visible("G", 1, NOW, np.radians(89.9)))
        for wrong in (NOW + WEEK, NOW + OLDEST, NOW - OLDEST - 1200):
            self.assertIsNone(knowledge.visible("G", 1, wrong, np.radians(5)))
        self.assertIsNone(Knowledge(constellation(), time=NOW).visible("G", 1, NOW, 0.1))

    def test_forget(self):
        knowledge = Knowledge(constellation(), time=NOW)
        knowledge.forget_old(NOW + 3600)
        self.assertTrue(knowledge.orbits.entries)
        knowledge.forget_old(NOW + WEEK)
        self.assertFalse(knowledge.orbits.entries)
        file = Knowledge(constellation())  # a file of the day has no time of its own here
        file.forget_old(NOW + WEEK)
        self.assertTrue(file.orbits.entries)
        self.assertEqual(Knowledge().orbits, Orbits())


if __name__ == "__main__":
    unittest.main()
