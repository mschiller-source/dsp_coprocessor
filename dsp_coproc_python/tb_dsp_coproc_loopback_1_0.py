# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Configurations of the loopback testbench: all tests with 3 + 2 channels, some with the first real 2 + 1"""
WITH_2_AND_1 = ("registers", "random_packets_ddr", "random_packets_slow_memory")


def setup(library) -> None:
    for test in library.test_bench("dsp_coproc_loopback_1_0").get_tests():
        if "random_packets" in test.name:
            test.set_attribute(".long", None)  # these run longer with --long
        test.add_config(name="channels_3_2", generics=dict(g_num_from_software=3, g_num_to_software=2))
        if test.name.split(".")[-1] in WITH_2_AND_1:
            test.add_config(name="channels_2_1", generics=dict(g_num_from_software=2, g_num_to_software=1))
