# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Samples as they are in memory, see MemoryFormat in packet_1_0

    data = to_memory(samples, MemoryFormat.SC18)     # complex numbers, full scale is 1
    samples = from_memory(data, MemoryFormat.SC24)

pack and unpack do the same with whole numbers, I and Q. This module must work on the board as well as in a
simulation, so it does not import cocotb.
"""
import numpy as np

from dsp_coproc_python.packet_1_0 import MemoryFormat


def unpack(data: bytes, memory_format: MemoryFormat) -> tuple:
    """(I, Q) as int64, of the bits of the format. Bytes that only fill up the last 4 give no sample."""
    data = bytes(data)  # also from an array, whose length counts something else
    count = len(data) * 8 // memory_format.sample_bits
    if memory_format in (MemoryFormat.SC16, MemoryFormat.SC32):
        values = np.frombuffer(data, "<i2" if memory_format is MemoryFormat.SC16 else "<i4", count=2 * count).astype(np.int64)
    elif memory_format is MemoryFormat.SC24:
        octets = np.frombuffer(data, np.uint8, count=6 * count).reshape(-1, 3).astype(np.int64)
        values = octets[:, 0] | octets[:, 1] << 8 | octets[:, 2] << 16
    else:
        # Two samples are 9 bytes: four values in the first 8 of them, and the end of the last value in the ninth
        octets = np.frombuffer(data.ljust(-(-count // 2) * 9, b"\0"), np.uint8, count=-(-count // 2) * 9).reshape(-1, 9)
        first = octets[:, :8].copy().view("<u8")[:, 0]
        values = np.stack([first >> np.uint64(18 * k) for k in range(4)], axis=1).astype(np.int64)
        values[:, 3] = values[:, 3] & 0x3FF | octets[:, 8].astype(np.int64) << 10
        values = values.reshape(-1)[:2 * count]
    sign = 1 << (memory_format.sample_bits // 2 - 1)
    values = ((values & (2 * sign - 1)) ^ sign) - sign
    return values[0::2], values[1::2]


def pack(i, q, memory_format: MemoryFormat) -> bytes:
    """The bytes for whole numbers that fit into the format, filled up to a multiple of 4"""
    bits = memory_format.sample_bits // 2
    values = np.stack([np.asarray(i), np.asarray(q)], axis=1).reshape(-1)
    if len(values) and values.dtype.kind not in "iuO":
        raise TypeError("the samples must be whole numbers, see to_memory for others")
    values = values.astype(np.int64)
    if len(values) and not -(1 << (bits - 1)) <= values.min() <= values.max() < 1 << (bits - 1):
        raise ValueError(f"the samples do not fit into {bits} bits")
    if memory_format in (MemoryFormat.SC16, MemoryFormat.SC32):
        return values.astype("<i2" if memory_format is MemoryFormat.SC16 else "<i4").tobytes()
    if memory_format is MemoryFormat.SC24:
        data = values.astype("<i4").view(np.uint8).reshape(-1, 4)[:, :3].tobytes()
    else:
        fours = np.concatenate([values, np.zeros(len(values) % 4, np.int64)]).reshape(-1, 4).astype(np.uint64)
        fours &= np.uint64((1 << 18) - 1)
        octets = np.zeros((len(fours), 9), np.uint8)
        first = np.zeros(len(fours), "<u8")
        for k in range(4):
            first |= fours[:, k] << np.uint64(18 * k)
        octets[:, :8] = first.view(np.uint8).reshape(-1, 8)
        octets[:, 8] = (fours[:, 3] >> np.uint64(10)).astype(np.uint8)
        data = octets.tobytes()[:-(-len(values) * bits // 8)]
    return data + bytes(-len(data) % 4)


def to_memory(samples, memory_format: MemoryFormat) -> bytes:
    """From complex numbers, where 1 is full scale. What is larger is cut off."""
    samples = np.asarray(samples, dtype=complex)
    one = 1 << (memory_format.sample_bits // 2 - 1)
    return pack(*(np.clip(np.rint(part * one), -one, one - 1).astype(np.int64) for part in (samples.real, samples.imag)),
                memory_format)


def from_memory(data: bytes, memory_format: MemoryFormat) -> np.ndarray:
    """Complex numbers, where 1 is full scale"""
    i, q = unpack(data, memory_format)
    return (i + 1j * q) / (1 << (memory_format.sample_bits // 2 - 1))
