# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The view of the radio: the spectra of known signals, and what a browser gets when the radio, the settings or other browsers do something unusual"""
import base64
import contextlib
import http.client
import json
import os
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
from typing import Callable, Optional
from unittest import mock

import numpy as np

from dsp_coproc_python import radio_view_1_0 as radio_view
from dsp_coproc_python.gnss.nmea_1_0 import sentence
from dsp_coproc_python.radio_view_1_0 import BINS, LOW, MOST_VIEWERS, Choice, Control, Refused, Ring, Server, Spectrum, State, View, read_arguments
from dsp_coproc_python.radio_view_demo_1_0 import USUAL_BANDS, USUAL_CENTER, FakeRadio
from dsp_coproc_python.sample_ring_1_0 import ENDED, FAILED, Gap, SampleRing

LONG = 40                                    # seconds that anything may take before it counts as broken
RATES = (1.536e6, 512e3, 1.024e6)            # a tenth of those of the radio, so that a busy computer can write them in real time
NOISE_WIDTH = 2.0044                         # bins: of the window. So much more noise is in a bin than between two of them


def until(true: Callable, seconds: float = LONG) -> None:
    end = time.monotonic() + seconds
    while not true():
        if time.monotonic() > end:
            raise AssertionError("it takes too long")
        time.sleep(0.01)


def tone(rate: float, offset: float, level: float, count: int, first: int = 0) -> np.ndarray:
    """level: dB of full scale. offset: Hz from the center"""
    return 32768 * 10 ** (level / 20) * np.exp(2j * np.pi * (offset / rate * np.arange(first, first + count) % 1))


def words(samples: np.ndarray) -> np.ndarray:
    return np.rint(np.stack([samples.real, samples.imag], axis=1)).astype(np.int16).reshape(-1)


def levels(event: dict, name: str = "mean") -> np.ndarray:
    values = np.frombuffer(base64.b64decode(event[name]), np.uint8)
    return event["low"] + event["step"] * values


class Folder(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir="/dev/shm")
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.memory = str(self.folder / "memory")


class Spectra(Folder):
    """Without a browser and a clock: the test says when samples come"""
    RATE, CENTER, CAPACITY = 1.024e6, 100e6, 1 << 19

    def make(self, bits: int = 16) -> tuple:
        path = str(self.folder / "ring")
        writer = SampleRing.create(path, self.memory, self.RATE, self.CENTER, 1 << 15, bits, size=4 * (self.CAPACITY + (1 << 15)))
        self.addCleanup(writer.close)
        ring = Ring(path, self.memory)
        self.addCleanup(ring.close)
        return writer, ring

    def look(self, spectrum: Spectrum, ring: Ring) -> dict:
        """At all samples since the last time"""
        ring.look()
        spectrum.cost = 1e-9
        spectrum.take(ring, 1.0)
        data = spectrum.event(spectrum.begun + 1 / spectrum.choice.rate)
        return data and json.loads(data.partition(b"data: ")[2])

    def begin(self, bins: int) -> tuple:
        writer, ring = self.make()
        spectrum = Spectrum(Choice(0, bins, 1))
        self.assertIsNone(self.look(spectrum, ring))
        return writer, ring, spectrum

    def test_tones(self):
        """At the right place, on the right side, and as strong as they are, up to the edges"""
        for bins, places in ((bins, {(place * side + (side < 0) * -1) % bins: level for place, level in (
                (0, -20.0), (5, -31.0), (bins // 4, -50.0), (bins // 2, -40.0), (bins // 2 + 9, -10.0), (bins - 20, -60.0), (bins - 6, -25.0))})
                for bins in BINS for side in (1, -1)):
            with self.subTest(bins=bins, places=places):
                self.assertTrue(0 in places or bins - 1 in places)
                writer, ring, spectrum = self.begin(bins)
                writer.write(words(sum(tone(self.RATE, (place - bins // 2) * self.RATE / bins, level, 90 * bins) for place, level in places.items())))
                event = self.look(spectrum, ring)
                self.assertEqual((event["channel"], event["center"], event["rate"], event["bins"]), (0, self.CENTER, self.RATE, bins))
                self.assertAlmostEqual(event["seconds"], 90 * bins / self.RATE, places=5)
                self.assertLess(abs(event["time"] - time.time()), LONG)
                for name in ("mean", "peak"):
                    found = levels(event, name)
                    self.assertEqual(len(found), bins)
                    for place, level in places.items():
                        self.assertAlmostEqual(found[place], level, delta=0.3)
                    # The window makes a carrier 4 bins wide on each side. All else is far below, also behind the edges, where the frequencies begin again
                    away = np.min([np.abs((np.arange(bins) - place + bins // 2) % bins - bins // 2) for place in places], axis=0) >= 4
                    self.assertLess(found[away].max(), -95)

    def test_full_scale_and_between_two_bins(self):
        writer, ring, spectrum = self.begin(1024)
        writer.write(words(tone(self.RATE, 50e3, -0.001, 1 << 16)))
        self.assertAlmostEqual(levels(self.look(spectrum, ring))[512 + 50], 0, delta=0.3)
        writer.write(words(tone(self.RATE, 50.5e3, -10, 1 << 16)))
        found = levels(self.look(spectrum, ring))
        self.assertAlmostEqual(found[512 + 50], -10.83, delta=0.3)
        self.assertAlmostEqual(found[512 + 51], -10.83, delta=0.3)

    def test_noise(self):
        """Its level in a bin is that of the noise in so many Hz, times the width of the window"""
        random = np.random.default_rng(3)
        for bins, size in ((256, 1000.0), (1024, 100.0), (4096, 3000.0)):
            with self.subTest(bins=bins):
                writer, ring, spectrum = self.begin(bins)
                writer.write(words(size * (random.standard_normal(300000) + 1j * random.standard_normal(300000))))
                event = self.look(spectrum, ring)
                expected = 10 * np.log10(2 * size ** 2 / 32768 ** 2 * NOISE_WIDTH / bins)
                self.assertAlmostEqual(levels(event).mean(), expected, delta=0.2)
                # The largest of so many values that are spread like the power of noise
                self.assertAlmostEqual(levels(event, "peak").mean(), expected + 10 * np.log10(np.log(300000 // bins) + 0.58), delta=0.5)
                ring.measure(random)
                self.assertAlmostEqual(ring.level, 20 * np.log10(size / 32768), delta=0.3)

    def test_burst(self):
        """1 ms in 0.3 s is in the peaks, and hardly in the mean"""
        writer, ring, spectrum = self.begin(256)
        count, start, length = 300 * 1024, 77777, 1024
        samples = tone(self.RATE, -200e3, -40, count)
        samples[start:start + length] += tone(self.RATE, 100e3, -20, length)
        writer.write(words(samples))
        event = self.look(spectrum, ring)
        self.assertAlmostEqual(levels(event, "peak")[128 + 25], -20, delta=0.3)
        self.assertAlmostEqual(levels(event)[128 + 25], -20 + 10 * np.log10(length / count), delta=1.5)
        self.assertAlmostEqual(levels(event)[128 - 50], -40, delta=0.3)

    def test_lost_samples(self):
        """Pieces with zeros in them would show frequencies that are not there"""
        writer, ring, spectrum = self.begin(1024)
        place, lost = 0, 0
        for size, gap in ((10000, 1), (30001, 5000), (1023, 7), (40000, 333), (50000, 0)):
            writer.write(words(tone(self.RATE, 100e3, -10, size, place)))
            writer.lost(gap)
            place, lost = place + size + gap, lost + gap
        event = self.look(spectrum, ring)
        found = levels(event)
        self.assertAlmostEqual(found[612], -10, delta=0.3)
        self.assertLess(np.delete(found, range(608, 617)).max(), -95)
        self.assertLess(np.delete(levels(event, "peak"), range(608, 617)).max(), -95)
        self.assertLess(event["seconds"], (place - lost) / self.RATE)
        self.assertGreater(event["seconds"], 0.8 * (place - lost) / self.RATE)
        self.assertEqual((ring.known, ring.ring.missing), (4, (4, lost)))
        # Nothing but a gap
        writer.lost(100000)
        self.assertIsNone(self.look(spectrum, ring))

    def test_more_gaps_than_the_ring_remembers(self):
        writer, ring, spectrum = self.begin(256)
        place = 0
        for _ in range(400):
            writer.write(words(tone(self.RATE, 100e3, -10, 1000, place)))
            writer.lost(24)
            place += 1024
        event = self.look(spectrum, ring)
        found = levels(event, "peak")
        self.assertAlmostEqual(found[128 + 25], -10, delta=0.3)
        self.assertLess(np.delete(found, range(149, 158)).max(), -90)
        self.assertLess(event["seconds"], 256 * 1000 / self.RATE)
        self.assertGreater(event["seconds"], 0.4 * 256 * 1000 / self.RATE)
        self.assertEqual(ring.known, 400)

    def test_many_gaps_little_by_little(self):
        """More than the view remembers. All pieces are still without them, also those for the level, which go further back"""
        writer, ring, spectrum = self.begin(256)
        for _ in range(9):
            for _ in range(100):
                writer.write(np.full(2 * 400, 1000, np.int16))
                writer.lost(24)
            self.assertAlmostEqual(levels(self.look(spectrum, ring), "peak")[128 + 5:].max(), LOW, delta=3)
        places = ring.pieces(0, 9999, 256, np.random.default_rng(1))
        self.assertGreater(len(places), 200)
        for place in places.tolist():
            self.assertTrue(np.all(ring.ring.read(place, 256) == 1000))
        self.assertLessEqual(len(ring.gaps), 512)

    def test_too_late(self):
        """More samples than the ring has room for. And a program that ends while its samples are read: the next one may write over them"""
        writer, ring, spectrum = self.begin(1024)
        writer.write(words(tone(self.RATE, 100e3, -30, 1 << 18)))
        writer.write(words(tone(self.RATE, 100e3, -10, self.CAPACITY)))
        event = self.look(spectrum, ring)
        self.assertAlmostEqual(levels(event, "peak")[612], -10, delta=0.3)
        self.assertAlmostEqual(event["seconds"], 0.75 * self.CAPACITY / self.RATE, delta=0.01)
        ring.look()
        writer.write(words(tone(self.RATE, 100e3, -10, self.CAPACITY)))
        spectrum.next = ring.written - 100000     # as if they were written over between look() and this
        spectrum.take(ring, 1.0)
        self.assertEqual(spectrum.count, 0)
        writer.write(words(tone(self.RATE, 100e3, -10, 100000)))
        writer.end()
        self.assertIsNone(self.look(spectrum, ring))

    def test_pieces(self):
        """Over all of the time, not at regular distances, and never one over the other"""
        writer, ring, _ = self.begin(256)
        writer.write(np.ones(2 * 400000, np.int16))
        ring.look()
        random = np.random.default_rng(1)
        for count in (1, 7, 300, 1500, 9999):
            places = ring.pieces(1234, count, 256, random)
            self.assertEqual(len(places), min(count, (400000 - 1234) // 256))
            self.assertGreaterEqual(places[0], 1234)
            self.assertLessEqual(places[-1] + 256, 400000)
            if count > 1:
                self.assertGreaterEqual(np.diff(places).min(), 256)
            if count == 300:
                self.assertGreater(np.diff(places).std(), 200)
                parts = np.histogram(places, 10, (1234, 400000))[0]
                self.assertLessEqual(parts.max() - parts.min(), 4)
        self.assertEqual(len(ring.pieces(399900, 5, 256, random)), 0)
        # One behind the other there is only one place for each. Those that a gap has one sample of are missing
        for gap, count, expected in ((512, 256, [0, 256, 768]), (511, 257, [0, 768]), (512, 257, [0, 256]), (0, 1, [256, 512, 768]), (1023, 1, [0, 256, 512])):
            ring.gaps, ring.written = [Gap(gap, count)], 1024
            self.assertEqual(ring.pieces(0, 99, 256, random).tolist(), expected)

    def test_share_of_the_processor(self):
        """Fewer transforms if they cost more"""
        writer, ring, spectrum = self.begin(1024)
        writer.write(np.ones(2 * 300000, np.int16))
        ring.look()
        spectrum.cost = 1e-3
        used = spectrum.take(ring, 0.1)
        self.assertEqual(spectrum.count, 29)    # 0.1 of 0.293 s
        self.assertLess(spectrum.cost, 1e-3)
        self.assertGreater(used, 0)

    def test_only_for_reading(self):
        """The view cannot change a sample, not even by mistake"""
        _, ring = self.make()
        self.assertFalse(ring.bytes.flags.writeable)
        lines = Path("/proc/self/maps").read_text().splitlines()
        self.assertEqual(sorted(line.split()[1] for line in lines if line.endswith(self.memory)), ["r--s", "rw-s"])   # ours, and that of the writer


class Radio:
    """Writes a carrier into each ring in real time. The one in ring n is at its center plus (n + 1) / 16 of its rate, with -10 (n + 1) dB"""

    def __init__(self, folder: Path, mode: str = "bands", size: int = 1 << 23, center: float = 0.0, memory: str = "memory"):
        channels = [(folder / "wide", 6.144e6, USUAL_CENTER)] if mode == "wide" else [(folder / f"bands-{n}", RATES[n], USUAL_BANDS[n]) for n in range(3)]
        self.rings, self.pieces, offset = [], [], 0
        for n, (path, rate, usual) in enumerate(channels):
            part = int(size * rate / sum(rate for _, rate, _ in channels)) // 256 * 256
            self.rings.append(SampleRing.create(str(path), str(folder / memory), rate, usual + center, 1 << 15, 8, size=part, offset=offset))
            self.pieces.append(words(tone(rate, (n + 1) / 16 * rate, -10 * (n + 1), round(rate / 100) // 16 * 16)))
            offset += part
        self.ends, self.lose = threading.Event(), 0
        self.thread = threading.Thread(target=self._write, daemon=True)
        self.thread.start()

    def _write(self) -> None:
        begin, done = time.monotonic(), 0
        while not self.ends.wait(0.005):
            while done < (time.monotonic() - begin) * 100:
                lose, self.lose = self.lose, 0
                for ring, piece in zip(self.rings, self.pieces):
                    ring.lost(len(piece) // 2 * lose)
                    ring.write(piece)
                done += 1 + lose

    def stop(self, state: Optional[int] = ENDED) -> None:
        """state: None for a program that was killed"""
        if self.ends.is_set():
            return
        self.ends.set()
        self.thread.join()
        for ring in self.rings:
            if state is not None:
                ring.end(state)
            ring.close()


class Page:
    """What a browser does with /events"""

    def __init__(self, port: int, query: str = "channel=0&bins=256&rate=10"):
        self.connection = http.client.HTTPConnection("127.0.0.1", port, timeout=LONG)
        self.connection.request("GET", "/events?" + query)
        self.answer = self.connection.getresponse()
        self.kinds = []

    def close(self) -> None:
        self.answer.close()
        self.connection.close()

    def next(self, *kinds, true: Callable = lambda event: True) -> dict:
        """The next event of these kinds for which this is true"""
        end, kind = time.monotonic() + LONG, None
        while line := self.answer.readline():
            if time.monotonic() > end:
                raise AssertionError("no such event")
            name, _, value = line.decode().rstrip("\n").partition(": ")
            if name == "event":
                kind = value
                self.kinds.append(kind)
            elif name == "data" and kind in kinds:
                event = json.loads(value, parse_constant=lambda word: self.fail(word))
                if true(event):
                    return event
        raise EOFError("the server has ended the connection")


class Served(Folder):
    """With a server in this program, at a port that Linux chooses"""

    def serve(self, *options) -> View:
        arguments = read_arguments(["--listen", "127.0.0.1:0", "--memory", self.memory, "--rings", str(self.folder / "bands"),
                                    "--wide", str(self.folder / "wide"), *map(str, options)])
        view = View(arguments)
        self.addCleanup(view.end)
        self.server = Server(arguments.address, arguments.port, view, arguments.name)
        self.addCleanup(self.server.server_close)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.addCleanup(self.server.shutdown)
        return view

    def radio(self, *arguments, **options) -> Radio:
        radio = Radio(self.folder, *arguments, **options)
        self.addCleanup(radio.stop)
        return radio

    def page(self, *arguments) -> Page:
        page = Page(self.port, *arguments)
        self.addCleanup(page.close)
        self.assertEqual(page.answer.status, 200)
        return page

    def ask(self, method: str, path: str, body: Optional[bytes] = None, **headers) -> tuple:
        """(code, headers, body). A header that is None is left out"""
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=LONG)
        with contextlib.closing(connection):
            headers = {name.replace("_", "-"): value for name, value in headers.items()}
            connection.putrequest(method, path, skip_host="Host" in headers)
            if body is not None and "Content-Length" not in headers:
                headers["Content-Length"] = str(len(body))
            for name, value in headers.items():
                if value is not None:
                    connection.putheader(name, value)
            connection.endheaders(body)
            answer = connection.getresponse()
            return answer.status, answer.headers, answer.read()

    def post(self, settings, **headers) -> tuple:
        """(code, what is in the answer)"""
        body = settings if isinstance(settings, bytes) else json.dumps(settings).encode()
        code, _, answer = self.ask("POST", "/set", body, **{"Content-Type": "application/json", **headers})
        return code, json.loads(answer)


class Requests(Served):
    def test_page(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(radio_view, "PAGE", Path(folder)):
            self.serve()
            for path, name, kind in (("/", "radio_view_1_0.html", "text/html"), ("/radio_view_1_0.css", "radio_view_1_0.css", "text/css"),
                                     ("/radio_view_1_0.js?1", "radio_view_1_0.js", "text/javascript")):
                code, _, body = self.ask("GET", path)
                self.assertEqual(code, 404)
                self.assertIn(name, json.loads(body)["error"])
                Path(folder, name).write_text(f"this is {name} \u00e4")
                code, headers, body = self.ask("GET", path)
                self.assertEqual((code, body.decode(), headers["Content-Type"]), (200, f"this is {name} \u00e4", f"{kind}; charset=utf-8"))
                code, headers, body = self.ask("HEAD", path)
                self.assertEqual((code, body, headers["Content-Length"]), (200, b"", str(len(f"this is {name} \u00e4".encode()))))
                self.assertTrue(headers["Content-Security-Policy"].startswith("default-src 'self';"))
                self.assertNotIn("unsafe", headers["Content-Security-Policy"])
                self.assertEqual([headers[name] for name in ("X-Content-Type-Options", "Referrer-Policy", "Cache-Control", "X-Frame-Options")],
                                 ["nosniff", "no-referrer", "no-cache", "DENY"])
                self.assertNotIn("Access-Control-Allow-Origin", headers)

    def test_wrong_requests(self):
        self.serve()
        for method, path, code in (("GET", "/other", 404), ("GET", "/radio_view_1_0.html", 404), ("GET", "/../radio_view_1_0.py", 404),
                                   ("GET", "/%2e%2e/x", 404), ("GET", "/set", 405), ("POST", "/", 404), ("PUT", "/set", 501), ("DELETE", "/", 501),
                                   ("OPTIONS", "/set", 501), ("HEAD", "/events", 405)):
            with self.subTest(method=method, path=path):
                found, headers, body = self.ask(method, path, b"" if method == "POST" else None)
                self.assertEqual(found, code)
                self.assertEqual(headers["X-Frame-Options"], "DENY")
                if method != "HEAD":
                    self.assertTrue(json.loads(body)["error"])
        for query in ("channel=3", "channel=-1", "channel=", "channel=x", "channel=0&channel=1", "bins=1000", "bins=8192", "bins=1024.0", "rate=0", "rate=3",
                      "rate=1e1", "rate=%31%30%30", "bins=" + "9" * 5000):
            with self.subTest(query=query[:50]):
                self.assertEqual(self.ask("GET", "/events?" + query)[0], 400)
        self.assertEqual(self.server.view.viewers, [])
        # What is no HTTP, in part or at all. The server lives on
        for data, code in ((b"\r\n\r\n", None), (b"\x16\x03\x01\x02\x00\x01\x00\x01\xfc\x03\x03" * 9 + b"\r\n\r\n", 400), (b"GET / HTTP/9.9\r\n\r\n", 505),
                           (b"GET " + b"/" * 70000 + b" HTTP/1.1\r\n\r\n", 414), (b"GET / HTTP/1.1\r\nHost: localhost\r\n" + b"A: b\r\n" * 200 + b"\r\n", 431)):
            with self.subTest(data=data[:20]), socket.create_connection(("127.0.0.1", self.port), LONG) as connection:
                connection.sendall(data)
                connection.shutdown(socket.SHUT_WR)
                answer = b"".join(iter(lambda: connection.recv(4096), b""))
                self.assertEqual(re.findall(rb"^HTTP/1.1 (\d+)", answer), [] if code is None else [str(code).encode()], answer[:100])
        with mock.patch("sys.stderr") as told:      # Addresses that are none. Nothing is said about who has asked
            for method in ("GET", "POST"):
                self.assertEqual(self.ask(method, "http://[", b"{}" if method == "POST" else None, Host="localhost")[0], 400)
                self.assertEqual(self.ask(method, "/", b"{}" if method == "POST" else None, Origin="http://[")[0], 403)
            told.write.assert_not_called()
        self.assertEqual(self.ask("GET", "/radio_view_1_0.js", Host="localhost")[0] in (200, 404), True)

    def test_other_names_of_this_computer(self):
        self.serve("--name", "Radio.example")
        own = socket.gethostname()
        for host in ("127.0.0.1", f"127.0.0.1:{self.port}", "192.0.2.77:80", "[::1]:8080", "[2001:db8::5]", "localhost", "LOCALHOST:1", own,
                     f"{own.upper()}.local:80", "radio.example", "radio.example.:8080"):
            with self.subTest(host=host):
                self.assertEqual(self.ask("GET", "/other", Host=host)[0], 404)
        for host in ("other.example", "other.example:80", f"127.0.0.1.other.example:{self.port}", "localhost.other.example", "radio.example.other", "",
                     "127.0.0.1:x", "127.1", "::1", "[::1", "[radio.example]", "2130706433", "127.0.0.1 other.example", None):
            with self.subTest(host=host):
                for method, path in (("GET", "/"), ("GET", "/events"), ("POST", "/set"), ("PUT", "/")):
                    self.assertEqual(self.ask(method, path, b"{}" if method == "POST" else None, Host=host)[0], 421)

    def test_other_web_sites(self):
        """A page from elsewhere that the same browser shows can neither change anything nor read along"""
        self.serve()
        host = f"127.0.0.1:{self.port}"
        good = {"Content-Type": "application/json", "Host": host}
        for origin in (f"http://{host}", None):
            self.assertEqual(self.post({}, Origin=origin, **good)[0], 409)      # there is no --control: it was looked at
        for origin in ("http://other.example", f"http://other.example:{self.port}", "http://127.0.0.1", f"http://127.0.0.1:{self.port + 1}", "null", "",
                       f"http://{host}.other.example"):
            with self.subTest(origin=origin):
                self.assertEqual(self.post({}, Origin=origin, **good)[0], 403)
                self.assertEqual(self.ask("GET", "/events", Origin=origin, Host=host)[0], 403)
        for kind in ("text/plain", "application/x-www-form-urlencoded", "multipart/form-data", None, "", "text/plain; application/json"):
            with self.subTest(kind=kind):
                self.assertEqual(self.post({}, Host=host, **{"Content-Type": kind})[0], 415)
        self.assertEqual(self.post({}, Host=host, **{"Content-Type": "application/json; charset=utf-8"})[0], 409)

    def test_wrong_bodies(self):
        self.serve()
        for body, length, code in ((b"{}", None, 411), (b"{}", "x", 411), (b"{}", "-1", 400), (b"x" * 10001, "10001", 413), (b"x" * 300000, "300000", 413),
                                   (b"", "0", 400), (b"[1]", "3", 400), (b"{", "1", 400), (b"[" * 9999, "9999", 400), (b"\xff\xfe", "2", 400),
                                   (b"1" * 9000, "9000", 400)):
            with self.subTest(body=body[:5], length=length):
                self.assertEqual(self.ask("POST", "/set", body, Content_Type="application/json", Content_Length=length)[0], code)

    def test_who_connects_and_says_nothing(self):
        with mock.patch.object(radio_view.Handler, "timeout", 0.3):
            self.serve()
            silent = [socket.create_connection(("127.0.0.1", self.port), LONG) for _ in range(radio_view.MOST_CONNECTIONS + 9)]
            for connection in silent:
                self.addCleanup(connection.close)
            for connection in silent:
                self.assertEqual(connection.recv(100), b"")   # the end
            self.assertEqual(self.ask("GET", "/other")[0], 404)

    def test_who_never_comes_to_an_end(self):
        """The time is for all of a request, and not for each byte"""
        with mock.patch.object(radio_view.Handler, "timeout", 0.5):
            self.serve()
            for start in (b"GET / HTTP/1.1\r\nA: ", b"POST /set HTTP/1.1\r\nHost: localhost\r\nContent-Length: 9999\r\n\r\n"):
                with self.subTest(start=start[:4]), socket.create_connection(("127.0.0.1", self.port), LONG) as connection:
                    connection.sendall(start)
                    end = time.monotonic() + LONG
                    with self.assertRaises(OSError):
                        while time.monotonic() < end:
                            connection.sendall(b"x")
                            time.sleep(0.05)
            self.assertEqual(self.ask("GET", "/other")[0], 404)


class Events(Served):
    def check(self, event: dict, channel: int, center: float = 0.0) -> None:
        """The carrier of Radio"""
        self.assertEqual((event["channel"], event["center"], event["rate"], event["bins"]), (channel, USUAL_BANDS[channel] + center, RATES[channel], 256))
        found = levels(event)
        self.assertEqual(found.argmax(), 128 + 16 * (channel + 1))
        self.assertAlmostEqual(found.max(), -10 * (channel + 1), delta=0.3)

    def test_what_a_page_gets(self):
        radio = self.radio()
        until(lambda: radio.rings[2].written > 20000)
        self.serve()
        page = self.page("channel=1&bins=256&rate=10")
        self.assertEqual(page.answer.headers["Content-Type"], "text/event-stream; charset=utf-8")
        self.assertEqual(page.answer.headers["Cache-Control"], "no-cache")
        first = page.next("radio")
        names = "running", "mode", "center", "gain", "gain_range", "center_range", "bands", "bits", "control", "changing", "problem"
        self.assertEqual({name: first[name] for name in names},
                         {"running": True, "mode": "bands", "center": None, "gain": None, "gain_range": None, "center_range": None, "bands": None, "bits": 8,
                          "control": False, "changing": False, "problem": None})
        self.assertEqual([(each["center"], each["rate"], each["lost"], each["gaps"]) for each in first["channels"]],
                         [(center, rate, 0, 0) for center, rate in zip(USUAL_BANDS, RATES)])
        self.assertGreater(first["seconds"], 0)
        for n, each in enumerate(first["channels"]):   # that of a carrier is 3 dB less, as I and Q alone are counted
            self.assertAlmostEqual(each["level"], -10 * (n + 1) - 3, delta=0.2)
        for _ in range(3):
            event = page.next("spectrum")
            self.check(event, 1)
            self.assertGreater(event["seconds"], 0.001)
        radio.lose = 20
        later = page.next("radio", true=lambda event: event["channels"][0]["gaps"])
        self.assertEqual([(each["lost"], each["gaps"]) for each in later["channels"]], [(0.2, 1)] * 3)
        self.check(page.next("spectrum"), 1)
        self.assertNotIn("gps", page.kinds)     # there is no --gps

    def test_how_often(self):
        """As many spectra as asked for, and a word about the radio every 2 s at least"""
        self.radio()
        self.serve()
        pages = [self.page(f"rate={rate}") for rate in (1, 2, 5, 10)]
        counts, longest = [0] * len(pages), [0.0] * len(pages)

        def read(n: int, page: Page) -> None:
            page.next("spectrum")
            page.kinds.clear()
            begin = last = time.monotonic()
            while time.monotonic() - begin < 5:
                page.next("radio", "spectrum")
                if page.kinds[-1] == "radio":
                    longest[n], last = max(longest[n], time.monotonic() - last), time.monotonic()
            counts[n] = page.kinds.count("spectrum")
        readers = [threading.Thread(target=read, args=each) for each in enumerate(pages)]
        for reader in readers:
            reader.start()
        for reader in readers:
            reader.join()
        for rate, count, pause in zip((1, 2, 5, 10), counts, longest):
            self.assertLessEqual(count, 5 * rate + 2)
            self.assertGreater(count, 2.5 * rate)     # on a busy computer some are missing
            self.assertLess(pause, 2.5)

    def test_all_channels_at_once_and_the_same_work_only_once(self):
        self.radio()
        view = self.serve()
        pages = [self.page(f"channel={n % 3}&bins=256&rate=5") for n in range(6)]
        events = [page.next("spectrum") for page in pages]
        for n, event in enumerate(events):
            self.check(event, n % 3)
        self.assertEqual(len(view.spectra), 3)
        times = [{page.next("spectrum")["time"] for _ in range(5)} for page in pages[::3]]
        self.assertGreaterEqual(len(times[0] & times[1]), 2)

    def test_the_program_comes_and_goes(self):
        self.serve("--share", "0.5")
        with mock.patch.object(radio_view, "STANDSTILL", 0.5):
            page = self.page()
            waits = page.next("radio")
            self.assertEqual((waits["running"], waits["channels"], waits["seconds"]), (False, [], 0))
            self.assertIn("waiting for the program with the radio", waits["problem"])
            self.assertFalse(Path(self.memory).exists())        # the view does not make it, with another size than it should have
            for center, state, text in ((0.0, ENDED, "has ended"), (1e6, FAILED, "because of a problem"), (2e6, None, "stands still, or was killed"),
                                        (3e6, ENDED, "has ended")):
                radio = self.radio(center=center)
                event = page.next("radio", true=lambda event: event["running"])
                self.assertEqual((event["channels"][2]["center"], event["problem"]), (USUAL_BANDS[2] + center, None))
                self.check(page.next("spectrum", true=lambda event: event["center"] == USUAL_BANDS[0] + center), 0, center)
                radio.stop(state)
                event = page.next("radio", true=lambda event: not event["running"])
                self.assertIn(text, event["problem"])
                self.assertEqual(event["channels"][0]["center"], USUAL_BANDS[0] + center)
            for path in self.folder.iterdir():
                path.unlink()

    def test_all_of_an_event_is_about_the_same_moment(self):
        """The time goes on while an event is made. So the samples must not stand still for its first half only"""
        radio = self.radio()
        until(lambda: radio.rings[2].written > 20000)
        rings = radio_view.RingSet("bands", [str(self.folder / f"bands-{n}") for n in range(3)], self.memory)
        self.addCleanup(rings.close)
        rings.look()
        self.assertTrue(rings.runs)
        with mock.patch.object(radio_view, "STANDSTILL", 0):
            self.assertEqual((rings.runs, rings.trouble), (True, None))
            rings.look()
            self.assertFalse(rings.runs)
            self.assertIn("stands still", rings.trouble)

    def test_another_mode(self):
        """The rings of the other mode stay where they are when a program was killed"""
        self.serve()
        page = self.page("channel=2&bins=256&rate=10")
        for mode, state in (("wide", ENDED), ("bands", None), ("wide", None), ("bands", ENDED)):
            radio = self.radio(mode)
            event = page.next("radio", true=lambda event: event["running"] and event["mode"] == mode)
            self.assertEqual(len(event["channels"]), 1 if mode == "wide" else 3)
            event = page.next("spectrum", true=lambda event: event["channel"] == (0 if mode == "wide" else 2))
            if mode == "wide":
                self.assertEqual((event["center"], event["rate"], levels(event).argmax()), (USUAL_CENTER, 6.144e6, 128 + 16))
            else:
                self.check(event, 2)
            radio.stop(state)

    def test_wrong_memory(self):
        self.serve()
        page = self.page()
        radio = self.radio(memory="other")
        self.assertIn("there is no", page.next("radio", true=lambda event: event["problem"] and "waiting" not in event["problem"])["problem"])
        radio.stop()
        Path(self.memory).write_bytes(bytes(1000))
        radio = self.radio(memory="other")
        self.assertIn("are not in", page.next("radio", true=lambda event: event["problem"] and "there is no" not in event["problem"])["problem"])
        radio.stop()
        Path(self.memory).write_bytes(bytes(1 << 23))
        self.radio(memory="other")
        event = page.next("radio", true=lambda event: event["running"] and event["problem"])
        self.assertIn("all samples are 0", event["problem"])
        self.assertEqual(event["channels"][0]["level"], LOW)

    def test_memory_that_was_deleted(self):
        """The page is open all the time, and the old one is free although some rings in it do not go on"""
        self.serve()
        page = self.page()
        for mode in ("wide", "bands"):
            radio = self.radio(mode, size=1 << 24)
            page.next("radio", true=lambda event, mode=mode: event["running"] and event["mode"] == mode)
            radio.stop()
        Path(self.memory).unlink()
        self.radio()
        page.next("radio", true=lambda event: event["running"])
        until(lambda: f"{self.memory} (deleted)" not in Path("/proc/self/maps").read_text())
        page.next("spectrum")

    def test_who_does_not_read(self):
        """Others get their events in the meantime, nothing piles up, and after a while its place is free"""
        self.radio()
        with mock.patch.object(radio_view, "WAITING", 4096), mock.patch.object(radio_view.Handler, "timeout", 2.0):
            view = self.serve()
            lazy = []
            for _ in range(MOST_VIEWERS - 1):
                connection = socket.socket()
                self.addCleanup(connection.close)
                connection.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 2048)
                connection.connect(("127.0.0.1", self.port))
                connection.sendall(b"GET /events?bins=4096&rate=10 HTTP/1.1\r\nHost: localhost\r\n\r\n")
                lazy.append(connection)
            until(lambda: len(view.viewers) == len(lazy))
            page, most, longest, last = self.page(), 0, 0.0, time.monotonic()
            page.next("spectrum")
            end = time.monotonic() + LONG
            while len(view.viewers) > 1:
                self.assertLess(time.monotonic(), end)
                last = time.monotonic()
                page.next("spectrum")
                longest = max(longest, time.monotonic() - last)
                most = max([most, *(sum(map(len, viewer.events.values())) for viewer in list(view.viewers))])
            self.assertLess(longest, 1.5)
            self.assertLess(most, 20000)    # one spectrum and one event about the radio
            self.assertGreater(most, 10000)

    def test_too_many(self):
        self.radio()
        view = self.serve()
        pages = [self.page() for _ in range(MOST_VIEWERS)]
        code, headers, body = self.ask("GET", "/events")
        self.assertEqual((code, headers["Retry-After"]), (503, "5"))
        self.assertIn("8 pages", json.loads(body)["error"])
        self.assertIn(self.ask("GET", "/")[0], (200, 404))    # all else goes on
        with mock.patch.object(view, "publish"):    # The place is free at once, and not when something cannot be sent there
            pages[3].close()
            until(lambda: len(view.viewers) < MOST_VIEWERS)
        self.page().next("spectrum")

    def test_nobody_looks(self):
        """Then nothing is read, and the memory is not held"""
        self.radio()
        view = self.serve()
        page = self.page()
        page.next("spectrum")
        self.assertTrue(view.sets[0].rings)
        page.close()
        until(lambda: not view.sets[0].rings and not view.viewers)
        with mock.patch.object(radio_view.RingSet, "look", side_effect=AssertionError):
            time.sleep(0.3)
        self.page().next("spectrum")

    def test_after_an_error_of_its_own(self):
        self.radio()
        self.serve()
        page = self.page()
        page.next("spectrum")
        with mock.patch.object(radio_view.traceback, "print_exc") as told:
            with mock.patch.object(Spectrum, "take", side_effect=ArithmeticError):
                until(lambda: told.called)
            page.next("spectrum", true=lambda event: event["time"] > time.time() - 0.5)


class Gps(Served):
    PLACE = "GPRMC,{0},A,4807.03800,N,01131.00200,E,9.719,,291226,,,A", "GPGGA,{0},4807.03800,N,01131.00200,E,1,07,0.91,519.4,M,46.9,M,,"
    SKY = "GPGSV,1,1,03,05,41,090,44,07,03,200,,36,30,150,39,1", "GAGSV,1,1,01,11,80,010,48,7", "GNGSA,A,3,05,,,,,,,,,,,,1.2,0.9,0.8,1"

    def test_a_file_that_grows(self):
        path = self.folder / "radio.nmea"
        self.serve("--gps", path)
        page = self.page()
        self.assertEqual(page.next("gps"), {"heard": None, "position": None, "satellites": [], "satellites_age": None, "oscillator": None})
        with open(path, "w", encoding="ascii") as file:
            def say(*texts, end: str = "") -> None:
                file.write("".join(map(sentence, texts)) + end)
                file.flush()
            say("GPRMC,,V,,,,,,,,,", "GPGGA,,,,,,0,00,99.99,,,,,,")
            event = page.next("gps", true=lambda event: event["heard"] is not None)
            self.assertEqual((event["position"], event["satellites"], event["satellites_age"]), (None, [], None))
            self.assertLess(event["heard"], 5)
            say(*(text.format("101500.50") for text in self.PLACE), *self.SKY, "PDSPC,101500.00,-0.6640,10", end="$GPRMC,1015")
            event = page.next("gps", true=lambda event: event["position"])
            self.assertEqual(event["position"], {"latitude": 48.1173, "longitude": 11.5167, "height": 519.4, "hdop": 0.91, "used": 7, "speed": 5.0,
                                                 "time": "2026-12-29T10:15:00.500Z"})
            self.assertEqual(event["satellites"], [
                {"system": "GPS", "name": "G05", "cn0": 44, "elevation": 41, "azimuth": 90, "used": True},
                {"system": "GPS", "name": "G07", "cn0": None, "elevation": 3, "azimuth": 200, "used": False},
                {"system": "Galileo", "name": "E11", "cn0": 48, "elevation": 80, "azimuth": 10, "used": False},
                {"system": "SBAS", "name": "S23", "cn0": 39, "elevation": 30, "azimuth": 150, "used": False}])
            self.assertEqual(event["oscillator"], -0.664)
            self.assertLess(event["satellites_age"], 5)
            # The rest of the sentence that was not complete
            text = sentence("GPRMC,101501.00,V,,,,,,,291226,,")
            file.write(text[len("$GPRMC,1015"):])
            file.flush()
            self.assertEqual(len(page.next("gps", true=lambda event: event["position"] is None)["satellites"]), 4)
        # Another file, as after usrp_source was started with an empty one
        path.unlink()
        path.write_text("".join(sentence(text.format("101600.00")) for text in self.PLACE))
        event = page.next("gps", true=lambda event: event["position"])
        self.assertEqual((event["satellites"], event["oscillator"]), ([], None))

    def test_only_other_sentences(self):
        """A receiver without an antenna still talks. So each thing has an age of its own"""
        path = self.folder / "radio.nmea"
        self.serve("--gps", path)
        page = self.page()
        with open(path, "w", encoding="ascii") as file, mock.patch.multiple(radio_view, SILENT=2.5, OLD=2.5):
            def say(*texts) -> None:
                file.write("".join(map(sentence, texts)))
                file.flush()
            for kept, others in (("satellites", self.SKY), ("oscillator", ["PDSPC,101600.00,-0.6640,10"]),
                                 ("position", [text.format("101700.00") for text in self.PLACE])):
                say(*(text.format("101500.50") for text in self.PLACE), *self.SKY, "PDSPC,101500.00,-0.6640,10")
                kinds = {"position", "satellites", "oscillator"}
                page.next("gps", true=lambda event, kinds=kinds: all(event[kind] for kind in kinds))
                end = time.monotonic() + LONG
                while True:
                    event = page.next("gps")
                    if {kind for kind in kinds if event[kind]} == {kept}:
                        break
                    self.assertLess(time.monotonic(), end)
                    say(*others)

    def test_an_old_file(self):
        """Where somebody was yesterday is not where he is"""
        path = self.folder / "radio.nmea"
        path.write_text("".join(sentence(text.format("101600.00")) for text in (*self.PLACE, *self.SKY)) * 2000)
        os.utime(path, (time.time() - 9000,) * 2)
        self.serve("--gps", path)
        event = self.page().next("gps")
        self.assertAlmostEqual(event["heard"], 9000, delta=LONG)
        self.assertEqual((event["position"], event["satellites"]), (None, []))


class Settings(Served):
    """With the radio of the demonstration, which has a control socket"""

    def setUp(self):
        super().setUp()
        self.fake = FakeRadio(self.folder, 1 << 25, pauses=(0.3, 0.6), seed=1)
        self.addCleanup(lambda: self.fake.ends.is_set() or self.fake.close())

    def serve(self, *options) -> View:
        return super().serve("--rings", self.fake.rings_file, "--wide", self.fake.wide_file, "--control", self.fake.control, *options)

    def settings(self) -> list:
        return [self.fake.settings[name] for name in ("mode", "center", "band0", "band1", "band2", "gain")]

    def test_changes(self):
        self.serve()
        page = self.page("channel=1&bins=1024&rate=10")
        event = page.next("radio", true=lambda event: event["control"])
        names = "running", "mode", "center", "rate", "gain", "gain_range", "center_range", "bits", "bands", "changing", "problem"
        self.assertEqual([event[name] for name in names],
                         [True, "bands", 1582500000, 61440000, 50, [0, 76], [70000000, 6000000000], 8, list(USUAL_BANDS), False, None])
        # The center alone: the bands move with it
        self.assertEqual(self.post({"center": 1590e6}), (200, {"ok": True}))
        self.assertEqual(self.settings(), ["bands", 1590e6, *(band + 7.5e6 for band in USUAL_BANDS), 50])
        self.assertTrue(page.next("radio", true=lambda event: event["changing"])["changing"])
        event = page.next("radio", true=lambda event: event["running"] and not event["changing"])
        self.assertEqual((event["center"], event["channels"][1]["center"], event["problem"]), (1590000000, 1568598000, None))
        page.next("spectrum", true=lambda event: event["center"] == 1568598000)
        # One band, then the center with another band: what is not given keeps its distance
        self.assertEqual(self.post({"bands": [None, 1570e6, None]})[0], 200)
        self.assertEqual(self.settings(), ["bands", 1590e6, USUAL_BANDS[0] + 7.5e6, 1570e6, USUAL_BANDS[2] + 7.5e6, 50])
        self.assertEqual(self.post({"center": USUAL_CENTER, "bands": [1580e6, None, None], "mode": None})[0], 200)
        self.assertEqual(self.settings(), ["bands", USUAL_CENTER, 1580e6, 1562.5e6, USUAL_BANDS[2], 50])
        # The gain does not end the rings, and what is the same as before changes nothing
        number = self.fake.number
        self.assertEqual(self.post({"gain": 40.5})[0], 200)
        self.assertEqual(self.post({"mode": "bands", "center": USUAL_CENTER, "bands": [1580e6, 1562.5e6, USUAL_BANDS[2]], "gain": 40.5})[0], 200)
        self.assertEqual((self.fake.number, self.fake.settings["gain"]), (number, 40.5))
        page.next("radio", true=lambda event: event["gain"] == 40.5)
        # Everything together
        self.assertEqual(self.post({"mode": "wide", "center": 2440e6, "bands": [2430e6, 2440e6, 2450e6], "gain": 60})[0], 200)
        self.assertEqual((self.settings(), self.fake.number), (["wide", 2440e6, 2430e6, 2440e6, 2450e6, 60], number + 1))
        event = page.next("radio", true=lambda event: event["running"] and event["mode"] == "wide")
        self.assertEqual((event["bands"], len(event["channels"])), ([2430000000, 2440000000, 2450000000], 1))
        self.assertEqual(page.next("spectrum", true=lambda event: event["rate"] == 61.44e6)["center"], 2440e6)

    def test_refused(self):
        self.serve()
        before = self.settings()
        for wanted, text in (({"center": 60e6}, "from 70 to 6000 MHz, and not 60"), ({"center": "1e9"}, "has to be a number"),
                             ({"center": True}, "has to be a number"), ({"center": float("nan")}, "has to be a number"),
                             ({"center": 1e400}, "has to be a number"),
                             ({"center": 10 ** 400}, "has to be a number"), ({"gain": 77}, "from 0 to 76 dB"),
                             ({"gain": -1}, "from 0 to 76 dB"), ({"mode": "both"}, "bands or wide"), ({"mode": ["wide"]}, "bands or wide"),
                             ({"mode": {}}, "bands or wide"), ({"bands": [1.5e9, None]}, "list of three"), ({"bands": 5}, "list of three"),
                             ({"bands": [None, "x", None]}, "subchannel 1 has to be a number"),
                             ({"bands": [1550e6, None, None]}, "from 1559.460 to 1605.540 MHz while the radio is at 1582.500 MHz, and not 1550.000"),
                             ({"center": 1700e6, "bands": [None, 1582e6, None]}, "subchannel 1 can be from 1671.840"), ({}, "nothing to set"),
                             ({"center": None}, "nothing to set"), ({"antenna": "RX2"}, "no setting 'antenna'"), ({"gain": 40, "x\n": 1}, "no setting")):
            with self.subTest(wanted=wanted):
                code, answer = self.post(wanted)
                self.assertEqual(code, 400)
                self.assertIn(text, answer["error"])
        # By the radio itself
        self.fake.refuse = "the radio has another frequency than it should"
        self.assertEqual(self.post({"center": 1590e6}), (409, {"error": "the radio has another frequency than it should"}))
        self.assertEqual(self.settings(), before)
        page = self.page()
        event = page.next("radio", true=lambda event: event["control"] and event["running"])
        self.assertEqual((event["center"], event["changing"]), (1582500000, False))
        page.next("spectrum", true=lambda event: event["center"] == USUAL_BANDS[0])

    def test_only_one_at_a_time(self):
        self.serve()
        page, first = self.page(), []
        page.next("radio", true=lambda event: event["control"])
        self.fake.pauses = (1.5, 1.5)
        thread = threading.Thread(target=lambda: first.append(self.post({"center": 1590e6})))
        thread.start()
        page.next("radio", true=lambda event: event["changing"])
        self.assertEqual(self.post({"gain": 10}), (409, {"error": "another change is on its way"}))
        thread.join()
        self.assertEqual((first, self.fake.settings["gain"]), ([(200, {"ok": True})], 50))
        self.assertEqual(self.post({"gain": 10})[0], 200)

    def test_only_to_look(self):
        self.serve("--view-only")
        event = self.page().next("radio", true=lambda event: event["center"])
        self.assertEqual((event["control"], event["center"], event["gain"]), (False, 1582500000, 50))
        code, answer = self.post({"gain": 10})
        self.assertEqual((code, self.fake.settings["gain"]), (403, 50))
        self.assertIn("--view-only", answer["error"])

    def test_the_socket_goes_away(self):
        self.serve()
        page = self.page()
        page.next("radio", true=lambda event: event["control"])
        self.fake.close()
        event = page.next("radio", true=lambda event: not event["control"])
        self.assertEqual((event["center"], event["channels"][0]["center"]), (None, USUAL_BANDS[0]))
        self.assertEqual(self.post({"gain": 10})[0], 409)
        self.fake = FakeRadio(self.folder, 1 << 25, seed=2)
        self.assertEqual(page.next("radio", true=lambda event: event["control"] and event["running"])["problem"], None)
        self.assertEqual(self.post({"gain": 10})[0], 200)

    def test_without_a_control_socket(self):
        Served.serve(self, "--rings", self.fake.rings_file)
        event = self.page().next("radio")
        self.assertEqual((event["running"], event["control"], event["center"], event["rate"]), (True, False, None, 61.44e6))
        code, answer = self.post({"gain": 10})
        self.assertEqual(code, 409)
        self.assertIn("--control", answer["error"])


class Answers(Folder):
    """Programs at the control socket that do not do what they should"""
    GOOD = ("ok mode=bands center=1582500000 rate=61440000 gain=50 least_gain=0 most_gain=76 least_center=70000000 most_center=6000000000 bits=8 antenna=RX2 "
            "band0=1575420000 band1=1561098000 band2=1601718750 number=3 busy=0 later=more")

    def control(self, *answers) -> Control:
        """answers: bytes for each connection, one after the other. None: nothing, but the connection stays"""
        path, listener = str(self.folder / f"control-{len(list(self.folder.iterdir()))}"), socket.socket(socket.AF_UNIX)
        listener.bind(path)
        listener.listen(4)
        self.addCleanup(listener.close)
        kept = []

        def work() -> None:
            for answer in answers:
                connection, _ = listener.accept()
                kept.append(connection)
                connection.recv(1000)
                if answer is not None:
                    connection.sendall(answer)
                    connection.close()
        threading.Thread(target=work, daemon=True).start()
        self.addCleanup(lambda: [connection.close() for connection in kept])
        return Control(path, lambda: None)

    def test_state(self):
        state = State.of(self.GOOD)
        self.assertEqual((state.mode, state.center, state.bands, state.gain, state.busy), ("bands", 1582500000, [1575420000, 1561098000, 1601718750], 50.0, 0))
        for line in ("", "ok", "error no", self.GOOD.replace("gain=50 ", ""), self.GOOD.replace("center=1582500000", "center=x"),
                     self.GOOD.replace("mode=bands", "mode=x")):
            with self.assertRaises(ValueError):
                State.of(line)

    def test_what_it_says(self):
        good = self.GOOD.encode() + b"\n"
        with mock.patch.object(radio_view, "CHANGE_TIME", 0.3), mock.patch.object(radio_view, "STATE_TIME", 0.3):
            for answers, text in (((good, b"error the radio does not like it\n"), "^the radio does not like it$"),
                                  ((good, b""), "has ended before it answered"), ((good, b"ok mode"), "has ended before it answered"),
                                  ((good, None), "has not answered for"), ((None,), "no program with a radio answers"),
                                  ((b"",), "no program with a radio answers"), ((b"x" * 9999,), "no program with a radio answers"),
                                  ((good, b"error\n"), "has refused it"), ((good, b"what?\n"), "has refused it")):
                with self.subTest(answers=answers):
                    control = self.control(*answers)
                    with self.assertRaisesRegex(Refused, text) as caught:
                        control.change({"gain": 10})
                    self.assertEqual((caught.exception.code, control.changing), (409, False))
            control = self.control(good, None)
            control.look()
            self.assertEqual((control.state.center, control.problem), (1582500000, None))
            control.look()
            self.assertIsNone(control.state)
            self.assertIn("no program with a radio answers", control.problem)

    @unittest.skipIf(os.geteuid() == 0, "root may do everything")
    def test_socket_of_another_user(self):
        control = self.control(None)
        os.chmod(control.path, 0)       # as if it belonged to somebody else
        control.look()
        self.assertIn("belongs to another user", control.problem)
        with self.assertRaisesRegex(Refused, "belongs to another user"):
            control.change({"gain": 10})


class Program(Folder):
    def start(self, *command) -> subprocess.Popen:
        program = subprocess.Popen([sys.executable, "-u", "-m", *map(str, command)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                   env=os.environ | {"OPENBLAS_NUM_THREADS": "1"}, cwd=Path(__file__).resolve().parents[1])
        self.addCleanup(program.communicate)
        self.addCleanup(program.kill)
        return program

    @staticmethod
    def port(program: subprocess.Popen) -> int:
        for line in program.stdout:
            if found := re.search(r"http://127\.0\.0\.1:(\d+)/", line):
                return int(found[1])
        raise AssertionError(program.stderr.read())

    def test_it_ends(self):
        radio = Radio(self.folder)
        self.addCleanup(radio.stop)
        for number in (signal.SIGTERM, signal.SIGINT):
            view = self.start("dsp_coproc_python.radio_view_1_0", "--listen", "127.0.0.1:0", "--memory", self.memory, "--rings", self.folder / "bands")
            port = self.port(view)
            page = Page(port)
            self.addCleanup(page.close)
            page.next("spectrum")
            self.assertEqual(os.getpriority(os.PRIO_PROCESS, view.pid), min(19, os.getpriority(os.PRIO_PROCESS, 0) + 10))
            second = self.start("dsp_coproc_python.radio_view_1_0", "--listen", f"127.0.0.1:{port}", "--memory", self.memory)
            _, problems = second.communicate(timeout=LONG)
            self.assertEqual(second.returncode, 1)
            self.assertIn("cannot listen", problems)
            view.send_signal(number)
            _, problems = view.communicate(timeout=LONG)
            self.assertEqual((view.returncode, problems), (0, ""))
            with self.assertRaises((EOFError, OSError)):
                page.next("nothing")

    def test_two_signals_at_once(self):
        """As with Ctrl+C on the demonstration. The second one may get to another thread while Python has not handled the first one"""
        views = [self.start("dsp_coproc_python.radio_view_1_0", "--listen", "127.0.0.1:0", "--memory", self.memory) for _ in range(8)]
        for view in views:
            self.port(view)
            view.send_signal(signal.SIGINT)
            view.send_signal(signal.SIGTERM)
        for view in views:
            _, problems = view.communicate(timeout=LONG)
            self.assertEqual((view.returncode, problems), (0, ""))

    def test_without_a_compiler(self):
        """It says so at once, and not when somebody opens the page"""
        for compiler in ("false", "/nothing/here"):
            with mock.patch.dict(os.environ, CC=compiler):
                view = self.start("dsp_coproc_python.radio_view_1_0", "--listen", "127.0.0.1:0", "--memory", self.memory)
            output, problems = view.communicate(timeout=LONG)
            self.assertEqual((view.returncode, output), (1, ""))
            self.assertRegex(problems, "^radio_view: cannot compile the code that reads the samples: .*\n$")

    def test_wrong_options(self):
        for listen in ("8080", "localhost:8080", "127.0.0.1", "127.0.0.1:x", "127.0.0.1:70000", "::1", ":8080"):
            with self.subTest(listen=listen), mock.patch("sys.stderr"), self.assertRaises(SystemExit) as caught:
                read_arguments(["--listen", listen, "--memory", "x"])
            self.assertEqual(caught.exception.code, 2)
        self.assertEqual(vars(read_arguments(["--listen", "[::1]:80", "--memory", "x"]))["address"], "::1")

    def test_demonstration(self):
        """It starts with one command, has something of everything, and leaves nothing behind"""
        demo = self.start("dsp_coproc_python.radio_view_demo_1_0", "--listen", "127.0.0.1:0", "--bytes", 1 << 25)
        page = Page(self.port(demo), "channel=0&bins=1024&rate=5")
        self.addCleanup(page.close)
        view, = Path(f"/proc/{demo.pid}/task/{demo.pid}/children").read_text().split()
        options = Path(f"/proc/{view}/cmdline").read_text().split("\0")
        folder = Path(options[options.index("--memory") + 1]).parent
        self.assertTrue(folder.exists())
        self.assertTrue(page.next("radio", true=lambda event: event["running"] and event["control"])["seconds"])
        spectrum = page.next("spectrum")
        self.assertGreater(levels(spectrum).max(), levels(spectrum)[512 - 400:512 + 400].min() + 8)
        self.assertLess(levels(spectrum)[[0, -1]].max(), levels(spectrum)[512] - 8)      # the shape of the filter
        event = page.next("gps", true=lambda event: event["position"] and event["satellites"] and event["oscillator"])
        self.assertAlmostEqual(event["position"]["latitude"], 48.1173, delta=1e-3)
        self.assertEqual({satellite["system"] for satellite in event["satellites"]}, {"GPS", "GLONASS", "Galileo", "BeiDou", "QZSS", "SBAS"})
        demo.send_signal(signal.SIGTERM)
        _, problems = demo.communicate(timeout=LONG)
        self.assertEqual((demo.returncode, problems), (0, ""))
        self.assertFalse(folder.exists())
        self.assertFalse(Path(f"/proc/{view}").exists())


if __name__ == "__main__":
    unittest.main()
