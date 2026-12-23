# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Configurations of the dsp_coproc testbench: small coefficient sets, because loading them takes long, and small FFTs"""
from pathlib import Path

LFM_TESTS = ("lfm_matched", "lfm_hamming", "lfm_echoes_in_noise")
SMALL = dict(g_coeff_sets=3, g_coeff_set_log2=7, g_fft_max_log2=7)


def setup(library) -> None:
    for test in library.test_bench("dsp_coproc_1_0").get_tests():
        if "random" in test.name:
            test.set_attribute(".long", None)  # these run longer with --long
        name = test.name.split(".")[-1]
        if name in LFM_TESTS:
            test.set_attribute(".noghdl", None)  # many minutes there
        if name == "default_sizes" or name in LFM_TESTS:
            test.add_config(name="channels_2_1", generics=dict(g_num_from_software=2, g_num_to_software=1))
        else:
            test.add_config(name="channels_3_2",
                            generics=dict(g_num_from_software=3, g_num_to_software=2, **SMALL))


def draw_results(results) -> None:
    """After the tests: writes correlator.png to the output path, if the tests of the correlator ran"""
    report = results.get_report()
    folders = {name.split(".")[-1]: Path(test.path) for name, test in report.tests.items()}
    if not all(name in folders for name in LFM_TESTS):
        return
    output = report.output_path / "correlator.png"
    output.unlink(missing_ok=True)
    try:
        from dsp_coproc_python.plot_correlator_1_0 import draw
        draw(*(folders[name] / "correlator.npz" for name in LFM_TESTS), output)
    except ModuleNotFoundError as error:
        print(f"No plot of the correlator: {error}. Install it with pip install -r requirements_ci.txt")
    except Exception as error:
        # A failed test may have left nothing to draw. Then go on: VUnit writes its report after this.
        if all(test.status == "passed" for test in report.tests.values()):
            raise
        print(f"No plot of the correlator: {type(error).__name__}: {error}")
    else:
        print(f"Plot of the correlator: {output}")
