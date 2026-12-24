# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Configurations of the dsp_coproc testbench: small coefficient sets, because loading them takes long, and small FFTs and filters"""
LFM_TESTS = ("lfm_matched", "lfm_hamming", "lfm_echoes_in_noise")
FULL_SIZE = ("default_sizes", "down_converter", "detected_echoes", "lfm_packed_samples", *LFM_TESTS)
SMALL = dict(g_coeff_sets=3, g_coeff_set_log2=7, g_fft_max_log2=7, g_fir_num_dsps=4)


def setup(library) -> None:
    for test in library.test_bench("dsp_coproc_1_0").get_tests():
        if "random" in test.name:
            test.set_attribute(".long", None)  # these run longer with --long
        name = test.name.split(".")[-1]
        if name.startswith("lfm") or name == "detected_echoes":
            test.set_attribute(".noghdl", None)  # many minutes there
        if name in FULL_SIZE:
            test.add_config(name="channels_2_1", generics=dict(g_num_from_software=2, g_num_to_software=1))
        else:
            test.add_config(name="channels_3_2",
                            generics=dict(g_num_from_software=3, g_num_to_software=2, **SMALL))
