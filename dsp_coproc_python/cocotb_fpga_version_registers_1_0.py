# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""fpga_version_registers: every word of the file, whatever is asked for before and while it is on its way. The RAM is only enabled for a word that somebody wants"""
import random

import cocotb
from cocotb.triggers import FallingEdge, RisingEdge, Timer
from vcst.utils import set_top_level

from dsp_coproc_python.coco_handshake_1_0 import StoppableClock
from dsp_coproc_python.coco_helpers_1_0 import parameterize_test
from dsp_coproc_python.tb_axil_fpga_version_1_0 import RANDOM, WORDS

set_top_level("fpga_version_registers_1_0", "entity", "dsp_coproc")

NAME = int.from_bytes(b"FPGV", "big") << 32 | 1 << 16
THERE = 1 << 63
ENABLED, DONE = 2, 4  # clocks from the edge that takes a write: in the 1st the number settles, in the 2nd the RAM is enabled, in the 4th the word is there


class Bench:
    """All inputs change at the falling edge. `next` is one clock, and compares what is read with a model, and looks at the RAM."""

    def __init__(self, dut):
        self.dut, self.rng = dut, random.Random(cocotb.RANDOM_SEED)
        self.words = RANDOM if dut.g_file.value else (0,) * WORDS
        self.base = int(dut.g_base.value)
        self.number, self.since = 0, None  # clocks since the last write, None before the first one
        self.answers = 0
        dut.i_write.value = dut.i_write_address.value = dut.i_write_data.value = dut.i_read_address.value = 0
        self.clock = StoppableClock(dut.i_clk, self.rng.randint(16276, 200000), self.rng)

    def register(self, address: int) -> int:
        """What a read has to give that is taken by the next edge"""
        if address == self.base:
            return NAME
        if address != self.base + 1:
            return 0
        there = self.since is not None and self.since >= DONE
        return self.number << 32 | (THERE | self.words[self.number] if there else 0)

    async def next(self, read: int, write=None) -> int:
        """write: (address, data) or None. Returns what has been read"""
        dut = self.dut
        dut.i_read_address.value = read
        dut.i_write.value = int(write is not None)
        dut.i_write_address.value, dut.i_write_data.value = write or (self.rng.randrange(256), self.rng.getrandbits(32))
        await Timer(1, "ps")
        enabled, before = dut.memory.i_enable.value, dut.memory.word.value
        assert enabled == (self.since == ENABLED), f"{self.since} clocks after a write the enable of the RAM is {enabled}"
        expected = self.register(read)
        if self.since is not None:
            self.since += 1
        if write is not None and write[0] == self.base:
            self.number, self.since = write[1] % WORDS, 1
        await FallingEdge(dut.i_clk)
        assert enabled or dut.memory.word.value == before, "the RAM has read without its enable"
        found = dut.o_read_data.value.to_unsigned()
        assert found == expected, f"address {read}: {found:016x} and not {expected:016x}"
        self.answers += bool(read == self.base + 1 and found & THERE)
        return found

    async def start(self):
        for address in (self.base + 1, self.base):  # nothing is there before the first write
            await self.next(address)
            await self.next(address)

    async def ask(self, number: int, pause: float) -> int:
        """As software does it: writes the number, and reads until the word is there. The upper bits of the write do not count."""
        await self.next(self.rng.randrange(256), (self.base, number | self.rng.getrandbits(23) << 9))
        for _ in range(100):
            while self.rng.random() < pause:
                await self.next(self.rng.randrange(256))
            found = await self.next(self.base + 1)
            if found & THERE:
                return found
        raise AssertionError(f"word {number} does not come")


async def each_word(dut):
    """Up, down and in any order. Without pauses the next number is written in the clock after the answer."""
    bench = Bench(dut)
    await bench.start()
    anyhow = bench.rng.sample(range(WORDS), WORDS)
    for pause, numbers in ((0, range(WORDS)), (0, anyhow), (0.6, reversed(range(WORDS))), (0, (0, 0, WORDS - 1, WORDS - 1, 0, WORDS - 1))):
        for number in numbers:
            assert await bench.ask(number, pause) == THERE | number << 32 | bench.words[number]


async def one_after_the_other(dut):
    """A write 1 to 6 clocks after the one before it, so in each step of that one. Only the last one counts."""
    bench = Bench(dut)
    await bench.start()
    for _ in range(60):
        for clocks in range(6):
            for _ in range(bench.rng.randint(1, 3)):
                await bench.next(bench.base + 1, (bench.base, bench.rng.choice((0, WORDS - 1, bench.rng.randrange(WORDS)))))
                for _ in range(clocks):
                    await bench.next(bench.base + 1)
            for _ in range(5):
                await bench.next(bench.base + 1)
    assert bench.answers > 700


async def random_accesses(dut):
    """Writes and reads at random, also for others: the RAM must not be enabled for them, and the word stays"""
    bench = Bench(dut)
    await bench.start()
    near = [bench.base - 1, bench.base, bench.base + 1, bench.base + 2, 0, 255]
    for _ in range(20):
        often = bench.rng.choice((0.03, 0.2, 1))
        for _ in range(500):
            write = (bench.rng.choice(near) if bench.rng.random() < 0.8 else bench.rng.randrange(256), bench.rng.getrandbits(32))
            await bench.next(bench.rng.choice(near), write if bench.rng.random() < often else None)
    assert bench.answers > 200


async def stops(dut):
    """The clock stands still at any time, high or low, and then goes on. All stays, and goes on where it was."""
    bench = Bench(dut)
    await bench.start()

    async def stop():
        while True:
            await Timer(bench.rng.randint(1, 8 * bench.clock.period), "ps")
            bench.clock.stop()
            await Timer(bench.rng.randint(1, 8 * bench.clock.period), "ps")
            bench.clock.go_on()

    stopping = cocotb.start_soon(stop())
    for _ in range(300):
        number = bench.rng.randrange(WORDS)
        assert await bench.ask(number, bench.rng.choice((0, 0.5))) == THERE | number << 32 | bench.words[number]
    stopping.cancel()
    bench.clock.go_on()
    await RisingEdge(dut.i_clk)


parameterize_test(each_word, "every_word", limit_ms=20)
parameterize_test(one_after_the_other, "overlapping", limit_ms=20)
parameterize_test(random_accesses, "anything", limit_ms=20)
parameterize_test(stops, "stopped_clock", limit_ms=20)
