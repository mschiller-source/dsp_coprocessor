# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The registers of the channelizer"""
import random

import cocotb
import numpy as np
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge
from vcst.utils import set_top_level

from dsp_coproc_python.channelizer_1_0 import gnss_channelizer
from dsp_coproc_python.coco_helpers_1_0 import parameterize_test

set_top_level("channelizer_registers_1_0", "entity", "dsp_coproc")

BASE, BLOCK = 96, 64
CONTROL, CLEAR, STEP, SIZE = 0, 1, 2, 8  # behind BASE


class Bench:
    def __init__(self, dut):
        self.dut, self.channelizer = dut, gnss_channelizer(BLOCK)
        self.sent, self.found = [], []  # wide samples since the reset, and (number of the clock, sample)
        dut.i_reset.value, dut.i_run.value, dut.i_write.value, dut.i_sample.value = 1, 0, 0, 0
        dut.i_write_address.value, dut.i_write_data.value, dut.i_read_address.value = 0, 0, 0
        Clock(dut.i_clk, 16, unit="ns").start()

    async def clocks(self, samples):
        for sample in samples:
            self.dut.i_sample.value = (int(sample.real) & 0xFFFF) << 16 | int(sample.imag) & 0xFFFF
            await FallingEdge(self.dut.i_clk)
            self.sent.append(sample)
            if self.dut.o_valid.value == 1:
                value = self.dut.o_sample.value.to_unsigned()
                self.found.append((len(self.sent), complex(*((part ^ 0x8000) - 0x8000 for part in (value >> 16, value & 0xFFFF)))))

    async def reset(self):
        self.dut.i_reset.value = 1
        await self.clocks(np.zeros(5, complex))
        self.dut.i_reset.value = 0
        self.sent, self.found = [], []

    async def write(self, address: int, value: int):
        self.dut.i_write.value, self.dut.i_write_address.value, self.dut.i_write_data.value = 1, address, value
        await self.clocks([0j])
        self.dut.i_write.value = 0

    async def read(self, address: int) -> int:
        self.dut.i_read_address.value = address
        await self.clocks([0j])
        return self.dut.o_read_data.value.to_unsigned()

    async def steps(self) -> list:
        return [await self.read(BASE + STEP + 2 * number) for number in range(3)]


async def every_register(dut):
    bench, rng = Bench(dut), random.Random(cocotb.RANDOM_SEED)
    await bench.reset()
    defaults = bench.channelizer.steps
    assert await bench.read(BASE) == int.from_bytes(b"CHAN", "big") << 32 | 1 << 16
    assert await bench.read(BASE + SIZE) == bench.channelizer.period << 32 | bench.channelizer.samples
    assert await bench.read(BASE + 1) == 0 and dut.o_on.value == 0  # off after a reset
    assert await bench.steps() == defaults
    # Those of others on the same bus
    for address in (0, 7, 65, BASE - 1, BASE + 9, 255):
        await bench.write(address, 0xFFFFFFFF)
        assert await bench.read(address) == 0
    assert await bench.steps() == defaults and await bench.read(BASE + 1) == 0
    # A step is only used when both parts are there
    new = [rng.randrange(1 << 48) for _ in range(3)]
    for number, step in enumerate(new):
        await bench.write(BASE + STEP + 2 * number, step & 0xFFFFFFFF)
        assert await bench.steps() == new[:number] + defaults[number:]
        await bench.write(BASE + STEP + 2 * number + 1, step >> 32)
        assert await bench.steps() == new[:number + 1] + defaults[number + 1:]
    await bench.write(BASE, 1)
    assert await bench.read(BASE + 1) == 1 and dut.o_on.value == 1
    await bench.reset()
    assert await bench.steps() == defaults and await bench.read(BASE + 1) == 0 and dut.o_on.value == 0


async def on_and_off(dut):
    """Nothing comes out while it is off. When it is switched on it begins as after a reset, with the frequencies of the registers"""
    bench, rng = Bench(dut), random.Random(cocotb.RANDOM_SEED)
    await bench.reset()
    dut.i_run.value = 1
    channelizer = bench.channelizer
    noise = np.random.default_rng(cocotb.RANDOM_SEED)
    signal = lambda count: np.rint(1500 * (noise.standard_normal(count) + 1j * noise.standard_normal(count)))  # noqa: E731
    await bench.clocks(signal(channelizer.delay + 2 * channelizer.period))
    assert not bench.found
    channelizer.steps = [rng.randrange(1 << 48) for _ in range(3)]
    for number, step in enumerate(channelizer.steps):
        await bench.write(BASE + STEP + 2 * number, step & 0xFFFFFFFF)
        await bench.write(BASE + STEP + 2 * number + 1, step >> 32)
    for blocks in (2, 1):
        await bench.write(BASE, 1)
        await bench.clocks([0j])  # the reset ends a clock later
        bench.sent, bench.found = [], []
        # It is switched off in the middle of a block
        await bench.clocks(signal(channelizer.delay + (blocks + 1) * channelizer.period + rng.randrange(channelizer.period)))
        await bench.write(BASE, 0)
        await bench.clocks(signal(2))
        count = len(bench.found)
        await bench.clocks(signal(rng.randrange(3 * channelizer.period)))
        assert len(bench.found) == count
        sent, found = np.array(bench.sent), np.array([value for _, value in bench.found])
        expected = channelizer.model(sent.real, sent.imag)[:blocks]
        assert len(expected) == blocks and count >= blocks * channelizer.samples
        assert np.array_equal(found[:blocks * channelizer.samples], np.concatenate(expected))


async def too_large(dut):
    """A channel that was saturated is remembered until software asks to forget it"""
    bench = Bench(dut)
    await bench.reset()
    channelizer, channel = bench.channelizer, 2
    dut.i_run.value = 1
    await bench.write(BASE, 1)
    turning = 32000 * np.exp(2j * np.pi * channelizer.channels[channel].frequency / channelizer.rate * np.arange(channelizer.delay + 2 * channelizer.period))
    await bench.clocks(np.rint(turning))
    dut.i_run.value = 0
    assert await bench.read(BASE + 1) == 1 | 1 << 8 + channel
    await bench.write(BASE + CLEAR, 0)
    assert await bench.read(BASE + 1) == 1


parameterize_test(every_register, "registers")
parameterize_test(on_and_off, "off")
parameterize_test(too_large, "saturated")
