# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Draws the detections of a GPS satellite, from the test gps_one_second of dsp_coproc"""
from pathlib import Path

import numpy as np

from dsp_coproc_python.gps_1_0 import BIT_CODES
from dsp_coproc_python.plot_detections_1_0 import mark
from dsp_coproc_python.plot_style_1_0 import AQUA, BLUE, INK, ORANGE, SECONDARY, db, new_figure, prepare, save

SHOWN_BITS = 20


def draw(files: list, output: Path) -> None:
    data = np.load(files[0])
    period, milliseconds, prn = int(data["period"]), int(data["milliseconds"]), int(data["prn"])
    samples, magnitude, noise = data["samples"], data["magnitude"], data["noise"]
    over, threshold = magnitude - noise, float(data["threshold"])
    figure = new_figure(9.4, f"GPS satellite PRN {prn} found in a recording by the simulated FPGA design",
                        "All blocks of dsp_coproc_1_0 on one route: down converter to 4.092 MSPS, correlator with the C/A code, and CFAR "
                        "detector.")
    figure.text(0.07, 0.012, "Recording of GPS L1 signals by Daniel Estévez, CC BY 4.0, resampled to 15.36 MSPS and with noise added",
                fontsize=8.5, color=SECONDARY)
    grid = figure.add_gridspec(3, 2, hspace=0.66, wspace=0.16, left=0.07, right=0.975, top=0.86, bottom=0.085, width_ratios=(1.7, 1))

    axes = figure.add_subplot(grid[0, :])
    prepare(axes, f"{len(samples)} detections in {milliseconds} ms: one for each period of the code",
            "Level of each detection above the noise around it", "dB", "Time in ms")
    axes.plot(samples / period, over, "o", color=BLUE, markersize=2.6, markeredgewidth=0)
    axes.axhline(threshold, color=ORANGE, linewidth=1.3)
    axes.text(milliseconds * 0.995, threshold - 0.35, "Threshold", color=INK, fontsize=9, ha="right", va="top")
    axes.set_xlim(0, milliseconds)
    axes.set_ylim(threshold - 2.5, max(over) + 1)

    level = db(data["output"])
    axes = figure.add_subplot(grid[1, 0])
    prepare(axes, "Behind the correlator: the first milliseconds", "Dots: detections. Everything else is noise", "dB to full scale", "Time in ms")
    axes.plot(np.arange(len(level)) / period, level, color=BLUE, linewidth=0.35, alpha=0.85)
    inside = samples < len(level)
    for at, top in zip(samples[inside], magnitude[inside]):
        mark(axes, at / period, top)
    axes.set_xlim(0, len(level) / period)
    axes.set_ylim(max(level) - 45, max(level) + 4)

    axes = figure.add_subplot(grid[1, 1])
    prepare(axes, "One code from close up", "The peak is 2 chips wide at its foot, as the code has to have it", "", "Chips from the peak")
    number = int(np.argmax(np.where(inside, over, 0)))
    near = np.arange(-24, 25)
    axes.plot(near / 4, level[samples[number] + near], "-o", color=BLUE, linewidth=1.2, markersize=3.5, markeredgewidth=0)
    axes.plot(near / 4, np.full(len(near), noise[number] + threshold), color=ORANGE, linewidth=1.3)
    axes.plot(0, magnitude[number], "o", color=AQUA, markersize=5.5, zorder=4)
    axes.set_xlim(-6, 6)
    axes.set_ylim(max(level) - 45, max(level) + 4)

    axes = figure.add_subplot(grid[2, :])
    codes, steps = data["codes"], data["steps"]
    turned = np.cumsum(np.abs(steps) > 90) % 2
    # The phase since the first code, without the carrier: 0 or 180 degrees, and what noise adds to it
    phase = np.where(turned, 180, 0) + np.where(np.abs(steps) > 90, (steps % 360) - 180, steps)
    last = min(milliseconds, SHOWN_BITS * BIT_CODES)
    edges = codes[np.abs(steps) > 90]
    first_edge = int(edges[0]) % BIT_CODES
    prepare(axes, "The data of the satellite: its bits turn the phase by 180 degrees",
            f"Phase of the detections without the carrier, the first {last} ms. Lines: every {BIT_CODES} ms, the length of a bit",
            "Degrees", "Code period")
    for edge in range(first_edge, last + 1, BIT_CODES):
        axes.axvline(edge - 0.5, color="#d5d5d2", linewidth=0.8, zorder=0)
    axes.plot(codes, phase, "o", color=AQUA, markersize=4, markeredgewidth=0)
    axes.set_xlim(0, last)
    axes.set_ylim(-70, 250)
    axes.set_yticks((0, 90, 180))
    save(figure, output)
