# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""pkt_coeff_memory, and with it pkt_shell for a block with two outputs, against model_1_0"""
import numpy as np
from cocotb.task import bridge
from cocotb.triggers import FallingEdge
from cocotb.utils import get_sim_time
from cocotbext.axi import AxiLiteBus, AxiLiteMaster
from vcst.utils import set_top_level

from dsp_coproc_python.blocks_1_0 import CoeffMemory, coeff_memory_hop
from dsp_coproc_python.coco_block_bench_1_0 import (ERROR, SATURATED, BlockBench, StreamPacket, header_with,
                                                    random_bad_gain, random_gain, random_samples)
from dsp_coproc_python.coco_hardware_1_0 import SimHardware
from dsp_coproc_python.coco_helpers_1_0 import CLOCK_NS, parameterize_test
from dsp_coproc_python.model_1_0 import Stream, coeff_memory, quantize
from dsp_coproc_python.packet_1_0 import Gain
from dsp_coproc_python.registers import pkt_coeff_memory_regs_1_0 as regs
from dsp_coproc_python.tb_pkt_coeff_memory_1_0 import BLOCK_ID

set_top_level("pkt_coeff_memory_cocotb_1_0", "entity", "dsp_coproc")


class Bench(BlockBench):
    def __init__(self, dut):
        super().__init__(dut, ("s1_axis",), ("m1_axis", "m2_axis"))

    async def start(self, *pauses) -> "Bench":
        dut = self.dut
        for signal in ("awvalid", "wvalid", "bready", "arvalid", "rready"):
            getattr(dut, f"s_axil_{signal}").value = 0
        await super().start(*pauses)
        registers = AxiLiteMaster(AxiLiteBus.from_prefix(dut, "s_axil"), dut.i_clk, dut.i_reset)
        self.memory = await bridge(CoeffMemory)(SimHardware(dut, None, registers), window=0)
        assert self.memory.num_sets == int(dut.g_num_sets.value)
        assert self.memory.set_size == 1 << int(dut.g_set_size_log2.value)
        self.sets = [None] * self.memory.num_sets
        return self

    def random_coefficients(self, count) -> tuple:
        limit = 1 << 17
        return tuple(np.array([self.rng.choice((-limit, limit - 1, self.rng.randrange(-limit, limit)))
                               for _ in range(count)]) for _ in "iq")

    async def load(self, number) -> None:
        self.sets[number] = self.random_coefficients(self.memory.set_size)
        await bridge(self.memory.load)(number, *self.sets[number])

    def packet(self, number, block_length, gain, count, flags=0) -> tuple:
        """(the packet to send, what comes out of the second output)"""
        header = header_with(self.rng, BLOCK_ID, coeff_memory_hop(number, block_length, gain).settings)
        packet = StreamPacket(header, random_samples(self.rng, count), flags)
        if not count:
            packet.flags |= ERROR
            return StreamPacket(header, packet.samples, flags), packet
        result = coeff_memory(packet.samples, self.sets[number], block_length, gain)
        return packet, StreamPacket(header, result, flags | (SATURATED if result.saturated else 0))


async def random_packets(dut, source_pause, sink_pause):
    """Good packets, and all that can be wrong with them, in any order"""
    bench = await Bench(dut).start(source_pause, sink_pause)
    rng = bench.rng
    memory = bench.memory
    for number in range(memory.num_sets):
        await bench.load(number)
    expected = []
    for _ in range(60):
        kind = rng.choice(["good"] * 8 + ["set", "zero length", "long length", "bad gain", "no settings", "empty"])
        good = (rng.randrange(memory.num_sets), rng.choice((1, 2, 3, memory.set_size, rng.randint(1, memory.set_size))),
                random_gain(rng), 0 if kind == "empty" else rng.choice((1, 2, 3, rng.randint(4, 300))))
        packet, result = bench.packet(*good, sum(flag for flag in (SATURATED, ERROR) if rng.random() < 0.1))
        wanted = StreamPacket(packet.header, packet.samples, result.flags if kind == "empty" else packet.flags), result
        if kind not in ("good", "empty"):
            number, block_length, gain, _ = good
            settings = {
                "set": lambda: coeff_memory_hop(rng.choice((memory.num_sets, 256, 0xFFFF)), block_length, gain).settings,
                "zero length": lambda: coeff_memory_hop(number, 0, gain).settings,
                "long length": lambda: coeff_memory_hop(number, memory.set_size + 1, gain).settings,
                "bad gain": lambda: coeff_memory_hop(number, block_length, random_bad_gain(rng)).settings,
                "no settings": lambda: None}[kind]()
            packet = StreamPacket(header_with(rng, BLOCK_ID, settings), packet.samples, packet.flags)
            wanted = (StreamPacket.failed(packet.header),) * 2
        bench.send(packet)
        expected.append((kind, wanted))
    for number, (kind, wanted) in enumerate(expected):
        await bench.expect(*wanted, name=f"packet {number}, {kind}")
    await bench.nothing_more()


async def known_numbers(dut):
    """With a gain of 1 a coefficient is at the top of the 32 bits of the stream"""
    bench = await Bench(dut).start()
    values = np.exp(2j * np.pi * np.arange(8) / 8)
    await bridge(bench.memory.load)(0, *quantize(values))
    header = header_with(bench.rng, BLOCK_ID, coeff_memory_hop(0, 8).settings)
    packet = StreamPacket(header, random_samples(bench.rng, 20))
    bench.send(packet)
    full, some = (1 << 31) - (1 << 14), round(2 ** 0.5 / 2 * (1 << 17)) << 14
    i = [full, some, 0, -some, -1 << 31, -some, 0, some]
    q = i[-2:] + i[:-2]
    await bench.expect(packet, StreamPacket(header, Stream(np.array((i * 3)[:20]), np.array((q * 3)[:20]))))


async def full_rate(dut):
    """One sample in every clock on both outputs, and the two are never far apart"""
    bench = await Bench(dut).start()
    await bench.load(0)
    count = 1500
    packet, result = bench.packet(0, bench.memory.set_size, Gain(), count)
    bench.send(packet)
    times = {}
    while len(times) < 4:
        await FallingEdge(dut.i_clk)
        for output in ("m1_axis", "m2_axis"):
            if getattr(dut, f"{output}_tvalid").value == 1 and getattr(dut, f"{output}_tuser").value == 0:
                times.setdefault((output, "first"), get_sim_time("ns"))
                if getattr(dut, f"{output}_tlast").value == 1:
                    times[output, "last"] = get_sim_time("ns")
    for output in ("m1_axis", "m2_axis"):
        assert round((times[output, "last"] - times[output, "first"]) / CLOCK_NS) == count - 1
    assert 0 <= times["m2_axis", "first"] - times["m1_axis", "first"] <= 20 * CLOCK_NS
    await bench.expect(packet, result)


async def one_output_waits(dut):
    """Either output can stop for long. The other one then waits too, and nothing is lost."""
    bench = await Bench(dut).start()
    await bench.load(0)
    packet, result = bench.packet(0, 7, Gain(), 400)
    for sink in bench.sinks:
        sink.pause = True
        sink.clear_pause_generator()
        bench.send(packet)
        for _ in range(600):
            await FallingEdge(dut.i_clk)
        sink.pause = False
        await bench.expect(packet, result)


async def write_while_used(dut):
    """A set that a packet is using cannot be changed, another one can"""
    bench = await Bench(dut).start()
    memory = bench.memory
    for number in range(memory.num_sets):
        await bench.load(number)
    used = memory.num_sets - 1
    old = bench.sets[used]

    def load_used(start, count) -> None:
        """This is refused, and the driver says so"""
        try:
            memory.load(used, *(part[:count] for part in bench.random_coefficients(count)), start=start)
        except RuntimeError as exc:
            assert str(exc).startswith(f"{count} coefficients")
        else:
            raise AssertionError("a set was changed while it was in use")

    assert await bridge(lambda: memory.active_set)() is None
    long_packet, long_result = bench.packet(used, memory.set_size, Gain(), 3000)
    bench.pause(0.5, 0)
    bench.send(long_packet)
    while await bridge(lambda: memory.active_set)() != used:
        pass
    await bridge(load_used)(3, 5)
    if used:
        await bench.load(0)
    assert await bridge(lambda: memory.active_set)() == used
    await bench.expect(long_packet, long_result)
    assert await bridge(lambda: memory.active_set)() is None

    # Outside of the memory: also refused, and nothing changes
    refused = await bridge(lambda: memory.refused)()
    for address in (memory.num_sets * memory.set_size, 1 << 20, (1 << 24) - 1):
        for register, value in ((regs.ADDR_ADDRESS, address), (regs.ADDR_DATA_I, 1), (regs.ADDR_DATA_Q, 1)):
            await bridge(memory.write)(register, value)
    assert await bridge(lambda: memory.refused)() == refused + 3

    assert bench.sets[used] is old
    for number in range(memory.num_sets):
        packet, result = bench.packet(number, memory.set_size, Gain(), memory.set_size)
        bench.send(packet)
        await bench.expect(packet, result, name=f"set {number}")

    # A few in the middle of a set, now that it is free
    new = bench.random_coefficients(5)
    await bridge(memory.load)(used, *new, start=3)
    bench.sets[used] = tuple(np.concatenate([a[:3], b, a[8:]]) for a, b in zip(old, new))
    packet, result = bench.packet(used, memory.set_size, Gain(), memory.set_size)
    bench.send(packet)
    await bench.expect(packet, result)


parameterize_test(random_packets, "no_stalls", 0, 0)
parameterize_test(random_packets, "slow_source", 0.5, 0.1)
parameterize_test(random_packets, "slow_sinks", 0.1, 0.6)
parameterize_test(known_numbers, "numbers")
parameterize_test(full_rate, "one_sample_per_clock")
parameterize_test(one_output_waits, "one_output_stops")
parameterize_test(write_while_used, "writes")
