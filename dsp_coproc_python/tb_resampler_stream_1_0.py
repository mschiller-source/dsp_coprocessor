# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Configurations of the resampler_stream testbench: the period that a radio uses, and short ones, so that the step changes often"""
SHORT, LONG = (1, 16, 45, 64), 7680
PERIODS = {"clock_correction": (LONG,), "at_the_boundary": (45, 64), "exact_positions": (64,), "timing": (4,)}


def setup(library) -> None:
    for test in library.test_bench("resampler_stream_1_0").get_tests():
        for period in PERIODS.get(test.name.split(".")[-1], SHORT):
            test.add_config(name=f"period_{period}", generics=dict(g_period=period))
