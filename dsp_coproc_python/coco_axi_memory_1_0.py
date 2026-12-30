# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Memory behind a 128-bit AXI master, for cocotb, with the delays of a DDR behind a processor's port

It checks what a master must keep to, and that the hardware touches only what it was allowed to.
"""
import random
import threading
from collections import deque

from cocotb.triggers import RisingEdge

BEAT = 16
OKAY, SLVERR = 0, 2


class AxiMemory:
    """A slave for the m_axi_ signals of dut, all with one ID.

    latency is in clocks, from an address to its first data, or from the last data to the response.
    stall is the probability that a channel pauses in a clock. It takes max_open bursts each way
    before the first one is answered. The memory starts at base.
    """

    def __init__(self, dut, size=1 << 23, base=0x8_1000_0000, latency=70, stall=0.0, max_open=16,
                 rng=None):
        self.dut = dut
        self.base = base
        self.data = bytearray(size)
        self.latency = latency
        self.stall = stall
        self.max_open = max_open
        self.rng = rng or random.Random(1)
        self.readable = bytearray(size // BEAT)  # one flag for each beat
        self.writable = bytearray(size // BEAT)
        self.read_errors = set()   # addresses of bursts that are answered with an error
        self.write_errors = set()
        self.reads = 0             # beats moved
        self.writes = 0
        self.max_open_reads = 0
        self.next_free = 0
        self.on_their_way = deque()  # what software has written to shared memory since the last barrier: (address, data)
        self.one_at_a_time = threading.Lock()
        for signal in ("awready", "wready", "bvalid", "bresp", "arready", "rvalid", "rlast", "rresp", "rdata"):
            getattr(dut, f"m_axi_{signal}").value = 0

    def allocate(self, size: int, alignment: int = 256) -> int:
        """Address of memory the hardware must not touch until it is allowed to"""
        start = -(-self.next_free // alignment) * alignment
        self.next_free = start + size
        assert self.next_free <= len(self.data), "the simulated memory is too small for this test"
        return self.base + start

    def _beats(self, address: int, size: int) -> slice:
        return slice((address - self.base) // BEAT, -(-(address - self.base + size) // BEAT))

    def allow(self, address: int, size: int, read=False, write=False) -> None:
        """Sets what the hardware may do with this memory from now on"""
        beats = self._beats(address, size)
        self.readable[beats] = bytes([read]) * (beats.stop - beats.start)
        self.writable[beats] = bytes([write]) * (beats.stop - beats.start)

    def check_software(self, address: int, size: int, write: bool) -> None:
        """Software cannot rely on what it reads as long as the hardware may write there, or change what the hardware may read"""
        assert not any((self.readable if write else self.writable)[self._beats(address, size)]), \
            f"software {'writes to' if write else 'reads from'} {address:#x}, which the hardware still owns"

    def barrier(self) -> None:
        """The hardware sees all that software has written to shared memory. On the board it can also see it before that."""
        with self.one_at_a_time:  # another thread can write more at any time, and none of it may get lost
            while self.on_their_way:
                self.write(*self.on_their_way.popleft())

    def write(self, address: int, data: bytes) -> None:
        self.data[address - self.base:address - self.base + len(data)] = data

    def read(self, address: int, size: int) -> bytes:
        return bytes(self.data[address - self.base:address - self.base + size])

    def _check_address(self, kind, address, beats, size, burst):
        assert size == 4 and burst == 1, f"{kind}: not an INCR burst of 16 byte beats"
        assert address % BEAT == 0, f"{kind}: address {address:#x} is not aligned"
        assert beats <= 16, f"{kind}: {beats} beats, AXI3 allows 16"
        assert address >> 12 == (address + beats * BEAT - 1) >> 12, f"{kind}: crosses a 4 KB boundary"
        assert self.base <= address and address + beats * BEAT <= self.base + len(self.data), \
            f"{kind}: address {address:#x} is outside of the memory"

    def _check_allowed(self, kind, flags, address, beats):
        first = (address - self.base) // BEAT
        assert all(flags[first:first + beats]), f"{kind} of {address:#x}, which the hardware does not own"

    async def run(self):
        """Answers the master forever. Start this with cocotb.start_soon."""
        dut, rng = self.dut, self.rng
        clock = RisingEdge(dut.i_clk)
        # Handles once: looking them up in every clock would take most of the time
        ar = [getattr(dut, f"m_axi_ar{name}") for name in ("addr", "len", "size", "burst")]
        aw = [getattr(dut, f"m_axi_aw{name}") for name in ("addr", "len", "size", "burst")]
        w = [getattr(dut, f"m_axi_w{name}") for name in ("data", "strb", "last")]
        arvalid, arready, awvalid, awready = dut.m_axi_arvalid, dut.m_axi_arready, dut.m_axi_awvalid, dut.m_axi_awready
        wvalid, wready, bvalid, bready = dut.m_axi_wvalid, dut.m_axi_wready, dut.m_axi_bvalid, dut.m_axi_bready
        rvalid, rready = dut.m_axi_rvalid, dut.m_axi_rready
        held = {}            # channel: what it showed in the last clock without being taken
        read_queue = deque()   # [time, address, beats left, error, data or None]
        write_queue = deque()  # (address, beats)
        write_data = []        # beats of the burst that comes in
        bursts = deque()       # complete bursts of data, waiting for their address
        responses = deque()    # (time, error)
        to_apply = []          # (time, address, beats)
        ar_ready = aw_ready = w_ready = r_valid = b_valid = False
        now = 0

        def sample(name, valid, ready, signals):
            """The values of a channel if a transfer happens now. Checks that they hold until it does."""
            if not valid.value:
                assert name not in held, f"{name}: valid went low before ready"
                return None
            values = tuple(int(signal.value) for signal in signals)
            assert held.setdefault(name, values) == values, f"{name}: changed before ready"
            if not ready:
                return None
            del held[name]
            return values

        while True:
            await clock
            now += 1
            if dut.i_reset.value:
                continue

            # Reads: data is taken from the memory when the address comes, or not before it goes out
            if taken := sample("AR", arvalid, ar_ready, ar):
                address, beats = taken[0], taken[1] + 1
                self._check_address("read", address, beats, *taken[2:])
                self._check_allowed("read", self.readable, address, beats)
                early = self.read(address, beats * BEAT) if rng.random() < 0.5 else None
                read_queue.append([now + self._delay(), address, beats, address in self.read_errors, early])
                self.max_open_reads = max(self.max_open_reads, len(read_queue))
            if r_valid and rready.value:
                r_valid = False
                self.reads += 1
            if not r_valid:
                if read_queue and read_queue[0][0] <= now and rng.random() >= self.stall:
                    burst = read_queue[0]
                    self._check_allowed("read", self.readable, burst[1], 1)
                    if burst[4] is None:
                        data = self.read(burst[1], BEAT)
                    else:
                        data, burst[4] = burst[4][:BEAT], burst[4][BEAT:]
                    dut.m_axi_rdata.value = int.from_bytes(data, "little")
                    dut.m_axi_rresp.value = SLVERR if burst[3] else OKAY
                    dut.m_axi_rlast.value = int(burst[2] == 1)
                    r_valid = True
                    burst[1] += BEAT
                    burst[2] -= 1
                    if burst[2] == 0:
                        read_queue.popleft()
                rvalid.value = int(r_valid)

            # Writes: the bursts get into the memory in any order, but before their response
            if taken := sample("AW", awvalid, aw_ready, aw):
                self._check_address("write", taken[0], taken[1] + 1, *taken[2:])
                write_queue.append((taken[0], taken[1] + 1))
            if taken := sample("W", wvalid, w_ready, w):
                write_data.append(taken[:2])
                self.writes += 1
                if taken[2]:
                    bursts.append(write_data)
                    write_data = []
            while write_queue and bursts:
                address, beats = write_queue.popleft()
                data = bursts.popleft()
                assert len(data) == beats, f"write of {beats} beats, but WLAST came after {len(data)}"
                self._check_allowed("write", self.writable, address, beats)
                error = address in self.write_errors
                due = now + self._delay()
                if responses:
                    due = max(due, responses[-1][0])
                responses.append((due, error))
                if not error:
                    to_apply.append((rng.randint(now, due), address, data))
            for entry in [entry for entry in to_apply if entry[0] <= now]:
                to_apply.remove(entry)
                self._check_allowed("write", self.writable, entry[1], len(entry[2]))
                for index, (beat, strobe) in enumerate(entry[2]):
                    self._apply(entry[1] + index * BEAT, beat, strobe)
            if b_valid and bready.value:
                b_valid = False
            if not b_valid:
                if responses and responses[0][0] <= now and rng.random() >= self.stall:
                    dut.m_axi_bresp.value = SLVERR if responses.popleft()[1] else OKAY
                    b_valid = True
                bvalid.value = int(b_valid)

            ar_ready = len(read_queue) < self.max_open and rng.random() >= self.stall
            aw_ready = len(write_queue) + len(responses) < self.max_open and rng.random() >= self.stall
            w_ready = len(bursts) < 4 and rng.random() >= self.stall
            arready.value = int(ar_ready)
            awready.value = int(aw_ready)
            wready.value = int(w_ready)

    def _delay(self) -> int:
        return self.rng.randint(self.latency // 2, self.latency + self.latency // 2)

    def _apply(self, address, beat, strobe):
        data = beat.to_bytes(BEAT, "little")
        at = address - self.base
        if strobe == 0xFFFF:
            self.data[at:at + BEAT] = data
        else:
            for byte in range(BEAT):
                if strobe >> byte & 1:
                    self.data[at + byte] = data[byte]
