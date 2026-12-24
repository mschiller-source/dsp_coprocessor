#!/usr/bin/env python3
# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Print a test report of run.py as Markdown, for the page of a CI run on GitHub

    python scripts/junit_to_markdown.py <report>.xml
"""
import sys
import xml.etree.ElementTree as ElementTree
from pathlib import Path

# GitHub takes at most 1 MB; the artifacts have the complete output of every test
LINES = 30     # of the output of a test that failed
DETAILS = 20   # tests that failed with their output, the others only by name


def main() -> int:
    path = Path(sys.argv[1])
    if not path.exists():
        print("**No test report**: the run stopped before its end, see the log.")
        return 0
    cases = list(ElementTree.parse(path).iter("testcase"))
    failed = [case for case in cases if case.find("failure") is not None or case.find("error") is not None]
    skipped = [case for case in cases if case.find("skipped") is not None]
    print(f"**{len(cases) - len(failed) - len(skipped)} of {len(cases)} tests passed**, "
          f"{len(failed)} failed, {len(skipped)} skipped")
    for case in failed[DETAILS:]:
        print(f"- {case.get('classname')}.{case.get('name')}")
    for case in failed[:DETAILS]:
        output = (case.findtext("system-out") or "").strip().splitlines()[-LINES:]
        print(f"\n<details><summary>{case.get('classname')}.{case.get('name')}</summary>\n\n"
              + "\n".join(f"    {line}" for line in output) + "\n\n</details>")
    return 0


if __name__ == "__main__":
    sys.exit(main())
