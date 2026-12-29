# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The recordings of software/sample_ring/record_samples, for the receiver

    recorded = RecordedRings(Path("window"))        the folder with recording.json
    LiveReceiver(recorded.sources(seconds=60), Model, now=gps_seconds(recorded.start))

Samples that are missing are zeros in the files, as they are in a ring. So the receiver goes over them in the same way: like through a tunnel.
docs/live_samples.md says what the entries of recording.json mean.
"""
import datetime
import json
from pathlib import Path
from typing import Optional

from dsp_coproc_python.gnss.front_end_1_0 import BANDS, bands_for
from dsp_coproc_python.gnss.samples_1_0 import SC8, SC16, Recording

DESCRIPTION, PROGRAM, VERSION = "recording.json", "record_samples", 1
FORMATS = {"sc8": SC8, "sc16": SC16}
NEAR = 1000.0  # Hz: a radio is not exactly where it should be


class RecordedRings:
    def __init__(self, path: Path):
        """path: of the folder, or of recording.json"""
        path = Path(path)
        self.folder = path if path.is_dir() else path.parent
        content = json.loads((self.folder / DESCRIPTION).read_text(encoding="ascii"))
        if (content.get("program"), content.get("version")) != (PROGRAM, VERSION):
            raise ValueError(f"{self.folder / DESCRIPTION} is not from {PROGRAM}, or from another version of it")
        self.state, self.reason, self.seconds, self.files = content["state"], content["reason"], content["seconds"], content["files"]
        self.start = datetime.datetime.fromisoformat(content["utc"].replace("Z", "+00:00"))  # by the clock of that computer

    def sources(self, seconds: Optional[float] = None) -> dict:
        """Signal -> Source, as LiveReceiver and Receiver take it, for all signals that are in the files. seconds: how much of it"""
        sources = {}
        for entry in self.files:
            path, rate, center, count = self.folder / entry["name"], entry["rate"], entry["center"], entry["samples"]
            form = FORMATS[entry["format"]]
            if path.stat().st_size < count * form.size:
                raise ValueError(f"{path} is shorter than {DESCRIPTION} says")
            # One of the narrow bands as it is, or the wide stream with all of them. Behind `count` nobody knows what is in the file
            own = next((band for band in BANDS if abs(band.center - center) < NEAR), None)
            for band in (own,) if own else bands_for(rate, center):
                source = Recording(path, form, rate, 1 if own else band.decimation, center, None if own else band.center,
                                   count / rate if seconds is None else min(seconds, count / rate))
                source.begin = entry["begin"]
                sources.update(dict.fromkeys(band.signals, source))
        return sources

    def _lost(self, name: str) -> str:
        """In the ring that has lost most"""
        lost, gaps = max((sum(count for _, count in entry[name]) / entry["rate"], len(entry[name])) for entry in self.files)
        return f"{lost:.4f} s in {gaps} gaps"

    def __str__(self) -> str:
        states = {"complete": "", "running": ". It is not complete: it goes on, or the computer was switched off"}
        unlisted = max(entry["unlisted_gaps_of_radio"] for entry in self.files)
        return f"{self.seconds:.1f} s from {self.start:%Y-%m-%d %H:%M:%S} UTC on, by the clock of that computer; lost by the radio " \
               f"{self._lost('lost_by_radio')}, by the recorder {self._lost('lost_by_recorder')}" + \
               (f", and {unlisted} more gaps of the radio whose places nobody knows" if unlisted else "") + \
               states.get(self.state, f". It has stopped early: {self.reason}")
