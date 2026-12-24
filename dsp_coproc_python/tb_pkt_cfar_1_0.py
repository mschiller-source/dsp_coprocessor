# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Configurations of the pkt_cfar testbench"""
BLOCK_ID = 45


def setup(library) -> None:
    library.test_bench("pkt_cfar_cocotb_1_0").set_generic("g_block_id", BLOCK_ID)
