# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The way of live samples through a design with all blocks: from their ring through the front end into the rings of the bands"""
import ctypes
import tempfile
from unittest.mock import Mock

import cocotb
import numpy as np
from cocotb.task import bridge
from cocotb.triggers import Timer

from dsp_coproc_python.blocks_1_0 import FirFilter
from dsp_coproc_python.coco_dma_bench_1_0 import Bench
from dsp_coproc_python.gnss.front_end_1_0 import FrontEnd
from dsp_coproc_python.gnss.live_front_end_1_0 import LiveFrontEnd, first_packet, make_rings
from dsp_coproc_python.sample_ring_1_0 import ENDED, RUNS, RingMemory, SampleRing
from dsp_coproc_python.sgdma_1_0 import DmaError

RATE, CENTER = 56e6, 1582.5e6
PIECE = 64  # results that are read at once


def ring_memory(bench: Bench, size: int, **allowed) -> RingMemory:
    """Memory of the simulation that this program, the C code and the hardware use at the same time"""
    memory = bench.memory
    address = memory.allocate(size)
    memory.allow(address, size, **allowed)
    place = (ctypes.c_char * size).from_buffer(memory.data, address - memory.base)
    return RingMemory(ctypes.addressof(place), size, address, None, None)


class Reader:
    """Takes everything out of the ring of a band, as soon as it is there"""

    def __init__(self, ring: SampleRing):
        self.ring, self.parts, self.oldest = ring, [], 0

    def read(self) -> None:
        while (first := PIECE * len(self.parts)) < self.ring.written:
            self.parts.append(self.ring.read(first, PIECE))
        # What the FPGA may be writing over does not count as intact any more. So this has not changed since it was read
        while self.oldest < len(self.parts) and not self.ring.intact(PIECE * self.oldest):
            self.oldest += 1
        for number in range(self.oldest, min(self.oldest + 4, len(self.parts))):
            assert np.array_equal(self.ring.read(PIECE * number, PIECE), self.parts[number]), "the FPGA writes where it was not said before"

    @property
    def samples(self) -> np.ndarray:
        return np.concatenate(self.parts).astype(np.float32).view(np.complex64)


async def read_all_the_time(readers: list) -> None:
    """As other programs do on the board, also while the C code runs. After a run would be too late: a packet whose samples are not there any more goes by
    without the FPGA, so one run can step over many of them, and the rings of the bands only have room for seven. The C code uses registers in each
    of its steps, which takes longer than the pause here, and a step ends one packet of one band at most."""
    while True:
        for reader in readers:
            reader.read()
        await Timer(100, unit="ns")


async def ring_to_bands(dut, packets, packet=1280, late=False):
    """Samples of a radio with 8 bits. The results are those of the model, also where a packet or a ring ends

    late: the front end gets no time again and again, until the samples are written over: before their packets are sent, and before the DMA has
    read them. Then they are missing in the bands, and all others are right.
    """
    bench = await Bench(dut).start(latency=92)
    rng = np.random.default_rng(bench.rng.getrandbits(32))
    num_dsps = (await bridge(FirFilter)(bench.dma.hardware)).num_dsps
    front_end = FrontEnd(RATE, CENTER, bits=8, packet=packet, num_dsps=num_dsps)
    new, on_their_way = front_end.new, 2
    capacity = 5 * new
    before = int(rng.integers(3 * new))  # what the radio has sent before the front end begins
    total = before + packets * new + front_end.longest + int(rng.integers(new))
    stream = np.clip(np.rint(rng.normal(0, 15, 2 * total)), -128, 127).astype(np.int16) << 8
    readers, too_late = [], [[] for _ in front_end.bands]  # the numbers of the packets of each band that have to be lost

    def write(source, position, end):
        for start in range(position, end, new):
            source.write(stream[2 * start:2 * min(start + new, end)])

    def run(folder):
        size = 4 * (capacity + front_end.longest + new)
        with SampleRing.create(f"{folder}/source", ring_memory(bench, size, read=True), RATE, CENTER, front_end.longest + new, bits=8,
                               begin=0.25) as source:
            source.write(stream[:2 * before])
            first = first_packet(front_end, source)
            rings = make_rings(front_end, source, f"{folder}/band", ring_memory(bench, size=22000 * new // 1280, write=True), first,
                               22000 * new // 1280, milliseconds=1e3 * PIECE / 5.6e6)
            readers.extend(Reader(ring) for ring in rings)
            with LiveFrontEnd(bench.dma, front_end, source, rings, first, packets=on_their_way) as live:
                def runs(seconds):
                    """The source gets nothing meanwhile. So a packet that is done afterwards has to be lost if its samples are written over now"""
                    done = [ring.written for ring in rings]
                    goes_on = live.run(seconds)
                    for band, start, ring, written, lost in zip(front_end.bands, front_end.starts, rings, done, too_late):
                        ended = range(written * band.decimation // new, ring.written * band.decimation // new)
                        lost.extend(packet for packet in ended if (first + packet) * new + start + source.capacity < source.written)
                    return goes_on

                position, overtaken = before, False
                while position < total:
                    choice = rng.random()
                    if late and (choice < 0.08 or not overtaken and position > total // 2):  # so many that the oldest ones go, also of the packets that are on their way
                        write(source, position, position := min(position + 3 * new, total))
                        assert runs(1e-7)
                        assert runs(1e-7)
                        count, overtaken = capacity, True
                    elif late and choice < 0.12:
                        count = int(rng.integers(capacity // 2, 2 * capacity))
                    elif choice < 0.5:  # until just before the next packet can begin
                        count = (front_end.longest - position) % new - int(rng.integers(1, 60))
                        count += 0 if count > 0 else new
                    else:
                        count = int(rng.integers(1, new))
                    write(source, position, position := min(position + count, total))
                    for _ in range(int(rng.integers(1, 4))):
                        assert runs(float(rng.uniform(1e-6, 5e-6)))
                    # Without this it would be late nearly all the time
                    while (not late or choice > 0.4) and rings[-1].written < ((position - front_end.longest) // new - first) * front_end.new // 5:
                        assert runs(2e-6)
                assert all(ring.state == RUNS for ring in rings)
                source.end()
                while runs(2e-6):
                    pass
                assert not runs(1e-6)
                counts = live.counts
            for reader in readers:
                reader.read()
            assert all(ring.state == ENDED for ring in rings)
            check(first, counts)

    def check(first, counts):
        # Packets are numbered from the start of the stream, so the model begins there too
        parts = [stream[n::2].astype(np.float64) for n in range(2)]
        expected = front_end.packet((parts[0] + 1j * parts[1])[first * new:], first * new)
        done = (total - front_end.longest) // new - first
        assert counts.packets == done and not counts.saturated
        lost = 0
        for band, begin, reader, right, numbers in zip(front_end.bands, front_end.times, readers, expected, too_late):
            ring, results = reader.ring, new // band.decimation
            assert (ring.rate, ring.center) == (RATE / band.decimation, band.center)
            assert abs(ring.begin - (0.25 + begin + first * new / RATE)) < 1e-15
            right, gaps = right[:done * results].copy(), ring.gaps()
            for gap in gaps:
                assert gap.first % results == 0 and gap.count == results
                right[gap.first:gap.first + gap.count] = 0
            lost += len(gaps)
            assert [gap.first // results for gap in gaps] == numbers, f"{band.signals[0].name}: packets {numbers} came too late"
            # Never all of them: the last ones stay in the ring until they are done
            assert np.count_nonzero(right) > (done - len(gaps)) * results / 2 > 0
            assert np.array_equal(reader.samples, right), f"{band.signals[0].name}: {np.flatnonzero(reader.samples != right)[:5]}"
        dut._log.info(f"{done} packets, {lost} of {3 * done} for one band were too late")
        assert counts.lost == lost and bool(lost) == late

    reading = cocotb.start_soon(read_all_the_time(readers))
    with tempfile.TemporaryDirectory(dir="/dev/shm") as folder:
        await bridge(run)(folder)
    reading.cancel()


async def front_end_problems(dut):
    """What the C code says when the hardware does not go on. After it, the next one works"""
    bench = await Bench(dut).start(latency=92)
    num_dsps = (await bridge(FirFilter)(bench.dma.hardware)).num_dsps
    front_end = FrontEnd(RATE, CENTER, bits=8, packet=1280, num_dsps=num_dsps)
    count = 3 * front_end.new + front_end.longest
    stream = np.random.default_rng(1).integers(-20, 20, 2 * count).astype(np.int16) << 8
    size = 22000

    def refused(live):
        live.fir.load = Mock()  # so nothing loads the coefficients

    def bad_memory(live):
        bench.memory.read_errors.add(live.source.address(front_end.new) // 256 * 256)

    def stopped(live):
        live.to_software.stop()

    def late(live):
        live.timeout = 1e-6  # less than a packet takes

    def run(folder):
        source_memory, band_memory = ring_memory(bench, 8 * count, read=True), ring_memory(bench, size, write=True)

        def make(prepare, start, seconds=1.0):
            with SampleRing.create(f"{folder}/source", source_memory, RATE, CENTER, front_end.longest + front_end.new, bits=8) as source:
                source.write(stream)
                source.end()
                rings = make_rings(front_end, source, f"{folder}/band", band_memory, 0, size, milliseconds=1e3 * PIECE / 5.6e6)
                live = LiveFrontEnd(bench.dma, front_end, source, rings, packets=2)
                prepare(live)
                with live:
                    start(live)
                    while live.run(seconds):
                        pass
                    return live.counts, rings[0].read(3 * front_end.new // 4 - PIECE, PIECE)

        def nothing(_):
            pass

        for prepare, start, seconds, error, text in ((refused, nothing, 1.0, RuntimeError, "refused"), (late, nothing, 1.0, TimeoutError, "not answered"),
                                                     (late, nothing, 1e-7, TimeoutError, "not answered"), (nothing, stopped, 1.0, DmaError, "not running"),
                                                     (bad_memory, nothing, 1.0, DmaError, "READ")):
            try:
                make(prepare, start, seconds)
            except error as problem:
                assert text in str(problem), problem
            else:
                raise AssertionError(f"no {error.__name__}")
            bench.memory.read_errors.clear()
            counts, end = make(nothing, nothing)
            parts = [stream[n::2].astype(np.float64) for n in range(2)]
            expected = front_end.packet(parts[0] + 1j * parts[1], 0)[0]
            assert counts == (3, 0, 0) and np.array_equal(end.astype(np.float32).view(np.complex64), expected[-PIECE:])

    with tempfile.TemporaryDirectory(dir="/dev/shm") as folder:
        await bridge(run)(folder)
