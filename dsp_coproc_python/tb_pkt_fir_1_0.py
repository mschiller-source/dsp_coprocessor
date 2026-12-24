# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Configurations of the pkt_fir testbench: few DSPs where a test loads many sets, which takes long"""
BLOCK_ID = 78


def setup(library) -> None:
    for test in library.test_bench("pkt_fir_cocotb_1_0").get_tests():
        name = test.name.split(".")[-1]
        sizes = ((1, 8), (2, 3), (5, 1), (8, 8))
        if name == "every_decimation":
            sizes = ((32, 8), (64, 8))  # more than 32 DSPs have more than two cascades
        elif name == "frequency_response":
            sizes = ((32, 8),)
        elif name in ("timing", "quantization"):
            sizes = ((1, 8),)
        elif name == "slow_source":
            sizes += ((32, 3),)
        for num_dsps, num_sets in sizes:
            test.add_config(name=f"dsps_{num_dsps}_sets_{num_sets}",
                            generics=dict(g_block_id=BLOCK_ID, g_num_dsps=num_dsps, g_num_sets=num_sets),
                            attributes={".noghdl": None} if num_dsps > 32 else {})  # many minutes there
