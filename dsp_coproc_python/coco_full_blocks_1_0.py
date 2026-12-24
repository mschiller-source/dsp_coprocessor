# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""dsp_coproc with samples waiting in every block. The tests are in cocotb_dsp_coproc_1_0."""
import numpy as np
from cocotb.task import bridge
from cocotb.triggers import ClockCycles

from dsp_coproc_python.blocks_1_0 import (FFT_0, FFT_1, Cfar, CoeffMemory, Fft, FirFilter, cfar_hop, coeff_memory_hop, fft_hop,
                                          route, to_software_hop)
from dsp_coproc_python.coco_dma_bench_1_0 import Bench, check
from dsp_coproc_python.down_converter_1_0 import DownConverter
from dsp_coproc_python.model_1_0 import Stream, cfar, fft
from dsp_coproc_python.packet_1_0 import Gain, MemoryFormat, PacketHeader
from dsp_coproc_python.sgdma_1_0 import Sgdma


async def every_block_waits(dut, reset):
    """Two packets go through all blocks, and software takes the results late: every block waits, and nothing is lost

    With a reset, while all blocks are full: nothing is left of those packets, and the next ones are right.
    """
    bench = await Bench(dut).start(latency=70)
    rng = np.random.default_rng(bench.rng.getrandbits(32))
    count = 3000
    size = 128

    def send(dma) -> list:
        """Load the coefficients and send both packets. Returns what has to come out."""
        unit, memory = FirFilter(bench.hardware), CoeffMemory(bench.hardware)
        converter = DownConverter(rng.uniform(-60e6, 60e6), 125e6, 1, num_dsps=unit.num_dsps, gain_i=Gain(out_shift=-1),
                                  filter_taps=np.hamming(2 * unit.num_dsps) / unit.num_dsps, output_rate=125e6 / 1.1)
        unit.load(0, *converter.coefficients)
        coefficients = [rng.integers(-1 << 16, 1 << 16, size) for _ in "iq"]
        memory.load(1, *coefficients)
        forward, inverse = Fft(7, shifts=(1,) * 7), Fft(7, inverse=True)
        detector = Cfar(1, 1, 0, distance=0)

        def spectrum_and_back(samples):
            return cfar(fft(fft(samples, forward, Gain()), inverse, Gain()), detector, Gain())
        hops = route(fft_hop(forward, block_id=FFT_0), coeff_memory_hop(1, size), fft_hop(inverse, block_id=FFT_1),
                     cfar_hop(detector), to_software_hop(1))
        hops[1].second_output = None  # the multiplier is in the other route
        expected = []
        for channel, (way, model) in enumerate(((converter.hops(0, 0), converter.model), (hops, spectrum_and_back))):
            header = PacketHeader(hops=way, memory_format=MemoryFormat.SC32).to_bytes()
            data = rng.integers(-1 << 29, 1 << 29, 2 * count).astype("<i4").tobytes()
            from_software = dma.from_software(channel)
            from_software.start()
            from_software.send(header + data)
            result = model(Stream.from_sc32(data))
            expected.append((header + result.to_sc32(), result.saturated))
        return expected

    expected = await bridge(send)(bench.dma)
    await ClockCycles(dut.i_clk, count)
    if reset:
        dut.i_reset.value = 1
        await ClockCycles(dut.i_clk, 5)
        dut.i_reset.value = 0
        bench.dma = await bridge(Sgdma)(bench.hardware)
        expected = await bridge(send)(bench.dma)

    def receive():
        for channel, (packet, saturated) in enumerate(expected):
            to_software = bench.dma.to_software(channel)
            to_software.start()
            check(to_software.receive(timeout=100e-6), packet, saturated=saturated)
    await bridge(receive)()
