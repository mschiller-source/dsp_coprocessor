# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Reads what the CFAR detector sends: 16 bytes for each detection, and at the end 16 bytes with their number

    found = Detections.from_packet(channel.receive())
    if found.error: ...  # a block in front of the detector refused the packet, so it did not see the signal
    for sample, level in zip(found.samples, found.magnitude): ...

Long packets, without waiting for their end:

    reader = DetectionReader()
    while True:
        found = reader.add(channel.receive_part(timeout=None))  # there can be no detection for hours
        if found is not None: ...  # the header is complete

This module must work on the board as well as in a simulation, so it does not import cocotb.
"""
from dataclasses import dataclass
from typing import Optional

import numpy as np

from dsp_coproc_python.blocks_1_0 import CFAR, CFAR_FULL_SCALE_DB, CFAR_SHIFT_DB
from dsp_coproc_python.packet_1_0 import PacketHeader, fixed_to_hz, get_bits
from dsp_coproc_python.sgdma_1_0 import ReceivedPacket, ReceivedPart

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
    num_samples: Optional[int]  # how many the detector has seen. Less than expected if the packet was cut short.
    saturated: bool        # in one of the blocks
    error: bool            # a block in front found an error, such as wrong settings, or the packet was cut short

    @classmethod
    def from_packet(cls, packet: ReceivedPacket, block_id: int = CFAR) -> "Detections":
        """From a packet as the DMA channel received it. ValueError if the detector refused its settings."""
        return DetectionReader(block_id).add(ReceivedPart(packet.data, True, True, packet.saturated, packet.error))

    def __len__(self) -> int:
        return len(self.samples)

    def seconds(self, *before) -> np.ndarray:
        """Time of each detection after the time in the header, which is that of the first captured sample

        before: what the samples went through on the route of this packet before the detector, such as a Correlator.
        Its method input_time is used. sample_rate in the header must be the rate at the input of the route. What
        happened in an earlier packet, for example in a DownConverter, is not in this time.
        """
        numbers = self.samples
        for stage in reversed(before):
            numbers = stage.input_time(numbers)
        return numbers / fixed_to_hz(self.header.sample_rate)


class DetectionReader:
    """Reads the detections of long packets as they come, without waiting for the end of the packet"""

    def __init__(self, block_id: int = CFAR):
        self.block_id = block_id
        self.data = b""     # what cannot be read yet: the start of a header, or half of a detection
        self.header = None  # of the packet that is on its way
        self.count = 0      # of its detections up to now

    def add(self, part: ReceivedPart) -> Optional[Detections]:
        """The detections that are complete with this part of a packet, or None if the header is not

        There can be none in it. num_samples is None until the end of the packet, and the flags count only there.
        """
        if part.start:
            self.data, self.header, self.count = b"", None, 0
        elif self.header is None and not self.data:
            raise ValueError("the start of this packet is missing")
        self.data += part.data
        if self.header is None:
            length = PacketHeader.length_of(self.data)
            if length is None or len(self.data) < length:
                if part.end:
                    raise ValueError("the packet ends inside its header")
                return None
            self.header = PacketHeader.from_bytes(self.data)
            self.data = self.data[length:]
        hops = [hop for hop in self.header.hops if hop.block_id == self.block_id]
        if not hops or not hops[0].settings:
            raise ValueError(f"block {self.block_id} is not on the route of this packet")
        shift = get_bits(hops[0].settings[0], 0, 8, signed=True)

        records = np.frombuffer(self.data, RECORD, count=len(self.data) // RECORD.itemsize)
        rest = self.data[records.nbytes:]
        self.data = rest
        kinds = records["sample"] >> np.uint64(KIND_SHIFT)
        numbers = (records["sample"] & np.uint64((1 << SAMPLE_BITS) - 1)).astype(np.int64)
        found = records[:-1] if part.end else records
        self.count += len(found)
        num_samples = None
        valid = (kinds[:len(found)] == KIND_DETECTION).all()
        if part.end:
            valid = valid and not rest and len(records) and kinds[-1] == KIND_TRAILER and numbers[-1] == self.count
            if valid:
                num_samples = int.from_bytes(records[-1:].tobytes()[8:], "little") & ((1 << SAMPLE_BITS) - 1)
        if not valid:
            raise ValueError("the detections have no valid end: the settings were wrong, or the packet is incomplete")
        offset = shift * CFAR_SHIFT_DB - CFAR_FULL_SCALE_DB
        return Detections(self.header, numbers[:len(found)], found["magnitude"] / 256 + offset,
                          found["noise"] / 256 + offset, found["phase"] * (360 / (1 << 32)), num_samples,
                          part.saturated, part.error)
