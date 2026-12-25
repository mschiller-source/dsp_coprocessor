# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""pkt_fir against model_1_0, bit for bit"""
import cocotb
import numpy as np
from cocotb.task import bridge
from cocotb.triggers import ClockCycles, FallingEdge
from cocotb.utils import get_sim_time
from cocotbext.axi import AxiLiteBus, AxiLiteMaster
from vcst.utils import set_top_level

from dsp_coproc_python.blocks_1_0 import FirFilter, fir_hop
from dsp_coproc_python.coco_block_bench_1_0 import (ERROR, SATURATED, BlockBench, StreamPacket, header_with,
                                                    random_bad_gain, random_gain, random_samples)
from dsp_coproc_python.coco_hardware_1_0 import SimHardware
from dsp_coproc_python.coco_helpers_1_0 import CLOCK_NS, output_file_path, parameterize_test
from dsp_coproc_python.coco_timing_1_0 import Timing, bit
from dsp_coproc_python.fir_coefficients_1_0 import low_pass, quantize_fir
from dsp_coproc_python.model_1_0 import Stream, fir
from dsp_coproc_python.packet_1_0 import COMMON_WORDS, Gain, PacketHeader, get_bits, put_bits
from dsp_coproc_python.registers import pkt_fir_regs_1_0 as regs
from dsp_coproc_python.tb_pkt_fir_1_0 import BLOCK_ID

set_top_level("pkt_fir_cocotb_1_0", "entity", "dsp_coproc")

LIMIT = 1 << 17


class Bench(BlockBench):
    def __init__(self, dut):
        super().__init__(dut, ("s1_axis",), ("m1_axis",))
        self.num_dsps = int(dut.g_num_dsps.value)
        self.sets = [None] * int(dut.g_num_sets.value)  # (half of the coefficients, decimation, shift)

    async def start(self, *pauses) -> "Bench":
        dut = self.dut
        for signal in ("awvalid", "wvalid", "bready", "arvalid", "rready"):
            getattr(dut, f"s_axil_{signal}").value = 0
        await super().start(*pauses)
        registers = AxiLiteMaster(AxiLiteBus.from_prefix(dut, "s_axil"), dut.i_clk, dut.i_reset)
        self.filter = await bridge(FirFilter)(SimHardware(dut, None, registers), window=0)
        assert (self.filter.num_dsps, self.filter.num_sets, self.filter.max_decimation) == (self.num_dsps, len(self.sets), 16)
        return self

    def random_set(self, decimation=None) -> tuple:
        rng = self.rng
        decimation = decimation or rng.choice((1, 2, 16, rng.randint(1, 16)))
        size = rng.choice((1, 1, 16))
        half = [rng.choice((-LIMIT, LIMIT - 1)) if rng.random() < 0.1 else rng.randrange(-LIMIT, LIMIT) // size
                for _ in range(self.num_dsps * decimation)]
        return np.array(half), decimation, rng.choice((0, 1, 4, 5, rng.randint(0, 15)))

    def large_set(self, decimation) -> tuple:
        """Each coefficient changes the results, and none of them saturates"""
        half = [self.rng.randrange(LIMIT // 2, LIMIT) * self.rng.choice((-1, 1)) for _ in range(self.num_dsps * decimation)]
        return np.array(half), decimation, (2 * len(half) - 1).bit_length()

    async def load(self, number, values=None) -> None:
        self.sets[number] = None
        half, decimation, shift = values = values or self.random_set()
        await bridge(self.filter.load)(number, decimation, half, shift)
        self.sets[number] = values

    def settings(self, number, *gains) -> tuple:
        """Settings with anything in the bits that the block writes, and in those that nobody uses"""
        *gain_words, word = fir_hop(number, *gains).settings
        return *gain_words, word | self.rng.getrandbits(48) << 16

    def returned(self, header, values) -> list:
        """The header as it comes out of the block. values: of the set that was loaded, or None"""
        header = list(header)
        for word in header[COMMON_WORDS:COMMON_WORDS + get_bits(header[0], 24, 8)]:
            if get_bits(word, 0, 8) == BLOCK_ID and get_bits(word, 48, 16) == 3:
                at = get_bits(word, 32, 16) + 2
                keep = header[at] & ~(0xFF << 16 | 0xFFFF << 32)
                header[at] = (keep | put_bits("decimation", values[1] if values else 0, 16, 8)
                              | put_bits("num_dsps", self.num_dsps, 32, 16))
        return header

    def result(self, number, header, samples, gains=(Gain(), Gain()), flags=0) -> StreamPacket:
        """What comes out for a packet"""
        header = self.returned(header, self.sets[number])
        if not len(samples):
            return StreamPacket(header, samples, flags | ERROR)
        result = fir(samples, *self.sets[number], *gains)
        flags |= SATURATED if result.saturated else 0
        if not len(result):
            wanted = StreamPacket.failed(header)
            wanted.flags |= flags
            return wanted
        return StreamPacket(header, result, flags)

    def packet(self, number, gains, samples, flags=0) -> tuple:
        """(the packet to send, what comes out)"""
        header = header_with(self.rng, BLOCK_ID, self.settings(number, *gains))
        return StreamPacket(header, samples, flags), self.result(number, header, samples, gains, flags)

    def random_count(self, number) -> int:
        """Often close to where the number of results changes, or to where there is none"""
        rng, decimation = self.rng, self.sets[number][1]
        blocks = 2 * self.num_dsps + rng.choice((0, 1, 1, 2, 3, rng.randint(1, 40)))
        return rng.choice((1, rng.randint(1, blocks * decimation), blocks * decimation + rng.randrange(decimation),
                           blocks * decimation + rng.randrange(decimation), blocks * decimation))


async def random_packets(dut, source_pause, sink_pause):
    """Good packets, and all that can be wrong with them, while software loads the sets that they do not use"""
    bench = await Bench(dut).start(source_pause, sink_pause)
    rng = bench.rng
    numbers = range(len(bench.sets))
    # The last set stays empty until later
    for number in numbers[:-1] or numbers:
        await bench.load(number)
    for round_number in range(8):
        expected = []
        # A packet in the queue does not protect its set, so the one to load is chosen first
        next_set = rng.choice(numbers) if len(bench.sets) > 1 else None
        good_sets = [number for number in numbers if number != next_set and bench.sets[number]]
        empty_sets = [number for number in numbers if number != next_set and not bench.sets[number]]
        for _ in range(8):
            kind = rng.choice(["good"] * 9 + ["set", "bad gain i", "bad gain q", "no settings", "empty"]
                              + ["empty set"] * bool(empty_sets))
            number, gains = rng.choice(good_sets), (random_gain(rng), random_gain(rng))
            samples = random_samples(rng, 0 if kind == "empty" else bench.random_count(number))
            packet, wanted = bench.packet(number, gains, samples,
                                          sum(flag for flag in (SATURATED, ERROR) if rng.random() < 0.1))
            if kind not in ("good", "empty"):
                settings = {
                    "set": lambda: bench.settings(rng.choice((len(bench.sets), 8, 256, 0xFFF8, 0xFFFF)), *gains),
                    "empty set": lambda: bench.settings(rng.choice(empty_sets), *gains),
                    "bad gain i": lambda: bench.settings(number, random_bad_gain(rng), gains[1]),
                    "bad gain q": lambda: bench.settings(number, gains[0], random_bad_gain(rng)),
                    "no settings": lambda: rng.choice((None, (1, 2), (1, 2, 3, 4)))}[kind]()
                packet = StreamPacket(header_with(rng, BLOCK_ID, settings), packet.samples, packet.flags)
                wanted = StreamPacket.failed(bench.returned(packet.header, bench.sets[number] if "gain" in kind else None))
            bench.send(packet)
            expected.append((f"round {round_number}, {kind}, {len(samples)} samples, set {number}, decimation "
                             f"{bench.sets[number][1]}, {gains}", wanted))
        loading = cocotb.start_soon(bench.load(next_set)) if next_set is not None else None
        for name, wanted in expected:
            await bench.expect(wanted, name=name)
        if loading:
            await loading
    await bench.nothing_more()


async def impulse(dut):
    """An impulse gives the coefficients in the order in which they were loaded, and then the same backwards"""
    bench = await Bench(dut).start()
    rng = bench.rng
    for decimation in (1, 3):
        half = np.array([rng.randrange(-LIMIT, LIMIT) for _ in range(bench.num_dsps * decimation)])
        await bench.load(0, (half, decimation, 0))
        taps = np.concatenate([half, half[::-1]])
        for offset in range(decimation):
            # The first result that is sent is for the block that starts with sample len(taps)
            i = np.zeros(2 * len(taps) + decimation, np.int64)
            i[len(taps) + offset] = 1 << 30  # half of full scale
            samples = Stream(i, -i)
            packet, wanted = bench.packet(0, (Gain(), Gain()), samples)
            part = np.concatenate([taps, np.zeros(decimation, np.int64)])[decimation - 1 - offset::decimation]
            part = part << 13  # 1 is 2**17 in a coefficient, and 2**31 in the stream
            assert np.array_equal(wanted.samples.i, part) and np.array_equal(wanted.samples.q, -part)
            bench.send(packet)
            await bench.expect(wanted, name=f"decimation {decimation}, offset {offset}")
    # A result in the middle between two numbers goes to the even one. The next coefficient decides it.
    for value, i, q in ((1 << 16, 0, -2), ((1 << 16) + 1, 1, -2), ((1 << 16) - 1, 0, -1)):
        await bench.load(0, (np.full(bench.num_dsps, value), 1, 0))
        one = np.full(bench.num_dsps * 2 + 1, 0, np.int64)
        one[-1] = 64  # the smallest step of the 26 bits
        packet, wanted = bench.packet(0, (Gain(), Gain()), Stream(one, -3 * one))
        assert wanted.samples.i.tolist() == [64 * i] and wanted.samples.q.tolist() == [64 * q]
        bench.send(packet)
        await bench.expect(wanted, name=f"rounding with {value}")


async def full_size(dut):
    """All decimations, at one sample per clock. And an output that stops for long."""
    bench = await Bench(dut).start()
    rng = bench.rng
    dropped = 2 * bench.num_dsps
    for number, decimation in enumerate(range(16, 0, -1)):
        await bench.load(number % 8, bench.random_set(decimation))
        count = dropped * decimation + rng.randint(200, 400)
        packet, wanted = bench.packet(number % 8, (random_gain(rng), random_gain(rng)), random_samples(rng, count))
        assert len(wanted.samples) == count // decimation - dropped
        bench.send(packet)
        times = []
        while len(times) < count:
            await FallingEdge(dut.i_clk)
            if dut.s1_axis_tvalid.value == 1 and dut.s1_axis_tready.value == 1 and not int(dut.s1_axis_tuser.value) & 1:
                times.append(get_sim_time("ns"))
        # The shell takes the first sample while it still checks the settings
        assert round((times[-1] - times[1]) / CLOCK_NS) == count - 2, "the input had to wait"
        await bench.expect(wanted, name=f"decimation {decimation}")
    await bench.load(0, bench.random_set(1))
    await bench.expect_with_stops(*bench.packet(0, (Gain(), Gain()), random_samples(rng, 500)))
    # The largest sums there are, 2**52 and close to -2**52 with 32 DSPs
    for value in (-LIMIT, LIMIT - 1):
        await bench.load(0, (np.full(bench.num_dsps * 16, value), 16, 15))
        samples = Stream(*[np.full((dropped + 2) * 16, -1 << 31, np.int64)] * 2)
        packet, wanted = bench.packet(0, (Gain(), Gain()), samples)
        assert abs(wanted.samples.i[0]) >> 25 and not wanted.flags
        bench.send(packet)
        await bench.expect(wanted, name=f"all coefficients {value}")


async def responses(dut):
    """The frequency response of the default low pass filters, from impulses that go through the hardware"""
    bench = await Bench(dut).start()
    results = {}
    for number, decimation in enumerate((1, 2, 4, 8, 16)):
        ideal = low_pass(1, attenuation=95, cutoff=0.25) if decimation == 1 else low_pass(decimation)  # nothing folds in /1
        half, shift = quantize_fir(ideal, decimation)
        await bench.load(number, (half, decimation, shift))
        size = len(ideal)
        # An impulse at each position in a block shows the taps that work on it
        measured = np.zeros((decimation, 65))
        for offset in range(decimation):
            impulse = np.zeros(size + 65 * decimation, np.int64)
            impulse[size + offset] = 1 << 30
            packet, wanted = bench.packet(number, (Gain(), Gain()), Stream(impulse, -impulse))
            bench.send(packet)
            frame = await bench.sinks[0].recv()
            words = np.array([int(word) for word in frame.tdata[len(packet.header):]], np.uint64)
            i, q = ((words >> np.uint64(at) & np.uint64(0xFFFFFFFF)).astype(np.uint32).astype(np.int32) for at in (0, 32))
            assert np.array_equal(i, wanted.samples.i) and np.array_equal(q, wanted.samples.q)
            measured[decimation - 1 - offset] = i / (1 << 30)
        measured = measured.T.reshape(-1)[:size]
        points = 1 << 16
        level, exact = (20 * np.log10(np.maximum(np.abs(np.fft.rfft(taps, points)), 1e-9)) for taps in (measured, ideal))
        frequency = np.arange(len(level)) / points
        # What folds into the pass band comes from around the multiples of the output rate
        edge = 0.45 / decimation if decimation > 1 else 0.2
        folded = np.abs((frequency * decimation + 0.5) % 1 - 0.5) / decimation <= edge
        stop = folded & (frequency > edge) if decimation > 1 else frequency >= 0.3
        ripple, attenuation = np.max(np.abs(level[frequency <= edge])), -np.max(level[stop])
        dut._log.info(f"decimation {decimation}, {size} taps, shift {shift}: pass band within {ripple:.4f} dB, "
                      f"{attenuation:.1f} dB of attenuation, with exact coefficients {-np.max(exact[stop]):.1f} dB")
        results.update({f"level_{decimation}": level, f"edge_{decimation}": edge, f"attenuation_{decimation}": attenuation,
                        f"ripple_{decimation}": ripple})
    np.savez_compressed(output_file_path("fir.npz"), frequency=frequency, **results)
    for decimation in (1, 2, 4, 8, 16):
        assert results[f"attenuation_{decimation}"] > 80 and results[f"ripple_{decimation}"] < 0.05


async def quantize(dut):
    """quantize_fir: what is loaded is the filter, with zeros at both ends if it is short"""
    rng = np.random.default_rng(cocotb.RANDOM_SEED)
    for decimation, size in ((1, 2), (3, 100), (16, 1024)):
        half = rng.uniform(-0.9, 0.9, size // 2) / decimation
        taps = np.concatenate([half, half[::-1]])
        loaded, shift = quantize_fir(taps, decimation)
        zeros = np.zeros(32 * decimation - size // 2)
        error = np.concatenate([loaded, loaded[::-1]]) / 2.0 ** (17 + shift) - np.concatenate([zeros, taps, zeros])
        assert len(loaded) == 32 * decimation and np.max(np.abs(error)) <= 2.0 ** -(18 + shift)
    for wrong in ([0.1] * 3, [0.1, 0.2], [0.001] * 1026, [1.0, 1.0]):
        try:
            quantize_fir(wrong, 16)
        except ValueError:
            continue
        raise AssertionError(f"{wrong[:3]}... was accepted")


async def record_timing(dut):
    """Records docs/pkt_fir_timing.json: a filter of 4 taps with decimation 2"""
    bench = await Bench(dut).start()
    await bench.load(0, (np.array([1 << 15, 3 << 15]), 2, 0))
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
    header = PacketHeader(hops=[fir_hop(0, block_id=BLOCK_ID)]).to_words()
    bench.send(StreamPacket(header, random_samples(bench.rng, 11)))
    await ClockCycles(dut.i_clk, 64)
    wave.finish("pkt_fir", "pkt_fir_timing", "4 taps, decimation 2: 11 samples give 3 results", [(3, 10), (31, 51)])


async def loading_rules(dut):
    """What software can do wrong while it loads a set, and that no packet uses a set that is not complete"""
    bench = await Bench(dut).start()
    rng, unit = bench.rng, bench.filter

    async def status() -> tuple:
        return await bridge(lambda: (unit.loaded_sets, unit.active_set, unit.refused))()

    async def write(register, value) -> None:
        await bridge(unit.write)(register, value)

    async def write_setup(number, decimation, shift=0) -> None:
        await write(regs.ADDR_SETUP, number | decimation << 8 | shift << 16)

    async def write_coefficient(number, value) -> None:
        await write(regs.ADDR_COEFFICIENT, int(value) & 0x3FFFF | number << 24)

    async def try_set(number, works) -> None:
        count = 2 * bench.num_dsps * 16 + 40
        if works:
            packet, wanted = bench.packet(number, (Gain(), Gain()), random_samples(rng, count))
        else:
            packet = StreamPacket(header_with(rng, BLOCK_ID, bench.settings(number)), random_samples(rng, count))
            wanted = StreamPacket.failed(bench.returned(packet.header, None))
        bench.send(packet)
        await bench.expect(wanted, name=f"set {number}, {'' if works else 'not '}usable")

    assert await status() == ([], None, 0)
    await try_set(0, False)
    first, second = bench.random_set(3), bench.random_set(2)

    # Not usable until the last coefficient is there. Then one more is refused.
    half, decimation, shift = first
    await write_setup(0, decimation, shift)
    for value in half[:-1]:
        await write_coefficient(0, value)
    assert await status() == ([], None, 0)
    await try_set(0, False)
    await write_coefficient(0, half[-1])
    bench.sets[0] = first
    assert await status() == ([0], None, 0)
    await try_set(0, True)
    await write_coefficient(0, 1)
    assert await status() == ([0], None, 1)
    await try_set(0, True)

    # Setups that are not possible change nothing, and neither do the coefficients behind them
    bad = ((0, 0), (0, 17), (0, 33), (0, 64), (0, 128), (0, 1, 16), (0, 1, 32), (0, 1, 128), (len(bench.sets), 1), (8, 1), (128, 1))
    for values in bad:
        await write_setup(*values)
        await write_coefficient(0, 1)
    assert await status() == ([0], None, 1 + 2 * len(bad))
    await try_set(0, True)

    # A new setup starts again, also in the middle of loading, and the old coefficients cannot be used any more
    await write_setup(0, 2)
    await write_coefficient(0, 1)
    assert (await status())[0] == []
    await try_set(0, False)
    # A refused one ends the loading as well
    refused = (await status())[2]
    await write_setup(0, 17)
    for value in range(2 * bench.num_dsps):
        await write_coefficient(0, value)
    assert await status() == ([], None, refused + 1 + 2 * bench.num_dsps)
    await bench.load(0, second)
    await try_set(0, True)

    # Two programs that load a set each, in turns: neither gets loaded, instead of one with values of both
    if len(bench.sets) > 1:
        await write_setup(1, 1)
        await write_setup(0, 1)
        for value in range(bench.num_dsps):
            await write_coefficient(1, value)
            await write_coefficient(0, value)
        assert (await status())[0] == []
        await bench.load(0, second)

    # In use: refused, and the packet is not disturbed
    refused = (await status())[2]
    packet, wanted = bench.packet(0, (Gain(), Gain()), random_samples(rng, 4000))
    bench.pause(0.5, 0)
    bench.send(packet)
    while (await status())[1] != 0:
        pass
    try:
        await bridge(unit.load)(0, 1, half[:bench.num_dsps])
    except RuntimeError as exc:
        assert "using it" in str(exc)
    else:
        raise AssertionError("a set was changed while it was in use")
    assert await status() == ([0], 0, refused + 1 + bench.num_dsps)
    await bench.expect(wanted, name="in use")
    bench.pause(0, 0)
    await try_set(0, True)

    # Another set can be loaded while a packet uses this one
    if len(bench.sets) > 1:
        other = len(bench.sets) - 1
        await bench.load(other, second)
        refused = (await status())[2]
        packet, wanted = bench.packet(other, (Gain(), Gain()), random_samples(rng, 6000))
        bench.pause(0.5, 0)
        bench.send(packet)
        while (await status())[1] is None:
            pass
        await bench.load(0, first)
        assert await status() == ([0, other], other, refused)
        await bench.expect(wanted, name="another set is loaded")
        bench.pause(0, 0)

    async def gap_behind(header, clocks) -> object:
        """The samples come this much later than the header. Returns the set that is in use at the end of the gap."""
        def takes() -> int:
            return int(dut.s1_axis_tvalid.value == 1 and dut.s1_axis_tready.value == 1)
        taken = 0
        while taken < len(header):
            await FallingEdge(dut.i_clk)
            taken += takes()
        bench.sources[0].clear_pause_generator()  # it would end the pause in the next clock
        bench.sources[0].pause = True
        for _ in range(clocks):
            await FallingEdge(dut.i_clk)
            assert not takes(), "the gap is not there"
        used = (await status())[1]
        bench.sources[0].pause = False
        return used

    header = header_with(rng, BLOCK_ID, bench.settings(0))

    async def sweep(delays, count, before, new, gap=0) -> set:
        """A setup in each of these clocks after the start of a packet with this many samples

        The packet uses all of the old coefficients, or all of the new ones, or none, and the header has the decimation of the same
        ones. If the setup is refused the driver hears about it, and the packet uses the old ones.
        """
        outcomes = []
        for delay in delays:
            await bench.sources[0].wait()  # the rest of a refused packet can come after its result
            await bench.load(0, before)
            packet = StreamPacket(header, random_samples(rng, count))
            old = bench.result(0, header, packet.samples)
            bench.send(packet)
            waiting = cocotb.start_soon(gap_behind(header, gap)) if gap else None
            await ClockCycles(dut.i_clk, delay)
            try:
                await bench.load(0, new)
                refused = False
            except RuntimeError:
                refused = True
            frame = await bench.sinks[0].recv()
            bench.sets[0] = new
            possible = {("old", True): old, ("old", False): old,
                        ("none", False): StreamPacket.failed(bench.returned(header, None)),
                        ("new", False): bench.result(0, header, packet.samples)}
            found = [outcome for outcome, wanted in possible.items() if outcome[1] == refused
                     and [int(word) for word in frame.tdata] == wanted.frame().tdata and list(frame.tuser) == wanted.frame().tuser]
            assert len(found) == 1, f"a mixture after {delay} clocks, refused: {refused}"
            if waiting:
                used = await waiting
                assert used == (None if found[0][0] == "none" else 0), f"set {used} in use after {delay} clocks, {found}"
            outcomes += found
            if refused:  # then nothing has changed
                bench.sets[0] = before
                await try_set(0, True)
        dut._log.info(f"outcomes with {count} samples and a gap of {gap}: {outcomes}")
        return set(outcomes)

    # Around the start of a packet, also if there is all the time to load the new ones between the header and the samples
    count = 2 * bench.num_dsps * 3 + 40
    for gap in (0, 1000):
        outcomes = await sweep(range(len(header) + 10), count, bench.large_set(3), bench.large_set(2), gap)
        assert {("old", True), ("none", False)} <= outcomes
    # Around its end. The last sample completes a block, which the FIR still works on then. The new ones are few, and there soon.
    count += 2
    size = len(header) + count
    outcomes = await sweep(range(size - 30, size + 40), count, bench.large_set(3), bench.large_set(1))
    assert outcomes == {("old", True), ("old", False)}

    # A packet that is refused does not hold its set any more when its result is there, while the rest of it still comes
    for gains in ((random_bad_gain(rng), Gain()), (Gain(), random_bad_gain(rng))):
        await bench.load(0, first)
        loaded, _, refused = await status()
        packet = StreamPacket(header_with(rng, BLOCK_ID, bench.settings(0, *gains)), random_samples(rng, 5000))
        bench.send(packet)
        await bench.expect(StreamPacket.failed(bench.returned(packet.header, first)))
        assert await status() == (loaded, None, refused) and 0 in loaded
        await write_setup(0, 1)
        assert await status() == (loaded[1:], None, refused)
        assert not bench.sources[0].idle(), "the packet is too short for this"
    await bench.load(0, second)
    await try_set(0, True)

    # A packet for a set that is not loaded does not get in the way of loading it
    refused = (await status())[2]
    for delay in range(0, len(header) + 10, 2):
        await write_setup(0, 1)
        packet = StreamPacket(header, random_samples(rng, 4))
        bench.send(packet)
        await ClockCycles(dut.i_clk, delay)
        await write_setup(0, 1)
        assert (await status())[2] == refused, f"refused after {delay} clocks"
        await bench.expect(StreamPacket.failed(bench.returned(header, None)))


async def resets(dut):
    """A reset at any time: no set is loaded after it, and nothing is left of the packet"""
    bench = await Bench(dut).start(0.2, 0.2)
    rng = bench.rng
    for _ in range(20):
        await bench.load(0)
        packet, _ = bench.packet(0, (Gain(), Gain()), random_samples(rng, 300))
        bench.send(packet)
        await ClockCycles(dut.i_clk, rng.randint(1, 500))
        await bridge(bench.filter.write)(regs.ADDR_SETUP, len(bench.sets) - 1 | 1 << 8)
        dut.i_reset.value = 1
        await ClockCycles(dut.i_clk, rng.randint(1, 3))
        dut.i_reset.value = 0
        await ClockCycles(dut.i_clk, 2)
        for model in (*bench.sources, *bench.sinks):
            model.clear()
        assert await bridge(lambda: (bench.filter.loaded_sets, bench.filter.active_set, bench.filter.refused))() == ([], None, 0)
        await bridge(bench.filter.write)(regs.ADDR_COEFFICIENT, len(bench.sets) - 1 << 24)
        assert await bridge(lambda: bench.filter.refused)() == 1, "the loading goes on"
        for works in (False, True):
            packet = StreamPacket(header_with(rng, BLOCK_ID, bench.settings(0)), random_samples(rng, bench.num_dsps * 40))
            wanted = StreamPacket.failed(bench.returned(packet.header, None))
            if works:
                await bench.load(0)
                wanted = bench.result(0, packet.header, packet.samples)
            bench.send(packet)
            await bench.expect(wanted, name="after a reset")
    await bench.nothing_more()


parameterize_test(random_packets, "no_stalls", 0, 0)
parameterize_test(random_packets, "slow_source", 0.5, 0.1)
parameterize_test(random_packets, "slow_sink", 0.1, 0.6)
parameterize_test(impulse, "impulse_response")
parameterize_test(full_size, "every_decimation")
parameterize_test(loading_rules, "loading")
parameterize_test(resets, "reset")
parameterize_test(quantize, "quantization")
parameterize_test(responses, "frequency_response")
parameterize_test(record_timing, "timing")
