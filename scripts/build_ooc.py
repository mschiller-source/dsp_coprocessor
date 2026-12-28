#!/usr/bin/env python3
# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Synthesize, place and route a block with Vivado, out of context: on its own, without pins and processor

    python scripts/build_ooc.py                                   the complete coprocessor
    python scripts/build_ooc.py pkt_fir_1_0 -g g_block_id=13      one block, with a generic it needs
    python scripts/build_ooc.py -c i_clk=250 -c i_clk_flow=250    with other clocks, in MHz

The reports, the log and the checkpoints go to build/ooc/<block>/. summary.md there has the timing and
the size of each block, and junit.xml each step and check as a test case, for the Tests tab of GitLab.
The result is 1 if the build fails, misses its timing, or has a problem that would also be one on the
board: see check().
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
from dsp_coproc_python.fpga_version_1_0 import FpgaVersion  # noqa: E402

PART = "xck26-sfvc784-2LV-c"  # the one on the KR260
# MHz. In the design with both clocks i_clk is that of the memory, and i_clk_flow that of the router and the blocks.
# A block with one clock works with that of the blocks, which it calls i_clk.
DMA_CLOCK, FLOW_CLOCK = 327.27, 450.0
# What a clock manager adds, in ns. With this Vivado takes away 0.058 ns of each clock period. With one that makes
# both clocks from 100 MHz it is less, 0.055 and 0.053 ns. A clock that comes from a port would have none.
CLOCK_JITTER = 0.092
RESULTS = ("*.rpt", "*.dcp", "*.bit", "*.bin", "*.tar.gz", "version.mem", "ports.txt", "finished.txt", "steps.txt", "summary.md", "junit.xml", "vivado.log")
STEPS = ("synth_design", "opt_design", "place_design", "phys_opt_design", "route_design")
REPAIR = "phys_opt_after_route"  # only when the timing is not met after them
PROGRESS = re.compile(r"Command: \w+_design|\w+_design: Time|(ERROR|CRITICAL WARNING):")
# What check_timing may find: these two are about ports, which ooc.xdc constrains in another way
PORT_CHECKS = ("partial_input_delay", "partial_output_delay")
# How long it should take on average until the first of all synchronizers fails. The design has to run for 30 days without a
# fault: with this the chance of one in that time is 1 in 12 million. Vivado itself warns below 1e12.
MTBF_YEARS = 1e6
# The ports of dsp_coproc and axi_sgdma that belong to i_clk_flow. All others belong to i_clk.
FLOW_PORTS = re.compile(r"\w+_flow(\[\d+\])?|[io]_streams.*|o_cancel.*|i_waiting.*|i_drop.*|o_reset_blocks")


def clocks_of(top: str, wanted: dict) -> dict:
    """The frequency in MHz of each clock input of this entity: the wanted one, or that of the complete design"""
    source = next(ROOT.glob(f"ip/*/hdl/{top}.vhd"), None)
    if source is None:
        raise ValueError(f"there is no {top}.vhd")
    entity = re.search(rf"^entity {top} is\b.*?^end entity", source.read_text(), re.MULTILINE | re.DOTALL)[0]
    names = re.findall(r"^\s*(i_clk\w*)\s*:\s*in\b", entity, re.MULTILINE)
    usual = {"i_clk": DMA_CLOCK, "i_clk_flow": FLOW_CLOCK} if "i_clk_flow" in names else {"i_clk": FLOW_CLOCK}
    clocks = {name: wanted.get(name, usual.get(name)) for name in names}
    if not names or None in clocks.values() or not wanted.keys() <= clocks.keys():
        raise ValueError(f"give the frequencies of the clocks of {top} with -c: {', '.join(names)}")
    return clocks


def write_clocks(clocks: dict, output: Path) -> None:
    output.mkdir(parents=True, exist_ok=True)
    (output / "clocks.xdc").write_text("".join(f"create_clock -name {name} -period {1000 / mhz:.3f} [get_ports {name}]\n"
                                               f"set_input_jitter {name} {CLOCK_JITTER}\n" for name, mhz in clocks.items()))


def run_vivado(script: str, top: str, arguments: list, threads: int, output: Path) -> bool:
    """Runs a script of the folder vivado. arguments are the ones behind the list of sources."""
    output.mkdir(parents=True, exist_ok=True)
    for old in (path for pattern in RESULTS for path in output.glob(pattern)):
        old.unlink()  # so that no result of an earlier build can pass for one of this build
    sources = [str(path) for pattern in SOURCES for path in sorted(ROOT.glob(pattern))]
    sources += [str(path) for pattern in SOURCES for path in sorted(ROOT.glob(pattern.replace(".vhd", ".xdc")))]
    (output / "sources.txt").write_text("\n".join(sources) + "\n")
    command = ["vivado", "-mode", "batch", "-nojournal", "-log", "vivado.log", "-source",
               str(ROOT / "vivado" / script), "-tclargs", PART, top, str(threads), "sources.txt", *arguments]
    with subprocess.Popen(command, cwd=output, stdout=subprocess.PIPE, text=True, errors="replace") as vivado:
        for line in vivado.stdout:
            if PROGRESS.match(line):
                print(line.rstrip()[:300], flush=True)
    return vivado.returncode == 0 and (output / "finished.txt").exists()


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
    # A port with a false path is one that needs no time, on purpose
    for count, way in re.findall(r"^ There are (\d+) ports with no (input|output) delay but user has a false path", text, re.MULTILINE):
        checks[f"no_{way}_delay"] -= int(count)
    # Vivado indents a clock that is made from another one
    clocks = re.findall(r"^ *(\w+) +\{[\d. ]+\} +([\d.]+) +([\d.]+) *$", text, re.MULTILINE)
    return {"slack": slack, "checks": checks, "clocks": {name: float(mhz) for name, _, mhz in clocks}}


def check(output: Path, wanted: dict) -> dict:
    """The checks of a build that came to its end, each with a list of what is wrong. The ports only out of context.

    wanted: the clocks that the design must have, in MHz
    """
    result = {}
    timing = read_timing((output / "timing_summary.rpt").read_text())
    for name, slack in timing["slack"].items():
        result[f"{name.lower()} timing"] = [f"not met: slack {slack} ns"] if slack is None or slack < 0 else []
    result["constraints"] = [f"check_timing: {count} x {name}" for name, count in timing["checks"].items()
                             if count and name not in PORT_CHECKS]
    if not timing["clocks"] or not timing["checks"]:
        result["constraints"].append("the timing report has no clock or no checks")
    result["constraints"] += [f"clock {name}: {timing['clocks'].get(name)} MHz, not {mhz:g}" for name, mhz in wanted.items()
                              if abs(timing["clocks"].get(name, 0) - mhz) > mhz / 1000]  # Vivado rounds the periods to 1 ps

    route = (output / "route_status.rpt").read_text()
    counts = {name.strip(): int(count) for name, count in re.findall(r"# of ([\w ]+?)\.* *: +(\d+) :", route)}
    result["routing"] = []
    if "nets with routing errors" not in counts or counts["routable nets"] != counts["fully routed nets"]:
        result["routing"].append(f"not all nets are routed: {counts}")
    elif counts["nets with routing errors"]:
        result["routing"].append(f"{counts['nets with routing errors']} nets with routing errors")

    for name, report in (("design rules", "drc.rpt"), ("methodology", "methodology.rpt")):
        text = (output / report).read_text()
        rules = [row for row in table_rows(text) if len(row) == 4 and row[3].isdigit()]
        result[name] = [f"{report}: {severity.lower()} {rule}, {description}, {count} times"
                        for rule, severity, description, count in rules if severity in ("Error", "Critical Warning")]
        if re.findall(r"^ *Checks found: (\d+)$", text, re.MULTILINE) != [str(sum(int(count) for *_, count in rules))]:
            result[name].append(f"{report} is not complete")
    result["clock crossings"] = check_crossings(output, len(timing["clocks"]))
    if (output / "ports.txt").exists():
        result["clock crossings"] += check_ports(output, timing["clocks"])
    if len(timing["clocks"]) > 1:
        result["synchronizers"] = check_synchronizers((output / "synchronizer_mtbf.rpt").read_text())
    log = (output / "vivado.log").read_text(errors="replace")
    result["messages"] = re.findall(r"^(?:ERROR|CRITICAL WARNING): .*", log, re.MULTILINE)
    if "Exiting Vivado" not in log:
        result["messages"].append("vivado.log is not complete")
    latches = used(output)["Register as Latch"][0]
    result["latches"] = [f"{latches:g} latches"] if latches else []
    return result


def check_crossings(output: Path, clocks: int) -> list:
    """What is wrong between the clocks: no synchronizer, no constraint, or bits too far apart"""
    problems = []
    text = (output / "cdc.rpt").read_text()
    header = re.search(r"^Severity +Source Clock .*\n([- ]+)\n((?:.+\n)*)\n", text, re.MULTILINE)
    rows = []
    if header:
        columns = [match.span() for match in re.finditer(r"-+", header[1])]
        names = [header[0].splitlines()[0][start:end].strip() for start, end in columns]
        rows = [dict(zip(names, (line[start:end].strip() for start, end in columns))) for line in header[2].splitlines()]
    for row in rows:
        way = f"cdc.rpt: {row['Source Clock']} to {row['Destination Clock']}"
        if row["Severity"] == "Critical" or int(row["Unsafe"]) or int(row["Unknown"]):
            problems.append(f"{way}: {row['Unsafe']} unsafe and {row['Unknown']} unknown of {row['Endpoints']} endpoints")
        if row["Exceptions"] != "Max Delay Datapath Only":
            problems.append(f"{way}: paths without a constraint for the crossing ({row['Exceptions']})")
        if int(row["No ASYNC_REG"]):
            problems.append(f"{way}: {row['No ASYNC_REG']} synchronizers without the attribute ASYNC_REG")
    skews = re.findall(r"^ +(?:Slow|Fast) +([\d.]+) +(-?[\d.]+) +(-?[\d.]+)\n",
                       (output / "bus_skew.rpt").read_text(), re.MULTILINE)
    problems += [f"bus_skew.rpt: slack {slack} ns" for _, _, slack in skews if float(slack) < 0]
    if clocks > 1 and not (rows and skews):
        problems.append("the reports have no crossings")
    details = (output / "cdc_details.rpt").read_text()
    if clocks > 1 and not re.search(r"^ID +Severity +Count +Description *\n[- ]+\n(?:.+\n)+\n", details, re.MULTILINE):
        problems.append("cdc_details.rpt has no list of the kinds of crossings")
    groups = re.search(r"^CDC-6 +\w+ +(\d+) ", details, re.MULTILINE)
    if groups and len(skews) < int(groups[1]):
        problems.append(f"bus_skew.rpt: only {len(skews)} of the {groups[1]} groups of bits that cross have a constraint")
    return problems


def check_synchronizers(text: str) -> list:
    """Whether they get enough time to settle. The timing is also met with much too little of it."""
    # The first column is a number. ASYNC is a signal without a clock: the one that says that the clocks run.
    problems = [f"synchronizer_mtbf.rpt: nothing is known about {row[8]}" for row in table_rows(text)
                if len(row) == 9 and row[0].isdigit() and row[1] == "UNDEFINED" and row[5] != "ASYNC"]
    overall = re.search(r"Overall Synchronizer MTBF:[> ]*([\d.e+]+) years\n", text)
    if not overall or float(overall[1]) < MTBF_YEARS:
        found = f"after {overall[1]} years" if overall else "sooner, or nothing is known about it"
        problems.append(f"synchronizer_mtbf.rpt: one of them fails {found}. It should take {MTBF_YEARS:.0e} years")
    return problems


def check_ports(output: Path, clocks: dict) -> list:
    """The ports that registers of a wrong clock use. Vivado reports none of these."""
    problems = []
    for port, *used_by in (line.split() for line in (output / "ports.txt").read_text().splitlines()):
        right = used_by[:1]
        if clocks.keys() == {"i_clk", "i_clk_flow"}:
            right = ["i_clk_flow" if FLOW_PORTS.fullmatch(port) else "i_clk"]
        if used_by and used_by != right:
            problems.append(f"port {port}: registers with {' and '.join(used_by)} use it")
    if not (output / "ports.txt").stat().st_size:
        problems.append("ports.txt is empty")
    return problems


def write_junit(top: str, output: Path, checks: dict, last_steps: tuple = ()) -> None:
    """A test case for each step and check. checks is empty if Vivado did not come to its end."""
    log, steps = ((output / name).read_text(errors="replace") if (output / name).exists() else ""
                  for name in ("vivado.log", "steps.txt"))
    times = {step: int(seconds) for step, seconds in (line.split() for line in steps.splitlines())}
    suite = ElementTree.Element("testsuite", name=f"vivado {top}")
    # Without checks the first step that did not end is the one that failed, or else the reports after them
    failed = None if checks else next((step for step in (*STEPS, *last_steps) if step not in times), "reports")
    for step in (*STEPS, *([REPAIR] if REPAIR in times else []), *last_steps, "reports"):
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


def summary(title: str, output: Path) -> str:
    timing = read_timing((output / "timing_summary.rpt").read_text())
    cells = used(output)
    total = [f"{count:,g} ({100 * count / available:.1f} %)" for count, available in
             (cells[name] for name in ("CLB LUTs", "CLB Registers", "Block RAM Tile", "URAM", "DSPs"))]
    version = output / "version.mem"  # only of a bitstream
    lines = [f"# {title}", "",
             *(["```", FpgaVersion.from_file(version).text, "```", ""] if version.exists() else []),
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


def judge(top: str, title: str, output: Path, finished: bool, clocks: dict, last_steps: tuple = ()) -> int:
    """Writes and prints the result of a build. clocks: what the design must have, in MHz. last_steps: those behind STEPS"""
    if not finished:
        write_junit(top, output, {}, last_steps)
        print(f"ERROR: Vivado did not finish, see {output / 'vivado.log'}")
        return 1
    checks = check(output, clocks)
    write_junit(top, output, checks, last_steps)
    problems = [f"{name}: {problem}" for name, found in checks.items() for problem in found]
    result = summary(title, output)
    if problems:
        result += "\n" + "".join(f"PROBLEM: {problem}\n" for problem in problems)
    (output / "summary.md").write_text(result)
    print("\n" + result)
    print(f"ERROR: {len(problems)} problems" if problems else "Timing is met and no check found a problem")
    return 1 if problems else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("top", nargs="?", default="dsp_coproc_1_0", help="the entity to build")
    parser.add_argument("-g", "--generic", action="append", default=[], metavar="NAME=VALUE", help="one of its generics")
    parser.add_argument("-c", "--clock", action="append", default=[], metavar="NAME=MHZ",
                        help=f"default {DMA_CLOCK:g} MHz for the DMA and {FLOW_CLOCK:g} MHz for everything else")
    parser.add_argument("--output-path", type=Path, help="default build/ooc/<top>")
    parser.add_argument("--threads", type=int, default=min(8, os.cpu_count()), help="the most Vivado can use is 8")
    args = parser.parse_args()
    if not shutil.which("vivado"):
        parser.error("vivado is not on the PATH")
    try:
        clocks = clocks_of(args.top, {name: float(mhz) for name, mhz in (clock.split("=") for clock in args.clock)})
    except ValueError as exc:
        parser.error(str(exc))

    output = (args.output_path or ROOT / "build" / "ooc" / args.top).resolve()
    print(f"Building {args.top} in {output}, " + ", ".join(f"{name} at {mhz:g} MHz" for name, mhz in clocks.items()), flush=True)
    write_clocks(clocks, output)
    finished = run_vivado("build_ooc.tcl", args.top, args.generic, args.threads, output)
    return judge(args.top, f"{' '.join([args.top, *args.generic])}, out of context", output, finished, clocks)


if __name__ == "__main__":
    sys.exit(main())
