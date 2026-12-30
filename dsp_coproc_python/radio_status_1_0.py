# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""For the view of the radio: how warm the radio and this computer are, the voltages in the FPGA of the radio, and which version of its image it has

What the radio knows comes from the socket of usrp_source --control. docs/radio_view.md describes the event `status`, and software/usrp_source/README.md the lines
on the socket.
"""
import contextlib
import math
import select
import socket
import time
from pathlib import Path
from typing import Callable, NamedTuple, Optional

from dsp_coproc_python.fpga_version_1_0 import FpgaVersion

THERMAL = Path("/sys/class/thermal")
ZONES = "cpu-thermal", "cpu_thermal", "x86_pkg_temp"    # of the processor: the first two on a Raspberry Pi, the last one on a PC
MODEL = Path("/proc/device-tree/model")     # which computer this is. A PC has no such file
# Degrees Celsius, from which on a Raspberry Pi makes its processor slower: "Frequency management and thermal control" in its documentation
PI_SLOWS_DOWN = 80
EVERY = 5.0                                 # seconds from one question for the sensors to the next. The radio is not read more often either
OLD = 30.0                                  # seconds, after which a value is none any more
PATIENCE, LONGEST = 3.0, 8192               # for an answer: seconds, and bytes
FIRST = 0.3                                 # seconds that the first event waits for the program with the radio, so that it has the values already
SOON = 1.0                                  # seconds from one event for a page to the next one, at least
DEGREES, VOLTS = (-60, 150, 1), (0, 3, 3)   # what is possible for a chip, and the digits behind the point
FPGA = {"temperature": ("fpga", DEGREES), "vccint": ("vccint", VOLTS), "vccaux": ("vccaux", VOLTS), "vccbram": ("vccbram", VOLTS)}


def number(words: dict, name: str, least: float, most: float, digits: int = 9) -> Optional[float]:
    """None if it is not there, or cannot be"""
    try:
        value = float(words[name])
    except (KeyError, ValueError):
        return None
    return round(value, digits) + 0.0 if least <= value <= most else None       # + 0.0: there is no -0.0 then


def temperature_of_computer(folder: Path = THERMAL) -> tuple:
    """(state, degrees Celsius) of its processor"""
    zones, found = {}, []
    for zone in folder.glob("thermal_zone*"):
        with contextlib.suppress(OSError, ValueError):
            zones.setdefault((zone / "type").read_text().strip(), []).append(zone)
    name = next((name for name in ZONES if name in zones), None)
    if name is None:
        return "none", None
    for zone in zones[name]:    # A PC can have two processors
        with contextlib.suppress(OSError, ValueError):
            found.append(number({name: float((zone / "temp").read_text()) / 1000}, name, *DEGREES))
    warmest = max((value for value in found if value is not None), default=None)
    return "waiting" if warmest is None else "known", warmest


def slows_down(model: Path = MODEL) -> Optional[int]:
    """The degrees Celsius from which on this computer makes itself slower. None if nobody knows: for a PC, 80 are nothing special"""
    with contextlib.suppress(OSError):
        if model.read_bytes().startswith(b"Raspberry Pi"):
            return PI_SLOWS_DOWN
    return None


class Said(NamedTuple):
    """By the program with the radio, all over one connection"""
    state: Optional[str]                    # of all that comes from the radio. None: each part has its own
    at: float = -math.inf
    words: dict = {}                        # the answer to `sensors`
    version_state: str = "waiting"
    version: Optional[FpgaVersion] = None


class Status:
    """ask() and tell() are for two threads, so that no page waits for the radio"""

    def __init__(self, path: Optional[str]):
        """path: of the socket, or None"""
        self.path, self.link, self.due = path, None, 0.0
        self.close()                                            # said is always replaced as a whole, because the other thread reads it
        self.asked = -math.inf                                  # when ask() was ready the last time
        self.told, self.computer, self.computer_due, self.slows_down = {}, ("waiting", None), 0.0, slows_down(MODEL)

    # ------------------------------------------------------------ the socket ------------------------------------------------------------

    def ask(self) -> None:
        """What the program with the radio knows. To call every second"""
        for _ in range(2 if self.path else 0):
            try:
                self._look()
                break
            except (EOFError, ConnectionError):     # It was started again, or our place at the socket was needed for somebody else. So at once again
                self.close()
            except OSError:
                self.close()
                break
        self.asked = time.monotonic()

    def close(self) -> None:
        """Nothing that was said counts for the next connection: there can be another program, and another radio"""
        if self.link is not None:
            self.link.close()
        self.link, self.said = None, Said("away" if self.path else "no_control")

    def _look(self) -> None:
        now = time.monotonic()
        if self.link is None:
            link = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                link.settimeout(PATIENCE)
                link.connect(self.path)
            except OSError:
                link.close()
                raise
            self.link, self.due = link, now         # It stays "away" until there is an answer. Else a program that hangs would be there and away in turns
        elif self._ended(0):
            raise EOFError
        if now < self.due:
            return
        answer = self._answer("sensors")
        if answer.split()[:1] != ["ok"]:
            if self._ended(100):                        # Whoever ends says "error" too
                raise EOFError
            self.said, self.due = Said("old_program"), math.inf
            return
        words, before = dict(word.partition("=")[::2] for word in answer.split()[1:]), self.said
        state, version = before.version_state, before.version
        if state == "waiting" or words.get("opened") != before.words.get("opened"):     # The radio was opened again, maybe with another image
            state, version = self._version()
        self.said = said = Said(None, time.monotonic(), words, state, version)
        complete = "waiting" not in (state, *(self._part(said, name, {})["state"] for name in ("radio", "fpga")))
        self.due = now + (EVERY if complete else 0) - 0.1       # Else it is asked again in a second. 0.1: the calls are not exactly a second apart

    def _version(self) -> tuple:
        answer = self._answer("version")
        try:
            version = FpgaVersion.from_answer(answer)
        except ValueError:
            return "waiting", None
        if version is None:
            return "none" if "there=0" in answer.split() else "waiting", None
        return ("known", version) if version.known else ("none", None)

    def _ended(self, milliseconds: int) -> bool:
        """Nothing comes without a question, but the end"""
        poll = select.poll()
        poll.register(self.link, select.POLLIN)
        return bool(poll.poll(milliseconds))

    def _answer(self, request: str) -> str:
        self.link.settimeout(PATIENCE)
        self.link.sendall(request.encode() + b"\n")
        answer, end = b"", time.monotonic() + PATIENCE
        while not answer.endswith(b"\n"):
            self.link.settimeout(max(0.01, end - time.monotonic()))
            part = self.link.recv(4096)
            if not part:
                raise EOFError
            answer += part
            if len(answer) > LONGEST:
                raise OSError("the answer has no end")
        return answer.decode("utf-8", "replace")

    # ------------------------------------------------------------ the event ------------------------------------------------------------

    @staticmethod
    def _part(said: Said, name: str, kinds: dict) -> dict:
        """name: radio or fpga. kinds: for each name in the event that in the answer, and its limits"""
        age = number(said.words, f"{name}_age", 0, OLD)
        there = age is not None and time.monotonic() - said.at + age < OLD
        state = said.state or ("none" if said.words.get(f"{name}_there") == "0" else "known" if there else "waiting")
        return {"state": state, **{kind: {when: number(said.words, word + end, *limits) if state == "known" else None
                                          for when, end in (("now", ""), ("lowest", "_lowest"), ("highest", "_highest"))}
                                   for kind, (word, limits) in kinds.items()}}

    @staticmethod
    def _image(said: Said) -> dict:
        state, version = said.state or said.version_state, said.version
        if state != "known":
            return {"state": state, "text": None, "made": None, "commit": None, "changed": None}
        made = None
        with contextlib.suppress(ValueError):       # There is no such day
            made = version.made.isoformat(timespec="seconds").replace("+00:00", "Z")
        text = "".join(each if each.isprintable() or each == "\n" else "\ufffd" for each in version.text)
        return {"state": state, "text": text, "made": made, "commit": version.commit or None, "changed": version.changed if version.commit else None}

    def content(self) -> dict:
        said, now = self.said, time.monotonic()
        if now >= self.computer_due:
            self.computer, self.computer_due = temperature_of_computer(THERMAL), now + EVERY - 0.1
        state, warmth = self.computer
        return {"radio": self._part(said, "radio", {"temperature": ("radio", DEGREES)}), "fpga": self._part(said, "fpga", FPGA), "version": self._image(said),
                "computer": {"state": state, "temperature": {"now": warmth, "lowest": None, "highest": None}, "slows_down": self.slows_down}}

    def tell(self, viewers: list, send: Callable) -> None:
        """Every page gets what is new for it. To call every second, and when there is a new page. send: gets a page and the content"""
        if self.path and any(viewer not in self.told for viewer in viewers):
            end = time.monotonic() + FIRST
            while time.monotonic() - self.asked > 2 * SOON and time.monotonic() < end:     # Nobody has asked the radio for a while, as there was no page
                time.sleep(0.01)
        content, now, told = self.content(), time.monotonic(), {}
        for viewer in viewers:
            before, at = self.told.get(viewer, (None, -math.inf))
            if content != before and now - at >= SOON:
                send(viewer, content)
                before, at = content, now
            told[viewer] = before, at
        self.told = told
