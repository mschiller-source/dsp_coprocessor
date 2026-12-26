# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""dsp_coproc_loopback: packets from software through DMA, router and DMA back to software

Everything goes through the driver sgdma_1_0, against a memory with the delays of a DDR.
"""
import sys
from unittest import mock

import cocotb
from cocotb.task import bridge
from cocotb.triggers import FallingEdge
from cocotb.utils import get_sim_time
from cocotbext.axi import AxiResp
from vcst.utils import set_top_level

from dsp_coproc_python import sgdma_1_0
from dsp_coproc_python.coco_dma_bench_1_0 import Bench, check, queue, refused, sleep
from dsp_coproc_python.coco_helpers_1_0 import parameterize_test
from dsp_coproc_python.model_1_0 import Stream
from dsp_coproc_python.packet_1_0 import Hop, MemoryFormat, PacketHeader
from dsp_coproc_python.registers import axi_sgdma_channel_regs_1_0 as regs
from dsp_coproc_python.samples_1_0 import pack, unpack
from dsp_coproc_python.sgdma_1_0 import (END, EVENT_DONE, EVENT_DROP, EVENT_ERROR, FROM_SOFTWARE_WINDOW,
                                         TO_SOFTWARE_WINDOW, ChannelError, DmaError, DropReason)

set_top_level("dsp_coproc_loopback_1_0", "entity", "dsp_coproc")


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
                               (regs.ADDR_RING_SIZE, 0xFFFF), (regs.ADDR_TAIL, 0xFFFF), (regs.ADDR_IRQ_ENABLE, 7),
                               (regs.ADDR_MAX_WAIT, 0xFFFFFFFF)):
            values[window + register] = bench.rng.getrandbits(32) & mask
            await bench.registers.write_dword(window + register, values[window + register])
    for address, value in values.items():
        assert await bench.registers.read_dword(address) == value, hex(address)
    for address in (0x40, 0x3FC, windows[-1] + 0x40, 0x5C0, 0x7C0, 0x1000, 0xFFFC):
        if address & ~0x3F not in windows:
            assert (await bench.registers.read(address, 4)).resp == AxiResp.DECERR
            assert (await bench.registers.write(address, b"1234")).resp == AxiResp.DECERR
    assert dut.o_irq.value == 0


async def short_timeouts(dut):
    """One packet at a time from a fast memory. So the test ends soon if the hardware is told of a buffer before all of it is in memory."""
    bench = await Bench(dut).start(latency=0)

    def run():
        to_software = bench.dma.to_software(0, descriptors=3, buffer_bytes=1024)
        from_software = bench.dma.from_software(0, descriptors=3, buffer_bytes=1024)
        to_software.start()
        from_software.start()
        for _ in range(20):
            packet = bench.packet(samples=50)
            from_software.send(packet, timeout=20e-6)
            from_software.flush(timeout=20e-6)
            check(to_software.receive(timeout=20e-6), packet)

    await bridge(run)()


async def random_packets(dut, latency, stall, packets, max_waits=(1e-3,)):
    """All channels at once, with packets of any length in every format, over many small buffers

    max_waits are used in turn by the channels to software. Short ones cut the packets into many parts.
    """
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
        channel = bench.dma.to_software(number, descriptors=4, buffer_bytes=512,
                                        max_wait=max_waits[number % len(max_waits)])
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


async def conversions(dut):
    """From each memory format to each other one. A packet that ends inside a sample gets the error flag."""
    bench = await Bench(dut).start(latency=10)
    rng = bench.rng

    def run():
        to_software, from_software = bench.dma.to_software(0), bench.dma.from_software(0)
        to_software.start()
        from_software.start()
        for format_in in MemoryFormat:
            for format_out in MemoryFormat:
                for count in (1, 8, rng.randint(2, 300)):
                    packet = bench.packet(samples=count, memory_format=format_in, memory_format_out=format_out)
                    header = PacketHeader.from_bytes(packet).to_bytes()
                    samples = Stream.from_memory(packet[len(header):], format_in)
                    largest = rng.randrange(count)  # rounding up makes some of them too large
                    samples.i[largest] = (1 << 31) - (1 << (32 - format_in.sample_bits // 2))
                    data = pack(*(part >> (32 - format_in.sample_bits // 2) for part in samples[:2]), format_in)
                    wanted, saturated = samples.to_memory(format_out)
                    from_software.send(header + data)
                    check(to_software.receive(), header + wanted, saturated=saturated)
                    if count == 8 and format_in is not MemoryFormat.SC16:
                        from_software.send(header + data + rng.randbytes(4))
                        received = to_software.receive()
                        assert received.error and len(received.data) == len(header) + format_out.data_bytes(9)
                        i, q = unpack(received.data[len(header):], format_out)
                        assert pack(i[:8], q[:8], format_out) == wanted

    await bridge(run)()


async def all_lengths(dut):
    """Every way the end of a packet can fall into a beat and into a burst"""
    bench = await Bench(dut).start(latency=10)

    def run():
        to_software = bench.dma.to_software(0, buffer_bytes=512)
        from_software = bench.dma.from_software(0, buffer_bytes=1024)
        to_software.start()
        from_software.start()
        for memory_format in MemoryFormat:
            for samples in [*range(1, 20), *range(100, 140, 3)]:
                packet = bench.packet(samples=samples, memory_format=memory_format)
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


async def throughput(dut, memory_format, fraction):
    """A long packet moves at close to one sample per clock of the router through the whole design"""
    bench = await Bench(dut).start(latency=70)  # 280 ns
    samples = 48000 * 8 // memory_format.sample_bits
    packet = bench.packet(samples=samples, memory_format=memory_format)
    ports = {}

    def run():
        # A buffer fills up in less than max_wait, so all of them are full
        to_software = bench.dma.to_software(0, descriptors=16, buffer_bytes=8192, max_wait=20e-6)
        from_software = bench.dma.from_software(0, descriptors=16, buffer_bytes=8192)
        to_software.start()
        from_software.start()
        from_software.send(packet)
        parts = [to_software.receive_part()]
        while not parts[-1].end:
            assert len(parts[-1].data) == 8192
            parts.append(to_software.receive_part())
        assert b"".join(part.data for part in parts) == packet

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
    clocks = (ports["last"] - ports["first"]) / bench.flow_clock_ns
    dut._log.info(f"{samples} samples in {clocks:.0f} clocks")
    assert samples / clocks > fraction


async def no_buffers_nothing_lost(dut):
    """Without buffers a packet waits. Channels that have some are not held up by it."""
    bench = await Bench(dut).start()
    waiting = [bench.packet(0, samples=5000, memory_format=MemoryFormat.SC16), bench.packet(0, samples=10)]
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


async def impatient_receiver(dut):
    """receive() with a timeout that is much too short loses nothing, not even in the middle of a packet"""
    bench = await Bench(dut).start()
    packets = [bench.packet(0, samples=1000) for _ in range(3)]

    def run():
        from_software = bench.dma.from_software(0)
        to_software = bench.dma.to_software(0, buffer_bytes=256)
        to_software.start()
        from_software.start()
        in_the_middle = 0
        for packet in packets:
            from_software.send(packet)
            while True:
                try:
                    check(to_software.receive(timeout=0), packet)
                    break
                except TimeoutError:
                    in_the_middle += to_software.parts != []
        assert in_the_middle > 3

        # What receive() got before its timeout is the start of what receive_part() gives
        from_software.send(packets[0])
        while not to_software.parts:
            try:
                raise AssertionError(f"{to_software.receive(timeout=0)} came at once")
            except TimeoutError:
                pass
        parts = [to_software.receive_part()]
        try:
            raise AssertionError(f"{to_software.receive()} has lost its start")
        except RuntimeError:
            pass
        while not parts[-1].end:
            parts.append(to_software.receive_part())
        assert parts[0].start and packets[0].endswith(b"".join(part.data for part in parts[1:]))

        # Buffer by buffer
        from_software.send(packets[0])
        parts = [to_software.receive_part()]
        while not parts[-1].end:
            parts.append(to_software.receive_part())
        assert b"".join(part.data for part in parts) == packets[0]
        assert [part.start for part in parts] == [True] + [False] * (len(parts) - 1)
        assert all(len(part.data) == 256 for part in parts[:-1])

        # In the middle of a packet receive() is refused as often as it is called, and takes nothing of the packets behind it
        short = [bench.packet(0, samples=samples, memory_format=MemoryFormat.SC32, max_settings=0) for samples in (50, 5, 5)]
        for packet in short:
            from_software.send(packet)
        parts = [to_software.receive_part()]
        for _ in range(3):
            refused(RuntimeError, to_software.receive)
        parts.append(to_software.receive_part())
        assert parts[1].end and parts[0].data + parts[1].data == short[0]
        for packet in short[1:]:
            check(to_software.receive(), packet)

        # What receive() got of a packet before stop() is not put in front of the next one
        from_software.send(packets[0])
        from_software.flush()
        refused(RuntimeError, lambda: (to_software.receive_part(), to_software.receive()))
        for channel in from_software, to_software:
            channel.stop()
            channel.start()
        from_software.send(packets[1])
        check(to_software.receive(), packets[1])

    await bridge(run)()


async def wrong_calls(dut):
    """The driver refuses what cannot work, and the packet that is open goes on as if nothing had happened"""
    bench = await Bench(dut).start()

    def run():
        for max_wait in (-1, 1.01 * (1 << 32) / bench.dma.clock_hz):
            refused(ValueError, bench.dma.to_software, 0, max_wait=max_wait)
        to_software = bench.dma.to_software(0)
        from_software = bench.dma.from_software(0, descriptors=4, buffer_bytes=1024)
        header = PacketHeader(hops=[Hop(0)], memory_format=MemoryFormat.SC32).to_bytes(align=16)

        def refused_without_start():
            for call, *arguments in ((from_software.send, header + bytes(8)), (from_software.send_in_place, (from_software.buffers, 0, 16)),
                                     (from_software.flush,), (to_software.receive,), (to_software.receive_part,)):
                refused(DmaError, call, *arguments)

        refused_without_start()
        to_software.start()
        from_software.start()
        from_software.send(header, end=False)
        refused(RuntimeError, from_software.flush)
        for size, end in ((0, True), (0, False), (6, True), (8, False), (12, False)):
            refused(ValueError, from_software.send, bytes(size), end=end)
        refused(ValueError, from_software.send, bytes(8), bytes(16))
        data = bench.rng.randbytes(24)
        from_software.send(data)
        from_software.flush()
        check(to_software.receive(), header + data)

        # Nobody takes the data of a second packet, so there is no buffer for all of it
        to_software.stop()
        long = header + bytes(20 * from_software.buffer_bytes)
        refused(TimeoutError, from_software.send, long, timeout=20e-6)
        refused(RuntimeError, from_software.send, header + data)
        refused(RuntimeError, from_software.flush)
        to_software.start()  # first, because a packet that cannot move on does not let its channel stop
        from_software.stop()
        from_software.start()
        packet = to_software.receive()  # the start of the long one
        assert packet.error and long.startswith(packet.data[:16 * (len(packet.data) // 16 - 1)])
        from_software.send(header + data)
        check(to_software.receive(), header + data)

        # Also with a packet that has arrived, and that nobody has fetched before stop(). It is in the first buffer.
        to_software.stop()
        to_software.start()
        from_software.send(header + data)
        to_software.wait_for(to_software._done, 20e-6)
        for channel in (from_software, to_software):
            channel.stop()
        refused_without_start()

    await bridge(run)()


async def data_now_and_then(dut, max_wait, between, count=30):
    """Data that comes now and then is with software soon after max_wait, and not earlier, in a packet that goes on

    between: the time from one piece to the next. When it is shorter than max_wait several of them come
    together, and the oldest of them counts.
    """
    bench = await Bench(dut).start(latency=70)
    rng = bench.rng
    # For the way through memory and hardware, and for the driver, which pauses after some of its register accesses: clocks of i_clk
    margin = 875e-9 * max(4, bench.clock_ns)
    header = PacketHeader(hops=[Hop(0)], memory_format=MemoryFormat.SC32).to_bytes(align=16)
    pieces = [header, *(rng.randbytes(16 * rng.randint(1, 40)) for _ in range(count))]
    sent = []  # (position in the packet behind the piece, time)

    def sender():
        channel = bench.dma.from_software(0)
        channel.start()
        end = 0
        for number, piece in enumerate(pieces):
            end += len(piece)
            sent.append((end, bench.hardware.now()))
            channel.send(piece, end=number == len(pieces) - 1)
            sleep(between * rng.uniform(0.7, 1.3))

    def receiver():
        channel = bench.dma.to_software(0, max_wait=max_wait)
        # Without the interrupt bit in the descriptors: there must be an interrupt for these buffers anyway
        channel._empty_buffer = lambda index: channel._write_descriptor(
            index, channel.buffers.address + index * channel.buffer_bytes, channel.buffer_bytes, 0)
        channel.start()
        data, end, ages = b"", False, []
        while not end:
            part = channel.receive_part(timeout=max_wait + between * 1.3 + margin)
            assert part.start == (data == b"") and not part.saturated and not part.error
            oldest = min(time for position, time in sent if position > len(data))
            ages.append(bench.hardware.now() - oldest)
            assert ages[-1] < max_wait + margin and (part.end or ages[-1] > max_wait), ages
            data, end = data + part.data, part.end
        assert data == b"".join(pieces)
        return ages

    receiving = cocotb.start_soon(bridge(receiver)())
    await bridge(sleep)(2e-6)
    await bridge(sender)()
    ages = await receiving
    dut._log.info(f"{len(pieces)} pieces in {len(ages)} parts, after {min(ages) * 1e6:.2f} to {max(ages) * 1e6:.2f} us")
    assert len(ages) > count * 2 // 3 if between > max_wait else len(ages) < count // 2


async def switch_max_wait(dut):
    """0 waits for the end of the packet or of the buffer. The register can be changed at any time."""
    bench = await Bench(dut).start(latency=20)

    def run():
        to_software, from_software = bench.dma.to_software(0, max_wait=0), bench.dma.from_software(0)
        to_software.start()
        from_software.start()
        packet = PacketHeader(hops=[Hop(0)], memory_format=MemoryFormat.SC32).to_bytes(align=16) + bench.rng.randbytes(640)

        def nothing_comes():
            try:
                to_software.receive_part(timeout=20e-6)
            except TimeoutError:
                return
            raise AssertionError("a part that should have waited")

        from_software.send(packet[:320], end=False)
        nothing_comes()
        to_software.write(regs.ADDR_MAX_WAIT, 250)
        assert to_software.receive_part(timeout=3e-6).data == packet[:320]
        nothing_comes()  # an empty buffer is not handed over
        to_software.write(regs.ADDR_MAX_WAIT, 0xFFFFFFFF)
        from_software.send(packet[320:480], end=False)
        nothing_comes()
        to_software.write(regs.ADDR_MAX_WAIT, 1)
        assert to_software.receive_part(timeout=3e-6).data == packet[320:480]
        from_software.send(packet[480:])
        parts = []
        while not (parts and parts[-1].end):
            parts.append(to_software.receive_part(timeout=3e-6))
        assert b"".join(part.data for part in parts) == packet[480:]

    await bridge(run)()


async def rest_of_a_sample(dut):
    """Samples that end inside of 32 bits in memory wait for more of them. No empty buffer comes instead."""
    bench = await Bench(dut).start(latency=20)
    header = PacketHeader(hops=[Hop(0)], memory_format=MemoryFormat.SC32, memory_format_out=MemoryFormat.SC18).to_bytes(align=16)
    samples = bench.rng.randbytes(16 * 5)
    wanted = Stream.from_sc32(samples).to_memory(MemoryFormat.SC18)[0]

    def run():
        to_software, from_software = bench.dma.to_software(0, max_wait=1e-6), bench.dma.from_software(0)
        to_software.start()
        from_software.start()
        from_software.send(header, end=False)
        assert to_software.receive_part(timeout=5e-6).data == header
        from_software.send(samples[:16], end=False)  # 2 samples are 9 bytes, which cannot be written yet
        try:
            part = to_software.receive_part(timeout=10e-6)
        except TimeoutError:
            pass
        else:
            raise AssertionError(f"{len(part.data)} bytes that should have waited")
        from_software.send(samples[16:64], end=False)  # 8 samples are 36 bytes
        data = b""
        while len(data) < 36:  # in two buffers if max_wait passes just when they come in: the 9 bytes have kept it running
            part = to_software.receive_part(timeout=5e-6)
            assert part.data and not part.end
            data += part.data
        assert data == wanted[:36]
        from_software.send(samples[64:])
        part = to_software.receive_part(timeout=5e-6)
        assert part.data == wanted[36:] and part.end

    await bridge(run)()


async def flush_waits_for_buffer(dut):
    """max_wait passes again and again while there is no buffer. Nothing is lost, and it works after a stop too."""
    bench = await Bench(dut).start(latency=20)
    header = PacketHeader(hops=[Hop(0)], memory_format=MemoryFormat.SC32).to_bytes(align=16)

    def run():
        to_software = bench.dma.to_software(0, descriptors=2, buffer_bytes=256, max_wait=20e-9)
        from_software = bench.dma.from_software(0)
        from_software.start()
        for stop in (False, True, False, True, False):
            to_software.start()
            packet = header + bench.rng.randbytes(16 * 12)
            for at in range(0, len(packet), 48):
                from_software.send(packet[at:at + 48], end=False)
                sleep(1e-6)  # only the first part gets the one buffer
            if not stop:
                from_software.send(bytes(16))
                check(to_software.receive(timeout=5e-6), packet + bytes(16))
            to_software.stop()
            if stop:
                from_software.send(bytes(16))
                from_software.flush()

    await bridge(run)()


async def no_buffer_left(dut):
    """A flush with nothing to put out does not keep a channel busy that has no buffer"""
    bench = await Bench(dut).start(latency=20)

    def run():
        to_software = bench.dma.to_software(0, descriptors=2, buffer_bytes=256, max_wait=4e-9)
        from_software = bench.dma.from_software(0)
        to_software.start()
        from_software.start()
        for _ in range(40):
            header = PacketHeader(hops=[Hop(0)], memory_format=MemoryFormat.SC32).to_bytes()
            packet = header + bench.rng.randbytes(8 * bench.rng.randint(1, 8))
            from_software.send(packet)
            received = b""
            while len(received) < len(packet):
                # There is one buffer at a time, and the next one only when this one has been received
                if to_software.wait_for(to_software._done, 20e-6) & END:
                    end = bench.hardware.now() + 5e-6
                    while to_software.status & regs.STATUS_BUSY:
                        assert bench.hardware.now() < end, "still busy"
                part = to_software.receive_part()
                assert part.data
                received += part.data
            assert received == packet and part.end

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
    packets = [bench.packet(channel % 2, samples=5000, memory_format=MemoryFormat.SC16) for channel in channels]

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

    def check_cut(received, sent) -> bool:
        """What arrived is the start of the packet, and one empty word that ends it. False if it is the whole packet."""
        if not received.error:
            check(received, sent)
            return False
        header = PacketHeader.from_bytes(sent)
        header_bytes = len(header.to_words()) * 8
        if len(received.data) <= header_bytes:
            assert received.data == sent[:len(received.data) - 8] + bytes(8)
        else:
            assert received.data[:header_bytes] == sent[:header_bytes]
            parts = zip(*(unpack(data[header_bytes:], header.memory_format) for data in (received.data, sent)))
            for got, whole in parts:
                assert got.tolist() == whole[:len(got) - 1].tolist() + [0]
        return True

    def run():
        to_software = bench.dma.to_software(0, descriptors=8, buffer_bytes=8192)
        from_software = bench.dma.from_software(0, descriptors=4, buffer_bytes=4096)
        to_software.start()
        for _ in range(12):
            # Mostly before even the first descriptor has been read. But it can also be late enough for the whole packet to leave.
            from_software.start()
            short = bench.packet(samples=1)
            from_software.send(short)
            from_software.stop()
            bench.hardware.wait_interrupt(bench.rng.choice((0, latency * bench.clock_ns * 1e-9)))

            from_software.start()
            first = bench.packet(samples=3500)
            from_software.send(first)
            for _ in range(bench.rng.randrange(max(60, latency // 5))):
                from_software.status  # takes some time
            from_software.stop()
            assert from_software.head == 0
            from_software.start()
            second = bench.packet()
            from_software.send(second)
            received = to_software.receive()
            for sent in (short, first):
                if received.data[8:12] == sent[8:12]:  # the tag
                    if check_cut(received, sent) and sent is first:
                        cut_short.append(len(received.data))
                    received = to_software.receive()
            check(received, second)
            from_software.flush()
            from_software.stop()

    await bridge(run)()
    dut._log.info(f"cut short after {cut_short} bytes")
    assert len(cut_short) >= at_least


async def stop_to_software(dut, discard, latency=40, stall=0.0, max_wait=1e-3):
    """Stopping the receiving side throws away the rest of a packet, and with discard the next ones too

    The first packet saturates, and nothing of that is left in the next one.
    """
    bench = await Bench(dut).start(latency=latency, stall=stall)

    def run():
        to_software = bench.dma.to_software(0, descriptors=6, buffer_bytes=4096, max_wait=max_wait)
        from_software = bench.dma.from_software(0, descriptors=16, buffer_bytes=4096)
        from_software.start()
        for _ in range(6):
            to_software.start()
            second, third = bench.packet(samples=30), bench.packet(samples=40)
            header = PacketHeader(hops=[Hop(0)], tag=bench.tag + 1, memory_format=MemoryFormat.SC32,
                                  memory_format_out=MemoryFormat.SC16).to_bytes()
            bench.tag += 1
            first = header + b"\xff\xff\xff\x7f" * 5000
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
                    check(received, header + b"\xff\x7f" * 5000, saturated=True)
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
        # This event has ended the wait, which has switched the interrupt off again
        assert channel.read(regs.ADDR_IRQ_ENABLE) == 0
        assert dut.o_irq.value == 0
        channel.write(regs.ADDR_IRQ_ENABLE, EVENT_ERROR)
        assert channel.read(regs.ADDR_IRQ_PENDING) & EVENT_ERROR
        assert dut.o_irq.value == 1
        channel.write(regs.ADDR_IRQ_ENABLE, 0)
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
            from_software.send(bench.packet(samples=300, memory_format=MemoryFormat.SC16))
            from_software.wait_for(lambda: False, 20e-6)

        def restart():
            from_software.flush()
            from_software.stop()
            from_software.start()

        def send_the_last_beat_alone():
            """All buffers are read when the error comes, so only flush() can tell that the packet is lost"""
            packet = PacketHeader(hops=[Hop(0)], memory_format=MemoryFormat.SC32).to_bytes()
            from_software.send(packet + bytes(256 + 16 - len(packet)))
            from_software.flush()

        good()
        restart()
        memory.read_errors = {from_software.buffers.address + 256}
        expect(from_software, ChannelError.BUS_READ, send_the_last_beat_alone)
        memory.read_errors = set()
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
            channel.ring.sync_for_device(channel.next * 32, 32)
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


async def bad_reads(dut):
    """An error in the last read of a packet, while another channel keeps the memory busy: the packet never looks like a good one

    The channel can only stop when the memory has taken the request that it makes at this time. Until then more data comes.
    """
    bench = await Bench(dut).start(latency=30, stall=0.5, max_open=3)  # with 3 also data of the packet behind it comes
    rng = bench.rng
    working = [True]

    def load():
        channel = bench.dma.from_software(1, descriptors=8, buffer_bytes=16384)
        channel.start()
        packet = PacketHeader(hops=[Hop(1)], memory_format=MemoryFormat.SC32).to_bytes(align=16) + bytes(16384)
        while working:
            channel.send(packet)
        channel.flush()

    def take_load():
        channel = bench.dma.to_software(1, descriptors=16, buffer_bytes=8192)
        channel.start()
        while True:
            try:
                channel.receive_part(timeout=100e-6)
            except TimeoutError:
                if not working:
                    return

    def run():
        to_software = bench.dma.to_software(0, descriptors=40, buffer_bytes=2048)
        from_software = bench.dma.from_software(0, descriptors=8, buffer_bytes=4096)
        to_software.start()
        marked = 0
        for _ in range(16):
            from_software.start()
            packets = [bench.packet(samples=rng.randint(200, 420), memory_format=MemoryFormat.SC32) for _ in range(5)]
            bad = rng.randrange(5)
            packets[bad] = packets[bad][:(len(packets[bad]) - 16) // 256 * 256 + 16]  # the last read is only one beat
            bench.memory.read_errors = {from_software.buffers.address + bad * 4096 + len(packets[bad]) - 16}
            queue(from_software, packets)
            refused(DmaError, from_software.wait_for, lambda: False, 300e-6)
            assert (from_software.error, from_software.head) == (ChannelError.BUS_READ, bad)
            from_software.stop()
            bench.memory.read_errors = set()
            from_software.start()
            good = packets[:bad] + [bench.packet(samples=5)]
            from_software.send(good[-1])
            from_software.flush()
            from_software.stop()
            while good:
                received = to_software.receive()
                if received.error:  # the start of a packet, nothing from the error on, and one empty word
                    marked += 1
                    start = received.data[:-8]
                    assert any(packet.startswith(start) for packet in [*good[:-1], packets[bad][:-16]]), f"{len(start)} bytes, packet {bad}"
                else:
                    assert received.data in good, f"a packet of {len(received.data)} bytes looks good, and the error was in packet {bad}"
                    good = good[good.index(received.data) + 1:]  # what has not left yet is lost
        assert marked > 8
        working.clear()

    tasks = [cocotb.start_soon(bridge(function)()) for function in (take_load, load, run)]
    for task in reversed(tasks):
        await task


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
        to_software.write(regs.ADDR_IRQ_ENABLE, EVENT_DONE)
        assert dut.o_irq.value == 0
        packet = bench.packet(samples=50)
        from_software.send(packet)
        assert bench.hardware.wait_interrupt(1e-3)
        assert bench.hardware.read_register(0xC) == 1 << 8
        assert to_software.read(regs.ADDR_IRQ_PENDING) == EVENT_DONE
        check(to_software.receive(), packet)
        assert dut.o_irq.value == 0
        assert from_software.read(regs.ADDR_IRQ_PENDING) == EVENT_DONE
        from_software.write(regs.ADDR_IRQ_ENABLE, EVENT_DONE)
        assert bench.hardware.read_register(0xC) == 1
        assert dut.o_irq.value == 1
        from_software.write(regs.ADDR_IRQ_PENDING, 6)
        assert bench.hardware.read_register(0xC) == 1
        from_software.write(regs.ADDR_IRQ_PENDING, 1)
        assert bench.hardware.read_register(0xC) == 0
        assert dut.o_irq.value == 0

    await bridge(run)()


async def sleeping_waits(dut):
    """A wait sleeps until something happens in its own channel, also while another one has an event that nobody waits for"""
    bench = await Bench(dut).start(latency=20)
    waits = []
    wait_interrupt = bench.hardware.wait_interrupt
    bench.hardware.wait_interrupt = lambda seconds: waits.append(seconds) or wait_interrupt(seconds)

    def run():
        to_software = bench.dma.to_software(0, descriptors=3, buffer_bytes=1024)
        from_software = bench.dma.from_software(0, descriptors=3, buffer_bytes=1024)
        to_software.start()
        from_software.start()
        packet = bench.packet(samples=50)
        from_software.send(packet)
        check(to_software.receive(), packet)
        assert from_software.read(regs.ADDR_IRQ_PENDING) & EVENT_DONE
        waits.clear()
        refused(TimeoutError, to_software.receive, timeout=20e-6)
        assert len(waits) <= 2, waits  # the second one if software has seen the packet in memory before its event came

        # The other way round: nobody takes the data, so there is no buffer for more of it
        start = PacketHeader(hops=[Hop(0)], memory_format=MemoryFormat.SC32).to_bytes(align=16)
        from_software.send(start, end=False)
        full = False
        while not full:
            waits.clear()
            try:
                from_software.send(bytes(1024), end=False, timeout=20e-6)
            except TimeoutError:
                full = True
        assert to_software.read(regs.ADDR_IRQ_PENDING) & EVENT_DONE
        assert len(waits) <= 2, waits  # the second one if the last buffer before it was still on its way

        # Nothing comes from a channel that is stopped, also if it has an event of an error that nobody has cleared
        bench.dma.reset()
        for channel in to_software, from_software:
            channel.write(regs.ADDR_IRQ_ENABLE, EVENT_ERROR)  # as Ctrl+C at the very end of a wait can leave it
            channel.stop()
            assert channel.read(regs.ADDR_IRQ_PENDING) & EVENT_ERROR and channel.read(regs.ADDR_IRQ_ENABLE) == 0
        waits.clear()
        refused(DmaError, to_software.receive, timeout=None)
        assert not waits

        # It can still be on after Ctrl+C at the very end of a wait. Then the next call switches it off, also if it does not sleep.
        to_software.start()
        from_software.start()
        for channel, call in (from_software, lambda: from_software.send(packet)), (to_software, to_software.receive):
            channel.write(regs.ADDR_IRQ_ENABLE, EVENT_DONE)
            call()
            assert channel.read(regs.ADDR_IRQ_ENABLE) == 0
        for channel in to_software, from_software:
            channel.stop()

        # While the DMA reads two buffers, and until the blocks have taken all of it, flush() sleeps too
        long_packet = bench.packet(samples=230, memory_format=MemoryFormat.SC32)
        to_software.start()
        from_software.start()
        waits.clear()
        from_software.send(long_packet)
        from_software.flush()
        assert 1 <= len(waits) <= 5, waits
        check(to_software.receive(), long_packet)

        # The error from before the start is over, so it wakes nobody
        waits.clear()
        refused(TimeoutError, to_software.receive, timeout=20e-6)
        assert len(waits) <= 2, waits  # the second one if software has seen the packet in memory before its event came

        # The DMA has read a packet, which waits for its blocks. While flush() sleeps, another thread ends that with a reset, or is in the
        # middle of stop_all(): then the channel stays active, because nobody takes the end of the packet. The sender hears of both.
        to_software.stop()
        sleep_and_count = bench.hardware.wait_interrupt
        for other_thread in lambda _: bench.dma.reset(), lambda _: from_software.write(regs.ADDR_CONTROL, 0):
            from_software.send(packet)
            from_software.wait_for(lambda: from_software.head == from_software.next, 20e-6)
            refused(TimeoutError, from_software.flush, timeout=5e-6)
            bench.hardware.wait_interrupt = other_thread
            refused(DmaError, from_software.flush)
            bench.hardware.wait_interrupt = sleep_and_count
            refused(DmaError, from_software.flush)
            refused(DmaError, from_software.send, packet)
            refused(DmaError, from_software.send_in_place, (from_software.buffers, 0, 16))
            bench.dma.reset()
            from_software.stop()
            from_software.start()

        # Somebody else stops all channels, which makes no interrupt. The wait looks again after a second at the latest.
        from_software.stop()
        to_software.start()

        def stopped_meanwhile(seconds):
            waits.append(seconds)
            bench.dma.stop_all()
        bench.hardware.wait_interrupt = stopped_meanwhile
        for timeout in (600, None):
            waits.clear()
            refused(DmaError, to_software.receive, timeout=timeout)
            assert waits == [1.0]
            to_software.stop()
            to_software.start()

    await bridge(run)()


async def meanwhile(dut):
    """wait_for() overlooks nothing that happens between its looks at the ring and at the channel"""
    bench = await Bench(dut).start()
    read_register = bench.hardware.read_register

    def run():
        to_software = bench.dma.to_software(0, descriptors=3, buffer_bytes=1024)
        from_software = bench.dma.from_software(0, descriptors=3, buffer_bytes=1024)
        packet = bench.packet(samples=50)

        def arrive():
            from_software.send(packet)
            while to_software.head == to_software.next:
                pass

        # A packet arrives right behind the look at the ring. Its event ends the wait all the same.
        to_software.start()
        from_software.start()
        looks = []

        def look():
            looks.append(to_software._done())
            if len(looks) == 1:
                arrive()
            return looks[-1]
        begin = bench.hardware.now()
        to_software.wait_for(look, 100e-6)
        assert bench.hardware.now() - begin < 50e-6, looks
        check(to_software.receive(), packet)

        # And then the channel stops, before the look at it. The packet comes first, and the error after that.
        for stop in bench.dma.reset, bench.dma.stop_all:
            def read_status(offset):
                if offset == to_software.window + regs.ADDR_STATUS:
                    bench.hardware.read_register = read_register
                    arrive()
                    stop()
                return read_register(offset)
            bench.hardware.read_register = read_status
            check(to_software.receive(), packet)
            refused(DmaError, to_software.receive)
            for channel in to_software, from_software:
                channel.stop()
                channel.start()

    await bridge(run)()


async def start_again(dut):
    """start() begins with a ring as new, whatever has stopped the channel. When it is refused it changes nothing."""
    bench = await Bench(dut).start()

    def run():
        to_software = bench.dma.to_software(0, descriptors=5, buffer_bytes=1024)
        from_software = bench.dma.from_software(0, descriptors=4, buffer_bytes=1024)
        channels = to_software, from_software

        def exchange(count):
            for packet in [bench.packet(samples=50) for _ in range(count)]:
                from_software.send(packet, timeout=50e-6)
                check(to_software.receive(timeout=50e-6), packet)

        # Somebody else stops them, wherever they are in their rings
        for count in range(1, 7):
            for channel in channels:
                channel.start()
            exchange(count)
            bench.dma.stop_all()

        # stop() fails because nobody takes the packet. When somebody does, the channel stops after all.
        for channel in channels:
            channel.start()
        exchange(2)
        to_software.stop()
        from_software.send(bench.packet(samples=50))
        from_software.wait_for(lambda: from_software.head == from_software.next, 20e-6)
        sleep(1e-6)  # until the router is full of it. Before that the end of a packet that is cut short has room there, and the channel stops.
        refused(TimeoutError, from_software.stop, timeout=5e-6)
        refused(DmaError, from_software.start)
        refused(DmaError, from_software.send, bench.packet(samples=50), timeout=50e-6)
        to_software.start()
        to_software.receive(timeout=50e-6)  # the packet, or what is left of it
        while from_software.status & regs.STATUS_ACTIVE:
            pass
        from_software.start()
        exchange(6)

        # What has arrived is still there after a start() that is refused
        packet = bench.packet(samples=50)
        from_software.send(packet)
        to_software.wait_for(to_software._done, 20e-6)
        for channel in channels:
            refused(DmaError, channel.start)
        check(to_software.receive(timeout=50e-6), packet)
        exchange(6)

        # A packet without an end does not hide that the channel has stopped
        header = PacketHeader(hops=[Hop(0)], memory_format=MemoryFormat.SC32).to_bytes(align=16)
        from_software.send(header, end=False)
        refused(RuntimeError, from_software.flush)
        bench.dma.reset()
        refused(DmaError, from_software.flush)

    await bridge(run)()


def interrupt(place: int, call, *args) -> int:
    """Calls it, with a KeyboardInterrupt right before this instruction of the driver. Returns how many instructions there were."""
    count = 0

    def trace(frame, event, _):
        nonlocal count
        if frame.f_code.co_filename != sgdma_1_0.__file__:
            return None
        frame.f_trace_opcodes = True
        if event == "opcode":
            count += 1
            if count == place:
                raise KeyboardInterrupt
        return trace

    sys._getframe().f_trace_opcodes = True  # CPython 3.12 traces instructions only if a frame wants it before settrace()
    sys.settrace(trace)
    try:
        call(*args)
    except KeyboardInterrupt:
        pass
    finally:
        sys.settrace(None)
    return count


async def ctrl_c(dut):
    """Ctrl+C anywhere in the driver, in a program that goes on with its channels: no data gets mixed up, and nothing waits for ever

    The next call goes on where the last one was, or raises an error. Then stop() and start() help.
    """
    bench = await Bench(dut).start()
    rng = bench.rng

    def run():
        to_software = bench.dma.to_software(0, descriptors=12, buffer_bytes=256)
        from_software = bench.dma.from_software(0, descriptors=12, buffer_bytes=256)
        place = bench.hardware.allocate(1024, 256, device_writes=False)
        sent = []  # and not received. A part of it can be lost.

        def packet() -> bytes:
            sent.append(bench.packet(samples=rng.randint(1, 100), memory_format=MemoryFormat.SC32))
            return sent[-1]

        def send_in_place():
            place.sync_for_cpu(0, 1024)
            data = packet()
            place.write(0, data)
            middle = len(data) // 32 * 16
            from_software.send_in_place((place, 0, middle), (place, middle, len(data) - middle))

        def restart(channel):
            channel.stop()
            assert channel.read(regs.ADDR_IRQ_ENABLE) == 0
            channel.start()

        calls = [lambda: from_software.send(packet()), send_in_place, from_software.flush, lambda: restart(from_software),
                 to_software.receive, to_software.receive_part, lambda: restart(to_software)]
        lengths = [0] * len(calls)
        to_software.start()
        from_software.start()
        errors = 0
        for number in range(16 * len(calls)):
            for _ in range(2):
                from_software.send(packet())
            from_software.flush()
            kind = number % len(calls)
            lengths[kind] = max(lengths[kind], interrupt(rng.randint(0, lengths[kind]), calls[kind]))
            assert lengths[kind] > 100
            try:
                from_software.send(packet(), timeout=50e-6)
            except (DmaError, RuntimeError):
                errors += 1
                restart(from_software)
                from_software.send(packet(), timeout=50e-6)
            while sent:
                try:
                    received = to_software.receive(timeout=50e-6)
                except (DmaError, RuntimeError):
                    errors += 1
                    restart(to_software)
                    from_software.send(packet(), timeout=50e-6)
                    continue
                if not received.error:
                    assert received.data in sent, f"{len(received.data)} bytes that nobody has sent like this, or that have come before"
                    del sent[:sent.index(received.data) + 1]
        dut._log.info(f"{errors} calls were refused after an interruption")
        assert errors > 10

        # While the buffers of a packet are joined it is not lost yet
        restart(to_software)
        from_software.send(packet())
        with mock.patch.object(sgdma_1_0, "ReceivedPacket", side_effect=KeyboardInterrupt):
            refused(KeyboardInterrupt, to_software.receive)
        check(to_software.receive(timeout=50e-6), sent[-1])

    await bridge(run)()


parameterize_test(registers_answer, "registers")
parameterize_test(short_timeouts, "one_packet_at_a_time")
parameterize_test(random_packets, "random_packets_ddr", latency=70, stall=0.0, packets=60)
parameterize_test(random_packets, "random_packets_slow_memory", latency=150, stall=0.6, packets=40)
parameterize_test(random_packets, "random_packets_fast_memory", latency=0, stall=0.0, packets=60)
parameterize_test(random_packets, "random_packets_in_many_parts", latency=30, stall=0.3, packets=40,
                  max_waits=(4e-9, 300e-9))
parameterize_test(conversions, "format_conversions")
parameterize_test(all_lengths, "lengths")
parameterize_test(separate_buffers, "header_and_samples_apart")
parameterize_test(in_place, "send_without_copying")
for sample_format in MemoryFormat:
    parameterize_test(throughput, f"throughput_{sample_format.name.lower()}", memory_format=sample_format, fraction=0.97)
parameterize_test(no_buffers_nothing_lost, "waits_for_buffers")
parameterize_test(impatient_receiver, "receive_timeouts")
parameterize_test(wrong_calls, "driver_refuses")
parameterize_test(data_now_and_then, "rare_data", max_wait=5e-6, between=12e-6)
# The way to the channel takes up to 1 us, which hides that a short max_wait ends too early
parameterize_test(data_now_and_then, "rare_data_long_wait", max_wait=50e-6, between=80e-6, count=5)
parameterize_test(data_now_and_then, "slow_data", max_wait=10e-6, between=2.5e-6)
parameterize_test(switch_max_wait, "max_wait_switched")
parameterize_test(rest_of_a_sample, "max_wait_packed_samples")
parameterize_test(flush_waits_for_buffer, "max_wait_without_buffer")
parameterize_test(no_buffer_left, "idle_after_flush")
parameterize_test(many_short_packets, "short_packets_wait")
parameterize_test(many_open_bursts, "open_bursts")
parameterize_test(stop_from_software, "stop_while_sending", latency=40, at_least=4)
parameterize_test(stop_from_software, "stop_while_sending_slow_memory", latency=700, at_least=1)
parameterize_test(stop_to_software, "stop_while_receiving", discard=False)
parameterize_test(stop_to_software, "stop_while_receiving_slow_memory", discard=False, latency=700, stall=0.8)
parameterize_test(stop_to_software, "stop_and_discard", discard=True)
parameterize_test(stop_to_software, "stop_with_short_max_wait", discard=False, stall=0.5, max_wait=20e-9)
parameterize_test(stop_to_software, "discard_with_short_max_wait", discard=True, latency=300, max_wait=100e-9)
parameterize_test(errors, "errors_and_recovery")
parameterize_test(meanwhile, "between_two_looks")
parameterize_test(start_again, "starts_again")
parameterize_test(ctrl_c, "interrupted_calls")
parameterize_test(dropped_packets, "drop_reasons")
parameterize_test(bad_reads, "errors_under_load")
parameterize_test(interrupts, "interrupt_events")
parameterize_test(sleeping_waits, "waits_sleep")
