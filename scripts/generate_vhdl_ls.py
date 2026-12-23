#!/usr/bin/env python3
# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Write the list of VHDL files in vhdl_ls.toml, the project file of the VHDL LS extension for VS Code

Run it after adding, renaming or removing a file in ip/. The list has every file by name and no
wildcards: the language server reads the project again when vhdl_ls.toml changes, so it notices.
With --check nothing is written; the result is 1 if the list is not up to date.
"""
import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROJECT = ROOT / "vhdl_ls.toml"
LIST = re.compile(r"(?<=^dsp_coproc\.files = \[\n).*?(?=^\]$)", re.MULTILINE | re.DOTALL)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true", help="only compare")
    args = parser.parse_args()

    files = sorted(path.relative_to(ROOT).as_posix() for path in ROOT.glob("ip/**/*.vhd"))
    old = PROJECT.read_text()
    new, count = LIST.subn("".join(f'  "{name}",\n' for name in files), old)
    if count != 1:
        print(f"ERROR: {PROJECT.name} has no list dsp_coproc.files")
        return 1
    if new == old:
        print(f"{PROJECT.name} has all {len(files)} VHDL files")
        return 0
    if args.check:
        print(f"ERROR: the list of files in {PROJECT.name} is not up to date, run scripts/generate_vhdl_ls.py")
        return 1
    PROJECT.write_text(new)
    print(f"wrote {PROJECT.name} with {len(files)} VHDL files")
    return 0


if __name__ == "__main__":
    sys.exit(main())
