# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""dsp_coproc as a down converter, from memory to memory. The tests are in cocotb_dsp_coproc_1_0."""
import numpy as np
from cocotb.task import bridge
from cocotb.triggers import ClockCycles

from dsp_coproc_python.blocks_1_0 import FirFilter, fir_hop, route, to_software_hop
from dsp_coproc_python.coco_dma_bench_1_0 import Bench, check
from dsp_coproc_python.coco_helpers_1_0 import output_file_path
from dsp_coproc_python.coco_lfm_1_0 import as_complex
from dsp_coproc_python.down_converter_1_0 import DownConverter
from dsp_coproc_python.model_1_0 import Stream, fir
from dsp_coproc_python.packet_1_0 import Gain, MemoryFormat, PacketHeader, hz_to_fixed
from dsp_coproc_python.samples_1_0 import to_memory

SAMPLE_RATE = 125e6
TUNED = 17.3e6
# Around the tuned frequency: (Hz, dB to full scale). The band that is kept is 7.0 MHz wide.
WANTED = ((0.6e6, -80), (-1.3e6, -90))
OTHERS = ((5.2e6, -8), (-39.4e6, -8))


async def start(dut) -> Bench:
    bench = await Bench(dut).start(latency=70)  # 280 ns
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
        for coeff_set, decimation in enumerate((1, 2, 7, 16)):
            converter = DownConverter(rng.uniform(-60e6, 60e6), SAMPLE_RATE, decimation, num_dsps=unit.num_dsps,
                                      filter_taps=np.hamming(2 * unit.num_dsps * decimation) / unit.num_dsps / decimation,
                                      gain_i=Gain(out_shift=-1), gain_q=Gain(out_gain=100000))
            unit.load(coeff_set, *converter.coefficients)
            new = 60 * decimation
            count = converter.taps + 3 * new
            signal = (rng.normal(size=count) + 1j * rng.normal(size=count)) * 0.1

            def convert(begin, end):
                header = PacketHeader(hops=converter.hops(coeff_set, 0, start=begin), memory_format=MemoryFormat.SC32).to_bytes()
                data = to_memory(signal[begin:end], MemoryFormat.SC32)
                from_software.send(header + data)
                received = to_software.receive()
                wanted = converter.model(Stream.from_memory(data, MemoryFormat.SC32), start=begin)
                check(received, header + wanted.to_sc32(), saturated=wanted.saturated)
                assert len(wanted) == (end - begin - converter.taps) // decimation
                return received.data[len(header):]
            parts = [convert(begin, begin + converter.taps + new) for begin in range(0, count - converter.taps, new)]
            assert len(parts) == 3 and b"".join(parts) == convert(0, count)

    await bridge(run)()


async def late_software(dut):
    """Software takes the results late: the filter waits, and nothing is lost"""
    bench = await start(dut)
    rng = np.random.default_rng(bench.rng.getrandbits(32))
    header = PacketHeader(hops=route(fir_hop(0), to_software_hop(0)), memory_format=MemoryFormat.SC32).to_bytes()
    data = rng.integers(-1 << 30, 1 << 30, 2 * 2000).astype("<i4").tobytes()

    def send():
        unit = FirFilter(bench.hardware)
        half = rng.integers(-1 << 15, 1 << 15, unit.num_dsps)
        unit.load(0, 1, half)
        from_software = bench.dma.from_software(0)
        from_software.start()
        from_software.send(header + data)
        return fir(Stream.from_memory(data, MemoryFormat.SC32), half, 1, 0, Gain(), Gain())

    def receive(wanted):
        to_software = bench.dma.to_software(0)
        to_software.start()
        check(to_software.receive(timeout=0.001), header + wanted.to_sc32(), saturated=wanted.saturated)
    wanted = await bridge(send)()
    await ClockCycles(dut.i_clk, 3000)
    await bridge(receive)(wanted)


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
        time = converter.input_time(np.arange(results)) / SAMPLE_RATE
        exact = sum(10 ** (level / 20) * np.exp(2j * np.pi * offset * time) for offset, level in WANTED)
        rest = 20 * np.log10(np.sqrt(np.mean(np.abs(output - exact) ** 2)))
        dut._log.info(f"without the wanted tones {rest:.1f} dB of full scale are left")
        for offset, level in WANTED:
            tone = np.exp(2j * np.pi * offset * time)
            measured = 20 * np.log10(abs(np.vdot(tone, output)) / len(tone))
            dut._log.info(f"{offset / 1e6:+.1f} MHz: {measured:.2f} dB of full scale, {level} dB went in")
            assert abs(measured - level) < 0.1
            assert abs(np.angle(np.vdot(tone, output))) < 0.01, "input_time is wrong"  # half a sample is 0.015 or more
        assert rest < -95

    await bridge(run)()
