# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Configurations of the testbench of fpga_sensors: short periods, so that many rounds fit into a test, and once the period of the radio"""


def setup(library) -> None:
    for test in library.test_bench("fpga_sensors_1_0").get_tests():
        if test.name.endswith("full_period"):
            continue
        for period in (300, 1000) if test.name.endswith("late") else (300,):
            test.add_config(name=f"period_of_{period}", generics=dict(g_period=period))
