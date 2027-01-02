# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Who gets the radio, and that it goes back to what it was"""

import json
import tempfile
import unittest
from pathlib import Path

from dsp_coproc_python.radio_lease_1_0 import Borrowed, Leases
from dsp_coproc_python.test_radio_view_1_0 import Settings as WithRadio
from dsp_coproc_python.test_radio_view_1_0 import until

HOME = {"mode": "bands", "center": 1582500000, "bands": [1575000000, 1561000000, 1602000000], "gain": 50.0, "connector": "A-RX2"}
METER = {"center": 460000000, "bands": [457000000, 457800000, 466000000], "gain": 72.0}


class Refused(Exception):
    def __init__(self, code: int, text: str):
        super().__init__(text)
        self.code = code


class Rules(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.file = str(Path(folder.name) / "lease")
        self.radio, self.now, self.records, self.fails, self.told = dict(HOME), 1000.0, False, None, []
        self.leases = self.make()

    def make(self) -> Leases:
        return Leases(self.change, lambda: self.radio and dict(self.radio), lambda: self.records, Refused, self.told.append, self.file, 1800, lambda: self.now)

    def change(self, wanted: dict) -> None:
        if self.fails:
            raise Refused(409, self.fails)
        self.radio.update(wanted)

    def ask(self, name: str = "meter", priority: int = 10, settings: dict = METER, seconds: float = 30) -> str:
        return self.leases.ask({"name": name, "priority": priority, "seconds": seconds, "settings": settings})["state"]

    def release(self, name: str = "meter") -> None:
        self.leases.ask({"name": name, "release": True})

    def test_there_and_back(self):
        self.assertEqual(self.ask(), "active")
        self.assertEqual(self.radio, {**HOME, **METER})
        self.release()
        self.assertEqual(self.radio, HOME)
        self.assertFalse(Path(self.file).exists())

    def test_it_comes_back_if_nobody_asks_again(self):
        self.ask()
        self.now += 29
        self.ask()
        self.now += 29
        self.leases.look()
        self.assertEqual(self.radio["center"], METER["center"])
        self.now += 2
        self.leases.look()
        self.assertEqual(self.radio, HOME)

    def test_priorities(self):
        """The higher one takes it, the lower one gets it again, and at the end all is as before the first one"""
        self.ask()
        self.assertEqual(self.ask("gnss", 50, {"gain": 30.0}), "active")
        self.assertEqual(self.radio, {**HOME, "gain": 30.0})         # from the settings of before, not from those of the meter
        self.assertEqual(self.ask(), "waiting")
        self.assertEqual(self.ask("other", 50, {"gain": 20.0}), "waiting")       # the same priority: who came first keeps it
        self.release("other")
        self.release("gnss")
        self.assertEqual(self.radio, {**HOME, **METER})
        self.release()
        self.assertEqual(self.radio, HOME)

    def test_the_page_comes_first(self):
        self.ask(seconds=3600)
        with self.leases.page("set the radio"):
            self.radio["center"] = 2440000000
        self.assertEqual(self.told[-1]["interrupted"]["name"], "meter")
        self.assertEqual(self.ask(seconds=3600), "waiting")
        self.now += 1799
        self.leases.look()
        self.assertEqual(self.radio["center"], 2440000000)
        self.now += 2
        self.leases.look()
        self.assertEqual(self.radio["center"], METER["center"])
        self.assertIsNone(self.told[-1]["interrupted"])
        self.release()
        self.assertEqual(self.radio["center"], 2440000000)           # what the person wanted, not what was there before that

    def test_refused_in_the_page_interrupts_nothing(self):
        self.ask()
        with self.assertRaises(Refused), self.leases.page("set the radio"):
            raise Refused(400, "no")
        self.assertEqual(self.leases.active, "meter")

    def test_take_back(self):
        self.ask()
        self.leases.take_back()
        self.assertEqual(self.radio, HOME)
        self.assertEqual(self.ask(), "waiting")

    def test_recordings(self):
        self.records = True
        self.assertEqual(self.ask(), "waiting")
        self.assertEqual(self.radio, HOME)
        self.records = False
        self.assertEqual(self.ask(), "active")
        self.records = True                                         # one that was not started in the page: the settings stay until it ends
        self.release()
        self.assertEqual(self.radio["center"], METER["center"])
        self.records = False
        self.leases.look()
        self.assertEqual(self.radio, HOME)

    def test_somebody_else_sets_the_radio(self):
        self.ask()
        self.radio["gain"] = 5.0
        self.leases.look()
        self.assertEqual(self.ask(), "waiting")
        self.release()
        self.assertEqual(self.radio["gain"], 5.0)

    def test_after_a_power_cut(self):
        self.ask()
        self.leases = self.make()
        self.leases.look()
        self.assertEqual(self.radio, HOME)
        self.ask()
        self.radio = dict(HOME, gain=40.0)                          # the program with the radio was started again too: nothing to put back
        self.leases = self.make()
        self.leases.look()
        self.assertEqual(self.radio, dict(HOME, gain=40.0))
        self.assertFalse(Path(self.file).exists())

    def test_the_radio_does_not_answer(self):
        self.ask()
        radio, self.radio = self.radio, None
        self.leases.look()
        self.release()
        self.radio = radio
        self.leases.look()
        self.assertEqual(self.radio, HOME)
        self.fails = "not possible"
        with self.assertRaisesRegex(Refused, "not possible"):
            self.ask()
        self.fails = None
        self.leases.look()
        self.assertEqual((self.radio, self.leases.wanted), (HOME, {}))

    def test_a_return_that_fails_is_tried_again(self):
        self.ask()
        self.fails = "another change is on its way"
        self.release()
        self.assertEqual(self.radio["center"], METER["center"])
        self.fails = None
        self.leases.look()
        self.assertEqual(self.radio, HOME)

    def test_wrong_words(self):
        good = {"name": "a", "priority": 10, "seconds": 30, "settings": METER}
        for wrong in ({"name": ""}, {"name": "<b>"}, {"name": 3}, {"priority": 0}, {"priority": 100}, {"priority": True}, {"priority": 1.5}, {"seconds": 1},
                      {"seconds": 1e9}, {"seconds": float("nan")}, {"settings": {}}, {"settings": {"power_saving": True}}, {"more": 1}):
            with self.subTest(wrong), self.assertRaises(Refused):
                self.leases.ask({**good, **wrong})
        self.assertEqual(self.radio, HOME)


class InTheView(WithRadio):
    """Over HTTP, with the radio of the demonstration"""

    def serve(self, *options):
        self.view = super().serve("--leases", str(self.folder / "lease"), *options)
        return self.view

    def test_borrowed(self):
        self.serve()
        page, before = self.page(), self.view.control.settings()
        with Borrowed(f"http://127.0.0.1:{self.port}", "meter", 10, METER, 5) as radio:
            self.assertTrue(radio.wait(20), radio.why)
            self.assertEqual(page.next("lease", true=lambda event: event["active"])["active"], "meter")
            self.assertEqual(self.view.control.settings()["bands"], METER["bands"])
            self.assertEqual(self.post({"gain": 20})[0], 200)
            self.assertEqual(page.next("lease", true=lambda event: event["interrupted"])["active"], None)
            until(lambda: not radio.active.is_set())
            self.assertIn("used the page", radio.why)
        self.assertEqual(self.view.control.settings()["gain"], 20)
        self.assertNotEqual(self.view.control.settings(), before)
        self.assertEqual(json.loads(self.ask("GET", "/leases")[2])["leases"], [])


# Only the tests of this file: those of the class with the radio run in their own one
for name in [name for name in dir(WithRadio) if name.startswith("test_")]:
    setattr(InTheView, name, None)
del WithRadio

if __name__ == "__main__":
    unittest.main()
