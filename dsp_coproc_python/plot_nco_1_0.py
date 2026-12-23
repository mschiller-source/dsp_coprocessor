# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Draws how clean the output of the NCO is, from the test tone_quality of pkt_nco"""
from pathlib import Path

import numpy as np

from dsp_coproc_python.plot_style_1_0 import (AQUA, BLUE, INK, ORANGE, SECONDARY, new_figure, number, prepare,
                                              reference_line, save)
from dsp_coproc_python.spectrum_1_0 import without_tone

GUARANTEED = 101.9  # dB, see nco_sincos_1_0


def draw_spectrum(axes, levels, color, title: str, subtitle: str, xlabel: str = "") -> None:
    """In order of frequency, with the largest level of each group of bins so that no spur is lost"""
    group = 16
    spurs = without_tone(levels)
    worst = int(np.argmax(spurs))
    frequency = np.fft.fftshift(np.fft.fftfreq(len(levels))).reshape(-1, group).mean(axis=1)
    prepare(axes, title, subtitle, "dB to the tone", xlabel)
    axes.plot(frequency, np.fft.fftshift(levels).reshape(-1, group).max(axis=1), color=color, linewidth=0.8)
    at = np.fft.fftfreq(len(levels))[worst]
    axes.plot(at, spurs[worst], "o", color=color, markersize=7, markeredgecolor="white", markeredgewidth=1.5)
    axes.annotate(f"Largest spur {number(spurs[worst])} dB", (at, spurs[worst]), xytext=(8, 2), textcoords="offset points",
                  color=INK, fontsize=9, va="center")
    axes.set_xlim(-0.5, 0.5)
    axes.set_ylim(-180, 5)


def draw(files: list, output: Path) -> None:
    data = np.load(files[0])
    figure = new_figure(11.2, "Spectrum of the simulated NCO",
                        "48 bit phase, 1024 x 18 bit quarter sine table with first order correction, 18 bit I and Q. "
                        "65,536 samples from the VHDL of pkt_nco_1_0.")
    grid = figure.add_gridspec(3, 1, hspace=0.55, left=0.07, right=0.87, top=0.885, bottom=0.055)
    draw_spectrum(figure.add_subplot(grid[0]), data["any"], BLUE, "A frequency like most others, without dither",
                  "12.345678 MHz at 125 MSPS")
    pair = grid[1].subgridspec(1, 2, wspace=0.2)
    draw_spectrum(figure.add_subplot(pair[0]), data["worst"], ORANGE, "The worst case found, without dither",
                  "1/8 of the sample rate, at its worst starting phase", "Frequency / sample rate")
    draw_spectrum(figure.add_subplot(pair[1]), data["worst_dithered"], AQUA, "The same with dither",
                  "29 bits of dither: most of the spur becomes noise", "Frequency / sample rate")
    axes = figure.add_subplot(grid[2])
    frequency, level = data["sweep"].T
    prepare(axes, f"Every one of {len(level):,} frequencies is better than the goal of 100 dB",
            "Without dither, at random phases, from the model that the VHDL matches bit for bit. The lower ones repeat after "
            "a few samples.", "SFDR (dB)", "Frequency / sample rate")
    axes.plot((frequency + 0.5) % 1 - 0.5, level, "o", color=BLUE, markersize=4, markeredgecolor="white", markeredgewidth=0.5)
    axes.set_xlim(-0.5, 0.5)
    axes.set_ylim(75, 145)
    reference_line(axes, 80, "80 dB: required")
    reference_line(axes, 100, "100 dB: goal")
    axes.text(1.01, 107, f"Least: {number(np.min(level))} dB\n(never below\n{number(GUARANTEED)} dB)",
              transform=axes.get_yaxis_transform(), color=SECONDARY, fontsize=8.5, va="bottom")
    save(figure, output)
