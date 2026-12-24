# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""dsp_coproc as a pulse compressor with a detector behind it: samples go in, and a list of echoes comes out

The correlator of coco_lfm_1_0 and the CFAR on one route. The test writes a file, before it checks anything,
and run.py draws it with plot_detections_1_0. It is in cocotb_dsp_coproc_1_0: a top level can have only one
module of tests.
"""
import numpy as np
from cocotb.task import bridge

from dsp_coproc_python.blocks_1_0 import Cfar, CoeffMemory, cfar_hop
from dsp_coproc_python.coco_dma_bench_1_0 import check
from dsp_coproc_python.coco_helpers_1_0 import output_file_path
from dsp_coproc_python.coco_lfm_1_0 import HAMMING, LENGTH, PULSE, SAMPLE_RATE, as_complex, start
from dsp_coproc_python.correlator_1_0 import Correlator
from dsp_coproc_python.detections_1_0 import Detections
from dsp_coproc_python.model_1_0 import Stream, cfar, cfar_crossings
from dsp_coproc_python.packet_1_0 import Gain, MemoryFormat, PacketHeader, hz_to_fixed
from dsp_coproc_python.samples_1_0 import to_memory

FRAMES = 5
NOISE = 0.1
# First sample, power to that of the noise in each sample in dB, phase in degrees. Two are close to each other,
# and a weak one is next to a strong one.
ECHOES = ((2500, -8, 30), (2520, -8, -100), (7000, -3, 170), (7300, -20, 75), (13000, -18, -45))


async def echoes_to_detections(dut):
    """Every echo gives one detection, at its time, and with its phase"""
    bench = await start(dut)
    rng = np.random.default_rng(3)  # always the same, for the plot
    settings = Cfar(Cfar.alpha_for(1e-6, 128), 64, 64, 8, 8, distance=6)

    def run():
        correlator = Correlator(PULSE * HAMMING, gain=Gain(out_shift=-11))
        CoeffMemory(bench.hardware).load(1, *correlator.coefficients)
        count = FRAMES * correlator.new_samples
        samples = (rng.normal(size=count) + 1j * rng.normal(size=count)) * NOISE / 2 ** 0.5
        for begin, ratio, phase in ECHOES:
            samples[begin:begin + LENGTH] += NOISE * 10 ** (ratio / 20) * np.exp(1j * np.radians(phase)) * PULSE
        data = to_memory(samples, MemoryFormat.SC16)
        given = Stream.from_memory(data, MemoryFormat.SC16)
        header = PacketHeader(hops=correlator.hops(1, 0, then=(cfar_hop(settings),)),
                              sample_rate=hz_to_fixed(SAMPLE_RATE)).to_bytes()
        to_software, from_software = bench.dma.to_software(0), bench.dma.from_software(0)
        to_software.start()
        from_software.start()
        from_software.send(header + data)
        received = to_software.receive()

        # The output of the correlator does not come to software here. Its model is exact, as other tests show, and
        # the detections would not be the same as those of the model if it were not.
        compressed = correlator.model(given)
        found = Detections.from_packet(received)
        _, _, noise, crossing = cfar_crossings(compressed, settings)
        peaks = [begin + LENGTH - 1 for begin, _, _ in ECHOES]
        np.savez_compressed(output_file_path("detections.npz"), sample_rate=SAMPLE_RATE, given=as_complex(given),
                            output=as_complex(compressed), threshold=noise / 4096 + settings.alpha_steps / 256,
                            crossing=crossing, samples=found.samples, magnitude=found.magnitude, noise=found.noise,
                            phase=found.phase, peaks=peaks, ratios=[ratio for _, ratio, _ in ECHOES],
                            phases=[phase for _, _, phase in ECHOES], length=LENGTH)
        check(received, header + cfar(compressed, settings, Gain()).to_sc32())
        for sample, magnitude, noise, phase in zip(found.samples, found.magnitude, found.noise, found.phase):
            dut._log.info(f"detection at {sample}: {magnitude:.2f} dB, noise {noise:.2f} dB, {phase:.1f} degrees")
        dut._log.info(f"{np.count_nonzero(crossing)} samples above the threshold, {len(found)} detections, {len(received.data)} bytes "
                      f"for {len(data)} bytes of samples")
        assert found.samples.tolist() == peaks and found.num_samples == count and not found.error
        assert np.allclose(found.seconds(correlator) * SAMPLE_RATE, [begin for begin, _, _ in ECHOES])
        for (_, _, phase), measured in zip(ECHOES, found.phase):
            assert abs((measured - phase + 180) % 360 - 180) < 12

    await bridge(run)()
