# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Configurations of the testbench of the KR260 top level: small blocks, because those of full size are tested in dsp_coproc"""
from pathlib import Path

from dsp_coproc_python.tb_axil_fpga_version_1_0 import WORDS, version_file
from dsp_coproc_python.tb_dsp_coproc_1_0 import SMALL

TEXT = "v1.2.3-4-g89abcdef\nfor a simulation"
_text = TEXT.encode().ljust(1024, b"\0")
# 2026-12-31 23:59:58, version 1.2.3, commit 89abcdef
VERSION = (0x07EA1F0C, 0x00173B3A, 0x00010203, 0, 0x89ABCDEF, *[0] * (WORDS // 2 - 5),
           *(int.from_bytes(_text[k:k + 4], "little") for k in range(0, 1024, 4)))


def setup(library, output_path: Path) -> None:
    for test in library.test_bench("kr260_1_0").get_tests():
        name, write = version_file(output_path / "fpga_version" / f"{test.name}.mem", VERSION)
        test.add_config(name="small", generics=dict(SMALL, g_version_file=name), pre_config=write)
