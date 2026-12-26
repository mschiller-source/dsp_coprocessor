# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Checks kr260_1_0 without the board, with files that take the place of the devices of Linux

    python -m unittest dsp_coproc_python.test_kr260_1_0
"""
import contextlib
import io
import os
import random
import struct
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from dsp_coproc_python import kr260_1_0 as kr260
from dsp_coproc_python.sgdma_1_0 import DmaError

ADDRESSES = {kr260.RINGS: 0x1010_0000, kr260.DATA: 0x2000_1000}
SIZES = {kr260.RINGS: 0x1_0000, kr260.DATA: 0x10_0000}


class Uio:
    """The interrupt of one UIO device, as Linux 6.8 handles it (uio.c and uio_pdrv_genirq.c)

    An interrupt switches itself off, and writing 1 switches it on again. Every open file remembers how many interrupts it has seen: poll()
    returns when there are more than that, and read() waits for more, and has seen them then. Takes the place of os and select.
    """

    def __init__(self, path: Path):
        self.path = path
        self.changed = threading.Condition()
        self.active = False   # the signal from the hardware, a level
        self.enabled = True
        self.interrupts = 0
        self.seen = {}  # by open file

    def __getattr__(self, name):
        return getattr(os, name)

    def set(self, active: bool) -> None:
        with self.changed:
            self.active = active
            self._look()

    def _look(self) -> None:
        if self.active and self.enabled:
            self.enabled = False
            self.interrupts += 1
            self.changed.notify_all()

    def _wait(self, file, seconds=None) -> bool:
        return self.changed.wait_for(lambda: self.interrupts != self.seen[file], seconds)

    def open(self, path, flags):
        file = os.open(path, flags)
        if Path(path) == self.path:
            with self.changed:
                self.seen[file] = self.interrupts
        return file

    def close(self, file):
        self.seen.pop(file, None)
        os.close(file)

    def write(self, file, data):
        assert file in self.seen and data == b"\1\0\0\0"
        with self.changed:
            self.enabled = True
            self._look()
        return 4

    def read(self, file, size):
        assert size == 4
        with self.changed:
            self._wait(file)
            self.seen[file] = self.interrupts
        return struct.pack("=I", self.interrupts)

    def poll(self):
        """select.poll()"""
        files = []

        def wait(milliseconds):
            with self.changed:
                return [(file, 1) for file in files if self._wait(file, milliseconds / 1000)]
        return mock.Mock(register=lambda file, events: files.append(file), poll=wait)


class Files(unittest.TestCase):
    """A loaded coprocessor, made of files"""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.system, self.devices = Path(folder.name) / "class", Path(folder.name) / "dev"
        self.devices.mkdir()
        for number, name in enumerate(("fan", kr260.NAME)):
            (self.system / "uio" / f"uio{number}").mkdir(parents=True)
            (self.system / "uio" / f"uio{number}" / "name").write_text(name + "\n")
            (self.devices / f"uio{number}").write_bytes(bytes(kr260.REGISTER_BYTES))
        for name in (kr260.RINGS, kr260.DATA):
            (self.system / "u-dma-buf" / name).mkdir(parents=True)
            (self.system / "u-dma-buf" / name / "phys_addr").write_text(f"{ADDRESSES[name]:#018x}\n")
            (self.system / "u-dma-buf" / name / "size").write_text(f"{SIZES[name]}\n")
            (self.devices / name).write_bytes(bytes(SIZES[name]))
        self.syncs = []
        self.sgdma = mock.Mock()
        self.clock = True
        firmware = Path(folder.name) / "firmware-name"
        firmware.write_bytes(b"dsp-coproc.bit.bin\0")
        for name, value in (("SYSTEM", self.system), ("DEVICES", self.devices), ("Sgdma", self.sgdma), ("FIRMWARE_NAME", firmware),
                            ("OVERLAYS", Path(folder.name) / "overlays"),
                            ("clocks_run", lambda: self.clock)):
            self.replace(kr260, name, value)
        self.replace(kr260.fcntl, "ioctl", lambda file, request, value: self.syncs.append((request, *struct.unpack("=Q", value))))

    def replace(self, target, name, value):
        patch = mock.patch.object(target, name, value)
        patch.start()
        self.addCleanup(patch.stop)


class Kr260Test(Files):
    def test_registers(self):
        """Each register is a word of 32 bits in the device with the right name"""
        with kr260.Kr260Hardware() as hardware:
            hardware.write_register(0x404, 0x89ABCDEF)
            self.assertEqual(hardware.read_register(0x404), 0x89ABCDEF)
            self.assertEqual((hardware.read_register(0x400), hardware.read_register(0x408)), (0, 0))
        self.assertEqual((self.devices / "uio1").read_bytes()[0x400:0x40C], bytes.fromhex("00000000 efcdab89 00000000"))
        self.assertEqual((self.devices / "uio0").read_bytes(), bytes(kr260.REGISTER_BYTES))

    def test_dma_stops(self):
        """before the memory is given out, and when the program ends"""
        with kr260.Kr260Hardware():
            self.assertEqual(self.sgdma.return_value.stop_all.call_count, 1)
        self.assertEqual(self.sgdma.return_value.stop_all.call_count, 2)

    def test_memory(self):
        """Buffers are where the DMA looks for them, and none shares a line of the cache with another"""
        rng = random.Random(1)
        with kr260.Kr260Hardware() as hardware:
            taken = {name: [] for name in ADDRESSES}
            for _ in range(60):
                name = rng.choice((kr260.RINGS, kr260.DATA))
                size, alignment = rng.randint(1, 900), rng.choice((16, 64, 256, 4096))
                buffer = hardware.allocate(size, alignment, device_writes=True, shared=name == kr260.RINGS)
                start = buffer.address - ADDRESSES[name]
                self.assertEqual(buffer.address % max(alignment, 64), 0)
                lines = range(start // 64, (start + size - 1) // 64 + 1)
                self.assertTrue(0 <= start and start + size <= SIZES[name])
                self.assertFalse(any(set(lines) & set(other) for other in taken[name]))
                taken[name].append(lines)
                data = rng.randbytes(min(size, 40))
                buffer.write(size - len(data), data)
                self.assertEqual(buffer.read(size - len(data), len(data)), data)
                self.assertEqual((self.devices / name).read_bytes()[start + size - len(data):start + size], data)
                for offset, count in ((-1, 2), (size, 1), (0, size + 1)):
                    self.assertRaises(ValueError, buffer.read, offset, count)
                    self.assertRaises(ValueError, buffer.write, offset, bytes(count))
            self.assertRaises(MemoryError, hardware.allocate, SIZES[kr260.DATA], 64, True)

    def test_memory_for_threads(self):
        """No two of them get the same memory"""
        class Slow(int):
            """Lets the other threads run in the middle of a calculation"""
            def __add__(self, other):
                threading.Event().wait(1e-4)
                return int(self) + other

        with kr260.Kr260Hardware() as hardware:
            hardware.data.address = Slow(hardware.data.address)
            starts = []
            threads = [threading.Thread(target=lambda: starts.extend(hardware.allocate(64, 64, True).address for _ in range(20)))
                       for _ in range(4)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        self.assertEqual(len(set(starts)), 80)

    def test_caches(self):
        """The command for u-dma-buf: offset, size, direction and 1, in whole lines of the cache"""
        with kr260.Kr260Hardware() as hardware:
            hardware.allocate(100, 64, device_writes=False)  # 0 to 127
            sent = hardware.allocate(1000, 256, device_writes=False)
            received = hardware.allocate(1 << 17, 4096, device_writes=True)
            offset = received.address - ADDRESSES[kr260.DATA]
            sent.sync_for_device(100, 30)
            received.sync_for_device(0, 1 << 17)
            received.sync_for_cpu(130, 1)
        start = sent.address - ADDRESSES[kr260.DATA]
        self.assertEqual(self.syncs, [(kr260.SYNC_FOR_DEVICE, (start + 64) << 32 | 128 | 1 << 2 | 1),
                                      (kr260.SYNC_FOR_DEVICE, offset << 32 | 1 << 17 | 2 << 2 | 1),
                                      (kr260.SYNC_FOR_CPU, (offset + 128) << 32 | 64 | 2 << 2 | 1)])

    def test_signal(self):
        """One that comes while u-dma-buf lets a thread wait for another one changes nothing"""
        ioctl = mock.Mock(side_effect=[InterruptedError(4, "Interrupted system call"), InterruptedError(4, "Interrupted system call"), 0])
        with kr260.Kr260Hardware() as hardware, mock.patch.object(kr260.fcntl, "ioctl", ioctl):
            hardware.allocate(64, 64, device_writes=False).sync_for_device(0, 64)
        self.assertEqual(ioctl.mock_calls, [mock.call(mock.ANY, kr260.SYNC_FOR_DEVICE, struct.pack("=Q", 64 | 1 << 2 | 1))] * 3)

    def test_no_right(self):
        with mock.patch.object(kr260.os, "open", side_effect=PermissionError(13, "Permission denied")):
            self.assertRaisesRegex(kr260.BoardError, "no right .* group dsp-coproc .* load", kr260.Kr260Hardware)

    def test_one_program(self):
        with kr260.Kr260Hardware():
            self.assertRaisesRegex(kr260.BoardError, "another program", kr260.Kr260Hardware)
        kr260.Kr260Hardware().close()

    def test_close_again(self):
        """The second time it leaves the files alone that have got the numbers of its own"""
        with kr260.Kr260Hardware() as hardware:
            hardware.close()
            files = [open(self.devices / "uio0", "rb") for _ in range(3)]
        for file in files:
            self.assertEqual(file.read(1), b"\0")
            file.close()

    def test_close_interrupted(self):
        """After Ctrl+C in the middle of close() the next program can use the coprocessor"""
        with mock.patch.object(kr260.Region, "close", side_effect=KeyboardInterrupt):
            self.assertRaises(KeyboardInterrupt, kr260.Kr260Hardware().close)
        kr260.Kr260Hardware().close()

    def test_not_loaded(self):
        (self.system / "uio" / "uio1" / "name").write_text("other\n")
        self.assertRaisesRegex(kr260.BoardError, "load it first", kr260.Kr260Hardware)

    def use_uio(self) -> Uio:
        uio = Uio(self.devices / "uio1")
        self.replace(kr260, "os", uio)
        self.replace(kr260, "select", mock.Mock(poll=uio.poll, POLLIN=1))
        return uio

    def test_interrupt(self):
        """It comes as long as the hardware asks for it, and never late from an earlier time"""
        uio = self.use_uio()
        with kr260.Kr260Hardware() as hardware:
            files = len(uio.seen)
            for _ in range(2):
                self.assertFalse(hardware.wait_interrupt(1e-5))
                uio.set(True)
                self.assertTrue(hardware.wait_interrupt(5))
                self.assertTrue(hardware.wait_interrupt(5))
                uio.set(False)
            self.assertFalse(hardware.wait_interrupt(1e-5))
            timer = threading.Timer(0.02, uio.set, (True,))
            timer.start()
            self.assertTrue(hardware.wait_interrupt(5))
            timer.join()
            self.assertEqual(len(uio.seen), files)

    def test_interrupt_in_threads(self):
        """Two threads wait, each for its own channel. Neither takes an event away that the other one waits for."""
        uio = self.use_uio()
        pending = [False, False]
        woken = threading.Barrier(3)
        rounds = 50

        def change(channel, value):
            with uio.changed:
                pending[channel] = value
                uio.set(any(pending))

        def wait(hardware, channel):
            for _ in range(rounds):
                while not pending[channel]:
                    hardware.wait_interrupt(5)
                change(channel, False)
                woken.wait(2)

        with kr260.Kr260Hardware() as hardware:
            threads = [threading.Thread(target=wait, args=(hardware, channel), daemon=True) for channel in (0, 1)]
            for thread in threads:
                thread.start()
            rng = random.Random(1)
            for _ in range(rounds):
                for channel in rng.sample((0, 1), 2):
                    if rng.random() < 0.7:
                        threading.Event().wait(rng.random() * 2e-3)
                    change(channel, True)
                woken.wait(2)  # BrokenBarrierError if one of them does not wake up
            for thread in threads:
                thread.join(2)
                self.assertFalse(thread.is_alive())


class LoadTest(Files):
    """load() and unload(), with a stand-in for xmutil that makes the devices and takes them away"""

    def setUp(self):
        super().setUp()
        self.commands = []
        self.missing = None  # a device that does not appear
        self.while_unloading = lambda: None
        self.rights = []
        self.replace(kr260.subprocess, "run", self.run_command)
        self.replace(kr260.shutil, "chown", lambda path, group: self.rights.append((path.name, group)))
        self.replace(kr260.time, "sleep", lambda seconds: None)
        now = iter(range(10**9))
        self.replace(kr260.time, "monotonic", lambda: next(now))
        output = contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO())
        for stream in output:
            stream.__enter__()
            self.addCleanup(stream.__exit__, None, None, None)
        self.sgdma.return_value.num_from_software, self.sgdma.return_value.num_to_software = 2, 1

    def run_command(self, command, check):
        self.commands.append(" ".join(command))
        if command[:2] == ["xmutil", "loadapp"]:
            kr260.FIRMWARE_NAME.write_bytes(b"dsp-coproc.bit.bin\0")
            self.devices_are_there(True)
        elif command == ["xmutil", "unloadapp"]:
            self.while_unloading()
            kr260.FIRMWARE_NAME.unlink(missing_ok=True)
            self.devices_are_there(False)

    def devices_are_there(self, there):
        for path in (self.system / "uio" / "uio1", *((self.system / "u-dma-buf" / name) for name in ADDRESSES)):
            hidden = path.with_name("." + path.name)
            present = there and path.name != self.missing
            if present and hidden.exists():
                hidden.rename(path)
            elif not present and path.exists():
                path.rename(hidden)

    def start_without(self):
        """Ubuntu's own application is loaded"""
        self.devices_are_there(False)
        kr260.FIRMWARE_NAME.write_bytes(b"k26_starter_kits.bit.bin\0")

    def test_load_and_unload(self):
        self.start_without()
        self.assertRaisesRegex(kr260.BoardError, "not loaded", kr260.unload)
        kr260.load()
        self.assertEqual(self.commands, ["modprobe -a uio_pdrv_genirq u-dma-buf", "xmutil unloadapp", "xmutil loadapp dsp-coproc",
                                         "udevadm settle"])
        self.assertEqual(self.rights, [("uio1", "dsp-coproc")])
        self.assertEqual((self.devices / "uio1").stat().st_mode & 0o777, 0o660)
        self.assertRaisesRegex(kr260.BoardError, "loaded already", kr260.load)
        kr260.unload()
        self.assertFalse(kr260.is_loaded())

    def test_no_clock(self):
        """No register is used then, and nothing stays that others could use"""
        self.start_without()
        self.clock = False
        self.assertRaisesRegex(kr260.BoardError, "no clock", kr260.load)
        self.assertFalse(kr260.is_loaded())
        self.run_command(["xmutil", "loadapp"], False)  # somebody loads it by hand
        kr260.unload()
        self.assertFalse(kr260.is_loaded())
        self.sgdma.assert_not_called()
        self.assertEqual(self.rights, [])

    def test_clock_unknown(self):
        self.replace(kr260, "clocks_run", mock.Mock(side_effect=OSError("no GPIO")))
        kr260.unload()
        self.sgdma.assert_not_called()
        self.assertFalse(kr260.is_loaded())

    def test_devices_missing(self):
        """An overlay of which only a part works is taken away again, by both commands"""
        for name in (kr260.RINGS, kr260.DATA, "uio1"):
            with self.subTest(name):
                self.missing = None
                self.start_without()
                self.missing = name
                self.assertRaisesRegex(kr260.BoardError, "do not appear", kr260.load)
                self.assertFalse(kr260.is_loaded())
                self.run_command(["xmutil", "loadapp"], False)
                kr260.unload()
                self.assertFalse(kr260.is_loaded())

    def test_other_logic(self):
        """What has no DMA of ours can be unloaded"""
        self.sgdma.side_effect = DmaError("wrong id")
        kr260.unload()
        self.assertFalse(kr260.is_loaded())

    def test_dma_does_not_stop(self):
        """The overlay stays, or Linux would get memory back that the DMA still writes to"""
        self.sgdma.return_value.stop_all.side_effect = TimeoutError
        self.assertRaisesRegex(kr260.BoardError, "Restart the board", kr260.unload)
        self.assertTrue(kr260.is_loaded())
        self.assertEqual(self.commands, [])

    def test_service_has_forgotten(self):
        """xmutil removes nothing then. The bitstream may even be another one by now."""
        for firmware in (b"dsp-coproc.bit.bin\0", b"k26_starter_kits.bit.bin\0"):
            with self.subTest(firmware):
                self.start_without()
                self.run_command(["xmutil", "loadapp"], False)
                kr260.FIRMWARE_NAME.write_bytes(firmware)
                for name in ("k26-starter-kits", kr260.NAME):
                    (kr260.OVERLAYS / f"{name}_image_0").mkdir(parents=True, exist_ok=True)
                    (kr260.OVERLAYS / f"{name}_image_0" / "path").write_text(f"{name}.dtbo\n")
                self.assertTrue(kr260.is_loaded())
                removed = []

                def remove(folder):
                    removed.append(folder.name)
                    (folder / "path").unlink()
                    folder.rename(folder.with_suffix(".gone"))
                    kr260.FIRMWARE_NAME.unlink()
                    self.devices_are_there(False)
                with mock.patch.object(kr260.subprocess, "run"), mock.patch.object(Path, "rmdir", remove):
                    kr260.unload()
                self.assertEqual(removed, ["dsp-coproc_image_0"])
                self.assertFalse(kr260.is_loaded())

    def test_error_message(self):
        for error, message in ((TimeoutError(), "ERROR: TimeoutError\n"), (kr260.BoardError("no board"), "ERROR: no board\n")):
            output = io.StringIO()
            with (mock.patch.object(kr260, "test", side_effect=error), mock.patch.object(kr260.sys, "argv", ["dsp-coproc", "test"]),
                  contextlib.redirect_stderr(output)):
                self.assertEqual(kr260.main(), 1)
            self.assertEqual(output.getvalue(), message)

    def test_unload_alone(self):
        """It refuses while a program uses the coprocessor, and no program can start before the overlay is gone"""
        with kr260.Kr260Hardware():
            self.assertRaisesRegex(kr260.BoardError, "another program", kr260.unload)
        self.assertEqual(self.commands, [])
        self.while_unloading = lambda: self.assertRaisesRegex(kr260.BoardError, "another program", kr260.Kr260Hardware)
        kr260.unload()


if __name__ == "__main__":
    unittest.main()
