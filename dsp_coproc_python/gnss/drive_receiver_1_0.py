# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The program for a drive: from live samples to a file with the way

    python -m dsp_coproc_python.gnss.drive_receiver_1_0 drive.csv

On the KR260, while usrp_source or play_samples writes into the ring of samples. Ctrl+C ends it. Without the board it can take one of the
recordings of recordings_1_0, which is far from real time:

    python -m dsp_coproc_python.gnss.drive_receiver_1_0 drive.csv --recording links recording.sc8 --seconds 60

or a folder that record_samples has made out of live samples:

    python -m dsp_coproc_python.gnss.drive_receiver_1_0 drive.csv --recording record_samples window

Afterwards track_file_1_0 makes files for Google Earth and Google Maps from drive.csv. If there is a drive.csv, the new positions go behind it.
"""
import argparse
import datetime
import sys
import threading
import time
from contextlib import contextmanager, nullcontext
from functools import partial
from pathlib import Path
from queue import SimpleQueue
from signal import SIG_DFL, SIGINT, SIGTERM
from signal import signal as on_signal
from typing import Callable

from dsp_coproc_python.channelizer_1_0 import gnss_channelizer
from dsp_coproc_python.gnss.coprocessor_1_0 import FastCoprocessor
from dsp_coproc_python.gnss.finder_1_0 import BackgroundFinder
from dsp_coproc_python.gnss.front_end_1_0 import BANDS, FrontEnd, bands_for
from dsp_coproc_python.gnss.knowledge_1_0 import Knowledge, gps_seconds, write_whole
from dsp_coproc_python.gnss.live_front_end_1_0 import LiveFrontEnd, first_packet, make_rings
from dsp_coproc_python.gnss.live_receiver_1_0 import BANDWIDTH, LiveReceiver, Position
from dsp_coproc_python.gnss.nmea_1_0 import clock_error
from dsp_coproc_python.gnss.orbits_1_0 import Orbits
from dsp_coproc_python.gnss.packets_1_0 import Model
from dsp_coproc_python.gnss.recorded_rings_1_0 import PROGRAM, RecordedRings
from dsp_coproc_python.gnss.recordings_1_0 import RECORDINGS
from dsp_coproc_python.gnss.ring_samples_1_0 import RingSamples
from dsp_coproc_python.gnss.signals_1_0 import BEIDOU_B1C, BEIDOU_B1I, GALILEO_E1, GLONASS_L1OF, GPS_L1CA
from dsp_coproc_python.gnss.track_file_1_0 import MILE, TrackLog
from dsp_coproc_python.kr260_1_0 import Kr260Hardware
from dsp_coproc_python.sample_ring_1_0 import ENDED, FAILED, RUNS, SampleRing
from dsp_coproc_python.sgdma_1_0 import Sgdma

# What the programs share, besides the memory: all samples, those of each band that are made here, and those that the radio has made
RING, BAND, RADIO = "/dev/shm/dsp-coproc-samples", "/dev/shm/dsp-coproc-band", "/dev/shm/dsp-coproc-radio"
RING_MEMORY, BANDS_MEMORY = "/dev/dsp-coproc-samples", "/dev/dsp-coproc-bands"
SIGNALS = {"gps": GPS_L1CA, "galileo": GALILEO_E1, "b1c": BEIDOU_B1C, "b1i": BEIDOU_B1I, "glonass": GLONASS_L1OF}
SAY, SAVE = 50, 600    # steps of 0.1 s from one line on the screen, and from one file with the knowledge, to the next
LONGEST = 30 * 86400.0  # seconds that a run may take
ALIVE = 0.5            # seconds in which new samples have to come
PATIENCE = 10.0        # seconds without samples of the radio before the receiver gives up: a break of the network may take a few


def say_now(text: str) -> None:
    """Python would keep it for later if it goes into a file, as it does without a screen"""
    print(text, flush=True)


class Writer:
    """Puts the way and the knowledge on the disk, in a thread of its own: an SD card may take longer than samples stay in memory"""

    def __init__(self, log: Path, state: Path):
        self.log, self.state = TrackLog(log), state
        self.early = []  # positions from before a satellite has said which week it is
        self.count, self.problem, self.jobs = 0, None, SimpleQueue()
        self.thread = threading.Thread(target=self._work)
        self.thread.start()

    def _work(self) -> None:
        while (job := self.jobs.get()) is not None:
            try:
                job()
            except Exception as problem:  # pylint: disable=broad-exception-caught
                self.problem = self.problem or problem

    def _check(self) -> None:
        if self.problem is not None:
            problem, self.problem = self.problem, None
            raise problem

    def add(self, position: Position) -> None:
        self._check()
        self.early.append(position)
        if position.moment is not None:
            self.date_early(lambda seconds: position.moment - datetime.timedelta(seconds=position.seconds - seconds))

    def date_early(self, moment: Callable) -> None:
        for entry in self.early:
            self.jobs.put(partial(self.log.add, entry._replace(moment=moment(entry.seconds)).point))
        self.count += len(self.early)
        self.early = []

    def save(self, knowledge: Knowledge) -> None:
        self._check()
        if knowledge.time is not None:  # else there is nothing new in it
            self.jobs.put(partial(write_whole, self.state, knowledge.to_text()))

    def close(self) -> None:
        self.jobs.put(None)
        self.thread.join()
        self.log.close()
        self._check()


def describe(receiver: LiveReceiver, position: Position) -> str:
    """position: the last one, or None"""
    good = sum(followed.live.good for followed in receiver.followed.values())
    text = f"{receiver.tracker.time - receiver.begin:6.0f} s: {good} satellites"
    if position is None or receiver.tracker.time - position.seconds > 1:
        text += ", no position"
    else:
        point = position.point
        text += f", {point.latitude:.6f} {point.longitude:.6f} +-{point.accuracy:.0f} m, {point.speed * 3600 / MILE:.0f} mph"
    behind = [source.newest - receiver.tracker.time for source in receiver.sources.values() if isinstance(source, RingSamples)]
    if behind:
        text += f", {max(behind):.2f} s behind"
    if receiver.jumps:
        text += f", {receiver.jumps} times too slow, so at most {receiver.most} satellites"
    return text


def receive(receiver: LiveReceiver, writer: Writer, stopped: Callable = lambda: False, say: Callable = say_now) -> None:
    """Until the samples end, or `stopped`"""
    last = None
    try:
        for position in receiver.each_step():
            if position is not None:
                writer.add(position)
                last = position
            if receiver.steps % SAVE == 0:
                writer.save(receiver.knowledge)
            if receiver.steps % SAY == 0:
                say(describe(receiver, last))
            if stopped():
                break
    except EOFError as end:  # of a ring
        say(str(end))
    finally:
        if writer.early:
            say("no satellite has said the date, so it is that of this computer")
            writer.date_early(receiver.guessed_moment)
        writer.save(receiver.knowledge)


@contextmanager
def running(front_end: LiveFrontEnd, rings: list):
    """The front end in a thread of its own, which is in the C code nearly all of the time. When it ends, so do the rings"""
    stop, problems = threading.Event(), []

    def work():
        try:
            while not stop.is_set() and front_end.run(0.1):
                pass
        except Exception as problem:  # pylint: disable=broad-exception-caught
            problems.append(problem)
        finally:
            for ring in rings:
                if ring.state == RUNS:
                    ring.end(FAILED if problems else ENDED)

    with front_end:
        thread = threading.Thread(target=work)
        thread.start()
        try:
            yield
        finally:
            stop.set()
            thread.join()
    if problems:
        raise problems[0]


def open_rings(names: tuple, memory: str) -> list:
    """All of them, or OSError. Empty if they are not those of a program that runs"""
    rings = []
    try:
        for name in names:
            rings.append(SampleRing.open(name, memory, cached=False))
        if all(ring.state == RUNS and ring.wait(ring.written + 1, ALIVE) for ring in rings):
            found, rings = rings, []
            return found
    except TimeoutError:  # one that was killed, and could not say that it ends
        pass
    finally:
        for ring in rings:
            ring.close()
    return []


def has_signals(rings: list, signals: list) -> bool:
    """Whether the bands that the radio has made are where these signals are. usrp_source --control can tune it to anything"""
    return all(abs(signal.carrier_of(prn) - ring.center) < 0.45 * ring.rate for ring, band in zip(rings, BANDS) for signal in band.signals if signal in signals
               for prn in signal.prns)


def wait_for_rings(signals: list, stopped: Callable, say: Callable = say_now) -> list:
    """Of the program that has the radio, which may begin later: one with all samples, or those that the radio has made for each of BANDS.
    Empty if `stopped` comes first"""
    said = None
    while not stopped():
        problems = []
        for names, memory in (((RING,), RING_MEMORY), (tuple(f"{RADIO}-{number}" for number in range(len(BANDS))), BANDS_MEMORY)):
            try:
                rings = open_rings(names, memory)
            except OSError as problem:
                problems.append(str(problem))
                continue
            if len(rings) == 1 or rings and has_signals(rings, signals):
                return rings
            if rings:
                problems.append(f"the bands of the radio are at {', '.join(f'{ring.center / 1e6:.3f}' for ring in rings)} MHz, where these signals are not")
                for ring in rings:
                    ring.close()
        text = f"waiting for samples{': ' if problems else ''}{', '.join(problems)}"
        if text != said:
            say(text)
        said = text
        time.sleep(0.5)
    return []


def same_block(rings: list) -> list:
    """The first sample to take of each: all were taken at the same time, and are still to come"""
    counts = gnss_channelizer().counts  # in each block that the radio sends. All rings have begun with the first one
    block = max(-(-ring.written // count) for ring, count in zip(rings, counts))
    return [block * count for count in counts]


@contextmanager
def with_front_end(dma: Sgdma, ring: SampleRing, signals: list):
    """The bands that these signals are in, their samples, and what makes them out of the wide stream inside of a with statement"""
    bands = tuple(band for band in bands_for(ring.rate, ring.center) if set(band.signals) & set(signals))
    front_end = FrontEnd(ring.rate, ring.center, bands, ring.bits)
    first = first_packet(front_end, ring)
    rings = make_rings(front_end, ring, BAND, BANDS_MEMORY, first)
    try:
        yield bands, [RingSamples(band, LONGEST, 0) for band in rings], running(LiveFrontEnd(dma, front_end, ring, rings, first), rings)
    finally:
        for band in rings:
            band.close()


def on_board(signals: list, knowledge: Knowledge, writer: Writer, stopped: Callable, most: int, oscillator: float,
             measured: Callable = lambda: None, say: Callable = say_now) -> bool:
    """Whether the samples have ended as they should"""
    found = wait_for_rings(signals, stopped, say)
    if not found:
        return True
    try:
        with Kr260Hardware() as hardware:
            dma = Sgdma(hardware)
            if len(found) == 1:
                parts = with_front_end(dma, found[0], signals)
            else:  # the FPGA of the radio has done this already
                parts = nullcontext((BANDS, [RingSamples(ring, LONGEST, first, PATIENCE) for ring, first in zip(found, same_block(found))], nullcontext()))
            with parts as (bands, of_band, front_end):
                sources = {signal: source for signal in signals for band, source in zip(bands, of_band) if signal in band.signals}
                finder = BackgroundFinder(sources)  # before there are other threads that use the hardware
                try:
                    with front_end, FastCoprocessor(dma) as block:
                        receive(LiveReceiver(sources, lambda _: block, block.memory.load, knowledge, oscillator, finder=finder, most=most,
                                             measured=measured), writer, stopped, say)
                finally:
                    finder.close()
        return all(ring.state != FAILED for ring in found)
    finally:
        for ring in found:
            ring.close()


def from_recording(name: str, path: Path, seconds: float, signals: list, knowledge: Knowledge, writer: Writer, stopped: Callable, most: int,
                   oscillator: float = 0.0, measured: Callable = lambda: None, say: Callable = say_now) -> None:
    """name: of RECORDINGS, where the oscillator is known. Or PROGRAM, for one of our own"""
    if name == PROGRAM:
        recorded = RecordedRings(path)
        say(str(recorded))
        sources, moment, bandwidth = recorded.sources(seconds), recorded.start, BANDWIDTH
    else:
        known = RECORDINGS[name]
        sources, oscillator, bandwidth, measured = known.sources(path, seconds), known.oscillator, max(BANDWIDTH, known.bandwidth), lambda: None
        moment = datetime.datetime.combine(known.day, datetime.time(12), datetime.timezone.utc)
    sources = {signal: sources[signal] for signal in signals if signal in sources}
    if not sources:
        raise SystemExit(f"none of these signals is in {path if name == PROGRAM else name}")
    receive(LiveReceiver(sources, Model, None, knowledge, oscillator, bandwidth, most=most, now=gps_seconds(moment), measured=measured), writer, stopped, say)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("log", type=Path)
    parser.add_argument("--signals", default="gps,galileo", help=f"of {', '.join(SIGNALS)}, gps first. Default: %(default)s")
    parser.add_argument("--most", type=int, default=24, help="satellites that are followed at the same time. Default: %(default)s")
    parser.add_argument("--state", type=Path, help="file with the orbits and the place for the next start. Default: receiver_state.json beside the log")
    parser.add_argument("--orbits", type=Path, help="file in the format RINEX 3 with orbits of this day, for a quick first position")
    parser.add_argument("--oscillator", type=float, default=0.0, help="by how much that of the radio is wrong, such as 2e-6 if it is too slow")
    parser.add_argument("--clock", type=Path, help="file of usrp_source --gps, which says how wrong the oscillator is now. The first search takes "
                                                   "less time then. It works as without it if there is no such file, or nothing about that in it")
    parser.add_argument("--recording", nargs=2, metavar=("NAME", "FILE"), help=f"in place of live samples. NAME: {', '.join(RECORDINGS)}. Or "
                                                                               f"{PROGRAM}, and FILE is a folder that this program has made")
    parser.add_argument("--seconds", type=float, help="of the recording")
    arguments = parser.parse_args()
    names = arguments.signals.split(",")
    if names[0] != "gps" or not set(names) <= set(SIGNALS):
        parser.error("--signals: gps comes first, as it gives the first position")
    state = arguments.state or arguments.log.with_name("receiver_state.json")
    knowledge = Knowledge.load(state)
    if arguments.orbits:
        knowledge.orbits = Orbits.read(arguments.orbits)
    stop = threading.Event()

    def end(number, _):
        stop.set()
        on_signal(number, SIG_DFL)  # the second time it ends at once

    for number in (SIGINT, SIGTERM):
        on_signal(number, end)
    signals, writer, fine = [SIGNALS[name] for name in names], Writer(arguments.log, state), True
    measured = partial(clock_error, arguments.clock) if arguments.clock else lambda: None
    try:
        if arguments.recording:
            name, path = arguments.recording
            from_recording(name, Path(path), arguments.seconds, signals, knowledge, writer, stop.is_set, arguments.most, arguments.oscillator, measured)
        else:
            fine = on_board(signals, knowledge, writer, stop.is_set, arguments.most, arguments.oscillator, measured)
    finally:
        writer.close()
        print(f"{writer.count} positions in {arguments.log}")
    if not fine:
        print("the program with the radio has ended with an error")
    return 0 if fine else 1


if __name__ == "__main__":
    sys.exit(main())
