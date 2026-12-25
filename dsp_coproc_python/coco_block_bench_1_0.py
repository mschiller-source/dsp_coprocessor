# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""What the testbenches of single processing blocks share: packets on streams, and random ones of them"""
import random
from dataclasses import dataclass

import cocotb
import numpy as np
from cocotb.triggers import FallingEdge, Timer
from cocotb.utils import get_sim_time
from cocotbext.axi import AxiStreamBus, AxiStreamFrame, AxiStreamSink, AxiStreamSource

from dsp_coproc_python.coco_helpers_1_0 import CLOCK_NS, random_header, random_pauses, start_clock_and_reset
from dsp_coproc_python.model_1_0 import Stream
from dsp_coproc_python.packet_1_0 import Gain

NO_SAMPLE, SATURATED, ERROR = 1, 2, 4  # TUSER


@dataclass
class StreamPacket:
    """A packet between blocks. flags is TUSER of the last word, in addition to NO_SAMPLE."""
    header: list    # words
    samples: Stream
    flags: int = 0
    detections: bool = False  # the words behind the header are not samples

    def frame(self) -> AxiStreamFrame:
        words = self.header + pack(self.samples)
        user = [NO_SAMPLE] * len(self.header) + [NO_SAMPLE * self.detections] * len(self.samples)
        user[-1] |= self.flags
        return AxiStreamFrame(words, tuser=user)

    @classmethod
    def failed(cls, header: list, detections=False) -> "StreamPacket":
        """What a block makes of a packet it cannot process"""
        return cls(header, Stream(np.zeros(1, np.int64), np.zeros(1, np.int64)), ERROR, detections)


def pack(stream: Stream) -> list:
    return [int(i) & 0xFFFFFFFF | (int(q) & 0xFFFFFFFF) << 32 for i, q in zip(stream.i, stream.q)]


def random_samples(rng: random.Random, count: int) -> Stream:
    """Of any size, with some at the ends of the range"""
    size = rng.choice((1, 1, 2, 4, 1 << 10))
    limit = 1 << 31
    choices = (-limit, limit - 1, -limit // size, 0)

    def part():
        return np.array([rng.choice(choices) if rng.random() < 0.05 else rng.randrange(-limit, limit) // size
                         for _ in range(count)], dtype=np.int64)
    return Stream(part(), part())


def random_gain(rng: random.Random) -> Gain:
    """Often one that does not saturate"""
    if rng.random() < 0.2:
        return Gain(*(rng.randint(-16, 15) for _ in range(3)), out_gain=rng.randint(-1 << 17, (1 << 17) - 1))
    return Gain(rng.randint(0, 3), rng.randint(0, 2), rng.randint(-1, 4), out_gain=rng.randint(-1 << 16, 1 << 16))


def random_bad_gain(rng: random.Random) -> Gain:
    gain = random_gain(rng)
    setattr(gain, rng.choice(("in_shift", "in_shift_2", "out_shift")), rng.choice((-128, -17, 16, 127)))
    return gain


def header_with(rng: random.Random, block_id: int, settings) -> list:
    """The words of a random header. settings None: the block is not on the route"""
    while True:
        header = random_header(rng, max_settings=3)
        if block_id not in [hop.block_id for hop in header.hops]:
            break
    if settings is not None:
        hop = rng.choice(header.hops)
        hop.block_id = block_id
        hop.settings = settings
    return header.to_words()


class BlockBench:
    """Sends packets to the inputs of a block and compares all that comes out"""

    def __init__(self, dut, inputs, outputs):
        self.dut = dut
        self.rng = random.Random(cocotb.RANDOM_SEED)
        self.inputs = inputs
        self.outputs = outputs

    async def start(self, source_pause=0.0, sink_pause=0.0) -> "BlockBench":
        dut = self.dut
        for prefix in self.inputs:
            for signal in ("tdata", "tuser", "tlast", "tvalid"):
                getattr(dut, f"{prefix}_{signal}").value = 0
        for prefix in self.outputs:
            getattr(dut, f"{prefix}_tready").value = 0
        await start_clock_and_reset(dut)

        def model(kind, prefix):
            return kind(AxiStreamBus.from_prefix(dut, prefix), dut.i_clk, dut.i_reset, byte_lanes=1)
        self.sources = [model(AxiStreamSource, prefix) for prefix in self.inputs]
        self.sinks = [model(AxiStreamSink, prefix) for prefix in self.outputs]
        self.pause(source_pause, sink_pause)
        return self

    def pause(self, source_pause, sink_pause) -> None:
        for source in self.sources:
            source.set_pause_generator(random_pauses(source_pause, self.rng))
        for sink in self.sinks:
            sink.set_pause_generator(random_pauses(sink_pause, self.rng))

    def send(self, *packets) -> None:
        """One packet to each input"""
        for source, packet in zip(self.sources, packets, strict=True):
            source.send_nowait(packet.frame())

    async def expect(self, *packets, name="") -> None:
        """The next packet of each output"""
        for output, sink, packet in zip(self.outputs, self.sinks, packets, strict=True):
            frame = await sink.recv()
            wanted = packet.frame()
            data = [int(word) for word in frame.tdata]
            for at, (got, want) in enumerate(zip(data, wanted.tdata)):
                assert got == want, (f"{name} {output}: word {at - len(packet.header)} after the header of "
                                     f"{len(packet.samples)} is {got:#018x}, not {want:#018x}")
            assert len(data) == len(wanted.tdata), f"{name} {output}: {len(data)} words, not {len(wanted.tdata)}"
            # cocotbext-axi gives a single number if all words have the same
            user = [frame.tuser] * len(data) if isinstance(frame.tuser, int) else list(frame.tuser)
            assert user == wanted.tuser, f"{name} {output}: flags {user[-1]}, not {wanted.tuser[-1]}"

    async def expect_two_at_full_rate(self, *packets) -> None:
        """expect, for the only packet: a sample in every clock on both outputs, and the two never far apart"""
        times = {}
        while len(times) < 4:
            await FallingEdge(self.dut.i_clk)
            for output in self.outputs:
                valid, user, last = (getattr(self.dut, f"{output}_{name}").value for name in ("tvalid", "tuser", "tlast"))
                if valid == 1 and user == 0:
                    times.setdefault((output, "first"), get_sim_time("ns"))
                    if last == 1:
                        times[output, "last"] = get_sim_time("ns")
        for output, packet in zip(self.outputs, packets, strict=True):
            assert round((times[output, "last"] - times[output, "first"]) / CLOCK_NS) == len(packet.samples) - 1
        first, second = (times[output, "first"] for output in self.outputs)
        assert 0 <= second - first <= 20 * CLOCK_NS
        await self.expect(*packets)

    async def expect_with_stops(self, packet, *results) -> None:
        """An output stops for long, from the start or behind its first samples. The other one waits, and nothing is lost."""
        for sink in self.sinks:
            sink.clear_pause_generator()
        for output, sink in zip(self.outputs, self.sinks):
            valid, user = (getattr(self.dut, f"{output}_{name}") for name in ("tvalid", "tuser"))
            for samples in (0, 1, 30, 60, 100, 150):  # when it stops the block has as many results on their way as it can
                self.send(packet)
                for number in range(samples):
                    await FallingEdge(self.dut.i_clk)
                    while number == 0 and not (valid.value == 1 and user.value == 0):
                        await FallingEdge(self.dut.i_clk)
                sink.pause = True
                for _ in range(600):
                    await FallingEdge(self.dut.i_clk)
                sink.pause = False
                await self.expect(*results, name=f"stopped behind {samples} samples")

    async def nothing_more(self) -> None:
        await Timer(1, unit="us")
        assert all(sink.empty() and sink.idle() for sink in self.sinks), "there is more than expected"
