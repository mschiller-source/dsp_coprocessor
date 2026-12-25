# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Configurations of the testbench for the DMA with two clocks"""


def setup(library) -> None:
    library.test_bench("axi_sgdma_two_clocks_1_0").add_config(
        name="channels_3_2", generics=dict(g_num_from_software=3, g_num_to_software=2))
