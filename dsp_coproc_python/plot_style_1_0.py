# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""What the plots of test results share"""
import matplotlib
import numpy as np

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

BLUE, ORANGE, AQUA, YELLOW = "#257de0", "#f47230", "#00b894", "#f2a600"
INK, SECONDARY, GRID, BAND = "#191919", "#666666", "#e6e6e6", "#f0f0f0"


def db(values, reference=1.0):
    return 20 * np.log10(np.maximum(np.abs(values) / reference, 1e-12))


def number(value: float) -> str:
    return f"{value:.1f}".replace("-", "\N{MINUS SIGN}")


def prepare(axes, title: str, subtitle: str, ylabel: str, xlabel: str = "") -> None:
    axes.set_title(title, loc="left", color=INK, fontsize=11.5, fontweight="bold", pad=22)
    axes.text(0, 1.03, subtitle, transform=axes.transAxes, color=SECONDARY, fontsize=9, va="bottom")
    axes.set_ylabel(ylabel, color=SECONDARY, fontsize=9)
    axes.set_xlabel(xlabel, color=SECONDARY, fontsize=9)
    axes.grid(axis="y", color=GRID, linewidth=0.8)
    axes.set_axisbelow(True)
    axes.tick_params(colors=SECONDARY, labelsize=9, length=0)
    for side in ("top", "right", "left"):
        axes.spines[side].set_visible(False)
    axes.spines["bottom"].set_color(GRID)


def legend(axes, columns: int) -> None:
    axes.legend(loc="upper left", bbox_to_anchor=(-0.01, -0.17), ncols=columns, frameon=False, fontsize=9,
                labelcolor=INK, handlelength=1.4, columnspacing=1.6, borderaxespad=0)


def reference_line(axes, level: float, text: str) -> None:
    """A limit or a theoretical value, with its name to the right of the plot"""
    axes.axhline(level, color=SECONDARY, linewidth=1.1, dashes=(6, 4), zorder=1)
    axes.text(1.01, level, text, transform=axes.get_yaxis_transform(), color=SECONDARY, fontsize=8.5, va="center")


def new_figure(height: float, title: str, subtitle: str):
    """A figure of 11 inches. Its plots go below height - 1.1 inches."""
    plt.rcParams["font.family"] = ["Liberation Sans", "DejaVu Sans"]
    figure = plt.figure(figsize=(11, height), facecolor="white")
    figure.text(0.07, 1 - 0.36 / height, title, fontsize=16, fontweight="bold", color=INK)
    figure.text(0.07, 1 - 0.57 / height, subtitle, fontsize=9.5, color=SECONDARY)
    return figure


def save(figure, output) -> None:
    figure.savefig(output, dpi=140)
    plt.close(figure)
