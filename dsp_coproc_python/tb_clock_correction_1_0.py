# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Configurations of the clock_correction testbenches: the shortest blocks that work, and those that a packet over USB has"""


def setup(library) -> None:
    for name in ("clock_correction_1_0", "clock_correction_cocotb_1_0"):
        for test in library.test_bench(name).get_tests():
            block = 640 if test.name.split(".")[-1] in ("blocks", "real_blocks") else 64
            test.add_config(name=f"blocks_of_{block}", generics=dict(g_block=block))
