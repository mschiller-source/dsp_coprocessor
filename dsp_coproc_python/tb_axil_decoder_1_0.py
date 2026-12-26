# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Configurations of the axil_decoder testbench: windows that no slave has, or a slave that gets all of these"""


def setup(library) -> None:
    testbench = library.test_bench("axil_decoder_cocotb_1_0")
    testbench.add_config(name="three_windows", generics=dict(g_others=False, g_window_log2=6))
    testbench.add_config(name="others", generics=dict(g_others=True, g_window_log2=12))
