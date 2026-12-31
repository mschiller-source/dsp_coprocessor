# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Rings of samples over a network, with send_samples and receive_samples: every sample and every gap is right on the other side, whatever happens to
the connection and to the programs"""
import contextlib
import fcntl
import json
import os
import pty
import re
import select
import signal
import socket
import struct
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Callable, Optional
from unittest import mock

import numpy as np

from dsp_coproc_python.c_library_1_0 import SOFTWARE
from dsp_coproc_python.gnss import drive_receiver_1_0
from dsp_coproc_python.gnss.front_end_1_0 import BANDS
from dsp_coproc_python.sample_ring_1_0 import ENDED, FAILED, KNOWN_GAPS, RUNS, SampleRing
from dsp_coproc_python.test_record_samples_1_0 import BATCH, CENTERS, UNIT, Radio, samples, stands_still

# An 80th of the rates of a radio. So the rings hold seconds, and it does not matter if a test has to wait for a processor
RATES, PAUSE = (192e3, 64e3, 128e3), 0.02
MEMORY = 1 << 23  # bytes, 5.4 s
LONG = 30         # seconds that anything may take before it counts as broken
HOST, STRANGER = "127.0.0.1", "127.0.0.2"
HELLO, REQUEST, START, SAMPLES, GAP, END, ALIVE = range(1, 8)
HAS_NO_SAMPLES, IS_BUSY = 3, 4  # `count` of HELLO, besides the states of a ring


def until(true: Callable, seconds: float = LONG) -> None:
    end = time.monotonic() + seconds
    while not true():
        if time.monotonic() > end:
            raise AssertionError("it takes too long")
        time.sleep(0.005)


def check_of(data: bytes) -> int:
    """`check` of a message, as sample_message_1_0.h describes it. data: with zeros in its place"""
    a, check = np.zeros(8, np.uint32), 0
    for words in np.frombuffer(data + bytes(-len(data) % 32), "<u4").reshape(-1, 8) * np.uint32(0x85EBCA77):
        a += words
        a = (a << np.uint32(13) | a >> np.uint32(19)) * np.uint32(0x9E3779B1)
    for value in a:
        check = (check ^ int(value)) * 0x9E3779B1 % (1 << 32)
        check ^= check >> 15
    return check


def message(kind: int, data: bytes = b"", ring: int = 0, **fields) -> bytes:
    """With any values, but the right check. fields: also magic, bytes, and all others"""
    names = ("first", "count", "newest", "by_radio", "unlisted", "unused")
    head = struct.pack("<HHI6Q", kind, ring, fields.get("bytes", len(data)), *(fields.get(name, 0) for name in names))
    magic = struct.pack("<I", fields.get("magic", 0x4D706D53))
    return magic + struct.pack("<I", check_of(magic + bytes(4) + head + data) ^ fields.get("wrong", 0)) + head + data


def take(connection: socket.socket) -> Optional[tuple]:
    """The next message: kind, ring, first, count, its data, `unlisted` and `by_radio`. None at the end"""
    def get(count: int) -> bytes:
        data = b""
        while len(data) < count:
            part = connection.recv(count - len(data))
            if not part:
                raise EOFError
            data += part
        return data

    try:
        head = get(64)
        magic, check, kind, ring, size, first, count, _, by_radio, unlisted = struct.unpack("<IIHHI5Q", head[:56])
        data = get(size)
    except (EOFError, ConnectionResetError):
        return None
    if magic != 0x4D706D53 or check != check_of(head[:4] + bytes(4) + head[8:] + data):
        raise AssertionError("a wrong message")
    return kind, ring, first, count, data, unlisted, by_radio


def ring_of_sender(rate=64000.0, center=1.5e9, begin=2.0, capacity=1 << 20, repeat=4096, bits=8, size=2, connector=0):
    return struct.pack("<3dQ4I2Q16s", rate, center, begin, capacity, repeat, bits, size, connector, 77, 78, b"boot")


def answer_to(listener: socket.socket, *messages, then: Optional[list] = None) -> Optional[tuple]:
    """To the next connection. then: what comes after the receiver has asked for samples. Returns its question, or None if it has none"""
    asked = None
    while True:
        connection, _ = listener.accept()
        with connection:
            connection.settimeout(LONG)
            with contextlib.suppress(OSError):  # it has gone already
                connection.sendall(b"".join(messages))
                if then is not None:
                    asked = take(connection)
                    connection.sendall(b"".join(then))
            while (more := take(connection)) is not None:
                asked = asked or more
        if then is None or asked is not None:  # else it did not want to wait so long, and comes again
            return asked


class Upstairs(Radio):
    """The program with the radio, which knows what it has lost"""

    def __init__(self, folder: Path, **others):
        super().__init__(folder, **{"rates": RATES, "size": MEMORY} | others)
        self.gaps = [[], [], []]

    def lose(self, ring: int, count: int) -> None:
        self.gaps[ring].append((self.rings[ring].written, count))
        self.rings[ring].lost(count)

    def lost(self, batches: int = 1) -> None:
        with self.lock:
            for n, batch in enumerate(BATCH):
                self.lose(n, batches * batch)

    def running(self, pause: float = PAUSE, step: Optional[Callable] = None):
        return super().running(pause, step)


class Proxy:
    """Between the two programs. It passes everything on, and what it does besides that can change at any time"""

    def __init__(self, port: int):
        self.target, self.listener = port, socket.create_server((HOST, 0))
        self.listener.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 16)
        self.port = self.listener.getsockname()[1]
        self.still = False       # nothing gets through, but nobody hears that
        self.pace = None         # bytes a second from the sender
        self.fault = None        # of the next connection, see strike()
        self.connections = 0
        self.ends, self.threads, self.sockets = False, [], []
        self._start(self._accept)

    def _start(self, work: Callable, *arguments) -> None:
        self.threads.append(threading.Thread(target=work, args=arguments))
        self.threads[-1].start()

    def _accept(self) -> None:
        self.listener.settimeout(0.05)
        while not self.ends:
            try:
                receiver, _ = self.listener.accept()
            except TimeoutError:
                continue
            sender = socket.socket()
            self.sockets += [receiver, sender]
            sender.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 16)  # not much more than a network has on its way
            try:
                sender.connect((HOST, self.target))
            except OSError:
                self._cut(receiver)
                continue
            self.connections += 1
            self._start(self._pass_on, sender, receiver, True, self.fault)
            self._start(self._pass_on, receiver, sender, False, None)

    def _pass_on(self, source: socket.socket, to: socket.socket, down: bool, fault: Optional[tuple]) -> None:
        source.settimeout(0.05)
        passed = 0
        try:
            while not self.ends:
                if self.still:
                    time.sleep(0.01)
                    continue
                with contextlib.suppress(TimeoutError):
                    data = source.recv(min(1 << 14, max(1, fault[0] - passed)) if fault else 1 << 14)
                    if not data:
                        break
                    if self.pace and down:
                        time.sleep(len(data) / self.pace)
                    if fault and passed >= fault[0]:
                        data, fault, self.fault = fault[1](data), None, None
                    passed += len(data)
                    to.sendall(data)
        except OSError:
            pass
        self._cut(source, to)

    @staticmethod
    def _cut(*connections) -> None:
        for connection in connections:
            with contextlib.suppress(OSError):
                connection.shutdown(socket.SHUT_RDWR)

    def cut(self) -> None:
        self._cut(*self.sockets[-2:])

    def strike(self, size: int, what: Callable) -> None:
        """Ends the connection. After so many bytes from the sender in the next one, what(some bytes) returns those that go on in their place"""
        self.fault = size, what
        self.cut()
        until(lambda: self.fault is None)

    def close(self) -> None:
        self.ends = True
        self.cut()
        for thread in self.threads:
            thread.join()
        for connection in (self.listener, *self.sockets):
            connection.close()


def setUpModule():
    folder = tempfile.TemporaryDirectory()
    unittest.addModuleCleanup(folder.cleanup)
    subprocess.run(["make", "-s", "-C", str(SOFTWARE / "sample_ring"), f"BUILD={folder.name}"], check=True)
    Case.programs = Path(folder.name)


class Case(unittest.TestCase):
    programs: Path

    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir="/dev/shm")
        self.addCleanup(folder.cleanup)
        self.up, self.down = Path(folder.name) / "up", Path(folder.name) / "down"
        self.up.mkdir()
        self.down.mkdir()

    def radio(self, **others) -> Upstairs:
        radio = Upstairs(self.up, **others)
        self.addCleanup(radio.close)
        return radio

    def start(self, *command, closed: str = "", **others) -> subprocess.Popen:
        """closed: for the shell, such as >&-"""
        shell = ["sh", "-c", f'exec "$@" {closed}', "sh"] if closed else []
        program = subprocess.Popen([*shell, str(self.programs / command[0]), *map(str, command[1:])],
                                   **{"stdout": subprocess.PIPE, "stderr": subprocess.PIPE, "text": True} | others)
        self.addCleanup(program.communicate)
        self.addCleanup(program.kill)
        return program

    def send(self, *options, port: int = 0, rings: int = 3, host: str = HOST, source: str = HOST) -> tuple:
        """The program, and the port where it listens"""
        program = self.start("send_samples", "--memory", self.up / "memory", "--listen", f"{host}:{port}", "--from", source, *options,
                             *(self.up / f"ring-{n}" for n in range(rings)))
        return program, int(re.fullmatch(r"listens on .* port (\d+)\n", program.stdout.readline())[1])

    def receive(self, port: int, *options, size: int = MEMORY, host: str = HOST) -> subprocess.Popen:
        return self.start("receive_samples", "--memory", self.down / "memory", "--bytes", size, "--ring", self.down / "ring", *options, f"{host}:{port}")

    def ended(self, program: subprocess.Popen, code: int = 0) -> tuple:
        output, problems = program.communicate(timeout=LONG)
        self.assertEqual(program.returncode, code, output + problems)
        return output, problems

    def stopped(self, program: subprocess.Popen, code: int = 0) -> tuple:
        program.send_signal(signal.SIGTERM)
        return self.ended(program, code)

    def proxy(self, port: int) -> Proxy:
        proxy = Proxy(port)
        self.addCleanup(proxy.close)
        return proxy

    def rings(self, number: int = 3) -> list:
        """Those on the other side, when they are there"""
        paths = [self.down / (f"ring-{n}" if number > 1 else "ring") for n in range(number)]
        until(lambda: all(path.exists() for path in paths))
        rings = [SampleRing.open(str(path), str(self.down / "memory")) for path in paths]
        for ring in rings:
            self.addCleanup(ring.close)
        return rings

    def first(self, radio: Upstairs, ring: SampleRing, n: int) -> int:
        """The sample of the radio that is number 0 on the other side"""
        place = (ring.begin - radio.rings[n].begin) * ring.rate
        self.assertAlmostEqual(place, round(place), places=3)
        self.assertEqual(round(place) % 4, 0)
        return round(place)

    def arrived(self, radio: Upstairs, rings: list, but: int = 0) -> None:
        """Waits until all that the radio has now is there, but for so many samples of each ring"""
        for n, ring in enumerate(rings):
            end = radio.rings[n].written - self.first(radio, ring, n) - but
            until(lambda ring=ring, end=end: ring.written >= end)

    def check(self, radio: Upstairs, rings: list, exact: bool = True) -> list:
        """All that is in the rings is what the radio had, and zeros where the list says so.
        exact: nothing is missing besides what the radio has lost, and the lists are the same. Else, the seconds that are missing besides that"""
        self.assertEqual(len({ring.begin for ring in rings}), 1)
        late = []
        for n, ring in enumerate(rings):
            source, first = radio.rings[n], self.first(radio, ring, n)
            self.assertEqual((ring.rate, ring.center, ring.bits, ring.repeat, ring.connector),
                             (source.rate, source.center, source.bits, source.repeat, source.connector))
            begin, end = max(0, ring.written - ring.capacity), ring.written
            got = np.concatenate([ring.read(start, min(ring.repeat, end - start)) for start in range(begin, end, ring.repeat)]).reshape(-1, 2)
            gaps = [(max(0, start - first), min(end, start + count - first)) for start, count in radio.gaps[n]]
            gaps, there = [(start, stop - start) for start, stop in gaps if stop > start], [tuple(gap) for gap in ring.gaps()]
            missing = np.zeros(end, bool)
            if exact:
                self.assertEqual(there, gaps[-KNOWN_GAPS:])
                self.assertEqual(ring.missing, (len(gaps), sum(count for _, count in gaps)))
            else:
                self.assertEqual(ring.missing, (len(there), sum(count for _, count in there)))
            for start, count in gaps if exact else there:
                self.assertFalse(missing[start:start + count].any())  # each only once
                missing[start:start + count] = True
            expected = samples(first + begin, end - begin, ring.bits).reshape(-1, 2)
            expected[missing[begin:]] = 0
            np.testing.assert_array_equal(got, expected)
            for start, count in gaps:
                self.assertTrue(missing[start:start + count].all())
                missing[start:start + count] = False
            late.append(missing.sum() / ring.rate)
        return late

    def numbers(self, output: str) -> dict:
        """What the last line about the losses says"""
        found = re.findall(r"(\d+) s: (\w[\w ]*), up to (\d+\.\d+) s behind, and the rings (?:of the sender )?hold (\d+\.\d) s; lost by the radio "
                           r"(\d+\.\d{4}) s in (\d+) gaps, by the network (\d+\.\d{4}) s in (\d+) gaps; (\d+) connections(?:, (\d+) refused)?"
                           r"(?:; the places of \d+ more gaps of the radio are not known)?\n", output)
        self.assertTrue(found, output)
        names = ("seconds", "state", "behind", "holds", "radio", "radio_gaps", "network", "network_gaps", "connections", "refused")
        return {name: value if name == "state" else float(value or 0) for name, value in zip(names, found[-1])}


class Asks(Case):
    """For tests that take the place of the receiver"""

    def ask(self, port: int, places: list) -> socket.socket:
        """As a receiver that goes on with these samples. The sender may not have noticed yet that the connection before this one is over"""
        while True:
            connection = socket.create_connection((HOST, port), timeout=LONG)
            self.addCleanup(connection.close)
            kind, number, _, state = take(connection)[:4]
            if (number, state) != (0, IS_BUSY):
                break
            connection.close()
            time.sleep(0.02)
        self.assertEqual((kind, number), (HELLO, len(places)))
        connection.sendall(message(REQUEST, struct.pack(f"<{number}Q", *places), number, first=1, count=1))
        self.assertEqual(take(connection)[0], START)
        return connection

    def follow(self, connection: socket.socket, radio: Upstairs, places: list) -> tuple:
        """Takes all that there is, and moves the places on. For each ring: gaps, samples that came as zeros without being in one, and the sum of `unlisted`"""
        lost = [np.array(gaps, np.int64).reshape(-1, 2) for gaps in radio.gaps]
        gaps, zeros, unlisted, said = [[], [], []], [0, 0, 0], [0, 0, 0], 0.0
        while any(place < ring.written for place, ring in zip(places, radio.rings)):
            if time.monotonic() - said > 0.3:
                connection.sendall(message(ALIVE))
                said = time.monotonic()
            kind, ring, first, count, data, more, _ = take(connection)
            if kind == ALIVE:
                continue
            self.assertEqual(first, places[ring])
            places[ring] += count
            if kind == GAP:
                gaps[ring].append((first, count))
                unlisted[ring] += more
                continue
            numbers, expected = np.arange(first, first + count), samples(first, count, 8).reshape(-1, 2) >> 8
            at = np.searchsorted(lost[ring][:, 0], numbers, "right") - 1
            missing = (at >= 0) & (numbers < lost[ring][at].sum(axis=1)) if len(lost[ring]) else np.zeros(count, bool)
            expected[missing] = 0
            zeros[ring] += int(missing.sum())
            np.testing.assert_array_equal(np.frombuffer(data, np.int8).reshape(-1, 2), expected)
        return gaps, zeros, unlisted

    @staticmethod
    def many_gaps(radio: Upstairs, count: int) -> None:
        """Slowly enough for the ring to remember them until the sender has seen them, if it runs"""
        for number in range(count):
            for n, unit in enumerate(UNIT):
                radio.rings[n].write(samples(radio.rings[n].written, unit, 8))
                radio.lose(n, int(unit))
            if number % 100 == 0:
                time.sleep(0.01)


class Way(Asks):
    """Nothing happens to the connection"""

    def test_three_rings(self):
        """All of it, up to the last sample of each ring, although they are not equally far when it begins and when it ends"""
        radio = self.radio()
        for ring, count in zip(radio.rings, (1001, 3, 4999)):
            ring.write(samples(0, count, 8))
        with radio.running():
            sender, port = self.send("--report", 0.2)
            receiver = self.receive(port, "--report", 0.2)
            rings = self.rings()
            for batches in (1, 5):
                time.sleep(0.2)
                radio.lost(batches)
            time.sleep(0.2)
            for n, ring in enumerate(radio.rings):  # in the middle of a unit, and two that are really one
                with radio.lock:
                    ring.write(samples(ring.written, 5, 8))
                    radio.lose(n, 3 + n)
                    radio.lose(n, 4)
                    ring.write(samples(ring.written, 7 + n, 8))
            time.sleep(0.2)
        for n, ring in enumerate(radio.rings):
            ring.write(samples(ring.written, 1000 * n + 13, 8))
        radio.lose(1, 20000)  # as the last ones
        radio.end()
        output, problems = self.ended(receiver, 4)
        self.assertEqual(problems, "")
        self.assertIn("\nthe program with the radio has ended\n", output)
        self.arrived(radio, rings)
        self.check(radio, rings)
        self.assertEqual([ring.state for ring in rings], [ENDED] * 3)
        for text in (output, self.stopped(sender)[0]):
            said = self.numbers(text)
            self.assertEqual((said["holds"], said["radio_gaps"], said["network"], said["network_gaps"], said["connections"]), (5.4, 5, 0, 0, 1))
            self.assertAlmostEqual(said["radio"], (6 * BATCH[1] + 8 + 20000) / RATES[1], places=3)
        self.assertEqual(sorted(path.name for path in self.down.iterdir()), ["memory", "ring-0", "ring-1", "ring-2"])

    def test_16_bits(self):
        radio = self.radio(bits=12)
        with radio.running():
            _, port = self.send()
            receiver = self.receive(port, "--seconds", 0.7)
            rings = self.rings()
            radio.lost()
            output, _ = self.ended(receiver)
        self.check(radio, rings)
        self.assertEqual([ring.state for ring in rings], [ENDED] * 3)
        self.assertGreaterEqual(min(ring.written / ring.rate for ring in rings), 0.7)
        self.assertIn(": 1.5 MB a second. They hold 5.4 s, and those of the sender 5.4 s\n", output)
        self.assertIn("\nthe time is over\n", output)

    def test_one_ring(self):
        """It has the name without a number, and all of the memory. Its rate can be any"""
        radio = self.radio(rates=(192000.5, 64e3, 128e3))
        with radio.running():
            _, port = self.send(rings=1)
            receiver = self.receive(port, size=1 << 20)
            ring, = self.rings(1)
            radio.lost(3)
            until(lambda: ring.written > 100000)
        self.arrived(radio, [ring])
        self.stopped(receiver)
        self.check(radio, [ring])
        self.assertEqual((ring.rate, ring.state), (192000.5, ENDED))
        self.assertEqual(ring.capacity, ((1 << 18) - 4096) // 64 * 64)

    def test_connectors(self):
        """Where the samples came into the radio is said on the other side too, also with a number that these programs do not know"""
        for connectors in ((1, 2, 3), (4, 5, 0)):
            with self.subTest(connectors=connectors):
                radio = self.radio(connectors=connectors)
                with radio.running():
                    sender, port = self.send()
                    said = b""
                    while not said:     # It has not found the rings yet
                        with socket.create_connection((HOST, port), LONG) as connection:
                            said = take(connection)[4]
                        time.sleep(0.02)
                    self.assertEqual([ring[6:8] for ring in struct.iter_unpack("<3dQ4I2Q16s", said)], [(2, connector) for connector in connectors])
                    receiver, rings = self.receive(port, "--seconds", 0.1), self.rings()
                    self.ended(receiver)
                self.check(radio, rings)
                self.assertEqual(tuple(ring.connector for ring in rings), connectors)
                self.stopped(sender)
                for path in self.down.iterdir():
                    path.unlink()

    def test_old_sender(self):
        """It says 0 where the connector is"""
        with socket.create_server((HOST, 0)) as listener:
            listener.settimeout(LONG)
            receiver = self.receive(listener.getsockname()[1])
            answer_to(listener, message(HELLO, ring_of_sender(), 1, first=1), then=[
                message(START, struct.pack("<Q", 100), 1), message(SAMPLES, bytes(16), 0, first=100, count=8), message(END, count=ENDED)])
            ring, = self.rings(1)
            self.ended(receiver, 4)
        self.assertEqual((ring.written, ring.connector), (8, 0))

    def test_rings_that_begin_later(self):
        """Sample 0 has another time in each on the way in. On the other side it is the same one"""
        radio = self.radio(begins=(1.0, 1.0 - 20 / RATES[0], 1.0 + 22 / RATES[0]))
        with radio.running():
            _, port = self.send()
            receiver, rings = self.receive(port, "--seconds", 0.2), self.rings()
            self.ended(receiver)
        self.check(radio, rings)

    def test_around_and_around(self):
        """Both rings are written over dozens of times. The radio waits for the reader here, so this is no question of time"""
        radio = self.radio(size=1 << 19, rates=(1.536e6, 0.512e6, 1.024e6))
        with radio.running():
            _, port = self.send("--seconds", 60)
            self.receive(port, size=1 << 19)
            rings = self.rings()
        firsts, done = [self.first(radio, ring, n) for n, ring in enumerate(rings)], [0, 0, 0]
        gaps = [[], [], []]
        for step in range(500):
            if step % 7 == 3:
                radio.lost()
            elif step % 11 == 5:
                for n, unit in enumerate(UNIT):
                    radio.lose(n, unit + step % 3)
            else:
                radio.write()
            self.arrived(radio, rings, but=4096)
            for n, ring in enumerate(rings):
                written = ring.written  # first this: all gaps before it are in the list then
                gaps[n] += ring.gaps(len(gaps[n]))
                while written - done[n] >= 1024:
                    expected = samples(firsts[n] + done[n], 1024, 8).reshape(-1, 2)
                    for start, count in gaps[n][-20:]:
                        expected[max(0, start - done[n]):max(0, start + count - done[n])] = 0
                    np.testing.assert_array_equal(ring.read(done[n], 1024).reshape(-1, 2), expected)
                    done[n] += 1024
        for n, ring in enumerate(rings):
            self.assertGreater(done[n] / ring.capacity, 25)
            self.assertEqual([(start + firsts[n], count) for start, count in gaps[n] if start], [gap for gap in radio.gaps[n] if gap[0] > firsts[n]][:len(gaps[n])])

    def test_many_gaps(self):
        """More than the list of a ring has room for, but not at once"""
        radio = self.radio(size=1 << 20)
        with radio.running():
            _, port = self.send()
            self.receive(port)
            rings = self.rings()
        for _ in range(5):
            for _ in range(200):
                for n, unit in enumerate(UNIT):
                    radio.rings[n].write(samples(radio.rings[n].written, unit, 8))
                    radio.lose(n, unit)
            self.arrived(radio, rings)
        self.check(radio, rings)
        self.assertEqual(rings[0].missing[0], 1000)

    def test_too_many_gaps_at_once(self):
        """The ring of the radio forgets some. Their zeros come as samples, and everybody on the other side hears how many"""
        radio, folder = self.radio(), tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        recording = Path(folder.name) / "recording" / "recording.json"
        with radio.running():
            sender, port = self.send()
            receiver = self.receive(port)
            rings = self.rings()
            recorder = self.start("record_samples", "--memory", self.down / "memory", "--buffer", 8, "--silence", 60, recording.parent,
                                  *(self.down / f"ring-{n}" for n in range(3)))
            until(recording.exists)
        self.arrived(radio, rings)
        stands_still(sender)
        for _ in range(KNOWN_GAPS + 44):
            for n, unit in enumerate(UNIT):
                radio.rings[n].write(samples(radio.rings[n].written, unit, 8))
                radio.lose(n, unit)
        sender.send_signal(signal.SIGCONT)
        self.arrived(radio, rings)
        self.stopped(recorder, 3)
        files = json.loads(recording.read_text(encoding="ascii"))["files"]
        self.assertEqual([(len(entry["lost_by_radio"]), entry["unlisted_gaps_of_radio"]) for entry in files], [(KNOWN_GAPS, 44)] * 3)
        self.assertEqual([ring.unlisted for ring in rings], [44] * 3)
        output, problems = self.stopped(receiver, 3)
        self.assertIn("receive_samples: the places of 44 more gaps of the radio are not known\n", problems)
        self.assertIn(" 1 connections; the places of 44 more gaps of the radio are not known\n", output)
        self.assertEqual(self.numbers(self.stopped(sender)[0])["radio_gaps"], KNOWN_GAPS + 44)
        for n, (ring, unit) in enumerate(zip(rings, UNIT)):
            self.assertEqual([tuple(gap) for gap in ring.gaps()], [(start - self.first(radio, ring, n), count) for start, count in radio.gaps[n][-KNOWN_GAPS:]])
            end = ring.written - 2 * unit * KNOWN_GAPS
            got = ring.read(end - 88 * unit, 88 * unit).reshape(44, 2, unit, 2)
            self.assertTrue(got[:, 0].any(axis=(1, 2)).all())
            self.assertFalse(got[:, 1].any())

    def test_more_gaps_than_the_sender_remembers(self):
        """While nobody is connected. It says how many of those it does not know, and all samples are right"""
        radio = self.radio()
        with radio.running():
            _, port = self.send()
            receiver = self.receive(port)
            rings = self.rings()
        self.arrived(radio, rings)
        self.stopped(receiver)
        places, count = [ring.written for ring in radio.rings], 4500
        self.many_gaps(radio, count)
        gaps, zeros, unlisted = self.follow(self.ask(port, places), radio, places)
        for listed, zero, more, unit in zip(gaps, zeros, unlisted, UNIT):
            self.assertEqual((len(listed) + more, more), (count, zero // unit))
            self.assertLessEqual(len(listed), 4096)
            self.assertGreater(len(listed), 1000)

    def test_gaps_that_never_arrived(self):
        """The sender has sent them, and forgotten them for newer ones. Then the connection breaks, and the receiver has got none of them"""
        radio = self.radio()
        with radio.running():
            sender, port = self.send(rings=1)
            until(lambda: "samples in " in sender.stdout.readline())
        places, count = [radio.rings[0].written], 4500
        with self.ask(port, places):
            self.many_gaps(radio, count)
            time.sleep(0.2)
        with self.ask(port, places) as connection:
            gaps, zeros, unlisted = self.follow(connection, radio, places)
        self.assertEqual((len(gaps[0]) + unlisted[0], unlisted[0]), (count, zeros[0] // UNIT[0]))
        self.assertGreaterEqual(unlisted[0], count - 4096)
        self.many_gaps(radio, 5)  # now it has all from before, and only these come
        gaps, _, unlisted = self.follow(self.ask(port, places), radio, places)
        self.assertEqual((gaps[0], unlisted[0]), (radio.gaps[0][-5:], 0))

    def test_forgotten_gaps_before_a_jump(self):
        """Some came as samples. All that is between them and the next gap is written over, and that gap too"""
        radio = self.radio(size=2 * MEMORY)
        with radio.running():
            sender, port = self.send()
            until(lambda: "samples in " in sender.stdout.readline())
        places = [ring.written for ring in radio.rings]
        connection = self.ask(port, places)
        stands_still(sender)
        self.many_gaps(radio, 44)
        radio.write(400)  # 6.1 MB. Linux keeps 4 MB of a connection, so the sender gets stuck in the middle of this
        self.many_gaps(radio, KNOWN_GAPS)
        connection.sendall(message(ALIVE))
        sender.send_signal(signal.SIGCONT)
        time.sleep(0.3)
        connection.sendall(message(ALIVE))
        radio.write(600)
        gaps, zeros, unlisted = self.follow(connection, radio, places)
        self.assertEqual(unlisted, [44] * 3)
        for there, zero, unit in zip(gaps, zeros, UNIT):
            self.assertEqual(len(there), 1)
            self.assertLessEqual(zero, 44 * unit)

    def test_gap_longer_than_the_ring(self):
        """It is one gap on the other side too, and not the fault of the network"""
        radio = self.radio(size=1 << 20)
        with radio.running():
            _, port = self.send()
            receiver = self.receive(port, size=1 << 20)
            rings = self.rings()
            time.sleep(0.1)
        for batches in (1000, 1, 100000):
            self.arrived(radio, rings)
            radio.lost(batches)
            radio.write(3)
        self.arrived(radio, rings)
        self.stopped(receiver)
        self.check(radio, rings)

    def test_begins_in_a_gap(self):
        """The part of it that is behind the beginning counts"""
        radio = self.radio()
        with radio.running():
            _, port = self.send()
            until(lambda: radio.rings[0].written > 20000)
        time.sleep(0.2)
        for n, batch in enumerate(BATCH):  # it is in the list, and its zeros come later
            radio.gaps[n].append((radio.rings[n].written, 100 * batch))
        receiver = self.receive(port)
        rings = self.rings()
        for n, batch in enumerate(BATCH):
            radio.rings[n].lost(100 * batch)
        with radio.running():
            time.sleep(0.2)
        self.arrived(radio, rings)
        self.stopped(receiver)
        self.check(radio, rings)

    def test_ipv6(self):
        try:
            socket.create_server(("::1", 0), family=socket.AF_INET6).close()
        except OSError:
            self.skipTest("no IPv6 here")
        radio = self.radio()
        with radio.running():
            _, port = self.send(host="[::1]", source="::1")
            self.ended(self.receive(port, "--seconds", 0.1, host="[::1]"))
        self.check(radio, self.rings())


class Connection(Asks):
    """Something happens to it. What is still in the ring of the sender then is not lost"""

    def begin(self, size: int = MEMORY, pause: float = PAUSE) -> tuple:
        """All of it runs, with a proxy between the programs"""
        radio = self.radio(size=size)
        runs = radio.running(pause)
        runs.__enter__()
        self.addCleanup(runs.__exit__, None, None, None)
        sender, port = self.send()
        proxy = self.proxy(port)
        receiver = self.receive(proxy.port)
        return radio, sender, proxy, receiver, self.rings()

    def all_right(self, radio: Upstairs, sender: subprocess.Popen, receiver: subprocess.Popen, rings: list) -> tuple:
        """Nothing is missing. Returns what the programs have said"""
        with radio.lock:  # it writes no more
            self.arrived(radio, rings)
            received, sent = self.stopped(receiver), self.stopped(sender)
            self.check(radio, rings)
        self.assertEqual((received[1], sent[1]), ("", ""))
        for text in (received[0], sent[0]):
            self.assertEqual((self.numbers(text)["network"], self.numbers(text)["network_gaps"]), (0, 0))
        return received[0], sent[0]

    def test_cut(self):
        """Again and again, also in the middle of a message"""
        radio, sender, proxy, receiver, rings = self.begin()
        for size in (0, 1, 63, 64, 65, 200, 1000, 12345, 30000):
            proxy.strike(size, lambda _: proxy.cut() or b"")
            radio.lost()
        count = proxy.connections
        until(lambda: proxy.connections > count)
        proxy.cut()
        until(lambda: proxy.connections > count + 1)
        said, _ = self.all_right(radio, sender, receiver, rings)
        self.assertGreater(self.numbers(said)["connections"], 4)

    def test_changed_bytes(self):
        """In each part of a header, in the data, and one too many. Nothing of such a message gets into the rings"""
        def change(data: bytes) -> bytes:
            return bytes([data[0] ^ 1 << size % 8]) + data[1:]

        radio, sender, proxy, receiver, rings = self.begin()
        places = [0, 5, 9, 11, 13, 17, 26, 63, 100, 310, 370, 400, 20001]  # HELLO ends at 304, and START at 392
        for size, fault in [(place, change) for place in places] + [(place, lambda data: b"x" + data) for place in (0, 392, 9000)]:
            self.arrived(radio, rings, but=30000)
            proxy.strike(size, fault)
        said, _ = self.all_right(radio, sender, receiver, rings)
        self.assertRegex(said, "no connection: (bytes were changed on the way|what has come is no message of send_samples)\n")

    def test_cable_out(self):
        """Nobody hears about it. Both find out by themselves, and go on when it is in again"""
        radio, sender, proxy, receiver, rings = self.begin()
        until(lambda: rings[0].written > 20000)
        begin, proxy.still = time.monotonic(), True
        said = [program.stdout.readline() for program in (receiver, receiver, receiver, sender, sender, sender)]
        self.assertEqual((said[2], said[5]), ("no connection: nothing has come from the sender for 2 s\n",
                                              "the connection is over: nothing has come from the receiver for 2 s\n"))
        self.assertGreater(time.monotonic() - begin, 1.5)
        here = rings[0].written
        self.assertGreater(radio.rings[0].written - here, 100000)
        proxy.still = False
        until(lambda: rings[0].written > here)
        self.all_right(radio, sender, receiver, rings)

    def test_short_break(self):
        """The same connection goes on"""
        radio, sender, proxy, receiver, rings = self.begin()
        proxy.still = True
        time.sleep(0.7)
        proxy.still = False
        said, _ = self.all_right(radio, sender, receiver, rings)
        self.assertEqual(self.numbers(said)["connections"], 1)

    def test_too_slow(self):
        """A network that takes less than the radio has. So there are gaps, a few long ones, and all of the rest is right"""
        radio, sender, proxy, receiver, rings = self.begin(size=1 << 20, pause=PAUSE / 8)  # 0.09 s
        proxy.pace = 3e6  # of 6.1
        until(lambda: rings[0].missing[1] > 300000 or rings[0].missing[0] > 200)
        radio.lost(3)
        proxy.pace = None
        with radio.lock:
            self.arrived(radio, rings)
            received, sent = self.stopped(receiver, 3), self.stopped(sender, 3)
            here = rings[0].written
            missing, first = rings[0].missing, self.first(radio, rings[0], 0)
            for ring, unit in zip(rings, UNIT):  # one ring may have sent a piece more than another before a gap, 64 units
                self.assertEqual(ring.missing[0], missing[0])
                self.assertAlmostEqual(ring.missing[1] / unit, missing[1] / UNIT[0], delta=64 * missing[0])
            self.assertEqual(here + first, radio.rings[0].written)
            late = self.check(radio, rings, exact=False)
        for ring, there in zip(radio.rings, rings):  # each leaves out a quarter of the ring, but not the one of the radio
            self.assertGreater(sorted(gap.count for gap in there.gaps())[1], ring.capacity / 5)
        for text, problems in (received, sent):
            self.assertAlmostEqual(self.numbers(text)["network"], max(late), places=3)
            self.assertAlmostEqual(self.numbers(text)["radio"], 3 * BATCH[0] / RATES[0], places=3)
            self.assertIn("_samples: LOST ", problems)
            self.assertRegex(problems, r"SAMPLES ARE MISSING, because the network did not take them as fast as they came, or was not there\n$")

    def test_break_longer_than_the_ring(self):
        """What the radio has lost in this time does not count as lost by the network"""
        radio, sender, proxy, receiver, rings = self.begin(size=1 << 20)  # 0.67 s
        until(lambda: rings[0].written > 20000)
        with radio.lock:
            self.arrived(radio, rings)
            proxy.close()
            here = rings[0].written
        time.sleep(0.2)
        radio.lost(10)
        time.sleep(1.2)
        radio.lost(1)
        other = self.proxy_again(proxy)
        until(lambda: rings[0].written > here + 200000)
        with radio.lock:
            self.arrived(radio, rings)
            received, sent = self.stopped(receiver, 3), self.stopped(sender, 3)
            late, = {round(seconds, 4) for seconds in self.check(radio, rings, exact=False)}
        self.assertEqual(rings[0].gaps()[0].first, here)
        self.assertIn(rings[0].missing[0], (1, 2))  # the last one may have come after the jump
        self.assertGreater(late, 0.3)
        self.assertEqual(other.connections, 1)
        for text, _ in (received, sent):
            said = self.numbers(text)
            self.assertAlmostEqual(said["network"], late, places=3)
            self.assertAlmostEqual(said["radio"], 11 * BATCH[0] / RATES[0], places=3)
            self.assertEqual(said["connections"], 2)
        self.assertGreater(max(float(number) for number in re.findall(r"goes on (\d+\.\d+) s behind", sent[0])), 1)

    def test_loss_that_counts_once(self):
        """The connection breaks again and again before the receiver has heard of it, so the sender leaves out these samples each time"""
        radio = self.radio(size=1 << 20)
        with radio.running():
            sender, port = self.send()
            until(lambda: "samples in " in sender.stdout.readline())
        begin = [ring.written for ring in radio.rings]
        radio.write(300)  # more than the ring
        for later in (5, 4, 4, 1, 0):  # and it may not have got what came before that either
            places = [place + later * int(unit) for place, unit in zip(begin, UNIT)]
            with self.ask(port, places) as connection:
                until(lambda connection=connection: take(connection)[0] != ALIVE)  # so it has left them out
        gaps, _, _ = self.follow(self.ask(port, begin), radio, begin)
        (_, count), = gaps[0]
        said = self.numbers(self.stopped(sender, 3)[0])
        self.assertAlmostEqual(said["network"], count / RATES[0], places=3)
        self.assertEqual(said["network_gaps"], 1)

    def proxy_again(self, old: Proxy) -> Proxy:
        """At the same port"""
        with mock.patch.object(socket, "create_server", lambda _, create=socket.create_server: create((HOST, old.port))):
            return self.proxy(old.target)

    def test_overtaken_again_and_again(self):
        """A radio without a pause. What the sender takes for right always is"""
        radio, data, step = self.radio(size=1 << 19), samples(0, 1 << 18, 8).reshape(-1, 2), np.array([1536, 512, 1024])

        def write():  # samples that are there already. The numbers begin again after 2^18
            for ring, count in zip(radio.rings, step):
                first = ring.written % (1 << 18)
                part = min(count, (1 << 18) - first)
                ring.write(data[first:first + part].ravel())
                ring.write(data[:count - part].ravel())

        with radio.running(0, write):
            sender, port = self.send()
            receiver = self.receive(port, size=1 << 24)
            rings = self.rings()
            until(lambda: sum(ring.missing[0] for ring in rings) > 300 or rings[0].missing[1] > 1 << 27)
            self.stopped(receiver, 3)
            self.stopped(sender, 3)
        for n, ring in enumerate(rings):
            first, end = self.first(radio, ring, n), ring.written
            begin = max(0, end - ring.capacity, ring.gaps()[0].first if ring.missing[0] >= KNOWN_GAPS else 0)
            got = np.concatenate([ring.read(start, min(4096, end - start)) for start in range(begin, end, 4096)]).reshape(-1, 2)
            expected = data[(first + np.arange(begin, end)) % (1 << 18)]
            for start, count in ring.gaps():
                expected[max(0, start - begin):max(0, start + count - begin)] = 0
            np.testing.assert_array_equal(got, expected)


class Programs(Case):
    """One of them ends, or starts anew"""

    def begin(self, **others) -> tuple:
        radio = self.radio(**others)
        with radio.running():
            sender, port = self.send()
            receiver = self.receive(port)
            rings = self.rings()
            until(lambda: min(ring.written for ring in rings) > 1000)
        return radio, sender, port, receiver, rings

    def clear(self) -> None:
        for path in self.down.iterdir():
            path.unlink()

    def test_new_sender(self):
        """Over the same rings. It finds the place by itself, and nothing is lost"""
        radio, sender, port, receiver, rings = self.begin()
        for number in (signal.SIGKILL, signal.SIGTERM):
            with radio.running():
                sender.send_signal(number)
                sender.wait()
                radio.lost(2)
                time.sleep(0.3)
                sender, _ = self.send(port=port)
                time.sleep(0.3)
            self.arrived(radio, rings)
        output, _ = self.stopped(receiver)
        self.check(radio, rings)
        self.assertEqual(self.numbers(output)["connections"], 3)
        self.assertIn("no connection: send_samples does not run there (connection refused)\n", output)

    def test_the_radio_ends_without_a_sender(self):
        """The next sender finds rings that have ended, but the receiver still needs the rest of them"""
        radio = self.radio()
        radio.write(300)  # more than all of the memory
        os.utime(radio.memory, ns=(0, 0))  # usrp_source has done so before it makes its rings
        with radio.running():
            sender, port = self.send()
            receiver, rings = self.receive(port), self.rings()
            until(lambda: rings[0].written > 1000)
            sender.kill()
            sender.wait()
            time.sleep(0.2)
        radio.lost()
        radio.write()
        radio.end()
        sender, _ = self.send(port=port)
        self.ended(receiver, 4)
        self.arrived(radio, rings)
        self.check(radio, rings)
        self.assertEqual([ring.state for ring in rings], [ENDED] * 3)
        self.assertEqual(self.receive(port).stdout.readline(), "no connection: the program with the radio has ended, and the next one has not begun yet\n")
        os.utime(radio.memory)  # another program has begun to write there
        self.assertIn("\nanother program has begun to write samples into this memory\n", self.closes(sender))

    def closes(self, sender: subprocess.Popen) -> str:
        """What it says until it waits for the next rings"""
        lines = [""]
        until(lambda: lines.append(sender.stdout.readline()) or "waiting for samples" in lines[-1])
        self.stopped(sender)
        return "".join(lines)

    def test_new_receiver(self):
        """It makes new rings, which begin with the samples of now. The old ones do not go on"""
        radio, sender, port, receiver, rings = self.begin()
        receiver.kill()
        receiver.wait()
        here = rings[0].written
        with radio.running():
            time.sleep(0.1)
            before = radio.rings[0].written
            old = {path.stat().st_ino for path in self.down.glob("ring-?")}
            receiver = self.receive(port)
            until(lambda: not old & {path.stat().st_ino for path in self.down.glob("ring-?")})
            new = self.rings()
            until(lambda: new[0].written > 1000)
        self.arrived(radio, new)
        self.stopped(receiver)
        self.check(radio, new)
        self.assertGreaterEqual(self.first(radio, new[0], 0), before)
        self.assertEqual((rings[0].written, rings[0].state), (here, RUNS))
        self.assertEqual(self.numbers(self.stopped(sender)[0])["connections"], 2)

    def test_programs_stand_still(self):
        """One and then the other, for longer than the connection lasts"""
        radio, sender, _, receiver, rings = self.begin()
        with radio.running():
            for program in (receiver, sender):
                program.send_signal(signal.SIGSTOP)
                time.sleep(2.6)
                program.send_signal(signal.SIGCONT)
                here = rings[0].written
                until(lambda here=here: rings[0].written > here + 100000)
        self.arrived(radio, rings)
        output, _ = self.stopped(receiver)
        self.check(radio, rings)
        self.assertEqual(self.numbers(output)["connections"], 3)
        self.assertIn("the connection is over: nothing has come from the receiver for 2 s\n", self.stopped(sender)[0])

    def test_the_radio_ends(self):
        """And the next one begins, for a sender that is still the same, and a receiver that is started again"""
        for state in (ENDED, FAILED):
            with self.subTest(state=state):
                radio, sender, port, receiver, rings = self.begin()
                radio.lost()
                radio.write()
                radio.end(state)
                self.ended(receiver, 4)
                self.arrived(radio, rings)
                self.check(radio, rings)
                self.assertEqual([ring.state for ring in rings], [state] * 3)
                receiver = self.receive(port)
                self.assertEqual(receiver.stdout.readline(), "no connection: the program with the radio has ended, and the next one has not begun yet\n")
                old = {path.stat().st_ino for path in self.down.glob("ring-?")}
                radio = self.radio()
                with radio.running():
                    until(lambda old=old: not old & {path.stat().st_ino for path in self.down.glob("ring-?")})
                    rings = self.rings()
                    until(lambda rings=rings: rings[0].written > 1000)
                self.arrived(radio, rings)
                self.stopped(receiver)
                self.check(radio, rings)
                self.assertIn("\nanother program has begun to write samples into this memory\n", self.stopped(sender)[0])
                self.clear()

    def test_new_radio(self):
        """The one before was killed. Its rings do not go on with samples of the new one, which begin with number 0 again"""
        def new_rings(_):
            other = self.radio()
            other.write(200)

        def zeros(radio):  # usrp_source fills all of the memory before it makes its rings
            np.memmap(radio.memory, np.int16, "r+")[:] = 0

        def zeros_after_a_page(radio):  # before, Linux had taken a page of the memory and given it back: the same time of the file changes
            with radio.running():
                before = radio.rings[0].written
                os.utime(radio.memory)
                until(lambda: rings[0].written + self.first(radio, rings[0], 0) > before + 20000)
            self.arrived(radio, rings)
            zeros(radio)

        for new in (new_rings, zeros, zeros_after_a_page):
            with self.subTest(new=new.__name__):
                radio = self.radio()
                radio.write(300)  # more than all of the memory, as usrp_source has it from the beginning
                with radio.running():
                    sender, port = self.send()
                    receiver, rings = self.receive(port), self.rings()
                    until(lambda rings=rings: rings[0].written > 1000)
                self.arrived(radio, rings)
                new(radio)
                output, _ = self.ended(receiver, 4)
                self.assertIn("the program with the radio has ended with an error, or another one has begun\n", output)
                self.arrived(radio, rings)
                self.check(radio, rings)
                self.assertEqual([ring.state for ring in rings], [FAILED] * 3)
                self.stopped(sender)
                self.clear()

    def stuck(self) -> tuple:
        """Nothing gets through, and the sender waits in the middle of a piece"""
        radio = self.radio(size=2 * MEMORY)
        with radio.running():
            _, port = self.send()
            proxy = self.proxy(port)
            receiver, rings = self.receive(proxy.port), self.rings()
            until(lambda: rings[0].written > 1000)
        proxy.still = True
        radio.write(500)  # 7.7 MB. Linux keeps 4 MB of a connection
        time.sleep(0.5)
        return radio, proxy, receiver, rings

    def test_end_while_nothing_gets_through(self):
        """All that is still on its way arrives, and with this connection"""
        radio, proxy, receiver, rings = self.stuck()
        radio.end()
        proxy.still = False
        said, _ = self.ended(receiver, 4)
        self.arrived(radio, rings)
        self.check(radio, rings)
        self.assertEqual(self.numbers(said)["connections"], 1)

    def test_end_without_the_rest(self):
        """As when usrp_source gets other settings: its rings end, and it gives up their memory. The receiver hears of the end all the same"""
        radio, proxy, receiver, rings = self.stuck()
        radio.end()
        for ring in radio.rings:
            self.assertEqual(ring.library.sample_ring_reserve(ring.ring, ring.capacity), 0)
        proxy.still = False
        said, _ = self.ended(receiver, 4)
        self.arrived(radio, rings)
        self.assertGreater(min(self.check(radio, rings, exact=False)), 0.1)
        self.assertEqual([ring.state for ring in rings], [ENDED] * 3)
        self.assertEqual(self.numbers(said)["connections"], 1)

    def test_new_radio_while_nothing_gets_through(self):
        """When the sender goes on, the memory has the samples of the new one"""
        radio, proxy, receiver, rings = self.stuck()
        np.memmap(self.radio(size=2 * MEMORY).memory, np.int16, "r+")[:] = 0
        proxy.still = False
        self.ended(receiver, 4)
        self.assertLess(rings[0].written, 450 * BATCH[0])  # else it was not stuck
        self.assertEqual([ring.state for ring in rings], [FAILED] * 3)
        self.check(radio, rings)

    def test_radio_after_radio(self):
        """The sender goes on with the next one by itself, and the receiver is started again, as in a loop of a shell"""
        for count in (1, 2, 3):
            if count > 1:
                np.memmap(self.up / "memory", np.int16, "r+")[:] = 0  # as usrp_source does before it makes its rings
            radio = self.radio()
            with radio.running():
                if count == 1:
                    sender, port = self.send()
                receiver = self.receive(port)
                until(lambda: "connected, and goes on at 0.000 s\n" in receiver.stdout.readline())
                rings = self.rings()
                until(lambda rings=rings: rings[0].written > 1000)
            radio.end(FAILED if count == 1 else ENDED)
            self.ended(receiver, 4)
            self.arrived(radio, rings)
            self.check(radio, rings)
        self.assertEqual(self.numbers(self.stopped(sender)[0])["connections"], 3)

    def test_new_radio_and_new_sender(self):
        """While the receiver has no connection. It sees that these are other rings, although their numbers would fit"""
        radio, sender, port, receiver, rings = self.begin()
        self.stopped(sender)
        other = self.radio()
        other.write(200)
        with other.running():
            sender, _ = self.send(port=port)
            output, _ = self.ended(receiver, 4)
        self.assertIn("\nthe sender has other rings now: the program with the radio was started again\n", output)
        self.assertEqual([ring.state for ring in rings], [FAILED] * 3)
        self.check(radio, rings)

    def test_radio_that_says_nothing(self):
        """It hangs, for example. The connection stays, and the ring stands still as that of the radio"""
        radio, sender, _, receiver, rings = self.begin()
        time.sleep(2.3)
        self.assertEqual([ring.state for ring in rings], [RUNS] * 3)
        with radio.running():
            time.sleep(0.1)
        self.arrived(radio, rings)
        self.assertEqual(self.numbers(self.stopped(receiver)[0])["connections"], 1)
        self.check(radio, rings)
        self.stopped(sender)


class Strangers(Case):
    """What comes from the network can be anything"""

    def send(self, *options, **others) -> tuple:
        """The sender has rings when this returns, so it does not say that it has none yet"""
        program, port = super().send(*options, **others)
        self.assertIn("samples in ", program.stdout.readline())
        return program, port

    def running(self, port: int) -> socket.socket:
        """As a receiver that has said where to begin"""
        connection = self.connect(port)
        self.assertEqual(take(connection)[0], HELLO)
        connection.sendall(message(REQUEST, bytes(24), 3, first=1))
        self.assertEqual(take(connection)[0], START)
        return connection

    def connect(self, port: int, source: str = HOST) -> socket.socket:
        connection = socket.create_connection((HOST, port), timeout=LONG, source_address=(source, 0))
        self.addCleanup(connection.close)
        return connection

    def test_wrong_address(self):
        """It gets nothing, and the right one is not disturbed"""
        radio = self.radio()
        with radio.running():
            sender, port = self.send()
            self.assertIsNone(take(self.connect(port, STRANGER)))
            receiver, rings = self.receive(port), self.rings()
            for _ in range(200):
                with contextlib.suppress(OSError):
                    self.connect(port, STRANGER).sendall(message(REQUEST, bytes(24), 3, first=1))
            self.assertIsNone(take(self.connect(port, STRANGER)))
        self.arrived(radio, rings)
        self.stopped(receiver)
        self.check(radio, rings)
        said = self.numbers(self.stopped(sender)[0])
        self.assertEqual((said["connections"], said["refused"]), (1, 202))

    def test_second_receiver(self):
        """It hears that there is one already"""
        radio = self.radio()
        with radio.running():
            _, port = self.send()
            receiver, rings = self.receive(port), self.rings()
            for _ in range(3):
                self.assertEqual(take(self.connect(port))[:4], (HELLO, 0, 1, IS_BUSY))
            other = self.start("receive_samples", "--memory", self.down / "other", "--bytes", 1 << 19, "--ring", self.down / "other-ring", f"{HOST}:{port}")
            self.assertEqual(other.stdout.readline(), "no connection: the sender has a receiver already\n")
            self.assertIn("receive_samples: stopped before there were samples\n", self.stopped(other, 1)[1])
        self.arrived(radio, rings)
        self.assertEqual(self.numbers(self.stopped(receiver)[0])["connections"], 1)
        self.check(radio, rings)

    def test_garbage_for_the_sender(self):
        """From the right address: it loses this connection, and the next one gets its samples. Somebody who says nothing has to go after 2 s"""
        radio = self.radio()
        end = 1 << 40
        new = message(REQUEST, bytes(24), 3, first=1)
        with radio.running():
            sender, port = self.send("--report", 0.1)
            for data in (bytes(100), os.urandom(100), new[:-1] + b"x", message(REQUEST, bytes(24), 3, first=2), message(REQUEST, bytes(16), 2, first=1),
                         message(REQUEST, b"\xff" * 1000, 125, first=1), message(REQUEST, bytes(8 * 65535), 65535, first=1),
                         message(REQUEST, bytes(24), 3, first=1, count=2),
                         message(REQUEST, b"", 3, first=1, bytes=0xFFFFFFFF), message(REQUEST, b"", 3, first=1), message(ALIVE), message(SAMPLES, bytes(24), 3),
                         message(REQUEST, struct.pack("<3Q", end, end, end), 3, first=1, count=1),
                         message(REQUEST, struct.pack("<3Q", 0, 0, (1 << 64) - 1), 3, first=1, count=1), new + bytes(64), new + message(ALIVE, b"x"),
                         new + message(REQUEST, bytes(24), 3, first=1), new + message(SAMPLES)):
                with self.subTest(data=data[:80]), self.connect(port) as connection:
                    connection.sendall(data)
                    kinds = [HELLO, START] if data.startswith(new) else [HELLO]
                    self.assertEqual([take(connection)[0] for _ in kinds], kinds)
                    while found := take(connection):
                        self.assertIn(found[0], (SAMPLES, ALIVE) if data.startswith(new) else ())
            begin = time.monotonic()
            with self.connect(port) as connection:
                connection.sendall(new[:80])
                self.assertEqual(take(connection)[0], HELLO)
                self.assertIsNone(take(connection))
            self.assertGreater(time.monotonic() - begin, 1.5)
            receiver, rings = self.receive(port), self.rings()
            until(lambda: rings[0].written > 1000)
        self.arrived(radio, rings)
        self.stopped(receiver)
        self.check(radio, rings)
        said, _ = self.stopped(sender)
        self.assertEqual(self.numbers(said)["connections"], 5)  # four of them had begun, and the receiver
        self.assertEqual(said.count("nothing has come from the receiver for 2 s"), 1)  # all others had to go because of what they had sent

    def test_old_numbers(self):
        """Somebody asks for samples from long ago, other ones of each ring. They are one gap, up to where the gap of the radio ends that is there now"""
        radio = self.radio()
        radio.write(400)
        radio.lost(180)  # the place where it goes on, three quarters of a ring back, is in the middle of this
        radio.write(110)
        with radio.running():
            _, port = self.send()
            connection = self.connect(port)
            take(connection)
            asked = [0, 123, radio.rings[2].written]
            connection.sendall(message(REQUEST, struct.pack("<3Q", *asked), 3, first=1, count=1))
            self.assertEqual(struct.unpack("<3Q", take(connection)[4]), tuple(asked))
            gaps = 0
            while min(asked) < radio.rings[1].written:
                connection.sendall(message(ALIVE))      # All this takes some time, and after 2 s without a word the sender takes the receiver for dead
                kind, ring, first, count, data, _, by_radio = take(connection)
                if kind == ALIVE:
                    continue
                self.assertEqual((first, count), (asked[ring], max(1, count)))
                asked[ring] += count
                if kind == GAP:
                    gaps += 1
                    self.assertEqual((asked[ring], by_radio), (580 * BATCH[ring], 180 * BATCH[ring]))
                else:
                    np.testing.assert_array_equal(np.frombuffer(data, np.int8), samples(first, count, 8) >> 8)
        self.assertEqual(gaps, 2)

    def test_many_connections(self):
        """Nothing of them is left in the sender"""
        def state() -> tuple:
            text = Path(f"/proc/{sender.pid}/status").read_text(encoding="ascii")
            return len(os.listdir(f"/proc/{sender.pid}/fd")), int(re.search(r"RssAnon:\s+(\d+)", text)[1])

        radio = self.radio()
        with radio.running():
            sender, port = self.send()
            with self.running(port) as connection:
                self.assertEqual(take(connection)[0], SAMPLES)
                before = state()  # with this connection, and it has used all of its memory once
            for n in range(3000):
                with contextlib.suppress(OSError):  # it was sent away, perhaps at once
                    with socket.create_connection((HOST, port), source_address=((HOST, HOST, STRANGER)[n % 3], 0)) as connection:
                        if n % 100 == 0:
                            connection.sendall(message(REQUEST, bytes(24), 3, first=1))
            until(lambda: state()[0] < before[0])
            if "sanitize" not in os.environ.get("CFLAGS", ""):  # such a program takes memory of its own for a while
                self.assertLess(state()[1], before[1] + 100)  # kB
            receiver = self.receive(port)
            rings = self.rings()
            until(lambda: rings[0].written > 1000)
        self.arrived(radio, rings)
        self.stopped(receiver)
        self.check(radio, rings)
        self.assertLess(len(self.stopped(sender)[0].splitlines()), 50)

    def test_garbage_instead_of_rings(self):
        """It takes nothing of it, makes no rings, and goes on with the next connection. Four at once, as each waits a moment before that"""
        def answer(*messages, **others):
            return answer_to(listener, *messages, **others)

        nan = float("nan")
        good, two = message(HELLO, ring_of_sender() + ring_of_sender(rate=128000.0), 2, first=1), struct.pack("<2Q", 100, 200)
        listener = socket.create_server((HOST, 0))
        self.addCleanup(listener.close)
        listener.settimeout(LONG)
        receivers = [self.start("receive_samples", "--memory", self.down / f"memory-{n}", "--bytes", 1 << 20, "--ring", self.down / f"ring-{n}",
                                f"{HOST}:{listener.getsockname()[1]}") for n in range(4)]
        for data in (bytes(64), os.urandom(64), good[:-1] + b"x", message(HELLO, first=1, count=HAS_NO_SAMPLES), message(HELLO, first=1, count=IS_BUSY),
                     message(HELLO, first=1, count=99), message(ALIVE), message(HELLO, b"", 2, first=1), message(HELLO, bytes(80 * 17), 17, first=1),
                     message(HELLO, bytes(1000), 65535, first=1), message(HELLO, b"", 2, first=1, bytes=0xFFFFFFFF), message(HELLO, bytes(160), 2, first=1),
                     message(HELLO, ring_of_sender(), 1, first=1, count=5), message(HELLO, ring_of_sender(), 1, first=1, count=FAILED),
                     *(message(HELLO, ring_of_sender(**wrong), 1, first=1) for wrong in (
                         {"rate": nan}, {"rate": 0.0}, {"rate": -1.0}, {"rate": 1e300}, {"center": nan}, {"begin": nan}, {"begin": 1e300}, {"repeat": 63},
                         {"bits": 0}, {"bits": 17}, {"bits": 1 << 31}, {"size": 4}, {"size": 0}, {"bits": 12}, {"capacity": 0}, {"capacity": 1 << 63}))):
            with self.subTest(data=data[:80]):
                self.assertIsNone(answer(data))
        for start in (message(START, two[:8], 2), message(START, two[:8], 1), message(START, two + two, 2), message(START, struct.pack("<2Q", 101, 202), 2),
                      message(START, struct.pack("<2Q", 100, 204), 2), message(START, struct.pack("<2Q", 1 << 63, 1 << 63), 2), message(SAMPLES, two, 2), good,
                      message(START, struct.pack("<2Q", (1 << 64) - 4, (1 << 64) - 8), 2)):
            with self.subTest(start=start[:80]):
                self.assertEqual(answer(good, then=[start])[:4], (REQUEST, 2, 1, 0))
        # Rates without a time in common: to look for one would take long
        answer(message(HELLO, ring_of_sender(rate=999999999989.0) + ring_of_sender(rate=999999999961.0), 2, first=1), then=[message(START, bytes(16), 2)])
        self.assertEqual(sorted(path.name for path in self.down.iterdir()), [f"memory-{n}" for n in range(4)])
        for receiver in receivers:
            self.stopped(receiver, 1)

    def test_garbage_for_the_receiver(self):
        """Its rings stay as they are, and it asks again for what comes next in them"""
        def answer(*messages, **others):
            return answer_to(listener, *messages, **others)

        large = 1 << 62
        good, two = message(HELLO, ring_of_sender() + ring_of_sender(rate=128000.0), 2, first=1), struct.pack("<2Q", 100, 200)
        listener = socket.create_server((HOST, 0))
        self.addCleanup(listener.close)
        listener.settimeout(LONG)
        receiver = self.receive(listener.getsockname()[1])
        eight = np.arange(16, dtype=np.int8).tobytes()
        first = [message(START, two, 2), message(SAMPLES, eight, 0, first=100, count=8, newest=108), message(GAP, b"", 1, first=200, count=5, by_radio=5)]
        answer(good, then=first)
        rings = self.rings(2)
        self.assertEqual([(there.written, there.missing) for there in rings], [(8, (0, 0)), (5, (1, 5))])
        again = message(START, struct.pack("<2Q", 108, 205), 2)
        two_bits = bytearray(message(SAMPLES, bytes(range(128)), 0, first=108, count=64))
        for place in (3, 67):  # the uppermost ones of two words, 64 bytes apart. A sum of all, and a sum of these sums, stay the same
            two_bits[64 + place] ^= 0x80
        for wrong in (message(SAMPLES, eight, 0, first=100, count=8), message(SAMPLES, eight, 0, first=109, count=8), message(SAMPLES, eight, 2, first=108, count=8),
                      message(SAMPLES, eight, 0, first=108, count=7), message(SAMPLES, eight, 0, first=108, count=(1 << 63) + 8), message(SAMPLES, first=108),
                      message(SAMPLES, eight, 0xFFFF, first=108, count=8), message(GAP, first=108), message(GAP, first=107, count=1),
                      message(GAP, first=108, count=1, by_radio=2), message(GAP, first=108, count=(1 << 64) - 100), message(GAP, first=108, count=large),
                      message(GAP, b"x", first=108, count=1), message(GAP, b"", 7, first=108, count=1), message(GAP, first=108, count=1, unlisted=1 << 63),
                      message(END), message(END, count=3), message(END, b"x", count=1), message(ALIVE, b"x"), message(ALIVE, ring=9), message(99), message(HELLO),
                      two_bits, message(SAMPLES, eight, 0, first=108, count=8, wrong=1), message(SAMPLES, eight, 0, first=108, count=8, magic=1)):
            with self.subTest(wrong=wrong[:80]):
                asked = answer(good, then=[again, wrong])
                self.assertEqual((asked[:4], asked[4]), ((REQUEST, 2, 1, 1), struct.pack("<2Q", 108, 205)))
        answer(good, then=[message(START, struct.pack("<2Q", 108, 206), 2)])  # not what it has asked for
        connection, _ = listener.accept()  # a byte now and then is no message
        with connection:
            connection.sendall(good)
            take(connection)
            connection.sendall(again)
            with contextlib.suppress(OSError):
                for value in message(SAMPLES, bytes(200), 0, first=108, count=100):
                    connection.sendall(bytes([value]))
                    time.sleep(0.03)
                self.fail("it waits for the rest")
        self.assertEqual([there.written for there in rings], [8, 5])
        # The longest gap that there can be. It takes no longer than others
        begin = time.monotonic()
        answer(good, then=[again, message(GAP, first=108, count=large - 108, by_radio=1), message(SAMPLES, eight, 0, first=large, count=8),
                           message(SAMPLES, eight, 1, first=205, count=8)])
        self.assertLess(time.monotonic() - begin, 5)
        self.assertEqual([there.written for there in rings], [large - 100, 5])
        answer(good, then=[message(START, struct.pack("<2Q", large, 205), 2), message(SAMPLES, eight, 1, first=205, count=8), message(END, count=ENDED)])
        self.ended(receiver, 4)
        self.assertEqual([(there.written, there.state) for there in rings], [(large - 100, ENDED), (13, ENDED)])
        np.testing.assert_array_equal(rings[1].read(5, 8), np.arange(16) << 8)

    def test_other_version(self):
        """It would not come to an end with trying again"""
        with socket.create_server((HOST, 0)) as listener:
            receiver = self.receive(listener.getsockname()[1])
            connection, _ = listener.accept()
            with connection:
                connection.sendall(message(HELLO, bytes(10), 1, first=2))
                self.assertIn("send_samples there is of another version than this program\n", self.ended(receiver, 1)[0])


class Users(Case):
    """The programs that work on the samples, and those who start them"""

    def test_record_samples(self):
        """At the end of the way. The rings there hold 1.4 s, so they are written over in this time"""
        radio = self.radio(rates=(0.768e6, 0.256e6, 0.512e6), connectors=(3, 3, 3))
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        with radio.running(0.005):
            _, port = self.send()
            self.receive(port)
            rings = self.rings()
            recorder = self.start("record_samples", "--memory", self.down / "memory", "--buffer", 8, "--seconds", 2, folder.name + "/recording",
                                  *(self.down / f"ring-{n}" for n in range(3)))
            for _ in range(5):
                time.sleep(0.1)
                radio.lost()
            self.ended(recorder)
        found = json.loads((Path(folder.name) / "recording" / "recording.json").read_text(encoding="ascii"))
        self.assertEqual((found["state"], found["seconds"], found["connector"]), ("complete", 2, "B-RX2"))
        for n, entry in enumerate(found["files"]):
            self.assertEqual((entry["format"], entry["rate"], entry["center"], entry["lost_by_recorder"]), ("sc8", rings[n].rate, CENTERS[n], []))
            first = round(entry["begin"] * entry["rate"])
            expected = samples(first, entry["samples"], 8).reshape(-1, 2)
            for start, count in radio.gaps[n]:
                expected[max(0, start - first):max(0, start + count - first)] = 0
            got = np.fromfile(Path(folder.name) / "recording" / entry["name"], np.int8).reshape(-1, 2)
            np.testing.assert_array_equal(got, expected >> 8)
            gaps = [[start - first, count] for start, count in radio.gaps[n] if start >= first and start + count <= first + entry["samples"]]
            self.assertTrue(all(gap in entry["lost_by_radio"] for gap in gaps))

    def test_nobody_reads_the_lines(self):
        """A terminal that was stopped, or a connection to it that hangs. The samples come all the same"""
        radio, (terminal, screen), said = self.radio(), pty.openpty(), b""
        other = os.open(os.ttyname(screen), os.O_WRONLY | os.O_NONBLOCK | os.O_NOCTTY)
        for file in (terminal, screen, other):
            self.addCleanup(os.close, file)
        with radio.running():
            sender = self.start("send_samples", "--memory", self.up / "memory", "--listen", f"{HOST}:0", "--from", HOST, "--report", 0.001,
                                *(self.up / f"ring-{n}" for n in range(3)), stdout=screen, stderr=screen)
            while not (port := re.search(rb"port (\d+)\r\n", said)):
                said += os.read(terminal, 1000)
            receiver = self.receive(int(port[1]), "--report", 0.001)
            fcntl.fcntl(receiver.stdout, fcntl.F_SETPIPE_SZ, 4096)
            rings = self.rings()
            for _ in range(8):  # the last line may fit by chance, or only a part of it
                os.write(other, bytes(12000))
                until(lambda: not select.select([], [other], [], 0)[1])
                here = rings[0].written
                until(lambda here=here: rings[0].written > here + 20000)
                while select.select([terminal], [], [], 0)[0]:
                    os.read(terminal, 1 << 16)
        self.arrived(radio, rings)
        for program in (receiver, sender):
            program.send_signal(signal.SIGTERM)
            self.assertEqual(program.wait(LONG), 0)
        self.assertLess(len(receiver.communicate()[0]), 4097)
        self.assertFalse(fcntl.fcntl(screen, fcntl.F_GETFL) & os.O_NONBLOCK)  # nothing has changed for others that use it
        self.check(radio, rings)

    def test_closed_files(self):
        """Started with stdin, stdout and stderr closed. Their numbers do not go to the samples, or the lines for the screen would get in there"""
        radio = self.radio()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        with radio.running():
            sender, port = self.send()
            closed = "<&- >&- 2>&-"
            others = [self.start("send_samples", "--memory", self.up / "memory", "--listen", f"{HOST}:0", "--from", HOST, self.up / "ring-0", closed=closed),
                      self.start("receive_samples", "--memory", self.down / "memory", "--bytes", MEMORY, "--ring", self.down / "ring", "--report", 0.01,
                                 f"{HOST}:{port}", closed=closed)]
            rings = self.rings()
            recording = Path(folder.name) / "recording"
            others.append(self.start("record_samples", "--memory", self.down / "memory", "--buffer", 8, recording, *(self.down / f"ring-{n}" for n in range(3)),
                                     closed=closed))
            until((recording / "samples-2.sc8").exists)
            for program in others:
                until(lambda program=program: self.standard_files(program) == ["/dev/null"] * 3)     # The first thing that it does, but it may not run yet
        self.arrived(radio, rings)
        self.check(radio, rings)
        for program in (*others[1:], sender):
            self.stopped(program)

    @staticmethod
    def standard_files(program: subprocess.Popen) -> list:
        """Nothing as long as one of them is not open"""
        with contextlib.suppress(FileNotFoundError):
            return [os.readlink(f"/proc/{program.pid}/fd/{n}") for n in range(3)]
        return []

    def test_drive_receiver(self):
        """It finds the rings by the names that it has for those of a radio, and takes all of them from the same instant on"""
        names = [Path(f"{drive_receiver_1_0.RADIO}-{n}") for n in range(len(BANDS))]
        if any(path.exists() for path in names):
            self.skipTest("there are rings of a real radio here")
        self.addCleanup(lambda: [path.unlink(missing_ok=True) for path in names])
        radio = self.radio(rates=tuple(band.rate / 40 for band in self.of_radio()))
        with radio.running(0.005):
            _, port = self.send()
            receiver = self.start("receive_samples", "--memory", self.down / "memory", "--bytes", MEMORY, f"{HOST}:{port}")
            with mock.patch.object(drive_receiver_1_0, "BANDS_MEMORY", str(self.down / "memory")):
                rings = drive_receiver_1_0.wait_for_rings([], lambda: False, lambda _: None)
            self.addCleanup(lambda: [ring.close() for ring in rings])
        self.assertEqual([(ring.rate, ring.center) for ring in rings], [(ring.rate, ring.center) for ring in radio.rings])
        first = drive_receiver_1_0.same_block(rings)
        self.assertEqual(len({count / ring.rate for count, ring in zip(first, rings)}), 1)
        self.arrived(radio, rings)
        self.stopped(receiver)
        self.check(radio, rings)

    @staticmethod
    def of_radio() -> list:
        """The rings of usrp_source --channelizer"""
        return [mock.Mock(rate=61.44e6 / decimation) for decimation in (4, 12, 6)]

    def test_waits_for_the_radio(self):
        """The sender for the program with the radio, and the receiver for both"""
        receiver = self.receive(9, size=1 << 20)  # nobody has this port
        self.assertEqual(receiver.stdout.readline(), "no connection: send_samples does not run there (connection refused)\n")
        self.stopped(receiver, 1)
        sender, port = self.send()
        self.assertRegex(sender.stdout.readline(), "^waiting for samples: .*memory: No such file or directory\n")
        receiver = self.receive(port)
        self.assertEqual(receiver.stdout.readline(), "no connection: the sender has no samples yet\n")
        (hidden := self.up / "hidden").mkdir()
        old = Upstairs(hidden)
        self.addCleanup(old.close)
        old.move(self.up)       # All at once: the sender looks at any time
        self.assertRegex(sender.stdout.readline(), "ring-0: no new samples\n")
        old.end()
        self.assertRegex(sender.stdout.readline(), "ring-0: the program that has written it has ended\n")
        radio = self.radio()
        with radio.running():
            rings = self.rings()
            until(lambda: rings[0].written > 1000)
        self.arrived(radio, rings)
        self.stopped(receiver)
        self.check(radio, rings)
        self.stopped(sender)
        sender, _ = self.send()
        self.assertIn("send_samples: stopped before there were samples\n", self.stopped(sender, 1)[1])

    def test_no_room(self):
        """In the memory, or for the rings in it"""
        _, problems = self.ended(self.receive(9, size=10**12), 1)
        self.assertRegex(problems, r"^receive_samples: .*memory with 1000000 MB: No space left on device\n$")
        self.assertFalse((self.down / "memory").exists())
        self.assertIn("To make a file, it needs --bytes", self.ended(self.start("receive_samples", "--memory", self.down / "memory", f"{HOST}:9"), 1)[1])
        with self.radio().running():
            sender, port = self.send()
            _, problems = self.ended(self.receive(port, size=1 << 17), 1)
            self.assertRegex(problems, "receive_samples: cannot make the ring .*ring-1: Invalid argument. There is not enough memory for it: --bytes\n")
            receiver = self.receive(port)
            receiver.stdout.readline()
            self.assertIn("memory: another receive_samples uses this memory\n", self.ended(self.receive(port), 1)[1])
            self.stopped(receiver)
            self.stopped(sender)

    def test_refused(self):
        with self.radio(begins=(0.0, 0.3 / RATES[1], 0.0)).running():
            self.assertIn("send_samples: these rings have no samples of the same instant\n", self.ended(self.send()[0], 1)[1])
        radio = self.radio()
        ring = SampleRing.create(radio.names[0], radio.memory, RATES[0], CENTERS[0], 32, 8, MEMORY, False)
        self.addCleanup(ring.close)
        with radio.running(step=lambda: ring.write(samples(ring.written, 4000, 8))):
            self.assertIn("ring-0 is for pieces of up to 32 samples (--repeat). For the network it has to be 64 at least\n",
                          self.ended(self.send(rings=1)[0], 1)[1])
        with socket.create_server((HOST, 0)) as listener:
            listens = f"{HOST}:{listener.getsockname()[1]}"
            self.assertIn(f"cannot listen on {listens}: Address already in use\n",
                          self.ended(self.start("send_samples", "--memory", "x", "--listen", listens, "--from", HOST, "ring"), 1)[1])
        for command, text in ((("send_samples", "--memory", "x", "--listen", "localhost:5", "--from", HOST, "ring"), "localhost:5 is no address"),
                              (("send_samples", "--memory", "x", "--listen", HOST, "--from", HOST, "ring"), "is no address with a port"),
                              (("send_samples", "--memory", "x", "--listen", "::1:5", "--from", HOST, "ring"), "is no address with a port"),
                              *((("send_samples", "--memory", "x", "--listen", f"{HOST}:{port}", "--from", HOST, "ring"), "is no address with a port")
                                for port in ("", "65536", "70000", "-1", " 80", "80x", "99999999999999999999")),
                              (("send_samples", "--memory", "x", "--listen", f"{HOST}:0", "--from", "name", "ring"), "--from name is no address"),
                              (("send_samples", "--memory", "x", "--listen", f"{HOST}:0", "--from", HOST), "send_samples --memory PATH"),
                              (("send_samples", "--memory", "x", "--from", HOST, "ring"), "send_samples --memory PATH"),
                              (("receive_samples", "--memory", "x", "--seconds", "0", f"{HOST}:5"), "0 is no number above 0"),
                              (("receive_samples", "--memory", "x", "name:5"), "name:5 is no address"),
                              (("receive_samples", "--memory", "x", f"{HOST}:65536"), "is no address with a port"),
                              (("receive_samples", f"{HOST}:5"), "receive_samples --memory PATH")):
            with self.subTest(command=command):
                self.assertIn(text, self.ended(self.start(*command), 2)[1])


if __name__ == "__main__":
    unittest.main()
