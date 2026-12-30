# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""axi_sgdma with a clock of its own for the router: the tests of dsp_coproc_loopback with clocks of any ratio

And tests for what crosses from one clock to the other: a sample in every clock, dropped and stopped packets, and resets, those
of the hardware and the one that software can give.
"""
import cocotb
from cocotb.task import bridge
from cocotb.triggers import ClockCycles, FallingEdge
from vcst.utils import set_top_level

from dsp_coproc_python import cocotb_dsp_coproc_loopback_1_0 as loopback
from dsp_coproc_python.coco_dma_bench_1_0 import Bench, check, queue, refused, sleep, with_clocks
from dsp_coproc_python.coco_helpers_1_0 import parameterize_test
from dsp_coproc_python.packet_1_0 import Hop, MemoryFormat, PacketHeader
from dsp_coproc_python.registers import axi_sgdma_channel_regs_1_0 as regs
from dsp_coproc_python.registers import axi_sgdma_global_regs_1_0 as global_regs
from dsp_coproc_python.sgdma_1_0 import ChannelError, DmaError, DropReason

set_top_level("axi_sgdma_two_clocks_1_0", "entity", "dsp_coproc")


async def watch(dut, signal, clocks: list):
    """Counts the clocks of i_clk_flow, and notes for each bit of signal in which ones it was 1"""
    clock = 0
    while True:
        await FallingEdge(dut.i_clk_flow)
        value = str(signal.value)
        for bit, times in enumerate(clocks):
            if value[bit] == "1":
                times.append(clock)
        clock += 1


async def every_clock(dut, memory_format, flows=1):
    """Once a packet runs, a sample of it moves in every single clock of i_clk_flow, from software and to software"""
    bench = await Bench(dut).start(latency=92)  # 280 ns
    count = 30000
    packets = [bench.packet(k, samples=count, memory_format=memory_format) for k in range(flows)]
    sent, taken = ([[] for _ in range(len(signal))] for signal in (dut.o_word_sent, dut.o_word_taken))
    watchers = [cocotb.start_soon(watch(dut, signal, clocks))
                for signal, clocks in ((dut.o_word_sent, sent), (dut.o_word_taken, taken))]

    def run(channel):
        to_software = bench.dma.to_software(channel, buffer_bytes=16384)
        from_software = bench.dma.from_software(channel, buffer_bytes=16384)
        to_software.start()
        from_software.start()
        from_software.send(packets[channel])
        check(to_software.receive(), packets[channel])

    for task in [cocotb.start_soon(bridge(run)(channel)) for channel in range(flows)]:
        await task
    for watcher in watchers:
        watcher.cancel()
    for name, all_clocks in (("from software", sent), ("to software", taken)):
        for channel in range(flows):
            clocks = all_clocks[channel]
            assert len(clocks) >= count
            running = clocks[-count + 200:]  # without the start, when the first data of the memory comes in
            missed = running[-1] - running[0] + 1 - len(running)
            dut._log.info(f"channel {channel} {name}: {len(running)} samples in {running[-1] - running[0] + 1} clocks")
            assert missed == 0, f"{missed} clocks without a sample {name}"


async def each_drop_counts(dut, stops):
    """Packets that the router drops, as many and as short as possible: each one counts once, and good ones arrive

    With stops: the channel stops when nothing is left, and starts again at once.
    """
    bench = await Bench(dut).start(latency=10)
    rng = bench.rng
    channels = range(bench.dma.num_from_software)
    dropped = [[] for _ in channels]
    watcher = cocotb.start_soon(watch(dut, dut.o_dropped, dropped))
    good = {}

    def bad_packet():
        whole = bench.packet(samples=20)
        return rng.choice(((DropReason.BAD_HEADER, bytes(4)), (DropReason.BAD_HEADER, bytes(rng.randint(1, 60) * 4)),
                           (DropReason.TOO_SHORT, whole[:40]), (DropReason.UNKNOWN_BLOCK, bench.packet(channel=200))))

    def sender(number):
        channel = bench.dma.from_software(number, descriptors=40, buffer_bytes=1024)
        count = 0
        for _ in range(6):
            channel.start()
            for _ in range(rng.randint(1, 60)):
                if rng.random() < 0.1:
                    packet = bench.packet(0, samples=rng.randint(1, 30))
                    good[PacketHeader.from_bytes(packet).tag] = packet  # bench.tag can be that of another sender already
                else:
                    reason, packet = bad_packet()
                    count += 1
                channel.send(packet)
            channel.flush()
            # The channel is not busy any more, so all of them have been counted
            assert channel.dropped == count
            assert channel.drop_reason == (reason if count else DropReason.NONE)
            if stops:
                channel.stop()
                assert channel.dropped == count
            else:
                channel.write(regs.ADDR_CONTROL, 0)
                while channel.status & regs.STATUS_ACTIVE:
                    pass
                channel.next = 0
                channel.buffers.sync_for_cpu(0, channel.descriptors * channel.buffer_bytes)
        return count

    received = []

    def receiver():
        channel = bench.dma.to_software(0)
        channel.start()
        while True:
            try:
                received.append(channel.receive(timeout=20e-6))
            except TimeoutError:
                if finished:
                    return

    finished = []
    receiving = cocotb.start_soon(bridge(receiver)())
    counts = [await task for task in [cocotb.start_soon(bridge(sender)(k)) for k in channels]]
    finished.append(True)
    await receiving
    watcher.cancel()
    assert counts == [len(clocks) for clocks in dropped]
    assert len(received) == len(good)
    for packet in received:
        check(packet, good[packet.header.tag])


async def stopped_while_waiting(dut):
    """A packet that waits for its route is dropped when its channel stops, once, and never the next one instead"""
    bench = await Bench(dut).start(latency=10)
    rng = bench.rng
    dropped = [[] for _ in range(bench.dma.num_from_software)]
    watcher = cocotb.start_soon(watch(dut, dut.o_dropped, dropped))

    def run():
        to_software = bench.dma.to_software(0, max_wait=1e-6)
        holds, waits = bench.dma.from_software(0), bench.dma.from_software(1)
        to_software.start()
        holds.start()
        header = PacketHeader(hops=[Hop(0)], memory_format=MemoryFormat.SC32, tag=0).to_bytes(align=16)
        count = 0
        for _ in range(25):
            holds.send(header, end=False)  # this one has the route until its end
            while not to_software.parts:
                try:
                    to_software.receive(timeout=0)
                except TimeoutError:
                    pass
            for _ in range(rng.randint(1, 3)):
                waits.start()
                waits.send(bench.packet(0, samples=rng.randint(1, 400)))
                end = bench.hardware.now() + 20e-6
                while not waits.status & regs.STATUS_WAITING:
                    assert bench.hardware.now() < end
                waits.stop()
                count += 1
                assert (waits.dropped, waits.drop_reason) == (count, DropReason.CHANNEL_STOPPED)
                assert not waits.status & regs.STATUS_WAITING
            # The next one comes as early as possible. It waits, and arrives.
            waits.start()
            packet = bench.packet(0, samples=rng.randint(1, 100))
            waits.send(packet)
            if rng.random() < 0.5:
                sleep(1e-6)
            holds.send(bytes(16))
            check(to_software.receive(timeout=50e-6), header + bytes(16))
            check(to_software.receive(timeout=50e-6), packet)
            waits.flush()
            assert waits.dropped == count
            waits.stop()
        return count

    count = await bridge(run)()
    watcher.cancel()
    assert [len(clocks) for clocks in dropped] == [0, count, *[0] * (len(dropped) - 2)]


async def dropped_behind(dut, count=450):
    """A packet waits for its route. Behind it everything is full of the shortest packets that the router drops, and
    it can do that with one in each clock of its own when the first one has left."""
    bench = await Bench(dut).start(latency=20)

    def run():
        to_software = bench.dma.to_software(0, max_wait=1e-6)
        holds, waits = bench.dma.from_software(1), bench.dma.from_software(0, descriptors=600, buffer_bytes=256)
        for channel in (to_software, holds, waits):
            channel.start()
        header = PacketHeader(hops=[Hop(0)], memory_format=MemoryFormat.SC32, tag=0).to_bytes(align=16)
        holds.send(header, end=False)
        while not to_software.parts:
            try:
                to_software.receive(timeout=0)
            except TimeoutError:
                pass
        good = bench.packet(0, samples=1, memory_format=MemoryFormat.SC32)
        queue(waits, [good] + [bytes(4)] * count)
        sleep(100e-6)  # until all FIFOs are full of them
        assert waits.dropped == 0
        holds.send(bytes(16))
        check(to_software.receive(), header + bytes(16))
        check(to_software.receive(), good)
        waits.flush()
        assert (waits.dropped, waits.drop_reason) == (count, DropReason.BAD_HEADER)
    await bridge(run)()


def short_packets(rng, count) -> list:
    """With their number as the tag, most of them very short"""
    return [PacketHeader(hops=[Hop(0)], tag=tag).to_bytes() + rng.randbytes(4 * rng.choice((1, 2, rng.randint(1, 200))))
            for tag in range(count)]


def restart(channel, rng) -> None:
    """Off and on again without a wait for the channel to stop, which the driver never does"""
    for _ in range(rng.randint(1, 3)):
        for _ in range(rng.choice((0, 0, 1, 2, 5, 15))):
            channel.status
        channel.write(regs.ADDR_CONTROL, 0)
        for _ in range(rng.choice((0, 0, 0, 1, 2))):
            channel.status
        channel.write(regs.ADDR_CONTROL, regs.CONTROL_ENABLE)


async def restarted_to_software(dut):
    """What a channel to software writes after a restart begins with the start of a packet, and nothing in it is old"""
    bench = await Bench(dut).start(latency=6, stall=0.1)
    rng = bench.rng
    # One round takes 160 of them at most: 114 of the shortest can go by in the 1.6 us of register accesses in which it discards them, and
    # 45 get into its buffers
    behind = 200
    sent = short_packets(rng, 520 + behind)

    def run():
        from_software = bench.dma.from_software(0, descriptors=len(sent) + 1, buffer_bytes=1024)
        to_software = bench.dma.to_software(0, descriptors=12, buffer_bytes=256, max_wait=rng.choice((0, 20e-9, 1e-6)))
        from_software.start()
        queue(from_software, sent)
        last_tag, whole = -1, 0
        while last_tag < len(sent) - behind:
            to_software.start()
            restart(to_software, rng)
            end = bench.hardware.now() + 200e-6
            sleep(3e-6)  # until head is back at 0
            while (head := to_software.head) < 4:
                assert bench.hardware.now() < end, "it does not go on"
            to_software.ring.sync_for_cpu(0, head * 32)  # the hardware goes on with the others
            to_software.buffers.sync_for_cpu(0, head * to_software.buffer_bytes)
            data = None
            for index in range(head):
                status = int.from_bytes(to_software.ring.read(index * 32 + 16, 8), "little")
                done, ends, error, starts = (status >> bit & 1 for bit in (32, 33, 35, 36))
                assert done and not error
                assert starts == (data is None), f"buffer {index} of {head} after a restart"
                data = (data or b"") + to_software.buffers.read(index * to_software.buffer_bytes, status & 0xFFFFFFFF)
                if ends:
                    tag = PacketHeader.from_bytes(data).tag
                    assert data == sent[tag] and tag > last_tag
                    data, last_tag, whole = None, tag, whole + 1
            to_software.stop(discard=rng.random() < 0.3)
        dut._log.info(f"{whole} whole packets")
    await bridge(run)()


async def restarted_quickly(dut):
    """A channel to software stops and starts before the other clock knows of the stop. Its max_wait works after that.

    With a max_wait of one clock it is over before that clock has answered.
    """
    bench = await Bench(dut).start(latency=5)
    rng = bench.rng
    header = PacketHeader(hops=[Hop(0)], memory_format=MemoryFormat.SC32).to_bytes(align=16)

    def run():
        from_software = bench.dma.from_software(0, descriptors=20, buffer_bytes=1024)
        to_software = bench.dma.to_software(0, descriptors=200, buffer_bytes=256, max_wait=1e-9 * bench.clock_ns)
        for number in range(40):
            to_software.start()
            from_software.start()
            for _ in range(3):
                from_software.send(header + bytes(16 * rng.randint(20, 50)))
            sleep(rng.randint(1, 60) * 1e-9 * bench.clock_ns)
            to_software.write(regs.ADDR_CONTROL, 0)
            sleep(rng.randint(1, 7) * 1e-9 * bench.clock_ns)
            to_software.write(regs.ADDR_CONTROL, regs.CONTROL_ENABLE)
            sleep(10e-6)
            head = to_software.head
            # Only max_wait can hand over a packet that has no end yet
            from_software.send(header + bytes(32), end=False)
            sleep(5e-6)
            assert to_software.head != head, f"restart {number}: max_wait does not work any more"
            from_software.stop()
            to_software.stop()

    await bridge(run)()


async def quiet_after_the_last_data(dut):
    """With the shortest max_wait too a channel to software is idle some time after its last packet, and stays idle"""
    bench = await Bench(dut).start(latency=5)
    packets = [PacketHeader(hops=[Hop(0)], memory_format=MemoryFormat.SC32).to_bytes(align=16) + bytes(16 * count)
               for count in (40, 41, 55)]

    def run():
        from_software = bench.dma.from_software(0, descriptors=8, buffer_bytes=1024)
        from_software.start()
        for clocks in (*range(1, 13), 16, 24, 32) * 2:
            to_software = bench.dma.to_software(0, descriptors=60, buffer_bytes=1024, max_wait=1e-9 * bench.clock_ns * (clocks - 0.5))
            to_software.start()
            for packet in packets:
                from_software.send(packet)
            sleep(5e-6)
            head = to_software.head
            assert head > 0
            for _ in range(20):
                assert not to_software.status & regs.STATUS_BUSY, f"busy without data, max_wait is {clocks} clocks"
            assert to_software.head == head
            to_software.stop()

    await bridge(run)()


async def started_with_discard(dut):
    """A channel to software starts while the discard bit is still set and short packets come all the time

    Each packet is thrown away whole or arrives whole.
    """
    bench = await Bench(dut).start(latency=2)
    rng = bench.rng
    running = [True]
    sent = {}

    def sender():
        from_software = bench.dma.from_software(0, descriptors=40, buffer_bytes=256)
        from_software.start()
        while running[0]:
            packet = bench.packet(samples=rng.randint(1, 6), memory_format=MemoryFormat.SC16, max_settings=1)
            sent[packet[8:12]] = packet
            from_software.send(packet)

    def receiver():
        to_software = bench.dma.to_software(0, descriptors=6, buffer_bytes=256)
        for _ in range(25):
            for _ in range(rng.randrange(4)):
                to_software.status
            write = to_software.write
            to_software.write = lambda register, value: write(
                register, value | regs.CONTROL_DISCARD if register == regs.ADDR_CONTROL else value)
            to_software.start()
            del to_software.write
            for _ in range(3):
                received = to_software.receive()
                check(received, sent[received.data[8:12]])
            to_software.stop(discard=True)
        running[0] = False

    for task in [cocotb.start_soon(bridge(run)()) for run in (receiver, sender)]:
        await task


async def restarted_from_software(dut):
    """A channel from software begins with its first descriptor again. Its packets arrive whole, or cut and with the error flag."""
    bench = await Bench(dut).start(latency=6, stall=0.1)
    rng = bench.rng
    sent = short_packets(rng, 40)
    received, finished = [], []

    def sender():
        channel = bench.dma.from_software(0, descriptors=len(sent) + 1, buffer_bytes=1024)
        for _ in range(8):
            channel.start()
            queue(channel, sent)
            restart(channel, rng)
            sleep(1e-6)
            channel.flush(timeout=300e-6)
            assert channel.head == len(sent)
            channel.stop()

    def receiver():
        channel = bench.dma.to_software(0, descriptors=40, buffer_bytes=1024, max_wait=1e-6)
        channel.start()
        while True:
            try:
                received.append(channel.receive(timeout=20e-6))
            except TimeoutError:
                if finished:
                    return

    receiving = cocotb.start_soon(bridge(receiver)())
    await bridge(sender)()
    finished.append(True)
    await receiving
    runs, expected = 0, 0
    for packet in received:
        if packet.error:
            expected = 0
            continue
        tag = packet.header.tag
        assert packet.data == sent[tag]
        assert tag in (expected, 0), f"packet {tag} comes after {expected - 1}"
        expected = tag + 1
        if expected == len(sent):
            runs, expected = runs + 1, 0
    assert runs >= 8


async def reset_in_the_middle(dut):
    """A reset of either clock's side, also in the middle of packets. After it everything works from the start."""
    bench = await Bench(dut).start(latency=20)
    rng = bench.rng

    def run():
        to_software = bench.dma.to_software(0, descriptors=6, buffer_bytes=1024, max_wait=rng.choice((0, 1e-6, 1e-3)))
        from_software = bench.dma.from_software(rng.randrange(bench.dma.num_from_software), buffer_bytes=4096)
        to_software.start()
        from_software.start()
        for _ in range(3):
            packet = bench.packet(0)
            from_software.send(packet)
            check(to_software.receive(timeout=100e-6), packet)
        assert from_software.dropped == 0
        # Now everything gets full, as nobody takes the packets, until nothing is on its way in the memory any more
        for _ in range(rng.randint(1, 3)):
            from_software.send(bench.packet(0, samples=rng.randint(1, 2000)))
        sleep(rng.uniform(40e-6, 41e-6))

    for _ in range(12):
        await bridge(run)()
        await bench.reset()


async def reset_at_any_time(dut):
    """A reset of either side, of one clock or more, while packets move in both directions, and of the memory port with it"""
    bench = await Bench(dut).start(latency=20, stall=0.1)
    rng = bench.rng

    def run(channel, packets):
        to_software = bench.dma.to_software(channel, descriptors=8, buffer_bytes=512)
        from_software = bench.dma.from_software(channel, descriptors=16, buffer_bytes=1024)
        to_software.start()
        from_software.start()
        for packet in packets:
            from_software.send(packet)
        return to_software

    for _ in range(40):
        channels = range(bench.dma.num_to_software)
        for channel in channels:
            await bridge(run)(channel, [bench.packet(channel, samples=rng.randint(1, 500)) for _ in range(3)])
        await ClockCycles(dut.i_clk, rng.randint(1, 500))
        await bench.reset(rng.choice((1, 1, 2, 5, 30)), with_memory=True)
        for channel in channels:
            packets = [bench.packet(channel, samples=rng.randint(1, 60)) for _ in range(2)]
            to_software = await bridge(run)(channel, packets)
            for packet in packets:
                check(await bridge(to_software.receive)(), packet)
        await bench.reset(with_memory=True)


def both_ways(bench) -> list:
    """(from software, to software) for each channel to software, with small buffers"""
    return [(bench.dma.from_software(k, descriptors=16, buffer_bytes=1024), bench.dma.to_software(k, descriptors=8, buffer_bytes=512))
            for k in range(bench.dma.num_to_software)]


def pass_through(bench, pairs) -> None:
    """Every channel starts, and packets arrive whole"""
    for number, (from_software, to_software) in enumerate(pairs):
        to_software.start()
        from_software.start()
        packets = [bench.packet(number, samples=bench.rng.randint(1, 60)) for _ in range(2)]
        for packet in packets:
            from_software.send(packet)
        for packet in packets:
            check(to_software.receive(timeout=100e-6), packet)


async def software_reset_at_any_time(dut):
    """Software resets the blocks while packets move in both directions. The memory goes on, so no burst may be cut.

    The hardware has all buffers back when a channel is stopped after it. The memory reports any access to them.
    """
    bench = await Bench(dut).start(latency=20, stall=0.1)
    rng = bench.rng
    slow = max(1, *(period / 5200 for period in bench.periods))  # all times are longer with a very slow clock
    times = []

    def run():
        pairs = both_ways(bench)
        sources = [from_software for from_software, _ in pairs]
        channels = [channel for pair in pairs for channel in pair]
        for number in range(40):
            bench.memory.latency = rng.choice((2, 20, 200))
            idle = rng.choice((None, None, None, *channels))  # one that does not run
            for channel in channels:
                if channel is not idle:
                    channel.start()
            for k, from_software in enumerate(sources):
                if from_software is not idle:
                    queue(from_software, [bench.packet(k, samples=rng.randint(1, 100)) for _ in range(6)])
            sleep(rng.choice((1e-9, rng.uniform(1e-9, 100e-9), rng.uniform(1e-9, 3e-6 * slow))))
            dropped = [channel.dropped for channel in sources]
            begin = bench.hardware.now()
            bench.dma.reset(timeout=20e-6 * slow)
            times.append(bench.hardware.now() - begin)
            for channel in channels:
                assert channel.error == (ChannelError.NONE if channel is idle else ChannelError.RESET)
                assert not channel.status & regs.STATUS_BUSY
                if channel is not idle:
                    refused(DmaError, channel.wait_for, lambda: False, 1e-6)
            for channel, before in zip(sources, dropped):
                assert 0 <= channel.dropped - before <= 6  # the count goes on. A packet that waits is dropped.
            for channel in channels:
                channel.stop(timeout=0)
                assert channel.head == 0 and channel.error == ChannelError.NONE
            sleep(rng.choice((1e-9, 2e-6 * slow)))
            pass_through(bench, pairs)
            for channel in channels:
                channel.stop(timeout=10e-6 * slow)

    await bridge(run)()
    dut._log.info(f"a reset takes {min(times) * 1e9:.0f} to {max(times) * 1e9:.0f} ns with the accesses to its register")


async def software_reset_of_a_full_channel(dut):
    """Nobody takes a packet, so its channel cannot stop. A reset by software ends that."""
    bench = await Bench(dut).start(latency=20)
    rng = bench.rng

    def run():
        pairs = both_ways(bench)
        for number in range(6):
            (from_software, to_software), *others = pairs[::rng.choice((1, -1))]
            to = pairs.index((from_software, to_software))
            running = number % 2  # the channel to software has run out of buffers, or does not run at all
            if running:
                to_software.start()
            from_software.start()
            queue(from_software, [bench.packet(to, samples=200, memory_format=MemoryFormat.SC16) for _ in range(12)])
            sleep(20e-6)
            refused(TimeoutError, from_software.stop, timeout=5e-6)
            refused(DmaError, from_software.start)  # not before it has stopped
            dropped = from_software.dropped
            bench.dma.reset(timeout=5e-6)
            assert from_software.dropped == dropped  # nothing of the packet comes to the router after the reset
            for channel in (from_software, to_software):
                channel.stop(timeout=0)
            pass_through(bench, pairs)
            for pair in pairs:
                for channel in pair:
                    channel.stop(timeout=10e-6)

    await bridge(run)()


async def software_reset_meets_others(dut):
    """The register of the reset. A channel that starts while it runs, and a reset by hardware in the middle of it."""
    bench = await Bench(dut).start(latency=20, stall=0.1)
    rng = bench.rng
    register = global_regs.ADDR_RESET

    await bench.registers.write_dword(register, 0xFFFFFFFE)  # does nothing
    assert await bench.registers.read_dword(register) == 0
    await bench.registers.write_dword(register, 1)
    assert await bench.registers.read_dword(register) == 1
    await bench.registers.write_dword(register, 1)           # one more changes nothing
    await ClockCycles(dut.i_clk, 1500)
    assert await bench.registers.read_dword(register) == 0

    pairs = await bridge(both_ways)(bench)
    channels = [channel for pair in pairs for channel in pair]
    stopped = 0
    for number in range(40):
        channel = rng.choice(channels)
        actions = [bridge(channel.start), lambda: bench.registers.write_dword(register, 1)]
        if number:
            rng.shuffle(actions)
        tasks = [cocotb.start_soon(actions[0]())]
        if number:
            await ClockCycles(dut.i_clk, rng.randint(1, 200))
        else:
            await tasks[0]  # this channel runs for sure, so the reset has to stop it
        tasks.append(cocotb.start_soon(actions[1]()))
        for task in tasks:
            await task
        while await bench.registers.read_dword(register):
            pass
        # It has the error, or runs because it came later. It is never one that is enabled and does nothing.
        stopped += await bridge(lambda: channel.error)() == ChannelError.RESET
        assert stopped, "the reset has not stopped a channel that ran"
        if await bridge(lambda: channel.error)() == ChannelError.NONE:
            await bridge(channel.stop)(timeout=10e-6)
        await bridge(channel.stop)(timeout=0)
        await bridge(pass_through)(bench, pairs)
        for channel in channels:
            await bridge(channel.stop)(timeout=10e-6)
    dut._log.info(f"{stopped} of 40 channels that started close to a reset were stopped by it")

    for _ in range(20):
        pairs = await bridge(both_ways)(bench)
        for number, (from_software, to_software) in enumerate(pairs):
            await bridge(to_software.start)()
            await bridge(from_software.start)()
            await bridge(from_software.send)(bench.packet(number, samples=300, memory_format=MemoryFormat.SC16))
        await bench.registers.write_dword(register, 1)
        await ClockCycles(dut.i_clk, rng.randint(1, 400))
        await bench.reset(rng.choice((1, 1, 2, 5)), with_memory=True)
        assert await bench.registers.read_dword(register) == 0
        await bridge(pass_through)(bench, await bridge(both_ways)(bench))
        await bench.reset(with_memory=True)


ALL = {
    "registers": (loopback.registers_answer, {}),
    "random_packets_ddr": (loopback.random_packets, dict(latency=70, stall=0.0, packets=60)),
    "random_packets_slow_memory": (loopback.random_packets, dict(latency=150, stall=0.6, packets=40)),
    "random_packets_fast_memory": (loopback.random_packets, dict(latency=0, stall=0.0, packets=60)),
    "random_packets_in_many_parts": (loopback.random_packets, dict(latency=30, stall=0.3, packets=40,
                                                                   max_waits=(4e-9, 300e-9))),
    "format_conversions": (loopback.conversions, {}),
    "lengths": (loopback.all_lengths, {}),
    "waits_for_buffers": (loopback.no_buffers_nothing_lost, {}),
    "receive_timeouts": (loopback.impatient_receiver, {}),
    "driver_refuses": (loopback.wrong_calls, {}),
    "rare_data": (loopback.data_now_and_then, dict(max_wait=5e-6, between=12e-6)),
    "slow_data": (loopback.data_now_and_then, dict(max_wait=10e-6, between=2.5e-6)),
    "max_wait_switched": (loopback.switch_max_wait, {}),
    "max_wait_packed_samples": (loopback.rest_of_a_sample, {}),
    "max_wait_without_buffer": (loopback.flush_waits_for_buffer, {}),
    "idle_after_flush": (loopback.no_buffer_left, {}),
    "short_packets_wait": (loopback.many_short_packets, {}),
    "open_bursts": (loopback.many_open_bursts, {}),
    "stop_while_sending": (loopback.stop_from_software, dict(latency=40, at_least=1)),
    "stop_while_sending_slow_memory": (loopback.stop_from_software, dict(latency=700, at_least=1)),
    "stop_while_receiving": (loopback.stop_to_software, dict(discard=False)),
    "stop_while_receiving_slow_memory": (loopback.stop_to_software, dict(discard=False, latency=700, stall=0.8)),
    "stop_and_discard": (loopback.stop_to_software, dict(discard=True)),
    "stop_with_short_max_wait": (loopback.stop_to_software, dict(discard=False, stall=0.5, max_wait=20e-9)),
    "discard_with_short_max_wait": (loopback.stop_to_software, dict(discard=True, latency=300, max_wait=100e-9)),
    "errors_and_recovery": (loopback.errors, {}),
    "errors_under_load": (loopback.bad_reads, {}),
    "drop_reasons": (loopback.dropped_packets, {}),
    "interrupt_events": (loopback.interrupts, {}),
    "waits_sleep": (loopback.sleeping_waits, {}),
    "between_two_looks": (loopback.meanwhile, {}),
    "starts_again": (loopback.start_again, {}),
    "interrupted_calls": (loopback.ctrl_c, {}),
    "many_drops": (each_drop_counts, dict(stops=False)),
    "many_drops_and_stops": (each_drop_counts, dict(stops=True)),
    "drops_behind_a_waiting_packet": (dropped_behind, {}),
    "stop_while_waiting": (stopped_while_waiting, {}),
    "restarts_to_software": (restarted_to_software, {}),
    "start_with_discard": (started_with_discard, {}),
    "quick_restarts": (restarted_quickly, {}),
    "quiet_after_max_wait": (quiet_after_the_last_data, {}),
    "restarts_from_software": (restarted_from_software, {}),
    "resets": (reset_in_the_middle, {}),
    "resets_at_any_time": (reset_at_any_time, {}),
    "software_resets": (software_reset_at_any_time, {}),
    "software_resets_while_full": (software_reset_of_a_full_channel, {}),
    "software_resets_and_others": (software_reset_meets_others, {}),
}
for name, (test, settings) in ALL.items():
    parameterize_test(with_clocks, name, test, **settings)
# Those that depend most on the crossings, at the ends of the range, and with the same clock on both sides
for ratio, clock_periods in {"flow_slow": (1750, 5200), "flow_fast": (5200, 1750), "same_clock": (3000, 3000), "real": (3056, 2222)}.items():
    for name in ("random_packets_ddr", "random_packets_in_many_parts", "stop_while_sending", "stop_while_receiving",
                 "stop_and_discard", "discard_with_short_max_wait", "many_drops", "drops_behind_a_waiting_packet",
                 "stop_while_waiting", "restarts_to_software", "start_with_discard", "quick_restarts", "quiet_after_max_wait",
                 "restarts_from_software", "resets", "resets_at_any_time", "software_resets", "software_resets_while_full",
                 "software_resets_and_others"):
        parameterize_test(with_clocks, f"{name}_{ratio}", ALL[name][0], clock_periods, **ALL[name][1])
# The clocks of a reset by software count on only one side, so its order matters most when they are far apart
for ratio, clock_periods in {"flow_very_slow": (1500, 30000), "flow_very_fast": (30000, 1500)}.items():
    parameterize_test(with_clocks, f"software_resets_{ratio}", software_reset_at_any_time, clock_periods, limit_ms=12)
for sample_format in MemoryFormat:
    parameterize_test(every_clock, f"every_clock_{sample_format.name.lower()}", memory_format=sample_format)
parameterize_test(every_clock, "every_clock_two_flows", memory_format=MemoryFormat.SC16, flows=2)
