# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The program for a drive, without the board: with the model of the tracking block, and simulated samples in a ring"""
import datetime
import tempfile
import threading
import time
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

from dsp_coproc_python.gnss import drive_receiver_1_0 as program
from dsp_coproc_python.gnss.drive_1_0 import Drive, Leg
from dsp_coproc_python.gnss.finder_1_0 import BackgroundFinder
from dsp_coproc_python.gnss.knowledge_1_0 import Knowledge, gps_seconds
from dsp_coproc_python.gnss.live_receiver_1_0 import FEWEST, LiveReceiver, Position
from dsp_coproc_python.gnss.orbits_1_0 import LEAP_SECONDS, WEEK
from dsp_coproc_python.gnss.packets_1_0 import LEVEL, Model
from dsp_coproc_python.gnss.position_1_0 import from_geodetic
from dsp_coproc_python.gnss.ring_samples_1_0 import RingSamples
from dsp_coproc_python.gnss.signal_generator_1_0 import Sky
from dsp_coproc_python.gnss.signals_1_0 import GPS_L1CA, L1
from dsp_coproc_python.gnss.test_drive_1_0 import PLACE
from dsp_coproc_python.gnss.test_signal_generator_1_0 import START, constellation
from dsp_coproc_python.gnss.track_file_1_0 import read_log
from dsp_coproc_python.sample_ring_1_0 import ENDED, FAILED, RUNS, SampleRing, SamplesOverwritten

POSITION = np.array([1113194.0, -4841695.0, 3985346.0])
WEEK_BEGIN = datetime.datetime(2022, 3, 27, tzinfo=datetime.timezone.utc)  # that of START, in GPS time
MOMENT = datetime.datetime(2027, 1, 20, 12, tzinfo=datetime.timezone.utc)


class RingModel(Model):
    """Takes the samples out of the ring, as the DMA does"""
    ring = None

    def send_from(self, followers, address, count, sum_shift):
        place = self.ring.library.sample_ring_samples(self.ring.ring, address // 4)
        self.send(followers, np.ctypeslib.as_array((np.ctypeslib.ctypes.c_int16 * (2 * count)).from_address(place)).copy(), sum_shift)


def position(seconds: float, moment=None) -> Position:
    return Position(seconds, POSITION, np.zeros(3), 8, 2.0, moment)


class Folder(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir="/dev/shm")
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.log, self.state = self.folder / "drive.csv", self.folder / "state.json"

    def ring(self, rate: float, samples: int, name: str = "ring", center: float = L1, bits: int = 16) -> SampleRing:
        repeat = min(1 << 16, samples // 1024 * 256)
        ring = SampleRing.create(f"{self.folder}/{name}", f"{self.folder}/{name}.memory", rate, center, repeat, bits, 4 * (samples + repeat))
        self.addCleanup(ring.close)
        return ring


class Write(Folder):
    def test_date_comes_later(self):
        """What was before a satellite has said the week gets its date from the first position that has one"""
        writer = program.Writer(self.log, self.state)
        writer.add(position(10.0))
        writer.add(position(10.2))
        self.assertEqual((writer.count, len(writer.early)), (0, 2))
        writer.add(position(12.0, MOMENT))
        writer.add(position(12.2, MOMENT + datetime.timedelta(seconds=0.2)))
        writer.close()
        self.assertEqual([(point.time - MOMENT).total_seconds() for point in read_log(self.log)], [-2.0, -1.8, 0.0, 0.2])

    def test_slow_disk(self):
        """The receiver does not wait for it"""
        writer = program.Writer(self.log, self.state)
        with mock.patch("os.fdatasync", side_effect=lambda _: time.sleep(0.5)):
            begin = time.monotonic()
            for n in range(20):
                writer.add(position(n, MOMENT + datetime.timedelta(seconds=n)))
            self.assertLess(time.monotonic() - begin, 0.25)
            writer.close()
        self.assertEqual(len(read_log(self.log)), 20)

    def test_full_disk(self):
        """That comes to the receiver, not only to the thread"""
        writer = program.Writer(self.log, self.state)
        with mock.patch.object(writer.log, "add", side_effect=OSError(28, "No space left on device")):
            writer.add(position(1.0, MOMENT))
            with self.assertRaisesRegex(OSError, "No space"):
                writer.close()

    def test_knowledge(self):
        """Only if there was a position"""
        writer = program.Writer(self.log, self.state)
        writer.save(Knowledge())
        writer.save(Knowledge(place=POSITION, time=1.4e9))
        writer.close()
        self.assertEqual(Knowledge.load(self.state).time, 1.4e9)


class Run(Folder):
    def test_drive(self):
        """From a ring to the file, with the search in a process of its own. Then the samples end, and the next start has what it needs"""
        # The satellites say the time every 6 s. Here that begins at 4.0 s, when all of them are found
        begin = START + datetime.timedelta(seconds=3)
        sky = Sky(constellation(), begin, Drive(PLACE, [Leg(9, 20)], speed=20), 7.6, rate=2.048e6, center=L1, signals=(GPS_L1CA,), oscillator=1e-6)
        ring = self.ring(sky.rate, len(sky) + 4096)
        source, lines = RingSamples(ring, 100, 0, timeout=60), []

        def write():
            level = LEVEL / np.sqrt(np.mean(np.abs(sky.read(0, 1 << 16)) ** 2))
            for first in range(0, len(sky), 1 << 16):
                # Without satellites it runs faster than real time. A slow computer would not have found them in time then
                while finder.busy and len(receiver.followed) < 7:
                    time.sleep(0.002)
                ring.write(np.rint(sky.read(first, 1 << 16).view(np.float32) * level).astype(np.int16))
            ring.end()

        finder = BackgroundFinder({GPS_L1CA: source})
        self.addCleanup(finder.close)
        block = type("Block", (RingModel,), {"ring": ring})
        receiver = LiveReceiver({GPS_L1CA: source}, block, knowledge=Knowledge(constellation()), finder=finder)
        writing = threading.Thread(target=write)
        writing.start()
        self.addCleanup(writing.join)  # before the ring is closed
        receiver.weeks[WEEK_BEGIN] = 1  # as if a satellite had said it, which takes up to 30 s
        writer = program.Writer(self.log, self.state)
        with mock.patch.object(program, "SAY", 36):
            program.receive(receiver, writer, say=lines.append)
        writer.close()
        points = read_log(self.log)
        self.assertGreater(len(points), 3)
        for point in points:
            self.assertLess(point.accuracy, 25)
            self.assertAlmostEqual(point.speed, 20, delta=1.0)
            now = (point.time.replace(tzinfo=None) - begin).total_seconds() + LEAP_SECONDS
            found = from_geodetic(np.radians(point.latitude), np.radians(point.longitude), point.height)
            self.assertLess(np.linalg.norm(found - sky.place.at(now)), 25)
        self.assertRegex(lines[0], r"^ +4 s: \d satellites, no position, \d\.\d\d s behind$")
        self.assertRegex(lines[-2], r"^ +7 s: 7 satellites, -?\d+\.\d{6} -?\d+\.\d{6} \+-\d+ m, 4[4-6] mph, \d\.\d\d s behind$")
        self.assertRegex(lines[-1], "ended at 7.6")
        known = Knowledge.load(self.state)
        self.assertLess(np.linalg.norm(known.place - receiver.motion.position), 1)
        self.assertAlmostEqual(known.drift, receiver.motion.drift, delta=1e-9)

    def test_no_date(self):
        """A run that ends before a satellite has said the week: the computer's clock says which one, even if it is wrong by days"""
        true = datetime.datetime(2027, 1, 16, 23, 59, 50, tzinfo=datetime.timezone.utc)  # a Saturday: in 8 s of UTC the week ends
        for wrong in (-3.0, 0.0, 3.0):
            receiver = SimpleNamespace(
                guess=gps_seconds(true) + wrong * 86400, begin=2.0, weeks={}, _moment=lambda _: None,
                motion=SimpleNamespace(seconds=5.0, time=(gps_seconds(true) + 3.0) % WEEK))
            for seconds in (2.0, 5.0, 30.0):
                self.assertEqual(LiveReceiver.guessed_moment(receiver, seconds), true + datetime.timedelta(seconds=seconds - 2.0))

    def test_stop(self):
        """Ctrl+C also ends it while there is no position"""
        noise = np.random.default_rng(1).normal(0, 300, 2 * 2048 * 1500).astype(np.int16)
        ring = self.ring(2.048e6, 2048 * 1504)
        ring.write(noise)
        receiver = LiveReceiver({GPS_L1CA: RingSamples(ring, 100, 0)}, type("Block", (RingModel,), {"ring": ring}))
        writer = program.Writer(self.log, self.state)
        program.receive(receiver, writer, lambda: receiver.steps >= 3)
        writer.close()
        self.assertEqual((receiver.steps, read_log(self.log), self.state.exists()), (3, [], False))

    def test_too_slow(self):
        """Samples were written over: it goes on with the newest ones and fewer satellites, and has a position again soon"""
        sky = Sky(constellation(), START, Drive(PLACE, [Leg(9, 20)], speed=20), 7.0, rate=2.048e6, center=L1, signals=(GPS_L1CA,))
        receiver = LiveReceiver({GPS_L1CA: sky}, Model, knowledge=Knowledge(constellation()))
        sky.newest = 5.0
        step, fail = receiver.tracker.step, [True]

        def slow():
            if receiver.tracker.time > 4.4 and fail:
                fail.pop()
                raise SamplesOverwritten("too late")
            return step()

        receiver.tracker.step, seen = slow, []
        with mock.patch("dsp_coproc_python.gnss.live_receiver_1_0.FEWEST", 5):
            for entry in receiver.each_step():
                seen.append((receiver.tracker.time, entry))
        before = [entry.seconds for _, entry in seen if entry is not None and entry.seconds < 4.5]
        after = [entry for _, entry in seen if entry is not None and entry.seconds > 5.0 and entry.satellites >= 4]
        self.assertTrue(before)
        self.assertEqual((receiver.jumps, receiver.most), (1, 5))
        self.assertEqual(len(receiver.followed), 5)
        self.assertLess(after[0].seconds, 6.5)
        self.assertLess(after[-1].accuracy, 15)
        self.assertEqual(FEWEST, 8)


class Threads(Folder):
    """The front end beside the receiver"""

    def setUp(self):
        super().setUp()
        self.bands = [self.ring(1e6, 4096, f"band{n}") for n in range(2)]

    def front_end(self, results):
        return mock.MagicMock(run=mock.Mock(side_effect=results), __exit__=mock.Mock(return_value=None))

    def test_ends(self):
        front_end = self.front_end([True, True, False])
        with program.running(front_end, self.bands):
            self.assertFalse(self.bands[1].wait(10, 2.0))  # who waits for samples hears of it
        self.assertEqual([ring.state for ring in self.bands], [ENDED, ENDED])
        front_end.__exit__.assert_called_once()

    def test_problem(self):
        front_end = self.front_end([True, TimeoutError("the FPGA has not answered")])
        with self.assertRaisesRegex(TimeoutError, "the FPGA"), program.running(front_end, self.bands):
            self.assertFalse(self.bands[0].wait(10, 2.0))
        self.assertEqual([ring.state for ring in self.bands], [FAILED, FAILED])
        front_end.__exit__.assert_called_once()

    def test_stopped(self):
        """The receiver ends first, also with an error"""
        front_end = mock.MagicMock(run=lambda seconds: time.sleep(0.01) or True, __exit__=mock.Mock(return_value=None))
        with self.assertRaises(ZeroDivisionError), program.running(front_end, self.bands):
            raise ZeroDivisionError
        front_end.__exit__.assert_called_once()
        self.assertEqual(threading.active_count(), 1)


class StandIn:
    """In place of LiveFrontEnd: the model of the front end"""

    def __init__(self, _, front_end, source, rings, first):
        self.front_end, self.source, self.rings, self.number = front_end, source, rings, first

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def run(self, _) -> bool:
        first, count = self.number * self.front_end.new, self.front_end.new + self.front_end.longest
        if self.source.written < first + count:
            time.sleep(0.01)
            return self.source.state == RUNS
        values = self.source.read(first, count).astype(np.float32).view(np.complex64)
        for ring, band in zip(self.rings, self.front_end.packet(values, first)):
            ring.write(np.rint(band.view(np.float32)).astype(np.int16))
        self.number += 1
        return True


class Board(Folder):
    """All of on_board(), with stand-ins for the FPGA"""

    def patched(self, ring: SampleRing, **others):
        rings = []

        def make(front_end, source, _, __, first):
            rings.extend(program_make_rings(front_end, source, f"{self.folder}/band", f"{self.folder}/bands", first, size=1 << 26))
            return rings

        program_make_rings = program.make_rings
        block = nullcontext(SimpleNamespace(memory=SimpleNamespace(load=None)))
        self.enterContext(mock.patch.multiple(program, make_rings=make, LiveFrontEnd=StandIn, Kr260Hardware=lambda: nullcontext("hardware"),
                                              Sgdma=lambda _: None, FastCoprocessor=lambda _: block, wait_for_ring=lambda *_: ring, **others))
        return rings

    def test_whole_way(self):
        """Only the bands that are needed, which end with the samples"""
        ring, sources = self.ring(56e6, 56 * 60000, center=1582.5e6, bits=8), {}

        def receive(receiver, writer, stopped, say):
            sources.update(receiver.sources)
            self.assertEqual(receiver.most, 12)
            ring.write((np.random.default_rng(1).normal(0, 1000, 2 * 56 * 20000)).astype(np.int16) & -256)
            for source in receiver.sources.values():
                values = source.read(0, 140000)
                self.assertGreater(np.abs(values).mean(), 30)
            with self.assertRaises(EOFError):
                source.read(0, 14000000)

        rings = self.patched(ring, receive=receive)
        ring.write(np.zeros(2 * 56 * 1000, np.int16))  # from before the receiver has begun
        ending = threading.Timer(1.0, ring.end)
        ending.start()
        signals = [program.SIGNALS[name] for name in ("gps", "b1c")]
        self.assertTrue(program.on_board(signals, Knowledge(), None, lambda: False, 12, 0.0))
        ending.join()
        self.assertEqual((list(sources), len(rings), rings[0].rate, rings[0].ring), (signals, 1, 14e6, None))

    def test_radio_fails(self):
        ring = self.ring(56e6, 56 * 60000, center=1582.5e6)
        self.patched(ring, receive=lambda receiver, *_: next(iter(receiver.sources.values())).ring.wait(10, 5.0))
        ring.end(FAILED)
        self.assertFalse(program.on_board([GPS_L1CA], Knowledge(), None, lambda: False, 12, 0.0))

    def test_waits_for_the_radio(self):
        """The ring of an earlier run is not one"""
        old, lines, polls = self.ring(56e6, 1 << 16), [], []
        old.end()

        def stopped():
            polls.append(1)
            if len(polls) == 2:
                self.ring(56e6, 1 << 16)
            return len(polls) > 3

        with mock.patch.multiple(program, RING=f"{self.folder}/none", RING_MEMORY=f"{self.folder}/none"), mock.patch("time.sleep"):
            self.assertIsNone(program.wait_for_ring(lambda: polls.append(1) or len(polls) > 3, lines.append))
        self.assertEqual(len(lines), 1)
        polls.clear()
        with mock.patch.multiple(program, RING=f"{self.folder}/ring", RING_MEMORY=f"{self.folder}/ring.memory"), mock.patch("time.sleep"):
            with program.wait_for_ring(stopped) as found:
                self.assertEqual((found.state, len(polls)), (RUNS, 2))


if __name__ == "__main__":
    unittest.main()
