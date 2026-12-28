# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Compiles the C code in software/ for ctypes, when it is needed for the first time, and again when it has changed

That takes a C compiler: cc, or the one that the environment variable CC names. The libraries are kept in build/software.
"""
import hashlib
import os
import shlex
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOFTWARE = ROOT / "software"
FOLDER = ROOT / "build" / "software"
# As in the C standard, without joining a product and a sum to one step. So the numbers are the same on every processor
OPTIONS = ("-std=c11", "-O2", "-ffp-contract=off", "-Wall", "-Wextra", "-Wpedantic", "-Wconversion", "-Wshadow", "-Werror", "-fPIC", "-shared")


def compiled(*sources: str, options: tuple = OPTIONS) -> Path:
    """The library with these files below software/, compiled if there is none yet from this code with these options"""
    paths = [SOFTWARE / source for source in sources]
    command = [*shlex.split(os.environ.get("CC", "cc")), *options]
    code = [path.read_bytes() for path in paths] + [header.read_bytes() for header in sorted(SOFTWARE.rglob("*.h"))]
    digest = hashlib.sha256(b"\0".join([*(text.encode() for text in (*command, *sources)), *code])).hexdigest()
    library = FOLDER / f"{paths[0].stem}_{digest[:16]}.so"
    if not library.exists():
        FOLDER.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=FOLDER) as folder:  # another process may do the same at this moment
            new = Path(folder) / library.name
            subprocess.run([*command, "-o", str(new), *map(str, paths), "-lm"], check=True)
            new.replace(library)
    return library
