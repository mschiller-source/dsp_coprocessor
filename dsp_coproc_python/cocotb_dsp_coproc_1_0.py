# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""dsp_coproc: packets from software through the processing blocks and back, bit for bit as in model_1_0

The clocks are those of the real design, 327 and 450 MHz, but for the tests that end with _any_clocks.
"""
from itertools import pairwise

import cocotb
import numpy as np
from cocotb.task import bridge
from cocotb.triggers import FallingEdge
from cocotb.utils import get_sim_time
from cocotbext.axi import AxiResp
from vcst.utils import set_top_level

from dsp_coproc_python.blocks_1_0 import (COEFF_MEMORY_WINDOW, COMPLEX_MULT_0, COMPLEX_MULT_1, FFT_0, FFT_1, TRACKER, Cfar, CoeffMemory, Fft, FirFilter,
                                          Nco, cfar_hop, coeff_memory_hop, complex_mult_hop, fft_hop, nco_hop, route, to_software_hop)
from dsp_coproc_python.coco_block_bench_1_0 import random_gain
from dsp_coproc_python.coco_ddc_1_0 import clock_correction, new_rate, packets_without_gap, weak_signals
from dsp_coproc_python.coco_dma_bench_1_0 import Bench, check, random_memory, refused, with_clocks
from dsp_coproc_python.coco_flow_1_0 import calculated_flows, times_of_echoes, times_of_tones
from dsp_coproc_python.coco_full_blocks_1_0 import (every_block_waits, resets_at_any_time, routes_reset_when_they_hang,
                                                    software_resets_at_any_time)
from dsp_coproc_python.coco_gps_1_0 import SATELLITES, absent_satellite, one_satellite, whole_recording
from dsp_coproc_python.coco_front_end_1_0 import front_end_problems, ring_to_bands
from dsp_coproc_python.coco_helpers_1_0 import parameterize_test
from dsp_coproc_python.coco_echoes_1_0 import echoes_to_detections
from dsp_coproc_python.coco_lfm_1_0 import HAMMING, LENGTH, echoes_in_noise, one_echo
from dsp_coproc_python.coco_meeting_1_0 import routes_that_hang, streams_meet
from dsp_coproc_python.coco_tracker_1_0 import packets_with_records, recording_followed, reset_of_the_tracker, tracker_starts_again
from dsp_coproc_python.detections_1_0 import DetectionReader, Detections
from dsp_coproc_python.model_1_0 import Stream, cfar, coeff_memory, complex_mult, fft, nco, quantize
from dsp_coproc_python.packet_1_0 import Destination, Gain, Hop, MemoryFormat, PacketHeader, hz_to_fixed
from dsp_coproc_python.samples_1_0 import pack
from dsp_coproc_python.sgdma_1_0 import DropReason, ReceivedPacket, ReceivedPart

set_top_level("dsp_coproc_1_0", "entity", "dsp_coproc")


def random_coefficients(rng, count) -> tuple:
    return tuple(np.array([rng.randrange(-1 << 17, 1 << 17) for _ in range(count)]) for _ in "iq")


def random_samples(rng, count, memory_format) -> tuple:
    """(samples as they are in memory, the same as a stream)"""
    data = random_memory(rng, count, memory_format)
    return data, Stream.from_memory(data, memory_format)


async def random_correlations(dut, latency, stall, packets):
    """Samples times coefficients, from two channels that share the blocks, while a third one goes past them"""
    bench = await Bench(dut).start(latency=latency, stall=stall)
    rng = bench.rng
    memory = await bridge(CoeffMemory)(bench.hardware)
    sets = [random_coefficients(rng, memory.set_size) for _ in range(memory.num_sets)]
    expected = [{}, {}]
    queues = []

    def multiplied(to):
        formats = rng.choices(list(MemoryFormat), k=2)
        number, block_length = rng.randrange(len(sets)), rng.randint(1, memory.set_size)
        gains = random_gain(rng), random_gain(rng)
        bench.tag += 1
        header = PacketHeader(hops=route(coeff_memory_hop(number, block_length, gains[0]),
                                         complex_mult_hop(gains[1], rng.choice((COMPLEX_MULT_0, COMPLEX_MULT_1))),
                                         to_software_hop(to)), memory_format=formats[0], memory_format_out=formats[1],
                              tag=bench.tag).to_bytes()
        data, samples = random_samples(rng, rng.choice((1, 2, 3, rng.randint(4, 900))), formats[0])
        result = complex_mult(samples, coeff_memory(samples, sets[number], block_length, gains[0]), gains[1])
        data_out, saturated = result.to_memory(formats[1])
        expected[to][bench.tag] = header + data_out, saturated
        return header + data

    for _ in range(2):
        queues.append([multiplied(rng.randrange(2)) for _ in range(packets)])
    queues.append([])
    for _ in range(packets):
        queues[2].append(bench.packet(1))
        expected[1][bench.tag] = queues[2][-1], False

    def sender(number):
        channel = bench.dma.from_software(number, descriptors=5, buffer_bytes=1024)
        channel.start()
        for packet in queues[number]:
            channel.send(packet)
        channel.flush()

    def receiver(number):
        channel = bench.dma.to_software(number, descriptors=5, buffer_bytes=1024)
        channel.start()
        while expected[number]:
            received = channel.receive()
            packet, saturated = expected[number].pop(received.header.tag)
            check(received, packet, saturated=saturated)

    for number, coefficients in enumerate(sets):
        await bridge(memory.load)(number, *coefficients)
    tasks = [cocotb.start_soon(bridge(receiver)(k)) for k in range(2)]
    tasks += [cocotb.start_soon(bridge(sender)(k)) for k in range(3)]
    for task in tasks:
        await task


async def two_packets_multiplied(dut):
    """Two packets from two channels meet in a multiplier"""
    bench = await Bench(dut).start(latency=30)
    rng = bench.rng

    def run():
        channels = [bench.dma.from_software(k) for k in range(2)]
        to_software = bench.dma.to_software(0)
        for channel in (*channels, to_software):
            channel.start()
        for number in range(12):
            gain = random_gain(rng)
            count = rng.randint(1, 600)
            hops = route(complex_mult_hop(gain, (COMPLEX_MULT_0, COMPLEX_MULT_1)[number % 2]), to_software_hop(0))
            tag = rng.getrandbits(32)
            headers, data, samples = [], [], []
            for second in (False, True):
                memory_format = rng.choice(list(MemoryFormat))
                headers.append(PacketHeader(hops=hops, memory_format=memory_format, tag=tag, entry=Destination(0, second)))
                memory, stream = random_samples(rng, count, memory_format)
                data.append(memory)
                samples.append(stream)
            order = [0, 1]
            rng.shuffle(order)
            for k in order:
                channels[k].send(headers[k].to_bytes() + data[k])
            data_out, saturated = complex_mult(*samples, gain).to_memory(headers[0].memory_format)
            check(to_software.receive(), headers[0].to_bytes() + data_out, saturated=saturated)

    await bridge(run)()


async def both_outputs_to_software(dut):
    """The two outputs of the coefficient memory go to different channels"""
    bench = await Bench(dut).start(latency=30)
    rng = bench.rng

    def run():
        memory = CoeffMemory(bench.hardware)
        coefficients = random_coefficients(rng, memory.set_size)
        memory.load(1, *coefficients)
        from_software = bench.dma.from_software(0)
        channels = [bench.dma.to_software(k) for k in range(2)]
        for channel in (from_software, *channels):
            channel.start()
        for block_length in (1, 5, memory.set_size):
            hop = coeff_memory_hop(1, block_length)
            hop.first_output, hop.second_output = Destination(1), Destination(2)
            header = PacketHeader(hops=[hop, Hop(0), Hop(1)], memory_format=MemoryFormat.SC32).to_bytes()
            data, samples = random_samples(rng, 300, MemoryFormat.SC32)
            from_software.send(header + data)
            check(channels[0].receive(), header + data)
            check(channels[1].receive(),
                  header + coeff_memory(samples, coefficients, block_length, Gain()).to_sc32())

    await bridge(run)()


async def bad_packets(dut):
    """Software hears about a packet that a block or the router cannot process, and the next one is right"""
    bench = await Bench(dut).start(latency=30)

    def run():
        memory = CoeffMemory(bench.hardware)
        memory.load(0, *quantize(np.ones(memory.set_size)))
        from_software = bench.dma.from_software(0)
        to_software = bench.dma.to_software(0)
        from_software.start()
        to_software.start()
        data = bench.rng.randbytes(400)

        def packet(coeff_set=0, gain=Gain(), block=None):
            hops = [coeff_memory_hop(coeff_set, 4), complex_mult_hop(gain), to_software_hop(0)]
            if block is not None:
                hops[1].block_id = block
            return PacketHeader(hops=route(*hops), memory_format=MemoryFormat.SC32).to_bytes()

        def good():
            samples = Stream.from_sc32(data)
            ones = tuple(np.full(4, value) for value in ((1 << 17) - 1, 0))
            result = complex_mult(samples, coeff_memory(samples, ones, 4, Gain()), Gain())
            from_software.send(packet() + data)
            check(to_software.receive(), packet() + result.to_sc32())

        good()
        for header in (packet(coeff_set=memory.num_sets), packet(gain=Gain(in_shift=16))):
            from_software.send(header + data)
            check(to_software.receive(), header + bytes(8), error=True)
            good()
        for number, block in enumerate((2, 7, TRACKER + 1, 255)):  # no block has them: between others, and after the last
            from_software.send(packet(block=block) + data)
            from_software.flush()
            assert from_software.dropped == number + 1
            assert from_software.drop_reason == DropReason.UNKNOWN_BLOCK
            good()

    await bridge(run)()


def read_in_parts(rng, reader, packet) -> None:
    """The reader finds the same when the packet comes in parts, cut anywhere: also in the header and in a detection"""
    data = packet.data
    length = PacketHeader.length_of(data)
    cuts = {0, rng.randrange(1, length), *(rng.randrange(1, len(data)) for _ in range(rng.randint(0, 12))), len(data)}
    parts = [reader.add(ReceivedPart(data[at:end], at == 0, end == len(data), False, False))
             for at, end in pairwise(sorted(cuts))]
    assert parts[0] is None
    parts = [part for part in parts if part is not None]
    whole = Detections.from_packet(packet)
    for name in ("samples", "magnitude", "noise", "phase"):
        assert np.concatenate([getattr(part, name) for part in parts]).tolist() == getattr(whole, name).tolist()
    assert [part.num_samples for part in parts] == [None] * (len(parts) - 1) + [whole.num_samples]


async def detections_to_software(dut):
    """The words of the CFAR detector, which are not samples, come to software whole in every memory format"""
    bench = await Bench(dut).start(latency=92, stall=0.2)
    rng = bench.rng

    def run():
        to_software, from_software = bench.dma.to_software(1), bench.dma.from_software(2)
        to_software.start()
        from_software.start()
        reader = DetectionReader()
        for number in range(12):
            count = rng.choice((1, rng.randint(2, 900)))
            formats = rng.choice(list(MemoryFormat)), list(MemoryFormat)[number % 4]
            nothing = number % 3 == 1  # a threshold that no sample reaches
            settings = Cfar(1e6 if nothing else rng.uniform(1, 3), rng.randint(1, 60), rng.randint(0, 60),
                            distance=rng.randint(0, 9))
            last = Hop(1, settings=(number,) * (number // 2 % 2))  # so the header can have an odd number of words
            header = PacketHeader(hops=route(cfar_hop(settings), last), tag=number, sample_rate=hz_to_fixed(1e6),
                                  memory_format=formats[0], memory_format_out=formats[1])
            data = random_memory(rng, count, formats[0])
            words = header.to_bytes(align=8 * (1 + number % 2))  # or an unused word at its end
            from_software.send(words + data)
            received = to_software.receive()
            check(received, words + cfar(Stream.from_memory(data, formats[0]), settings, Gain()).to_sc32())
            found = Detections.from_packet(received)
            assert found.header == header and not (nothing and len(found))
            assert found.num_samples == count and found.seconds().tolist() == [at / 1e6 for at in found.samples]

            read_in_parts(rng, reader, received)
            data = received.data
            refused(ValueError, reader.add, ReceivedPart(data[-32:], False, True, False, False))  # without its start
            for size in (rng.randrange(1, len(words)), len(words), len(data) - 16, len(data) - 8):  # without its end
                refused(ValueError, Detections.from_packet, ReceivedPacket(data[:size], False, True))
            if number % 2:  # the next packet starts before this one has ended
                reader.add(ReceivedPart(data[:-rng.randrange(1, 17)], True, False, False, False))

    await bridge(run)()


async def detections_on_the_way(dut):
    """Software has the detections of a packet that goes on and on soon after they are found"""
    bench = await Bench(dut).start(latency=92)
    rng = np.random.default_rng(bench.rng.getrandbits(32))
    settings = Cfar(Cfar.alpha_for(1e-12, 32), 16)  # the noise alone gives no detection, whatever the seed
    header = PacketHeader(hops=route(cfar_hop(settings), to_software_hop(0)), sample_rate=hz_to_fixed(1e6))
    max_wait = 3e-6
    # Some 2 us are for reading and writing the memory, the detector itself, and the register accesses of the driver
    margin = 3e-6
    size, clock = 2000, bench.flow_clock_ns * 1e-9
    pieces, peaks, slack = [], [], []
    for number in range(12):
        i, q = (np.rint(rng.normal(0, 100, size)).astype(np.int64) for _ in "iq")
        if number % 3:
            at = int(rng.integers(100, size - 200))
            i[at] = 20000
            peaks.append(size * number + at)
        pieces.append(pack(i, q, MemoryFormat.SC16))

    def run():
        to_software, from_software = bench.dma.to_software(0, max_wait=max_wait), bench.dma.from_software(0)
        to_software.start()
        from_software.start()
        reader = DetectionReader()
        from_software.send(header.to_bytes(align=16), end=False)
        found = []
        gone_in = 0.0  # when the samples up to now have gone in, at one per clock
        for number, piece in enumerate(pieces):
            starts = max(gone_in, bench.hardware.now())
            gone_in = starts + size * clock
            from_software.send(piece, end=False)
            for peak in peaks[len(found):]:
                if peak >= size * (number + 1):
                    break
                due = starts + (peak - size * number) * clock + max_wait + margin
                while len(found) < peaks.index(peak) + 1:
                    part = reader.add(to_software.receive_part(due - bench.hardware.now()))
                    if part is not None:
                        assert part.num_samples is None
                        found += part.samples.tolist()
                slack.append(due - bench.hardware.now())
        ends = max(gone_in, bench.hardware.now()) + 4 * clock + margin  # it does not wait for max_wait
        from_software.send(bytes(16))
        part = None
        while part is None or part.num_samples is None:
            part = reader.add(to_software.receive_part(ends - bench.hardware.now()))
            if part is not None:
                found += part.samples.tolist()
        assert found == peaks and part.num_samples == size * len(pieces) + 4
        dut._log.info(f"the latest detection came {(max_wait + margin - min(slack)) * 1e6:.2f} us after its sample")

    await bridge(run)()


async def correlator(dut):
    """FFT, coefficients, multiplier and inverse FFT find a known signal, wherever in the packet it is

    Overlap/save with frames of 128 and a reference of 33 samples, so 96 new samples in each frame.
    """
    bench = await Bench(dut).start(latency=92)
    rng = np.random.default_rng(bench.rng.getrandbits(32))
    size, length = 128, 33
    overlap = length - 1
    reference = np.exp(2j * np.pi * rng.random(length))
    spectrum = np.fft.fft(np.conj(reference[::-1]), size)
    coefficients = quantize(spectrum / np.max(abs(spectrum)))

    def run():
        memory = CoeffMemory(bench.hardware)
        memory.load(2, *coefficients)
        to_software = bench.dma.to_software(0)
        from_software = bench.dma.from_software(0)
        to_software.start()
        from_software.start()
        # The FFT blocks can do either direction, so also the other way round
        for start, (forward_block, inverse_block) in ((0, (FFT_0, FFT_1)), (90, (FFT_1, FFT_0)), (467, (FFT_0, FFT_1))):
            count = 500
            signal = (rng.normal(size=count) + 1j * rng.normal(size=count)) * 0.05
            signal[start:start + length] += 0.1 * reference
            data = np.rint(np.stack([signal.real, signal.imag], axis=1) * (1 << 15)).astype("<i2").tobytes()
            forward = Fft(7, shifts=(1, 0, 1, 0, 1, 0, 0), overlap=overlap)
            inverse = Fft(7, inverse=True, shifts=(1, 0, 1, 0, 1, 0, 1), first=overlap)
            gain = Gain(out_shift=-1)
            header = PacketHeader(hops=route(fft_hop(forward, block_id=forward_block), coeff_memory_hop(2, size),
                                             complex_mult_hop(), fft_hop(inverse, gain, inverse_block),
                                             to_software_hop(0))).to_bytes()
            from_software.send(header + data)
            received = to_software.receive()

            values = fft(Stream.from_memory(data, MemoryFormat.SC16), forward, Gain())
            values = complex_mult(values, coeff_memory(values, coefficients, size, Gain()), Gain())
            data_out, saturated = fft(values, inverse, gain).to_memory(MemoryFormat.SC16)
            check(received, header + data_out, saturated=saturated)
            assert not saturated
            # Sample n of the output is the reference compared with the input up to and with sample n
            result = Stream.from_memory(received.data[len(header):], MemoryFormat.SC16)
            magnitude = np.hypot(result.i, result.q)
            assert len(magnitude) == 6 * 96
            peak = int(np.argmax(magnitude))
            assert peak == start + length - 1
            magnitude[peak] = 0
            assert np.max(magnitude) < 0.85 * np.hypot(result.i[peak], result.q[peak])

    await bridge(run)()


async def mixer(dut):
    """The NCO and the multiplier shift a tone to zero, with a phase that goes on from packet to packet"""
    bench = await Bench(dut).start(latency=92)
    rate, frequency = 125e6, 17.3e6

    def run():
        to_software = bench.dma.to_software(0)
        from_software = bench.dma.from_software(0)
        to_software.start()
        from_software.start()
        oscillator = Nco.tuned(-frequency, rate, dither=29)
        first, outputs = 0, []
        for seed, count in enumerate((700, 1, 1024, 333)):
            tone = 0.5 * np.exp(2j * np.pi * (frequency / rate * np.arange(first, first + count) + 0.1))
            data = np.rint(np.stack([tone.real, tone.imag], axis=1) * (1 << 31)).astype("<i4").tobytes()
            header = PacketHeader(hops=route(nco_hop(oscillator), complex_mult_hop(), to_software_hop(0)),
                                  memory_format=MemoryFormat.SC32, tag=seed).to_bytes()
            from_software.send(header + data)
            samples = Stream.from_sc32(data)
            result = complex_mult(samples, nco(samples, oscillator, Gain()), Gain())
            received = to_software.receive()
            check(received, header + result.to_sc32())
            outputs.append(Stream.from_sc32(received.data[len(header):]))
            first += count
            oscillator = oscillator.after(count, seed=seed + 1)
        output = np.concatenate([part.i + 1j * part.q for part in outputs]) / (1 << 31)
        assert np.max(np.abs(output - 0.5 * np.exp(0.2j * np.pi))) < 1e-5

    await bridge(run)()


async def signal_generator(dut):
    """The oscillator alone goes to software, while the samples of the packet go nowhere"""
    bench = await Bench(dut).start(latency=92)

    def run():
        to_software = bench.dma.to_software(0)
        from_software = bench.dma.from_software(0)
        to_software.start()
        from_software.start()
        for memory_format in MemoryFormat:
            chirp = Nco.tuned(-20e6, 125e6, chirp_rate=1e12)
            hop = nco_hop(chirp, Gain(out_shift=1))
            hop.second_output = Destination(1)
            header = PacketHeader(hops=[hop, to_software_hop(0)], memory_format=memory_format).to_bytes()
            data, samples = random_samples(bench.rng, 1500, memory_format)
            from_software.send(header + data)
            data_out, saturated = nco(samples, chirp, Gain(out_shift=1)).to_memory(memory_format)
            check(to_software.receive(), header + data_out, saturated=saturated)

    await bridge(run)()


async def two_ffts_at_once(dut):
    """Both FFT blocks work at the same time, on packets from and to channels of their own"""
    bench = await Bench(dut).start(latency=92)

    def run(channel, block_id):
        rng = np.random.default_rng(bench.rng.getrandbits(32))
        to_software = bench.dma.to_software(channel)
        from_software = bench.dma.from_software(channel)
        to_software.start()
        from_software.start()
        expected = []
        for number in range(8):
            settings = Fft(3 + (number + channel) % 5, inverse=bool(number % 2 ^ channel), output_centered=number % 3 == 0)
            header = PacketHeader(hops=route(fft_hop(settings, block_id=block_id), to_software_hop(channel)),
                                  memory_format=MemoryFormat.SC32, tag=number).to_bytes()
            data = rng.integers(-1 << 30, 1 << 30, 2 * int(rng.integers(1, 500))).astype("<i4").tobytes()
            result = fft(Stream.from_sc32(data), settings, Gain())
            expected.append((header + result.to_sc32(), result.saturated))
            from_software.send(header + data)
        for packet, saturated in expected:
            check(to_software.receive(), packet, saturated=saturated)

    for task in [cocotb.start_soon(bridge(run)(channel, block)) for channel, block in ((0, FFT_0), (1, FFT_1))]:
        await task


async def throughput(dut, memory_format):
    """A long packet moves through the blocks with one sample in every clock of i_clk_flow"""
    bench = await Bench(dut).start(latency=92)  # 280 ns
    count = 10000
    times = []

    def run():
        memory = CoeffMemory(bench.hardware)
        coefficients = random_coefficients(bench.rng, memory.set_size)
        memory.load(0, *coefficients)
        header = PacketHeader(hops=route(coeff_memory_hop(0, 50), complex_mult_hop(Gain(1)), to_software_hop(0)),
                              memory_format=memory_format)
        data, samples = random_samples(bench.rng, count, memory_format)
        result = complex_mult(samples, coeff_memory(samples, coefficients, 50, Gain()), Gain(1))
        # With 8 KiB for samples of 8 bytes there is not enough time between two buffers, see axi_sgdma_1_0.md
        buffer_bytes = 16384 if memory_format is MemoryFormat.SC32 else 8192
        to_software = bench.dma.to_software(0, buffer_bytes=buffer_bytes)
        from_software = bench.dma.from_software(0, buffer_bytes=buffer_bytes)
        to_software.start()
        from_software.start()
        from_software.send(header.to_bytes() + data)
        data_out, saturated = result.to_memory(memory_format)
        check(to_software.receive(), header.to_bytes() + data_out, saturated=saturated)

    async def watch():
        while True:
            await FallingEdge(dut.i_clk)
            if dut.m_axi_wvalid.value == 1 and dut.m_axi_wstrb.value == 0xFFFF:
                times.append(get_sim_time("ns"))

    watcher = cocotb.start_soon(watch())
    await bridge(run)()
    watcher.cancel()
    # A beat cannot be written before its samples are there. Some wait longer, while the DMA gets its next descriptor, but
    # after that it catches up. So the shortest delay, compared with a stream that never stops, only grows if the stream has
    # stopped. The beginning does not count: the first samples wait for the memory, which takes a random time.
    samples_per_beat = 16 / memory_format.data_bytes(1000) * 1000
    delays = [time / bench.flow_clock_ns - number * samples_per_beat for number, time in enumerate(times)]
    third = len(delays) // 3
    stopped = min(delays[-third:]) - min(delays[third // 10:third])
    dut._log.info(f"{count} samples, and the stream stopped for {stopped:.0f} clocks")
    assert abs(stopped) < 0.002 * count


async def real_sizes(dut):
    """The sizes of the real design: the last coefficients of the last set, and what the registers say"""
    bench = await Bench(dut).start()
    assert (await bench.registers.read(0x4000, 4)).resp == AxiResp.DECERR
    assert (await bench.registers.read(COEFF_MEMORY_WINDOW, 4)).resp == AxiResp.OKAY

    def run():
        memory = CoeffMemory(bench.hardware)
        assert (memory.num_sets, memory.set_size) == (4, 8192)
        unit = FirFilter(bench.hardware)
        assert (unit.num_dsps, unit.num_sets, unit.max_decimation) == (32, 8, 16)
        coefficients = [np.zeros(8192, np.int64) for _ in "iq"]
        some = random_coefficients(bench.rng, 40)
        for start, part in ((0, slice(0, 20)), (8172, slice(20, 40))):
            memory.load(3, some[0][part], some[1][part], start=start)
            for whole, few in zip(coefficients, some):
                whole[start:start + 20] = few[part]
        # Blocks of the whole set, and only parts of the memory that have been written are compared
        header = PacketHeader(hops=route(coeff_memory_hop(3, 8192), complex_mult_hop(), to_software_hop(0)),
                              memory_format=MemoryFormat.SC32).to_bytes()
        count = 8192 + 20
        data, samples = random_samples(bench.rng, count, MemoryFormat.SC32)
        result = complex_mult(samples, coeff_memory(samples, coefficients, 8192, Gain()), Gain()).to_sc32()
        to_software = bench.dma.to_software(0)
        from_software = bench.dma.from_software(0)
        to_software.start()
        from_software.start()
        from_software.send(header + data)
        received = to_software.receive().data
        assert len(received) == len(header) + len(result)
        for part in (slice(0, 20), slice(8172, 8212)):
            begin, end = part.start * 8, part.stop * 8
            assert received[len(header):][begin:end] == result[begin:end]

    await bridge(run)()


parameterize_test(random_correlations, "random_packets_ddr", latency=92, stall=0.0, packets=30)
parameterize_test(random_correlations, "random_packets_slow_memory", latency=150, stall=0.6, packets=20)
parameterize_test(two_packets_multiplied, "two_channels_multiplied")
parameterize_test(both_outputs_to_software, "coefficients_to_software")
parameterize_test(bad_packets, "unusable_packets")
parameterize_test(correlator, "correlation")
parameterize_test(two_ffts_at_once, "two_ffts")
parameterize_test(mixer, "shift_to_zero")
parameterize_test(signal_generator, "chirp_to_software")
for sample_format in MemoryFormat:
    parameterize_test(throughput, f"one_sample_per_clock_{sample_format.name.lower()}", memory_format=sample_format)
parameterize_test(real_sizes, "default_sizes")
parameterize_test(packets_without_gap, "down_converter_packets")
parameterize_test(weak_signals, "down_converter")
parameterize_test(new_rate, "down_converter_new_rate")
parameterize_test(clock_correction, "corrected_clock")
parameterize_test(every_block_waits, "late_software", reset=None)
parameterize_test(every_block_waits, "reset_while_full", reset="hardware")
parameterize_test(every_block_waits, "software_reset_while_full", reset="software")
parameterize_test(resets_at_any_time, "resets_while_moving")
parameterize_test(software_resets_at_any_time, "software_resets_while_moving")
parameterize_test(routes_reset_when_they_hang, "software_reset_of_hanging_routes")
parameterize_test(times_of_tones, "flow_tones", count=6)
parameterize_test(times_of_echoes, "flow_echoes", count=4)
parameterize_test(calculated_flows, "flow_calculation")
parameterize_test(streams_meet, "streams_that_meet", slowly=False)
parameterize_test(streams_meet, "slow_streams_that_meet", slowly=True)
parameterize_test(routes_that_hang, "refused_routes")
parameterize_test(detections_to_software, "detections")
parameterize_test(packets_with_records, "tracker")
parameterize_test(reset_of_the_tracker, "tracker_software_reset")
parameterize_test(detections_on_the_way, "detections_of_a_long_packet")
# Clocks of any ratio, new ones in every run: data, registers, drops, detections and resets cross between them
for name, (test, settings) in {
        "random_packets": (random_correlations, dict(latency=70, stall=0.2, packets=20)),
        "two_channels_multiplied": (two_packets_multiplied, {}),
        "unusable_packets": (bad_packets, {}),
        "down_converter_packets": (packets_without_gap, {}),
        "detections": (detections_to_software, {}),
        "tracker": (packets_with_records, {}),
        "late_software": (every_block_waits, dict(reset=None)),
        "reset_while_full": (every_block_waits, dict(reset="hardware")),
        "software_reset_while_full": (every_block_waits, dict(reset="software")),
        "resets_while_moving": (resets_at_any_time, {}),
        "software_resets_while_moving": (software_resets_at_any_time, {}),
        "software_reset_of_hanging_routes": (routes_reset_when_they_hang, {})}.items():
    parameterize_test(with_clocks, f"{name}_any_clocks", test, **settings)
# The correlator of full size. Several tests, so that they can run at the same time.
parameterize_test(one_echo, "lfm_matched", window=np.ones(LENGTH), formats=(MemoryFormat.SC32,))
parameterize_test(one_echo, "lfm_hamming", window=HAMMING, formats=(MemoryFormat.SC32, MemoryFormat.SC16))
parameterize_test(one_echo, "lfm_packed_samples", window=HAMMING, formats=(MemoryFormat.SC24, MemoryFormat.SC18))
parameterize_test(echoes_in_noise, "lfm_echoes_in_noise")
parameterize_test(echoes_to_detections, "detected_echoes")
# A recording of GPS satellites, through all blocks on one route
for number, (prn, _) in enumerate(SATELLITES):
    parameterize_test(one_satellite, f"gps_prn_{prn}", coeff_set=number, milliseconds=5)
parameterize_test(absent_satellite, "gps_not_there", milliseconds=5)
parameterize_test(recording_followed, "gps_followed", milliseconds=20, seconds=0.002)
parameterize_test(recording_followed, "gps_followed_in_a_ring", milliseconds=12, seconds=0.002, in_ring=True)
parameterize_test(tracker_starts_again, "gps_after_an_abort", times=4)
parameterize_test(ring_to_bands, "live_front_end", packets=8)
parameterize_test(ring_to_bands, "live_front_end_too_late", packets=40, late=True)
parameterize_test(front_end_problems, "live_front_end_problems")
parameterize_test(whole_recording, "gps_one_second", milliseconds=1000, others=50, limit_ms=100)
