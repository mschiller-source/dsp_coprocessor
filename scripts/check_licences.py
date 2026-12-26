#!/usr/bin/env python3
# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Check that every text file in the repository says whose it is and under which licence

    python scripts/check_licences.py             all files in Git, and new ones that it does not ignore
    python scripts/check_licences.py <file> ...  only these

This notice belongs near the top of a file, in a comment. Both parts may be on one line. JSON has no comments, so there the
line is the text of a key that no program looks for:

    # Copyright (c) <year>, Matthew Schiller
    # SPDX-License-Identifier: BSD-2-Clause

    {"notice": "Copyright (c) <year>, Matthew Schiller. SPDX-License-Identifier: BSD-2-Clause",

What comes from another project keeps the notice of that project. Its owner has to be in OWNERS, and only somebody whose
licence fits the one of this project gets in there, see section 13 of docs/requirements.md. Pictures and recordings are not
checked. They are in Git LFS, and test_data/README.md has the licence of the recordings.
"""
import argparse
import re
import subprocess
import sys
from fnmatch import fnmatch
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Who can be in a notice, with the licence of what is theirs and the file that has its text
OWNERS = {"Matthew Schiller": ("BSD-2-Clause", "LICENSE"),
          "Associated Universities, Inc. Washington DC, USA": ("BSD-3-Clause", "licenses/siriushdl-BSD-3-Clause.txt")}
WITHOUT_NOTICE = (
    "LICENSE",     # is the licence itself. GitHub compares it with the licences it knows, so nothing else should be in it
    "licenses/*",  # the licences of other projects, word for word
    "board/kr260/shell.json",  # two words that dfx-mgr wants. JSON has no comments, and nobody has tried here what it does with a third
)
LINES = 40  # the notice is in the first ones of a file. In VHDL it is at the end of the header.
# In a program that writes notices there is a quote or a = in front of them. Those are not its own.
NOTICE = re.compile(r'^(?:[^"\'=\n]*|\W*"\w+": ")Copyright \([cC]\) 20\d\d(?:-20\d\d)?,? ([^\n]+?)\.?(?:\n\W*| )'
                    r'SPDX-License-Identifier: ([\w.+-]+)(?: -->| \*/|"[,}]?)?([^\n]*)$', re.MULTILINE)
# A line with a year that says copyright in any form, such as "(c) <year> Advanced Micro Devices, Inc. All rights reserved.",
# or one without a year that has both the word and the sign
COPYRIGHT = re.compile(r"^(?:(?=.*\b(?:19|20)\d\d\b).*(?:copyright|\(c\) |\u00a9)|"
                       r".*(?:copyright *(?:\(c\)|\u00a9)|(?:\(c\)|\u00a9) *copyright)).*$", re.IGNORECASE | re.MULTILINE)
LICENCE = re.compile(r"SPDX-License-Identifier: *\(?([\w.+-]+)")


def files_of_project() -> list:
    # In the containers of CI the checkout belongs to another user, and Git refuses to work there without the first option
    command = ["git", "-c", f"safe.directory={ROOT}", "ls-files", "-z", "--cached", "--others", "--exclude-standard"]
    result = subprocess.run(command, cwd=ROOT, check=True, capture_output=True, text=True)
    # Without submodules, and without files that are deleted but not committed yet
    return [name for name in result.stdout.split("\0") if (ROOT / name).is_file()]


def read(path: Path):
    """The text of a file. None if it is binary, or only the pointer to a file in Git LFS."""
    with path.open("rb") as file:
        data = file.read(1 << 20)  # a recording can have a gigabyte
    if b"\0" in data or data.startswith(b"version https://git-lfs.github.com/"):
        return None
    return data.decode("utf-8", errors="replace")


def check(text: str) -> list:
    """What is wrong with the notices of a file"""
    errors = []
    notices = NOTICE.findall("\n".join(text.splitlines()[:LINES]))
    if not notices:
        errors.append("has no copyright notice with a licence, or not in the form that this script describes")
    for owner, licence, rest in notices:
        errors += [f"has something of {owner} under {licence}, not {right}" for name, (right, _) in OWNERS.items()
                   if name in owner and licence != right]
        if rest:
            errors.append(f'has "{rest.strip()}" behind the name of the licence. Other tools cannot read that: put it on a line of its own')
    errors += [f"has something of somebody who is not in OWNERS of this script: {line.strip()[:100]}"
               for line in dict.fromkeys(COPYRIGHT.findall(text)) if not any(name in line for name in OWNERS)]
    errors += [f"has something under {licence}" for licence in dict.fromkeys(LICENCE.findall(text)) if licence not in dict(OWNERS.values())]
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("files", nargs="*", metavar="file", help="path in the repository, by default all in Git and all new ones")
    args = parser.parse_args()

    errors = [f"{licence} is missing, the licence of {owner}" for owner, (_, licence) in OWNERS.items() if not (ROOT / licence).exists()]
    checked = 0
    for name in args.files or files_of_project():
        text = None if any(fnmatch(name, pattern) for pattern in WITHOUT_NOTICE) else read(ROOT / name)
        if text is not None:
            checked += 1
            errors += [f"{name} {error}" for error in check(text)]
    for error in errors:
        print(f"ERROR: {error}")
    if not checked:
        print(f"ERROR: no file to check: git has none of those in {ROOT}")
    elif not errors:
        print(f"all {checked} text files have a copyright notice and a licence")
    return 1 if errors or not checked else 0


if __name__ == "__main__":
    sys.exit(main())
