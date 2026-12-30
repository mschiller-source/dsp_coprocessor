# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""fpga_sensors with a model of the XADC, which gives other values for each read. So every word that software reads shows which round it is from

The model answers late, or never, or is reset, and the clock of the radio can stop. Whatever happens, no word may have values of two rounds, or a value
in the place of another one.
"""
import random
from dataclasses import dataclass, field

import cocotb
from cocotb.triggers import Event, FallingEdge, RisingEdge, Timer
from cocotb.utils import get_sim_time
from vcst.utils import set_top_level

from dsp_coproc_python.coco_handshake_1_0 import StoppableClock
from dsp_coproc_python.coco_helpers_1_0 import parameterize_test, start_clock

set_top_level("fpga_sensors_1_0", "entity", "dsp_coproc")

NAME = int.from_bytes(b"SENS", "big") << 32 | 1 << 16
# Table 3-1 of UG480: temperature, VCCINT, VCCAUX, VCCBRAM. In a word the temperature is in the lowest bits
NOW, HIGHEST, LOWEST = (0x00, 0x01, 0x02, 0x06), (0x20, 0x21, 0x22, 0x23), (0x24, 0x25, 0x26, 0x27)
KINDS = (NOW, HIGHEST, LOWEST)
PATIENCE = 8       # periods until the block asks again although the XADC owes it an answer
XADC_CLOCK = 10000  # ps


def word_of(values) -> int:
    return sum(value << 16 * place for place, value in enumerate(values))


@dataclass
class Round:
    values: dict = field(default_factory=dict)  # {address: what the XADC has answered}
    end: int = 0                                # time of the last answer


class Xadc:
    """Its DRP. It works off all requests in their order. While it is held, as by somebody who uses JTAG, it answers none."""

    def __init__(self, dut, rng: random.Random):
        self.dut, self.rng = dut, rng
        self.period = int(dut.g_period.value) * XADC_CLOCK
        self.rounds = []
        self.places = [{0: 0}, {0: 0}, {0: 0}]  # for each of KINDS {word: number of its round}. 0 is there before the first one
        self.waiting = []                       # requests: (address, round)
        self.asked, self.owed = 0, False        # time of the last one, and whether it has no answer yet
        self.answered = 0                       # time of the edge that took the last answer
        self.again = False                      # the block has asked again without an answer: it cannot know to which one the next ones belong
        self.deaf = False                       # it takes no requests
        self.uninvited = False                  # this answer is one that nobody has asked for
        self.measured = True
        self.source = lambda address: self.rng.randrange(0x0010, 0xFFF0)
        self._free, self._more = Event(), Event()
        self._free.set()
        dut.i_ready.value = dut.i_data.value = 0
        cocotb.start_soon(self._listen())
        cocotb.start_soon(self._answer())

    async def _listen(self):
        dut = self.dut
        while True:
            await RisingEdge(dut.o_enable)
            await RisingEdge(dut.i_clk)
            assert dut.o_enable.value == 1
            now, address = get_sim_time("ps"), dut.o_address.value.to_unsigned()
            assert address in NOW + HIGHEST + LOWEST, address
            if not self.again and not self.uninvited and now - self.asked < (PATIENCE - 1) * self.period:
                assert not self.owed and now - self.answered >= 2 * XADC_CLOCK, "a request before the last one has its answer and DRDY is low for a clock"
            self.asked, self.owed, self.again = now, True, self.owed
            if address == NOW[0]:
                self.rounds.append(Round())
            if not self.deaf:
                self.waiting.append((address, len(self.rounds) - 1))
                self._more.set()
            await FallingEdge(dut.i_clk)
            assert dut.o_enable.value == 0, "DEN for more than a clock"

    async def _answer(self):
        while True:
            await self._more.wait()
            self._more.clear()
            while self.waiting:
                await self._free.wait()
                for _ in range(self.rng.randint(1, 8)):
                    await RisingEdge(self.dut.i_clk)
                if self.waiting and self._free.is_set():  # it can have been reset
                    address, number = self.waiting.pop(0)
                    value = self.source(address) if self.measured else 0xFFFF if address in LOWEST else 0
                    self._note(number, address, value)
                    await self.ready(value)
                    self.owed = bool(self.waiting)

    async def ready(self, value: int):
        self.dut.i_ready.value, self.dut.i_data.value = 1, value
        await RisingEdge(self.dut.i_clk)
        self.dut.i_ready.value, self.dut.i_data.value = 0, self.rng.getrandbits(16)  # it only counts together with DRDY
        self.answered = get_sim_time("ps")

    def _note(self, number: int, address: int, value: int):
        values = self.rounds[number].values
        assert address not in values
        values[address] = value
        if len(values) == 12:
            self.rounds[number].end = get_sim_time("ps")
            if all(0x000 < value >> 4 < 0xFFF for value in values.values()):
                for places, kind in zip(self.places, KINDS):
                    places[word_of(values[address] for address in kind)] = number

    def hold(self):
        self._free.clear()

    def go_on(self):
        self._free.set()

    def reset(self):
        """What is on its way is never answered, and nothing has been measured. The registers of now can keep what they had, so this only looks at the others"""
        self.waiting.clear()
        self.measured = False


class Bench:
    def __init__(self, dut, radio_period: int = None):
        self.dut, self.rng = dut, random.Random(cocotb.RANDOM_SEED)
        self.base = int(dut.g_base.value)
        self.xadc = Xadc(dut, self.rng)
        # From 5 to 400 MHz. In more clocks for each round nothing new would happen, and the tests would take minutes
        radio_period = radio_period or round(XADC_CLOCK * 20 ** self.rng.uniform(-0.46, 1))
        dut._log.info(f"clock of the radio: {radio_period} ps, seed {cocotb.RANDOM_SEED}")
        dut.i_radio_reset.value = dut.i_read_address.value = 0
        start_clock(dut.i_clk, XADC_CLOCK)
        self.clock = StoppableClock(dut.i_radio_clk, radio_period, self.rng)
        self.last = [0, 0, 0]  # number of the round of the last word of each kind
        self.count = self.counted = 0  # the last one, and when it was read

    async def start(self):
        """Until the registers have seen an edge of the clock of the radio"""
        for _ in range(2):
            await FallingEdge(self.dut.i_radio_clk)

    async def periods(self, count: float):
        await Timer(round(count * self.xadc.period), "ps")

    async def read(self, address: int) -> int:
        """All that comes is checked, but for the values of the words: returns the number of the round, or of the count"""
        dut, behind = self.dut, address - self.base
        dut.i_read_address.value = address
        await RisingEdge(dut.i_radio_clk)
        await FallingEdge(dut.i_radio_clk)
        found = dut.o_read_data.value.to_unsigned()
        if behind in (1, 2, 3):
            places = self.xadc.places[behind - 1]
            assert found in places, f"register {behind} has {found:016x}. This is from no round, or from more than one"
            assert places[found] >= self.last[behind - 1], "values of a round before the last one"
            self.last[behind - 1] = places[found]
            return places[found]
        if behind == 4:
            now = get_sim_time("ps")
            # One more, because a word can have waited until the clock of the radio came back
            most = self.count + 2 + (now - self.counted) // self.xadc.period
            assert self.count <= found <= most, f"the count is {found} after {self.count}, and can be {most}"
            self.count, self.counted = found, now
            return found
        assert found == (NAME if behind == 0 else 0), f"address {address}: {found:016x}"
        return found

    async def anything(self, clocks: int):
        for _ in range(clocks):
            await self.read(self.base + self.rng.choice((-1, 0, 1, 2, 3, 4, 5)) if self.rng.random() < 0.95 else self.rng.randrange(256))

    async def all(self) -> tuple:
        """As the document says: if the count is the same before and behind them, they are all from one round. Returns the count and the number of the round"""
        while True:
            before = await self.read(self.base + 4)
            rounds = [await self.read(self.base + place) for place in self.rng.sample((1, 2, 3), 3)]
            if await self.read(self.base + 4) == before:
                assert len(set(rounds)) == 1, rounds
                return before, rounds[0]

    async def is_up_to_date(self):
        count, number = await self.all()
        # It waits for the end of its period, crosses, and is there until the next one comes
        age = get_sim_time("ps") - self.xadc.rounds[number].end
        assert count > 0 and age < 2 * self.xadc.period + 12 * (XADC_CLOCK + self.clock.period), f"{age} ps old"

    async def reset(self, clocks: int):
        await FallingEdge(self.dut.i_radio_clk)
        self.dut.i_radio_reset.value = 1
        for _ in range(clocks):
            await FallingEdge(self.dut.i_radio_clk)
        self.count = 0
        assert await self.read(self.base + 4) == 0
        self.dut.i_radio_reset.value = 0


async def places(dut):
    """Each value is in its place, and there is a new round in every period"""
    bench = Bench(dut, 16276)
    values = {address: 0x1000 * place + 0x0100 + address for place, address in enumerate(NOW + HIGHEST + LOWEST)}
    bench.xadc.source = values.get
    dut.i_read_address.value = bench.base + 1
    await bench.start()
    assert dut.o_read_data.value.to_unsigned() == 0 and await bench.read(bench.base + 4) == 0
    await bench.periods(2.9)
    assert await bench.read(bench.base + 4) == 0
    await bench.periods(0.3)
    assert await bench.read(bench.base + 4) == 1
    for behind, word in enumerate((0x3106_2102_1101_0100, 0x7123_6122_5121_4120, 0xB127_A126_9125_8124)):
        await bench.read(bench.base + 1 + behind)
        assert dut.o_read_data.value.to_unsigned() == word
    for address in range(256):  # the others are 0
        await bench.read(address)
    await bench.all()
    before = await bench.read(bench.base + 4)
    for count in range(20):
        await bench.periods(1)
        assert await bench.read(bench.base + 4) == before + count + 1


async def first_values(dut):
    """With the 10 ms of the radio the first values come after 30 ms"""
    bench = Bench(dut, 200000)
    assert bench.xadc.period == 10_000_000_000
    await Timer(29_999, "us")
    assert await bench.read(bench.base + 4) == 0
    await Timer(5, "us")
    await bench.is_up_to_date()
    assert bench.count == 1


async def reads_in_every_clock(dut, radio_period=None):
    """Reads in every clock, so also in the one in which the values change"""
    bench = Bench(dut, radio_period)
    await bench.start()
    for _ in range(40):
        begin = get_sim_time("ps")
        while get_sim_time("ps") - begin < 3.5 * bench.xadc.period:
            if bench.rng.random() < 0.3:
                await bench.anything(20)
            else:
                address = bench.base + bench.rng.randint(1, 4)
                for _ in range(100):
                    await bench.read(address)
        await bench.is_up_to_date()
    assert bench.count > 130


async def held(dut):
    """The XADC is held for some time, sometimes for so long that the block asks again. Then there are answers to both, or only to the first one."""
    bench = Bench(dut)
    xadc, rng = bench.xadc, bench.rng
    await bench.periods(4)
    for _ in range(40):
        await bench.periods(rng.random())
        for _ in range(rng.randint(1, 3)):  # shorter than the patience: nothing gets mixed up, also if it is again and again
            xadc.hold()
            await bench.periods(rng.choice((0.05, 0.5, 3)) * rng.random())
            xadc.go_on()
            await bench.periods(0.2 * rng.random())
        if rng.random() < 0.5:
            xadc.hold()
            await bench.periods(rng.uniform(PATIENCE - 1, 3 * PATIENCE))
            if rng.random() < 0.5:
                del xadc.waiting[1:]
            xadc.go_on()
        for _ in range(4):
            await bench.anything(30)
            await bench.periods(1)
        await bench.periods(1)
        await bench.is_up_to_date()


async def faults(dut):
    """Requests without an answer, answers without a request, and an XADC that is reset. The count stands still, and soon after the end of it goes on."""
    bench = Bench(dut)
    xadc, rng = bench.xadc, bench.rng
    await bench.periods(4)
    for _ in range(40):
        await bench.periods(rng.random())
        fault = rng.choice(("deaf", "too many", "reset"))
        if fault == "deaf":
            xadc.deaf = True
            xadc.waiting.clear()
            await bench.periods(2 + 0.1)  # what was complete before
            count = (await bench.all())[0]
            await bench.periods(rng.uniform(0, 2 * PATIENCE))
            assert (await bench.all())[0] == count
            xadc.deaf = False
        elif fault == "too many":
            await FallingEdge(dut.i_clk)
            if not dut.i_ready.value and not xadc.waiting and not dut.o_enable.value:
                await RisingEdge(dut.i_clk)
                xadc.uninvited = True
                await xadc.ready(rng.getrandbits(16))
                await RisingEdge(dut.i_clk)
                xadc.uninvited = False
        else:
            xadc.reset()
            await bench.anything(rng.randint(1, 200))
            await bench.periods(rng.choice((0.1, 3)) * rng.random())
            xadc.measured = True
        for _ in range(PATIENCE + 4):
            await bench.anything(10)
            await bench.periods(1)
        await bench.is_up_to_date()


async def stops(dut):
    """The clock of the radio stops at any time, high or low, for long or short, and comes back. There are resets too, also just then."""
    bench = Bench(dut)
    xadc, rng = bench.xadc, bench.rng
    await bench.periods(4)
    for _ in range(60):
        await bench.anything(rng.randint(1, 100))
        await bench.periods(rng.random())
        resetting = cocotb.start_soon(bench.reset(rng.randint(1, 20))) if rng.random() < 0.4 else None
        for _ in range(rng.randint(1, 4)):
            bench.clock.stop()
            await bench.periods(rng.choice((0.02, 0.3, 5)) * rng.random())
            bench.clock.go_on()
            await bench.periods(rng.choice((0.02, 0.3)) * rng.random())
        if resetting:
            await resetting
        await bench.anything(rng.randint(1, 100))
        await bench.periods(2.5)
        await bench.is_up_to_date()
    assert len(xadc.rounds) > 200


async def measures(dut):
    """An XADC that measures: the lowest value is never above the one of now, and the highest never below"""
    bench = Bench(dut, 16276)
    xadc, rng = bench.xadc, bench.rng
    state = {**{address: 0x8000 for address in NOW}, **{address: 0x0000 for address in HIGHEST}, **{address: 0xFFFF for address in LOWEST}}

    async def measure():
        while True:
            for now, highest, lowest in zip(*KINDS):
                state[now] = min(max(state[now] + rng.randint(-0x100, 0x100), 0x1000), 0xE000)
                state[highest], state[lowest] = max(state[highest], state[now]), min(state[lowest], state[now])
                await Timer(rng.randint(1, 40) * XADC_CLOCK, "ps")

    xadc.source = state.get
    cocotb.start_soon(measure())
    dut.i_read_address.value = bench.base + 4
    count = 0
    while count < 200:
        before = count
        words = []
        for behind in (4, 1, 2, 3, 4):
            dut.i_read_address.value = bench.base + behind
            await RisingEdge(dut.i_radio_clk)
            await FallingEdge(dut.i_radio_clk)
            words.append(dut.o_read_data.value.to_unsigned())
        count = words[4]
        assert count >= before
        if words[0] == count > 0:
            for place in range(4):
                now, highest, lowest = (word >> 16 * place & 0xFFFF for word in words[1:4])
                assert lowest <= now <= highest, (place, now, highest, lowest)


parameterize_test(places, "registers")
parameterize_test(first_values, "full_period", limit_ms=40)
parameterize_test(reads_in_every_clock, "radio_clock", radio_period=16276)
parameterize_test(reads_in_every_clock, "any_clocks")
parameterize_test(held, "late", limit_ms=50)
parameterize_test(faults, "never", limit_ms=50)
parameterize_test(stops, "radio_stops", limit_ms=50)
parameterize_test(measures, "order")
