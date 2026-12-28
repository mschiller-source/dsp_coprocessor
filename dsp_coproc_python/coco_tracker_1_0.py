# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""dsp_coproc with the correlators for navigation satellites at the end of a route. The tests are in cocotb_dsp_coproc_1_0."""
import tempfile
from contextlib import suppress

import numpy as np
from cocotb.task import bridge
from cocotb.triggers import ClockCycles

from dsp_coproc_python.blocks_1_0 import FirFilter, Nco, complex_mult_hop, fir_hop, nco_hop, route, to_software_hop
from dsp_coproc_python.coco_dma_bench_1_0 import Bench, check, refused
from dsp_coproc_python.coco_front_end_1_0 import ring_memory
from dsp_coproc_python.coco_gps_1_0 import RECORDING, SAMPLE_RATE, SATELLITES
from dsp_coproc_python.gnss.coprocessor_1_0 import NOBODY, Coprocessor, FastCoprocessor
from dsp_coproc_python.gnss.loops_1_0 import FastFollower
from dsp_coproc_python.gnss.packets_1_0 import LEVEL, Model, follow_all
from dsp_coproc_python.gnss.ring_samples_1_0 import RingSamples
from dsp_coproc_python.gnss.samples_1_0 import Samples
from dsp_coproc_python.gnss.search_1_0 import Search
from dsp_coproc_python.gnss.signals_1_0 import EARLY, GPS_L1CA, LATE, PROMPT
from dsp_coproc_python.model_1_0 import Stream, complex_mult, fir, nco, tracker
from dsp_coproc_python.packet_1_0 import Gain, MemoryFormat, PacketHeader
from dsp_coproc_python.sample_ring_1_0 import SampleRing
from dsp_coproc_python.tracker_1_0 import (BOC_1_1, CBOC_MINUS, NO_SUBCARRIER, CodeMemory, Correlator, Tracker, TrackerChannel, read_records,
                                           tracker_hop)

RATE = 5.12e6
LONGEST = 1 << 14  # samples in a packet of recording_followed
WORDS = 70  # of the code memory that these tests use, because loading them takes long


class Satellites:
    """Random codes in the memory of the block, and packets for some satellites with them"""

    def __init__(self, bench, rng):
        self.rng = rng
        self.memory = CodeMemory(bench.hardware)
        self.codes = rng.integers(0, 1 << 64, WORDS, np.uint64)
        self.memory.load(0, self.codes)
        assert self.memory.refused == 0
        self.filters = FirFilter(bench.hardware)
        self.half = rng.integers(-1 << 14, 1 << 14, 2 * self.filters.num_dsps)
        self.filters.load(1, 2, self.half)
        self.from_software, self.to_software = bench.dma.from_software(0), bench.dma.to_software(0)
        self.start()

    def start(self):
        self.from_software.start()
        self.to_software.start()

    def settings(self, short: bool = False) -> Tracker:
        """short: records of 64 chips, and nearly one chip for each sample, so there are many"""
        rng, channels = self.rng, []
        for _ in range(self.memory.channels):
            length = int(rng.choice((511, 1023, 2046)))
            correlators = tuple(Correlator(int(rng.integers(-300, 300)), int(rng.integers(2)), int(rng.choice((NO_SUBCARRIER, BOC_1_1, CBOC_MINUS))))
                                for _ in range(8))
            channels.append(TrackerChannel.tuned(
                rng.uniform(-5000, 5000), rng.random(), 0.9 * RATE if short else length * 1000, rng.uniform(0, length - 1), RATE,
                length=length, base_a=int(rng.integers(WORDS - 32)), base_b=int(rng.integers(WORDS - 32)), correlators=correlators,
                record_chips=64 if short else None))
        if len(channels) > 1 and not short and rng.random() < 0.3:
            channels[int(rng.integers(len(channels)))] = None
        return Tracker(tuple(channels), 9)

    def packet(self, count: int, filtered: bool, short: bool = False) -> tuple:
        """(what to send, the header that comes back, the records, if they saturate). filtered: behind a down converter"""
        settings, rng = self.settings(short), self.rng
        hops, oscillator = [], Nco(int(rng.integers(1 << 48)), int(rng.integers(1 << 48)))
        if filtered:
            hops = [nco_hop(oscillator), complex_mult_hop(), fir_hop(1, decimation=2, num_dsps=self.filters.num_dsps)]
        hops = route(*hops, tracker_hop(settings, channels=self.memory.channels), to_software_hop(0))
        header = PacketHeader(hops=hops, memory_format=MemoryFormat.SC16, memory_format_out=MemoryFormat.SC32).to_bytes()
        data = rng.integers(-1 << 14, 1 << 14, 2 * count).astype("<i2").tobytes()
        samples = Stream.from_memory(data, MemoryFormat.SC16)
        if filtered:
            samples = fir(complex_mult(samples, nco(samples, oscillator, Gain()), Gain()), self.half, 2, 0, Gain(), Gain())
        records = tracker(samples, settings, self.codes, Gain())
        return header + data, header, records

    def compare(self, header: bytes, records: Stream, received) -> int:
        """Those of different satellites may be mixed in any way. Returns how many there are"""
        assert received.data[:len(header)] == header and not received.error
        got, want = (read_records(data, self.memory.channels) for data in (received.data[len(header):], records.to_sc32()))
        for own, right in zip(got, want):
            assert own.tobytes() == right.tobytes()
        assert received.saturated == (records.saturated or any(own["flags"].any() for own in want))
        return sum(map(len, got))


async def packets_with_records(dut):
    """Samples from software, or from the down converter on the same route, and the sums of all satellites come back"""
    bench = await Bench(dut).start(latency=60)
    rng = np.random.default_rng(bench.rng.getrandbits(32))

    def run():
        satellites = Satellites(bench, rng)
        count = 0
        for number in range(12):
            sent, header, records = satellites.packet(int(rng.integers(300, 6000)), number % 3 == 2)
            satellites.from_software.send(sent)
            count += satellites.compare(header, records, satellites.to_software.receive())
        dut._log.info(f"{count} records")
        # One with settings that the block refuses, and the next one is right again
        sent, header, records = satellites.packet(500, False)
        wrong = PacketHeader(hops=route(tracker_hop(satellites.settings(), Gain(in_shift=16), channels=satellites.memory.channels), to_software_hop(0)),
                             memory_format=MemoryFormat.SC16, memory_format_out=MemoryFormat.SC32).to_bytes()
        satellites.from_software.send(wrong + bytes(400))
        check(satellites.to_software.receive(), wrong + bytes(8), error=True)
        satellites.from_software.send(sent)
        satellites.compare(header, records, satellites.to_software.receive())

    await bridge(run)()


async def reset_of_the_tracker(dut):
    """Software resets the blocks while the correlators wait, because nobody takes their records. The codes stay where they are"""
    bench = await Bench(dut).start(latency=60)
    rng = np.random.default_rng(bench.rng.getrandbits(32))
    satellites = await bridge(Satellites)(bench, rng)

    def fill():
        satellites.to_software.stop()
        satellites.from_software.send(satellites.packet(6000, False, short=True)[0])

    def reset_and_go_on():
        refused(TimeoutError, satellites.from_software.stop, timeout=2e-6)
        bench.dma.reset(timeout=5e-6)
        satellites.from_software.stop(timeout=0)
        satellites.start()
        sent, header, records = satellites.packet(int(rng.integers(300, 3000)), bool(rng.integers(2)))
        satellites.from_software.send(sent)
        satellites.compare(header, records, satellites.to_software.receive())

    for _ in range(3):
        await bridge(fill)()
        await ClockCycles(bench.flow_clock, int(rng.integers(4000, 5000)))  # until there is no more room for records
        await bridge(reset_and_go_on)()


def satellites_of_the_recording(milliseconds: int) -> tuple:
    """(the start of the recording at 5.12 MSPS, a job for follow_all() for each satellite)"""
    samples = Samples.from_sc16(RECORDING, SAMPLE_RATE, decimation=3, seconds=0.2)
    search = Search(samples, GPS_L1CA, 0.02)
    jobs = [(GPS_L1CA, prn, search.find(prn, carrier, 500)) for prn, carrier in SATELLITES]
    return Samples(samples.values[:round(milliseconds * 1e-3 * samples.rate)], samples.rate), jobs


class RingModel(Model):
    """The model of the block, for samples in the memory of the simulation"""
    memory = None

    def send_from(self, followers, address, count, sum_shift):
        self.send(followers, np.frombuffer(self.memory.read(address, 4 * count), "<i2"), sum_shift)


async def tracker_starts_again(dut, times):
    """After a run that has ended with packets on their way, at different moments. The next one must not take what comes back of them for
    its own answers"""
    bench = await Bench(dut).start(latency=92)
    rng = np.random.default_rng(bench.rng.getrandbits(32))
    codes, hop = rng.integers(0, 1 << 63, 64, dtype=np.uint64), tracker_hop(Tracker((NOBODY,), 4))

    def run():
        kinds = Coprocessor(bench.dma).load(codes), FastCoprocessor(bench.dma, most_samples=1000)
        for number in range(times):
            with suppress(ZeroDivisionError):
                with kinds[number % 2] as coprocessor:
                    for count in (200, 1000, 16):
                        coprocessor.from_software.send(coprocessor.header(hop), bytes(4 * count))
                    for _ in range(int(rng.integers(0, 30))):  # each one takes a little time
                        coprocessor.from_software.check_running()
                    raise ZeroDivisionError
            data = rng.integers(-3000, 3000, 2 * 400).astype("<i2").tobytes()
            with kinds[0] as coprocessor:
                assert coprocessor.run(data, hop) == Model(codes).run(data, hop), f"start {number}"
            dut._log.info(f"start {number} was right")

    await bridge(run)()


async def recording_followed(dut, milliseconds, seconds, in_ring=False):
    """The loops of the receiver with this design: four satellites of a recording, and what comes back sets the packets that follow

    in_ring: the DMA reads the samples out of a ring, where a program for a radio or the front end would have put them
    seconds: how long a packet is. The loops, and the work for each packet, are the C code for the processor, with three packets on their way.
    Every number is the same as with the model of the block.
    """
    bench = await Bench(dut).start(latency=92)
    bench.registers.write_if.log.setLevel("WARNING")

    def run():
        samples, jobs = satellites_of_the_recording(milliseconds)
        block = Model
        if in_ring:
            level, before = LEVEL / np.sqrt(np.mean(np.abs(samples.values) ** 2)), 1000
            values = np.rint(samples.values.view(np.float32) * level).astype(np.int16)
            ring = SampleRing.create(f"{folder}/ring", ring_memory(bench, 4 * (len(samples) + LONGEST + 64), read=True), samples.rate, samples.center, LONGEST)
            ring.write(np.concatenate([values[:2 * before], values]))  # around the end of the ring too
            samples, block = RingSamples(ring, samples.seconds, before), RingModel
            block.memory = bench.memory
        with FastCoprocessor(bench.dma, most_samples=LONGEST, descriptors=8) as coprocessor:
            tracks = follow_all(samples, jobs, seconds=seconds, block=coprocessor.load, loops=FastFollower)
        for track, model in zip(tracks, follow_all(samples, jobs, seconds=seconds, block=block, loops=FastFollower)):
            early, prompt, late = np.abs(track.sums[:, [EARLY, PROMPT, LATE]]).mean(axis=0)
            dut._log.info(f"PRN {track.prn}: {len(track.first)} periods of the code, {track.doppler[-1]:.1f} Hz, sums {early:.0f} {prompt:.0f} {late:.0f}")
            for name in ("first", "code_phase", "doppler", "turns", "sums"):
                assert np.array_equal(getattr(track, name), getattr(model, name)), f"PRN {track.prn}: {name}"
            assert len(track.first) >= milliseconds - 2 and prompt > max(early, late)
        if in_ring:
            ring.close()

    with tempfile.TemporaryDirectory(dir="/dev/shm") as folder:
        await bridge(run)()
