# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Configurations of the pkt_fft testbench: small ones with an odd and an even number of stages, and the real one"""
BLOCK_ID = 79
REAL_SIZE = ("largest_size_first", "one_sample_per_clock", "steady_input_with_overlap")  # tests that also run with 8192 points


def setup(library) -> None:
    for test in library.test_bench("pkt_fft_cocotb_1_0").get_tests():
        name = test.name.split(".")[-1]
        for max_log2, buffers in ((7, 3), (6, 2), (13, 3)):
            if max_log2 == 13 and name not in REAL_SIZE:
                continue
            if buffers == 2 and name == "steady_input_with_overlap":
                continue  # it needs the 3 buffers for full speed
            test.add_config(name=f"points_{1 << max_log2}",
                            generics=dict(g_block_id=BLOCK_ID, g_max_log2=max_log2, g_buffers=buffers))
