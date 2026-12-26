#!/usr/bin/env python3
# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Check that run.py takes in every source file and testbench, and that every block has one, so that none is left out unnoticed"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Without comments: a line that is commented out runs nothing
RUN, COMPILE = (re.sub(r"#.*", "", (ROOT / name).read_text()) for name in ("run.py", "dsp_coproc_python/compile_dsp_coproc.py"))
# Blocks without a testbench of their own, and those that test them
TESTED_IN = {"pkt_shell_1_0": "all processing blocks", "sync_bits_1_0": "sync_reset, in the same folder, and fifo_async"}


def names(paths) -> list:
    return [path.relative_to(ROOT).as_posix() for path in sorted(paths)]


def without_testbench() -> list:
    """The blocks whose entity is neither the top of a cocotb testbench nor in a testbench in VHDL. Each version counts as a block."""
    python = "".join(path.read_text() for path in (ROOT / "dsp_coproc_python").glob("cocotb_*.py"))
    tops = set(re.findall(r'^set_top_level\("(\w+)"', python, re.MULTILINE))
    benches = {path.stem: path.read_text() for path in ROOT.glob("ip/*/testbench/*.vhd")}
    # The VHDL around a block for a cocotb testbench, and the testbenches of VUnit
    around = "".join(text for name, text in benches.items() if name in tops or "runner_cfg" in text)
    tested = tops | set(re.findall(r"\bentity dsp_coproc\.(\w+)", around))
    blocks = [path for path in sorted(ROOT.glob("ip/*/hdl/*.vhd")) if re.fullmatch(rf"{path.parent.parent.name}_\d+_\d+", path.stem)
              and re.search(rf"^entity {path.stem} is", path.read_text(), re.MULTILINE)]
    return [path.stem for path in blocks if path.stem not in tested]


def main() -> int:
    vhdl = set(ROOT.glob("ip/**/*.vhd"))
    patterns = re.findall(r'"(ip/[^"]+\.vhd)"', RUN + COMPILE)
    compiled = {path for pattern in patterns for path in ROOT.glob(pattern)}
    modules = set(re.findall(r'add_cocotb\("(\w+)"\)', RUN))
    cocotb = {path for path in (ROOT / "dsp_coproc_python").glob("cocotb_*.py") if path.stem not in modules}
    errors = [f"{name} is in no run: add it to run.py or dsp_coproc_python/compile_dsp_coproc.py"
              for name in names(vhdl - compiled) + names(cocotb)]
    errors += [f"{block} has no testbench of its own" for block in without_testbench() if block not in TESTED_IN]

    for error in errors:
        print(f"ERROR: {error}")
    if not errors:
        print("run.py takes in every VHDL file in ip/ and every cocotb testbench, and every block has one")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
