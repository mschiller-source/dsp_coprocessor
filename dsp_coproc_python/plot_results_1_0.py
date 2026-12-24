# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Plots of what tests simulated. run.py draws them to its output path after the tests, and CI keeps them."""
from importlib import import_module
from pathlib import Path

from dsp_coproc_python.tb_dsp_coproc_1_0 import LFM_TESTS

# The plot, the module that draws it, and the tests it needs, each with the file that the test writes
PLOTS = (("correlator.png", "plot_correlator_1_0", {test: "correlator.npz" for test in LFM_TESTS}),
         ("nco.png", "plot_nco_1_0", {"tone_quality": "nco.npz"}),
         ("fir.png", "plot_fir_1_0", {"frequency_response": "fir.npz"}),
         ("down_converter.png", "plot_down_converter_1_0", {"down_converter": "down_converter.npz"}),
         ("resampler.png", "plot_resampler_1_0", {"tone_error": "resampler.npz"}),
         ("detections.png", "plot_detections_1_0", {"detected_echoes": "detections.npz"}),
         ("gps.png", "plot_gps_1_0", {"gps_one_second": "gps.npz"}))


def draw_results(results) -> None:
    """Draws each plot whose tests all ran"""
    report = results.get_report()
    folders = {name.split(".")[-1]: Path(test.path) for name, test in report.tests.items()}
    for name, module, tests in PLOTS:
        if not all(test in folders for test in tests):
            continue
        output = report.output_path / name
        output.unlink(missing_ok=True)
        try:
            draw = import_module(f"dsp_coproc_python.{module}").draw
            draw([folders[test] / file for test, file in tests.items()], output)
        except ModuleNotFoundError as error:
            print(f"No {name}: {error}. Install it with pip install -r requirements_ci.txt")
        except Exception as error:
            # A failed test may have left nothing to draw. Then go on: VUnit writes its report after this.
            if all(test.status == "passed" for test in report.tests.values()):
                raise
            print(f"No {name}: {type(error).__name__}: {error}")
        else:
            print(f"Plot: {output}")
