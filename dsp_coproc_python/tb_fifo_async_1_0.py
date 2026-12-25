# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Configurations of the fifo_async testbench: the full rate needs 16 words, everything else has to work with 2 as well"""


def setup(library) -> None:
    for test in library.test_bench("fifo_async_1_0").get_tests():
        name = test.name.split(".")[-1]
        for depth_log2 in (2,) if name == "timing" else (4, 5) if name.startswith("full_rate") else (1, 2, 4, 5):
            test.add_config(name=f"depth_{2 ** depth_log2}", generics=dict(g_width=32, g_depth_log2=depth_log2))
