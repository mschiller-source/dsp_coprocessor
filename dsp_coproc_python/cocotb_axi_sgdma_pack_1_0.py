# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""axi_sgdma_pack: rounding, saturation and flags, and how samples of each format are packed"""
import random
from fractions import Fraction

import cocotb
import numpy as np
from cocotb.triggers import FallingEdge, RisingEdge, with_timeout
from cocotbext.axi import AxiStreamBus, AxiStreamFrame, AxiStreamSource
from vcst.utils import set_top_level

from dsp_coproc_python.coco_helpers_1_0 import parameterize_test, random_header, random_pauses, start_clock_and_reset
from dsp_coproc_python.model_1_0 import Stream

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
    dut.i_flush.value = 0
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


async def flushes(dut, pause, most):
    """i_flush at any time puts out what is there: once, in its place among the bursts, and without a change
    to the data. Less than 16 bytes stay behind, and only if a sample ends inside of 32 bits."""
    rng = random.Random(cocotb.RANDOM_SEED)
    for signal in ("tdata", "tuser", "tlast", "tvalid"):
        getattr(dut, f"s_axis_{signal}").value = 0
    dut.i_room.value = 0
    dut.i_flush.value = 0
    await start_clock_and_reset(dut)
    source = AxiStreamSource(AxiStreamBus.from_prefix(dut, "s_axis"), dut.i_clk, dut.i_reset, byte_lanes=1)
    source.set_pause_generator(random_pauses(pause, rng))

    memory = []      # what each packet must be in memory
    came = [(0, 0)]  # after so many words: the packet that comes in, and its bits up to now
    for number in range(150):
        header = random_header(rng, max_settings=2)
        count = rng.choice((1, 2, 3, 4, 7, 8, rng.randint(5, 150)))
        samples = Stream(*(np.array([rng.randrange(-1 << 30, 1 << 30) for _ in range(count)]) for _ in range(2)))
        words = header.to_words()
        source.send_nowait(AxiStreamFrame(words + [(q & MASK) << 32 | i & MASK for i, q in zip(*map(
            np.ndarray.tolist, samples[:2]))], tuser=[NO_SAMPLE] * len(words) + [0] * count))
        memory.append(header.to_bytes() + samples.to_memory(header.memory_format_out)[0])
        came += [(number, 64 * (k + 1)) for k in range(len(words))]
        came += [(number, 64 * len(words) + header.memory_format_out.sample_bits * (k + 1)) for k in range(count)]
        came[-1] = number + 1, 0

    words_in = [0] * 10   # words that had come in at each clock

    async def count_words():
        while True:
            await RisingEdge(dut.i_clk)
            words_in.append(words_in[-1] + (dut.s_axis_tvalid.value == 1 and dut.s_axis_tready.value == 1))

    cocotb.start_soon(count_words())
    waiting = 0           # clocks since the flush that has no answer yet
    beats = got = b""     # of the burst and of the packet that come out
    number = 0            # of this packet
    flushed = empty = left_behind = 0
    while number < len(memory):
        await FallingEdge(dut.i_clk)
        dut.i_room.value = int(rng.random() < 0.9)
        if dut.o_beat_valid.value == 1:
            beats += dut.o_beat.value.to_unsigned().to_bytes(16, "little")
        packet, bits = came[words_in[-5]]
        held = beats or packet > number or packet == number and bits > 8 * len(got)
        assert dut.o_holding.value == 1 or not held or dut.o_burst_valid.value == 1
        if dut.o_burst_valid.value == 1:
            flush, last = dut.o_flush.value == 1, dut.o_last.value == 1
            assert waiting or not flush, "an answer without a question"
            if flush:
                waiting = 0
            if dut.o_no_burst.value == 1:
                assert flush and not beats and not last
                empty += 1
            else:
                used = dut.o_last_beat.value.to_unsigned() * 16 + (dut.o_last_unit.value.to_unsigned() + 1) * 4
                assert len(beats) == -(-used // 16) * 16 and beats[used:] == bytes(len(beats) - used)
                assert flush or last or used == 256, "a burst that is not full"
                assert (dut.o_start.value == 1) == (got == b"")
                got += beats[:used]
                beats = b""
                assert got == memory[number][:len(got)]
                assert last == (len(got) == len(memory[number]))
                if last:
                    number, got = number + 1, b""
            if flush:
                flushed += 1
                # Words that came in the last clocks may still be on their way through
                assert packet <= number
                left = bits - 8 * len(got) if packet == number else 0
                assert left <= 0 or left < 128 and left % 32, f"{left} bits stay behind"
                left_behind += left > 0
        dut.i_flush.value = 0
        if waiting:
            waiting += 1
            assert waiting < 150, "no answer"
        elif rng.random() < 1 / most:
            dut.i_flush.value = 1
            waiting = 1
    dut._log.info(f"{flushed} flushes, {empty} with nothing to put out, {left_behind} with something left behind")
    assert flushed > 50 and (pause == 0 or empty > 5 and left_behind > 5)


parameterize_test(compare, "rounding_and_flags", pause=0.0, saturate=True)
parameterize_test(compare, "rounding_with_pauses", pause=0.5, saturate=True)
parameterize_test(compare, "no_saturation", pause=0.0, saturate=False)
parameterize_test(compare, "detections", pause=0.2, saturate=False, detections=0.5)
parameterize_test(flushes, "flush_at_full_rate", pause=0.0, most=20)
parameterize_test(flushes, "flush_between_words", pause=0.7, most=10)
parameterize_test(flushes, "flush_always", pause=0.85, most=1)
