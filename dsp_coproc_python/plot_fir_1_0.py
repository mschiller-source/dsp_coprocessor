# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Draws the frequency response of the FIR, from the test frequency_response of pkt_fir"""
from pathlib import Path

import numpy as np

from dsp_coproc_python.plot_style_1_0 import BAND, BLUE, INK, SECONDARY, new_figure, number, prepare, save

DECIMATIONS = (1, 2, 4, 8, 16)


def highest(frequency, level, points: int = 700) -> tuple:
    """The largest level of each group of points, so that no lobe is lost"""
    group = max(1, len(level) // points)
    count = len(level) // group * group
    return frequency[:count].reshape(-1, group).mean(axis=1), level[:count].reshape(-1, group).max(axis=1)


def draw_response(axes, data, decimation: int, xlabel: str) -> None:
    frequency, level = data["frequency"], data[f"level_{decimation}"]
    edge, attenuation = float(data[f"edge_{decimation}"]), float(data[f"attenuation_{decimation}"])
    if decimation == 1:
        prepare(axes, "/1: 64 taps", "A channel filter for half of the band. Nothing folds.", "dB", xlabel)
        stop = [(0.3, 0.5)]
    else:
        prepare(axes, f"/{decimation}: {64 * decimation} taps", "Grey: folds into the pass band", "dB", xlabel)
        stop = [(k / decimation - edge, min(k / decimation + edge, 0.5)) for k in range(1, decimation // 2 + 1)]
    for begin, end in stop:
        axes.axvspan(begin, end, color=BAND, zorder=0)
    axes.plot(*highest(frequency, level), color=BLUE, linewidth=1.1)
    axes.plot([stop[0][0], 0.5], [-attenuation] * 2, color=SECONDARY, linewidth=1.1, dashes=(6, 4))
    axes.text(0.497, -attenuation + 3, f"{number(-attenuation)} dB", color=INK, fontsize=9, ha="right", va="bottom")
    axes.set_xlim(0, 0.5)
    axes.set_ylim(-150, 8)


def draw_pass_band(axes, data) -> None:
    ripple = max(float(data[f"ripple_{decimation}"]) for decimation in DECIMATIONS)
    prepare(axes, "Pass band of /16", f"All five filters stay within {ripple:.4f} dB of 0 dB", "dB",
            "Frequency / output sample rate")
    part = data["frequency"] <= 0.5 / 16
    axes.plot(data["frequency"][part] * 16, data["level_16"][part], color=BLUE, linewidth=1.8)
    axes.axvspan(0.45, 0.5, color=BAND, zorder=0)
    axes.text(0.445, -0.0085, "Pass band ends\nat 0.45", color=SECONDARY, fontsize=9, ha="right", va="center")
    axes.set_xlim(0, 0.5)
    axes.set_ylim(-0.01, 0.002)


def draw(files: list, output: Path) -> None:
    data = np.load(files[0])
    figure = new_figure(10.6, "Frequency response of the simulated FIR filter",
                        "From impulses through the VHDL of pkt_fir_1_0 with 32 DSPs each for I and Q, 18 bit coefficients. "
                        "Low passes of fir_coefficients_1_0.py.")
    grid = figure.add_gridspec(3, 2, hspace=0.5, wspace=0.2, left=0.07, right=0.975, top=0.875, bottom=0.06)
    for place, decimation in enumerate(DECIMATIONS):
        draw_response(figure.add_subplot(grid[place // 2, place % 2]), data, decimation,
                      "Frequency / input sample rate" if place == 4 else "")
    draw_pass_band(figure.add_subplot(grid[2, 1]), data)
    save(figure, output)
