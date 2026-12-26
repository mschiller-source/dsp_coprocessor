# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Which bitstream is in the FPGA: what vivado/fpga_version.tcl has written, from the block axil_fpga_version or from its file"""
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from dsp_coproc_python.registers import axil_fpga_version_regs_1_0 as regs

WINDOW = 0xF000  # of the registers of the coprocessor: the last one, so it stays there when blocks are added


@dataclass(frozen=True)
class FpgaVersion:
    date: int  # these five are registers
    time: int
    release_numbers: int
    options: int
    commit_digits: int
    text: str  # all about it, in lines. The first one is what "git describe" says

    @classmethod
    def read(cls, hardware) -> "FpgaVersion":
        return cls._decode(lambda address: hardware.read_register(WINDOW + address))

    @classmethod
    def from_file(cls, path) -> "FpgaVersion":
        words = [int(line, 16) for line in Path(path).read_text().split()]
        if len(words) != regs.SIZE // 4:
            raise ValueError(f"{path} has {len(words)} words and not {regs.SIZE // 4}")
        return cls._decode(lambda address: words[address // 4])

    @classmethod
    def _decode(cls, read) -> "FpgaVersion":
        registers = [read(address) for address in (regs.ADDR_DATE, regs.ADDR_TIME, regs.ADDR_RELEASE, regs.ADDR_OPTIONS, regs.ADDR_COMMIT)]
        if registers[0] == 0xFFFFFFFF:  # so reads a window that belongs to no block: a bitstream from before there was this one
            return cls(0, 0, 0, 0, 0, "")
        text = b""
        for address in range(regs.ADDR_TEXT, regs.SIZE, 4):
            text += read(address).to_bytes(4, "little")
            if 0 in text[-4:]:
                break
        return cls(*registers, text.split(b"\0")[0].decode("ascii", errors="replace").rstrip("\n"))

    @property
    def known(self) -> bool:
        """False if vivado/fpga_version.tcl did not run, or if the bitstream has no block axil_fpga_version"""
        return self.date != 0

    @property
    def made(self) -> datetime:
        """When, in UTC. Only if it is known."""
        def field(register, mask, offset):
            return (register & mask) >> offset
        return datetime(field(self.date, regs.DATE_YEAR, regs.DATE_YEAR_OFFSET), field(self.date, regs.DATE_MONTH, regs.DATE_MONTH_OFFSET),
                        field(self.date, regs.DATE_DAY, regs.DATE_DAY_OFFSET), field(self.time, regs.TIME_HOUR, regs.TIME_HOUR_OFFSET),
                        field(self.time, regs.TIME_MINUTE, regs.TIME_MINUTE_OFFSET),
                        field(self.time, regs.TIME_SECOND, regs.TIME_SECOND_OFFSET), tzinfo=timezone.utc)

    @property
    def commit(self) -> str:
        """The first 8 digits, or "" if nobody knows them"""
        return f"{self.commit_digits:08x}" if self.commit_digits else ""

    @property
    def changed(self) -> bool:
        """Whether some files were not as in the commit"""
        return bool(self.time & regs.TIME_CHANGED)

    @property
    def release(self) -> tuple:
        """The numbers of the last tag with a name such as v1.2.3, or (0, 0, 0)"""
        return (self.release_numbers >> 16) & 0xFF, (self.release_numbers >> 8) & 0xFF, self.release_numbers & 0xFF

    def __str__(self) -> str:
        if not self.known:
            return "a bitstream that does not say what it is"
        return f"{self.text.splitlines()[0]}, made {self.made:%Y-%m-%d %H:%M} UTC"
