# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Configurations of the pkt_settings testbench: blocks with few and with many settings"""
BLOCK_ID = 37


def setup(library) -> None:
    testbench = library.test_bench("pkt_settings_1_0")
    for words in (1, 3, 20):
        testbench.add_config(name=f"words_{words}", generics=dict(g_block_id=BLOCK_ID, g_settings_words=words))
