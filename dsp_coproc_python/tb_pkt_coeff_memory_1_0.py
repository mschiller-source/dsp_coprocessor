# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Configurations of the pkt_coeff_memory testbench: small sets, because loading them takes long"""
BLOCK_ID = 78


def setup(library) -> None:
    testbench = library.test_bench("pkt_coeff_memory_cocotb_1_0")
    for num_sets, set_size_log2 in ((4, 5), (3, 4), (1, 6)):
        testbench.add_config(name=f"sets_{num_sets}_of_{1 << set_size_log2}",
                             generics=dict(g_block_id=BLOCK_ID, g_num_sets=num_sets, g_set_size_log2=set_size_log2))
