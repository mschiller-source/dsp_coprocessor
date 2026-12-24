# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Draws the detection of echoes, from the test detected_echoes of dsp_coproc"""
from pathlib import Path

import numpy as np

from dsp_coproc_python.plot_style_1_0 import AQUA, BLUE, INK, ORANGE, db, new_figure, number, prepare, save


def mark(axes, x, y, text="", offset=(0, 9)) -> None:
    axes.plot(x, y, "o", color=AQUA, markersize=8, markeredgecolor="white", markeredgewidth=1.5, zorder=4)
    if text:
        axes.annotate(text, (x, y), xytext=offset, textcoords="offset points", color=INK, fontsize=9, ha="center", va="bottom")


def draw(files: list, output: Path) -> None:
    data = np.load(files[0])
    level, threshold = db(data["output"]), data["threshold"] - 20 * np.log10(1 << 26)
    found, magnitude, phase = data["samples"], data["magnitude"], data["phase"]
    length = int(data["length"])
    count = len(level)
    figure = new_figure(9.4, "Echoes found by the simulated FPGA design",
                        "Correlator and CFAR detector on one route through dsp_coproc_1_0. Samples go in from memory, and only the "
                        "list of detections comes back.")
    grid = figure.add_gridspec(3, 2, hspace=0.62, wspace=0.16, left=0.07, right=0.975, top=0.86, bottom=0.065,
                               height_ratios=(0.75, 1.25, 1))
    begins = [int(peak) - length + 1 for peak in data["peaks"]]

    axes = figure.add_subplot(grid[0, :])
    prepare(axes, "In: noise with five echoes, 3 to 20 dB below it", "Bars: where the echoes are, each 4096 samples long",
            "dB to full scale", "Sample")
    axes.plot(db(data["given"]), color=BLUE, linewidth=0.3, alpha=0.8)
    for row, begin in enumerate(begins):
        axes.plot((begin, begin + length), (4 + 5 * (row % 2),) * 2, color=ORANGE, linewidth=3, solid_capstyle="butt")
    axes.set_xlim(0, count)
    axes.set_ylim(-70, 12)

    axes = figure.add_subplot(grid[1, :])
    prepare(axes, f"Behind the correlator: {len(found)} detections, and no false one",
            f"{np.count_nonzero(data['crossing'])} samples are above the threshold, and the grouping keeps the highest ones. "
            "Labels: level above the noise, and phase", "dB to full scale", "Sample")
    axes.plot(level, color=BLUE, linewidth=0.4, alpha=0.85)
    axes.plot(threshold, color=ORANGE, linewidth=1.3)
    axes.text(4300, threshold[4300] + 3.5, "Threshold", color=INK, fontsize=9, ha="center")
    shifts = {0: (-34, 5), 1: (36, 5), 3: (34, 5)}
    for at, (sample, top, noise, angle) in enumerate(zip(found, magnitude, data["noise"], phase)):
        mark(axes, sample, top, f"{number(top - noise)} dB, {angle:.0f}°".replace("-", "\N{MINUS SIGN}"), shifts.get(at, (0, 9)))
    axes.set_xlim(0, count)
    axes.set_ylim(-75, max(magnitude) + 12)

    for column, (first, last, title, subtitle) in enumerate((
            (0, 1, "Two echoes 20 samples apart", "Orange dots: above the threshold, but next to a higher one"),
            (2, 3, "A weak echo 300 samples behind one 17 dB stronger", "The threshold is higher only close to the strong one"))):
        axes = figure.add_subplot(grid[2, column])
        middle = (int(data["peaks"][first]) + int(data["peaks"][last])) / 2
        half = 60 if column == 0 else 260
        prepare(axes, title, subtitle, "dB to full scale" if column == 0 else "", "Sample")
        part = slice(int(middle) - half, int(middle) + half + 1)
        position = np.arange(count)[part]
        axes.plot(position, level[part], color=BLUE, linewidth=1.2)
        axes.plot(position, threshold[part], color=ORANGE, linewidth=1.3)
        others = [at for at in np.flatnonzero(data["crossing"]) if at not in found and part.start <= at < part.stop]
        axes.plot(others, level[others], "o", color=ORANGE, markersize=5, markeredgecolor="white", markeredgewidth=1, zorder=3)
        for sample, top in zip(found, magnitude):
            if part.start <= sample < part.stop:
                mark(axes, sample, top)
        axes.set_xlim(part.start, part.stop - 1)
        axes.set_ylim(-75, max(level[part]) + 6)
        axes.locator_params(axis="x", nbins=5, integer=True)
    save(figure, output)
