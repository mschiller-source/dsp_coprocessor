#!/usr/bin/env python3
# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Build the bitstream for a board with Vivado

    python scripts/build_board.py                         for the KRIA KR260
    python scripts/build_board.py -g g_num_to_software=2  with other generics

The bitstream, the reports, the log and the checkpoints go to build/board/<top>/, with summary.md and junit.xml as from
build_ooc.py. The result is 1 if the build fails, misses its timing, or has another problem that build_ooc.py looks for.
If it has none, there also is an archive with all that the board needs, see board/kr260/install.sh.

The commit is in summary.md and in the bitstream: "dsp-coproc version" shows it on the board.
"""
import argparse
import os
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

from build_ooc import DMA_CLOCK, FLOW_CLOCK, ROOT, judge, run_vivado

BOARDS = {"kr260_1_0": "kr260"}  # the top level, and the name of its constraints in vivado/ and of its folder in board/
CLOCKS = {"clk": DMA_CLOCK, "clk_flow": FLOW_CLOCK}  # what the clock manager has to make, in MHz
NAME = "dsp-coproc"
# Python that only a simulation or the development needs
NOT_ON_THE_BOARD = ("cocotb_", "coco_", "tb_", "plot_", "test_", "questa_", "compile_")


def write_archive(top: str, board: str, output: Path) -> Path:
    """All that the board needs, in one file"""
    # As in the firmware that Ubuntu has for this board: with a header, and with the bytes of each word turned around
    image = output / f"{NAME}.bit.bin"
    (output / "bitstream.bif").write_text(f"all:\n{{\n    [destination_device = pl] {top}.bit\n}}\n")
    subprocess.run(["bootgen", "-image", "bitstream.bif", "-arch", "zynqmp", "-o", image.name, "-w"], cwd=output, check=True)
    files = {path.name: path for path in (image, output / "summary.md", output / "version.mem", ROOT / "LICENSE",
                                          *sorted((ROOT / "board" / board).iterdir()))}
    python = ROOT / "dsp_coproc_python"
    files |= {str(path.relative_to(ROOT)): path for path in (*sorted(python.glob("*.py")), *sorted((python / "registers").glob("*.py")))
              if not path.name.startswith(NOT_ON_THE_BOARD)}
    folder = f"{NAME}-{board}"
    archive = output / f"{folder}.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        for name, path in files.items():
            tar.add(path, f"{folder}/{name}", filter=for_everyone)
    return archive


def for_everyone(entry: tarfile.TarInfo) -> tarfile.TarInfo:
    """The owner and the rights, whoever builds it. In a job of GitLab anybody may write to all files."""
    entry.uid = entry.gid = 0
    entry.uname = entry.gname = "root"
    entry.mode = 0o755 if entry.mode & 0o100 else 0o644
    return entry


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("top", nargs="?", default="kr260_1_0", choices=BOARDS, help="the top level to build")
    parser.add_argument("-g", "--generic", action="append", default=[], metavar="NAME=VALUE", help="one of its generics")
    parser.add_argument("--output-path", type=Path, help="default build/board/<top>")
    parser.add_argument("--threads", type=int, default=min(8, os.cpu_count()), help="the most Vivado can use is 8")
    args = parser.parse_args()
    if not shutil.which("vivado") or not shutil.which("bootgen"):
        parser.error("vivado or its bootgen is not on the PATH")

    output = (args.output_path or ROOT / "build" / "board" / args.top).resolve()
    print(f"Building {args.top} in {output}", flush=True)
    finished = run_vivado("build_board.tcl", args.top, [str(ROOT / "vivado" / f"{BOARDS[args.top]}.xdc"), *args.generic], args.threads, output)
    result = judge(args.top, " ".join([args.top, *args.generic]), output, finished, CLOCKS, ("write_bitstream",))
    if result == 0:
        print(f"For the board: {write_archive(args.top, BOARDS[args.top], output)}")
    return result


if __name__ == "__main__":
    sys.exit(main())
