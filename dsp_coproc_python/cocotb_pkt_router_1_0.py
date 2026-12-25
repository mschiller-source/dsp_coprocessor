# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""pkt_router: random routes against a model in Python, bad routes, cancelling, and fairness

The blocks around the router are those of ip/pkt_router/testbench/pkt_router_cocotb_1_0.vhd.
"""
import random
from dataclasses import dataclass

import cocotb
from cocotb.triggers import ClockCycles, FallingEdge, RisingEdge
from cocotbext.axi import AxiStreamBus, AxiStreamFrame, AxiStreamSink, AxiStreamSource
from vcst.utils import set_top_level

from dsp_coproc_python.coco_helpers_1_0 import parameterize_test, random_pauses, start_clock_and_reset
from dsp_coproc_python.coco_timing_1_0 import Timing, bit
from dsp_coproc_python.packet_1_0 import COMMON_WORDS, Destination, Hop, PacketHeader, connect_in_order

set_top_level("pkt_router_cocotb_1_0", "entity", "dsp_coproc")

MASK = (1 << 64) - 1
HEADER, SATURATED, ERROR = 1, 2, 4  # TUSER
OUTPUTS = (0, 1)                    # blocks that go to the testbench
ONE_TO_ONE = (2, 3, 4)
SPLIT = (5, 6)                      # 1 input, 2 outputs
JOIN = (7, 8)                       # 2 inputs, 1 output
DROP_HEADER, DROP_SHORT, DROP_UNKNOWN_BLOCK, DROP_ROUTE, DROP_CANCELLED = 1, 2, 3, 4, 5


@dataclass
class Packet:
    """A packet as it is on a stream"""
    data: list
    user: list

    @classmethod
    def make(cls, header: PacketHeader, samples: list) -> "Packet":
        words = header.to_words()
        return cls(words + samples, [HEADER] * len(words) + [0] * len(samples))

    @property
    def tag(self) -> int:
        return self.data[1] & 0xFFFFFFFF

    def frame(self) -> AxiStreamFrame:
        return AxiStreamFrame(list(self.data), tuser=list(self.user))


def model(header: PacketHeader, entering: dict) -> dict:
    """What leaves for the testbench: {output block: Packet}. entering is {Destination: Packet}."""
    streams = dict(entering)
    result = {}
    for index, hop in enumerate(header.hops):
        first = streams.pop(Destination(index, False))
        second = streams.pop(Destination(index, True)) if hop.block_id in JOIN else None
        if hop.block_id in OUTPUTS:
            result[hop.block_id] = first
            continue
        data = list(first.data)
        for at, user in enumerate(first.user):
            if not user & HEADER:
                data[at] = (data[at] + hop.block_id + (second.data[at] if second else 0)) & MASK
        if hop.first_output:
            streams[hop.first_output] = Packet(data, first.user)
        if hop.second_output:
            inverted = [word if user & HEADER else word ^ MASK for word, user in zip(data, first.user)]
            streams[hop.second_output] = Packet(inverted, first.user)
    assert not streams, "the route feeds an input that does not exist"
    return result


def random_route(rng: random.Random) -> tuple:
    """(hops, entries): any route the hardware can run, with one or two entries"""
    unused = {"one": list(ONE_TO_ONE), "split": list(SPLIT), "join": list(JOIN), "output": list(OUTPUTS)}
    for blocks in unused.values():
        rng.shuffle(blocks)
    hops = []
    entries = []

    def add(kind, *sources) -> int:
        """Adds a block after these sources: (hop, which output), or None for software"""
        hops.append(Hop(unused[kind].pop(), settings=tuple(rng.getrandbits(64) for _ in range(rng.randrange(3)))))
        for which, source in enumerate(sources):
            destination = Destination(len(hops) - 1, bool(which))
            if source is None:
                entries.append(destination)
            else:
                setattr(hops[source[0]], source[1], destination)
        return len(hops) - 1

    def chain(source):
        """Some blocks with one input and one output"""
        while unused["one"] and rng.random() < 0.4:
            source = (add("one", source), "first_output")
        return source

    if rng.random() < 0.3:
        ends = [(add("join", chain(None), chain(None)), "first_output")]
    else:
        ends = [None]
    while ends:
        source = ends.pop(rng.randrange(len(ends)))
        choices = [kind for kind in ("one", "split", "output") if unused[kind]]
        if source is not None:
            choices.append("nowhere")
        kind = rng.choice(choices)
        if kind == "nowhere":
            continue
        hop = add(kind, source)
        if kind == "one":
            ends.append((hop, "first_output"))
        elif kind == "split":
            if unused["join"] and rng.random() < 0.6:
                # Both outputs to the same block, as from the NCO to the multiplier, in either order
                outputs = [(hop, "first_output"), (hop, "second_output")]
                rng.shuffle(outputs)
                ends.append((add("join", *outputs), "first_output"))
            else:
                ends += [(hop, "first_output"), (hop, "second_output")]
    return hops, entries


class Bench:
    def __init__(self, dut):
        self.dut = dut
        self.rng = random.Random(cocotb.RANDOM_SEED)
        self.drops = []     # (stream of packets, reason)
        self.expected = {}  # (output, tag): Packet
        self.received = []  # (output, tag) in the order they came
        self.tag = self.rng.getrandbits(16) << 16

    async def start(self, source_pause=0.0, sink_pause=0.0) -> "Bench":
        dut = self.dut
        for prefix in ("s0", "s1", "s2"):
            for signal in ("tdata", "tuser", "tlast", "tvalid"):
                getattr(dut, f"{prefix}_axis_{signal}").value = 0
        dut.m0_axis_tready.value = 0
        dut.m1_axis_tready.value = 0
        dut.i_cancel.value = 0
        await start_clock_and_reset(dut)
        self.sources = [AxiStreamSource(AxiStreamBus.from_prefix(dut, f"s{k}_axis"), dut.i_clk, dut.i_reset,
                                        byte_lanes=1) for k in range(3)]
        self.sinks = [AxiStreamSink(AxiStreamBus.from_prefix(dut, f"m{k}_axis"), dut.i_clk, dut.i_reset,
                                    byte_lanes=1) for k in range(2)]
        for source in self.sources:
            source.set_pause_generator(random_pauses(source_pause, self.rng))
        for sink in self.sinks:
            sink.set_pause_generator(random_pauses(sink_pause, self.rng))
        cocotb.start_soon(self._watch_drops())
        for output in range(2):
            cocotb.start_soon(self._check_output(output))
        return self

    async def _watch_drops(self):
        while True:
            await FallingEdge(self.dut.i_clk)
            drops = self.dut.o_drop.value.to_unsigned()
            for stream in range(3):
                if drops >> stream & 1:
                    self.drops.append((stream, self.dut.o_drop_reason.value.to_unsigned() >> 3 * stream & 7))

    async def _check_output(self, output):
        while True:
            frame = await self.sinks[output].recv(compact=False)
            got = Packet(list(frame.tdata), list(frame.tuser))
            assert (output, got.tag) in self.expected, f"output {output}: a packet that should not be here"
            want = self.expected.pop((output, got.tag))
            assert got.data == want.data
            assert got.user == want.user
            self.received.append((output, got.tag))

    def packets(self, hops, entries, samples=None, **fields) -> list:
        """The packets for a route, one for each entry. Also expects what the model says comes out."""
        self.tag += 1
        samples = self.rng.choice((1, 2, self.rng.randint(3, 80))) if samples is None else samples
        entering = {}
        for entry in entries:
            header = PacketHeader(hops=hops, entry=entry, tag=self.tag, source_id=self.rng.getrandbits(16), **fields)
            entering[entry] = Packet.make(header, [self.rng.getrandbits(64) for _ in range(samples)])
        for output, packet in model(header, entering).items():
            self.expected[output, self.tag] = packet
        return [entering[entry] for entry in entries]

    def send(self, stream: int, packet: Packet) -> None:
        self.sources[stream].send_nowait(packet.frame())

    async def finish(self, clocks=100_000):
        """Waits until all that is expected came out, and nothing else does"""
        for _ in range(clocks):
            if not self.expected and all(source.idle() for source in self.sources):
                break
            await RisingEdge(self.dut.i_clk)
        assert not self.expected, f"did not come out: {list(self.expected)}"
        await ClockCycles(self.dut.i_clk, 200)
        assert self.dut.o_waiting.value == 0


async def random_routes(dut, source_pause, sink_pause, jobs=80):
    bench = await Bench(dut).start(source_pause, sink_pause)
    rng = bench.rng
    for _ in range(jobs):
        # Two packets that meet are on different streams, and all streams have them in the same order
        packets = bench.packets(*random_route(rng))
        for stream, packet in zip(rng.sample(range(3), len(packets)), packets):
            bench.send(stream, packet)
    await bench.finish()
    assert not bench.drops


def direct(*blocks) -> tuple:
    return connect_in_order([Hop(block) for block in blocks]), [Destination(0)]


async def separate_routes_run_together(dut):
    """A route that is stuck does not stop one that shares no block with it"""
    bench = await Bench(dut).start()
    bench.sinks[0].clear_pause_generator()
    bench.sinks[0].pause = True
    bench.send(0, *bench.packets(*direct(2, 0), samples=300))
    await ClockCycles(dut.i_clk, 200)
    packets = [bench.packets(*direct(3, 4, 1), samples=100)[0] for _ in range(5)]
    for packet in packets:
        bench.send(1, packet)
    await ClockCycles(dut.i_clk, 5 * (100 + 120))
    assert bench.received == [(1, packet.tag) for packet in packets]
    bench.sinks[0].pause = False
    await bench.finish()


async def opposite_orders(dut):
    """Packets that need the same blocks in opposite orders never block each other"""
    bench = await Bench(dut).start(0.1, 0.1)
    for _ in range(25):
        bench.send(0, *bench.packets(*direct(2, 3, 4, 0)))
        bench.send(1, *bench.packets(*direct(4, 3, 2, 1)))
        bench.send(2, *bench.packets(*direct(3, 2, 0)))
    await bench.finish()


async def no_starvation(dut):
    """A packet that needs two busy blocks gets its turn although others keep using them"""
    bench = await Bench(dut).start()
    for _ in range(40):
        bench.send(0, *bench.packets(*direct(2, 0), samples=40 + bench.rng.randrange(80)))
        bench.send(1, *bench.packets(*direct(3, 1), samples=40 + bench.rng.randrange(80)))
    await ClockCycles(dut.i_clk, 500)
    before = len(bench.received)
    packet, = bench.packets(*direct(2, 3, 0))
    bench.send(2, packet)
    await bench.finish()
    place = bench.received.index((0, packet.tag)) - before
    assert place <= 6, f"{place} packets went first"


async def full_rate(dut):
    """One sample in every clock through a route with split and join"""
    bench = await Bench(dut).start()
    hops = connect_in_order([Hop(block) for block in (4, 6, 8, 2, 0)], two_outputs=SPLIT)
    length = 2000
    bench.send(0, *bench.packets(hops, [Destination(0)], samples=length))
    while not (dut.m0_axis_tvalid.value == 1 and dut.m0_axis_tuser.value.to_unsigned() == 0):
        await FallingEdge(dut.i_clk)
    clocks = 1
    while dut.m0_axis_tlast.value == 0 or dut.m0_axis_tvalid.value == 0:
        await FallingEdge(dut.i_clk)
        clocks += 1
    assert clocks == length
    await bench.finish()


def changed(packet: Packet, word: int, low: int, width: int, value: int) -> Packet:
    """The packet with other bits in one word"""
    data = list(packet.data)
    data[word] = data[word] & ~(((1 << width) - 1) << low) | value << low
    return Packet(data, packet.user)


def cut(packet: Packet, words: int) -> Packet:
    return Packet(packet.data[:words], packet.user[:words])


async def bad_packets(dut):
    """Each kind of bad packet is dropped with its reason, and the packets around it still arrive"""
    bench = await Bench(dut).start(0.2, 0.2)

    def packet(*blocks, two_outputs=()):
        hops = connect_in_order([Hop(block, settings=(7, 8)) for block in blocks], two_outputs)
        return Packet.make(PacketHeader(hops=hops, tag=99), [1, 2, 3])

    first_hop = COMMON_WORDS
    bad = [
        ("magic", DROP_HEADER, changed(packet(2, 0), 0, 0, 16, 0x1234)),
        ("version", DROP_HEADER, changed(packet(2, 0), 0, 16, 8, 200)),
        ("no hops", DROP_HEADER, changed(packet(2, 0), 0, 24, 8, 0)),
        ("17 hops", DROP_HEADER, changed(packet(2, 0), 0, 24, 8, 17)),
        ("header length", DROP_HEADER, changed(packet(2, 0), 0, 32, 16, COMMON_WORDS + 1)),
        ("entry hop", DROP_HEADER, changed(packet(2, 0), 0, 56, 4, 2)),
        ("1 word, not a header", DROP_HEADER, Packet([5], [0])),
        ("1 word", DROP_SHORT, cut(packet(2, 0), 1)),
        ("ends in the hops", DROP_SHORT, cut(packet(2, 0), COMMON_WORDS + 1)),
        ("ends after the hops", DROP_SHORT, cut(packet(2, 0), COMMON_WORDS + 2)),
        ("unknown block", DROP_UNKNOWN_BLOCK, packet(2, 9, 0)),
        ("block 255", DROP_UNKNOWN_BLOCK, packet(255, 0)),
        ("block twice", DROP_ROUTE, changed(packet(2, 3, 0), first_hop + 1, 0, 8, 2)),
        ("goes to itself", DROP_ROUTE, changed(packet(2, 3, 0), first_hop, 8, 4, 0)),
        ("goes back", DROP_ROUTE, changed(packet(2, 3, 0), first_hop + 1, 8, 4, 0)),
        ("goes past the end", DROP_ROUTE, changed(packet(2, 3, 0), first_hop + 1, 8, 4, 3)),
        ("no second input", DROP_ROUTE, changed(packet(2, 3, 0), first_hop, 12, 1, 1)),
        ("no second output", DROP_ROUTE, changed(packet(2, 3, 0), first_hop, 16, 6, 0b100010)),
        ("output of an output", DROP_ROUTE, changed(packet(0, 3, 1), first_hop, 8, 6, 0b100001)),
        ("two streams to one input", DROP_ROUTE, changed(packet(5, 0), first_hop, 16, 6, 0b100001)),
        ("enters an input that is fed", DROP_ROUTE, changed(packet(2, 3, 0), 0, 56, 4, 1)),
        ("loop back to an open input", DROP_ROUTE, changed(packet(7, 2), first_hop + 1, 8, 6, 0b110000)),
        ("ends in the settings, too", DROP_ROUTE, cut(changed(packet(2, 3, 0), first_hop + 1, 0, 8, 2),
                                                      COMMON_WORDS + 5)),
        ("two inputs open", DROP_ROUTE, changed(changed(packet(2, 3, 7, 0), first_hop, 8, 6, 0),
                                                first_hop + 1, 8, 6, 0)),
    ]
    bench.rng.shuffle(bad)
    for name, reason, bad_packet in bad:
        drops = len(bench.drops)
        stream = bench.rng.randrange(3)
        bench.send(stream, bad_packet)
        bench.send(stream, *bench.packets(*direct(2, 0)))
        bench.send((stream + 1) % 3, *bench.packets(*direct(3, 1)))
        await bench.finish()
        assert bench.drops[drops:] == [(stream, reason)], name


async def packets_that_end_early(dut, pause):
    """Packets that end at any word of the header, good or bad, right behind each other"""
    bench = await Bench(dut).start(pause, pause)
    hops = connect_in_order([Hop(2, settings=(7, 8)), Hop(0)])
    good = Packet.make(PacketHeader(hops=hops, tag=99), [1, 2, 3])
    kinds = [(magic, words) for magic in (True, False) for words in range(1, COMMON_WORDS + len(hops) + 1)] * 4
    bench.rng.shuffle(kinds)
    for magic, words in kinds:
        bench.send(1, cut(good if magic else changed(good, 0, 0, 16, 0x1234), words))
        if bench.rng.random() < 0.3:
            bench.send(1, *bench.packets(*direct(2, 0)))
    await bench.finish()
    assert bench.drops == [(1, DROP_SHORT if magic else DROP_HEADER) for magic, _ in kinds]


async def ends_in_settings(dut):
    """The packet is already on its way when it ends too early: it arrives with the error bit"""
    bench = await Bench(dut).start()
    hops, entries = direct(2, 0)
    hops[0].settings = tuple(range(10))
    packet, = bench.packets(hops, entries)
    short = cut(packet, COMMON_WORDS + 6)
    bench.expected[0, packet.tag] = Packet(short.data, short.user[:-1] + [HEADER | ERROR])
    bench.send(0, short)
    bench.send(0, *bench.packets(*direct(2, 0)))
    await bench.finish()


async def wait_until_waiting(dut, stream):
    for _ in range(1000):
        await FallingEdge(dut.i_clk)
        if dut.o_waiting.value.to_unsigned() >> stream & 1:
            return
    raise AssertionError(f"stream {stream} has no packet that waits")


async def cancel(dut):
    """A packet that waits for a partner, or for a busy block, can be cancelled"""
    bench = await Bench(dut).start()
    meet = [Hop(7, first_output=Destination(1)), Hop(0)]
    both = [Destination(0, False), Destination(0, True)]
    first, second = bench.packets(meet, both)
    bench.expected.clear()
    bench.send(0, first)
    await wait_until_waiting(dut, 0)
    await ClockCycles(dut.i_clk, 500)
    assert dut.o_waiting.value == 1 and not bench.received
    # It keeps no blocks from others while its partner is not there
    bench.send(2, *bench.packets(*direct(3, 0)))
    await ClockCycles(dut.i_clk, 300)
    assert not bench.expected
    dut.i_cancel.value = 1
    await ClockCycles(dut.i_clk, 200)
    assert bench.drops == [(0, DROP_CANCELLED)]
    dut.i_cancel.value = 0
    # The partner that comes too late waits for the next packet with its tag, and finds it
    bench.send(1, second)
    await wait_until_waiting(dut, 1)
    bench.expected[0, first.tag] = model(PacketHeader(hops=meet), {both[0]: first, both[1]: second})[0]
    bench.send(0, first)
    await bench.finish()

    # Waiting for a block that is in use
    bench.sinks[0].clear_pause_generator()
    bench.sinks[0].pause = True
    bench.send(0, *bench.packets(*direct(2, 0), samples=200))
    await ClockCycles(dut.i_clk, 300)
    cancelled, = bench.packets(*direct(2, 1))
    del bench.expected[1, cancelled.tag]
    bench.send(1, cancelled)
    await wait_until_waiting(dut, 1)
    await ClockCycles(dut.i_clk, 100)
    dut.i_cancel.value = 2
    await ClockCycles(dut.i_clk, 300)
    assert bench.drops == [(0, DROP_CANCELLED), (1, DROP_CANCELLED)]
    dut.i_cancel.value = 0
    # What it had claimed is free again
    bench.send(2, *bench.packets(*direct(3, 1)))
    await ClockCycles(dut.i_clk, 300)
    assert len(bench.expected) == 1
    bench.sinks[0].pause = False
    await bench.finish()


async def not_partners(dut, difference):
    """Packets start together only if their tags and their lists of hops are the same"""
    bench = await Bench(dut).start()

    def route(settings, last):
        return [Hop(7, first_output=Destination(1), settings=settings), Hop(last)]

    meet = route((1, 2), 0)
    both = [Destination(0, False), Destination(0, True)]
    first, second = bench.packets(meet, both, samples=20)
    tag, other = {"tag": (first.tag ^ 1 << 31, meet),
                  "block": (first.tag, route((1, 2), 1)),
                  "settings": (first.tag, route((1, 2, 3), 0))}[difference]  # only the number of words is another
    impostor = Packet.make(PacketHeader(hops=other, entry=both[1], tag=tag), [0] * 20)
    bench.send(0, first)
    bench.send(1, impostor)
    await wait_until_waiting(dut, 1)
    await ClockCycles(dut.i_clk, 500)
    assert not bench.received and dut.o_waiting.value == 3
    bench.send(2, second)
    await ClockCycles(dut.i_clk, 500)
    assert bench.received == [(0, first.tag)]
    assert dut.o_waiting.value == 2


async def next_packet_waits(dut, with_partner):
    """The end of a packet can be stuck anywhere on its route, also just behind the stream it came
    from. The next packet of that stream then waits, even if all of its own blocks are free."""
    bench = await Bench(dut).start()
    for sink in bench.sinks:
        sink.clear_pause_generator()
    for samples in range(1, 40):
        bench.sinks[0].pause = True
        bench.send(0, *bench.packets(*direct(2, 0), samples=samples))
        if with_partner:
            meet = [Hop(7, first_output=Destination(1)), Hop(1)]
            for stream, packet in enumerate(bench.packets(meet, [Destination(0, False), Destination(0, True)])):
                bench.send(stream, packet)
        else:
            bench.send(0, *bench.packets(*direct(3, 1)))
        await ClockCycles(dut.i_clk, 150)
        bench.sinks[0].pause = False
        await bench.finish()


async def record_timing(dut):
    """Records docs/pkt_router_timing.json: two packets from different streams to the same block"""
    bench = await Bench(dut).start()
    for model in bench.sources + bench.sinks:
        model.clear_pause_generator()

    def stream(prefix):
        valid, ready = (bit(getattr(dut, f"{prefix}_axis_{name}")) for name in ("tvalid", "tready"))
        last = bit(getattr(dut, f"{prefix}_axis_tlast"), when=valid)
        data, user = getattr(dut, f"{prefix}_axis_tdata"), bit(getattr(dut, f"{prefix}_axis_tuser"), 0)

        def word():
            if valid() != 1:
                return None
            return "header" if user() == 1 else chr(data.value.to_unsigned())
        return {f"{prefix}_axis_tvalid": valid, f"{prefix}_axis_tdata": word, f"{prefix}_axis_tlast": last,
                f"{prefix}_axis_tready": ready}

    wave = Timing(dut.i_clk, {**stream("s0"), "o_waiting(0)": bit(dut.o_waiting, 0), " ": None,
                              **stream("s1"), "o_waiting(1)": bit(dut.o_waiting, 1), "  ": None,
                              **stream("m0")})
    for tag, samples in enumerate(("ABC", "XYZ")):
        packet = Packet.make(PacketHeader(hops=[Hop(0)], tag=tag), [ord(sample) for sample in samples])
        bench.expected[0, tag] = packet
        bench.sources[tag].send_nowait(packet.frame())
        await ClockCycles(dut.i_clk, 3)
    await ClockCycles(dut.i_clk, 49)
    wave.finish("pkt_router", "pkt_router_timing", "Two packets for the same block. The second one waits until the first one has left",
                cuts=[(5, 8), (14, 21), (31, 33), (43, 46)])


for name, pauses in {"no_stalls": (0, 0), "slow_input": (0.6, 0.1), "slow_output": (0.1, 0.6),
                     "both_stall": (0.4, 0.4)}.items():
    parameterize_test(random_routes, f"random_routes_{name}", *pauses)
parameterize_test(separate_routes_run_together, "separate_routes")
parameterize_test(opposite_orders, "opposite_block_orders")
parameterize_test(no_starvation, "starvation")
parameterize_test(full_rate, "one_sample_per_clock")
parameterize_test(bad_packets, "bad_packets_dropped")
parameterize_test(next_packet_waits, "end_of_packet_stuck", False)
parameterize_test(next_packet_waits, "end_of_packet_stuck_with_partner", True)
parameterize_test(packets_that_end_early, "short_packets", 0)
parameterize_test(packets_that_end_early, "short_packets_stalls", 0.3)
parameterize_test(ends_in_settings, "packet_ends_in_settings")
parameterize_test(cancel, "cancel_waiting_packet")
for what in ("tag", "block", "settings"):
    parameterize_test(not_partners, f"other_{what}_does_not_meet", what)
parameterize_test(record_timing, "timing")
