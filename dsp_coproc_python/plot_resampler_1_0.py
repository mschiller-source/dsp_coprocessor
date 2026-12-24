# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Draws the resampler: its error, and a signal before and after it, from the test tone_error of pkt_resampler"""
from pathlib import Path

import numpy as np

from dsp_coproc_python.plot_style_1_0 import AQUA, BAND, BLUE, INK, ORANGE, SECONDARY, new_figure, number, prepare, save
from dsp_coproc_python.spectrum_1_0 import spectrum


def draw_error(axes, data) -> None:
    prepare(axes, "Largest error of a result, for a tone at each frequency",
            "Line: calculated from the coefficients, the worst of all positions. Dots: simulated, in 976 results",
            "dB to the tone", "Frequency / input sample rate")
    axes.axvspan(0.4, 0.45, color=BAND, zorder=0)
    axes.plot(data["grid"], data["expected"], color=BLUE, linewidth=1.8)
    axes.plot(data["frequencies"], data["errors"], "o", color=ORANGE, markersize=7, markeredgecolor="white", markeredgewidth=1.5)
    for edge, place in ((1 / 3, (-12, 16)), (0.4, (-12, 12))):
        level = np.max(data["expected"][data["grid"] <= edge])
        axes.annotate(f"{number(level)} dB up to {'1/3' if edge < 0.35 else '0.4'}", (edge, level), xytext=place,
                      textcoords="offset points", color=INK, fontsize=9, ha="right")
    axes.set_xlim(0, 0.45)
    axes.set_ylim(-100, -20)


def draw_spectrum(axes, samples, rate: float, title: str, subtitle: str, color, edge) -> None:
    level = np.fft.fftshift(spectrum(samples, full_scale=True))
    frequency = np.fft.fftshift(np.fft.fftfreq(len(level))) * rate / 1e6
    prepare(axes, title, subtitle, "dB to full scale", "Frequency (MHz)")
    axes.plot(frequency, level, color=color, linewidth=0.8)
    for side in (-1, 1):
        axes.axvspan(side * rate / 2e6, side * edge, color=BAND, zorder=0)
    axes.set_xlim(-edge, edge)
    axes.set_ylim(-150, 5)


def draw(files: list, output: Path) -> None:
    data = np.load(files[0])
    rates = float(data["input_rate"]), float(data["output_rate"])
    figure = new_figure(8.4, "The simulated resampler, from 30.72 to 20.46 MSPS",
                        "Through the VHDL of pkt_resampler_1_0: half-band filter and Farrow filter, 18-bit coefficients, 341 results "
                        "for 512 samples.")
    grid = figure.add_gridspec(2, 2, hspace=0.5, wspace=0.17, left=0.07, right=0.975, top=0.86, bottom=0.075)
    draw_error(figure.add_subplot(grid[0, :]), data)
    edge = rates[0] / 2e6
    draw_spectrum(figure.add_subplot(grid[1, 0]), data["given"], rates[0], "In: 30.72 MSPS",
                  "Three tones of \N{MINUS SIGN}12 dB, one of \N{MINUS SIGN}52 dB", BLUE, edge)
    axes = figure.add_subplot(grid[1, 1])
    draw_spectrum(axes, data["output"], rates[1], "Out: 20.46 MSPS", "The same tones. Grey: beyond the new sample rate", AQUA, edge)
    level = spectrum(data["output"], full_scale=True)
    position = np.fft.fftfreq(len(level)) * rates[1] / rates[0]  # relative to the input rate
    others = np.min([np.abs(position - tone) for tone in data["tones"]], axis=0) > 0.0015
    axes.axhline(level[others].max(), color=SECONDARY, linewidth=1.1, dashes=(6, 4))
    axes.text(0, level[others].max() + 3, f"Everything else is below {number(level[others].max())} dB", color=INK, fontsize=9, ha="center")
    save(figure, output)
