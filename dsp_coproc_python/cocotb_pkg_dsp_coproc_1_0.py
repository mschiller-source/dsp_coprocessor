# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The packet header means the same in VHDL (pkg_dsp_coproc_1_0) and in Python (packet_1_0)"""
import random

import cocotb
from cocotb.triggers import Timer
from vcst.utils import set_top_level

from dsp_coproc_python.coco_helpers_1_0 import parameterize_test, random_header
from dsp_coproc_python.packet_1_0 import (COMMON_WORDS, HEADER_MAGIC, MAX_HOPS, Destination, Gain, Hop,
                                          PacketHeader, connect_in_order)

set_top_level("pkg_dsp_coproc_cocotb_1_0", "entity", "dsp_coproc")

SIGNED_FIELDS = ("frequency", "sample_rate")
UNSIGNED_FIELDS = ("source_is_beam", "source_id", "tsi", "tsf", "tag",
                   "time_integer", "time_fraction", "num_samples")


async def fields_agree(dut):
    rng = random.Random(cocotb.RANDOM_SEED)
    for _ in range(500):
        header = random_header(rng)
        words = header.to_words()
        samples = bytes(rng.randrange(100))
        assert PacketHeader.from_bytes(header.to_bytes() + samples) == header

        hop_index = rng.randrange(len(header.hops))
        hop = header.hops[hop_index]
        gain = Gain(*(rng.randint(-128, 127) for _ in range(3)), rng.randint(-(1 << 17), (1 << 17) - 1))
        dut.i_common.value = sum(word << (64 * index) for index, word in enumerate(words[:COMMON_WORDS]))
        dut.i_hop.value = words[COMMON_WORDS + hop_index]
        dut.i_gain.value = gain.to_word()
        await Timer(1, unit="ns")

        assert dut.o_header_ok.value == 1
        assert dut.o_num_hops.value.to_unsigned() == len(header.hops)
        assert dut.o_header_words.value.to_unsigned() == len(words)
        assert dut.o_entry_hop.value.to_unsigned() == header.entry.hop
        assert dut.o_entry_second.value == header.entry.second_input
        for name in UNSIGNED_FIELDS:
            assert int(getattr(dut, f"o_{name}").value) == int(getattr(header, name)), name
        assert dut.o_format_in.value.to_unsigned() == header.memory_format
        assert dut.o_format_out.value.to_unsigned() == header.memory_format_out
        for name in SIGNED_FIELDS:
            assert getattr(dut, f"o_{name}").value.to_signed() == getattr(header, name), name

        assert dut.o_settings_ok.value == 1
        assert dut.o_block_id.value.to_unsigned() == hop.block_id
        for name in ("first_output", "second_output"):
            bits = getattr(dut, f"o_{name}").value.to_unsigned()
            destination = getattr(hop, name)
            assert bits == (32 | destination.second_input << 4 | destination.hop if destination else 0), name
        start = dut.o_settings_start.value.to_unsigned()
        count = dut.o_settings_words.value.to_unsigned()
        assert tuple(words[start:start + count]) == hop.settings

        for name in ("in_shift", "in_shift_2", "out_shift", "out_gain"):
            assert getattr(dut, f"o_{name}").value.to_signed() == getattr(gain, name), name


async def bad_headers_are_rejected(dut):
    """Two hops, the second with three words of settings: 13 words in all"""
    words = PacketHeader(hops=connect_in_order([Hop(1), Hop(2, settings=(7, 8, 9))])).to_words()
    assert words[0] & 0xFFFF == HEADER_MAGIC and len(words) == 13
    dut.i_gain.value = 0

    def with_bits(word, low, width, value):
        return word & ~(((1 << width) - 1) << low) | value << low

    first, hop = words[0], words[COMMON_WORDS + 1]
    for name, first_word, hop_word, header_ok, settings_ok in (
            ("good", first, hop, 1, 1),
            ("magic", first ^ 1, hop, 0, 1),
            ("version", with_bits(first, 16, 8, 2), hop, 0, 1),
            ("no hops", with_bits(first, 24, 8, 0), hop, 0, 1),
            ("too many hops", with_bits(with_bits(first, 24, 8, MAX_HOPS + 1), 32, 16, 100), hop, 0, None),
            ("shorter than its list of hops", with_bits(first, 32, 16, 9), hop, 0, 0),
            ("entry past the last hop", with_bits(first, 56, 4, 2), hop, 0, 1),
            ("settings in the list of hops", first, with_bits(hop, 32, 16, 9), 1, 0),
            ("settings past the end", first, with_bits(hop, 32, 16, 11), 1, 0),
            ("settings longer than any header", first, with_bits(hop, 32, 32, 0xFFFFFFFF), 1, 0),
            ("no settings", first, with_bits(hop, 32, 32, 0), 1, 1)):
        dut.i_common.value = first_word
        dut.i_hop.value = hop_word
        await Timer(1, unit="ns")
        assert dut.o_header_ok.value == header_ok, name
        assert settings_ok is None or dut.o_settings_ok.value == settings_ok, name


async def routes_are_checked(dut):
    """Software finds out about a route the hardware cannot run before it sends the packet"""
    # The correlator: FFT, coefficients, multiplier, IFFT, DMA. Block 3 has two outputs.
    def correlator():
        return connect_in_order([Hop(1), Hop(3), Hop(4), Hop(2), Hop(0)], two_outputs={3})

    hops = correlator()
    PacketHeader(hops=hops).check_route()
    assert hops[1].first_output == Destination(2, False)
    assert hops[1].second_output == Destination(2, True)
    assert [hop.second_output for hop in hops[:1] + hops[2:]] == [None] * 4
    assert hops[-1].first_output is None

    def broken(name, change, **header):
        hops = correlator()
        change(hops)
        try:
            PacketHeader(hops=hops, **header).to_words()
        except ValueError:
            return
        raise AssertionError(f"accepted a route with {name}")

    broken("a block used twice", lambda hops: setattr(hops[3], "block_id", 1))
    broken("a step backwards", lambda hops: setattr(hops[3], "first_output", Destination(1)))
    broken("a step to itself", lambda hops: setattr(hops[3], "first_output", Destination(3)))
    broken("a step past the end", lambda hops: setattr(hops[3], "first_output", Destination(5)))
    broken("two streams to one input", lambda hops: setattr(hops[1], "second_output", Destination(2)))
    broken("an output to the entry", lambda hops: None, entry=Destination(1))
    broken("an entry past the end", lambda hops: None, entry=Destination(5))
    broken("no hops", lambda hops: hops.clear())
    broken("too many hops", lambda hops: hops.extend(Hop(block) for block in range(10, 22)))


parameterize_test(fields_agree, "header_fields")
parameterize_test(routes_are_checked, "routes")
parameterize_test(bad_headers_are_rejected, "bad_headers")
