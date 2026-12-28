# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The coprocessor on the KRIA KR260, with Ubuntu 24.04: the platform for the driver sgdma_1_0

    with Kr260Hardware() as hardware:
        dma = Sgdma(hardware)

Registers and interrupt come from the driver uio_pdrv_genirq of Linux, and memory from u-dma-buf. The overlay board/kr260
has the nodes for both. As a command, see ip/kr260/docs/kr260_1_0.md:

    dsp-coproc load      loads the bitstream and the overlay, as root
    dsp-coproc version   which bitstream is in the FPGA: from which commit, when and how it was made
    dsp-coproc test      checks every block, bit for bit
    dsp-coproc unload    stops the DMA and removes the overlay, as root
"""
import argparse
import fcntl
import math
import mmap
import os
import re
import select
import shutil
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

from dsp_coproc_python.fpga_version_1_0 import FpgaVersion
from dsp_coproc_python.sgdma_1_0 import DmaError, Sgdma

NAME = "dsp-coproc"  # of the UIO device, and of the application for dfx-mgr
# Devices of u-dma-buf. The last two are for sample_ring_1_0
RINGS, DATA, SAMPLES, BANDS = "dsp-coproc-rings", "dsp-coproc-data", "dsp-coproc-samples", "dsp-coproc-bands"
REGISTER_BYTES = 0x10000
CACHE_LINE = 64
SYSTEM, DEVICES = Path("/sys/class"), Path("/dev")
FIRMWARE_NAME = Path("/sys/firmware/devicetree/base/fpga-region/firmware-name")  # what the overlay has loaded
OVERLAYS = Path("/sys/kernel/config/device-tree/overlays")
VERSION_FILE = Path(__file__).resolve().parent.parent / "version.mem"  # of the bitstream that is installed
MEMORY_INFO = Path("/proc/meminfo")
CONTIGUOUS_MB = 526  # 4, 256, 64 and 192 for the devices of the overlay, and the bitstream, which stays there while it is loaded
COMMAND_LINE = Path("/proc/cmdline")
UIO_PARAMETER = "uio_pdrv_genirq.of_id=generic-uio"  # which devices this driver takes: those that the overlay calls generic-uio
SET_PARAMETERS = (f'Put LINUX_KERNEL_CMDLINE="cma=800M {UIO_PARAMETER}" into /etc/default/flash-kernel, '
                  "then sudo flash-kernel, and restart")  # Ubuntu 24.04 has both on this board without that

# Of u-dma-buf: _IOW('U', 5 and 6, uint64_t), and which way the data goes
SYNC_FOR_CPU, SYNC_FOR_DEVICE = 0x40085505, 0x40085506
TO_DEVICE, FROM_DEVICE = 1, 2

# Of linux/gpio.h: GPIO_GET_CHIPINFO_IOCTL, GPIO_V2_GET_LINE_IOCTL, GPIO_V2_LINE_GET_VALUES_IOCTL
GPIO_CHIP_INFO, GPIO_GET_LINE, GPIO_GET_VALUES = 0x8044B401, 0xC250B407, 0xC010B40E
GPIO_INPUT = 1 << 2
GPIO_CHIP = "zynqmp_gpio"
GPIO_CLOCKS_RUN = 78  # EMIOGPIOI(0): behind the 78 pins of the processor


NO_CLOCK = "the coprocessor has no clock. An access to its registers would never end"


class BoardError(Exception):
    """The board is not ready for the coprocessor"""


class Region:
    """The memory of one device of u-dma-buf, which goes to the first who asks"""

    def __init__(self, name: str, flags: int = 0):
        folder = SYSTEM / "u-dma-buf" / name
        if not folder.exists():
            raise BoardError(f"there is no memory {name}: load the coprocessor first, sudo dsp-coproc load")
        self.name = name
        self.address = int((folder / "phys_addr").read_text(), 0)
        self.size = int((folder / "size").read_text(), 0)
        self.used = 0
        self.lock = threading.Lock()
        self.file = os.open(DEVICES / name, os.O_RDWR | os.O_CLOEXEC | flags)
        self.memory = mmap.mmap(self.file, self.size)

    def allocate(self, size: int, alignment: int) -> int:
        """The offset of so much memory. It shares no line of the cache with any other."""
        alignment = max(alignment, CACHE_LINE)
        with self.lock:
            start = -(-(self.address + self.used) // alignment) * alignment - self.address
            end = start + -(-size // CACHE_LINE) * CACHE_LINE
            if size <= 0 or end > self.size:
                raise MemoryError(f"{size} bytes do not fit into {self.name}, which has {self.size} and {self.size - self.used} left")
            self.used = end
        return start

    def sync(self, request: int, start: int, size: int, direction: int) -> None:
        """Writes the cache to memory, or forgets what is in it. All of it is there when this returns."""
        first = start // CACHE_LINE * CACHE_LINE
        lines = -(-(start + size - first) // CACHE_LINE) * CACHE_LINE
        command = struct.pack("=Q", first << 32 | lines | direction << 2 | 1)
        while True:
            try:
                fcntl.ioctl(self.file, request, command)
                return
            except InterruptedError:
                pass  # a signal has come while this waited for another thread. Python repeats other calls by itself, but not ioctl().

    def close(self) -> None:
        self.memory.close()
        os.close(self.file)


class Kr260Buffer:
    """Memory that the DMA can reach"""

    def __init__(self, region: Region, size: int, alignment: int, device_writes: bool):
        self.region = region
        self.size = size
        self.start = region.allocate(size, alignment)
        self.address = region.address + self.start
        self.direction = FROM_DEVICE if device_writes else TO_DEVICE

    def _place(self, offset: int, size: int) -> int:
        if offset < 0 or size < 0 or offset + size > self.size:
            raise ValueError(f"{size} bytes from {offset} on are not in this buffer of {self.size} bytes")
        return self.start + offset

    def write(self, offset: int, data: bytes) -> None:
        start = self._place(offset, len(data))
        self.region.memory[start:start + len(data)] = data

    def read(self, offset: int, size: int) -> bytes:
        start = self._place(offset, size)
        return self.region.memory[start:start + size]

    def sync_for_device(self, offset: int, size: int) -> None:
        self.region.sync(SYNC_FOR_DEVICE, self._place(offset, size), size, self.direction)

    def sync_for_cpu(self, offset: int, size: int) -> None:
        self.region.sync(SYNC_FOR_CPU, self._place(offset, size), size, self.direction)


class Registers:
    """Registers and interrupt of the coprocessor. They belong to one program at a time, until close()."""

    def __init__(self):
        device = find_uio()
        if device is None:
            raise BoardError("Linux does not know the coprocessor: load it first, sudo dsp-coproc load")
        self.device = DEVICES / device
        try:
            self.uio = os.open(self.device, os.O_RDWR | os.O_CLOEXEC)
        except PermissionError:
            raise BoardError(f"you have no right to use the coprocessor. That takes two things: to be in the group {NAME} (sudo usermod "
                             f'-aG {NAME} <user>, and log in again), and a "sudo {NAME} load" without an error') from None
        try:
            fcntl.flock(self.uio, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(self.uio)
            raise BoardError("another program is using the coprocessor") from None
        self.register_map = mmap.mmap(self.uio, REGISTER_BYTES)
        # An item of this view is read and written with one access of 32 bits, as the registers need it
        self.registers = memoryview(self.register_map).cast("I")

    def close(self) -> None:
        self.registers.release()
        self.register_map.close()
        os.close(self.uio)

    def check_clock(self) -> None:
        # Members of the group cannot see the clock. They get the right to the registers from load(), which has looked.
        if os.geteuid() == 0 and not clocks_run():
            raise BoardError(NO_CLOCK)

    def read_register(self, offset: int) -> int:
        return self.registers[offset // 4]

    def write_register(self, offset: int, value: int) -> None:
        self.registers[offset // 4] = value

    def wait_interrupt(self, seconds: float) -> bool:
        # Linux counts the interrupts for every open file. With one of its own, no thread can miss what another one has seen.
        uio = os.open(self.device, os.O_RDWR | os.O_CLOEXEC)
        try:
            # Linux has switched the interrupt off when it came. If it is still active, it comes again at once.
            os.write(uio, struct.pack("=I", 1))
            interrupt = select.poll()
            interrupt.register(uio, select.POLLIN)
            return bool(interrupt.poll(max(0, math.ceil(seconds * 1000))))
        finally:
            os.close(uio)

    def now(self) -> float:
        return time.monotonic()


class Kr260Hardware(Registers):
    """The platform for sgdma_1_0. It stops the DMA when it starts, and when it ends."""
    closed = False

    def __init__(self):
        super().__init__()
        self.regions = []
        try:
            self.check_clock()
            # What the program before this one has left must not write to memory that this one uses
            Sgdma(self).stop_all()
            self.rings = Region(RINGS, os.O_SYNC)
            self.regions.append(self.rings)
            self.data = Region(DATA)
            self.regions.append(self.data)
        except BaseException:
            self._release()
            raise

    def __enter__(self) -> "Kr260Hardware":
        return self

    def __exit__(self, *_) -> None:
        self.close()

    def close(self) -> None:
        if self.closed:
            return  # by now other files can have the numbers of these
        try:
            Sgdma(self).stop_all()
        finally:
            self._release()

    def _release(self) -> None:
        try:
            for region in self.regions:
                region.close()
        finally:
            super().close()  # also after Ctrl+C: else nobody could use the coprocessor until this program ends
        self.closed = True

    def allocate(self, size: int, alignment: int, device_writes: bool, shared: bool = False) -> Kr260Buffer:
        """The memory stays in use until close()"""
        return Kr260Buffer(self.rings if shared else self.data, size, alignment, device_writes)


def is_loaded() -> bool:
    """Whether our overlay is there, also if only a part of it works, or if another bitstream was loaded over it"""
    if our_overlays():
        return True
    try:
        return FIRMWARE_NAME.read_bytes().rstrip(b"\0").decode() == f"{NAME}.bit.bin"
    except FileNotFoundError:
        return False


def find_uio():
    """The name of the UIO device with the registers, None if there is none"""
    names = sorted((SYSTEM / "uio").glob("uio*/name"))
    return next((name.parent.name for name in names if name.read_text().strip() == NAME), None)


def clocks_run() -> bool:
    """Whether the coprocessor has its clocks, from a GPIO input. Only root may read it.

    Without them the first access to a register would never end, and stop this processor core for good.
    """
    for path in sorted(DEVICES.glob("gpiochip*")):
        chip = os.open(path, os.O_RDWR | os.O_CLOEXEC)
        try:
            _, label, lines = struct.unpack("=32s32sI", fcntl.ioctl(chip, GPIO_CHIP_INFO, bytes(68)))
            if label.rstrip(b"\0").decode() != GPIO_CHIP or lines <= GPIO_CLOCKS_RUN:
                continue
            # struct gpio_v2_line_request: lines, consumer, flags and attributes, number of lines, sizes, file
            wanted = struct.pack("=64I32sQI20x240xII20xi", GPIO_CLOCKS_RUN, *[0] * 63, NAME.encode(), GPIO_INPUT, 0, 1, 0, 0)
            line = struct.unpack_from("=i", fcntl.ioctl(chip, GPIO_GET_LINE, wanted), len(wanted) - 4)[0]
            try:
                return bool(struct.unpack("=QQ", fcntl.ioctl(line, GPIO_GET_VALUES, struct.pack("=QQ", 0, 1)))[0] & 1)
            finally:
                os.close(line)
        finally:
            os.close(chip)
    raise BoardError(f"there is no GPIO chip {GPIO_CHIP}")


def wait_until(condition, seconds: float, problem) -> None:
    """problem: the text of the error, or a function that returns it then"""
    end = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > end:
            raise BoardError(problem() if callable(problem) else problem)
        time.sleep(0.05)


def check_contiguous_memory() -> None:
    """Without enough of it, the devices for the memory would not appear"""
    found = re.search(r"^CmaTotal: *(\d+) kB", MEMORY_INFO.read_text(), re.MULTILINE)
    megabytes = int(found[1]) >> 10 if found else 0
    if megabytes < CONTIGUOUS_MB:
        raise BoardError(f"Linux has {megabytes} MB of contiguous memory, and the coprocessor needs {CONTIGUOUS_MB}. {SET_PARAMETERS}")


def load_drivers() -> None:
    # The driver of the registers. If Linux has loaded it before, as Ubuntu does for any device, then this changes nothing.
    subprocess.run(["modprobe", *UIO_PARAMETER.split(".")], check=True)
    try:
        subprocess.run(["modprobe", "u-dma-buf"], check=True)
    except subprocess.CalledProcessError:
        raise BoardError(f"there is no memory driver u-dma-buf for Linux {os.uname().release}. "
                         "To build it, run install.sh again") from None


def missing_devices() -> list:
    memory = [name for name in (RINGS, DATA, SAMPLES, BANDS) if not (SYSTEM / "u-dma-buf" / name).exists()]
    return memory if find_uio() else [f"{NAME} (the registers)", *memory]


def why_missing() -> str:
    text = f"these devices do not appear: {', '.join(missing_devices())}. "
    if find_uio() is None and UIO_PARAMETER not in COMMAND_LINE.read_text().split():
        # Then the driver takes no device at all, and says nothing
        text += f"Linux has started without {UIO_PARAMETER}, so it ignores the registers. {SET_PARAMETERS}. "
    return text + "See sudo dmesg, and journalctl -u dfx-mgr"


def our_overlays() -> list:
    """Their folders. To remove one of them is to remove the overlay."""
    return [path.parent for path in OVERLAYS.glob("*/path") if path.read_text().strip("\0\n").endswith(f"{NAME}.dtbo")]


def load() -> None:
    """Loads bitstream and overlay, and looks whether the coprocessor answers. Only then others than root may use it."""
    if is_loaded():
        raise BoardError(f"the coprocessor is loaded already. To load it again: sudo {NAME} unload")
    try:
        installed = FpgaVersion.from_file(VERSION_FILE)
    except ValueError as error:
        raise BoardError(f"the installation is damaged, run install.sh again: {error}") from None
    check_contiguous_memory()
    load_drivers()
    # Only one application can be loaded. Ubuntu has loaded one of its own, which only controls the fan, as ours does too.
    subprocess.run(["xmutil", "unloadapp"], check=False)
    # The service behind xmutil forgets what it has loaded when it starts again, for example after an update of its package dfx-mgr.
    # Then this has removed nothing, and Linux would refuse a second bitstream.
    if FIRMWARE_NAME.exists():
        for folder in OVERLAYS.glob("*_image_*"):  # libdfx, which the service uses, gives such a name to each overlay with a bitstream
            folder.rmdir()
    wait_until(lambda: not FIRMWARE_NAME.exists(), 2, "another application is loaded, and nothing takes it away: restart the board")
    subprocess.run(["xmutil", "loadapp", NAME], check=False)  # its result says little, so look for what it should have done
    try:
        wait_until(lambda: not missing_devices(), 10, why_missing)
        wait_until(clocks_run, 2, NO_CLOCK)
    except BaseException:
        if is_loaded():
            remove_overlay()  # nobody may use what is there now
        raise
    with Kr260Hardware() as hardware:
        dma = Sgdma(hardware)
        version = FpgaVersion.read(hardware)
        if version != installed:
            raise BoardError(f"the FPGA has another bitstream than the one that is installed: {version}. "
                             f"Try it again: sudo {NAME} unload, and then load")
        print(f"The coprocessor is ready: {dma.num_from_software} channels from software, {dma.num_to_software} to software, "
              f"{hardware.data.size >> 20} MB for samples at {hardware.data.address:#x}. Its bitstream is {version}")
    subprocess.run(["udevadm", "settle"], check=False)  # until udev has done all that it does with a new device
    device = DEVICES / find_uio()
    shutil.chown(device, group=NAME)
    device.chmod(0o660)


def unload() -> None:
    """Stops the DMA before Linux gets the memory back, and takes the overlay away. The logic stays, and so does the fan.

    It also has to work when the coprocessor does not: this is the way back.
    """
    if not is_loaded():
        raise BoardError("the coprocessor is not loaded")
    registers = None if find_uio() is None else Registers()
    try:
        if registers and _has_clock():
            try:
                Sgdma(registers).stop_all()
            except DmaError as error:  # then no program can have started it
                print(f"There is no DMA to stop: {error}", file=sys.stderr)
            except TimeoutError as error:
                raise BoardError(f"the DMA may still write to memory, so the overlay stays. Restart the board. {error}") from None
        remove_overlay()
    finally:
        # Not before the overlay is gone: a program that starts now would lose the clock, and hang
        if registers:
            registers.close()


def _has_clock() -> bool:
    try:
        return clocks_run()
    except (BoardError, OSError) as error:
        print(f"Nobody knows whether the coprocessor has a clock, so its registers are not used: {error}", file=sys.stderr)
        return False


def remove_overlay() -> None:
    subprocess.run(["xmutil", "unloadapp"], check=False)
    # The service behind xmutil forgets what it has loaded when it starts again, for example after an update of Ubuntu
    for folder in our_overlays():
        folder.rmdir()
    wait_until(lambda: not is_loaded() and find_uio() is None, 10, "the overlay is still there: restart the board. See also sudo dmesg")


def version() -> None:
    registers = Registers()
    try:
        registers.check_clock()
        print(FpgaVersion.read(registers).text or "This bitstream does not say what it is")
    finally:
        registers.close()


def test(rounds: int, seed: int) -> None:
    """The self test. In the first round it checks what the simulation of the top level has checked."""
    from dsp_coproc_python.self_test_1_0 import SelfTest, SelfTestError
    with Kr260Hardware() as hardware:
        try:
            SelfTest(hardware, seed=seed).run(rounds)
        except SelfTestError as error:
            raise BoardError(f"the self test has failed: {error}") from error


def main() -> int:
    parser = argparse.ArgumentParser(prog=NAME, description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("load", "version", "test", "unload"))
    parser.add_argument("--rounds", type=int, default=1, help="how often the test runs, each time with other data")
    parser.add_argument("--seed", type=int, default=1, help="for the data of the test")
    args = parser.parse_args()
    if args.command in ("load", "unload") and os.geteuid() != 0:
        parser.error(f"{args.command} needs root: sudo {NAME} {args.command}")
    try:
        if args.command == "test":
            test(args.rounds, args.seed)
        else:
            {"load": load, "version": version, "unload": unload}[args.command]()
    except (BoardError, DmaError, OSError, subprocess.CalledProcessError) as error:
        print(f"ERROR: {str(error) or type(error).__name__}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
