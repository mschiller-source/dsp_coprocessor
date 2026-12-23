#!/usr/bin/env python3
# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Draw the timing diagrams of the documentation

ip/<block>/docs/<name>.json becomes <name>.svg next to it. The .json files are written by the "timing" tests, see
dsp_coproc_python/coco_timing_1_0.py. They are WaveJSON, so the WaveDrom editor can open them too. This script
draws the part of that format that the tests use: p 0 1 x = . |
With --check nothing is written; the result is 1 if a drawing is not up to date.
"""
import argparse
import json
import sys
from html import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

CELL, ROW, HIGH, TOP = 30, 30, 18, 62  # width of a clock, height of a line and of a signal in it, top margin
INK, GREY, GRID, BUS, UNKNOWN = "#1f2933", "#667085", "#e4e7ec", "#d9e8fb", "#eef0f3"


def segments(wave: str, texts: list) -> list:
    """[(state, text, first cell, cell after the last)]. A gap belongs to the state it is in."""
    result = []
    texts = iter(texts)
    for cell, char in enumerate(wave):
        if char in ".|":
            state, text, first, _ = result.pop()
            result.append((state, text, first, cell + 1))
        else:
            result.append((char, next(texts) if char == "=" else "", cell, cell + 1))
    return result


def middle(wave: str, first: int, end: int) -> float:
    """Where a text is written: the middle of the longest part without a gap"""
    parts, start = [], first
    for cell in range(first, end + 1):
        if cell == end or wave[cell] == "|":
            parts.append((cell - start, (cell + start) / 2))
            start = cell + 1
    return max(parts)[1]


def draw_signal(signal: dict, left: float, top: float) -> list:
    wave = signal["wave"]
    low, high = top + HIGH, top
    if wave[0] == "p":
        points = []
        for cell in range(len(wave)):
            x = left + cell * CELL
            points += [(x, low), (x, high), (x + CELL / 2, high), (x + CELL / 2, low), (x + CELL, low)]
        return [polyline(points)]
    parts, points = [], []
    for state, text, first, end in segments(wave, signal.get("data", [])):
        x0, x1 = left + first * CELL, left + end * CELL
        if state in "01":
            y = high if state == "1" else low
            points += [(x0, y), (x1, y)]
            continue
        parts.append(polyline(points))
        points = []
        if state == "x":
            parts.append(f'<rect x="{x0 + 1:g}" y="{high:g}" width="{x1 - x0 - 2:g}" height="{HIGH}" fill="{UNKNOWN}"/>')
            continue
        corners = [(x0 + 3, high), (x1 - 3, high), (x1, high + HIGH / 2), (x1 - 3, low), (x0 + 3, low),
                   (x0, high + HIGH / 2)]
        path = " ".join(f"{x:g},{y:g}" for x, y in corners)
        parts.append(f'<polygon points="{path}" fill="{BUS}" stroke="{INK}" stroke-width="1.2"/>')
        parts.append(f'<text x="{left + middle(wave, first, end) * CELL:g}" y="{low - 5:g}" font-size="11" text-anchor="middle">'
                     f'{escape(text)}</text>')
    return parts + [polyline(points)]


def polyline(points: list) -> str:
    if not points:
        return ""
    path = " ".join(f"{x:g},{y:g}" for x, y in points)
    return f'<polyline points="{path}" fill="none" stroke="{INK}" stroke-width="1.5"/>'


def draw(diagram: dict) -> str:
    signals, clocks = diagram["signal"], diagram["clocks"]
    left = 24 + 7.3 * max(len(signal.get("name", "")) for signal in signals)
    heights = [ROW if signal else ROW / 2 for signal in signals]
    width, height = left + CELL * len(clocks) + 16, TOP + sum(heights) + 6
    title = diagram["head"]["text"]
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width:g}" height="{height:g}" '
             f'viewBox="0 0 {width:g} {height:g}" font-family="Helvetica, Arial, sans-serif" fill="{INK}" role="img">',
             "<!-- Drawn by scripts/generate_timing.py, do not edit. Copyright (c) 2026, Matthew Schiller. "
             "SPDX-License-Identifier: BSD-2-Clause -->",
             f"<title>{escape(title)}</title>",
             f'<rect width="{width:g}" height="{height:g}" fill="#ffffff"/>',
             f'<text x="12" y="22" font-size="14" font-weight="bold">{escape(title)}</text>',
             f'<text x="{left - 10:g}" y="46" font-size="11" text-anchor="end" fill="{GREY}">clock</text>']
    for cell, number in enumerate(clocks):
        x = left + cell * CELL
        parts.append(f'<line x1="{x:g}" y1="{TOP - 8}" x2="{x:g}" y2="{height - 6:g}" stroke="{GRID}"/>')
        if number is not None:
            parts.append(f'<text x="{x + CELL / 2:g}" y="46" font-size="11" text-anchor="middle" fill="{GREY}">'
                         f'{number}</text>')
    top = TOP
    for signal, space in zip(signals, heights):
        if signal:
            parts.append(f'<text x="{left - 10:g}" y="{top + HIGH - 4:g}" font-size="12" text-anchor="end" '
                         f'font-family="Menlo, Consolas, monospace">{escape(signal["name"])}</text>')
            parts += draw_signal(signal, left, top)
        top += space
    for cell, number in enumerate(clocks):
        if number is None:  # clocks that are left out
            x = left + (cell + 0.5) * CELL
            parts.append(f'<rect x="{x - 7:g}" y="{TOP - 10}" width="14" height="{height - TOP + 4:g}" fill="#ffffff"/>')
            parts.append(f'<text x="{x:g}" y="46" font-size="11" text-anchor="middle" fill="{GREY}">...</text>')
            for side in (-7, 7):
                parts.append(f'<line x1="{x + side:g}" y1="{TOP - 10}" x2="{x + side:g}" y2="{height - 6:g}" '
                             f'stroke="{GREY}" stroke-dasharray="3 3"/>')
    return "\n".join(filter(None, parts)) + "\n</svg>\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true", help="only compare")
    args = parser.parse_args()

    sources = sorted(ROOT.glob("ip/*/docs/*.json"))
    old = []
    for source in sources:
        drawing = source.with_suffix(".svg")
        text = draw(json.loads(source.read_text()))
        if drawing.exists() and drawing.read_text() == text:
            continue
        old.append(drawing.relative_to(ROOT).as_posix())
        if not args.check:
            drawing.write_text(text)
    for name in old:
        print(f"ERROR: {name} is not up to date, run scripts/generate_timing.py" if args.check else f"wrote {name}")
    if not old:
        print(f"the {len(sources)} timing diagrams are up to date")
    return 1 if old and args.check else 0


if __name__ == "__main__":
    sys.exit(main())
