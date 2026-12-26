# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Configurations of the axi_to_axil testbench: all widths of a processor's port, with and without errors in the answers"""


def setup(library) -> None:
    for test in library.test_bench("axi_to_axil_cocotb_1_0").get_tests():
        for width in (32, 64, 128):
            for report in (False, True) if test.name.split(".")[-1] == "errors" else (False,):
                test.add_config(name=f"width_{width}" + "_report" * report,
                                generics=dict(g_data_width=width, g_report_errors=report))
