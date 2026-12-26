# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Checks kr260_1_0 without the board, with files that take the place of the devices of Linux

    python -m unittest dsp_coproc_python.test_kr260_1_0
"""
import contextlib
import io
import random
import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from dsp_coproc_python import kr260_1_0 as kr260
from dsp_coproc_python.sgdma_1_0 import DmaError

ADDRESSES = {kr260.RINGS: 0x1010_0000, kr260.DATA: 0x2000_1000}
SIZES = {kr260.RINGS: 0x1_0000, kr260.DATA: 0x10_0000}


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

    def test_one_program(self):
        with kr260.Kr260Hardware():
            self.assertRaisesRegex(kr260.BoardError, "another program", kr260.Kr260Hardware)
        kr260.Kr260Hardware().close()

    def test_not_loaded(self):
        (self.system / "uio" / "uio1" / "name").write_text("other\n")
        self.assertRaisesRegex(kr260.BoardError, "load it first", kr260.Kr260Hardware)

    def test_interrupt(self):
        """Switches it on, waits, and takes the event"""
        with kr260.Kr260Hardware() as hardware, mock.patch.object(kr260.os, "write") as write, mock.patch.object(kr260.os, "read") as read:
            hardware.interrupt = mock.Mock()
            hardware.interrupt.poll.return_value = []
            self.assertFalse(hardware.wait_interrupt(1e-5))
            hardware.interrupt.poll.assert_called_with(1)  # in ms, and never too short
            read.assert_not_called()
            hardware.interrupt.poll.return_value = [(hardware.uio, 1)]
            self.assertTrue(hardware.wait_interrupt(0.5))
            hardware.interrupt.poll.assert_called_with(500)
            read.assert_called_once_with(hardware.uio, 4)
            self.assertEqual(write.call_args_list, [mock.call(hardware.uio, b"\1\0\0\0")] * 2)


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
