# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The program for the USRP and the view in a web browser, both as they are, one beside the other. The radio is the stand-in for UHD, which receives a carrier:
so whatever is tuned, the carrier has to be at its own frequency in the spectrum"""
import http.client
import json
import os
import re
import signal
import struct
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from dsp_coproc_python.gnss.test_track_file_1_0 import nmea, points
from dsp_coproc_python.radio_view_demo_1_0 import USUAL_BANDS, USUAL_CENTER
from dsp_coproc_python.test_radio_view_1_0 import Page, levels
from software.usrp_source.test_sensors_1_0 import contents

FOLDER = Path(__file__).resolve().parent
CARRIER, LEVEL = 1577.123e6, -40.0      # Hz, and dB of full scale in the wide stream with a gain of 50 dB
FILTERS = 6.0, 12.0, 6.0                # dB: so much stronger is a carrier in the bands
PATIENCE = 60                           # seconds. Only a program that hangs needs them
# UBX-NAV-SAT: system, number, C/N0, elevation, azimuth, and 8 for those that are used
SATELLITES = (0, 5, 44, 41, 90, 8), (0, 7, 0, 3, 200, 0), (6, 3, 38, 20, 100, 8), (2, 11, 47, 80, 10, 8), (3, 19, 33, 30, 222, 0)


class Together(unittest.TestCase):
    def setUp(self):
        for name, parent in (("build", None), ("folder", "/dev/shm")):
            folder = tempfile.TemporaryDirectory(dir=parent)
            self.addCleanup(folder.cleanup)
            setattr(self, name, Path(folder.name))
        subprocess.run(["make", "-s", "-C", str(FOLDER), f"BUILD={self.build}", "UHD=stand_in"], check=True)
        (self.folder / "sent").write_text(nmea(points()) * 50)
        (self.folder / "sky").write_bytes(struct.pack("<IBB2x", 0, 1, len(SATELLITES)) + b"".join(
            struct.pack("<BBBbhhI", *place, 0, used) for *place, used in SATELLITES))

    def start(self, *command, **environment) -> subprocess.Popen:
        with open(self.folder / "problems", "a") as problems:
            program = subprocess.Popen([str(word) for word in command], stdout=subprocess.PIPE, stderr=problems, text=True, cwd=FOLDER.parents[1],
                                       env=os.environ | {"OPENBLAS_NUM_THREADS": "1"} | environment)
        self.addCleanup(program.communicate)
        self.addCleanup(program.kill)
        return program

    def radio(self, **environment) -> subprocess.Popen:
        return self.start(self.build / "usrp_source", "--channelizer", "--ring", self.folder / "ring", "--memory", self.folder / "memory", "--bytes", 1 << 26,
                          "--control", self.folder / "control", "--gps", self.folder / "radio.nmea", STAND_IN_CARRIER=f"{CARRIER} {LEVEL}",
                          STAND_IN_GPS=f"40 {self.folder / 'sent'}", STAND_IN_SATELLITES=str(self.folder / "sky"), **environment)

    def view(self) -> tuple:
        """The program, and its port"""
        program = self.start(sys.executable, "-u", "-m", "dsp_coproc_python.radio_view_1_0", "--listen", "127.0.0.1:0", "--memory", self.folder / "memory",
                             "--rings", self.folder / "ring", "--wide", self.folder / "ring", "--gps", self.folder / "radio.nmea",
                             "--control", self.folder / "control")
        found = re.search(r"http://127\.0\.0\.1:(\d+)/", program.stdout.readline())
        self.assertTrue(found, (self.folder / "problems").read_text())
        return program, int(found[1])

    def page(self, channel: int = 0) -> Page:
        page = Page(self.port, f"channel={channel}&bins=1024&rate=10")
        self.addCleanup(page.close)
        return page

    def set(self, code: int = 200, **wanted) -> str:
        """The error, if there is one"""
        with closing(http.client.HTTPConnection("127.0.0.1", self.port, timeout=PATIENCE)) as connection:
            connection.request("POST", "/set", json.dumps(wanted), {"Content-Type": "application/json"})
            answer = connection.getresponse()
            text = answer.read().decode()
            self.assertEqual(answer.status, code, text)
            return json.loads(text).get("error", "")

    def check(self, page: Page, center: float, level: float) -> None:
        """The first spectrum with this center, once the level is there, has the carrier where it belongs"""
        event = page.next("spectrum", true=lambda event: event["center"] == center and abs(levels(event).max() - level) < 1.5)
        found = center + (int(levels(event).argmax()) - event["bins"] / 2) * event["rate"] / event["bins"]
        self.assertLess(abs(found - CARRIER), 0.6 * event["rate"] / event["bins"])

    def test_all(self):
        view, self.port = self.view()
        page = self.page()
        self.assertIn("waiting for the program with the radio", page.next("radio")["problem"])
        radio = self.radio(STAND_IN_REFUSE="set_rx_freq 2 2")
        event = page.next("radio", true=lambda event: event["running"] and event["control"])
        self.assertEqual({name: event[name] for name in ("mode", "center", "rate", "gain", "bits", "bands", "problem")},
                         {"mode": "bands", "center": USUAL_CENTER, "rate": 61.44e6, "gain": 50, "bits": 8, "bands": list(USUAL_BANDS), "problem": None})
        self.check(page, USUAL_BANDS[0], LEVEL + FILTERS[0])
        event = page.next("gps", true=lambda event: event["position"] and event["satellites"] and event["oscillator"])
        self.assertEqual([(each["name"], each["cn0"], each["used"]) for each in event["satellites"]],
                         [("G05", 44, True), ("G07", None, False), ("R03", 38, True), ("E11", 47, True), ("C19", 33, False)])
        self.assertAlmostEqual(event["oscillator"], 0.7, places=3)

        with self.subTest("what does not work changes nothing"):
            self.assertIn("from 50 to 6000 MHz", self.set(400, center=7e9))
            self.assertIn("subchannel 1 can be from", self.set(400, bands=[None, 1500e6, None]))
            self.assertIn("set_rx_freq was refused", self.set(409, center=1600e6, gain=20))
            event = page.next("radio", true=lambda event: event["running"] and not event["changing"])
            self.assertEqual((event["center"], event["gain"], event["bands"]), (USUAL_CENTER, 50, list(USUAL_BANDS)))
            self.check(page, USUAL_BANDS[0], LEVEL + FILTERS[0])

        with self.subTest("the center, and the bands with it"):
            self.set(center=1585e6)
            self.check(page, USUAL_BANDS[0] + 2.5e6, LEVEL + FILTERS[0])
        for band, center in ((0, 1572.25e6), (1, 1578e6), (2, 1580e6)):
            with self.subTest(band=band):
                self.set(bands=[center if band == n else None for n in range(3)])
                self.check(self.page(band), center, LEVEL + FILTERS[band])
        with self.subTest("the gain, in the same rings"):
            seconds = page.next("radio", true=lambda event: event["running"] and event["bands"][2] == 1580e6)["seconds"]
            self.set(gain=40)
            self.check(page, 1572.25e6, LEVEL + FILTERS[0] - 10)
            self.assertGreater(page.next("radio", true=lambda event: event["gain"] == 40)["seconds"], seconds)
        with self.subTest("the wide stream, and back"):
            self.set(mode="wide", gain=50)
            self.assertEqual(len(page.next("radio", true=lambda event: event["running"] and event["mode"] == "wide")["channels"]), 1)
            self.check(page, 1585e6, LEVEL)
            self.set(mode="bands", center=USUAL_CENTER, bands=USUAL_BANDS)
            self.check(page, USUAL_BANDS[0], LEVEL + FILTERS[0])

        for number, text in ((signal.SIGKILL, "was killed"), (signal.SIGTERM, "has ended")):
            with self.subTest("the program with the radio is started again", number=number):
                radio.send_signal(number)
                output, _ = radio.communicate(timeout=PATIENCE)
                self.assertNotIn("too early", output)
                page.next("radio", true=lambda event, text=text: not event["running"] and text in (event["problem"] or ""))
                radio = self.radio()
                page.next("radio", true=lambda event: event["running"] and event["control"])
                self.check(page, USUAL_BANDS[0], LEVEL + FILTERS[0])
        view.send_signal(signal.SIGTERM)
        self.assertEqual(view.wait(PATIENCE), 0)
        view, self.port = self.view()   # While the radio runs
        self.check(self.page(), USUAL_BANDS[0], LEVEL + FILTERS[0])

    def test_status(self):
        """How warm the radio is and which version its FPGA has, over changes, another image, and while there is no radio"""
        def states(event: dict) -> list:
            return [event[name]["state"] for name in ("radio", "fpga", "version")]
        first, second = contents(self.folder / "first.mem"), contents(self.folder / "second.mem", "v7\nanother one\n")
        view, self.port = self.view()
        page = self.page()
        self.assertEqual(states(page.next("status")), ["away"] * 3)
        radio = self.radio(STAND_IN_SENSORS="38.5 47.25", STAND_IN_VERSION=f"{first};{second}", STAND_IN_REFUSE="set_rx_freq 3 3", STAND_IN_SLOW="read_version 5")
        event = page.next("status", true=lambda event: states(event) == ["known"] * 3)
        self.assertEqual((event["radio"]["temperature"]["now"], event["version"]["text"].split("\n")[0], event["version"]["changed"]),
                         (38.5, "v1.2.3-4-g89abcdef-dirty", True))
        self.assertAlmostEqual(event["fpga"]["temperature"]["now"], 47.25, delta=0.15)
        self.assertEqual([event["fpga"][name]["now"] for name in ("vccint", "vccaux", "vccbram")], [1.0, 1.8, 1.0])
        self.set(center=1585e6)
        self.assertIn("set_rx_freq was refused", self.set(409, center=1586e6))      # So the radio is opened again, and has another image then
        event = page.next("status", true=lambda event: (event["version"]["text"] or "").startswith("v7"))
        self.assertEqual((states(event)[2], event["version"]["changed"]), ("known", False))
        page.next("status", true=lambda event: states(event) == ["known"] * 3)
        for number, environment, expected in ((signal.SIGKILL, {"STAND_IN_SENSORS": "38.5"}, ["known", "none", "none"]),     # An image from before there was this
                                              (signal.SIGTERM, {}, ["none"] * 3),
                                              (signal.SIGTERM, {"STAND_IN_SENSORS": "38.5 47.25 ones", "STAND_IN_VERSION": first}, ["known", "waiting", "known"])):
            with self.subTest("the program with the radio is started again", expected=expected):
                radio.send_signal(number)
                output, _ = radio.communicate(timeout=PATIENCE)
                self.assertNotIn("too early", output)
                event = page.next("status", true=lambda event: states(event) == ["away"] * 3)
                self.assertEqual((event["fpga"]["temperature"]["highest"], event["version"]["text"]), (None, None))
                radio = self.radio(**environment)
                page.next("status", true=lambda event, expected=expected: states(event) == expected)


if __name__ == "__main__":
    unittest.main()
