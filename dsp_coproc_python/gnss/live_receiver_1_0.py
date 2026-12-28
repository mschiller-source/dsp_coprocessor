# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""A receiver that runs for as long as there are samples, also in a car: a position every 0.2 s

    receiver = LiveReceiver({GPS_L1CA: source, ...}, Model)
    for position in receiver.positions():
        log.add(position.point)

1. Look for all satellites with the first signal, one after the other, and follow each one from when it is found.
2. Their data has the time and the orbits. With four of them there is a position.
3. From then on the receiver knows where all other satellites are, how fast they and the car move, and what time it is. So looking for one
   takes little work, also when it comes back behind a bridge, and it is of use at once: nobody has to wait for the time in its data.

The first position comes from the distances of all satellites at one moment. Then a filter goes on with it, see motion_1_0: it needs fewer
satellites, and none at all for some seconds. Every new position of the first kind still says if the filter is right.
"""
import datetime
import math
from collections import Counter
from dataclasses import dataclass
from typing import Callable, Iterator, NamedTuple, Optional

import numpy as np

from dsp_coproc_python.gnss.finder_1_0 import Finder, length
from dsp_coproc_python.gnss.knowledge_1_0 import GPS_BEGIN, Knowledge, gps_seconds
from dsp_coproc_python.gnss.live_tracking_1_0 import LiveSatellite, LiveTracker
from dsp_coproc_python.gnss.loops_1_0 import TAPS
from dsp_coproc_python.gnss.motion_1_0 import Heard, Motion
from dsp_coproc_python.gnss.navigation_1_0 import Message
from dsp_coproc_python.gnss.orbits_1_0 import LEAP_SECONDS, WEEK, Orbit, week_difference
from dsp_coproc_python.gnss.position_1_0 import Fix, Sent, geodetic, look, solve
from dsp_coproc_python.gnss.receiver_1_0 import CLOCK_KNOWN_WIDTH, DECODERS, LOWEST, SAME_TIME, WIDTH
from dsp_coproc_python.gnss.signals_1_0 import GPS_L1CA, SPEED_OF_LIGHT, Key, Signal
from dsp_coproc_python.gnss.track_file_1_0 import Point
from dsp_coproc_python.sample_ring_1_0 import SamplesOverwritten

EVERY = 2                 # steps for a position
BANDWIDTH = 18.0          # Hz, of the carrier loops. 12 lose weak satellites when a car brakes in a turn, see docs/live_samples.md
CHECK = 10                # steps from one position without the filter to the next
AIDED_WIDTH = 150.0       # Hz to each side of the expected frequency. The speed of the car may have changed by 28 m/s since the last position
WARM_WIDTH = 1000.0       # Hz to each side in a warm start: the speed of the car, the time, and what the oscillator does with the temperature
FASTEST = 50.0            # m/s
FIRST_AGAIN, LAST_AGAIN = 1.0, 60.0  # seconds until a satellite is looked for again. The time doubles each time that it is not there
DECODE = (1.0, 6.0, 30.0)  # seconds from one look at its data to the next: without a time, without an orbit, with both
LARGEST_DILUTION = 20.0
WRONG = 10                # positions which a satellite does not fit until it is given up
RANGE_ERROR = 5.0         # metres, of a distance: a guess that turns the dilution into the accuracy of a new position
LEAST_ACCURATE = 25.0     # metres: the filter goes on alone in a tunnel, but this is where its positions are not given out any more
FORGOTTEN = 300.0         # seconds without any satellite until the filter begins again
AGREE = 6                 # times the accuracy of both: if they are farther apart, the filter is wrong and not the new position
FEWEST = 8                # satellites that are followed at least, however slow the computer is
FEW = 6                   # with fewer satellites than this, those that should be there are looked for every second


class Position(NamedTuple):
    seconds: float         # of the sources
    place: np.ndarray      # metres, in the frame that turns with the Earth
    velocity: np.ndarray   # m/s in this frame
    satellites: int        # signals that were used
    accuracy: float        # metres along the ground, one standard deviation
    moment: Optional[datetime.datetime]  # UTC, None as long as no satellite has said which week it is

    @property
    def movement(self) -> tuple:
        """(m/s to the east, to the north, up)"""
        latitude, longitude, _ = geodetic(self.place)
        east = np.array([-np.sin(longitude), np.cos(longitude), 0])
        up = np.array([np.cos(latitude) * np.cos(longitude), np.cos(latitude) * np.sin(longitude), np.sin(latitude)])
        return float(self.velocity @ east), float(self.velocity @ np.cross(up, east)), float(self.velocity @ up)

    @property
    def point(self) -> Point:
        latitude, longitude, height = geodetic(self.place)
        east, north, _ = self.movement
        return Point(self.moment, math.degrees(latitude), math.degrees(longitude), float(height), math.hypot(east, north),
                     math.degrees(math.atan2(east, north)) % 360, self.satellites, self.accuracy)


class _Data:
    """What a decoder needs of a Track"""

    def __init__(self, satellite: LiveSatellite):
        self.begin, sums = satellite.data
        self.sums = np.broadcast_to(sums[:, None], (len(sums), TAPS))
        self.good, self.signal, self.prn, self.satellite = slice(0, len(sums)), satellite.signal, satellite.prn, satellite.signal.satellite(satellite.prn)


@dataclass
class Followed:
    """What the receiver knows about a LiveSatellite"""
    live: LiveSatellite
    reference: Optional[tuple] = None  # (chips since its first period, GPS time by the clock of the satellite)
    checked: bool = False              # its own data has said the same time
    orbit: Optional[Orbit] = None      # that it had for the last position
    decode_at: float = 0.0
    wrong: int = 0                     # positions that it did not fit, less those that it did

    def sent(self, sample: float) -> float:
        chips, time = self.reference
        return time + (self.live.chips(sample) - chips) / self.live.signal.chip_rate


@dataclass
class Absent:
    """A satellite that is not followed"""
    again: float = 0.0      # not looked for before
    tried: float = -math.inf
    wait: float = FIRST_AGAIN


class LiveReceiver:
    """sources, block, load: see LiveTracker. The first signal is looked for first, and has to be enough for a position

    knowledge: orbits from a file, if there are any
    oscillator: by how much that of the receiver is wrong, if that is known, such as 2e-6 if it is too slow
    measured: says by how much it is too fast, as somebody has just measured it, or None. It only makes the first search for a satellite shorter.
        The next one is as wide as without it. So nothing is lost if it is wrong or there is none
    now: gps_seconds() of the first sample as the computer has it, for a warm start. It may be wrong by minutes
    finder: a BackgroundFinder if there is no time to wait
    most: satellites that are followed at the same time. It gets less when the computer is too slow for so many
    blind: look also for satellites whose orbits nobody knows. That takes long, and is not needed when there are orbits of all
    """

    def __init__(self, sources: dict, block: Callable, load: Optional[Callable] = None, knowledge: Optional[Knowledge] = None,
                 oscillator: float = 0.0, bandwidth: float = BANDWIDTH, begin: float = 0.0, finder: Optional[Finder] = None,
                 blind: bool = True, now: Optional[float] = None, most: int = 64, measured: Callable = lambda: None):
        self.sources, self.first, self.knowledge = sources, next(iter(sources)), knowledge or Knowledge()
        self.tracker = LiveTracker(sources, block, load, bandwidth=bandwidth, begin=begin)
        self.begin, self.oscillator, self.finder, self.blind = self.tracker.time, oscillator, finder or Finder(sources), blind
        self.measured = measured
        self.guess = gps_seconds(datetime.datetime.now(datetime.timezone.utc)) if now is None else now
        self.followed = {}      # Key -> Followed
        self.absent = {signal.key(prn): Absent() for signal in sources for prn in signal.prns}
        self.signals = {signal.name: signal for signal in sources}
        self.start = None       # a GPS time that all others are counted on from, also over the end of a week
        self.weeks = Counter()  # datetime of GPS time 0, by that count -> how many satellites have said so. Those of GPS count less
        self.motion = None      # from the first position on
        self.used = -math.inf   # when the filter had a satellite
        self.steps, self.most = 0, most
        self.jumps = 0          # how often samples were written over before they were used

    # ------------------------------------------------------------ one step ------------------------------------------------------------

    def positions(self) -> Iterator[Position]:
        """Until the samples end"""
        return (position for position in self.each_step() if position is not None)

    def each_step(self) -> Iterator[Optional[Position]]:
        """Every 0.1 s of the samples. A position is there every second time, if it is known"""
        while True:
            self.steps += 1
            try:
                if not self.tracker.step():
                    return
            except SamplesOverwritten:
                self._jump()
                yield None
                continue
            self._begin_with_found()
            self._drop_lost()
            self._decode()
            position = self._position() if self.steps % EVERY == 0 else None
            self._look_for_more()
            yield position

    def _jump(self) -> None:
        """Too slow: it goes on with the newest samples, and with fewer satellites. For the filter this is like a tunnel"""
        self.most = min(self.most, max(FEWEST, len(self.followed) * 3 // 4))
        self.jumps += 1
        for key in list(self.followed):
            self._drop(key)
        self.tracker.jump(max(source.newest for source in self.sources.values()))

    def _drop_lost(self) -> None:
        for key, followed in list(self.followed.items()):
            if followed.live.lost or followed.wrong >= WRONG:
                self._drop(key)

    def _drop(self, key: Key) -> None:
        followed = self.followed.pop(key)
        self.tracker.drop(key)
        # One that was good may be back in a moment. One that never was is a false find, or too weak
        absent = self.absent[key]
        absent.wait = FIRST_AGAIN if followed.live.ever_good and followed.wrong < WRONG else min(2 * absent.wait, LAST_AGAIN)
        absent.again = self.tracker.time + (0 if absent.wait == FIRST_AGAIN else absent.wait)

    # ------------------------------------------------------------ the search ------------------------------------------------------------

    def _begin_with_found(self) -> None:
        for signal, prn, found, first in self.finder.results():
            key = signal.key(prn)
            absent = self.absent[key]
            absent.tried = self.tracker.time
            if found is None:
                absent.again, absent.wait = self.tracker.time + absent.wait, min(2 * absent.wait, LAST_AGAIN)
            elif key not in self.followed and len(self.followed) < self.most:
                self.followed[key] = Followed(self.tracker.follow(signal, prn, found, first))

    def _look_for_more(self) -> None:
        """One signal at a time. First those with a known orbit, and of these the ones that were followed a moment ago"""
        if self.finder.busy or len(self.followed) >= self.most:
            return
        now = self.tracker.time
        few = self.motion is not None and sum(followed.live.good for followed in self.followed.values()) < FEW
        waiting = []
        for key, absent in self.absent.items():
            if key not in self.followed and (absent.again <= now or few and now - absent.tried >= FIRST_AGAIN):
                known = (self._warm(key) if self.motion is None else self._orbit(key)) is not None
                if known or absent.again <= now:
                    waiting.append((not known, absent.wait, absent.again, key))
        chosen, windows = None, {}
        for *_, key in sorted(waiting):
            signal = self.signals[key.signal]
            if chosen not in (None, signal):
                continue
            window = self._window(signal, key.prn)
            if window is None:
                self.absent[key].again = self.absent[key].tried = now
                self.absent[key].again += FIRST_AGAIN
                continue
            chosen, windows[key.prn] = signal, window
            # Many narrow searches are as much work as a wide one
            if sum(width for _, width in windows.values()) >= WIDTH / 2:
                break
        if chosen is None:
            return
        first = self.tracker.next_sample(chosen) - length(self.sources[chosen], chosen)
        if first >= 0:
            self.finder.look(chosen, windows, first)

    def _window(self, signal: Signal, prn: int) -> Optional[tuple]:
        """Where to look for a satellite: the Doppler shift, and how far to each side. None if it cannot be there or be of use"""
        carrier = signal.carrier_of(prn)
        if self.motion is None:
            orbit, drift = self._warm(signal.key(prn)), self.measured()
            if orbit is not None:
                rate, _ = self._rate(orbit, (self.guess + self.tracker.time - self.begin) % WEEK, self.knowledge.place)
                return -(rate / SPEED_OF_LIGHT + (self.knowledge.drift if drift is None else drift)) * carrier, WARM_WIDTH
            if signal is not self.first:
                return None
            if drift is not None and self.absent[signal.key(prn)].tried == -math.inf:
                return -drift * carrier, CLOCK_KNOWN_WIDTH
            return self.oscillator * carrier, WIDTH
        if (signal.system, prn) in self.knowledge.unhealthy:
            return None
        orbit = self._orbit(signal.key(prn))
        if orbit is not None and orbit.healthy:
            rate, elevation = self._rate(orbit, self._time_now, self.motion.position)
            speed = self.motion.velocity
            size = np.linalg.norm(speed)
            speed *= min(1.0, FASTEST / size) if size else 1.0  # after minutes in a tunnel it may be anything
            unsure = min(FASTEST, math.sqrt(np.trace(self.motion.p[3:6, 3:6])))
            toward = look(orbit, self._time_now, self.motion.position, (0,) * 8).toward
            width = AIDED_WIDTH + unsure * carrier / SPEED_OF_LIGHT
            return (-((rate - toward @ speed) / SPEED_OF_LIGHT + self.motion.drift) * carrier, width) if elevation >= LOWEST else None
        if orbit is None and signal.name in DECODERS and self.blind:
            return -self.motion.drift * carrier, CLOCK_KNOWN_WIDTH
        return None

    def _warm(self, key: Key) -> Optional[Orbit]:
        """Of a satellite that must be up, by what is known from the last time. Only until it was looked for once: that may be wrong"""
        if self.absent[key].tried > -math.inf:
            return None
        return self.knowledge.visible(self.signals[key.signal].system, key.prn, self.guess + self.tracker.time - self.begin, LOWEST)

    def _orbit(self, key: Key) -> Optional[Orbit]:
        """Of the satellite that this one must be, once there was a position"""
        return self.knowledge.orbit(self.signals[key.signal].system, key.prn, self._time_now, self.motion.position)

    # ------------------------------------------------------------ the time ------------------------------------------------------------

    @property
    def _time_now(self) -> float:
        """GPS time at self.tracker.time, once there was a position"""
        return self.motion.time + (self.tracker.time - self.motion.seconds) * (1 - self.motion.drift)

    def _decode(self) -> None:
        now = self.tracker.time
        for followed in self.followed.values():
            live = followed.live
            if not live.good:
                continue
            if live.signal.name in DECODERS and now >= followed.decode_at:
                self._read(followed)
                own = self.knowledge.decoded.sending(live.signal.system, live.prn, followed.reference[1]) if followed.reference else []
                followed.decode_at = now + DECODE[0 if not followed.checked else 1 if not own else 2]
            if followed.reference is None and self.motion is not None:
                self._time_from_position(followed)

    def _read(self, followed: Followed) -> None:
        heard = _Data(followed.live)
        message = DECODERS[heard.signal.name][1](heard)
        for orbit in message.orbits:
            if orbit not in self.knowledge.decoded.entries.get(orbit.satellite, ()):
                self.knowledge.decoded.add(orbit)
        if message.ionosphere:
            self.knowledge.decoded.ionosphere = message.ionosphere
        if message.healthy is not None:
            sender = heard.signal.system, heard.prn
            (self.knowledge.unhealthy.discard if message.healthy else self.knowledge.unhealthy.add)(sender)
        if not message.marks:
            return
        mark = message.marks[-1]
        if self.start is None:
            self.start = mark.time
        chips = (heard.begin + mark.record) * heard.signal.chips
        time = self.start + week_difference(mark.time, self.start)
        if followed.reference is not None:
            said = followed.reference[1] + (chips - followed.reference[0]) / heard.signal.chip_rate
            if abs(said - time) > SAME_TIME:  # one of both is wrong: the marks if they do not agree with each other either
                first = message.marks[0]
                if abs(mark.time - first.time - (mark.record - first.record) * heard.signal.period) > SAME_TIME:
                    return
        followed.reference, followed.checked = (chips, time), True
        self._note_week(heard.signal, message, mark.time - time)

    def _note_week(self, signal: Signal, message: Message, ahead: float) -> None:
        if message.week is None:
            return
        week, gps = message.week, signal.name == GPS_L1CA.name
        if gps:  # it only sends 10 bits of it. The last such week that is not in the future
            now = (datetime.datetime.now(datetime.timezone.utc) - GPS_BEGIN).days // 7
            week = now - (now - week) % 1024
        self.weeks[GPS_BEGIN + datetime.timedelta(weeks=week, seconds=round(ahead))] += 1 if gps else 100
        self.knowledge.forget_old(gps_seconds(self._moment(self.start)))

    def _time_from_position(self, followed: Followed) -> None:
        """All codes start at whole milliseconds of the time of their system, so the position says which period this is"""
        live, signal = followed.live, followed.live.signal
        orbit = self._orbit(live.key)
        if orbit is None or self.motion.accuracy > signal.period * SPEED_OF_LIGHT / 10:
            return
        time = self._time_now
        sent = time - 0.08
        for _ in range(3):
            view = look(orbit, sent, self.motion.position, self.knowledge.ionosphere, signal.carrier_of(live.prn))
            sent = time - (view.distance + view.delay) / SPEED_OF_LIGHT
        sent += view.clock - orbit.group_delay(signal)
        # At the start of its first period
        started = sent - live.chips(self.tracker.sample(signal, self.tracker.time)) / signal.chip_rate
        followed.reference = (0.0, round(started / signal.period) * signal.period)

    # ------------------------------------------------------------ the position ------------------------------------------------------------

    def _position(self) -> Optional[Position]:
        now, sent = self.tracker.time, {}
        place = None if self.motion is None else self.motion.position
        for key, followed in self.followed.items():
            if not followed.live.good or followed.reference is None:
                continue
            signal = followed.live.signal
            time = followed.sent(self.tracker.sample(signal, now))
            orbit = self.knowledge.orbit(signal.system, key.prn, time, place)
            if orbit is not None and orbit.healthy and (signal.system, key.prn) not in self.knowledge.unhealthy:
                sent[key] = Sent(signal, orbit, time)
        fix = self._fitting(sent) if self.motion is None or self.steps % CHECK == 0 or now - self.used > FORGOTTEN else None
        if self.motion is None or now - self.used > FORGOTTEN:
            if fix is None:
                return None
            self.motion = Motion(now, fix, *self._movement(sent, fix))
            self.used = now
        else:
            self.motion.go_on(now)
            if sent:
                strange = self.motion.take([Heard(entry, self._measured_rate(key), len(self.followed[key].live.steps), self.followed[key].live.strength)
                                            for key, entry in sent.items()], self.knowledge.ionosphere)
                for key in sent:
                    followed = self.followed[key]
                    followed.wrong = followed.wrong + 1 if key in strange else max(0, followed.wrong - 1)
                if len(strange) < len(sent):
                    self.used = now
            if fix is not None and fix.spare > 0:
                apart = np.linalg.norm(fix.position - self.motion.position)
                if apart > AGREE * (self.motion.accuracy + RANGE_ERROR * fix.dilution):
                    self.motion = Motion(now, fix, *self._movement(sent, fix))
        if self.motion.accuracy > LEAST_ACCURATE:
            return None
        moment = self._moment(self.motion.time)
        if moment is not None:
            self.knowledge.place, self.knowledge.drift, self.knowledge.time = self.motion.position, self.motion.drift, gps_seconds(moment)
        return Position(now, self.motion.position, self.motion.velocity, len(sent), self.motion.accuracy, moment)

    def _moment(self, time: float) -> Optional[datetime.datetime]:
        """In UTC, once a satellite has said which week it is"""
        if not self.weeks:
            return None
        return self.weeks.most_common(1)[0][0] + datetime.timedelta(seconds=time - LEAP_SECONDS)

    def guessed_moment(self, seconds: float) -> datetime.datetime:
        """In UTC, once there was a position. If no satellite has said the week, it is the one of the computer's clock"""
        time = self.motion.time + seconds - self.motion.seconds
        weeks = round((self.guess + seconds - self.begin - time) / WEEK)
        return self._moment(time) or GPS_BEGIN + datetime.timedelta(weeks=weeks, seconds=time - LEAP_SECONDS)

    def _solve(self, sent: dict) -> Optional[Fix]:
        try:
            fix = solve(list(sent.values()), self.knowledge.ionosphere, None if self.motion is None else self.motion.position)
        except (ValueError, np.linalg.LinAlgError):  # too few satellites, or all in one plane
            return None
        return fix if fix.on_earth and fix.dilution < LARGEST_DILUTION else None

    def _fitting(self, sent: dict) -> Optional[Fix]:
        """The position without what came before. A satellite that contradicts the others is taken out of `sent`"""
        def misfit(fix):
            return max(abs(residual) / fix.limits[key] for key, residual in fix.residuals.items())

        fix = self._solve(sent)
        if fix is None or misfit(fix) <= 1:
            return fix
        best, wrong = None, set()
        for sender in {(entry.signal.system, key.prn) for key, entry in sent.items()}:
            own = {key for key, entry in sent.items() if (entry.signal.system, key.prn) == sender}
            other = self._solve({key: entry for key, entry in sent.items() if key not in own})
            if other is not None and other.spare > 0 and misfit(other) <= 1 and (best is None or misfit(other) < misfit(best)):
                best, wrong = other, own
        for key in wrong:
            sent.pop(key)
            self.followed[key].wrong += 1
        return best

    @staticmethod
    def _rate(orbit: Orbit, time: float, position: np.ndarray) -> tuple:
        """(m/s by which the way of its signal gets longer if the antenna stands still, with the clock of the satellite in it, elevation)"""
        # The air changes much less than the speed of the car can be known, so this leaves it out
        before, after = (look(orbit, time + side, position, (0,) * 8) for side in (-0.5, 0.5))
        return after.distance - before.distance - SPEED_OF_LIGHT * (after.clock - before.clock), after.elevation

    def _measured_rate(self, key: Key) -> float:
        return -self.followed[key].live.doppler * SPEED_OF_LIGHT / self.signals[key.signal].carrier_of(key.prn)

    def _movement(self, sent: dict, fix: Fix) -> tuple:
        """(the velocity, how fast the clock of the receiver loses time), from the Doppler shifts of one moment"""
        rows = [[*-look(entry.orbit, entry.time, fix.position, (0,) * 8).toward, 1.0] for entry in sent.values()]
        rates = [self._measured_rate(key) - self._rate(entry.orbit, entry.time, fix.position)[0] for key, entry in sent.items()]
        if len(rows) < 4:
            return None, 0.0
        *velocity, drift = np.linalg.lstsq(np.array(rows), np.array(rates), rcond=None)[0]
        return np.array(velocity), float(drift / SPEED_OF_LIGHT)
