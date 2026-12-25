# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""dsp_coproc as a correlator of full size: pulse compression of an LFM pulse, from memory to memory

The pulse has 4096 samples and the frames 8192. The output is compared with model_1_0 bit for bit, and
its quality with the same in double precision. Each test writes a file, before it
checks anything, and run.py draws them with plot_correlator_1_0.
The tests are in cocotb_dsp_coproc_1_0: a top level can have only one module of tests.
"""
import cocotb
import numpy as np
from cocotb.task import bridge
from cocotb.triggers import FallingEdge
from cocotb.utils import get_sim_time

from dsp_coproc_python.blocks_1_0 import CoeffMemory
from dsp_coproc_python.coco_dma_bench_1_0 import Bench, check
from dsp_coproc_python.coco_helpers_1_0 import output_file_path
from dsp_coproc_python.correlator_1_0 import Correlator, lfm, response
from dsp_coproc_python.model_1_0 import Stream
from dsp_coproc_python.packet_1_0 import Gain, MemoryFormat, PacketHeader, hz_to_fixed
from dsp_coproc_python.samples_1_0 import to_memory

LENGTH = 4096
SAMPLE_RATE = 125e6
PULSE = lfm(LENGTH, 0.8)  # 100 MHz
HAMMING = np.hamming(LENGTH)
ONE = 1 << 31
# To the peak, in dB. With 24 and 32 bits the rounding inside the blocks is all there is.
LARGEST_ERROR = {MemoryFormat.SC16: -80, MemoryFormat.SC18: -91, MemoryFormat.SC24: -98, MemoryFormat.SC32: -98}


def db(ratio) -> float:
    return float(20 * np.log10(np.abs(ratio)))


def as_complex(stream) -> np.ndarray:
    """Full scale is 1"""
    return (stream.i + 1j * stream.q) / ONE


class CorrelatorBench:
    """Loads the reference and sends packets through the route. Make and use it in a bridge."""

    def __init__(self, bench, window, out_shift):
        self.log = bench.dut._log
        self.correlator = Correlator(PULSE * window, gain=Gain(out_shift=out_shift))
        memory = CoeffMemory(bench.hardware)
        begin = get_sim_time("us")
        memory.load(1, *self.correlator.coefficients)
        self.log.info(f"coefficients loaded in {get_sim_time('us') - begin:.0f} us")
        self.to_software = bench.dma.to_software(0)
        self.from_software = bench.dma.from_software(0)
        self.to_software.start()
        self.from_software.start()

    def run(self, samples, memory_format) -> tuple:
        """(input, output, a function that compares the output with the model)"""
        header = PacketHeader(hops=self.correlator.hops(1, 0), memory_format=memory_format,
                              sample_rate=hz_to_fixed(SAMPLE_RATE)).to_bytes()
        data = to_memory(samples, memory_format)
        given = Stream.from_memory(data, memory_format)
        expected = self.correlator.model(given)
        data_out, saturated = expected.to_memory(memory_format)
        begin = get_sim_time("us")
        self.from_software.send(header + data)
        received = self.to_software.receive()
        self.log.info(f"{len(samples)} samples from memory to memory in {get_sim_time('us') - begin:.0f} us")

        def compare():
            assert not saturated
            check(received, header + data_out)
        return as_complex(given), as_complex(Stream.from_memory(received.data[len(header):], memory_format)), compare


async def start(dut) -> Bench:
    bench = await Bench(dut).start(latency=92)  # 280 ns
    bench.registers.write_if.log.setLevel("WARNING")  # loading a set takes 16384 writes
    return bench


async def one_echo(dut, window, formats):
    """An echo without noise shows the arithmetic: position, width and sidelobes are those of the theory"""
    bench = await start(dut)

    def run():
        correlator = CorrelatorBench(bench, window, out_shift=-7)
        begin = 2000
        samples = np.zeros(3 * correlator.correlator.new_samples, complex)
        samples[begin:begin + LENGTH] = 0.7 * PULSE
        peak = begin + LENGTH - 1
        results = dict(sample_rate=SAMPLE_RATE, peak=peak)
        outputs = []
        for memory_format in formats:
            given, output, compare = correlator.run(samples, memory_format)
            ideal = correlator.correlator.ideal(given)
            # The twiddle factors are 1 - 2**-17 at most, so there is a very small loss. The rest is noise.
            gain = np.vdot(ideal, output) / np.vdot(ideal, ideal)
            error = output - gain * ideal
            outputs.append((memory_format, output, compare, ideal, gain, error))
            name = memory_format.name.lower()
            results.update({f"{name}_output": output, f"{name}_error": error, "sidelobe": response(ideal)["sidelobe"]})
        np.savez_compressed(output_file_path("correlator.npz"), **results)

        for memory_format, output, compare, ideal, gain, error in outputs:
            compare()
            measured, wanted = response(output), response(ideal)
            largest = db(np.max(np.abs(error)) / np.max(np.abs(ideal)))
            dut._log.info(f"{memory_format.sample_bits // 2} bit samples: peak at {measured['position']:.2f}, "
                          f"{measured['width']:.2f} samples wide, sidelobes {measured['sidelobe']:.2f} dB, "
                          f"in theory {wanted['sidelobe']:.2f} dB, gain {db(gain):.4f} dB, "
                          f"largest error {largest:.1f} dB")
            assert int(np.argmax(np.abs(output))) == peak
            assert abs(measured["position"] - peak) < 0.1
            assert abs(measured["width"] - wanted["width"]) < 0.1
            assert abs(measured["sidelobe"] - wanted["sidelobe"]) < 0.02
            assert abs(db(gain)) < 0.002
            assert largest < LARGEST_ERROR[memory_format]

    await bridge(run)()


async def echoes_in_noise(dut):
    """Echoes far below the noise come out of it by as much as the theory says, at the full rate"""
    bench = await start(dut)
    rng = np.random.default_rng(1)  # always the same, for the plot
    beats = []
    echoes = {3000: -10, 9000: -15, 16000: -20}  # first sample: dB to the noise, in each sample
    frames, noise = 6, 0.1

    def run():
        correlator = CorrelatorBench(bench, HAMMING, out_shift=-11)  # more: the echoes are weak
        new_samples = correlator.correlator.new_samples
        count = frames * new_samples
        samples = (rng.normal(size=count) + 1j * rng.normal(size=count)) * noise / 2 ** 0.5
        for begin, ratio in echoes.items():
            samples[begin:begin + LENGTH] += noise * 10 ** (ratio / 20) * PULSE
        beats.clear()
        given, output, compare = correlator.run(samples, MemoryFormat.SC16)

        level = np.abs(output)
        peaks = [begin + LENGTH - 1 for begin in echoes]
        quiet = np.ones(count, bool)
        quiet[:LENGTH] = False  # until the reference is full of noise
        for peak in peaks:
            quiet[peak - 200:peak + 200] = False
        floor = np.sqrt(np.mean(level[quiet] ** 2))
        gain = 10 * np.log10(np.sum(HAMMING) ** 2 / np.sum(HAMMING ** 2))  # 10 log10(4096) without the window
        np.savez_compressed(output_file_path("correlator.npz"), sample_rate=SAMPLE_RATE, given=given, output=output,
                            floor=floor, noise=noise, peaks=peaks, ratios=list(echoes.values()), gain=gain, length=LENGTH)
        compare()
        for peak, ratio in zip(peaks, echoes.values()):
            after = db(level[peak] / floor)
            dut._log.info(f"echo at {peak - LENGTH + 1}: {ratio} dB before, {after:.1f} dB after, "
                          f"in theory {ratio + gain:.1f} dB")
            assert peak - 50 + int(np.argmax(level[peak - 50:peak + 50])) == peak
            assert abs(after - ratio - gain) < 2
        assert np.max(level[quiet]) < np.min(level[peaks])

        # From the first sample that comes from the first frame to that of the last frame
        header = len(beats) - count // 4
        clocks = (beats[header + (frames - 1) * new_samples // 4] - beats[header]) / bench.flow_clock_ns / (frames - 1)
        dut._log.info(f"{new_samples} samples every {clocks:.0f} clocks: "
                      f"{new_samples / clocks * 1000 / bench.flow_clock_ns:.1f} MSPS")
        assert abs(clocks - 8192) < 20

    async def watch():
        while True:
            await FallingEdge(dut.i_clk)
            if dut.m_axi_wvalid.value == 1 and dut.m_axi_wready.value == 1 and dut.m_axi_wstrb.value == 0xFFFF:
                beats.append(get_sim_time("ns"))

    watcher = cocotb.start_soon(watch())
    await bridge(run)()
    watcher.cancel()
