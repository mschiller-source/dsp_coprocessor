# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""dsp_coproc with one route through every block. The tests are in cocotb_dsp_coproc_1_0."""
from fractions import Fraction

import cocotb
import numpy as np
from cocotb.task import bridge
from cocotb.triggers import ClockCycles

from dsp_coproc_python.blocks_1_0 import (Cfar, CoeffMemory, Fft, FirFilter, Nco, Resampler, cfar_hop, coeff_memory_hop,
                                          complex_mult_hop, fft_hop, fir_hop, nco_hop, resampler_hop, route, to_software_hop)
from dsp_coproc_python.coco_dma_bench_1_0 import Bench, check, refused
from dsp_coproc_python.coco_meeting_1_0 import part_and_meet
from dsp_coproc_python.correlator_1_0 import Correlator
from dsp_coproc_python.down_converter_1_0 import DownConverter
from dsp_coproc_python.model_1_0 import Stream, cfar, coeff_memory, complex_mult, fir
from dsp_coproc_python.packet_1_0 import Gain, MemoryFormat, PacketHeader


class AllBlocks:
    """One route through every block, with its coefficients, and the channels at both ends"""

    def __init__(self, bench, rng):
        self.rng = rng
        unit, memory = FirFilter(bench.hardware), CoeffMemory(bench.hardware)
        self.converter = DownConverter(rng.uniform(-60e6, 60e6), 125e6, 1, num_dsps=unit.num_dsps, gain_i=Gain(out_shift=-1),
                                       filter_taps=np.hamming(2 * unit.num_dsps) / unit.num_dsps, output_rate=125e6 / 1.1)
        self.correlator = Correlator(np.exp(2j * np.pi * rng.random(20)), 7, Gain(out_shift=-3))
        self.detector = Cfar(1, 1, 0, distance=0)  # so there are about as many words at its output as samples at its input
        unit.load(0, *self.converter.coefficients)
        memory.load(1, *self.correlator.coefficients)
        self.from_software = bench.dma.from_software(0, descriptors=6, buffer_bytes=16384)
        self.few_buffers = bench.dma.to_software(0, descriptors=2, buffer_bytes=1024)
        self.buffers = bench.dma.to_software(0, descriptors=6, buffer_bytes=1024)

    def stop(self, timeout=20e-6) -> None:
        for channel in (self.from_software, self.few_buffers, self.buffers):
            channel.stop(timeout=timeout)

    def send(self, count, few_buffers=True) -> tuple:
        """Starts the channels and sends a packet. Returns the channel it comes back from, what has to come out, and if it saturates."""
        hops = self.correlator.hops(1, 0, before=self.converter.blocks(0), then=(cfar_hop(self.detector),))
        header = PacketHeader(hops=hops, memory_format=MemoryFormat.SC32).to_bytes()
        data = self.rng.integers(-1 << 29, 1 << 29, 2 * count).astype("<i4").tobytes()
        to_software = self.few_buffers if few_buffers else self.buffers
        to_software.start()
        self.from_software.start()
        self.from_software.send(header + data)
        result = cfar(self.correlator.model(self.converter.model(Stream.from_sc32(data))), self.detector, Gain())
        return to_software, header + result.to_sc32(), result.saturated


def receive_from_all(to_software, packet, saturated) -> None:
    check(to_software.receive(timeout=100e-6), packet, saturated=saturated)


async def resets_at_any_time(dut):
    """A reset of one clock or more while a packet is somewhere in the blocks. Nothing is left of it, and the next one is right."""
    bench = await Bench(dut).start(latency=40)
    rng = np.random.default_rng(bench.rng.getrandbits(32))
    for _ in range(8):
        await bridge(lambda: AllBlocks(bench, rng).send(1500))()
        await ClockCycles(bench.flow_clock, int(rng.integers(1, 3000)))
        await bench.reset(int(rng.choice((1, 1, 2, 5))), with_memory=True)
        await bridge(lambda: receive_from_all(*AllBlocks(bench, rng).send(int(rng.integers(100, 600)), few_buffers=False)))()
        await bench.reset(with_memory=True)


async def software_resets_at_any_time(dut):
    """The same with the reset that software gives. The coefficients are loaded only once: they stay.

    All the time a program loads other sets of coefficients. Each access to a register gets its answer, and nothing is lost.
    """
    bench = await Bench(dut).start(latency=40)
    rng, other_rng = (np.random.default_rng(bench.rng.getrandbits(32)) for _ in range(2))
    memory, unit = await bridge(CoeffMemory)(bench.hardware), await bridge(FirFilter)(bench.hardware)
    finished, others, times, loads = [], {}, [], []

    def load_others():
        while not finished:
            others["memory"] = [other_rng.integers(-1 << 17, 1 << 17, memory.set_size) for _ in "iq"]
            memory.load(2, *others["memory"])
            decimation = int(other_rng.integers(1, 5))
            others["fir"] = decimation, other_rng.integers(-1 << 16, 1 << 16, unit.num_dsps * decimation)
            unit.load(3, *others["fir"], shift=5)
            loads.append(1)

    def with_the_others(blocks) -> None:
        """A packet that uses the coefficients that were loaded last"""
        (decimation, half), settings = others["fir"], Gain()
        header = PacketHeader(hops=route(coeff_memory_hop(2, 100), complex_mult_hop(), fir_hop(3), to_software_hop(0)),
                              memory_format=MemoryFormat.SC32)
        data = rng.integers(-1 << 31, 1 << 31, 2 * 500).astype("<i4").tobytes()
        samples = Stream.from_sc32(data)
        result = fir(complex_mult(samples, coeff_memory(samples, others["memory"], 100, settings), settings), half, decimation, 5,
                     settings, settings)
        blocks.buffers.start()
        blocks.from_software.start()
        blocks.from_software.send(header.to_bytes() + data)
        received = blocks.buffers.receive(timeout=100e-6)
        size = len(header.to_bytes())
        assert received.data[size:] == result.to_sc32() and (received.error, received.saturated) == (False, result.saturated)

    blocks = await bridge(AllBlocks)(bench, rng)
    loading = cocotb.start_soon(bridge(load_others)())
    for _ in range(12):
        await bridge(blocks.send)(1500)
        await ClockCycles(bench.flow_clock, int(rng.integers(1, 3000)))
        begin = bench.hardware.now()
        await bridge(bench.dma.reset)(timeout=20e-6)
        times.append(bench.hardware.now() - begin)
        await bridge(blocks.stop)(timeout=0)
        await bridge(lambda: receive_from_all(*blocks.send(int(rng.integers(100, 600)), few_buffers=False)))()
        await bridge(blocks.stop)()
    finished.append(True)
    await loading
    await bridge(with_the_others)(blocks)
    assert await bridge(lambda: (memory.refused, unit.refused))() == (0, 0) and len(loads) > 3
    dut._log.info(f"a reset takes up to {max(times) * 1e9:.0f} ns, with {len(loads)} other sets of coefficients loaded meanwhile")


async def routes_reset_when_they_hang(dut):
    """The routes that the driver refuses: they hang, stopping the channel does not help, and the reset by software does"""
    bench = await Bench(dut).start(latency=40)
    rng = np.random.default_rng(bench.rng.getrandbits(32))

    def run():
        blocks = AllBlocks(bench, rng)
        filters = FirFilter(bench.hardware)
        filters.load(2, 4, np.full(4 * filters.num_dsps, 1000))
        for kind, way in {"FFT": fft_hop(Fft(7)), "FIR": fir_hop(2), "resampler": resampler_hop(Resampler(2 << 56)),
                          "CFAR": cfar_hop(Cfar(10.0))}.items():
            hops = part_and_meet(nco_hop(Nco()), [way])
            refused(ValueError, PacketHeader(hops=hops).to_words)
            for hop in hops:
                hop.needs, hop.ratio = 0, Fraction(1)  # what is wrong here, and lets it pass the check
            blocks.buffers.start()
            blocks.from_software.start()
            blocks.from_software.send(PacketHeader(hops=hops, memory_format=MemoryFormat.SC32).to_bytes() + bytes(8 * 1000))
            refused(TimeoutError, blocks.buffers.receive, timeout=20e-6)
            refused(TimeoutError, blocks.from_software.stop, timeout=5e-6)
            begin = bench.hardware.now()
            bench.dma.reset(timeout=5e-6)
            dut._log.info(f"{kind}: the reset takes {(bench.hardware.now() - begin) * 1e9:.0f} ns")
            blocks.stop(timeout=0)
            receive_from_all(*blocks.send(400, few_buffers=False))  # through all blocks, with the coefficients from before
            blocks.stop()

    await bridge(run)()


async def every_block_waits(dut, reset):
    """A packet goes through all blocks, and software takes the results late: every block waits, and nothing is lost

    With a reset, while all blocks are full: nothing is left of that packet, and the next one is right. After one by hardware
    the coefficients have to be loaded again, and after one by software they are still there.
    """
    bench = await Bench(dut).start(latency=92)
    rng = np.random.default_rng(bench.rng.getrandbits(32))
    count = 4000

    # The buffers take the header and a few samples. Without them the header would fill up the last block,
    # which would then wait in its header and never have samples.
    blocks = await bridge(AllBlocks)(bench, rng)
    sent = await bridge(blocks.send)(count)
    assert len(sent[1]) > 8 * count / 2
    # Until the blocks are full, and until the memory has nothing more to send: a reset must not come before that
    for clock, _ in bench.clocks:
        await ClockCycles(clock, count)
    if reset == "hardware":
        await bench.reset()
        blocks = await bridge(AllBlocks)(bench, rng)
    elif reset == "software":
        await bridge(refused)(TimeoutError, blocks.stop, timeout=5e-6)
        await bridge(bench.dma.reset)(timeout=5e-6)
        await bridge(blocks.stop)(timeout=0)
    if reset:
        sent = await bridge(blocks.send)(count)
    await bridge(receive_from_all)(*sent)
