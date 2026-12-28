# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The loops with the tracking block pkt_tracker as the correlator: packets of samples, each for up to 4 satellites

    tracks = follow_all(samples, [(signal, prn, found), ...])

This gives the same as follow_all() of tracking_1_0, but all that goes into the block and comes out of it is as in the FPGA: samples of
16 bits, the settings in the words of the header, and records with whole numbers. Model has the bit-exact model in the place of the block.

A packet has a fixed length and begins anywhere in the codes. All of its samples have one setting of the loops, so a period of the code
that lies in two packets has two. Its two parts come back as two records, and are put together here.
"""
import math
from collections import deque
from typing import NamedTuple

import numpy as np

from dsp_coproc_python.gnss.correlator_1_0 import Settings
from dsp_coproc_python.gnss.ring_samples_1_0 import RingSamples
from dsp_coproc_python.gnss.samples_1_0 import Source
from dsp_coproc_python.gnss.signals_1_0 import Signal
from dsp_coproc_python.gnss.tracking_1_0 import CARRIER_BANDWIDTH, LONG, Channel, Forecast, Track
from dsp_coproc_python.model_1_0 import Stream, tracker_records
from dsp_coproc_python.packet_1_0 import Gain, Hop, MemoryFormat
from dsp_coproc_python.tracker_1_0 import (BOC_1_1, CHANNELS, FULL, NO_SUBCARRIER, OFFSET_STEPS, ONE_CHIP, KIND_RECORD, Correlator, Tracker,
                                           TrackerChannel, code_words, read_records, tracker_hop)

PACKET = 0.005  # seconds. Longer ones are less work for software, and as good up to 40 ms at least. See docs/gnss_receiver.md
LATE = 2        # packets that have their settings already when the sums of one come back: one in the block, and one that waits for it
LEVEL = 2048    # of the samples in 16 bits, as the root of their mean power. So 16 times as much still fits
UNITY = 4 * (2 ** 17 - 1) / 2 ** 18 * FULL  # what the block makes of a sample of 16 bits with the value 1


class Block:
    """What takes pieces of the samples through the tracking block, each of them in as many packets as the satellites need"""

    def __init__(self):
        self.sent = deque()

    def run(self, data: bytes, hop: Hop) -> bytes:
        """Takes one packet as it is in memory, and gives the bytes behind the header that comes back"""
        raise NotImplementedError

    def send(self, followers: list, samples: np.ndarray, sum_shift: int) -> None:
        """Sends a piece for these satellites. samples: I and Q in turn, with 16 bits. What comes back is kept for take()"""
        data, packets = samples.tobytes(), []
        for number in range(0, len(followers), CHANNELS):
            group = followers[number:number + CHANNELS]
            hop = tracker_hop(Tracker(tuple(follower.settings(len(samples) // 2) for follower in group), sum_shift))
            packets.append((group, self.run(data, hop)))
        self.sent.append(packets)

    def send_from(self, followers: list, address: int, count: int, sum_shift: int) -> None:
        """The same for samples that the hardware finds at this address"""
        raise NotImplementedError

    def take(self, scale: float) -> None:
        """Gives the satellites what has come back of the oldest piece. scale: from a sum to that of the samples as they were"""
        for group, data in self.sent.popleft():
            for follower, records in zip(group, read_records(data)):
                follower.take(records, scale)


class Model(Block):
    """The bit-exact model of the block"""

    def __init__(self, code_memory: np.ndarray):
        super().__init__()
        self.code_memory = code_memory

    def run(self, data: bytes, hop: Hop) -> bytes:
        settings = Tracker.from_words(hop.settings[1:])
        return tracker_records(Stream.from_memory(data, MemoryFormat.SC16), settings, self.code_memory, Gain()).tobytes()


class Codes:
    """What has to be in the code memory. Satellites with the same code share it, such as those of GLONASS"""

    def __init__(self):
        self.memory = np.zeros(0, np.uint64)
        self.places = {}

    def base(self, chips: np.ndarray) -> int:
        words = code_words(chips)
        if words.tobytes() not in self.places:
            self.places[words.tobytes()] = len(self.memory)
            self.memory = np.concatenate([self.memory, words])
        return self.places[words.tobytes()]

    def bases(self, signal: Signal, prn: int) -> tuple:
        """Of codes A and B: the data and the pilot, or twice the data"""
        data = self.base(signal.data(prn))
        return data, data if signal.pilot is None else self.base(signal.pilot(prn))


class Part(NamedTuple):
    """The sums of a period of the code, or of the part of it that lies in one packet"""
    settings: Settings
    forecast: Forecast
    sums: np.ndarray  # [tap], not divided by the number of samples

    def joined(self, other: "Part", rate: float) -> "Part":
        """With the part from the next packet, whose replica is a little different"""
        a, b = self.settings, other.settings
        time, count = (b.first - a.first) / rate, a.count + b.count
        share = b.count / count
        # From one replica to the other, in the middle of the other part
        turns = b.carrier_phase - a.carrier_phase - a.carrier * time + (b.carrier - a.carrier) * b.count / 2 / rate
        chips = b.code_phase - a.code_phase - a.code_rate * time
        moves = self.forecast.moves + (other.forecast.moves - self.forecast.moves) * share
        return Part(a._replace(count=count, code_phase=a.code_phase + chips * share), self.forecast._replace(moves=moves),
                    self.sums + other.sums * np.exp(2j * np.pi * turns))


class Follower:
    """One satellite: makes the settings of its Channel fit to packets, and periods of the code out of the records"""

    def __init__(self, channel: Channel, bases: tuple, stop: bool):
        self.channel, self.bases, self.stop = channel, bases, stop
        shape = BOC_1_1 if channel.signal.boc else NO_SUBCARRIER
        self.correlators = tuple(Correlator(round(tap.offset * OFFSET_STEPS), tap.code, shape) for tap in channel.signal.taps)
        channel.expect(-channel.first)  # the first packet begins at sample 0, before the first whole period
        self.period = 0        # the number of the one that the code phase of the channel is in
        self.waiting = deque()
        self.number = 0        # of the period that is taken next
        self.part = None       # what is there of it
        self.hopeless = False

    def settings(self, count: int) -> TrackerChannel:
        """For the next packet, with so many samples"""
        channel, chips = self.channel, self.channel.signal.chips
        phase = round(channel.code_phase * ONE_CHIP) / ONE_CHIP  # as the block gets it
        periods = math.floor(phase / chips)
        channel.code_phase = phase - periods * chips
        self.period += periods
        settings, forecast = channel.expect(count)
        self.waiting.append((self.period, settings, forecast))
        return TrackerChannel.tuned(settings.carrier, settings.carrier_phase, settings.code_rate, settings.code_phase, channel.rate,
                                    length=chips, base_a=self.bases[0], base_b=self.bases[1], correlators=self.correlators)

    def take(self, records: np.ndarray, scale: float):
        """The records of the oldest packet that has none yet. scale: from a sum to that of the samples as they were"""
        period, settings, forecast = self.waiting.popleft()
        sums = (records["sums"][:, :len(self.correlators)].astype(float) @ [1, 1j]) * scale
        rate, chips, doppler = self.channel.rate, self.channel.signal.chips, settings.carrier - self.channel.offset
        start = 0
        for number, (end, kind) in enumerate(zip(records["end"].tolist(), records["kind"].tolist())):
            if end > start:
                time = start / rate
                part = Settings(settings.first + start, end - start, settings.code_phase + settings.code_rate * time - number * chips,
                                settings.code_rate, (settings.carrier_phase + settings.carrier * time) % 1, settings.carrier)
                self._add(period + number, Part(part, forecast._replace(turns=forecast.turns + doppler * time), sums[number]),
                          kind == KIND_RECORD)
            start = end

    def track(self) -> Track:
        return self.channel.track()

    def _add(self, period: int, part: Part, complete: bool):
        # A correction of the code between two packets may move the edge of a period over that of the packet, by a sample or two
        if period < self.number:
            return
        if period > self.number:
            self._finish()
        self.part = part if self.part is None else self.part.joined(part, self.channel.rate)
        if complete:
            self._finish()

    def _finish(self):
        settings, forecast, sums = self.part
        self.part = None
        self.number += 1
        if not self.hopeless:
            self.channel.add(settings, forecast, sums / settings.count)
            self.hopeless = self.stop and self.channel.hopeless


def follow_all(samples: Source, jobs: list, bandwidth: float = CARRIER_BANDWIDTH, seconds: float = PACKET, late: int = LATE,
               block=Model, loops=Follower) -> list:
    """The Track of each satellite, as from follow_all() of tracking_1_0

    seconds: how long a packet is
    block: makes the Block, from the contents of the code memory
    loops: the class for those of one satellite. FastFollower of loops_1_0 has them in C
    samples: if they are RingSamples, the block reads them where they are. They should have the level of those of the front end
    """
    codes, rate = Codes(), samples.rate
    followers = [loops(Channel(signal, prn, samples, found, bandwidth), codes.bases(signal, prn), samples.seconds > LONG)
                 for signal, prn, found in jobs]
    block = block(codes.memory)
    in_place = isinstance(samples, RingSamples)
    power = 0 if in_place else np.mean(np.abs(samples.read(0, round(rate))) ** 2)
    level = LEVEL / math.sqrt(power) if power else 1.0
    shift = Tracker.shift_for(1.001 * rate * min(seconds, max((signal.period for signal, _, _ in jobs), default=seconds)))
    scale, waiting = 2 ** shift / UNITY / level, deque()

    def take():
        block.take(scale)
        first = waiting.popleft()
        if in_place:
            samples.check(first)

    count = round(seconds * rate)
    for first in range(0, len(samples), count):
        active = [follower for follower in followers if not follower.hopeless]
        if not active:
            break
        if in_place:
            block.send_from(active, samples.address(first, count), min(count, len(samples) - first), shift)
        else:
            values = samples.read(first, count)
            block.send(active, np.clip(np.rint(values.view(np.float32) * level), -(1 << 15), (1 << 15) - 1).astype("<i2"), shift)
        waiting.append(first)
        if len(waiting) > late:
            take()
    while waiting:
        take()
    return [follower.track() for follower in followers]
