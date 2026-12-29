# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Which sample of the radio a corrected sample was, and at what time it was taken: the file of usrp_source --correction-log

    log = read_logs("clock.log")[-1]              # each time that the rings begin anew is one, and `begun` says when. The last one is for the rings of now
    sample = log.sample_of_ring(15.36e6, 1000)    # number 1000 of the ring with this rate, as a corrected sample
    log.raw_position(sample)                      # the same as a sample of the radio
    log.utc(sample)                               # its time: whole second and fraction

With --correct the FPGA of the radio makes the samples that a radio with a right oscillator would have. It counts them, and the numbers here are:

    S   corrected samples, 61.44e6 in a second. This is the time of the packets that usrp_source gets
    N   samples of the radio, by its own oscillator
    T   periods of the 40 MHz of this oscillator, and at a pulse also fifths of one

From one change of the step to the next, corrected sample S is where sample P0 + (S - S0) * step of the radio would be. This is exact, and so is all that is
calculated here: results are a Fraction. The pulses of the GPS receiver say which N each second began with. That is a whole number, so one time may be
wrong by a sample, 16 ns, next to the noise of the pulses.

usrp_source_1_0.cpp describes the lines of the file at clock_correction. resampler_step() and oscillator_step() give the same numbers as the program there, to
the last bit.

    python -m dsp_coproc_python.clock_log_1_0 clock.log         says how well the correction fits the pulses
"""
import argparse
import datetime
import math
from bisect import bisect_right
from fractions import Fraction
from pathlib import Path
from statistics import median
from typing import Iterator, NamedTuple, Optional, Union

from dsp_coproc_python.gnss.nmea_1_0 import sentences

RATE = 61440000               # of the corrected samples
FRACTION_BITS = 56            # of a step and a position
ONE = 1 << FRACTION_BITS      # the step of an oscillator that is right
TURN = 1 << 48                # of an oscillator in the channelizer
FIRST_POSITION = 17 * ONE     # of corrected sample 0: the filters need the samples before it
PERIOD = 7680                 # corrected samples in a block of the channelizer. Changes are only at its beginning
CLOCK = 200000000             # steps of T in a second, with the fifths
LARGEST_ERROR = 50            # ppm. The FPGA takes no more
JITTER = 200                  # steps of T, so 1 us, by which a pulse may be off next to the others
DRIFT = 20                    # and for each second between them, so 0.1 ppm. As much again for each minute: the oscillator goes on drifting in a pause
NEAR = 60                     # seconds that say how fast the oscillator is at this time
Number = Union[int, Fraction]


def resampler_step(ppm: float, rate: float = RATE) -> int:
    """Samples of the radio for each corrected one, times 2**56, if its oscillator is wrong by so many ppm. Negative: too slow

    rate: what the radio makes of 61.44 MHz by its own clock. The AD9361 has steps of 1.2 Hz there"""
    return ONE + round(Fraction(ppm) * ONE / 10 ** 6) + round((Fraction(rate) - RATE) * ONE / RATE)


def oscillator_step(center: float, band: float, ppm: float) -> int:
    """Of the channelizer, for a band around this frequency, when the radio is set to `center`. Times 2**48 turns for each corrected sample"""
    turns = (center - band) / RATE * TURN
    without = math.floor(turns + 0.5) if turns >= 0 else -math.floor(0.5 - turns)  # as llround() in C
    return (without + round(Fraction(center) * Fraction(ppm) * TURN / (RATE * 10 ** 6))) % TURN


class Change(NamedTuple):
    """Of the step, from corrected sample `first` on"""
    first: int       # S0
    position: int    # P0 * 2**56
    step: int        # * 2**56
    ppm: float


class Pulse(NamedTuple):
    number: int      # The FPGA counts them modulo 2**32
    sample: int      # N
    clock: int       # T * 5 and the fifths: steps of 5 ns
    seen: datetime.datetime  # by the clock of the computer, some 0.1 s later


class Second(NamedTuple):
    """A pulse that fits the others"""
    number: int      # since the first one
    sample: int      # N
    clock: int


def _error(seconds: list) -> float:
    """By how much the oscillator is wrong. A pulse that is off changes nothing: it makes one second longer and the next one shorter"""
    return median((b.clock - a.clock) / ((b.number - a.number) * CLOCK) - 1 for a, b in zip(seconds, seconds[1:]))


class ClockLog:
    def __init__(self, start: int, rate: float, center: float, bands: tuple, changes: list, pulses: list, first: Optional[int] = None,
                 end: Optional[str] = None, begun: Optional[datetime.datetime] = None):
        """start: number of the start of the correction, 16 bits
        rate, center: of the radio by its own clock, in Hz. bands: their centers
        first: S of the first samples in the rings. None if no samples came
        end: why the file has ended. None if the program was killed
        begun: just before the rings were filled, by the clock of the computer"""
        self.start, self.rate, self.center, self.bands = start, rate, center, bands
        self.changes, self.pulses, self.first, self.end, self.begun = changes, pulses, first, end, begun
        if not changes or changes[0][:2] != (0, FIRST_POSITION):
            raise ValueError("the first step is missing")
        for one, following in zip(changes, changes[1:]):
            if following.first <= one.first or following.position != one.position + (following.first - one.first) * one.step:
                raise ValueError(f"the change at sample {following.first} does not fit the one before")
        self.seconds = self._seconds()

    def _seconds(self) -> list:
        """The pulses that are whole seconds apart by the clock of the radio. Without GPS there may be none for some time, and some may be wrong

        After a pause it is the last minute before it that counts, and not all of the log: the oscillator drifts, above all while it gets warm"""
        error, longest, most = 0.0, [], LARGEST_ERROR * CLOCK // 10 ** 6
        for drift in (most, DRIFT):  # The first time nobody knows how wrong the oscillator is
            chains = []
            for pulse in self.pulses:
                for chain in sorted(chains, key=len, reverse=True):
                    apart = pulse.clock - chain[-1].clock
                    count = round(apart / CLOCK)
                    now = error if len(chain) < 10 else _error(chain[-NEAR - 1:])
                    if count > 0 and abs(apart - count * CLOCK * (1 + now)) <= JITTER + min(drift * (1 + count / 60), most) * count:
                        chain.append(Second(chain[-1].number + count, pulse.sample, pulse.clock))
                        break
                else:
                    chains.append([Second(0, pulse.sample, pulse.clock)])
            longest = max(chains, key=len, default=[])
            if len(longest) < 2:
                break
            error = _error(longest)
        return longest

    def change_at(self, sample: Number) -> Change:
        """The one that this corrected sample was made with"""
        if sample < 0:
            raise ValueError("samples are counted from 0")
        return self.changes[bisect_right(self.changes, sample, key=lambda change: change.first) - 1]

    def oscillator_steps(self, change: Change) -> list:
        """Of all bands, times 2**48 turns for each corrected sample"""
        return [oscillator_step(self.center, band, change.ppm) for band in self.bands]

    def sample_of_ring(self, rate: float, number: int, begin: float = 0) -> Fraction:
        """The corrected sample that a sample in the ring with this rate belongs to. The filters of the channelizer are why it is between two of them

        begin: of the ring or the file, in seconds. It is 0 for the rings of usrp_source, but not for those of receive_samples and files of record_samples"""
        if self.first is None:
            raise ValueError("no samples came")
        return self.first + (number + round(begin * rate)) * Fraction(RATE) / Fraction(rate) - Fraction(1, 2)

    def raw_position(self, sample: Number) -> Fraction:
        """N for this S"""
        change = self.change_at(sample)
        return (change.position + (Fraction(sample) - change.first) * change.step) / ONE

    def corrected_position(self, raw: Number) -> Fraction:
        """S for this N"""
        if raw < 17:
            raise ValueError("the corrected samples begin with sample 17 of the radio")
        change = self.changes[bisect_right(self.changes, raw * ONE, key=lambda one: one.position) - 1]
        return change.first + (Fraction(raw) * ONE - change.position) / change.step

    def time(self, sample: Number) -> Fraction:
        """Seconds since the first good pulse, by GPS: a straight line from one pulse to the next. Before the first and after the last one it is that of
        the minute next to it, as the noise of only two pulses would get larger with each second"""
        if len(self.seconds) < 2:
            raise ValueError("there are no two pulses that fit each other")
        raw = self.raw_position(sample)
        place = bisect_right(self.seconds, raw, key=lambda second: second.sample)
        line = self.seconds[:NEAR + 1] if place == 0 else self.seconds[-NEAR - 1:] if place == len(self.seconds) else self.seconds[place - 1:place + 1]
        a, b = line[0], line[-1]
        near = b if place == len(self.seconds) else a
        return near.number + (raw - near.sample) * (b.number - a.number) / (b.sample - a.sample)

    def utc_of_first_second(self) -> datetime.datetime:
        """By the clock of the computer, which must not be wrong by more than about 0.4 s"""
        seen = {pulse.clock: pulse.seen for pulse in self.pulses}
        begin = self.seconds[0]
        guess = median((seen[second.clock] - seen[begin.clock]).total_seconds() - second.number for second in self.seconds)
        moment = seen[begin.clock] + datetime.timedelta(seconds=guess - 0.05)  # on average it was seen half of a round later
        return (moment + datetime.timedelta(seconds=0.5)).replace(microsecond=0)

    def utc(self, sample: Number, first_second: Optional[datetime.datetime] = None) -> tuple:
        """(whole second, fraction of it)

        first_second: of the first good pulse, if the clock of the computer was wrong"""
        whole, fraction = divmod(self.time(sample), 1)
        return (first_second or self.utc_of_first_second()) + datetime.timedelta(seconds=int(whole)), fraction

    def errors(self) -> list:
        """(second, ppm by which the oscillator was wrong, ppm that were still wrong with the correction) from each good pulse to the next

        The first number comes from T, in steps of 0.005 ppm. The second one comes from the samples, in steps of 0.016 ppm"""
        result = []
        for a, b in zip(self.seconds, self.seconds[1:]):
            if a.sample >= 17:
                count = b.number - a.number
                samples = self.corrected_position(b.sample) - self.corrected_position(a.sample)
                result.append((a.number, float(Fraction(b.clock - a.clock, count * CLOCK) - 1) * 1e6, float(samples / (count * RATE) - 1) * 1e6))
        return result


def _time(text: str) -> datetime.datetime:
    return datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))


def _runs(path: Path) -> Iterator[list]:
    """The lines from one start of the correction to the next. Damaged ones, as when the power went off, are not there"""
    lines = None
    for fields in sentences(path):
        if fields[0] == "run":
            if lines:
                yield lines
            lines = []
        if lines is not None:
            lines.append(fields)
    if lines:
        yield lines


def read_logs(path: Path) -> list:
    """One ClockLog for each start of the correction: when usrp_source begins with this file, and when its settings change, but not for the gain"""
    result = []
    for (_, start, rate, center, *bands, begun), *lines in _runs(path):
        changes, pulses, first, end = [], [], None, None
        for kind, *fields in lines:
            if kind == "change":
                _, sample, whole, fraction, step, ppm = fields
                changes.append(Change(int(sample), (int(whole) << FRACTION_BITS) + int(fraction), int(step), float(ppm)))
            elif kind == "pps":
                number, sample, clock, part, seen = fields
                pulses.append(Pulse(int(number), int(sample), int(clock) * 5 + int(part), _time(seen)))
            elif kind == "first":
                first = int(fields[1])
            elif kind == "end":
                end = ",".join(fields[1:])
        if changes:  # or the power went off right then
            result.append(ClockLog(int(start), float(rate), float(center), tuple(float(band) for band in bands), changes, pulses, first, end,
                                   _time(begun)))
    return result


def describe(log: ClockLog) -> str:
    lines = [f"start {log.start}: {len(log.changes) - 1} changes, the last correction {log.changes[-1].ppm:+.4f} ppm, {len(log.pulses)} pulses, "
             f"{len(log.seconds)} of them fit each other. End: {log.end or 'none, the program was killed'}",
             f"  from {log.begun:%Y-%m-%d %H:%M:%S} UTC on, the radio at {log.center / 1e6:.6f} MHz and the bands at "
             f"{', '.join(f'{band / 1e6:.6f}' for band in log.bands)} MHz"]
    if log.first is not None:
        lines.append(f"  the rings begin with corrected sample {log.first}, sample {float(log.raw_position(log.first)):.3f} of the radio")
    settled = log.changes[-1].position / ONE
    good = [second for second in log.seconds if second.sample >= settled]
    if len(good) > 1:
        a, b = good[0], good[-1]
        count = b.number - a.number
        samples = log.corrected_position(b.sample) - log.corrected_position(a.sample)
        lines.append(f"  in the {count} s after the last change the oscillator was {(b.clock - a.clock) / (count * CLOCK) * 1e6 - 1e6:+.4f} ppm off. There were "
                     f"{float(samples / count):.3f} corrected samples in a second, {float(samples / (count * RATE) - 1) * 1e6:+.4f} ppm off")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="How well the correction of the clock fits the pulses of the GPS receiver")
    parser.add_argument("file", type=Path, help="of usrp_source --correction-log")
    for log in read_logs(parser.parse_args().file):
        print(describe(log))


if __name__ == "__main__":
    main()
