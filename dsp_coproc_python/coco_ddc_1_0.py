# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""dsp_coproc as a down converter, from memory to memory. The tests are in cocotb_dsp_coproc_1_0."""
import numpy as np
from cocotb.task import bridge

from dsp_coproc_python.blocks_1_0 import (ONE_SAMPLE, TURN, FirFilter, Nco, Resampler, complex_mult_hop, nco_hop, resampler_hop,
                                          route, to_software_hop)
from dsp_coproc_python.coco_dma_bench_1_0 import Bench, check
from dsp_coproc_python.coco_helpers_1_0 import output_file_path
from dsp_coproc_python.coco_lfm_1_0 import as_complex
from dsp_coproc_python.down_converter_1_0 import DownConverter
from dsp_coproc_python.flow_1_0 import Flow
from dsp_coproc_python.model_1_0 import Stream, complex_mult, nco, resample
from dsp_coproc_python.packet_1_0 import Gain, MemoryFormat, PacketHeader, hz_to_fixed
from dsp_coproc_python.samples_1_0 import to_memory

SAMPLE_RATE = 125e6
TUNED = 17.3e6
# Around the tuned frequency: (Hz, dB to full scale). The band that is kept is 7.0 MHz wide.
WANTED = ((0.6e6, -80), (-1.3e6, -90))
OTHERS = ((5.2e6, -8), (-39.4e6, -8))


async def start(dut) -> Bench:
    bench = await Bench(dut).start(latency=92)  # 280 ns
    bench.registers.write_if.log.setLevel("WARNING")
    return bench


def tones(count, which) -> np.ndarray:
    n = np.arange(count)
    return sum(10 ** (level / 20) * np.exp(2j * np.pi * (TUNED + offset) / SAMPLE_RATE * n) for offset, level in which)


async def packets_without_gap(dut):
    """A signal in several packets that overlap gives the same samples as in one long packet"""
    bench = await start(dut)
    rng = np.random.default_rng(bench.rng.getrandbits(32))

    def run():
        unit = FirFilter(bench.hardware)
        assert unit.num_dsps == int(dut.g_fir_num_dsps.value)
        to_software, from_software = bench.dma.to_software(0), bench.dma.from_software(0)
        to_software.start()
        from_software.start()
        for coeff_set, (decimation, resampled) in enumerate(((1, False), (2, True), (7, False), (16, True), (1, True), (3, True))):
            output_rate = SAMPLE_RATE / decimation / rng.choice([1, rng.uniform(1, 2.5), rng.uniform(0.5, 1)]) if resampled else None
            converter = DownConverter(rng.uniform(-60e6, 60e6), SAMPLE_RATE, decimation, num_dsps=unit.num_dsps,
                                      filter_taps=np.hamming(2 * unit.num_dsps * decimation) / unit.num_dsps / decimation,
                                      gain_i=Gain(out_shift=-1), gain_q=Gain(out_gain=100000), output_rate=output_rate)
            unit.load(coeff_set, *converter.coefficients)
            new = 60 * decimation
            count = converter.overlap + 3 * new
            signal = (rng.normal(size=count) + 1j * rng.normal(size=count)) * 0.1

            def convert(begin, end):
                header = PacketHeader(hops=converter.hops(coeff_set, 0, start=begin), memory_format=MemoryFormat.SC32).to_bytes()
                data = to_memory(signal[begin:end], MemoryFormat.SC32)
                from_software.send(header + data)
                received = to_software.receive()
                wanted = converter.model(Stream.from_memory(data, MemoryFormat.SC32), start=begin)
                check(received, header + wanted.to_sc32(), saturated=wanted.saturated)
                assert len(wanted) == converter.count(end - begin, begin) > 20
                return received.data[len(header):]
            parts = [convert(begin, begin + converter.overlap + new) for begin in range(0, count - converter.overlap, new)]
            assert len(parts) == 3 and b"".join(parts) == convert(0, count)

    await bridge(run)()


async def weak_signals(dut):
    """Weak tones next to strong ones: only the weak ones are left, at the right frequency and level"""
    bench = await start(dut)
    rng = np.random.default_rng(1)  # always the same, for the plot
    decimation, results = 16, 2048

    def run():
        converter = DownConverter(TUNED, SAMPLE_RATE, decimation, gain_i=Gain(out_shift=0), dither=29, seed=1)
        FirFilter(bench.hardware).load(5, *converter.coefficients)
        count = converter.taps + results * decimation
        # Noise of one step makes the rounding to 16 bits harmless
        noise = (rng.uniform(-1, 1, count) + 1j * rng.uniform(-1, 1, count)) / (1 << 15)
        data = to_memory(tones(count, WANTED + OTHERS) + noise, MemoryFormat.SC16)
        # 32 bit samples from the 16 bit ones, so that the results are not rounded to 16 bits
        data = (np.frombuffer(data, "<i2").astype("<i4") << 16).tobytes()
        header = PacketHeader(hops=converter.hops(5, 0), memory_format=MemoryFormat.SC32, sample_rate=hz_to_fixed(SAMPLE_RATE)).to_bytes()
        to_software, from_software = bench.dma.to_software(0), bench.dma.from_software(0)
        to_software.start()
        from_software.start()
        from_software.send(header + data)
        received = to_software.receive()
        given = Stream.from_memory(data, MemoryFormat.SC32)
        output = as_complex(Stream.from_memory(received.data[len(header):], MemoryFormat.SC32))
        np.savez_compressed(output_file_path("down_converter.npz"), given=as_complex(given), output=output,
                            sample_rate=SAMPLE_RATE, decimation=decimation, tuned=TUNED, wanted=WANTED, others=OTHERS)
        wanted = converter.model(given)
        check(received, header + wanted.to_sc32(), saturated=False)

        # Each tone at its place in time and frequency: the exact ones, taken away, leave only noise
        stream = Flow(PacketHeader.from_bytes(received.data), count).output
        assert (stream.sample_rate, stream.count) == (SAMPLE_RATE / decimation, results)
        assert abs(stream.center_frequency - TUNED) < SAMPLE_RATE / TURN  # what the oscillator really has, in steps of this
        time = stream.seconds(np.arange(results))
        exact = sum(10 ** (level / 20) * np.exp(2j * np.pi * offset * time) for offset, level in WANTED)
        rest = 20 * np.log10(np.sqrt(np.mean(np.abs(output - exact) ** 2)))
        dut._log.info(f"without the wanted tones {rest:.1f} dB of full scale are left")
        for offset, level in WANTED:
            tone = np.exp(2j * np.pi * offset * time)
            measured = 20 * np.log10(abs(np.vdot(tone, output)) / len(tone))
            dut._log.info(f"{offset / 1e6:+.1f} MHz: {measured:.2f} dB of full scale, {level} dB went in")
            assert abs(measured - level) < 0.1
            assert abs(np.angle(np.vdot(tone, output))) < 0.01, "the times are wrong"  # half a sample is 0.015 or more
        assert rest < -95

    await bridge(run)()


async def new_rate(dut):
    """From 122.88 MSPS to 20.46: the FIR decimates by 4, and the resampler goes on with 512 / 341"""
    bench = await start(dut)
    rate, new, decimation, results = 122.88e6, 20.46e6, 4, 2048
    wanted_tones = ((0.9e6, -12), (-6.2e6, -40), (8.4e6, -70))
    # Without the filter both would be in the band: -6.46 MHz at the output rate, and -0.28 MHz already at 30.72 MSPS
    others = ((14.0e6, -12), (-31.0e6, -12))

    def run():
        converter = DownConverter(TUNED, rate, decimation, output_rate=new, dither=29, seed=1)
        FirFilter(bench.hardware).load(1, *converter.coefficients)
        count = converter.overlap + (results * 512 // 341 + 1) * decimation
        n = np.arange(count)
        signal = sum(10 ** (level / 20) * np.exp(2j * np.pi * (TUNED + offset) / rate * n) for offset, level in wanted_tones + others)
        data = to_memory(signal, MemoryFormat.SC32)
        header = PacketHeader(hops=converter.hops(1, 0), memory_format=MemoryFormat.SC32, sample_rate=hz_to_fixed(rate)).to_bytes()
        to_software, from_software = bench.dma.to_software(0), bench.dma.from_software(0)
        to_software.start()
        from_software.start()
        from_software.send(header + data)
        received = to_software.receive()
        wanted = converter.model(Stream.from_memory(data, MemoryFormat.SC32))
        check(received, header + wanted.to_sc32(), saturated=False)
        output = as_complex(Stream.from_memory(received.data[len(header):], MemoryFormat.SC32))
        assert len(output) == converter.count(count) and abs(len(output) - results) <= 2

        stream = Flow(PacketHeader.from_bytes(received.data), count).output
        assert abs(stream.sample_rate / new - 1) < 1e-12 and stream.count == len(output)
        time = stream.seconds(np.arange(len(output)))
        assert np.allclose(np.diff(time), 1 / new, rtol=1e-6)
        exact = sum(10 ** (level / 20) * np.exp(2j * np.pi * offset * time) for offset, level in wanted_tones)
        phases = [np.angle(np.vdot(np.exp(2j * np.pi * offset * time), output)) for offset, _ in wanted_tones]
        rest = 20 * np.log10(np.sqrt(np.mean(np.abs(output - exact) ** 2)))
        dut._log.info(f"{len(output)} results. Without the wanted tones {rest:.1f} dB of full scale are left, phases {phases}")
        assert rest < -92

    await bridge(run)()


async def clock_correction(dut):
    """The samples of a radio with an oscillator that is too fast or too slow, as if it had been right: resampler, NCO, multiplier.
    All packets have the same number of results."""
    bench = await start(dut)
    rate, center, results, packets = 15_360_000, 1_575_420_000, 1024, 4
    offsets = 4.9e6, -3.3e6, 0.4e6  # of the tones, from the center

    def run():
        to_software, from_software = bench.dma.to_software(0), bench.dma.from_software(0)
        to_software.start()
        from_software.start()
        for error in (3e-4, -3e-4):  # far more than there is, so that the short signal is more than one sample too long or too short
            resampler = Resampler.between(rate * (1 + error), rate)
            n = np.arange(resampler.samples(results * packets))
            # A radio that is too fast is also tuned too high, so everything is too low by that
            signal = sum(0.25 * np.exp(2j * np.pi * (offset - center * error) / (rate * (1 + error)) * n) for offset in offsets)
            data = to_memory(signal, MemoryFormat.SC32)
            begin = Resampler.BEFORE / (rate * (1 + error))  # the time of the first result
            oscillator = Nco.tuned(center * error, rate, start_phase=center * error * begin, dither=29)
            position, outputs, lengths = resampler.start, [], set()
            for number in range(packets):
                first = position // ONE_SAMPLE // 32 * 32
                settings = Resampler(resampler.step, position - first * ONE_SAMPLE, results)
                assert (first, settings.samples(results), settings) == resampler.part(number * results, results, 32)
                mixer = oscillator.after(number * results, seed=number)
                header = PacketHeader(hops=route(resampler_hop(settings), nco_hop(mixer), complex_mult_hop(), to_software_hop(0)),
                                      memory_format=MemoryFormat.SC32, sample_rate=hz_to_fixed(rate)).to_bytes()
                part = data[8 * first:8 * (first + settings.samples(results))]
                from_software.send(header + part)
                received = to_software.receive()
                samples = resample(Stream.from_memory(part, MemoryFormat.SC32), settings, Gain())
                wanted = complex_mult(samples, nco(samples, mixer, Gain()), Gain())
                check(received, header + wanted.to_sc32(), saturated=False)
                outputs.append(as_complex(wanted))
                lengths.add(len(received.data))
                position += results * settings.step
            output = np.concatenate(outputs)
            assert len(output) == results * packets and len(lengths) == 1
            time = begin + np.arange(len(output)) / rate
            exact = sum(0.25 * np.exp(2j * np.pi * offset * time) for offset in offsets)
            rest = 20 * np.log10(np.abs(output - exact).max() / np.abs(exact).max())
            dut._log.info(f"error {error:+.0e}: {len(n)} samples give {len(output)}, the largest error is {rest:.1f} dB of the largest value")
            assert rest < -82

    await bridge(run)()
