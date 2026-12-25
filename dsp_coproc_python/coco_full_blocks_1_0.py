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


def send_through_all(bench, rng, count, buffer_bytes=1024, descriptors=2) -> tuple:
    """Loads the coefficients and sends a packet. Returns the channel it comes back from, what has to come out, and if it saturates."""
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
    to_software = bench.dma.to_software(0, descriptors=descriptors, buffer_bytes=buffer_bytes)
    to_software.start()
    from_software = bench.dma.from_software(0)
    from_software.start()
    from_software.send(header + data)
    result = cfar(correlator.model(converter.model(Stream.from_sc32(data))), detector, Gain())
    return to_software, header + result.to_sc32(), result.saturated


def receive_from_all(to_software, packet, saturated) -> None:
    check(to_software.receive(timeout=100e-6), packet, saturated=saturated)


async def resets_at_any_time(dut):
    """A reset of one clock or more while a packet is somewhere in the blocks. Nothing is left of it, and the next one is right."""
    bench = await Bench(dut).start(latency=40)
    rng = np.random.default_rng(bench.rng.getrandbits(32))
    for _ in range(8):
        await bridge(send_through_all)(bench, rng, 1500)
        await ClockCycles(bench.flow_clock, int(rng.integers(1, 3000)))
        await bench.reset(int(rng.choice((1, 1, 2, 5))), with_memory=True)
        await bridge(receive_from_all)(*await bridge(send_through_all)(bench, rng, int(rng.integers(100, 600)), descriptors=6))
        await bench.reset(with_memory=True)


async def every_block_waits(dut, reset):
    """A packet goes through all blocks, and software takes the results late: every block waits, and nothing is lost

    With a reset, while all blocks are full: nothing is left of that packet, and the next one is right.
    """
    bench = await Bench(dut).start(latency=84)
    rng = np.random.default_rng(bench.rng.getrandbits(32))
    count = 4000

    # The buffers take the header and a few samples. Without them the header would fill up the last block,
    # which would then wait in its header and never have samples.
    sent = await bridge(send_through_all)(bench, rng, count)
    assert len(sent[1]) > 8 * count / 2
    # Until the blocks are full, and until the memory has nothing more to send: a reset must not come before that
    for clock, _ in bench.clocks:
        await ClockCycles(clock, count)
    if reset:
        await bench.reset()
        sent = await bridge(send_through_all)(bench, rng, count)
    await bridge(receive_from_all)(*sent)
