# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""dsp_coproc_loopback: packets from software through DMA, router and DMA back to software

Everything goes through the driver sgdma_1_0, against a memory with the delays of a DDR.
"""
import os
import random

import cocotb
from cocotb.task import bridge
from cocotb.triggers import FallingEdge, Timer
from cocotb.utils import get_sim_time
from cocotbext.axi import AxiLiteBus, AxiLiteMaster, AxiResp
from vcst.utils import set_top_level

from dsp_coproc_python.coco_axi_memory_1_0 import AxiMemory
from dsp_coproc_python.coco_hardware_1_0 import SimHardware
from dsp_coproc_python.coco_helpers_1_0 import CLOCK_NS, parameterize_test, start_clock_and_reset
from dsp_coproc_python.packet_1_0 import Hop, PacketHeader
from dsp_coproc_python.registers import axi_sgdma_channel_regs_1_0 as regs
from dsp_coproc_python.sgdma_1_0 import (EVENT_DROP, FROM_SOFTWARE_WINDOW, TO_SOFTWARE_WINDOW, ChannelError,
                                         DmaError, DropReason, Sgdma)

set_top_level("dsp_coproc_loopback_1_0", "entity", "dsp_coproc")

LONG = os.environ.get("DSP_COPROC_LONG_TESTS") == "1"


class Bench:
    def __init__(self, dut):
        self.dut = dut
        self.rng = random.Random(cocotb.RANDOM_SEED)
        self.tag = 0

    async def start(self, **memory_options) -> "Bench":
        dut = self.dut
        for channel in ("aw", "w", "ar"):
            getattr(dut, f"s_axil_{channel}valid").value = 0
        dut.s_axil_bready.value = 0
        dut.s_axil_rready.value = 0
        self.memory = AxiMemory(dut, rng=self.rng, **memory_options)
        await start_clock_and_reset(dut)
        self.registers = AxiLiteMaster(AxiLiteBus.from_prefix(dut, "s_axil"), dut.i_clk, dut.i_reset)
        cocotb.start_soon(self.memory.run())
        cocotb.start_soon(self._watchdog())
        self.hardware = SimHardware(dut, self.memory, self.registers)
        self.dma = await bridge(Sgdma)(self.hardware)
        return self

    async def _watchdog(self, milliseconds=5 if LONG else 2):
        """The driver waits much longer than a test takes"""
        await Timer(milliseconds, unit="ms")
        raise TimeoutError("the test does not end")

    def packet(self, channel=0, samples=None, sc32=None, max_settings=5, **fields) -> bytes:
        """A packet to this channel to software, with random settings and samples"""
        rng = self.rng
        self.tag += 1
        sc32 = rng.random() < 0.3 if sc32 is None else sc32
        samples = rng.choice((1, 2, 3, 4, 5, rng.randint(6, 700))) if samples is None else samples
        settings = tuple(rng.getrandbits(64) for _ in range(rng.randint(0, max_settings)))
        header = PacketHeader(hops=[Hop(channel, settings=settings)], memory_sc32=sc32, tag=self.tag, **fields)
        return header.to_bytes() + rng.randbytes(samples * (8 if sc32 else 4))


def check(received, sent: bytes, error=False, saturated=False) -> None:
    assert received.data == sent
    assert (received.error, received.saturated) == (error, saturated)


async def registers_answer(dut):
    """The driver finds the DMA, registers keep their values, and wrong addresses are refused"""
    bench = await Bench(dut).start()
    assert bench.dma.num_from_software == int(dut.g_num_from_software.value)
    assert bench.dma.num_to_software == int(dut.g_num_to_software.value)
    windows = [FROM_SOFTWARE_WINDOW + 0x40 * k for k in range(bench.dma.num_from_software)]
    windows += [TO_SOFTWARE_WINDOW + 0x40 * k for k in range(bench.dma.num_to_software)]
    values = {}
    for window in windows:
        for register, mask in ((regs.ADDR_RING_BASE, 0xFFFFFFFF), (regs.ADDR_RING_BASE + 4, 0xFFFFFFFF),
                               (regs.ADDR_RING_SIZE, 0xFFFF), (regs.ADDR_TAIL, 0xFFFF), (regs.ADDR_IRQ_ENABLE, 7)):
            values[window + register] = bench.rng.getrandbits(32) & mask
            await bench.registers.write_dword(window + register, values[window + register])
    for address, value in values.items():
        assert await bench.registers.read_dword(address) == value, hex(address)
    for address in (0x40, 0x3FC, windows[-1] + 0x40, 0x5C0, 0x7C0, 0x1000, 0xFFFC):
        if address & ~0x3F not in windows:
            assert (await bench.registers.read(address, 4)).resp == AxiResp.DECERR
            assert (await bench.registers.write(address, b"1234")).resp == AxiResp.DECERR
    assert dut.o_irq.value == 0


async def random_packets(dut, latency, stall, packets):
    """All channels at once, with packets of any length in either format, over many small buffers"""
    bench = await Bench(dut).start(latency=latency, stall=stall)
    rng = bench.rng
    expected = [{} for _ in range(bench.dma.num_to_software)]  # tag: packet
    queues = []
    for channel in range(bench.dma.num_from_software):
        queue = []
        for _ in range(packets):
            to = rng.randrange(len(expected))
            packet = bench.packet(to)
            expected[to][bench.tag] = packet
            queue.append(packet)
        queues.append(queue)

    def sender(number):
        channel = bench.dma.from_software(number, descriptors=5, buffer_bytes=768)
        channel.start()
        for packet in queues[number]:
            channel.send(packet)
        channel.flush()
        channel.stop()

    def receiver(number):
        channel = bench.dma.to_software(number, descriptors=4, buffer_bytes=512)
        channel.start()
        while expected[number]:
            received = channel.receive()
            check(received, expected[number].pop(received.header.tag))
        channel.stop()

    tasks = [cocotb.start_soon(bridge(receiver)(k)) for k in range(len(expected))]
    tasks += [cocotb.start_soon(bridge(sender)(k)) for k in range(len(queues))]
    for task in tasks:
        await task
    assert bench.memory.max_open_reads > 1 or stall


async def all_lengths(dut):
    """Every way the end of a packet can fall into a beat and into a burst"""
    bench = await Bench(dut).start(latency=10)

    def run():
        to_software = bench.dma.to_software(0, buffer_bytes=512)
        from_software = bench.dma.from_software(0, buffer_bytes=1024)
        to_software.start()
        from_software.start()
        for sc32 in (False, True):
            for samples in [*range(1, 20), *range(100, 140, 3)]:
                packet = bench.packet(samples=samples, sc32=sc32)
                from_software.send(packet)
                check(to_software.receive(), packet)

    await bridge(run)()


async def separate_buffers(dut):
    """Header and samples in buffers of their own, also far from their usual size"""
    bench = await Bench(dut).start()

    def run():
        to_software = bench.dma.to_software(0)
        from_software = bench.dma.from_software(0)
        to_software.start()
        from_software.start()
        for _ in range(10):
            header = PacketHeader(hops=[Hop(0, settings=(1, 2, 3))], tag=bench.rng.getrandbits(32)).to_bytes(align=16)
            assert len(header) % 16 == 0
            parts = [header, *(bench.rng.randbytes(16 * bench.rng.randint(1, 30)) for _ in range(4)), b"last"]
            from_software.send(*parts)
            check(to_software.receive(), b"".join(parts))

    await bridge(run)()


async def in_place(dut):
    """Packets that are in memory in pieces, which start at any multiple of 16 bytes"""
    bench = await Bench(dut).start()
    rng = bench.rng

    def run():
        to_software = bench.dma.to_software(0)
        from_software = bench.dma.from_software(0, descriptors=6)
        to_software.start()
        from_software.start()
        memory = bench.hardware.allocate(1 << 16, 4096, device_writes=False)
        for _ in range(25):
            packet = bench.packet(samples=rng.randint(100, 2000))
            cuts = sorted(rng.sample(range(16, len(packet), 16), rng.randint(0, 4)))
            parts = []
            offset = 0
            for start, end in zip([0, *cuts], [*cuts, len(packet)]):
                offset += 16 * rng.randrange(40)
                memory.write(offset, packet[start:end])
                parts.append((memory, offset, end - start))
                offset += -(-(end - start) // 16) * 16
            from_software.send_in_place(*parts)
            check(to_software.receive(), packet)
            from_software.flush()
            memory.sync_for_cpu(0, 1 << 16)

    await bridge(run)()


async def throughput(dut, sc32, fraction):
    """A long packet moves at close to one sample per clock through the whole design"""
    bench = await Bench(dut).start(latency=70)  # 280 ns
    samples = 12000 if not sc32 else 6000
    packet = bench.packet(samples=samples, sc32=sc32)
    ports = {}

    def run():
        to_software = bench.dma.to_software(0, descriptors=16, buffer_bytes=8192)
        from_software = bench.dma.from_software(0, descriptors=16, buffer_bytes=8192)
        to_software.start()
        from_software.start()
        from_software.send(packet)
        check(to_software.receive(), packet)

    async def watch():
        """Clocks from the first to the last beat of data that is written"""
        while dut.m_axi_wvalid.value != 1:
            await FallingEdge(dut.i_clk)
        ports["first"] = get_sim_time("ns")
        while True:
            await FallingEdge(dut.i_clk)
            if dut.m_axi_wvalid.value == 1 and dut.m_axi_wstrb.value == 0xFFFF:
                ports["last"] = get_sim_time("ns")

    watcher = cocotb.start_soon(watch())
    await bridge(run)()
    watcher.cancel()
    clocks = (ports["last"] - ports["first"]) / CLOCK_NS
    dut._log.info(f"{samples} samples in {clocks:.0f} clocks")
    assert samples / clocks > fraction


async def no_buffers_nothing_lost(dut):
    """Without buffers a packet waits. Channels that have some are not held up by it."""
    bench = await Bench(dut).start()
    waiting = [bench.packet(0, samples=5000, sc32=False), bench.packet(0, samples=10)]
    other = [bench.packet(1, samples=1000) for _ in range(5)]

    def run():
        blocked = bench.dma.from_software(0, buffer_bytes=16384)
        blocked.start()
        for packet in waiting:
            blocked.send(packet)
        free = bench.dma.from_software(1)
        to_free = bench.dma.to_software(1)
        free.start()
        to_free.start()
        for packet in other:
            free.send(packet)
            check(to_free.receive(), packet)
        assert blocked.status & regs.STATUS_BUSY
        to_blocked = bench.dma.to_software(0, descriptors=3, buffer_bytes=1024)
        to_blocked.start()
        for packet in waiting:
            check(to_blocked.receive(), packet)
        blocked.flush()
        assert not blocked.status & regs.STATUS_BUSY

    await bridge(run)()


async def many_short_packets(dut):
    """Many packets in the channel at a time, which have to wait because there are no buffers"""
    bench = await Bench(dut).start()
    packets = [bench.packet(0, samples=1, max_settings=0) for _ in range(90)]

    def run():
        from_software = bench.dma.from_software(0, descriptors=100, buffer_bytes=256)
        to_software = bench.dma.to_software(0, descriptors=7, buffer_bytes=256)
        from_software.start()
        for packet in packets:
            from_software.send(packet)
        for _ in range(100):
            from_software.status  # takes some time
        to_software.start()
        for packet in packets:
            check(to_software.receive(), packet)

    await bridge(run)()


async def many_open_bursts(dut):
    """More bursts on their way to a slow but parallel memory than the DMA can keep track of"""
    bench = await Bench(dut).start(latency=600, max_open=64)
    channels = range(bench.dma.num_from_software)
    packets = [bench.packet(channel % 2, samples=5000, sc32=False) for channel in channels]

    def run():
        to_software = [bench.dma.to_software(k, buffer_bytes=8192) for k in range(2)]
        for channel in to_software:
            channel.start()
        for channel in channels:
            from_software = bench.dma.from_software(channel, buffer_bytes=32768)
            from_software.start()
            from_software.send(packets[channel])
        for channel in (0, 1, 0):
            received = to_software[channel].receive()
            check(received, packets[received.header.tag - 1])

    await bridge(run)()
    assert bench.memory.max_open_reads > 25


async def stop_from_software(dut, latency, at_least):
    """Stopping in the middle of a packet ends it with the error bit, and the channel works again after it

    With a long latency there are descriptors and data on their way when the channel stops.
    """
    bench = await Bench(dut).start(latency=latency)
    cut_short = []

    def check_cut(received, sent):
        """What arrived is the start of the packet, and one empty word that ends it"""
        if not received.error:
            check(received, sent)
            return
        header_bytes = int.from_bytes(sent[4:6], "little") * 8
        end = 8 if len(received.data) <= header_bytes else 4
        assert received.data == sent[:len(received.data) - end] + bytes(end)
        cut_short.append(len(received.data))

    def run():
        to_software = bench.dma.to_software(0, descriptors=8, buffer_bytes=8192)
        from_software = bench.dma.from_software(0, descriptors=4, buffer_bytes=4096)
        to_software.start()
        for _ in range(12):
            # Before even the first descriptor has been read
            from_software.start()
            from_software.send(bench.packet(samples=1))
            from_software.stop()
            bench.hardware.wait_interrupt(bench.rng.choice((0, latency * CLOCK_NS * 1e-9)))

            from_software.start()
            first = bench.packet(samples=3500, sc32=False)
            from_software.send(first)
            for _ in range(bench.rng.randrange(max(60, latency // 5))):
                from_software.status  # takes some time
            from_software.stop()
            assert from_software.head == 0
            from_software.start()
            second = bench.packet()
            from_software.send(second)
            received = to_software.receive()
            if received.data[8:12] == first[8:12]:  # the tag
                check_cut(received, first)
                received = to_software.receive()
            check(received, second)
            from_software.flush()
            from_software.stop()

    await bridge(run)()
    dut._log.info(f"cut short after {cut_short} bytes")
    assert len(cut_short) >= at_least


async def stop_to_software(dut, discard, latency=40, stall=0.0):
    """Stopping the receiving side throws away the rest of a packet, and with discard the next ones too"""
    bench = await Bench(dut).start(latency=latency, stall=stall)

    def run():
        to_software = bench.dma.to_software(0, descriptors=6, buffer_bytes=4096)
        from_software = bench.dma.from_software(0, descriptors=16, buffer_bytes=4096)
        from_software.start()
        for _ in range(6):
            to_software.start()
            first, second, third = (bench.packet(samples=samples) for samples in (2500, 30, 40))
            from_software.send(first)
            for _ in range(bench.rng.randrange(10, 30 + latency // 5)):
                to_software.status
            to_software.stop(discard=discard)
            assert to_software.head == 0
            from_software.send(second)
            if discard:
                from_software.flush()
                to_software.start()
                from_software.send(third)
                check(to_software.receive(), third)
            else:
                to_software.start()
                received = to_software.receive()
                if received.data[8:12] == first[8:12]:  # it had not arrived yet, so nothing of it was lost
                    check(received, first)
                    received = to_software.receive()
                check(received, second)
            to_software.stop()

    await bridge(run)()


async def errors(dut):
    """Bus errors, and rings and descriptors that are not allowed: the channel stops, says why, and recovers"""
    bench = await Bench(dut).start(latency=20)
    memory = bench.memory

    def expect(channel, error, action):
        try:
            action()
        except DmaError as exc:
            assert error.name in str(exc)
        else:
            raise AssertionError(f"no {error.name}")
        assert channel.error == error
        assert dut.o_irq.value == 1
        channel.stop()
        assert channel.error == ChannelError.NONE

    def run():
        to_software = bench.dma.to_software(0, descriptors=4, buffer_bytes=1024)
        from_software = bench.dma.from_software(0, descriptors=4, buffer_bytes=1024)

        def good():
            """Both channels work"""
            for channel in (to_software, from_software):
                if not channel.status & regs.STATUS_ACTIVE:
                    channel.start()
            packet = bench.packet()
            from_software.send(packet)
            while (received := to_software.receive()).error:
                pass  # the end of a packet that an error cut short
            check(received, packet)

        def send():
            from_software.send(bench.packet(samples=300, sc32=False))
            from_software.wait_for(lambda: False, 20e-6)

        def restart():
            from_software.flush()
            from_software.stop()
            from_software.start()

        good()
        # Reads: of a descriptor, and of data
        for address in (from_software.ring.address, from_software.buffers.address + 512):
            restart()
            memory.read_errors = {address}
            expect(from_software, ChannelError.BUS_READ, send)
            memory.read_errors = set()
            good()

        # Descriptors that are not allowed
        def bad_descriptor(channel, address, length, flags=0):
            words = channel.buffers.address + address, length | flags, 0, 0
            channel.ring.write(channel.next * 32, b"".join(word.to_bytes(8, "little") for word in words))
            channel.write(regs.ADDR_TAIL, channel.after(channel.next))
            channel.wait_for(lambda: False, 20e-6)

        for address, length, last in ((0, 0, 1), (8, 16, 1), (0, 18, 1), (0, 24, 0)):
            restart()
            expect(from_software, ChannelError.DESCRIPTOR,
                   lambda a=address, n=length, e=last: bad_descriptor(from_software, a, n, e << 32))
            good()
        for address, length in ((0, 0), (16, 256), (0, 128)):
            to_software.stop()
            to_software.ring.sync_for_device(0, 4 * 32)
            to_software._start(tail=0)
            expect(to_software, ChannelError.DESCRIPTOR, lambda a=address, n=length: bad_descriptor(to_software, a, n))
            good()

        # tail outside of the ring
        def bad_tail():
            from_software.write(regs.ADDR_TAIL, 4)
            from_software.wait_for(lambda: False, 20e-6)
        restart()
        expect(from_software, ChannelError.RING, bad_tail)
        good()

        # Writes: of data, and of the status
        for address in (to_software.buffers.address, to_software.ring.address + 16):
            to_software.stop()
            to_software.start()
            memory.write_errors = {address}
            from_software.send(bench.packet(samples=100))
            expect(to_software, ChannelError.BUS_WRITE, to_software.receive)
            memory.write_errors = set()
            good()

    await bridge(run)()


async def dropped_packets(dut):
    """Software sees that and why the router dropped a packet"""
    bench = await Bench(dut).start(latency=20)

    def run():
        to_software = bench.dma.to_software(0)
        from_software = bench.dma.from_software(0)
        to_software.start()
        from_software.start()
        good = bench.packet(samples=20)
        bad = [(DropReason.BAD_HEADER, b"\0" + good[1:]),
               (DropReason.BAD_HEADER, bytes(4)),
               (DropReason.TOO_SHORT, good[:40]),
               (DropReason.TOO_SHORT, good[:44]),
               (DropReason.UNKNOWN_BLOCK, bench.packet(channel=200)),
               (DropReason.IMPOSSIBLE_ROUTE, PacketHeader(hops=[Hop(0)]).to_bytes()[:-8]
                + (1 << 13).to_bytes(8, "little") + bytes(400))]
        for number, (reason, packet) in enumerate(bad):
            from_software.write(regs.ADDR_IRQ_PENDING, EVENT_DROP)
            from_software.send(packet)
            from_software.flush()
            assert from_software.dropped == number + 1, reason
            assert from_software.drop_reason == reason
            assert from_software.read(regs.ADDR_IRQ_PENDING) & EVENT_DROP
            from_software.send(good)
            check(to_software.receive(), good)

    await bridge(run)()


async def interrupts(dut):
    """The interrupt is there only for enabled events, and as long as they are pending"""
    bench = await Bench(dut).start(latency=20)

    def run():
        to_software = bench.dma.to_software(0)
        from_software = bench.dma.from_software(0)
        to_software.start()
        from_software.start()
        from_software.write(regs.ADDR_IRQ_ENABLE, 0)
        assert dut.o_irq.value == 0
        packet = bench.packet(samples=50)
        from_software.send(packet)
        assert bench.hardware.wait_interrupt(1e-3)
        assert bench.hardware.read_register(0xC) == 1 << 8
        assert to_software.read(regs.ADDR_IRQ_PENDING) == 1
        check(to_software.receive(), packet)
        assert dut.o_irq.value == 0
        assert from_software.read(regs.ADDR_IRQ_PENDING) == 1
        from_software.write(regs.ADDR_IRQ_ENABLE, 1)
        assert bench.hardware.read_register(0xC) == 1
        assert dut.o_irq.value == 1
        from_software.write(regs.ADDR_IRQ_PENDING, 6)
        assert bench.hardware.read_register(0xC) == 1
        from_software.write(regs.ADDR_IRQ_PENDING, 1)
        assert bench.hardware.read_register(0xC) == 0
        assert dut.o_irq.value == 0

    await bridge(run)()


parameterize_test(registers_answer, "registers")
parameterize_test(random_packets, "random_packets_ddr", latency=70, stall=0.0, packets=60 if LONG else 25)
parameterize_test(random_packets, "random_packets_slow_memory", latency=150, stall=0.6, packets=40 if LONG else 12)
parameterize_test(random_packets, "random_packets_fast_memory", latency=0, stall=0.0, packets=60 if LONG else 25)
parameterize_test(all_lengths, "lengths")
parameterize_test(separate_buffers, "header_and_samples_apart")
parameterize_test(in_place, "send_without_copying")
parameterize_test(throughput, "throughput_sc16", sc32=False, fraction=0.97)
parameterize_test(throughput, "throughput_sc32", sc32=True, fraction=0.97)
parameterize_test(no_buffers_nothing_lost, "waits_for_buffers")
parameterize_test(many_short_packets, "short_packets_wait")
parameterize_test(many_open_bursts, "open_bursts")
parameterize_test(stop_from_software, "stop_while_sending", latency=40, at_least=4)
parameterize_test(stop_from_software, "stop_while_sending_slow_memory", latency=700, at_least=1)
parameterize_test(stop_to_software, "stop_while_receiving", discard=False)
parameterize_test(stop_to_software, "stop_while_receiving_slow_memory", discard=False, latency=700, stall=0.8)
parameterize_test(stop_to_software, "stop_and_discard", discard=True)
parameterize_test(errors, "errors_and_recovery")
parameterize_test(dropped_packets, "drop_reasons")
parameterize_test(interrupts, "interrupt_events")
