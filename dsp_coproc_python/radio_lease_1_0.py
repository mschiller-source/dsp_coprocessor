# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Other programs borrow the radio from radio_view, and it goes back to what it was before.

A program says with POST /lease what it needs, how important that is, and for how long. It repeats this before that time is over, which is how the radio
comes back if the program ends without a word. The answer says whether it has the radio or waits. Of all that want the radio, the highest priority
has it, and the others wait. Who sets the radio or records in the page comes before every number: the program loses the radio at once, and can have it again
when nobody has touched the page for QUIET seconds."""

import contextlib
import json
import os
import re
import threading
import time
import traceback
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable, NamedTuple, Optional

QUIET = 1800.0                      # s after somebody has used the page
LEAST_TIME, MOST_TIME = 5, 3600     # s that a program can ask for at once
PRIORITIES = range(1, 100)
MOST_LEASES = 16
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 _.-]{0,39}")
SETTINGS = ("mode", "connector", "center", "bands", "gain")


class Lease(NamedTuple):
    name: str
    priority: int
    settings: dict
    until: float                    # monotonic
    since: float                    # as until. Of two with the same priority, the older one comes first


class Leases:
    """`change` sets the radio, or raises `refused`. `state` gives the settings now, or None. `records` says whether a recording runs"""

    def __init__(self, change: Callable, state: Callable, records: Callable, refused: type, tell: Callable = lambda content: None,
                 file: Optional[str] = None, quiet: float = QUIET, clock: Callable = time.monotonic):
        self._change, self._state, self._records, self.refused, self._tell = change, state, records, refused, tell
        self.file, self.quiet, self.clock = file and Path(file), quiet, clock
        self.lock = threading.RLock()            # also while the radio is set: so a page waits for that, and is not refused
        self.wanted = {}                         # name -> Lease
        self.active: Optional[str] = None
        self.before: Optional[dict] = None       # the settings that come back
        self.during: Optional[dict] = None       # those that `active` has got
        self.used = -float("inf")                # when somebody has used the page
        self.interrupted: Optional[dict] = None
        self.problem: Optional[str] = None
        self.told = None
        self._return_after_a_restart()

    # ------------------------------------------------------------ for programs ------------------------------------------------------------

    def ask(self, wanted: dict) -> dict:
        """What POST /lease gets"""
        name = wanted.get("name")
        if not isinstance(name, str) or not NAME.fullmatch(name):
            raise self.refused(400, "name has to be 1 to 40 letters, digits, spaces, dots, - and _")
        if wanted.get("release") is True:
            with self.lock:
                self.wanted.pop(name, None)
                self.look()
                return self.describe(name)
        if unknown := set(wanted) - {"name", "priority", "seconds", "settings"}:
            raise self.refused(400, f"a lease has no {sorted(unknown)[0][:50]!r}")
        priority, seconds, settings = (wanted.get(key) for key in ("priority", "seconds", "settings"))
        if type(priority) is not int or priority not in PRIORITIES:
            raise self.refused(400, f"priority is a whole number from {PRIORITIES[0]} to {PRIORITIES[-1]}, and the highest comes first")
        if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not LEAST_TIME <= seconds <= MOST_TIME:
            raise self.refused(400, f"seconds is from {LEAST_TIME} to {MOST_TIME}. Ask again before they are over to keep the radio")
        if not isinstance(settings, dict) or not settings or set(settings) - set(SETTINGS):
            raise self.refused(400, f"settings has some of {', '.join(SETTINGS)}")
        with self.lock:
            old, now = self.wanted.get(name), self.clock()
            if old is None and len(self.wanted) >= MOST_LEASES:
                raise self.refused(409, "too many programs want the radio")
            self.wanted[name] = Lease(name, priority, settings, now + seconds, old.since if old else now)
            if old and old.settings != settings and self.active == name:
                self.during = None               # it is set again
            self.look()
            if self.problem and self._first() == name and self.active != name:
                problem = self.problem
                del self.wanted[name]            # the radio cannot do that
                self.look()
                raise self.refused(409, problem)
            return self.describe(name)

    # ------------------------------------------------------------- for pages --------------------------------------------------------------

    @contextlib.contextmanager
    def page(self, what: str):
        """Around everything that somebody does with the radio in a page. An error in there changes nothing here"""
        with self.lock:
            yield
            self._taken(f"somebody {what} in the page")
        self.tell()

    def take_back(self) -> None:
        """The radio goes back at once, and nobody borrows it while the page is in use"""
        with self.lock:
            if self.active:
                back = self.before
                if back:
                    self._change(back)
                self._taken("somebody took the radio back in the page")
        self.tell()

    def _taken(self, why: str) -> None:
        self.used = self.clock()
        if self.active:
            self._interrupt(why)

    def _interrupt(self, why: str) -> None:
        self.interrupted = {"name": self.active, "why": why, "utc": round(time.time())}
        self.active = self.before = self.during = None
        self._keep()

    # ------------------------------------------------------------- who has it -------------------------------------------------------------

    def _first(self) -> Optional[str]:
        return min(self.wanted.values(), key=lambda lease: (-lease.priority, lease.since)).name if self.wanted else None

    def waits_for(self) -> Optional[str]:
        """Why nobody may borrow the radio now"""
        if self._records():
            return "a recording runs"
        left = self.used + self.quiet - self.clock()
        return f"somebody has used the page: {max(left, 1):.0f} s are left" if left > 0 else None

    def look(self) -> None:
        """Every second, and when something has changed"""
        with self.lock:
            now = self.clock()
            self.wanted = {name: lease for name, lease in self.wanted.items() if lease.until > now}
            state, first = self._state(), self._first()
            if state is None:                    # no radio answers. What is known stays until it does
                self.problem = "no program with a radio answers"
                return self.tell()
            if self.active and self.during and state != self.during:
                self.used = now                  # by something that does not know of leases. That was on purpose, so it stays
                self._interrupt("another program has set the radio, or it was started again")
            if self.waits_for():
                self.problem = None
                return self.tell()               # also if the borrower has ended: a recording goes on with the settings that it has
            try:
                if first and (first != self.active or self.during is None):
                    self._give(first, state)
                elif first is None and self.active:
                    if self.before:
                        self._change(self.before)
                    self.active = self.before = self.during = None
                    self._keep()
                self.problem = None
            except self.refused as problem:
                self.problem = str(problem)
        self.tell()

    def _give(self, name: str, state: dict) -> None:
        before, settings = self.before or state, self.wanted[name].settings
        # A band keeps its distance to the center, unless the program says where it has to be
        base = {key: value for key, value in before.items() if key != "bands" or settings.get("center", before["center"]) == before["center"]}
        self.before = before
        self._keep()                             # before the radio is set: if this program ends in between, the next one can put it right
        try:
            self._change({**base, **settings})
        except self.refused:
            if self.active is None:
                self.before = None
                self._keep()
            raise
        self.active, self.interrupted, self.during = name, None, self._state()
        self._keep()

    def describe(self, name: Optional[str] = None) -> dict:
        with self.lock:
            now = self.clock()
            if name is not None:
                lease, state = self.wanted.get(name), "active" if self.active == name else "waiting" if name in self.wanted else "none"
                other = f"{self.active} has the radio" if self.active else self.problem
                return {"ok": True, "state": state, "why": (self.waits_for() or other) if state == "waiting" else None,
                        "seconds": round(lease.until - now) if lease else None}
            return {"active": self.active, "interrupted": self.interrupted, "waits_for": self.waits_for() if self.wanted else None, "before": self.before,
                    "problem": self.problem, "leases": [{"name": lease.name, "priority": lease.priority, "settings": lease.settings,
                                                         "state": "active" if lease.name == self.active else "waiting"}
                                                        for lease in sorted(self.wanted.values(), key=lambda lease: (-lease.priority, lease.since))]}

    def tell(self) -> None:
        """The pages, if there is something new"""
        content = self.for_pages()
        if content != self.told:
            self.told = content
            self._tell(content)

    def for_pages(self) -> dict:
        """Without what changes every second"""
        content = self.describe()
        return {"active": content["active"], "interrupted": content["interrupted"], "waiting": [lease["name"] for lease in content["leases"]
                                                                                              if lease["state"] == "waiting"]}

    # ---------------------------------------------------------- after a power cut ---------------------------------------------------------

    def _keep(self) -> None:
        if self.file is None:
            return
        try:
            if self.before is None:
                self.file.unlink(missing_ok=True)
                return
            new = self.file.with_suffix(".new")
            new.write_text(json.dumps({"before": self.before, "during": self.during}))
            os.replace(new, self.file)
        except OSError:
            traceback.print_exc()                # the radio can be borrowed without that too

    def _return_after_a_restart(self) -> None:
        """This program ended while the radio was borrowed. If the radio still has those settings, it gets the old ones with the first look()"""
        if self.file is None:
            return
        try:
            kept = json.loads(self.file.read_text())
            before, during = kept["before"], kept["during"]
        except (OSError, ValueError, KeyError, TypeError):
            return
        if isinstance(before, dict) and set(before) <= set(SETTINGS):
            self.active, self.before, self.during = "a program of before", before, during


class Borrowed:
    """For programs: `with Borrowed(...) as radio: radio.wait(60)`. A thread keeps asking, also while another one has the radio"""

    def __init__(self, url: str, name: str, priority: int, settings: dict, seconds: float = 30.0):
        self.url, self.name, self.seconds = url.rstrip("/") + "/lease", name, seconds
        self.request = {"name": name, "priority": priority, "seconds": seconds, "settings": settings}
        self.active, self.why, self.ended = threading.Event(), "not asked yet", threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _post(self, content: dict) -> dict:
        request = urllib.request.Request(self.url, json.dumps(content).encode(), {"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=60) as answer:
            return json.load(answer)

    def _run(self) -> None:
        while not self.ended.is_set():
            try:
                answer = self._post(self.request)
                active, self.why = answer["state"] == "active", answer["why"]
            except (OSError, ValueError, KeyError) as problem:
                active, self.why = False, str(problem)
            (self.active.set if active else self.active.clear)()
            self.ended.wait(min(self.seconds / 4, 5))

    def wait(self, seconds: float) -> bool:
        """Whether the radio is there, after at most this time"""
        return self.active.wait(seconds)

    def __enter__(self) -> "Borrowed":
        self.thread.start()
        return self

    def __exit__(self, *_) -> None:
        self.ended.set()
        self.thread.join(70)
        self.active.clear()
        with contextlib.suppress(OSError, ValueError, urllib.error.URLError):
            self._post({"name": self.name, "release": True})
