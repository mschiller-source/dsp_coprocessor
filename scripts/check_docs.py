#!/usr/bin/env python3
# Copyright (c) 2026, Matthew Schiller
# SPDX-License-Identifier: BSD-2-Clause
"""Check that every block has its document, that the document fits the VHDL, and that links in all documents lead somewhere

ip/<block>/hdl/<block>_1_0.vhd needs ip/<block>/docs/<block>_1_0.md, with the sections of SECTIONS. For an entity
the tables in "Generics" and "Inputs and outputs" must have every generic and port, with its type and direction:

    | `g_width` | `positive` | `64` | what it is for |
    | `i_data` | in | `std_logic_vector(g_width-1 downto 0)` | what it is |
    | `m_axi_*` | bus | any text | what it is |        stands for all ports that start like this
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SECTIONS = ("Block diagram", "Inputs and outputs", "Known issues")
FOLDERS = ("", "docs/", "ip/*/docs/", "test_data/", "board/**/")
CODE = re.compile(r"`([^`]*)`")
LINK = re.compile(r"\]\(([^)#\s]*)(?:#([^)\s]*))?(?: +\"[^\"]*\")?\)")


def interface(vhdl: str, entity: str) -> tuple:
    """({generic: (type, default)}, {port: (direction, type)}) of an entity, or None if there is none"""
    vhdl = re.sub(r"--.*", "", vhdl)
    found = re.search(rf"\bentity\s+{entity}\s+is\b(.*?)\bend\s*(?:;|entity\b|{entity}\b)", vhdl, re.DOTALL | re.IGNORECASE)
    if not found:
        return None
    result = []
    for kind in ("generic", "port"):
        items = {}
        start = re.search(rf"\b{kind}\s*\(", found[1], re.IGNORECASE)
        if start:
            depth, item, parts = 1, "", []
            for char in found[1][start.end():]:
                depth += (char == "(") - (char == ")")
                if depth == 0:
                    break
                if char == ";" and depth == 1:
                    parts.append(item)
                    item = ""
                else:
                    item += char
            for part in parts + [item]:
                names, declaration = part.split(":", 1)
                declaration, _, default = declaration.partition(":=")
                declaration, default = " ".join(declaration.split()), " ".join(default.split())
                for name in names.split(","):
                    if kind == "generic":
                        items[name.strip()] = (declaration, default)
                    else:
                        items[name.strip()] = tuple(declaration.split(" ", 1))
        result.append(items)
    return tuple(result)


def sections(text: str) -> dict:
    parts = re.split(r"^## +(.+)$", text, flags=re.MULTILINE)
    return dict(zip((name.strip() for name in parts[1::2]), parts[2::2]))


def rows(text: str) -> list:
    """The cells of the table rows that start with a name in backticks"""
    lines = [line for line in text.splitlines() if line.startswith("| `")]
    return [[cell.strip() for cell in line.strip().strip("|").split("|")] for line in lines]


def anchors(document: Path) -> set:
    """What GitHub and GitLab call the headings of a document in a link"""
    text = re.sub(r"^```.*?^```", "", document.read_text(encoding="utf-8"), flags=re.MULTILINE | re.DOTALL)
    names = set()
    for heading in re.findall(r"^#+ +(.+?) *$", text, flags=re.MULTILINE):
        name = base = re.sub(r"[^\w\- ]", "", re.sub(r"\]\([^)]*\)", "", heading).lower()).replace(" ", "-")
        number = 0
        while name in names:  # the second one with the same name
            number += 1
            name = f"{base}-{number}"
        names.add(name)
    return names


def links(document: Path) -> list:
    """The links in a document that lead nowhere. Those to other places are not looked at."""
    errors = []
    text = re.sub(r"^ *```.*?^ *```|`[^`\n]*`", "", document.read_text(encoding="utf-8"), flags=re.MULTILINE | re.DOTALL)  # not in code
    for link, anchor in LINK.findall(text):
        target = document.parent / link if link else document
        if "://" in link or link.startswith("mailto:"):
            continue
        if not target.exists():
            errors.append(f"has a link to {link}, which does not exist")
        elif anchor and target.suffix == ".md" and anchor not in anchors(target):
            errors.append(f"has a link to {link}#{anchor}, but no heading there has this name")
    return errors


def compare(found: dict, text: str, what: str) -> list:
    """The differences between the generics or ports in the VHDL and a section of the document"""
    errors = []
    missing = dict(found)
    for cells in rows(text):
        name = CODE.match(cells[0])[1]
        if name.endswith("*"):
            group = [port for port in missing if port.startswith(name[:-1])]
            errors += [] if group else [f"no {what} starts with {name[:-1]}"]
            for port in group:
                del missing[port]
            continue
        if name not in missing:
            errors.append(f"{what} {name} is not in the VHDL, or twice in the document")
            continue
        wanted = missing.pop(name)
        written = tuple(code[1] if (code := CODE.fullmatch(cell)) else cell for cell in cells[1:3])
        if written != tuple(wanted):
            errors.append(f"{what} {name} is {' '.join(wanted)}, not {' '.join(written)}")
        if len(cells) < 4 or not cells[3]:
            errors.append(f"{what} {name} has no description")
    return errors + [f"{what} {name} is not in the document" for name in missing]


def check(source: Path) -> list:
    block = source.parent.parent
    document = block / "docs" / f"{source.stem}.md"
    if not document.exists():
        return ["does not exist"]
    text = document.read_text(encoding="utf-8")
    parts = sections(text)
    errors = [f'has no section "{name}"' for name in SECTIONS if not parts.get(name, "").strip()]
    if "```mermaid" not in parts.get("Block diagram", "") and "](" not in parts.get("Block diagram", ""):
        errors.append("has no block diagram")
    found = interface(source.read_text(encoding="utf-8"), source.stem)
    if found:
        errors += compare(found[0], parts.get("Generics", ""), "generic")
        errors += compare(found[1], parts.get("Inputs and outputs", ""), "port")
    return errors


def main() -> int:
    sources = [path for block in sorted((ROOT / "ip").iterdir()) for path in sorted(block.glob("hdl/*.vhd"))
               if re.fullmatch(rf"{block.name}_\d+_\d+", path.stem)]
    failed = False
    for name in sorted({path.parent.parent.name for path in ROOT.glob("ip/*/hdl/*.vhd")} - {path.parent.parent.name for path in sources}):
        print(f"ERROR: ip/{name}/hdl has no {name}_<major>_<minor>.vhd")
        failed = True
    for source in sources:
        for error in check(source):
            print(f"ERROR: {source.parent.parent.relative_to(ROOT).as_posix()}/docs/{source.stem}.md {error}")
            failed = True
    documents = [path for folder in FOLDERS for path in sorted(ROOT.glob(f"{folder}*.md"))]
    for document in documents:
        for error in links(document):
            print(f"ERROR: {document.relative_to(ROOT).as_posix()} {error}")
            failed = True
    if not failed:
        print(f"the documents of all {len(sources)} blocks fit the VHDL, and all links in {len(documents)} documents work")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
