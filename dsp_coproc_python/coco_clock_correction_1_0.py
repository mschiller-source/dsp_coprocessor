# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The radio and the software around clock_correction_1_0, for its testbenches, and the checks of all that comes out

Everything is counted in clocks of the radio. `Bench.next` is one of them: it looks at the outputs, and gives the inputs for the edge at its end. So
sample number c is that in clock c, and N of a sample is c minus the first clock in which the path runs. Python models say what has to come out, from the
raw samples and from the number of the raw sample in the clock of each write. The clocks can have any relation, so nothing may depend on it.
"""
import random
from dataclasses import dataclass, field
from typing import Optional

import cocotb
import numpy as np
from cocotb.clock import Clock
from cocotb.triggers import Event, FallingEdge, Timer, ValueChange
from cocotb.utils import get_sim_time

from dsp_coproc_python.clock_correction_1_0 import ClockCorrection, Settings, is_allowed
from dsp_coproc_python.resampler_stream_1_0 import BEFORE, ONE

CHAN, CLKC = 96, 112
ON, SATURATED, STEPS, SIZE = CHAN, CHAN + 1, CHAN + 2, CHAN + 8
CORRECT, STATUS, STEP, APPLY, SNAPSHOT, CLEAR = CLKC, CLKC + 1, CLKC + 1, CLKC + 3, CLKC + 4, CLKC + 5
IN_USE, FIRST, WHOLE, FRACTION, SNAPSHOT_S, SNAPSHOT_N, SNAPSHOT_T, PPS_N, PPS_T, PPS_COUNT = range(CLKC + 2, CLKC + 12)
DSP_PERIOD = 5000    # ps
FASTEST = 16276      # ps: 61.44 MHz
LATEST = 100         # clocks: a sample comes at most so long after its time in a channelizer that gets one in every clock
EARLIEST = 60        # clocks: the registers in that channelizer. With a slow radio they take less than one, and then a block comes without pauses


class FreeClock:
    """With jitter, and it can stop for a while, high or low. The period (ps) can change. Clock of cocotb goes on beside a new one, even after its stop()"""

    def __init__(self, signal, period: int, jitter: int, rng: random.Random):
        self.signal, self.period, self.jitter, self.rng = signal, period, jitter, rng
        self.rising = []  # times
        self._go = Event()
        self._go.set()
        signal.value = 0
        cocotb.start_soon(self._run())

    async def _half(self, length: int):
        await Timer(length + self.rng.randint(-self.jitter, self.jitter), "ps")
        await self._go.wait()

    async def _run(self):
        await Timer(self.rng.randint(1, self.period), "ps")
        while True:
            self.signal.value = 1
            self.rising.append(get_sim_time("ps"))
            await self._half(self.period // 2)
            self.signal.value = 0
            await self._half(self.period - self.period // 2)

    async def stop(self, length: int):
        self._go.clear()
        await Timer(length, "ps")
        self._go.set()


@dataclass
class Path:
    """From one start of the path to the next stop"""
    begin: int                                    # the clock with raw sample 0
    start: Settings
    commands: list = field(default_factory=list)  # [(N in the clock of the write, Settings), ...]
    end: Optional[int] = None                     # the clock of the write that stops it
    power_saving: bool = False
    faulty: bool = False                          # something gets lost, so it ends by itself


@dataclass
class Registers:
    """What software sees, but for what the hardware decides when: see Bench._watch"""
    on: bool = False
    correct: bool = False
    power_saving: bool = False
    steps: list = None
    lower: list = field(default_factory=lambda: [0, 0, 0])
    step: int = 0
    settings: Settings = None
    status: int = 0      # the bits that only software clears
    starts: int = 0
    changes: int = 0
    change: tuple = (0, 0, ONE)  # S0, P0, step

    def begins(self):
        self.changes = 0
        self.change = (0, BEFORE * ONE, self.settings.step) if self.correct else (0, 0, ONE)


class Bench:
    def __init__(self, dut, period: int = None, jitter: int = 0, dsp_period: int = DSP_PERIOD, inside=None, power_saving: bool = False):
        # inside: clock_correction_1_0, if it is not the top. Some things depend on the clocks, and are taken from there
        # power_saving: what software wants after each reset, and with each switch()
        self.dut, self.inside, self.rng = dut, dut if inside is None else inside, random.Random(cocotb.RANDOM_SEED)
        self.power_saving, self.can_save = power_saving, str(dut.g_power_saving.value).lower() in ("1", "true")
        assert self.can_save or not power_saving
        self.model = ClockCorrection(int(dut.g_block.value))
        self.period, self.samples = self.model.period, self.model.channelizer.samples
        if period is None:
            period = round(1e6 / self.rng.uniform(5, 61.44)) if self.rng.random() < 0.5 else FASTEST
        dut._log.info(f"clock of the radio: {period} ps +- {jitter}, seed {cocotb.RANDOM_SEED}")
        self.first_steps = self.model.channelizer.steps
        self.registers = Registers()
        self._registers_after_reset()
        self.now, self.run, self.offset = 0, 0, self.rng.getrandbits(40)  # clock, i_run, i_time - clock
        self.source = self._samples()
        self.runs, self.offsets, self.sent = [], [], []  # i_run, i_time - clock and the raw sample in each clock
        self.found, self.paths = [], []                  # (clock, sample, time) of all that came out
        self.path, self.pending, self.reset = None, False, False
        self.toggle_at = None  # the clock in which i_run changes by itself, and so on
        self.most = [0, 0]     # samples in the two FIFOs
        self.write_now = None
        for name in ("i_write", "i_write_address", "i_write_data", "i_read_address", "i_sample", "i_time", "i_pps", "i_run"):
            getattr(dut, name).value = 0
        dut.i_radio_reset.value = 1
        self.clock = FreeClock(dut.i_radio_clk, period, jitter, self.rng)
        if dsp_period == DSP_PERIOD:
            Clock(dut.i_dsp_clk, dsp_period, unit="ps", period_high=(dsp_period + 1) // 2).start()
        else:  # it can change
            self.dsp_clock = FreeClock(dut.i_dsp_clk, dsp_period, 0, self.rng)
        cocotb.start_soon(self._look_at_second_fifo())

    async def _look_at_second_fifo(self):
        count = self.inside.dsp_word_count
        while True:
            await ValueChange(count)
            if count.value.is_resolvable:
                self.most[1] = max(self.most[1], int(count.value))

    def _registers_after_reset(self):
        self.registers = Registers(steps=list(self.first_steps), settings=Settings(tuple(self.first_steps)))

    def _samples(self, count: int = 1 << 16) -> np.ndarray:
        """Noise and a tone in each channel, as from an ADC with 12 bits. They begin again behind the end"""
        rng = np.random.default_rng(self.rng.getrandbits(32))
        signal = 1200 * (rng.standard_normal(count) + 1j * rng.standard_normal(count))
        for channel in self.model.channelizer.channels:
            turns = round((channel.frequency / self.model.channelizer.rate + rng.uniform(-0.4, 0.4) / channel.decimation) * count)
            signal += 2000 * np.exp(2j * np.pi * (turns / count * np.arange(count) + rng.random()))
        self.set_samples(np.stack([np.rint(part / 16).astype(np.int64) * 16 for part in (signal.real, signal.imag)]))
        return self.source

    def set_samples(self, source: np.ndarray):
        self.source = source.clip(-32768, 32767)
        self._words = ((self.source[0] & 0xFFFF) << 16 | self.source[1] & 0xFFFF).tolist()

    def raw(self, begin: int, end: int) -> np.ndarray:
        """(I, Q) of the samples in these clocks"""
        words = np.array(self.sent[begin:end], dtype=np.int64)
        return np.stack([(part & 0xFFFF ^ 0x8000) - 0x8000 for part in (words >> 16, words)])

    ############################################################################
    # One clock
    ############################################################################
    async def next(self, count: int = 1):
        for _ in range(count):
            await FallingEdge(self.dut.i_radio_clk)
            self._look()
            self._drive()
            self._watch()
            self.now += 1

    def _look(self):
        dut = self.dut
        self.most[0] = max(self.most[0], int(self.inside.raw_to_dsp.count.value))
        if dut.o_valid.value == 1:
            self.found.append((self.now, int(dut.o_sample.value), int(dut.o_time.value)))

    def _drive(self):
        dut, now = self.dut, self.now
        if self.toggle_at is not None and now >= self.toggle_at:
            self.run ^= 1
            lengths = (1, 2, self.rng.randint(1, 300), *[self.rng.randint(500, 4000)] * 3) if self.run else (1, 1, 2, self.rng.randint(1, 1500))
            self.toggle_at = now + self.rng.choice(lengths)
        self.sent.append(self._words[now % len(self._words)])
        dut.i_sample.value = self.sent[-1]
        dut.i_time.value = (now + self.offset) % (1 << 64)
        if not self.runs or self.runs[-1] != self.run:
            dut.i_run.value = self.run
        self.runs.append(self.run)
        self.offsets.append(self.offset)
        dut.i_radio_reset.value = int(self.reset)
        if self.write_now:
            dut.i_write.value, dut.i_write_address.value, dut.i_write_data.value = 1, *self.write_now
        elif self._wrote:
            dut.i_write.value = 0
        self._wrote = bool(self.write_now)

    _wrote = False

    def _watch(self):
        """Two things happen at a time that depends on the clocks: a start of the path, and the answer to an APPLY. Everything else follows from the writes"""
        registers = self.registers
        assert self.now == 0 or self.dut.o_power_saving.value == registers.power_saving, "o_power_saving"
        running = self.inside.running.value == 1
        if running and self.path is None:
            assert registers.on, "the path runs, but the channelizer is off"
            self.path = Path(self.now, registers.settings, power_saving=registers.power_saving)
            self.paths.append(self.path)
            path = self.inside.path
            assert path.power_saving.value == registers.power_saving and path.correct.value == registers.correct, "not as software wants it"
            registers.starts = (registers.starts + 1) % (1 << 16)
            registers.begins()
        elif self.path is not None:
            assert running, "the path stands still"
        if self.pending and self.inside.registers.pending.value == 0:
            self._changed()
        if self.write_now:
            self._written(*self.write_now)
        self.write_now = None
        if self.reset:
            self._stop()
            self._registers_after_reset()

    def _changed(self):
        """The answer to an APPLY is there"""
        self.pending = False
        number, position, step = self.expected_change()
        raw = self.now - self.path.begin
        assert position < raw * ONE, f"S0 = {number} cannot have happened with {raw} raw samples"
        self.registers.changes, self.registers.change = self.registers.changes + 1, (number, position, step)

    def expected_change(self) -> tuple:
        """S0, P0 and step of the last APPLY of this path"""
        changes = self.model.changes(self.path.start, self.path.commands)
        assert len(changes) == len(self.path.commands) + 1
        position = BEFORE * ONE
        for (number, settings), (following, _) in zip(changes, changes[1:]):
            position += (following - number) * settings.step
        return changes[-1][0], position, changes[-1][1].step

    def _stop(self):
        if self.path:
            self.path.end = self.now
        self.path, self.pending = None, False

    def _take(self, settings: Settings):
        """New settings: for the path that runs, or for the next start"""
        self.registers.settings = settings
        if self.path:
            self.path.commands.append((self.now - self.path.begin, settings))

    def _written(self, address: int, value: int):
        registers = self.registers
        if address == ON and bool(value & 1) != registers.on:
            registers.on = bool(value & 1)
            if self.pending and self.inside.registers.i_changed.value == 1:  # in the clock of this write: it still counts
                self._changed()
            self._stop()
        elif STEPS <= address < STEPS + 6:
            number, upper = divmod(address - STEPS, 2)
            if not upper:
                registers.lower[number] = value
                return
            registers.steps[number] = (value & 0xFFFF) << 32 | registers.lower[number]
            if not registers.correct:
                self._take(Settings(tuple(registers.steps)))
        elif address == CORRECT and (bool(value & 1), bool(value & 2)) != (registers.correct, registers.power_saving):
            good, possible = not value & 1 or is_allowed(registers.step), not self.run and (self.can_save or not value & 2)
            registers.status |= (not possible) << 5 | (not good) << 2
            if good and possible:
                registers.correct, registers.power_saving = bool(value & 1), bool(value & 2)
                registers.settings = Settings(tuple(registers.steps), registers.step if registers.correct else None)
                registers.begins()
                self._stop()
        elif address in (STEP, STEP + 1):
            shift = 32 * (address - STEP)
            registers.step = registers.step & ~(0xFFFFFFFF << shift) | value << shift
        elif address == APPLY and registers.correct:
            if self.pending:
                registers.status |= 1 << 7
            elif not is_allowed(registers.step):
                registers.status |= 1 << 2
            else:
                self.pending = self.path is not None
                self._take(Settings(tuple(registers.steps), registers.step))
                if not registers.on:
                    registers.begins()
        elif address == CLEAR:
            registers.status = 0

    ############################################################################
    # Software
    ############################################################################
    async def write(self, address: int, value: int = 0):
        self.write_now = (address, value & 0xFFFFFFFF)
        await self.next()

    async def switch(self, correct: bool):
        """The correction, on or off"""
        await self.write(CORRECT, correct | self.power_saving << 1)

    async def read(self, address: int) -> int:
        self.dut.i_read_address.value = address
        await self.next()
        await FallingEdge(self.dut.i_radio_clk)
        value = self.dut.o_read_data.value
        assert value.is_resolvable, f"address {address} gives {value}"
        value = int(value)
        # This clock has not been used up yet
        self._look()
        self._drive()
        self._watch()
        self.now += 1
        return value

    async def do_reset(self, clocks: int = 5):
        self.reset = True
        await self.next(clocks)
        self.reset = False
        if self.power_saving:
            await self.switch(False)

    async def write_oscillator(self, number: int, step: int):
        await self.write(STEPS + 2 * number, step & 0xFFFFFFFF)
        await self.write(STEPS + 2 * number + 1, step >> 32)

    async def write_step(self, step: int):
        await self.write(STEP, step & 0xFFFFFFFF)
        await self.write(STEP + 1, step >> 32)

    def random_step(self) -> int:
        """Of the resampler, as far from 1 as is allowed"""
        limit = 50 * ONE // 10**6
        return ONE + self.rng.choice((-limit, limit, 0, self.rng.randint(-limit, limit), self.rng.randint(-limit, limit)))

    async def new_oscillators(self):
        for number in self.rng.sample(range(3), self.rng.randint(1, 3)):
            await self.write_oscillator(number, self.rng.getrandbits(48))

    async def wait_for_start(self):
        for _ in range(200):
            if self.path:
                return
            await self.next()
        raise AssertionError("the path does not start")

    async def wait_for_change(self):
        for _ in range(2 * self.period + 400):
            if not self.pending:
                return
            await self.next()
        raise AssertionError("the APPLY does not happen")

    async def check_registers(self):
        """All that this bench knows. One after the other, so no write and no change of the steps may come between them"""
        registers = self.registers
        while self.pending:
            await self.next()
        assert await self.read(ON) == int.from_bytes(b"CHAN", "big") << 32 | 1 << 16 | 1
        assert await self.read(SATURATED) == registers.on
        assert [await self.read(STEPS + 2 * number) for number in range(3)] == registers.steps
        assert await self.read(SIZE) == self.period << 32 | self.samples
        assert await self.read(CLKC) == int.from_bytes(b"CLKC", "big") << 32 | 1 << 16 | 1
        status = await self.read(STATUS) & ~(1 << 6)
        expected = (registers.changes << 32 | registers.starts << 16 | self.can_save << 9 | registers.power_saving << 8 | registers.status | self.pending << 1
                    | registers.correct)
        assert status == expected, f"status {status:x}, not {expected:x}"
        number, position, step = registers.change
        values = [await self.read(address) for address in (IN_USE, FIRST, WHOLE, FRACTION)]
        assert values == [step, number, position >> 56, position & (ONE - 1)], f"{values}, not {registers.change}"

    ############################################################################
    # All that came out
    ############################################################################
    def check(self) -> int:
        """Each block of each path has the samples and times of the model, and comes when somebody wants it. How many whole ones there were"""
        found, place, whole = self.found, 0, 0
        for number, path in enumerate(self.paths):
            end = self.now if path.end is None else path.end
            begin = place
            while place < len(found) and found[place][0] <= end + 1:
                place += 1
            whole += self._check_path(path, end, found[begin:place])
            following = self.paths[number + 1].begin if number + 1 < len(self.paths) else self.now
            assert place == len(found) or found[place][0] > following, "samples from a path that has been stopped"
        assert place == len(found)
        self.dut._log.info(f"{len(self.paths)} starts, {whole} whole blocks, at most {self.most} samples in the FIFOs")
        return whole

    def expected(self, path: Path, end: int):
        """The model of a path up to a clock, without commands that come too late to be of any effect"""
        return self.model.model(*self.raw(path.begin, end + 1), path.start, path.commands)

    def _check_path(self, path: Path, end: int, found: list) -> int:
        stream, whole = self.expected(path, end), 0
        blocks, last = [], None
        for clock, sample, time in found:
            if path.start.step is None:
                time = (time - self.offsets[clock - 2] - path.begin - self.model.delay) % (1 << 64)
            block, after = divmod(time, self.period)
            assert after % 2 == 0, f"clock {clock}: {after} behind the beginning of a block"
            if last is None or block != last:
                assert after == 0 and (last is None or block > last), f"clock {clock}: sample {after // 2} of block {block} behind block {last}"
                blocks.append((block, []))
            else:
                assert after == 2 * len(blocks[-1][1]), f"clock {clock}: sample {after // 2} of block {block}, {len(blocks[-1][1])} should come"
            blocks[-1][1].append((clock, sample))
            last = block
            late = clock - path.begin - time - self.model.delay
            if path.start.step is None and not path.faulty:
                assert -self.samples - EARLIEST <= late <= LATEST, f"clock {clock}: the sample comes {late} clocks after its time"
        came = {block for block, _ in blocks}
        for block, part in blocks:
            assert 1 <= block <= len(stream.blocks), f"block {block}: it cannot be there yet"
            values = np.array([sample for _, sample in part])
            values = (values >> 16 ^ 0x8000) - 0x8000 + 1j * ((values & 0xFFFF ^ 0x8000) - 0x8000)
            different = np.flatnonzero(values != stream.blocks[block - 1][:len(values)])
            assert not len(different), f"block {block}: {len(different)} samples are different, the first one is {different[0]}. {path}"
            # It only ends early if somebody has stopped it
            clock = part[-1][0]
            if len(part) == self.samples:
                whole += 1
            elif not path.faulty or block != last:
                assert clock + 10 >= end or 0 in self.runs[clock:clock + 10], f"block {block} ends after {len(part)} samples, in clock {clock}"
        for block in set(range(1, len(stream.blocks) + 1)) - came if not path.faulty else ():
            # The longest time in which its first sample can come
            clock = path.begin + block * self.period + self.model.delay
            assert clock + LATEST >= end or 0 in self.runs[clock - self.period // 2 - 20:clock + LATEST], f"block {block} has not come"
        return whole
