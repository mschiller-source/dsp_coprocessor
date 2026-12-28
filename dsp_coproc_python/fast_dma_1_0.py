# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Lets C code use the channels of sgdma_1_0, with software/dsp_dma

    access = Access(dma.hardware)
    config = Config(access.hardware, access.channel(from_software), ...)    structures for a function in C
    result = library.function(config)
    access.check()

The channels have to be started just before, and stopped with stop() when the C code is done with them.

On the board the C code goes to the registers and to the memory by itself. In a simulation, and with any other hardware, it calls the
functions in Python for all of it. An error in one of these cannot pass through the C code. So from then on no time is left for any wait, and
check() raises that error when the C code has returned.
"""
import ctypes
import math

from dsp_coproc_python.kr260_1_0 import FROM_DEVICE, Kr260Buffer, Registers
from dsp_coproc_python.sgdma_1_0 import Channel, DmaBuffer, Hardware

_CONTEXT, _U32, _U64 = ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint64
_READ_REGISTER = ctypes.CFUNCTYPE(_U32, _CONTEXT, _U32)
_WRITE_REGISTER = ctypes.CFUNCTYPE(None, _CONTEXT, _U32, _U32)
_WAIT = ctypes.CFUNCTYPE(None, _CONTEXT, ctypes.c_double)
_NOW = ctypes.CFUNCTYPE(ctypes.c_double, _CONTEXT)
_COPY = ctypes.CFUNCTYPE(None, _CONTEXT, _U64, ctypes.c_void_p, _U64)
_SYNC = ctypes.CFUNCTYPE(None, _CONTEXT, _U64, _U64)


class HardwareStruct(ctypes.Structure):
    """dsp_hardware"""
    _fields_ = [("context", _CONTEXT), ("read_register", _READ_REGISTER), ("write_register", _WRITE_REGISTER), ("wait_interrupt", _WAIT),
                ("now", _NOW)]


class MemoryStruct(ctypes.Structure):
    """dsp_memory"""
    _fields_ = [("context", _CONTEXT), ("address", _U64), ("write", _COPY), ("read", _COPY), ("sync_for_device", _SYNC), ("sync_for_cpu", _SYNC)]


class ChannelStruct(ctypes.Structure):
    """dsp_channel"""
    _fields_ = [("window", _U32), ("descriptors", _U32), ("buffer_bytes", _U32), ("ring", MemoryStruct), ("buffers", MemoryStruct),
                ("next", _U32), ("released", _U32), ("filled", _U32)]


class _Board(ctypes.Structure):
    _fields_ = [("registers", _CONTEXT), ("device", ctypes.c_char_p)]


class _BoardMemory(ctypes.Structure):
    _fields_ = [("data", _CONTEXT), ("start", _U64), ("file", ctypes.c_int), ("device_writes", ctypes.c_int), ("is_ring", ctypes.c_int)]


def _address(memory) -> int:
    """Where a mmap is. It may be closed at any time after this, as nothing keeps it in use here"""
    return ctypes.addressof(ctypes.c_char.from_buffer(memory))


class Access:
    """library: a ctypes.CDLL with dsp_dma_1_0.c in it"""

    def __init__(self, hardware: Hardware, library: ctypes.CDLL):
        self.python, self.library = hardware, library
        self.kept = []       # what the structures point to. C code copies these, and then Python would not know that it is in use
        self.problem = None  # the first exception in one of the functions in Python
        if isinstance(hardware, Registers):
            library.dsp_board_hardware.restype, library.dsp_board_hardware.argtypes = HardwareStruct, (ctypes.POINTER(_Board),)
            library.dsp_board_buffer.restype, library.dsp_board_buffer.argtypes = MemoryStruct, (ctypes.POINTER(_BoardMemory), _U64)
            board = self._keep(_Board(_address(hardware.register_map), str(hardware.device).encode()))
            self.hardware = library.dsp_board_hardware(board)
        else:
            self.hardware = self._keep(HardwareStruct(None, _READ_REGISTER(self._safe(lambda _, offset: hardware.read_register(offset), 0)),
                                           _WRITE_REGISTER(self._safe(lambda _, offset, value: hardware.write_register(offset, value))),
                                           _WAIT(self._safe(lambda _, seconds: hardware.wait_interrupt(seconds))),
                                           _NOW(self._safe(lambda _: hardware.now(), math.inf))))

    def channel(self, channel: Channel) -> ChannelStruct:
        return ChannelStruct(channel.window, channel.descriptors, channel.buffer_bytes, self.memory(channel.ring, True), self.memory(channel.buffers))

    def memory(self, buffer: DmaBuffer, is_ring: bool = False) -> MemoryStruct:
        if isinstance(buffer, Kr260Buffer):
            region = buffer.region
            memory = self._keep(_BoardMemory(_address(region.memory), buffer.start, region.file, buffer.direction == FROM_DEVICE, is_ring))
            return self.library.dsp_board_buffer(memory, buffer.address)

        def read(_, offset, data, size):
            ctypes.memmove(data, buffer.read(offset, size), size)

        def write(_, offset, data, size):
            buffer.write(offset, ctypes.string_at(data, size))

        return self._keep(MemoryStruct(None, buffer.address, _COPY(self._safe(write)), _COPY(self._safe(read)),
                                       _SYNC(self._safe(lambda _, offset, size: buffer.sync_for_device(offset, size))),
                                       _SYNC(self._safe(lambda _, offset, size: buffer.sync_for_cpu(offset, size)))))

    def check(self) -> None:
        if self.problem is not None:
            problem, self.problem = self.problem, None
            raise problem

    def _keep(self, structure: ctypes.Structure) -> ctypes.Structure:
        self.kept.append(structure)
        return structure

    def _safe(self, function, otherwise=None):
        """otherwise: the result from the first error on"""
        def call(*arguments):
            if self.problem is not None:
                return otherwise
            try:
                return function(*arguments)
            except BaseException as problem:  # also KeyboardInterrupt, and what ends a simulation
                self.problem = problem
                return otherwise
        return call
