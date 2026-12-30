# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""What the view of the radio says about temperatures, voltages and the version of the FPGA: with programs that know it, that are older, end, or talk nonsense"""
import json
import math
import socket
import threading
import time
import unittest
from pathlib import Path
from typing import Callable, Optional
from unittest import mock

from dsp_coproc_python import radio_status_1_0 as radio_status
from dsp_coproc_python import radio_view_demo_1_0 as radio_view_demo
from dsp_coproc_python import test_radio_view_1_0 as view_tests
from dsp_coproc_python.radio_status_1_0 import Status
from dsp_coproc_python.radio_view_demo_1_0 import Board, FakeRadio

OLD_PROGRAM = "error this is neither state nor set KEY=VALUE [KEY=VALUE ...]"
SENSORS = ("ok opened=1 radio_there=1 radio=38.54 radio_age=2.4 fpga_there=1 fpga=47.31 fpga_lowest=-0.04 fpga_highest=52.86 vccint=0.9983 vccint_lowest=0.9912 "
           "vccint_highest=1.0021 vccaux=1.8015 vccaux_lowest=1.79 vccaux_highest=1.81 vccbram=1.0004 vccbram_lowest=0.99 vccbram_highest=1.01 fpga_age=1.0")
VERSION = "ok there=1 date=07ea1c0c time=100c2238 release=00010203 options=00000000 commit=89abcdef text=v1.2.3-4-g89abcdef-dirty%0Acommit%2089abcdef%0A"
NOTHING = {"now": None, "lowest": None, "highest": None}


def states(content: dict) -> list:
    return [content[name]["state"] for name in ("radio", "fpga", "version")]


def values(part: dict) -> set:
    """Of all that is in it, but the state"""
    return {value for name, each in part.items() if name != "state" for value in (each.values() if isinstance(each, dict) else [each])}


class Talker:
    """In the place of usrp_source --control. answers: what it says to each line, or a function of the line. None: nothing, but the connection stays"""

    def __init__(self, path: Path, answers):
        self.path, self.answers, self.heard, self.connections = path, answers, [], []
        self.listener = socket.socket(socket.AF_UNIX)
        self.listener.bind(str(path))
        self.listener.listen(8)
        threading.Thread(target=self._listen, daemon=True).start()

    def _listen(self) -> None:
        while True:
            try:
                connection, _ = self.listener.accept()
            except OSError:
                return
            self.connections.append(connection)
            threading.Thread(target=self._talk, args=(connection,), daemon=True).start()

    def _talk(self, connection: socket.socket) -> None:
        try:
            for line in connection.makefile("r", encoding="utf-8"):
                answer = self.answers(line.strip()) if callable(self.answers) else self.answers.get(line.strip(), OLD_PROGRAM)
                self.heard.append(line.strip())         # Now, as a test may change the answers when it sees this
                if answer is not None:
                    connection.sendall(answer.encode("latin-1") + b"\n")
        except (OSError, ValueError):
            pass

    def drop(self) -> None:
        """All connections end, and new ones are possible"""
        for connection in self.connections:
            try:
                connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            connection.close()
        self.connections = []

    def close(self, killed: bool = False) -> None:
        """killed: its file is still there then"""
        if self.listener.fileno() < 0:      # already
            return
        self.listener.shutdown(socket.SHUT_RDWR)
        self.listener.close()
        self.drop()
        if not killed:
            self.path.unlink(missing_ok=True)


class Asking(view_tests.Folder):
    """Without a page. The test says when a second is over"""

    def setUp(self):
        super().setUp()
        self.path = self.folder / "control"
        self.status = Status(str(self.path))
        self.addCleanup(self.status.close)

    def talker(self, answers) -> Talker:
        talker = Talker(self.path, answers)
        self.addCleanup(talker.close)
        return talker

    def content(self, due: bool = False) -> dict:
        """After one more second, or after five if it is due"""
        if due:
            self.status.due = 0.0
        self.status.ask()
        content = self.status.content()
        json.dumps(content, allow_nan=False)
        return content

    def test_all(self):
        talker, begin = self.talker({"sensors": SENSORS, "version": VERSION}), time.monotonic()
        content = self.content()
        self.assertEqual(content["radio"], {"state": "known", "temperature": {"now": 38.5, "lowest": None, "highest": None}})
        self.assertEqual(content["fpga"], {"state": "known", "temperature": {"now": 47.3, "lowest": 0.0, "highest": 52.9},
                                           "vccint": {"now": 0.998, "lowest": 0.991, "highest": 1.002},
                                           "vccaux": {"now": 1.802, "lowest": 1.79, "highest": 1.81}, "vccbram": {"now": 1.0, "lowest": 0.99, "highest": 1.01}})
        self.assertNotIn("-0.0", json.dumps(content))
        self.assertEqual(content["version"], {"state": "known", "text": "v1.2.3-4-g89abcdef-dirty\ncommit 89abcdef", "made": "2026-12-28T12:34:56Z",
                                              "commit": "89abcdef", "changed": True})
        # The sensors again after 5 s, the version not
        for _ in range(3):
            self.content()
        self.assertEqual(talker.heard, ["sensors", "version"])
        self.assertGreater(self.status.due, begin + 4)
        self.content(True)
        self.assertEqual((talker.heard, len(talker.connections)), (["sensors", "version", "sensors"], 1))
        # But if the radio was opened again, there can be another image in it
        talker.answers = {"sensors": SENSORS.replace("opened=1", "opened=2"), "version": VERSION.replace("v1", "v7")}
        self.assertEqual(self.content(True)["version"]["text"][:2], "v7")

    def test_program_that_is_older(self):
        """It is asked once, and says error. That is no problem, and what the computer knows is there all the same"""
        talker = self.talker({})
        for _ in range(3):
            content = self.content()
            self.assertEqual(states(content), ["old_program"] * 3)
            self.assertEqual(values(content["radio"]) | values(content["fpga"]) | values(content["version"]), {None})
        self.assertEqual(talker.heard, ["sensors"])
        talker.close()
        self.talker({"sensors": SENSORS, "version": VERSION})       # and then there is a new one
        self.assertEqual(states(self.content()), ["known"] * 3)

    def test_image_that_is_older(self):
        talker, begin = self.talker({"sensors": "ok opened=1 radio_there=1 radio=38.5 radio_age=0.1 fpga_there=0", "version": "ok there=0"}), time.monotonic()
        content = self.content()
        self.assertEqual(states(content), ["known", "none", "none"])
        self.assertEqual((content["fpga"]["vccint"], content["version"]["text"]), (NOTHING, None))
        self.assertGreater(self.status.due, begin + 4)
        self.content(True)
        self.assertEqual(talker.heard, ["sensors", "version", "sensors"])

    def test_not_known_yet(self):
        """As when the program has just begun. It is asked again after a second"""
        talker = self.talker({"sensors": "ok opened=1", "version": "ok"})
        self.assertEqual(states(self.content()), ["waiting"] * 3)
        talker.answers = {"sensors": SENSORS.replace(" radio=38.54 radio_age=2.4", ""), "version": "ok there=1"}
        self.status.due -= 1
        self.assertEqual(states(self.content()), ["waiting", "known", "waiting"])
        talker.answers = {"sensors": SENSORS, "version": VERSION}
        self.status.due -= 1
        self.assertEqual(states(self.content()), ["known"] * 3)
        # It cannot read them any more for a while
        talker.answers = {"sensors": "ok opened=1 radio_there=1 fpga_there=1", "version": VERSION}
        content = self.content(True)
        self.assertEqual((states(content), values(content["fpga"])), (["waiting", "waiting", "known"], {None}))

    def test_program_that_goes_away(self):
        """Stopped or killed: nothing of what it said stays, and the next one is asked for all of it"""
        self.assertEqual(states(self.content()), ["away"] * 3)
        for killed in (False, True):
            with self.subTest(killed=killed):
                talker = self.talker({"sensors": SENSORS, "version": VERSION})
                self.assertEqual(states(self.content()), ["known"] * 3)
                talker.close(killed)
                content = self.content()
                self.assertEqual(states(content), ["away"] * 3)
                self.assertEqual(values(content["radio"]) | values(content["fpga"]) | values(content["version"]), {None})
                self.path.unlink(missing_ok=True)
        talker = self.talker({"sensors": SENSORS, "version": VERSION})
        self.content()
        talker.close()          # Within one second there is another one, with another image
        self.talker({"sensors": "ok opened=1 radio_there=1 radio=20 radio_age=0 fpga_there=0", "version": "ok there=0"})
        content = self.content()
        self.assertEqual((states(content), content["radio"]["temperature"]["now"], content["version"]["text"]), (["known", "none", "none"], 20.0, None))

    def test_connection_that_is_thrown_out(self):
        """The radio program has only 16 places, and the newest one always gets one"""
        talker = self.talker({"sensors": SENSORS, "version": VERSION})
        self.content()
        talker.drop()
        self.assertEqual(states(self.content()), ["known"] * 3)

    def test_program_that_ends_while_it_is_asked(self):
        """It says error then, as one that is too old for the question. But its connection ends"""
        def answer(line: str) -> str:
            threading.Timer(0.02, talker.close).start()
            return "error the program with the radio ends"
        talker, ended, waits = self.talker(answer), Status._ended, []

        def patient(status: Status, milliseconds: int) -> bool:
            """A computer that is busy may need more than these to end the connection"""
            waits.append(milliseconds)
            return ended(status, 200 * milliseconds)
        with mock.patch.object(Status, "_ended", patient):
            self.assertEqual(states(self.content()), ["away"] * 3)
        self.assertGreaterEqual(max(waits), 100)

    def test_long_answers(self):
        """No answer, one that never ends, and one that comes byte by byte: that costs 3 s at most, and is as if nobody was there"""
        with mock.patch.object(radio_status, "PATIENCE", 0.3):
            for answer in (lambda line: None, lambda line: "x" * 100000):
                with self.subTest(answer=answer):
                    talker, begin = self.talker(answer), time.monotonic()
                    self.assertEqual(states(self.content()), ["away"] * 3)
                    self.assertLess(time.monotonic() - begin, 2)
                    talker.close()

            def slowly(line: str) -> Optional[str]:
                connection = talker.connections[-1]
                for _ in range(400):
                    time.sleep(0.05)
                    connection.sendall(b"o")
                return None
            talker, begin = self.talker(slowly), time.monotonic()
            self.assertEqual(states(self.content()), ["away"] * 3)
            self.assertLess(time.monotonic() - begin, 5)        # 20 s if each byte had its own time

    def test_nonsense(self):
        """What cannot be is not known, and never breaks the event"""
        for sensors, expected in (("ok", ["waiting", "waiting", "known"]), ("ok =1 = radio fpga_age fpga", ["waiting", "waiting", "known"]),
                                  ("ok opened=1 radio=nan radio_age=1 fpga=inf fpga_age=1 vccint=-1 vccaux=1e999 vccbram=x", ["known", "known", "known"]),
                                  ("ok opened=1 radio=38 radio_age=nan fpga=47 fpga_age=-5", ["waiting", "waiting", "known"]),
                                  ("", ["old_program"] * 3), ("okay", ["old_program"] * 3), ("\xff\0", ["old_program"] * 3)):
            with self.subTest(sensors=sensors):
                talker = self.talker({"sensors": sensors, "version": VERSION})
                content = self.content()
                self.assertEqual(states(content), expected)
                self.assertEqual(values(content["radio"]) | values(content["fpga"]), {None})
                talker.close()
                self.content()
        for version, expected in (("ok there=1 text=x", ("waiting", None, None, None)), ("error", ("waiting", None, None, None)),
                                  (VERSION.replace("07ea1c0c", "00000000"), ("none", None, None, None)),        # made without the script
                                  (VERSION.replace("07ea1c0c", "ffffffff"), ("none", None, None, None)),
                                  (VERSION.replace("07ea1c0c", "07ea1f02"), ("known", None, "89abcdef", "v1.2.3-4-g89abcdef-dirty\ncommit 89abcdef")),  # February 31
                                  (VERSION.replace("89abcdef text=v", "00000000 text=%00"), ("known", "2026-12-28T12:34:56Z", None, "")),
                                  (VERSION.replace("text=v1", "text=%1B%FF1"), ("known", "2026-12-28T12:34:56Z", "89abcdef",
                                                                               "\ufffd\ufffd1.2.3-4-g89abcdef-dirty\ncommit 89abcdef"))):
            with self.subTest(version=version):
                talker = self.talker({"sensors": SENSORS, "version": version})
                content = self.content()["version"]
                self.assertEqual(tuple(content[name] for name in ("state", "made", "commit", "text")), expected)
                self.assertEqual(content["changed"], expected[2] and True)      # Without a commit nobody knows
                talker.close()
                self.content()

    def test_old_values(self):
        """If nobody brings new ones, for example because the radio does not answer, they go away by themselves"""
        self.talker({"sensors": SENSORS, "version": VERSION})
        self.content()
        now = time.monotonic()
        with mock.patch.object(radio_status.time, "monotonic", lambda: now):
            self.status.said = self.status.said._replace(at=now - radio_status.OLD + 2)     # They were 2.4 and 1 s old
            self.assertEqual(states(self.status.content()), ["waiting", "known", "known"])
            self.status.said = self.status.said._replace(at=now - radio_status.OLD)
            content = self.status.content()
        self.assertEqual((states(content), values(content["fpga"])), (["waiting", "waiting", "known"], {None}))

    def test_without_a_socket(self):
        status = Status(None)
        status.ask()
        self.assertEqual(states(status.content()), ["no_control"] * 3)


class Computer(view_tests.Folder):
    def zone(self, number: int, kind: str, temperature: Optional[str]) -> None:
        folder = self.folder / f"thermal_zone{number}"
        folder.mkdir(exist_ok=True)
        (folder / "type").write_text(kind + "\n")
        if temperature is not None:
            (folder / "temp").write_text(temperature + "\n")

    def read(self) -> tuple:
        return radio_status.temperature_of_computer(self.folder)

    def test_processor(self):
        self.assertEqual(radio_status.temperature_of_computer(self.folder / "nothing"), ("none", None))
        self.zone(0, "iwlwifi_1", "30000")
        self.assertEqual(self.read(), ("none", None))
        self.zone(7, "x86_pkg_temp", None)      # Some zones have no value for a while
        self.assertEqual(self.read(), ("waiting", None))
        for text in ("", "x", "nan", "999999999"):
            self.zone(7, "x86_pkg_temp", text)
            self.assertEqual(self.read(), ("waiting", None))
        self.zone(7, "x86_pkg_temp", "61250")
        self.zone(8, "x86_pkg_temp", "63960")   # a second processor
        self.assertEqual(self.read(), ("known", 64.0))
        self.zone(3, "cpu-thermal", "48686")
        self.assertEqual(self.read(), ("known", 48.7))

    def test_when_it_makes_itself_slower(self):
        model = self.folder / "model"
        self.assertIsNone(radio_status.slows_down(model))
        for text, degrees in ((b"Raspberry Pi 4 Model B Rev 1.5\0", 80), (b"ZynqMP SMK-K26 Rev1/B/A\0", None), (b"\xff\0", None), (b"", None)):
            model.write_bytes(text)
            self.assertEqual(radio_status.slows_down(model), degrees, text)


class Told(unittest.TestCase):
    def test_when(self):
        """Every page at the start, then all of them what is new, and none more than once a second"""
        status, sent, now = Status(None), [], [1000.0]
        status.content = lambda: content.copy()

        def tell(*viewers) -> list:
            sent.clear()
            status.tell(list(viewers), lambda viewer, what: sent.append((viewer, what["n"])))
            return sent.copy()
        with mock.patch.object(radio_status.time, "monotonic", lambda: now[0]):
            content = {"n": 1}
            self.assertEqual(tell("a"), [("a", 1)])
            self.assertEqual(tell("a", "b"), [("b", 1)])
            now[0] += 0.5
            content = {"n": 2}
            self.assertEqual(tell("a", "b", "c"), [("c", 2)])
            now[0] += 0.6
            self.assertEqual(tell("a", "b", "c"), [("a", 2), ("b", 2)])
            now[0] += 100
            self.assertEqual(tell("a", "b", "c"), [])
            self.assertEqual(tell("a"), [])
            self.assertEqual(tell("a", "b"), [("b", 2)])        # It has come again


class Pages(view_tests.Served):
    """With the whole server, and the radio of the demonstration"""

    def setUp(self):
        super().setUp()
        thermal = self.folder / "thermal"
        (thermal / "thermal_zone0").mkdir(parents=True)
        (thermal / "thermal_zone0" / "type").write_text("cpu-thermal\n")
        (thermal / "thermal_zone0" / "temp").write_text("48686\n")
        (self.folder / "model").write_bytes(b"Raspberry Pi 4 Model B Rev 1.5\0")
        for name, path in (("THERMAL", thermal), ("MODEL", self.folder / "model")):
            patch = mock.patch.object(radio_status, name, path)
            patch.start()
            self.addCleanup(patch.stop)

    def fake(self, board: Optional[Board]) -> FakeRadio:
        with mock.patch.object(radio_view_demo, "Board", lambda: board):    # From the beginning, as the version is asked for only once
            fake = FakeRadio(self.folder, 1 << 25, seed=1)
        self.addCleanup(lambda: fake.ends.is_set() or fake.close())
        return fake

    def until(self, page: view_tests.Page, expected: list, true: Callable = lambda event: True) -> dict:
        return page.next("status", true=lambda event: states(event) == expected and true(event))

    def test_the_radio_comes_and_goes(self):
        self.serve("--rings", self.folder / "radio", "--wide", self.folder / "samples", "--control", self.folder / "control")
        page = self.page()
        event = page.next("status")
        self.assertEqual((states(event), event["computer"]),
                         (["away"] * 3, {"state": "known", "temperature": {"now": 48.7, "lowest": None, "highest": None}, "slows_down": 80}))
        fake = self.fake(None)
        self.until(page, ["old_program"] * 3)
        fake.close()
        self.until(page, ["away"] * 3)
        fake = self.fake(Board(new_image=False))
        self.until(page, ["known", "none", "none"])
        fake.close()
        fake = self.fake(Board())
        first = self.until(page, ["known"] * 3)
        self.assertEqual(first["version"]["commit"], "89abcdef")
        # Another page has all of it in its first event
        second = self.page("channel=0&bins=256&rate=1&spectra=0").next("status")
        self.assertEqual((states(second), second["version"]), (["known"] * 3, first["version"]))
        self.until(page, ["known"] * 3, lambda event: event["fpga"] != first["fpga"])    # They move
        fake.close()
        event = self.until(page, ["away"] * 3)
        self.assertEqual(values(event["fpga"]) | values(event["version"]), {None})

    def test_first_event(self):
        """Has the values already, if the radio says them soon. If it says nothing, the page does not wait for that"""
        fake = self.fake(Board())
        with mock.patch.object(radio_status, "FIRST", view_tests.LONG):     # What is soon for a computer that is busy
            self.serve("--rings", self.folder / "radio", "--wide", self.folder / "samples", "--control", self.folder / "control")
            self.assertEqual(states(self.page().next("status")), ["known"] * 3)
        fake.close()
        talker = Talker(self.folder / "control", lambda line: None)
        self.addCleanup(talker.close)
        with mock.patch.object(radio_status, "PATIENCE", view_tests.LONG):
            view = self.serve("--control", self.folder / "control")
            page = self.page()
            event = page.next("status")
            self.assertEqual(view.status.asked, -math.inf)      # It still waits for the first answer
        talker.drop()
        end = time.monotonic() + 5      # It is given up and asked again after 3 s, and all the time it is as if nobody was there
        while time.monotonic() < end:
            self.assertEqual(states(event), ["away"] * 3)
            page.next("radio")
            event = view.status.content()

    def test_nobody_looks(self):
        """Then nobody is asked"""
        talker = Talker(self.folder / "control", {"sensors": SENSORS, "version": VERSION})
        self.addCleanup(talker.close)
        view = self.serve("--control", self.folder / "control")
        time.sleep(0.3)
        self.assertEqual(talker.heard, [])
        with mock.patch.object(radio_status, "FIRST", view_tests.LONG):
            page = self.page()
            self.assertEqual(states(page.next("status")), ["known"] * 3)
        page.close()
        view_tests.until(lambda: not view.viewers)
        time.sleep(0.3)
        heard = [line for line in talker.heard if line != "state"]
        view.status.due = 0.0
        time.sleep(1.5)
        self.assertEqual([line for line in talker.heard if line != "state"], heard)

    def test_without_control(self):
        self.serve()
        event = self.page().next("status")
        self.assertEqual((states(event), event["computer"]["temperature"]["now"]), (["no_control"] * 3, 48.7))


if __name__ == "__main__":
    unittest.main()
