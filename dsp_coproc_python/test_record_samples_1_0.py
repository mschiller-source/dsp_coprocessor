# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The program that records rings of samples: every sample at its place, and all that is missing in the list"""
import contextlib
import datetime
import json
import os
import re
import signal
import subprocess
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Optional

import numpy as np

from dsp_coproc_python.c_library_1_0 import SOFTWARE
from dsp_coproc_python.sample_ring_1_0 import ENDED, FAILED, KNOWN_GAPS, SampleRing
from dsp_coproc_python.test_radio_status_1_0 import Talker

# A tenth of the rates that a radio with the channelizer has
RATES, CENTERS, BATCH = (1.536e6, 0.512e6, 1.024e6), (1575.42e6, 1561.098e6, 1601.71875e6), (3840, 1280, 2560)
PAUSE = 0.0025  # seconds, which a batch lasts
UNIT = np.array([12, 4, 8])  # samples: the shortest time that is a multiple of 4 of them in each ring


def samples(first: int, count: int, bits: int) -> np.ndarray:
    """I and Q in turns. Each can be told from its number"""
    words = (np.arange(first, first + count, dtype=np.uint64) * 2654435761 % (1 << 32)).astype(np.uint32)
    return words.view(np.int16) & -(1 << 16 - bits)


class Radio:
    """Writes three rings, a batch at a time"""

    def __init__(self, folder: Path, bits: int = 8, size: int = 1 << 23, begins: tuple = (0.0, 0.0, 0.0), rates: tuple = RATES,
                 connectors: tuple = (0, 0, 0)):
        self.names, self.memory, self.bits, self.lock = [f"{folder}/ring-{n}" for n in range(3)], f"{folder}/memory", bits, threading.Lock()
        self.rings, offset = [], 0
        for name, rate, center, begin, batch, connector in zip(self.names, rates, CENTERS, begins, BATCH, connectors):
            part = size * batch // sum(BATCH) // 256 * 256
            self.rings.append(SampleRing.create(name, self.memory, rate, center, 4096, bits, part, False, begin, offset, connector))
            offset += part

    def close(self) -> None:
        for ring in self.rings:
            ring.close()

    def move(self, folder: Path) -> None:
        """All of it into this one. A program that waits there looks for the memory first, which comes last here. So it never sees a part of the files"""
        for old in (*self.names, self.memory):
            os.rename(old, folder / Path(old).name)
        self.names, self.memory = [f"{folder}/ring-{n}" for n in range(3)], f"{folder}/memory"

    def write(self, batches: int = 1) -> None:
        with self.lock:
            for ring, batch in zip(self.rings, BATCH):
                ring.write(samples(ring.written, batches * batch, self.bits))

    def lost(self, batches: int = 1) -> None:
        with self.lock:
            for ring, batch in zip(self.rings, BATCH):
                ring.lost(batches * batch)

    def end(self, state: int = ENDED) -> None:
        for ring in self.rings:
            ring.end(state)

    def passes(self, seconds: float) -> None:
        """While it is running(): until it has written so much more. On a busy computer that takes longer than on others"""
        ring = self.rings[-1]       # the last one that it writes each time
        if not ring.wait(ring.written + round(seconds * ring.rate), 20 + seconds):
            raise AssertionError("the radio has ended")

    @contextmanager
    def running(self, pause: float = PAUSE, step: Optional[Callable] = None):
        """In real time, or without a pause. step: what it does each time, a batch of samples if not given"""
        stop = threading.Event()

        def work():
            begin, count = time.monotonic(), 0
            while not stop.is_set():
                (step or self.write)()
                count += 1
                stop.wait(max(0.0, begin + count * pause - time.monotonic()))

        thread = threading.Thread(target=work)
        thread.start()
        try:
            yield
        finally:
            stop.set()
            thread.join()


def stands_still(program: subprocess.Popen) -> None:
    """Until it gets SIGCONT. A signal is only on its way when kill() returns, but here none of its threads does anything any more afterwards"""
    program.send_signal(signal.SIGSTOP)
    os.waitid(os.P_PID, program.pid, os.WSTOPPED | os.WEXITED | os.WNOWAIT)


def build(folder: str) -> tuple:
    """(record_samples, the disk with problems for LD_PRELOAD)"""
    program, disk = str(Path(folder) / "record_samples"), str(Path(folder) / "disk.so")
    subprocess.run(["make", "-s", "-C", str(SOFTWARE / "sample_ring"), f"BUILD={folder}"], check=True)
    subprocess.run([os.environ.get("CC", "cc"), "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-fPIC", "-shared", "-o", disk,
                    str(SOFTWARE / "sample_ring" / "stand_in" / "disk_1_0.c")], check=True)
    return program, disk


class Case(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.program, cls.disk = build(folder.name)

    def setUp(self):
        memory, disk = tempfile.TemporaryDirectory(dir="/dev/shm"), tempfile.TemporaryDirectory()
        self.addCleanup(memory.cleanup)
        self.addCleanup(disk.cleanup)
        self.shared, self.folder = Path(memory.name), Path(disk.name) / "recording"

    def radio(self, **others) -> Radio:
        radio = Radio(self.shared, **others)
        self.addCleanup(radio.close)
        return radio

    def start(self, *options, rings: int = 3, memory: str = "memory", buffer: Optional[float] = 8, **environment) -> subprocess.Popen:
        """buffer: MB, 1.3 s of the three files if not given. None: without the option"""
        if buffer is not None:
            options += "--buffer", buffer
        command = [self.program, "--memory", f"{self.shared}/{memory}", *map(str, options), str(self.folder),
                   *(f"{self.shared}/ring-{n}" for n in range(rings))]
        if environment:
            environment["LD_PRELOAD"] = self.disk
        program = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=os.environ | environment)
        self.addCleanup(program.communicate)
        self.addCleanup(program.kill)
        return program

    def begun(self, program: subprocess.Popen, seconds: float = 0.0) -> None:
        """Waits until so much is in the files"""
        end, size = time.monotonic() + 20, 0
        while size < 2 * RATES[0] * seconds or not (self.folder / "recording.json").exists():
            self.assertIsNone(program.poll())
            self.assertLess(time.monotonic(), end)
            time.sleep(0.005)
            size = next((path.stat().st_size for path in self.folder.glob("samples-0.*")), 0)

    def until(self, true: Callable, seconds: float = 20) -> None:
        end = time.monotonic() + seconds
        while not true():
            self.assertLess(time.monotonic(), end, "it takes too long")
            time.sleep(0.002)

    def in_files(self) -> int:
        """Bytes of samples"""
        return sum(path.stat().st_size for path in self.folder.glob("samples-*"))

    def caught_up(self, radio: Radio, but: float = 0.0) -> None:
        """Until all that the radio has written now is in the files, but for so many seconds. For 8 bits"""
        begin = self.description()["files"][0]["begin"]
        for n, ring in enumerate(radio.rings):
            count, path = ring.written - round((begin - ring.begin) * ring.rate) - but * ring.rate, self.folder / f"samples-{n}.sc8"
            self.until(lambda path=path, count=count: path.stat().st_size >= 2 * count)

    def counts(self) -> bool:
        """Whether the program has chosen its first sample: right after that it writes the first recording.json"""
        with contextlib.suppress(FileNotFoundError):
            return (self.folder / "recording.json.new").stat().st_size > 0 or (self.folder / "recording.json").exists()
        return (self.folder / "recording.json").exists()

    def ended(self, program: subprocess.Popen, code: int = 0) -> tuple:
        output, problems = program.communicate(timeout=30)
        self.assertEqual(program.returncode, code, output + problems)
        return output, problems

    def description(self) -> dict:
        return json.loads((self.folder / "recording.json").read_text(encoding="ascii"))

    def check(self, radio: Radio, exact: bool = True) -> dict:
        """Every file has the right bytes from its first sample on, and zeros where the lists say so. exact: and nothing behind them"""
        found = self.description()
        self.assertEqual([entry["name"].split(".")[0] for entry in found["files"]], [f"samples-{n}" for n in range(3)])
        units = {(entry["samples"] // unit, entry["samples"] % unit) for entry, unit in zip(found["files"], UNIT)}
        self.assertEqual(len(units), 1)  # the same time in each, and whole units of it
        self.assertEqual({entry["begin"] for entry in found["files"]}, {found["files"][0]["begin"]})
        for entry, ring in zip(found["files"], radio.rings):
            count, size = entry["samples"], 2 if entry["format"] == "sc8" else 4
            self.assertEqual((entry["rate"], entry["center"], entry["bits"]), (ring.rate, ring.center, ring.bits))
            self.assertAlmostEqual(count / ring.rate, found["seconds"], places=8)
            place = (entry["begin"] - ring.begin) * ring.rate
            first = round(place)
            self.assertAlmostEqual(place, first, places=3)
            self.assertEqual(first % 4, 0)
            expected = samples(first, count, ring.bits).reshape(-1, 2)
            end = 0
            for start, missing in sorted(entry["lost_by_radio"] + entry["lost_by_recorder"]):
                self.assertGreater(missing, 0)
                self.assertGreaterEqual(start, end)  # only one of them has lost a sample
                end = start + missing
                self.assertLessEqual(start + missing, count)
                expected[start:start + missing] = 0
            raw = (self.folder / entry["name"]).read_bytes()
            (self.assertEqual if exact else self.assertGreaterEqual)(len(raw), size * count)
            got = np.frombuffer(raw, np.int8 if size == 2 else "<i2", 2 * count).reshape(-1, 2)
            np.testing.assert_array_equal(got, expected >> 8 if size == 2 else expected)
        return found

    def check_messages(self, problems: str) -> list:
        """Of what is lost, while it goes on: never more than there is at the end. Returns the seconds"""
        said = [float(number) for number in re.findall(r"now (\d+\.\d+) s in all", problems)]
        lost = max(sum(count for _, count in entry["lost_by_recorder"]) / entry["rate"] for entry in self.description()["files"])
        self.assertEqual(said, sorted(said))
        self.assertLess(max(said, default=0), lost + 0.001)
        return said


class Files(Case):
    def test_three_rings(self):
        """From the same instant on and equally long, although the rings are not equally far when it begins"""
        radio = self.radio()
        for ring, count in zip(radio.rings, (1001, 3, 4999)):
            ring.write(samples(0, count, 8))
        before = [ring.written for ring in radio.rings]
        with radio.running():
            now = datetime.datetime.now(datetime.timezone.utc)
            output, problems = self.ended(self.start("--seconds", 0.5, "--report", 0.1))
        found = self.check(radio)
        self.assertEqual((found["state"], found["reason"], found["seconds"], problems), ("complete", "the time is over", 0.5, ""))
        self.assertEqual([(entry["format"], entry["samples"]) for entry in found["files"]], [("sc8", 768000), ("sc8", 256000), ("sc8", 512000)])
        self.assertTrue(all(not entry["lost_by_radio"] and not entry["lost_by_recorder"] for entry in found["files"]))
        for entry, count in zip(found["files"], before):
            self.assertGreaterEqual(round(entry["begin"] * entry["rate"]), count)
        self.assertLess(abs((datetime.datetime.fromisoformat(found["utc"].replace("Z", "+00:00")) - now).total_seconds()), 5)
        self.assertRegex(found["utc_remark"], "^The clock of the computer. (No time server had set it|A time server had set it)")
        self.assertRegex(output, r"^6.1 MB a second into .*recording, which has room for \d+\.\d minutes. The buffer has [78]\.\d MB, for 1.\d\d s\n")
        self.assertRegex(output, r"\n0 s: up to 0.\d\d s behind, and the rings and the buffer hold 1.9 s; "
                                 r"lost by the radio 0.0000 s in 0 gaps, by the recorder 0.0000 s\n")
        self.assertRegex(output, r"\n0.500 s in .*recording; lost by the radio 0.0000 s in 0 gaps, by the recorder 0.0000 s\n$")
        self.assertEqual(sorted(path.name for path in self.folder.iterdir()), ["recording.json", "samples-0.sc8", "samples-1.sc8", "samples-2.sc8"])

    def test_formats(self):
        """Without a word nothing gets lost: 8 bits are only taken of a radio that has no more, or if somebody wants it"""
        for bits, options, form in ((8, (), "sc8"), (8, ("--format", "sc16"), "sc16"), (12, (), "sc16"), (12, ("--format", "sc8"), "sc8")):
            with self.subTest(bits=bits, options=options):
                self.folder = self.folder.with_name(f"{bits}-{len(options)}")
                radio = self.radio(bits=bits)
                with radio.running():
                    self.ended(self.start("--seconds", 0.1, *options))
                self.assertEqual([entry["format"] for entry in self.check(radio)["files"]], [form] * 3)

    def test_rings_that_begin_later(self):
        """Sample 0 has another time in each, but all have some of the same time"""
        radio = self.radio(begins=(1.0, 1.0 - 20 / RATES[0], 1.0 + 22 / RATES[0]))
        with radio.running():
            self.ended(self.start("--seconds", 0.1))
        self.check(radio)

    def test_no_common_instant(self):
        for others, message in ((dict(begins=(0.0, 0.3 / RATES[1], 0.0)), "no samples of the same instant"),
                                (dict(begins=(0.0, 1 / RATES[1], 0.0)), "no samples of the same instant"),  # some, but with numbers 4 n + 1
                                (dict(rates=(1.536e6, 512000.5, 1.024e6)), "has 512000.500000 samples a second"),
                                (dict(rates=(1.536e6, 511999.0, 1.024e6)), "no short time in common")):
            with self.subTest(**others):
                with self.radio(**others).running():
                    self.assertIn(message, self.ended(self.start(), 1)[1])
                self.assertFalse(self.folder.exists())

    def test_one_ring(self):
        radio = self.radio(rates=(1.5360005e6, 0.512e6, 1.024e6))
        with radio.running():
            self.ended(self.start("--seconds", 0.1, rings=1))
        entry, = self.description()["files"]
        self.assertEqual((entry["rate"], entry["samples"]), (1.5360005e6, 153600))
        np.testing.assert_array_equal(np.fromfile(self.folder / entry["name"], np.int8).reshape(-1, 2),
                                      samples(round(entry["begin"] * entry["rate"]), 153600, 8).reshape(-1, 2) >> 8)


class Losses(Case):
    def test_lost_by_the_radio(self):
        """Those that were before the recording do not count, also if there were too many for the list of the ring"""
        radio = self.radio(size=1 << 24)
        for _ in range(KNOWN_GAPS + 50):
            for ring in radio.rings:
                ring.write(samples(ring.written, 4, 8))
                ring.lost(4)
        with radio.running():
            program = self.start()
            self.begun(program, 0.1)
            for batches in (1, 2, 5):
                radio.lost(batches)
                radio.passes(0.01)      # else two of them would be one
            for ring in radio.rings:  # two that are really one, in the middle of a unit
                with radio.lock:
                    ring.write(samples(ring.written, 5, 8))
                    ring.lost(3)
                    ring.lost(4)
                    ring.write(samples(ring.written, 7, 8))
            time.sleep(0.05)
            program.send_signal(signal.SIGTERM)
            output, _ = self.ended(program)
        found = self.check(radio)
        for entry, batch in zip(found["files"], BATCH):
            self.assertEqual([count for _, count in entry["lost_by_radio"]], [batch, 2 * batch, 5 * batch, 7])
            self.assertEqual((entry["lost_by_recorder"], entry["unlisted_gaps_of_radio"]), ([], 0))
        self.assertRegex(output, r"lost by the radio 0.0200 s in 4 gaps, by the recorder 0.0000 s\n$")

    def test_many_gaps_at_the_end(self):
        """The radio goes on, and loses more than the ring remembers until the last samples are on the disk"""
        def step():
            radio.write()
            radio.lost()

        radio = self.radio(size=1 << 24)
        with radio.running(step=step):
            self.ended(self.start("--seconds", 0.5, DISK_SYNC="0.2"))
        for entry in self.check(radio)["files"]:
            self.assertEqual(entry["unlisted_gaps_of_radio"], 0)
            self.assertGreater(len(entry["lost_by_radio"]), 50)

    def test_more_gaps_than_the_ring_remembers(self):
        """Their zeros are in the files, and in no list. The program says so, and how many there are"""
        radio = self.radio()
        with radio.running():
            program = self.start()
            self.begun(program, 0.1)
        stands_still(program)
        for _ in range(KNOWN_GAPS + 44):
            for ring, unit in zip(radio.rings, UNIT):
                ring.write(samples(ring.written, unit, 8))
                ring.lost(unit)
        radio.end()
        program.send_signal(signal.SIGCONT)
        self.assertIn("record_samples: the places of 44 more gaps of the radio are not known\n", self.ended(program, 3)[1])
        for entry in self.description()["files"]:
            self.assertEqual((len(entry["lost_by_radio"]), entry["unlisted_gaps_of_radio"]), (KNOWN_GAPS, 44))

    def test_gap_at_the_beginning(self):
        """A program that begins in the middle of a gap: the ring has it in its list, and all of its zeros are still to come"""
        radio = self.radio()
        program = self.start("--seconds", 0.2)
        end = time.monotonic() + 20
        left = 5
        while left and time.monotonic() < end:
            left -= self.counts()
            radio.lost()  # all of it is one
            time.sleep(PAUSE)
        with radio.running():
            self.ended(program)
        for entry in self.check(radio)["files"]:
            self.assertEqual(len(entry["lost_by_radio"]), 1)
            self.assertEqual(entry["lost_by_radio"][0][0], 0)

    def test_gap_over_the_end(self):
        """Only the part of it that is in the files counts"""
        radio = self.radio()
        program = self.start("--seconds", 0.4)
        end = time.monotonic() + 20
        while not self.counts() and time.monotonic() < end:
            radio.write()
            time.sleep(PAUSE)
        for _ in range(5):
            radio.write()
        radio.lost(200)
        self.ended(program)
        for entry in self.check(radio)["files"]:
            (first, count), = entry["lost_by_radio"]
            self.assertGreater(first, 0)
            self.assertEqual(first + count, entry["samples"])

    def test_too_slow(self):
        """The program stands still for longer than the rings hold. It goes on behind that, and nothing wrong is in the files"""
        radio, still, latest = self.radio(size=1 << 24), 0, []
        holds = radio.rings[0].capacity / RATES[0]      # 1.4 s: more than a busy computer lets the program wait
        with radio.running():
            program = self.start()
            self.begun(program, 0.2)
            for _ in range(2):
                stands_still(program)
                before = radio.rings[0].written
                radio.passes(holds + 0.6)
                still += (radio.rings[0].written - before) / RATES[0]
                program.send_signal(signal.SIGCONT)
                self.caught_up(radio)
                latest.append(max((ring.written - 3 * ring.capacity / 4) / ring.rate for ring in radio.rings))
            program.send_signal(signal.SIGINT)
            output, problems = self.ended(program, 3)
        found = self.check(radio)
        self.assertEqual((found["state"], found["reason"]), ("complete", "stopped by a signal"))
        for entry in found["files"]:
            lost = sum(count for _, count in entry["lost_by_recorder"]) / entry["rate"]
            self.assertEqual(len(entry["lost_by_recorder"]), 2)
            self.assertTrue(still - 2 * holds < lost < still, (still, lost))    # What the rings do not hold any more, and a quarter of what they do
            for (start, count), most in zip(entry["lost_by_recorder"], latest):
                self.assertLess(entry["begin"] + (start + count) / entry["rate"], most + 0.001)     # It takes the rest of what is still there
            self.assertEqual(entry["lost_by_radio"], [])
        self.assertIn("record_samples: LOST ", problems)
        self.assertGreater(len(self.check_messages(problems)), 1)
        self.assertRegex(problems, r"\d s OF SAMPLES ARE MISSING, because .*recording did not take them as fast as they came\n$")

    def test_last_samples_are_missing(self):
        """All from somewhere on up to the end were written over before the program could copy them. The files are as long as they should be all the same"""
        radio = self.radio()
        with radio.running():
            program = self.start("--seconds", 3)
            self.begun(program, 0.1)
        program.send_signal(signal.SIGSTOP)
        for _ in range(20):
            radio.write(100)  # 5 s in all
        program.send_signal(signal.SIGCONT)
        self.ended(program, 3)
        found = self.check(radio)
        self.assertEqual((found["state"], found["seconds"]), ("complete", 3))
        for entry in found["files"]:
            (first, count), = entry["lost_by_recorder"]
            self.assertEqual(first + count, entry["samples"])

    def test_slow_disk(self):
        """Too slow for the samples all the time, and without a buffer. So it has to leave some out again and again"""
        radio = self.radio(size=1 << 22)
        with radio.running():
            self.ended(self.start("--seconds", 3, buffer=0, DISK_SLOW="0.037"), 3)
        for entry in self.check(radio)["files"]:
            self.assertGreater(len(entry["lost_by_recorder"]), 3)

    def test_slow_between_the_rings(self):
        """A little too slow for the samples all the time. So some are written over while the program copies them, in one ring and not in another"""
        radio = self.radio(size=1 << 22)
        with radio.running():
            self.ended(self.start("--seconds", 3, DISK_LOOK="0.037"), 3)
        lost = [[(first // unit, count // unit) for first, count in entry["lost_by_recorder"]] for entry, unit in zip(self.check(radio)["files"], UNIT)]
        self.assertGreater(len(lost[0]), 3)
        self.assertTrue(lost[0] != lost[1] or lost[0] != lost[2], lost)

    def test_writer_without_a_pause(self):
        """It goes around as fast as it can, and overtakes the program again and again"""
        radio, data, stop = self.radio(size=1 << 19), samples(0, 1 << 20, 8).reshape(-1, 2), threading.Event()

        def work():
            """Batches that are there already, because to make them takes longer than to write them. The numbers begin again after 2^20 samples"""
            while not stop.is_set():
                for ring, batch in zip(radio.rings, (1536, 512, 1024)):
                    first = ring.written % (1 << 20)
                    part = min(batch, (1 << 20) - first)
                    ring.write(data[first:first + part].ravel())
                    ring.write(data[:batch - part].ravel())

        thread = threading.Thread(target=work)
        thread.start()
        try:
            _, problems = self.ended(self.start("--seconds", 20), 3)
        finally:
            stop.set()
            thread.join()
        found = self.description()
        self.assertIn("LOST", problems)
        self.assertEqual((found["state"], found["seconds"]), ("complete", 20))
        for entry in found["files"]:
            first, count = round(entry["begin"] * entry["rate"]), entry["samples"]
            good = np.ones(count, bool)
            for start, missing in entry["lost_by_recorder"]:
                good[start:start + missing] = False
            got = np.fromfile(self.folder / entry["name"], np.int8).reshape(-1, 2)
            self.assertEqual(len(got), count)
            self.assertFalse(got[~good].any())
            self.assertGreater(good.sum(), 10000)
            numbers = (first + np.flatnonzero(good)) % (1 << 20)
            np.testing.assert_array_equal(got[good], (data >> 8)[numbers])

    def test_gap_longer_than_the_ring(self):
        """It overtakes the program. That is not the fault of the program, but the samples right before it may not have been in the files yet"""
        radio = self.radio()
        with radio.running():
            program = self.start()
            self.begun(program, 0.1)
        self.caught_up(radio, but=0.09)     # The rest comes less than a step later: the program may have it or not
        radio.lost(1000)
        with radio.running():
            time.sleep(0.1)
            program.send_signal(signal.SIGINT)
            _, problems = program.communicate(timeout=30)
        self.check_messages(problems)
        for entry, batch in zip(self.check(radio)["files"], BATCH):
            (start, count), = entry["lost_by_radio"]
            self.assertEqual(count, 1000 * batch)
            for first, late in entry["lost_by_recorder"]:
                self.assertEqual(first + late, start)
                self.assertLess(late / entry["rate"], 0.1)  # a step

    def test_gap_comes_into_one_ring_after_the_other(self):
        """It overtakes the program, which is behind already. The other rings only have the gap a moment later, and then it is not the fault of the
        program there either"""
        radio = self.radio()
        with radio.running():
            program = self.start()
            self.begun(program, 0.2)
        self.caught_up(radio, but=0.09)
        stands_still(program)
        radio.write(100)  # 0.25 s
        count = 3 * radio.rings[0].capacity // (2 * BATCH[0])
        radio.rings[0].lost(count * BATCH[0])
        program.send_signal(signal.SIGCONT)
        time.sleep(0.05)
        for ring, batch in zip(radio.rings[1:], BATCH[1:]):
            ring.lost(count * batch)
        radio.write(10)
        radio.end()
        _, problems = self.ended(program, 3)
        self.check_messages(problems)
        for entry, batch in zip(self.check(radio)["files"], BATCH):
            self.assertEqual([missing for _, missing in entry["lost_by_radio"]], [count * batch])
            self.assertLess(sum(missing for _, missing in entry["lost_by_recorder"]) / entry["rate"], 0.4)

    def test_says_so_at_once(self):
        """The files take nothing for a while. What is lost in that time is on the screen before they go on"""
        radio = self.radio(size=1 << 22)  # 0.34 s
        with radio.running():
            program = self.start("--report", 0.1, buffer=0, DISK_STALL="1000000 4")
            first = program.stderr.readline()
            self.assertLessEqual(self.in_files(), 1000000)      # The write behind that is not over yet
            time.sleep(4)
            program.send_signal(signal.SIGINT)
            output, problems = self.ended(program, 3)
        self.assertIn("LOST", first)
        self.check(radio)
        self.assertGreater(len(self.check_messages(first + problems)), 1)
        lines = [line.split() for line in output.splitlines() if " behind" in line]
        self.assertTrue(any(line[0] == "0" and float(line[-2]) > 0.5 for line in lines), output)

    def test_gap_while_the_files_take_nothing(self):
        """It is longer than the ring, so nothing of it is in the ring any more. But the program does not say that this was its fault"""
        radio = self.radio()
        with radio.running():
            program = self.start(buffer=0, DISK_STALL="600000 3")
            self.begun(program)
            radio.passes(0.4)
        radio.lost(1000)
        time.sleep(0.2)
        radio.write(10)
        radio.end()
        _, problems = self.ended(program, 3)
        self.check(radio)
        self.assertGreater(len(self.check_messages(problems)), 0)

    def test_behind_between_two_lines(self):
        """The line says how far it was behind at most, and not only at this moment. So nobody misses that it was close"""
        radio = self.radio(size=1 << 24)
        with radio.running():
            output, _ = self.ended(self.start("--seconds", 1.5, "--report", 1.3, DISK_STALL="1000000 0.5"))
        line = next(line for line in output.splitlines() if " behind" in line)      # There is a second one if this computer is slow
        self.assertGreater(float(line.split()[4]), 0.4)

    def test_file_server_stalls(self):
        """Without a buffer of its own the rings are one, and it has all of it"""
        radio = self.radio(size=1 << 25)  # 2.7 s
        with radio.running():
            output, _ = self.ended(self.start("--seconds", 3, "--report", 0.1, buffer=0, DISK_STALL="2000000 0.7"))
        self.assertEqual([entry["lost_by_recorder"] for entry in self.check(radio)["files"]], [[]] * 3)
        behind = [float(line.split()[4]) for line in output.splitlines() if " behind" in line]
        self.assertGreater(max(behind), 0.5)
        self.assertLess(min(behind[behind.index(max(behind)):]), 0.4)       # Afterwards. In another line a busy computer may hold it up again


class Buffer(Case):
    """Between the rings, which hold 0.7 s here if not said otherwise, and the files"""

    def lost(self, found: dict) -> float:
        """Seconds, of the ring that has lost most"""
        return max(sum(count for _, count in entry["lost_by_recorder"]) / entry["rate"] for entry in found["files"])

    def behind(self, program: subprocess.Popen, seconds: float) -> None:
        """Waits until the program says that the files are so far behind. It needs a short --report"""
        end = time.monotonic() + 20
        while time.monotonic() < end:
            line = program.stdout.readline()
            self.assertTrue(line, "it has ended")
            if " behind" in line and float(line.split()[4]) >= seconds:
                return
        self.fail("it is never behind")

    def test_stall(self):
        """The files take nothing for longer than the rings hold, and not as long as both together. With the buffer all samples are there, and without it not"""
        for buffer, code in ((24, 0), (0, 3)):  # 3.9 s
            with self.subTest(buffer=buffer):
                self.folder = self.folder.with_name(f"buffer-{buffer}")
                radio = self.radio()
                with radio.running():
                    output, _ = self.ended(self.start("--seconds", 3, "--report", 0.1, buffer=buffer, DISK_STALL="2000000 2"), code)
                found = self.check(radio)
                self.assertEqual((found["state"], found["seconds"]), ("complete", 3))
                self.assertEqual(self.lost(found) > 0, code == 3)
                self.assertGreater(max(float(line.split()[4]) for line in output.splitlines() if " behind" in line), 1)

    def test_stall_at_the_start(self):
        """The first recording.json takes longer than the rings hold. The samples of that time are in the buffer"""
        with (radio := self.radio()).running():
            self.ended(self.start("--seconds", 2.5, buffer=24, DISK_STALL="1 1.5"))
        self.assertEqual(self.lost(self.check(radio)), 0)

    def test_longer_than_both(self):
        """What is lost is in the list and on the screen before the files go on, and all that was in the buffer gets into them"""
        radio = self.radio()
        with radio.running():
            program = self.start(buffer=6, DISK_STALL="1000000 4")  # 1 s
            first = program.stderr.readline()
            self.assertLessEqual(self.in_files(), 1000000)      # The write behind that is not over yet
            time.sleep(4)
            program.send_signal(signal.SIGINT)
            _, problems = self.ended(program, 3)
        self.assertIn("LOST", first)
        found = self.check(radio)
        self.assertGreater(len(self.check_messages(first + problems)), 1)
        self.assertGreater(self.lost(found), 1.5)
        for entry in found["files"]:
            self.assertEqual(len(entry["lost_by_recorder"]), 1)
            start, _ = entry["lost_by_recorder"][0]
            self.assertGreater(start / entry["rate"], 1)  # what the buffer had, and before that what was in the files

    def test_too_slow_all_the_time(self):
        """Half as fast as the samples come. So one piece after the other goes through the buffer, and between them samples are missing"""
        radio = self.radio(size=1 << 21)  # 0.17 s
        with radio.running():
            _, problems = self.ended(self.start("--seconds", 4, buffer=2, DISK_RATE="3000000"), 3)
        found = self.check(radio)
        self.assertEqual((found["state"], found["seconds"]), ("complete", 4))
        self.check_messages(problems)
        for entry in found["files"]:
            self.assertGreater(len(entry["lost_by_recorder"]), 3)
        self.assertGreater(self.lost(found), 0.5)

    def test_large_writes(self):
        """Each write takes the same time here, however large it is. One for each step would take too long, as in test_slow_disk"""
        radio = self.radio()
        with radio.running():
            self.ended(self.start("--seconds", 3, buffer=24, DISK_SLOW="0.037"))
        self.assertEqual(self.lost(self.check(radio)), 0)

    def test_ends_while_it_is_full(self):
        """And some samples are in the rings only. All of them get into the files: after a signal, and if the program with the radio has ended"""
        for how, reason in (("signal", "stopped by a signal"), ("end", "the program that writes the samples has ended")):
            with self.subTest(how=how):
                self.folder = self.folder.with_name(how)
                radio = self.radio(size=1 << 25)  # 2.7 s, so there is time enough between the line that says 1.3 s and the end
                with radio.running():
                    program = self.start("--report", 0.1, buffer=6, DISK_STALL="1000000 5")
                    self.behind(program, 1.3)
                    with radio.lock:  # between two batches: all rings have the same time
                        before = radio.rings[0].written
                    if how == "signal":
                        program.send_signal(signal.SIGTERM)
                if how == "end":
                    radio.end()
                self.ended(program)
                found = self.check(radio)
                self.assertEqual((found["state"], found["reason"], self.lost(found)), ("complete", reason, 0))
                entry = found["files"][0]
                end = round(entry["begin"] * entry["rate"]) + entry["samples"]
                if how == "signal":
                    self.assertGreaterEqual(end, before)
                else:
                    self.assertEqual(end, radio.rings[0].written)

    def test_second_signal(self):
        """The files take nothing any more. The first signal waits for them, and the second one does not. recording.json was right before, and still is"""
        radio = self.radio()
        with radio.running():
            program = self.start("--report", 0.1, DISK_STALL="20000000 1000")
            self.begun(program)
            self.behind(program, 1)
            program.send_signal(signal.SIGTERM)
            time.sleep(0.5)
            self.assertIsNone(program.poll())
            program.send_signal(signal.SIGTERM)
            program.communicate(timeout=30)
        self.assertEqual(program.returncode, -signal.SIGTERM)
        found = self.check(radio, exact=False)
        self.assertEqual(found["state"], "running")
        self.assertGreater(found["seconds"], 1)

    def test_error_while_it_is_full(self):
        """What is in the buffer then is not in the files, and recording.json does not say that it is"""
        radio = self.radio()
        with radio.running():
            _, problems = self.ended(self.start(buffer=6, DISK_STALL="12000000 1.5", DISK_ROOM="15000000"), 1)
        found = self.check(radio)
        self.assertEqual(found["state"], "stopped")
        self.assertRegex(found["reason"], r"^cannot write samples-\d.sc8: No space left on device$")
        self.assertIn(found["reason"], problems)

    def test_as_small_as_possible(self):
        for buffer in ("0", "0.0"):
            with self.subTest(buffer=buffer):
                self.folder = self.folder.with_name(buffer)
                radio = self.radio(size=1 << 25)        # 2.7 s, as a busy computer can hold up the program too
                with radio.running():
                    output, _ = self.ended(self.start("--seconds", 0.5, buffer=buffer))
                self.assertRegex(output, r"\. The buffer has 0\.\d MB, for 0\.0\d s\n")
                self.assertEqual(self.lost(self.check(radio)), 0)

    def test_how_much(self):
        """If nobody says it: 256 MB, but no more than a third of the memory that is available"""
        with self.radio().running():
            for kilobytes, megabytes in ((60000, 20.48), (30000, 10.24)):
                self.folder = self.folder.with_name(str(kilobytes))
                output, _ = self.ended(self.start("--seconds", 0.1, buffer=None, DISK_MEMORY=str(kilobytes)))
                found, = re.findall(r"The buffer has (\d+\.\d) MB, for (\d+\.\d\d) s\n", output)
                self.assertTrue(megabytes - 0.6 < float(found[0]) < megabytes + 0.1, output)  # whole steps
                self.assertAlmostEqual(float(found[1]), float(found[0]) / 6.144, delta=0.02)
        self.assertIn("256 if not given", self.ended(subprocess.Popen([self.program, "--help"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True))[0])

    def test_no_memory(self):
        """It says so at the start, and leaves nothing behind"""
        with self.radio().running():
            for buffer, available, message in ((1e9, 14000000, "too much: of the 14336 MB of memory that are available it can have 10752. Give less"),
                                               (24, 30000, "a buffer of 24 MB is too much: of the 31 MB of memory that are available it can have 23."),
                                               (1e9, 10 ** 15, "cannot get 1000000000 MB of memory for the buffer: Cannot allocate memory")):
                with self.subTest(buffer=buffer, available=available):
                    output, problems = self.ended(self.start(buffer=buffer, DISK_MEMORY=str(available)), 1)
                    self.assertIn(message, problems)
                    self.assertEqual(output, "")
                    self.assertFalse(self.folder.exists())

    def test_no_memory_before_the_radio_runs(self):
        """It does not wait for the rings first: nobody may be there any more when they come"""
        output, problems = self.ended(self.start(buffer=24, DISK_MEMORY="30000"), 1)
        self.assertIn("a buffer of 24 MB is too much", problems)
        self.assertEqual(output, "")
        self.assertFalse(self.folder.exists())

    def test_swap(self):
        """The program says if Linux can swap the buffer out: then it may be slow when it is needed"""
        with self.radio().running():
            for swap in (1000, 0):
                self.folder = self.folder.with_name(str(swap))
                output, _ = self.ended(self.start("--seconds", 0.1, DISK_MEMORY="60000", DISK_SWAP=str(swap)))
                self.assertEqual("\nLinux can swap the buffer out" in output, swap > 0, output)


class Ends(Case):
    def test_signals(self):
        """Without --seconds that is how it should end"""
        radio = self.radio()
        for number, options, code, state in ((signal.SIGINT, (), 0, "complete"), (signal.SIGTERM, (), 0, "complete"), (signal.SIGHUP, (), 0, "complete"),
                                             (signal.SIGTERM, ("--seconds", 100), 1, "stopped")):
            with self.subTest(number=number, options=options), radio.running():
                self.folder = self.folder.with_name(f"{number}-{code}")
                program = self.start(*options)
                self.begun(program, 0.1)
                program.send_signal(number)
                self.ended(program, code)
                found = self.check(radio)
                self.assertEqual((found["state"], found["reason"]), (state, "stopped by a signal"))
                self.assertGreater(found["seconds"], 0.1)

    def test_parent(self):
        """With --parent it ends when the program that has started it is killed, also while it waits. Without it, it goes on"""
        radio = self.radio()
        names = [f"{self.shared}/ring-{n}" for n in range(3)]
        for waits in (False, True):
            with self.subTest(waits=waits), contextlib.nullcontext() if waits else radio.running():
                script = f'"$@" --parent $$ {self.folder} {" ".join(names)} & wait'
                shell = subprocess.Popen(["sh", "-c", script, "sh", self.program, "--memory", f"{self.shared}/memory", "--buffer", "8"],
                                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
                self.addCleanup(shell.communicate)
                self.addCleanup(shell.kill)
                if waits:
                    self.assertIn("waiting for samples", shell.stdout.readline())
                else:
                    self.begun(shell, 0.1)
                shell.kill()
                said = shell.stdout.read()      # until the recorder has ended too
                self.assertIn("stopped before there were samples" if waits else " s in ", said)
            if not waits:
                self.assertEqual(self.check(radio)["reason"], "stopped by a signal")
                self.folder = self.folder.with_name("another")
        self.assertFalse(self.folder.exists())

    def test_writer_ends(self):
        """The last samples of it are there too, as far as all rings have them"""
        for state, options, code, expected, reason in ((ENDED, (), 0, "complete", "the program that writes the samples has ended"),
                                                       (ENDED, ("--seconds", 100), 1, "stopped", "the program that writes the samples has ended"),
                                                       (FAILED, (), 1, "stopped", "the program that writes the samples has ended with an error"),
                                                       (None, ("--silence", 2), 1, "stopped", "no new samples for 2.0 s")):
            with self.subTest(state=state, options=options):
                self.folder = self.folder.with_name(f"{state}-{code}")
                radio = self.radio()
                with radio.running():
                    program = self.start(*options)
                    self.begun(program, 0.1)
                radio.rings[0].write(samples(radio.rings[0].written, 100, 8))
                radio.rings[1].write(samples(radio.rings[1].written, 11, 8))
                radio.rings[2].write(samples(radio.rings[2].written, 100, 8))
                if state is not None:
                    radio.end(state)
                _, problems = self.ended(program, code)
                found = self.check(radio)
                self.assertEqual((found["state"], found["reason"]), (expected, reason))
                self.assertEqual("stopped early: " + reason in problems, code == 1)
                for entry, ring, unit in zip(found["files"], radio.rings, UNIT):  # 8 samples of the second ring are two units
                    end = round(entry["begin"] * ring.rate) + entry["samples"]
                    self.assertEqual(end, radio.rings[1].written // 4 * unit)

    def test_new_writer_in_the_same_memory(self):
        """The ring that is open knows nothing of the samples that another program writes there"""
        radio = self.radio()
        with radio.running():
            program = self.start("--silence", 5)
            self.begun(program, 0.1)
            program.send_signal(signal.SIGSTOP)
            time.sleep(0.1)
        other = self.radio()
        for ring in other.rings:
            ring.write(np.full(2 * 4000, 0x5500, np.int16))
        program.send_signal(signal.SIGCONT)
        self.assertIn("another program has begun to write samples into this memory", self.ended(program, 1)[1])
        self.assertEqual(self.check(radio)["state"], "stopped")

    def test_new_writer_that_has_no_ring_yet(self):
        """usrp_source fills the memory with zeros before it makes its rings. Until then no ring says anything about that"""
        radio = self.radio()
        radio.write(400)  # more than all of the memory, as that program has it from the beginning
        with radio.running():
            program = self.start("--silence", 5)
            self.begun(program, 0.1)
            program.send_signal(signal.SIGSTOP)
            time.sleep(0.1)
        np.memmap(radio.memory, np.int16, "r+")[:] = 0
        program.send_signal(signal.SIGCONT)
        self.assertIn("another program has begun to write samples into this memory", self.ended(program, 1)[1])
        self.assertEqual(self.check(radio)["state"], "stopped")

    def test_same_writer_with_new_pages(self):
        """Linux may also give the memory a new time for the program that has always written there, such as when it was swapped out"""
        radio = self.radio()
        radio.write(400)
        with radio.running():
            program = self.start("--seconds", 0.5)
            self.begun(program, 0.1)
            os.utime(radio.memory)
            self.ended(program)
        self.check(radio)

    def test_last_samples_of_a_dead_writer(self):
        """They are in the files long before the program gives up waiting. Because then another one, with rings of other names, may be writing there"""
        radio = self.radio(size=1 << 24)
        with radio.running():
            program = self.start("--silence", 5)
            self.begun(program, 0.1)
        begin = time.monotonic()
        self.caught_up(radio)
        self.assertLess(time.monotonic() - begin, 4)
        np.memmap(radio.memory, np.int16, "r+")[:] = 0x5500
        self.ended(program, 1)
        found = self.check(radio)
        self.assertEqual((found["state"], found["reason"]), ("stopped", "no new samples for 5.0 s"))
        for entry, ring in zip(found["files"], radio.rings):
            self.assertEqual(round(entry["begin"] * ring.rate) + entry["samples"], ring.written)

    def test_room_for_others(self):
        """--keep: it ends as with SIGINT when another program has filled the disk so far, and does not begin with less"""
        free, radio = self.folder.with_name("free"), self.radio()
        for options, code, state in (((), 0, "complete"), (("--seconds", 100), 1, "stopped")):
            with self.subTest(options=options), radio.running():
                self.folder = self.folder.with_name(state)
                free.write_text("2e9")
                program = self.start("--keep", 1e9, *options, DISK_FREE=str(free))
                self.begun(program, 2.5)        # It has looked at least once
                free.write_text("1e9")
                output, problems = self.ended(program, code)
                found, reason = self.description(), "there is no more room: the last 1 GB always stays free"
                self.assertEqual((found["state"], found["reason"]), (state, reason))
                self.assertIn(reason, problems if code else output)
        self.check(radio)
        self.folder = self.folder.with_name("another")
        with radio.running():
            self.assertIn("has only room for 0.0 GB", self.ended(self.start("--keep", 1e9, DISK_FREE=str(free)), 1)[1])
        self.assertFalse(self.folder.exists())

    def test_full_disk(self):
        """What recording.json says is there, although there was no room for it either. Or the error comes later, as from a file server, and the
        samples of the last seconds are not there, although the disk has taken them"""
        for disk, error in (("DISK_ROOM", "No space left on device"), ("DISK_LATE", "Input/output error")):
            with self.subTest(disk=disk):
                self.folder = self.folder.with_name(disk)
                radio = self.radio()
                with radio.running():
                    _, problems = self.ended(self.start("--seconds", 100, **{disk: "30000000"}), 1)  # 5 s, so that a slow disk of this computer does no harm
                found = self.check(radio)
                self.assertEqual(found["state"], "stopped")
                self.assertRegex(found["reason"], rf"^cannot write samples-\d.sc8: {error}$")
                self.assertIn(found["reason"], problems)
                self.assertGreater(found["seconds"], 1.5)
                self.assertFalse((self.folder / "recording.json.new").exists())

    def test_error_while_a_write_hangs(self):
        """The file server says that samples are lost, and another write does not come back yet. A signal in this time does not make it a good recording"""
        radio = self.radio()
        with radio.running():
            program = self.start(DISK_LATE="1000000", DISK_STALL="1300000 3")
            self.begun(program, 0.05)
            end = time.monotonic() + 20
            while len(os.listdir(f"/proc/{program.pid}/task")) > 2:  # until the thread that asks the disk has the error, and ends
                self.assertLess(time.monotonic(), end)
                time.sleep(0.01)
            program.send_signal(signal.SIGINT)
            _, problems = self.ended(program, 1)
        found = self.description()
        self.assertEqual(found["state"], "stopped")
        self.assertRegex(found["reason"], r"^cannot write samples-\d.sc8: Input/output error$")
        self.assertIn("stopped early: " + found["reason"], problems)

    def test_no_room_for_the_description(self):
        """The samples of the end make room for it"""
        radio = self.radio()
        with radio.running():
            self.ended(self.start("--seconds", 0.5, DISK_ROOM=str(2 * (768000 + 256000 + 512000) + 10)), 1)
        found = self.check(radio)
        self.assertEqual((found["state"], found["reason"]), ("stopped", "cannot write recording.json: No space left on device"))
        self.assertTrue(0.3 < found["seconds"] < 0.5)

    def test_power_cut(self):
        """The program is gone from one moment to the next. recording.json was whole at every moment, and says less than there is, but nothing wrong"""
        radio, states = self.radio(), set()
        with radio.running():
            program = self.start("--seconds", 100)
            self.begun(program)
            self.assertEqual((self.description()["state"], self.description()["seconds"]), ("running", 0))
            end = time.monotonic() + 20
            while len(states) < 3:
                states.add(self.description()["seconds"])
                self.assertLess(time.monotonic(), end)
            program.kill()
            program.wait()
        found = self.check(radio, exact=False)
        self.assertEqual((found["state"], found["reason"]), ("running", ""))
        self.assertGreater(found["seconds"], 3)


class Corrected(Case):
    """What the program with the radio says about the correction of its clock"""
    STATE = "ok mode={} center=1582500000 rate=61440000 gain=50 {}number=1 busy=0"

    def says(self, words: str = "", mode: str = "bands", radio: Optional[Radio] = None) -> Talker:
        """As usrp_source. Without words it is an old one. {}: the seconds since the first question, so that a value tells when it was asked for. radio: for check_last()"""
        self.asked, self.given = None, []

        def answer(line: str) -> str:
            self.assertEqual(line, "state")
            now = time.monotonic()
            self.asked = self.asked or now
            value = f"{now - self.asked:.3f}"
            if radio:
                self.given.append((min(ring.written / ring.rate for ring in radio.rings), float(value)))
            return self.STATE.format(talker.mode, talker.words.replace("{}", value))

        path = self.shared / "control"
        path.unlink(missing_ok=True)
        talker = Talker(path, answer)
        talker.mode, talker.words = mode, words and words + " "
        self.addCleanup(talker.close)
        return talker

    def check_last(self, found: dict) -> None:
        """ppm_last is what was said last before the last sample of the files, whenever this computer had the time for that. An answer counts from the moment on when
        it has arrived. So if the last question before the end came right before it, the answer may have been too late"""
        end = found["files"][0]["begin"] + found["seconds"]
        before = [(at, value) for at, value in self.given if at < end]
        good = [value for _, value in before[-2 if end - before[-1][0] < 0.3 else -1:]]
        self.assertIn(-found["clock_correction"]["ppm_last"], good, (end, self.given))

    def record(self, *options, code: int = 0, name: str = "", **environment) -> tuple:
        """(recording.json, the lines on the screen)"""
        self.folder = self.folder.with_name(name or "recording")
        output, _ = self.ended(self.start("--control", self.shared / "control", *options, **environment), code)
        return self.description(), output

    def test_at_the_beginning_and_at_the_end(self):
        with (radio := self.radio()).running():
            self.says("correct=gps correct_there=1 ppm=-{} gear=slow gps_seconds=30", radio=radio)
            found, output = self.record("--seconds", 2.6, "--report", 0.5)
            clock = found["clock_correction"]
            self.assertEqual((list(clock), clock["mode"], clock["ppm_first"]), (["mode", "ppm_first", "ppm_last"], "gps", 0))
            self.assertGreater(-clock["ppm_last"], 0.9)
            self.check_last(found)
            self.assertLess(list(found).index("clock_correction"), list(found).index("files"))      # The view reads only the beginning of a long one
            lines = re.findall(r"^\d s: up to .* by the recorder 0.0000 s; clock correction gps, 0 to (\S+) ppm$", output, re.M)
            self.assertGreaterEqual(len(lines), 4)
            self.assertEqual(sorted(lines, key=lambda text: -float(text)), lines)
            self.assertRegex(output, rf"\n2.600 s in .* by the recorder 0.0000 s; clock correction gps, 0 to {clock['ppm_last']} ppm\n$")
            # Also of a very short one, and what does not change
            self.says("correct=fixed correct_there=1 ppm=-0.73 gear=fixed gps_seconds=0")
            self.assertEqual(self.record("--seconds", 0.01, name="short")[0]["clock_correction"], {"mode": "fixed", "ppm_first": -0.73, "ppm_last": -0.73})
            self.says("correct=off correct_there=1 known_ppm=-0.73 known_seconds=120")
            found, output = self.record("--seconds", 0.01, name="off")
            self.assertEqual(found["clock_correction"], {"mode": "off"})
            self.assertRegex(output, "; clock correction off\n$")
            # The wide stream has no correction, whatever is chosen for later
            self.says("correct=gps correct_there=1 ppm=-0.73 gear=slow gps_seconds=30", "wide")
            self.assertEqual(self.record("--seconds", 0.01, name="wide")[0]["clock_correction"], {"mode": "off"})

    def test_power_saving(self):
        """In the FPGA, for the wide stream too. An older program says nothing about it"""
        with self.radio().running():
            for number, (words, mode, expected) in enumerate((
                    ("correct=off power_saving=on power_saving_there=1", "bands", True), ("correct=off power_saving=off power_saving_there=1", "bands", False),
                    ("correct=off power_saving=off power_saving_there=0", "bands", False),
                    ("correct=gps ppm=-0.5 gear=slow power_saving=on power_saving_there=1", "bands", True),
                    ("correct=off power_saving=on power_saving_there=1", "wide", True), ("correct=gps ppm=-0.5 gear=slow power_saving=off", "wide", False),
                    ("correct=off", "bands", None), ("correct=off power_saving=", "bands", None), ("power_saving=on", "bands", None))):
                with self.subTest(words=words, mode=mode):
                    self.says(words, mode)
                    found, output = self.record("--seconds", 0.01, name=f"choice {number}")
                    self.assertIs(found.get("power_saving"), expected)
                    self.assertEqual("power_saving" in found, expected is not None)
                    self.assertNotIn("saving", output)
                    if expected is not None:
                        self.assertLess(list(found).index("power_saving"), list(found).index("files"))

    def test_connector(self):
        """It is that of the rings, whoever is asked and whatever is said there: a change may be on its way. One that nobody knows is not said"""
        self.says("correct=off connector=A-RX2 connectors=A-TXRX,A-RX2,B-RX2,B-TXRX connected=A-RX2:GNSS:30")
        for connectors, expected in (((1, 1, 1), "A-TXRX"), ((2, 2, 2), "A-RX2"), ((3, 3, 3), "B-RX2"), ((4, 4, 4), "B-TXRX"), ((0, 0, 0), None),
                                     ((5, 5, 5), None), ((2, 2, 3), None), ((0, 2, 2), None)):
            for control in (True, False):
                with self.subTest(connectors=connectors, control=control), self.radio(connectors=connectors).running():
                    self.folder = self.folder.with_name(f"{connectors} {control}")
                    self.ended(self.start(*(("--control", self.shared / "control") if control else ()), "--seconds", 0.01))
                    found = self.description()
                    self.assertEqual((found.get("connector"), "connector" in found), (expected, expected is not None))
                    self.assertEqual("clock_correction" in found, control)
                    self.assertEqual(found.get("antenna"), "GNSS" if control and expected == "A-RX2" else None)
                    if expected:        # The view reads only the beginning of a long one
                        self.assertLess(list(found).index("connector"), list(found).index("files"))

    def test_antenna(self):
        """The name that somebody has given to the one at the connector of the rings"""
        most = "Aa0.-_" + "x" * 14
        with self.radio(connectors=(3, 3, 3)).running():
            for number, (connected, expected) in enumerate((
                    ("B-RX2:900_MHz", "900_MHz"), ("A-RX2:GNSS:30,B-RX2:900_MHz", "900_MHz"), ("B-RX2:2.4_GHz:12.5,A-RX2:GNSS:30", "2.4_GHz"),
                    (f"A-TXRX:B-RX2,B-RX2:{most}:0,B-TXRX:x", most), ("A-RX2:GNSS:30", None), ("B-RX2", None), ("B-RX2:", None), ("B-RX2::30", None), ("", None),
                    (",,:,", None), ("B-RX", None), ("B-RX22:x", None), ("AB-RX2:x", None), (f"B-RX2:{most}x", None), ('B-RX2:x"y', None), ("B-RX2:\\", None),
                    ("B-RX2:\u00fc", None))):
                with self.subTest(connected=connected):
                    self.says(f"correct=off power_saving=on connector=A-RX2 connected={connected}")
                    found, _ = self.record("--seconds", 0.01, name=f"antenna {number}")
                    self.assertEqual((found["connector"], found.get("antenna"), "antenna" in found), ("B-RX2", expected, expected is not None))
                    if expected:
                        self.assertLess(list(found).index("antenna"), list(found).index("files"))
            self.says("correct=off")
            self.assertNotIn("antenna", self.record("--seconds", 0.01, name="old")[0])

    def test_antenna_of_the_next_program(self):
        """It has another one at this connector, and is the first that says anything. That was after the last sample of these rings"""
        radio, talker = self.radio(connectors=(2, 2, 2)), self.says("correct=off power_saving=on connected=A-RX2:900_MHz")
        good, talker.answers = talker.answers, lambda _: "error"
        program = self.start("--control", self.shared / "control", "--silence", 6)
        with radio.running():
            self.begun(program, 0.5)
        talker.answers, heard = good, len(talker.heard)
        self.until(lambda: len(talker.heard) >= heard + 2)
        radio.end()
        self.ended(program)
        found = self.check(radio)
        self.assertEqual([found.get(name) for name in ("connector", "antenna", "power_saving", "clock_correction")], ["A-RX2", None, None, None])

    def test_on_its_way(self):
        """In the fast gear, and not near to what GPS says, or GPS has said nothing. One such answer is enough, whatever comes later"""
        gps = "correct=gps correct_there=1 ppm={} gear={} gps_seconds=14"
        with self.radio().running():
            for number, (ppm, gear, known, settled) in enumerate(((0, "fast", "", False), (-0.67, "fast", " known_ppm=-0.73", False),
                                                                  (-0.69, "fast", " known_ppm=-0.73", True),       # The pulses have ended before it was slow
                                                                  (-0.73, "fast", " known_ppm=x", False), (-0.5, "slow", " known_ppm=-0.73", True),
                                                                  (-0.5, "slow", "", True))):
                with self.subTest(ppm=ppm, gear=gear, known=known):
                    self.says(gps.format(ppm, gear) + known)
                    found, output = self.record("--seconds", 0.01, name=str(number))
                    self.assertEqual(found["clock_correction"], {"mode": "gps", "ppm_first": ppm, "ppm_last": ppm} | ({} if settled else {"settled": False}))
                    self.assertTrue(output.endswith(f"; clock correction gps, {ppm} to {ppm} ppm{'' if settled else ', not settled'}\n"), output)
            for name, words in (("fixed", "correct=fixed ppm=-0.5 gear=fixed"), ("off", "correct=off")):
                self.says(words + " known_ppm=-0.73")
                self.assertNotIn("settled", self.record("--seconds", 0.01, name=name)[0]["clock_correction"])
            talker = self.says(gps.format(-0.1, "fast"))
            self.folder = self.folder.with_name("longer")
            program = self.start("--control", self.shared / "control", "--seconds", 5.5)
            while not talker.heard:
                time.sleep(0.01)
            talker.words = gps.format(-0.73, "slow") + " "
            self.ended(program)         # So long that recording.json was written a few times, and what is old was forgotten
        self.assertEqual(self.description()["clock_correction"], {"mode": "gps", "ppm_first": -0.1, "ppm_last": -0.73, "settled": False})

    def test_nobody_knows(self):
        """An old program, none, or one that talks nonsense. The recording is as good as ever, and says nothing about it"""
        radio = self.radio()
        with radio.running():
            for number, words in enumerate(("", "ppm=-0.73 gear=slow", "correct=gps", "correct=gps ppm=", "correct=gps ppm=nan", "correct=gps ppm=1e999",
                                            "correct=fixed ppm=5x", "correct= ppm=5", 'correct="},{ ppm=5', "correct=gps ppm=5000")):
                with self.subTest(words=words):
                    self.says(words)
                    found, output = self.record("--seconds", 0.01, name=str(number))
                    self.assertNotIn("clock_correction", found)
                    self.assertNotIn("correction", output)
            for number, answer in enumerate(("error no", "", "x" * 9999, "ok " * 2000, "correct=off", "\0")):
                with self.subTest(answer=answer[:20]):
                    self.says().answers = lambda _, answer=answer: answer
                    self.assertNotIn("clock_correction", self.record("--seconds", 0.01, name=f"answer {number}")[0])
            for number, path in enumerate(("none", "memory", "x" * 200)):
                with self.subTest(path=path):
                    self.folder = self.folder.with_name(f"path {number}")
                    self.ended(self.start("--control", self.shared / path, "--seconds", 0.01))
                    self.assertNotIn("clock_correction", self.description())
        self.check(radio)

    def test_a_program_that_hangs(self):
        """It holds up neither the samples nor the end for long. What it says later counts from then on"""
        radio = self.radio()
        with radio.running():
            talker = self.says("correct=gps ppm=-0.5")
            good, talker.answers = talker.answers, lambda _: None
            begin = time.monotonic()
            found, _ = self.record("--seconds", 1.3)
            self.assertNotIn("clock_correction", found)
            self.assertLess(time.monotonic() - begin, 4)
            program = self.start("--control", self.shared / "control")      # The same folder: it refuses
            self.ended(program, 1)
            self.folder = self.folder.with_name("later")
            program = self.start("--control", self.shared / "control")
            self.begun(program, 0.3)
            talker.answers, heard = good, len(talker.heard)
            self.until(lambda: len(talker.heard) >= heard + 2)      # One question may have been on its way
            radio.passes(0.5)
            program.send_signal(signal.SIGINT)
            self.ended(program)
        self.assertEqual(self.check(radio)["clock_correction"], {"mode": "gps", "ppm_first": -0.5, "ppm_last": -0.5})

    def test_new_rings(self):
        """After other settings, or a new start of the program, it speaks about samples that are not in these files. The rings can be there without a new sample
        for a while, and `record_samples` only finds out later that they are over"""
        for how in ("other settings", "killed"):
            with self.subTest(how=how):
                self.folder = self.folder.with_name(how)
                radio, talker = self.radio(), self.says("correct=gps ppm=-0.5")
                program = self.start("--control", self.shared / "control", "--silence", 6)      # Until then it asks a few times
                with radio.running():
                    self.begun(program, 1.2)
                talker.words = "correct=fixed ppm=0.9 " if how == "killed" else "correct=off "
                heard = len(talker.heard)
                self.until(lambda talker=talker, heard=heard: len(talker.heard) >= heard + 2)
                if how == "other settings":
                    radio.end()
                output, _ = self.ended(program, 1 if how == "killed" else 0)
                self.assertEqual(self.check(radio)["clock_correction"], {"mode": "gps", "ppm_first": -0.5, "ppm_last": -0.5})
                self.assertTrue(output.endswith("; clock correction gps, -0.5 to -0.5 ppm\n"), output)

    def test_the_program_goes_away(self):
        """The last that it has said stays"""
        radio = self.radio()
        talker = self.says("correct=gps ppm=-{}", radio=radio)
        with radio.running():
            program = self.start("--control", self.shared / "control")
            self.until(lambda: len(talker.heard) >= 3)
            radio.passes(0.5)
        talker.close(killed=True)
        radio.end(FAILED)
        self.ended(program, 1)
        found = self.check(radio)
        self.assertEqual((found["reason"], found["clock_correction"]["ppm_first"]), ("the program that writes the samples has ended with an error", 0))
        self.assertGreater(-found["clock_correction"]["ppm_last"], 0.9)
        self.check_last(found)

    def test_killed(self):
        """Or the power goes off. What was written the last time is right"""
        radio = self.radio()
        with radio.running():
            self.says("correct=gps ppm=-{}", radio=radio)
            program = self.start("--control", self.shared / "control")
            self.begun(program)
            self.assertNotIn("clock_correction", self.description())        # There is no sample yet
            end = time.monotonic() + 20
            while (found := self.description())["seconds"] < 3:
                self.assertLess(time.monotonic(), end)
                time.sleep(0.05)
            program.kill()
            program.wait()
        clock = found["clock_correction"]
        self.assertEqual((found["state"], clock["mode"], clock["ppm_first"]), ("running", "gps", 0))
        self.check_last(found)

    def test_files_that_are_behind(self):
        """What was said when the last sample of the files came, and not what was said later. The files stand still for a while, and then have no more room"""
        radio = self.radio(size=1 << 24)
        with radio.running():
            self.says("correct=gps ppm=-{}", radio=radio)
            found, output = self.record(code=1, DISK_STALL="12000000 3.5", DISK_ROOM="13000000")
        clock = self.check(radio)["clock_correction"]
        self.assertLess(found["seconds"], 2.5)
        self.assertGreater(time.monotonic() - self.asked, 4)
        self.check_last(found)
        self.assertIn(f"to {clock['ppm_last']} ppm\n", output)

    def test_no_room_for_the_description(self):
        """The files get shorter for it. If the last answer came in the part that is gone, the one before is still known"""
        radio, lasts = self.radio(), []
        with radio.running():
            for seconds in (1.04, 1.06, 1.08, 1.1):
                with self.subTest(seconds=seconds):
                    self.says("correct=gps ppm=-{}", radio=radio)
                    found, _ = self.record("--seconds", seconds, name=str(seconds), code=1, DISK_ROOM=str(round(2 * seconds * sum(RATES)) + 10))
                    self.assertEqual(found["reason"], "cannot write recording.json: No space left on device")
                    self.assertLess(found["seconds"], seconds)
                    lasts.append(-found["clock_correction"]["ppm_last"])
                    self.check_last(found)
        self.assertEqual(lasts[0], 0)


class Begins(Case):
    def test_never_over_another_one(self):
        """But another file may be in the folder already, such as that of the GPS receiver"""
        radio = self.radio()
        self.folder.mkdir()
        (self.folder / "radio.nmea").write_text("$")
        with radio.running():
            self.ended(self.start("--seconds", 0.1))
            before = {path.name: path.read_bytes() for path in self.folder.iterdir()}
            for message in ("there is a recording in", "samples-0.sc8: File exists"):
                self.assertIn(message, self.ended(self.start("--seconds", 0.1), 1)[1])
                self.assertEqual({path.name: path.read_bytes() for path in self.folder.iterdir()}, before)
                (self.folder / "recording.json").unlink(missing_ok=True)  # now only the files of the samples are there
                before.pop("recording.json", None)

    def test_two_at_once(self):
        """Only one of them gets the folder"""
        radio = self.radio()
        with radio.running():
            programs = [self.start("--seconds", 0.2) for _ in range(5)]
            codes = [(program.communicate(timeout=30), program.returncode)[1] for program in programs]
        self.assertEqual(sorted(codes), [0, 1, 1, 1, 1])
        self.check(radio)

    def test_no_room(self):
        with self.radio().running():
            _, problems = self.ended(self.start("--seconds", 1e9), 1)
            self.assertRegex(problems, r"^record_samples: 1000000000 s need 6144000.0 GB, and .*recording has only room for \d+\.\d GB\n$")
            self.assertFalse(self.folder.exists())
            self.assertRegex(self.ended(self.start(DISK_ROOM="10"), 1)[1], "^record_samples: cannot write .*/recording.json: No space left on device\n$")
            self.assertFalse(self.folder.exists())
            self.folder = self.folder / "no" / "folder"
            self.assertIn("No such file or directory", self.ended(self.start(), 1)[1])

    def test_waits_for_the_radio(self):
        """The rings of an earlier run are not taken: neither those that have ended, nor those of a program that was killed"""
        program = self.start("--seconds", 0.1)
        self.assertRegex(program.stdout.readline(), "^waiting for samples: .*memory: No such file or directory\n")
        (hidden := self.shared / "hidden").mkdir()
        old = Radio(hidden)
        self.addCleanup(old.close)
        old.move(self.shared)       # All at once: the program looks at any time
        self.assertRegex(program.stdout.readline(), "ring-0: no new samples\n")
        old.end()
        self.assertRegex(program.stdout.readline(), "ring-0: the program that has written it has ended\n")
        self.assertEqual(sorted(path.name for path in self.folder.iterdir()), ["recording.json.new"])
        radio = self.radio()
        with radio.running():
            self.ended(program)
        self.check(radio)

    def test_memory_of_other_rings(self):
        """A file that was left over, for example. The rings cannot tell, but nothing changes in it when they get samples"""
        radio = self.radio()
        (self.shared / "old").write_bytes(bytes(1 << 23))
        with radio.running():
            program = self.start(memory="old")
            self.assertRegex(program.stdout.readline(), "^waiting for samples: .*ring-0: its samples change nothing in the file of --memory. ")
            program.send_signal(signal.SIGINT)
            self.ended(program, 1)
        self.assertFalse(self.folder.exists())

    def test_killed_while_it_waited(self):
        """The folder has a file that belongs to nobody then. The next one says what that is"""
        program = self.start()
        program.stdout.readline()
        program.kill()
        program.wait()
        with self.radio().running():
            self.assertRegex(self.ended(self.start("--seconds", 0.1), 1)[1], "recording.json.new is there already. .*, or it was killed .* delete this file\n$")
            (self.folder / "recording.json.new").unlink()
            self.ended(self.start("--seconds", 0.1))

    def test_nothing_left_behind_on_nfs(self):
        """A file that is deleted while it is open stays there under another name, and so does its folder"""
        with self.radio(begins=(0.0, 0.3 / RATES[1], 0.0)).running():
            self.assertIn("no samples of the same instant", self.ended(self.start(DISK_NFS="1"), 1)[1])
        self.assertFalse(self.folder.exists())

    def test_stopped_while_it_waits(self):
        program = self.start()
        program.stdout.readline()
        program.send_signal(signal.SIGINT)
        self.assertIn("stopped before there were samples", self.ended(program, 1)[1])
        self.assertFalse(self.folder.exists())
        self.assertFalse((self.shared / "memory").exists())  # that is for the program with the radio

    def test_options(self):
        for options, message in ((("--seconds", "x"), "x is no number"), (("--seconds", "0"), "0 is no number above 0"),
                                 (("--format", "sc12"), "record_samples --memory"),
                                 (("--more",), "record_samples --memory"), (("--buffer", "-1"), "-1 is no number from 0 on"),
                                 (("--buffer", "x"), "x is no number")):
            with self.subTest(options=options):
                self.assertIn(message, self.ended(self.start(*options, buffer=None), 2)[1])
        self.assertIn("record_samples --memory", self.ended(self.start(rings=0), 2)[1])
        self.assertFalse(self.folder.exists())


if __name__ == "__main__":
    unittest.main()
