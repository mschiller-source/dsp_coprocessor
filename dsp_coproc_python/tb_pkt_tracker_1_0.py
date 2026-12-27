# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Configurations of the pkt_tracker testbench: a small code memory, because loading it takes long"""
BLOCK_ID = 143


def setup(library) -> None:
    testbench = library.test_bench("pkt_tracker_cocotb_1_0")
    for channels in (1, 4):
        testbench.add_config(name=f"channels_{channels}", generics=dict(g_block_id=BLOCK_ID, g_channels=channels, g_code_words_log2=9))
