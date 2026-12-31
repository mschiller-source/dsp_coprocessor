# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Configurations of the channelizer testbench: the blocks that a packet over USB has, and the shortest that work"""
BLOCKS = (640, 64)
# Tests with pauses between the samples: (block, clocks for each sample at the output). 6 is what fits to 200 MHz and 61.44 MSPS
PAUSES = {"with_pauses": ((64, 1), (64, 2), (64, 6)), "new_steps": ((64, 2),), "radio_clocks": ((640, 6), (64, 6)), "overrun": ((64, 2), (64, 6)),
          "overrun_fast": ((64, 6),), "run_and_ready": ((64, 6),), "short_reset": ((64, 2), (64, 6))}


def setup(library) -> None:
    for test in library.test_bench("channelizer_1_0").get_tests():
        name = test.name.split(".")[-1]
        for block, pace in PAUSES.get(name, ((64, 6),) if name == "timing" else ()):
            test.add_config(name=f"blocks_of_{block}_pace_{pace}", generics=dict(g_block=block, g_pace=pace))
        if name in PAUSES:
            continue
        for block in BLOCKS if name == "blocks" else BLOCKS[1:]:
            test.add_config(name=f"blocks_of_{block}", generics=dict(g_block=block))
    for test in library.test_bench("channelizer_registers_1_0").get_tests():
        test.add_config(name="blocks_of_64", generics=dict(g_block=64))
