# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""pkt_fft against model_1_0, bit for bit, and the model against numpy"""
import itertools

import numpy as np
from cocotb.triggers import FallingEdge
from cocotb.utils import get_sim_time
from vcst.utils import set_top_level

from dsp_coproc_python.blocks_1_0 import Fft, fft_hop
from dsp_coproc_python.coco_block_bench_1_0 import (ERROR, SATURATED, BlockBench, StreamPacket, header_with,
                                                    random_bad_gain, random_gain, random_samples)
from dsp_coproc_python.coco_helpers_1_0 import CLOCK_NS, parameterize_test
from dsp_coproc_python.model_1_0 import Stream, fft
from dsp_coproc_python.packet_1_0 import Gain
from dsp_coproc_python.tb_pkt_fft_1_0 import BLOCK_ID

set_top_level("pkt_fft_cocotb_1_0", "entity", "dsp_coproc")

ONE = 1 << 31


class Bench(BlockBench):
    def __init__(self, dut):
        super().__init__(dut, ("s1_axis",), ("m1_axis",))
        self.max_log2 = int(dut.g_max_log2.value)

    def random_settings(self) -> Fft:
        rng = self.rng
        size_log2 = rng.randint(3, self.max_log2)
        size = 1 << size_log2
        settings = Fft(size_log2, inverse=rng.random() < 0.5, output_centered=rng.random() < 0.5,
                       input_centered=rng.random() < 0.5)
        if rng.random() < 0.7:
            settings.shifts = tuple(rng.choice((0, 1, 1, 1, 2, 3)) for _ in range(size_log2))
        if rng.random() < 0.6:
            largest = min(size - 1, 1 << (self.max_log2 - 1))
            settings.overlap = rng.choice((1, largest, rng.randint(1, largest)))
        if rng.random() < 0.6:
            settings.first = rng.choice((0, size - 1, rng.randrange(size)))
            settings.count = rng.choice((1, size - settings.first, rng.randint(1, size - settings.first)))
        return settings

    def packet(self, settings, gain, samples, flags=0) -> tuple:
        """(the packet to send, what comes out)"""
        words = list(fft_hop(settings, gain).settings)
        words[2] |= self.rng.getrandbits(32) >> 2 * settings.size_log2 << 2 * settings.size_log2  # stages not in use
        packet = StreamPacket(header_with(self.rng, BLOCK_ID, tuple(words)), samples, flags)
        if not len(samples):
            return packet, StreamPacket(packet.header, samples, flags | ERROR)
        result = fft(samples, settings, gain)
        return packet, StreamPacket(packet.header, result, flags | (SATURATED if result.saturated else 0))

    async def first_result(self) -> None:
        """Waits for the first result of a packet"""
        dut = self.dut
        await FallingEdge(dut.i_clk)  # until then the bus has the last word of the packet before
        while not (dut.m1_axis_tvalid.value == 1 and dut.m1_axis_tuser.value == 0):
            await FallingEdge(dut.i_clk)


async def random_packets(dut, source_pause, sink_pause):
    """Every packet has another size, direction, scaling, overlap and part of the output, or something wrong"""
    bench = await Bench(dut).start(source_pause, sink_pause)
    rng = bench.rng
    expected = []
    for _ in range(45):
        kind = rng.choice(["good"] * 9 + ["settings", "bad gain", "no settings", "empty"])
        settings = bench.random_settings()
        size = settings.size
        count = 0 if kind == "empty" else rng.choice((1, size - settings.overlap, 2 * (size - settings.overlap),
                                                      rng.randint(1, 3 * size), rng.randint(1, 3 * size)))
        gain = random_bad_gain(rng) if kind == "bad gain" else random_gain(rng)
        flags = sum(flag for flag in (SATURATED, ERROR) if rng.random() < 0.1)
        if kind in ("good", "empty"):
            packet, result = bench.packet(settings, gain, random_samples(rng, count), flags)
        else:
            words = fft_hop(settings, gain).settings
            if kind == "settings":
                first = words[1] & ~(0xFFFFFFFF << 32)
                wrong = rng.choice((first & ~0xFF | 2 | 1 << 48, first & ~0xFF | 1 << 48,
                                    words[1] & ~0xFF | bench.max_log2 + 1, words[1] | 0x40,
                                    words[1] & ~(0xFFFF << 16) | size << 16,
                                    words[1] | 0xFFFF << 16,
                                    first, first | 1 << 32 | size << 48, first | size << 32 | 1 << 48,
                                    first | 0xFFFF << 32 | 1 << 48))
                words = words[0], wrong, words[2]
            packet = StreamPacket(header_with(rng, BLOCK_ID, None if kind == "no settings" else words),
                                  random_samples(rng, count), flags)
            result = StreamPacket.failed(packet.header)
        bench.send(packet)
        expected.append((f"{kind}, {settings}", result))
    for number, (name, result) in enumerate(expected):
        await bench.expect(result, name=f"packet {number}, {name}")
    await bench.nothing_more()


async def every_mode(dut):
    """All sizes in both directions and all orders, also against floating point"""
    bench = await Bench(dut).start()
    random = np.random.default_rng(bench.rng.getrandbits(32))
    for size_log2 in range(3, bench.max_log2 + 1):
        size = 1 << size_log2
        for mode in range(8):
            settings = Fft(size_log2, inverse=bool(mode & 1), output_centered=bool(mode & 2), input_centered=bool(mode & 4))
            values = (random.uniform(-0.7, 0.7, 2 * size) + 1j * random.uniform(-0.7, 0.7, 2 * size)).reshape(2, size)
            samples = Stream(*(np.rint(part * ONE).astype(np.int64).reshape(-1) for part in (values.real, values.imag)))
            packet, result = bench.packet(settings, Gain(), samples)
            if settings.input_centered:
                values = np.fft.ifftshift(values, axes=1)
            wanted = np.fft.ifft(values) if settings.inverse else np.fft.fft(values) / size
            if settings.output_centered:
                wanted = np.fft.fftshift(wanted, axes=1)
            got = (result.samples.i + 1j * result.samples.q).reshape(2, size) / ONE
            assert np.max(abs(got - wanted)) < 1e-4 / size ** 0.5, f"the model is wrong: {settings}"
            bench.send(packet)
            await bench.expect(result, name=str(settings))


async def tones(dut):
    """Where a constant and a tone come out, for both directions and orders"""
    bench = await Bench(dut).start()
    size = 1 << bench.max_log2
    for frequency in (0, 3, size - 5):  # the last one is -5
        for mode in range(4):
            settings = Fft(bench.max_log2, inverse=bool(mode & 1), output_centered=bool(mode & 2))
            tone = 0.5 * np.exp((-2j if settings.inverse else 2j) * np.pi * frequency * np.arange(size) / size)
            samples = Stream(*(np.rint(part * ONE).astype(np.int64) for part in (tone.real, tone.imag)))
            packet, _ = bench.packet(settings, Gain(), samples)
            bench.send(packet)
            words = [int(word) for word in (await bench.sinks[0].recv()).tdata][len(packet.header):]
            values = np.array([complex(*((word >> low & 0xFFFFFFFF ^ ONE) - ONE for low in (0, 32))) for word in words]) / ONE
            place = frequency ^ size // 2 if settings.output_centered else frequency
            assert abs(values[place] - 0.5) < 1e-4, f"{settings} {frequency}: {values[place]}"
            values[place] = 0
            assert np.max(abs(values)) < 1e-5, f"{settings} {frequency}: there is more than the tone"


async def full_rate(dut):
    """The output has a sample in every clock, from the first frame to the last one"""
    bench = await Bench(dut).start()
    real = bench.max_log2 == 13
    for size_log2 in (13,) if real else (3, 4, bench.max_log2 - 1, bench.max_log2):
        settings = Fft(size_log2)
        # Without room for the results of a frame its last sample would wait, first in the 4th frame
        frames = 4 if real else max(6, 600 >> size_log2)
        packet, result = bench.packet(settings, Gain(), random_samples_fast(bench.rng, frames << size_log2))
        bench.send(packet)
        await bench.first_result()
        start = get_sim_time("ns")
        while dut.m1_axis_tlast.value == 0:
            await FallingEdge(dut.i_clk)
        clocks = round((get_sim_time("ns") - start) / CLOCK_NS) + 1
        dut._log.info(f"{frames} frames of {1 << size_log2} in {clocks} clocks")
        # The registers of the stages hold more than one of the frames of small designs, so those need more
        # memory for their largest sizes to be as fast
        if real or size_log2 <= 4 and bench.max_log2 == 7:
            assert clocks == frames << size_log2
        await bench.expect(result, name=str(settings))


async def steady_input(dut):
    """Samples that come in a steady flow never wait, although the core stops for every overlap that it repeats"""
    bench = await Bench(dut).start()
    size = 1 << bench.max_log2
    for overlap in (size // 2, size // 8, size // 2 - 1):
        packet, result = bench.packet(Fft(bench.max_log2, overlap=overlap), Gain(), random_samples_fast(bench.rng, 4 * size))
        rate = 0.97 * (size - overlap) / size
        bench.sources[0].set_pause_generator(int((n + 1) * rate) == int(n * rate) for n in itertools.count())
        bench.send(packet)
        await FallingEdge(dut.i_clk)
        while dut.s1_axis_tlast.value != 1:  # it is X until the first packet
            assert dut.s1_axis_tready.value == 1, f"with an overlap of {overlap} the input has to wait"
            await FallingEdge(dut.i_clk)
        await bench.expect(result, name=f"overlap {overlap}")


async def saturation_flag(dut):
    """A single stage that saturates, in only I or only Q, sets the flag"""
    bench = await Bench(dut).start()
    n = bench.max_log2
    zeros = np.zeros(1 << n, np.int64)
    for stage in range(n):
        for size, flags in ((0.6, SATURATED), (0.4, 0)):
            # A constant doubles in every stage
            constant = np.full(1 << n, round(size / 2 ** stage * ONE))
            for samples in (Stream(constant, zeros), Stream(zeros, constant)):
                settings = Fft(n, shifts=(0,) * (stage + 1) + (1,) * (n - stage - 1))
                packet, result = bench.packet(settings, Gain(), samples)
                assert result.flags == flags
                bench.send(packet)
                await bench.expect(result, name=f"stage {stage}, {size}")
    # A twiddle factor can turn a sample with a magnitude above full scale out of the range
    for size, flags in ((0.9, SATURATED), (0.7, 0)):
        samples = Stream(zeros.copy(), zeros.copy())
        samples.i[1] = samples.q[1] = round(size * ONE)
        packet, result = bench.packet(Fft(n, shifts=(0,) * n), Gain(), samples)
        assert result.flags == flags
        bench.send(packet)
        await bench.expect(result, name=f"one sample of {size} + {size}j")


async def wrong_settings(dut):
    """Each limit of the settings, from both sides"""
    bench = await Bench(dut).start()
    largest = 1 << bench.max_log2

    def words(size_log2, overlap, first, count):
        return Gain().to_word(), size_log2 | overlap << 16 | first << 32 | count << 48, 0

    for values, good in (((3, 0, 0, 8), True), ((2, 0, 0, 4), False), ((0, 0, 0, 1), False),
                         ((bench.max_log2, 0, 0, largest), True), ((bench.max_log2 + 1, 0, 0, largest), False),
                         ((3 | 0x10, 0, 0, 8), False), ((3 | 0x80, 0, 0, 8), False),
                         ((4, 15, 0, 16), True), ((4, 16, 0, 16), False),
                         ((bench.max_log2, largest // 2, 0, 5), True), ((bench.max_log2, largest // 2 + 1, 0, 5), False),
                         ((4, 1 << 15, 0, 16), False), ((4, 0, 0, 0), False), ((4, 0, 0, 17), False),
                         ((4, 0, 15, 1), True), ((4, 0, 15, 2), False), ((4, 0, 16, 1), False), ((4, 0, 1, 0xFFFF), False)):
        samples = random_samples(bench.rng, 20)
        packet = StreamPacket(header_with(bench.rng, BLOCK_ID, words(*values)), samples)
        result = StreamPacket.failed(packet.header)
        if good:
            size_log2, overlap, first, count = values
            samples = fft(samples, Fft(size_log2, shifts=(0,) * size_log2, overlap=overlap, first=first, count=count), Gain())
            result = StreamPacket(packet.header, samples, SATURATED if samples.saturated else 0)
        bench.send(packet)
        await bench.expect(result, name=str(values))
    await bench.nothing_more()


def random_samples_fast(rng, count) -> Stream:
    random = np.random.default_rng(rng.getrandbits(32))
    return Stream(*(random.integers(-ONE, ONE, count) for _ in "iq"))


async def long_stall(dut):
    """The output stops for a long time, while as much as possible is on its way"""
    bench = await Bench(dut).start()
    for size_log2 in (3, bench.max_log2 - 1, bench.max_log2):
        packet, result = bench.packet(Fft(size_log2), Gain(), random_samples_fast(bench.rng, 1500))
        for before in (0, 100, 700):
            bench.pause(0, 0)
            bench.send(packet)
            for _ in range(before):
                await FallingEdge(dut.i_clk)
            bench.pause(0, 1)
            for _ in range(1500):
                await FallingEdge(dut.i_clk)
            bench.pause(0, 0)
            await bench.expect(result, name=f"{1 << size_log2} points, stall after {before}")


async def full_memory(dut, settings, numbers):
    """The output stops until the memory is full of the smallest frames. In the real design it holds 3072 of them. Each of the numbers
    is how many frames more than that a packet has. One more sample makes a last frame that is mostly zeros."""
    bench = await Bench(dut).start()
    frames = int(dut.g_buffers.value) << bench.max_log2 - 3
    for number in numbers:
        samples = random_samples_fast(bench.rng, 8 * (frames + number) + 1)
        packet, result = bench.packet(settings, Gain(), samples)
        bench.send(packet)
        await bench.first_result()  # a long header alone can stop the input
        bench.pause(0, 1)
        for _ in range(len(samples) + 200):
            await FallingEdge(dut.i_clk)
        left = dut.dut.core.frames_left.value.to_unsigned()
        bench.pause(0, 0)
        await bench.expect(result, name=f"{frames + number} frames and a sample")
    assert left == 0, "the memory was not full"


async def many_frames(dut):
    """The frame counters have 16 bits. In the middle of a packet they get a value as if 65472 more frames had
    passed. That is a multiple of 64, so the lowest bits stay as they are: in GHDL a bit that is written from outside only changes again
    when the design gives it another value than it did before."""
    bench = await Bench(dut).start()
    core = dut.dut.core
    for more in (0, 1, 10):
        packet, result = bench.packet(Fft(3), Gain(), random_samples_fast(bench.rng, (64 + more) * 8))
        bench.send(packet)
        while core.frames_started.value.to_unsigned() != 30:
            await FallingEdge(dut.i_clk)
        for counter in (core.frames_started, core.reorder.frames_read):
            counter.value = counter.value.to_unsigned() + 65536 - 64
        await bench.expect(result, name=f"65536 + {more} frames")


async def late_end(dut):
    """The last sample comes late, at each clock around the one when the frame before it leaves. That frame must not end the packet."""
    bench = await Bench(dut).start()
    packet, result = bench.packet(Fft(3), Gain(), random_samples_fast(bench.rng, 2 * 8 + 2))  # the last frame has 2 and 6 zeros
    before = len(packet.frame()) - 1
    for clocks in range(40, 160):
        bench.sources[0].set_pause_generator(itertools.chain((False,) * before, (True,) * clocks, (False,)))
        bench.send(packet)
        await bench.expect(result, name=f"the last sample {clocks} clocks later")


async def starved(dut):
    """The source stops for longer than the FFT needs for all it has, anywhere in a packet that follows another one"""
    bench = await Bench(dut).start()
    rng = bench.rng

    def pauses(size):
        while True:
            yield from itertools.repeat(False, rng.randint(1, 3 * size))
            yield from itertools.repeat(True, rng.randint(1, 4 * size + 300))

    for size_log2 in (3, 4, 5, bench.max_log2):
        size = 1 << size_log2
        settings = Fft(size_log2, overlap=rng.choice((0, 1, size // 2)))
        packets = [bench.packet(settings, Gain(), random_samples_fast(rng, rng.randint(1, 12) * size + rng.choice((0, 1))))
                   for _ in range(8)]
        bench.sources[0].set_pause_generator(pauses(size))
        for packet, _ in packets:
            bench.send(packet)
        for number, (_, result) in enumerate(packets):
            await bench.expect(result, name=f"{size} points, packet {number}")
    await bench.nothing_more()


async def resets(dut):
    """After a reset of 1 to 5 clocks at any time nothing of the packet before it comes out, and the next one is right"""
    bench = await Bench(dut).start()
    rng = bench.rng
    for number in range(150):
        settings = Fft(rng.randint(3, 5 if number % 3 else bench.max_log2))
        packet, result = bench.packet(settings, Gain(), random_samples_fast(rng, rng.randint(1, 6) * settings.size))
        bench.pause(0, rng.choice((0, 0, 0.5, 1)))
        bench.send(packet)
        for _ in range(rng.randint(1, 2 * len(result.samples) + 250)):
            await FallingEdge(dut.i_clk)
        dut.i_reset.value = 1
        for _ in range(rng.choice((1, 1, 2, 3, 5))):
            await FallingEdge(dut.i_clk)
        for model in (*bench.sources, *bench.sinks):
            model.clear()
        dut.i_reset.value = 0
        bench.pause(0, 0)
        for clock in range(rng.choice((0, rng.randint(1, 40), rng.randint(1, 600)))):
            await FallingEdge(dut.i_clk)
            assert dut.m1_axis_tvalid.value == 0, f"reset {number}: a word comes out {clock} clocks after it"
        packet, result = bench.packet(settings, Gain(), random_samples_fast(rng, 2 * settings.size))
        bench.send(packet)
        await bench.expect(result, name=f"after reset {number}, {settings}")
    await bench.nothing_more()


async def restarts(dut):
    """A reset while all stages are busy, and the next packet as early as it can come. What was on its way must not get into it."""
    bench = await Bench(dut).start()
    rng = bench.rng
    for number in range(24):
        settings = Fft(3 if number % 2 else min(bench.max_log2, 8))
        size = settings.size
        packet, _ = bench.packet(settings, Gain(), random_samples_fast(rng, 3 * size + 300))
        bench.send(packet)
        await bench.first_result()
        for _ in range(rng.randrange(size)):
            await FallingEdge(dut.i_clk)
        dut.i_reset.value = 1
        await FallingEdge(dut.i_clk)
        for model in (*bench.sources, *bench.sinks):
            model.clear()
        dut.i_reset.value = 0
        for _ in range(number // 2):
            await FallingEdge(dut.i_clk)
        samples = random_samples_fast(rng, 2 * size)
        packet, result = min((bench.packet(settings, Gain(), samples) for _ in range(20)), key=lambda pair: len(pair[0].header))
        bench.send(packet)
        await bench.expect(result, name=f"{size} points, {number // 2} clocks after a reset")
    await bench.nothing_more()


async def largest_size(dut):
    """The largest size in both directions, with overlap, and a smaller size after it"""
    bench = await Bench(dut).start()
    size = 1 << bench.max_log2
    half = size // 2
    shifts = tuple(bench.rng.choice((0, 1, 1, 1, 2, 3)) for _ in range(bench.max_log2))
    for settings, count in ((Fft(bench.max_log2, overlap=half, output_centered=True), half + 5),
                            (Fft(bench.max_log2, inverse=True, first=half - 1), size),
                            (Fft(bench.max_log2 - 1, overlap=half - 1), 2),
                            (Fft(bench.max_log2 - 2, inverse=True, input_centered=True), half),
                            (Fft(bench.max_log2, shifts=shifts, first=half, count=half // 4), size)):
        packet, result = bench.packet(settings, Gain(), random_samples_fast(bench.rng, count))
        bench.send(packet)
        await bench.expect(result, name=str(settings))
    await bench.nothing_more()


parameterize_test(random_packets, "no_stalls", 0, 0)
parameterize_test(random_packets, "slow_source", 0.5, 0.1)
parameterize_test(random_packets, "slow_sink", 0.1, 0.6)
parameterize_test(every_mode, "modes")
parameterize_test(tones, "tone_positions")
parameterize_test(saturation_flag, "saturation")
parameterize_test(wrong_settings, "settings_limits")
parameterize_test(full_rate, "one_sample_per_clock")
parameterize_test(steady_input, "steady_input_with_overlap")
parameterize_test(long_stall, "long_stalls")
# Only one result of each frame is sent, so when the output goes on, a frame is read in every clock
parameterize_test(full_memory, "memory_full_of_small_frames", Fft(3, first=5, count=1), (100,))
# The FIFO at the output has room for 8 frames, so one of these packets ends with the first frame that waits
parameterize_test(full_memory, "last_frame_waits_for_memory", Fft(3), range(12))
parameterize_test(many_frames, "more_than_65536_frames")
parameterize_test(largest_size, "largest_size_first")
parameterize_test(late_end, "last_sample_late")
parameterize_test(starved, "long_pauses")
parameterize_test(resets, "short_resets")
parameterize_test(restarts, "packet_right_after_reset")
