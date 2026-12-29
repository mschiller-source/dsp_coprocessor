# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""pkt_cfar against model_1_0, bit for bit, and against the exact level and phase"""
import math

import cocotb
import numpy as np
from cocotb.triggers import ClockCycles, FallingEdge
from vcst.utils import set_top_level

from dsp_coproc_python.blocks_1_0 import CFAR_FULL_SCALE_DB, Cfar, cfar_hop
from dsp_coproc_python.coco_block_bench_1_0 import (ERROR, NO_SAMPLE, SATURATED, BlockBench, StreamPacket, header_with,
                                                    random_bad_gain, random_gain)
from dsp_coproc_python.coco_helpers_1_0 import parameterize_test, set_counter
from dsp_coproc_python.coco_timing_1_0 import Timing, bit
from dsp_coproc_python.detections_1_0 import Detections
from dsp_coproc_python.model_1_0 import Stream, cfar, cfar_crossings
from dsp_coproc_python.packet_1_0 import WORD_BYTES, Gain, PacketHeader
from dsp_coproc_python.sgdma_1_0 import ReceivedPacket
from dsp_coproc_python.tb_pkt_cfar_1_0 import BLOCK_ID

set_top_level("pkt_cfar_cocotb_1_0", "entity", "dsp_coproc")

FULL_SCALE = 1 << 31
LSB = 1 << 5  # of the 27 bits that the detector sees, in the 32 bits of the stream


def noise(rng, count, amplitude) -> np.ndarray:
    """Complex noise with this mean power, in units of the stream"""
    values = np.random.default_rng(rng.getrandbits(32)).normal(size=(count, 2)) * amplitude / math.sqrt(2)
    return values[:, 0] + 1j * values[:, 1]


def to_stream(values) -> Stream:
    return Stream(*(np.clip(np.rint(part), -FULL_SCALE, FULL_SCALE - 1).astype(np.int64) for part in (values.real, values.imag)))


class Bench(BlockBench):
    def __init__(self, dut):
        super().__init__(dut, ("s1_axis",), ("m1_axis",))

    def random_cfar(self) -> Cfar:
        rng = self.rng
        before, after = rng.choice(((16, 16), (256, 256), (0, rng.randint(1, 256)), (rng.randint(1, 256), 0),
                                    (rng.randint(0, 256), rng.randint(1, 256)), (rng.randint(1, 9), rng.randint(0, 9))))
        return Cfar(10 ** rng.uniform(0, 1.6), before, after, rng.choice((0, 8, rng.randint(0, 8))),
                    rng.choice((0, 8, rng.randint(0, 8))), rng.choice((None, None, 1, rng.randint(1, before + after))),
                    smallest=rng.choice((-math.inf, -math.inf, rng.uniform(-160, 0))),
                    distance=rng.choice((0, 0, 1, 2, rng.randint(0, 40), 0xFFFF)), chain=rng.random() < 0.5,
                    longest=rng.choice((0, 0, 1, rng.randint(1, 40), 0xFFFF)))

    def random_signal(self, count) -> Stream:
        """Noise of any level with targets of any width in it, some at the ends"""
        rng = self.rng
        level = 2 ** rng.uniform(4, 30)
        values = noise(rng, count, level)
        for _ in range(rng.choice((0, 1, 3, count // 30))):
            at, width = rng.choice((0, count - 1, rng.randrange(count))), rng.choice((1, 1, 2, 5, 60))
            pulse = np.hanning(width + 2)[1:-1] * level * 10 ** rng.uniform(0.3, 2) * np.exp(2j * np.pi * rng.random())
            values[at:at + width] += pulse[:len(values[at:at + width])]
        if rng.random() < 0.15:
            at = rng.randrange(count)
            values[at:at + rng.choice((1, 5, 300))] = rng.choice((0, 0, FULL_SCALE * (-1 - 1j)))
        return to_stream(values)

    def result(self, header, samples, settings, gain=Gain(), flags=0) -> StreamPacket:
        result = cfar(samples, settings, gain)
        return StreamPacket(header, result, flags | (SATURATED if result.saturated else 0), detections=True)

    def send_one(self, samples, settings, gain=Gain(), flags=0) -> StreamPacket:
        """Sends a packet, and gives what must come out"""
        header = header_with(self.rng, BLOCK_ID, cfar_hop(settings, gain).settings)
        self.send(StreamPacket(header, samples, flags))
        return self.result(header, samples, settings, gain, flags)

    async def reset(self, clocks) -> None:
        """A reset of so many clocks. What the models of the streams still have is thrown away."""
        self.dut.i_reset.value = 1
        await ClockCycles(self.dut.i_clk, clocks)
        self.dut.i_reset.value = 0
        await ClockCycles(self.dut.i_clk, 2)
        for model in (*self.sources, *self.sinks):
            model.clear()

    async def detections(self) -> Detections:
        """What software makes of the next packet"""
        frame = await self.sinks[0].recv()
        data = b"".join(int(word).to_bytes(WORD_BYTES, "little") for word in frame.tdata)
        return Detections.from_packet(ReceivedPacket(data, saturated=False, error=False), BLOCK_ID)


def bad_settings() -> list:
    """Settings words that the block must refuse. Cfar itself refuses to make them."""
    def cells(before, after, guard_before=0, guard_after=0, fewest=1):
        return before | after << 16 | guard_before << 32 | guard_after << 40 | fewest << 48
    good = Gain().to_word(), cells(16, 16, 2, 2, 16), 2000, 2
    wrong_cells = [cells(257, 1), cells(16, 257), cells(16, 16, 9), cells(16, 16, 0, 9), cells(0, 0), cells(0, 0, 0, 0, 0),
                   cells(16, 16, 2, 2, 0), cells(16, 16, 2, 2, 33), cells(256, 256, 2, 2, 513)]
    # Bits above the values that are possible, and those that have no meaning yet
    wrong_cells += [good[1] | 1 << bit for bit in (*range(9, 16), *range(25, 32), *range(36, 40), *range(44, 48), *range(58, 64))]
    return ([(good[0], word, *good[2:]) for word in wrong_cells] + [(*good[:2], good[2] | 1 << bit, good[3]) for bit in range(32, 64)]
            + [(*good[:3], good[3] | 1 << bit) for bit in range(33, 64)])


async def compare_packets(dut, source_pause, sink_pause):
    """Good packets, and all that can be wrong with them"""
    bench = await Bench(dut).start(source_pause, sink_pause)
    rng = bench.rng
    expected = []
    for number in range(70):
        kind = rng.choice(["good"] * 9 + ["settings", "bad gain", "no settings", "empty"])
        settings = bench.random_cfar()
        gain = random_gain(rng)  # only its in_shift has an effect
        count = 0 if kind == "empty" else rng.choice((1, 2, rng.randint(1, 60), rng.randint(1, 700)))
        samples = Stream(np.zeros(0, np.int64), np.zeros(0, np.int64)) if kind == "empty" else bench.random_signal(count)
        flags = sum(flag for flag in (SATURATED, ERROR) if rng.random() < 0.1)
        if kind == "good":
            wanted = bench.send_one(samples, settings, gain, flags)
        else:
            words = {"settings": lambda: rng.choice(bad_settings()), "bad gain": lambda: (random_bad_gain(rng).to_word(), *settings.to_words()),
                     "no settings": lambda: None, "empty": lambda: cfar_hop(settings).settings}[kind]()
            header = header_with(rng, BLOCK_ID, words)
            bench.send(StreamPacket(header, samples, flags))
            wanted = StreamPacket(header, samples, flags | ERROR) if kind == "empty" else StreamPacket.failed(header, detections=True)
        expected.append((f"packet {number}, {kind}, {count} samples, {settings}, {gain}", wanted))
    for name, wanted in expected:
        await bench.expect(wanted, name=name)
    await bench.nothing_more()


async def refused_settings(dut):
    """Every way in which the settings can be wrong"""
    bench = await Bench(dut).start()
    for words in bad_settings():
        header = header_with(bench.rng, BLOCK_ID, words)
        bench.send(StreamPacket(header, bench.random_signal(3)))
        await bench.expect(StreamPacket.failed(header, detections=True), name=" ".join(f"{word:#x}" for word in words))


async def window_sizes(dut):
    """The smallest and largest windows and guards, in packets shorter and longer than them"""
    bench = await Bench(dut).start()
    rng = bench.rng
    expected = []
    for before, after in ((0, 1), (1, 0), (1, 1), (2, 0), (0, 2), (255, 256), (256, 255), (256, 256), (0, 256), (256, 0)):
        for guards in ((0, 0), (1, 0), (0, 1), (8, 8), (8, 0), (7, 8)):
            count = rng.choice((1, before + guards[0], before + guards[0] + 1, after + guards[1] + 1,
                                before + after + sum(guards), before + after + sum(guards) + 1, 600)) or 1
            settings = Cfar(rng.choice((1, 1.5, 4)), before, after, *guards, rng.choice((None, 1, before + after)))
            expected.append((f"{count} samples, {settings}", bench.send_one(bench.random_signal(count), settings)))
    for name, wanted in expected:
        await bench.expect(wanted, name=name)


async def largest_values(dut):
    """Full scale in every sample: the largest sums there can be. Also where all 512 cells have to be there, and with the largest threshold."""
    bench = await Bench(dut).start()
    values = np.full(1200, FULL_SCALE * (-1 - 1j))
    values[600] = 0
    for alpha, cells in ((1, 256), (1, 1), (1.01, 256), (10 ** (0xFFFF / 2560), 256)):
        for settings in (Cfar(alpha, cells, cells, 0, 0), Cfar(alpha, cells, cells, 8, 8), Cfar(alpha, cells, cells, 8, 8, 2 * cells)):
            await bench.expect(bench.send_one(to_stream(values), settings), name=str(settings))
    # Full scale and zero in turn: the largest steps of the sum, as both windows get or lose such a cell at the same time. A sample like
    # this is 40844/256 dB above zeros, the most there can be.
    values = np.tile((0, FULL_SCALE * (-1 - 1j)), 20)
    for threshold, crossings in ((40843, 20), (40844, 0)):
        wanted = bench.send_one(to_stream(values), Cfar(10 ** (threshold / 2560), 1, 1, 0, 0, distance=0))
        assert len(wanted.samples) == 2 * crossings + 2
        await bench.expect(wanted, name=f"full scale and zero in turn, threshold {threshold}/256 dB")


async def every_sample_a_detection(dut):
    """Two words for each sample, and an output that stops for long: the block must wait, and lose nothing"""
    bench = await Bench(dut).start(0.0, 0.0)
    settings = Cfar(1.0, 0, 256, 0, 8, fewest_cells=1, distance=0)
    # Each sample is larger than all after it
    values = FULL_SCALE * 0.9 * np.exp(-np.arange(1500) / 100 + 1j * np.arange(1500))
    wanted = bench.send_one(to_stream(values), settings)
    assert len(wanted.samples) > 2 * 1200
    bench.sinks[0].clear_pause_generator()  # else it sets pause in each clock
    for _ in range(12):
        bench.sinks[0].pause = True
        await ClockCycles(dut.i_clk, bench.rng.choice((1, 60, 400)))
        bench.sinks[0].pause = False
        await ClockCycles(dut.i_clk, bench.rng.choice((1, 30, 200)))
    await bench.expect(wanted)
    # An output that stops from the start on, behind headers of any length, with detections from the first samples on.
    # An assertion in cfar_core watches its FIFO, which gets up to 57 of 64 words here.
    settings = Cfar(1.0, 1, 0, 0, 0, fewest_cells=1, distance=0)
    for count in range(70, 140):
        bench.sinks[0].pause = True
        wanted = bench.send_one(to_stream(1000 * LSB * 1.05 ** np.arange(count)), settings)
        assert len(wanted.samples) == 2 * count
        await ClockCycles(dut.i_clk, 400)
        bench.sinks[0].pause = False
        await bench.expect(wanted)
    # And the next packet is not affected
    await bench.expect(bench.send_one(bench.random_signal(300), Cfar(4.0)))


async def full_rate(dut):
    """One sample in every clock as long as there are few detections"""
    bench = await Bench(dut).start()
    wanted = bench.send_one(to_stream(noise(bench.rng, 6000, 1e6)), Cfar(Cfar.alpha_for(6e-3, 32), distance=0))
    clocks = waiting = 0
    while True:
        await FallingEdge(dut.i_clk)
        if dut.s1_axis_tvalid.value == 1 and dut.s1_axis_tuser.value != NO_SAMPLE:
            clocks += 1
            waiting += dut.s1_axis_tready.value == 0
            if dut.s1_axis_tlast.value == 1 and dut.s1_axis_tready.value == 1:
                break
    assert clocks - waiting == 6000 and waiting < 20, waiting
    await bench.expect(wanted)
    assert len(wanted.samples) > 12


async def level_and_phase(dut):
    """Single samples of known level and phase in a known surrounding, against the exact values in dB and degrees"""
    bench = await Bench(dut).start()
    rng = bench.rng
    spacing, cells = 9, 3
    samples, sizes = [], []
    for number in range(700):
        size = 2 ** rng.uniform(7, 25.9)  # of the 27 bits
        angle = rng.choice((number % 16 / 16, rng.random(), number % 4 / 4 + rng.uniform(-1e-7, 1e-7)))
        around = size / 2 ** rng.uniform(2, 4)
        block = [complex(round(around), 0)] * spacing
        block[4] = complex(round(size * math.cos(2 * math.pi * angle)), round(size * math.sin(2 * math.pi * angle)))
        samples += block
        sizes.append(around)
    shift = 1  # the detector then sees half of what is in the stream
    values = np.array(samples)
    header = header_with(rng, BLOCK_ID, cfar_hop(Cfar(2.0, cells, cells, 1, 1), Gain(in_shift=shift)).settings)
    bench.send(StreamPacket(header, Stream(*(part.astype(np.int64) * LSB // 2 * 2 for part in (values.real, values.imag)))))
    found = await bench.detections()
    assert found.samples.tolist() == [spacing * number + 4 for number in range(700)] and found.num_samples == 700 * spacing
    exact = np.rint(values.real / 2) + 1j * np.rint(values.imag / 2)  # to the even number, as the shell does
    peak = exact[4::spacing]
    around = np.abs(exact[1::spacing]) ** 2
    full_scale = 20 * math.log10(1 << 26)
    magnitude_error = found.magnitude - (20 * np.log10(np.abs(peak)) - full_scale + 20 * math.log10(2))
    noise_error = found.noise - (10 * np.log10(around) - full_scale + 20 * math.log10(2))
    phase_error = (found.phase - np.degrees(np.angle(peak)) + 180) % 360 - 180
    dut._log.info(f"largest errors: magnitude {abs(magnitude_error).max():.5f} dB, noise {abs(noise_error).max():.5f} dB, "
                  f"phase {abs(phase_error).max():.6f} degrees")
    assert abs(magnitude_error).max() < 1 / 256 and abs(noise_error).max() < 1 / 256
    assert abs(phase_error).max() < 0.001


async def near_silence(dut):
    """Rounding noise between zeros is no detection, although it is far above the mean. The mean counts as 0 dB."""
    bench = await Bench(dut).start()
    usual = Cfar(Cfar.alpha_for(1e-6, 32))  # 12.4 dB
    lowest = Cfar(1.0, 1, 0, 0, 0)  # 0 dB and a single cell: then one step above zero is a detection, but not zero itself
    for settings, amplitude, count in ((usual, 1, 0), (usual, 3, 0), (usual, 5, 20), (lowest, 1, 20), (lowest, 0, 0)):
        values = np.zeros(2000, np.int64)
        values[50::100] = amplitude * LSB
        samples = Stream(values, np.zeros(2000, np.int64))
        header = header_with(bench.rng, BLOCK_ID, cfar_hop(settings).settings)
        bench.send(StreamPacket(header, samples))
        found = await bench.detections()
        assert len(found) == count and found.num_samples == 2000


async def grouping(dut):
    """Which of several crossings are sent, for a few cases by hand"""
    bench = await Bench(dut).start()
    #        0  1  2  3  4  5  6  7  8  9 10 11 12 13 14 15 16
    peaks = (0, 0, 5, 7, 6, 0, 0, 0, 6, 0, 0, 9, 9, 8, 0, 0, 4)
    cases = {(0, False, 0): [2, 3, 4, 8, 11, 12, 13, 16],
             (1, False, 0): [3, 8, 11, 13, 16],   # 13 is lower than 12, but only 11 is a detection
             (2, False, 0): [3, 8, 11, 16],
             (3, False, 0): [3, 11, 16],          # 8 is lower than 11
             (4, False, 0): [3, 11, 16],
             (5, False, 0): [3, 11],
             (1, True, 0): [3, 8, 11, 16],
             (3, True, 0): [3, 11],
             (4, True, 0): [11],
             (0xFFFF, True, 0): [11],
             (0xFFFF, False, 0): [11],
             (0xFFFF, True, 7): [3, 11],          # 2 to 8, and 11 to 17
             (0xFFFF, True, 5): [3, 11, 13],      # 2 to 6, 8 to 12, and 13 to 17
             (0xFFFF, True, 1): [2, 3, 4, 8, 11, 12, 13, 16]}
    values = np.full(1 + 300 + len(peaks) + 300, 1000 + 0j)
    values[301:301 + len(peaks)] += np.array(peaks) * 1e6
    for (distance, chain, longest), positions in cases.items():
        settings = Cfar(10.0, 128, 128, 0, 0, distance=distance, chain=chain, longest=longest)
        wanted = bench.send_one(to_stream(values * LSB / 8), settings)
        found = await bench.detections()
        assert (found.samples - 301).tolist() == positions, (settings, found.samples - 301)
        assert found.num_samples == len(values)
        assert len(wanted.samples) == 2 * len(positions) + 2
    # The power decides, not the level in the record: one step more in a later one is enough, right behind the first or with a gap
    for second, more in ((21, 0), (21, 1), (23, 0), (23, 1)):
        values = np.full(41, 1000 + 0j)
        values[20], values[second] = 1_000_000, 1_000_000 + more
        bench.send_one(to_stream(values * LSB), Cfar(10.0, 16, 16, 0, 0, distance=5))
        assert (await bench.detections()).samples.tolist() == [second if more else 20], (second, more)


async def long_group(dut):
    """Without a limit a group goes on for as long as the gaps are small enough, with one for as long as it says"""
    bench = await Bench(dut).start()
    values = np.full(150_000, 100.0 + 0j)
    values[1000::60_000] = (5000, 6000, 5500)
    samples = to_stream(values * LSB)
    for longest, positions in ((0, [61_000]), (60_000, [1000, 61_000, 121_000]), (60_001, [61_000, 121_000])):
        bench.send_one(samples, Cfar(100.0, distance=60_000, longest=longest))
        assert (await bench.detections()).samples.tolist() == positions, longest


async def hours_of_samples(dut):
    """Sample numbers and counts have 48 bits. The counters get a value in the middle of a packet as if hours had passed."""
    bench = await Bench(dut).start()
    counters = dut.dut.core.group_cells
    values = np.full(3000, 100.0 + 0j)
    values[500::500] = 10_000
    for hours in (2 ** 18, 2 ** 32 - 1700, 2 ** 48 - 10_000):
        bench.send_one(to_stream(values * LSB), Cfar(20.0))
        while counters.position.value.to_unsigned() != 1200:
            await FallingEdge(dut.i_clk)
        set_counter(counters.position, hours + 1200)
        set_counter(counters.detections, hours + 2)
        frame = await bench.sinks[0].recv()
        words = [int(word) & (1 << 48) - 1 for word in frame.tdata[-2 * 6:]]
        assert words[0:4:2] == [500, 1000]
        assert words[4:10:2] == [hours + 1500, hours + 2000, hours + 2500]
        assert words[10:] == [hours + 5, hours + 3000]


async def exact_limits(dut):
    """The threshold and the smallest magnitude to one step of 1/256 dB: a level equal to the threshold is too low, one equal
    to the smallest is enough. One that is 1/4096 dB lower is not, although the record has the same magnitude for it."""
    bench = await Bench(dut).start()
    rng = bench.rng
    open_settings = dict(cells_before=20, cells_after=20, guard_before=0, guard_after=0, fewest_cells=20)
    tested = 0
    while tested < 24:
        values = np.full(41, complex(rng.randint(1 << 12, 1 << 20)))
        values[20] *= rng.uniform(1.5, 40)
        samples = to_stream(values * LSB)
        _, level, noise_level, _ = cfar_crossings(samples, Cfar(2.0, **open_settings))
        above, magnitude = int(level[20] - noise_level[20]), int(level[20])
        steps = 10 ** (1 / 2560)
        if tested < 8 and above % 16 == 0:  # exactly between two steps, else the two results would differ anyway
            cases = [(Cfar(steps ** (above // 16 + n), **open_settings), n < 0) for n in (-1, 0, 1)]
        elif tested >= 8 and magnitude % 16 == (0 if tested < 16 else 15):
            cases = [(Cfar(1.2, smallest=(magnitude // 16 + n) / 256 - CFAR_FULL_SCALE_DB, **open_settings), n <= 0) for n in (-1, 0, 1)]
        else:
            continue
        tested += 1
        for settings, crosses in cases:
            wanted = bench.send_one(samples, settings)
            assert len(wanted.samples) == (4 if crosses else 2), settings
            await bench.expect(wanted, name=str(settings))


async def false_alarms(dut):
    """How often noise alone is a crossing, against what alpha was chosen for"""
    bench = await Bench(dut).start()
    count = 100_000
    for wanted, cells in ((1e-1, 8), (1e-2, 32)):
        settings = Cfar(Cfar.alpha_for(wanted, 2 * cells), cells, cells, distance=0)
        bench.send_one(to_stream(noise(bench.rng, count, 2 ** 20)), settings)
        found = await bench.detections()
        dut._log.info(f"{2 * cells} cells: {len(found) / count:.5f} false alarms per sample, {wanted} wanted")
        # The crossings of neighbours are not quite independent, so allow more than their square root
        assert abs(len(found) - wanted * count) < 6 * math.sqrt(wanted * count)


async def reset_in_a_packet(dut):
    """Nothing of a packet that a reset cut off is left in the next one"""
    bench = await Bench(dut).start()
    rng = bench.rng
    for _ in range(12):
        bench.send_one(bench.random_signal(500), Cfar(1.2, distance=rng.choice((0, 0xFFFF))))
        await ClockCycles(dut.i_clk, rng.randint(20, 600))
        await bench.reset(rng.randint(1, 3))
        settings = bench.random_cfar()
        await bench.expect(bench.send_one(bench.random_signal(rng.randint(1, 400)), settings), name=str(settings))


async def reset_at_every_clock(dut):
    """A reset of one clock, at each clock on the way of a short packet. Nothing of it gets into the next one, which comes right after it."""
    bench = await Bench(dut).start()
    settings = Cfar(1.0, 0, 16, 0, 0, fewest_cells=1, distance=0)
    header = PacketHeader(hops=[cfar_hop(settings, block_id=BLOCK_ID)]).to_words()  # the shortest one
    # Each sample is higher than all after it, so all but the last are detections
    cut_off = StreamPacket(header, to_stream(1e6 * LSB * 0.9 ** np.arange(12)))
    clocks, through = 0, False
    while not through:
        clocks += 1
        bench.send(cut_off)
        await ClockCycles(dut.i_clk, clocks)
        through = not bench.sinks[0].empty()
        await bench.reset(1)
        samples = bench.random_signal(20)
        bench.send(StreamPacket(header, samples))
        await bench.expect(bench.result(header, samples, settings), name=f"reset after {clocks} clocks")
    await bench.nothing_more()
    dut._log.info(f"{clocks} resets")


async def record_timing(dut):
    """Records docs/pkt_cfar_timing.json: 16 samples, one of them a detection"""
    bench = await Bench(dut).start()
    taken = {"s1_axis": 0, "m1_axis": 0}

    def stream(prefix, name):
        valid, ready = (bit(getattr(dut, f"{prefix}_{signal}")) for signal in ("tvalid", "tready"))

        def word():
            if valid() != 1:
                return None
            number = taken[prefix]
            taken[prefix] += ready()
            return name(number)
        return {f"{prefix}_tvalid": valid, f"{prefix}_tdata": word, f"{prefix}_tlast": bit(getattr(dut, f"{prefix}_tlast"), when=valid),
                f"{prefix}_tready": ready}
    header = PacketHeader(hops=[cfar_hop(Cfar(10.0, 4, 4, 1, 1), block_id=BLOCK_ID)]).to_words()

    def words(names):
        return lambda number: "header" if number < len(header) else names(number - len(header))
    wave = Timing(dut.i_clk, {**stream("s1_axis", words(lambda n: f"x{n}")), " ": None,
                              **stream("m1_axis", words(lambda n: ("d0", "d1", "t0", "t1")[n]))})
    values = np.full(16, 1000.0 + 0j)
    values[6] = 9000
    wanted = StreamPacket(header, cfar(to_stream(values * LSB), Cfar(10.0, 4, 4, 1, 1), Gain()), detections=True)
    bench.send(StreamPacket(header, to_stream(values * LSB)))
    await ClockCycles(dut.i_clk, 118)
    wave.finish("pkt_cfar", "pkt_cfar_timing", "4 + 4 averaging cells, 1 + 1 guard cells: x6 of 16 samples is a detection", [(3, 12), (37, 101)])
    await bench.expect(wanted)


@cocotb.test()
async def settings_are_checked(dut):
    """Software cannot make settings that the block refuses"""
    for values in (dict(cells_before=257), dict(cells_after=-1), dict(guard_after=9), dict(cells_before=0, cells_after=0),
                   dict(fewest_cells=0), dict(fewest_cells=33), dict(alpha=0.5), dict(alpha=1e26), dict(distance=65536),
                   dict(longest=-1),
                   dict(smallest=120.0)):
        try:
            Cfar(**{"alpha": 10.0, **values}).to_words()
        except ValueError:
            continue
        raise AssertionError(f"{values} should not be possible")
    for cells in (2, 32, 512):
        for false_alarms in (0.1, 1e-6, 1e-12):
            alpha = Cfar.alpha_for(false_alarms, cells)
            assert math.isclose((1 + alpha / cells) ** -cells, false_alarms, rel_tol=1e-9)


parameterize_test(compare_packets, "random_packets", source_pause=0.0, sink_pause=0.0)
parameterize_test(compare_packets, "slow_source", source_pause=0.5, sink_pause=0.0)
parameterize_test(compare_packets, "slow_sink", source_pause=0.1, sink_pause=0.6)
parameterize_test(refused_settings, "unusable_settings")
parameterize_test(window_sizes, "windows_and_guards")
parameterize_test(largest_values, "largest_sums")
parameterize_test(every_sample_a_detection, "dense_detections")
parameterize_test(full_rate, "one_sample_per_clock")
parameterize_test(level_and_phase, "exact_level_and_phase")
parameterize_test(near_silence, "rounding_noise")
parameterize_test(grouping, "grouping_by_hand")
parameterize_test(long_group, "long_groups")
parameterize_test(hours_of_samples, "large_counts")
parameterize_test(exact_limits, "limits")
parameterize_test(false_alarms, "false_alarm_rate")
parameterize_test(reset_in_a_packet, "reset")
parameterize_test(reset_at_every_clock, "resets_of_one_clock", limit_ms=1)
parameterize_test(record_timing, "timing")
