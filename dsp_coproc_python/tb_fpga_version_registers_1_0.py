# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Configurations of the testbench of fpga_version_registers: with random contents, and without a file"""
from pathlib import Path

from dsp_coproc_python.tb_axil_fpga_version_1_0 import RANDOM, version_file


def setup(library, output_path: Path) -> None:
    for test in library.test_bench("fpga_version_registers_1_0").get_tests():
        name, write = version_file(output_path / "fpga_version" / f"registers.{test.name}.mem", RANDOM)
        test.add_config(name="random", generics=dict(g_file=name), pre_config=write)
        if test.name.endswith("every_word"):
            test.add_config(name="no_file")
