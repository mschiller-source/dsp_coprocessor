# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Draws the pulse compression that the lfm_ tests of dsp_coproc simulated"""
from pathlib import Path

import numpy as np

from dsp_coproc_python.plot_style_1_0 import (AQUA, BAND, BLUE, INK, ORANGE, SECONDARY, YELLOW, db, legend, new_figure,
                                              number, prepare, reference_line, save)


def interpolate(values, factor: int):
    """More points of a signal with a limited bandwidth"""
    spectrum = np.fft.fft(values)
    middle = (len(values) + 1) // 2
    return factor * np.fft.ifft(np.concatenate([spectrum[:middle], np.zeros((factor - 1) * len(values)),
                                                spectrum[middle:]]))


def draw_echoes(before, after, noisy) -> None:
    """What goes into the correlator, and what comes out"""
    rate, length = float(noisy["sample_rate"]) / 1e6, int(noisy["length"])
    given, level = db(noisy["given"], float(noisy["noise"])), db(noisy["output"], float(noisy["floor"]))
    time = np.arange(len(level)) / rate
    prepare(before, "In: three echoes, hidden in the noise",
            "Grey bands: where the echoes are, 10, 15 and 20 dB below the noise", "dB to the noise")
    prepare(after, "Out: each echo is one narrow peak, at the end of its band",
            f"In theory an echo gains {float(noisy['gain']):.1f} dB on the noise: 36.1 dB for 4096 samples, less 1.3 dB "
            "for the Hamming window", "dB to the noise", "Time (µs)")
    before.plot(time, given, color=SECONDARY, linewidth=0.35)
    after.plot(time, level, color=ORANGE, linewidth=0.5)
    after.text(0.4, 24, "It fills up in the\nfirst 32.8 µs", color=SECONDARY, fontsize=9, va="center")
    for axes in (before, after):
        axes.set_ylim(-30, 32)
        axes.set_xlim(0, time[-1])
    for peak, ratio in zip(noisy["peaks"], noisy["ratios"]):
        for axes in (before, after):
            axes.axvspan((peak - length + 1) / rate, peak / rate, color=BAND, zorder=0)
        after.plot(peak / rate, level[peak], "o", color=ORANGE, markersize=7, markeredgecolor="white", markeredgewidth=1.5)
        after.annotate(f"{number(level[peak])} dB\n({number(ratio)} dB before)", (peak / rate, level[peak]),
                       xytext=(9, 6), textcoords="offset points", color=INK, fontsize=9, va="center")


def draw_peak(axes, matched, hamming) -> None:
    """One echo without noise, close to the peak"""
    prepare(axes, "The peak: sidelobes as in theory", "One echo without noise. Dots: the samples that come out.",
            "dB to the peak", "Time from the peak (ns)")
    factor, reach = 16, 14
    to_ns = 1e9 / float(matched["sample_rate"])
    for data, color, name in ((matched, BLUE, "Reference as it is"), (hamming, ORANGE, "Reference with a Hamming window")):
        output, peak = data["sc32_output"], int(data["peak"])
        top = np.max(np.abs(output))
        fine = db(interpolate(output, factor), top)
        at = np.arange(len(fine)) / factor - peak
        part = np.abs(at) <= reach
        axes.plot(at[part] * to_ns, fine[part], color=color, linewidth=1.8, label=name)
        samples = np.arange(-reach, reach + 1)
        axes.plot(samples * to_ns, db(output[peak + samples], top), "o", color=color, markersize=4.5,
                  markeredgecolor="white", markeredgewidth=0.8)
        # The largest sidelobe that the theory allows
        level = float(data["sidelobe"])
        reference_line(axes, level, f"{number(level)} dB")
    axes.set_ylim(-80, 5)
    axes.set_xlim(-reach * to_ns, reach * to_ns)
    legend(axes, 2)


def draw_errors(axes, hamming) -> None:
    """The same echo from end to end, and what the arithmetic adds"""
    top, peak = np.max(np.abs(hamming["sc32_output"])), int(hamming["peak"])
    errors = {name: db(np.max(np.abs(hamming[name])), top) for name in ("sc32_error", "sc16_error")}
    prepare(axes, "The arithmetic: errors far below the signal",
            "Difference to double precision (after 0.001 dB of gain). Hamming window.",
            "dB to the peak", "Time from the peak (µs)")
    step = 32  # a line through the largest of so many samples
    for name, color, text in (("sc32_output", ORANGE, "Output"),
                              ("sc16_error", YELLOW, f"Error, 16 bit samples: at most {number(errors['sc16_error'])} dB"),
                              ("sc32_error", AQUA, f"Error, 32 bit samples: at most {number(errors['sc32_error'])} dB")):
        values = np.abs(hamming[name])
        values = values[:len(values) // step * step].reshape(-1, step).max(axis=1)
        at = ((np.arange(len(values)) + 0.5) * step - peak) / float(hamming["sample_rate"]) * 1e6
        level = db(values, top)
        axes.plot(at, np.where(level < -200, np.nan, level), color=color, linewidth=1.5, label=text)
    axes.set_ylim(-140, 5)
    axes.set_xlim(at[0], at[-1])
    legend(axes, 1)


def draw(files: list, output: Path) -> None:
    """From the files of lfm_matched, lfm_hamming and lfm_echoes_in_noise"""
    data = [np.load(path) for path in files]
    figure = new_figure(11.2, "Pulse compression in the simulated FPGA design",
                        "LFM pulse of 4096 samples, 100 MHz in 32.8 µs, at 125 MSPS. FFT and inverse FFT of 8192 points, "
                        "from memory to memory through dsp_coproc_1_0.")
    wide = figure.add_gridspec(2, 1, hspace=0.42, left=0.07, right=0.975, top=0.89, bottom=0.475)
    pair = figure.add_gridspec(1, 2, wspace=0.26, left=0.07, right=0.975, top=0.365, bottom=0.115)
    draw_echoes(figure.add_subplot(wide[0]), figure.add_subplot(wide[1]), data[2])
    draw_peak(figure.add_subplot(pair[0]), data[0], data[1])
    draw_errors(figure.add_subplot(pair[1]), data[1])
    save(figure, output)
