# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""axis_crossbar: every beat comes out where its input is connected to, once and in order

All beats are random, so one at the wrong output is seen. Each source has its next packet ready right behind TLAST, and has to
wait with it for the next connection. Connections are made in the first clock that the busy flags allow.
"""
import random
from collections import deque

import cocotb
from cocotb.triggers import FallingEdge
from vcst.utils import set_top_level

from dsp_coproc_python.coco_helpers_1_0 import parameterize_test, start_clock_and_reset

set_top_level("axis_crossbar_cocotb_1_0", "entity", "dsp_coproc")

BEAT_BITS = 68  # last, user and data
LAST = 1 << (BEAT_BITS - 1)


def bits(values) -> int:
    return sum(int(value) << index for index, value in enumerate(values))


class Bench:
    """Is at both ends of all ports, and compares what comes out with what went in, in every clock

    It works at the falling edge: what the crossbar shows then, and what it gets, is what the next rising edge acts on.
    """

    def __init__(self, dut, offer=1.0, take=1.0):
        self.dut = dut
        self.rng = random.Random(cocotb.RANDOM_SEED)
        self.num_inputs, self.num_outputs = len(dut.i_valid), len(dut.o_valid)
        self.offer = offer  # probability that a source goes on after a beat
        self.take = [take] * self.num_outputs  # probability of ready
        self.length = None  # of all packets, or else random
        self.beats_in, self.beats_out = [0] * self.num_inputs, [0] * self.num_outputs
        self.clear()

    def clear(self) -> None:
        self.packets = [deque() for _ in range(self.num_inputs)]  # the rest of the packet of each source
        self.offered = [False] * self.num_inputs
        self.routes = {}  # {input: output} until TLAST has gone in. The output is None for a packet that is dropped.
        self.new_route = (None, None)
        self.on_the_way = [deque() for _ in range(self.num_outputs)]  # has gone in, and not come out
        self.stalled = [False] * self.num_outputs  # had a beat in the last clock, and nobody took it

    async def start(self) -> None:
        for name in ("i_beats", "i_valid", "i_ready", "i_connect", "i_connect_drop", "i_input", "i_output"):
            getattr(self.dut, name).value = 0
        await start_clock_and_reset(self.dut)
        await FallingEdge(self.dut.i_clk)

    def free_ports(self) -> tuple:
        """The inputs and the outputs that can be connected now. The busy flags show a new connection one clock late."""
        busy = self.dut.o_input_busy.value, self.dut.o_output_busy.value
        inputs, outputs = ([port for port in range(len(flags)) if flags[port] == 0 and port != new]
                           for flags, new in zip(busy, self.new_route))
        assert not set(inputs) & set(self.routes), "an input is not busy any more, but its packet has not ended"
        assert not set(outputs) & set(self.routes.values()), "an output is not busy any more, but its packet has not ended"
        return inputs, outputs

    async def clock(self, route=None, drop=False) -> None:
        """One clock. route: make a connection from this input to this output. drop: this input goes nowhere."""
        dut, rng = self.dut, self.rng
        take = [rng.random() < probability for probability in self.take]
        dut.i_ready.value = bits(take)
        valid, beats = dut.o_valid.value, dut.o_beats.value
        for port, expected in enumerate(self.on_the_way):
            assert valid[port] == 1 or not self.stalled[port], f"output {port} has taken back a beat"
            self.stalled[port] = valid[port] == 1 and not take[port]
            if valid[port] == 1:
                beat = beats[BEAT_BITS * (port + 1) - 1:BEAT_BITS * port].to_unsigned()
                assert expected, f"output {port} has a beat that nobody sent"
                assert beat == expected[0], f"output {port} has {beat:017x} and not {expected[0]:017x}"
                if take[port]:
                    expected.popleft()
                    self.beats_out[port] += 1

        for port, packet in enumerate(self.packets):
            if not packet:
                length = self.length or rng.choice((1, 2, rng.randint(3, 40)))
                packet += [rng.getrandbits(BEAT_BITS - 1) for _ in range(length)]
                packet[-1] |= LAST
            self.offered[port] = self.offered[port] or rng.random() < self.offer
        dut.i_valid.value = bits(self.offered)
        dut.i_beats.value = sum(packet[0] << (BEAT_BITS * port) for port, packet in enumerate(self.packets))
        ready = dut.o_ready.value
        for port, packet in enumerate(self.packets):
            if ready[port] == 1:
                assert port in self.routes, f"input {port} is ready without a connection"
                if self.offered[port]:
                    self.offered[port] = False
                    self.beats_in[port] += 1
                    beat, output = packet.popleft(), self.routes[port]
                    if output is not None:
                        self.on_the_way[output].append(beat)
                    if not packet:
                        del self.routes[port]

        dut.i_connect.value = int(route is not None)
        self.new_route = (None, None)
        if route is not None:
            dut.i_input.value, dut.i_output.value = route
            dut.i_connect_drop.value = int(drop)
            self.new_route = (route[0], None if drop else route[1])
            self.routes[route[0]] = self.new_route[1]
        await FallingEdge(dut.i_clk)

    async def finish(self) -> None:
        """Until all connections have ended. Nothing may be left, and nothing else may come."""
        self.offer, self.take = 1.0, [1.0] * self.num_outputs
        for _ in range(500):
            await self.clock()
        assert not self.routes, f"the packets of these connections have not ended: {self.routes}"
        assert not any(self.on_the_way), "beats have not come out"


async def random_connections(dut, offer=1.0, take=1.0, resets=False):
    """As many at the same time as the ports allow, and some packets that are dropped"""
    bench = Bench(dut, offer, take)
    rng = bench.rng
    await bench.start()
    for _ in range(2000):
        inputs, outputs = bench.free_ports()
        route, drop = None, rng.random() < 0.1
        if inputs and (outputs or drop):
            # With drop it does not matter which output is given: it can be one that is in use
            route = rng.choice(inputs), rng.randrange(bench.num_outputs) if drop else rng.choice(outputs)
        reset = resets and rng.random() < 0.02
        dut.i_reset.value = int(reset)
        await bench.clock(route, drop)
        if reset:  # a single clock, while beats and connections come in
            bench.clear()
            assert dut.o_input_busy.value == 0 and dut.o_output_busy.value == 0
    dut.i_reset.value = 0
    await bench.finish()
    assert min(bench.beats_in + bench.beats_out) > 200, "a port was in use too little"


async def all_at_full_rate(dut):
    """A beat in every clock at all outputs at the same time. One that stalls stops its own input, and no other."""
    bench = Bench(dut)
    bench.length = 400
    await bench.start()
    last = bench.num_outputs - 1
    for output in range(bench.num_outputs):
        await bench.clock((last - output, output))
    await bench.clock((last + 1, 0), drop=True)  # also not stopped by output 0, which is given here
    for stalled in (False, True):
        bench.take[0] = 0.0 if stalled else 1.0
        for _ in range(30):  # until the first beats are through, or until all is full
            await bench.clock()
        before = bench.beats_in + bench.beats_out
        for _ in range(100):
            await bench.clock()
        moved = [now - then for now, then in zip(bench.beats_in + bench.beats_out, before)]
        expected = [100] * len(moved)
        if stalled:
            expected[last] = expected[bench.num_inputs] = 0
        assert moved == expected
    await bench.finish()


parameterize_test(random_connections, "no_stalls")
parameterize_test(random_connections, "slow_inputs", offer=0.3)
parameterize_test(random_connections, "slow_outputs", take=0.3)
parameterize_test(random_connections, "resets", offer=0.7, take=0.7, resets=True)
parameterize_test(all_at_full_rate, "full_rate")
