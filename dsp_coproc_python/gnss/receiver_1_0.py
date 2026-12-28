# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""A receiver for GPS L1 C/A, Galileo E1, BeiDou B1I and B1C and GLONASS L1OF, in Python and floating point

    python scripts/fetch_gnss_data.py --orbits 2022-03-27
    python -m dsp_coproc_python.gnss.receiver_1_0 test_data/GPS-L1-2022-03-27_15M36.sc16 --rate 15.36e6 --decimation 3 --day 2022-03-27
    python -m dsp_coproc_python.gnss.receiver_1_0 NTLab_Bands_GPS_GLONASS_L12.bin --layout ntlab

It shows what the receiver in the FPGA has to do, and gives the numbers to compare that one with. The antenna must not move.

1. Look for all satellites with the first signal, follow those that are there, and read the time and the orbits in their data.
2. Work out the position with this signal alone.
3. With orbits from a file, that says which satellites of the other systems are up, and at which frequency. Look for them only there.
   Without such a file look for all of them that send orbits themselves. Follow them, and read their data.
   BeiDou B1C only works with orbits of a file or of B1I, because its own message is not read.
4. Work out the position with all systems, once a second. Whoever says that it is unhealthy, or contradicts the others, is not used.

Orbits that a satellite has sent itself go before those of a file, as long as they are valid, also for the time before they came. So a
file is for the satellites that have not sent all of theirs yet.
"""
import argparse
import datetime
import multiprocessing
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, replace
from functools import partial
from itertools import combinations
from pathlib import Path
from typing import Iterable, Optional, Union

import numpy as np

from dsp_coproc_python.gnss import d1_1_0, glonass_1_0, inav_1_0, lnav_1_0, packets_1_0
from dsp_coproc_python.gnss.navigation_1_0 import Message
from dsp_coproc_python.gnss.orbits_1_0 import BEHIND_GPS, LEAP_SECONDS, VALID, Orbit, Orbits, nearest, orbit_file, week_difference
from dsp_coproc_python.gnss.position_1_0 import Fix, Sent, from_geodetic, geodetic, look, solve
from dsp_coproc_python.gnss.recordings_1_0 import RECORDINGS, Band, Known
from dsp_coproc_python.gnss.samples_1_0 import SC8, SC16, Source
from dsp_coproc_python.gnss.search_1_0 import Found, Search
from dsp_coproc_python.gnss.signals_1_0 import (BEIDOU_B1C, BEIDOU_B1I, GALILEO_E1, GLONASS_L1OF, GPS_L1CA, SPEED_OF_LIGHT, Key,
                                                    Signal)
from dsp_coproc_python.gnss.tracking_1_0 import CARRIER_BANDWIDTH, Track, follow_all

# What reads the data of a signal, and its name. Without an entry here the secondary code has to give the time, and a file the orbits
DECODERS = {GPS_L1CA.name: ("LNAV", lnav_1_0.decode), GALILEO_E1.name: ("I/NAV", inav_1_0.decode),
            BEIDOU_B1I.name: ("D1", d1_1_0.decode), GLONASS_L1OF.name: ("strings", glonass_1_0.decode)}
WIDTH = 9500.0              # Hz to each side in a search without a position: 5 kHz of Doppler shift, and an oscillator with an error of 2.8e-6
CLOCK_KNOWN_WIDTH = 5000.0  # the same when the error of the receiver's clock is known, but not where the satellite is
AIDED_WIDTH = 50.0          # and to each side of the expected frequency
LOWEST = np.radians(5)      # satellites below this are not looked for
NEAR = 20                   # positions that say how the receiver's clock runs around them
SETTLED = 4                 # seconds from the start until the first position
GPS_BEGIN = datetime.datetime(1980, 1, 6)
SAME_TIME = 1e-6            # seconds
DAY_MARGIN = datetime.timedelta(seconds=max(VALID.values()))
OWN_ORBIT = 18              # seconds of a recording in which a satellite can send all of its orbit, at the least
PIECE = 10                  # positions whose residuals are looked at together. A satellite may also be wrong for only a part of the time
TRIED = 5                   # of these, with which it is found out which satellite is wrong
MANY = 0.5                  # part of the limits at which the residuals are too large if they are all like that, and not only a single one
SAME_FIT = 0.25             # difference of two sums of squares of residuals, in units of their limits, that says nothing
MISFIT = "does not fit the others"
OTHER_TIMES, OTHER_TIME = "different times", "its data has another time"
IN_MEMORY = 1 << 27         # samples, of 8 bytes each. A longer recording is read piece by piece, by each process and for each signal


@dataclass
class Satellite:
    """One signal of a satellite. If it sends two of them, there are two of these"""
    track: Track
    found: Found
    message: Message = Message()       # what its data says
    reference: Optional[tuple] = None  # (chips since the first record, GPS time by the clock of the satellite)
    source: str = "no time"            # where this time comes from
    problem: str = ""                  # why it is not used
    # Where its orbit comes from: its own message, that of another signal of it, and the file. See orbit_at()
    orbits: tuple = ()
    used: tuple = ()                   # of these the ones that it was used with

    @property
    def key(self) -> Key:
        return self.track.key

    @property
    def sender(self) -> tuple:
        """The same for all signals of a satellite, which have the same orbit, clock and health"""
        return self.track.signal.system, self.track.prn

    @property
    def orbit(self) -> Optional[Orbit]:
        return self.used[0] if self.used else None

    @property
    def name(self) -> str:
        """For people. That of GLONASS is only known with the orbit"""
        return self.orbit.satellite if self.orbit else self.track.satellite

    def sent(self, sample: float) -> float:
        """When it sent what arrives at this sample: seconds of the GPS week by its own clock"""
        chips, time = self.reference
        return time + (self.track.chips(sample) - chips) / self.track.signal.chip_rate

    def orbit_at(self, time: float) -> Optional[Orbit]:
        """The valid one nearest in time, from the first source that has one. None if there is none"""
        return next((orbit for entries in self.orbits if (orbit := nearest(entries, time)) is not None), None)


_samples = None  # of the processes that follow the satellites: they inherit it, so nobody has to copy it


def _share(samples: Source):
    global _samples
    _samples = samples


def _follow(tracker: bool, bandwidth: float, jobs: list, samples: Optional[Source] = None) -> list:
    """samples: if not those of _share()"""
    run = packets_1_0.follow_all if tracker else follow_all
    return run(_samples if samples is None else samples, jobs, bandwidth=bandwidth)


class Receiver:
    """samples: one Source for all signals, or a dictionary with one for each Signal. These may have different rates and centres, but
    have to begin at the same moment. The first one is looked for first, and has to be enough for a position.

    orbits: from a file, or None for only those that the satellites send
    own_orbits: use those that the satellites send. If not, only the file counts, also for the ionosphere
    oscillator: by how much that of the recording is wrong, if that is known, such as 2e-6. It moves the first search
    bandwidth: Hz, of the carrier loops. An oscillator that is not steady needs more than the usual one, see follow_all()
    tracker: the sums come from the bit-exact model of the tracking block, see packets_1_0
    """

    def __init__(self, samples: Union[Source, dict], orbits: Optional[Orbits] = None, processes: int = 1, oscillator: float = 0.0,
                 own_orbits: bool = True, bandwidth: float = CARRIER_BANDWIDTH, tracker: bool = False):
        self.sources = samples if isinstance(samples, dict) else dict.fromkeys((GPS_L1CA, GALILEO_E1, BEIDOU_B1C), samples)
        self.signals = tuple(self.sources)
        self.seconds = min(source.seconds for source in self.sources.values())
        self.orbits, self.processes, self.oscillator = orbits or Orbits(), processes, oscillator
        self.own_orbits, self.bandwidth, self.tracker = own_orbits, bandwidth, tracker
        self.not_searched = {}   # Signal -> PRNs that were not looked for, because nobody knows where they are
        self.decoded = Orbits()  # what the satellites have sent, with an ionosphere of zeros until one of them has sent that
        self.satellites = {}     # Key -> Satellite
        self.start = None        # a time near the start of the recording, that all others are counted on from, also over the end of a week
        self.alone = {}          # second -> Fix, with the first signal only
        self.fixes = {}
        self.contradiction = False  # the satellites do not fit each other, and nothing shows which one is wrong

    def run(self) -> dict:
        """The positions with all signals: second of the recording -> Fix. Seconds without enough satellites, or with a position that
        is not near the surface of the Earth, are left out"""
        if self.seconds < SETTLED + 1:
            raise ValueError(f"the recording has {self.seconds:.1f} s and needs at least {SETTLED + 1}, "
                             "better 14: each satellite of GPS says every 6 s what time it is, and that takes 1.2 s")
        first, *others = self.signals
        self._find(first)
        fixes = self._fitting()
        self.alone = _on_earth(fixes)
        if not self.alone:
            problems = ", ".join(f"{s.name}: {s.problem or 'good'}" for s in self.satellites.values())
            where = " near the surface of the Earth" if fixes else ""
            raise ValueError(f"no position with {first.name}{where}. The satellites are: {problems or 'none found'}")
        # Those that do not send an orbit come last: they may need one that another signal of the same satellite has sent
        for signal in sorted(others, key=lambda signal: signal.name not in DECODERS):
            self._find(signal)
        # All of them together show more, so what did not fit gets another chance
        before = self._misfits()
        self.fixes = _on_earth(self._fitting())
        if self._misfits() != before:
            self.alone = self.fixes_with(first) or self.alone
        return self.fixes

    @property
    def ionosphere(self) -> tuple:
        return self.decoded.ionosphere if any(self.decoded.ionosphere) else self.orbits.ionosphere

    @property
    def begin(self) -> Optional[datetime.datetime]:
        """When the recording begins, in UTC, to the second. None if no satellite has said which week it is

        This is for people, and to see which day's orbits are the right ones. It is what most satellites say, also those that are not used.
        """
        said = {True: Counter(), False: Counter()}
        for satellite in self.satellites.values():
            week, marks, gps = satellite.message.week, satellite.message.marks, satellite.key.signal == GPS_L1CA.name
            if week is None or satellite.problem in (OTHER_TIMES, OTHER_TIME):
                continue
            if gps:  # it only sends 10 bits of it. The last such week that is not in the future
                now = (datetime.datetime.now() - GPS_BEGIN).days // 7
                week = now - (now - week) % 1024
            seconds = marks[-1].time - marks[-1].record * satellite.track.signal.period - LEAP_SECONDS
            said[gps][GPS_BEGIN + datetime.timedelta(weeks=week, seconds=round(seconds))] += 1
        votes = said[False] or said[True]
        return votes.most_common(1)[0][0] if votes else None

    def _check_day(self):
        """The orbits only know the second of the week. So those of another week would seem to fit, and give a position anywhere"""
        if self.orbits.day is None or self.begin is None:
            return
        begin = self.begin + datetime.timedelta(seconds=LEAP_SECONDS)
        day = datetime.datetime.combine(self.orbits.day, datetime.time())
        # An orbit from just before midnight is still good for some time after it
        if not day - DAY_MARGIN <= begin <= day + datetime.timedelta(days=1) + DAY_MARGIN:
            raise ValueError(f"the file with the orbits is of {self.orbits.day}, but the satellites say that the recording is of "
                             f"{begin.date()}. It needs the file of that day")

    def has_sent(self, orbit: Orbit) -> bool:
        """It comes from a signal and not from the file"""
        return any(orbit is own for own in self.decoded.entries.get(orbit.satellite, []))

    def fixes_with(self, *signals: Signal) -> dict:
        """The positions with only these"""
        return _on_earth(self._all_fixes(signals))

    def _misfits(self) -> list:
        return [key for key, satellite in self.satellites.items() if satellite.problem == MISFIT]

    def _fitting(self) -> dict:
        """The positions without the satellites that contradict the others, which are left out for the whole recording

        One wrong clock moves all residuals, so the largest one does not say whose it is. See _wrong().
        """
        for key in self._misfits():
            self.satellites[key].problem = ""
        self.contradiction = False
        while True:
            fixes = self._all_fixes()
            worst, seconds = _worst(fixes)
            if worst <= 1:
                return fixes
            seconds = seconds[::-(-len(seconds) // TRIED)]
            wrong = self._wrong(seconds)
            if not wrong:
                self.contradiction = True
                return fixes
            for satellite in self.satellites.values():
                if satellite.sender in wrong and not satellite.problem:
                    satellite.problem = MISFIT

    def _wrong(self, seconds: list) -> set:
        """Satellite.sender of the one, or of the two, without which all others fit. Empty if there are none, or if nobody can say which"""
        names = dict.fromkeys(satellite.sender for satellite in self.satellites.values() if not satellite.problem)
        for count in (1, 2):
            fitting = []  # (sum of squares, the ones left out)
            for left_out in combinations(names, count):
                others = self._checked_without(left_out, seconds)
                if others and _worst(others)[0] <= 1:
                    squares = [sum((fix.residuals[key] / fix.limits[key]) ** 2 for key in fix.residuals) for fix in others.values()]
                    fitting.append((float(np.mean(squares)), left_out))
            if fitting:
                # Two satellites that are the only ones with their clock contradict each other, and nobody can say which one is right
                wrong = {name for squares, left_out in fitting if squares <= 2 * min(fitting)[0] + SAME_FIT for name in left_out}
                return wrong if self._checked_without(wrong, seconds) else set()
        return set()

    def _checked_without(self, names: Iterable, seconds: list) -> dict:
        """The positions without these satellites, empty if then there are none to spare that show if the others fit"""
        fixes = {second: fix for second, fix in self._all_fixes(None, seconds, names).items() if fix.spare > 0}
        return fixes if 2 * len(fixes) >= len(seconds) else {}

    @property
    def _all_seconds(self) -> range:
        return range(SETTLED, int(self.seconds - 1) + 1)

    def _all_fixes(self, signals: Optional[tuple] = None, seconds: Optional[list] = None, without: Iterable = ()) -> dict:
        fixes = {}
        for second in self._all_seconds if seconds is None else seconds:
            try:
                fixes[second] = self.fix(second, signals, without)
            except ValueError:  # not enough satellites
                continue
        return fixes

    def fix(self, second: float, signals: Optional[tuple] = None, without: Iterable = ()) -> Fix:
        """signals: only these, if not all. without: Satellite.sender of those to leave out"""
        names = None if signals is None else [signal.name for signal in signals]
        sent = []
        for key, satellite in self.satellites.items():
            sample = satellite.track.sample_at(second)
            if satellite.problem or satellite.sender in without or (names is not None and key.signal not in names):
                continue
            if not satellite.track.follows(sample):
                continue
            time = satellite.sent(sample)
            orbit = satellite.orbit_at(time)
            if orbit is not None:
                sent.append(Sent(satellite.track.signal, orbit, time))
        return solve(sent, self.ionosphere)

    def _follow_all(self, signal: Signal, found: dict) -> list:
        """found: PRN -> Found"""
        source = self.sources[signal]
        jobs = [(signal, prn, f) for prn, f in found.items()]
        shares = [jobs[n::self.processes] for n in range(min(self.processes, len(jobs)))]
        if len(shares) < 2:
            results = [_follow(self.tracker, self.bandwidth, share, source) for share in shares]
        else:
            context = multiprocessing.get_context("fork")
            with ProcessPoolExecutor(len(shares), context, _share, (source,)) as pool:
                results = list(pool.map(partial(_follow, self.tracker, self.bandwidth), shares))
        tracks = {track.prn: track for result in results for track in result}
        satellites = [Satellite(tracks[prn], f) for prn, f in found.items()]
        for satellite in satellites:
            self.satellites[satellite.key] = satellite
            if satellite.track.good.stop <= satellite.track.good.start:
                satellite.problem = "not locked"
        return satellites

    def _find(self, signal: Signal):
        """All satellites with this signal, with their times and orbits"""
        search = Search(self.sources[signal], signal, signal.search)
        found = {prn: f for prn in signal.prns if (window := self._window(signal, prn)) and (f := search.find(prn, *window))}
        satellites = [satellite for satellite in self._follow_all(signal, found) if not satellite.problem]
        for satellite in satellites:
            if signal.name in DECODERS:
                satellite.message = DECODERS[signal.name][1](satellite.track)
                if not self.own_orbits:
                    satellite.message = replace(satellite.message, orbits=(), ionosphere=None)
            for orbit in satellite.message.orbits:
                self.decoded.add(orbit)
            if satellite.message.ionosphere:
                self.decoded.ionosphere = satellite.message.ionosphere
        for satellite in satellites:
            self._set_time(satellite)
            if not satellite.problem:
                self._set_orbit(satellite)
        # What one signal of a satellite says about its health is also true for the others, and more so than what is in a file
        unhealthy = {satellite.sender for satellite in self.satellites.values() if satellite.message.healthy is False}
        for satellite in self.satellites.values():
            if satellite.problem in ("", "no orbit") and satellite.sender in unhealthy:
                satellite.problem = "unhealthy"
        self._check_day()

    def _window(self, signal: Signal, prn: int) -> Optional[tuple]:
        """Where to look for a satellite: the Doppler shift, and how far to each side. None if it cannot be there or be of use"""
        if not self.alone:
            return self.oscillator * signal.carrier_of(prn), WIDTH
        sends = signal.name in DECODERS and self.own_orbits  # an orbit of its own
        if self.orbits.has(signal.system) or self.decoded.has(signal.system):
            time = self._arrival(0.0)
            orbit = self._find_orbit(signal, prn, time)
            if orbit is not None:
                before, after = (self._expected(orbit, signal, prn, second) for second in (0.0, 1.0))
                if before[1] >= LOWEST:
                    return (after[0] - before[0] - 1) * signal.carrier_of(prn), AIDED_WIDTH
                # On a channel of GLONASS there may be another one, on this side of the Earth
                if not signal.channels or len(self._orbits_of(signal, prn, time)) > 1:
                    return None
            sends = sends and self.seconds >= OWN_ORBIT
        if sends:
            return (self._arrival(1.0) - self._arrival(0.0) - 1) * signal.carrier_of(prn), CLOCK_KNOWN_WIDTH
        self.not_searched.setdefault(signal, []).append(prn)
        return None

    def _set_time(self, satellite: Satellite):
        track, signal, marks = satellite.track, satellite.track.signal, satellite.message.marks
        starts = [mark.time - mark.record * signal.period for mark in marks]
        if any(abs(week_difference(start, starts[0])) > SAME_TIME for start in starts):
            satellite.problem = OTHER_TIMES
            return
        if signal.secondary is not None:
            if track.secondary is None:
                satellite.problem = "place in the secondary code not found"
                return
            if self._time_from_secondary(satellite):
                if marks:
                    record = -satellite.reference[0] / signal.chips  # where the secondary code starts
                    if abs(week_difference(starts[0], satellite.reference[1] + record * signal.period)) > SAME_TIME:
                        satellite.problem = OTHER_TIME
                    satellite.source = DECODERS[signal.name][0]
                return
        if not marks:
            satellite.problem = "no time"
            return
        if self.start is None:
            self.start = starts[0]
        satellite.reference = (marks[0].record * signal.chips, self.start + week_difference(marks[0].time, self.start))
        satellite.source = DECODERS[signal.name][0]

    def _time_from_secondary(self, satellite: Satellite) -> bool:
        """The secondary code starts at a multiple of its length, in the time of its system. The position from the first signal says at
        which one. False if there is no position or no orbit yet"""
        track, signal = satellite.track, satellite.track.signal
        length = len(signal.secondary_signs(track.prn)) * signal.period
        second = track.second_of((track.first[track.good.start] + track.first[track.good.stop - 1]) / 2)
        orbit = self._find_orbit(signal, track.prn, self._arrival(second)) if self.alone else None
        if orbit is None:
            return False
        expected = self._expected(orbit, signal, track.prn, second)
        behind = BEHIND_GPS.get(signal.system, 0)
        inside = (track.secondary * signal.chips + track.chips(track.sample_at(second))) / signal.chip_rate
        start = round((expected[0] - behind - inside) / length) * length + behind
        satellite.reference = (-track.secondary * signal.chips, start)
        satellite.source = "secondary code"
        return True

    def _set_orbit(self, satellite: Satellite):
        """Its own orbits, or those that another signal of the satellite or the file has. A long recording needs several of them"""
        track, signal, prn = satellite.track, satellite.track.signal, satellite.track.prn
        chips, time = satellite.reference
        begin = time - chips / signal.chip_rate - track.second_of(track.first[0])
        times = [begin + second for second in self._all_seconds if track.follows(track.sample_at(second))] or [time]
        own = satellite.message.orbits
        # Of the two satellites on a channel of GLONASS it is the same one all the time
        known = own[0] if own else next((orbit for time in times if (orbit := self._find_orbit(signal, prn, time)) is not None), None)
        if known is not None:
            sources = own, self.decoded.entries.get(known.satellite, ()), self.orbits.entries.get(known.satellite, ())
            satellite.orbits = tuple(tuple(orbit for orbit in entries if orbit.prn == prn) for entries in sources)
            satellite.used = tuple(dict.fromkeys(orbit for time in times if (orbit := satellite.orbit_at(time)) is not None))
        if not satellite.used:
            satellite.problem = "no orbit"
        elif not all(orbit.healthy for orbit in satellite.used):
            satellite.problem = "unhealthy"

    def _orbits_of(self, signal: Signal, prn: int, time: float) -> list:
        return self.decoded.sending(signal.system, prn, time) or self.orbits.sending(signal.system, prn, time)

    def _find_orbit(self, signal: Signal, prn: int, time: float) -> Optional[Orbit]:
        orbits = self._orbits_of(signal, prn, time)
        if len(orbits) < 2:
            return orbits[0] if orbits else None
        if not self.alone:
            return None
        return max(orbits, key=lambda orbit: look(orbit, time, self._position, self.ionosphere).elevation)

    @property
    def _position(self) -> np.ndarray:
        return np.mean([fix.position for fix in self.alone.values()], axis=0)

    def _arrival(self, second: float) -> float:
        """GPS time at this second of the recording, from the positions with the first signal that are nearest to it"""
        seconds = np.array(list(self.alone))
        late = np.array([fix.time - self.start for fix in self.alone.values()]) - seconds
        near = np.argsort(np.abs(seconds - second), kind="stable")[:NEAR]
        seconds, late = seconds[near], late[near]
        drift = np.polyfit(seconds - seconds[0], late, 1)[0] if len(seconds) > 1 else 0.0
        return self.start + second + late[0] + drift * (second - seconds[0])

    def _expected(self, orbit: Orbit, signal: Signal, prn: int, second: float) -> tuple:
        """(GPS time by the clock of the satellite when it sends what arrives then, elevation), from the first position"""
        position, arrival = self._position, self._arrival(second)
        time = arrival - 0.08
        for _ in range(4):
            view = look(orbit, time, position, self.ionosphere, signal.carrier_of(prn))
            time = arrival - (view.distance + view.delay) / SPEED_OF_LIGHT
        return time + view.clock - orbit.group_delay(signal), view.elevation


def _on_earth(fixes: dict) -> dict:
    return {second: fix for second, fix in fixes.items() if fix.on_earth}


def _worst(fixes: dict) -> tuple:
    """(how many times its limit the largest residual is, the seconds in which that is so)

    It is the median of some seconds, because single ones have more noise."""
    ratios = {}  # None: of all satellites together. A wrong one may move the position so far that it takes a share of all residuals
    for second, fix in fixes.items():
        if fix.spare > 0:
            squares = sum((residual / fix.limits[key]) ** 2 for key, residual in fix.residuals.items())
            ratios.setdefault(None, []).append((second, np.sqrt(squares / fix.spare) / MANY))
        for key, residual in fix.residuals.items():
            ratios.setdefault(key, []).append((second, residual / fix.limits[key]))
    pieces = [piece for values in ratios.values() for piece in np.array_split(values, max(1, len(values) // PIECE))]
    return max(((abs(float(np.median(piece[:, 1]))), piece[:, 0].tolist()) for piece in pieces), default=(0.0, []))


def report(receiver: Receiver, place: Optional[np.ndarray] = None) -> str:
    """place: where the antenna is, if that is known"""
    seconds = receiver.seconds
    lines = [f"The recording begins at {receiver.begin} UTC"]
    if not receiver.begin:
        unchecked = ", so the day of the file with the orbits could not be checked" if receiver.orbits.entries else ""
        lines = ["No satellite has said on which day the recording begins" + unchecked]
    lines.append("satellite  signal         C/N0 dBHz  Doppler Hz  time from       orbit   used   residual m")
    for key, satellite in receiver.satellites.items():
        track = satellite.track
        residuals = [fix.residuals[key] for fix in receiver.fixes.values() if key in fix.residuals]
        state = f"no: {satellite.problem}" if satellite.problem else f"yes    {np.mean(residuals):10.1f}" if residuals else "no"
        if not satellite.problem and track.good.stop < len(track.first):
            state += f"   only until second {track.second_of(track.first[track.good.stop]):.0f} of {seconds:.0f}: lost, or samples are missing"
        sources = {"signal" if receiver.has_sent(orbit) else "file" for orbit in satellite.used}
        orbit = "both" if len(sources) > 1 else "".join(sources) or "-"
        lines.append(f"{satellite.name:9}  {key.signal:13}  {track.cn0:9.1f}  {track.doppler[-1]:10.1f}  {satellite.source:14}  "
                     f"{orbit:6}  {state}")
    lines += ["", "signal         found  used  position"]
    for signal in receiver.signals:
        satellites = [satellite for key, satellite in receiver.satellites.items() if key.signal == signal.name]
        fixes = receiver.alone if signal == receiver.signals[0] else receiver.fixes_with(signal)
        used = len({key for fix in receiver.fixes.values() for key in fix.residuals if key.signal == signal.name})
        lines.append(f"{signal.name:13}  {len(satellites):5}  {used:4}  {_positions(fixes, place)}")
    used = len({key for fix in receiver.fixes.values() for key in fix.residuals})
    lines.append(f"{'All signals':13}  {len(receiver.satellites):5}  {used:4}  {_positions(receiver.fixes, place)}")
    misfits = [satellite.name for satellite in receiver.satellites.values() if satellite.problem == MISFIT]
    if misfits:
        lines.append(f"Left out, because their distances contradict those of the others: {', '.join(misfits)}")
    if receiver.contradiction:
        lines.append("WARNING: the satellites contradict each other, and there are too few of them to say which one is wrong. "
                     "The position may be wrong by far more than the scatter says")
    unchecked = sum(fix.spare == 0 for fix in receiver.fixes.values())
    if unchecked:
        lines.append(f"{unchecked} of {len(receiver.fixes)} positions have no satellite to spare, so nothing shows if one of them is wrong")
    for signal, prns in receiver.not_searched.items():
        names = "all" if len(prns) == len(signal.prns) else " ".join(map(signal.satellite, prns))
        lines.append(f"Not looked for with {signal.name}, because their orbits are not known: {names}")
    apart = {}
    for fix in receiver.fixes.values():
        for clock, time in fix.times.items():
            apart.setdefault(clock, []).append((time - fix.time) * 1e9)
    if len(apart) > 1:
        first, *others = apart
        lines.append(f"Clocks, next to {first}: " + ", ".join(f"{clock} {np.mean(apart[clock]):+.0f} ns" for clock in others))
    numbers = ("from the signal" if any(receiver.decoded.ionosphere) else "from the file" if any(receiver.orbits.ionosphere)
               else "none, so all are 0")
    lines.append(f"Numbers for the ionosphere: {numbers}")
    return "\n".join(lines)


def _positions(fixes: dict, place: Optional[np.ndarray]) -> str:
    if not fixes:
        return "none: not enough satellites, or not near the surface of the Earth"
    positions = np.array([fix.position for fix in fixes.values()])
    latitude, longitude, height = geodetic(positions.mean(axis=0))
    text = (f"{np.degrees(latitude):.6f}, {np.degrees(longitude):.6f} degrees, {height:.1f} m, {len(fixes)} positions, "
            f"scatter {positions.std(axis=0).max():.1f} m, dilution {np.median([fix.dilution for fix in fixes.values()]):.1f}")
    if place is not None:
        errors = np.linalg.norm(positions - place, axis=1)
        text += (f"\n{'':28}the mean of them is {np.linalg.norm(positions.mean(axis=0) - place):.1f} m away, "
                 f"the worst one {errors.max():.1f} m")
    return text


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("recording", type=Path, help="the file. One that ends with .gz is unpacked on the way, and needs --seconds")
    parser.add_argument("--layout", choices=RECORDINGS, help="it is this one of recordings_1_0, which says all that "
                        "the next options do")
    parser.add_argument("--rate", type=float, help="samples a second, of I and Q centred on 1575.42 MHz")
    parser.add_argument("--format", choices=("sc16", "sc8"), default="sc16", help="16 or 8 bits for each I and Q")
    parser.add_argument("--decimation", type=int, default=1, help="take one of so many samples, behind a filter")
    parser.add_argument("--day", type=datetime.date.fromisoformat, help="when it was recorded, for the file with the orbits")
    parser.add_argument("--place", type=float, nargs=3, metavar=("X", "Y", "Z"), help="where the antenna is, in metres from the "
                        "centre of the Earth, to see the error")
    parser.add_argument("--orbits", choices=("signal", "file", "both"), help="signal: only those that the satellites send. file: only "
                        "those of the file. both: of the file for the satellites that have not sent theirs. Without this option signal, "
                        "and both with --day")
    parser.add_argument("--seconds", type=float, help="only so much of the recording")
    parser.add_argument("--skip", type=float, help="seconds at the beginning to leave out")
    parser.add_argument("--tracker", action="store_true", help="the sums come from the bit-exact model of the tracking block in the "
                        "FPGA, with packets of 5 ms and settings that are made two packets ahead. This takes longer")
    parser.add_argument("--processes", type=int, default=4)
    arguments = parser.parse_args()
    if arguments.decimation < 1 or arguments.processes < 1:
        parser.error("--decimation and --processes have to be at least 1")
    if (arguments.layout is None) == (arguments.rate is None):
        parser.error("either --layout or --rate has to be there")
    if arguments.layout:
        known = RECORDINGS[arguments.layout]
    else:
        form = {"sc16": SC16, "sc8": SC8}[arguments.format]
        known = Known((Band((GPS_L1CA, GALILEO_E1, BEIDOU_B1C), form, arguments.rate, arguments.decimation),), arguments.day)
    choice = arguments.orbits or ("both" if arguments.day else "signal")
    orbits, day = None, arguments.day or known.day
    if choice != "signal":
        if day is None:
            parser.error("--day has to say which file with orbits")
        file = orbit_file(day)
        if not file.exists():
            parser.error(f"{file} is missing. This gets it: python scripts/fetch_gnss_data.py --orbits {day}")
        orbits = Orbits.read(file)
    place = arguments.place
    if place is None and known.place:
        latitude, longitude, height = known.place
        place = from_geodetic(np.radians(latitude), np.radians(longitude), height)
    try:
        sources = known.sources(arguments.recording, arguments.seconds, arguments.skip)
        if len(known.bands) == 1 and len(source := next(iter(sources.values()))) < IN_MEMORY:
            sources = dict.fromkeys(sources, source.load())
        receiver = Receiver(sources, orbits, arguments.processes, known.oscillator, choice != "file", known.bandwidth,
                            arguments.tracker)
        receiver.run()
    except ValueError as error:
        raise SystemExit(str(error)) from error
    print(report(receiver, place))


if __name__ == "__main__":
    main()
