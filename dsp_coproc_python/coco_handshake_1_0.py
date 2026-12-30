# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Traffic through a sync_handshake and the checks of it, for its testbenches"""
import random
from dataclasses import dataclass

import cocotb
from cocotb.triggers import Event, FallingEdge, ReadOnly, RisingEdge, Timer, ValueChange
from cocotb.utils import get_sim_time

# Clocks of the input side until it knows of a reset of the output side: three registers, one clock because a bit can arrive later, and
# the register of o_ready. A word that it takes until then can get lost.
UNAWARE = 5


class StoppableClock:
    """A clock that can stop for a while, high or low, and go on. It starts right after time 0, or later with any phase. Periods in ps."""

    def __init__(self, signal, period: int, rng: random.Random):
        self.signal, self.period = signal, period
        self.phase = rng.choice((0, rng.randint(1, period)))
        self.half = (period + 1) // 2
        self.edges = 0  # rising ones
        self._go = Event()
        self._go.set()
        signal.value = 0
        cocotb.start_soon(self._run())

    async def _run(self):
        # From undefined to 1 is no rising edge in VHDL. So there is a 0 first, and long enough that nothing else happens at its end
        await Timer(max(self.phase, 2), "ps")
        while True:
            await self._go.wait()
            self.signal.value = 1
            self.edges += 1
            await Timer(self.half, "ps")
            await self._go.wait()
            self.signal.value = 0
            await Timer(self.period - self.half, "ps")

    def stop(self):
        self._go.clear()

    def go_on(self):
        self._go.set()


@dataclass
class Word:
    data: int
    edge: int      # of the input clock that took it
    time: int
    reset: int     # number of resets of the input side before it


@dataclass
class OutputReset:
    edge: int      # of the input clock, when the output side was first in reset
    end: float = float("inf")


@dataclass
class Ports:
    """One handshake. clock_in and clock_out are StoppableClocks, everything else signals."""
    clock_in: StoppableClock
    reset_in: object
    data_in: object
    valid_in: object
    ready: object
    clock_out: StoppableClock
    reset_out: object
    data_out: object
    valid_out: object


class Traffic:
    """Offers random words, also while there is a reset, and checks what comes out

    - A word that comes out is one that has been taken, and comes only once, in order.
    - A word may only get lost if the output side is reset while it is on its way.
    - With separate_resets: nothing from before a reset comes out after it. That needs both sides in reset together for long enough.
    """

    def __init__(self, ports: Ports, block, rng: random.Random, separate_resets: bool):
        self.ports, self.block, self.rng, self.separate_resets = ports, block, rng, separate_resets
        self.width = len(ports.data_in)
        self.offer = 0.5  # how probable a word is in each clock
        self.waiting = []  # taken, and not come out
        self.taken = self.arrived = self.lost = 0
        self.resets_in = 0
        self.oldest_allowed = 0  # words with fewer resets before them are from before the last reset
        self.output_resets = []
        self.last_change = self.last_answer = 0
        ports.valid_in.value = 0
        ports.data_in.value = 0
        for task in (self._writer(), self._reader(), self._watch_word(), self._watch_answers(), self._watch_flags()):
            cocotb.start_soon(task)

    async def _writer(self):
        ports, clock = self.ports, self.ports.clock_in
        in_reset = False
        while True:
            await FallingEdge(clock.signal)
            data, valid = self.rng.getrandbits(self.width), self.rng.random() < self.offer
            ports.data_in.value = data
            ports.valid_in.value = int(valid)
            await RisingEdge(clock.signal)  # the values are those from before the edge
            if ports.reset_in.value == 1:
                self.resets_in += not in_reset
                in_reset = True
                await ReadOnly()
                assert ports.ready.value == 0, "ready in reset"
            else:
                in_reset = False
                if valid and ports.ready.value == 1:
                    self.waiting.append(Word(data, clock.edges, get_sim_time("ps"), self.resets_in))
                    self.taken += 1

    async def _reader(self):
        ports, clock = self.ports, self.ports.clock_out
        in_reset, last = False, 0
        while True:
            await RisingEdge(clock.signal)
            if ports.reset_out.value == 1:
                if not in_reset:
                    self.output_resets.append(OutputReset(ports.clock_in.edges))
                in_reset = True
            elif in_reset:
                in_reset = False
                self.output_resets[-1].end = get_sim_time("ps")
                if self.separate_resets:
                    # The input side may have started again already, or be in reset still
                    self.oldest_allowed = self.resets_in
            await ReadOnly()
            data = ports.data_out.value.to_unsigned()
            if ports.valid_out.value == 1:
                assert not in_reset, "a word comes out in reset"
                self._take_out(data)
            else:
                assert data == last, "the output has changed without a new word"
            last = data

    def _take_out(self, data: int):
        while self.waiting:
            word = self.waiting.pop(0)
            if word.data == data:
                assert word.reset >= self.oldest_allowed, "a word from before the reset came out after it"
                self.arrived += 1
                return
            self._is_lost(word)
        raise AssertionError(f"{data:x} came out: not a word that was on its way")

    def _is_lost(self, word: Word):
        # Those that ended before it was taken have nothing to do with it
        assert any(reset.end > word.time and reset.edge + UNAWARE >= word.edge for reset in self.output_resets), \
            f"the word {word.data:x} that was taken at {word.time} ps is lost"
        self.lost += 1

    @staticmethod
    async def _change(signal):
        """Not those from and to undefined, with an edge of the clock at time 0"""
        while True:
            before = signal.value.is_resolvable
            await ValueChange(signal)
            if before and signal.value.is_resolvable:
                return

    async def _watch_word(self):
        """The register that crosses stands still from a clock of the output side before it is read until the answer"""
        while True:
            await self._change(self.block.held)
            assert self.last_change <= self.last_answer, "the word has changed before it was read"
            self.last_change = get_sim_time("ps")

    async def _watch_answers(self):
        while True:
            await self._change(self.block.received)
            self.last_answer = get_sim_time("ps")
            assert self.last_answer - self.last_change >= self.ports.clock_out.period, "the word is read too soon"

    async def _watch_flags(self):
        """Never more than one word on its way"""
        while True:
            await self._change(self.block.sent)
            await ReadOnly()
            assert self.block.sent.value != self.block.received.value, "a flag has toggled twice"

    async def drain(self):
        """What is on its way comes out, and the input side is ready again. All within the time that the document gives."""
        self.offer = 0.0
        await FallingEdge(self.ports.clock_in.signal)
        await FallingEdge(self.ports.clock_in.signal)
        for clock, count in ((self.ports.clock_in, 1), (self.ports.clock_out, 6), (self.ports.clock_in, 6)):
            for _ in range(count):
                await RisingEdge(clock.signal)
        await ReadOnly()
        assert self.ports.ready.value == 1, "not ready again"
        for word in self.waiting:
            self._is_lost(word)
        self.waiting.clear()
        assert self.taken == self.arrived + self.lost
        await Timer(1, "ps")


def any_periods(rng: random.Random) -> tuple:
    """Periods of two clocks in ps with any ratio from 1:50 to 50:1: the radio's clock can be 5 MHz, and the other one 200 MHz"""
    ratio = 50 ** rng.uniform(-0.5, 0.5)
    return round(12000 * ratio), round(12000 / ratio)
