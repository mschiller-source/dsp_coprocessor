#!/usr/bin/env python3
# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Write ip/channelizer/hdl/pkg_channelizer_1_0.vhd: the channels and filters that dsp_coproc_python/channelizer_1_0.py works out

With --check nothing is written; the result is 1 if the file is not what would be written now.
"""
import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dsp_coproc_python.channelizer_1_0 import gnss_channelizer, vhdl_package  # noqa: E402

PACKAGE = ROOT / "ip/channelizer/hdl/pkg_channelizer_1_0.vhd"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true")
    text = vhdl_package(gnss_channelizer())
    if not parser.parse_args().check:
        PACKAGE.write_text(text)
    elif not PACKAGE.exists() or PACKAGE.read_text() != text:
        print(f"{PACKAGE.relative_to(ROOT)} is old: run scripts/generate_channelizer.py")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
