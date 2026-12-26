# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Configurations of the testbench of the KR260 top level: small blocks, because those of full size are tested in dsp_coproc"""
from dsp_coproc_python.tb_dsp_coproc_1_0 import SMALL


def setup(library) -> None:
    for test in library.test_bench("kr260_1_0").get_tests():
        test.add_config(name="small", generics=SMALL)
