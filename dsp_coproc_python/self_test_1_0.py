# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Checks a coprocessor with nothing but its drivers: every block, bit for bit as in model_1_0

    SelfTest(hardware).run()

It is for the board and for the simulation of its top level, so it does not import cocotb. It resets the blocks and uses the
first DMA channel in each direction, and writes over coefficient sets. So nothing else may use the coprocessor meanwhile.
"""
import contextlib

import numpy as np

from dsp_coproc_python.blocks_1_0 import Cfar, CoeffMemory, FirFilter, cfar_hop, complex_mult_hop, route, to_software_hop
from dsp_coproc_python.correlator_1_0 import Correlator
from dsp_coproc_python.detections_1_0 import Detections
from dsp_coproc_python.down_converter_1_0 import DownConverter
from dsp_coproc_python.fpga_version_1_0 import FpgaVersion
from dsp_coproc_python.model_1_0 import Stream, cfar
from dsp_coproc_python.packet_1_0 import Gain, Hop, MemoryFormat, PacketHeader, hz_to_fixed
from dsp_coproc_python.registers import axi_sgdma_channel_regs_1_0 as regs
from dsp_coproc_python.samples_1_0 import to_memory
from dsp_coproc_python.sgdma_1_0 import EVENT_DONE, DmaError, DropReason, Hardware, Sgdma

SAMPLE_RATE = 125e6


class SelfTestError(Exception):
    """The coprocessor did something else than its model"""


class SelfTest:
    def __init__(self, hardware: Hardware, seed: int = 1, fft_log2: int = 13, samples: int = 50000,
                 descriptors: int = 16, buffer_bytes: int = 65536, report=print):
        """fft_log2: the largest FFT of this coprocessor. samples: about how many a packet has"""
        self.rng = np.random.default_rng(seed)
        self.fft_log2 = fft_log2
        self.samples = samples
        self.report = report
        self.hardware = hardware
        report(f"FPGA: {FpgaVersion.read(hardware)}")
        self.dma = Sgdma(hardware)
        report(f"DMA: {self.dma.num_from_software} channels from software, {self.dma.num_to_software} to software")
        self.dma.stop_all()  # nobody knows what the program before this one has left
        self.from_software = self.dma.from_software(0, descriptors, buffer_bytes)
        self.to_software = self.dma.to_software(0, descriptors, buffer_bytes)

    def run(self, rounds: int = 1) -> None:
        """All checks. SelfTestError if a result is wrong, DmaError or TimeoutError if none comes."""
        channels = self.from_software, self.to_software
        for channel in reversed(channels):
            channel.stop()
            channel.start()
        try:
            for number in range(rounds):
                for check in (self.interrupt, self.straight_back, self.unknown_block, self.down_converter, self.correlator, self.detector):
                    self._run(check)
        except BaseException:
            for channel in channels:
                with contextlib.suppress(DmaError, TimeoutError):  # if nothing moves it cannot stop either. The first error says more.
                    channel.stop()
            raise
        for channel in channels:
            channel.stop()

    def _run(self, check) -> None:
        start, dropped = self.hardware.now(), self.from_software.dropped
        try:
            check()
        except Exception as error:
            self.report(f"{check.__name__}: {type(error).__name__}, {error}")
            self.report(self.state(dropped))  # before stop() clears it
            raise
        self.report(f"{check.__name__}: good, {self.hardware.now() - start:.3g} s")

    def state(self, dropped_before: int) -> str:
        """Where both channels are, to find out why nothing has come back. See "If the test fails" in kr260_1_0.md."""
        sent, received = self.from_software, self.to_software
        dropped = (sent.dropped - dropped_before) & 0xFFFF
        return (f"from software: head {sent.head}, tail {sent.next}, error {sent.error.name}, {dropped} packets dropped"
                f"{', the last one because of ' + sent.drop_reason.name if dropped else ''}. "
                f"To software: head {received.head}, next {received.next}, error {received.error.name}")

    def noise(self, count: int, level: float = 0.1) -> np.ndarray:
        """Complex noise, 1 is full scale"""
        return (self.rng.normal(size=count) + 1j * self.rng.normal(size=count)) * level

    def exchange(self, header: PacketHeader, data: bytes, wanted: bytes, saturated: bool = False):
        """Sends a packet and compares what comes back"""
        words = header.to_bytes()
        self.from_software.send(words + data)
        received = self.to_software.receive()
        if received.error or received.data[:len(words)] != words:
            raise SelfTestError(f"packet {header.tag}: error flag {received.error}, or its header has changed")
        results = received.data[len(words):]
        if results != wanted:
            at = next((k for k, (a, b) in enumerate(zip(results, wanted)) if a != b), min(len(results), len(wanted)))
            raise SelfTestError(f"packet {header.tag}: {len(results)} bytes came back, {len(wanted)} were expected. "
                                f"They differ from byte {at} on: {results[at:at + 8].hex()}, not {wanted[at:at + 8].hex()}")
        if received.saturated != saturated:
            raise SelfTestError(f"packet {header.tag}: the saturation flag is {received.saturated}")
        return received

    def interrupt(self) -> None:
        """Both channels make it with a packet, and not without one. The driver would also go on without it, but only after a second."""
        packet = PacketHeader(hops=[Hop(0)], memory_format=MemoryFormat.SC32).to_bytes() + bytes(800)
        for channel, name in ((self.from_software, "sending"), (self.to_software, "receiving")):
            self.from_software.flush()
            channel.write(regs.ADDR_IRQ_PENDING, regs.IRQ_PENDING_EVENTS)
            channel.write(regs.ADDR_IRQ_ENABLE, EVENT_DONE)
            try:
                if self.hardware.wait_interrupt(1e-5):
                    raise SelfTestError("the interrupt is active without a reason")
                self.from_software.send(packet)
                channel.write(regs.ADDR_IRQ_ENABLE, EVENT_DONE)  # again, because send() has switched it off in its own channel
                came = self.hardware.wait_interrupt(0.5)
            finally:
                channel.write(regs.ADDR_IRQ_ENABLE, 0)
            self.to_software.receive()  # first, because without the packet the interrupt is not what is wrong
            if not came:
                raise SelfTestError(f"{name} a packet has made no interrupt")

    def straight_back(self) -> None:
        """Packets of many lengths go through the DMA and the router, in every format in memory"""
        for number in range(20):
            memory_format = list(MemoryFormat)[number % 4]
            count = int(self.rng.choice((1, 2, 3, self.rng.integers(4, 100), self.rng.integers(100, self.samples))))
            data = to_memory(self.noise(count), memory_format)
            settings = tuple(int(word) for word in self.rng.integers(0, 1 << 63, size=number % 5))
            self.exchange(PacketHeader(hops=[Hop(0, settings=settings)], memory_format=memory_format, tag=number), data, data)

    def unknown_block(self) -> None:
        """The router drops a packet to a block that does not exist, and says so"""
        before = self.from_software.dropped
        hops = route(complex_mult_hop(block_id=255), to_software_hop(0))
        self.from_software.send(PacketHeader(hops=hops, memory_format=MemoryFormat.SC32).to_bytes() + bytes(800))
        self.from_software.flush()
        found = (self.from_software.dropped - before) & 0xFFFF, self.from_software.drop_reason
        if found != (1, DropReason.UNKNOWN_BLOCK):
            raise SelfTestError(f"a packet to an unknown block: {found[0]} dropped, reason {found[1].name}")

    def down_converter(self) -> None:
        """NCO, first multiplier, FIR and resampler"""
        fir = FirFilter(self.hardware)
        for number, (decimation, resampled) in enumerate(((1, False), (3, True), (16, False))):
            taps = np.hamming(2 * fir.num_dsps * decimation) / fir.num_dsps / decimation
            converter = DownConverter(self.rng.uniform(-60e6, 60e6), SAMPLE_RATE, decimation, num_dsps=fir.num_dsps, filter_taps=taps,
                                      output_rate=SAMPLE_RATE / decimation / 1.7 if resampled else None, dither=29)
            fir.load(number, *converter.coefficients)
            data = to_memory(self.noise(converter.overlap + self.samples), MemoryFormat.SC16)
            result = converter.model(Stream.from_memory(data, MemoryFormat.SC16))
            self.exchange(PacketHeader(hops=converter.hops(number, 0), memory_format=MemoryFormat.SC16,
                                       memory_format_out=MemoryFormat.SC32, tag=number), data, result.to_sc32(), result.saturated)

    def correlator(self) -> None:
        """Both FFTs, coefficient memory and second multiplier find a known signal where it is"""
        memory = CoeffMemory(self.hardware)
        length = (1 << self.fft_log2) // 4 + 1
        reference = np.exp(2j * np.pi * self.rng.random(length))
        correlator = Correlator(reference, self.fft_log2, Gain(out_shift=2 - self.fft_log2))
        memory.load(1, *correlator.coefficients)
        for number in range(2):
            count = length + self.samples
            place = int(self.rng.integers(0, count - length))
            signal = self.noise(count, 0.05)
            signal[place:place + length] += 0.1 * reference
            data = to_memory(signal, MemoryFormat.SC16)
            result = correlator.model(Stream.from_memory(data, MemoryFormat.SC16))
            wanted, saturated = result.to_memory(MemoryFormat.SC32)
            self.exchange(PacketHeader(hops=correlator.hops(1, 0), memory_format=MemoryFormat.SC16, memory_format_out=MemoryFormat.SC32,
                                       tag=number), data, wanted, saturated)
            peak = int(np.argmax(np.hypot(result.i, result.q))) - correlator.delay
            if peak != place:  # the results are those of the model, so then this check is wrong
                raise SelfTestError(f"the signal is at {place}, and the peak at {peak}")

    def detector(self) -> None:
        """The CFAR detector finds pulses in noise"""
        settings = Cfar(Cfar.alpha_for(1e-6, 32))
        count = self.samples
        places = sorted(int(place) for place in self.rng.choice(count // 64, size=4, replace=False) * 64 + 20)
        signal = self.noise(count, 0.005)
        signal[places] = 0.5
        data = to_memory(signal, MemoryFormat.SC24)
        header = PacketHeader(hops=route(cfar_hop(settings), to_software_hop(0)), memory_format=MemoryFormat.SC24,
                              sample_rate=hz_to_fixed(SAMPLE_RATE))
        wanted = cfar(Stream.from_memory(data, MemoryFormat.SC24), settings, Gain()).to_sc32()
        found = Detections.from_packet(self.exchange(header, data, wanted))
        if not set(places) <= set(int(place) for place in found.samples):
            raise SelfTestError(f"pulses at {places}, and detections at {found.samples}")
