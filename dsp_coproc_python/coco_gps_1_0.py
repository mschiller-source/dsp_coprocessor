# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""dsp_coproc finds GPS satellites in a recording, with every block of the design on one route

    NCO, multiplier, FIR (decimates by 3 to 5.12 MSPS), resampler to 4.092 MSPS, FFT, coefficient memory,
    second multiplier, inverse FFT, CFAR

The recording is in test_data, with its source and licence. The tests are in cocotb_dsp_coproc_1_0.
"""
from pathlib import Path

import cocotb
import numpy as np
from cocotb.task import bridge

from dsp_coproc_python.blocks_1_0 import CoeffMemory, FirFilter
from dsp_coproc_python.coco_dma_bench_1_0 import Bench, check
from dsp_coproc_python.coco_helpers_1_0 import output_file_path
from dsp_coproc_python.detections_1_0 import Detections
from dsp_coproc_python.gps_1_0 import BIT_CODES, L1, CodeFinder, phase_steps
from dsp_coproc_python.model_1_0 import Stream
from dsp_coproc_python.packet_1_0 import MemoryFormat, PacketHeader, hz_to_fixed

RECORDING = Path(__file__).parents[1] / "test_data" / "GPS-L1-2022-03-27_15M36_1s.sc16"
SAMPLE_RATE = 15.36e6
FORMAT = MemoryFormat.SC16
# PRN, and its carrier next to the middle of the recording in Hz
SATELLITES = ((12, -240), (32, 920), (11, 2340), (31, 4990))
ABSENT = 3


def recording(milliseconds) -> bytes:
    """The start of the recording"""
    size = FORMAT.data_bytes(round(milliseconds * 1e-3 * SAMPLE_RATE))
    with open(RECORDING, "rb") as file:
        data = file.read(size)
    assert len(data) == size, f"{RECORDING} is too short. If it is only a pointer to the file, run git lfs pull"
    return data


async def start(dut) -> Bench:
    bench = await Bench(dut).start(latency=84)  # 280 ns
    bench.registers.write_if.log.setLevel("WARNING")
    return bench


def check_codes(dut, finder, found, milliseconds) -> None:
    """One detection for each period of the code, and nothing else"""
    codes = np.rint((found.samples - found.samples[0]) / finder.PERIOD)
    late = found.samples - found.samples[0] - codes * finder.PERIOD
    dut._log.info(f"PRN {finder.prn}: {len(found)} detections in {milliseconds} ms, {np.median(found.magnitude - found.noise):.1f} dB "
                  f"over the noise, the first code starts at {found.seconds()[0] * 1e3:.3f} ms")
    assert abs(found.stream.sample_rate / (finder.PERIOD * 1000) - 1) < 1e-12
    # The Doppler shift changes the length of the code in the same ratio as the carrier. The peak is found to the sample.
    drift = -finder.carrier / L1 * finder.PERIOD * codes
    assert np.all(np.diff(codes) >= 1) and np.max(np.abs(late - drift)) <= 2
    assert 0.97 * milliseconds - 1 <= len(found) <= milliseconds + 1


class Receiver:
    """The driver of the coprocessor with everything loaded that finding these satellites takes"""

    def __init__(self, bench, finders: dict):
        self.finders = finders  # with the numbers of their coefficient sets
        FirFilter(bench.hardware).load(0, *finders[min(finders)].converter.coefficients)  # they are the same for all
        memory = CoeffMemory(bench.hardware)
        for coeff_set, finder in finders.items():
            memory.load(coeff_set, *finder.correlator.coefficients)
        self.to_software, self.from_software = bench.dma.to_software(0), bench.dma.from_software(0)
        self.to_software.start()
        self.from_software.start()

    def header(self, coeff_set) -> bytes:
        finder = self.finders[coeff_set]
        return PacketHeader(hops=finder.hops(0, coeff_set, 0), memory_format=FORMAT, sample_rate=hz_to_fixed(SAMPLE_RATE),
                            tag=finder.prn).to_bytes(align=16)


async def find(receiver, coeff_set, data) -> tuple:
    """Sends the samples in one packet. Returns the detections, and what the detector had at its input. It checks every bit."""
    finder, header = receiver.finders[coeff_set], receiver.header(coeff_set)
    sender = cocotb.start_soon(bridge(receiver.from_software.send)(header, data))
    received = await bridge(receiver.to_software.receive)()
    await sender
    correlation = finder.correlation(Stream.from_memory(data, FORMAT))
    result = finder.detect(correlation)
    check(received, header + result.to_sc32(), saturated=result.saturated)
    return Detections.from_packet(received), correlation


async def one_satellite(dut, coeff_set, milliseconds):
    """A few periods of the code of one satellite"""
    bench = await start(dut)
    finder = CodeFinder(*SATELLITES[coeff_set])
    receiver = await bridge(Receiver)(bench, {coeff_set: finder})
    found, _ = await find(receiver, coeff_set, recording(milliseconds))
    check_codes(dut, finder, found, milliseconds)


async def absent_satellite(dut, milliseconds):
    """No detection for a satellite that is not in the recording"""
    bench = await start(dut)
    receiver = await bridge(Receiver)(bench, {0: CodeFinder(ABSENT, 0)})
    found, _ = await find(receiver, 0, recording(milliseconds))
    assert len(found) == 0 and found.num_samples > 0.99 * milliseconds * CodeFinder.PERIOD


async def whole_recording(dut, milliseconds, others):
    """One satellite in one packet for as long as the recording goes, and then the others in turn

    Every period of the code is found, and the bits of the data show. For the others the same samples go through the same
    blocks again. Only the header changes: it has another coefficient set and another carrier.
    """
    bench = await start(dut)
    receiver = await bridge(Receiver)(bench, {number: CodeFinder(*satellite) for number, satellite in enumerate(SATELLITES)})
    finder = receiver.finders[0]
    found, correlation = await find(receiver, 0, recording(milliseconds))
    codes, steps = phase_steps(found)
    shown = slice(0, 5 * finder.PERIOD)
    np.savez_compressed(output_file_path("gps.npz"), prn=finder.prn, samples=found.samples, magnitude=found.magnitude,
                        noise=found.noise, threshold=finder.detector.alpha_steps / 256, codes=codes, steps=steps, period=finder.PERIOD,
                        output=(correlation.i[shown] + 1j * correlation.q[shown]) / (1 << 31), milliseconds=milliseconds)
    check_codes(dut, finder, found, milliseconds)
    flips = codes[np.abs(steps) > 90]
    dut._log.info(f"the phase turns by 180 degrees at the codes {flips.tolist()}")
    assert len(flips) >= milliseconds / BIT_CODES / 4 and len(set((flips % BIT_CODES).tolist())) == 1
    for coeff_set in range(1, len(SATELLITES)):
        found, _ = await find(receiver, coeff_set, recording(others))
        check_codes(dut, receiver.finders[coeff_set], found, others)
