# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The sensors of the radio and the version of its FPGA, over the control socket and on the screen. The radio is the stand-in for UHD"""
import contextlib
import os
import signal
import subprocess
import time
import unittest
from pathlib import Path
from typing import Callable

from dsp_coproc_python.fpga_version_1_0 import FpgaVersion
from software.usrp_source.test_control_1_0 import PATIENCE, Client, Program

TEXT = "v1.2.3-4-g89abcdef-dirty\ncommit 89abcdef0123456789abcdef0123456789abcdef, with changes\nmade 2026-12-28 12:34:56 UTC by hand\n100 % = all\n"
FPGA = {"fpga": 47.25, "fpga_lowest": 35.25, "fpga_highest": 52.25, "vccint": 1.0, "vccint_lowest": 0.99, "vccint_highest": 1.01,
        "vccaux": 1.8, "vccaux_lowest": 1.79, "vccaux_highest": 1.81, "vccbram": 1.0, "vccbram_lowest": 0.99, "vccbram_highest": 1.01}


def contents(file: Path, text: str = TEXT, date: int = 2026 << 16 | 28 << 8 | 12) -> str:
    """A file as from vivado/fpga_version.tcl. Returns its name"""
    words = [date, ("with changes" in text) << 28 | 12 << 16 | 34 << 8 | 56, 1 << 16 | 2 << 8 | 3, 0, 0x89ABCDEF] + [0] * 251
    data = text.encode("latin-1").ljust(1024, b"\0")
    words += [int.from_bytes(data[n:n + 4], "little") for n in range(0, 1024, 4)]
    file.write_text("".join(f"{word:08X}\n" for word in words))
    return str(file)


class Sensors(Program):
    def contents(self, *text, name: str = "version.mem", **others) -> str:
        return contents(self.folder / name, *text, **others)

    def ask(self, client: Client, line: str) -> dict:
        answer = client.ask(line)
        self.assertRegex(answer, "^ok( |$)")
        return dict(word.split("=", 1) for word in answer.split()[1:])

    def until(self, client: Client, line: str, true: Callable, seconds: float = PATIENCE) -> dict:
        end = time.monotonic() + seconds
        while not true(answer := self.ask(client, line)):
            self.assertLess(time.monotonic(), end, answer)
            time.sleep(0.01)
        return answer

    def check_fpga(self, answer: dict) -> None:
        for name, value in FPGA.items():
            self.assertAlmostEqual(float(answer[name]), value, delta=0.07 if name.startswith("fpga") else 0.0005)      # 12 bits of 504 degrees, or of 3 V
        self.assertTrue(0 <= float(answer["fpga_age"]) < PATIENCE)

    def test_all(self):
        file = self.contents()
        for kind in ("", "late "):
            with self.subTest(kind=kind):
                program = self.start(STAND_IN_SENSORS="38.5 47.25", STAND_IN_VERSION=kind + file)
                client = self.client(program)
                self.until(client, "version", lambda answer: "text" in answer)
                self.assertEqual(FpgaVersion.from_answer(client.ask("version")), FpgaVersion.from_file(file))
                self.assertEqual(FpgaVersion.from_answer(client.ask("version")).text, TEXT.rstrip("\n"))
                answer = self.until(client, "sensors", lambda answer: "radio" in answer and "fpga" in answer)
                self.assertEqual(set(answer), {"opened", "radio_there", "radio", "radio_age", "fpga_there", "fpga_age", *FPGA})
                self.assertEqual([answer[name] for name in ("opened", "radio_there", "radio", "fpga_there")], ["1", "1", "38.50", "1"])
                self.check_fpga(answer)
                self.assertRegex(client.ask("sensors now"), "^error this is neither state nor set .* nor sensors nor version$")
                output = self.stop(program)
                self.assertEqual(output.count("\nimage of the FPGA: v1.2.3-4-g89abcdef-dirty, made 2026-12-28 12:34 UTC\n"), 1)
                self.assertRegex(output, r"dB; radio chip 38\.5 C, FPGA 47\.[23] C\n")

    def test_radios_without_it(self):
        """Then nothing is said about it. The second one is a radio with an image from before there was this"""
        for sensors, there in (("", "0"), ("38.5", "1")):
            with self.subTest(sensors=sensors):
                program = self.start(STAND_IN_SENSORS=sensors)
                client = self.client(program)
                answer = self.until(client, "sensors", lambda answer: "fpga_there" in answer)
                self.assertEqual([answer.get(name) for name in ("radio_there", "radio", "fpga_there", "fpga")], [there, "38.50" if sensors else None, "0", None])
                self.assertEqual(client.ask("version"), "ok there=0")
                output = self.stop(program)
                self.assertNotIn("FPGA:", output)
                self.assertRegex(output, r"dB; radio chip 38\.5 C\n" if sensors else r"dB\n")

    def test_wide_stream(self):
        """With --control the registers can be read. If that is not possible, it is as if they were not there. Without it, only the radio chip says something"""
        file = self.contents()
        for environment, there in (({}, "1"), ({"STAND_IN_REFUSE": "get_user_settings_iface"}, "0")):
            with self.subTest(there=there):
                program = self.start("--rate", "1e6", bands=False, STAND_IN_SENSORS="38.5 47.25", STAND_IN_VERSION=file, **environment)
                client = self.client(program)
                self.assertEqual(self.until(client, "sensors", lambda answer: "fpga_there" in answer)["fpga_there"], there)
                self.assertEqual(self.ask(client, "version")["there"], there)
                self.stop(program)
        program = subprocess.Popen([self.program, "--ring", str(self.ring), "--memory", str(self.memory), "--bytes", str(1 << 20), "--rate", "1e6", "--report", "0.1"],
                                   text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env={"STAND_IN_SENSORS": "38.5 47.25", "STAND_IN_VERSION": file})
        self.addCleanup(program.communicate)
        self.addCleanup(program.kill)
        said = self.hear(program, "radio chip")
        program.send_signal(signal.SIGTERM)
        output, problems = program.communicate(timeout=PATIENCE)
        self.assertEqual((program.returncode, problems), (0, ""))
        output = said + output
        self.assertRegex(output, r"dB; radio chip 38\.5 C\n")
        self.assertNotIn("FPGA", output)

    def test_strange_versions(self):
        """An image that was made without the script, and contents that mean nothing. What is on the screen stays one line"""
        for text, date, line in (("", 0, "it does not say which version it is"), ("x" * 1024, 2026 << 16 | 1 << 8 | 13, "x" * 200),
                                 ("\x1b[2J\xe4\x7f b\nc", 0xFFFFFFFF, "?[2J?? b"), (" % \r\n", 0, " % ?")):
            with self.subTest(line=line):
                file = self.contents(text, date=date)
                program = self.start(STAND_IN_VERSION=file)
                client = self.client(program)
                self.until(client, "version", lambda answer: "commit" in answer)
                answer = client.ask("version")
                self.assertTrue(answer.isascii() and answer.isprintable())
                self.assertLess(len(answer), 4000)
                self.assertEqual(FpgaVersion.from_answer(answer), FpgaVersion.from_file(file))
                self.assertIn(f"\nimage of the FPGA: {line}\n", self.stop(program))

    def test_values_that_are_none(self):
        """The block is there, but what it says cannot be. One line on the screen is enough for that"""
        for sensors, message in (("193.7 47.25 zeros", "0000000000000000 is no measurement"), ("38.5 47.25 ones", "ffffffffffffffff is no measurement"),
                                 ("-70 47.25 early", "they have measured nothing new")):
            with self.subTest(sensors=sensors):
                program = self.start(STAND_IN_SENSORS=sensors)
                client = self.client(program)
                if sensors[0] != "3":
                    self.assertIn("how warm the radio chip is: it says", program.stderr.readline())
                self.assertIn(f"what the sensors in the FPGA of the radio say: {message}\n", program.stderr.readline())     # That comes behind it
                answer = self.ask(client, "sensors")
                self.assertEqual(answer.get("radio"), "38.50" if sensors[0] == "3" else None)
                self.assertEqual((answer["fpga_there"], [name for name in answer if name in FPGA or name.endswith("_age")]),
                                 ("1", ["radio_age"] if sensors[0] == "3" else []))
                program.send_signal(signal.SIGTERM)
                output, problems = program.communicate(timeout=PATIENCE)
                self.assertEqual((program.returncode, problems), (0, ""))
                self.assertNotRegex(output, "FPGA [0-9]" if sensors[0] == "3" else "radio chip|FPGA [0-9]")

    def test_it_stops_measuring(self):
        """What does not change any more is old, and nobody gets it. The temperature of the radio chip goes on"""
        program = self.start(STAND_IN_SENSORS="38.5 47.25 still 2")
        client = self.client(program)
        self.check_fpga(self.until(client, "sensors", lambda answer: "fpga" in answer))
        answer = self.until(client, "sensors", lambda answer: "fpga" not in answer)
        self.assertEqual((answer["fpga_there"], answer["radio"]), ("1", "38.50"))
        self.stop(program, problems="what the sensors in the FPGA of the radio say: they have measured nothing new\n")

    def stop(self, program: subprocess.Popen, code: int = 0, problems: str = "", opened: int = 1) -> str:
        """problems: a part of the only line on stderr. opened: how often the radio was, as far as the output has not been read"""
        program.send_signal(signal.SIGTERM)
        output, errors = program.communicate(timeout=PATIENCE)
        self.assertEqual(program.returncode, code, output + errors)
        self.assertEqual(errors.count("\n"), bool(problems), errors)
        self.assertIn(problems, errors)
        self.assertNotIn("too early", output)
        self.assertNotIn("the samples wait for", output)
        self.assertEqual(output.count("master_clock_rate"), opened)
        return output

    def test_errors(self):
        """The samples go on, the value is not there, and the next try brings it back. The others are not concerned"""
        file = self.contents()
        for name, calls, gone, line, back in (("get_rx_sensor", "2 2", "radio", "sensors", "how warm the radio chip is"),
                                              ("read_sensors", "3 3", "fpga", "sensors", "what the sensors in the FPGA of the radio say"),
                                              ("read_version", "9 9", "text", "version", "which version of its image the FPGA of the radio has")):
            with self.subTest(name=name):
                program = self.start(STAND_IN_SENSORS="38.5 47.25", STAND_IN_VERSION=file, STAND_IN_REFUSE=f"{name} {calls}")
                client = self.client(program)
                self.until(client, "sensors", lambda answer: "radio" in answer and "fpga" in answer)
                if name != "read_version":      # That is only read once, so there it is the first time
                    self.until(client, line, lambda answer, gone=gone: gone in answer)
                self.until(client, line, lambda answer, gone=gone: gone not in answer)
                self.assertEqual("fpga" in self.ask(client, "sensors"), gone != "fpga")
                self.assertEqual("radio" in self.ask(client, "sensors"), gone != "radio")
                ring = self.open("ring-0")
                ring.wait(ring.written + 100000, PATIENCE)
                self.until(client, line, lambda answer, gone=gone: gone in answer)
                self.stop(program, problems=f"it is not known now {back}: ")

    def test_other_settings(self):
        """While the clock of the radio changes, nobody asks for a word of the version or for a temperature: the stand-in says so if somebody does"""
        file = self.contents()
        for slow in ("read_version 20", "set_rx_freq 30", "get_rx_sensor 100"):
            with self.subTest(slow=slow):
                program = self.start(STAND_IN_SENSORS="38.5 47.25", STAND_IN_VERSION=file, STAND_IN_SLOW=slow)
                client = self.client(program)
                for n in range(25):
                    self.assertEqual(client.state(f"set center={1000 + n}e6")["number"], str(n + 2))
                self.until(client, "version", lambda answer: "text" in answer)
                self.assertEqual(FpgaVersion.from_answer(client.ask("version")), FpgaVersion.from_file(file))
                self.check_fpga(self.until(client, "sensors", lambda answer: "fpga" in answer and "radio" in answer))
                self.assertEqual(self.ask(client, "sensors")["opened"], "1")
                self.stop(program)

    def test_radio_is_opened_again(self):
        """After settings that it has refused. There can be another image in it, or one that says nothing"""
        first, second = self.contents(), self.contents("v7\n", name="second.mem")
        for then, slow in ((second, "x"), (second, f"read_version {self.hold}"), ("/nowhere", "x")):
            with self.subTest(then=then, slow=slow):
                self.hold.write_text("")
                program = self.start(STAND_IN_SENSORS="38.5 47.25", STAND_IN_VERSION=f"{first};{then}", STAND_IN_REFUSE="set_rx_freq 2 2", STAND_IN_SLOW=slow)
                client = self.client(program)
                if slow == "x":
                    self.until(client, "version", lambda answer: "text" in answer)
                client.send("set center=1e9")
                self.hold.write_text("50")      # The first version needs 2 s from now on, which is too long for it
                self.assertIn("set_rx_freq was refused", client.hear())
                self.until(client, "sensors", lambda answer: answer["opened"] == "2" and "radio" in answer and "fpga" in answer)
                self.assertEqual(FpgaVersion.from_answer(client.ask("version")), FpgaVersion.from_file(second) if then == second else None)
                output = self.stop(program, problems="the old settings again", opened=2)
                self.assertEqual([line[19:] for line in output.splitlines() if line.startswith("image of the FPGA: ")],
                                 ["v1.2.3-4-g89abcdef-dirty, made 2026-12-28 12:34 UTC"] * (slow == "x") + ["v7, made 2026-12-28 12:34 UTC"] * (then == second))

    def test_radio_that_does_not_come_back(self):
        """There is no radio any more then, and nothing asks for one"""
        program = self.start(STAND_IN_SENSORS="38.5 47.25", STAND_IN_VERSION=self.contents(), STAND_IN_REFUSE="set_rx_freq 2 9", STAND_IN_SLOW="read_version 20")
        client = self.client(program)
        self.assertEqual(client.ask("set center=1e9"), "error the program with the radio ends")
        output, problems = program.communicate(timeout=PATIENCE)
        self.assertEqual(program.returncode, 1)
        self.assertIn("set_rx_freq was refused", problems)
        self.assertNotIn("too early", output)

    def test_nobody_waits(self):
        """A radio that takes long for an answer: the samples go on, the socket says what is known, and the program ends when it is told to. The lines about the state
        need a register too"""
        for name in ("read_version", "get_rx_sensor", "read_sensors"):
            with self.subTest(name=name):
                self.hold.write_text("")
                program = self.start("--report", "0.05", STAND_IN_SENSORS="38.5 47.25", STAND_IN_VERSION=self.contents(), STAND_IN_SLOW=f"{name} {self.hold}")
                client = self.client(program)
                self.hear(program, f"{name} takes long")
                ring = self.open("ring-0")
                for line in ("sensors", "version", "state", "set gain=20"):
                    self.assertRegex(client.ask(line), "^ok ")
                ring.wait(ring.written + 1000000, PATIENCE)
                self.hold.write_text("1500")        # Only now it goes on, and not with all of the words that are left
                begin = time.monotonic()
                self.stop(program, opened=0)
                self.assertLess(time.monotonic() - begin, 5)

    def test_nobody_reads_the_problems(self):
        """As when a terminal stands still: the other sensors go on, and the program ends when it is told to"""
        reader, writer = os.pipe()
        self.addCleanup(os.close, reader)
        os.set_blocking(writer, False)
        with contextlib.suppress(BlockingIOError):
            while True:
                os.write(writer, b"x" * 4096)
        os.set_blocking(writer, True)
        program = self.start(stderr=writer, STAND_IN_SENSORS="38.5 47.25", STAND_IN_REFUSE="get_rx_sensor 1 1")
        os.close(writer)
        client = self.client(program)
        self.until(client, "sensors", lambda answer: "fpga" in answer)
        self.assertNotIn("radio", self.ask(client, "sensors"))      # So this was the first round, and not one 5 s later
        program.send_signal(signal.SIGTERM)
        self.assertEqual(program.wait(10), 0)

    def test_radio_that_is_unplugged(self):
        program = self.start(STAND_IN_SENSORS="38.5 47.25", STAND_IN_VERSION=self.contents(), STAND_IN_EVENTS="384000000 usb 0", STAND_IN_CLOCK="0 0 6 gone 9999")
        output, problems = program.communicate(timeout=PATIENCE)
        self.assertEqual(program.returncode, 1, output)
        self.assertIn("cannot receive samples: the cable is not there any more", problems)
        self.assertIn("stand-in for UHD: closed", output)


if __name__ == "__main__":
    unittest.main()
