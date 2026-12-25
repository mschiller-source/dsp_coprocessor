# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Routes on which two streams part and meet again: the simulated dsp_coproc and the check in packet_1_0

The tests are in cocotb_dsp_coproc_1_0.
"""
import numpy as np
from cocotb.task import bridge

from dsp_coproc_python.blocks_1_0 import (COMPLEX_MULT_1, FFT_0, FFT_1, Cfar, CoeffMemory, Fft, Nco, Resampler, cfar_hop,
                                          coeff_memory_hop, complex_mult_hop, fft_hop, fir_hop, nco_hop, resampler_hop, route,
                                          to_software_hop)
from dsp_coproc_python.coco_dma_bench_1_0 import Bench, check, random_memory, refused, sleep
from dsp_coproc_python.model_1_0 import Stream, coeff_memory, complex_mult, fft, nco
from dsp_coproc_python.packet_1_0 import BUFFERED_SAMPLES, Destination, Gain, MemoryFormat, PacketHeader

PAUSE = 100e-9  # longer than a sample needs to get through a block


def part_and_meet(source, first=(), second=(), before=()) -> list:
    """The outputs of source go through these blocks, one after the other, and meet in a multiplier"""
    hops = [*before, source, *first, *second, complex_mult_hop(block_id=COMPLEX_MULT_1), to_software_hop(0)]
    for index, hop in enumerate(before):
        hop.first_output = Destination(index + 1)
    meeting = len(hops) - 2
    for name, way, second_input in (("first_output", first, False), ("second_output", second, True)):
        last = source
        for hop in way:
            setattr(last, name, Destination(hops.index(hop)))
            last, name = hop, "first_output"
        setattr(last, name, Destination(meeting, second_input))
    hops[meeting].first_output = Destination(meeting + 1)
    return hops


async def streams_meet(dut, slowly):
    """Every kind of route that the check allows gets through, also when the samples come slowly

    Then the least of them fit between two blocks: a block that stops still puts what is on its way into its FIFO.
    """
    bench = await Bench(dut).start(latency=84)
    oscillator, block_length = Nco.tuned(5e6, 125e6), 24
    small = Fft(BUFFERED_SAMPLES.bit_length() - 1)
    large = Fft(7, overlap=64)

    def run():
        rng = np.random.default_rng(bench.rng.getrandbits(32))
        memory = CoeffMemory(bench.hardware)
        coefficients = tuple(rng.integers(-1 << 17, 1 << 17, memory.set_size) for _ in "iq")
        memory.load(1, *coefficients)
        to_software, from_software = bench.dma.to_software(0), bench.dma.from_software(0)
        to_software.start()
        from_software.start()

        def transfer(hops, first, second):
            """first and second make the two inputs of the multiplier from the samples"""
            header = PacketHeader(hops=hops, memory_format=MemoryFormat.SC32).to_bytes(align=16)
            data = random_memory(bench.rng, 256, MemoryFormat.SC32)
            pieces = [data[at:at + 16] for at in range(0, len(data), 16)] if slowly else [data]
            from_software.send(header, end=False)
            for number, piece in enumerate(pieces):
                from_software.send(piece, end=number == len(pieces) - 1)
                sleep(PAUSE)
            samples = Stream.from_sc32(data)
            result = complex_mult(first(samples), second(samples), Gain())
            check(to_software.receive(), header + result.to_sc32(), saturated=result.saturated)

        def same(samples):
            return samples

        def transformed(before, settings):
            return lambda samples: fft(before(samples), settings, Gain())

        def tone(samples):
            return nco(samples, oscillator, Gain())

        def window(samples):
            return coeff_memory(samples, coefficients, block_length, Gain())

        for source, factor in ((lambda: nco_hop(oscillator), tone), (lambda: coeff_memory_hop(1, block_length), window)):
            transfer(part_and_meet(source(), [fft_hop(small)]), transformed(same, small), factor)
            transfer(part_and_meet(source(), [], [fft_hop(small)]), same, transformed(factor, small))
        transfer(part_and_meet(nco_hop(oscillator), [fft_hop(large)], [fft_hop(large, block_id=FFT_1)]),
                 transformed(same, large), transformed(tone, large))
        transfer(part_and_meet(nco_hop(oscillator), [], [coeff_memory_hop(1, block_length)]), same, tone)

    await bridge(run)()


async def routes_that_hang(dut):
    """The driver refuses a route that can hang, before anything is sent. Without the hardware."""
    def words(hops, **fields) -> list:
        return PacketHeader(hops=hops, **fields).to_words()

    def transform(points, block_id=FFT_0, **settings):
        return fft_hop(Fft(points.bit_length() - 1, **settings), block_id=block_id)

    detector = cfar_hop(Cfar(10.0))
    for source in (nco_hop(Nco()), coeff_memory_hop(0, 64)):
        for way in ([transform(2 * BUFFERED_SAMPLES)], [transform(8192)],
                    [transform(64, overlap=32)],                                # more results than samples
                    [transform(64, count=32)],                                  # fewer
                    [transform(128, overlap=64), transform(128, FFT_1, inverse=True, first=64)],
                    [fir_hop(0, decimation=1, num_dsps=1)], [fir_hop(0)], [resampler_hop(Resampler(1 << 56))], [detector]):
            refused(ValueError, words, part_and_meet(source, way))
            refused(ValueError, words, part_and_meet(source, [], way))
            # In front of the place where the streams part, or behind the one where they meet, all of these are fine
            words(part_and_meet(source, before=way))
            words(route(source, complex_mult_hop(), *way, to_software_hop(0)))
    # Fewer samples come to the block where they part
    for before in ([resampler_hop(Resampler(3 << 56))], [transform(64, FFT_1, count=16)]):
        words(part_and_meet(nco_hop(Nco()), [transform(BUFFERED_SAMPLES)], before=before))
        refused(ValueError, words, part_and_meet(nco_hop(Nco()), [transform(2 * BUFFERED_SAMPLES)], before=before))
    # Both are held back, but not in the same way
    for others in ([transform(256, FFT_1)], [transform(128, FFT_1, overlap=64)], [resampler_hop(Resampler(2 << 56))]):
        refused(ValueError, words, part_and_meet(nco_hop(Nco()), [transform(128)], others))
    refused(ValueError, words, part_and_meet(nco_hop(Nco()), [fir_hop(0, decimation=2, num_dsps=8)], [resampler_hop(Resampler(2 << 56))]))
    words(part_and_meet(nco_hop(Nco()), [transform(8192)], [transform(8192, FFT_1)]))

    # The streams do not meet again
    hops = [nco_hop(Nco()), transform(8192), to_software_hop(0), to_software_hop(1)]
    hops[0].first_output, hops[0].second_output, hops[1].first_output = Destination(1), Destination(3), Destination(2)
    words(hops)

    # Two packets that meet in two multipliers. Each packet has all of the hops, and its own entry.
    def two_packets(points) -> list:
        hops = [nco_hop(Nco()), coeff_memory_hop(0, 64), transform(points), complex_mult_hop(), complex_mult_hop(block_id=COMPLEX_MULT_1),
                to_software_hop(0), to_software_hop(1)]
        for index, first, second in ((0, Destination(2), Destination(4)), (1, Destination(3, True), Destination(4, True)),
                                     (2, Destination(3), None), (3, Destination(5), None), (4, Destination(6), None)):
            hops[index].first_output, hops[index].second_output = first, second
        return hops
    for entry in (Destination(0), Destination(1)):
        words(two_packets(BUFFERED_SAMPLES), entry=entry)
        refused(ValueError, words, two_packets(2 * BUFFERED_SAMPLES), entry=entry)
