# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Timing diagrams for the documentation, recorded from the simulation

A test records some signals and compares them with ip/<block>/docs/<name>.json. So a diagram cannot say
anything else than what the hardware does. The files are WaveJSON, the format of WaveDrom, and
scripts/generate_timing.py draws them. When the timing of a block was changed on purpose:

    python run.py --update-timing "*.timing"
    python scripts/generate_timing.py
"""
import json
import os
from pathlib import Path

import cocotb
from cocotb.triggers import FallingEdge

UPDATE = os.environ.get("DSP_COPROC_UPDATE_TIMING") == "1"
IP = Path(__file__).resolve().parent.parent / "ip"
# JSON has no comments. This is a key that nothing looks for, see scripts/check_licences.py.
NOTICE = "Copyright (c) 2026, Matthew Schiller. SPDX-License-Identifier: BSD-2-Clause"


def bit(handle, index=None, when=None):
    """Reads a signal of one bit: 0, 1, or None if it is neither, or while the bit "when" is not 1"""
    def read():
        if when is not None and when() != 1:
            return None
        value = str(handle.value)
        value = value if index is None else value[len(value) - 1 - index]
        return int(value) if value in ("0", "1") else None
    return read


def label(handle, text, when=None):
    """Reads a bus: text(value), a string, or None while the bit "when" is not 1"""
    def read():
        if (when is None or when() == 1) and handle.value.is_resolvable:
            return text(handle.value)
        return None
    return read


class Timing:
    """Records signals from the moment it is made, one value in each clock. In the diagram a clock starts with
    the rising edge, so what valid and ready show in a clock is what the edge at its end acts on."""

    def __init__(self, clock, lines: dict):
        """lines: {name: function that gives 0, 1, a text, or None for unknown}. A name of spaces is a gap."""
        self.lines = lines
        self.columns = []
        self._task = cocotb.start_soon(self._record(clock))

    async def _record(self, clock):
        while True:
            await FallingEdge(clock)
            self.columns.append([read() if read else None for read in self.lines.values()])

    @property
    def clocks(self) -> int:
        return len(self.columns)

    def finish(self, block: str, name: str, title: str, cuts=()) -> None:
        """Ends the recording. cuts are ranges of clocks to leave out, (first, last)."""
        self._task.cancel()
        numbers = []
        for clock in range(self.clocks):
            if any(first <= clock <= last for first, last in cuts):
                if numbers[-1] is not None:
                    numbers.append(None)
            else:
                numbers.append(clock)
        text = self._wave_json(title, numbers)
        path = IP / block / "docs" / f"{name}.json"
        if UPDATE:
            path.parent.mkdir(exist_ok=True)
            path.write_text(text)
            return
        assert path.exists() and path.read_text() == text, (
            f"the timing is not that of {path.relative_to(IP.parent)}. If that is on purpose see coco_timing_1_0.py")

    def _wave_json(self, title: str, numbers: list) -> str:
        signals = [{"name": "i_clk", "wave": "p" + "".join("|" if n is None else "." for n in numbers[1:])}]
        for position, (name, read) in enumerate(self.lines.items()):
            if read is None:
                signals.append({})
                continue
            wave, texts, before = "", [], "nothing yet"
            for number in numbers:
                value = before if number is None else self.columns[number][position]
                if number is None:
                    wave += "|"
                elif value == before:
                    wave += "."
                elif value is None:
                    wave += "x"
                elif isinstance(value, str):
                    wave += "="
                    texts.append(value)
                else:
                    wave += str(value)
                before = value
            signals.append({"name": name, "wave": wave, **({"data": texts} if texts else {})})
        lines = ",\n".join("  " + json.dumps(signal) for signal in signals)
        return (f'{{"notice": {json.dumps(NOTICE)},\n "head": {json.dumps({"text": title})},\n "clocks": {json.dumps(numbers)},\n'
                f' "signal": [\n{lines}\n ]}}\n')
