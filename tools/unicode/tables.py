#!/usr/bin/env python3
# Copyright 2026 Rattle Foundation contributors
# SPDX-License-Identifier: Apache-2.0
"""Write core's tables of Unicode from what Rust's library says of each character.

    python3 tools/unicode/tables.py                    # write the two files, with the `rustc` on the PATH
    python3 tools/unicode/tables.py --rustc PATH       # with another one
    python3 tools/unicode/tables.py --check            # write nothing, and fail if a file would change

It replaces the arrays in rattle/library/core/src/third_party/unicode and leaves the rest of the files alone. If it
doesn't find one of them, it writes nothing and fails.
README.md says what to do after an update."""
import argparse
import pathlib
import re
import subprocess
import sys
import tempfile
import textwrap

HERE = pathlib.Path(__file__).resolve().parent
FOLDER = HERE.parents[1] / "rattle/library/core/src/third_party/unicode"
# The arrays that each file has.
FILES = {
    "properties.rt": {"PAGE_OF", "ROW_OF", "CELL_OF", "CELLS"},
    "tables.rt": {"LOWERCASE_RUNS", "LOWERCASE_TARGETS", "UPPERCASE_RUNS", "UPPERCASE_TARGETS", "LONG_UPPERCASE"},
}
CODES = 0x110000
# What a code that is no character has: it is escaped.
NO_CHARACTER = 1 << 6
# The characters whose lowercase is longer than one. No table has them: `to_lowercase` in core's `char/unicode.rt` does.
LONG_LOWERCASE = {0x130: [0x69, 0x307]}
# The longest line of each array. They differ, so that an update shows only what is new.
WIDTHS = {"PAGE_OF": 99, "ROW_OF": 99, "CELL_OF": 99, "CELLS": 100, "LONG_UPPERCASE": 120}
RUN_WIDTH = 112
ARRAY = re.compile(r"(const (\w+): &\[(u\d+); )\d+(\] = &\[\n)(.*?)(\n\];)", re.S)
LONG = re.compile(r'(const (LONG_UPPERCASE): &str = "\\\n)(.*?)(";)', re.S)
VERSION = re.compile(r"(Generated data of Unicode )\d+\.\d+\.\d+")


def ask(rustc):
    """The version of Unicode in that compiler's library, its properties by code, and its two maps of cases. A map has
    only the characters that have another case."""
    properties, lowercase, uppercase = bytearray([NO_CHARACTER]) * CODES, {}, {}
    with tempfile.TemporaryDirectory() as folder:
        program = pathlib.Path(folder) / "characters"
        subprocess.run([rustc, "--edition", "2021", "-O", "-o", program, HERE / "characters.rs"], check=True)
        with subprocess.Popen([program], stdout=subprocess.PIPE, encoding="utf-8") as answers:
            version = answers.stdout.readline().strip()
            for line in answers.stdout:
                code, byte, *others = line.split()
                code = int(code, 16)
                properties[code] = int(byte, 16)
                for cases, other in zip((lowercase, uppercase), others):
                    other = [int(it, 16) for it in other.split(",")]
                    if other != [code]:
                        cases[code] = other
        if answers.returncode:
            raise subprocess.CalledProcessError(answers.returncode, program)
    return version, properties, lowercase, uppercase


def blocks(items, size):
    """Splits a list into blocks and keeps each once. Gives the block at each place, and the kept ones in a row."""
    numbers, places, kept = {}, [], []
    for start in range(0, len(items), size):
        block = tuple(items[start : start + size])
        if block not in numbers:
            numbers[block] = len(numbers)
            kept += block
        places.append(numbers[block])
    return places, kept


def tree(properties):
    words = [int.from_bytes(bytes(properties[it : it + 8]), "little") for it in range(0, CODES, 8)]
    places, cells = blocks(words, 2)
    places, cell_of = blocks(places, 8)
    page_of, row_of = blocks(places, 32)
    return {"PAGE_OF": page_of, "ROW_OF": row_of, "CELL_OF": cell_of, "CELLS": cells}


def runs(cases):
    """The runs of codes whose other case is equally far away, with every code or every other one, and where each
    run's first code leads."""
    cases = {code: other[0] for code, other in cases.items() if len(other) == 1 and other[0] != code}
    shifts = {code: other - code for code, other in cases.items()}
    starts, targets, last = [], [], -1
    for first in sorted(cases):
        if first <= last:
            continue
        reached = 0
        for each in (1, 2):
            end = first
            while end + each - first < 0x80 and shifts.get(end + each) == shifts[first]:
                # A run passes over the code between two of its own, so that one may not have another case.
                if each == 2 and end + 1 in shifts:
                    break
                end += each
            if (end - first) // each > reached:
                reached, last, step = (end - first) // each, end, each
        if not reached:
            last, step = first, 1
        starts.append(first << 8 | (0x80 if step == 2 else 0) | last - first)
        targets.append(cases[first])
    return starts, targets


def arrays(properties, lowercase, uppercase):
    long_lowercase = {code: other for code, other in lowercase.items() if len(other) > 1}
    for code in sorted(long_lowercase.keys() | LONG_LOWERCASE.keys()):
        if long_lowercase.get(code) != LONG_LOWERCASE.get(code):
            raise ValueError(
                f"the lowercase of U+{code:04X} is longer than one character, or was: change `to_lowercase` in core's "
                "char/unicode.rt by hand, and LONG_LOWERCASE here")
    result = tree(properties)
    result["LOWERCASE_RUNS"], result["LOWERCASE_TARGETS"] = runs(lowercase)
    result["UPPERCASE_RUNS"], result["UPPERCASE_TARGETS"] = runs(uppercase)
    result["LONG_UPPERCASE"] = [[code, *other] for code, other in sorted(uppercase.items()) if len(other) > 1]
    return result


def spelled(name, items):
    if name == "LONG_UPPERCASE":
        words = ["".join(f"\\u{{{code:x}}}" for code in word) for word in items]
        lines = lined(words, WIDTHS[name] - 2)
        return " \\\n".join(lines) + " "
    if name.endswith("_OF"):
        words = [f"{it}," for it in items]
    else:
        digits = {"CELLS": 16, "RUNS": 8, "TARGETS": 5}[name.split("_")[-1]]
        words = [f"{it:#0{digits + 2}x}," for it in items]
    return "\n".join(lined(words, WIDTHS.get(name, RUN_WIDTH)))


def lined(words, width):
    return textwrap.wrap(" ".join(words), width, initial_indent="    ", subsequent_indent="    ")


def written(text, names, version, new):
    """The text of a file with the new arrays in place of its own, which have to be the named ones."""
    found = []

    def array(it):
        head, name, kind, middle, _, end = it.groups()
        found.append(name)
        items = new[name]
        if max(items) >> int(kind[1:]):
            raise ValueError(f"{name} has {max(items)}, which is no {kind}: give it a larger type by hand")
        return f"{head}{len(items)}{middle}{spelled(name, items)}{end}"

    def long(it):
        found.append(it[2])
        return it[1] + spelled(it[2], new[it[2]]) + it[4]

    text = LONG.sub(long, ARRAY.sub(array, text))
    text, versions = VERSION.subn(lambda it: it[1] + version, text)
    # What a pattern misses would stay as it is, and `--check` would call it right.
    wrong = [f"{name} is there {found.count(name)} times" for name in sorted(names) if found.count(name) != 1]
    if versions != 1:
        wrong.append(f"the line with the version is there {versions} times")
    if wrong:
        raise ValueError(f"written another way than this script knows: {', '.join(wrong)}")
    return text


def main(arguments=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--rustc", default="rustc", help="the compiler to ask")
    parser.add_argument("--check", action="store_true", help="write nothing, and fail if a file would change")
    options = parser.parse_args(arguments)

    version, *characters = ask(options.rustc)
    try:
        new = arrays(*characters)
    except ValueError as error:
        print(error, file=sys.stderr)
        return 2
    changed = {}
    for name, names in FILES.items():
        old = (FOLDER / name).read_text(encoding="utf-8")
        try:
            text = written(old, names, version, new)
        except ValueError as error:
            print(f"{name}: {error}", file=sys.stderr)
            return 2
        if text != old:
            changed[name] = text
    if not options.check:
        for name, text in changed.items():
            with open(FOLDER / name, "w", encoding="utf-8", newline="\n") as file:
                file.write(text)
    verb = "would change" if options.check else "changed"
    print(f"Unicode {version}: " + (f"{verb} {' and '.join(changed)}" if changed else "nothing changes"))
    counts = {"pages": max(new["PAGE_OF"]) + 1, "rows": max(new["ROW_OF"]) + 1, "cells": max(new["CELL_OF"]) + 1}
    print("blocks for Properties.antt: " + ", ".join(f"{name} {count}" for name, count in counts.items()))
    return 1 if changed and options.check else 0


if __name__ == "__main__":
    sys.exit(main())
