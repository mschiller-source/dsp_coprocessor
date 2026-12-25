# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""pkt_nco against model_1_0, bit for bit, and the model against exact sines"""
import numpy as np
from cocotb.triggers import ClockCycles
from vcst.utils import set_top_level

from dsp_coproc_python.blocks_1_0 import TURN, Nco, nco_hop
from dsp_coproc_python.coco_block_bench_1_0 import (ERROR, SATURATED, BlockBench, StreamPacket, header_with,
                                                    random_bad_gain, random_gain, random_samples)
from dsp_coproc_python.coco_helpers_1_0 import output_file_path, parameterize_test
from dsp_coproc_python.coco_timing_1_0 import Timing, bit
from dsp_coproc_python.model_1_0 import Stream, nco, nco_phases, nco_sincos
from dsp_coproc_python.packet_1_0 import Gain, PacketHeader
from dsp_coproc_python.spectrum_1_0 import noise, sfdr, spectrum
from dsp_coproc_python.tb_pkt_nco_1_0 import BLOCK_ID

set_top_level("pkt_nco_cocotb_1_0", "entity", "dsp_coproc")

AMPLITUDE = (1 << 17) - 1


def zeros(count) -> Stream:
    return Stream(np.zeros(count, np.int64), np.zeros(count, np.int64))


class Bench(BlockBench):
    def __init__(self, dut):
        super().__init__(dut, ("s1_axis",), ("m1_axis", "m2_axis"))

    def random_settings(self) -> Nco:
        rng = self.rng

        def number():
            return rng.choice((0, 1, -1, TURN // 4, TURN // 2, rng.randrange(TURN), rng.randrange(TURN), rng.randrange(1 << 36)))
        return Nco(number(), number(), rng.choice((0, number(), rng.randint(-1 << 30, 1 << 30))),
                   dither=rng.choice((0, 0, 1, 19, 20, 48, rng.randint(1, 48))), seed=rng.getrandbits(32))

    def packet(self, settings, gain, samples, flags=0) -> tuple:
        """(the packet to send, what comes out of the second output)"""
        packet = StreamPacket(header_with(self.rng, BLOCK_ID, nco_hop(settings, gain).settings), samples, flags)
        if not len(samples):
            packet.flags |= ERROR
            return StreamPacket(packet.header, samples, flags), packet
        result = nco(samples, settings, gain)
        return packet, StreamPacket(packet.header, result, flags | (SATURATED if result.saturated else 0))


async def random_packets(dut, source_pause, sink_pause):
    """Good packets, and all that can be wrong with them, in any order"""
    bench = await Bench(dut).start(source_pause, sink_pause)
    rng = bench.rng
    expected = []
    for _ in range(80):
        kind = rng.choice(["good"] * 9 + ["dither", "bad gain", "no settings", "empty"])
        settings, gain = bench.random_settings(), random_gain(rng)
        samples = random_samples(rng, 0 if kind == "empty" else rng.choice((1, 2, 3, rng.randint(4, 300))))
        packet, result = bench.packet(settings, gain, samples, sum(flag for flag in (SATURATED, ERROR) if rng.random() < 0.1))
        wanted = StreamPacket(packet.header, samples, result.flags if kind == "empty" else packet.flags), result
        if kind not in ("good", "empty"):
            words = list(nco_hop(settings, random_bad_gain(rng) if kind == "bad gain" else gain).settings)
            if kind == "dither":
                words[4] = words[4] & ~0x3F | rng.choice((49, 50, 63))
            packet = StreamPacket(header_with(rng, BLOCK_ID, None if kind == "no settings" else tuple(words)),
                                  samples, packet.flags)
            wanted = (StreamPacket.failed(packet.header),) * 2
        bench.send(packet)
        expected.append((f"{kind}, {settings}", wanted))
    for number, (name, wanted) in enumerate(expected):
        await bench.expect(*wanted, name=f"packet {number}, {name}")
    await bench.nothing_more()


async def known_numbers(dut):
    """The cosine is in I and the sine in Q, a positive frequency turns from I to Q, and 18 bits are at the top"""
    bench = await Bench(dut).start()
    full, some = AMPLITUDE << 14, round(AMPLITUDE / 2 ** 0.5) << 14
    i = [full, some, 0, -some, -full, -some, 0, some]
    q = i[-2:] + i[:-2]
    for settings, order in ((Nco(TURN // 8), 1), (Nco(-TURN // 8), -1), (Nco.tuned(-5, 40), -1),
                            (Nco(TURN // 8, start_phase=3 * TURN // 8), 1)):
        first = 3 if settings.start_phase else 0
        index = [(first + order * k) % 8 for k in range(20)]
        packet, _ = bench.packet(settings, Gain(), random_samples(bench.rng, 20))
        bench.send(packet)
        await bench.expect(packet, StreamPacket(packet.header, Stream(np.array(i)[index], np.array(q)[index])),
                           name=str(settings))


async def whole_circle(dut):
    """Each step of the table in each quadrant, at both of its ends and in its middle, next to exact sines"""
    # Packets go on where the one before ended, also in a chirp
    bench = await Bench(dut).start()
    phases = []
    for settings in (Nco(TURN // 4096 // 4, start_phase=5), Nco(TURN // 4096 // 3, -7, step_growth=1 << 20)):
        for count in (5000, 1, 11500):
            packet, result = bench.packet(settings, Gain(), random_samples(bench.rng, count))
            bench.send(packet)
            await bench.expect(packet, result, name=str(settings))
            phases.append(nco_phases(settings, count))
            settings = settings.after(count)
    phases = np.concatenate(phases)
    assert len(np.unique(phases >> np.uint64(36))) == 4096
    # The model is the hardware, so it can show the rest much faster: each sample is close to the exact one
    rng = np.random.default_rng(bench.rng.getrandbits(32))
    for some in (phases, rng.integers(TURN, size=1 << 20, dtype=np.uint64)):
        i, q = nco_sincos(some)
        exact = np.exp(2j * np.pi * (some.astype(float) / TURN))
        largest = np.max(np.abs((i + 1j * q) / AMPLITUDE - exact))
        dut._log.info(f"largest error of a sample: {20 * np.log10(largest):.1f} dB")
        assert largest < 8.06e-6  # the largest that any phase has is 8.0567e-6


async def full_rate(dut):
    bench = await Bench(dut).start()
    packet, result = bench.packet(bench.random_settings(), Gain(), random_samples(bench.rng, 1500))
    bench.send(packet)
    await bench.expect_two_at_full_rate(packet, result)


async def one_output_waits(dut):
    bench = await Bench(dut).start()
    packet, result = bench.packet(bench.random_settings(), Gain(), random_samples(bench.rng, 400))
    await bench.expect_with_stops(packet, packet, result)


async def spurs(dut):
    """The spurious free dynamic range: of what the hardware makes, and with the model for many more frequencies"""
    bench = await Bench(dut).start()
    count = 1 << 16
    # The worst frequency and phase that a search has found, without dither and with it, and one like any other
    worst = Nco(TURN // 8, start_phase=0xb25102cab389)
    cases = dict(any=(Nco.tuned(12.345678e6, 125e6), 120), worst=(worst, 104),
                 worst_dithered=(Nco(worst.phase_step, worst.start_phase, dither=29), 110))
    results = {}
    for name, (settings, least) in cases.items():
        packet, result = bench.packet(settings, Gain(), zeros(count))
        bench.send(packet)
        # Not the numbers of the model but those from the hardware
        frames = [await sink.recv() for sink in bench.sinks]
        words = np.array([int(word) for word in frames[1].tdata[len(packet.header):]], np.uint64)
        i, q = ((words >> np.uint64(shift) & np.uint64(0xFFFFFFFF)).astype(np.uint32).astype(np.int32) for shift in (0, 32))
        tone = (i + 1j * q) / (1 << 31)
        results[name] = spectrum(tone)
        dut._log.info(f"{name}: SFDR {sfdr(tone):.1f} dB, noise and spurs {noise(tone):.1f} dB")
        assert np.array_equal(i, result.samples.i) and np.array_equal(q, result.samples.q)
        assert sfdr(tone) > least

    # Frequencies that repeat after a few samples have the largest spurs. Others come close to them.
    rng = np.random.default_rng(1)
    steps = [int(step) for step in rng.integers(TURN, size=600)]
    steps += [TURN * k // n for n in range(2, 49) for k in range(1, n) if np.gcd(k, n) == 1]
    sweep = [(step / TURN, sfdr(np.array([1, 1j]) @ nco_sincos(nco_phases(Nco(step, int(rng.integers(TURN))), 4096))))
             for step in steps]
    results.update(sweep=np.array(sweep))
    np.savez_compressed(output_file_path("nco.npz"), **results)
    least = min(level for _, level in sweep)
    dut._log.info(f"{len(steps)} frequencies: SFDR {least:.1f} dB or more")
    assert least > 102


async def record_timing(dut):
    """Records docs/pkt_nco_timing.json, and docs/pkt_shell_timing.json with the signals between shell and core"""
    bench = await Bench(dut).start()
    shell = dut.dut.shell

    def stream(prefix):
        """The lines of a stream: header words, then samples by their number"""
        valid, ready = (bit(getattr(dut, f"{prefix}_{name}")) for name in ("tvalid", "tready"))
        last = bit(getattr(dut, f"{prefix}_tlast"), when=valid)
        header = bit(getattr(dut, f"{prefix}_tuser"), 0)
        count = [0]

        def word():
            if valid() != 1:
                return None
            if header() == 1:
                return "header"
            count[0] += ready()
            return f"D{count[0] - ready()}"
        return {f"{prefix}_tvalid": valid, f"{prefix}_tdata": word, f"{prefix}_tlast": last, f"{prefix}_tready": ready}

    def numbered(valid, name):
        """A bus that has a new value in each clock with valid"""
        count = [0]

        def value():
            if valid() != 1:
                return None
            count[0] += 1
            return f"{name}{count[0] - 1}"
        return value

    start, active, valid = (bit(getattr(shell, f"o_{name}")) for name in ("start", "active", "valid"))
    result_valid = bit(shell.i_valid)
    last, result_last = bit(shell.o_last, when=valid), bit(shell.i_last, when=result_valid)
    waves = [Timing(dut.i_clk, {**stream("s1_axis"), " ": None, **stream("m1_axis"), "  ": None, **stream("m2_axis")}),
             Timing(dut.i_clk, {
                 **{name.replace("s1_axis_t", "i_in_1."): line for name, line in stream("s1_axis").items()}, " ": None,
                 "o_start": start, "o_active": active, "o_valid": valid, "o_first_i, _q": numbered(valid, "S"),
                 "o_last": last, "  ": None,
                 "i_valid": result_valid, "i_result_i, _q": numbered(result_valid, "R"), "i_last": result_last, "   ": None,
                 **{name.replace("m2_axis_t", "o_out_2."): line for name, line in stream("m2_axis").items()}})]
    header = PacketHeader(hops=[nco_hop(Nco(1))]).to_words()
    header = [word if at != 8 else word & ~0xFF | BLOCK_ID for at, word in enumerate(header)]
    bench.send(StreamPacket(header, zeros(4)))
    await ClockCycles(dut.i_clk, 47)
    for wave, block, cuts, title in zip(waves, ("pkt_nco", "pkt_shell"), ([(3, 13), (26, 37)], [(3, 13)]), (
            "A packet of 4 samples through the NCO. Both outputs have the same samples, but not at the same time",
            "The shell around the NCO, a core with a latency of 10 clocks")):
        wave.finish(block, f"{block}_timing", title, cuts)


parameterize_test(random_packets, "no_stalls", 0, 0)
parameterize_test(random_packets, "slow_source", 0.5, 0.1)
parameterize_test(random_packets, "slow_sinks", 0.1, 0.6)
parameterize_test(known_numbers, "numbers")
parameterize_test(whole_circle, "every_table_entry")
parameterize_test(full_rate, "one_sample_per_clock")
parameterize_test(one_output_waits, "one_output_stops")
parameterize_test(spurs, "tone_quality")
parameterize_test(record_timing, "timing")
