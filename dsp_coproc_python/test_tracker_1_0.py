# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The settings and records of the tracking block, and its model against a second one that works as the hardware does"""
import math
import unittest
from dataclasses import replace

import numpy as np

from dsp_coproc_python.blocks_1_0 import TURN, Nco, route, to_software_hop
from dsp_coproc_python.model_1_0 import Stream, nco_phases, nco_sincos, tracker, tracker_records
from dsp_coproc_python.packet_1_0 import Gain, PacketHeader
from dsp_coproc_python.tracker_1_0 import (BOC_1_1, BOC_6_1, CBOC_MINUS, CBOC_PLUS, CHANNELS, FLAG_SATURATED, KIND_RECORD, KIND_REST,
                                           L1C_PATTERN, NO_SUBCARRIER, ONE_CHIP, RECORD, STANDARD_SHAPES, TMBOC, Correlator, Pattern,
                                           Shape, Tracker, TrackerChannel, code_words, read_records, tracker_hop)

LENGTHS = (511, 1023, 2046, 4092, 10230)


def round_even(value: int, shift: int) -> int:
    whole, rest = divmod(value, 1 << shift)
    return whole + (2 * rest > 1 << shift or 2 * rest == 1 << shift and whole % 2)


class Step:
    """One channel, a sample in each step, with the counters and registers that the hardware has, and only whole numbers of Python"""

    def __init__(self, words: list, shapes: list, common: int, memory: list):
        self.step, self.phase, self.growth, code, self.code_step, chips, *correlators = words
        self.length, self.code_step = self.code_step >> 34, self.code_step % ONE_CHIP
        self.fraction, chip = code % ONE_CHIP, code >> 34 & 0x3FFF
        self.pattern_length, self.pattern = common >> 16 & 63, common >> 24
        self.record, self.bases = chips >> 16 & 0xFFFF, (chips >> 32 & 0xFFFF, chips >> 48)
        self.left = chips & 0xFFFF
        self.shift = common >> 8 & 31
        self.memory, self.shapes = memory, shapes
        self.correlators = [correlators[k // 4] >> 16 * (k % 4) & 0xFFFF for k in range(8)]
        # The window has the chips from two before that of the sample to two behind it
        self.chip = (chip - 2) % self.length
        self.place = ((code >> 48) - 2) % self.pattern_length
        self.window = []
        for _ in range(5):
            self.next_chip()
        self.sums = [[0, 0] for _ in range(8)]
        self.samples = 0

    def next_chip(self):
        bits = [self.memory[base + self.chip // 64] >> self.chip % 64 & 1 for base in self.bases]
        self.window = self.window[-4:] + [(*bits, self.pattern >> self.place & 1)]
        self.chip = 0 if self.chip == self.length - 1 else self.chip + 1
        self.place = 0 if self.place == self.pattern_length - 1 else self.place + 1

    def take(self, i: int, q: int):
        """The record if one ends with this sample"""
        cosine, sine = (int(part[0]) for part in nco_sincos(np.array([self.phase], np.uint64)))
        i, q = (i * cosine + q * sine + (1 << 17)) >> 18, (q * cosine - i * sine + (1 << 17)) >> 18
        self.phase = (self.phase + self.step) % TURN
        self.step = (self.step + self.growth) % TURN
        for number, bits in enumerate(self.correlators):
            late = (bits & 0x7FF) - (0x800 if bits & 0x400 else 0)
            position = (self.fraction >> 14) - late * 2048
            chip = self.window[2 + (position >> 20)]
            position &= 0xFFFFF
            word = self.shapes[bits >> 13]
            half, sixth = position >> 19, 3 * position >> 18 & 1
            weight = word >> 12 * (2 * chip[2] + (half ^ sixth)) & 0x7FF
            weight -= 0x800 if weight & 0x400 else 0
            if chip[bits >> 12 & 1] ^ (half & word >> 48):
                weight = -weight
            self.sums[number][0] += i * weight
            self.sums[number][1] += q * weight
        self.samples += 1
        self.fraction += self.code_step
        if self.fraction >= ONE_CHIP:
            self.fraction -= ONE_CHIP
            self.next_chip()
            self.left -= 1
            if self.left == 0:
                self.left = self.record
                return self.send(KIND_RECORD)
        return None

    def send(self, kind: int) -> tuple:
        rounded = [[round_even(value, self.shift) for value in pair] for pair in self.sums]
        limited = [[max(-1 << 31, min((1 << 31) - 1, value)) for value in pair] for pair in rounded]
        self.sums = [[0, 0] for _ in range(8)]
        return self.samples, int(rounded != limited), kind, limited


def step_by_step(i, q, words: tuple, memory: np.ndarray) -> list:
    """For each channel its records. i and q have 18 bits"""
    memory = [int(word) for word in memory]
    result = []
    for number in range(CHANNELS):
        result.append([])
        if words[0] >> number & 1:
            channel = Step(list(words[9 + 8 * number:][:8]), words[1:9], words[0], memory)
            result[-1] = [record for sample in zip(i.tolist(), q.tolist()) if (record := channel.take(*sample))]
            result[-1].append(channel.send(KIND_REST))
    return result


def random_tracker(rng, codes: list) -> Tracker:
    """codes: (length, word) of those in the memory"""
    channels = []
    pattern = L1C_PATTERN if rng.random() < 0.5 else Pattern(1, (0,) if rng.random() < 0.5 else ())
    for _ in range(CHANNELS):
        length, base_a = codes[rng.integers(len(codes))]
        while length % pattern.length:
            length, base_a = codes[rng.integers(len(codes))]
        base_b = rng.choice([base for other, base in codes if other == length])
        chip = int(rng.choice([0, 1, length - 1, length - 2, rng.integers(length)]))
        record = int(rng.choice([64, 100, 1023, length]))
        step = int(rng.choice([rng.integers(ONE_CHIP // 20, ONE_CHIP), ONE_CHIP - 1, ONE_CHIP // 4, ONE_CHIP // 5 + 7]))
        channels.append(TrackerChannel(*(int(value) for value in rng.integers(0, TURN, 2)), chip * ONE_CHIP + int(rng.integers(ONE_CHIP)),
                                       step, length, int(rng.integers(1, record + 1)), record, int(base_a), int(base_b),
                                       tuple(Correlator(int(rng.choice([-1024, 1023, 0, rng.integers(-1024, 1024)])), int(rng.integers(2)),
                                                        int(rng.integers(8))) for _ in range(8)), int(rng.integers(0, 1 << 30))))
        if rng.random() < 0.2:
            channels[-1] = None
    if not any(channels):
        return random_tracker(rng, codes)
    shapes = STANDARD_SHAPES + tuple(Shape(*(int(w) for w in rng.integers(-1024, 1024, 4)), bool(rng.integers(2))) for _ in range(2))
    return Tracker(tuple(channels), int(rng.integers(0, 17)), shapes, pattern)


class Model(unittest.TestCase):
    def setUp(self):
        self.rng = np.random.default_rng(7)
        self.memory, self.codes = np.zeros(0, np.uint64), []
        for length in LENGTHS * 2:
            self.codes.append((length, len(self.memory)))
            self.memory = np.concatenate([self.memory, code_words(self.rng.integers(0, 2, length))])

    def compare(self, settings: Tracker, i, q):
        """i, q: 18 bits, as they are behind the input shift"""
        samples = Stream(i << 14, q << 14)
        words = tracker_hop(settings).settings[1:]
        self.assertEqual(Tracker.from_words(words).to_words(), words)
        expected = step_by_step(i, q, words, self.memory)
        found = tracker(samples, Tracker.from_words(words), self.memory, Gain())
        found = read_records(found.to_sc32())
        for own, wanted in zip(found, expected):
            self.assertEqual([(r["end"], r["flags"], r["kind"], r["sums"].tolist()) for r in own], wanted)
        return found

    def test_random(self):
        lengths = set()
        for _ in range(30):
            count = int(self.rng.integers(1, 900))
            limit = int(self.rng.choice([1 << 17, 1 << 11]))
            found = self.compare(random_tracker(self.rng, self.codes), *self.rng.integers(-limit, limit, (2, count)))
            lengths |= {len(own) for own in found}
        self.assertLessEqual({0, 1, 2, 3, 4}, lengths)

    def test_full_scale(self):
        """Samples and weights at their limits, and in phase"""
        for value in (-(1 << 17), (1 << 17) - 1):
            channel = TrackerChannel(0, TURN // 8, 0, ONE_CHIP // 5, 1023, 64, 64, 0, 0, (Correlator(0, 0, 0), Correlator(-1024, 1, 1)))
            shapes = Shape(-1024, -1024, -1024, -1024, False), Shape(1023, 1023, 1023, 1023, True)
            memory, self.memory = self.memory, code_words(np.zeros(1023, int))
            samples = np.full(700, value)
            for shift, flags in ((0, {FLAG_SATURATED}), (16, {0})):
                found = self.compare(Tracker((channel,), shift, shapes), samples, samples)
                self.assertEqual(set(found[0]["flags"].tolist()), flags)
            self.memory = memory

    def test_ends(self):
        """A record that ends with the packet leaves an empty rest, and one sample is enough for a packet"""
        channel = TrackerChannel(0, 0, 0, ONE_CHIP // 4, 1023, 64, 64, 0, 0, (Correlator(),))
        ones = np.ones(512, np.int64) << 10
        found = self.compare(Tracker((None, channel), 0), ones, ones)
        self.assertEqual([len(own) for own in found], [0, 3, 0, 0])
        self.assertEqual(found[1]["end"].tolist(), [256, 512, 512])
        self.assertEqual(np.abs(found[1]["sums"][-1]).max(), 0)
        self.compare(Tracker((None, channel), 0), ones[:1], ones[:1])

    def test_order(self):
        channel = TrackerChannel(0, 0, 0, ONE_CHIP // 4, 1023, 64, 64, 0, 0, (Correlator(),))
        later = replace(channel, first_chips=70)
        ones = Stream(*np.ones((2, 600), np.int64) << 20)
        records = tracker_records(ones, Tracker((later, channel, channel)), self.memory, Gain())
        self.assertEqual(records["channel"].tolist(), [1, 2, 0, 1, 2, 0, 0, 1, 2][:len(records)])


class Replicas(unittest.TestCase):
    """The shapes against the formulas of the interface documents, with a signal that is made from them"""
    RATE, CHIP_RATE = 61.44e6, 1.023e6

    def wave(self, chips, narrow, wide, pattern=None):
        """The mean over each sample would be another one than at its middle, so there are many samples in a chip"""
        time = (np.arange(int(self.RATE * 1e-3)) + 0.5) * self.CHIP_RATE / self.RATE
        number = time.astype(int)
        first = np.sign(np.sin(2 * np.pi * time))
        second = np.sign(np.sin(12 * np.pi * time))
        special = np.isin(number % 33, L1C_PATTERN.chips)
        value = narrow * first + wide * second
        if pattern:
            value = np.where(special, pattern[0] * first + pattern[1] * second, value)
        return (1 - 2 * chips[number]) * value

    def test_shapes(self):
        chips = np.random.default_rng(3).integers(0, 2, 1023)
        a, b = math.sqrt(10 / 11), math.sqrt(1 / 11)
        waves = {BOC_1_1: (1, 0), CBOC_PLUS: (a, b), CBOC_MINUS: (a, -b), TMBOC: (1, 0, (0, 1)), BOC_6_1: (0, 1)}
        time = 0.5 * self.CHIP_RATE / self.RATE
        for sent, parts in waves.items():
            wave = self.wave(chips, *parts)
            channel = TrackerChannel.tuned(0, 0, self.CHIP_RATE, time, self.RATE, length=1023, base_a=0, base_b=0,
                                           correlators=[Correlator(0, 0, shape) for shape in (NO_SUBCARRIER, *waves)])
            samples = Stream(np.rint(wave * 2 ** 29).astype(np.int64), np.zeros(len(wave), np.int64))
            records, = filter(len, read_records(tracker(samples, Tracker((channel,), 12, pattern=L1C_PATTERN), code_words(chips),
                                                        Gain()).to_sc32()))
            total = records["sums"][:, :, 0].sum(axis=0) / (len(wave) * 2 ** 14 * 800 / 2 ** 12)
            wanted = [np.mean(wave * self.wave(chips, *other)) for other in waves.values()]
            np.testing.assert_allclose(total[1:6], wanted, atol=0.004)
            self.assertLess(abs(total[0]), 0.05)

    def test_offsets(self):
        """A replica that is late by a quarter of a chip fits best to a signal that is late by so much"""
        chips = np.random.default_rng(4).integers(0, 2, 1023)
        wave = np.rint(self.wave(chips, 1, 0) * 2 ** 29).astype(np.int64)
        offsets = (-256, -128, 0, 128, 256)
        channel = TrackerChannel.tuned(0, 0, self.CHIP_RATE, 0.25, self.RATE, length=1023, base_a=0, base_b=0,
                                       correlators=[Correlator(offset, 0, BOC_1_1) for offset in offsets])
        records = tracker_records(Stream(wave, wave * 0), Tracker((channel,)), code_words(chips), Gain())
        self.assertEqual(int(np.argmax(records["sums"][:, :5, 0].sum(axis=0))), offsets.index(128))

    def test_carrier(self):
        """What is left of a carrier is its phase next to that of the settings, also if it changes its frequency"""
        rate, count = 5.12e6, 20000
        for frequency, change in ((1234.5, 0.0), (-2.4e6, 0.0), (-3000.0, 5000.0)):
            time = np.arange(count) / rate
            wave = np.exp(2j * np.pi * (0.3 + frequency * time + change * time * (time - 1 / rate) / 2)) * 2 ** 30
            channel = TrackerChannel.tuned(frequency, 0.2, 0.5e6, 0, rate, length=511, base_a=0, base_b=0, correlators=(Correlator(),),
                                           carrier_rate=change)
            samples = Stream(np.rint(wave.real).astype(np.int64), np.rint(wave.imag).astype(np.int64))
            sums = tracker_records(samples, Tracker((channel,)), code_words(np.zeros(511, int)), Gain())["sums"][:, 0].sum(axis=0)
            self.assertAlmostEqual(math.atan2(sums[1], sums[0]) / 2 / math.pi, 0.1, delta=1e-4)
            nco = Nco(channel.carrier_step, channel.carrier_phase, channel.carrier_growth)
            self.assertEqual(int(nco_phases(nco, 1)[0]), channel.carrier_phase)


class Settings(unittest.TestCase):
    channel = TrackerChannel.tuned(1200.0, 0.25, 1.023e6, 17.5, 5.12e6, length=1023, base_a=3, base_b=19, correlators=(Correlator(-77, 1, 2),))

    def test_layout(self):
        """These numbers are in the document of the block"""
        words = Tracker((None, self.channel), 12, pattern=L1C_PATTERN).to_words()
        self.assertEqual(len(words), 41)  # and the gain word
        self.assertEqual(words[0], 0b10 | 12 << 8 | 33 << 16 | (1 << 0 | 1 << 4 | 1 << 6 | 1 << 29) << 24)
        self.assertEqual(words[2], 800 | 800 << 12 | 800 << 24 | 800 << 36 | 1 << 48)
        self.assertEqual(words[5], 800 | 800 << 12 | 800 << 24 | (2048 - 800) << 36 | 1 << 48)
        self.assertEqual(words[9:17], (0,) * 8)
        self.assertEqual(words[17:25], (round(1200 / 5.12e6 * 2 ** 48), 1 << 46, 0, 35 << 33 | 17 << 48, round(1.023 / 5.12 * 2 ** 34) | 1023 << 34,
                                        1006 | 1023 << 16 | 3 << 32 | 19 << 48, 2048 - 77 | 1 << 12 | 2 << 13, 0))
        self.assertEqual(RECORD.itemsize, 72)

    def test_header(self):
        """Through a header and back"""
        hops = route(tracker_hop(Tracker((self.channel,), 9)), to_software_hop(0))
        header = PacketHeader.from_bytes(PacketHeader(hops=hops).to_bytes())
        found = Tracker.from_words(header.hops[0].settings[1:])
        self.assertEqual(found.sum_shift, 9)
        self.assertEqual(found.channels[1:], (None,) * 3)
        self.assertEqual(replace(found.channels[0], correlators=self.channel.correlators), self.channel)

    def test_refused(self):
        for changes, message in ((dict(code_step=ONE_CHIP), "step of the code"), (dict(length=1025), "last word"),
                                 (dict(first_chips=0), "first record"), (dict(record_chips=63), "chips of a record"),
                                 (dict(code_phase=1023 * ONE_CHIP), "first chip"), (dict(base_a=1 << 16), "base_a"),
                                 (dict(correlators=(Correlator(),) * 9), "correlators"), (dict(correlators=(Correlator(1024),)), "late"),
                                 (dict(code_step=ONE_CHIP // 2000), "samples")):
            with self.subTest(changes), self.assertRaisesRegex(ValueError, message):
                Tracker((replace(self.channel, **changes),)).to_words()
        for tracker_, message in ((Tracker(()), "satellites"), (Tracker((None,) * 4 + (self.channel,)), "satellites"),
                                  (Tracker((self.channel,), 17), "sum_shift"), (Tracker((self.channel,), pattern=Pattern(2, (2,))), "pattern"),
                                  (Tracker((self.channel,), pattern=Pattern(34)), "pattern"), (Tracker((self.channel,), pattern=Pattern(2)), "multiple"),
                                  (Tracker((self.channel,), shapes=STANDARD_SHAPES * 2), "shapes")):
            with self.subTest(message), self.assertRaisesRegex(ValueError, message):
                tracker_.to_words()

    def test_shift(self):
        for samples in (1, 16, 17, 5120, 51200, 153600, 1 << 20):
            shift = Tracker.shift_for(samples)
            self.assertLessEqual(samples * 2 ** 27, 2 ** (31 + shift))
            self.assertTrue(shift == 0 or samples * 2 ** 27 > 2 ** (30 + shift))

    def test_records(self):
        good = np.zeros(3, RECORD)
        good["kind"], good["channel"] = (KIND_RECORD, KIND_REST, KIND_REST), (1, 1, 0)
        self.assertEqual([len(own) for own in read_records(good.tobytes())], [1, 2, 0, 0])
        for bad in (b"", good.tobytes()[:-8], good[:1].tobytes(), good[::-1].tobytes()):
            with self.assertRaises(ValueError):
                read_records(bad)
        good["channel"][2] = 4
        with self.assertRaisesRegex(ValueError, "does not exist"):
            read_records(good.tobytes())

    def test_code_words(self):
        self.assertEqual(code_words([1, 0, 1] + [0] * 60 + [1, 1]).tolist(), [5 | 1 << 63, 1])
        with self.assertRaises(ValueError):
            code_words([1, -1])


if __name__ == "__main__":
    unittest.main()
