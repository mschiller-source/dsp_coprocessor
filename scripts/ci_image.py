#!/usr/bin/env python3
# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""The image of the CI jobs: .gitlab-ci.yml and .github/workflows/ci.yml name it by its digest

    python scripts/ci_image.py            checks that both name the same one, and no tag such as :latest
    python scripts/ci_image.py --update   moves both to the image that :latest is now

So a run can be repeated later, and another version of a simulator comes with a commit here: one of its own, so that
a run that breaks points at it. The dev container stays on :latest, see .devcontainer/devcontainer.json.
"""
import argparse
import json
import re
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FILES = (".gitlab-ci.yml", ".github/workflows/ci.yml")
NAME = "mschiller-source/fpga_docker"
IMAGE = re.compile(rf"(ghcr\.io/{NAME})([:@][\w.:@-]+)?")
DIGEST = re.compile(r"@sha256:[0-9a-f]{64}")
# The digest of an image is that of its index. Without these types the registry may answer with another one.
TYPES = "application/vnd.oci.image.index.v1+json, application/vnd.docker.distribution.manifest.list.v2+json"


def newest() -> str:
    """The digest of :latest. For a public image the registry gives a token to anyone."""
    with urllib.request.urlopen(f"https://ghcr.io/token?scope=repository:{NAME}:pull", timeout=30) as answer:
        token = json.load(answer)["token"]
    request = urllib.request.Request(f"https://ghcr.io/v2/{NAME}/manifests/latest", method="HEAD",
                                     headers={"Authorization": f"Bearer {token}", "Accept": TYPES})
    with urllib.request.urlopen(request, timeout=30) as answer:
        return "@" + answer.headers["Docker-Content-Digest"]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--update", action="store_true", help="move both files to the image that :latest is now")
    if parser.parse_args().update:
        digest = newest()
        for path in (ROOT / name for name in FILES):
            path.write_text(IMAGE.sub(rf"\g<1>{digest}", path.read_text()))
    used = {name: {version for _, version in IMAGE.findall((ROOT / name).read_text())} for name in FILES}
    versions = set().union(*used.values())
    if len(versions) == 1 and all(used.values()) and DIGEST.fullmatch(*versions):
        print(f"All CI jobs use ghcr.io/{NAME}{versions.pop()}")
        return 0
    for name, found in used.items():
        print(f"ERROR: {name} uses {', '.join(sorted(version or 'no tag' for version in found)) or 'no such image'}")
    print("Both must name the same digest: python scripts/ci_image.py --update")
    return 1


if __name__ == "__main__":
    sys.exit(main())
