# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Recordings for the radio in a web browser: it starts record_samples, lists what is there, and sends it to browsers. See docs/radio_view.md

A place for recordings can be on a file server that is away, and then everything that touches it waits, maybe for ever. So all of that is in threads that nobody
waits for without a limit: see Place.ask(). Only a download reads its file in the thread of its own request.
"""
import argparse
import collections
import contextlib
import ctypes
import dataclasses
import datetime
import email.utils
import errno
import json
import math
import os
import platform
import queue
import re
import select
import signal
import socket
import stat
import subprocess
import threading
import time
import traceback
from pathlib import Path
from typing import Callable, NamedTuple, Optional
from urllib.parse import quote, unquote

import numpy as np

from dsp_coproc_python.sample_ring_1_0 import connector_names

RECORDER = Path(__file__).resolve().parents[1] / "build" / "software" / "record_samples"
DESCRIPTION, NEW_DESCRIPTION, PROGRAM, VERSION = "recording.json", "recording.json.new", "record_samples", 1
KEEP = 1e9                                 # bytes that stay free on each place: it can be the disk that the computer itself needs. record_samples sees to it
MOST_SECONDS, MOST_FILES, MOST_DESCRIPTION = 1e6, 16, 1 << 24
REPORT = 0.5                               # seconds from one line of record_samples to the next
BEGIN = 30.0                               # seconds until a recording has to be on its way. The disks of a file server may have to start first
NO_SAMPLES = 3.0                           # seconds that record_samples may wait for them
ANSWER, LIST, DELETE = 10.0, 3.0, 30.0     # seconds for a file, for a list, and to delete a recording
LATE = 60.0                                # seconds that a list is good for which has taken longer than that
HANGS, LOOK = 3.0, 5.0                     # seconds, after which a place counts as away, and from one look at it to the next
THREADS, READERS = 8, 8                    # for each place, and more that only read samples for an analysis. If all of them hang, there are no more
FORCE = 10.0                               # seconds after a stop, from which on another one kills the program
END = 20.0                                 # seconds that a recording has to end when the view ends
FRESH = 30.0                               # seconds: a recording.json that was written since then belongs to a recording that goes on. They come every 2 s
WATCH = 4.0                                # seconds without a new one, before the rest of a recording that was interrupted may be deleted
MOST_DOWNLOADS, DOWNLOAD_RATE = 3, 10.0    # MB/s, while a recording goes on
PIECE, SMALL_PIECE = 1 << 18, 1 << 16      # bytes of a download in one go, and while a recording goes on
BEHIND, PAUSE = 0.3, 10.0                  # seconds: if a recording is more than that behind, or loses a sample, no download sends anything for so long
ASK = 0.25                                 # seconds after which a download that waits looks again if it may go on, and if its browser is still there
MISSING = 1.0                              # seconds after which nobody waits any more for a download that has not asked again
STALL = 30.0                               # seconds that a browser may take nothing
GIVEN_UP = 1.0                             # seconds that an analysis has to end before its recording is deleted
KEPT = 2                                   # files of each place whose gaps stay in the memory, for the next picture

BANDS = {61.44e6: "wide", 15.36e6: 0, 5.12e6: 1, 10.24e6: 2}   # by the rate, as recording.json does not know the channels
CORRECTIONS, MOST_PPM = ("off", "gps", "fixed"), 1000           # of the clock of the samples. record_samples writes nothing else
AWAY = (errno.ENOENT, errno.ENOTDIR, errno.ELOOP, errno.ENAMETOOLONG)   # nothing there with this name, or a link, which nobody follows here
# What record_samples says about its end, for somebody who only knows the page
REASONS = {"stopped by a signal": "it was stopped, or the view of the radio has ended",    # Place.ended knows which of them, but only until the view ends
           "the program that writes the samples has ended": "the settings were changed, or the program with the radio has ended",
           "the program that writes the samples has ended with an error": "the radio has failed"}
CORRECTED = r"(?:; clock correction (off|gps|fixed)(?:, (\S+) to (\S+) ppm(, not settled)?)?)?"
SAID = re.compile(r"(\d+) s: up to ([\d.]+) s behind, and the rings and the buffer hold ([\d.]+) s; lost by the radio ([\d.]+) s in (\d+) gaps, by the recorder ([\d.]+) s"
                  + CORRECTED)
AT_THE_END = re.compile(r"([\d.]+) s in .*; lost by the radio ([\d.]+) s in (\d+) gaps, by the recorder ([\d.]+) s" + CORRECTED)
WHY = re.compile(r"(?:complete|record_samples: stopped early): (.*)")
ANTENNA = re.compile(r"[\w.-]{1,20}", re.ASCII)                 # its name, as record_samples and usrp_source --connected allow it
UTC = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z", re.ASCII)
RANGE = re.compile(r"\s*bytes\s*=\s*(\d{0,20})\s*-\s*(\d{0,20})\s*", re.ASCII | re.IGNORECASE)


class Refused(Exception):
    """What somebody wants is not possible, or not now"""

    def __init__(self, code: int, text: str):
        super().__init__(text)
        self.code = code


class Stopped(Exception):
    """Nobody waits for it any more"""


def wait_for(lock, seconds: float, gone: Callable) -> bool:
    """Takes a lock or a semaphore. False if that was not possible for so long, and Stopped if gone() says that the browser is not there any more"""
    end = time.monotonic() + seconds
    while not gone():
        if lock.acquire(timeout=0.05):
            return True
        if time.monotonic() > end:
            return False
    raise Stopped


# ------------------------------------------------------------- what is on the disk -------------------------------------------------------------

class File(NamedTuple):
    name: str
    size: int                              # bytes of a sample on the disk: 2, or 4 for sc16
    rate: float
    center: float
    samples: int
    download: str                          # its name for a browser


def _number(value, least: float, most: float, kinds: tuple = (int, float)):
    """ValueError if it is none of these kinds or not in this range, also for NaN"""
    if isinstance(value, bool) or not isinstance(value, kinds) or not least <= value <= most:
        raise ValueError("not a number that can be there")
    return value


def _missing(first, count) -> int:
    """The samples of a gap in a recording.json"""
    _number(first, 0, 1 << 60, (int,))
    return _number(count, 0, 1 << 60, (int,))


def correction_of(mode: str, first=None, last=None, settled=True) -> dict:
    """As in recording.json. ValueError if record_samples does not write such a thing"""
    if mode not in CORRECTIONS or not isinstance(settled, bool):
        raise ValueError("no correction of the clock")
    ppm = {} if mode == "off" else {"ppm_first": first, "ppm_last": last}
    return {"mode": mode, **{name: _number(value, -MOST_PPM, MOST_PPM) for name, value in ppm.items()}, **({} if settled else {"settled": False})}


def megahertz(hertz: float) -> str:
    """At least 3 digits behind the point, and as many as it takes for a whole number of Hz"""
    text = f"{hertz / 1e6:.6f}"
    return text[:-3] + text[-3:].rstrip("0")


class Recording:
    """What a recording.json says. ValueError if it is not from record_samples, or has something in it that this program does not write.
    large: it has so many gaps that only its beginning was read, without the files. That is enough to show the recording, and to delete it"""

    def __init__(self, text: bytes, large: bool = False):
        def refuse(word: str):
            raise ValueError(word)

        try:
            # An antenna can have the name `files` too
            content = json.loads(text.partition(b'"files": [')[0] + b'"files": []}' if large else text, parse_constant=refuse)
        except RecursionError:
            raise ValueError("too deep") from None
        try:
            if (content["program"], content["version"]) != (PROGRAM, VERSION) or content["state"] not in ("running", "complete", "stopped"):
                raise ValueError("another program or version")
            if not UTC.fullmatch(content["utc"]) or not isinstance(content["reason"], str) or not (large or 1 <= len(content["files"]) <= MOST_FILES):
                raise ValueError("wrong entries")
            self.state, self.reason, self.utc, self.large = content["state"], content["reason"][:300], content["utc"], large
            self.clock_set = "No time server" not in str(content.get("utc_remark"))
            self.seconds, clock = _number(content["seconds"], 0, 1e12), content.get("clock_correction")
            # None: nobody knows. It is there only if the program with the radio has said it
            self.clock_correction = None if clock is None else correction_of(
                clock["mode"], clock.get("ppm_first"), clock.get("ppm_last"), clock.get("settled", True))
            self.power_saving = content.get("power_saving")     # in the FPGA of the radio. None as above
            if not isinstance(self.power_saving, (bool, type(None))):
                raise ValueError("wrong entries")
            # None: nobody knows, or a later program writes something that this one does not know. All the rest is good then
            connector, antenna = content.get("connector"), content.get("antenna")
            self.connector = connector if connector in connector_names() else None
            self.antenna = antenna if self.connector and isinstance(antenna, str) and ANTENNA.fullmatch(antenna) else None
            stamp = datetime.datetime.strptime(self.utc, "%Y-%m-%dT%H:%M:%S.%fZ").strftime("%Y-%m-%d_%H%M%SZ")
            self.description, self.files = f"{stamp}_{DESCRIPTION}", []
            self.lost_by_radio = self.lost_by_recorder = 0.0
            self.gaps = 0
            for n, entry in enumerate(content["files"]):
                if entry["format"] not in ("sc8", "sc16") or entry["name"] != f"samples-{n}.{entry['format']}":
                    raise ValueError("another file")      # Nothing else is ever opened: not what a recording.json of somebody else names
                rate, center = _number(entry["rate"], 1e-3, 1e12), _number(entry["center"], -1e15, 1e15)
                samples = _number(entry["samples"], 0, 1 << 60, (int,))
                radio, recorder = ([_missing(*gap) for gap in entry[name]] for name in ("lost_by_radio", "lost_by_recorder"))
                self.lost_by_radio, self.lost_by_recorder = max(self.lost_by_radio, sum(radio) / rate), max(self.lost_by_recorder, sum(recorder) / rate)
                self.gaps = max(self.gaps, len(radio) + _number(entry["unlisted_gaps_of_radio"], 0, 1 << 60, (int,)))
                name = f"{stamp}_{megahertz(center)}MHz_{f'{rate / 1e6:.6f}'.rstrip('0').rstrip('.')}MSPS{f'_{self.connector}' if self.connector else ''}"
                double = sum(file.download.startswith(name) for file in self.files)
                self.files.append(File(entry["name"], 2 if entry["format"] == "sc8" else 4, rate, center, samples,
                                       f"{name}{f'_{double + 1}' if double else ''}.sc8"))
        except (KeyError, TypeError, AttributeError, OverflowError) as problem:
            raise ValueError(f"wrong entries: {problem}") from None

    @property
    def speed(self) -> float:
        """MB/s on the disk"""
        return sum(file.size * file.rate for file in self.files) / 1e6

    @property
    def names(self) -> list:
        """Of all its files with samples, or that it can have"""
        return [f"samples-{n}.{form}" for n in range(MOST_FILES) for form in ("sc8", "sc16")] if self.large else [file.name for file in self.files]

    def for_download(self, text: bytes) -> bytes:
        """The same recording.json, but about the files as a browser gets them: with their names there, and all of them sc8"""
        content = json.loads(text)
        content["files"] = [entry | {"name": file.download, "format": "sc8"} for entry, file in zip(content["files"], self.files)]
        # Not with indent=1, which takes seconds for many gaps
        return ("{" + ",\n ".join(f"{json.dumps(name)}: {json.dumps(value)}" for name, value in content.items()) + "}\n").encode()


class Known(NamedTuple):
    """A recording as it was found the last time"""
    identity: tuple                        # of its recording.json. Whenever something in it changes, there is another one
    recording: Recording
    written: float                         # when that was, by the clock of the place
    since: float                           # when somebody has seen here that it has changed (time.monotonic()), or -inf


def merged(gaps: list, samples: int) -> np.ndarray:
    """[first, end] of what is missing, in order and without those that touch each other. gaps: [first, count]"""
    found = np.array(gaps, np.int64).reshape(-1, 2)
    found = np.clip(np.stack([found[:, 0], found[:, 0] + found[:, 1]], axis=1), 0, samples)
    found = found[found[:, 1] > found[:, 0]]
    found = found[np.argsort(found[:, 0], kind="stable")]
    if not len(found):
        return found
    ends = np.maximum.accumulate(found[:, 1])
    begins = np.concatenate([[True], found[1:, 0] > ends[:-1]])
    return np.stack([found[begins, 0], ends[np.append(np.flatnonzero(begins)[1:] - 1, len(ends) - 1)]], axis=1)


def proper(name: str) -> bool:
    """A folder that can be in the list, and in an address"""
    return bool(name) and name[0] != "." and "/" not in name and name.isprintable()      # Bytes that are no UTF-8 are not printable either


def _identity(info: os.stat_result) -> tuple:
    return info.st_ino, info.st_mtime_ns, info.st_size


def _open_file(folder: int, name: str):
    """Only a file, and no link to one. A pipe would keep us waiting, but for O_NONBLOCK"""
    file = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=folder)
    if not stat.S_ISREG(os.fstat(file).st_mode):
        os.close(file)
        raise ValueError("no file")
    return open(file, "rb", buffering=0)


def _is_file(folder: int, name: str) -> Optional[int]:
    """Its size, or None if there is no such file"""
    try:
        info = os.stat(name, dir_fd=folder, follow_symlinks=False)
    except OSError as problem:
        if problem.errno in AWAY:
            return None
        raise
    return info.st_size if stat.S_ISREG(info.st_mode) else None


class Answer:
    """Of a thread that touches a place"""

    def __init__(self, place: str):
        self.place, self.done, self.value, self.problem, self.late = place, threading.Event(), None, None, False

    def wait(self, end: float):
        if not self.done.wait(max(0.0, end - time.monotonic())):
            self.late = True
            raise Refused(503, f"{self.place} does not answer")
        if isinstance(self.problem, ValueError) or isinstance(self.problem, OSError) and self.problem.errno in AWAY:
            raise Refused(404, "there is no such recording")
        if isinstance(self.problem, OSError):
            raise Refused(503, f"{self.place}: {self.problem.strerror}")       # without its path
        if self.problem is not None:
            raise self.problem
        return self.value


class Place:
    """A folder for recordings, with a name. rate: MB/s that it takes, or None if nobody knows"""

    def __init__(self, name: str, path: str, rate: Optional[float]):
        self.name, self.path, self.rate = name, path, rate
        self.there, self.problem = False, "it was not looked at yet"
        self.room: Optional[int] = None                     # bytes for recordings
        self.own: Optional[str] = None                      # the folder of the recording of this program that goes on there
        self.others = 0.0                                   # MB/s of recordings there that somebody has started by hand
        self.begun: Optional[float] = None                  # since when somebody looks at it, and it has not answered
        self.wake, self.threads, self.readers = threading.Event(), threading.BoundedSemaphore(THREADS), threading.BoundedSemaphore(READERS)
        self.known: dict = {}                               # folder -> Known
        self.opening, self.gaps = threading.Lock(), {}      # (folder, file) -> (identity of recording.json, Recording, what merged() makes), of the last files
        self.late = -math.inf, []                           # when the last list came that nobody had waited for, and what is in it
        self.ended: dict = {}                               # folder -> why, of the recordings of this program that have ended

    @classmethod
    def of(cls, text: str) -> "Place":
        """NAME=PATH[,MB/s], for argparse"""
        name, _, path = text.partition("=")
        before, comma, last = path.rpartition(",")
        rate = None
        if comma and re.fullmatch(r"\d+(\.\d*)?|\.\d+", last, re.ASCII):
            path, rate = before, float(last)
        if not path or not proper(name) or name != name.strip() or len(name) > 40 or rate == 0:
            raise argparse.ArgumentTypeError(f"{text!r} is not NAME=PATH or NAME=PATH,MB/s, such as \"SD card=/recordings,33\"")
        return cls(name, os.path.abspath(path), rate)

    # ---- without waiting ----

    @property
    def hangs(self) -> bool:
        begun = self.begun
        return begun is not None and time.monotonic() - begun > HANGS

    def state(self) -> dict:
        if self.hangs:
            return {"name": self.name, "there": False, "problem": "it does not answer", "room": None, "rate": self.rate, "others": 0.0}
        return {"name": self.name, "there": self.there, "problem": self.problem, "room": self.room, "rate": self.rate, "others": self.others}

    def start(self, function: Callable, end: float, threads: Optional[threading.Semaphore] = None) -> Answer:
        """In a thread of its own. If nobody waits for it any more it goes on alone, and ends when the place answers. threads: how many there can be, if not
        those for everything"""
        threads = threads or self.threads
        if self.hangs or not threads.acquire(timeout=max(0.0, end - time.monotonic())):
            raise Refused(503, f"{self.name} does not answer")
        answer = Answer(self.name)

        def work() -> None:
            try:
                answer.value = function()
            except Exception as problem:
                answer.problem = problem
            finally:
                threads.release()
                answer.done.set()

        threading.Thread(target=work, daemon=True).start()
        return answer

    def ask(self, function: Callable, seconds: float):
        """What this function returns, or Refused"""
        end = time.monotonic() + seconds
        return self.start(function, end).wait(end)

    # ---- in one of those threads: all of these may wait ----

    def names(self) -> list:
        with os.scandir(self.path) as entries:
            return [entry.name for entry in entries if proper(entry.name) and entry.is_dir(follow_symlinks=False)]

    def look(self) -> None:
        self.begun = time.monotonic()
        try:
            if not stat.S_ISDIR(os.stat(self.path).st_mode):
                raise NotADirectoryError(errno.ENOTDIR, "")
            info = os.statvfs(self.path)
            # A little less than there is: the file system needs some too, and another program may write there
            room = round(max(0, info.f_bavail * info.f_frsize - KEEP) / 1.01)
            found = True, None if os.access(self.path, os.W_OK | os.X_OK) else "nothing can be written there", room, self._others()
        except OSError as problem:
            found = False, "it is not there" + ("" if problem.errno in AWAY else f": {problem.strerror}"), None, 0.0
        self.there, self.problem, self.room, self.others = found
        self.begun = None

    def _others(self) -> float:
        """Only new folders and those that ran the last time are read, so this costs little"""
        found = 0.0
        for name in self.names():
            self.begun = time.monotonic()   # It answers
            with contextlib.suppress(OSError, ValueError):
                known = self.known.get(name)
                if not known or known.recording.state == "running" and name not in self.ended:
                    with self.folder(name) as (_, folder):
                        known, _ = self.read(name, folder)
                if name != self.own and self.runs(name, known):
                    found += known.recording.speed
        return round(found, 6)

    def prepare(self, rate: float, seconds: Optional[float]) -> str:
        """The name of a new folder, if the place can take so many MB a second and has room for them"""
        self.look()
        if self.problem:
            raise Refused(409, f"{self.name}: {self.problem}")
        if self.rate and rate + self.others > self.rate:
            others = f", of which a recording that was started by hand has {self.others:.1f}" if self.others else ""
            raise Refused(409, f"this has {rate:.1f} MB a second, and {self.name} takes only {self.rate:g}{others}")
        needs = rate * 1e6 * (seconds or 10)
        if needs > self.room:
            what = f"{seconds:.10g} s need" if seconds else "a recording without a length needs"
            raise Refused(409, f"{what} {needs / 1e6:.0f} MB, and {self.name} has only room for {self.room / 1e6:.0f} MB. "
                               f"The last {KEEP / 1e9:g} GB always stays free")
        name = stamp = time.strftime("%Y-%m-%d_%H%M%SZ", time.gmtime())
        number = 1
        while os.path.lexists(os.path.join(self.path, name)):
            number += 1
            name = f"{stamp}_{number}"
        return name

    @contextlib.contextmanager
    def folder(self, name: str):
        """Opened as a number, so that nobody can put another one in its place meanwhile. (this place, the folder)"""
        if not proper(name):
            raise ValueError("no such folder")
        place = os.open(self.path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        try:
            folder = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=place)
            try:
                yield place, folder
            finally:
                os.close(folder)
        finally:
            os.close(place)

    def read(self, name: str, folder: int) -> tuple:
        """(Known, what is in recording.json)"""
        with _open_file(folder, DESCRIPTION) as file:
            info = os.fstat(file.fileno())
            large = info.st_size > MOST_DESCRIPTION
            text = file.read(1 << 12) if large else file.readall()
        old = self.known.get(name)
        if old and old.identity == _identity(info):
            return old, text
        new = Known(_identity(info), Recording(text, large), info.st_mtime, time.monotonic() if old else -math.inf)
        self.known[name] = new
        return new, text

    def runs(self, name: str, known: Known) -> bool:
        """Somebody still writes it. The clock of a file server can be another one than ours, so what has changed here counts too"""
        if name == self.own:
            return True
        return known.recording.state == "running" and name not in self.ended and (
            abs(time.time() - known.written) < FRESH or time.monotonic() - known.since < FRESH)

    def scan(self) -> list:
        """All recordings, as they are in the list"""
        found, known = [], {}
        for name in self.names():
            try:
                with self.folder(name) as (_, folder):
                    info = os.stat(DESCRIPTION, dir_fd=folder, follow_symlinks=False)
                    old = self.known.get(name)
                    known[name] = old if old and old.identity == _identity(info) else self.read(name, folder)[0]
                    sizes = [_is_file(folder, file.name) for file in known[name].recording.files]
            except (OSError, ValueError):   # It is not from record_samples, or somebody has just deleted it
                known.pop(name, None)
                continue
            found.append(self._describe(name, known[name], sizes, self.runs(name, known[name])))
        self.known = known
        return found

    def _describe(self, name: str, known: Known, sizes: list, runs: bool) -> dict:
        recording, url = known.recording, f"/recordings/{quote(self.name, safe='')}/{quote(name, safe='')}"
        state = "running" if runs else "interrupted" if recording.state == "running" else recording.state
        reason = {"running": "", "interrupted": "the power went off, or its program was killed"}.get(
            state, self.ended.get(name) or REASONS.get(recording.reason, recording.reason))
        missing = [] if runs else [file.name for file, size in zip(recording.files, sizes) if size is None]
        short = [] if runs else [file.name for file, size in zip(recording.files, sizes) if size is not None and size < file.samples * file.size]
        problems = [f"{', '.join(names)} {'is' if len(names) == 1 else 'are'} {what}" for names, what in ((missing, "missing"), (short, "too short")) if names]
        if recording.large:
            problems.append(f"{DESCRIPTION} has too many gaps for this page. The samples are still in {self.name}")
        files = [] if runs else [file for file in recording.files if file.name not in missing + short]
        return {"place": self.name, "folder": name, "url": url, "utc": recording.utc, "clock_set": recording.clock_set,
                "seconds": round(recording.seconds, 3), "state": state, "reason": reason,
                "problem": ", and ".join(problems) or None, "lost_by_radio": round(recording.lost_by_radio, 6), "gaps": recording.gaps,
                "lost_by_recorder": round(recording.lost_by_recorder, 6), "clock_correction": recording.clock_correction, "power_saving": recording.power_saving,
                "connector": recording.connector, "antenna": recording.antenna,
                "bytes": sum(2 * file.samples for file in files),
                "files": [{"channel": BANDS.get(file.rate), "center": file.center, "rate": file.rate, "bytes": 2 * file.samples, "name": file.download,
                           "url": f"{url}/{file.name}"} for file in files],
                "description": None if runs or recording.large else {"name": recording.description, "url": f"{url}/{DESCRIPTION}"}}

    def open(self, name: str, wanted: str) -> "Download":
        """A file of a recording. Only names that recording.json has, or its own"""
        with self.folder(name) as (_, folder):
            known, text = self._over(name, folder)
            recording = known.recording
            if wanted == DESCRIPTION and not recording.large:
                return Download(self, None, recording.for_download(text), False, recording.description, 0, "", "")
            file, source = self._samples(recording, folder, wanted)
            info = os.fstat(source.fileno())
            return Download(self, source, b"", file.size == 4, file.download, 2 * file.samples, f'"{info.st_ino:x}-{info.st_mtime_ns:x}-{file.samples:x}"',
                            email.utils.formatdate(info.st_mtime, usegmt=True))

    def open_samples(self, name: str, wanted: str) -> tuple:
        """(File, the open file, its gaps as from merged()) of a file with samples, for an analysis. One after the other, with `opening`: a recording.json with
        hundreds of thousands of gaps takes seconds and more than 100 MB while it is read. So that is done once, and not for each picture"""
        with self.folder(name) as (_, folder):
            identity, recording, gaps = self.gaps.pop((name, wanted), (None, None, None))
            if identity != _identity(os.stat(DESCRIPTION, dir_fd=folder, follow_symlinks=False)):
                known, text = self._over(name, folder)
                identity, recording, gaps = known.identity, known.recording, None
            file, source = self._samples(recording, folder, wanted)
            if gaps is None:
                entry = next(entry for entry in json.loads(text)["files"] if entry["name"] == wanted)
                gaps = merged(entry["lost_by_radio"] + entry["lost_by_recorder"], file.samples)
            self.gaps = dict([*self.gaps.items(), ((name, wanted), (identity, recording, gaps))][-KEPT:])
            return file, source, gaps

    def _over(self, name: str, folder: int) -> tuple:
        """(Known, what is in recording.json), if nobody writes it any more"""
        known, text = self.read(name, folder)
        if self.runs(name, known):
            raise Refused(409, "this recording is not over yet")
        return known, text

    @staticmethod
    def _samples(recording: Recording, folder: int, wanted: str) -> tuple:
        """(File, the open file)"""
        file = next((file for file in recording.files if file.name == wanted), None)
        if file is None:
            raise ValueError("no such file")
        source = _open_file(folder, file.name)
        if os.fstat(source.fileno()).st_size < file.samples * file.size:
            source.close()
            raise Refused(409, f"{file.name} is shorter than {DESCRIPTION} says")
        return file, source

    def remove(self, name: str) -> bool:
        """What record_samples has made, and the folder if nothing else is in it. Returns whether something else is"""
        with self.folder(name) as (place, folder):
            known, _ = self.read(name, folder)
            if not self.runs(name, known) and known.recording.state == "running" and name not in self.ended:
                time.sleep(WATCH)           # It looks as if it was interrupted long ago. But the clocks may be wrong, and it would be a pity
                known, _ = self.read(name, folder)
            if self.runs(name, known):
                raise Refused(409, "this recording is not over yet")
            # recording.json last: if this is interrupted too, the rest is still in the list
            for file in (*known.recording.names, NEW_DESCRIPTION, DESCRIPTION):
                if _is_file(folder, file) is not None:
                    os.unlink(file, dir_fd=folder)
            self.known.pop(name, None)
            try:
                os.rmdir(name, dir_fd=place)
            except OSError:
                return True
            return False


# ------------------------------------------------------------- a recording on its way -------------------------------------------------------------

class Progress(NamedTuple):
    seconds: float = 0.0
    behind: Optional[float] = None
    holds: Optional[float] = None
    lost_by_radio: float = 0.0
    gaps: int = 0
    lost_by_recorder: float = 0.0
    clock_correction: Optional[dict] = None


class Job:
    """One run of record_samples, and what it says"""
    KEYS = ("place", "folder", "channels", "wanted", "seconds", "bytes", "rate", "lost_by_radio", "gaps", "lost_by_recorder", "behind", "holds",
            "clock_correction")

    def __init__(self, place: Place, folder: str, channels: list, wanted: Optional[float], rate: float, rings: list):
        """rate: MB/s"""
        self.place, self.folder, self.channels, self.wanted, self.rate, self.rings = place, folder, channels, wanted, rate, rings
        self.process: Optional[subprocess.Popen] = None
        self.lock = threading.Lock()                        # for the process, and for the two below
        self.why, self.stopped_at = None, 0.0               # why this program has stopped it, and when
        self.begun, self.over, self.started = threading.Event(), threading.Event(), time.monotonic()
        self.progress, self.before = Progress(), 0.0        # before: how far behind it was in the line before
        self.lines = 0                                      # with how it goes
        self.trouble = -math.inf                            # when it was too far behind or has lost something, the last time
        self.waits: Optional[float] = None                  # since when it waits for samples
        self.said, self.reason, self.ends = "", "", False
        self.result: Optional[dict] = None

    def _clean(self, text: str) -> str:
        """Without the paths of this computer, which are nobody's business"""
        text = text.replace(self.place.path, self.place.name)
        return re.sub(r"(?<![\w.)])/[^\s:,]+", "a file", text)

    @staticmethod
    def _corrected(found: re.Match) -> Optional[dict]:
        mode, first, last, unsettled = found.groups()[-4:]
        return mode and correction_of(mode, first and float(first), last and float(last), not unsettled)

    def take(self, line: str) -> None:
        line = line.strip()
        if found := SAID.fullmatch(line):
            seconds, behind, holds, radio, gaps, recorder = map(float, found.groups()[:6])
            self.before, before, old = behind, self.before, self.progress
            self.lines += 1
            if behind > BEHIND or (radio, gaps, recorder) != (old.lost_by_radio, old.gaps, old.lost_by_recorder):
                self.trouble = time.monotonic()
            seconds = min(max(self.lines * REPORT, seconds - 0.5), seconds + 0.5)      # It only says whole ones
            self.progress, self.waits = Progress(seconds, max(behind, before), holds, radio, int(gaps), recorder, self._corrected(found)), None
            self.begun.set()
        elif found := AT_THE_END.fullmatch(line):
            seconds, radio, gaps, recorder = map(float, found.groups()[:4])
            self.progress, self.ends = Progress(seconds, None, None, radio, int(gaps), recorder, self._corrected(found)), True
        elif line.startswith("waiting for samples"):
            self.waits = self.waits or time.monotonic()
        elif found := WHY.fullmatch(line):
            self.reason = found[1]
        elif line and "OF SAMPLES" not in line and not line.startswith("record_samples: the places of"):
            self.said = line.partition(": ")[2] or line

    def finish(self, code: int) -> None:
        """code: of the program"""
        begun = self.begun.is_set()
        if self.ends:                                       # 3: some samples are missing, but it is as long as it should be
            state, reason = "complete" if code in (0, 3) else "stopped", self.why or REASONS.get(self.reason, self.reason) or self.said
        elif code == 2:
            state, reason = "failed", f"{PROGRAM} is an older one: make -C software/sample_ring"
        elif code < 0:                                      # It has not come to its last line
            state = "stopped" if begun else "failed"
            reason = f"{self.why}, by force. The end can be missing" if begun and self.why else f"its program was ended by the signal {-code}"
        else:
            state, reason = "stopped" if begun else "failed", self.why or self.said or "its program has ended without a word"
        self.result = {**{key: value for key, value in self.describe().items() if key not in ("rate", "behind", "holds")},
                       "state": state, "reason": self._clean(reason), "ended": round(time.time(), 3)}

    def describe(self) -> dict:
        now = self.progress
        return dict(zip(self.KEYS, (self.place.name, self.folder, self.channels, self.wanted, now.seconds, round(now.seconds * self.rate * 1e6), self.rate,
                                    now.lost_by_radio, now.gaps, now.lost_by_recorder, now.behind, now.holds, now.clock_correction)))

    @property
    def calm(self) -> bool:
        """All goes well, so there may be downloads. Until the program has said for the first time how it goes, nobody knows"""
        return self.begun.is_set() and time.monotonic() - self.trouble > PAUSE

    @property
    def phase(self) -> str:
        return "ends" if self.why or self.ends else "runs" if self.begun.is_set() else "begins"

    def stop(self, why: str, force: bool = False) -> None:
        """As with Ctrl+C: what is in the files gets onto the disk. A second SIGINT would kill the program at once, so there is only one"""
        with self.lock:
            if self.why is None:
                self.why, self.stopped_at = why, time.monotonic()
                if self.process:
                    self.process.send_signal(signal.SIGINT)
            elif force and self.process and time.monotonic() - self.stopped_at > FORCE:
                self.process.kill()


def give_way() -> None:
    """This thread only gets what nobody else wants, of the processor and of the disk. Linux lets it go back to normal only as root, so it is for threads that
    end soon"""
    try:
        os.sched_setscheduler(0, os.SCHED_IDLE, os.sched_param(0))
    except OSError:
        os.setpriority(os.PRIO_PROCESS, 0, 19)              # For Linux, 0 is this thread and not the program
    if call := {"x86_64": 251, "aarch64": 30}.get(platform.machine()):      # ioprio_set, which Python does not have
        ctypes.CDLL(None).syscall(call, 1, 0, 3 << 13)      # for this thread, the class IDLE. If that fails, the disk goes by the processor


@dataclasses.dataclass(eq=False)
class Reader:
    """Somebody who reads a lot from a place, in a thread of its own that ends with it"""
    place: Place
    asked: float = dataclasses.field(default=-math.inf, init=False)     # for its turn, the last time (time.monotonic())
    used: float = dataclasses.field(default=0.0, init=False)            # seconds of the processor until then


@dataclasses.dataclass(eq=False)
class Download(Reader):
    """file: None for recording.json, which is in `text`. convert: from sc16. length: bytes for the browser"""
    file: object
    text: bytes
    convert: bool
    name: str
    length: int
    tag: str
    modified: str


class Traffic:
    """Which download may send something, and how much, and which analysis may read. While somebody records they come after everything else: one after the
    other, slowly, and not at all for some time after the recording had trouble"""

    def __init__(self, rate: float):
        self.rate = rate                                    # MB/s while somebody records. 0: none then
        self.lock, self.line, self.next = threading.Lock(), [], 0.0       # line: of all of them, in the order in which they have begun
        self.used = 0.0                                     # seconds of the processor

    def join(self, reader: Reader) -> None:
        with self.lock:
            # Those whose place does not answer may stay for ever, and nobody else should have to wait for that
            if isinstance(reader, Download) and sum(isinstance(each, Download) and not each.place.hangs for each in self.line) >= MOST_DOWNLOADS:
                raise Refused(503, f"{MOST_DOWNLOADS} downloads are on their way already")
            self.line.append(reader)

    def leave(self, reader: Reader) -> None:
        with self.lock:
            self.line.remove(reader)

    def count(self, reader: Reader) -> None:
        """What its thread has used of the processor. In this thread, again and again"""
        used = time.thread_time()
        with self.lock:
            self.used += used - reader.used
            reader.used = used

    def turn(self, download: Reader, job: Optional[Job], others: bool) -> tuple:
        """(bytes that it may send now, seconds until it may ask again if it may not send any). others: somebody records by hand"""
        now, place, rate = time.monotonic(), download.place, self.rate
        with self.lock:
            download.asked = now
            if job is None and not others:
                return PIECE, 0.0
            taken = place.others + (job.rate if job and job.place is place else 0)
            if place.rate and taken:                        # Then it gets only what the recording leaves
                rate = min(rate, max(1.0, place.rate - taken))
            # The first that still asks: it can also wait for its browser, or for a place that does not answer
            first = next(each for each in self.line if now - each.asked < MISSING)
            if not rate or first is not download or job and not job.calm:
                return 0, ASK
            begin = max(self.next, now - 0.05)              # so that it does not get slower when Linux wakes its thread too late
            if begin > now:
                return 0, min(begin - now, ASK)
            self.next = begin + SMALL_PIECE / (rate * 1e6)
            return SMALL_PIECE, 0.0


class Recordings:
    """All that the view of the radio does with recordings. sources(): the rings that have samples now, see View.sources()"""

    def __init__(self, places: list, recorder: str, memory: str, view_only: bool = False, download_rate: float = DOWNLOAD_RATE,
                 buffer: Optional[float] = None, control: Optional[str] = None):
        """control: the socket of the program with the radio"""
        self.places, self.recorder, self.memory, self.view_only = {place.name: place for place in places}, str(recorder), memory, view_only
        self.options = ([] if buffer is None else ["--buffer", repr(buffer)]) + (["--control", control] if control else [])
        if len(self.places) != len(places):
            raise ValueError("two places of --records have the same name")
        if not os.access(self.recorder, os.X_OK):
            raise ValueError(f"there is no {self.recorder} for --records: make -C software/sample_ring, or see --recorder")
        self.traffic = Traffic(download_rate)
        self.job: Optional[Job] = None                      # one at a time
        self.jobs, self.last, self.number, self.ended = queue.SimpleQueue(), None, 0, False
        self.lock = threading.Lock()                        # for a new job, and for those below
        self.loading, self.deleting = collections.Counter(), set()      # (place, folder) of downloads, and of what gets deleted
        self.analysing, self.analysed = collections.Counter(), threading.Condition(self.lock)      # the same of analyses, and that one has ended
        self.wake, self.told, self.told_at = threading.Event(), None, -math.inf
        self.publish = self.sources = None                  # both come with begin()
        self.viewers: Callable = list
        # It starts the programs, and they get its priority. So it is made here, before the view takes a lower one for all that comes later
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    @classmethod
    def of(cls, arguments: argparse.Namespace) -> Optional["Recordings"]:
        """What the command of the view says. None without --records. ValueError if it cannot work"""
        if not arguments.records:
            return None
        return cls(arguments.records, arguments.recorder, arguments.memory, arguments.view_only, arguments.download_rate, arguments.recorder_buffer,
                   arguments.control)

    @staticmethod
    def add_options(parser: argparse.ArgumentParser) -> None:
        parser.add_argument("--records", action="append", default=[], type=Place.of, metavar="NAME=PATH[,MB/s]",
                            help="a folder for recordings, with its name on the page and how much it takes. More than once if needed. Else there are none")
        parser.add_argument("--recorder", default=RECORDER, metavar="PATH", help="the program record_samples. Default: build/software/record_samples")
        parser.add_argument("--recorder-buffer", type=float, metavar="MB",
                            help="memory of record_samples between the samples and the files, while it runs. If not given, it chooses that itself: 256 at most")
        parser.add_argument("--download-rate", type=float, default=DOWNLOAD_RATE, metavar="MB/s",
                            help="for downloads while a recording goes on, or 0 if there have to be none then. Default: %(default)g. Else there is no limit")

    def begin(self, publish: Callable, viewers: Callable, sources: Callable) -> None:
        """publish(content) sends the event `recording` to all pages. viewers(): the pages that are open"""
        self.publish, self.viewers, self.sources = publish, viewers, sources
        for place in self.places.values():
            threading.Thread(target=self._watch, args=(place,), daemon=True).start()

    def end(self) -> None:
        with self.lock:
            self.ended, job = True, self.job
        if job:
            job.stop("the view of the radio has ended")
            job.over.wait(END)              # If it takes longer, record_samples goes on alone until all is on the disk
        self._wake_all()
        self.thread.join(1)

    def _wake_all(self) -> None:
        self.wake.set()
        for place in self.places.values():
            place.wake.set()

    def _changed(self) -> None:
        """The list is another one"""
        with self.lock:
            self.number += 1
        self.wake.set()

    # ---- the event ----

    @property
    def others(self) -> bool:
        """Somebody has started a recording by hand"""
        return any(place.others and not place.hangs for place in self.places.values())

    def event(self) -> dict:
        job = self.job
        return {"allowed": not self.view_only, "running": job is not None, "phase": job and job.phase, **(job.describe() if job else dict.fromkeys(Job.KEYS)),
                "last": self.last, "places": [place.state() for place in self.places.values()], "keep": round(KEEP),
                "download_rate": self.traffic.rate, "list": self.number}

    def greet(self, publish: Callable) -> None:
        """A new page. publish: only for this one"""
        publish(self.event())
        self._wake_all()

    def _run(self) -> None:
        """Starts the programs, and says every second how it goes. Never touches a place"""
        while not self.ended or self.job:
            self.wake.wait(1.0 if self.job or self.viewers() else None)
            self.wake.clear()
            try:
                with contextlib.suppress(queue.Empty):
                    self._start(self.jobs.get_nowait())
                self._tell()
            except Exception:               # that nobody has thought of. Without this thread the recording would end, and there would be no other one
                traceback.print_exc()

    def _tell(self) -> None:
        content, now = self.event(), time.monotonic()
        if self.publish and (content != self.told or content["running"] and now - self.told_at >= 0.95):
            self.told, self.told_at = content, now
            self.publish(content)

    def _watch(self, place: Place) -> None:
        """If it is there, how much room it has, and if somebody records there by hand, while that matters. In a thread for each place"""
        first = True
        while not self.ended:
            place.wake.clear()
            job = self.job
            # Also without a page as long as somebody records there by hand. Else nobody would see its end, and downloads would wait for ever
            pause = 1.0 if job and job.place is place else LOOK if self.viewers() or self.traffic.line or place.others else None
            if pause or first:
                first = False
                before, begun = place.state(), time.monotonic()
                place.look()
                now = place.state()
                # It is back, or was away for the pages until now, or somebody has begun or ended a recording by hand
                if any(now[key] != before[key] for key in ("there", "others")) or time.monotonic() - begun > HANGS:
                    self._changed()
                elif now != before:
                    self.wake.set()
            place.wake.wait(pause)

    # ---- to record ----

    def _place(self, name, code: int = 400) -> Place:
        place = self.places.get(name) if isinstance(name, str) else None
        if place is None:
            raise Refused(code, f"there is no such place. There is {', '.join(self.places)}" if code == 400 else "there is no such place")
        return place

    def record(self, wanted: dict) -> dict:
        """What POST /record gets"""
        if "stop" in wanted:
            if wanted != {"stop": True} or wanted["stop"] is not True:
                raise Refused(400, 'to stop a recording, there is only {"stop": true}')
            job = self.job
            if job is None:
                raise Refused(409, "there is no recording to stop")
            job.stop("it was stopped", force=True)
            self.wake.set()
            return {"ok": True}
        unknown = set(wanted) - {"place", "channels", "seconds"}
        if unknown:
            raise Refused(400, f"there is no setting {sorted(unknown)[0][:50]!r} for a recording")
        place, channels, seconds = self._place(wanted.get("place")), wanted.get("channels"), wanted.get("seconds")
        if channels != ["wide"] and (not isinstance(channels, list) or not channels or any(type(n) is not int or not 0 <= n <= 2 for n in channels)
                                     or len(set(channels)) != len(channels)):
            raise Refused(400, 'channels has to be a list of the subchannels 0, 1 and 2, or ["wide"]')
        if seconds is not None:
            try:
                seconds = float(_number(seconds, 0.01, MOST_SECONDS))
            except ValueError:
                raise Refused(400, f"seconds has to be a number up to {MOST_SECONDS:g}, or null") from None
        self._refuse_another()
        job = self._plan(place, channels if channels == ["wide"] else sorted(channels), seconds)
        with self.lock:
            self._refuse_another()          # The place can have taken long to answer
            self.job, place.own = job, job.folder
        self.jobs.put(job)
        self._wake_all()
        while not job.begun.wait(0.1):
            waits, now = job.waits, time.monotonic()
            if waits and now - waits > NO_SAMPLES:
                job.stop("no samples come from the radio")
            elif now - job.started > BEGIN:
                job.stop(f"{place.name} does not take the samples")
                raise Refused(503, f"{place.name} does not take the samples")
        if job.result and job.result["state"] == "failed":
            raise Refused(409, job.result["reason"])
        return {"ok": True, "place": place.name, "folder": job.folder}

    def _refuse_another(self) -> None:
        if self.ended:
            raise Refused(503, "the view of the radio ends")
        if self.job:
            raise Refused(409, "a recording is on its way already")

    def _plan(self, place: Place, channels: list, seconds: Optional[float]) -> Job:
        mode, rings = self.sources()
        if mode is None:
            raise Refused(409, "no samples come from the radio")
        if (mode == "wide") != (channels == ["wide"]):
            raise Refused(409, "the radio is in the mode of the full radio" if mode == "wide" else "the radio is in the mode with 3 subchannels")
        rings = rings if mode == "wide" else [rings[n] for n in channels]
        rate = round(sum(2 * rate for _, rate in rings) / 1e6, 6)
        folder = place.ask(lambda: place.prepare(rate, seconds), BEGIN)
        return Job(place, folder, channels, seconds, rate, [path for path, _ in rings])

    def _start(self, job: Job) -> None:
        # --parent: if this program is killed, the recording ends as with Ctrl+C, and does not go on without anybody until the disk is full
        command = [self.recorder, "--memory", self.memory, "--format", "sc8", "--report", str(REPORT), "--parent", str(os.getpid()),
                   "--keep", repr(KEEP), *self.options, *(["--seconds", repr(job.wanted)] if job.wanted else []), os.path.join(job.place.path, job.folder), *job.rings]
        try:
            with job.lock:
                if job.why is None:         # In a session of its own, Ctrl+C in a terminal does not get there too: a second one would kill it
                    job.process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                                   start_new_session=True, encoding="utf-8", errors="replace")
        except OSError as problem:
            job.why = f"record_samples does not start: {problem.strerror}"
        threading.Thread(target=self._follow, args=(job,), daemon=True).start()

    def _follow(self, job: Job) -> None:
        """What the program says, until it ends. In a thread for each recording"""
        code = 1
        if job.process:
            with job.process.stdout as lines:
                for line in lines:
                    begun = job.begun.is_set()
                    job.take(line)
                    if job.begun.is_set() != begun:
                        self._changed()
            code = job.process.wait()
        job.finish(code)
        job.place.ended[job.folder] = job.result["reason"]
        self.last, self.job, job.place.own = job.result, None, None
        job.begun.set()
        job.over.set()
        self._changed()

    # ---- what is there ----

    def list(self) -> dict:
        """What GET /recordings gets"""
        answers, found, away = [], [], []
        for place in self.places.values():
            end = time.monotonic() + LIST
            try:
                answers.append((place, end, place.start(place.scan, end)))
            except Refused:
                away.append({"name": place.name, "problem": "it does not answer"})
        for place, end, answer in answers:
            try:
                found += answer.wait(end)
            except Refused as problem:
                text = "it is not there" if problem.code == 404 else str(problem).removeprefix(f"{place.name}: ")
                if answer.late:
                    text, (since, before) = "it does not answer", place.late
                    known = time.monotonic() - since < LATE
                    threading.Thread(target=self._late, args=(place, answer, before if known else None), daemon=True).start()
                    if known:
                        found += before
                        continue
                away.append({"name": place.name, "problem": text})
        return {"recordings": sorted(found, key=lambda each: (each["utc"], each["folder"]), reverse=True), "away": away}

    def _late(self, place: Place, answer: Answer, before: Optional[list]) -> None:
        """Disks that had to start first, for example. The pages ask again then, and get it at once, or what is in place.late if this is always so slow"""
        answer.done.wait()
        if answer.problem is None:
            place.late = time.monotonic(), answer.value
            if answer.value != before:
                self._changed()

    @property
    def recorded(self) -> bool:
        """Somebody records, here or by hand. Then all others wait for their turn"""
        return self.job is not None or self.others

    @contextlib.contextmanager
    def _uses(self, uses: collections.Counter, key: tuple, what: str):
        """Nobody can delete this recording meanwhile. what: that has to wait for the end of a recording"""
        if self.recorded and not self.traffic.rate:
            raise Refused(503, f"{what} until the recording has ended")
        with self.lock:
            if key in self.deleting:
                raise Refused(404, "there is no such recording")
            uses[key] += 1
        try:
            yield
        finally:
            with self.lock:
                uses[key] -= 1
                if not uses[key]:
                    del uses[key]
                self.analysed.notify_all()

    @contextlib.contextmanager
    def _in_line(self, reader: Reader):
        self.traffic.join(reader)
        try:
            self._wake_all()                # Somebody may record by hand
            yield reader
        finally:
            self.traffic.leave(reader)

    @contextlib.contextmanager
    def download(self, place: str, folder: str, file: str):
        place, key = self._place(place, 404), (place, folder)
        with self._uses(self.loading, key, "downloads wait"):
            found = place.ask(lambda: place.open(folder, file), ANSWER)
            with found.file or contextlib.nullcontext(), self._in_line(found):
                yield found

    @contextlib.contextmanager
    def analysis(self, place: str, folder: str, file: str, gone: Callable):
        """(Reader, File, the open file, its gaps). Whoever gets the file has to close it. Stopped if the browser goes while this waits for others"""
        place, key = self._place(place, 404), (place, folder)
        with self._uses(self.analysing, key, "an analysis has to wait"):
            if not wait_for(place.opening, ANSWER, gone):
                raise Refused(503, f"{place.name} does not answer")
            try:
                found = place.ask(lambda: place.open_samples(folder, file), ANSWER)
            finally:
                place.opening.release()
            with self._in_line(Reader(place)) as reader:
                yield reader, *found

    def delete(self, place: str, folder: str) -> dict:
        place, key = self._place(place, 404), (place, folder)
        with self.lock:
            # Who leaves an analysis and deletes the recording does not have to know that the analysis takes a moment to end
            self.analysed.wait_for(lambda: key not in self.analysing, GIVEN_UP)
            if key in self.loading or key in self.analysing:
                raise Refused(409, f"somebody {'downloads' if key in self.loading else 'analyzes'} this recording at the moment")
            if key in self.deleting:
                raise Refused(409, "this recording is being deleted already")
            self.deleting.add(key)

        def forget() -> None:
            with self.lock:
                self.deleting.discard(key)

        def work() -> bool:
            try:
                return place.remove(folder)
            finally:
                forget()
                self._changed()

        end = time.monotonic() + DELETE
        try:
            answer = place.start(work, end)
        except Refused:
            forget()
            raise
        return {"ok": True, "kept": answer.wait(end)}


# ------------------------------------------------------------------- HTTP -------------------------------------------------------------------

def part_of(text: Optional[str], length: int) -> Optional[tuple]:
    """(first, count) for the header Range, or None for all of it: also for what is no range, or more than one. ValueError if there is nothing there"""
    found = RANGE.fullmatch(text or "")
    if not found or found.groups() == ("", ""):
        return None
    first, last = found.groups()
    if not first:
        first, last = max(0, length - int(last)), length - 1 if int(last) else -1
    elif last and int(last) < int(first):
        return None
    else:
        first, last = int(first), min(int(last), length - 1) if last else length - 1
    if first > last:
        raise ValueError("behind the end")
    return first, last - first + 1


class RecordingsHandler:
    """What the handler of a request does with /recordings. The rest is in radio_view_1_0.Handler, which has looked already who asks"""

    def send_recordings(self, path: str) -> None:
        """GET and HEAD"""
        recordings: Optional[Recordings] = self.server.view.recordings
        if recordings is None:
            return self.send_error(404)
        try:
            if path == "/recordings":
                return self.answer(200, "application/json", json.dumps(recordings.list(), separators=(",", ":")).encode())
            with recordings.download(*self._names(path, 3)) as download:
                self._send_download(recordings, download)
        except Refused as problem:
            self.send_error(problem.code, str(problem))

    def do_DELETE(self) -> None:
        recordings: Optional[Recordings] = self.server.view.recordings
        if recordings is None or not self.parts.path.startswith("/recordings/"):
            return self.send_error(501)
        if recordings.view_only:
            return self.send_error(403, "nothing can be deleted: the view was started with --view-only")
        try:
            answer = recordings.delete(*self._names(self.parts.path, 2))
        except Refused as problem:
            return self.send_error(problem.code, str(problem))
        self.answer(200, "application/json", json.dumps(answer).encode())

    @staticmethod
    def _names(path: str, count: int) -> list:
        """Behind /recordings/. First the parts, then what % stands for: so a / in a name does not make another part"""
        try:
            names = [unquote(part, errors="strict") for part in path.split("/")[2:]]
        except UnicodeDecodeError:
            names = []
        if len(names) != count:
            raise Refused(404, "there is no such recording")
        return names

    def _send_download(self, recordings: Recordings, download: Download) -> None:
        named = {"Content_Disposition": f'attachment; filename="{download.name}"'}
        if download.file is None:
            return self.answer(200, "application/json", download.text, **named)
        try:
            part = part_of(self.headers.get("Range"), download.length) if self.command == "GET" and len(self.headers.get_all("Range", [])) == 1 else None
        except ValueError:
            return self.answer(416, "application/json", b'{"error":"the file is not so long"}', Content_Range=f"bytes */{download.length}")
        if self.headers.get("If-Range", download.tag).strip() not in (download.tag, download.modified):
            part = None                     # It is another file than the one that the browser has the beginning of
        first, count = part or (0, download.length)
        self.send_response(206 if part else 200)
        if part:
            self.send_header("Content-Range", f"bytes {first}-{first + count - 1}/{download.length}")
        for name, value in {"Content_Type": "application/octet-stream", "Content_Length": str(count), "Accept_Ranges": "bytes", "ETag": download.tag,
                            "Last_Modified": download.modified, **named}.items():
            self.send_header(name.replace("_", "-"), value)
        self.end_headers()
        if self.command == "GET":
            self._stream(recordings, download, first, count)

    def _stream(self, recordings: Recordings, download: Download, first: int, count: int) -> None:
        """If the file ends too early or the browser takes nothing more, the connection ends before all is there. So the browser knows that this is not all"""
        give_way()                          # Also without a recording: the samples in the rings come first
        self.connection.settimeout(STALL)
        ready, gone, file, buffer = select.poll(), select.poll(), download.file.fileno(), PIECE
        ready.register(self.connection, select.POLLOUT)
        gone.register(self.connection, select.POLLRDHUP)
        while count:
            recordings.traffic.count(download)
            most, pause = recordings.traffic.turn(download, recordings.job, recordings.others)
            if not most:
                if gone.poll(1000 * pause):
                    return
                continue
            if most != buffer:              # Little on its way in Linux while a recording goes on, and more again afterwards
                self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, most)
                buffer = most
            size = min(most, count)
            if download.convert:            # The upper 8 bits of 16, which are the second byte of each. That is what --format sc8 does
                data = os.pread(file, 2 * size, 2 * first)
                if len(data) < 2 * size:
                    return
                self.connection.sendall(data[1::2])
            else:
                sent = 0
                while sent < size:
                    try:
                        done = os.sendfile(self.connection.fileno(), file, first + sent, size - sent)
                    except BlockingIOError:
                        if not ready.poll(STALL * 1000):
                            return
                        continue
                    if not done:
                        return
                    sent += done
            first, count = first + size, count - size
