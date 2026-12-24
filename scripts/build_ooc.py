#!/usr/bin/env python3
# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Synthesize, place and route a block with Vivado, out of context: on its own, without pins and processor

    python scripts/build_ooc.py                                   the complete coprocessor
    python scripts/build_ooc.py pkt_fir_1_0 -g g_block_id=13      one block, with a generic it needs

The reports, the log and the checkpoints go to build/ooc/<block>/. summary.md there has the timing and
the size of each block, and junit.xml each step and check as a test case, for the Tests tab of GitLab.
The result is 1 if the build fails, misses the timing of vivado/ooc.xdc, or has a problem that would
also be one on the board: see check().
"""
import argparse
import os
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ElementTree
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dsp_coproc_python.compile_dsp_coproc import SOURCES  # noqa: E402

PART = "xck26-sfvc784-2LV-c"  # the one on the KR260
RESULTS = ("*.rpt", "*.dcp", "messages.txt", "steps.txt", "summary.md", "junit.xml", "vivado.log")
STEPS = ("synth_design", "opt_design", "place_design", "phys_opt_design", "route_design")
PROGRESS = re.compile(r"Command: \w+_design|\w+_design: Time|(ERROR|CRITICAL WARNING):")
# What check_timing may find: these two are about ports, which ooc.xdc constrains in another way
PORT_CHECKS = ("partial_input_delay", "partial_output_delay")


def run_vivado(top: str, generics: list, threads: int, output: Path) -> bool:
    output.mkdir(parents=True, exist_ok=True)
    for old in (path for pattern in RESULTS for path in output.glob(pattern)):
        old.unlink()  # so that no result of an earlier build can pass for one of this build
    sources = [str(path) for pattern in SOURCES for path in sorted(ROOT.glob(pattern))]
    (output / "sources.txt").write_text("\n".join(sources) + "\n")
    command = ["vivado", "-mode", "batch", "-nojournal", "-log", "vivado.log", "-source",
               str(ROOT / "vivado" / "build_ooc.tcl"), "-tclargs", PART, top, str(threads), "sources.txt", *generics]
    with subprocess.Popen(command, cwd=output, stdout=subprocess.PIPE, text=True, errors="replace") as vivado:
        for line in vivado.stdout:
            if PROGRESS.match(line):
                print(line.rstrip()[:300], flush=True)
    return vivado.returncode == 0 and (output / "messages.txt").exists()


def table_rows(text: str) -> list:
    """The cells of every row of the tables in a report"""
    return [[cell.strip() for cell in line.strip("|\n").split("|")] for line in text.splitlines()
            if line.startswith("|")]


def read_timing(text: str) -> dict:
    """The slack in ns, None where there are no paths, and what check_timing found"""
    header = text.index("WNS(ns)", text.index("Design Timing Summary"))
    values = text[header:].splitlines()[2].split()
    slack = {name: None if values[k] == "NA" else float(values[k])
             for name, k in (("Setup", 0), ("Hold", 4), ("Pulse width", 8))}
    checks = {name: int(count) for name, count in re.findall(r"^\d+\. checking (\w+) \((\d+)\)", text, re.MULTILINE)}
    clocks = re.findall(r"^(\w+)\s+\{[\d. ]+\}\s+([\d.]+)\s+([\d.]+)\s*$", text, re.MULTILINE)
    return {"slack": slack, "checks": checks, "clocks": {name: float(mhz) for name, _, mhz in clocks}}


def check(output: Path) -> dict:
    """The checks of a build that came to its end, each with a list of what is wrong"""
    result = {}
    timing = read_timing((output / "timing_summary.rpt").read_text())
    for name, slack in timing["slack"].items():
        result[f"{name.lower()} timing"] = [f"not met: slack {slack} ns"] if slack is None or slack < 0 else []
    result["constraints"] = [f"check_timing: {count} x {name}" for name, count in timing["checks"].items()
                             if count and name not in PORT_CHECKS]
    if not timing["clocks"] or not timing["checks"]:
        result["constraints"].append("the timing report has no clock or no checks")

    route = (output / "route_status.rpt").read_text()
    counts = {name.strip(): int(count) for name, count in re.findall(r"# of ([\w ]+?)\.* *: +(\d+) :", route)}
    result["routing"] = []
    if "nets with routing errors" not in counts or counts["routable nets"] != counts["fully routed nets"]:
        result["routing"].append(f"not all nets are routed: {counts}")
    elif counts["nets with routing errors"]:
        result["routing"].append(f"{counts['nets with routing errors']} nets with routing errors")

    for name, report in (("design rules", "drc.rpt"), ("methodology", "methodology.rpt")):
        result[name] = [f"{report}: {row[1].lower()} {row[0]}, {row[2]}, {row[3]} times"
                        for row in table_rows((output / report).read_text())
                        if len(row) == 4 and row[1] in ("Error", "Critical Warning")]
    messages = (line.split() for line in (output / "messages.txt").read_text().splitlines())
    result["messages"] = [f"{count} {name.replace('_', ' ')} in vivado.log" for name, count in messages
                          if int(count) and name != "warnings"]
    latches = used(output)["Register as Latch"][0]
    result["latches"] = [f"{latches:g} latches"] if latches else []
    return result


def write_junit(top: str, output: Path, checks: dict) -> None:
    """A test case for each step and check. checks is empty if Vivado did not come to its end."""
    log, steps = ((output / name).read_text(errors="replace") if (output / name).exists() else ""
                  for name in ("vivado.log", "steps.txt"))
    times = {step: int(seconds) for step, seconds in (line.split() for line in steps.splitlines())}
    suite = ElementTree.Element("testsuite", name=f"vivado {top}")
    # Without checks the first step that did not end is the one that failed, or else the reports after them
    failed = None if checks else next((step for step in STEPS if step not in times), "reports")
    for step in (*STEPS, "reports"):
        case = ElementTree.SubElement(suite, "testcase", classname=f"{top}.build", name=step,
                                      time=str(times.get(step, 0)))
        if step == failed:
            errors = re.findall(r"^ERROR: .*", log, re.MULTILINE) or ["Vivado stopped", *log.splitlines()[-20:]]
            ElementTree.SubElement(case, "failure", message=errors[0]).text = "\n".join(errors)
        elif failed and step not in times:
            ElementTree.SubElement(case, "skipped")
    for name, problems in checks.items():
        case = ElementTree.SubElement(suite, "testcase", classname=f"{top}.check", name=name, time="0")
        if problems:
            ElementTree.SubElement(case, "failure", message=problems[0]).text = "\n".join(problems)
    suite.set("tests", str(len(suite)))
    suite.set("failures", str(len(suite.findall("testcase/failure"))))
    suite.set("skipped", str(len(suite.findall("testcase/skipped"))))
    suite.set("time", str(sum(times.values())))
    suites = ElementTree.Element("testsuites")
    suites.append(suite)
    ElementTree.ElementTree(suites).write(output / "junit.xml", encoding="utf-8", xml_declaration=True)


def used(output: Path) -> dict:
    """How many there are of each kind of cell, and how many the part has"""
    return {row[0]: (float(row[1]), float(row[4])) for row in table_rows((output / "utilization.rpt").read_text())
            if len(row) == 6 and re.fullmatch(r"[\d.]+", row[1]) and re.fullmatch(r"\d+", row[4])}


def summary(top: str, generics: list, output: Path) -> str:
    timing = read_timing((output / "timing_summary.rpt").read_text())
    cells = used(output)
    total = [f"{count:,g} ({100 * count / available:.1f} %)" for count, available in
             (cells[name] for name in ("CLB LUTs", "CLB Registers", "Block RAM Tile", "URAM", "DSPs"))]
    lines = [f"# {' '.join([top, *generics])}, out of context", "",
             f"Part {PART}, " + ", ".join(f"clock {name} at {mhz:g} MHz" for name, mhz in timing["clocks"].items()), "",
             "| Slack | ns |", "| --- | --- |",
             *(f"| {name} | {slack} |" for name, slack in timing["slack"].items()), "",
             "| Block | LUT | Registers | Block RAM | UltraRAM | DSP |", "| --- | --- | --- | --- | --- | --- |",
             f"| all | {' | '.join(total)} |"]
    text = (output / "utilization_by_block.rpt").read_text()
    names = ("Total LUTs", "FFs", "RAMB36", "RAMB18", "URAM", "DSP Blocks")
    columns = []
    for line in text.splitlines():
        row = [cell.strip() for cell in line.split("|")[1:-1]]
        if "Total LUTs" in row:
            columns = [row.index(name) for name in names]
        # Blocks directly below the top are indented by two more spaces than the top
        elif columns and re.match(r"\|   [^ (]", line):
            luts, registers, ram36, ram18, uram, dsp = (int(row[k]) for k in columns)
            lines.append(f"| {row[0]} | {luts:,} | {registers:,} | {ram36 + ram18 / 2:g} | {uram} | {dsp} |")
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("top", nargs="?", default="dsp_coproc_1_0", help="the entity to build")
    parser.add_argument("-g", "--generic", action="append", default=[], metavar="NAME=VALUE", help="one of its generics")
    parser.add_argument("--output-path", type=Path, help="default build/ooc/<top>")
    parser.add_argument("--threads", type=int, default=min(8, os.cpu_count()), help="the most Vivado can use is 8")
    args = parser.parse_args()
    if not shutil.which("vivado"):
        parser.error("vivado is not on the PATH")

    output = (args.output_path or ROOT / "build" / "ooc" / args.top).resolve()
    print(f"Building {args.top} in {output}", flush=True)
    if not run_vivado(args.top, args.generic, args.threads, output):
        write_junit(args.top, output, {})
        print(f"ERROR: Vivado did not finish, see {output / 'vivado.log'}")
        return 1
    checks = check(output)
    write_junit(args.top, output, checks)
    problems = [f"{name}: {problem}" for name, found in checks.items() for problem in found]
    result = summary(args.top, args.generic, output)
    if problems:
        result += "\n" + "".join(f"PROBLEM: {problem}\n" for problem in problems)
    (output / "summary.md").write_text(result)
    print("\n" + result)
    print(f"ERROR: {len(problems)} problems" if problems else "Timing is met and no check found a problem")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
