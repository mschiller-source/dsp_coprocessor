# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The ring of samples in software/sample_ring, and the program that plays a recording into it"""
import ctypes
import errno
import multiprocessing
import os
import signal
import struct
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

import numpy as np

from dsp_coproc_python.c_library_1_0 import SOFTWARE
from dsp_coproc_python.sample_ring_1_0 import ENDED, FAILED, KNOWN_GAPS, RUNS, Gap, RingMemory, SampleRing, SamplesOverwritten, connector_name, connector_names

RATE, CENTER = 56e6, 1582.5e6


def samples(first: int, count: int, period: int = 1 << 32) -> np.ndarray:
    """Each one can be told from its number, and none is 0"""
    words = (np.arange(first, first + count, dtype=np.uint64) % period * 2654435761 % (1 << 32)).astype(np.uint32)
    return (words | 1).view(np.int16)


ROUND, SHORT, LONG = 97, 96, range(40, 80)  # pieces: in each round these are lost, and the long gap is longer than the ring


def _write(file: str, memory: str, pieces: int, piece: int, size: int, repeat: int, enough) -> None:
    """Without a pause, so that it overtakes the reader again and again, until that one has seen enough"""
    data = samples(0, pieces * piece).reshape(pieces, -1)
    with SampleRing.create(file, memory, RATE, CENTER, repeat, size=size) as ring:
        while not enough.is_set():
            for n, part in enumerate(data):
                if n % ROUND == LONG[0]:
                    ring.lost(len(LONG) * piece)
                elif n % ROUND == SHORT:
                    ring.lost(piece)
                elif n % ROUND not in LONG:
                    ring.write(part)
        ring.end()


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir="/dev/shm")
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.file, self.memory = str(self.folder / "ring"), str(self.folder / "memory")

    def create(self, capacity: int = 1024, repeat: int = 128, **others) -> SampleRing:
        ring = SampleRing.create(self.file, self.memory, RATE, CENTER, repeat, size=4 * (capacity + repeat), **others)
        self.addCleanup(ring.close)
        self.assertEqual(ring.capacity, capacity)
        return ring

    def open(self) -> SampleRing:
        ring = SampleRing.open(self.file, self.memory)
        self.addCleanup(ring.close)
        return ring


class Ring(Case):
    def test_settings(self):
        self.create(bits=8)
        reader = self.open()
        self.assertEqual((reader.rate, reader.center, reader.repeat, reader.bits, reader.capacity), (RATE, CENTER, 128, 8, 1024))
        self.assertEqual((reader.written, reader.state, reader.missing, reader.gaps()), (0, RUNS, (0, 0), []))

    def test_connector(self):
        """It is in a place of the file where older programs always have 0. A number that nobody knows goes through, and has no name"""
        self.assertEqual(connector_names(), ("A-TXRX", "A-RX2", "B-RX2", "B-TXRX"))
        for number, name in enumerate((None, "A-TXRX", "A-RX2", "B-RX2", "B-TXRX", None)):
            with self.subTest(number=number):
                self.create(bits=8, connector=number)
                reader = self.open()
                self.assertEqual((reader.connector, connector_name(reader.connector)), (number, name))
                self.assertEqual((reader.rate, reader.center, reader.repeat, reader.bits, reader.begin), (RATE, CENTER, 128, 8, 0))
                content = Path(self.file).read_bytes()
                self.assertEqual(struct.unpack_from("<8s4I3d", content), (b"SmpRing1", 2, 128, 8, number, RATE, CENTER, 0))
        self.assertEqual([connector_name(number) for number in (6, 1 << 31, (1 << 32) - 1)], [None] * 3)
        self.create()
        self.assertEqual(self.open().connector, 0)      # nobody has said it

    def test_around_the_end(self):
        """Every piece is in one piece in memory, wherever it begins"""
        writer, reader = self.create(), None
        reader = self.open()
        first, sizes = 0, np.random.default_rng(1).integers(1, 400, 200)
        for size in sizes:
            writer.write(samples(first, size))
            first += int(size)
            self.assertEqual(reader.written, first)
            for start in range(max(0, first - 1024), first - 127, 61):
                np.testing.assert_array_equal(reader.read(start, 128), samples(start, 128))
                self.assertEqual(reader.address(start), 4 * (start % 1024))
        self.assertGreater(first, 30 * 1024)

    def test_written_over(self):
        writer, reader = self.create(), self.open()
        writer.write(samples(0, 1024))
        self.assertTrue(reader.intact(0))
        writer.write(samples(1024, 1))
        self.assertFalse(reader.intact(0))
        self.assertTrue(reader.intact(1))
        with self.assertRaisesRegex(SamplesOverwritten, "the next one is 1025, and the ring has room for 1024"):
            reader.read(0, 16)

    def test_said_before_it_is_written_over(self):
        writer, reader = self.create(), self.open()
        writer.write(samples(0, 1024))
        count = np.zeros(1, np.uint32)
        writer.library.sample_ring_room(writer.ring, 100, count.ctypes.data)
        self.assertEqual((reader.written, reader.intact(99), reader.intact(100)), (1024, False, True))

    def test_written_by_the_device(self):
        """The FPGA puts the samples there. Up to the end of the ring, and from its beginning on"""
        writer, reader = self.create(), self.open()
        place = np.memmap(self.memory, np.int16, "r+")
        first = 0
        for size in (0, 64, 960, 700, 1024, 1, 1000, 130):
            end = first + min(size + 100, 1024)
            self.assertEqual(writer.library.sample_ring_reserve(writer.ring, end - first), 0)
            self.assertEqual((reader.written, reader.intact(max(0, end - 1024))), (first, True))
            if end > 1024:
                self.assertFalse(reader.intact(end - 1025))
            numbers = np.arange(first, first + size)
            place.reshape(-1, 2)[numbers % 1024] = samples(first, size).reshape(-1, 2)
            writer.library.sample_ring_done_by_device(writer.ring, size)
            first += size
            self.assertEqual(reader.written, first)
            for start in range(max(0, first + 100 - 1024), first - 127, 61):
                np.testing.assert_array_equal(reader.read(start, 128), samples(start, 128))
        writer.lost(10)  # less than what was reserved
        np.testing.assert_array_equal(reader.read(first, 10), 0)
        self.assertEqual(writer.library.sample_ring_reserve(writer.ring, 1025), -1)

    def test_no_device_with_a_cache(self):
        """A slow reader could make the cache forget what the writer has just put there"""
        place, sync = np.zeros(4096, np.int16), ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_uint64, ctypes.c_uint64)(lambda *_: None)
        memory = RingMemory(place.ctypes.data, place.nbytes, 1 << 32, ctypes.cast(sync, ctypes.c_void_p), None)
        with SampleRing.create(self.file, memory, RATE, CENTER, 64) as ring:
            self.assertEqual(ring.library.sample_ring_reserve(ring.ring, 1), -1)
        with self.assertRaisesRegex(ValueError, "not in the cache"):
            SampleRing.create(self.file, memory, RATE, CENTER, 64, size=4096)

    def test_several_in_one_memory(self):
        """Each has its part. A reader only has to know the whole memory"""
        place = np.zeros(8192, np.uint32)
        memory = RingMemory(place.ctypes.data, place.nbytes, 1 << 32, None, None)
        writers = [SampleRing.create(f"{self.file}-{n}", memory, RATE / (n + 1), CENTER, 128, begin=0.5 * n, offset=8192 * n, size=8192)
                   for n in range(4)]
        for n, writer in enumerate(writers):
            self.addCleanup(writer.close)
            writer.write(samples(10000 * n, 3000))
        for n in range(4):
            reader = SampleRing.open(f"{self.file}-{n}", memory)
            self.addCleanup(reader.close)
            self.assertEqual((reader.rate, reader.begin, reader.capacity), (RATE / (n + 1), 0.5 * n, 1920))
            self.assertEqual(reader.address(2500), (1 << 32) + 8192 * n + 4 * (2500 - 1920))
            np.testing.assert_array_equal(reader.read(2500, 128), samples(10000 * n + 2500, 128))
        part = RingMemory(place.ctypes.data, 8192 * 3 + 4096, 1 << 32, None, None)
        for number, others in ((3, part), (0, RingMemory(place.ctypes.data, 8192, (1 << 32) + 256, None, None))):
            with self.assertRaises(OSError) as problem:
                SampleRing.open(f"{self.file}-{number}", others)
            self.assertEqual(problem.exception.errno, errno.EPROTO)
        for offset, size in ((128, 4096), (0, 32769), (32512, 512)):
            with self.assertRaises(ValueError):
                SampleRing.create(self.file, memory, RATE, CENTER, 16, offset=offset, size=size)

    def test_gaps(self):
        writer, reader = self.create(), self.open()
        writer.write(samples(0, 1000))
        writer.lost(100)
        writer.write(samples(1100, 50))
        writer.lost(7)
        self.assertEqual((reader.written, reader.missing, reader.gaps()), (1157, (2, 107), [Gap(1000, 100), Gap(1150, 7)]))
        expected = samples(1040, 117).copy()
        expected[:2 * 60] = 0
        expected[2 * 110:] = 0
        np.testing.assert_array_equal(reader.read(1040, 117), expected)
        np.testing.assert_array_equal(reader.read(1024, 76), 0)  # and where the beginning is repeated
        self.assertEqual(reader.gaps(1), [Gap(1150, 7)])
        writer.lost(0)
        self.assertEqual(reader.missing, (2, 107))

    def test_gap_longer_than_the_ring(self):
        writer, reader = self.create(), self.open()
        writer.write(samples(0, 500))
        for count in (1023, 1024, 1025, 5000, 1 << 40):
            with self.subTest(count=count):
                first = writer.written
                writer.lost(count)
                self.assertEqual((writer.written, reader.gaps()[-1]), (first + count, Gap(first, count)))
                self.assertFalse(reader.intact(first + count - 1025))
                for start in range(first + count - min(count, 1024), first + count - 127, 64):
                    np.testing.assert_array_equal(reader.read(start, 128), 0)
                writer.write(samples(first + count, 300))
                np.testing.assert_array_equal(reader.read(first + count + 100, 128), samples(first + count + 100, 128))

    def test_during_a_gap_longer_than_the_ring(self):
        """What was never written, because it is so long, is not taken for zeros, and not for what was there before. A memory with a cache is told about each piece
        that is in it: so the reader looks between one piece of the zeros and the next, however the computer divides its time. In test_race it looks at any time"""
        capacity, repeat, found = 1 << 16, 4096, []

        def look(*_) -> None:
            written = reader.written
            for start in (written - repeat, end - capacity - repeat, first) if end else ():
                if start + repeat > written:
                    continue
                try:
                    found.append((written, start, bool(reader.read(start, repeat).any())))
                except SamplesOverwritten:
                    found.append((written, start, None))

        place, sync = np.zeros(2 * (capacity + repeat), np.int16), ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_uint64, ctypes.c_uint64)(look)
        writer = SampleRing.create(self.file, RingMemory(place.ctypes.data, place.nbytes, 1 << 32, ctypes.cast(sync, ctypes.c_void_p), None), RATE, CENTER, repeat)
        self.addCleanup(writer.close)
        self.assertEqual(writer.capacity, capacity)
        reader = SampleRing.open(self.file, RingMemory(place.ctypes.data, place.nbytes, 1 << 32, None, None))
        self.addCleanup(reader.close)
        first = end = 0
        for more in (5000, 30000, 5 * capacity):
            writer.write(samples(1, capacity))
            first = writer.written
            end = first + capacity + more
            writer.lost(end - first)
            looks = {written for written, _, _ in found}
            self.assertGreaterEqual(len(looks), capacity // repeat)
            self.assertEqual({written for written in looks if first < written <= end - capacity}, set())
            for written, start, samples_there in found:     # Only zeros that are there already, and nothing that will never be there
                self.assertEqual(samples_there, False if start >= end - capacity else None, (written - first, start - first))
            found.clear()
            end = 0

    def test_only_the_last_gaps_are_known(self):
        writer, reader = self.create(), self.open()
        expected = []
        for _ in range(KNOWN_GAPS + 50):
            writer.write(samples(0, 3))
            expected.append(Gap(writer.written, 2))
            writer.lost(2)
        self.assertEqual(reader.missing, (KNOWN_GAPS + 50, 2 * (KNOWN_GAPS + 50)))
        self.assertEqual(reader.gaps(), expected[-KNOWN_GAPS:])
        gap = np.zeros(2, np.uint64)
        for number, known in ((0, 0), (49, 0), (50, 1), (KNOWN_GAPS + 49, 1), (KNOWN_GAPS + 50, 0)):  # the writer may be writing over 49
            self.assertEqual(reader.library.sample_ring_gap(reader.ring, number, gap.ctypes.data), known)

    def test_gaps_without_a_place(self):
        """They have a number of their own, and change nothing in the list"""
        writer, reader = self.create(), self.open()
        writer.write(samples(0, 100))
        writer.lost(5)
        self.assertEqual(reader.unlisted, 0)
        writer.lost_somewhere(44)
        writer.lost(7)
        writer.lost_somewhere(1 << 40)
        self.assertEqual((reader.unlisted, reader.missing, reader.gaps()), ((1 << 40) + 44, (2, 12), [Gap(100, 5), Gap(105, 7)]))

    def test_wait(self):
        writer, reader = self.create(), self.open()
        writer.write(samples(0, 100))
        self.assertTrue(reader.wait(100))
        start = time.monotonic()
        with self.assertRaisesRegex(TimeoutError, "0.05 s"):
            reader.wait(101, 0.05)
        self.assertGreaterEqual(time.monotonic() - start, 0.05)
        writer.end(FAILED)
        self.assertTrue(reader.wait(100))  # what is there can still be read
        self.assertFalse(reader.wait(101))
        self.assertEqual(reader.state, FAILED)

    def test_new_writer(self):
        """Readers of the old ring are not disturbed by the file of the new one"""
        self.create().write(samples(0, 10))
        reader = self.open()
        self.create(repeat=64, capacity=1088)
        self.assertEqual((reader.written, reader.repeat), (10, 128))
        self.assertEqual((self.open().written, self.open().repeat), (0, 64))
        self.assertEqual(sorted(path.name for path in self.folder.iterdir()), ["memory", "ring"])

    def test_refused(self):
        def refused(number: int, function, *arguments, **others):
            with self.assertRaises(OSError) as problem:
                function(*arguments, **others)
            self.assertEqual(problem.exception.errno, number)

        refused(errno.EINVAL, SampleRing.create, self.file, self.memory, RATE, CENTER, 128, size=4 * 128 * 3 - 4)
        for change in ({"rate": 0.0}, {"rate": float("nan")}, {"center": float("inf")}, {"repeat": 0}, {"bits": 0}, {"bits": 17}):
            with self.subTest(change=change):
                refused(errno.EINVAL, SampleRing.create, self.file, self.memory,
                        **{"rate": RATE, "center": CENTER, "repeat": 16, "size": 65536} | change)
        self.assertFalse(Path(self.file).exists())
        refused(errno.ENOENT, SampleRing.open, self.file, self.memory)
        refused(errno.ENOENT, SampleRing.create, str(self.folder / "no" / "ring"), self.memory, RATE, CENTER, 16, size=65536)
        refused(errno.EINVAL, SampleRing.open, self.file, str(self.folder / "empty"))
        Path(self.file).write_bytes(bytes(100))
        refused(errno.EPROTO, SampleRing.open, self.file, self.memory)
        self.create(capacity=16256)  # all of the memory, which is larger now
        size = Path(self.file).stat().st_size
        Path(self.folder / "short").write_bytes(bytes(4096))
        refused(errno.EPROTO, SampleRing.open, self.file, str(self.folder / "short"))  # the samples are elsewhere
        Path(self.file).write_bytes(bytes(size))
        refused(errno.EPROTO, SampleRing.open, self.file, self.memory)


class TwoPrograms(Case):
    def test_race(self):
        """The writer goes around as fast as it can. What the reader takes for intact always is"""
        piece, pieces, size, repeat = 512, 400 * ROUND, 4 * (16384 + 1024), 1024
        context = multiprocessing.get_context("spawn")
        enough = context.Event()
        writer = context.Process(target=_write, args=(self.file, self.memory, pieces, piece, size, repeat, enough))
        writer.start()
        self.addCleanup(writer.join)
        self.addCleanup(enough.set)
        end = time.monotonic() + 60
        while not Path(self.file).exists():
            self.assertLess(time.monotonic(), end)
            time.sleep(0.001)
        reader, random = self.open(), np.random.default_rng(2)
        good = late = 0
        while good < 1000 or late < 1000:
            self.assertLess(time.monotonic(), end, (good, late))
            written = reader.written
            # Close to where the writer is writing over the oldest ones, and also the newest ones
            first = written - (repeat if random.random() < 0.2 else reader.capacity - int(random.integers(0, 6 * piece)))
            if first < 0:
                continue
            try:
                got = reader.read(first, repeat)
            except SamplesOverwritten:
                late += 1
                continue
            good += 1
            expected = samples(first, repeat, pieces * piece).reshape(-1, 2).copy()
            numbers = np.arange(first, first + repeat) // piece % ROUND
            expected[(numbers == SHORT) | np.isin(numbers, LONG)] = 0
            np.testing.assert_array_equal(got.reshape(-1, 2), expected)
        enough.set()
        while reader.wait(reader.written + 1, 30):
            pass
        self.assertEqual((reader.state, reader.written % (pieces * piece)), (ENDED, 0))


class Player(Case):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        subprocess.run(["make", "-s", "-C", str(SOFTWARE / "sample_ring"), f"BUILD={folder.name}"], check=True)
        cls.program = str(Path(folder.name) / "play_samples")

    def play(self, *options, recording: str = "", size: int = 4 * (1 << 20), rate: float = 2e6) -> subprocess.Popen:
        command = [self.program, "--ring", self.file, "--memory", self.memory, "--bytes", str(size), "--rate", str(rate), "--center", str(CENTER),
                   *options, recording or str(self.folder / "recording")]
        program = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(program.communicate)
        self.addCleanup(program.kill)
        return program

    def test_real_time(self):
        """0.3 seconds of 2 MSPS take as long, and nothing is there before its time"""
        count = 600000
        (self.folder / "recording").write_bytes(samples(0, count).tobytes())
        start, program = time.monotonic(), self.play()
        self.assertEqual(program.stdout.readline(), "600000 samples, 0.300 s, in a ring of 0.492 s\n")
        reader = self.open()
        self.assertEqual((reader.rate, reader.center, reader.bits), (2e6, CENTER, 16))
        for first in range(0, count - 50000 + 1, 50000):
            self.assertTrue(reader.wait(first + 50000))
            self.assertGreater(time.monotonic() - start, (first + 50000) / 2e6)
            np.testing.assert_array_equal(reader.read(first, 50000), samples(first, 50000))
        self.assertFalse(reader.wait(count + 1))
        self.assertEqual(reader.state, ENDED)
        self.assertRegex(program.communicate()[0], r"^600000 samples in \d+\.\d{3} s, at most \d+\.\d ms late\n$")
        self.assertEqual(program.returncode, 0)

    def test_8_bits_and_lost_samples(self):
        data = np.random.default_rng(3).integers(-128, 128, 2 * 100000).astype(np.int8)
        (self.folder / "recording").write_bytes(data.tobytes())
        program = self.play("--format", "sc8", "--speed", "10", "--lose", "0,10", "--lose", "4000,200", "--lose", "4200,1", "--lose", "99990,100")
        output, problems = program.communicate()
        self.assertEqual((program.returncode, problems), (0, ""), output)
        reader = self.open()
        self.assertEqual((reader.bits, reader.written), (8, 100000))
        self.assertEqual(reader.gaps(), [Gap(0, 10), Gap(4000, 200), Gap(4200, 1), Gap(99990, 10)])
        expected = (data.astype(np.int16) * 256).reshape(-1, 2)
        for gap in reader.gaps():
            expected[gap.first:gap.first + gap.count] = 0
        np.testing.assert_array_equal(np.concatenate([reader.read(0, 50000), reader.read(50000, 50000)]), expected.reshape(-1))

    def test_stopped(self):
        (self.folder / "recording").write_bytes(bytes(4 * 4000000))
        program = self.play()
        program.stdout.readline()
        reader = self.open()
        self.assertTrue(reader.wait(10000))
        program.send_signal(signal.SIGTERM)
        self.assertEqual(program.wait(5), 0)
        self.assertEqual(reader.state, ENDED)
        self.assertLess(reader.written, 4000000)

    def test_refused(self):
        (self.folder / "recording").write_bytes(b"")
        for options, message in ((("--rate", "0"), "play_samples --memory PATH"), (("--rate", "x"), "x is no number for --rate"),
                                 (("--format", "sc12"), "play_samples --memory PATH"), (("--lose", "5"), "play_samples --memory PATH"),
                                 (("--lose", "5,10", "--lose", "14,1"), "play_samples --memory PATH"), ((), "has no samples")):
            with self.subTest(options=options):
                program = self.play(*options)
                self.assertIn(message, program.communicate()[1])
                self.assertIn(program.returncode, (1, 2))
        program = self.play(recording=str(self.folder / "nothing"))
        self.assertIn(os.strerror(errno.ENOENT), program.communicate()[1])
        self.assertFalse(Path(self.file).exists())


if __name__ == "__main__":
    unittest.main()
