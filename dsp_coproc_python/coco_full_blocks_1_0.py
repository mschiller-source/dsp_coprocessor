# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""dsp_coproc with one route through every block. The tests are in cocotb_dsp_coproc_1_0."""
import numpy as np
from cocotb.task import bridge
from cocotb.triggers import ClockCycles

from dsp_coproc_python.blocks_1_0 import Cfar, CoeffMemory, FirFilter, cfar_hop
from dsp_coproc_python.coco_dma_bench_1_0 import Bench, check
from dsp_coproc_python.correlator_1_0 import Correlator
from dsp_coproc_python.down_converter_1_0 import DownConverter
from dsp_coproc_python.model_1_0 import Stream, cfar
from dsp_coproc_python.packet_1_0 import Gain, MemoryFormat, PacketHeader
from dsp_coproc_python.sgdma_1_0 import Sgdma


async def every_block_waits(dut, reset):
    """A packet goes through all blocks, and software takes the results late: every block waits, and nothing is lost

    With a reset, while all blocks are full: nothing is left of that packet, and the next one is right.
    """
    bench = await Bench(dut).start(latency=70)
    rng = np.random.default_rng(bench.rng.getrandbits(32))
    count = 4000

    def send(dma) -> tuple:
        """Load the coefficients and send a packet. Returns what has to come out, and the channel it comes from."""
        unit, memory = FirFilter(bench.hardware), CoeffMemory(bench.hardware)
        converter = DownConverter(rng.uniform(-60e6, 60e6), 125e6, 1, num_dsps=unit.num_dsps, gain_i=Gain(out_shift=-1),
                                  filter_taps=np.hamming(2 * unit.num_dsps) / unit.num_dsps, output_rate=125e6 / 1.1)
        correlator = Correlator(np.exp(2j * np.pi * rng.random(20)), 7, Gain(out_shift=-3))
        detector = Cfar(1, 1, 0, distance=0)  # so there are about as many words at its output as samples at its input
        unit.load(0, *converter.coefficients)
        memory.load(1, *correlator.coefficients)
        hops = correlator.hops(1, 0, before=converter.blocks(0), then=(cfar_hop(detector),))
        header = PacketHeader(hops=hops, memory_format=MemoryFormat.SC32).to_bytes()
        data = rng.integers(-1 << 29, 1 << 29, 2 * count).astype("<i4").tobytes()
        # Its buffers take the header and a few samples. Without them the header would fill up the last block,
        # which would then wait in its header and never have samples.
        to_software = dma.to_software(0, descriptors=2, buffer_bytes=1024)
        to_software.start()
        from_software = dma.from_software(0)
        from_software.start()
        from_software.send(header + data)
        result = cfar(correlator.model(converter.model(Stream.from_sc32(data))), detector, Gain())
        assert len(result) > count / 2
        return to_software, header + result.to_sc32(), result.saturated

    sent = await bridge(send)(bench.dma)
    await ClockCycles(dut.i_clk, count)
    if reset:
        dut.i_reset.value = 1
        await ClockCycles(dut.i_clk, 5)
        dut.i_reset.value = 0
        bench.dma = await bridge(Sgdma)(bench.hardware)
        sent = await bridge(send)(bench.dma)

    def receive():
        to_software, packet, saturated = sent
        check(to_software.receive(timeout=100e-6), packet, saturated=saturated)
    await bridge(receive)()
