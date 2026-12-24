# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Draws the down converter, from the test down_converter of dsp_coproc"""
from pathlib import Path

import numpy as np

from dsp_coproc_python.plot_style_1_0 import (AQUA, BAND, BLUE, INK, ORANGE, SECONDARY, new_figure, number, prepare,
                                              save)
from dsp_coproc_python.spectrum_1_0 import spectrum


def mark(axes, x, y, text, color, right=True) -> None:
    axes.plot(x, y, "o", color=color, markersize=7, markeredgecolor="white", markeredgewidth=1.5)
    axes.annotate(text, (x, y), xytext=(9 if right else -9, 0), textcoords="offset points", color=INK, fontsize=9, va="center",
                  ha="left" if right else "right")


def draw(files: list, output: Path) -> None:
    data = np.load(files[0])
    rate, decimation, tuned = float(data["sample_rate"]), int(data["decimation"]), float(data["tuned"])
    kept = rate / decimation / 1e6 / 2
    figure = new_figure(8.2, "The down converter in the simulated FPGA design",
                        "NCO, multiplier and FIR, from memory to memory through dsp_coproc_1_0. 125 MSPS in, "
                        f"{rate / decimation / 1e6:.4f} MSPS out, {64 * decimation} taps.")
    grid = figure.add_gridspec(2, 1, hspace=0.45, left=0.07, right=0.975, top=0.85, bottom=0.075)

    given = np.fft.fftshift(spectrum(data["given"], full_scale=True))
    axes = figure.add_subplot(grid[0])
    prepare(axes, "In: two strong tones, and two weak ones that hardly show",
            f"Grey: the band around {tuned / 1e6:.1f} MHz that is kept", "dB to full scale", "Frequency (MHz)")
    frequency = np.fft.fftshift(np.fft.fftfreq(len(given))) * rate / 1e6
    axes.axvspan(tuned / 1e6 - kept, tuned / 1e6 + kept, color=BAND, zorder=0)
    axes.plot(frequency, given, color=BLUE, linewidth=0.6)
    for offset, level in data["others"]:
        mark(axes, (tuned + offset) / 1e6, level, f"{number(level)} dB", ORANGE)
    axes.set_xlim(-rate / 2e6, rate / 2e6)
    axes.set_ylim(-165, 5)

    after = np.fft.fftshift(spectrum(data["output"], full_scale=True))
    axes = figure.add_subplot(grid[1])
    prepare(axes, "Out: the weak tones stand out, and the strong ones are 100 dB down",
            "Dashed: where the filter lets the strong tones fold to", "dB to full scale",
            f"Distance from {tuned / 1e6:.1f} MHz (MHz)")
    frequency = np.fft.fftshift(np.fft.fftfreq(len(after))) * 2 * kept
    axes.plot(frequency, after, color=AQUA, linewidth=0.8)
    for offset, level in data["wanted"]:
        mark(axes, offset / 1e6, level, f"{number(level)} dB", AQUA)
    for offset, level in data["others"]:
        folded = (offset / 1e6 + kept) % (2 * kept) - kept
        axes.axvline(folded, color=ORANGE, linewidth=1.1, dashes=(6, 4))
        near = np.abs(frequency - folded) < 0.03
        axes.text(folded + 0.05, -62, f"{number(level)} dB before,\n{number(np.max(after[near]))} dB now",
                  color=SECONDARY, fontsize=9, va="center")
    axes.set_xlim(-kept, kept)
    axes.set_ylim(-165, 5)
    save(figure, output)
