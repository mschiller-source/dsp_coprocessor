# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""pkt_resampler against model_1_0, bit for bit, and against exact tones"""
from dataclasses import replace
from fractions import Fraction

import numpy as np
from cocotb.triggers import ClockCycles, FallingEdge
from cocotb.utils import get_sim_time
from vcst.utils import set_top_level

from dsp_coproc_python.blocks_1_0 import ONE_SAMPLE, Nco, Resampler, resampler_hop
from dsp_coproc_python.coco_block_bench_1_0 import (ERROR, SATURATED, BlockBench, StreamPacket, header_with,
                                                    random_bad_gain, random_gain, random_samples)
from dsp_coproc_python.coco_helpers_1_0 import CLOCK_NS, output_file_path, parameterize_test
from dsp_coproc_python.coco_timing_1_0 import Timing, bit
from dsp_coproc_python.down_converter_1_0 import DownConverter
from dsp_coproc_python.model_1_0 import Stream, resample
from dsp_coproc_python.packet_1_0 import Gain, Hop, PacketHeader
from dsp_coproc_python.resampler_coefficients_1_0 import FARROW, HALF_BAND, largest_error
from dsp_coproc_python.spectrum_1_0 import spectrum
from dsp_coproc_python.tb_pkt_resampler_1_0 import BLOCK_ID

set_top_level("pkt_resampler_cocotb_1_0", "entity", "dsp_coproc")

INPUT_RATE, OUTPUT_RATE = 30_720_000, 20_460_000
LARGEST = (1 << 64) - 1


class Bench(BlockBench):
    def __init__(self, dut):
        super().__init__(dut, ("s1_axis",), ("m1_axis",))

    def packet(self, resampler, samples, gain=Gain(), flags=0) -> tuple:
        """(the packet to send, what comes out)"""
        header = header_with(self.rng, BLOCK_ID, resampler_hop(resampler, gain).settings)
        packet = StreamPacket(header, samples, flags)
        if not len(samples):
            return packet, StreamPacket(header, samples, flags | ERROR)
        result = resample(samples, resampler, gain)
        flags |= (SATURATED if result.saturated else 0) | (ERROR if resampler.is_short(len(samples)) else 0)
        if not len(result):
            wanted = StreamPacket.failed(header)
            wanted.flags |= flags
            return packet, wanted
        return packet, StreamPacket(header, result, flags)

    async def run(self, resampler, samples, gain=Gain(), name="") -> Stream:
        """Through the block, compared with the model. Returns the results."""
        packet, wanted = self.packet(resampler, samples, gain)
        self.send(packet)
        await self.expect(wanted, name=name)
        return wanted.samples

    def random_resampler(self) -> Resampler:
        rng = self.rng
        step = rng.choice((
            ONE_SAMPLE, ONE_SAMPLE + 1, Resampler.between(INPUT_RATE, OUTPUT_RATE).step, 2 * ONE_SAMPLE - 1, 2 * ONE_SAMPLE,
            ONE_SAMPLE // 2, ONE_SAMPLE // 2 + 1, round(ONE_SAMPLE * (1 - 7e-7)), ONE_SAMPLE - 1,
            *(rng.randrange(ONE_SAMPLE // 2, ONE_SAMPLE) for _ in range(4)),
            rng.randrange(ONE_SAMPLE, 2 * ONE_SAMPLE), rng.randrange(ONE_SAMPLE, 2 * ONE_SAMPLE),
            rng.randrange(ONE_SAMPLE, 20 * ONE_SAMPLE), rng.randrange(ONE_SAMPLE, LARGEST), LARGEST))
        start = rng.choice((0, 0, 1, ONE_SAMPLE - 1, ONE_SAMPLE, rng.randrange(ONE_SAMPLE), rng.randrange(step),
                            rng.randrange(20 * ONE_SAMPLE), LARGEST))
        return Resampler(step, start)

    def random_count(self, resampler) -> int:
        """Often close to where the number of results changes, or to where there is none"""
        rng = self.rng
        number = rng.choice((0, 0, 1, 2, rng.randint(3, 100)))
        enough = resampler.samples(number + 1)  # with one less this result is not there
        return rng.choice((min(enough, 900), min(enough, 900), min(enough, 900) - 1, rng.randint(1, 300)))

    def with_results(self, number) -> tuple:
        """(a random resampler, a number of samples that gives exactly this many results with it)"""
        while True:
            resampler = self.random_resampler()
            count = resampler.samples(number) if number else resampler.samples(1) - 1
            if count <= 900 and resampler.count(count) == number:
                return resampler, count


async def random_packets(dut, source_pause, sink_pause):
    """Good packets, and all that can be wrong with them"""
    bench = await Bench(dut).start(source_pause, sink_pause)
    rng = bench.rng
    results, limited = [], {False: 0, True: 0}  # packets with the number of results given, that are long enough and too short
    # Anywhere among the others, so that none of them depends on luck: (results that there are, how many of them the settings want)
    forced = dict(zip(rng.sample(range(120), 6), ((0, 0), (1, 0), (2, 0), (50, 0), (20, 20), (20, 21))))
    for round_number in range(12):
        expected = []
        for number in range(10 * round_number, 10 * round_number + 10):
            kind = rng.choice(["good"] * 10 + ["step", "results", "bad gain", "few settings", "many settings", "no settings", "empty"])
            resampler, gain = bench.random_resampler(), random_gain(rng)
            count = 0 if kind == "empty" else bench.random_count(resampler)
            if number in forced:
                there, wanted_results = forced[number]
                kind, (resampler, count) = "good", bench.with_results(there)
                resampler = replace(resampler, results=wanted_results)
            elif rng.random() < 0.4:  # exactly this many results: often as many as there are, or one more or less
                there = resampler.count(count)
                resampler = replace(resampler, results=max(1, rng.choice((there - 1, there, there + 1, rng.randint(1, 300), (1 << 32) - 1))))
            samples = random_samples(rng, count)
            packet, wanted = bench.packet(resampler, samples, gain, sum(flag for flag in (SATURATED, ERROR) if rng.random() < 0.1))
            if kind not in ("good", "empty"):
                words = list(resampler_hop(resampler, gain).settings)
                settings = {"step": [words[0], rng.choice((0, 1, ONE_SAMPLE // 2 - 1, rng.randrange(ONE_SAMPLE // 2))), *words[2:]],
                            "results": [*words[:3], 1 << rng.randrange(32, 64) | rng.randrange(1 << 32)],
                            "bad gain": list(resampler_hop(resampler, random_bad_gain(rng)).settings),
                            "few settings": words[:3], "many settings": words + [0], "no settings": None}[kind]
                packet = StreamPacket(header_with(rng, BLOCK_ID, settings), packet.samples, packet.flags)
                wanted = StreamPacket.failed(packet.header)
            else:
                results.append(resampler.count(len(samples)))
                if resampler.results:
                    limited[resampler.is_short(len(samples))] += 1
            bench.send(packet)
            expected.append((f"round {round_number}, {kind}, {len(samples)} samples, {resampler}, {gain}", wanted))
        for name, wanted in expected:
            await bench.expect(wanted, name=name)
    await bench.nothing_more()
    assert {0, 1, 2} <= set(results) and max(results) > 20, sorted(set(results))
    assert all(limited.values()), limited  # mostly about 10 and 21


async def full_rate(dut):
    """One sample per clock, and one clock more for a second result with the same sample. And an output that stops for long."""
    bench = await Bench(dut).start()
    rng = bench.rng
    for step in (ONE_SAMPLE // 2, ONE_SAMPLE * 3 // 4, ONE_SAMPLE * 99 // 100, ONE_SAMPLE - (1 << 40), ONE_SAMPLE - 1,
                 ONE_SAMPLE, ONE_SAMPLE + (1 << 40), Resampler.between(INPUT_RATE, OUTPUT_RATE).step, 2 * ONE_SAMPLE,
                 Resampler.between(16, 1).step, LARGEST):
        count = 1500
        packet, wanted = bench.packet(Resampler(step, rng.randrange(ONE_SAMPLE)), random_samples(rng, count))
        assert abs(len(wanted.samples) - (count - Resampler.OVERLAP) * ONE_SAMPLE / step) <= 1
        bench.send(packet)
        times = []
        while len(times) < count:
            await FallingEdge(dut.i_clk)
            if dut.s1_axis_tvalid.value == 1 and dut.s1_axis_tready.value == 1 and not int(dut.s1_axis_tuser.value) & 1:
                times.append(get_sim_time("ns"))
        # The shell takes the first sample while it still checks the settings
        clocks, more = round((times[-1] - times[1]) / CLOCK_NS), max(0, len(wanted.samples) - (count - Resampler.OVERLAP))
        dut._log.info(f"step {step / ONE_SAMPLE:.12g}: {count - 2} samples in {clocks} clocks, {more} results more than samples")
        # The last samples may already be in the shell and in the FIFO of the core when the second results before them are not yet out
        assert count - 2 + max(0, more - 48) <= clocks <= count - 2 + more, "the input had to wait"
        await bench.expect(wanted, name=f"step {step / ONE_SAMPLE}")
    for top in range(55, 64):  # one of these bits has to be 1, whichever it is
        assert len(await bench.run(Resampler(1 << top), random_samples(rng, 200))) > 1
    await bench.expect_with_stops(*bench.packet(Resampler(ONE_SAMPLE), random_samples(rng, 500)))
    await bench.expect_with_stops(*bench.packet(Resampler.between(INPUT_RATE, OUTPUT_RATE), random_samples(rng, 500)))


async def split_signal(dut):
    """A signal in packets that overlap gives the same results as in one long packet, each of them once"""
    bench = await Bench(dut).start(0.1, 0.1)
    rng = bench.rng
    for resampler in (Resampler(ONE_SAMPLE * 2 // 3), Resampler(round(ONE_SAMPLE * (1 - 1e-3)), 5),
                      Resampler.between(INPUT_RATE, OUTPUT_RATE), Resampler(ONE_SAMPLE, 1),
                      Resampler(rng.randrange(ONE_SAMPLE, 8 * ONE_SAMPLE)), Resampler.between(Fraction(73, 10), 1, start=Fraction(52, 10))):
        signal = random_samples(rng, 1500)
        whole = await bench.run(resampler, signal, name="the whole signal")
        parts, first = [], 0
        while first + resampler.OVERLAP < len(signal):
            new = rng.randint(1, 400)
            part = Stream(signal.i[first:first + new + resampler.OVERLAP], signal.q[first:first + new + resampler.OVERLAP])
            following = resampler.after(first)
            packet, wanted = bench.packet(following, part)
            assert resampler.after(first + 7) == following.after(7)
            bench.send(packet)
            await bench.expect(wanted, name=f"from sample {first}")
            if following.count(len(part)):
                parts.append(wanted.samples)
            first += new
        assert np.array_equal(np.concatenate([part.i for part in parts]), whole.i)
        assert np.array_equal(np.concatenate([part.q for part in parts]), whole.q)


async def equal_packets(dut):
    """A signal in packets that all give the same number of results, also with a new step for each. The rest of a packet is dropped."""
    bench = await Bench(dut).start(0.1, 0.1)
    rng = bench.rng
    for step in (ONE_SAMPLE // 2, round(ONE_SAMPLE * (1 - 1e-3)), round(ONE_SAMPLE * (1 + 1e-3)), Resampler.between(INPUT_RATE, OUTPUT_RATE).step,
                 rng.randrange(ONE_SAMPLE, 5 * ONE_SAMPLE)):
        resampler, signal = Resampler(step, rng.randrange(3 * ONE_SAMPLE)), random_samples(rng, 1200)
        whole = resample(signal, resampler, Gain())
        for results, multiple in ((1, 1), (64, 1), (100, 16), (rng.randint(2, 200), rng.randint(1, 200))):
            for number in range(0, len(whole) - results + 1, max(results, len(whole) // 5)):
                first, samples, following = resampler.part(number, results, multiple)
                assert first % multiple == 0 and not following.is_short(samples) and following.is_short(samples - 1)
                end = min(len(signal), first + samples + rng.choice((0, 0, 1, 100)))
                part = await bench.run(following, Stream(signal.i[first:end], signal.q[first:end]), name=f"{results} from {number}")
                assert np.array_equal(part.i, whole.i[number:number + results]) and np.array_equal(part.q, whole.q[number:number + results])

    # A clock that drifts: each packet has its own step, and goes on exactly where the one before it ended
    count, frequency = 4000, 0.21
    tone = 0.7 * np.exp(2j * np.pi * frequency * np.arange(count))
    signal = Stream(*(np.rint(part * (1 << 31)).astype(np.int64) for part in (tone.real, tone.imag)))
    position, results = 0, 256
    while True:
        first = position // ONE_SAMPLE // 32 * 32  # 256 bytes in memory
        settings = Resampler(round(ONE_SAMPLE * (1 + rng.uniform(-1e-3, 1e-3))), position - first * ONE_SAMPLE, results)
        end = first + settings.samples(results)
        if end > count:
            break
        part = await bench.run(settings, Stream(signal.i[first:end], signal.q[first:end]), name=f"from {position / ONE_SAMPLE}")
        assert len(part) == results
        times = first + settings.input_time(np.arange(results))
        assert np.abs((part.i + 1j * part.q) / (1 << 31) - 0.7 * np.exp(2j * np.pi * frequency * times)).max() < 1e-4
        position += results * settings.step
    assert first > count - 2 * results


async def tones(dut):
    """The results are the values of the signal at their positions: tones at all frequencies, as large as the error allows"""
    bench = await Bench(dut).start()
    count, amplitude = 1500, 0.7
    frequencies = np.array([0, 0.05, 0.11, 0.17, 0.22, 0.26, 0.3, 0.32, 1 / 3, 0.35, 0.37, 0.385, 0.4, 0.41, 0.42])
    signs = np.where(np.arange(len(frequencies)) % 2, -1, 1)
    for resampler in (Resampler.between(4, 5), Resampler.between(INPUT_RATE, OUTPUT_RATE)):  # the plot has the last one
        position = resampler.input_time(np.arange(resampler.count(count)))
        errors = []
        for frequency in frequencies * signs:
            tone = amplitude * np.exp(2j * np.pi * (frequency * np.arange(count) + 0.1))
            samples = Stream(*(np.rint(part * (1 << 31)).astype(np.int64) for part in (tone.real, tone.imag)))
            result = await bench.run(resampler, samples, name=f"frequency {frequency}")
            result = (result.i + 1j * result.q) / (1 << 31)
            exact = amplitude * np.exp(2j * np.pi * (frequency * position + 0.1))
            errors.append(np.abs(result - exact).max() / amplitude)
        errors = 20 * np.log10(errors)
        for frequency, error in zip(frequencies, errors):
            dut._log.info(f"step {resampler.step / ONE_SAMPLE:.3f}, {frequency:.3f} of the input rate: error {error:.1f} dB")
            # Those of the largest position, and a little for the rounding of the samples and of the positions
            assert error < 20 * np.log10(largest_error([frequency])[0] + 10 ** (-100 / 20)) + 0.1
        assert errors[frequencies <= 1 / 3].max() < -84.5 and errors[frequencies <= 0.4].max() < -76.5
    grid = np.linspace(0, 0.45, 361)
    expected = 20 * np.log10(largest_error(grid))

    # A signal with several tones, for the plot: before and after
    count, offset = 6000, 0.013
    together = (0.29, 0.25), (-0.21, 0.25), (0.06, 0.25), (-0.3, 0.0025)
    signal = sum(level * np.exp(2j * np.pi * (frequency * np.arange(count) + offset * k))
                 for k, (frequency, level) in enumerate(together))
    samples = Stream(*(np.rint(part * (1 << 31)).astype(np.int64) for part in (signal.real, signal.imag)))
    result = await bench.run(resampler, samples, name="several tones")
    np.savez_compressed(output_file_path("resampler.npz"), frequencies=frequencies, errors=errors, grid=grid, expected=expected,
                        given=signal, output=(result.i + 1j * result.q) / (1 << 31), input_rate=INPUT_RATE, output_rate=OUTPUT_RATE,
                        tones=[frequency for frequency, _ in together],
                        first=resampler.input_time(0), step=resampler.step / ONE_SAMPLE)


def doubled_weights(half) -> list:
    """What the 36 samples around a result weigh in the 8 samples of twice the rate that the Farrow filter takes"""
    rows = []
    for k in range(8):
        row, doubled = np.zeros(Resampler.OVERLAP + 1), 2 * Resampler.BEFORE + half - 3 + k
        if doubled % 2 == 0:
            row[doubled // 2] = 1
        else:
            for pair, coefficient in enumerate(HALF_BAND):
                row[doubled // 2 - pair] += coefficient / (1 << 17)
                row[doubled // 2 + 1 + pair] += coefficient / (1 << 17)
        rows.append(row)
    return rows


def largest_samples(weights) -> tuple:
    """The samples with the largest sum, and those with the smallest one"""
    ends = (1 << 31) - 256, -1 << 31  # of the 24 bits that the filters use
    largest, smallest = (np.where(weights > 0, *order).astype(np.int64) for order in (ends, ends[::-1]))
    return Stream(largest, smallest), Stream(smallest, largest)


async def largest_signals(dut):
    """The signal for which the filters give the largest result there is. It does not overflow inside, and the output saturates."""
    bench = await Bench(dut).start()
    one = 1 << 17
    pairs = len(HALF_BAND)
    for position in (0.25, 0.75, 0.0, 0.5, bench.rng.random()):
        # The weights of the 36 samples around a result in the middle of the packet, from the coefficients
        half, nu = int(position >= 0.5), 2 * (2 * position % 1) - 1
        weights = np.zeros(Resampler.OVERLAP + 1)
        for k, row_doubled in enumerate(doubled_weights(half)):
            weights += row_doubled * sum(nu ** power * row[min(k, 7 - k)] / one * (-1 if power % 2 and k > 3 else 1)
                                         for power, row in enumerate(FARROW))
        for sign, samples in zip((1, -1), largest_samples(weights)):
            resampler = Resampler(ONE_SAMPLE, round(position * ONE_SAMPLE))
            result = await bench.run(resampler, samples, Gain(out_shift=2), name=f"largest signal at {position}")
            assert len(result) == 1 and not result.saturated
            assert abs(result.i[0] / (1 << 29) - sign * np.abs(weights).sum()) < 1e-4
            packet, wanted = bench.packet(resampler, samples)
            assert wanted.flags == SATURATED or np.abs(weights).sum() < 1.01
            bench.send(packet)
            await bench.expect(wanted, name="saturated")
        bench.dut._log.info(f"position {position:.3f}: a result can be {np.abs(weights).sum():.3f} times as large as the samples")
    assert pairs + 1 == Resampler.BEFORE


async def largest_sums_inside(dut):
    """The signals with the largest values between the DSPs of the Farrow filter: the sums on the way to a result, and the pairs"""
    bench = await Bench(dut).start()
    for half in (0, 1):
        doubled = doubled_weights(half)
        powers = [sum(row[k] / (1 << 17) * (doubled[k] + (-1) ** power * doubled[7 - k]) for k in range(4))
                  for power, row in enumerate(FARROW)]
        cases = [(0.3, doubled[k] + sign * doubled[7 - k]) for k in range(4) for sign in (1, -1)]
        for lowest in range(1, len(FARROW)):
            sums = [(nu, sum(powers[power] * nu ** (power - lowest) for power in range(lowest, len(FARROW))))
                    for nu in np.linspace(-1, 0.999, 41)]
            cases.append(max(sums, key=lambda case: np.abs(case[1]).sum()))
        for nu, weights in cases:
            resampler = Resampler(ONE_SAMPLE, round((half + (nu + 1) / 2) / 2 * ONE_SAMPLE))
            for samples in largest_samples(weights):
                await bench.run(resampler, samples, Gain(out_shift=2), name=f"half {half}, nu {nu}")


async def sums_in_the_middle(dut):
    """Sums that end exactly in the middle between two numbers: both filters round them up. Random samples hardly ever give one."""
    bench = await Bench(dut).start()
    rng = bench.rng
    # Multiples of 2**24 give one in half of the sums of the half-band filter. Samples that are only 0 or -2**31 give one in 1 of 2048
    # sums for each power of nu in the Farrow filter, where nu is -1: at a sample, and halfway between two.
    for unit, count in ((1 << 24, 300), *[(1 << 31, 1500)] * 3):
        samples = Stream(*(np.array([rng.randrange(-1 << 31, 1 << 31) // unit * unit for _ in range(count)], dtype=np.int64) for _ in range(2)))
        for start in (0, ONE_SAMPLE // 2):
            await bench.run(Resampler(ONE_SAMPLE, start), samples, Gain(out_shift=2), name=f"multiples of {unit}, start {start / ONE_SAMPLE}")


async def results_at_samples(dut):
    """Results exactly at a sample, and 2**-56 before one: the last bit of the step and of the start decides which samples they need.
    The settings are the last words of the header, so the core gets them as late as it ever does."""
    bench = await Bench(dut).start()
    rng = bench.rng
    corners = [Resampler(step, start, results)
               for step in (ONE_SAMPLE // 2, ONE_SAMPLE // 2 + 1, ONE_SAMPLE * 3 // 4, ONE_SAMPLE - 1, ONE_SAMPLE, ONE_SAMPLE + 1,
                            2 * ONE_SAMPLE - 1, 2 * ONE_SAMPLE, LARGEST)
               for start in (0, 1, ONE_SAMPLE - 1, ONE_SAMPLE, LARGEST) for results in (0, rng.randint(1, 4))]
    for resampler in rng.sample(corners, len(corners)):  # in any order: nothing may be left of the packet before
        enough = resampler.samples(3)
        packet, wanted = bench.packet(resampler, random_samples(rng, enough))
        packet.header = wanted.header = PacketHeader(hops=[resampler_hop(resampler, block_id=BLOCK_ID)]).to_words()
        bench.send(packet)
        await bench.expect(wanted, name=f"{resampler}")


async def reset_in_a_packet(dut):
    """Nothing of a packet that a reset cut off is left in the next one"""
    bench = await Bench(dut).start(0.2, 0.2)
    rng = bench.rng
    for _ in range(40):
        packet, _ = bench.packet(bench.random_resampler(), random_samples(rng, 300))
        bench.send(packet)
        await ClockCycles(dut.i_clk, rng.randint(1, 450))
        dut.i_reset.value = 1
        await ClockCycles(dut.i_clk, rng.randint(1, 3))
        dut.i_reset.value = 0
        await ClockCycles(dut.i_clk, 2)
        for model in (*bench.sources, *bench.sinks):
            model.clear()
        resampler = bench.random_resampler()
        await bench.run(resampler, random_samples(rng, bench.random_count(resampler)), name=f"after a reset, {resampler}")
    await bench.nothing_more()


async def settings(dut):
    """What software gives, and what it cannot ask for"""
    exact = Resampler.between(INPUT_RATE, OUTPUT_RATE)
    assert abs(Fraction(exact.step, ONE_SAMPLE) - Fraction(512, 341)) <= Fraction(1, 2 * ONE_SAMPLE)
    for divisor in range(1, 100):
        for rate in (125e6 / divisor, np.nextafter(125e6 / divisor, 1e9)):
            assert 0 <= Resampler.between(Fraction(125_000_000, divisor), rate).step - ONE_SAMPLE < ONE_SAMPLE >> 50
    assert exact.count(35) == 0 and exact.count(36) == 1 and exact.input_time(0) == 17
    for wrong in (Resampler(ONE_SAMPLE // 2 - 1), Resampler(LARGEST + 1), Resampler(ONE_SAMPLE, -1), Resampler(ONE_SAMPLE, LARGEST + 1),
                  Resampler(ONE_SAMPLE, 0, -1), Resampler(ONE_SAMPLE, 0, 1 << 32)):
        try:
            resampler_hop(wrong)
        except ValueError:
            continue
        raise AssertionError(f"{wrong} was accepted")


async def rates_from_numpy(dut):
    """Integers of numpy give the same settings as those of Python, and do not overflow"""
    for number in (np.int32, np.int64, np.float64):
        assert Resampler.between(number(35_600_000), number(9_900_000)) == Resampler.between(35_600_000, 9_900_000)
        assert Resampler.between(2, 1, start=number(200)) == Resampler(2 * ONE_SAMPLE, 200 * ONE_SAMPLE)
        assert Nco.tuned(number(17_300_000), number(125_000_000)) == Nco.tuned(17_300_000, 125_000_000)
        converter = DownConverter(0, number(122_880_000), 4, output_rate=number(OUTPUT_RATE))
        assert converter.resampler == Resampler.between(INPUT_RATE, OUTPUT_RATE)


async def strong_neighbours(dut):
    """Strong tones outside of the band of a DownConverter leave nothing in it, for every ratio of the resampler"""
    rate = 122.88e6
    for decimation, ratio in ((4, 1), (4, 1.02), (4, 1.05), (4, 1.1), (4, 1.2), (4, 1.3), (4, 512 / 341), (4, 1.8), (1, 1.1), (3, 1.15),
                              (4, 0.9), (2, 0.501), (1, 0.8)):
        output_rate = rate / decimation / ratio
        converter = DownConverter(0, rate, decimation, output_rate=output_rate)
        # The band ends as far below the frequency with half of the amplitude as the stop band starts above it
        level = np.abs(np.fft.rfft(converter.filter_taps, 1 << 16))
        half, stop = (np.argmax(level < limit) / (1 << 16) * rate for limit in (0.5, 10 ** (-97 / 20)))
        edge = 2 * half - stop
        count = converter.overlap + int(600 * ratio) * decimation
        worst = -np.inf
        for frequency in np.linspace(stop, 0.62 * rate / decimation, 12):
            tone = 0.5 * np.exp(2j * np.pi * frequency / rate * np.arange(count))
            result = converter.model(Stream(*(np.rint(part * (1 << 31)).astype(np.int64) for part in (tone.real, tone.imag))))
            levels = spectrum((result.i + 1j * result.q) / (1 << 30), full_scale=True)
            worst = max(worst, np.max(levels[np.abs(np.fft.fftfreq(len(levels))) * output_rate <= edge]))
        dut._log.info(f"decimation {decimation}, ratio {ratio:.3f}: the band is {200 * edge / output_rate:.0f} % of the output rate, "
                      f"tones outside leave {worst:.1f} dB in it")
        assert worst < -80 and edge > 0.3 * min(output_rate, rate / decimation)


async def record_timing(dut):
    """Records docs/pkt_resampler_timing.json"""
    bench = await Bench(dut).start()
    names = {}

    def stream(prefix, name):
        valid, ready = (bit(getattr(dut, f"{prefix}_{signal}")) for signal in ("tvalid", "tready"))
        header = bit(getattr(dut, f"{prefix}_tuser"), 0)
        names[prefix] = 0

        def word():
            if valid() != 1:
                return None
            if header() == 1:
                return "header"
            names[prefix] += ready()
            return f"{name}{names[prefix] - ready()}"
        return {f"{prefix}_tvalid": valid, f"{prefix}_tdata": word, f"{prefix}_tlast": bit(getattr(dut, f"{prefix}_tlast"), when=valid),
                f"{prefix}_tready": ready}
    wave = Timing(dut.i_clk, {**stream("s1_axis", "x"), " ": None, **stream("m1_axis", "y")})
    resampler = Resampler.between(3, 2)
    header = PacketHeader(hops=[Hop(BLOCK_ID, resampler_hop(resampler).settings)]).to_words()
    bench.send(StreamPacket(header, random_samples(bench.rng, 42)))
    await ClockCycles(dut.i_clk, 120)
    wave.finish("pkt_resampler", "pkt_resampler_timing", "3 samples give 2 results: 42 samples give 5", [(3, 10), (17, 45), (61, 104)])


parameterize_test(random_packets, "no_stalls", 0, 0)
parameterize_test(random_packets, "slow_source", 0.5, 0.1)
parameterize_test(random_packets, "slow_sink", 0.1, 0.6)
parameterize_test(full_rate, "every_ratio")
parameterize_test(split_signal, "split_in_packets")
parameterize_test(equal_packets, "same_number")
parameterize_test(tones, "tone_error")
parameterize_test(largest_signals, "largest_results")
parameterize_test(largest_sums_inside, "largest_inside")
parameterize_test(sums_in_the_middle, "middle_values")
parameterize_test(results_at_samples, "exact_positions")
parameterize_test(reset_in_a_packet, "reset")
parameterize_test(settings, "software_settings")
parameterize_test(rates_from_numpy, "numpy_integers")
parameterize_test(strong_neighbours, "filter_in_front")
parameterize_test(record_timing, "timing")
