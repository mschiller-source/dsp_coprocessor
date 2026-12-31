# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Recordings of the view of the radio: what is on the disk, what a browser gets of it and what it does not get, and the program that records"""
import argparse
import contextlib
import ctypes
import datetime
import http.client
import json
import math
import os
import platform
import re
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Optional
from unittest import mock

import numpy as np

from dsp_coproc_python import analysis_1_0 as analysis
from dsp_coproc_python import recordings_1_0 as recordings
from dsp_coproc_python.c_library_1_0 import SOFTWARE
from dsp_coproc_python.gnss.recorded_rings_1_0 import RecordedRings
from dsp_coproc_python.radio_view_1_0 import Server, View, read_arguments
from dsp_coproc_python.recordings_1_0 import Download, Job, Place, Recording, Recordings, Traffic, megahertz, part_of
from dsp_coproc_python.sample_ring_1_0 import FAILED
from dsp_coproc_python.test_radio_status_1_0 import Talker
from dsp_coproc_python.test_radio_view_1_0 import LONG, Page, Served, until
from dsp_coproc_python.test_radio_view_1_0 import Radio as Carrier
from dsp_coproc_python.test_record_samples_1_0 import RATES, Radio, build, samples

OLD = time.time() - 9999                     # when the recordings that are made here were written
KEEP = recordings.KEEP
GPS_FILE = "2026-12-29_122807Z_1575.420MHz_15.36MSPS.sc8"


def entry(n: int = 0, count: int = 1000, form: str = "sc8", rate: float = 15.36e6, center: float = 1575.42e6, **others) -> dict:
    """Of a file in recording.json"""
    return {"name": f"samples-{n}.{form}", "format": form, "rate": rate, "center": center, "bits": 8, "begin": 1.5, "samples": count, "lost_by_radio": [],
            "unlisted_gaps_of_radio": 0, "lost_by_recorder": []} | others


def described(*files, **others) -> dict:
    return {"program": "record_samples", "version": 1, "state": "complete", "reason": "the time is over", "seconds": 1.0, "utc": "2026-12-29T12:28:07.912Z",
            "utc_remark": "", "files": list(files)} | others


def make(folder: Path, *files, written: float = OLD, **others) -> list:
    """A recording as record_samples leaves it. Returns what is in its files"""
    folder.mkdir()
    random, contents = np.random.default_rng(len(files)), []
    for each in files:
        contents.append(random.bytes(each["samples"] * (2 if each["format"] == "sc8" else 4)))
        (folder / each["name"]).write_bytes(contents[-1])
    (folder / "recording.json").write_text(json.dumps(described(*files, **others)))
    os.utime(folder / "recording.json", (written, written))
    return contents


def times(**others) -> SimpleNamespace:
    """In the place of the module `time`, with other functions for some of its own"""
    return SimpleNamespace(**vars(time) | others)


class Words(unittest.TestCase):
    def test_names(self):
        for center, text in ((1575.42e6, "1575.420"), (1601.71875e6, "1601.71875"), (100e6, "100.000"), (1561.0985e6, "1561.0985"), (1575420001, "1575.420001"),
                             (1575420000.0000002, "1575.420"), (0, "0.000"), (70e6, "70.000")):
            self.assertEqual(megahertz(center), text)
        files = entry(), entry(1, rate=5.12e6, center=1561.098e6), entry(2, form="sc16"), entry(3), entry(4, rate=56e6)
        found = Recording(json.dumps(described(*files)).encode())
        self.assertEqual([file.download for file in found.files],
                         [GPS_FILE, "2026-12-29_122807Z_1561.098MHz_5.12MSPS.sc8", GPS_FILE.replace(".sc8", "_2.sc8"), GPS_FILE.replace(".sc8", "_3.sc8"),
                          "2026-12-29_122807Z_1575.420MHz_56MSPS.sc8"])
        self.assertEqual(found.description, "2026-12-29_122807Z_recording.json")

    def test_correction_of_the_clock(self):
        """In the description, also in the beginning of one that is too long to be read"""
        gps = {"mode": "gps", "ppm_first": 0, "ppm_last": -0.7312}
        early = gps | {"settled": False}
        for clock, expected in ((gps, gps), (early, early), (gps | {"settled": True}, gps), ({"mode": "off"}, {"mode": "off"}),
                                ({"mode": "off", "ppm_first": 5}, {"mode": "off"}), (None, None)):
            content = described(clock_correction=clock) | {"files": [entry()]}
            content["files"] = content.pop("files")         # record_samples has them last
            for large in (False, True):
                with self.subTest(clock=clock, large=large):
                    self.assertEqual(Recording(json.dumps(content).encode(), large).clock_correction, expected)
        self.assertIsNone(Recording(json.dumps(described(entry())).encode()).clock_correction)
        for wrong in ({}, [], "gps", 5, {"mode": "on"}, {"mode": None}, {"mode": ["gps"]}, {"mode": "gps"}, gps | {"ppm_last": None}, gps | {"ppm_first": "0"},
                      gps | {"ppm_first": True}, gps | {"ppm_last": 1001}, gps | {"settled": None}, gps | {"settled": 0}, {"ppm_first": 0, "ppm_last": 0}):
            with self.subTest(wrong=wrong), self.assertRaises(ValueError):
                Recording(json.dumps(described(entry(), clock_correction=wrong)).encode())

    def test_power_saving(self):
        """The same, in the FPGA"""
        for value in (True, False, None):
            for large in (False, True):
                content = described(power_saving=value) | {"files": [entry()]}
                content["files"] = content.pop("files")
                with self.subTest(value=value, large=large):
                    self.assertIs(Recording(json.dumps(content).encode(), large).power_saving, value)
        self.assertIsNone(Recording(json.dumps(described(entry())).encode()).power_saving)
        for wrong in (0, 1, 1.0, "true", "", [], {}):
            with self.subTest(wrong=wrong), self.assertRaises(ValueError):
                Recording(json.dumps(described(entry(), power_saving=wrong)).encode())

    def test_connector(self):
        """With the name of the antenna there, and in the names for a browser. A word that this program does not know is as if nobody had said it"""
        unknown = ("C-RX2", "", "a-rx2", "A-RX2 ", "RX2", 2, None, True, ["A-RX2"], {}, 1.5)
        for connector, antenna, expected in (("A-TXRX", None, None), ("A-RX2", "GNSS", "GNSS"), ("B-RX2", "900_MHz", "900_MHz"), ("B-TXRX", "2.4-5.x", "2.4-5.x"),
                                             ("A-RX2", "files", "files"), *(("B-RX2", wrong, None) for wrong in ("", "x" * 21, "a b", "<b>", "\u00fc", "x\n", 5, True, [], {})),
                                             *((word, "GNSS", None) for word in unknown)):
            for large in (False, True):
                content = described(connector=connector, antenna=antenna) | {"files": [entry()]}
                content["files"] = content.pop("files")
                with self.subTest(connector=connector, antenna=antenna, large=large):
                    found = Recording(json.dumps(content).encode(), large)
                    self.assertEqual((found.connector, found.antenna), (None if connector in unknown else connector, expected))
                    self.assertEqual([file.download for file in found.files],
                                     [] if large else [GPS_FILE if connector in unknown else GPS_FILE.replace(".sc8", f"_{connector}.sc8")])
        found = Recording(json.dumps(described(entry())).encode())
        self.assertEqual((found.connector, found.antenna), (None, None))
        found = Recording(json.dumps(described(entry(), entry(1, rate=5.12e6), entry(2), entry(3), connector="B-RX2")).encode())
        self.assertEqual([file.download.partition("MHz_")[2] for file in found.files],
                         ["15.36MSPS_B-RX2.sc8", "5.12MSPS_B-RX2.sc8", "15.36MSPS_B-RX2_2.sc8", "15.36MSPS_B-RX2_3.sc8"])
        self.assertEqual(found.description, "2026-12-29_122807Z_recording.json")

    def test_ranges(self):
        for text, part in ((None, None), ("", None), ("bytes=0-0", (0, 1)), ("bytes=0-", (0, 100)), ("bytes=10-19", (10, 10)), ("bytes=99-", (99, 1)),
                           ("bytes=-1", (99, 1)), ("bytes=-500", (0, 100)), ("bytes=90-500", (90, 10)), (" Bytes = 1 - 2 ", (1, 2)),
                           ("bytes=0-1,5-6", None), ("bytes=5-4", None), ("bytes=-", None), ("bytes=a-b", None), ("lines=1-2", None), ("bytes=--1", None),
                           ("bytes=\u0661-", None), ("bytes=" + "9" * 21 + "-", None)):
            with self.subTest(text=text):
                self.assertEqual(part_of(text, 100), part)
        for text, length in (("bytes=100-", 100), ("bytes=100-200", 100), ("bytes=-0", 100), ("bytes=0-", 0), ("bytes=-5", 0)):
            with self.subTest(text=text, length=length), self.assertRaises(ValueError):
                part_of(text, length)

    def test_places(self):
        for text, expected in (("SD card=/recordings,33", ("SD card", "/recordings", 33)), ("NAS=/mnt/nas/a,b", ("NAS", "/mnt/nas/a,b", None)),
                               ("A=/x=y,1.5", ("A", "/x=y", 1.5)), ("A=/x/../y,", ("A", "/y,", None)), ("Gr\u00fcn=/x,.5", ("Gr\u00fcn", "/x", 0.5))):
            place = Place.of(text)
            self.assertEqual((place.name, place.path, place.rate), expected)
        for text in ("", "=", "A=", "=/x", "/x", "A=,33", "a/b=/x", ".a=/x", "a =/x", "A=/x,0", "x" * 41 + "=/x", "a\nb=/x"):
            with self.subTest(text=text), self.assertRaises(argparse.ArgumentTypeError):
                Place.of(text)

    def test_whose_turn_it_is(self):
        """Without a recording always. With one, the first of them, as fast as it may be. The seconds are made up"""
        now = 1000.0

        def sleep(seconds: float) -> None:
            nonlocal now
            now += seconds

        patch = mock.patch.object(recordings, "time", times(monotonic=lambda: now))
        patch.start()
        self.addCleanup(patch.stop)
        nas, card = Place("NAS", "/x", 40.0), Place("SD card", "/y", 33.0)
        job, traffic = Job(card, "F", [0], None, 30.72, []), Traffic(4.0)
        first, second = (Download(nas, None, b"", False, "", 0, "", "") for _ in range(2))
        traffic.join(first)
        traffic.join(second)
        self.assertEqual([traffic.turn(each, None, False) for each in (first, second)], [(recordings.PIECE, 0)] * 2)
        self.assertEqual(traffic.turn(first, job, False)[0], 0)                 # The recording has not said yet how it goes
        line = "1 s: up to {} s behind, and the rings and the buffer hold 4.4 s; lost by the radio {:.4f} s in {} gaps, by the recorder {:.4f} s"

        def sent(each: Download, place: Place, seconds: float = 0.4, job: Optional[Job] = job, others: bool = False) -> float:
            """MB a second"""
            begin, count, each.place = now, 0, place
            while now < begin + seconds:
                size, pause = traffic.turn(each, job, others)
                self.assertTrue(size or 0 < pause <= recordings.ASK)
                count += size
                sleep(0.0002 if size else min(pause, 0.02))
            return count / seconds / 1e6

        job.take(line.format(0.02, 0, 0, 0))
        self.assertAlmostEqual(sent(first, nas), 4, delta=0.8)
        self.assertAlmostEqual(sent(first, card), 33 - 30.72, delta=0.8)        # What the recording leaves
        self.assertEqual(sent(second, nas, 0.1), 0)
        nas.others = 38.0                                                       # by hand
        self.assertAlmostEqual(sent(first, nas, job=None, others=True), 2, delta=0.6)
        self.assertAlmostEqual(sent(first, card, job=None, others=True), 4, delta=0.8)
        nas.others = 0.0
        with mock.patch.object(recordings, "MISSING", 0.2):                     # The first one waits for something else than its turn
            sleep(0.25)
            self.assertAlmostEqual(sent(second, nas), 4, delta=0.8)
            sent(first, nas, 0.1)
            self.assertEqual(sent(second, nas, 0.1), 0)
        with mock.patch.object(recordings, "PAUSE", 0.2):
            for trouble in ((0.31, 0, 0, 0), (0.02, 0.001, 1, 0), (0.02, 0.002, 1, 0), (0.02, 0.002, 1, 0.5)):
                with self.subTest(trouble=trouble):
                    job.take(line.format(*trouble))
                    self.assertEqual(sent(first, nas, 0.1), 0)
                    job.take(line.format(0.3, *trouble[1:]))                    # What was lost before does not count again
                    sleep(0.15)
                    self.assertGreater(sent(first, nas, 0.1), 0)
        traffic.rate = 0.0
        self.assertEqual(sent(first, nas, 0.1), 0)

    def test_what_the_program_says(self):
        """No path of this computer gets to a browser"""
        place = Place("NAS", "/mnt/nas/x", None)
        for lines, code, expected in (
                (["record_samples: cannot make /mnt/nas/x/F/samples-0.sc8: No space left on device"], 1,
                 ("failed", "cannot make NAS/F/samples-0.sc8: No space left on device")),
                (["setpriv: failed to execute /home/somebody/record_samples: No such file"], 127, ("failed", "failed to execute a file: No such file")),
                (["1 s: up to 0.01 s behind, and the rings and the buffer hold 0.5 s; lost by the radio 0.0100 s in 2 gaps, by the recorder 0.0000 s",
                  "complete: the time is over", "1.200 s in /mnt/nas/x/F; lost by the radio 0.0100 s in 2 gaps, by the recorder 0.5000 s",
                  "record_samples: 0.500 s OF SAMPLES ARE MISSING, because /mnt/nas/x/F did not take them as fast as they came"], 3,
                 ("complete", "the time is over")),
                (["1.200 s in /mnt/nas/x/F; lost by the radio 0.0000 s in 0 gaps, by the recorder 0.0000 s",
                  "record_samples: stopped early: cannot write samples-1.sc8: No space left on device"], 1,
                 ("stopped", "cannot write samples-1.sc8: No space left on device")),
                ([], -9, ("failed", "its program was ended by the signal 9"))):
            with self.subTest(lines=lines):
                job = Job(place, "F", [0], 1.0, 30.72, [])
                for line in lines:
                    job.take(line + "\n")
                job.finish(code)
                self.assertEqual((job.result["state"], job.result["reason"]), expected)
                self.assertNotIn("/mnt", json.dumps(job.result))


    def test_what_it_says_about_the_clock(self):
        line = "1 s: up to 0.01 s behind, and the rings and the buffer hold 0.5 s; lost by the radio 0.0100 s in 2 gaps, by the recorder 0.0000 s"
        end = "1.200 s in /x/F; clock correction off, 5 to 5 ppm; lost by the radio 0.0100 s in 2 gaps, by the recorder 0.5000 s"
        for text, expected in (("", None), ("; clock correction off", {"mode": "off"}),
                               ("; clock correction fixed, -0.73 to -0.73 ppm", {"mode": "fixed", "ppm_first": -0.73, "ppm_last": -0.73}),
                               ("; clock correction gps, 0 to 1.2e-05 ppm", {"mode": "gps", "ppm_first": 0, "ppm_last": 1.2e-5}),
                               ("; clock correction gps, 0 to -0.188 ppm, not settled", {"mode": "gps", "ppm_first": 0, "ppm_last": -0.188, "settled": False})):
            with self.subTest(text=text):
                job = Job(Place("NAS", "/x", None), "F", [0], 1.0, 30.72, [])
                self.assertIsNone(job.describe()["clock_correction"])
                job.take(line + text + "\n")
                self.assertEqual((job.describe()["clock_correction"], job.describe()["gaps"]), (expected, 2))
                job.take(end + text + "\n")
                job.finish(0)
                self.assertEqual((job.result["clock_correction"], job.result["seconds"], job.result["state"]), (expected, 1.2, "complete"))


class Program(Served):
    """With record_samples"""
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.recorder, cls.disk_with_problems = build(folder.name)

    def setUp(self):
        super().setUp()
        disk = tempfile.TemporaryDirectory()
        self.addCleanup(disk.cleanup)
        self.disk = Path(disk.name).resolve()
        self.places = {name: self.disk / name for name in ("NAS", "SD card")}
        for path in self.places.values():
            path.mkdir()
        self.nas = self.places["NAS"]
        # What the computer with the tests has room for does not matter. And while other programs need all of it, the threads that give way would get nothing, so here
        # they have the usual priority. Two tests look at the right one: test_priority_of_downloads(), and test_priority() of the analyses
        self.give_way = recordings.give_way
        for patch in (mock.patch.object(recordings, "KEEP", 1), mock.patch.object(recordings, "give_way"), mock.patch.object(analysis, "give_way")):
            patch.start()
            self.addCleanup(patch.stop)

    def words(self, *options, rate: str = "") -> list:
        """Of the command"""
        return ["--listen", "127.0.0.1:0", "--memory", self.memory, "--rings", f"{self.folder}/ring", "--wide", f"{self.folder}/wide",
                "--recorder", self.recorder, "--recorder-buffer", "8", *(word for name, path in self.places.items() for word in ("--records", f"{name}={path}{rate}")), *options]

    def serve(self, *options, rate: str = "") -> View:
        arguments = read_arguments(self.words(*options, rate=rate))
        self.view = View(arguments, Recordings.of(arguments))
        self.addCleanup(self.view.end)
        self.server = Server(arguments.address, arguments.port, self.view, arguments.name)
        self.addCleanup(self.server.server_close)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.addCleanup(self.server.shutdown)
        return self.view

    def ask(self, method: str, path: str, *arguments, **headers) -> tuple:
        """The last byte is here a little before the download is over there, and a few of them would be too many. So this waits until there are no more than before"""
        loading = getattr(self.view.recordings, "loading", {}) if hasattr(self, "view") else {}
        before = sum(loading.values())
        answer = super().ask(method, path, *arguments, **headers)
        until(lambda: sum(loading.values()) <= before)
        return answer

    @contextlib.contextmanager
    def turns(self):
        """A list of all that Traffic.turn() lets the downloads send meanwhile: (bytes, least, most), and between these two is the speed for that, in MB/s. How long a
        download really takes also depends on what else the computer has to do, but this does not"""
        found, turn = [], Traffic.turn

        def look(traffic: Traffic, *arguments) -> tuple:
            next_before, begin = traffic.next, time.monotonic()
            size, pause = turn(traffic, *arguments)
            if size == recordings.PIECE:                    # All that it wants
                found.append((size, math.inf, math.inf))
            elif size:
                # That is when the next one may be sent. It counts from the last time on, but not from more than 0.05 s ago
                least, most = (size / 1e6 / max(traffic.next - max(next_before, at - 0.05), 1e-9) for at in (begin, time.monotonic()))
                found.append((size, least, most))
            return size, pause

        with mock.patch.object(Traffic, "turn", look):
            yield found

    def check_turns(self, found: list, speed: float, count: int = 1) -> None:
        """All of them had this speed, and there were so many at least"""
        self.assertGreaterEqual(len(found), count)
        for _, least, most in found:
            self.assertTrue(least <= speed * 1.000001 and speed <= most * 1.000001, (least, speed, most))

    def list(self) -> dict:
        code, headers, body = self.ask("GET", "/recordings")
        self.assertEqual((code, headers["Content-Type"]), (200, "application/json"))
        self.assertNotIn(str(self.disk), body.decode())
        self.assertNotIn(str(self.folder), body.decode())
        return json.loads(body)

    def record(self, wanted, code: int = 200, **headers) -> dict:
        found, _, body = self.ask("POST", "/record", json.dumps(wanted).encode(), **{"Content-Type": "application/json", **headers})
        self.assertEqual(found, code, body)
        self.assertNotIn(str(self.disk), body.decode())
        return json.loads(body)

    def page(self, *arguments) -> Page:
        page = Page(self.port, *arguments or ("channel=0&bins=256&rate=1",))
        self.addCleanup(page.close)
        return page

    def begin(self, url: str) -> socket.socket:
        """Somebody who takes only the beginning"""
        connection = socket.create_connection(("127.0.0.1", self.port), LONG)
        self.addCleanup(connection.close)
        connection.sendall(f"GET {url} HTTP/1.1\r\nHost: localhost\r\n\r\n".encode())
        self.assertIn(b" 200 ", connection.recv(100))
        return connection


class Files(Program):
    """Without a radio: what is in the places, and who gets it"""

    def test_list(self):
        self.serve()
        self.assertEqual(self.list(), {"recordings": [], "away": []})
        make(self.nas / "one", entry(lost_by_radio=[[5, 1536], [9999, 1536]], unlisted_gaps_of_radio=3, lost_by_recorder=[[1, 15360]]),
             entry(1, 500, "sc16", 5.12e6, 1561.098e6), seconds=1.23456, utc_remark="The clock of the computer. A time server had set it",
             clock_correction={"mode": "gps", "ppm_first": -0.7309, "ppm_last": -0.7312}, power_saving=True)
        make(self.places["SD card"] / "Fenster \u00fc%2F?#", entry(rate=61.44e6), utc="2026-12-29T12:28:08.000Z", state="stopped", reason="stopped by a signal",
             connector="B-RX2", antenna="900_MHz")
        make(self.nas / "third", entry(rate=2e6), utc="2020-01-01T00:00:00.000Z", state="running", connector="C-RX2",
             utc_remark="The clock of the computer. No time server had set it, so nobody knows how wrong it was")
        first, second, third = self.list()["recordings"]
        self.assertEqual(second, {
            "place": "NAS", "folder": "one", "url": "/recordings/NAS/one", "utc": "2026-12-29T12:28:07.912Z", "clock_set": True,
            "seconds": 1.235, "state": "complete",
            "reason": "the time is over", "problem": None, "lost_by_radio": 0.0002, "gaps": 5, "lost_by_recorder": 0.001,
            "clock_correction": {"mode": "gps", "ppm_first": -0.7309, "ppm_last": -0.7312}, "power_saving": True,
            "connector": None, "antenna": None, "bytes": 3000, "files": [
                {"channel": 0, "center": 1575.42e6, "rate": 15.36e6, "bytes": 2000, "name": GPS_FILE, "url": "/recordings/NAS/one/samples-0.sc8"},
                {"channel": 1, "center": 1561.098e6, "rate": 5.12e6, "bytes": 1000, "name": "2026-12-29_122807Z_1561.098MHz_5.12MSPS.sc8",
                 "url": "/recordings/NAS/one/samples-1.sc16"}],
            "description": {"name": "2026-12-29_122807Z_recording.json", "url": "/recordings/NAS/one/recording.json"}})
        self.assertEqual((first["place"], first["folder"], first["url"], first["state"], first["reason"], first["files"][0]["channel"]),
                         ("SD card", "Fenster \u00fc%2F?#", "/recordings/SD%20card/Fenster%20%C3%BC%252F%3F%23", "stopped",
                          "it was stopped, or the view of the radio has ended", "wide"))
        self.assertEqual((third["state"], third["files"][0]["channel"], third["clock_set"]), ("interrupted", None, False))
        self.assertEqual((first["clock_correction"], third["clock_correction"], third["power_saving"]), (None, None, None))     # Nobody knows
        self.assertEqual((first["connector"], first["antenna"], first["files"][0]["name"]), ("B-RX2", "900_MHz", "2026-12-29_122808Z_1575.420MHz_61.44MSPS_B-RX2.sc8"))
        self.assertEqual((third["connector"], third["antenna"]), (None, None))      # A word that nobody knows does not hide it
        self.assertIn("the power went off", third["reason"])
        for each in (first, second, third):     # All addresses lead somewhere
            for file in (*each["files"], each["description"]):
                code, headers, _ = self.ask("GET", file["url"])
                self.assertEqual((code, headers["Content-Disposition"]), (200, f'attachment; filename="{file["name"]}"'))

    def test_foreign_and_damaged_folders(self):
        """They are not in the list, and nothing of them can be had. The good one is still there"""
        self.serve()
        make(self.nas / "good", entry())
        outside = self.disk / "outside"
        make(outside, entry())
        (self.nas / "empty").mkdir()
        (self.nas / "a file").write_text("x")
        make(self.nas / ".hidden", entry())
        make(self.nas / "new\nline", entry())
        make(self.nas / "deeper", entry())
        (self.nas / "deeper").rename(self.nas / "empty" / "deeper")
        os.mkdir(os.fsencode(self.nas) + b"/\xff")
        (self.nas / "link").symlink_to(outside)
        for name in ("json is a link", "json is a pipe", "json is a folder"):
            make(self.nas / name, entry())
            (self.nas / name / "recording.json").unlink()
        (self.nas / "json is a link" / "recording.json").symlink_to(outside / "recording.json")
        os.mkfifo(self.nas / "json is a pipe" / "recording.json")
        (self.nas / "json is a folder" / "recording.json").mkdir()
        wrong = {"no json": "{", "nothing": "", "a list": "[]", "deep": "[" * 100000, "no text": b"\xff\xfe\x00", "numbers": '{"seconds": NaN}'}
        good = described(entry())
        for name, change in (("program", "other"), ("version", 2), ("state", "good"), ("state", None), ("seconds", -1), ("seconds", "1"), ("seconds", True),
                             ("utc", "2026-13-29T12:28:07.912Z"), ("utc", "today"), ("utc", 5), ("files", []), ("files", {}), ("files", [1]), ("reason", None),
                             ("clock_correction", {"mode": "gps"}), ("files", [entry()] * 17)):
            wrong[f"{name} {str(change)[:9]}".replace("/", "")] = json.dumps(good | {name: change})
        for number, change in enumerate((
                {"name": "../outside/samples-0.sc8"}, {"name": "/etc/passwd"}, {"name": "samples-1.sc8"}, {"name": "samples-0.sc16"},
                {"name": "recording.json"}, {"format": "u8"}, {"rate": 0}, {"rate": float("nan")}, {"rate": 1e99}, {"center": float("inf")}, {"center": None},
                {"samples": -1}, {"samples": 1.5}, {"samples": True}, {"samples": 1 << 70}, {"lost_by_radio": 5}, {"lost_by_radio": [[1]]},
                {"lost_by_recorder": [[1, -2]]}, {"unlisted_gaps_of_radio": "x"}, {"lost_by_radio": [["x", 5]]}, {"lost_by_radio": [[None, 5]]},
                {"lost_by_radio": [[5.5, 5]]}, {"lost_by_recorder": [[-5, 100]]}, {"lost_by_recorder": [[10 ** 30, 5]]})):
            wrong[f"entry {number}"] = json.dumps(good | {"files": [entry() | change]})
        for name in good:
            if name != "utc_remark":
                wrong[f"without {name}"] = json.dumps({key: value for key, value in good.items() if key != name})
        for name, text in wrong.items():
            make(self.nas / name, entry())
            (self.nas / name / "recording.json").write_bytes(text if isinstance(text, bytes) else text.encode())
        found = self.list()
        self.assertEqual(([each["folder"] for each in found["recordings"]], found["away"]), (["good"], []))
        for name in (*wrong, "link", "json is a link", "json is a pipe", "json is a folder", "empty", ".hidden", "new\nline", "a file"):
            with self.subTest(name=name):
                url = "/recordings/NAS/" + recordings.quote(name)
                for file in ("samples-0.sc8", "recording.json"):
                    self.assertEqual(self.ask("GET", f"{url}/{file}")[0], 404)
                self.assertEqual(self.ask("DELETE", url)[0], 404)
        self.assertEqual(len(list(self.nas.iterdir())), len(wrong) + 10)
        self.assertEqual(sorted(path.name for path in outside.iterdir()), ["recording.json", "samples-0.sc8"])

    def test_files_that_are_missing(self):
        """The others can be had, and the recording can be deleted"""
        self.serve()
        make(self.nas / "one", *(entry(n, center=1e9 + n) for n in range(5)))
        (self.nas / "one" / "samples-1.sc8").unlink()
        os.truncate(self.nas / "one" / "samples-2.sc8", 1999)
        (self.nas / "one" / "samples-3.sc8").unlink()
        (self.nas / "one" / "samples-3.sc8").symlink_to("/etc/passwd")
        with open(self.nas / "one" / "samples-4.sc8", "ab") as file:
            file.write(b"more than recording.json says")
        found, = self.list()["recordings"]
        self.assertEqual(found["problem"], "samples-1.sc8, samples-3.sc8 are missing, and samples-2.sc8 is too short")
        self.assertEqual([file["url"][-5] for file in found["files"]], ["0", "4"])
        for n, code in enumerate((200, 404, 409, 404, 200)):
            code_found, _, body = self.ask("GET", f"/recordings/NAS/one/samples-{n}.sc8")
            self.assertEqual(code_found, code)
            if code == 200:
                self.assertEqual(len(body), 2000)
        until(lambda: not self.view.recordings.loading)
        self.assertEqual(self.ask("DELETE", "/recordings/NAS/one")[::2], (200, b'{"ok": true, "kept": true}'))     # The link is not from record_samples
        self.assertEqual(sorted(path.name for path in (self.nas / "one").iterdir()), ["samples-3.sc8"])

    def test_wrong_addresses(self):
        self.serve()
        make(self.nas / "one", entry())
        (self.nas / "one" / "radio.nmea").write_text("where somebody has been")
        (self.nas / "one" / "samples-1.sc8").write_text("not in the list")
        (self.disk / "secret").write_text("secret")
        good = "/recordings/NAS/one/samples-0.sc8"
        self.assertEqual(self.ask("GET", good)[0], 200)
        self.assertEqual(self.ask("GET", "/recordings/N%41S/%6fne/samples%2D0.sc8?x#y")[0], 200)
        for path in ("/recordings/", "/recordingsx", "/recordings/NAS", "/recordings/NAS/", "/recordings/NAS/one", "/recordings/NAS/one/", good + "/",
                     good + "%00", "/recordings/nas/one/samples-0.sc8", "/recordings//one/samples-0.sc8", "/recordings/NAS//samples-0.sc8",
                     "/recordings/NAS/one/radio.nmea", "/recordings/NAS/one/samples-1.sc8", "/recordings/NAS/one/samples-0.sc16",
                     "/recordings/NAS/one/../../secret", "/recordings/NAS/../secret", "/recordings/NAS/%2e%2e/secret", "/recordings/NAS/..%2fsecret/x",
                     "/recordings/NAS/one/%2e%2e%2f%2e%2e%2fsecret", "/recordings/../secret", "/recordings/NAS/one%2fsamples-0.sc8",
                     "/recordings/NAS/one/./samples-0.sc8", "/recordings/NAS/./samples-0.sc8", "/recordings/NAS/one/.", "/recordings/NAS/%2fetc/passwd",
                     "/recordings/NAS//etc/passwd", "/recordings/%2fetc/x/passwd", "/recordings/NAS/one/%2fetc%2fpasswd", "/recordings/NAS/%ff/samples-0.sc8",
                     "/recordings/NAS/one%00/samples-0.sc8", "/recordings/NAS/one/samples-0.sc8%0a", "/recordings/NAS/" + "x" * 5000 + "/samples-0.sc8",
                     "/recordings/NAS/%252e%252e/secret", "/recordings/NAS/one\\..\\..\\secret/x"):
            with self.subTest(path=path[:60]):
                code, headers, body = self.ask("GET", path)
                self.assertEqual(code, 404)
                self.assertNotIn(b"secret", body)
                self.assertNotIn(str(self.disk).encode(), body)
                self.assertNotIn("Content-Disposition", headers)
                if path != "/recordings/NAS/one":               # which is the address of the recording
                    self.assertIn(self.ask("DELETE", path)[0], (404, 501))
        self.assertEqual((self.disk / "secret").read_text(), "secret")
        self.assertEqual(sorted(path.name for path in (self.nas / "one").iterdir()), ["radio.nmea", "recording.json", "samples-0.sc8", "samples-1.sc8"])
        for method, path, code in (("GET", "/record", 405), ("POST", "/recordings", 404), ("PUT", good, 501), ("DELETE", "/recordings", 501),
                                   ("DELETE", "/record", 501)):
            self.assertEqual(self.ask(method, path, b"{}" if method == "POST" else None)[0], code)

    def test_without_places(self):
        self.places = {}
        self.serve()
        for method, path, code in (("GET", "/recordings", 404), ("GET", "/recordings/NAS/one/samples-0.sc8", 404), ("DELETE", "/recordings/NAS/one", 501)):
            self.assertEqual(self.ask(method, path)[0], code)
        self.record({"stop": True}, 404)
        page = self.page()
        for _ in range(2):
            page.next("radio")
        self.assertNotIn("recording", page.kinds)

    def test_parts_of_a_file(self):
        self.serve()
        content, = make(self.nas / "one", entry(count=500000))
        url, whole = "/recordings/NAS/one/samples-0.sc8", len(content)
        code, headers, body = self.ask("GET", url)
        self.assertEqual((code, body == content, headers["Content-Length"], headers["Accept-Ranges"], headers["Content-Type"]),
                         (200, True, str(whole), "bytes", "application/octet-stream"))
        tag, modified = headers["ETag"], headers["Last-Modified"]
        self.assertRegex(tag, '^"[0-9a-f-]+"$')
        for text, first, end in (("bytes=0-0", 0, 1), ("bytes=0-99", 0, 100), ("bytes=300000-700000", 300000, 700001), ("bytes=999999-", 999999, whole),
                                 ("bytes=-7", whole - 7, whole), ("bytes=5-99999999", 5, whole)):
            for others in ({}, {"If-Range": tag}, {"If-Range": modified}):
                with self.subTest(text=text, **others):
                    code, headers, body = self.ask("GET", url, Range=text, **others)
                    self.assertEqual((code, headers["Content-Range"], headers["Content-Length"], body == content[first:end]),
                                     (206, f"bytes {first}-{end - 1}/{whole}", str(end - first), True))
                    self.assertEqual(headers["ETag"], tag)
        for others in ({"If-Range": '"other"'}, {"If-Range": "W/" + tag}, {"If-Range": "Tue, 29 Dec 2020 12:00:00 GMT"}):
            code, headers, body = self.ask("GET", url, Range="bytes=5-9", **others)       # Another file than the browser has the beginning of: all of it
            self.assertEqual((code, headers["Content-Range"], body == content), (200, None, True))
        self.assertEqual(self.ask("GET", url, Range="bytes=0-1,4-5")[0], 200)
        for text in (f"bytes={whole}-", "bytes=-0"):
            code, headers, body = self.ask("GET", url, Range=text)
            self.assertEqual((code, headers["Content-Range"]), (416, f"bytes */{whole}"))
        for others in ({}, {"Range": "bytes=5-9"}):
            code, headers, body = self.ask("HEAD", url, **others)
            self.assertEqual((code, headers["Content-Length"], headers["ETag"], headers["Content-Disposition"], body),
                             (200, str(whole), tag, f'attachment; filename="{GPS_FILE}"', b""))
        self.assertEqual(self.ask("HEAD", url + "x")[0], 404)

    def test_16_bits(self):
        """They are sent as 8, as if record_samples had been told to do so. Parts of it too, that begin in the middle of a sample"""
        self.serve()
        content, = make(self.nas / "one", entry(count=300001, form="sc16"))
        expected = (np.frombuffer(content, "<i2") >> 8).astype(np.int8).tobytes()
        url, whole = "/recordings/NAS/one/samples-0.sc16", len(expected)
        self.assertEqual(whole, 600002)
        used, traffic = time.process_time(), self.view.recordings.traffic
        code, headers, body = self.ask("GET", url)
        self.assertEqual((code, headers["Content-Length"], headers["Content-Disposition"], body == expected),
                         (200, str(whole), f'attachment; filename="{GPS_FILE}"', True))
        # The time that this took of the processor does not count for the spectra
        self.assertTrue(0 < traffic.used < time.process_time() - used)
        used = self.view._used()
        with mock.patch.object(traffic, "used", traffic.used + 100):
            self.assertAlmostEqual(self.view._used(), used - 100, delta=5)
        for first, end in ((0, 1), (1, 4), (262143, 262146), (262144, 600002), (600001, 600002), (3, 600000)):
            code, headers, body = self.ask("GET", url, Range=f"bytes={first}-{end - 1}")
            self.assertEqual((code, headers["Content-Range"], body == expected[first:end]), (206, f"bytes {first}-{end - 1}/{whole}", True))
        self.assertEqual(self.ask("HEAD", url)[1]["Content-Length"], str(whole))

    def test_description(self):
        """What is downloaded can be used as a recording again: the names in it are those of the downloads"""
        self.serve()
        make(self.nas / "one", entry(), entry(1, form="sc16", rate=5.12e6, center=1561.098e6), utc_remark="\u00e4")
        found, = self.list()["recordings"]
        copy = self.disk / "copy"
        copy.mkdir()
        for file in found["files"]:
            (copy / file["name"]).write_bytes(self.ask("GET", file["url"])[2])
        code, headers, body = self.ask("GET", found["description"]["url"])
        self.assertEqual((code, headers["Content-Type"], headers["Content-Length"]), (200, "application/json", str(len(body))))
        (copy / "recording.json").write_bytes(body)
        self.assertEqual([(file["name"], file["format"]) for file in json.loads(body)["files"]], [(file["name"], "sc8") for file in found["files"]])
        rings = RecordedRings(copy)
        self.assertEqual(rings.start.isoformat(), "2026-12-29T12:28:07.912000+00:00")
        self.assertEqual({source.path.name for source in rings.sources().values()}, {file["name"] for file in found["files"]})

    def test_too_many_gaps(self):
        """Nobody can read a description with millions of them. The recording is there all the same, and can be deleted"""
        self.serve()
        gaps = [[1000 * n, 10] for n in range(5000)]
        make(self.nas / "one", entry(), entry(1, form="sc16", lost_by_radio=gaps))
        code, _, body = self.ask("GET", "/recordings/NAS/one/recording.json")
        self.assertEqual((code, json.loads(body)["files"][1]["lost_by_radio"]), (200, gaps))
        with mock.patch.object(recordings, "MOST_DESCRIPTION", 50000):
            self.view.recordings.places["NAS"].known.clear()
            found, = self.list()["recordings"]
            self.assertEqual((found["state"], found["utc"], found["files"], found["description"]), ("complete", "2026-12-29T12:28:07.912Z", [], None))
            self.assertIn("too many gaps", found["problem"])
            for file in ("samples-0.sc8", "recording.json"):
                self.assertEqual(self.ask("GET", f"/recordings/NAS/one/{file}")[0], 404)
            until(lambda: not self.view.recordings.loading)
            self.assertEqual(self.ask("DELETE", "/recordings/NAS/one")[::2], (200, b'{"ok": true, "kept": false}'))
        self.assertEqual(list(self.nas.iterdir()), [])

    def test_a_file_that_gets_shorter(self):
        """The connection ends before all is there, and not with other bytes in their place"""
        for form in ("sc8", "sc16"):
            with self.subTest(form=form):
                self.serve()
                content, = make(self.nas / form, entry(count=2000000, form=form))
                path = self.nas / form / f"samples-0.{form}"
                turn = Traffic.turn

                def cut(*arguments):
                    os.truncate(path, 1000000)
                    return turn(*arguments)

                with mock.patch.object(Traffic, "turn", cut), self.assertRaises(http.client.IncompleteRead) as problem:
                    self.ask("GET", f"/recordings/NAS/{form}/samples-0.{form}")
                self.assertLessEqual(len(problem.exception.partial), 1000000)
                until(lambda: not self.view.recordings.loading)
                self.assertEqual(self.list()["recordings"][0]["problem"], f"samples-0.{form} is too short")
                self.assertEqual(self.ask("DELETE", f"/recordings/NAS/{form}")[0], 200)

    def test_too_many_downloads(self):
        self.serve()
        make(self.nas / "one", entry(count=20000000))        # More than a connection has room for
        make(self.nas / "two", entry())
        url = "/recordings/NAS/one/samples-0.sc8"
        slow = [self.begin(url) for _ in range(3)]
        for method in ("GET", "HEAD"):
            code, headers, _ = self.ask(method, "/recordings/NAS/two/samples-0.sc8")
            self.assertEqual((code, headers["Retry-After"]), (503, "5"))
        self.assertEqual(headers["Problem"], "3%20downloads%20are%20on%20their%20way%20already")       # of HEAD, which has no text
        self.assertEqual(self.ask("DELETE", "/recordings/NAS/one")[0], 409)     # not while somebody gets it
        self.assertEqual(self.ask("GET", "/recordings/NAS/two/recording.json")[0], 503)
        self.assertEqual(self.ask("GET", "/recordings/NAS/three/samples-0.sc8")[0], 404)
        self.page().next("radio")               # The page does not suffer
        slow[0].close()
        until(lambda: self.ask("HEAD", "/recordings/NAS/two/samples-0.sc8")[0] == 200)
        for connection in slow[1:]:
            connection.close()
        until(lambda: self.ask("DELETE", "/recordings/NAS/one")[0] == 200)

    def test_who_takes_nothing(self):
        """Does not keep the others from downloading for ever"""
        with mock.patch.object(recordings, "STALL", 0.3):
            self.serve()
            make(self.nas / "one", entry(count=20000000))
            make(self.nas / "two", entry(count=20000000, form="sc16"))
            for url in ("/recordings/NAS/one/samples-0.sc8", "/recordings/NAS/two/samples-0.sc16", "/recordings/NAS/one/samples-0.sc8"):
                self.begin(url)
            until(lambda: not self.view.recordings.traffic.line and not self.view.recordings.loading)

    def test_deleting(self):
        self.serve()
        page = self.page()
        number = page.next("recording")["list"]
        make(self.nas / "one", entry(), entry(1, form="sc16"))
        make(self.nas / "two", entry())
        (self.nas / "two" / "radio.nmea").write_text("x")
        (self.nas / "one" / "recording.json.new").write_text("")            # of a program that was killed
        self.assertEqual(self.ask("DELETE", "/recordings/NAS/one")[::2], (200, b'{"ok": true, "kept": false}'))
        self.assertFalse((self.nas / "one").exists())
        page.next("recording", true=lambda event: event["list"] > number)
        self.assertEqual(self.ask("DELETE", "/recordings/NAS/two")[::2], (200, b'{"ok": true, "kept": true}'))
        self.assertEqual([path.name for path in (self.nas / "two").iterdir()], ["radio.nmea"])
        self.assertEqual(self.list()["recordings"], [])
        for folder in ("one", "two", "", "..", "%2e%2e", "."):
            self.assertEqual(self.ask("DELETE", f"/recordings/NAS/{folder}")[0], 404)

    @unittest.skipIf(os.geteuid() == 0, "root may do everything")
    def test_of_another_user(self):
        self.serve()
        make(self.nas / "one", entry())
        make(self.nas / "two", entry())
        (self.nas / "one").chmod(0o500)
        self.addCleanup((self.nas / "one").chmod, 0o700)
        code, _, body = self.ask("DELETE", "/recordings/NAS/one")
        self.assertEqual((code, json.loads(body)["error"]), (503, "NAS: Permission denied"))
        (self.nas / "one" / "samples-0.sc8").chmod(0)
        code, _, body = self.ask("GET", "/recordings/NAS/one/samples-0.sc8")
        self.assertEqual((code, json.loads(body)["error"]), (503, "NAS: Permission denied"))
        self.assertEqual(len(self.list()["recordings"]), 2)
        self.nas.chmod(0o500)
        self.addCleanup(self.nas.chmod, 0o700)
        self.record({"place": "NAS", "channels": [0]}, 409)
        event = self.page().next("recording", true=lambda event: event["places"][0]["problem"])
        self.assertEqual((event["places"][0]["there"], event["places"][0]["problem"]), (True, "nothing can be written there"))

    def test_only_to_look(self):
        """The recordings can be downloaded, but nothing can be changed"""
        self.serve("--view-only")
        make(self.nas / "one", entry())
        self.record({"place": "NAS", "channels": [0]}, 403)
        self.record({"stop": True}, 403)
        self.assertEqual(self.ask("DELETE", "/recordings/NAS/one")[0], 403)
        self.assertEqual(self.ask("GET", "/recordings/NAS/one/samples-0.sc8")[0], 200)
        self.assertFalse(self.page().next("recording")["allowed"])

    def test_other_web_sites(self):
        self.serve()
        make(self.nas / "one", entry())
        for origin in ("http://other.example", "null", f"http://127.0.0.1:{self.port + 1}"):
            self.record({"place": "NAS", "channels": [0]}, 403, Origin=origin)
            self.assertEqual(self.ask("DELETE", "/recordings/NAS/one", Origin=origin)[0], 403)
            self.assertEqual(self.ask("GET", "/recordings", Origin=origin)[0], 403)
        self.assertEqual(self.ask("OPTIONS", "/recordings/NAS/one", Origin="http://other.example")[0], 403)     # what a browser asks before DELETE
        for method, path in (("GET", "/recordings"), ("GET", "/recordings/NAS/one/samples-0.sc8"), ("DELETE", "/recordings/NAS/one"), ("POST", "/record")):
            self.assertEqual(self.ask(method, path, b"{}" if method == "POST" else None, Host="other.example")[0], 421)
        for kind in ("text/plain", "application/x-www-form-urlencoded", None):
            self.assertEqual(self.ask("POST", "/record", b'{"place": "NAS", "channels": [0]}', Content_Type=kind)[0], 415)
        self.assertEqual(len(self.list()["recordings"]), 1)

    def test_a_place_that_is_away(self):
        self.nas.rmdir()
        self.serve()
        make(self.places["SD card"] / "one", entry())
        page = self.page()
        event = page.next("recording", true=lambda event: event["places"][1]["there"])
        self.assertEqual(event["places"][0], {"name": "NAS", "there": False, "problem": "it is not there", "room": None, "rate": None, "others": 0})
        found = self.list()
        self.assertEqual(([each["place"] for each in found["recordings"]], found["away"]), (["SD card"], [{"name": "NAS", "problem": "it is not there"}]))
        self.assertEqual(self.ask("GET", "/recordings/NAS/one/samples-0.sc8")[0], 404)
        self.nas.mkdir()            # Nobody has made it before: on a file server that is not mounted, all would go to the wrong disk
        event = page.next("recording", true=lambda event: event["places"][0]["there"])
        self.assertGreater(event["places"][0]["room"], 0)
        self.assertEqual(self.list()["away"], [])

    def test_a_place_that_hangs(self):
        """As a file server that does not answer. The other place, the page and the end of the program do not wait for it"""
        answers = threading.Event()
        self.addCleanup(answers.set)
        real = {name: getattr(os, name) for name in ("stat", "statvfs", "open", "scandir")}

        def slow(name: str):
            def call(path, *arguments, **options):
                if str(path).startswith(str(self.nas)):
                    answers.wait(LONG)
                return real[name](path, *arguments, **options)
            return call

        self.serve()
        make(self.nas / "one", entry())
        make(self.places["SD card"] / "two", entry())
        self.assertEqual(len(self.list()["recordings"]), 2)
        with mock.patch.multiple(os, **{name: slow(name) for name in real}), \
                mock.patch.multiple(recordings, HANGS=2, LIST=3, ANSWER=3, DELETE=3):
            begin = time.monotonic()
            found = self.list()                 # nobody has the page open: it only finds out now
            self.assertEqual([each["place"] for each in found["recordings"]], ["SD card"])
            self.assertEqual(found["away"], [{"name": "NAS", "problem": "it does not answer"}])
            page = self.page()
            event = page.next("recording", true=lambda event: event["places"][0]["problem"] == "it does not answer")
            self.assertEqual([place["there"] for place in event["places"]], [False, True])
            self.assertLess(time.monotonic() - begin, LONG / 2)
            before = threading.active_count()
            with mock.patch.multiple(recordings, LIST=LONG, ANSWER=LONG, DELETE=LONG):      # None of them waits again
                for _ in range(3 * recordings.THREADS):
                    begin = time.monotonic()
                    self.assertEqual(self.ask("GET", "/recordings/NAS/one/samples-0.sc8")[0], 503)
                    self.assertEqual(self.ask("DELETE", "/recordings/NAS/one")[0], 503)
                    self.assertEqual(len(self.list()["recordings"]), 1)
                    self.assertLess(time.monotonic() - begin, LONG / 2)
            self.assertLess(threading.active_count(), before + 2 * recordings.THREADS)      # and not one more for each question
            self.assertEqual(self.ask("GET", "/recordings/SD%20card/two/samples-0.sc8")[0], 200)
            page.next("radio")
            number = event["list"]
            answers.set()
            event = page.next("recording", true=lambda event: event["places"][0]["there"] and event["list"] > number)
            self.assertEqual(len(self.list()["recordings"]), 2)
            self.assertTrue((self.nas / "one").exists())

    def test_a_place_that_hung(self):
        """The pages ask for the list again when it answers, also if none of them has waited for it meanwhile"""
        look, answers = Place.look, threading.Event()
        self.addCleanup(answers.set)

        def slow(place: Place) -> None:
            place.begun = time.monotonic()
            if place.name == "NAS" and not answers.wait(LONG):
                raise AssertionError("nobody has let it go on")
            look(place)

        with mock.patch.object(Place, "look", slow), mock.patch.object(recordings, "HANGS", 1.0):
            self.serve()
            page = self.page()
            event = page.next("recording", true=lambda event: event["places"][0]["problem"] == "it does not answer" and event["places"][1]["there"])
            self.assertEqual(self.list()["away"], [{"name": "NAS", "problem": "it does not answer"}])
            answers.set()
            page.next("recording", true=lambda later: later["places"][0]["there"] and later["list"] > event["list"])
            self.assertEqual(self.list()["away"], [])

    def test_a_place_that_is_always_slow(self):
        """The list comes later. The pages hear that once, and do not ask again and again for ever"""
        self.serve()
        make(self.nas / "one", entry())
        page, scan, nas, answers = self.page(), Place.scan, self.view.recordings.places["NAS"], threading.Semaphore(0)

        def slow(place: Place):
            if place is nas:
                answers.acquire(timeout=LONG)       # It is always too late
            return scan(place)

        def answer() -> None:
            before = nas.late[0]
            answers.release()
            until(lambda: nas.late[0] != before)

        with mock.patch.object(Place, "scan", slow), mock.patch.object(recordings, "LIST", 1.0):
            until(lambda: nas.there)
            number = page.next("recording", true=lambda event: event["places"][0]["there"])["list"]
            self.assertEqual(self.list(), {"recordings": [], "away": [{"name": "NAS", "problem": "it does not answer"}]})
            answer()
            number = page.next("recording", true=lambda event: event["list"] > number)["list"]
            for _ in range(3):
                found = self.list()
                self.assertEqual(([each["folder"] for each in found["recordings"]], found["away"]), (["one"], []))
                answer()
            time.sleep(0.1)
            self.assertEqual(self.view.recordings.number, number)

    def test_somebody_else_records(self):
        """A program that was started by hand, with a clock that is right, or that of a file server"""
        self.serve()
        make(self.nas / "one", entry(), state="running", written=time.time())
        make(self.nas / "two", entry(), state="running")
        states = {each["folder"]: each["state"] for each in self.list()["recordings"]}
        self.assertEqual(states, {"one": "running", "two": "interrupted"})
        os.utime(self.nas / "two" / "recording.json", (OLD + 2, OLD + 2))
        found = {each["folder"]: each for each in self.list()["recordings"]}
        self.assertEqual((found["two"]["state"], found["two"]["files"], found["two"]["description"]), ("running", [], None))
        for folder in ("one", "two"):
            for method, path in (("GET", f"/recordings/NAS/{folder}/samples-0.sc8"), ("GET", f"/recordings/NAS/{folder}/recording.json"),
                                 ("DELETE", f"/recordings/NAS/{folder}")):
                self.assertEqual(self.ask(method, path)[0], 409)
        # Seen for the first time when somebody wants to delete it
        make(self.nas / "three", entry(), state="running")
        make(self.nas / "four", entry(), state="running")
        waits = []

        def sleep(seconds: float) -> None:
            """Where the program waits if there is a new one"""
            waits.append(seconds)
            os.utime(self.nas / "three" / "recording.json", (OLD + 2, OLD + 2))

        with mock.patch.object(recordings, "time", times(sleep=sleep)):
            self.assertEqual(self.ask("DELETE", "/recordings/NAS/three")[0], 409)
            self.assertEqual(self.ask("DELETE", "/recordings/NAS/four")[0], 200)
        self.assertEqual(waits, [recordings.WATCH] * 2)

    def test_command(self):
        """It says what is wrong with it"""
        nas = "--records", f"NAS={self.nas}"
        for words, text in ((["--records", "NAS"], "is not NAME=PATH"), ([*nas, "--records", f"NAS={self.disk}"], "have the same name"),
                            ([*nas, "--recorder", "/none"], "there is no /none for --records"), (["--download-rate", "-1"], "from 0 on"),
                            (["--download-rate", "nan"], "from 0 on"), (["--download-rate", "inf"], "from 0 on"),
                            (["--recorder-buffer", "-1"], "MB from 0 on"), (["--recorder-buffer", "nan"], "MB from 0 on")):
            result = subprocess.run([sys.executable, "-m", "dsp_coproc_python.radio_view_1_0", "--listen", "127.0.0.1:0", "--memory", self.memory,
                                     "--recorder", self.recorder, *words], capture_output=True, text=True, cwd=SOFTWARE.parent, timeout=LONG)
            self.assertIn(text, result.stderr)
            self.assertIn(result.returncode, (1, 2))


class Recorded(Program):
    """With samples whose numbers can be told from their values"""

    def setUp(self):
        super().setUp()
        # On a busy computer it can be more than 0.3 s behind for a moment, and then downloads pause for 10 s. test_whose_turn_it_is() has that
        patch = mock.patch.object(recordings, "BEHIND", 60)
        patch.start()
        self.addCleanup(patch.stop)

    def radio(self, **others) -> Radio:
        radio = Radio(self.folder, **{"size": 1 << 24, **others})
        self.addCleanup(radio.close)
        running = radio.running()
        running.__enter__()
        self.stop_radio = lambda: running.__exit__(None, None, None)
        self.addCleanup(self.stop_radio)
        until(lambda: radio.rings[2].written > 20000)
        return radio

    def ended(self, page: Page) -> dict:
        """The result of the recording that runs"""
        page.next("recording", true=lambda event: event["running"])
        return page.next("recording", true=lambda event: not event["running"])["last"]

    def check(self, found: dict, channels: tuple, bits: int = 8) -> None:
        """What a browser gets of it is what was in the ring, from the instant on that recording.json says"""
        content = json.loads(self.ask("GET", found["description"]["url"])[2])
        self.assertEqual(len(found["files"]), len(channels))
        for file, about, n in zip(found["files"], content["files"], channels):
            code, headers, body = self.ask("GET", file["url"])
            count = about["samples"]
            self.assertEqual((code, len(body), file["bytes"], file["rate"], headers["Content-Disposition"]),
                             (200, 2 * count, 2 * count, RATES[n], f'attachment; filename="{file["name"]}"'))
            first = round(about["begin"] * RATES[n])
            expected = samples(first, count, bits) >> 8
            for start, missing in about["lost_by_radio"] + about["lost_by_recorder"]:
                expected[2 * start:2 * (start + missing)] = 0
            np.testing.assert_array_equal(np.frombuffer(body, np.int8), expected)
            stamp = content["utc"][:19].replace("T", "_").replace(":", "")
            self.assertTrue(file["name"].startswith(f"{stamp}Z_{megahertz(about['center'])}MHz_"), file["name"])
        until(lambda: not self.view.recordings.loading)     # The last byte is here a little before the download is over there

    def test_buffer(self):
        """The rings and the buffer of the recorder together"""
        self.radio()
        holds = []
        for megabytes in ("0", "20"):
            view = self.serve("--recorder-buffer", megabytes)
            page = self.page()
            self.record({"place": "NAS", "channels": [0, 1, 2], "seconds": 1.5})
            holds.append(page.next("recording", true=lambda event: event["phase"] == "runs")["holds"])
            self.assertEqual(page.next("recording", true=lambda event: event["last"])["last"]["state"], "complete")
            page.close()
            view.end()
        self.assertAlmostEqual(holds[1] - holds[0], 20 / 6.144, delta=0.4)

    def test_record(self):
        self.radio()
        self.serve()
        page = self.page()
        answer = self.record({"place": "NAS", "channels": [2, 0], "seconds": 4})        # Longer than all that has to happen meanwhile
        self.assertRegex(answer["folder"], r"^\d{4}-\d\d-\d\d_\d{6}Z$")
        self.assertEqual((answer["ok"], answer["place"]), (True, "NAS"))
        event = page.next("recording", true=lambda event: event["phase"] == "runs")
        expected = {"running": True, "place": "NAS", "folder": answer["folder"], "channels": [0, 2], "wanted": 4, "rate": 5.12, "lost_by_radio": 0, "gaps": 0,
                    "lost_by_recorder": 0, "last": None}
        self.assertEqual({name: event[name] for name in expected}, expected)
        self.assertNotIn(str(self.disk), json.dumps(event))
        self.assertAlmostEqual(event["bytes"], event["seconds"] * 5.12e6, delta=1)
        self.assertGreater(event["holds"], 1)
        self.assertLess(event["behind"], event["holds"])
        running, = self.list()["recordings"]
        self.assertEqual((running["state"], running["files"], running["description"], running["folder"]), ("running", [], None, answer["folder"]))
        for method, path in (("GET", running["url"] + "/samples-0.sc8"), ("DELETE", running["url"])):
            self.assertEqual(self.ask(method, path)[0], 409)
        self.record({"place": "SD card", "channels": [1], "seconds": 1}, 409)
        last = self.ended(page)
        self.assertEqual({name: last[name] for name in ("place", "folder", "channels", "wanted", "seconds", "bytes", "state", "reason")},
                         {"place": "NAS", "folder": answer["folder"], "channels": [0, 2], "wanted": 4, "seconds": 4, "bytes": 20480000, "state": "complete",
                          "reason": "the time is over"})
        self.assertLess(abs(last["ended"] - time.time()), LONG)
        found, = self.list()["recordings"]
        self.assertEqual((found["state"], found["seconds"], found["bytes"]), ("complete", 4, 20480000))
        self.assertLess(abs(time.time() - datetime.datetime.fromisoformat(found["utc"].replace("Z", "+00:00")).timestamp()), LONG)
        self.check(found, (0, 2))
        self.assertEqual(self.ask("DELETE", found["url"])[0], 200)
        self.assertEqual(list(self.nas.iterdir()), [])

    def test_until_it_is_stopped(self):
        """Twice, and what the radio loses is said"""
        radio = self.radio()
        self.serve()
        page = self.page()
        for n in range(2):
            self.record({"place": "SD card", "channels": [0, 1, 2]})
            radio.lost(4)
            page.next("recording", true=lambda event: event["gaps"])
            self.assertEqual(self.record({"stop": True}), {"ok": True})
            last = self.ended(page)
            self.assertEqual((last["state"], last["reason"], last["wanted"]), ("complete", "it was stopped", None))
            self.assertEqual((last["gaps"], last["lost_by_radio"]), (1, 0.01))
            found = self.list()["recordings"]
            self.assertEqual((len(found), found[0]["reason"], found[0]["lost_by_radio"], found[0]["gaps"]), (n + 1, "it was stopped", 0.01, 1))
            self.check(found[0], (0, 1, 2))
        self.record({"stop": True}, 409)
        self.record({"place": "SD card", "channels": [0], "seconds": 60})
        self.record({"stop": True})
        last = page.next("recording", true=lambda event: event["last"] and event["last"]["wanted"])["last"]
        self.assertEqual((last["state"], last["reason"]), ("stopped", "it was stopped"))

    def says(self, words: str) -> Talker:
        """In the place of usrp_source --control. words: about the correction of the clock, or nothing for an old one"""
        talker = Talker(self.folder / "control", lambda line: self.STATE + talker.words if line == "state" else "error no")
        talker.words = words
        self.addCleanup(talker.close)
        return talker

    STATE = ("ok mode=bands center=1582500000 rate=61440000 gain=50 least_gain=0 most_gain=76 least_center=70000000 most_center=6000000000 bits=8 antenna=RX2 "
             "band0=1575420000 band1=1561098000 band2=1601718750 number=1 busy=0 ")

    def test_corrected(self):
        """The program with the radio says it to record_samples. The page gets it while it records, for the last one, in the list, and in the download"""
        radio, talker = self.radio(), self.says("correct=gps correct_there=1 ppm=-0.7 gear=slow gps_seconds=30")
        self.serve("--control", str(self.folder / "control"))
        patient = self.disk / "patient"             # Else it would end 3 s after the last sample
        patient.write_text(f'#!/bin/sh\nexec {self.recorder} --silence {LONG} "$@"\n')
        patient.chmod(0o755)
        self.view.recordings.recorder = str(patient)
        page = self.page()
        self.assertIsNone(page.next("recording")["clock_correction"])
        self.record({"place": "NAS", "channels": [0]})
        event = page.next("recording", true=lambda event: event["clock_correction"])
        self.assertEqual((event["running"], event["clock_correction"]), (True, {"mode": "gps", "ppm_first": -0.7, "ppm_last": -0.7}))
        talker.words = talker.words.replace("-0.7", "-0.71")
        expected = {"mode": "gps", "ppm_first": -0.7, "ppm_last": -0.71}
        page.next("recording", true=lambda event: event["clock_correction"] == expected)
        # The radio is tuned, and corrects nothing any more. Its old rings end
        self.stop_radio()
        talker.words = "correct=off correct_there=1"
        time.sleep(1.2)
        radio.end()
        last = page.next("recording", true=lambda event: event["last"])["last"]
        self.assertEqual((last["state"], last["reason"], last["clock_correction"]), ("complete", "the settings were changed, or the program with the radio has ended", expected))
        found, = self.list()["recordings"]
        self.assertEqual(found["clock_correction"], expected)
        self.assertEqual(json.loads(self.ask("GET", found["description"]["url"])[2])["clock_correction"], expected)
        self.check(found, (0,))
        self.radio()
        for words, expected in (("correct=off correct_there=0", {"mode": "off"}), ("", None)):
            with self.subTest(words=words):
                talker.words = words
                folder = self.record({"place": "NAS", "channels": [0], "seconds": 0.2})["folder"]
                last = page.next("recording", true=lambda event, folder=folder: event["last"] and event["last"]["folder"] == folder)["last"]
                self.assertEqual((last["clock_correction"], self.list()["recordings"][0]["clock_correction"]), (expected, expected))
        # Nobody answers any more
        talker.close()
        self.record({"place": "NAS", "channels": [0], "seconds": 0.2})
        until(lambda: not self.view.recordings.job)
        self.assertIsNone(self.list()["recordings"][0]["clock_correction"])

    def test_with_power_saving(self):
        """The same way for power saving in its FPGA"""
        self.radio()
        talker = self.says("correct=off correct_there=1 power_saving=on power_saving_there=1")
        self.serve("--control", str(self.folder / "control"))
        page = self.page()
        for words, expected in ((talker.words, True), ("correct=off correct_there=1 power_saving=off power_saving_there=1", False), ("correct=off correct_there=1", None)):
            with self.subTest(words=words):
                talker.words = words
                folder = self.record({"place": "NAS", "channels": [0], "seconds": 0.2})["folder"]
                page.next("recording", true=lambda event, folder=folder: event["last"] and event["last"]["folder"] == folder)
                self.assertIs(self.list()["recordings"][0]["power_saving"], expected)

    def test_connector(self):
        """From the rings to the list and to the names for the browser, with the name of the antenna there"""
        self.radio(connectors=(4, 4, 4))
        self.says("correct=off connector=A-RX2 connected=A-RX2:GNSS:30,B-TXRX:900_MHz")     # The radio may be at the next one already
        self.serve("--control", str(self.folder / "control"))
        page = self.page()
        self.record({"place": "NAS", "channels": [0, 1], "seconds": 0.2})
        self.ended(page)
        found, = self.list()["recordings"]
        self.assertEqual((found["connector"], found["antenna"]), ("B-TXRX", "900_MHz"))
        self.assertTrue(all(file["name"].endswith("MSPS_B-TXRX.sc8") for file in found["files"]), found["files"])
        self.check(found, (0, 1))
        content = json.loads(self.ask("GET", found["description"]["url"])[2])
        self.assertEqual((content["connector"], content["antenna"], [file["name"] for file in content["files"]]),
                         ("B-TXRX", "900_MHz", [file["name"] for file in found["files"]]))

    def test_by_hand_with_16_bits(self):
        self.radio(bits=12)
        self.serve()
        subprocess.run([self.recorder, "--memory", self.memory, "--seconds", "0.3", self.nas / "window", *(f"{self.folder}/ring-{n}" for n in range(3))],
                       check=True, stdout=subprocess.DEVNULL)
        found, = self.list()["recordings"]
        self.assertTrue(all(file["url"].endswith(".sc16") and file["name"].endswith(".sc8") for file in found["files"]))
        self.check(found, (0, 1, 2), 12)
        # And the page always records 8 bits
        self.record({"place": "NAS", "channels": [1], "seconds": 0.2})
        until(lambda: not self.view.recordings.job)
        found = self.list()["recordings"][0]
        self.assertTrue(found["files"][0]["url"].endswith(".sc8"))
        self.check(found, (1,), 12)

    def test_wrong_wishes(self):
        self.radio()
        self.serve()
        good = {"place": "NAS", "channels": [0], "seconds": 1}
        for change in ({"place": "other"}, {"place": None}, {"place": str(self.nas)}, {"place": ["NAS"]}, {"channels": []}, {"channels": [3]},
                       {"channels": [0, 0]}, {"channels": [True]}, {"channels": [0.0]}, {"channels": "0"}, {"channels": None}, {"channels": ["wide", 0]},
                       {"channels": [[0]]}, {"seconds": 0}, {"seconds": -1}, {"seconds": "1"}, {"seconds": True}, {"seconds": 1e9}, {"seconds": [1]},
                       {"other": 1}, {"stop": True}, {"stop": False}):
            with self.subTest(change=change):
                self.assertTrue(self.record(good | change, 400)["error"])
        for text in (b'{"place": "NAS", "channels": [0], "seconds": NaN}', b'{"place": "NAS", "channels": [0], "seconds": Infinity}', b'{"stop": 1}',
                     b"[]", b"x"):
            self.assertEqual(self.ask("POST", "/record", text, Content_Type="application/json")[0], 400)
        self.record(good | {"channels": ["wide"]}, 409)
        self.assertEqual(list(self.nas.iterdir()), [])

    def test_too_much_for_the_place(self):
        self.radio()
        self.serve(rate=",3.5")             # MB/s. All three have 6.144
        self.assertEqual(self.record({"place": "NAS", "channels": [0, 1, 2], "seconds": 1}, 409)["error"], "this has 6.1 MB a second, and NAS takes only 3.5")
        self.record({"place": "NAS", "channels": [1, 2], "seconds": 0.1})
        until(lambda: not self.view.recordings.job)
        real = os.statvfs(self.nas)
        with mock.patch.object(recordings, "KEEP", real.f_bavail * real.f_frsize - 200e6):       # 200 MB are left
            text = self.record({"place": "NAS", "channels": [0], "seconds": 1000}, 409)["error"]
            self.assertRegex(text, r"^1000 s need 3072 MB, and NAS has only room for \d+ MB. The last [\d.]+ GB always stays free$")
        with mock.patch.object(recordings, "KEEP", 1e18):
            self.assertIn("a recording without a length needs 31 MB, and NAS has only room for 0 MB",
                          self.record({"place": "NAS", "channels": [0]}, 409)["error"])
        self.assertEqual(len(self.list()["recordings"]), 1)

    def test_the_radio_is_tuned(self):
        """New rings, so the recording is over. If the radio fails, it says so"""
        self.serve()
        page = self.page()
        for number, (state, seconds, expected) in enumerate(((None, None, ("complete", "the settings were changed, or the program with the radio has ended")),
                                                             (None, 50, ("stopped", "the settings were changed, or the program with the radio has ended")),
                                                             (FAILED, None, ("stopped", "the radio has failed")))):
            with self.subTest(state=state, seconds=seconds):
                radio = self.radio()
                folder = self.record({"place": "NAS", "channels": [0], "seconds": seconds})["folder"]
                self.stop_radio()
                radio.end(*([] if state is None else [state]))
                last = page.next("recording", true=lambda event: event["last"] and event["last"]["folder"] == folder)["last"]
                self.assertEqual((last["state"], last["reason"]), expected)
                found = self.list()["recordings"]
                self.assertEqual((len(found), found[0]["state"], found[0]["reason"]), (number + 1, *expected))
                self.check(found[0], (0,))

    def test_no_samples(self):
        self.serve()
        good = {"place": "NAS", "channels": [0], "seconds": 1}
        self.assertEqual(self.record(good, 409)["error"], "no samples come from the radio")
        self.radio()
        self.stop_radio()                   # It stands still
        self.assertEqual(self.record(good, 409)["error"], "no samples come from the radio")
        with mock.patch.object(self.view.recordings, "sources", lambda: ("bands", [(f"{self.folder}/ring-{n}", RATES[n]) for n in range(3)])), \
                mock.patch.object(recordings, "NO_SAMPLES", 0.3):       # as if it did so just then
            self.assertEqual(self.record(good, 409)["error"], "no samples come from the radio")
        self.assertEqual((list(self.nas.iterdir()), self.view.recordings.job), ([], None))

    def test_a_program_that_does_not_work(self):
        """Another recording is possible afterwards"""
        self.radio()
        self.serve()
        good, own = {"place": "NAS", "channels": [0], "seconds": 0.2}, self.view.recordings
        complains = "for word; do case $word in */NAS/*) echo record_samples: cannot make $word/x: no >&2;; esac; done"
        for name, script, text in (("ends", f"#!/bin/sh\n{complains}\nexit 1\n",
                                    "cannot make NAS/"), ("is old", "#!/bin/sh\necho usage\nexit 2\n", "is an older one"),
                                   ("says nothing", "#!/bin/sh\nexit 5\n", "without a word"), ("no program", "nothing", "does not start: Permission denied")):
            with self.subTest(name=name):
                path = self.disk / name
                path.write_text(script)
                path.chmod(0o755 if name != "no program" else 0o600)
                with mock.patch.object(own, "recorder", str(path)):
                    self.assertIn(text, self.record(good, 409)["error"])
        path = self.disk / "hangs"          # as if the place did not answer: it does not even end with SIGINT
        path.write_text("#!/bin/sh\ntrap '' INT\necho begins\nwhile true; do sleep 0.1; done\n")
        path.chmod(0o755)
        with mock.patch.object(own, "recorder", str(path)), mock.patch.multiple(recordings, BEGIN=0.5, FORCE=0.2):
            page = self.page()
            self.assertEqual(self.record(good, 503)["error"], "NAS does not take the samples")
            self.assertEqual(page.next("recording", true=lambda event: event["running"] and event["phase"] == "ends")["place"], "NAS")
            self.record(good, 409)
            time.sleep(0.3)
            self.record({"stop": True})     # by force
            page.next("recording", true=lambda event: not event["running"] and event["last"] and event["last"]["place"] == "NAS")
        self.record(good)
        until(lambda: not own.job)
        self.assertEqual(own.last["state"], "complete")

    def test_the_view_ends_and_the_recording_does_not(self):
        """As with a file server that does not answer: the view does not wait for ever"""
        self.radio()
        path = self.disk / "hangs"
        path.write_text("#!/bin/sh\ntrap '' INT\necho begins\nwhile kill -0 $PPID; do sleep 0.1; done\n")
        path.chmod(0o755)
        self.serve()
        own, answers = self.view.recordings, []
        own.recorder = str(path)
        text = b'{"place": "NAS", "channels": [0]}'
        wish = threading.Thread(target=lambda: answers.append(self.ask("POST", "/record", text, Content_Type="application/json")[0]))
        wish.start()
        until(lambda: own.job and own.job.process)
        self.addCleanup(own.job.process.kill)       # Else the view waits for it again if this test fails
        with mock.patch.object(recordings, "END", 0.3):
            begin = time.monotonic()
            self.view.end()
            self.assertLess(time.monotonic() - begin, LONG / 2)
        self.assertIsNotNone(own.job)
        own.job.process.kill()
        wish.join(LONG)
        self.assertEqual((answers, own.job), ([409], None))
        self.record({"place": "NAS", "channels": [0]}, 503)     # not any more

    def test_one_gigabyte_stays_free(self):
        """Also when another program takes the room while it records. The numbers of the disk are made up"""
        self.radio()
        self.assertEqual(KEEP, 1e9)
        real, free = os.statvfs, self.disk / "free"
        with mock.patch.object(recordings, "KEEP", KEEP), \
                mock.patch.object(os, "statvfs", lambda path: SimpleNamespace(f_bavail=1050000000, f_frsize=1) if path == str(self.nas) else real(path)), \
                mock.patch.dict(os.environ, LD_PRELOAD=self.disk_with_problems, DISK_FREE=str(free)):
            self.serve()
            page = self.page()
            event = page.next("recording", true=lambda event: event["places"][0]["there"])
            self.assertEqual((event["keep"], event["places"][0]["room"]), (1000000000, round(50e6 / 1.01)))
            self.assertIn("room for 50 MB. The last 1 GB always stays free", self.record({"place": "NAS", "channels": [1], "seconds": 50}, 409)["error"])
            for seconds, state in ((40, "stopped"), (None, "complete")):
                with self.subTest(seconds=seconds):
                    free.write_text("1050000000")
                    self.record({"place": "NAS", "channels": [1], "seconds": seconds})       # 1.024 MB/s
                    time.sleep(2.5)
                    self.assertTrue(self.view.recordings.job)
                    free.write_text("1000000000")
                    last = page.next("recording", true=lambda event, wanted=seconds: event["last"] and event["last"]["wanted"] == wanted)["last"]
                    expected = state, "there is no more room: the last 1 GB always stays free"
                    self.assertEqual((last["state"], last["reason"]), expected)
                    self.view.recordings.places["NAS"].ended.clear()        # as after another start of the view
                    found = self.list()["recordings"][0]
                    self.assertEqual((found["state"], found["reason"]), expected)
                    self.check(found, (1,))

    def test_a_recording_by_hand(self):
        """Downloads do not disturb it either, and the place has less for another one. The pages hear when it begins and ends"""
        self.radio()
        make(self.nas / "one", entry(count=1000000))
        url = "/recordings/NAS/one/samples-0.sc8"
        with mock.patch.object(recordings, "LOOK", 0.2):
            self.serve("--download-rate", "4", rate=",5.12")
            page = self.page()
            number = page.next("recording", true=lambda event: event["places"][0]["there"])["list"]
            hand = subprocess.Popen([self.recorder, "--memory", self.memory, self.nas / "hand", f"{self.folder}/ring-0"], stdout=subprocess.DEVNULL)
            self.addCleanup(hand.wait)
            self.addCleanup(hand.kill)
            event = page.next("recording", true=lambda event: event["places"][0]["others"])
            self.assertEqual((event["running"], event["places"][0]["others"], event["places"][1]["others"], event["list"] > number), (False, 3.072, 0, True))
            begin = time.monotonic()
            with self.turns() as found:
                self.assertEqual(self.ask("GET", url)[0], 200)
            self.assertGreater(time.monotonic() - begin, 2 / (5.12 - 3.072) - 0.1)
            self.check_turns(found, 5.12 - 3.072, 2000000 // recordings.SMALL_PIECE)
            self.assertEqual(self.record({"place": "NAS", "channels": [0]}, 409)["error"],
                             "this has 3.1 MB a second, and NAS takes only 5.12, of which a recording that was started by hand has 3.1")
            self.record({"place": "SD card", "channels": [0], "seconds": 0.2})
            until(lambda: not self.view.recordings.job)
            with mock.patch.object(self.view.recordings.traffic, "rate", 0.0):
                self.assertEqual(self.ask("GET", url)[0], 503)
            number = self.view.recordings.number
            hand.send_signal(signal.SIGINT)
            page.next("recording", true=lambda event: not event["places"][0]["others"] and event["list"] > number)
            self.assertEqual({each["state"] for each in self.list()["recordings"]}, {"complete"})
            self.assertEqual(self.ask("GET", url)[0], 200)

    def test_a_place_that_hangs_while_it_sends(self):
        """Its downloads stay, but those from another place do not wait for them: neither for one of the three, nor for their turn during a recording"""
        self.radio()
        answers, sendfile, statvfs = threading.Event(), os.sendfile, os.statvfs
        self.addCleanup(answers.set)

        def wait(path: str) -> None:
            if path.startswith(str(self.nas)):
                answers.wait(LONG)

        def slow_sendfile(out: int, file: int, *others) -> int:
            wait(os.readlink(f"/proc/self/fd/{file}"))
            return sendfile(out, file, *others)

        def slow_statvfs(path: str):
            wait(path)
            return statvfs(path)

        self.serve()
        make(self.nas / "one", entry(count=20000000))
        make(self.places["SD card"] / "two", entry(count=500000))
        url, traffic = "/recordings/SD%20card/two/samples-0.sc8", self.view.recordings.traffic
        answers.set()
        with mock.patch.multiple(os, sendfile=slow_sendfile, statvfs=slow_statvfs), mock.patch.multiple(recordings, HANGS=2, LOOK=0.2):
            hang = [self.begin("/recordings/NAS/one/samples-0.sc8") for _ in range(3)]
            self.assertEqual(self.ask("GET", url)[0], 503)
            answers.clear()
            for connection in hang:
                self.empty(connection)
            until(lambda: self.ask("HEAD", url)[0] == 200)
            self.record({"place": "SD card", "channels": [0]})
            begin = time.monotonic()
            self.assertEqual(len(self.ask("GET", url)[2]), 1000000)
            self.assertLess(time.monotonic() - begin, LONG / 2)
            until(lambda: len(traffic.line) == 3)
            for connection in hang:
                connection.close()
            answers.set()
            until(lambda: not traffic.line)

    def test_a_place_that_hangs_when_somebody_wants_to_record(self):
        """Another one can be recorded to meanwhile. When the first one answers, it is too late for it"""
        self.radio()
        self.serve()
        answers, begun, prepare, found = threading.Event(), threading.Event(), Place.prepare, []
        self.addCleanup(answers.set)

        def slow(place: Place, *arguments) -> str:
            if place.name == "NAS":
                begun.set()
                answers.wait(LONG)
            return prepare(place, *arguments)

        with mock.patch.object(Place, "prepare", slow):
            text = b'{"place": "NAS", "channels": [0]}'
            wish = threading.Thread(target=lambda: found.append(self.ask("POST", "/record", text, Content_Type="application/json")[::2]))
            wish.start()
            self.assertTrue(begun.wait(LONG))
            self.record({"place": "SD card", "channels": [0]})
            answers.set()
            wish.join(LONG)
            self.assertEqual(found, [(409, b'{"error": "a recording is on its way already"}')])
            self.record({"stop": True})
            until(lambda: not self.view.recordings.job)
        self.assertEqual([each["place"] for each in self.list()["recordings"]], ["SD card"])

    def test_downloads_while_it_records(self):
        """They are slow then. If they come from the same place, they get only what the recording leaves"""
        self.radio()
        make(self.nas / "one", entry(count=1000000))
        make(self.places["SD card"] / "one", entry(count=1000000))
        self.serve("--download-rate", "4", rate=",5.12")
        self.assertEqual(self.page().next("recording")["download_rate"], 4)

        def load(place: str, speed: float) -> None:
            """speed: MB/s, or infinite if nothing holds it up"""
            begin = time.monotonic()
            with self.turns() as found:
                self.assertEqual(len(self.ask("GET", f"/recordings/{place}/one/samples-0.sc8")[2]), 2000000)
            self.assertGreater(time.monotonic() - begin, 2 / speed - 0.1)
            self.check_turns(found, speed, 2000000 // (recordings.PIECE if speed == math.inf else recordings.SMALL_PIECE))

        load("NAS", math.inf)
        self.record({"place": "NAS", "channels": [0]})          # 3.072 MB/s
        load("SD%20card", 4)
        load("NAS", 5.12 - 3.072)
        self.record({"stop": True})
        until(lambda: not self.view.recordings.job)
        load("NAS", math.inf)
        self.check(self.list()["recordings"][0], (0,))

    def test_downloads_that_were_there_before_it_records(self):
        """The first one goes on slowly. The other waits, and goes on when that is over, or the recording. A loss stops both for some time"""
        radio = self.radio()
        contents = [make(self.nas / name, entry(count=30000000))[0] for name in ("one", "two")]
        self.serve("--download-rate", "3")
        first, second = (self.begin(f"/recordings/NAS/{name}/samples-0.sc8") for name in ("one", "two"))
        self.record({"place": "SD card", "channels": [0]})

        def speed(connection: socket.socket, seconds: float = 0.5) -> float:
            """Of what comes, in MB/s. What is on its way in Linux already does not count"""
            self.empty(connection)
            begin, count = time.monotonic(), 0
            connection.settimeout(0.05)
            while time.monotonic() < begin + seconds:
                with contextlib.suppress(TimeoutError):
                    count += len(connection.recv(1 << 20))
            return count / seconds / 1e6

        # A busy computer may give the first one no time for a while, and then the second one has its turn. test_whose_turn_it_is() has that
        with mock.patch.multiple(recordings, MISSING=LONG, PAUSE=0.5):
            with self.turns() as found:
                until(lambda: speed(first) > 0)
                until(lambda: speed(second) == 0)       # After what was on its way already
                with mock.patch.object(recordings, "PAUSE", LONG):
                    radio.lost(4)
                    until(lambda: not self.view.recordings.job.calm)
                    until(lambda: speed(first) == 0)
                until(lambda: speed(first) > 0)
                first.close()                   # The browser has ended it
                until(lambda: speed(second, 0.2) > 0)
            self.check_turns(found, 3, 10)
            self.record({"stop": True})
            until(lambda: not self.view.recordings.job)
            last = b""
            second.settimeout(LONG)
            with self.turns() as found:
                while data := second.recv(1 << 20):
                    last = (last + data)[-1000:]
            self.check_turns(found, math.inf, 100)
        self.assertEqual(last, contents[1][-1000:])
        self.assertEqual(self.ask("GET", "/recordings/NAS/two/samples-0.sc8")[2], contents[1])

    @staticmethod
    def empty(connection: socket.socket) -> None:
        """Takes what is there, until nothing comes for 0.2 s or 0.6 s are over"""
        connection.settimeout(0.2)
        end = time.monotonic() + 0.6
        with contextlib.suppress(TimeoutError):
            while time.monotonic() < end and connection.recv(1 << 22):
                pass

    def test_no_downloads_while_it_records(self):
        """With 0. One that is on its way waits, all of it comes afterwards, and one whose browser has gone keeps no place"""
        self.radio()
        content, = make(self.nas / "one", entry(count=20000000))
        self.serve("--download-rate", "0")
        self.assertEqual(self.page().next("recording")["download_rate"], 0)
        url = "/recordings/NAS/one/samples-0.sc8"
        stays, goes = self.begin(url), self.begin(url)
        self.record({"place": "SD card", "channels": [0]})
        for method in ("GET", "HEAD"):
            for name in ("samples-0.sc8", "recording.json"):
                code, headers, body = self.ask(method, f"/recordings/NAS/one/{name}")
                self.assertEqual((code, headers["Retry-After"]), (503, "5"))
                self.assertEqual(body, b"" if method == "HEAD" else b'{"error": "downloads wait until the recording has ended"}')
        traffic = self.view.recordings.traffic
        self.empty(goes)                    # Else it is not known to have gone before all of that has got there
        goes.close()
        until(lambda: len(traffic.line) == 1)
        self.record({"stop": True})
        until(lambda: not self.view.recordings.job)
        stays.settimeout(LONG)
        got = bytearray()
        while data := stays.recv(1 << 20):
            got += data
        self.assertTrue(got.endswith(content[-10000000:]))
        until(lambda: not traffic.line)
        self.assertEqual(len(self.ask("GET", url)[2]), len(content))
        self.check(self.list()["recordings"][0], (0,))

    def test_after_a_recording_by_hand_with_no_page(self):
        """With 0, and only a program that wants to load something. It sees the end of the recording too"""
        make(self.nas / "one", entry())
        make(self.nas / "two", entry(), state="running", written=time.time())
        self.serve("--download-rate", "0")
        page = self.page()
        until(lambda: self.view.recordings.others)
        page.close()
        self.assertEqual(self.ask("GET", "/recordings/NAS/one/samples-0.sc8")[0], 503)
        until(lambda: not self.view.recordings.viewers())
        path = self.nas / "two" / "recording.json"
        path.write_text(path.read_text().replace('"running"', '"complete"'))
        until(lambda: self.ask("GET", "/recordings/NAS/one/samples-0.sc8")[0] == 200, recordings.LOOK + LONG)

    def test_priority_of_downloads(self):
        """The last of all, for the processor and for the disk. The rest of the view keeps its own"""
        call = {"x86_64": 252, "aarch64": 31}.get(platform.machine())           # ioprio_get
        found, turn = [], Traffic.turn

        def look(*arguments) -> tuple:
            found.append((os.sched_getscheduler(0), call and ctypes.CDLL(None).syscall(call, 1, 0) >> 13))
            return turn(*arguments)

        self.enterContext(mock.patch.object(recordings, "give_way", self.give_way))
        self.serve()
        make(self.nas / "one", entry())
        with mock.patch.object(Traffic, "turn", look):
            self.assertEqual(self.ask("GET", "/recordings/NAS/one/samples-0.sc8")[0], 200)
        self.assertEqual(found, [(os.SCHED_IDLE, call and 3)])

        def others() -> set:
            found = set()
            for thread in os.listdir("/proc/self/task"):
                with contextlib.suppress(ProcessLookupError):       # It has just ended
                    found.add(os.sched_getscheduler(int(thread)))
            return found

        until(lambda: others() == {os.SCHED_OTHER})                 # The thread of the download has ended
        with mock.patch.object(os, "sched_setscheduler", side_effect=PermissionError), mock.patch.object(os, "setpriority") as other:
            self.assertEqual(self.ask("GET", "/recordings/NAS/one/samples-0.sc8")[0], 200)
        other.assert_called_once_with(os.PRIO_PROCESS, 0, 19)

    def test_a_page_without_spectra(self):
        """While its list of recordings is open. Another page still has them"""
        self.radio()
        self.serve()
        page = self.page("channel=0&bins=256&rate=10&spectra=0")
        for _ in range(3):
            page.next("radio")
        self.assertEqual(self.view.spectra, {})
        self.assertNotIn("spectrum", page.kinds)
        other = self.page("channel=0&bins=256&rate=10&spectra=1")
        for _ in range(3):
            other.next("spectrum")
        page.next("radio")
        self.assertNotIn("spectrum", page.kinds)
        for wrong in ("2", "", "0&spectra=0"):
            self.assertEqual(self.ask("GET", f"/events?spectra={wrong}")[0], 400)

    def start(self, *options) -> tuple:
        """The view as a program of its own: (process, page)"""
        code = "import sys; from dsp_coproc_python import radio_view_1_0, recordings_1_0; recordings_1_0.KEEP = 1; sys.exit(radio_view_1_0.main())"
        program = subprocess.Popen([sys.executable, "-u", "-c", code, *self.words(*options)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                   env=os.environ | {"OPENBLAS_NUM_THREADS": "1"}, cwd=SOFTWARE.parent, start_new_session=True)
        self.addCleanup(program.communicate)
        self.addCleanup(program.kill)
        self.port = int(re.search(r"http://127\.0\.0\.1:(\d+)/", program.stdout.readline())[1])
        return program

    def recorders(self, folder: str) -> list:
        """The processes that write there"""
        found = []
        for path in Path("/proc").glob("[0-9]*/cmdline"):
            with contextlib.suppress(OSError):
                words = path.read_bytes().split(b"\0")
                if words[0] == self.recorder.encode() and any(word.endswith(folder.encode()) for word in words):
                    found.append(int(path.parent.name))
        return found

    def test_the_view_ends(self):
        """However that happens, the recording ends too, and its files are right. Ctrl+C gets to all programs of a terminal at once"""
        self.radio()
        talker = self.says("")
        for number, everybody in ((signal.SIGTERM, False), (signal.SIGINT, True), (signal.SIGKILL, False), (signal.SIGHUP, True)):
            with self.subTest(number=number):
                program = self.start("--control", str(self.folder / "control"))
                talker.words = f"correct=gps ppm=-0.{number + 10}"
                folder = self.record({"place": "NAS", "channels": [0, 1, 2]})["folder"]
                recorder, = self.recorders(folder)
                self.assertEqual(os.getpriority(os.PRIO_PROCESS, recorder), os.getpriority(os.PRIO_PROCESS, 0))    # The view has a lower one
                self.assertGreater(os.getpriority(os.PRIO_PROCESS, program.pid), os.getpriority(os.PRIO_PROCESS, recorder))
                until(lambda: (self.nas / folder / "samples-0.sc8").stat().st_size > 2 * 0.4 * RATES[0])
                os.killpg(program.pid, number) if everybody else program.send_signal(number)
                _, problems = program.communicate(timeout=LONG)
                self.assertEqual((program.returncode, problems), (0 if number in (signal.SIGTERM, signal.SIGINT) else -number, ""))
                until(lambda: not self.recorders(folder))
                about = json.loads((self.nas / folder / "recording.json").read_text())
                self.assertEqual((about["state"], about["reason"]), ("complete", "stopped by a signal"))
                self.assertGreater(about["seconds"], 0.3)
                ppm = float(f"-0.{number + 10}")                    # What record_samples knows about the clock does not end with the view
                self.assertEqual(about["clock_correction"], {"mode": "gps", "ppm_first": ppm, "ppm_last": ppm})
        self.serve()
        found = self.list()["recordings"]
        self.assertEqual((len(found), {each["state"] for each in found}), (4, {"complete"}))
        for each in found:
            self.check(each, (0, 1, 2))

    def test_the_recorder_is_killed(self):
        """By somebody else. What is there can be had, and nobody waits half a minute until it is not running any more"""
        self.radio()
        self.serve()
        folder = self.record({"place": "NAS", "channels": [0]})["folder"]
        until(lambda: self.list()["recordings"][0]["seconds"] > 0.5)
        os.kill(self.recorders(folder)[0], signal.SIGKILL)
        until(lambda: not self.view.recordings.job)
        self.assertEqual((self.view.recordings.last["state"], self.view.recordings.last["reason"]), ("stopped", "its program was ended by the signal 9"))
        found, = self.list()["recordings"]
        self.assertEqual(found["state"], "interrupted")
        self.check(found, (0,))
        self.assertEqual(self.ask("DELETE", found["url"])[0], 200)


class Wide(Program):
    def test_the_full_radio(self):
        """In that mode there is one ring, with another name"""
        radio = Carrier(self.folder, "wide", 1 << 24)
        self.addCleanup(radio.stop)
        self.serve()
        until(lambda: radio.rings[0].written > 200000)
        self.record({"place": "NAS", "channels": [0], "seconds": 0.3}, 409)
        self.record({"place": "NAS", "channels": ["wide"], "seconds": 0.3})
        until(lambda: not self.view.recordings.job)
        found, = self.list()["recordings"]
        self.assertEqual((found["state"], [(file["center"], file["rate"]) for file in found["files"]]), ("complete", [(1582.5e6, 6.144e6)]))
        self.assertEqual(self.view.recordings.last["channels"], ["wide"])
        code, _, body = self.ask("GET", found["files"][0]["url"])
        self.assertEqual((code, len(body)), (200, 2 * round(0.3 * 6.144e6)))
        spectrum = np.abs(np.fft.fft(np.frombuffer(body, np.int8)[:1 << 17].astype(np.float32).view(np.complex64)))
        self.assertEqual(spectrum.argmax(), (1 << 16) // 16)        # the carrier of Radio, at 1/16 of the rate


if __name__ == "__main__":
    unittest.main()
