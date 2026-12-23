# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Configurations of the pkt_settings testbench: blocks with few and with many settings"""
BLOCK_ID = 37


def setup(library) -> None:
    for test in library.test_bench("pkt_settings_1_0").get_tests():
        for words in (3,) if test.name.split(".")[-1] == "timing" else (1, 3, 20):
            test.add_config(name=f"words_{words}", generics=dict(g_block_id=BLOCK_ID, g_settings_words=words))
