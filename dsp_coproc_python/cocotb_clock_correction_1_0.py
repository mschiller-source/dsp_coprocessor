# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""clock_correction against its model, bit for bit, with clocks of any relation. coco_clock_correction_1_0 has the radio, the software and most checks"""
import cocotb
import numpy as np
from cocotb.triggers import FallingEdge, Timer
from cocotb.utils import get_sim_time
from vcst.utils import set_top_level

from dsp_coproc_python.clock_correction_1_0 import LIMIT, MARK
from dsp_coproc_python.coco_clock_correction_1_0 import (APPLY, CLEAR, CORRECT, DSP_PERIOD, FASTEST, FIRST, ON, PPS_COUNT, PPS_N, PPS_T, SATURATED,
                                                         SNAPSHOT, SNAPSHOT_N, SNAPSHOT_S, SNAPSHOT_T, STATUS, STEPS, Bench)
from dsp_coproc_python.coco_helpers_1_0 import parameterize_test
from dsp_coproc_python.resampler_stream_1_0 import BEFORE, BEHIND, ONE

set_top_level("clock_correction_1_0", "entity", "dsp_coproc")


def clocks_for(bench, dsp_clocks: int) -> int:
    """That many clocks of the other clock in clocks of the radio, but 5 blocks at least"""
    return max(5 * bench.period, min(dsp_clocks * 5 // 16, dsp_clocks * DSP_PERIOD // bench.clock.period))


async def some_whole_blocks(bench):
    """The path runs already. At least 3 whole blocks, whatever happened before"""
    bench.toggle_at, bench.run = None, 1
    await bench.next(4 * bench.period + bench.model.delay)


async def every_register(dut):
    bench = Bench(dut)
    rng = bench.rng
    await bench.do_reset()
    await bench.check_registers()  # off after a reset, with the first frequencies
    assert dut.o_on.value == 0
    # Those of others on the same bus
    for address in (0, 7, 65, 95, 105, 111, 124, 255):
        await bench.write(address, 0xFFFFFFFF)
        assert await bench.read(address) == 0
    for address in (STEPS + 1, STEPS + 3, STEPS + 5):
        assert await bench.read(address) == 0
    await bench.check_registers()
    # A step is only there when both parts are
    for number in range(3):
        before = list(bench.registers.steps)
        await bench.write(STEPS + 2 * number, rng.getrandbits(32))
        assert await bench.read(STEPS + 2 * number) == before[number]
        await bench.write(STEPS + 2 * number + 1, rng.getrandbits(32))
        await bench.check_registers()

    # Nobody has written a step of the resampler yet, so it is not allowed. Neither are those that are too far from 1
    await bench.write(CORRECT, 1)
    assert await bench.read(STATUS) == 1 << 2
    for step, good in ((ONE - LIMIT - 1, False), (ONE + LIMIT + 1, False), (0, False), ((1 << 64) - 1, False), (ONE - LIMIT, True), (ONE + LIMIT, True)):
        await bench.write_step(step)
        await bench.write(CLEAR)
        await bench.write(APPLY)  # nothing happens while it is off
        await bench.check_registers()
        await bench.write(CORRECT, 1)
        assert await bench.read(STATUS) & 0xFF == (1 if good else 4)
        await bench.check_registers()
        await bench.write(CORRECT, 1)  # it is on already
        await bench.check_registers()
        await bench.write(CORRECT, 0)
        await bench.check_registers()

    # Not while somebody takes samples: neither on nor off
    await bench.write_step(bench.random_step())
    for value in (1, 0):
        bench.run = 1
        await bench.write(CORRECT, value)
        assert await bench.read(STATUS) & 0xFF == 1 << 5 | (1 - value)
        bench.run = 0
        await bench.check_registers()
        await bench.write(CLEAR)
        await bench.write(CORRECT, value)
        await bench.check_registers()
    # The step that waits does not matter when it is switched off
    await bench.write(CORRECT, 1)
    await bench.write_step(0)
    await bench.write(CORRECT, 0)
    assert await bench.read(STATUS) & 0xFF == 0

    # APPLY without a channelizer: at once, for the next start
    await bench.write_step(ONE + 5)
    await bench.write(CORRECT, 1)
    await bench.new_oscillators()
    await bench.write_step(ONE - 7)
    await bench.write(APPLY)
    await bench.check_registers()
    assert await bench.read(FIRST - 1) == ONE - 7
    await bench.write_step(ONE + 9)  # without APPLY
    await bench.write_oscillator(1, 12345)
    await bench.write(ON, 1)
    await bench.wait_for_start()
    await bench.next(2)
    await bench.check_registers()
    assert dut.o_on.value == 1 and bench.registers.change == (0, BEFORE * ONE, ONE - 7)
    # Two APPLYs one after the other, and one that is not allowed
    await bench.write(APPLY)
    await bench.write(APPLY)
    assert await bench.read(STATUS) & 0xFF == 0b10000011
    await bench.wait_for_change()
    await bench.check_registers()
    await bench.write_step(ONE + LIMIT + 1)
    await bench.write(APPLY)
    assert await bench.read(STATUS) & 0xFF == 0b10000101
    await bench.write(CLEAR)
    await bench.check_registers()
    # Switched off and on again with the channelizer on: a new start each time, but not without a change
    starts = bench.registers.starts
    for value in (1, 0, 0, 1):
        await bench.write_step(bench.random_step())
        await bench.write(CORRECT, value)
        await bench.next(5)
        await bench.wait_for_start()
        await bench.next(2)
        await bench.check_registers()
    assert bench.registers.starts == starts + 2
    # An APPLY that has not happened yet is used by the next start
    await bench.write_step(ONE + 77)
    await bench.write(APPLY)
    await bench.write_step(ONE + 78)
    await bench.write(ON, 0)
    await bench.next(rng.randrange(5))
    await bench.write(ON, 1)
    await bench.wait_for_start()
    await bench.next(2)
    await bench.check_registers()
    assert bench.registers.change == (0, BEFORE * ONE, ONE + 77)
    await bench.do_reset(1)
    await bench.check_registers()
    assert dut.o_on.value == 0


async def many_starts(dut):
    """Settings that are written in any clock around a start. The path has the last ones before raw sample 0 goes in, however long they take to get there

    What it does with them is for the other tests. This one looks into the path, so that a start takes some clocks and not some blocks.
    """
    bench = Bench(dut, jitter=100)
    rng = bench.rng
    await bench.do_reset()
    for _ in range(300):
        await bench.write(ON, 0)
        await bench.next(rng.randrange(20))
        await bench.write(CORRECT, 0)  # without the correction each write is a word of its own on its way to the path
        await bench.write_step(bench.random_step())
        await bench.new_oscillators()
        if rng.randrange(2):
            await bench.write(CORRECT, 1)
        await bench.next(rng.choice((0, 0, rng.randrange(8))))
        await bench.write(ON, 1)
        # Some more until it runs
        for _ in range(rng.randrange(4)):
            await bench.next(rng.randrange(6))
            if bench.path:
                break
            if rng.randrange(2):
                await bench.write_oscillator(rng.randrange(3), rng.getrandbits(48))
            else:
                await bench.write(CORRECT, rng.randrange(2))
        await bench.wait_for_start()
        path, start = dut.path, bench.path.start
        if bench.path.commands:
            continue  # written behind raw sample 0
        assert int(path.correct.value) == (start.step is not None)
        assert int(path.phase_steps.value) == sum(step << 48 * number for number, step in enumerate(start.steps)), "other steps of the oscillators"
        assert start.step is None or int(path.step.value) == start.step, "another step of the resampler"


async def random_time(bench):
    await bench.next(bench.rng.choice((bench.rng.randrange(20), bench.rng.randrange(200), bench.rng.randrange(2 * bench.period))))


async def without_correction(dut):
    """The frequencies change while it runs, somebody starts and stops at any time, and software sets the time"""
    bench = Bench(dut, jitter=200)
    await bench.do_reset()
    await bench.write(ON, 1)
    await bench.wait_for_start()
    bench.toggle_at = 0
    while bench.now < clocks_for(bench, 60000):
        what = bench.rng.choice(("any", "last", "last", "last", "time"))
        if what == "any":
            await bench.new_oscillators()
        elif what == "last":
            # At the last raw sample that has an effect on the next block, or one behind it
            block = (bench.now - bench.path.begin) // bench.period + 1
            write = bench.path.begin + block * bench.period - MARK - 1 + bench.rng.randrange(2)
            await bench.write(STEPS, bench.rng.getrandbits(32))
            if bench.now < write:
                await bench.next(write - bench.now)
            await bench.write(STEPS + 1, bench.rng.getrandbits(16))
        else:
            bench.offset = bench.rng.getrandbits(64)
        await random_time(bench)
    await some_whole_blocks(bench)
    await bench.check_registers()
    assert bench.check() > 2


async def with_correction(dut):
    """The same with it. All steps change at S0, which is in the registers with P0"""
    bench = Bench(dut, jitter=200)
    await bench.do_reset()
    await bench.new_oscillators()
    await bench.write_step(bench.random_step())
    await bench.write(CORRECT, 1)
    await bench.write(ON, 1)
    await bench.wait_for_start()
    bench.toggle_at = 0
    while bench.now < clocks_for(bench, 60000) or bench.registers.changes < 2:
        await bench.new_oscillators()
        await bench.write_step(bench.random_step())
        await random_time(bench)
        bench.offset = bench.rng.getrandbits(64)
        await bench.write(APPLY)
        if bench.rng.randrange(2):
            await bench.write_step(bench.random_step())  # the next one can be written before the change has happened
        await bench.wait_for_change()
        await bench.check_registers()
    await some_whole_blocks(bench)
    assert bench.check() > 2


async def at_the_boundary(dut):
    """An APPLY just before it is too late for a block, and just after that. The number of the raw sample decides, and nothing else

    Here the last corrected sample of the block before is the second one that has the same raw sample as its newest one. The resampler decides on it before
    or after the next raw sample gets there, from one time to the next. The first two steps bring it to that: 40 ppm too much for a block, and then
    a bit more than that too little.
    """
    bench = Bench(dut, period=FASTEST + cocotb.RANDOM_SEED % 1000, jitter=2000)
    await bench.do_reset()
    period = bench.period
    more = ONE * 40 // 10**6
    first, second = ONE + more, ONE - 2 * more * period // (2 * period - 3)
    last = BEFORE * ONE + period * first + (period - 1) * second  # the position of the last corrected sample before 2 * period
    assert last // ONE == (last - second) // ONE
    marks = [last // ONE + BEHIND + late for late in (-1, 0, 0, 1, 1, 1, 1, 2)]
    bench.rng.shuffle(marks)
    for mark in marks:
        await bench.write_step(first)
        await bench.write(CORRECT, 1)
        await bench.write(ON, 1)
        await bench.wait_for_start()
        await bench.write_step(second)
        await bench.write(APPLY)
        await bench.wait_for_change()
        assert bench.registers.change[0] == period
        await bench.new_oscillators()
        await bench.write_step(bench.random_step())
        await bench.next(bench.path.begin + mark - MARK - 1 - bench.now)
        await bench.write(APPLY)
        await bench.wait_for_change()
        await bench.next(2)
        assert bench.registers.change[0] == period * (2 if mark <= last // ONE + BEHIND else 3)
        await bench.check_registers()
        await bench.write(ON, 0)
        await bench.write(CORRECT, 0)


async def anything(dut):
    """All of it at any time, with resets and with a clock of the radio that stands still for a while"""
    bench = Bench(dut, jitter=300)
    rng = bench.rng
    await bench.do_reset()
    await bench.write_step(bench.random_step())
    bench.toggle_at = 0
    pulses = cocotb.start_soon(random_pulses(dut, rng))
    while bench.now < clocks_for(bench, 110000) or len(bench.paths) < 4:
        what = rng.choice(("on", "on", "on", "off", "correct", "correct", "correct", "oscillators", "step", "apply", "apply", "snapshot", "clear", "time", "stop",
                           "reset", "check"))
        if what in ("on", "off"):
            await bench.write(ON, int(what == "on"))
        elif what == "correct":
            if rng.randrange(4):  # or it is refused most of the time
                bench.run, bench.toggle_at = 0, bench.now + 5
            await bench.write(CORRECT, rng.randrange(2))
        elif what == "oscillators":
            await bench.new_oscillators()
        elif what == "step":
            await bench.write_step(bench.random_step() if rng.randrange(8) else rng.getrandbits(64))
        elif what == "apply":
            await bench.write(APPLY)
        elif what == "snapshot":
            await bench.write(SNAPSHOT)
        elif what == "clear":
            await bench.write(CLEAR)
        elif what == "time":
            bench.offset = rng.getrandbits(64)
        elif what == "stop":
            cocotb.start_soon(bench.clock.stop(rng.randint(1, 20) * rng.randint(1, 20 * bench.clock.period)))
        elif what == "reset" and rng.randrange(3) == 0:
            await bench.do_reset(rng.choice((1, 2, 30)))
        elif what == "check":
            if bench.path is None and bench.registers.on:
                await bench.wait_for_start()
                await bench.next(2)
            await bench.check_registers()
        if rng.randrange(5) == 0:
            await bench.next(rng.randrange(2 * bench.period, 4 * bench.period))  # long enough for some blocks
        elif rng.randrange(2):
            await bench.next(rng.choice((rng.randrange(20), rng.randrange(200), rng.randrange(bench.period))))
    pulses.cancel()
    bench.check()
    assert max(bench.most) < 64


async def random_pulses(dut, rng):
    while True:
        await Timer(rng.randrange(1, 20000000), "ps")
        dut.i_pps.value = 1
        await Timer(rng.randrange(1, 2000000), "ps")
        dut.i_pps.value = 0


async def full_fifos(dut):
    """How full the FIFOs get: at the highest rate, with the radio 100 ppm too fast, the other clock 100 ppm too slow, and steps as far from 1 as is
    allowed. And with slow clocks of the radio: then the second FIFO gets full, and the channelizer waits for it"""
    fastest = FASTEST - 4  # 248 ppm above 61.44 MHz, against the exact 200 MHz. The periods are whole numbers of ps
    bench = Bench(dut, period=fastest)
    await bench.do_reset()
    for period, steps in ((fastest, (ONE - LIMIT, ONE + LIMIT, None)), (bench.rng.randint(31000, 45000), (ONE - LIMIT,)), (200000, (None,))):
        bench.clock.period = period
        for step in steps:
            bench.most = [0, 0]
            await bench.write(ON, 0)
            bench.run = 0
            if step:
                await bench.write_step(step)
            await bench.write(CORRECT, int(step is not None))
            bench.run = 1
            await bench.write(ON, 1)
            await bench.next(bench.model.delay + 2 * bench.period)
            if step:  # to the other end
                await bench.write_step(2 * ONE - step)
                await bench.write(APPLY)
                await bench.next(3 * bench.period)
            dut._log.info(f"{period} ps, step {(step or ONE) / ONE - 1:+.6f}: at most {bench.most} samples in the FIFOs")
            assert bench.most[0] <= 16 and bench.most[1] <= (16 if period < FASTEST else 56)
    assert bench.check() > 9
    assert await bench.read(STATUS) & 0xFE == 0


async def too_slow(dut):
    """The other clock is too slow, so samples get lost. All that comes out is right nevertheless, and then nothing comes any more, until the next start"""
    bench = Bench(dut, period=FASTEST, dsp_period=DSP_PERIOD + 1)
    for correct in bench.rng.sample((True, False), 2):
        # With the correction the first FIFO overflows, as each sample needs 2 clocks. Without it a block is not read before the next one is there
        slow = 12000 if correct else 7400
        bench.dsp_clock.period = slow
        await bench.do_reset()
        assert bench.dsp_clock.rising[-1] - bench.dsp_clock.rising[-2] == slow
        await bench.write_step(bench.random_step())
        await bench.write(CORRECT, int(correct))
        bench.run = 1
        await bench.write(ON, 1)
        await bench.wait_for_start()
        bench.path.faulty, before = True, len(bench.found)
        for _ in range(8 * bench.period):
            await bench.next()
            if dut.fault.value == 1:
                break
        assert await bench.read(STATUS) & 0xFF == 1 << 3 | int(correct)
        found = len(bench.found)
        came = found - before
        dut._log.info(f"correction {correct}: samples are lost after {bench.now - bench.path.begin} clocks, {came} have come out")
        assert came == 0 if correct else came > 0
        await bench.write(CLEAR)  # does not clear this one
        await bench.next(2 * bench.period)
        assert await bench.read(STATUS) & 0xFF == 1 << 3 | int(correct) and len(bench.found) == found
        await bench.write(ON, 0)
        assert await bench.read(STATUS) & 0xFF == 1 << 3 | int(correct)
        bench.dsp_clock.period = DSP_PERIOD
        await bench.next(3)
        await bench.write(ON, 1)
        await bench.wait_for_start()
        assert await bench.read(STATUS) & 0xFF == int(correct)
        await bench.next(bench.model.delay + 2 * bench.period)
        bench.run = 0
        assert bench.check() >= 1
        assert await bench.read(STATUS) & 0xFF == int(correct)


class DspTime:
    """What T, in steps of 5 ns, is at a time, from one look at it. The clock may not stop"""

    def __init__(self, dut):
        self.dut = dut

    async def look(self):
        await FallingEdge(self.dut.i_dsp_clk)
        self.edge = get_sim_time("ps") + DSP_PERIOD // 2  # the next one
        self.value = 5 * int(self.dut.times.ticks.value) + int(self.dut.times.fifth.value)

    def at(self, time: int) -> int:
        """In the clock that ends with the first edge behind this time"""
        return self.value - (self.edge - time - 1) // DSP_PERIOD


async def one_pulse(bench, dsp_time) -> tuple:
    """A PPS at any time, except exactly at an edge. Some are too short for the clock of the radio, and some come while that stands still. (time, width)"""
    rng, period = bench.rng, bench.clock.period
    await Timer(rng.randrange(1, 2 * period), "ps")
    if rng.randrange(4) == 0:
        cocotb.start_soon(bench.clock.stop(rng.randrange(1, 30 * period)))
        await Timer(rng.randrange(1, 3 * period), "ps")
    while (dsp_time.edge - get_sim_time("ps")) % DSP_PERIOD == 0:
        await Timer(1, "ps")
    time = get_sim_time("ps")
    width = rng.randrange(DSP_PERIOD + 1, 3 * DSP_PERIOD) if rng.randrange(4) == 0 else rng.randrange(3, 10) * period
    bench.dut.i_pps.value = 1
    await Timer(width, "ps")
    bench.dut.i_pps.value = 0
    return time, width


async def counters(dut):
    """N and T at the edges of a PPS and at a SNAPSHOT, from the times of the clocks. They may not depend on the crossings, not by one clock"""
    bench = Bench(dut, jitter=100)
    rng, dsp_time = bench.rng, DspTime(dut)
    await bench.do_reset()
    await dsp_time.look()
    await bench.write(ON, 1)
    pulses, exact, snapshots, with_numbers = 0, 0, 0, 0
    behind = {True: [], False: []}  # raw samples from S to N
    for _ in range(60):
        what = rng.randrange(6)
        if what == 0 or (bench.path is None and rng.randrange(2)):
            await bench.write(ON, rng.randrange(4) > 0)
            await bench.next(rng.choice((0, 40)))
        elif what == 1:
            await bench.write_step(bench.random_step())
            await bench.write(CORRECT, rng.randrange(2))
            await bench.next(rng.choice((0, 40)))
        await bench.next(rng.randrange(60))

        # Each clock of the radio has to go through bench.next, as that counts them
        pulse = cocotb.start_soon(one_pulse(bench, dsp_time))
        while not pulse.done():
            await bench.next()
        time, width = pulse.result()
        await bench.next(20)
        pulses += 1
        assert len(bench.clock.rising) == bench.now - 1  # so clock number c ends with edge number c
        clock = next(number for number, rising in enumerate(bench.clock.rising) if rising >= time)
        path = next((path for path in bench.paths if path.begin <= clock and (path.end is None or clock <= path.end)), None)
        count, n, t = await bench.read(PPS_COUNT), await bench.read(PPS_N), await bench.read(PPS_T)
        assert count & 0xFFFFFFFF == pulses, f"{count & 0xFFFFFFFF} edges, not {pulses}"
        assert 5 * t + (count >> 32) == dsp_time.at(time), f"T is {5 * t + (count >> 32)}, not {dsp_time.at(time)}"
        expected = clock - path.begin if path else 0
        if (path and path.end is not None) or {time, time + width} & set(bench.clock.rising[clock:]):
            pass  # it has just stopped, or nobody can say what the register takes
        elif bench.clock.rising[clock] < time + width:
            exact += 1
            assert n == expected, f"N is {n}, not {expected}"
        else:
            assert abs(n - expected) <= 3 or expected < 10, f"N is {n}, and not close to {expected}, for a pulse that is too short"

        # SNAPSHOT, in some cases with a stop of the path right after it
        time, clock, path = get_sim_time("ps"), bench.now, bench.path
        await bench.write(SNAPSHOT)
        path = path or bench.path  # it can begin in this clock
        if rng.randrange(3) == 0:
            await bench.write(SNAPSHOT)  # without effect
        stops = rng.randrange(4) == 0
        if stops:
            await bench.write(ON, 0)
        for _ in range(20):
            if not await bench.read(STATUS) & 1 << 6:
                break
        else:
            raise AssertionError("the SNAPSHOT stays pending")
        s, n, t = [await bench.read(address) for address in (SNAPSHOT_S, SNAPSHOT_N, SNAPSHOT_T)]
        snapshots += 1
        assert dsp_time.at(time) <= 5 * t + 4 and 5 * t <= dsp_time.at(time + 4 * bench.clock.period + 8 * DSP_PERIOD), "T of the SNAPSHOT"
        if path is None or (stops and (s, n) == (0, 0)):
            assert (s, n) == (0, 0)
            continue
        with_numbers += 1
        assert n == clock - path.begin, f"N is {n} at the SNAPSHOT, not {clock - path.begin}"
        if path.start.step is None:
            assert n - 40 <= s <= n + 5, f"S is {s} and N {n}"
        else:
            position = BEFORE + s * path.start.step / ONE
            assert s == 0 or n - 120 <= position <= n + 5, f"S is {s} and N {n}"
        if s:
            behind[path.start.step is not None].append(n - s)
    dut._log.info(f"{pulses} pulses, {exact} with an exact N. {snapshots} SNAPSHOTs, {with_numbers} while the path runs. "
                  f"S is behind N by {sorted(behind[False])} without the correction, and {sorted(behind[True])} with it")
    assert exact > 10 and with_numbers > 5


async def snapshot_and_reset(dut):
    """A reset ends it: nothing from before it comes afterwards. That also helps if an answer never comes. Only a fault could do that, but then no SNAPSHOT
    would work until the FPGA is loaded again"""
    bench = Bench(dut, jitter=100)

    async def snapshot_works():
        await bench.write(ON, 1)
        await bench.wait_for_start()
        await bench.next(20)
        clock = bench.now
        await bench.write(SNAPSHOT)
        await bench.next(20)
        assert await bench.read(STATUS) >> 6 & 1 == 0, "the SNAPSHOT stays pending"
        assert await bench.read(SNAPSHOT_N) == clock - bench.path.begin and await bench.read(SNAPSHOT_T) > 0

    await bench.do_reset()
    for wait in range(12):
        await snapshot_works()
        await bench.write(SNAPSHOT)
        await bench.next(wait)
        await bench.do_reset(1)
        await bench.next()
        assert await bench.read(STATUS) >> 6 & 1 == 0, "a SNAPSHOT from before the reset is still pending"
        await bench.next(20)
        assert [await bench.read(address) for address in (SNAPSHOT_S, SNAPSHOT_N, SNAPSHOT_T)] == [0, 0, 0], "an answer from before the reset"

    async def lose_answer():
        """A 1 written into `pending` would not do. In GHDL a bit that is written from outside stays until the design gives it another value than it gave it
        before, so the 0 of a reset does nothing if there was a 0. Here the design itself has set both bits that have to change."""
        while dut.times.answer_valid.value != 1:
            await FallingEdge(dut.i_dsp_clk)
        dut.times.answer_valid.value = 0

    losing = cocotb.start_soon(lose_answer())
    for _ in range(2):  # the second one is without effect
        await bench.write(SNAPSHOT)
        await bench.next(50)
        assert losing.done() and await bench.read(STATUS) >> 6 & 1 == 1, "the answer is not lost"
    await bench.do_reset(1)
    await snapshot_works()


async def end_of_a_change(dut):
    """The channelizer is switched off, or there is a short reset, while the answer to an APPLY is on its way. Then it does not count any more, and nothing of it
    gets into the registers"""
    bench = Bench(dut)

    async def begin():
        await bench.write(ON, 0)
        await bench.write(CORRECT, 0)
        await bench.write_step(ONE)
        await bench.write(CORRECT, 1)
        await bench.write(ON, 1)
        await bench.wait_for_start()
        await bench.write_step(ONE + ONE // 10**5)
        await bench.next(bench.path.begin + 20 - bench.now)
        await bench.write(APPLY)

    await bench.do_reset()
    await begin()
    clocks = 0
    while bench.inside.registers.i_changed.value == 0:
        await bench.next()
        clocks += 1
    seen = set()
    for early in range(-1, 6):
        for reset in (0, 1, 2):
            await begin()
            await bench.next(clocks - early)
            await (bench.do_reset(reset) if reset else bench.write(ON, 0))
            seen.add(bench.registers.changes)
            await bench.next(30)
            await bench.check_registers()
    assert seen == {0, 1}, "always too early or always too late"


async def too_large(dut):
    """Results that do not fit into 16 bits: a channel says so, and so does the resampler. Both are remembered until software asks to forget it"""
    bench = Bench(dut, period=FASTEST)
    await bench.do_reset()
    # A square wave in I and Q with the frequency of channel 2. Behind each edge the filters of the resampler go beyond it
    channel = bench.model.channelizer.channels[2]
    turning = np.exp(2j * np.pi * round(channel.frequency / bench.model.channelizer.rate * 65536) / 65536 * np.arange(65536))
    loud = np.stack([np.where(part >= 0, 32767, -32768) for part in (turning.real, turning.imag)])
    quiet = bench.source // 4
    for correct in (0, 1):
        await bench.write_step(ONE + LIMIT)
        await bench.write(CORRECT, correct)
        bench.set_samples(loud)
        await bench.write(ON, 1)
        await bench.wait_for_start()
        await bench.next(bench.model.delay + 2 * bench.period)
        assert await bench.read(SATURATED) == 1  # samples that nobody takes do not count, only what the resampler does
        assert await bench.read(STATUS) & 0xFF == correct | correct << 4
        bench.run = 1
        await bench.next(2 * bench.period)
        assert await bench.read(SATURATED) == 1 | 1 << 8 + 2
        assert bench.check() >= 1
        # Quiet, until the loud samples are all out
        bench.set_samples(quiet)
        await bench.next(bench.model.delay + 2 * bench.period)
        await bench.write(SATURATED)
        await bench.write(CLEAR)
        await bench.next(bench.period)
        assert await bench.read(SATURATED) == 1 and await bench.read(STATUS) & 0xFF == correct
        assert bench.check() >= 4
        bench.run = 0
        await bench.write(ON, 0)
        await bench.next(5)


async def whole_blocks(dut):
    """Blocks as in the radio, and a change of the steps"""
    bench = Bench(dut, period=FASTEST, jitter=100)
    await bench.do_reset()
    await bench.write_step(bench.random_step())
    await bench.write(CORRECT, 1)
    bench.run = 1
    await bench.write(ON, 1)
    await bench.wait_for_start()
    await bench.next(bench.period + 100)
    await bench.write_step(bench.random_step())
    await bench.new_oscillators()
    await bench.write(APPLY)
    await bench.next(bench.model.delay + 2 * bench.period + 500)
    await bench.check_registers()
    assert bench.registers.change[0] == 2 * bench.period
    assert bench.check() == 2


parameterize_test(every_register, "registers", limit_ms=30)
parameterize_test(many_starts, "starts", limit_ms=30)
parameterize_test(without_correction, "off", limit_ms=30)
parameterize_test(with_correction, "on", limit_ms=30)
parameterize_test(at_the_boundary, "just_in_time", limit_ms=30)
parameterize_test(anything, "random", limit_ms=30)
parameterize_test(full_fifos, "fifos", limit_ms=30)
parameterize_test(too_slow, "overflow", limit_ms=30)
parameterize_test(counters, "pps_and_snapshot", limit_ms=30)
parameterize_test(snapshot_and_reset, "reset_in_a_snapshot", limit_ms=30)
parameterize_test(end_of_a_change, "end_while_it_changes", limit_ms=30)
parameterize_test(too_large, "saturated", limit_ms=30)
parameterize_test(whole_blocks, "blocks", limit_ms=30)
