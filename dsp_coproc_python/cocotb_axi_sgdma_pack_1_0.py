# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""axi_sgdma_pack: rounding, saturation and flags, which a loopback never shows because 16-bit samples
come back exactly as they went in"""
import random
from fractions import Fraction

import cocotb
from cocotb.triggers import FallingEdge, with_timeout
from cocotbext.axi import AxiStreamBus, AxiStreamFrame, AxiStreamSource
from vcst.utils import set_top_level

from dsp_coproc_python.coco_helpers_1_0 import parameterize_test, random_header, random_pauses, start_clock_and_reset

set_top_level("axi_sgdma_pack_cocotb_1_0", "entity", "dsp_coproc")

HEADER, SATURATED, ERROR = 1, 2, 4  # TUSER
MASK = 0xFFFFFFFF


def to_16_bits(value: int) -> tuple:
    """A signed 32-bit value as it goes to memory with 16 bits: (value, saturated)"""
    rounded = round(Fraction(value, 1 << 16))  # Python rounds to even when it is in the middle
    return min(rounded, 0x7FFF), rounded > 0x7FFF


def interesting_value(rng) -> int:
    """Signed 32 bits, often in the middle between two 16-bit values, or close to full scale"""
    high = rng.choice((rng.randint(-0x8000, 0x7FFF), 0x7FFE, 0x7FFF, -0x8000, -1, 0))
    return (high << 16) + rng.choice((rng.getrandbits(16), 0x7FFF, 0x8000, 0x8001, 0, 0xFFFF))


async def compare(dut, pause, saturate):
    rng = random.Random(cocotb.RANDOM_SEED)
    for signal in ("tdata", "tuser", "tlast", "tvalid"):
        getattr(dut, f"s_axis_{signal}").value = 0
    dut.i_room.value = 0
    await start_clock_and_reset(dut)
    source = AxiStreamSource(AxiStreamBus.from_prefix(dut, "s_axis"), dut.i_clk, dut.i_reset, byte_lanes=1)
    source.set_pause_generator(random_pauses(pause, rng))

    bursts = []  # (data in memory, last, start, saturated, error)
    for _ in range(60):
        header = random_header(rng, max_settings=2)
        words = header.to_words()
        samples = rng.choice((1, 2, 3, 4, rng.randint(5, 200)))
        frame = list(words)
        memory = b"".join(word.to_bytes(8, "little") for word in words)
        any_saturated = False
        for _ in range(samples):
            iq = [interesting_value(rng) for _ in range(2)]
            if not saturate:
                iq = [min(value, 0x7FFF7FFF) for value in iq]
            frame.append(iq[0] & MASK | (iq[1] & MASK) << 32)
            for value in iq:
                if header.memory_sc32:
                    memory += (value & MASK).to_bytes(4, "little")
                else:
                    value, saturated = to_16_bits(value)
                    any_saturated |= saturated
                    memory += (value & 0xFFFF).to_bytes(2, "little")
        user = [HEADER] * len(words) + [0] * samples
        # The flags of blocks count with TLAST only
        user[len(words)] |= rng.choice((0, SATURATED | ERROR)) if samples > 1 else 0
        flags = rng.choice((0, 0, SATURATED, ERROR))
        user[-1] |= flags
        source.send_nowait(AxiStreamFrame(frame, tuser=user))
        assert saturate or not any_saturated
        for at in range(0, len(memory), 256):
            last = at + 256 >= len(memory)
            bursts.append((memory[at:at + 256], last, at == 0, last and (any_saturated or bool(flags & SATURATED)),
                           last and bool(flags & ERROR)))

    async def watch():
        data = b""
        for number, (expected, *flags) in enumerate(bursts):
            while True:
                await FallingEdge(dut.i_clk)
                dut.i_room.value = int(rng.random() < 0.8)
                if dut.o_beat_valid.value == 1:
                    data += dut.o_beat.value.to_unsigned().to_bytes(16, "little")
                if dut.o_burst_valid.value == 1:
                    break
            assert dut.o_beat_valid.value == 1
            beats = dut.o_last_beat.value.to_unsigned() + 1
            used = (beats - 1) * 16 + (dut.o_last_unit.value.to_unsigned() + 1) * 4
            assert len(data) == beats * 16, number
            assert data[:used] == expected, number
            assert data[used:] == bytes(len(data) - used), "not 0 behind the end"
            got = [bool(signal.value) for signal in (dut.o_last, dut.o_start, dut.o_saturated, dut.o_error)]
            assert got == flags, number
            data = b""

    await with_timeout(watch(), 1, "ms")


parameterize_test(compare, "rounding_and_flags", pause=0.0, saturate=True)
parameterize_test(compare, "rounding_with_pauses", pause=0.5, saturate=True)
parameterize_test(compare, "no_saturation", pause=0.0, saturate=False)
