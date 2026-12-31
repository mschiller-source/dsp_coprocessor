# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The correction of the clock, switched on and off over the control socket while samples come. The radio is the stand-in for UHD"""
import random
import re
import select
import signal
import subprocess
import threading
import time
import unittest

from dsp_coproc_python.clock_log_1_0 import FIRST_POSITION, PERIOD, oscillator_step, read_logs, resampler_step
from dsp_coproc_python.gnss.nmea_1_0 import sentence, sentences
from dsp_coproc_python.gnss.test_track_file_1_0 import nmea, points
from dsp_coproc_python.sample_ring_1_0 import FAILED, RUNS, Gap
from software.usrp_source import test_control_1_0 as control

CENTERS, PATIENCE, USUAL = control.CENTERS, control.PATIENCE, 1582.5e6
MOVED = [center + 7500000 for center in CENTERS]        # with the radio at 1590 MHz


class Switched(control.WithLog):
    def setUp(self):
        super().setUp()
        self.kept = self.folder / "ppm"

    def start(self, *options, clock: str = "-0.73 0.9", **environment) -> subprocess.Popen:
        """Without --correct. 0.9 s pass in each round of the correction, or in each question of --gps while it is off"""
        return super().start(*options, **{"STAND_IN_CLOCK": clock} | environment)

    def with_receiver(self, *options, clock: str = "-0.73 0.9", pace: int = 150, **environment) -> subprocess.Popen:
        """With --gps, which looks at the seconds of GPS all the time. pace: characters that the receiver says in 30 ms. For each 140 of them, the clock goes on by
        what `clock` says"""
        (self.folder / "sent").write_text(nmea(points()) * 60)
        return self.start("--gps", str(self.folder / "drive.nmea"), *options, clock=clock, STAND_IN_GPS=f"{pace} {self.folder / 'sent'}", **environment)

    def look(self, state: dict, *names) -> list:
        """What an answer says about the correction. None if it does not"""
        return [float(state[name]) if name in state and name not in ("correct", "gear") else state.get(name)
                for name in names or ("correct", "ppm", "gear", "gps_seconds")]

    def wait(self, client: control.Client, true) -> dict:
        """The first state for which this is true"""
        end = time.monotonic() + PATIENCE
        while not true(state := client.state()):
            self.assertLess(time.monotonic(), end, state)
            time.sleep(0.01)
        return state

    def check_starts(self, output: str, expected: list) -> list:
        """expected: (center of the radio, whether that was corrected) for each time that there were bands. The registers had the steps for that, the log has the
        corrected ones, and all of their numbers fit each other"""
        logs = read_logs(self.log) if self.log.exists() else []
        self.assertEqual([(log.center, log.end) for log in logs], [(center, "stopped") for center, corrected in expected if corrected])
        found = [int(step, 16) for step in re.findall("register (?:98|100|102) is ([0-9a-f]+)", output)]
        rest = iter(logs)
        errors = [next(rest).changes[0].ppm if corrected else 0 for _, corrected in expected]
        self.assertEqual([found[n:n + 3] for n in range(0, len(found), 3)],
                         [[oscillator_step(center, band + center - USUAL, ppm) for band in CENTERS] for (center, _), ppm in zip(expected, errors)])
        for log in logs:
            self.assertEqual(log.changes[0][:2], (0, FIRST_POSITION))
            self.assertEqual([change.step for change in log.changes], [resampler_step(change.ppm) for change in log.changes])
            self.assertEqual((log.first or 0) % PERIOD, 0)
        self.assertEqual(output.count("correction of the clock: on"), len(logs))
        return logs

    # ------------------------------------------------------------ what it says

    def test_state(self):
        """Without --correct it is off. Whether the radio can do it is known in the wide stream too, but not if the radio does not answer to that"""
        for bands, options, environment, there in ((True, (), {}, "1"), (True, (), dict(STAND_IN_FPGA="uncorrected"), "0"), (True, (), dict(STAND_IN_FPGA="left"), "1"),
                                                   (False, (), {}, "1"), (False, (), dict(STAND_IN_FPGA="none"), "0"), (False, (), dict(STAND_IN_FPGA="uncorrected"), "0"),
                                                   (False, (), dict(STAND_IN_REFUSE="peek64 1 1"), None), (False, ("--rate", "1e6"), {}, "0")):
            with self.subTest(bands=bands, options=options, **environment):
                program = self.start(*options, bands=bands, **environment)
                state = self.client(program).state()
                self.assertEqual((state["correct"], state.get("correct_there")), ("off", there))
                self.assertEqual({"ppm", "gear", "gps_seconds", "known_ppm", "known_seconds"} & set(state), set())
                output = self.stop(program)
                self.assertEqual("correction off" in output, environment.get("STAND_IN_FPGA") == "left")
                self.assertNotIn("correction on", output)

    def test_refused_lines(self):
        """Each has one line as an answer, and nothing has changed"""
        program = self.start("--correction-log", str(self.log))
        client = self.client(program)
        before, inodes = client.state(), self.inodes()
        for line, message in (("set correct=on", "correct is off, gps or fixed, and not on"), ("set correct=", "off, gps or fixed"), ("set correct", "off, gps or fixed"),
                              ("set correct=gps correct=off", "correct is there more than once"), ("set correct=off ppm=1", "does not go together with correct=off"),
                              ("set ppm=1 gain=20", "and that is off"), ("set correct=fixed", "nobody knows yet how wrong the oscillator is"),
                              ("set correct=fixed ppm=50.1", "ppm can be from -50 to 50, and not 50.1"), ("set correct=gps ppm=x", "is no number for ppm"),
                              ("set correct=fixed ppm=1 gain=100", "from 0 to 76 dB"), ("set correct=fixed ppm=1 band0=1", "is not inside the wide stream")):
            with self.subTest(line=line):
                answer = client.ask(line)
                self.assertRegex(answer, "^error ")
                self.assertIn(message, answer)
        self.assertEqual((client.state(), self.inodes()), (before, inodes))
        self.assertEqual(client.state("set correct=off"), before)
        output = self.stop(program)
        self.assertEqual((output.count("streams"), self.log.read_text()), (1, ""))

    def test_not_possible(self):
        """It says so before anything stops for it, also in the wide stream"""
        no_block, no_receiver = "has no correction of the clock of version 1", "has no registers for a GPS receiver"
        for bands, line, options, environment, message, there in (
                (True, "set correct=gps", (), dict(STAND_IN_FPGA="uncorrected"), no_block, "0"), (False, "set correct=gps", (), dict(STAND_IN_FPGA="none"), no_block, "0"),
                (False, "set correct=fixed ppm=1", (), dict(STAND_IN_FPGA="uncorrected"), no_block, "0"),
                (True, "set correct=gps", (), dict(STAND_IN_FPGA="old"), no_receiver, "1"),
                (False, "set correct=gps ppm=1", (), dict(STAND_IN_FPGA="old"), no_receiver, "1"),
                (False, "set correct=gps mode=bands", (), dict(STAND_IN_FPGA="old"), no_receiver, "1"),
                (False, "set correct=gps", ("--rate", "1e6"), {}, "only for --rate 61.44e6", "0"),
                (False, "set correct=gps", (), dict(STAND_IN_REFUSE="get_user_settings_iface"), "has no way to the registers", "0")):
            with self.subTest(line=line, bands=bands, **environment):
                program = self.start(*options, bands=bands, **environment)
                client = self.client(program)
                before, inodes = client.state(), self.inodes()
                self.assertRegex(client.ask(line), f"^error .*({message})")
                state = client.state()
                self.assertEqual((state.pop("correct_there", None), self.inodes()), (there, inodes))
                state.pop("power_saving_there", None)   # Whoever looks for one sees all of them
                state.pop("bands_on_b_there", None)
                self.assertEqual(state, {key: value for key, value in before.items() if key not in ("correct_there", "power_saving_there", "bands_on_b_there")})
                self.assertEqual(self.stop(program).count("streams"), 1)
        program = self.start(bands=False, STAND_IN_REFUSE="peek64")     # Then nobody knows it
        client = self.client(program)
        self.assertIn("cannot read a register of the radio: peek64 was refused", client.ask("set correct=gps"))
        self.assertEqual((client.state()["correct"], "correct_there" in client.state(), client.state()["number"]), ("off", False, "1"))
        program.kill()

    # ------------------------------------------------------------ on and off

    def test_fixed(self):
        """Each change of the correction needs new rings. When it is off, the radio has the same steps as if it had never been on"""
        program = self.start("--correction-log", str(self.log))
        client = self.client(program)
        self.assertEqual(self.look(client.state("set correct=fixed ppm=-0.73")), ["fixed", -0.73, "fixed", 0])
        self.until(lambda text: text.count("$pps") >= 3)
        self.assertEqual(client.state("set correct=fixed")["number"], "2")      # That is so already
        self.assertEqual(client.state("set correct=fixed ppm=-0.73 gain=20")["number"], "2")
        state = client.state("set ppm=0.25")
        self.assertEqual((state["number"], *self.look(state)), ("3", "fixed", 0.25, "fixed", 0))
        state = client.state("set correct=off center=1590e6")
        self.assertEqual((state["number"], *self.look(state)), ("4", "off", None, None, None))
        self.assertIn("nobody knows yet", client.ask("set correct=fixed"))      # Somebody has said it, but it was not measured
        self.until(lambda text: text.count("$end") == 2)
        written = self.log.read_text()
        time.sleep(0.3)
        self.assertEqual(self.log.read_text(), written)
        client.state("set correct=fixed ppm=1")
        client.state("set correct=off")
        output = self.stop(program)
        logs = self.check_starts(output, [(USUAL, False), (USUAL, True), (USUAL, True), (1590e6, False), (1590e6, True), (1590e6, False)])
        self.assertEqual([[change.ppm for change in log.changes] for log in logs], [[-0.73], [0.25], [1]])
        self.check_bands(MOVED)
        off = ["channelizer on", "streams", "stopped", "channelizer off"]
        self.assertEqual(self.events(output), off + self.ON * 2 + off + self.ON + off[:3] + ["closed"])
        self.assertEqual(output.count("correction of the clock: off\n"), 2)

    def test_gps(self):
        """GPS finds the value, and it stays when that is fixed. After that it is off, and GPS begins with what it has said, in the slow gear"""
        program = self.start("--correction-log", str(self.log), clock="-0.0443 0.9")
        client = self.client(program)
        self.assertEqual(self.look(client.state("set correct=gps")), ["gps", 0, "fast", 0])
        self.assertIn("nobody knows yet", client.ask("set correct=fixed"))
        state = self.wait(client, lambda state: "known_ppm" in state)
        self.assertEqual(state["gear"], "fast")
        self.assertGreater(float(state["ppm"]), -0.0443 + 0.01)     # It is on its way
        state = client.state("set correct=fixed")
        self.assertAlmostEqual(self.look(state)[1], -0.0443, delta=0.004)
        self.assertGreater(self.look(state)[3], 9)
        self.assertEqual((state["ppm"], state["gps_seconds"], state["gear"]), (state["known_ppm"], state["known_seconds"], "fixed"))
        self.assertEqual(client.state("set correct=gps")["ppm"], state["ppm"])
        state = self.wait(client, lambda state: state["gear"] == "slow" and int(state["gps_seconds"]) >= 40)
        self.assertEqual(self.look(state, "known_ppm", "known_seconds"), self.look(state, "ppm", "gps_seconds"))
        off = client.state("set correct=off")
        self.assertEqual((off["known_ppm"], off["known_seconds"]), (state["known_ppm"], state["known_seconds"]))
        self.assertEqual(self.look(client.state("set correct=gps")), ["gps", float(off["known_ppm"]), "slow", float(off["known_seconds"])])
        self.until(lambda text: text.rpartition("$run")[2].count("$pps") >= 15)
        logs = self.check_starts(self.stop(program), [(USUAL, corrected) for corrected in (False, True, True, True, False, True)])
        self.assertEqual([change.ppm for change in logs[0].changes[:2]], [0, -0.002])
        self.assertEqual(len(logs[1].changes), 1)
        self.assertLess(max(abs(change.ppm + 0.0443) for change in logs[3].changes), 0.002)

    def test_fixed_stays(self):
        """Also if GPS has measured something else before"""
        program = self.start("--correction-log", str(self.log), clock="-0.0143 0.9")
        client = self.client(program)
        client.state("set correct=gps")
        self.wait(client, lambda state: int(state["gps_seconds"]) >= 30)
        state = client.state("set correct=fixed ppm=0.3")
        self.assertEqual(self.look(state), ["fixed", 0.3, "fixed", 0])
        self.assertAlmostEqual(float(state["known_ppm"]), -0.0143, delta=0.002)
        self.until(lambda text: text.rpartition("$run")[2].count("$pps") >= 5)
        self.assertEqual(self.look(client.state("set center=1590e6")), ["fixed", 0.3, "fixed", 0])
        logs = self.check_starts(self.stop(program), [(USUAL, False), (USUAL, True), (USUAL, True), (1590e6, True)])
        self.assertEqual([[change.ppm for change in log.changes] for log in logs[1:]], [[0.3]] * 2)

    def test_gps_after_a_fixed_value(self):
        """If GPS has never said anything, it begins with the value that was fixed, and says if that was wrong. What somebody says now counts more"""
        program = self.start("--correction-log", str(self.log))
        client = self.client(program)
        client.state("set correct=fixed ppm=-0.72")
        self.assertEqual(self.look(client.state("set correct=gps")), ["gps", -0.72, "slow", 0])
        self.assertEqual(self.look(client.state("set correct=off")), ["off", None, None, None])
        self.assertEqual(self.look(client.state("set correct=gps")), ["gps", 0, "fast", 0])     # What was off is not in use
        self.assertEqual(self.look(client.state("set correct=gps ppm=-0.73")), ["gps", -0.73, "slow", 0])
        self.assertEqual(self.look(self.wait(client, lambda state: "known_ppm" in state), "ppm", "known_ppm", "gps_seconds"), [-0.73, -0.73, 30])
        state = client.state("set ppm=-0.9")
        self.assertEqual(self.look(state, "ppm", "gear", "gps_seconds", "known_ppm"), [-0.9, "slow", 0, -0.73])
        self.wait(client, lambda state: state["gear"] == "fast")
        self.assertIn("the correction of the clock was wrong: -0.9000 ppm, and GPS says -0.7300", program.stderr.readline())
        logs = self.check_starts(self.stop(program), [(USUAL, corrected) for corrected in (False, True, True, False, True, True, True)])
        self.assertEqual([log.changes[0].ppm for log in logs], [-0.72, -0.72, 0, -0.73, -0.9])

    def test_log_of_the_receiver(self):
        """With --gps the program knows the value although nothing is corrected. So it is right from the first corrected sample on, and nothing moves after that"""
        program = self.with_receiver("--correction-log", str(self.log), clock="-0.7302 0.9")
        client = self.client(program)
        state = self.wait(client, lambda state: int(state.get("known_seconds", 0)) >= 60)
        self.assertEqual(self.look(state), ["off", None, None, None])
        self.assertAlmostEqual(float(state["known_ppm"]), -0.7302, delta=0.0009)
        state = client.state("set correct=gps")
        self.assertEqual(self.look(state)[::2], ["gps", "slow"])
        self.assertEqual(state["ppm"], state["known_ppm"])
        self.assertGreater(int(state["gps_seconds"]), 59)
        self.until(lambda text: text.count("$pps") >= 10)
        state = client.state("set correct=off")
        seconds = int(state["known_seconds"])
        self.wait(client, lambda state: int(state["known_seconds"]) > seconds or seconds >= 118)
        output = self.stop(program)
        self.assertRegex(self.lines(output)[1], r"^-0\.73\d\d ppm, slow, from ([6-9]|1\d)\d s of GPS$")     # It did not begin to count anew
        logs = self.check_starts(output, [(USUAL, False), (USUAL, True), (USUAL, False)])
        self.assertLess(max(abs(change.ppm + 0.7302) for change in logs[0].changes), 0.0009)

    def test_drift_without_the_bands(self):
        """In the wide stream, too, --gps goes on measuring. When the bands come back, the correction begins with the newest value, also if the radio refuses that
        the first time"""
        for said in (False, True):
            with self.subTest(said=said):
                self.log.unlink(missing_ok=True)
                program = self.with_receiver("--correction-log", str(self.log), clock="-0.7 0.9 70 error -0.8", STAND_IN_REFUSE="set_rx_freq 4 4")
                client = self.client(program)
                self.wait(client, lambda state: "known_ppm" in state)
                client.state("set correct=gps")
                self.assertAlmostEqual(float(client.state("set mode=wide")["ppm"]), -0.7, delta=0.002)
                if said:
                    client.state("set ppm=-0.75")
                state = self.wait(client, lambda state: abs(float(state["known_ppm"]) + 0.8) < 0.001)
                self.assertEqual(state["ppm"], "-0.75" if said else state["known_ppm"])
                self.assertIn("set_rx_freq was refused", client.ask("set mode=bands"))
                self.assertEqual(client.state()["ppm"], state["ppm"])
                self.assertEqual(client.state("set mode=bands")["ppm"], state["ppm"])
                self.until(lambda _: len(read_logs(self.log)) > 1)      # Another thread writes it
                self.assertEqual(read_logs(self.log)[1].changes[0].ppm, float(state["ppm"]))
                self.stop(program, problems="set_rx_freq was refused")

    # ------------------------------------------------------------ the wide stream

    def test_wide(self):
        """There the samples go on, and all of it is for the bands"""
        program = self.start("--correction-log", str(self.log), bands=False, STAND_IN_FPGA="left")
        client = self.client(program)
        ring = self.open("ring")
        state = client.state("set correct=fixed ppm=-0.7 gain=20")
        self.assertEqual((state["number"], state["correct_there"], state["gain"], *self.look(state)), ("1", "1", "20", "fixed", -0.7, "fixed", 0))
        self.assertEqual(self.look(client.state("set ppm=-0.71")), ["fixed", -0.71, "fixed", 0])
        self.assertEqual(self.look(client.state("set correct=gps")), ["gps", -0.71, "slow", 0])
        self.assertEqual(self.look(client.state("set correct=off")), ["off", None, None, None])
        self.assertEqual(self.look(client.state("set correct=gps ppm=-0.73")), ["gps", -0.73, "slow", 0])
        ring.wait(ring.written + 100000, PATIENCE)
        self.assertEqual((ring.state, client.state()["number"], self.log.read_text()), (RUNS, "1", ""))
        self.assertEqual(self.look(client.state("set mode=bands")), ["gps", -0.73, "slow", 0])
        self.until(lambda text: text.count("$pps") >= 3)
        client.state("set mode=wide")
        client.state("set correct=off")
        self.assertEqual(self.look(client.state("set mode=bands")), ["off", None, None, None])
        self.assertEqual(self.look(client.state("set mode=wide center=1590e6 correct=fixed ppm=2")), ["fixed", 2, "fixed", 0])
        output = self.stop(program)
        self.check_wide(1590e6)
        self.check_starts(output, [(USUAL, True), (USUAL, False)])
        for text in ("-0.7000 ppm, when the bands are switched on", "off", "+2.0000 ppm, when the bands are switched on"):
            self.assertIn(f"\ncorrection of the clock: {text}\n", output)

    def test_radio_is_opened_again(self):
        """There can be another image in its FPGA then, so the program looks again what that can do"""
        program = self.start(bands=False, STAND_IN_REFUSE="set_rx_freq 2 2")
        client = self.client(program)
        self.assertEqual(client.state("set correct=fixed ppm=1")["correct_there"], "1")
        self.assertRegex(client.ask("set center=1590e6"), "^error ")
        self.assertEqual((client.state().get("correct_there"), *self.look(client.state())), ("1", "fixed", 1, "fixed", 0))
        self.assertEqual(client.state("set mode=bands")["correct_there"], "1")
        self.stop(program, problems="set_rx_freq was refused")

    def test_wide_and_a_slow_radio(self):
        """The samples do not wait for the question whether the radio has registers for its receiver, and neither does the next packet for its answer"""
        program = self.start(bands=False, STAND_IN_SLOW=f"peek64 {self.hold}", STAND_IN_CARRIER="1577e6 -30")
        client = self.client(program)
        ring = self.open("ring")
        self.hold.touch()
        client.send("set correct=gps ppm=1")
        said = self.hear(program, "peek64 takes long")
        ring.wait(ring.written + 1000000, PATIENCE)
        self.assertEqual(select.select([client.socket], [], [], 0)[0], [])
        self.hold.unlink()
        self.assertRegex(client.hear(), "^ok .* correct=gps correct_there=1 ppm=1 ")
        self.stop(program, said=said)

    # ------------------------------------------------------------ what goes wrong

    def test_radio_refuses(self):
        """Then it is opened again, and all is as before: off, or on with the value from before. What GPS has said is still known"""
        for environment, message in ((dict(STAND_IN_REFUSE="set_rx_freq 3 3"), "set_rx_freq was refused"),
                                     (dict(STAND_IN_REFUSE="get_rx_stream 3 3"), "get_rx_stream was refused"),
                                     (dict(STAND_IN_REFUSE="issue_stream_cmd 5 5"), "cannot start the stream"),
                                     (dict(STAND_IN_EVENTS=";;0 timeout 0"), "the radio sends nothing")):
            for first, second in (("fixed", "off"), ("off", "fixed")):
                with self.subTest(first=first, **environment):
                    self.log.unlink(missing_ok=True)
                    program = self.start("--correction-log", str(self.log), **environment)
                    client = self.client(program)
                    lines = {"fixed": "set correct=fixed ppm=-0.7", "off": "set correct=off center=1590e6"}
                    before = client.state(lines[first])
                    self.assertRegex(client.ask(lines[second]), f"^error .*{message}")
                    after = client.state()
                    self.assertEqual({**after, "number": ""}, {**before, "number": ""})
                    self.assertEqual(client.state(lines[second])["correct"], second)    # and the next change works
                    output = self.stop(program, problems=message)
                    self.assertEqual(self.events(output)[-3:], ["channelizer off", "correction off", "closed"] if second == "fixed" else ["streams", "stopped", "closed"])
                    self.check_bands(MOVED)

    def test_value_is_refused(self):
        """Somebody says a value, but the radio does not take the new settings. Then GPS goes on from what it has measured, and not from that value"""
        program = self.start("--correct", "gps", clock="-0.73 0.9", STAND_IN_REFUSE="set_rx_freq 2 2")
        client = self.client(program)
        before = self.wait(client, lambda state: int(state["gps_seconds"]) >= 100 and state["gear"] == "slow")
        self.assertRegex(client.ask("set ppm=1"), "^error .*set_rx_freq was refused")
        after = client.state()
        self.assertEqual((after["correct"], after["gear"]), ("gps", "slow"))
        self.assertAlmostEqual(float(after["ppm"]), float(before["ppm"]), delta=0.001)
        self.assertGreaterEqual(int(after["gps_seconds"]), 100)
        self.stop(program, problems="set_rx_freq was refused")

    def test_step_is_refused(self):
        """With this rate, 50 ppm are too much for the FPGA"""
        program = self.start("--correction-log", str(self.log), STAND_IN_CHANGE="rate 0.024")
        client = self.client(program)
        self.assertIn("takes no step that is more than 50 ppm away from 1", client.ask("set correct=fixed ppm=50"))
        self.assertEqual(self.look(client.state()), ["off", None, None, None])
        self.assertEqual(self.look(client.state("set correct=fixed ppm=49")), ["fixed", 49, "fixed", 0])
        self.stop(program, problems="takes no step")

    def test_refused_with_the_receiver(self):
        """What GPS has said does not get lost when the radio is opened again, although its counters begin at 0"""
        program = self.with_receiver("--correction-log", str(self.log), STAND_IN_REFUSE="set_rx_freq 2 2")
        client = self.client(program)
        self.wait(client, lambda state: int(state.get("known_seconds", 0)) >= 40)
        self.assertRegex(client.ask("set correct=gps"), "^error .*set_rx_freq was refused")
        state = client.state()
        self.assertEqual(state["correct"], "off")
        self.assertGreaterEqual(int(state["known_seconds"]), 30)
        state = client.state("set correct=gps")
        self.assertEqual((state["ppm"], state["gear"]), (state["known_ppm"], "slow"))
        self.until(lambda text: text.count("$pps") >= 45)
        self.assertAlmostEqual(float(client.state()["ppm"]), -0.73, delta=0.001)
        self.stop(program, problems="set_rx_freq was refused")

    def test_fifo_is_full(self):
        """The program ends then, as with --correct"""
        program = self.start("--correction-log", str(self.log), clock="-0.73 0.9 30 fifo 0")
        self.client(program).state("set correct=fixed ppm=1")
        self.assertEqual(program.wait(PATIENCE), 1)
        self.assertEqual(program.stderr.read(), "usrp_source: the radio has stopped its channelizer, because a FIFO in the FPGA was full\n")
        self.assertEqual(self.open("ring-0").state, FAILED)

    def test_lost_blocks(self):
        """The packets have other numbers when it is on, and from them the program knows how many samples are missing. In each stream that is so"""
        lost = f"{8 * 3840} jump {5 * 3840}"
        program = self.start("--correction-log", str(self.log), STAND_IN_EVENTS=";".join([lost] * 4))
        client = self.client(program)
        for line in ("state", "set correct=fixed ppm=0.5", "set correct=off", "set correct=gps"):
            with self.subTest(line=line):
                client.state(line)
                ring = self.open("ring-0")
                ring.wait(20 * 1920, PATIENCE)
                self.assertEqual(ring.gaps(), [Gap(8 * 1920, 5 * 1920)])
        self.stop(program)

    def test_left_on(self):
        """By a program that was killed. This one switches it off at the beginning, and it can be switched on again"""
        program = self.start("--correction-log", str(self.log), STAND_IN_FPGA="left")
        client = self.client(program)
        self.assertEqual(client.state()["correct"], "off")
        client.state("set correct=fixed ppm=1")
        output = self.stop(program)
        self.check_starts(output, [(USUAL, False), (USUAL, True)])
        self.assertEqual(re.findall(r"stand-in for UHD: correction (\w+)\n", output), ["off", "on", "off"])

    # ------------------------------------------------------------ the file for the next start

    def content(self) -> list:
        """ppm and seconds"""
        (kind, ppm, seconds, _), = sentences(self.kept)
        self.assertEqual((kind, self.kept.read_text().count("\n")), ("ppm", 1))
        return [float(ppm), int(seconds)]

    def test_memory(self):
        """What is in the file is known from the beginning, and GPS begins with it. A new value gets into it, however often the correction is switched"""
        self.kept.write_text(before := sentence("ppm,-0.731,120,2026-12-29T10:03:11.250Z"))
        program = self.start("--correction-log", str(self.log), "--correction-memory", str(self.kept))
        client = self.client(program)
        self.assertEqual(self.look(client.state(), "correct", "ppm", "known_ppm", "known_seconds"), ["off", None, -0.731, 120])
        self.assertEqual(self.look(client.state("set correct=fixed")), ["fixed", -0.731, "fixed", 120])
        for _ in range(5):
            client.state("set correct=off")
            self.assertEqual(self.look(client.state("set correct=gps")), ["gps", -0.731, "slow", 120])
        self.assertEqual(self.kept.read_text(), before)     # Nothing was measured yet
        self.wait(client, lambda state: state["known_ppm"] != "-0.731")
        self.wait(client, lambda state: self.kept.read_text() != before)
        self.assertAlmostEqual(self.content()[0], -0.73, delta=0.0009)
        state = self.wait(client, lambda state: int(state["gps_seconds"]) >= 50)
        self.assertEqual(client.state("set correct=off")["known_seconds"], state["known_seconds"])
        output = self.stop(program)
        self.assertGreaterEqual(self.content()[1], 50)      # The last value is written at the end
        self.assertIn(f"-0.7310 ppm from {self.kept}, a mean of 120 s", output)
        self.assertEqual([file.name for file in self.folder.glob("ppm*")], ["ppm"])

    def test_memory_and_a_value(self):
        """What somebody has said at the start counts more than the file. But the file is there for when GPS is switched on again, also if there are no pulses"""
        self.kept.write_text(sentence("ppm,-0.731,120,2026-12-29T10:03:11.250Z"))
        program = self.start("--correct", "gps:-0.72", "--correction-memory", str(self.kept), clock="-0.73 0.9 0 lost 0")
        client = self.client(program)
        state = client.state()
        self.assertEqual(self.look(state) + self.look(state, "known_ppm", "known_seconds"), ["gps", -0.72, "slow", 0, -0.731, 120])
        client.state("set correct=off")
        self.assertEqual(self.look(client.state("set correct=gps")), ["gps", -0.731, "slow", 120])
        self.stop(program)

    def test_memory_while_it_is_off(self):
        """--gps measures, and that is also kept for the next start"""
        program = self.with_receiver("--correction-memory", str(self.kept))
        client = self.client(program)
        self.wait(client, lambda state: self.kept.exists())
        state = self.wait(client, lambda state: int(state["known_seconds"]) >= 60)
        self.assertEqual(state["correct"], "off")
        output = self.stop(program)
        self.assertGreaterEqual(self.content()[1], 60)
        self.assertAlmostEqual(self.content()[0], -0.73, delta=0.0009)
        self.assertIn(f"there is no value in {self.kept} yet", output)
        self.assertNotIn("correction on", output)

    def test_right_memory(self):
        """What was a mean of a long time counts until GPS has measured for 30 s"""
        self.kept.write_text(sentence("ppm,-0.7312,120,2026-12-29T10:03:11.250Z"))
        client = self.client(program := self.with_receiver("--correction-memory", str(self.kept)))
        state = self.wait(client, lambda state: state["known_seconds"] != "120")
        self.assertGreaterEqual(int(state["known_seconds"]), 30)
        self.assertAlmostEqual(float(state["known_ppm"]), -0.73, delta=0.0009)
        self.stop(program)

    def test_wrong_memory(self):
        """Of another radio. GPS says so soon, also while the correction is off"""
        self.kept.write_text(sentence("ppm,0.6,120,2026-12-29T10:03:11.250Z"))
        program = self.with_receiver("--correction-memory", str(self.kept), pace=50)
        state = self.wait(self.client(program), lambda state: float(state["known_ppm"]) < 0)
        self.assertLess(int(state["known_seconds"]), 30)
        self.assertAlmostEqual(float(state["known_ppm"]), -0.73, delta=0.004)
        self.stop(program)

    def test_options(self):
        """With --control both files can be for later. Not if the rate makes it impossible"""
        for options, bands in ((("--correct", "0.7", "--correction-memory", str(self.kept)), True), (("--correction-memory", str(self.kept)), False),
                               (("--correction-log", str(self.log)), False)):
            with self.subTest(options=options):
                program = self.start(*options, bands=bands)
                self.client(program)
                self.stop(program)
        for option in ("--correction-memory", "--correction-log"):
            program = self.start("--rate", "1e6", option, str(self.folder / "file"), bands=False)
            self.assertIn("--control with 61.44e6", program.communicate(timeout=PATIENCE)[1])
            self.assertEqual(program.returncode, 2)

    # ------------------------------------------------------------ often

    def test_often(self):
        """Many changes of all kinds, as fast as the program takes them. The log has all starts with the correction, and the last samples are right"""
        program = self.with_receiver("--correction-log", str(self.log), "--correction-memory", str(self.kept), clock="-0.0143 0.9")
        client, other, lines = self.client(program), self.client(program), []
        reader = threading.Thread(target=lines.extend, args=(program.stdout,))     # It says so much that it would have to wait for somebody who takes it
        reader.start()
        chance, center, wide, starts = random.Random(4), USUAL, False, [(USUAL, False)]
        state = client.state()
        for _ in range(120):
            words = [chance.choice(("correct=off", "correct=gps", "correct=fixed ppm=-0.01", "correct=fixed ppm=0.02", "correct=gps ppm=-0.0143", "correct=gps"))]
            words += [f"center={chance.choice((1582500000, 1590000000))}"] * (chance.random() < 0.3) + [f"gain={chance.randrange(70)}"] * (chance.random() < 0.3)
            words += [f"mode={chance.choice(('bands', 'bands', 'wide'))}"] * (chance.random() < 0.3)
            before, state = state, client.state("set " + " ".join(words))
            center, wide = float(state["center"]), state["mode"] == "wide"
            self.assertEqual(state["correct"], words[0].split()[0][8:])
            if "ppm" in words[0]:
                self.assertEqual(state["ppm"], words[0].partition("ppm=")[2])
            if state["number"] != before["number"] and not wide:
                starts.append((center, state["correct"] != "off"))
            self.assertEqual("ppm" in other.state(), state["correct"] != "off")
        if wide:
            client.state("set mode=bands correct=gps")
            starts.append((center, True))
        self.assertGreater(len(starts), 50)
        program.send_signal(signal.SIGTERM)
        reader.join(PATIENCE)
        output = self.check_end(program, "".join(lines), program.stderr.read(), program.wait(PATIENCE), "")
        logs = self.check_starts(output, starts)
        self.assertEqual(sum(log.first is None for log in logs), 0)
        self.check_bands([center - USUAL + band for band in CENTERS])

    def test_stopped_while_it_changes(self):
        for before, line in (("state", "set correct=fixed ppm=1"), ("set correct=fixed ppm=1", "set correct=off")):
            with self.subTest(line=line):
                self.log.unlink(missing_ok=True)
                program = self.start("--correction-log", str(self.log), STAND_IN_SLOW=f"get_rx_stream {self.hold}")
                client = self.client(program)
                client.state(before)
                self.hold.touch()
                client.send(line)
                said = self.hear(program, "takes long")
                program.send_signal(signal.SIGTERM)
                self.hold.unlink()
                self.assertEqual(client.hear(), "error the program with the radio ends")
                output = self.finish(program, said=said)
                self.assertEqual([log.end for log in read_logs(self.log)], ["stopped"])
                self.assertEqual(re.findall(r"stand-in for UHD: correction (\w+)\n", output), ["on", "off"])


if __name__ == "__main__":
    unittest.main()
