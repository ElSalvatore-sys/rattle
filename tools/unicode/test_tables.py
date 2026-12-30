#!/usr/bin/env python3
# Copyright 2026 Rattle Foundation contributors
# SPDX-License-Identifier: Apache-2.0
"""Tests of tables.py, without a rustc: `python3 tools/unicode/test_tables.py`."""
import contextlib
import io
import pathlib
import re
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import tables  # noqa: E402


def committed():
    """The arrays of the two files, and the text of each."""
    texts = {name: (tables.FOLDER / name).read_text(encoding="utf-8") for name in tables.FILES}
    found = {}
    for text in texts.values():
        for it in tables.ARRAY.finditer(text):
            found[it[2]] = [int(number, 0) for number in it[5].replace("\n", " ").split(",") if number.strip()]
        for it in tables.LONG.finditer(text):
            words = it[3].replace("\\\n", " ").split()
            found[it[2]] = [[int(code, 16) for code in re.findall(r"\\u\{(\w+)\}", word)] for word in words]
    return texts, found


def properties(found):
    """What the lookup in properties.rt gives for each code."""
    result = []
    for start in range(0, tables.CODES, 8):
        page = found["PAGE_OF"][start // 4096]
        row = found["ROW_OF"][page * 32 + start // 128 % 32]
        cell = found["CELL_OF"][row * 8 + start // 16 % 8]
        result += found["CELLS"][cell * 2 + start // 8 % 2].to_bytes(8, "little")
    return result


def cases(found, name):
    result = {}
    for run, target in zip(found[f"{name}_RUNS"], found[f"{name}_TARGETS"]):
        first = run >> 8
        for offset in range(0, (run & 0x7F) + 1, 2 if run & 0x80 else 1):
            result[first + offset] = [target + offset]
    return result


def lowercase(found):
    return {**cases(found, "LOWERCASE"), **tables.LONG_LOWERCASE}


class Tables(unittest.TestCase):
    def test_the_committed_tables_come_out_again(self):
        texts, found = committed()
        uppercase = cases(found, "UPPERCASE")
        uppercase.update({word[0]: word[1:] for word in found["LONG_UPPERCASE"]})
        new = tables.arrays(properties(found), lowercase(found), uppercase)
        self.assertEqual(new, found)
        for name, text in texts.items():
            version = tables.VERSION.search(text)[0].split()[-1]
            self.assertEqual(tables.written(text, tables.FILES[name], version, new), text, name)

    def test_an_array_that_the_pattern_misses_is_an_error(self):
        texts, found = committed()
        changes = {
            "ROW_OF is there 0 times": ("properties.rt", "ROW_OF: &[u16; ", "ROW_OF: &[u16;"),
            "LONG_UPPERCASE is there 0 times": ("tables.rt", 'LONG_UPPERCASE: &str = "', 'LONG_UPPERCASE: &str =  "'),
            "the version is there 0 times": ("tables.rt", "Generated data of Unicode", "Data of Unicode"),
        }
        for message, (name, old, new) in changes.items():
            text = texts[name]
            self.assertEqual(text.count(old), 1)
            with self.assertRaisesRegex(ValueError, message):
                tables.written(text.replace(old, new), tables.FILES[name], "18.0.0", found)

    def test_blocks_that_are_alike_are_kept_once(self):
        self.assertEqual(tables.blocks([1, 2, 3, 4, 1, 2], 2), ([0, 1, 0], [1, 2, 3, 4]))

    def test_a_run_has_every_code_or_every_other_one(self):
        self.assertEqual(tables.runs({10: [20], 11: [21], 12: [22]}), ([10 << 8 | 2], [20]))
        self.assertEqual(tables.runs({10: [11], 12: [13], 14: [15]}), ([10 << 8 | 0x80 | 4], [11]))

    def test_a_run_passes_over_no_code_that_has_another_case(self):
        starts, targets = tables.runs({10: [11], 11: [50], 12: [13]})
        self.assertEqual((starts, targets), ([10 << 8, 11 << 8, 12 << 8], [11, 50, 13]))

    def test_a_run_is_no_longer_than_its_byte_can_say(self):
        starts, _ = tables.runs({code: [code + 1000] for code in range(200)})
        self.assertEqual(starts, [0x7F, 0x80 << 8 | 199 - 0x80])

    def test_a_code_with_no_other_case_or_a_longer_one_is_in_no_run(self):
        self.assertEqual(tables.runs({10: [10], 11: [1, 2]}), ([], []))

    def test_a_number_too_large_for_its_type_is_refused(self):
        text = "//! Generated data of Unicode 1.0.0.\nconst ROW_OF: &[u8; 1] = &[\n    0,\n];"
        with self.assertRaisesRegex(ValueError, "ROW_OF has 256, which is no u8"):
            tables.written(text, {"ROW_OF"}, "1.0.0", {"ROW_OF": [256]})
        new = tables.written(text, {"ROW_OF"}, "2.0.0", {"ROW_OF": [7, 255]})
        self.assertEqual(new, "//! Generated data of Unicode 2.0.0.\nconst ROW_OF: &[u8; 2] = &[\n    7, 255,\n];")

    def run_in_a_copy(self, texts, *arguments, more_lowercase={}):
        """The status of the script in a folder with these files, what it says, and the files after it."""
        _, found = committed()
        uppercase = cases(found, "UPPERCASE")
        uppercase.update({word[0]: word[1:] for word in found["LONG_UPPERCASE"]})
        answers = "18.0.0", properties(found), {**lowercase(found), **more_lowercase}, uppercase
        said = io.StringIO()
        with tempfile.TemporaryDirectory() as folder:
            folder = pathlib.Path(folder)
            for name, text in texts.items():
                (folder / name).write_bytes(text.encode())
            with mock.patch.object(tables, "FOLDER", folder), mock.patch.object(tables, "ask", lambda _: answers), \
                    contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
                status = tables.main(list(arguments))
            return status, said.getvalue(), {name: (folder / name).read_bytes().decode() for name in texts}

    def test_check_fails_for_a_wrong_number_and_writes_nothing(self):
        texts, _ = committed()
        wrong = dict(texts, **{"tables.rt": texts["tables.rt"].replace("0x0000c016", "0x0000c015", 1)})
        self.assertNotEqual(wrong, texts)
        self.assertEqual(self.run_in_a_copy(texts, "--check")[0], 0)
        status, said, after = self.run_in_a_copy(wrong, "--check")
        self.assertEqual((status, after), (1, wrong))
        self.assertIn("would change tables.rt", said)
        self.assertEqual(self.run_in_a_copy(wrong)[::2], (0, texts))

    def test_a_longer_lowercase_that_the_library_lacks_is_an_error(self):
        texts, _ = committed()
        for more in ({0x1E9E: [0x73, 0x73]}, {0x130: [0x69]}):
            status, said, after = self.run_in_a_copy(texts, "--check", more_lowercase=more)
            self.assertEqual((status, after), (2, texts))
            self.assertIn(f"the lowercase of U+{min(more):04X}", said)

    def test_no_file_is_written_if_an_array_is_missed_in_one(self):
        texts, _ = committed()
        wrong = {
            "properties.rt": texts["properties.rt"].replace("0x4040404040404040", "0x4040404040404041", 1),
            "tables.rt": texts["tables.rt"].replace("UPPERCASE_TARGETS: &[u32; ", "UPPERCASE_TARGETS: &[u32;"),
        }
        for arguments in ([], ["--check"]):
            status, said, after = self.run_in_a_copy(wrong, *arguments)
            self.assertEqual((status, after), (2, wrong))
            self.assertRegex(said, "^tables.rt: .*UPPERCASE_TARGETS is there 0 times")


if __name__ == "__main__":
    unittest.main()
