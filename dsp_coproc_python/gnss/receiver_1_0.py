# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""A receiver for GPS L1 C/A, Galileo E1 and BeiDou B1C, in Python and floating point

    python scripts/fetch_gnss_data.py --orbits 2022-03-27
    python -m dsp_coproc_python.gnss.receiver_1_0 test_data/GPS-L1-2022-03-27_15M36.sc16 --rate 15.36e6 --decimation 3 --day 2022-03-27

It shows what the receiver in the FPGA has to do, and gives the numbers to compare that one with. The antenna must not move.

1. Look for all satellites of GPS, follow those that are there, and read the time in their data.
2. Work out the position with GPS alone.
3. That says which satellites of the other systems are up, and at which frequency. Look for them only there, and follow them.
4. Work out the position with all systems, once a second.
"""
import argparse
import datetime
import multiprocessing
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import numpy as np

from dsp_coproc_python.gnss.navigation_1_0 import galileo_time, gps_time
from dsp_coproc_python.gnss.orbits_1_0 import BEIDOU_BEHIND_GPS, Orbit, Orbits, orbit_file, week_difference
from dsp_coproc_python.gnss.position_1_0 import Fix, Sent, geodetic, look, solve
from dsp_coproc_python.gnss.samples_1_0 import Samples
from dsp_coproc_python.gnss.search_1_0 import Found, Search
from dsp_coproc_python.gnss.signals_1_0 import BEIDOU_B1C, GALILEO_E1, GPS_L1CA, PROMPT, PROMPT_DATA, SPEED_OF_LIGHT, Signal
from dsp_coproc_python.gnss.tracking_1_0 import Track, follow

SEARCH_SECONDS = {"G": 0.02, "E": 0.4, "C": 0.5}  # how much of the recording a search adds up
AIDED_WIDTH = 50.0          # Hz to each side of the expected frequency
LOWEST = np.radians(5)      # satellites below this are not looked for
SETTLED = 4                 # seconds from the start until the first position
SAME_TIME = 1e-6            # seconds


@dataclass
class Satellite:
    track: Track
    found: Found
    reference: Optional[tuple] = None  # (chips since the first record, time of the satellite in the time of its system)
    source: str = "no time"            # where this time comes from
    problem: str = ""                  # why it is not used
    marks: tuple = ()                  # what its data said about the time
    orbit: Optional[Orbit] = None

    @property
    def name(self) -> str:
        return self.track.satellite

    def sent(self, sample: float) -> float:
        """When it sent what arrives at this sample: seconds of the week by its own clock, in the time of its system"""
        chips, time = self.reference
        return time + (self.track.chips(sample) - chips) / self.track.signal.chip_rate


_samples = None  # of the processes that follow the satellites: they inherit it, so nobody has to copy it


def _share(samples: Samples):
    global _samples
    _samples = samples


def _follow(job: tuple) -> Track:
    return follow(_samples, *job)


class Receiver:
    def __init__(self, samples: Samples, orbits: Orbits, processes: int = 1):
        self.samples, self.orbits, self.processes = samples, orbits, processes
        self.satellites = {}
        self.start = None    # a time near the start of the recording, that all others are counted on from, also over the end of a week
        self.gps_only = {}   # second -> Fix
        self.fixes = {}

    def run(self) -> dict:
        """The positions with all systems: second of the recording -> Fix. Seconds without enough satellites are left out"""
        if self.samples.seconds < SETTLED + 1:
            raise ValueError(f"the recording has {self.samples.seconds:.1f} s and needs at least {SETTLED + 1}, "
                             "better 14: each satellite of GPS says every 6 s what time it is, and that takes 1.2 s")
        self._find_gps()
        self.gps_only = self._all_fixes("G")
        if not self.gps_only:
            problems = ", ".join(f"{name}: {s.problem or 'good'}" for name, s in self.satellites.items())
            raise ValueError(f"no position with GPS. The satellites are: {problems or 'none found'}")
        for signal in (GALILEO_E1, BEIDOU_B1C):
            self._find_others(signal)
        self.fixes = self._all_fixes("GEC")
        return self.fixes

    def _all_fixes(self, systems: str) -> dict:
        fixes = {}
        for second in range(SETTLED, int(self.samples.seconds - 1) + 1):
            try:
                fixes[second] = self.fix(second, systems)
            except ValueError:  # not enough satellites
                continue
        return fixes

    def fix(self, second: float, systems: str = "GEC") -> Fix:
        sample = second * self.samples.rate
        sent = []
        for satellite in self.satellites.values():
            if satellite.problem or satellite.name[0] not in systems or not satellite.track.follows(sample):
                continue
            time = satellite.sent(sample) + (BEIDOU_BEHIND_GPS if satellite.name[0] == "C" else 0)
            sent.append(Sent(satellite.orbit, time))
        return solve(sent, self.orbits.ionosphere)

    def _follow_all(self, signal: Signal, found: dict):
        jobs = [(signal, prn, f) for prn, f in found.items()]
        if self.processes == 1:
            _share(self.samples)
            tracks = list(map(_follow, jobs))
        else:
            context = multiprocessing.get_context("fork")
            with ProcessPoolExecutor(self.processes, context, _share, (self.samples,)) as pool:
                tracks = list(pool.map(_follow, jobs))
        for track, (_, prn, f) in zip(tracks, jobs):
            satellite = Satellite(track, f)
            self.satellites[satellite.name] = satellite
            if track.good.stop <= track.good.start:
                satellite.problem = "not locked"

    def _check_orbit(self, satellite: Satellite, time: float):
        satellite.orbit = orbit = self.orbits.find(satellite.name, time)  # one for the whole recording
        if orbit is None:
            satellite.problem = satellite.problem or "no orbit"
        elif not orbit.healthy:
            satellite.problem = satellite.problem or "unhealthy"

    def _find_gps(self):
        search = Search(self.samples, GPS_L1CA, SEARCH_SECONDS["G"])
        found = {prn: f for prn in GPS_L1CA.prns if (f := search.find(prn))}
        self._follow_all(GPS_L1CA, found)
        for satellite in self.satellites.values():
            track = satellite.track
            satellite.marks = marks = tuple(gps_time(track.sums[:track.good.stop, PROMPT]))
            if not marks:
                satellite.problem = satellite.problem or "no time"
                continue
            starts = [mark.time - mark.record * GPS_L1CA.period for mark in marks]
            if any(abs(week_difference(start, starts[0])) > SAME_TIME for start in starts):
                satellite.problem = satellite.problem or "different times"
                continue
            if self.start is None:
                self.start = starts[0]
            time = self.start + week_difference(marks[0].time, self.start)
            satellite.reference = (marks[0].record * GPS_L1CA.chips, time)
            satellite.source = "subframe"
            self._check_orbit(satellite, time)

    def _expected(self, name: str, second: float) -> Optional[tuple]:
        """(time of the satellite at which it sends what arrives then, in the time of its system, elevation), from the position that GPS gave"""
        position = np.mean([fix.position for fix in self.gps_only.values()], axis=0)
        seconds = np.array(list(self.gps_only))
        late = np.array([fix.time - self.start for fix in self.gps_only.values()]) - seconds
        drift = np.polyfit(seconds - seconds[0], late, 1)[0] if len(seconds) > 1 else 0.0
        arrival = self.start + second + late[0] + drift * (second - seconds[0])
        orbit = self.orbits.find(name, arrival)
        if orbit is None:
            return None
        time = arrival - 0.08
        for _ in range(4):
            view = look(orbit, time, position, self.orbits.ionosphere)
            time = arrival - (view.distance + view.delay) / SPEED_OF_LIGHT
        return orbit.system_time(time) + view.clock, view.elevation

    def _find_others(self, signal: Signal):
        search = Search(self.samples, signal, SEARCH_SECONDS[signal.system])
        found = {}
        for prn in signal.prns:
            before, after = (self._expected(signal.satellite(prn), second) for second in (0.0, 1.0))
            if before is None or before[1] < LOWEST:
                continue
            doppler = (after[0] - before[0] - 1) * signal.carrier
            if f := search.find(prn, doppler, AIDED_WIDTH):
                found[prn] = f
        self._follow_all(signal, found)
        for prn in found:
            satellite = self.satellites[signal.satellite(prn)]
            track = satellite.track
            if satellite.problem:
                continue
            if track.secondary is None:
                satellite.problem = "place in the secondary code not found"
                continue
            # The secondary code starts at a multiple of its length. The position from GPS says at which one
            length = len(signal.secondary_signs(prn)) * signal.period
            second = (track.first[track.good.start] + track.first[track.good.stop - 1]) / 2 / self.samples.rate
            expected = self._expected(satellite.name, second)[0]
            inside = (track.secondary * signal.chips + track.chips(second * self.samples.rate)) / signal.chip_rate
            start = round((expected - inside) / length) * length
            satellite.reference = (-track.secondary * signal.chips, start)
            satellite.source = "secondary code"
            if signal is GALILEO_E1:
                satellite.marks = tuple(galileo_time(track.sums[:track.good.stop, PROMPT_DATA].real))
                for mark in satellite.marks:
                    if abs(week_difference(mark.time, start + (track.secondary + mark.record) * signal.period)) > SAME_TIME:
                        satellite.problem = "its data has another time"
                    satellite.source = "I/NAV"
            self._check_orbit(satellite, expected)


def report(receiver: Receiver, place: Optional[np.ndarray] = None) -> str:
    """place: where the antenna is, if that is known"""
    seconds = receiver.samples.seconds
    lines = ["satellite  C/N0 dBHz  Doppler Hz  time from       used   residual m"]
    for name, satellite in receiver.satellites.items():
        track = satellite.track
        residuals = [fix.residuals[name] for fix in receiver.fixes.values() if name in fix.residuals]
        state = f"no: {satellite.problem}" if satellite.problem else f"yes    {np.mean(residuals):10.1f}" if residuals else "no"
        if not satellite.problem and track.good.stop < len(track.first):
            state += f"   only until second {track.first[track.good.stop] / track.rate:.0f} of {seconds:.0f}: lost, or samples are missing"
        lines.append(f"{name:9}  {track.cn0:9.1f}  {track.doppler[-1]:10.1f}  {satellite.source:14}  {state}")
    for title, fixes in (("GPS alone", receiver.gps_only), ("All systems", receiver.fixes)):
        positions = np.array([fix.position for fix in fixes.values()])
        latitude, longitude, height = geodetic(positions.mean(axis=0))
        lines.append(f"{title}: {np.degrees(latitude):.6f}, {np.degrees(longitude):.6f} degrees, {height:.1f} m, "
                     f"{len(fixes)} positions, scatter {positions.std(axis=0).max():.1f} m, "
                     f"dilution {np.median([fix.dilution for fix in fixes.values()]):.1f}")
        if place is not None:
            errors = np.linalg.norm(positions - place, axis=1)
            lines.append(f"    the mean of them is {np.linalg.norm(positions.mean(axis=0) - place):.1f} m away, "
                         f"the worst one {errors.max():.1f} m")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("recording", type=Path, help="I and Q, 16 bits each, centred on 1575.42 MHz")
    parser.add_argument("--rate", type=float, required=True, help="samples a second")
    parser.add_argument("--decimation", type=int, default=1, help="take one of so many samples, behind a filter")
    parser.add_argument("--day", type=datetime.date.fromisoformat, required=True, help="when it was recorded, for the orbits")
    parser.add_argument("--seconds", type=float, help="only the start of the recording")
    parser.add_argument("--processes", type=int, default=4)
    parser.add_argument("--place", type=float, nargs=3, metavar=("X", "Y", "Z"), help="where the antenna is, in metres from the "
                        "centre of the Earth, to see the error")
    arguments = parser.parse_args()
    if arguments.decimation < 1 or arguments.processes < 1:
        parser.error("--decimation and --processes have to be at least 1")
    file = orbit_file(arguments.day)
    if not file.exists():
        parser.error(f"{file} is missing. This gets it: python scripts/fetch_gnss_data.py --orbits {arguments.day}")
    orbits = Orbits.read(file)
    try:
        samples = Samples.from_sc16(arguments.recording, arguments.rate, arguments.decimation, arguments.seconds)
        receiver = Receiver(samples, orbits, arguments.processes)
        receiver.run()
    except ValueError as error:
        raise SystemExit(str(error)) from error
    print(report(receiver, arguments.place))


if __name__ == "__main__":
    main()
