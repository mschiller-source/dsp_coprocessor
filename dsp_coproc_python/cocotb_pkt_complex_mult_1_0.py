# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""pkt_complex_mult, and with it pkt_shell for a block with two inputs, against model_1_0"""
import numpy as np
from cocotb.triggers import FallingEdge
from cocotb.utils import get_sim_time
from vcst.utils import set_top_level

from dsp_coproc_python.coco_block_bench_1_0 import (ERROR, SATURATED, BlockBench, StreamPacket, header_with,
                                                    random_bad_gain, random_gain, random_samples)
from dsp_coproc_python.coco_helpers_1_0 import CLOCK_NS, parameterize_test
from dsp_coproc_python.model_1_0 import Stream, complex_mult
from dsp_coproc_python.packet_1_0 import Gain
from dsp_coproc_python.tb_pkt_complex_mult_1_0 import BLOCK_ID

set_top_level("pkt_complex_mult_cocotb_1_0", "entity", "dsp_coproc")

NOTHING = Stream(np.zeros(0, np.int64), np.zeros(0, np.int64))


async def make_bench(dut, *pauses) -> BlockBench:
    return await BlockBench(dut, ("s1_axis", "s2_axis"), ("m1_axis",)).start(*pauses)


def product(first: StreamPacket, second: StreamPacket, gain: Gain) -> StreamPacket:
    """What the block makes of two packets, if the settings are good"""
    if not len(first.samples):
        return StreamPacket(first.header, NOTHING, first.flags | ERROR)
    if not len(second.samples):
        return StreamPacket.failed(first.header)
    result = complex_mult(first.samples, second.samples, gain)
    # The flags of a packet are on its last word, which is not used if it is longer than the other one
    flags = sum(flag for flag in (SATURATED, ERROR)
                if any(p.flags & flag and len(p.samples) == len(result) for p in (first, second)))
    if len(first.samples) != len(second.samples):
        flags |= ERROR
    if result.saturated:
        flags |= SATURATED
    return StreamPacket(first.header, result, flags)


async def random_packets(dut, source_pause, sink_pause):
    """Good packets, and all that can be wrong with them, in any order"""
    bench = await make_bench(dut, source_pause, sink_pause)
    rng = bench.rng
    expected = []
    kinds = ["good"] * 8 + ["lengths", "bad gain", "no settings", "wrong settings", "first empty", "second empty"]
    for _ in range(70):
        kind = rng.choice(kinds)
        gain = random_bad_gain(rng) if kind == "bad gain" else random_gain(rng)
        settings = {"no settings": None, "wrong settings": (gain.to_word(), 0)}.get(kind, (gain.to_word(),))
        count = rng.choice((1, 2, 3, rng.randint(4, 30), rng.randint(31, 200)))
        counts = [count, count]
        if kind == "lengths":
            counts[rng.randrange(2)] += rng.randint(1, 100)
        elif kind in ("first empty", "second empty"):
            counts[kind == "second empty"] = 0
        first, second = (StreamPacket(header, random_samples(rng, samples),
                                      sum(flag for flag in (SATURATED, ERROR) if rng.random() < 0.1))
                         for header, samples in ((header_with(rng, BLOCK_ID, settings), counts[0]),
                                                 (header_with(rng, BLOCK_ID, None), counts[1])))
        bench.send(first, second)
        if kind in ("bad gain", "no settings", "wrong settings"):
            expected.append((kind, StreamPacket.failed(first.header)))
        else:
            expected.append((kind, product(first, second, gain)))
    for number, (kind, packet) in enumerate(expected):
        await bench.expect(packet, name=f"packet {number}, {kind}")
    await bench.nothing_more()


async def known_numbers(dut):
    """Products that can be checked by hand: 1 is full scale, as for the samples in memory"""
    bench = await make_bench(dut)
    one = 1 << 31

    async def check(a, b, want, gain=Gain(), flags=0, tolerance=0):
        parts = [Stream(*(np.array([min(round(part * one), one - 1)]) for part in (z.real, z.imag))) for z in (a, b)]
        header = header_with(bench.rng, BLOCK_ID, (gain.to_word(),))
        bench.send(*(StreamPacket(header, part) for part in parts))
        frame = await bench.sinks[0].recv()
        word = int(frame.tdata[-1])
        got = complex(*((word >> low & 0xFFFFFFFF ^ one) - one for low in (0, 32))) / one
        assert abs(got - want) <= tolerance and frame.tuser[-1] == flags, f"{a} * {b} = {got}, flags {frame.tuser[-1]}"

    await check(0.5, 0.5, 0.25)
    await check(0.5j, 0.5j, -0.25)
    await check(0.5 + 0.25j, -0.5 + 0.125j, -0.28125 - 0.0625j)
    await check(-1, 0.75 - 0.5j, -0.75 + 0.5j)
    await check(-1, -1, 1, flags=SATURATED, tolerance=1 / one)              # the only one too large by itself
    await check(0.75 + 0.75j, 0.75 - 0.75j, 1, flags=SATURATED, tolerance=1 / one)
    await check(0.75 + 0.75j, 0.75 - 0.75j, 0.5625, Gain(out_shift=1))      # not lost inside of the block
    await check(0.125, 0.5, 0.25, Gain(in_shift=-2))
    await check(0.5, 0.125, 0.25, Gain(in_shift_2=-2))
    await check(0.5, 0.5, -0.375, Gain(out_gain=-3 << 15))
    await check(0.001, 0.5, 0.0005, tolerance=2 ** -26)


async def saturation_flag(dut):
    """One sample that saturates sets the flag, wherever in the block and in the packet it does"""
    bench = await make_bench(dut)
    least = 1 / (1 << 26)  # the last bit inside of the block
    small = 0.125 + 0.125j
    for name, a, b, gain in (("first I", 0.6, small, Gain(in_shift=-1)),
                             ("first Q", -0.6j, small, Gain(in_shift=-1)),
                             ("second I", small, 0.6, Gain(in_shift_2=-1)),
                             ("second Q", small, -0.6j, Gain(in_shift_2=-1)),
                             ("product I", -1 + (1 - least) * 1j, -1 - 1j, Gain(out_shift=1)),
                             ("product Q", -1 - 1j, -1 - 1j, Gain(out_shift=1)),
                             ("output I", 0.75, 0.75, Gain(out_shift=-1)),
                             ("output Q", 0.75, -0.75j, Gain(out_shift=-1)),
                             ("nothing", 0.75, 0.75, Gain())):
        for position in range(5):
            packets = []
            header = header_with(bench.rng, BLOCK_ID, (gain.to_word(),))
            for value in (a, b):
                samples = [small * 0.5] * 5
                samples[position] = value
                parts = (np.array([round(part * (1 << 31)) for part in (getattr(z, which) for z in samples)])
                         for which in ("real", "imag"))
                packets.append(StreamPacket(header, Stream(*parts)))
            expected = product(*packets, gain)
            assert expected.flags == (0 if name == "nothing" else SATURATED), name
            bench.send(*packets)
            await bench.expect(expected, name=f"{name}, sample {position}")


async def full_rate(dut):
    """One result in every clock"""
    bench = await make_bench(dut)
    gain = Gain(1, 1)
    count = 2000
    header = header_with(bench.rng, BLOCK_ID, (gain.to_word(),))
    first, second = (StreamPacket(header, random_samples(bench.rng, count)) for _ in range(2))
    bench.send(first, second)
    while not (dut.m1_axis_tvalid.value == 1 and dut.m1_axis_tuser.value == 0):
        await FallingEdge(dut.i_clk)
    start = get_sim_time("ns")
    while dut.m1_axis_tlast.value == 0:
        await FallingEdge(dut.i_clk)
    assert round((get_sim_time("ns") - start) / CLOCK_NS) == count - 1
    await bench.expect(product(first, second, gain))


async def long_stall(dut):
    """The output stops for a long time in a packet: nothing is lost"""
    bench = await make_bench(dut)
    gain = Gain(1, 1)
    header = header_with(bench.rng, BLOCK_ID, (gain.to_word(),))
    first, second = (StreamPacket(header, random_samples(bench.rng, 500)) for _ in range(2))
    for before in (0, 10, 60, 130):
        bench.pause(0, 1)
        bench.send(first, second)
        bench.pause(0, 0)
        for _ in range(before):
            await FallingEdge(dut.i_clk)
        bench.pause(0, 1)
        for _ in range(300):
            await FallingEdge(dut.i_clk)
        bench.pause(0, 0)
        await bench.expect(product(first, second, gain), name=f"stall after {before}")


parameterize_test(random_packets, "no_stalls", 0, 0)
parameterize_test(random_packets, "slow_sources", 0.5, 0.1)
parameterize_test(random_packets, "slow_sink", 0.1, 0.6)
parameterize_test(known_numbers, "numbers")
parameterize_test(saturation_flag, "saturation")
parameterize_test(full_rate, "one_sample_per_clock")
parameterize_test(long_stall, "long_stalls")
