# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""pkt_tracker against model_1_0, bit for bit"""
import numpy as np
from cocotb.task import bridge
from cocotb.triggers import ClockCycles, FallingEdge
from cocotbext.axi import AxiLiteBus, AxiLiteMaster
from vcst.utils import set_top_level

from dsp_coproc_python.blocks_1_0 import TURN
from dsp_coproc_python.coco_block_bench_1_0 import (ERROR, NO_SAMPLE, SATURATED, BlockBench, StreamPacket, header_with,
                                                    random_bad_gain, random_samples)
from dsp_coproc_python.coco_hardware_1_0 import SimHardware
from dsp_coproc_python.coco_helpers_1_0 import parameterize_test
from dsp_coproc_python.model_1_0 import Stream, tracker
from dsp_coproc_python.packet_1_0 import Gain
from dsp_coproc_python.registers import pkt_tracker_regs_1_0 as regs
from dsp_coproc_python.tb_pkt_tracker_1_0 import BLOCK_ID
from dsp_coproc_python.tracker_1_0 import (BOC_1_1, BOC_6_1, CBOC_MINUS, CBOC_PLUS, FEWEST_CHIPS, L1C_PATTERN, NO_SUBCARRIER, ONE_CHIP,
                                           STANDARD_SHAPES, TMBOC, CodeMemory, Correlator, Pattern, Shape, Tracker,
                                           TrackerChannel, read_records, tracker_hop)

set_top_level("pkt_tracker_cocotb_1_0", "entity", "dsp_coproc")

# Chips a second, chips of the code, and shapes: GPS C/A, GLONASS, BeiDou B1I, Galileo E1, GPS L1C and BeiDou B1C
SYSTEMS = {"C/A": (1.023e6, 1023, (NO_SUBCARRIER,)), "L1OF": (0.511e6, 511, (NO_SUBCARRIER,)), "B1I": (2.046e6, 2046, (NO_SUBCARRIER,)),
           "E1": (1.023e6, 4092, (CBOC_PLUS, CBOC_MINUS)), "L1C": (1.023e6, 10230, (BOC_1_1, TMBOC)),
           "B1C": (1.023e6, 10230, (BOC_1_1, BOC_6_1))}


class Bench(BlockBench):
    def __init__(self, dut):
        super().__init__(dut, ("s1_axis",), ("m1_axis",))

    async def start(self, *pauses, words=None) -> "Bench":
        """words: how many of the memory get codes, random ones"""
        dut = self.dut
        for signal in ("awvalid", "wvalid", "bready", "arvalid", "rready"):
            getattr(dut, f"s_axil_{signal}").value = 0
        await super().start(*pauses)
        registers = AxiLiteMaster(AxiLiteBus.from_prefix(dut, "s_axil"), dut.i_clk, dut.i_reset)
        self.memory = await bridge(CodeMemory)(SimHardware(dut, None, registers), window=0)
        assert self.memory.channels == int(dut.g_channels.value)
        assert self.memory.size == 1 << int(dut.g_code_words_log2.value)
        self.codes = np.zeros(self.memory.size, np.uint64)
        await self.load(0, words or self.memory.size)
        return self

    async def load(self, start, count) -> None:
        self.codes[start:start + count] = [self.rng.getrandbits(64) for _ in range(count)]
        await bridge(self.memory.load)(start, self.codes[start:start + count])

    def random_channel(self, pattern: Pattern, count: int) -> TrackerChannel:
        """Anything the block can do, with steps of the code from much slower than any signal to almost a chip a sample"""
        rng = self.rng
        while True:
            length = pattern.length * rng.randint(1, 16383 // pattern.length) if rng.random() < 0.6 else \
                rng.choice((511, 1023, 2046, 4092, 10230, 48, 64, 112, 128, 16383))
            # Some start at the ends of a chip, of a word and of the code
            chip = rng.choice((0, 1, 2, length - 1, length - 2, rng.randrange(length), min(length - 1, 64 * rng.randint(0, 200) + rng.randint(0, 63))))
            channel = TrackerChannel(
                rng.choice((0, 1, rng.getrandbits(48), rng.getrandbits(36), TURN - rng.getrandbits(36))), rng.getrandbits(48),
                chip * ONE_CHIP + rng.choice((0, ONE_CHIP - 1, rng.randrange(ONE_CHIP))),
                rng.choice((ONE_CHIP - 1, ONE_CHIP // 2, rng.randrange(ONE_CHIP // 50, ONE_CHIP), rng.randrange(ONE_CHIP // 50, ONE_CHIP // 4))),
                length, rng.choice((1, 2, max(1, length - chip), rng.randint(1, max(2, count)))),
                rng.choice((FEWEST_CHIPS, FEWEST_CHIPS + 1, max(FEWEST_CHIPS, length), rng.randint(FEWEST_CHIPS, 2000))),
                *(rng.randrange(self.memory.size - (length + 63) // 64 + 1) for _ in "ab"),
                tuple(Correlator(rng.choice((0, -1024, 1023, rng.randint(-1024, 1023))), rng.getrandbits(1), rng.randrange(8))
                      for _ in range(rng.choice((8, 8, 8, rng.randint(0, 8))))),
                rng.choice((0, rng.getrandbits(20), TURN - rng.getrandbits(20))))
            try:
                channel.check(pattern)
            except ValueError:
                continue
            return channel

    def random_tracker(self, count: int) -> Tracker:
        rng = self.rng
        pattern = L1C_PATTERN
        if rng.random() < 0.6:
            length = rng.choice((1, 2, 3, 33, rng.randint(1, 33)))
            pattern = Pattern(length, tuple(chip for chip in range(length) if rng.random() < 0.4))
        shapes = STANDARD_SHAPES if rng.random() < 0.4 else ()
        shapes += tuple(Shape(*(rng.choice((-1024, 1023, rng.randint(-1024, 1023))) for _ in range(4)), rng.random() < 0.5)
                        for _ in range(8 - len(shapes)))
        channels = [self.random_channel(pattern, count) if rng.random() < 0.75 else None for _ in range(self.memory.channels)]
        if not any(channels):
            channels[rng.randrange(len(channels))] = self.random_channel(pattern, count)
        return Tracker(tuple(channels), rng.choice((0, 16, rng.randint(0, 16), Tracker.shift_for(count))), shapes, pattern)

    def signal_tracker(self, name: str, rate: float, record_chips=None) -> Tracker:
        """As a receiver sets it: a satellite of one system in every channel"""
        rng = self.rng
        chips, length, shapes = SYSTEMS[name]
        channels = []
        for _ in range(self.memory.channels):
            doppler = rng.uniform(-6000, 6000)
            correlators = [Correlator(late, code, shapes[code % len(shapes)]) for code in (0, 1) for late in (0, -64, 64, 512)]
            words = (length + 63) // 64
            channels.append(TrackerChannel.tuned(
                doppler, rng.random(), chips * (1 + doppler / 1575.42e6), rng.uniform(0, length - 1), rate, length=length,
                base_a=rng.randrange(self.memory.size - words + 1), base_b=rng.randrange(self.memory.size - words + 1),
                correlators=tuple(correlators), record_chips=record_chips, carrier_rate=rng.uniform(-10, 10)))
        return Tracker(tuple(channels), 8, pattern=L1C_PATTERN if name == "L1C" else Pattern())

    def packet(self, settings: Tracker, count: int, gain=None, flags=0, samples=None) -> tuple:
        """(the packet to send, what the model makes of it)"""
        gain = gain or Gain(in_shift=self.rng.randint(0, 3))
        header = header_with(self.rng, BLOCK_ID, tracker_hop(settings, gain, channels=self.memory.channels).settings)
        packet = StreamPacket(header, samples or random_samples(self.rng, count), flags)
        return packet, tracker(packet.samples, settings, self.codes, gain)

    async def reset(self, clocks) -> None:
        """A reset of so many clocks. What the models of the streams still have is thrown away."""
        self.dut.i_reset.value = 1
        await ClockCycles(self.dut.i_clk, clocks)
        self.dut.i_reset.value = 0
        await ClockCycles(self.dut.i_clk, 2)
        for model in (*self.sources, *self.sinks):
            model.clear()

    async def expect_records(self, packet: StreamPacket, wanted: Stream, name="") -> None:
        """The next packet. The records of a satellite are in order, those of different ones may be mixed in any way"""
        frame = await self.sinks[0].recv()
        start = len(packet.header)
        words = np.array([int(word) for word in frame.tdata], np.uint64)
        assert words[:start].tolist() == packet.header, f"{name}: the header has changed"
        got, want = (read_records(data, self.memory.channels) for data in (words[start:].tobytes(), wanted.to_sc32()))
        saturated = wanted.saturated
        for channel, (own, right) in enumerate(zip(got, want)):
            assert own["end"].tolist() == right["end"].tolist(), f"{name}: channel {channel} has records at other places"
            for number, (a, b) in enumerate(zip(own, right)):
                assert a.tobytes() == b.tobytes(), f"{name}: record {number} of channel {channel} is\n{a}, not\n{b}"
            saturated = saturated or own["flags"].any()
        user = [frame.tuser] * len(words) if isinstance(frame.tuser, int) else list(frame.tuser)
        assert user[:-1] == [NO_SAMPLE] * (len(words) - 1)
        assert user[-1] == NO_SAMPLE | packet.flags | SATURATED * bool(saturated), f"{name}: flags {user[-1]}"


async def random_packets(dut, source_pause, sink_pause):
    """Good packets one behind the other, and all that can be wrong with them, in any order"""
    bench = await Bench(dut).start(source_pause, sink_pause)
    rng = bench.rng
    expected = []
    for _ in range(40):
        kind = rng.choice(["good"] * 8 + ["no satellite", "one too many", "shift", "bad gain", "no settings", "few settings", "empty"])
        count = 0 if kind == "empty" else rng.choice((1, 2, 3, 50, rng.randint(4, 300), rng.randint(300, 3000), rng.randint(300, 3000)))
        settings = bench.random_tracker(count)
        packet, wanted = bench.packet(settings, max(count, 1), flags=sum(flag for flag in (SATURATED, ERROR) if rng.random() < 0.1))
        if kind == "empty":
            packet.samples = Stream(*(np.zeros(0, np.int64),) * 2)
            wanted = StreamPacket(packet.header, packet.samples, packet.flags | ERROR)
        elif kind != "good":
            words = list(tracker_hop(settings, channels=bench.memory.channels).settings)
            if kind == "no satellite":
                words[1] &= ~0xFF
            elif kind == "one too many":
                words[1] |= 1 << rng.randint(bench.memory.channels, 7)
            elif kind == "shift":
                words[1] = words[1] & ~0x1F00 | rng.randint(17, 31) << 8
            elif kind == "bad gain":
                words[0] = random_bad_gain(rng).to_word()
            elif kind == "few settings":
                words = words[:rng.choice((1, 10, len(words) - 1))]
            packet = StreamPacket(header_with(rng, BLOCK_ID, None if kind == "no settings" else tuple(words)), packet.samples, packet.flags)
            wanted = StreamPacket.failed(packet.header, detections=True)
        bench.send(packet)
        expected.append((kind, packet, wanted))
    for number, (kind, packet, wanted) in enumerate(expected):
        name = f"packet {number}, {kind}"
        if kind == "good":
            await bench.expect_records(packet, wanted, name)
        else:
            await bench.expect(wanted, name=name)
    await bench.nothing_more()


async def signals(dut):
    """The settings of a receiver for each system, in packets that follow each other as closely as possible"""
    bench = await Bench(dut).start()
    expected = []
    for name in SYSTEMS:
        for _ in range(2):
            expected.append((name, *bench.packet(bench.signal_tracker(name, 5.12e6, record_chips=FEWEST_CHIPS * 2), 3000)))
            bench.send(expected[-1][1])
    for name, packet, wanted in expected:
        await bench.expect_records(packet, wanted, name)
    await bench.nothing_more()


async def full_rate(dut):
    """With the settings of a receiver a sample goes in with each clock, from the first one to the last"""
    bench = await Bench(dut).start()
    packet, wanted = bench.packet(bench.signal_tracker("B1I", 5.12e6), 6000)
    bench.send(packet)
    taken = waited = 0
    while taken < 6000:
        await FallingEdge(dut.i_clk)
        if dut.dut.valid.value == 1:
            taken += 1
        elif taken:
            waited += 1
    assert waited == 0, f"{waited} clocks without a sample"
    await bench.expect_records(packet, wanted)


async def stop_the_output(dut):
    """The output stops for long while records end. The samples wait, and nothing is lost"""
    bench = await Bench(dut).start(words=256)
    bench.sinks[0].clear_pause_generator()  # else it ends the pause in the next clock
    for clocks in (300, 420, 500, 777, 1000):
        settings = bench.random_tracker(2500)
        for channel in filter(None, settings.channels):
            channel.record_chips, channel.code_step = FEWEST_CHIPS, bench.rng.choice((ONE_CHIP - 1, ONE_CHIP * 9 // 10))
            channel.first_chips = bench.rng.randint(1, 200)
        packet, wanted = bench.packet(settings, 2500)
        bench.send(packet)
        await ClockCycles(dut.i_clk, clocks)
        bench.sinks[0].pause = True
        await ClockCycles(dut.i_clk, 1500)
        assert dut.s1_axis_tvalid.value == 1 and dut.s1_axis_tready.value == 0, "the samples do not wait"
        bench.sinks[0].pause = False
        await bench.expect_records(packet, wanted, f"stopped after {clocks} clocks")


async def reset_in_a_packet(dut):
    """Nothing of a packet that a reset cut off is left in the next one, and the codes stay"""
    bench = await Bench(dut).start(words=300)
    for number in range(10):
        bench.send(bench.packet(bench.random_tracker(1500), 1500)[0])
        await ClockCycles(dut.i_clk, bench.rng.randint(20, 1800))
        await bench.reset(bench.rng.randint(1, 3))
        count = bench.rng.randint(1, 600)
        packet, wanted = bench.packet(bench.random_tracker(count), count)
        bench.send(packet)
        await bench.expect_records(packet, wanted, f"after reset {number}")


async def reset_at_every_clock(dut):
    """A reset of one clock, at each clock on the way of a short packet, or at each fourth one with 4 satellites. The next packet comes
    right after it, and nothing of the other one gets into it."""
    bench = await Bench(dut).start(words=300)
    clocks, resets, through = bench.rng.randint(1, bench.memory.channels), 0, False
    while not through:
        settings = [bench.random_tracker(40) for _ in range(2)]
        for channel in filter(None, settings[0].channels):
            channel.first_chips = bench.rng.randint(1, 12)  # with a record in the middle
        bench.send(bench.packet(settings[0], 40)[0])
        await ClockCycles(dut.i_clk, clocks)
        through = not bench.sinks[0].empty()
        await bench.reset(1)
        packet, wanted = bench.packet(settings[1], 20)
        bench.send(packet)
        await bench.expect_records(packet, wanted, f"reset after {clocks} clocks")
        clocks += bench.memory.channels
        resets += 1
    await bench.nothing_more()
    dut._log.info(f"{resets} resets")


async def writes(dut):
    """Writes outside of the memory are refused and counted, and change nothing"""
    bench = await Bench(dut).start()
    memory = bench.memory
    assert await bridge(lambda: memory.refused)() == 0
    for address in (memory.size, 1 << 20, (1 << 24) - 1):
        for register, value in ((regs.ADDR_ADDRESS, address), (regs.ADDR_DATA_LOW, 1), (regs.ADDR_DATA_HIGH, 1)):
            await bridge(memory.write)(register, value)
    assert await bridge(lambda: memory.refused)() == 3
    assert await bridge(memory.read)(regs.ADDR_ADDRESS) == 0  # behind the last one it begins again
    await bench.load(memory.size - 3, 3)
    assert await bridge(lambda: memory.refused)() == 3
    for _ in range(5):
        settings = bench.random_tracker(2000)
        packet, wanted = bench.packet(settings, 2000)
        bench.send(packet)
        await bench.expect_records(packet, wanted)


parameterize_test(random_packets, "no_stalls", 0, 0)
parameterize_test(random_packets, "slow_source", 0.5, 0.1)
parameterize_test(random_packets, "slow_sink", 0.1, 0.8)
parameterize_test(signals, "systems")
parameterize_test(full_rate, "one_sample_per_clock")
parameterize_test(stop_the_output, "output_stops")
parameterize_test(reset_in_a_packet, "reset")
parameterize_test(reset_at_every_clock, "resets_of_one_clock")
parameterize_test(writes, "registers")
