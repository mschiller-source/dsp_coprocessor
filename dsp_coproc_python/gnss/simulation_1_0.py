# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The whole receiver with signals made here: all four systems in one wide stream, the front end, and the position

    python scripts/fetch_gnss_data.py --orbits 2022-03-27
    python -m dsp_coproc_python.gnss.simulation_1_0 --start 2022-03-27T11:48:07 --tracker

Since the place, the time and the way of each signal are known here, it says how wrong the receiver is about each of them.
"""
import argparse
import datetime
from typing import NamedTuple, Optional

import numpy as np

from dsp_coproc_python.gnss.front_end_1_0 import FrontEnd
from dsp_coproc_python.gnss.orbits_1_0 import Orbits, orbit_file
from dsp_coproc_python.gnss.position_1_0 import from_geodetic
from dsp_coproc_python.gnss.receiver_1_0 import SETTLED, Receiver, report
from dsp_coproc_python.gnss.signal_generator_1_0 import Sky
from dsp_coproc_python.gnss.signals_1_0 import SPEED_OF_LIGHT

PLACE = (40.0, -3.7, 700.0)  # degrees, degrees and metres


class Error(NamedTuple):
    """Of one signal of one satellite, over the seconds from SETTLED on"""
    mean: float     # metres, of the distance
    scatter: float  # the same, one sigma
    doppler: float  # Hz, the largest one
    strength: float  # dB, of C/N0


class Comparison:
    """sky: what was sent. receiver: what found it. late: seconds from the first sample of the sky to that of the receiver"""

    def __init__(self, sky: Sky, receiver: Receiver, late: float = 0.0):
        self.sky, self.receiver, self.late = sky, receiver, late

    def errors(self) -> dict:
        """Key -> Error, for all that were sent and found"""
        sky, result = self.sky, {}
        senders = {sender.key: sender for sender in sky.senders}
        for key, satellite in self.receiver.satellites.items():
            track = satellite.track
            if key not in senders or satellite.reference is None:
                continue
            sender = senders[key]
            seconds = [t for t in np.arange(SETTLED, int(self.receiver.seconds), 0.1) if track.follows(t * track.rate)]
            true = [(t + self.late) / (1 + sky.oscillator) for t in seconds]
            metres = [(satellite.sent(t * track.rate) - sky.time - (after - sender.late(after))) * SPEED_OF_LIGHT
                      for t, after in zip(seconds, true)]
            # What the receiver sees as Doppler has the error of its own oscillator in it
            ways = np.array([sender.late(after) for after in true])
            turns = sender.carrier * (np.array(true) - ways) - sender.carrier * np.array(seconds)
            begins = np.array(seconds) * track.rate
            found = np.interp(begins, track.first, track.doppler)
            wrong = np.abs(found - np.gradient(turns, seconds))[1:-1].max() if len(seconds) > 2 else np.nan
            result[key] = Error(float(np.mean(metres)), float(np.std(metres)), float(wrong), track.cn0 - sender.strength)
        return result

    def clocks(self) -> dict:
        """Signal.clock_name -> error of the time in nanoseconds: mean and scatter"""
        wrong = {}
        for second, fix in self.receiver.fixes.items():
            true = self.sky.time + (second + self.late) / (1 + self.sky.oscillator)
            for name, time in fix.times.items():
                wrong.setdefault(name, []).append((time - true) * 1e9)
        return {name: (float(np.mean(values)), float(np.std(values))) for name, values in wrong.items()}

    def report(self) -> str:
        lines = [report(self.receiver, self.sky.place), "", "Next to what was sent:",
                 "satellite  signal         distance m     Doppler Hz  C/N0 dB"]
        for key, error in self.errors().items():
            lines.append(f"{self.receiver.satellites[key].name:9}  {key.signal:13}  {error.mean:+5.2f} +-{error.scatter:5.2f}  "
                         f"{error.doppler:10.2f}  {error.strength:+7.1f}")
        missing = [f"{sender.orbit.satellite} {sender.signal.name}" for sender in self.sky.senders
                   if sender.key not in self.receiver.satellites]
        lines.append(f"Not found: {', '.join(missing) or 'none'}")
        lines.append("Clocks: " + ", ".join(f"{name} {mean:+.1f} +-{scatter:.1f} ns" for name, (mean, scatter) in self.clocks().items()))
        return "\n".join(lines)


def simulate(sky: Sky, orbits: Optional[Orbits] = None, processes: int = 1, tracker: bool = False, bits: int = 16) -> Comparison:
    """All of it. orbits: what the receiver knows at the beginning, None if it has to find all of it in the signals"""
    front_end = FrontEnd(sky.rate, sky.center, bits=bits)
    receiver = Receiver(front_end.run(sky, processes), orbits, processes, tracker=tracker)
    receiver.run()
    return Comparison(sky, receiver, front_end.first_time)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--start", type=datetime.datetime.fromisoformat, required=True, help="GPS time of the first sample")
    parser.add_argument("--place", type=float, nargs=3, default=PLACE, metavar=("LATITUDE", "LONGITUDE", "HEIGHT"),
                        help="of the antenna, in degrees and metres")
    parser.add_argument("--seconds", type=float, default=12.0, help="with less than 40 the receiver needs --orbits file")
    parser.add_argument("--orbits", choices=("signal", "file"), default="file", help="signal: the receiver only gets what is sent")
    parser.add_argument("--oscillator", type=float, default=0.0, help="error of that of the receiver, such as 1e-7")
    parser.add_argument("--rate", type=float, choices=(61.44, 56.0), default=61.44, metavar="MSPS", help="of the radio: 61.44 or 56")
    parser.add_argument("--bits", type=int, choices=(16, 12, 8), default=16, help="that it sends for I and for Q each")
    parser.add_argument("--tracker", action="store_true", help="with the bit-exact model of the tracking block")
    parser.add_argument("--processes", type=int, default=4)
    parser.add_argument("--seed", type=int, default=1)
    arguments = parser.parse_args()
    file = orbit_file(arguments.start.date())
    if not file.exists():
        parser.error(f"{file} is missing. This gets it: python scripts/fetch_gnss_data.py --orbits {arguments.start.date()}")
    orbits = Orbits.read(file)
    latitude, longitude, height = arguments.place
    place = from_geodetic(np.radians(latitude), np.radians(longitude), height)
    sky = Sky(orbits, arguments.start, place, arguments.seconds, rate=arguments.rate * 1e6, oscillator=arguments.oscillator, seed=arguments.seed)
    print(simulate(sky, orbits if arguments.orbits == "file" else None, arguments.processes, arguments.tracker,
                   arguments.bits).report())


if __name__ == "__main__":
    main()
