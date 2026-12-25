# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""pkt_settings: a block finds its own settings, whatever other blocks have on the route"""
import random

import cocotb
from cocotb.triggers import ClockCycles, ReadOnly, RisingEdge
from cocotbext.axi import AxiStreamBus, AxiStreamFrame, AxiStreamSink, AxiStreamSource
from vcst.utils import set_top_level

from dsp_coproc_python.coco_helpers_1_0 import (parameterize_test, random_header, random_pauses,
                                                start_clock_and_reset)
from dsp_coproc_python.coco_timing_1_0 import Timing, bit, label
from dsp_coproc_python.packet_1_0 import COMMON_WORDS, Hop, PacketHeader, connect_in_order
from dsp_coproc_python.tb_pkt_settings_1_0 import BLOCK_ID

set_top_level("pkt_settings_1_0", "entity", "dsp_coproc")

HEADER = 1  # TUSER of a header word


async def make_bench(dut, rng, pause):
    dut.s_axis_tvalid.value = 0
    dut.s_axis_tready.value = 0
    await start_clock_and_reset(dut)
    # The block only listens, so the test is both ends of the stream
    bus = AxiStreamBus.from_prefix(dut, "s_axis")
    source = AxiStreamSource(bus, dut.i_clk, dut.i_reset, byte_lanes=1)
    sink = AxiStreamSink(bus, dut.i_clk, dut.i_reset, byte_lanes=1)
    source.set_pause_generator(random_pauses(pause, rng))
    sink.set_pause_generator(random_pauses(pause, rng))
    return source


def settings_vector(settings) -> int:
    return sum(word << (64 * index) for index, word in enumerate(settings))


async def expect(dut, source, words, num_samples, expected, name=""):
    """Send a packet, and check the outputs with every one of its samples. expected None: not valid."""
    source.send_nowait(AxiStreamFrame(words + list(range(num_samples)),
                                      tuser=[HEADER] * len(words) + [0] * num_samples))
    seen, taken, passed = 0, [], []
    while seen < num_samples:
        await RisingEdge(dut.i_clk)
        await ReadOnly()
        taken += [(len(passed), k) for k, value in enumerate(str(dut.o_taken.value)) if value == "1"]  # 0 is on the left
        if dut.o_word_valid.value != 1:
            continue
        passed.append(dut.o_word.value.to_unsigned())
        assert dut.o_word_last.value == (len(passed) == len(words) + num_samples), name
        # The word that is there now, if it is a sample, has the settings with it
        if dut.o_word_user.value.to_unsigned() & HEADER == 0:
            assert dut.o_valid.value == (expected is not None), name
            if expected is not None:
                assert dut.o_settings.value.to_unsigned() == settings_vector(expected), name
            seen += 1
    assert passed == words + list(range(num_samples)), f"{name}: o_word"
    first = words.index(expected[0]) if expected else 0
    assert taken == [(first + k, k) for k in range(len(expected or ()))], f"{name}: o_taken for {taken}"


async def random_packets(dut, pause):
    rng = random.Random(cocotb.RANDOM_SEED)
    source = await make_bench(dut, rng, pause)
    count = len(dut.o_settings) // 64
    for _ in range(80):
        header = random_header(rng)
        while BLOCK_ID in [hop.block_id for hop in header.hops]:
            header = random_header(rng)
        mine = None
        if rng.random() < 0.8:
            hop = rng.choice(header.hops)
            hop.block_id = BLOCK_ID
            hop.settings = mine = tuple(rng.getrandbits(64) for _ in range(count))
        await expect(dut, source, header.to_words(), rng.randint(1, 20), mine)


async def bad_packets(dut):
    """Not valid for a packet it cannot use, and right again for the next good one"""
    rng = random.Random(cocotb.RANDOM_SEED)
    source = await make_bench(dut, rng, 0.2)
    count = len(dut.o_settings) // 64
    mine = tuple(rng.getrandbits(64) for _ in range(count))

    def words(settings=mine, block=BLOCK_ID):
        hops = [Hop(100, settings=(1, 2)), Hop(block, settings=settings), Hop(102, settings=(3,))]
        return PacketHeader(hops=connect_in_order(hops)).to_words()

    def changed(index, mask):
        result = words()
        result[index] ^= mask
        return result

    def shorter(count):
        """The header says that it has this many words less"""
        result = words()
        result[0] -= count << 32
        return result

    def longer_route(count):
        """With this many hops more, which need no settings. PacketHeader does not make more than 16."""
        result = words()
        result[0] += count << 32 | count << 24
        result[COMMON_WORDS:COMMON_WORDS + 3] = [hop + (count << 32) for hop in result[COMMON_WORDS:COMMON_WORDS + 3]]
        more = PacketHeader(hops=[Hop(103)]).to_words()[COMMON_WORDS]
        return result[:COMMON_WORDS + 3] + [more] * count + result[COMMON_WORDS + 3:]

    twice = words()
    twice[COMMON_WORDS + 2] = twice[COMMON_WORDS + 1]
    on_last_hop = words()
    on_last_hop[COMMON_WORDS + 1] -= 3 << 32  # its settings are behind the 2 words of the hop before
    for name, header in (("magic", changed(0, 1)),
                         ("version", changed(0, 1 << 16)),
                         ("17 hops", longer_route(14)),
                         ("starts behind the last hop", changed(0, 3 << 56)),
                         ("settings start at the last hop", on_last_hop),
                         ("one setting too many", words(settings=mine + (0,))),
                         ("one setting too few", words(settings=mine[1:])),
                         ("not on the route", words(block=101)),
                         ("on the route twice", twice),
                         ("pointer into the list of hops", changed(COMMON_WORDS + 1, 1 << 34)),
                         ("pointer far behind the header", changed(COMMON_WORDS + 1, 1 << 47)),
                         ("header ends one word before the settings do", shorter(2)),
                         ("header cut off before the settings", words()[:COMMON_WORDS + 3 + 2]),
                         ("no header", [])):
        await expect(dut, source, words(), 5, mine, f"good packet before: {name}")
        await expect(dut, source, header, 5, None, name)
    await expect(dut, source, shorter(1), 5, mine, "header ends with the settings")
    await expect(dut, source, longer_route(13), 5, mine, "16 hops")
    await expect(dut, source, changed(0, 2 << 56), 5, mine, "starts at the last hop")
    await expect(dut, source, words(), 5, mine, "good packet at the end")
    await ClockCycles(dut.i_clk, 5)


async def record_timing(dut):
    """Records docs/pkt_settings_timing.json: a route of two blocks, the second one is this block"""
    source = await make_bench(dut, random.Random(0), 0)
    hops = connect_in_order([Hop(100, settings=(0xA0,)), Hop(BLOCK_ID, settings=(0xB0, 0xB1, 0xB2))])
    words = PacketHeader(hops=hops).to_words()
    names = dict(enumerate(["start"] + [f"C{k}" for k in range(1, COMMON_WORDS)] + ["H0", "H1", "A0", "B0", "B1", "B2"]))
    names |= {len(words) + k: f"D{k}" for k in range(3)}
    valid, word_valid = bit(dut.s_axis_tvalid), bit(dut.o_word_valid)

    def word(is_there):
        count = [0]

        def name():
            if is_there() != 1:
                return None
            count[0] += 1  # nothing stalls
            return names[count[0] - 1]
        return name

    wave = Timing(dut.i_clk, {
        "s_axis_tvalid": valid,
        "s_axis_tdata": word(valid),
        "s_axis_tuser(0)": bit(dut.s_axis_tuser, 0, valid),
        "s_axis_tlast": bit(dut.s_axis_tlast, when=valid),
        " ": None,
        "o_word_valid": word_valid,
        "o_word": word(word_valid),
        "o_taken": lambda: next((f"bit {k}" for k, value in enumerate(str(dut.o_taken.value)) if value == "1"), None),
        "o_valid": bit(dut.o_valid),
        "o_settings": label(dut.o_settings, lambda value: "B0 to B2", bit(dut.o_valid))})
    source.send_nowait(AxiStreamFrame(words + [1, 2, 3], tuser=[HEADER] * len(words) + [0] * 3))
    await ClockCycles(dut.i_clk, 20)
    wave.finish("pkt_settings", "pkt_settings_timing", "A header with two blocks. This block is the second one and has 3 settings",
                cuts=[(4, 8)])


parameterize_test(random_packets, "no_stalls", 0)
parameterize_test(random_packets, "stalls", 0.4)
parameterize_test(bad_packets, "unusable_packets")
parameterize_test(record_timing, "timing")
