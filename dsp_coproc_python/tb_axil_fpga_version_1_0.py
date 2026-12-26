# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Configurations of the testbench of axil_fpga_version: with random contents, and without a file"""
import random
from pathlib import Path

WORDS = 512
RANDOM = tuple(random.Random(1).choices(range(1 << 32), k=WORDS))


def version_file(path: Path, words) -> tuple:
    """This path as VUnit wants a generic, and what writes these words into the file before the test"""
    def write(output_path) -> bool:  # VUnit gives it the folder of the test
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(f"{word:08X}\n" for word in words))
        return True
    return path.resolve().as_posix(), write


def setup(library, output_path: Path) -> None:
    for test in library.test_bench("axil_fpga_version_cocotb_1_0").get_tests():
        # A file for each test, because they run at the same time
        name, write = version_file(output_path / "fpga_version" / f"{test.name}.mem", RANDOM)
        test.add_config(name="random", generics=dict(g_file=name), pre_config=write)
        test.add_config(name="no_file")
