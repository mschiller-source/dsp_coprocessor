# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Configurations of the dsp_coproc testbench: small coefficient sets, because loading them takes long, and small FFTs and filters"""
LFM_TESTS = ("lfm_matched", "lfm_hamming", "lfm_echoes_in_noise")
FULL_SIZE = ("default_sizes", "down_converter", "down_converter_new_rate", "detected_echoes", "lfm_packed_samples", *LFM_TESTS)
LONG = ("gps_one_second",)  # more than 45 minutes
SMALL = dict(g_coeff_sets=3, g_coeff_set_log2=7, g_fft_max_log2=7, g_fir_num_dsps=4, g_tracker_channels=2, g_tracker_code_log2=9)


def setup(library) -> None:
    for test in library.test_bench("dsp_coproc_1_0").get_tests():
        name = test.name.split(".")[-1]
        if name in FULL_SIZE or name.startswith("gps_"):
            attributes = {".recording": None} if name.startswith("gps_") else {}
            if name in LONG:
                attributes[".long"] = None
            test.add_config(name="channels_2_1", generics=dict(g_num_from_software=2, g_num_to_software=1), attributes=attributes)
        else:
            test.add_config(name="channels_3_2",
                            generics=dict(g_num_from_software=3, g_num_to_software=2, **SMALL))
