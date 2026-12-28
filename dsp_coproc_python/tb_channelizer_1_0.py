# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Configurations of the channelizer testbench: the blocks that a packet over USB has, and the shortest that work"""
BLOCKS = (640, 64)


def setup(library) -> None:
    for test in library.test_bench("channelizer_1_0").get_tests():
        name = test.name.split(".")[-1]
        for block in BLOCKS if name == "blocks" else BLOCKS[1:]:
            test.add_config(name=f"blocks_of_{block}", generics=dict(g_block=block))
    for test in library.test_bench("channelizer_registers_1_0").get_tests():
        test.add_config(name="blocks_of_64", generics=dict(g_block=64))
