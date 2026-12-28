# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Driver for the scatter gather DMA, for the board and for simulation

Everything that differs between the two is in the Hardware object; this module does not import cocotb.
See ip/axi_sgdma/hdl/pkg_axi_sgdma_1_0.vhd for the descriptors, and ip/axi_sgdma/docs for the registers.

    dma = Sgdma(hardware)
    to_software = dma.to_software(0)
    from_software = dma.from_software(0)
    to_software.start()
    from_software.start()
    from_software.send(header.to_bytes() + samples)
    packet = to_software.receive()

Each channel is for one thread at a time, and different channels can be used by different threads at the same time: one
sends, for example, while another one receives. Sgdma.reset() and stop_all() end the work of all channels.
"""
import math
from dataclasses import dataclass
from enum import IntEnum
from typing import Optional, Protocol

from dsp_coproc_python.packet_1_0 import PacketHeader
from dsp_coproc_python.registers import axi_sgdma_channel_regs_1_0 as regs
from dsp_coproc_python.registers import axi_sgdma_global_regs_1_0 as global_regs

DMA_ID = 0x44535044
DMA_VERSION = 1
CLOCK_HZ = 1.35e9 / 4.125  # 327.27 MHz, of the DMA (i_clk) in the complete design
FROM_SOFTWARE_WINDOW = 0x400
TO_SOFTWARE_WINDOW = 0x600
WINDOW_BYTES = 0x40

DESCRIPTOR_BYTES = 32
STATUS_OFFSET = 16
# Word 1 of a descriptor
LAST = 1 << 32
INTERRUPT = 1 << 33
# Word 2 of a descriptor
DONE = 1 << 32
END = 1 << 33
SATURATED = 1 << 34
ERROR = 1 << 35
START = 1 << 36

# Events of irq_enable and irq_pending
EVENT_DONE, EVENT_ERROR, EVENT_DROP = 1, 2, 4


class ChannelError(IntEnum):
    """Why a channel stopped by itself"""
    NONE = 0
    BUS_READ = 1
    BUS_WRITE = 2
    DESCRIPTOR = 3
    RING = 4
    RESET = 5  # by Sgdma.reset()


class DropReason(IntEnum):
    """Why the router dropped a packet"""
    NONE = 0
    BAD_HEADER = 1
    TOO_SHORT = 2
    UNKNOWN_BLOCK = 3
    IMPOSSIBLE_ROUTE = 4
    CHANNEL_STOPPED = 5


class DmaError(Exception):
    """A channel has stopped with an error"""


class DmaBuffer(Protocol):
    """Memory that the hardware can reach"""
    address: int  # as the hardware sees it

    def write(self, offset: int, data: bytes) -> None: ...

    def read(self, offset: int, size: int) -> bytes: ...

    def sync_for_device(self, offset: int, size: int) -> None:
        """The hardware may use this part from now on. What was written before is in memory when this returns."""

    def sync_for_cpu(self, offset: int, size: int) -> None:
        """The hardware is done with this part"""


class Hardware(Protocol):
    """What this driver needs from the platform"""

    def read_register(self, offset: int) -> int: ...

    def write_register(self, offset: int, value: int) -> None: ...

    def allocate(self, size: int, alignment: int, device_writes: bool, shared: bool = False) -> DmaBuffer:
        """shared: software and hardware use neighbouring words of it at the same time, so no cache may hold it"""

    def wait_interrupt(self, seconds: float) -> bool:
        """Returns when the interrupt is active, or after this time. False if it is not active.

        There is one for all channels, and only events that are switched on in IRQ_ENABLE make it. Channel.wait_for() does that
        while it sleeps, and switches all events of its channel off at the end. So does every call that sends or receives.
        Several threads can wait at the same time, and all of them see it.
        """

    def now(self) -> float:
        """Time in seconds"""


@dataclass(frozen=True)
class ReceivedPart:
    """What was in one buffer"""
    data: bytes
    start: bool      # it is the first one of a packet
    end: bool        # it is the last one of a packet. The flags below count only then.
    saturated: bool
    error: bool


@dataclass(frozen=True)
class ReceivedPacket:
    data: bytes      # the header, and the samples behind it
    saturated: bool
    error: bool      # a block found an error, or the packet was cut short

    @property
    def header(self) -> PacketHeader:
        return PacketHeader.from_bytes(self.data)


class Channel:
    """What both directions have in common: a ring of descriptors, each with a buffer of its own"""

    def __init__(self, hardware: Hardware, window: int, descriptors: int, buffer_bytes: int, device_writes: bool):
        if not 2 <= descriptors <= 0xFFFF or buffer_bytes <= 0 or buffer_bytes % 256:
            raise ValueError("a ring has 2 to 65535 buffers of a multiple of 256 bytes")
        self.hardware = hardware
        self.window = window
        self.descriptors = descriptors
        self.buffer_bytes = buffer_bytes
        self.ring = hardware.allocate(descriptors * DESCRIPTOR_BYTES, 64, device_writes=device_writes, shared=True)
        self.buffers = hardware.allocate(descriptors * buffer_bytes, 256, device_writes=device_writes)
        self.next = 0  # the next descriptor for software to use
        self.started = False
        self.unfinished = False  # a call has ended while the ring, TAIL and the variables here did not fit together

    def read(self, register: int) -> int:
        return self.hardware.read_register(self.window + register)

    def write(self, register: int, value: int) -> None:
        self.hardware.write_register(self.window + register, value)

    @property
    def status(self) -> int:
        return self.read(regs.ADDR_STATUS)

    @property
    def error(self) -> ChannelError:
        return ChannelError((self.status & regs.STATUS_ERROR) >> regs.STATUS_ERROR_OFFSET)

    @property
    def head(self) -> int:
        return self.read(regs.ADDR_HEAD)

    def after(self, index: int) -> int:
        return (index + 1) % self.descriptors

    def _check_stopped(self) -> None:
        """Both start() look here first: when they are refused, nothing in memory may have changed"""
        if self.status & regs.STATUS_ACTIVE:
            raise DmaError("the channel has not stopped: call stop() first, also after an error")

    def _check_finished(self) -> None:
        if self.unfinished:
            raise RuntimeError("the last call has not finished its work, because of a timeout or an interruption, so data can be missing: "
                               "stop the channel and start it again")

    def _start(self, tail: int) -> None:
        self.next = 0  # the hardware starts there too
        self.unfinished = False
        self.write(regs.ADDR_RING_BASE, self.ring.address & 0xFFFFFFFF)
        self.write(regs.ADDR_RING_BASE + 4, self.ring.address >> 32)
        self.write(regs.ADDR_RING_SIZE, self.descriptors)
        self.write(regs.ADDR_TAIL, tail)
        self.write(regs.ADDR_IRQ_PENDING, regs.IRQ_PENDING_EVENTS)
        self.write(regs.ADDR_CONTROL, regs.CONTROL_ENABLE)
        self.started = True

    def stop(self, control: int = 0, timeout: float = 1.0) -> None:
        """Stops at once. A packet that has not left or arrived completely is cut short.

        TimeoutError if the blocks do not take the end of a packet, or if the memory port does not answer. If the blocks never will, only
        Sgdma.reset() helps, and stop() after it.
        """
        self.started = False
        self.write(regs.ADDR_IRQ_ENABLE, 0)  # still on if Ctrl+C has come at the very end of the last wait
        self.write(regs.ADDR_CONTROL, control)
        end = self.hardware.now() + timeout
        while self.status & regs.STATUS_ACTIVE:
            if self.hardware.now() > end:
                raise TimeoutError("the channel does not stop: a packet from software cannot move on, which Sgdma.reset() ends, "
                                   "or the memory port does not work")
        for buffer in (self.ring, self.buffers):
            size = self.descriptors * (DESCRIPTOR_BYTES if buffer is self.ring else self.buffer_bytes)
            buffer.sync_for_cpu(0, size)

    def check_running(self) -> None:
        """DmaError if the channel has stopped by itself, or if somebody has stopped it"""
        status = self.status
        if error := ChannelError((status & regs.STATUS_ERROR) >> regs.STATUS_ERROR_OFFSET):
            raise DmaError(f"the channel stopped at descriptor {self.head}: {error.name}")
        # Not STATUS_ACTIVE: a channel that Sgdma.stop_all() of another thread is stopping keeps that until its packet has got its end
        if not (self.started and self.read(regs.ADDR_CONTROL) & regs.CONTROL_ENABLE):
            raise DmaError("the channel is not running")

    def wait_for(self, condition, timeout: Optional[float]):
        """The result of condition() as soon as it is true. Sleeps until an interrupt in between.

        DmaError if the channel does not run, or stops. What was done before it stopped still counts. When somebody else stops it, that
        makes no interrupt, so it can take a second until this notices.
        """
        end = None if timeout is None else self.hardware.now() + timeout
        try:
            while True:
                # Clear the event first: one that comes after the check below wakes us up again
                self.write(regs.ADDR_IRQ_PENDING, EVENT_DONE)
                if self.started and (result := condition()):  # else its ring tells of an earlier time
                    return result
                try:
                    self.check_running()
                except DmaError:
                    if self.started and (result := condition()):  # it was done between the two looks, before the channel stopped
                        return result
                    raise
                left = math.inf if end is None else end - self.hardware.now()
                if left <= 0:
                    raise TimeoutError("the DMA has not moved on in time: no packet has come, or no buffer has become free")
                # There is one interrupt for all channels. An event of this one that nobody waits for would keep it active, and then no
                # channel could sleep. So the events only count from here on, also those that have come already, until the wait ends.
                self.write(regs.ADDR_IRQ_ENABLE, EVENT_DONE | EVENT_ERROR)
                self.hardware.wait_interrupt(min(left, 1.0))
        finally:
            self.write(regs.ADDR_IRQ_ENABLE, 0)  # also without a sleep: Ctrl+C can have left it on

    def _write_descriptor(self, index: int, address: int, length: int, flags: int) -> None:
        words = (address, length | flags, 0, 0)
        self.ring.write(index * DESCRIPTOR_BYTES, b"".join(word.to_bytes(8, "little") for word in words))
        # Also where the ring is in no cache: this is the barrier that lets the descriptor get to memory before TAIL is written
        self.ring.sync_for_device(index * DESCRIPTOR_BYTES, DESCRIPTOR_BYTES)


class FromSoftware(Channel):
    """Sends packets"""
    open = False

    def start(self) -> None:
        self._check_stopped()
        # Sgdma.stop_all(), and a stop() that has ended with a TimeoutError, have left some buffers to the hardware
        self.buffers.sync_for_cpu(0, self.descriptors * self.buffer_bytes)
        self.ring.sync_for_device(0, self.descriptors * DESCRIPTOR_BYTES)
        self.released = 0  # the buffers before this one are for software again
        self.open = False  # the packet that was sent last has no end yet
        self._start(tail=0)

    def send(self, *parts: bytes, end: bool = True, timeout: Optional[float] = 1.0) -> None:
        """Sends one packet: a header and samples, in one or more parts

        Returns when all of it is in buffers, which can be before it has left. The packet can be larger
        than all buffers together. Each part starts in a new buffer, so all but the last must be a
        multiple of 16 bytes long; the last one a multiple of 4.

        With end=False the packet goes on with the next call, so samples can be sent as they come in. Then
        the last part must be a multiple of 16 bytes long too. A packet can only end together with data, at
        least one whole sample, so keep a piece back until it is known whether another one follows. Until its
        end the packet keeps its blocks, and packets of other channels to them wait.

        After a TimeoutError or a KeyboardInterrupt in the middle of the data the channel must be stopped and started again.
        RuntimeError if it is not, because the next packet would be joined to the half that was sent.
        DmaError if the channel has stopped. If it stops later, the next call says so, or flush().
        """
        self._check_ready()
        chunks = [part[at:at + self.buffer_bytes] for part in parts for at in range(0, len(part), self.buffer_bytes)]
        if (not chunks or any(len(chunk) % 16 for chunk in chunks[:-1]) or len(chunks[-1]) % (4 if end else 16)):
            raise ValueError("a part of the packet has a length the DMA cannot send")
        for number, chunk in enumerate(chunks):
            self.wait_for(self._release, timeout)
            offset = self.next * self.buffer_bytes
            self.buffers.write(offset, chunk)
            self.unfinished = True
            self.buffers.sync_for_device(offset, len(chunk))
            self._send_buffer(self.buffers.address + offset, len(chunk), end and number == len(chunks) - 1)
        self.unfinished = False

    def send_in_place(self, *parts, timeout: Optional[float] = 1.0) -> None:
        """Sends one packet that is in DMA memory already, without copying it

        Each part is (buffer from hardware.allocate, offset, size). Each starts at a multiple of 16 bytes,
        and all but the last are a multiple of 16 bytes long. Do not change them before flush() returns, and then
        sync_for_cpu() of the buffer.
        """
        self._check_ready()
        for number, (buffer, offset, size) in enumerate(parts):
            self.wait_for(self._release, timeout)
            self.unfinished = True
            buffer.sync_for_device(offset, size)
            self._send_buffer(buffer.address + offset, size, number == len(parts) - 1)
        self.unfinished = False

    def _check_ready(self) -> None:
        self.check_running()
        self._check_finished()

    def _send_buffer(self, address: int, size: int, last: bool) -> None:
        self._write_descriptor(self.next, address, size, INTERRUPT | (LAST if last else 0))
        self.open = not last
        self.next = self.after(self.next)
        self.write(regs.ADDR_TAIL, self.next)

    def _release(self) -> bool:
        """Takes back the buffers the hardware is done with. True if there is a free one."""
        head = self.head
        while self.released != head:
            self.buffers.sync_for_cpu(self.released * self.buffer_bytes, self.buffer_bytes)
            self.released = self.after(self.released)
        return self.after(self.next) != self.released

    def flush(self, timeout: Optional[float] = 1.0) -> None:
        """Waits until all packets have left for their blocks. After this stop() cuts nothing short.

        RuntimeError if the last one has no end yet, because the channel is busy until then. DmaError if the channel has stopped, so that
        nobody knows whether they have left.
        """
        self._check_ready()
        if self.open:
            raise RuntimeError("the last packet has no end yet, so the channel stays busy")
        end = None if timeout is None else self.hardware.now() + timeout
        self.wait_for(lambda: self.head == self.next, timeout)
        while self.status & regs.STATUS_BUSY:  # until the DMA has passed on what it has read. That makes no interrupt.
            if end is not None and self.hardware.now() > end:
                raise TimeoutError("the packets have not left in time")
            self.hardware.wait_interrupt(1e-6)  # so that other threads can work
        self.check_running()  # one that has stopped is not busy either

    @property
    def dropped(self) -> int:
        """Packets the router has dropped, modulo 65536. Sgdma.reset() does not clear the count, only the reset of the hardware does."""
        return self.read(regs.ADDR_DROP_COUNT)

    @property
    def drop_reason(self) -> DropReason:
        """Why it dropped the last one"""
        return DropReason(self.read(regs.ADDR_DROP_REASON))


class ToSoftware(Channel):
    """Receives packets"""

    def __init__(self, *args, max_wait: float, clock_hz: float, **kwargs):
        super().__init__(*args, **kwargs)
        self.max_wait_clocks = math.ceil(max_wait * clock_hz)
        if not 0 <= self.max_wait_clocks < 1 << 32:
            raise ValueError(f"max_wait is 0 to {(1 << 32) / clock_hz:.0f} seconds")
        self.parts = []  # of a packet that has not arrived completely

    def start(self, buffers: bool = True) -> None:
        """Gives all buffers to the hardware

        Without buffers it has none, and packets wait. That is only for the C code, which gives it memory with dsp_offer().
        """
        self._check_stopped()
        if not buffers:
            self.ring.sync_for_device(0, self.descriptors * DESCRIPTOR_BYTES)
            self.write(regs.ADDR_MAX_WAIT, 0)
            self._start(tail=0)
            return
        for index in range(self.descriptors):
            self._empty_buffer(index)
        self.parts = []
        self.ring.sync_for_device(0, self.descriptors * DESCRIPTOR_BYTES)
        self.buffers.sync_for_device(0, self.descriptors * self.buffer_bytes)
        self.write(regs.ADDR_MAX_WAIT, self.max_wait_clocks)
        self._start(tail=self.descriptors - 1)  # equal to head would mean no buffer at all

    def stop(self, discard: bool = False, timeout: float = 1.0) -> None:
        """Stops at once. With discard, packets that come later are thrown away. Without, they wait.

        What has arrived is lost if nobody has fetched it before.
        """
        super().stop(regs.CONTROL_DISCARD if discard else 0, timeout)

    def receive(self, timeout: Optional[float] = 1.0) -> ReceivedPacket:
        """The next packet. TimeoutError if it does not start or go on within this time, in seconds.

        Nothing is lost by a timeout: the next call goes on where this one stopped. If the packet never comes, the router may have
        dropped it: see dropped and drop_reason of the channel that has sent it. After a KeyboardInterrupt the next call goes on too, or it
        raises a RuntimeError if a buffer was just being given back. Then the channel must be stopped and started again.
        """
        while True:
            if self.parts and not self.parts[0].start:
                raise RuntimeError("receive_part() has taken the start of this packet, so it must take the rest too")
            if self.parts and self.parts[-1].end:
                packet = ReceivedPacket(b"".join(part.data for part in self.parts), self.parts[-1].saturated, self.parts[-1].error)
                self.parts = []  # not before the packet is there: Ctrl+C can come while a large one is joined
                return packet
            self._receive_buffer(timeout)

    def receive_part(self, timeout: Optional[float] = 1.0) -> ReceivedPart:
        """The next buffer: for packets that are too long to wait for their end, or too large for memory

        It holds less than buffer_bytes at the end of a packet, and when max_wait has passed. What receive() got
        before its timeout comes first.
        """
        if not self.parts:
            self._receive_buffer(timeout)
        return self.parts.pop(0)

    def _receive_buffer(self, timeout: Optional[float]) -> None:
        """Puts the content of the next buffer behind parts, and gives the buffer back"""
        self._check_finished()
        status = self.wait_for(self._done, timeout)
        offset = self.next * self.buffer_bytes
        self.buffers.sync_for_cpu(offset, self.buffer_bytes)
        data = self.buffers.read(offset, status & 0xFFFFFFFF)
        part = ReceivedPart(data, *(bool(status & flag) for flag in (START, END, SATURATED, ERROR)))
        self.buffers.sync_for_device(offset, self.buffer_bytes)
        self.unfinished = True
        self._empty_buffer(self.next)
        # The buffer before it is given back: this one stays, so that tail never catches up with head
        self.write(regs.ADDR_TAIL, self.next)
        self.next = self.after(self.next)
        self.parts.append(part)
        self.unfinished = False

    def _empty_buffer(self, index: int) -> None:
        self._write_descriptor(index, self.buffers.address + index * self.buffer_bytes, self.buffer_bytes, INTERRUPT)

    def _done(self) -> int:
        """The status of the next descriptor if the hardware is done with it, else 0"""
        status = int.from_bytes(self.ring.read(self.next * DESCRIPTOR_BYTES + STATUS_OFFSET, 8), "little")
        return status if status & DONE else 0


class Sgdma:
    def __init__(self, hardware: Hardware, clock_hz: float = CLOCK_HZ):
        """clock_hz: of the clock i_clk of the DMA, which counts max_wait"""
        self.hardware = hardware
        self.clock_hz = clock_hz
        found = hardware.read_register(global_regs.ADDR_ID), hardware.read_register(global_regs.ADDR_VERSION)
        if found != (DMA_ID, DMA_VERSION):
            raise DmaError(f"no DMA of version {DMA_VERSION} here: id {found[0]:#x}, version {found[1]}")
        channels = hardware.read_register(global_regs.ADDR_CHANNELS)
        self.num_from_software = channels & 0xFF
        self.num_to_software = channels >> 8 & 0xFF

    def reset(self, timeout: float = 1.0) -> None:
        """Ends all packets in the router and the blocks, also on a route that hangs

        All channels stop, also those whose packets do not hang. Then send(), flush() and receive() raise a DmaError, receive() after it
        has returned the packets that had arrived. After this call stop() and then start() each channel. Coefficients that were loaded stay.
        """
        self.hardware.write_register(global_regs.ADDR_RESET, global_regs.RESET_BLOCKS)
        end = self.hardware.now() + timeout
        while self.hardware.read_register(global_regs.ADDR_RESET) & global_regs.RESET_BLOCKS:
            if self.hardware.now() > end:
                raise TimeoutError("the reset does not end: is the memory port working, and the clock of the blocks?")

    def stop_all(self, timeout: float = 1.0) -> None:
        """Stops all channels, also with packets that hang, and ends all packets

        For a program that starts, and does not know what the one before it has left, and for one that ends: after this
        call the hardware uses no memory. Then start() can follow without stop().

        A channel that another thread starts at this time, or later, runs all the same. So a program with threads sets a flag before this
        call, and each thread looks at it behind start(), and calls stop() if it is set.
        """
        windows = [first + channel * WINDOW_BYTES for first, count in ((FROM_SOFTWARE_WINDOW, self.num_from_software),
                                                                      (TO_SOFTWARE_WINDOW, self.num_to_software)) for channel in range(count)]
        for window in windows:
            self.hardware.write_register(window + regs.ADDR_IRQ_ENABLE, 0)
            self.hardware.write_register(window + regs.ADDR_CONTROL, 0)
        self.reset(timeout)
        end = self.hardware.now() + timeout
        for window in windows:
            while self.hardware.read_register(window + regs.ADDR_STATUS) & regs.STATUS_ACTIVE:
                if self.hardware.now() > end:
                    raise TimeoutError("a channel does not stop: is the memory port working, or has another thread started it?")

    def from_software(self, channel: int, descriptors: int = 16, buffer_bytes: int = 65536) -> FromSoftware:
        if not 0 <= channel < self.num_from_software:
            raise ValueError(f"there is no channel {channel} from software")
        return FromSoftware(self.hardware, FROM_SOFTWARE_WINDOW + channel * WINDOW_BYTES, descriptors, buffer_bytes,
                            device_writes=False)

    def to_software(self, channel: int, descriptors: int = 16, buffer_bytes: int = 65536,
                    max_wait: float = 1e-3) -> ToSoftware:
        """max_wait: seconds that data may wait for its buffer to fill up before receive_part() gets it. 0 is
        until the buffer is full, or the packet ends."""
        if not 0 <= channel < self.num_to_software:
            raise ValueError(f"there is no channel {channel} to software")
        return ToSoftware(self.hardware, TO_SOFTWARE_WINDOW + channel * WINDOW_BYTES, descriptors, buffer_bytes,
                          device_writes=True, max_wait=max_wait, clock_hz=self.clock_hz)
