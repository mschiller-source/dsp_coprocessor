#!/usr/bin/env python3
# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Check that run.py takes in every source file and testbench, so that none is left out unnoticed"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RUN = (ROOT / "run.py").read_text()
COMPILE = (ROOT / "dsp_coproc_python" / "compile_dsp_coproc.py").read_text()


def names(paths) -> list:
    return [path.relative_to(ROOT).as_posix() for path in sorted(paths)]


def main() -> int:
    vhdl = set(ROOT.glob("ip/**/*.vhd"))
    patterns = re.findall(r'"(ip/[^"]+\.vhd)"', RUN + COMPILE)
    compiled = {path for pattern in patterns for path in ROOT.glob(pattern)}
    modules = set(re.findall(r'add_cocotb\("(\w+)"\)', RUN))
    cocotb = {path for path in (ROOT / "dsp_coproc_python").glob("cocotb_*.py") if path.stem not in modules}
    errors = [f"{name} is in no run: add it to run.py or dsp_coproc_python/compile_dsp_coproc.py"
              for name in names(vhdl - compiled) + names(cocotb)]

    for error in errors:
        print(f"ERROR: {error}")
    if not errors:
        print("run.py takes in every VHDL file in ip/ and every cocotb testbench")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
