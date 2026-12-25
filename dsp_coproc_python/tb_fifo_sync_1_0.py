# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Configurations of the fifo_sync testbench: the smallest FIFO and a usual one"""


def setup(library) -> None:
    for test in library.test_bench("fifo_sync_1_0").get_tests():
        for depth_log2 in (2,) if test.name.split(".")[-1] == "timing" else (1, 5):
            test.add_config(name=f"depth_{2 ** depth_log2}", generics=dict(g_width=32, g_depth_log2=depth_log2))
        if test.name.split(".")[-1] != "timing":
            test.add_config(name="slow_ram", generics=dict(g_width=32, g_depth_log2=5, g_slow_ram=True))
