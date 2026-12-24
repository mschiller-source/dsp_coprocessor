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
"""
from dataclasses import dataclass
from enum import IntEnum
from typing import Optional, Protocol

from dsp_coproc_python.packet_1_0 import PacketHeader
from dsp_coproc_python.registers import axi_sgdma_channel_regs_1_0 as regs
from dsp_coproc_python.registers import axi_sgdma_global_regs_1_0 as global_regs

DMA_ID = 0x44535044
DMA_VERSION = 1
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
        """The hardware may use this part from now on"""

    def sync_for_cpu(self, offset: int, size: int) -> None:
        """The hardware is done with this part"""


class Hardware(Protocol):
    """What this driver needs from the platform"""

    def read_register(self, offset: int) -> int: ...

    def write_register(self, offset: int, value: int) -> None: ...

    def allocate(self, size: int, alignment: int, device_writes: bool) -> DmaBuffer: ...

    def wait_interrupt(self, seconds: float) -> bool:
        """Returns when the interrupt is active, or after this time. False if it is not active."""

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
        self.ring = hardware.allocate(descriptors * DESCRIPTOR_BYTES, 64, device_writes=device_writes)
        self.buffers = hardware.allocate(descriptors * buffer_bytes, 256, device_writes=device_writes)
        self.next = 0  # the next descriptor for software to use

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

    def _start(self, tail: int) -> None:
        if self.status & regs.STATUS_ACTIVE:
            raise DmaError("the channel is already running")
        self.write(regs.ADDR_RING_BASE, self.ring.address & 0xFFFFFFFF)
        self.write(regs.ADDR_RING_BASE + 4, self.ring.address >> 32)
        self.write(regs.ADDR_RING_SIZE, self.descriptors)
        self.write(regs.ADDR_TAIL, tail)
        self.write(regs.ADDR_IRQ_PENDING, regs.IRQ_PENDING_EVENTS)
        self.write(regs.ADDR_IRQ_ENABLE, EVENT_DONE | EVENT_ERROR | EVENT_DROP)
        self.write(regs.ADDR_CONTROL, regs.CONTROL_ENABLE)

    def stop(self, control: int = 0, timeout: float = 1.0) -> None:
        """Stops at once. A packet that has not left or arrived completely is cut short."""
        self.write(regs.ADDR_CONTROL, control)
        end = self.hardware.now() + timeout
        while self.status & regs.STATUS_ACTIVE:
            if self.hardware.now() > end:
                raise TimeoutError("the channel does not stop, is there a packet that cannot move on?")
        self.write(regs.ADDR_IRQ_ENABLE, 0)
        self.next = 0
        for buffer in (self.ring, self.buffers):
            size = self.descriptors * (DESCRIPTOR_BYTES if buffer is self.ring else self.buffer_bytes)
            buffer.sync_for_cpu(0, size)

    def wait_for(self, condition, timeout: Optional[float]):
        """The result of condition() as soon as it is true. Sleeps until an interrupt in between."""
        end = None if timeout is None else self.hardware.now() + timeout
        while True:
            # Clear the events first: one that comes after the check below wakes us up again
            self.write(regs.ADDR_IRQ_PENDING, EVENT_DONE | EVENT_DROP)
            if result := condition():
                return result
            if error := self.error:
                raise DmaError(f"the channel stopped at descriptor {self.head}: {error.name}")
            left = 1.0 if end is None else end - self.hardware.now()
            if left <= 0:
                raise TimeoutError
            self.hardware.wait_interrupt(left)

    def _write_descriptor(self, index: int, address: int, length: int, flags: int) -> None:
        words = (address, length | flags, 0, 0)
        self.ring.write(index * DESCRIPTOR_BYTES, b"".join(word.to_bytes(8, "little") for word in words))


class FromSoftware(Channel):
    """Sends packets"""

    def start(self) -> None:
        self._start(tail=0)
        self.ring.sync_for_device(0, self.descriptors * DESCRIPTOR_BYTES)
        self.released = 0  # the buffers before this one are for software again

    def send(self, *parts: bytes, timeout: Optional[float] = 1.0) -> None:
        """Sends one packet: a header and samples, in one or more parts

        Returns when all of it is in buffers, which can be before it has left. The packet can be larger
        than all buffers together. Each part starts in a new buffer, so all but the last must be a
        multiple of 16 bytes long; the last one a multiple of 4.
        """
        chunks = [part[at:at + self.buffer_bytes] for part in parts for at in range(0, len(part), self.buffer_bytes)]
        if not chunks or any(len(chunk) % 16 for chunk in chunks[:-1]) or len(chunks[-1]) % 4:
            raise ValueError("a part of the packet has a length the DMA cannot send")
        for number, chunk in enumerate(chunks):
            self.wait_for(self._release, timeout)
            offset = self.next * self.buffer_bytes
            self.buffers.write(offset, chunk)
            self.buffers.sync_for_device(offset, len(chunk))
            self._send_buffer(self.buffers.address + offset, len(chunk), number == len(chunks) - 1)

    def send_in_place(self, *parts, timeout: Optional[float] = 1.0) -> None:
        """Sends one packet that is in DMA memory already, without copying it

        Each part is (buffer from hardware.allocate, offset, size). Each starts at a multiple of 16 bytes,
        and all but the last are a multiple of 16 bytes long. Do not change them before flush() returns.
        """
        for number, (buffer, offset, size) in enumerate(parts):
            self.wait_for(self._release, timeout)
            buffer.sync_for_device(offset, size)
            self._send_buffer(buffer.address + offset, size, number == len(parts) - 1)

    def _send_buffer(self, address: int, size: int, last: bool) -> None:
        self._write_descriptor(self.next, address, size, INTERRUPT | (LAST if last else 0))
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
        """Waits until all packets have left for their blocks. After this stop() cuts nothing short."""
        end = None if timeout is None else self.hardware.now() + timeout
        while self.status & regs.STATUS_BUSY:
            if error := self.error:
                raise DmaError(f"the channel stopped at descriptor {self.head}: {error.name}")
            if end is not None and self.hardware.now() > end:
                raise TimeoutError

    @property
    def dropped(self) -> int:
        """Packets the router has dropped since reset, modulo 65536"""
        return self.read(regs.ADDR_DROP_COUNT)

    @property
    def drop_reason(self) -> DropReason:
        """Why it dropped the last one"""
        return DropReason(self.read(regs.ADDR_DROP_REASON))


class ToSoftware(Channel):
    """Receives packets"""

    def start(self) -> None:
        """Gives all buffers to the hardware"""
        for index in range(self.descriptors):
            self._empty_buffer(index)
        self.parts = []  # of a packet that has not arrived completely
        self.ring.sync_for_device(0, self.descriptors * DESCRIPTOR_BYTES)
        self.buffers.sync_for_device(0, self.descriptors * self.buffer_bytes)
        self._start(tail=self.descriptors - 1)  # equal to head would mean no buffer at all

    def stop(self, discard: bool = False, timeout: float = 1.0) -> None:
        """Stops at once. With discard, packets that come later are thrown away. Without, they wait."""
        super().stop(regs.CONTROL_DISCARD if discard else 0, timeout)

    def receive(self, timeout: Optional[float] = 1.0) -> ReceivedPacket:
        """The next packet. TimeoutError if it does not start or go on within this time, in seconds.

        Nothing is lost by a timeout: the next call goes on where this one stopped.
        """
        while True:
            part = self.receive_part(timeout)
            if part.start:
                self.parts = []  # the end of what came before was lost when the channel was stopped
            self.parts.append(part.data)
            if part.end:
                data, self.parts = b"".join(self.parts), []
                return ReceivedPacket(data, part.saturated, part.error)

    def receive_part(self, timeout: Optional[float] = 1.0) -> ReceivedPart:
        """The next buffer: for packets that are too long to wait for their end, or too large for memory"""
        status = self.wait_for(self._done, timeout)
        offset = self.next * self.buffer_bytes
        self.buffers.sync_for_cpu(offset, self.buffer_bytes)
        data = self.buffers.read(offset, status & 0xFFFFFFFF)
        self.buffers.sync_for_device(offset, self.buffer_bytes)
        self._empty_buffer(self.next)
        # The buffer before it is given back: this one stays, so that tail never catches up with head
        self.write(regs.ADDR_TAIL, self.next)
        self.next = self.after(self.next)
        return ReceivedPart(data, *(bool(status & flag) for flag in (START, END, SATURATED, ERROR)))

    def _empty_buffer(self, index: int) -> None:
        self._write_descriptor(index, self.buffers.address + index * self.buffer_bytes, self.buffer_bytes, INTERRUPT)

    def _done(self) -> int:
        """The status of the next descriptor if the hardware is done with it, else 0"""
        status = int.from_bytes(self.ring.read(self.next * DESCRIPTOR_BYTES + STATUS_OFFSET, 8), "little")
        return status if status & DONE else 0


class Sgdma:
    def __init__(self, hardware: Hardware):
        self.hardware = hardware
        found = hardware.read_register(global_regs.ADDR_ID), hardware.read_register(global_regs.ADDR_VERSION)
        if found != (DMA_ID, DMA_VERSION):
            raise DmaError(f"no DMA of version {DMA_VERSION} here: id {found[0]:#x}, version {found[1]}")
        channels = hardware.read_register(global_regs.ADDR_CHANNELS)
        self.num_from_software = channels & 0xFF
        self.num_to_software = channels >> 8 & 0xFF

    def from_software(self, channel: int, descriptors: int = 16, buffer_bytes: int = 65536) -> FromSoftware:
        if not 0 <= channel < self.num_from_software:
            raise ValueError(f"there is no channel {channel} from software")
        return FromSoftware(self.hardware, FROM_SOFTWARE_WINDOW + channel * WINDOW_BYTES, descriptors, buffer_bytes,
                            device_writes=False)

    def to_software(self, channel: int, descriptors: int = 16, buffer_bytes: int = 65536) -> ToSoftware:
        if not 0 <= channel < self.num_to_software:
            raise ValueError(f"there is no channel {channel} to software")
        return ToSoftware(self.hardware, TO_SOFTWARE_WINDOW + channel * WINDOW_BYTES, descriptors, buffer_bytes,
                          device_writes=True)
