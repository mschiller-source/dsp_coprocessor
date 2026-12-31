# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Power saving in the FPGA, chosen at the start or over the control socket. The radio is the stand-in for UHD"""
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

from dsp_coproc_python.clock_log_1_0 import read_logs, resampler_step
from software.usrp_source import test_control_1_0 as control

CENTERS, PATIENCE, USUAL = control.CENTERS, control.PATIENCE, 1582.5e6
MISSING = "has no power saving, so --power-saving on is not possible"


class PowerSaving(control.WithLog):
    def with_log(self, *options, **environment) -> subprocess.Popen:
        return self.start("--correction-log", str(self.log), *options, STAND_IN_CLOCK="-0.73 0.9", **environment)

    def switched(self, output: str) -> list:
        """What was switched in the FPGA, and the starts of its channelizer between that"""
        return [each.removeprefix("power ") for each in re.findall(r"stand-in for UHD: (power saving o\w+|correction o\w+|channelizer on)\n", output)]

    def look(self, state: dict) -> tuple:
        return state["power_saving"], state.get("power_saving_there")

    # ------------------------------------------------------------ what it says

    def test_state(self):
        """If nobody has said anything it is off, also if another program has left it on. Whether the radio can do it is known in the wide stream too"""
        for bands, options, image, expected, switched in (
                (True, (), "", ("off", "1"), []), (True, ("--power-saving", "off"), "", ("off", "1"), []),
                (True, ("--power-saving", "on"), "", ("on", "1"), ["saving on", "channelizer on", "saving off"]),
                (True, (), "first", ("off", "0"), []), (True, (), "wasteful", ("off", "0"), []), (True, (), "uncorrected", ("off", "0"), []),
                (True, ("--power-saving", "off"), "first", ("off", "0"), []),
                (True, (), "left", ("off", "1"), ["correction off", "saving off", "channelizer on"]),
                (True, (), "saving", ("off", "1"), ["saving off", "channelizer on"]),
                (False, (), "", ("off", "1"), []), (False, ("--power-saving", "off"), "none", ("off", "0"), []), (False, ("--rate", "1e6"), "", ("off", "1"), []),
                (False, (), "first", ("off", "0"), []), (False, (), "wasteful", ("off", "0"), []), (False, (), "stuck", ("off", "1"), []),
                (False, ("--power-saving", "on"), "", ("on", "1"), ["saving on", "saving off"]),
                (False, ("--rate", "1e6", "--power-saving", "on"), "", ("on", "1"), ["saving on", "saving off"])):
            with self.subTest(bands=bands, options=options, image=image):
                program = self.start(*options, bands=bands, STAND_IN_FPGA=image)
                self.assertEqual(self.look(self.client(program).state()), expected)
                output = self.stop(program)
                self.assertEqual([each for each in self.switched(output) if switched or each != "channelizer on"], switched)
                self.assertEqual("\npower saving: on\n" in f"\n{output}", "on" in options)

    def test_options(self):
        """A word that it does not know, and a radio that cannot do it"""
        program = self.start("--power-saving", "yes")
        self.assertEqual((program.wait(PATIENCE), program.stderr.read()), (2, "usrp_source: --power-saving is on or off, and not yes\n"))
        for bands, environment, message in (
                (True, dict(STAND_IN_FPGA="first"), MISSING), (True, dict(STAND_IN_FPGA="wasteful"), MISSING), (True, dict(STAND_IN_FPGA="uncorrected"), MISSING),
                (False, dict(STAND_IN_FPGA="first"), MISSING), (False, dict(STAND_IN_FPGA="wasteful"), MISSING), (False, dict(STAND_IN_FPGA="none"), MISSING),
                (False, dict(STAND_IN_FPGA="stuck"), "does not take the new settings: correction of the clock off, power saving on"),
                (False, dict(STAND_IN_REFUSE="get_user_settings_iface"), "get_user_settings_iface was refused")):
            with self.subTest(bands=bands, **environment):
                program = self.start("--power-saving", "on", bands=bands, **environment)
                self.assertEqual(program.wait(PATIENCE), 1)
                self.assertIn(message, program.stderr.read())
                self.assertNotIn("power saving on", program.stdout.read())

    def test_without_the_socket(self):
        """The wide stream needs the registers of the FPGA only for this"""
        for choice, switched in (("on", ["saving on", "saving off"]), ("off", [])):
            with self.subTest(choice=choice):
                command = [self.program, "--ring", self.ring, "--memory", self.memory, "--bytes", str(1 << 24), "--seconds", "0.1", "--power-saving", choice]
                ended = subprocess.run(command, capture_output=True, text=True, timeout=PATIENCE)
                self.assertEqual((ended.returncode, ended.stderr), (0, ""))
                self.assertEqual((self.switched(ended.stdout), "enable_user_regs=1" in ended.stdout), (switched, choice == "on"))
                self.check_wide(USUAL)

    def test_refused_lines(self):
        """Each has one line as an answer, and nothing has changed"""
        program = self.start()
        client = self.client(program)
        before, inodes = client.state(), self.inodes()
        for line, message in (("set power_saving=yes", "power_saving is on or off, and not yes"), ("set power_saving=1", "power_saving is on or off"),
                              ("set power_saving=", "power_saving is on or off"), ("set power_saving", "power_saving is on or off"),
                              ("set power_saving=on power_saving=off", "power_saving is there more than once"),
                              ("set power_saving=on gain=100", "from 0 to 76 dB"), ("set power_saving_there=1", "What can be: .* ppm and power_saving")):
            with self.subTest(line=line):
                self.assertRegex(client.ask(line), f"^error .*{message}")
        self.assertEqual(client.state("set power_saving=off"), before)
        self.assertEqual((client.state(), self.inodes()), (before, inodes))
        self.assertEqual(self.stop(program).count("streams"), 1)

    def test_not_possible(self):
        """It says so before anything stops for it, also in the wide stream. Off is always possible"""
        both = "set power_saving=on correct=fixed ppm=1"
        for bands, line, options, environment, message in (
                (True, "set power_saving=on", (), dict(STAND_IN_FPGA="first"), MISSING), (False, "set power_saving=on", (), dict(STAND_IN_FPGA="first"), MISSING),
                (True, "set power_saving=on", (), dict(STAND_IN_FPGA="wasteful"), MISSING), (False, "set power_saving=on", (), dict(STAND_IN_FPGA="wasteful"), MISSING),
                (True, "set power_saving=on", (), dict(STAND_IN_FPGA="uncorrected"), MISSING),
                (False, "set power_saving=on mode=bands", (), dict(STAND_IN_FPGA="none"), MISSING), (True, both, (), dict(STAND_IN_FPGA="first"), MISSING),
                (True, both, (), dict(STAND_IN_FPGA="uncorrected"), "has no correction of the clock of version 1,"),
                (False, both, ("--rate", "1e6"), dict(STAND_IN_FPGA="first"), "only for --rate 61.44e6"),
                (False, "set power_saving=on", (), dict(STAND_IN_REFUSE="get_user_settings_iface"), "has no way to the registers")):
            with self.subTest(line=line, bands=bands, **environment):
                program = self.start(*options, bands=bands, **environment)
                client = self.client(program)
                before, inodes = client.state(), self.inodes()
                self.assertRegex(client.ask(line), f"^error .*({message})")
                state = client.state("set power_saving=off")
                self.assertEqual((self.look(state), self.inodes()), (("off", "0"), inodes))
                there = {"correct_there", "power_saving_there", "bands_on_b_there"}
                self.assertEqual({key: state[key] for key in set(state) - there}, {key: before[key] for key in set(before) - there})
                self.assertEqual(self.stop(program).count("streams"), 1)

    def test_no_answer(self):
        """The wide stream does not need the registers, so it begins without an answer about the image. The program looks again when somebody wants to save power"""
        for line, expected in (("set power_saving=on", "on"), ("set center=1590e6", "off")):
            with self.subTest(line=line):
                program = self.start(bands=False, STAND_IN_REFUSE="peek64 1 1")
                client = self.client(program)
                self.assertEqual(self.look(client.state()), ("off", None))
                self.assertEqual(self.look(client.state(line)), (expected, "1"))
                self.stop(program)

    # ------------------------------------------------------------ on and off

    def test_on_and_off(self):
        """A change needs new rings, and the same again does not. At the end nothing is left on"""
        program = self.with_log()
        client = self.client(program)
        inodes = self.inodes()
        state = client.state("set power_saving=on")
        self.assertEqual((state["number"], self.look(state)), ("2", ("on", "1")))
        self.assertFalse(set(inodes) & set(self.inodes()))
        self.assertEqual(client.state("set power_saving=on gain=20")["number"], "2")
        self.assertEqual(self.look(client.state("set center=1590e6")), ("on", "1"))
        self.assertEqual(self.look(client.state("set power_saving=off")), ("off", "1"))
        self.assertEqual(self.look(client.state("set power_saving=on center=1582.5e6")), ("on", "1"))
        output = self.stop(program)
        self.check_bands(CENTERS)
        on = ["saving on", "channelizer on", "saving off"]
        self.assertEqual(self.switched(output), ["channelizer on", *on, *on, "channelizer on", *on])
        self.assertEqual(re.findall("\npower saving: (.*)", output), ["on", "on", "off", "on"])
        self.assertEqual(self.log.read_text(), "")      # The correction has nothing to do with it

    def test_with_the_correction(self):
        """Both are in one register, and neither changes the other one"""
        program = self.with_log("--power-saving", "on")
        client = self.client(program)
        for line, expected in (("set correct=fixed ppm=-0.73", ("fixed", "on")), ("set ppm=0.5", ("fixed", "on")), ("set power_saving=off", ("fixed", "off")),
                               ("set power_saving=on correct=off", ("off", "on")), ("set correct=gps", ("gps", "on"))):
            state = client.state(line)
            self.assertEqual((state["correct"], state["power_saving"]), expected)
        self.until(lambda text: text.rpartition("$run")[2].count("$pps") >= 5)
        output = self.stop(program)
        both = ["saving on", "correction on", "channelizer on", "correction off", "saving off"]
        self.assertEqual(self.switched(output), ["saving on", "channelizer on", "saving off", *both, *both, "correction on", "channelizer on", "correction off",
                                                 "saving on", "channelizer on", "saving off", *both])
        logs = read_logs(self.log)
        self.assertEqual([(log.changes[0].ppm, log.end) for log in logs], [(-0.73, "stopped"), (0.5, "stopped"), (0.5, "stopped"), (0, "stopped")])
        for log in logs:
            self.assertEqual([change.step for change in log.changes], [resampler_step(change.ppm) for change in log.changes])

    def test_wide(self):
        """The same there, as it saves power there too. When the mode changes it stays as it is"""
        program = self.start(bands=False)
        client = self.client(program)
        inodes = self.inodes()
        self.assertEqual(self.look(client.state()), ("off", "1"))
        state = client.state("set power_saving=on gain=20")
        self.assertEqual((state["number"], state["gain"], state["correct_there"], self.look(state)), ("2", "20", "1", ("on", "1")))
        self.assertFalse(set(inodes) & set(self.inodes()))
        # The correction is only for later, so the samples go on
        for line in ("set power_saving=on", "set correct=fixed ppm=1", "set correct=off"):
            state = client.state(line)
            self.assertEqual((state["number"], self.look(state)), ("2", ("on", "1")))
        for number, (line, expected) in enumerate((("set mode=bands", "on"), ("set mode=wide", "on"), ("set power_saving=off", "off"), ("set mode=bands", "off"),
                                                   ("set mode=wide power_saving=on", "on")), 3):
            state = client.state(line)
            self.assertEqual((state["number"], self.look(state)), (str(number), (expected, "1")))
        output = self.stop(program)
        self.check_wide(USUAL)
        on = ["saving on", "saving off"]
        self.assertEqual(self.switched(output), [*on, "saving on", "channelizer on", "saving off", *on, "channelizer on", *on])
        self.assertEqual(re.findall("\npower saving: (.*)", output), ["on", "on", "on", "off", "on"])

    def test_radio_refuses(self):
        """Then it is opened again. Power saving is as before, and the program knows again whether the image can do it"""
        for bands in (True, False):
            for first, second in (("on", "off"), ("off", "on")):
                with self.subTest(bands=bands, first=first):
                    program = self.start(bands=bands, STAND_IN_REFUSE="set_rx_freq 3 3")
                    client = self.client(program)
                    before = client.state(f"set power_saving={first} center=1590e6")
                    self.assertRegex(client.ask(f"set power_saving={second} center=1582.5e6"), "^error .*set_rx_freq was refused")
                    self.assertEqual({**client.state(), "number": ""}, {**before, "number": ""})
                    self.assertEqual(client.state(f"set power_saving={second}")["power_saving"], second)    # and the next change works
                    switched = [each for each in self.switched(self.stop(program, problems="set_rx_freq was refused")) if each != "channelizer on"]
                    self.assertEqual(switched, ["saving on", "saving off"] * (1 if second == "on" else 2))


class Registers(unittest.TestCase):
    """The register that switches it in the stand-in is as the document of clock_correction says"""

    def test_switch(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        program = str(Path(folder.name) / "registers")
        source = control.FOLDER / "stand_in"
        subprocess.run(["g++", "-std=c++17", "-o", program, source / "registers_1_0.cpp", source / "clock_correction_1_0.cpp"], check=True)
        wrong = "write 113 0 write 114 0 "      # a step that is not allowed
        for image, commands, expected in (
                ("", "", 0x200), ("", "write 112 2", 0x300), ("", "write 112 3", 0x301), ("", "write 112 3 write 112 1", 0x201), ("", "write 112 3 write 112 2", 0x300),
                ("", "write 112 3 write 112 0", 0x200), ("", "write 112 1 write 112 3", 0x301), ("", "write 112 4294967294", 0x300),
                # Neither of both while a stream runs, and no flag if nothing would change
                ("", "run 1 write 112 2", 0x220), ("", "write 112 2 run 1 write 112 1", 0x320), ("", "write 112 1 run 1 write 112 2", 0x221),
                ("", "write 112 3 run 1 write 112 3", 0x301),
                # Neither with such a step, but power saving does not need one
                ("", wrong + "write 112 3", 0x204), ("", wrong + "write 112 2", 0x300), ("", wrong + "write 112 2 write 112 1", 0x304),
                ("", wrong + "run 1 write 112 3", 0x224), ("", "write 112 1 " + wrong + "write 112 3", 0x205), ("", "write 112 3 " + wrong + "write 112 2", 0x300),
                # An image that was made without it
                ("wasteful", "", 0), ("wasteful", "write 112 2", 0x20), ("wasteful", "write 112 3", 0x20), ("wasteful", "write 112 1", 1),
                ("wasteful", "write 112 1 write 112 3", 0x21),
                # Version 1.0 does not know these bits
                ("first", "", 0), ("first", "write 112 2", 0), ("first", "write 112 3", 1), ("first", "run 1 write 112 2", 0)):
            with self.subTest(image=image, commands=commands):
                commands = f"write 113 0 write 114 {1 << 24} {commands} read 113 read 112"      # At first the step is 1
                output = subprocess.run([program, "0 0.5", image], input=commands, stdout=subprocess.PIPE, text=True, check=True, timeout=20).stdout
                state, version = (int(line) for line in output.splitlines() if line.isdigit())
                self.assertEqual((state & 0xFFFF, version), (expected, 0x434C4B43 << 32 | 1 << 16 | (image != "first")))


if __name__ == "__main__":
    unittest.main()
