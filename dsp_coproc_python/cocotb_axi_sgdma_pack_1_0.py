# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""axi_sgdma_pack: rounding, saturation and flags, and how samples of each format are packed"""
import random
from fractions import Fraction

import cocotb
from cocotb.triggers import FallingEdge, RisingEdge, with_timeout
from cocotbext.axi import AxiStreamBus, AxiStreamFrame, AxiStreamSource
from vcst.utils import set_top_level

from dsp_coproc_python.coco_helpers_1_0 import parameterize_test, random_header, random_pauses, start_clock_and_reset

set_top_level("axi_sgdma_pack_cocotb_1_0", "entity", "dsp_coproc")

NO_SAMPLE, SATURATED, ERROR = 1, 2, 4  # TUSER
MASK = 0xFFFFFFFF


def narrow(value: int, bits: int) -> tuple:
    """A signed 32-bit value as it goes to memory with fewer bits: (value, saturated)"""
    rounded = round(Fraction(value, 1 << (32 - bits)))  # Python rounds to even when it is in the middle
    largest = (1 << (bits - 1)) - 1
    return min(rounded, largest), rounded > largest


def interesting_value(rng, bits) -> int:
    """Signed 32 bits, often in the middle between two values with fewer bits, or close to full scale"""
    one, limit = 1 << (32 - bits), 1 << (bits - 1)
    high = rng.choice((rng.randrange(-limit, limit), limit - 2, limit - 1, -limit, -1, 0))
    if bits == 32:
        return high
    return high * one + rng.choice((rng.randrange(one), one // 2 - 1, one // 2, one // 2 + 1, 0, one - 1))


async def compare(dut, pause, saturate, detections=0.0):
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
        no_samples = rng.random() < detections  # then all 64 bits go to memory, whatever the header says
        frame = list(words)
        bits = 32 if no_samples else header.memory_format_out.sample_bits // 2
        body = 0
        any_saturated = False
        for number in range(2 * samples):
            value = interesting_value(rng, bits)
            if not saturate:
                value = min(value, (1 << 31) - (1 << (32 - bits)))
            if number % 2 == 0:
                frame.append(value & MASK)
            else:
                frame[-1] |= (value & MASK) << 32
            value, saturated = narrow(value, bits)
            any_saturated |= saturated
            body |= (value & ((1 << bits) - 1)) << (bits * number)
        size = -(-2 * bits * samples // 32) * 4
        memory = b"".join(word.to_bytes(8, "little") for word in words) + body.to_bytes(size, "little")
        user = [NO_SAMPLE] * len(words) + [NO_SAMPLE * no_samples] * samples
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

    async def watch_empty():
        """It says that it is empty only when all packets that came in have left"""
        started = finished = 0
        in_packet = False
        while True:
            await RisingEdge(dut.i_clk)
            assert dut.o_empty.value == 0 or started == finished
            if dut.s_axis_tvalid.value == 1 and dut.s_axis_tready.value == 1:
                started += not in_packet
                in_packet = dut.s_axis_tlast.value == 0
            finished += dut.o_burst_valid.value == 1 and dut.o_last.value == 1

    cocotb.start_soon(watch_empty())
    await with_timeout(watch(), 1, "ms")
    for _ in range(5):
        await RisingEdge(dut.i_clk)
    assert dut.o_empty.value == 1


parameterize_test(compare, "rounding_and_flags", pause=0.0, saturate=True)
parameterize_test(compare, "rounding_with_pauses", pause=0.5, saturate=True)
parameterize_test(compare, "no_saturation", pause=0.0, saturate=False)
parameterize_test(compare, "detections", pause=0.2, saturate=False, detections=0.5)
