# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""flow_1_0 against the simulated dsp_coproc: signals come out at the time and the frequency that it says

The tests are in cocotb_dsp_coproc_1_0.
"""
from fractions import Fraction

import numpy as np
from cocotb.task import bridge

from dsp_coproc_python.blocks_1_0 import (COEFF_MEMORY, COMPLEX_MULT_1, FFT_0, FFT_1, NCO, Cfar, CoeffMemory, Fft, FirFilter, Nco,
                                          Resampler, cfar_hop, coeff_memory_hop, complex_mult_hop, fft_hop, fir_hop, nco_hop,
                                          resampler_hop, route, to_software_hop)
from dsp_coproc_python.coco_dma_bench_1_0 import Bench, refused
from dsp_coproc_python.correlator_1_0 import Correlator
from dsp_coproc_python.detections_1_0 import Detections
from dsp_coproc_python.fir_coefficients_1_0 import low_pass, quantize_fir
from dsp_coproc_python.flow_1_0 import PICOSECONDS, Flow
from dsp_coproc_python.model_1_0 import Stream
from dsp_coproc_python.packet_1_0 import Destination, Gain, MemoryFormat, PacketHeader, Tsf, Tsi, hz_to_fixed
from dsp_coproc_python.samples_1_0 import to_memory
from dsp_coproc_python.tracker_1_0 import Correlator as Correlation
from dsp_coproc_python.tracker_1_0 import Tracker, TrackerChannel, tracker_hop

RATE = 122.88e6
CENTER = 1.5e9


def random_front(rng, unit) -> tuple:
    """Any of the blocks that change the rate or the frequency

    Returns the hops, the sample rate behind them, how far the center moves in Hz, and the phase of the oscillator in turns.
    """
    hops, rate, moved, phase = [], RATE, 0.0, 0.0
    if rng.random() < 0.7:
        frequency, phase = rng.uniform(-50e6, 50e6), rng.random()
        oscillator = Nco.tuned(-frequency, RATE, start_phase=phase)
        moved = -((oscillator.phase_step + (1 << 47)) % (1 << 48) - (1 << 47)) * RATE / (1 << 48)
        hops += [nco_hop(oscillator), complex_mult_hop()]
    if rng.random() < 0.7:
        decimation, coeff_set = int(rng.integers(1, 17)), int(rng.integers(unit.num_sets))
        # The simulated FIR is short: for more attenuation it has no pass band without decimation
        half, shift = quantize_fir(low_pass(decimation, unit.num_dsps, attenuation=50), decimation, unit.num_dsps)
        unit.load(coeff_set, decimation, half, shift)
        # The hardware puts the decimation and the number of DSPs there
        hops.append(fir_hop(coeff_set, decimation=int(rng.integers(256)), num_dsps=int(rng.integers(1 << 16))))
        rate /= decimation
    if rng.random() < 0.7 or not hops:
        ratio = rng.uniform(1, 3)
        hops.append(resampler_hop(Resampler.between(ratio, 1, start=rng.uniform(0, 5))))
        rate /= ratio
    return hops, rate, moved, phase


class Link:
    """A DMA channel each way"""

    def __init__(self, bench):
        self.to_software, self.from_software = bench.dma.to_software(0), bench.dma.from_software(0)
        self.to_software.start()
        self.from_software.start()

    def transfer(self, hops, signal, **fields) -> tuple:
        """Sends a packet through these blocks. Returns the packet that comes back, and its samples."""
        header = PacketHeader(hops=route(*hops, to_software_hop(0)), memory_format=MemoryFormat.SC32, sample_rate=hz_to_fixed(RATE),
                              frequency=hz_to_fixed(CENTER), num_samples=len(signal), **fields).to_bytes(align=16)
        self.from_software.send(header + to_memory(signal, MemoryFormat.SC32))
        received = self.to_software.receive()
        assert not received.error and not received.saturated and len(received.data) >= len(header)
        return received, Stream.from_memory(received.data[len(header):], MemoryFormat.SC32)


async def times_of_tones(dut, count):
    """A tone comes out with the phase, the frequency and the number of samples that Flow says, on random routes"""
    bench = await Bench(dut).start()
    rng = np.random.default_rng(bench.rng.getrandbits(32))

    def run():
        unit, link = FirFilter(bench.hardware), Link(bench)
        for _ in range(count):
            hops, rate, moved, phase = random_front(rng, unit)
            samples = int(rng.integers(6000, 7000))
            seconds, fraction = int(rng.integers(1 << 31)), int(rng.integers(PICOSECONDS))
            offset = rng.choice((-1, 1)) * rng.uniform(0.08, 0.15) * rate
            signal = 0.4 * np.exp(2j * np.pi * ((moved + offset) * np.arange(samples) / RATE + 0.1))
            received, result = link.transfer(hops, signal, tsi=Tsi.UTC, tsf=Tsf.PICOSECONDS, time_integer=seconds,
                                             time_fraction=fraction)
            stream = Flow(PacketHeader.from_bytes(received.data)).output
            assert stream.count == len(result) > 50, f"{stream.count} results, not {len(result)}"
            assert abs(stream.center_frequency - CENTER - moved) < 1e-5 and abs(stream.sample_rate / rate - 1) < 1e-12
            output = result.i + 1j * result.q
            numbers = np.arange(len(output))
            exact = np.exp(2j * np.pi * ((CENTER + moved + offset - stream.center_frequency) * stream.seconds(numbers) + 0.1 + phase))
            product = np.vdot(exact, output)
            alike = abs(product) / np.linalg.norm(exact) / np.linalg.norm(output)
            error = np.angle(product) / (2 * np.pi * offset) * rate  # in samples of the output
            dut._log.info(f"blocks {[hop.block_id for hop in hops]}: {len(output)} results at {stream.sample_rate / 1e6:.6f} MSPS, "
                          f"the first one {stream.first_time * 1e9:.3f} ns after the packet, {error:.5f} samples of error")
            assert alike > 0.9999 and abs(error) < 0.001, f"the times are wrong: {alike} {error}"
            assert abs(np.diff(stream.seconds(numbers)) * stream.sample_rate - 1).max() < 1e-6
            for number in (0, len(output) - 1):
                whole, picoseconds = stream.timestamp(number)
                later = (whole - seconds) + (picoseconds - fraction) / PICOSECONDS
                assert 0 <= picoseconds < PICOSECONDS and abs(later - stream.seconds(number)) < 1e-12

    await bridge(run)()


async def times_of_echoes(dut, count):
    """Pulses that start between two samples of the input: the detections and the peaks have the times of their starts"""
    bench = await Bench(dut).start()
    rng = np.random.default_rng(bench.rng.getrandbits(32))

    def run():
        unit, memory, link = FirFilter(bench.hardware), CoeffMemory(bench.hardware), Link(bench)
        for _ in range(count):
            hops, rate, moved, _ = random_front(rng, unit)
            samples, length = 7000, 24
            # The first packet is only for the part of the signal that comes out
            received, _ = link.transfer(hops, np.zeros(samples, complex))
            before = Flow(PacketHeader.from_bytes(received.data)).output

            def pulse(position):
                """LFM over 40 % of the output rate, position in its samples"""
                inside = (position >= -0.5) & (position < length - 0.5)
                return inside * np.exp(0.4j * np.pi / length * (position - (length - 1) / 2) ** 2)
            correlator = Correlator(pulse(np.arange(length)), 7, Gain(out_shift=-3))
            memory.load(2, *correlator.coefficients)
            step = RATE / rate
            last = before.count - 40.0  # far enough apart that the detector does not make one group of two pulses
            starts = before.input_time(0) + np.array([5.0, (5 + last) / 2, last]) * step + rng.uniform(0, step, 3)
            assert (last - 5) / 2 > length + 1
            time = np.arange(samples)
            signal = 0.4 * sum(pulse((time - start) / step) for start in starts) * np.exp(2j * np.pi * moved / RATE * time)
            detector = Cfar(Cfar.alpha_for(1e-9, 32), 16, 16, 4, 4, smallest=-60, distance=length)
            received, _ = link.transfer(correlator.hops(2, 0, before=hops, then=(cfar_hop(detector),))[:-1], signal)
            found = Detections.from_packet(received)
            strongest = np.sort(np.argsort(found.magnitude)[-3:])
            late = found.seconds()[strongest] * RATE - starts
            dut._log.info(f"blocks {[hop.block_id for hop in hops]}, {step:.3f} input samples for each at the output: {late / step} late")
            assert found.stream.count == found.num_samples and abs(found.stream.sample_rate / rate - 1) < 1e-12
            assert np.max(np.abs(late)) < 0.75 * step

    await bridge(run)()


async def calculated_flows(dut):
    """What Flow says about spectra, clocks and several ends, and the routes it refuses. Without the hardware."""
    header = dict(sample_rate=hz_to_fixed(1e6), frequency=hz_to_fixed(10e6), num_samples=1000)

    def flow(*hops, **fields) -> Flow:
        return Flow(PacketHeader(hops=route(*hops, to_software_hop(1)), **{**header, **fields}))

    # A spectrum: frames of 64 that move on by 48
    stream = flow(fft_hop(Fft(6, overlap=16))).output
    assert (stream.frames, stream.count, stream.frame_rate, stream.bin_width) == (21, 21 * 64, 1e6 / 48, 1e6 / 64)
    assert stream.input_time([0, 63, 64, 128]).tolist() == [-16, -16, 32, 80]
    assert stream.frequency([0, 1, 31, 32, 63, 64]).tolist() == [10e6 + k * 15625 for k in (0, 1, 31, -32, -1, 0)]
    centered = flow(fft_hop(Fft(6, output_centered=True, first=30, count=4))).output
    assert centered.count == 16 * 4 and centered.frequency([0, 2, 3, 4]).tolist() == [10e6 + k * 15625 for k in (-2, 0, 1, -2)]
    assert centered.input_time([3, 4]).tolist() == [0, 64]
    # The numbers of numpy without a sign, and those too small for the size of the FFT
    assert stream.frequency(np.array([33], np.uint8)).tolist() == [10e6 - 31 * 15625]
    large = flow(fft_hop(Fft(13))).output
    assert large.frequency(np.uint8(3)) == 10e6 + 3e6 / 8192 and large.input_time(np.uint8(3)) == 0

    # Overlap/save with a filter that is late by less than the overlap
    pair = fft_hop(Fft(6, overlap=16)), fft_hop(Fft(6, inverse=True, first=16), block_id=FFT_1)
    stream = flow(*pair).output
    assert (stream.first, stream.step, stream.count) == (0, 1, 21 * 48)
    filtered = pair[0], coeff_memory_hop(0, 64, delay=9), complex_mult_hop(), pair[1]
    assert flow(*filtered).output.first == -9
    # In the time domain the same coefficients are a window
    assert flow(coeff_memory_hop(0, 64, delay=9), complex_mult_hop()).output.first == 0

    # Two packets from software that meet in a multiplier, the other one behind an FFT. Both have the same times.
    for entry in (Destination(1), Destination(1, True)):
        hops = route(fft_hop(Fft(6)), complex_mult_hop(), cfar_hop(Cfar(1)), to_software_hop(0))
        hops[0].first_output = Destination(1, not entry.second_input)
        met = Flow(PacketHeader(hops=hops, entry=entry, **header))
        assert (met.output.count, met.output.seconds(70), met.output.center_frequency) == (1000, 70e-6, None)
        assert FFT_0 not in met.inputs

    # Numbers of numpy in the header
    late = {name: np.int64(value) for name, value in dict(sample_rate=hz_to_fixed(122_880_000), time_integer=5, num_samples=1000).items()}
    stream = flow(resampler_hop(Resampler.between(122.88, 20.46)), tsi=Tsi.UTC, tsf=Tsf.PICOSECONDS, **late).output
    assert stream.sample_rate == 20.46e6 and stream.timestamp(3) == (5, round((17 + 3 * Fraction(12288, 2046)) / 122_880_000 * PICOSECONDS))

    # Clocks. The time of the header can be a sample count, and the seconds go on where the picoseconds end.
    late = dict(tsi=Tsi.GPS, time_integer=(1 << 32) - 1)
    stream = flow(resampler_hop(Resampler.between(3, 1)), tsf=Tsf.SAMPLE_COUNT, time_fraction=999_980, **late).output
    assert stream.timestamp() == ((1 << 32) - 1, 999_997_000_000) and stream.timestamp(1) == (1 << 32, 0)
    stream = flow(resampler_hop(Resampler.between(3, 1)), tsf=Tsf.PICOSECONDS, time_fraction=PICOSECONDS - 1, **late).output
    assert stream.timestamp(np.int32(5)) == (1 << 32, 31_999_999)
    refused(ValueError, flow(resampler_hop(Resampler.between(3, 1)), tsf=Tsf.FREE_RUNNING, **late).output.timestamp)
    refused(ValueError, flow(cfar_hop(Cfar(1))).output.timestamp)
    assert flow(cfar_hop(Cfar(1)), num_samples=0).output.count is None
    refused(ValueError, lambda: flow(cfar_hop(Cfar(1)), sample_rate=0).output.sample_rate)
    assert flow(cfar_hop(Cfar(1)), sample_rate=0).output.input_time(7) == 7

    # The ends of the records of the tracking block count the samples at its input
    satellite = TrackerChannel.tuned(1000, 0, 0.2e6, 0, 0.5e6, length=1023, base_a=0, base_b=0, correlators=(Correlation(0),))
    stream = flow(resampler_hop(Resampler.between(2, 1)), tracker_hop(Tracker((satellite,)))).output
    assert (stream.sample_rate, stream.step) == (0.5e6, 2) and stream.input_time(100) - stream.input_time(0) == 200

    # The oscillator behind a decimation turns more slowly at the input. A chirp has no center.
    slow = fir_hop(0, decimation=10, num_dsps=4), nco_hop(Nco.tuned(Fraction(1, 4), 1)), complex_mult_hop()
    assert flow(*slow).output.center_frequency == 10e6 - 25e3
    chirp = nco_hop(Nco(1 << 40, step_growth=5)), complex_mult_hop()
    assert flow(*chirp).output.center_frequency is None
    refused(ValueError, flow(*chirp, fft_hop(Fft(6))).output.frequency, 0)

    # Both outputs of the NCO to software
    hops = [nco_hop(Nco()), to_software_hop(0), to_software_hop(1)]
    hops[0].first_output, hops[0].second_output = Destination(1), Destination(2)
    both = Flow(PacketHeader(hops=hops, **header))
    assert set(both.outputs) == {0, 1} and both.inputs[NCO] == both.outputs[0] == both.outputs[1]
    refused(ValueError, lambda: both.output)

    def inverse(**settings):
        return fft_hop(Fft(**{"size_log2": 6, "inverse": True, **settings}), block_id=FFT_1)

    for wrong in ((fir_hop(0),),  # no decimation
                  (to_software_hop(99),),
                  (pair[1],),
                  (pair[0], fft_hop(Fft(6), block_id=FFT_1)),
                  (pair[0], cfar_hop(Cfar(1)), resampler_hop(Resampler(1 << 56))),
                  (pair[0], nco_hop(Nco()), complex_mult_hop(block_id=COMPLEX_MULT_1)),
                  (pair[0], inverse()),  # sends all samples of frames that overlap
                  (pair[0], inverse(first=16, overlap=16)),
                  (pair[0], inverse(size_log2=7)),
                  (fft_hop(Fft(6, count=8)), inverse()),
                  (fft_hop(Fft(6, output_centered=True)), inverse())):
        refused(ValueError, flow, *wrong)
    # Two streams of different delay at a multiplier
    hops = [nco_hop(Nco()), resampler_hop(Resampler(1 << 56)), complex_mult_hop(), to_software_hop(0)]
    hops[0].first_output, hops[0].second_output = Destination(1), Destination(2, True)
    hops[1].first_output, hops[2].first_output = Destination(2), Destination(3)
    refused(ValueError, Flow, PacketHeader(hops=hops))
    assert {COEFF_MEMORY, FFT_0} <= set(flow(*filtered).inputs)
