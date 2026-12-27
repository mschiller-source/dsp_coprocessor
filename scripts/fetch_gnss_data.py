# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Gets what the GNSS receiver needs and what is not in this repository

    python scripts/fetch_gnss_data.py                     # the codes of Galileo E1
    python scripts/fetch_gnss_data.py --orbits 2022-03-27 # also the orbits of all satellites on that day

- The codes are attachments of the Galileo OS SIS ICD, issue 2.2, which the European Union publishes. Its terms of use are in the
  document. They let everybody use the codes, but do not go with the licence of this repository.
- The orbits are a file of the International GNSS Service with what all satellites sent on that day, in the format RINEX 3.

They go to build/gnss, or to the folder in the environment variable GNSS_DATA.
"""
import argparse
import datetime
import gzip
import hashlib
import re
import sys
import urllib.error
import urllib.request
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dsp_coproc_python.gnss.codes_1_0 import GALILEO_FILE, data_folder  # noqa: E402
from dsp_coproc_python.gnss.orbits_1_0 import orbit_file, orbit_files  # noqa: E402

ICD = "https://www.gsc-europa.eu/sites/default/files/sites/all/files/Galileo_OS_SIS_ICD_v2.2.pdf"
CODES_SHA256 = "cfff21004ada763a31377a6eb753c56a533a632343d56e26ee44ecb0f1d6685c"
ORBITS = "https://igs.bkg.bund.de/root_ftp/IGS/BRDC/{0:%Y}/{0:%j}/{1}.gz"


def download(address: str) -> bytes:
    print("from", address)
    request = urllib.request.Request(address, headers={"User-Agent": "fetch_gnss_data/1.0"})
    with urllib.request.urlopen(request, timeout=120) as answer:
        return answer.read()


def codes_from_pdf(pdf: bytes) -> str:
    """The lines "E1B__Code_No_01;F5D7..." of the attached files"""
    lines = set()
    for start in re.finditer(rb"stream\r?\n", pdf):
        try:
            content = zlib.decompressobj().decompress(pdf[start.end():pdf.find(b"endstream", start.end())])
        except zlib.error:
            continue  # not compressed in this way, so none of the attachments
        lines.update(re.findall(rb"^E1[BC]\D*\d+;[0-9A-F]{1023}(?=\s|$)", content, re.MULTILINE))
    return "".join(line.decode() + "\n" for line in sorted(lines))


def download_orbits(day: datetime.date) -> tuple:
    """(path to store it at, content), of the first of its names that the archive has"""
    files = orbit_files(day)
    for file in files:
        try:
            return file, download(ORBITS.format(day, file.name))
        except urllib.error.HTTPError as error:
            if error.code != 404:
                raise
            print("not there")
    sys.exit(f"The archive has no orbits of {day} as " + " or ".join(file.name for file in files))


def store(path: Path, content: bytes):
    """All of it or nothing, also if this is interrupted"""
    part = path.with_suffix(".part")
    part.write_bytes(content)
    part.replace(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--orbits", type=datetime.date.fromisoformat, metavar="YYYY-MM-DD", help="the day to get the orbits of")
    parser.add_argument("--icd", type=Path, metavar="PDF", help="take the codes from this file, for when the download does not work")
    arguments = parser.parse_args()
    folder = data_folder()
    folder.mkdir(parents=True, exist_ok=True)
    codes = folder / GALILEO_FILE
    if not codes.exists() or hashlib.sha256(codes.read_bytes()).hexdigest() != CODES_SHA256:
        text = codes_from_pdf(arguments.icd.read_bytes() if arguments.icd else download(ICD))
        if hashlib.sha256(text.encode()).hexdigest() != CODES_SHA256:
            sys.exit("The codes in the document are not the expected ones")
        store(codes, text.encode())
    print(codes)
    if arguments.orbits:
        orbits = orbit_file(arguments.orbits)
        if not orbits.exists():
            orbits, content = download_orbits(arguments.orbits)
            store(orbits, gzip.decompress(content))
        print(orbits)


if __name__ == "__main__":
    main()
