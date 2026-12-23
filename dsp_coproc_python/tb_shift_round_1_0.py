# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Configurations of the shift_round testbench: all the ways the blocks use it, and some odd ones"""
# in_width, out_width, base_shift, variable
CONFIGS = ((32, 27, 5, True),    # input, data
           (32, 18, 14, True),   # input, coefficients
           (45, 32, 10, True),   # output of the multiplier
           (36, 32, 2, True),    # output of the coefficient memory
           (46, 27, 18, False),  # product
           (32, 16, 16, False),
           (12, 20, -3, False),  # wider
           (8, 8, 0, True))


def setup(library) -> None:
    for test in library.test_bench("shift_round_1_0").get_tests():
        for in_width, out_width, base_shift, variable in CONFIGS[-1:] if test.name.split(".")[-1] == "timing" else CONFIGS:
            name = f"{in_width}_to_{out_width}_by_{base_shift}{'_variable' if variable else ''}".replace("-", "minus_")
            test.add_config(name=name, generics=dict(g_in_width=in_width, g_out_width=out_width,
                                                     g_base_shift=base_shift, g_variable=variable))
