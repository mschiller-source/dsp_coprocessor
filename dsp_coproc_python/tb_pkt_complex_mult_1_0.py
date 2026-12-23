# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Configuration of the pkt_complex_mult testbench"""
BLOCK_ID = 77


def setup(library) -> None:
    library.test_bench("pkt_complex_mult_cocotb_1_0").set_generic("g_block_id", BLOCK_ID)
