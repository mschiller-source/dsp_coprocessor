# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Configurations of the sync_handshake testbench: one bit, and many"""


def setup(library) -> None:
    for test in library.test_bench("sync_handshake_1_0").get_tests():
        name = test.name.split(".")[-1]
        # With one bit a word that is lost or comes twice looks like the others, so that is only for tests that lose none
        for width in (1, 100) if name == "words" else (32,):
            test.add_config(name=f"width_{width}", generics=dict(g_width=width))
