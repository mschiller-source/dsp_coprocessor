# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The program for the USRP, the view in a web browser and the one that records, all as they are, one beside the other. The radio is the stand-in for UHD, which
receives a carrier: so whatever is tuned, the carrier has to be at its own frequency in the spectrum"""
import http.client
import json
import os
import re
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from typing import Callable, Optional

from dsp_coproc_python.gnss.test_track_file_1_0 import nmea, points
from dsp_coproc_python.radio_view_demo_1_0 import USUAL_BANDS, USUAL_CENTER
from dsp_coproc_python.test_radio_view_1_0 import Page, levels
from software.usrp_source.test_sensors_1_0 import contents

FOLDER = Path(__file__).resolve().parent
CARRIER, LEVEL = 1577.123e6, -40.0      # Hz, and dB of full scale in the wide stream with a gain of 50 dB
FILTERS = 6.0, 12.0, 6.0                # dB: so much stronger is a carrier in the bands
CONNECTORS = {"A-TXRX": 1572.5e6, "A-RX2": 1574.25e6, "B-RX2": 1577.123e6, "B-TXRX": 1579.75e6}    # Hz: a carrier for each, all of them in band 0
RING = 1 << 26                          # bytes, for the wide stream and for each band
PATIENCE = 60                           # seconds. Only a program that hangs needs them
# UBX-NAV-SAT: system, number, C/N0, elevation, azimuth, and 8 for those that are used
SATELLITES = (0, 5, 44, 41, 90, 8), (0, 7, 0, 3, 200, 0), (6, 3, 38, 20, 100, 8), (2, 11, 47, 80, 10, 8), (3, 19, 33, 30, 222, 0)


def strongest(event: dict) -> float:
    """Hz"""
    return event["center"] + (int(levels(event).argmax()) - event["bins"] / 2) * event["rate"] / event["bins"]


class Together(unittest.TestCase):
    def setUp(self):
        # A container has only 64 MB of shared memory if nobody asks for more. Then the rings are files on the disk: slower, but nothing here depends on that
        shared = "/dev/shm" if shutil.disk_usage("/dev/shm").free > 5 * RING else None
        for name, parent in (("build", None), ("folder", shared)):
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

    def radio(self, *options, **environment) -> subprocess.Popen:
        return self.start(self.build / "usrp_source", "--channelizer", "--ring", self.folder / "ring", "--memory", self.folder / "memory", "--bytes", RING,
                          "--control", self.folder / "control", "--gps", self.folder / "radio.nmea", *options, STAND_IN_GPS=f"40 {self.folder / 'sent'}",
                          STAND_IN_SATELLITES=str(self.folder / "sky"), **{"STAND_IN_CARRIER": f"{CARRIER} {LEVEL}"} | environment)

    def view(self, *options) -> tuple:
        """The program, and its port"""
        program = self.start(sys.executable, "-u", "-m", "dsp_coproc_python.radio_view_1_0", "--listen", "127.0.0.1:0", "--memory", self.folder / "memory",
                             "--rings", self.folder / "ring", "--wide", self.folder / "ring", "--gps", self.folder / "radio.nmea",
                             "--control", self.folder / "control", *options)
        found = re.search(r"http://127\.0\.0\.1:(\d+)/", program.stdout.readline())
        self.assertTrue(found, (self.folder / "problems").read_text())
        return program, int(found[1])

    def page(self, channel: int = 0) -> Page:
        page = Page(self.port, f"channel={channel}&bins=1024&rate=10", lambda: f"The programs say:\n{(self.folder / 'problems').read_text()[-3000:]}")
        self.addCleanup(page.close)
        return page

    def request(self, path: str, content: Optional[dict] = None, code: int = 200) -> dict:
        """content: for a POST"""
        with closing(http.client.HTTPConnection("127.0.0.1", self.port, timeout=PATIENCE)) as connection:
            if content is None:
                connection.request("GET", path)
            else:
                connection.request("POST", path, json.dumps(content), {"Content-Type": "application/json"})
            answer = connection.getresponse()
            text = answer.read().decode()
            self.assertEqual(answer.status, code, text)
            return json.loads(text)

    def set(self, code: int = 200, **wanted) -> str:
        """The error, if there is one"""
        return self.request("/set", wanted, code).get("error", "")

    def check(self, page: Page, center: float, level: float) -> None:
        """The first spectrum with this center, once the level is there, has the carrier where it belongs"""
        event = page.next("spectrum", true=lambda event: event["center"] == center and abs(levels(event).max() - level) < 1.5)
        self.assertLess(abs(strongest(event) - CARRIER), 0.6 * event["rate"] / event["bins"])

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
        # In one event: there is no other one before something changes, and a computer without a temperature of its own has nothing that does
        event = page.next("status", true=lambda event: (event["version"]["text"] or "").startswith("v7") and states(event) == ["known"] * 3)
        self.assertFalse(event["version"]["changed"])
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

    def test_correction(self):
        """Of the clock: chosen in the page, what the page gets to know about it, and what each recording says"""
        subprocess.run(["make", "-s", "-C", str(FOLDER.parent / "sample_ring"), f"BUILD={self.build}"], check=True)
        place = self.build / "recordings"
        place.mkdir()
        _, self.port = self.view("--records", f"Disk={place}", "--recorder", self.build / "record_samples")
        radio = self.radio(STAND_IN_CLOCK="-0.2 0.9")      # 0.9 s pass each time that it is asked how long the seconds of GPS were
        page = self.page()

        def correction(**expected) -> dict:
            """The first event with these values in it"""
            return page.next("radio", true=lambda event: event["running"] and not event["changing"] and event["correction"] and all(
                event["correction"][name] == value for name, value in expected.items()))["correction"]

        def recorded(expected: dict, meanwhile: Optional[Callable] = None) -> None:
            """A new recording says this. meanwhile: this ends it"""
            folder = self.request("/record", {"place": "Disk", "channels": [0]})["folder"]
            page.next("recording", true=lambda event: event["running"] and event["seconds"] > 0)
            (meanwhile or (lambda: self.request("/record", {"stop": True})))()
            page.next("recording", true=lambda event: not event["running"])
            newest = self.request("/recordings")["recordings"][0]
            written = json.loads((place / folder / "recording.json").read_text())["clock_correction"]
            self.assertEqual((newest["folder"], newest["clock_correction"]), (folder, written))
            self.assertEqual({name: value if name == "mode" else round(value, 2) for name, value in written.items()}, expected)

        measured = {"ppm_first": -0.2, "ppm_last": -0.2}
        self.assertEqual({name: value for name, value in correction(there=True).items() if not name.startswith("known")},
                         {"mode": "off", "there": True, "ppm": None, "gear": None, "seconds": None, "most": 50})
        self.assertIn("choose gps or fixed too", self.set(400, ppm=-0.7))
        self.set(correct="gps")
        now = correction(mode="gps", gear="slow")       # after the fast one, or at once if GPS has measured it already
        self.assertAlmostEqual(now["ppm"], -0.2, delta=0.002)
        self.assertGreaterEqual(now["seconds"], 30)
        self.check(page, USUAL_BANDS[0], LEVEL + FILTERS[0])
        recorded({"mode": "gps", **measured})
        self.set(correct="fixed")
        self.assertAlmostEqual(correction(mode="fixed", gear="fixed")["ppm"], -0.2, delta=0.002)
        recorded({"mode": "fixed", **measured}, lambda: self.set(correct="off"))
        self.assertAlmostEqual(correction(mode="off", ppm=None)["known_ppm"], -0.2, delta=0.002)
        recorded({"mode": "off"})
        self.set(correct="gps", mode="wide")
        correction(mode="gps")
        with self.subTest("nothing corrects the wide stream"):
            folder = self.request("/record", {"place": "Disk", "channels": ["wide"], "seconds": 0.5})["folder"]
            page.next("recording", true=lambda event: not event["running"])
            self.assertEqual(json.loads((place / folder / "recording.json").read_text())["clock_correction"], {"mode": "off"})
        self.set(mode="bands")
        self.assertEqual(correction(mode="gps", there=True)["gear"], "slow")     # What is known already does not have to be found again

        def another(**environment) -> subprocess.Popen:
            radio.terminate()
            radio.communicate(timeout=PATIENCE)
            return self.radio(**environment)

        with self.subTest("GPS is chosen, but there are no pulses"):
            radio = another(STAND_IN_CLOCK="-0.2 0 0 lost 0")
            correction(mode="off", there=True, known_ppm=None)
            self.set(correct="gps")
            self.assertEqual(correction(mode="gps", gear="fast")["ppm"], 0)
            recorded({"mode": "gps", "ppm_first": 0, "ppm_last": 0, "settled": False})
        with self.subTest("an FPGA that cannot do it"):
            another(STAND_IN_FPGA="uncorrected")
            self.assertEqual(correction(there=False)["mode"], "off")
            self.assertIn("has no correction of the clock", self.set(409, correct="gps"))
            self.check(page, USUAL_BANDS[0], LEVEL + FILTERS[0])
            recorded({"mode": "off"})

    def test_power_saving(self):
        """In the FPGA: chosen in the page, and what a recording says that this ends"""
        subprocess.run(["make", "-s", "-C", str(FOLDER.parent / "sample_ring"), f"BUILD={self.build}"], check=True)
        place = self.build / "recordings with power saving"
        place.mkdir()
        _, self.port = self.view("--records", f"Disk={place}", "--recorder", self.build / "record_samples")
        radio = self.radio()
        page = self.page()

        def power_saving(**expected) -> None:
            page.next("radio", true=lambda event: event["running"] and not event["changing"] and event["power_saving"] == expected)

        power_saving(on=False, there=True)
        for before in (False, True):
            self.request("/record", {"place": "Disk", "channels": [0]})
            page.next("recording", true=lambda event: event["running"] and event["seconds"] > 0)
            self.set(power_saving=not before)
            page.next("recording", true=lambda event: not event["running"])
            self.assertIs(self.request("/recordings")["recordings"][0]["power_saving"], before)
            power_saving(on=not before, there=True)
            self.check(page, USUAL_BANDS[0], LEVEL + FILTERS[0])
        self.set(mode="wide")
        power_saving(on=False, there=True)
        self.set(power_saving=True)
        power_saving(on=True, there=True)
        radio.terminate()
        radio.communicate(timeout=PATIENCE)
        self.radio(STAND_IN_FPGA="first")
        power_saving(on=False, there=False)
        self.assertIn("has no power saving", self.set(409, power_saving=True))
        self.set(power_saving=False)

    def test_connector(self):
        """Each has a carrier of its own. Chosen in the page, and what the page and a recording that this ends say about it"""
        subprocess.run(["make", "-s", "-C", str(FOLDER.parent / "sample_ring"), f"BUILD={self.build}"], check=True)
        place = self.build / "recordings of all connectors"
        place.mkdir()
        _, self.port = self.view("--records", f"Disk={place}", "--recorder", self.build / "record_samples")
        environment = {"STAND_IN_CARRIER": ",".join(f"{frequency} {LEVEL} {name}" for name, frequency in CONNECTORS.items())}
        radio = self.radio("--connected", "A-RX2=GNSS:40", "--connected", "B-TXRX=2.4_GHz", **environment)
        page, recorder = self.page(), self.page()       # The second one is for what the first one leaves out while it waits for spectra
        about = {"all": list(CONNECTORS), "bands_on_b": True, "connected": {"A-RX2": {"name": "GNSS", "gain": 40}, "B-TXRX": {"name": "2.4_GHz", "gain": None}}}
        antennas = {"A-RX2": "GNSS", "B-TXRX": "2.4_GHz"}

        def look(connector: str, mode: str = "bands") -> None:
            """Every spectrum has the carrier of the connector that it names, also the last ones before the change and the first ones after it"""
            center, level, count = (USUAL_BANDS[0], LEVEL + FILTERS[0], 0) if mode == "bands" else (USUAL_CENTER, LEVEL, 0)
            end = time.monotonic() + PATIENCE
            while count < 3:
                self.assertLess(time.monotonic(), end, f"nothing from {connector}")
                event = page.next("spectrum")
                self.assertLess(abs(strongest(event) - CONNECTORS[event["connector"]]), 0.6 * event["rate"] / event["bins"])
                if (event["connector"], event["center"]) == (connector, center):
                    self.assertAlmostEqual(levels(event).max(), level, delta=1.5)
                    count += 1

        def is_there(connector: str, **expected) -> None:
            page.next("radio", true=lambda event: event["running"] and not event["changing"] and event["connector"] == about | {"now": connector} | expected)

        now = "A-RX2"
        is_there(now)
        for connector in ("B-TXRX", "A-TXRX", "B-RX2", "A-RX2"):
            with self.subTest(before=now, connector=connector):
                folder = self.request("/record", {"place": "Disk", "channels": [0]})["folder"]
                recorder.next("recording", true=lambda event: event["running"] and event["seconds"] > 0)
                self.set(connector=connector)
                look(connector)
                is_there(connector)
                recorder.next("recording", true=lambda event: not event["running"])
                newest = self.request("/recordings")["recordings"][0]
                self.assertEqual([newest[name] for name in ("folder", "connector", "antenna")], [folder, now, antennas.get(now)])
                now = connector
        for connector in ("A-TXRX", "B-TXRX"):          # B-RX2 below, and A-RX2 is what the other tests have
            with self.subTest(connector=connector, mode="wide"):
                self.set(connector=connector, mode="wide")
                look(connector, "wide")
                is_there(connector)
        radio.terminate()
        self.assertNotIn("too early", radio.communicate(timeout=PATIENCE)[0])
        with self.subTest("an FPGA that makes the bands only from RF A"):
            self.radio(STAND_IN_FPGA="only_a", **environment)
            is_there("A-RX2", bands_on_b=False, connected={})
            self.assertIn("makes the bands only from RF A", self.set(409, connector="B-RX2"))
            self.set(connector="B-RX2", mode="wide")
            look("B-RX2", "wide")
            is_there("B-RX2", bands_on_b=False, connected={})
            self.assertIn("makes the bands only from RF A", self.set(409, mode="bands"))
            self.set(connector="A-TXRX", mode="bands")
            look("A-TXRX")


if __name__ == "__main__":
    unittest.main()
