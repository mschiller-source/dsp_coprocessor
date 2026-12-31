# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The four connectors of the radio, chosen at the start or over the control socket. The radio is the stand-in for UHD, where each sample says which connector it
comes from, or where each connector receives a carrier of its own"""
import itertools
import json
import re
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Optional

import numpy as np

from dsp_coproc_python.clock_log_1_0 import PERIOD, read_logs
from dsp_coproc_python.sample_ring_1_0 import FAILED, Gap, connector_name, connector_names
from software.usrp_source import test_control_1_0 as control

NAMES = connector_names()       # A-TXRX, A-RX2, B-RX2, B-TXRX
CHANNELIZER, PATIENCE = control.CHANNELIZER, control.PATIENCE
WIDE_PACKET, BLOCK = 4080, CHANNELIZER.samples
LEFT_OUT = {"wide": 4 * WIDE_PACKET, "bands": 2 * BLOCK}    # after each start and each overflow of a connector TX/RX: at least 15360 samples of the radio
CARRIERS = {"A-TXRX": 1576e6, "A-RX2": 1578e6, "B-RX2": 1580e6, "B-TXRX": 1582e6}      # Hz: all of them are in band 0 too
LEVELS = {"A-TXRX": -20, "A-RX2": -23, "B-RX2": -26, "B-TXRX": -29}     # dB of full scale in the wide stream, with a gain of 50 dB
CARRIER = ",".join(f"{CARRIERS[name]:.0f} {LEVELS[name]} {name}" for name in NAMES)
ONLY_FROM_A = "error the FPGA of this radio makes the bands only from RF A. The wide stream works with this connector too, and the bands with another image: "
ONLY_FROM_A += "fpga= in --device"


def samples(connector: str, first: int, count: int) -> np.ndarray:
    """What the stand-in sends from this one"""
    numbers = np.arange(first, first + count, dtype=np.uint64) * 2654435761 + (NAMES.index(connector) - 1) % 4 * 2 ** 30
    return ((numbers % (1 << 32)).astype(np.uint32) | 1).view(np.int16).reshape(-1, 2)


def left_out(connector: str, mode: str) -> int:
    return LEFT_OUT[mode] if connector.endswith("TXRX") else 0


class Connector(control.WithLog):
    def check_end(self, program: subprocess.Popen, output: str, errors: str, code: int, problems: str) -> str:
        self.assertNotIn("RF B has no registers", output)
        return super().check_end(program, output, errors, code, problems)

    def rings(self, mode: str) -> list:
        return [self.open("ring")] if mode == "wide" else [self.open(f"ring-{n}") for n in range(3)]

    def look(self, state: dict) -> tuple:
        return state["mode"], state["connector"], state["antenna"], state["number"], state["busy"]

    def check_all(self, connector: str, mode: str, stream: int, gaps: Optional[list] = None, begin: Optional[int] = None) -> None:
        """Every sample of the last rings, from the first one on, is from this connector. stream: so many have come over USB. gaps: the first of them, and how many.
        begin: the first one in the rings, if not as always"""
        begin = left_out(connector, mode) if begin is None else begin
        expected = samples(connector, begin, stream - begin).copy()
        for first, count in gaps or []:
            expected[first - begin:first - begin + count] = 0
        rings, offset = self.rings(mode), 0
        for ring, count in zip(rings, CHANNELIZER.counts if mode == "bands" else [1]):
            size = BLOCK if mode == "bands" else 1
            self.assertEqual((connector_name(ring.connector), ring.written), (connector, (stream - begin) // size * count))
            self.assertLess(ring.written, ring.capacity)
            self.assertEqual(ring.gaps(), [Gap((first - begin) // size * count, length // size * count) for first, length in gaps or []])
            got = np.concatenate([ring.read(n, min(ring.repeat, ring.written - n)) for n in range(0, ring.written, ring.repeat)]).reshape(-1, 2)
            np.testing.assert_array_equal(got, expected.reshape(-1, size, 2)[:, offset:offset + count].reshape(-1, 2))
            offset += count

    def carrier(self, mode: str) -> tuple:
        """The connector of the newest samples in the rings, by its carrier. And how many dB it is stronger than with a gain of 50 dB, or None if there is none"""
        ring, count = self.rings(mode)[0], 1 << 14
        ring.wait(max(ring.written, 1) + 2 * count, PATIENCE)
        data = ring.read(ring.written - count, count).astype(float).reshape(-1, 2) / 32768
        power = np.abs(np.fft.fft((data[:, 0] + 1j * data[:, 1]) * np.hanning(count)) / (count / 2)) ** 2
        found = int(power.argmax())
        frequency = ring.center + np.fft.fftfreq(count, 1 / ring.rate)[found]
        name = min(NAMES, key=lambda each: abs(CARRIERS[each] - frequency))
        self.assertLess(abs(CARRIERS[name] - frequency), 10e3)
        near = np.arange(found - 3, found + 4) % count      # All of it, wherever it is between two of them
        level = 10 * np.log10(power[near].sum() / 1.5)
        return connector_name(ring.connector), name, round(level - LEVELS[name] - (6 if mode == "bands" else 0))

    # ------------------------------------------------------------ what it says

    def test_state(self):
        """Which one is chosen, which there are, what the image can do, and the names of the antennas"""
        for options, environment, expected in (
                ((), {}, ("A-RX2", "RX2", "1", None)), (("--antenna", "RX2"), {}, ("A-RX2", "RX2", "1", None)),
                (("--antenna", "TX/RX"), {}, ("A-TXRX", "TX/RX", "1", None)),
                (("--antenna", "A-TXRX"), {}, ("A-TXRX", "TX/RX", "1", None)), (("--antenna", "A-RX2"), {}, ("A-RX2", "RX2", "1", None)),
                (("--antenna", "B-RX2"), {}, ("B-RX2", "RX2", "1", None)), (("--antenna", "B-TXRX"), {}, ("B-TXRX", "TX/RX", "1", None)),
                ((), dict(STAND_IN_FPGA="only_a"), ("A-RX2", "RX2", "0", None)), ((), dict(STAND_IN_FPGA="none"), ("A-RX2", "RX2", "0", None)),
                (("--antenna", "B-RX2"), dict(STAND_IN_FPGA="only_a"), ("B-RX2", "RX2", "0", None)),
                ((), dict(STAND_IN_REFUSE="peek64 1 1"), ("A-RX2", "RX2", None, None)),
                (("--connected", "B-RX2=900_MHz"), {}, ("A-RX2", "RX2", "1", "B-RX2:900_MHz")),
                (("--connected", "B-TXRX=" + "x.-_9" * 4 + ":12.50", "--connected", "A-RX2=GNSS:30", "--connected", "A-TXRX=2.4_GHz:0"), {},
                 ("A-RX2", "RX2", "1", "A-TXRX:2.4_GHz:0,A-RX2:GNSS:30,B-TXRX:" + "x.-_9" * 4 + ":12.5"))):
            with self.subTest(options=options, **environment):
                program = self.start(*options, bands=False, **environment)
                state = self.client(program).state()
                self.assertEqual(tuple(state.get(name) for name in ("connector", "antenna", "bands_on_b_there", "connected")), expected)
                self.assertEqual((state["connectors"], self.open("ring").connector), (",".join(NAMES), NAMES.index(expected[0]) + 1))
                output = self.stop(program)
                self.assertIn(f"MHz from {expected[0]}, sc8", output)

    def test_radio_with_one_side(self):
        """As a B200"""
        program = self.start(STAND_IN_SIDES="1")
        client = self.client(program)
        self.assertEqual(client.state()["connectors"], "A-TXRX,A-RX2")
        inodes = self.inodes()
        for name in ("B-RX2", "B-TXRX"):
            self.assertEqual(client.ask(f"set connector={name}"), f"error this radio has no connector {name}. It has A-TXRX and A-RX2")
        self.assertEqual(self.inodes(), inodes)
        self.assertEqual(client.state("set connector=A-TXRX")["connector"], "A-TXRX")
        self.assertEqual(self.stop(program).count("streams"), 2)

    def test_options(self):
        for options in (("--antenna", "C-RX2"), ("--antenna", "RX1"), ("--antenna", ""), ("--connected", "B-RX2"), ("--connected", "B-RX2="), ("--connected", "=GNSS"),
                        ("--connected", "RX2=GNSS"), ("--connected", "B-RX2=:30"), ("--connected", "B-RX2=900 MHz"), ("--connected", "B-RX2=a,b"),
                        ("--connected", "B-RX2=a=b"), ("--connected", "B-RX2=" + "x" * 21), ("--connected", "B-RX2=x:"), ("--connected", "B-RX2=x:-1"),
                        ("--connected", "B-RX2=x:nan"), ("--connected", "B-RX2=x:1:2"), ("--connected", "B-RX2=x", "--connected", "B-RX2=y")):
            with self.subTest(options=options):
                program = self.start(*options)
                output, problems = program.communicate(timeout=PATIENCE)
                self.assertEqual((program.returncode, output), (2, ""))
                self.assertRegex(problems, f"^usrp_source: {options[0]} .*A-TXRX, A-RX2, B-RX2 and B-TXRX.*\n$")
        for options, environment, message in ((("--antenna", "B-RX2"), dict(STAND_IN_SIDES="1"), "this radio has no connector B-RX2. It has A-TXRX and A-RX2"),
                                              (("--antenna", "B-RX2"), dict(STAND_IN_FPGA="only_a"), ONLY_FROM_A.removeprefix("error "))):
            with self.subTest(message=message):
                program = self.start(*options, **environment)
                self.finish_at_once(program, message)

    def finish_at_once(self, program: subprocess.Popen, message: str) -> None:
        output, problems = program.communicate(timeout=PATIENCE)
        self.assertEqual((program.returncode, problems), (1, f"usrp_source: {message}\n"))
        self.assertNotIn("streams", output)
        self.assertEqual(self.inodes(), [])

    # ------------------------------------------------------------ the samples

    def test_all_ways(self):
        """From each connector to each other one, into both modes, and half of the times from the other mode. Every sample from the first one on is right, although the
        radio sends some from the wrong connector, and some of full scale"""
        modes = "wide", "bands"
        for number, (before, after) in enumerate(itertools.permutations(NAMES, 2)):
            for mode in modes:
                begin = mode if number % 2 else modes[mode == "wide"]
                with self.subTest(before=before, after=after, begin=begin, mode=mode):
                    program = self.start("--antenna", before, bands=begin == "bands", STAND_IN_FULL_SCALE="1", STAND_IN_EVENTS=";200000 ended 0")
                    client = self.client(program)
                    self.assertEqual(self.look(client.state())[:2], (begin, before))
                    client.send(f"set connector={after}" + ("" if mode == begin else f" mode={mode}"))
                    self.finish(program, 1, "the stream has ended", opened=1)
                    self.assertRegex(client.hear(), f"^(ok mode={mode} .* connector={after} |error the program with the radio ends$)")
                    packet = BLOCK if mode == "bands" else WIDE_PACKET
                    self.check_all(after, mode, -(-200000 // packet) * packet)
                    self.assertEqual({ring.state for ring in self.rings(mode)}, {FAILED})

    def finish(self, program: subprocess.Popen, code: int = 0, problems: str = "", said: str = "", opened: Optional[int] = None) -> str:
        """opened: how often the radio was, if that is not only for a refusal"""
        if opened is None:
            return super().finish(program, code, problems, said)
        output, errors = program.communicate(timeout=PATIENCE)
        self.assertEqual((program.returncode, output.count("master_clock_rate")), (code, opened), output + errors)
        self.assertIn(problems, errors)
        for words in ("too early", "RF B has no registers", "the samples wait for a register"):
            self.assertNotIn(words, output)
        return output

    def test_overflows(self):
        """After each one the radio sends samples from the wrong connector again, also if it comes while these are left out. If only packets have got lost at USB, the
        stream has not stopped, whether UHD says it or not"""
        for connector in NAMES:
            for mode, packet in (("wide", WIDE_PACKET), ("bands", BLOCK)):
                with self.subTest(connector=connector, mode=mode):
                    more = left_out(connector, mode)
                    events = f"{30 * packet} overflow {10 * packet},{60 * packet} overflow 0,{61 * packet} overflow {packet},"
                    events += f"{80 * packet} jump {2 * packet},{90 * packet} lost {packet}"
                    seconds = (99.5 * packet - more) / (30.72e6 if mode == "bands" else 61.44e6)
                    output = self.finish(self.start("--antenna", connector, "--seconds", str(seconds), bands=mode == "bands", STAND_IN_EVENTS=events))
                    second = (60 * packet, 2 * packet + more) if more else (61 * packet, packet)
                    self.check_all(connector, mode, 100 * packet, [(30 * packet, 10 * packet + more), second, (80 * packet, 2 * packet), (90 * packet, packet)])
                    self.assertIn(": 4 gaps with ", output)
                    self.assertIn("; 4 overflows, 0 bad packets; ", output)

    def test_overflows_without_an_end(self):
        """If the next one always comes while samples are left out, none would ever count, and nobody would get an answer"""
        message = "the radio loses samples all the time: for a second there were never 15360 without a gap"
        for bands, packets in ((False, 4), (True, 2)):
            with self.subTest(bands=bands):
                often, enough = f"0 again {packets - 1}", f"0 again {packets + 1}"
                self.finish(self.start("--antenna", "A-TXRX", bands=bands, STAND_IN_EVENTS=often), 1, f"usrp_source: {message}\n", opened=1)
                self.finish(self.start("--seconds", "0.01", bands=bands, STAND_IN_EVENTS=often))     # With RX2 nothing is left out
                self.finish(self.start("--antenna", "A-TXRX", "--seconds", "1.3", bands=bands, STAND_IN_CARRIER=CARRIER, STAND_IN_EVENTS=enough))    # One of them counts
                program = self.start(bands=bands, STAND_IN_EVENTS=f";{often}")
                client = self.client(program)
                state = client.state()
                self.assertEqual(client.ask("set connector=B-TXRX"), f"error {message}")
                self.assertEqual({**client.state(), "number": ""}, {**state, "number": ""})
                self.stop(program, problems=message)

    def test_carriers(self):
        """The bands of side B are really bands, the gain is that of the side that receives, and it goes on from one to the other"""
        program = self.start(STAND_IN_CARRIER=CARRIER)
        client = self.client(program)
        for connector in ("B-TXRX", "A-TXRX", "B-RX2", "A-RX2"):
            for mode in ("bands", "wide"):
                with self.subTest(connector=connector, mode=mode):
                    state = client.state(f"set mode={mode} connector={connector} gain=50")
                    self.assertEqual((state["mode"], state["connector"], state["gain"]), (mode, connector, "50"))
                    self.assertEqual(self.carrier(mode), (connector, connector, 0))
                    inodes = self.inodes()
                    self.assertEqual(client.state("set gain=57")["gain"], "57")
                    self.assertEqual((self.carrier(mode), self.inodes()), ((connector, connector, 7), inodes))
        self.assertEqual(client.state("set connector=B-RX2")["gain"], "57")
        self.assertEqual(self.carrier("wide"), ("B-RX2", "B-RX2", 7))
        self.stop(program)

    def test_nothing_new(self):
        """The one that is chosen already is no reason for new rings"""
        for bands in (True, False):
            with self.subTest(bands=bands):
                program = self.start("--antenna", "B-TXRX", bands=bands)
                client = self.client(program)
                before, inodes = client.state(), self.inodes()
                self.assertEqual((client.state("set connector=B-TXRX"), self.inodes()), (before, inodes))
                self.assertEqual(client.state("set connector=B-TXRX gain=20"), before | {"gain": "20"})
                self.assertEqual(self.stop(program).count("streams"), 1)

    def test_old_packets(self):
        """Of another program that had the radio before. Some only come when the stream runs. They are in no ring, and their time does not count, whether it is later or
        earlier. UHD says that packets are missing, as the numbers do not go on, and that does not count either"""
        self.finish_at_once(self.start(STAND_IN_OLD_PACKETS="1000000 12.5"), "the radio sends samples although no stream has begun")
        for old, mode, connector, environment in itertools.product(("20 12.5", "1 12.5 late", "2 0.5 late"), LEFT_OUT, ("A-RX2", "B-TXRX"),
                                                                   ({}, dict(STAND_IN_REFUSE="set_rx_freq 2 2"))):
            with self.subTest(old=old, mode=mode, connector=connector, **environment):
                stream = 100 * (BLOCK if mode == "bands" else WIDE_PACKET)
                program = self.start("--antenna", connector, bands=mode == "bands", STAND_IN_OLD_PACKETS=old,
                                     STAND_IN_EVENTS=f"{';' if environment else ''}{stream} ended 0", **environment)
                if environment:     # The radio is opened again
                    client = self.client(program)
                    client.send("set center=1590e6")
                    client.hear()
                self.finish(program, 1, "the stream has ended", opened=2 if environment else 1)
                self.check_all(connector, mode, stream, begin=LEFT_OUT[mode])
        # If packets get lost all the time from the beginning on, it does not wait for an end of that
        for mode, connector in itertools.product(LEFT_OUT, ("A-RX2", "B-TXRX")):
            with self.subTest(mode=mode, connector=connector):
                packet = BLOCK if mode == "bands" else WIDE_PACKET
                events = ",".join([*(f"{n * packet} lost {packet}" for n in range(0, 40, 2)), f"{100 * packet} ended 0"])
                self.finish(self.start("--antenna", connector, bands=mode == "bands", STAND_IN_EVENTS=events), 1, "the stream has ended", opened=1)
                first = 2 * LEFT_OUT[mode] // packet + 3    # Every other packet comes. The second one is the last that begins the leaving out again
                self.check_all(connector, mode, 100 * packet, [(n * packet, packet) for n in range(first + 1, 40, 2)], first * packet)
        output = self.finish(self.start("--seconds", "0.01", STAND_IN_OLD_PACKETS="2 12.5 late"))
        self.assertIn(" s: 0 gaps with 0 samples, 0 of all; 0 overflows, 0 bad packets; ", output)

    # ------------------------------------------------------------ what it refuses

    def test_refused_lines(self):
        """Each has one line as an answer, and nothing has changed"""
        program = self.start()
        client = self.client(program)
        before, inodes = client.state(), self.inodes()
        words = "error connector is one of A-TXRX, A-RX2, B-RX2 and B-TXRX, and not"
        for line, answer in (("set connector=X", f"{words} X"), ("set connector=RX2", f"{words} RX2"), ("set connector=b-rx2", f"{words} b-rx2"),
                             ("set connector=3", f"{words} 3"), ("set connector=", words), ("set connector", words),
                             ("set connector=B-RX2 connector=A-RX2", "error connector is there more than once"),
                             ("set connector=B-RX2 gain=77", "error the radio can have a gain from 0 to 76 dB, and not 77"),
                             ("set connectors=B-RX2", "error connectors cannot be set. What can be: mode, center, band0, band1, band2, gain, connector, correct, ppm and "
                                                      "power_saving")):
            with self.subTest(line=line):
                self.assertEqual(client.ask(line), answer)
        self.assertEqual((client.state(), self.inodes()), (before, inodes))
        self.assertEqual(self.stop(program).count("streams"), 1)

    def test_image_with_bands_only_from_a(self):
        """It would send the wide stream of side B, in packets of the same size. So nothing stops for that. The wide stream itself is right"""
        for environment, there in ((dict(STAND_IN_FPGA="only_a"), "0"), (dict(STAND_IN_FPGA="only_a", STAND_IN_REFUSE="peek64 1 1"), None)):
            with self.subTest(**environment):
                program = self.start(bands=False, STAND_IN_CARRIER=CARRIER, **environment)
                client = self.client(program)
                self.assertEqual(client.state().get("bands_on_b_there"), there)
                inodes = self.inodes()
                self.assertEqual(client.ask("set mode=bands connector=B-RX2"), ONLY_FROM_A)
                self.assertEqual((client.state()["bands_on_b_there"], self.inodes()), ("0", inodes))
                self.assertEqual(self.look(client.state("set mode=bands")), ("bands", "A-RX2", "RX2", "2", "0"))
                self.assertEqual(self.carrier("bands"), ("A-RX2", "A-RX2", 0))
                inodes = self.inodes()
                for line in ("set connector=B-RX2", "set connector=B-TXRX center=1590e6"):
                    self.assertEqual(client.ask(line), ONLY_FROM_A)
                self.assertEqual((self.look(client.state()), self.inodes()), (("bands", "A-RX2", "RX2", "2", "0"), inodes))
                self.assertEqual(self.look(client.state("set mode=wide connector=B-TXRX")), ("wide", "B-TXRX", "TX/RX", "3", "0"))
                self.assertEqual(self.carrier("wide"), ("B-TXRX", "B-TXRX", 0))
                inodes = self.inodes()
                self.assertEqual(client.ask("set mode=bands"), ONLY_FROM_A)
                self.assertEqual((self.look(client.state()), self.inodes()), (("wide", "B-TXRX", "TX/RX", "3", "0"), inodes))
                self.assertEqual(self.look(client.state("set mode=bands connector=A-TXRX")), ("bands", "A-TXRX", "TX/RX", "4", "0"))
                self.assertEqual(self.carrier("bands"), ("A-TXRX", "A-TXRX", 0))
                self.assertEqual(self.stop(program).count("streams"), 4)

    def test_radio_refuses(self):
        """Each thing that UHD does for side B, once. Then the radio is opened again, and the old connector is back with its gain"""
        functions = ("set_rx_rate", "get_rx_rate", "set_rx_freq", "get_rx_freq", "set_rx_antenna", "set_rx_bandwidth", "set_rx_agc", "set_rx_gain", "get_rx_gain",
                     "get_rx_stream", "issue_stream_cmd")
        problems = [("STAND_IN_REFUSE", f"{function}:B 1 1", f"{function}:B was refused") for function in functions]
        for number, (name, value, message) in enumerate([*problems, ("STAND_IN_EVENTS", ";0 timeout 0", "the radio sends nothing any more")]):
            before, after = ("A-TXRX", "B-RX2") if number % 2 else ("A-RX2", "B-TXRX")
            mode = "bands" if number % 4 < 2 else "wide"
            with self.subTest(message=message, before=before, mode=mode):
                program = self.start("--antenna", before, "--gain", "43", bands=mode == "bands", STAND_IN_CARRIER=CARRIER, **{name: value})
                client = self.client(program)
                state = client.state()
                answer = client.ask(f"set connector={after} gain=60")
                self.assertRegex(answer, "^error ")
                self.assertIn(message, answer)
                self.assertEqual({**client.state(), "number": ""}, {**state, "number": ""})
                self.assertEqual(self.carrier(mode), (before, before, -7))
                self.assertEqual(client.state(f"set connector={after}")["connector"], after)     # and the next change works
                self.assertEqual(self.carrier(mode), (after, after, -7))
                self.stop(program, problems=message)

    # ------------------------------------------------------------ what goes on

    def test_what_goes_on(self):
        """The correction of the clock, power saving, the file of the GPS receiver and the sensors. Their registers are all at side A"""
        (self.folder / "sent").write_text(control.nmea(control.points(rate=2)[:80]) * 20)
        file = self.folder / "drive.nmea"
        program = self.start("--correct", "gps:-0.7302", "--power-saving", "on", "--gps", str(file), "--correction-log", str(self.log),
                             STAND_IN_GPS=f"100 {self.folder / 'sent'}", STAND_IN_CLOCK="-0.7302 0.9", STAND_IN_CARRIER=CARRIER, STAND_IN_SENSORS="38.5 47.25")
        client = self.client(program)
        ways = "B-RX2", "A-TXRX", "B-TXRX", "A-RX2"
        for number, connector in enumerate(ways, 1):
            self.until(lambda text, number=number: text.count("$run") == number and text.rpartition("$run")[2].count("$pps") >= 12)
            state = client.state(f"set connector={connector}")
            self.assertEqual([state[name] for name in ("connector", "correct", "gear", "power_saving")], [connector, "gps", "slow", "on"])
            self.assertAlmostEqual(float(state["ppm"]), -0.7302, delta=0.002)
            self.assertEqual(self.carrier("bands"), (connector, connector, 0))
            size = file.stat().st_size
            end = time.monotonic() + PATIENCE
            while not (answer := client.ask("sensors")).startswith("ok opened=1 radio_there=1 radio=38.50 ") or file.stat().st_size == size:
                self.assertLess(time.monotonic(), end, answer)
                time.sleep(0.01)
        self.until(lambda text: text.rpartition("$run")[2].count("$pps") >= 5)
        self.assertGreaterEqual(int(client.state()["gps_seconds"]), 30)     # GPS has measured all the time, so there are enough of them
        output = self.stop(program)
        logs = read_logs(self.log)
        self.assertEqual([log.end for log in logs], ["stopped"] * (len(ways) + 1))
        begun = [int(first) for first in re.findall("the first corrected sample is ([0-9]+)", output)]
        self.assertEqual([log.first for log in logs], [first + 2 * PERIOD * connector.endswith("TXRX") for connector, first in zip(("A-RX2", *ways), begun)])
        self.assertEqual(re.findall(r"stand-in for UHD: (power saving o\w+|correction o\w+)\n", output),
                         ["power saving on", "correction on", "correction off", "power saving off"] * (len(ways) + 1))
        self.assertNotIn("ppm (too large!)", output)    # The samples of full scale that come when a stream is opened are none of ours

    def test_power_saving_in_the_wide_stream(self):
        """From the start on, and after a change to the other side"""
        for before, after in (("A-RX2", "B-TXRX"), ("B-RX2", "A-TXRX")):
            with self.subTest(before=before, after=after):
                program = self.start("--antenna", before, "--power-saving", "on", bands=False)
                self.assertEqual(self.client(program).state(f"set connector={after}")["power_saving"], "on")
                self.assertEqual(re.findall(r"stand-in for UHD: power saving (o\w+)\n", self.stop(program)), ["on", "off"] * 2)

    def test_recording(self):
        """It names the connector and the antenna of the rings that it has opened. The program still says the old one while the first samples are on their way"""
        build = tempfile.TemporaryDirectory()
        self.addCleanup(build.cleanup)
        subprocess.run(["make", "-s", "-C", str(control.FOLDER.parent / "sample_ring"), f"BUILD={build.name}"], check=True)
        for mode in ("wide", "bands"):
            with self.subTest(mode=mode):
                program = self.start("--connected", "A-RX2=GNSS:30", "--connected", "B-RX2=900_MHz", bands=mode == "bands",
                                     STAND_IN_SLOW=f"issue_stream_cmd:B {self.hold}", STAND_IN_CARRIER=CARRIER)
                end = threading.Timer(PATIENCE, program.kill)   # so that nobody waits forever for a line that does not come
                end.start()
                self.addCleanup(end.cancel)
                client = self.client(program)
                client.state("set connector=B-RX2")
                client.state("set connector=A-RX2")
                self.hold.touch()       # The next stream of side B takes long to begin
                client.send("set connector=B-RX2")
                said = self.hear(program, "issue_stream_cmd:B takes long")
                other = self.client(program)
                state = other.state()
                self.assertEqual((state["connector"], state["busy"]), ("A-RX2", "1"))
                folder = self.folder / f"recording {mode}"
                rings = [self.folder / "ring"] if mode == "wide" else [self.folder / f"ring-{n}" for n in range(3)]
                recorder = subprocess.Popen([Path(build.name) / "record_samples", "--memory", self.memory, "--control", self.path, "--seconds", "0.1", folder, *rings],
                                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
                self.addCleanup(recorder.communicate)
                self.addCleanup(recorder.kill)
                time.sleep(0.3)
                self.assertIsNone(recorder.poll())
                self.hold.unlink()
                output, _ = recorder.communicate(timeout=PATIENCE)
                self.assertIn(recorder.returncode, (0, 3), output)      # 3: it was too slow for some samples, if the computer is busy
                found = json.loads((folder / "recording.json").read_text())
                self.assertEqual((found["connector"], found["antenna"]), ("B-RX2", "900_MHz"))
                self.assertTrue(client.hear().startswith("ok "))
                self.stop(program, said=said)


if __name__ == "__main__":
    unittest.main()
