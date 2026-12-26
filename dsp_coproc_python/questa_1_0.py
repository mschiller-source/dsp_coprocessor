# Adapted from the run.py of SiriusHDL:
#   Copyright (C) 2024 Associated Universities, Inc. Washington DC, USA.
#   SPDX-License-Identifier: BSD-3-Clause
#   The text of the licence is in licenses/siriushdl-BSD-3-Clause.txt
"""Ends Questa simulations that have finished their test but do not return"""
import os
import signal
import threading
import time
from pathlib import Path


def end_stuck_questa(test_output: Path, idle_seconds: float = 120, period: float = 30) -> None:
    """Watch the simulators of the tests with output in test_output, for as long as run.py runs.

    Now and then Questa (seen with Altera Starter 2025.2) spins for ever in the stop that ends a
    simulation. By then cocotb has written its results, and VCST reads the verdict from that file, so
    ending the simulator loses nothing: the test is reported as usual. VCST deletes the file of an
    earlier run before it starts a simulator, so a test that still runs has none.

    This needs a simulator per test (--unique-sim). One that the tests of a thread share cannot be
    ended without losing the tests after it.
    """
    test_output = test_output.resolve()

    def watch() -> None:
        while True:
            time.sleep(period)
            for proc in Path("/proc").glob("[0-9]*"):
                try:
                    if (proc / "comm").read_text().strip() != "vsimk":
                        continue
                    # The simulator of a test logs to <output of the test>/modelsim/transcript
                    words = (proc / "cmdline").read_bytes().decode(errors="replace").split("\0")
                    transcript = Path(words[words.index("-l") + 1])
                    if not transcript.is_relative_to(test_output):
                        continue
                    results = transcript.parent.parent / "cocotb_results.xml"
                    if time.time() - results.stat().st_mtime > idle_seconds:
                        print(f"Ending Questa process {proc.name}: its test has finished but the simulator "
                              f"did not return ({results.parent.name})", flush=True)
                        os.kill(int(proc.name), signal.SIGTERM)
                except (OSError, ValueError):
                    pass  # the process went away, or there are no results yet

    threading.Thread(target=watch, daemon=True).start()
