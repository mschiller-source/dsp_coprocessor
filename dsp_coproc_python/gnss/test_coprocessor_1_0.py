# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The packets of the loops in C, with a stand-in for the FPGA that has the registers, the descriptors, and the model of the tracking block

The tests of the complete design do the same with the VHDL.
"""
import mmap
import random
import threading
import time
import unittest
from pathlib import Path

import numpy as np

from dsp_coproc_python.gnss import test_gnss_1_0
from dsp_coproc_python.gnss.coprocessor_1_0 import NOBODY, Coprocessor, FastCoprocessor
from dsp_coproc_python.gnss.loops_1_0 import FastFollower
from dsp_coproc_python.gnss.packets_1_0 import Model, follow_all
from dsp_coproc_python.gnss.search_1_0 import Found
from dsp_coproc_python.gnss.signals_1_0 import GPS_L1CA
from dsp_coproc_python.blocks_1_0 import TRACKER_WINDOW
from dsp_coproc_python.kr260_1_0 import REGISTER_BYTES, Kr260Buffer, Registers
from dsp_coproc_python.packet_1_0 import PacketHeader
from dsp_coproc_python.registers import axi_sgdma_channel_regs_1_0 as regs
from dsp_coproc_python.registers import axi_sgdma_global_regs_1_0 as global_regs
from dsp_coproc_python.registers import pkt_tracker_regs_1_0 as tracker_regs
from dsp_coproc_python.sgdma_1_0 import (DESCRIPTOR_BYTES, DMA_ID, DMA_VERSION, DONE, END, ERROR, FROM_SOFTWARE_WINDOW, LAST, START, STATUS_OFFSET,
                                         TO_SOFTWARE_WINDOW, DmaError, Sgdma)
from dsp_coproc_python.tracker_1_0 import CHANNELS, CORRELATORS, Tracker, tracker_hop

MEMORY_BYTES, ADDRESS = 1 << 24, 0x4000_0000
NEVER = 1 << 32
INPUT, OUTPUT = FROM_SOFTWARE_WINDOW, TO_SOFTWARE_WINDOW


class Region:
    """In the place of the memory of u-dma-buf"""

    def __init__(self):
        self.memory, self.address, self.file, self.used = mmap.mmap(-1, MEMORY_BYTES), ADDRESS, -1, 0

    def allocate(self, size, alignment):
        start = -(-self.used // alignment) * alignment
        self.used = start + size
        assert self.used <= MEMORY_BYTES
        return start

    def sync(self, *_):
        pass


class Fpga(Registers):
    """The hardware. C code goes to its registers and memory directly, as on the board. A thread does the work of the FPGA"""

    def __init__(self, seed=1):
        self.register_map = mmap.mmap(-1, REGISTER_BYTES)
        self.registers = memoryview(self.register_map).cast("I")
        self.device = Path("/dev/zero")  # it always has an interrupt
        self.region, self.rng = Region(), random.Random(seed)
        self.code, self.packets, self.parts, self.answers, self.position = np.zeros(1 << 14, np.uint64), 0, [], [], 0
        self.refuse = self.lose = self.stop = self.garbage = self.silent = NEVER  # the packet with which something goes wrong
        self.fraction = 0.0  # of the buffers that come back before they are full
        self.registers[global_regs.ADDR_ID // 4], self.registers[global_regs.ADDR_VERSION // 4] = DMA_ID, DMA_VERSION
        self.registers[global_regs.ADDR_CHANNELS // 4] = 0x101
        self.registers[(TRACKER_WINDOW + tracker_regs.ADDR_INFO) // 4] = (
            CHANNELS << tracker_regs.INFO_CHANNELS_OFFSET | 14 << tracker_regs.INFO_WORDS_LOG2_OFFSET | CORRELATORS << tracker_regs.INFO_CORRELATORS_OFFSET)

    def allocate(self, size, alignment, device_writes, shared=False):
        return Kr260Buffer(self.region, size, alignment, device_writes)

    def write_register(self, offset, value):
        """Those that only Python writes"""
        if offset == TRACKER_WINDOW + tracker_regs.ADDR_ADDRESS:
            self.position = value
        elif offset == TRACKER_WINDOW + tracker_regs.ADDR_DATA_HIGH:
            self.code[self.position] = value << 32 | self.registers[(TRACKER_WINDOW + tracker_regs.ADDR_DATA_LOW) // 4]
            self.position += 1
        elif offset in (INPUT + regs.ADDR_CONTROL, OUTPUT + regs.ADDR_CONTROL):
            window = offset - regs.ADDR_CONTROL
            self.set(window, regs.ADDR_HEAD, 0)
            self.set(window, regs.ADDR_STATUS, value & regs.CONTROL_ENABLE and regs.STATUS_ACTIVE)
            if window == INPUT and self.parts:  # it ends the packet. All that is in the block stays there: the worst that can happen
                self.answers.append((self.parts[0], START | ERROR))
                self.parts = []
        self.registers[offset // 4] = value

    # ------------------------------------------------------------ what the FPGA does ------------------------------------------------------------

    def get(self, window, register):
        return self.registers[(window + register) // 4]

    def set(self, window, register, value):
        self.registers[(window + register) // 4] = value

    def words(self, address, count):
        return np.frombuffer(self.region.memory, np.uint64, count, address - ADDRESS)

    def descriptor(self, window):
        """Of the next one that belongs to the hardware, or None"""
        head = self.get(window, regs.ADDR_HEAD)
        if not self.get(window, regs.ADDR_CONTROL) & regs.CONTROL_ENABLE or head == self.get(window, regs.ADDR_TAIL):
            return None
        base = self.get(window, regs.ADDR_RING_BASE) | self.get(window, regs.ADDR_RING_BASE + 4) << 32
        return self.words(base + head * DESCRIPTOR_BYTES, DESCRIPTOR_BYTES // 8)

    def finish(self, window):
        self.set(window, regs.ADDR_HEAD, (self.get(window, regs.ADDR_HEAD) + 1) % self.get(window, regs.ADDR_RING_SIZE))

    def work(self):
        """One step, if there is something to do. The FPGA takes a packet only if there is room for some more answers, as the FIFOs have"""
        if self.answers and (descriptor := self.descriptor(OUTPUT)) is not None:
            data, flags = self.answers[0]
            size = min(len(data), int(descriptor[1]) & 0xFFFFFFFF)
            if self.rng.random() < self.fraction:
                size = min(size, 16 * self.rng.randint(1, 40))
            start = int(descriptor[0]) - ADDRESS
            self.region.memory[start:start + size] = data[:size]
            rest = data[size:]
            descriptor[STATUS_OFFSET // 8] = size | DONE | (flags & START) | (0 if rest else END | flags & ERROR)
            self.finish(OUTPUT)
            self.answers[:1] = [(rest, flags & ~START)] if rest else []
        elif len(self.answers) < 2 and (descriptor := self.descriptor(INPUT)) is not None:
            start = int(descriptor[0]) - ADDRESS
            self.parts.append(self.region.memory[start:start + (int(descriptor[1]) & 0xFFFFFFFF)])
            last = int(descriptor[1]) & LAST
            self.finish(INPUT)
            if last:
                self.take_packet(b"".join(self.parts[1:]))

    def take_packet(self, samples):
        parts, self.parts = (self.parts[0], samples), []
        header, number = PacketHeader.from_bytes(parts[0]), self.packets
        self.packets += 1
        if number == self.stop:
            self.set(INPUT, regs.ADDR_STATUS, 1 << regs.STATUS_ERROR_OFFSET)
        elif number == self.refuse:
            self.answers.append((parts[0], START | ERROR))
        elif number == self.garbage:
            self.answers.append((parts[0] + bytes(70), START))
        elif number != self.lose and number < self.silent:  # silent from then on
            self.answers.append((parts[0] + Model(self.code).run(parts[1], header.hops[0]), START))


class Simulated(Fpga):
    """The same, but C code calls the functions in Python. The FPGA works while software looks at a register, or waits"""

    def __new__(cls, *_, **__):
        return object.__new__(cls)

    def read_register(self, offset):
        if self.rng.random() < 0.3:
            self.work()
        return super().read_register(offset)

    def wait_interrupt(self, seconds):
        for _ in range(self.rng.randint(1, 4)):
            self.work()
        return True


class Functions:
    """A hardware that is not one of the board"""

    def __init__(self, seed=1):
        self.fpga = Simulated(seed)
        for name in ("read_register", "write_register", "wait_interrupt", "now"):
            setattr(self, name, getattr(self.fpga, name))

    def allocate(self, *arguments, **settings):
        buffer = self.fpga.allocate(*arguments, **settings)

        class Buffer:
            address = buffer.address
            write, read = staticmethod(buffer.write), staticmethod(buffer.read)
            sync_for_device, sync_for_cpu = staticmethod(buffer.sync_for_device), staticmethod(buffer.sync_for_cpu)
        return Buffer()


class Packets(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        """Six satellites, so two packets for each piece. Only one of them is there, the others give the sums of noise"""
        cls.samples, _ = test_gnss_1_0.Signals.make(GPS_L1CA, 7, 0.12, 1500.0, 700.3, cn0=45)
        cls.jobs = [(GPS_L1CA, prn, Found(99.0, 700.4 + 11 * (prn - 7), 1502.0 + 300 * (prn - 7))) for prn in range(7, 13)]
        cls.expected = follow_all(cls.samples, cls.jobs, loops=FastFollower)

    def follow(self, hardware, kind=FastCoprocessor, **settings):
        with kind(Sgdma(hardware), **settings) as coprocessor:
            return follow_all(self.samples, self.jobs, block=coprocessor.load, loops=FastFollower)

    def check(self, tracks):
        for track, expected in zip(tracks, self.expected, strict=True):
            self.assertGreater(len(track.first), 110)
            for name in ("first", "code_phase", "doppler", "turns", "sums"):
                np.testing.assert_array_equal(getattr(track, name), getattr(expected, name), err_msg=f"PRN {track.prn}: {name}")

    def test_in_python(self):
        """One packet at a time"""
        self.check(self.follow(Functions(), Coprocessor))

    def test_through_functions(self):
        """As in a simulation. Answers come late, and in parts. With few descriptors the block has to wait for software"""
        for seed, descriptors, pieces, fraction in ((1, 32, 3, 0.0), (2, 4, 3, 0.7), (3, 3, 4, 1.0)):
            with self.subTest(seed=seed):
                hardware = Functions(seed)
                hardware.fpga.fraction = fraction
                self.check(self.follow(hardware, descriptors=descriptors, pieces=pieces, timeout=1000))

    def test_direct(self):
        """As on the board: another thread is the FPGA"""
        fpga, done = Fpga(), threading.Event()
        fpga.fraction = 0.3

        def run():
            while not done.is_set():
                fpga.work()
                time.sleep(0)

        thread = threading.Thread(target=run)
        thread.start()
        try:
            self.check(self.follow(fpga, descriptors=5, timeout=1000))
        finally:
            done.set()
            thread.join()

    def test_problems(self):
        for name, error, text in (("refuse", RuntimeError, "refused"), ("silent", TimeoutError, "in time"), ("stop", DmaError, "stopped"),
                                  ("garbage", RuntimeError, "not the answer"), ("lose", RuntimeError, "may be lost")):
            with self.subTest(name):
                hardware = Functions()
                setattr(hardware.fpga, name, 5)
                with self.assertRaisesRegex(error, text):
                    self.follow(hardware, timeout=0.5 if name == "silent" else 1000)  # the model can be slow

    def test_after_an_end_in_the_middle(self):
        """What the run before has left in the block does not get into the next one"""
        for kind in (Coprocessor, FastCoprocessor):
            for sent in (1, 2, 5):
                with self.subTest(kind=kind.__name__, sent=sent):
                    hardware = Functions(sent)
                    with self.assertRaises(ZeroDivisionError):
                        with kind(Sgdma(hardware), timeout=1000) as coprocessor:
                            coprocessor.load(np.zeros(4, np.uint64))
                            for _ in range(sent):
                                coprocessor.from_software.send(coprocessor.header(tracker_hop(Tracker((NOBODY,), 0))), bytes(400))
                            while not hardware.fpga.answers:
                                hardware.fpga.work()
                            raise ZeroDivisionError
                    self.assertTrue(hardware.fpga.answers)
                    self.check(self.follow(hardware, kind, timeout=1000))

    def test_error_in_a_function(self):
        """It gets through the C code, and at once"""
        hardware, calls = Functions(), []

        def wait(seconds):
            calls.append(seconds)
            raise KeyboardInterrupt

        hardware.wait_interrupt = wait
        begin = time.monotonic()
        with self.assertRaises(KeyboardInterrupt):
            self.follow(hardware, timeout=1000)
        self.assertEqual(len(calls), 1)
        self.assertLess(time.monotonic() - begin, 20)

    def test_limits(self):
        with FastCoprocessor(Sgdma(Functions()), pieces=2, most_samples=1000, most_satellites=4) as coprocessor:
            with self.assertRaisesRegex(ValueError, "room"):
                coprocessor.send([], np.zeros(2002, "<i2"), 4)
            with self.assertRaisesRegex(ValueError, "room"):
                coprocessor.send([None] * 5, np.zeros(200, "<i2"), 4)
            coprocessor.sent.extend([[], []])
            with self.assertRaisesRegex(RuntimeError, "wait for take"):
                coprocessor.send([], np.zeros(200, "<i2"), 4)


if __name__ == "__main__":
    unittest.main()
