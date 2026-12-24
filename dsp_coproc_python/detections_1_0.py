# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Reads what the CFAR detector sends: 16 bytes for each detection, and at the end 16 bytes with their number

    received = channel.receive()
    found = Detections.from_packet(received.data)
    for sample, level in zip(found.samples, found.magnitude): ...

This module must work on the board as well as in a simulation, so it does not import cocotb.
"""
from dataclasses import dataclass

import numpy as np

from dsp_coproc_python.blocks_1_0 import CFAR, CFAR_FULL_SCALE_DB, CFAR_SHIFT_DB
from dsp_coproc_python.packet_1_0 import WORD_BYTES, PacketHeader, fixed_to_hz, get_bits

# In memory. The upper 16 bits of the first field are the kind of the record.
RECORD = np.dtype([("sample", "<u8"), ("magnitude", "<u2"), ("noise", "<u2"), ("phase", "<i4")])
KIND_DETECTION = 1
KIND_TRAILER = 2
SAMPLE_BITS = 48
KIND_SHIFT = 56


@dataclass
class Detections:
    header: PacketHeader
    samples: np.ndarray    # position in the packet at the input of the detector, 0 is the first sample
    magnitude: np.ndarray  # dB, 0 is the amplitude of a full scale sine at the input of the detector
    noise: np.ndarray      # mean of the averaging cells around it, the same units
    phase: np.ndarray      # degrees, -180 to 180
    num_samples: int       # how many the detector has seen. Less than expected if the packet was cut short.

    @classmethod
    def from_packet(cls, data: bytes, block_id: int = CFAR) -> "Detections":
        """From a packet as the DMA channel received it"""
        header = PacketHeader.from_bytes(data)
        hops = [hop for hop in header.hops if hop.block_id == block_id]
        if not hops or not hops[0].settings:
            raise ValueError(f"block {block_id} is not on the route of this packet")
        shift = get_bits(hops[0].settings[0], 0, 8, signed=True)
        body = data[len(header.to_words()) * WORD_BYTES:]
        records = np.frombuffer(body, RECORD, count=len(body) // RECORD.itemsize)
        kinds = records["sample"] >> np.uint64(KIND_SHIFT)
        numbers = (records["sample"] & np.uint64((1 << SAMPLE_BITS) - 1)).astype(np.int64)
        if (len(body) % RECORD.itemsize or not len(records) or kinds[-1] != KIND_TRAILER
                or (kinds[:-1] != KIND_DETECTION).any() or numbers[-1] != len(records) - 1):
            raise ValueError("the detections have no valid end: the settings were wrong, or the packet is incomplete")
        found = records[:-1]
        offset = shift * CFAR_SHIFT_DB - CFAR_FULL_SCALE_DB
        return cls(header, numbers[:-1], found["magnitude"] / 256 + offset, found["noise"] / 256 + offset,
                   found["phase"] * (360 / (1 << 32)),
                   int.from_bytes(body[-8:], "little") & ((1 << SAMPLE_BITS) - 1))

    def __len__(self) -> int:
        return len(self.samples)

    def seconds(self, *before) -> np.ndarray:
        """Time of each detection after the time in the header, which is that of the first captured sample

        before: what the samples went through before the detector, in this order, such as a DownConverter and
        a Correlator. Their method input_time is used.
        """
        numbers = self.samples
        for stage in reversed(before):
            numbers = stage.input_time(numbers)
        return numbers / fixed_to_hz(self.header.sample_rate)
