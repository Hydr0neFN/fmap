"""Comprehensive unit tests for fmap v1 features.

Run from repo root: python3 -m unittest discover -s tests
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import fmap
from fmap_lib.parsers import EnclosingIndex, build_outline, enclosing_entry, split_lines
from tests.test_fmap_v0 import FMAP_SCRIPT, NOFLAGS, FmapTestBase


class TestDepth(FmapTestBase):
    def test_depth_1_and_2_with_hidden_counts(self):
        text = "# A\n## B\n### C\n## D\n# E\n"
        p = self.write("d.md", text)

        rc, out1, err = self.call(p, "--depth", "1", "--no-snapshot")
        self.assertEqual(rc, 0, err)
        body1 = out1.splitlines()[1:]
        self.assertEqual(body1, [
            "L1-4 (4L)  A [+3]",
            "L5-5 (1L)  E",
        ])

        rc, out2, err = self.call(p, "--depth", "2", "--no-snapshot")
        self.assertEqual(rc, 0, err)
        body2 = out2.splitlines()[1:]
        self.assertEqual(body2, [
            "L1-4 (4L)  A",
            "L2-3 (2L)    B [+1]",
            "L4-4 (1L)    D",
            "L5-5 (1L)  E",
        ])


class TestNestedMarkdownPath(FmapTestBase):
    def test_nested_section_path_and_child_inclusion(self):
        text = "# Guide\nintro\n## Install\nsteps\n### Windows\nwin steps\n## Usage\nrun\n"
        p = self.write("doc.md", text)

        rc, out, err = self.call(p, "--section", "Install/Windows", "--no-snapshot")
        self.assertEqual(rc, 0, err)
        lines = out.splitlines()
        self.assertEqual(lines[1], "Read offset=5 limit=2")
        self.assertEqual(lines[2:], ["### Windows", "win steps"])

        # Parent section includes its child sections
        rc, out_p, err = self.call(p, "--section", "Install", "--no-snapshot")
        self.assertEqual(rc, 0, err)
        plines = out_p.splitlines()
        self.assertEqual(plines[1], "Read offset=3 limit=4")
        self.assertIn("### Windows", plines)
        self.assertIn("win steps", plines)


class TestPythonClassMethodPath(FmapTestBase):
    def test_nested_class_and_method_paths(self):
        text = (
            "def top():\n"
            "    return 1\n\n"
            "class Outer:\n"
            "    def run(self):\n"
            "        pass\n\n"
            "    class Inner:\n"
            "        def work(self):\n"
            "            return 2\n"
        )
        p = self.write("mod.py", text)
        rc, out, err = self.call(p, "--json", "--no-snapshot")
        self.assertEqual(rc, 0, err)
        entries = json.loads(out)["entries"]
        self.assertEqual(
            [(e["depth"], e["path"]) for e in entries],
            [(1, "top"), (1, "Outer"), (2, "Outer/run"), (2, "Outer/Inner"), (3, "Outer/Inner/work")],
        )

        rc, sec, err = self.call(p, "--section", "Outer/Inner/work", "--no-snapshot")
        self.assertEqual(rc, 0, err)
        slines = sec.splitlines()
        self.assertEqual(slines[1], "Read offset=9 limit=2")
        self.assertEqual(slines[2], "        def work(self):")


class TestSectionAmbiguityAndPrefix(FmapTestBase):
    def test_ambiguity_exit_3_with_candidates(self):
        text = "# A\n## Setup\na1\n# B\n## Setup\nb1\n"
        p = self.write("dup.md", text)
        rc, out, err = self.call(p, "--section", "Setup", "--no-snapshot")
        self.assertEqual(rc, 3)
        self.assertEqual(err, "")
        self.assertIn("ambiguous: Setup", out)
        self.assertIn("A/Setup", out)
        self.assertIn("B/Setup", out)

        # Qualified path resolves unambiguously
        rc2, out2, _ = self.call(p, "--section", "B/Setup", "--no-snapshot")
        self.assertEqual(rc2, 0)
        self.assertIn("b1", out2)

    def test_not_found_exit_3_caps_candidates_at_10(self):
        text = "".join(f"# Sec{i}\nline {i}\n" for i in range(15))
        p = self.write("many.md", text)
        rc, out, _ = self.call(p, "--section", "NonExistent", "--no-snapshot")
        self.assertEqual(rc, 3)
        lines = out.splitlines()
        self.assertEqual(lines[0], "not found: NonExistent")
        self.assertEqual(len(lines) - 1, 10)

    def test_prefix_match_unique_and_parent_not_ambiguous_with_child(self):
        text = "# Introduction\nhello\n## Details\ninfo\n# Outro\nbye\n"
        p = self.write("pref.md", text)

        # Unique prefix on parent name does not collide with child Introduction/Details
        rc, out, err = self.call(p, "--section", "Intro", "--no-snapshot")
        self.assertEqual(rc, 0, err)
        self.assertIn("Read offset=1 limit=4", out)

        # Unique prefix on qualified path
        rc2, out2, err2 = self.call(p, "--section", "Introduction/Det", "--no-snapshot")
        self.assertEqual(rc2, 0, err2)
        self.assertIn("Read offset=3 limit=2", out2)


class TestSectionMultiAndSharedBudget(FmapTestBase):
    def test_multi_section_shared_budget_and_continuation(self):
        s1 = "# Alpha\n" + "".join(f"alpha line {i}\n" for i in range(1, 25))
        s2 = "# Beta\n" + "".join(f"beta line {i}\n" for i in range(1, 25))
        p = self.write("multi.md", s1 + s2)

        rc, out, err = self.call(p, "--section", "Alpha", "--section", "Beta", "--max-chars", "220", "--no-snapshot")
        self.assertEqual(rc, 0, err)
        lines = out.splitlines()
        body = "\n".join(lines[1:])
        self.assertLessEqual(len(body), 220)
        self.assertIn("=== Alpha ===", body)
        self.assertIn("Read offset=1 limit=25", body)
        self.assertTrue(lines[-1].startswith("... omitted: "))
        self.assertIn("continue: fmap ", lines[-1])


class TestHashShorthand(FmapTestBase):
    def test_path_hash_section_and_filename_with_hash(self):
        p1 = self.write("notes.md", "# Intro\nhi\n# End\nbye\n")
        rc, out, err = self.call(f"{p1}#End", "--no-snapshot")
        self.assertEqual(rc, 0, err)
        self.assertIn("Read offset=3 limit=2", out)
        self.assertIn("bye", out)

        # File whose own name contains '#'
        p2 = self.write("c#guide.md", "# Intro\ncsharp\n# Tips\nuse it\n")
        rc_whole, out_whole, err_whole = self.call(p2, "--no-snapshot")
        self.assertEqual(rc_whole, 0, err_whole)
        self.assertIn("L1-2 (2L)  Intro", out_whole)

        rc_sec, out_sec, err_sec = self.call(f"{p2}#Tips", "--no-snapshot")
        self.assertEqual(rc_sec, 0, err_sec)
        self.assertIn("Read offset=3 limit=2", out_sec)
        self.assertIn("use it", out_sec)


class TestLocate(FmapTestBase):
    def test_locate_single_repeatable_and_ambiguous(self):
        p = self.write("loc.md", "# One\nx\n# Two\ny\nz\n")
        rc, out, err = self.call(p, "--locate", "One", "--locate", "Two", "--no-snapshot")
        self.assertEqual(rc, 0, err)
        lines = out.splitlines()
        hash12 = lines[0].rsplit("hash ", 1)[1]
        disp = fmap.display_path(p)
        self.assertEqual(lines[1], f"{hash12} {disp} One Read offset=1 limit=2")
        self.assertEqual(lines[2], f"{hash12} {disp} Two Read offset=3 limit=3")
        self.assertNotIn("\nx\n", out)

        p_dup = self.write("loc_dup.md", "# A\n## Dup\nx\n# B\n## Dup\ny\n")
        rc_amb, out_amb, _ = self.call(p_dup, "--locate", "Dup", "--no-snapshot")
        self.assertEqual(rc_amb, 3)
        self.assertIn("ambiguous: Dup", out_amb)
        self.assertIn("A/Dup", out_amb)
        self.assertIn("B/Dup", out_amb)


class TestLinesAndAround(FmapTestBase):
    def test_lines_range_and_clamping(self):
        p = self.write("nums.txt", "".join(f"L{i}\n" for i in range(1, 21)))
        rc, out, err = self.call(p, "--lines", "5-8", "--no-snapshot")
        self.assertEqual(rc, 0, err)
        lines = out.splitlines()
        self.assertEqual(lines[1], "Read offset=5 limit=4")
        self.assertEqual(lines[2:], ["L5", "L6", "L7", "L8"])

        # End clamped to EOF
        rc2, out2, _ = self.call(p, "--lines", "19-50", "--no-snapshot")
        self.assertEqual(rc2, 0)
        self.assertEqual(out2.splitlines()[1], "Read offset=19 limit=2")

        # Invalid range -> exit 2
        rc3, _, err3 = self.call(p, "--lines", "10-5", "--no-snapshot")
        self.assertEqual(rc3, 2)
        self.assertTrue(err3)

    def test_around_default_and_custom_context_clamped(self):
        p = self.write("ctx.txt", "".join(f"line {i}\n" for i in range(1, 31)))
        rc, out, err = self.call(p, "--around", "3", "--no-snapshot")
        self.assertEqual(rc, 0, err)
        self.assertEqual(out.splitlines()[1], "Read offset=1 limit=13")

        rc2, out2, err2 = self.call(p, "--around", "29", "-C", "3", "--no-snapshot")
        self.assertEqual(rc2, 0, err2)
        self.assertEqual(out2.splitlines()[1], "Read offset=26 limit=5")


class TestGrep(FmapTestBase):
    def test_grep_whole_file_scoped_max_and_errors(self):
        text = (
            "# Alpha\n"
            "find ME here\n"
            "## Sub\n"
            "another me match\n"
            "# Beta\n"
            "me in beta\n"
        )
        p = self.write("g.md", text)

        # Whole file with innermost enclosing path
        rc, out, err = self.call(p, "--grep", "me", "--no-snapshot")
        self.assertEqual(rc, 0, err)
        body = out.splitlines()[1:]
        self.assertEqual(body, [
            "2: find ME here   [Alpha]",
            "4: another me match   [Alpha/Sub]",
            "6: me in beta   [Beta]",
        ])

        # Section-scoped grep
        rc2, out2, err2 = self.call(p, "--grep", "me", "--section", "Beta", "--no-snapshot")
        self.assertEqual(rc2, 0, err2)
        self.assertEqual(out2.splitlines()[1:], ["6: me in beta   [Beta]"])

        # --max cap
        rc3, out3, err3 = self.call(p, "--grep", "me", "--max", "2", "--no-snapshot")
        self.assertEqual(rc3, 0, err3)
        self.assertEqual(out3.splitlines()[-1], "... 1 more")

        # Invalid regex -> exit 2
        rc4, _, err4 = self.call(p, "--grep", "[unclosed", "--no-snapshot")
        self.assertEqual(rc4, 2)
        self.assertIn("invalid regex", err4)

        # Non-combinable with --locate / --lines / --around -> exit 2
        for bad_flag in (["--locate", "Alpha"], ["--lines", "1-2"], ["--around", "2"]):
            rc_bad, _, err_bad = self.call(p, "--grep", "me", *bad_flag, "--no-snapshot")
            self.assertEqual(rc_bad, 2)
            self.assertTrue(err_bad)


class TestSinceAndSnapshot(FmapTestBase):
    def test_since_unchanged_changed_and_no_snapshot(self):
        p = self.write("s.md", "# Keep\nsame\n# Edit\nv1\n# Drop\ngone\n")
        rc1, out1, err1 = self.call(p)
        self.assertEqual(rc1, 0, err1)
        h1 = out1.splitlines()[0].rsplit("hash ", 1)[1]

        # Unchanged
        rc_same, out_same, _ = self.call(p, "--since", h1)
        self.assertEqual(rc_same, 0)
        self.assertIn(f"unchanged since {h1}", out_same)

        # Modify file: Edit changed, Drop removed, Added new
        self.write("s.md", "# Keep\nsame\n# Edit\nv2\n# Added\nfresh\n")
        rc_diff, out_diff, err_diff = self.call(p, "--since", h1)
        self.assertEqual(rc_diff, 0, err_diff)
        self.assertIn("1 changed, 1 new, 1 removed", out_diff)
        self.assertIn("changed  Edit  Read offset=3 limit=2", out_diff)
        self.assertIn("new  Added  Read offset=5 limit=2", out_diff)
        self.assertIn("removed: Drop", out_diff)
        self.assertIn("v2", out_diff)
        self.assertIn("fresh", out_diff)

        # Unknown hash -> no snapshot fallback
        rc_miss, out_miss, _ = self.call(p, "--since", "000000000000")
        self.assertEqual(rc_miss, 0)
        self.assertIn("no snapshot for 000000000000; showing outline", out_miss)
        self.assertIn("L1-2 (2L)  Keep", out_miss)

    def test_no_snapshot_writes_nothing(self):
        p = self.write("ns.md", "# Title\nhi\n")
        rc, _, err = self.call(p, "--no-snapshot")
        self.assertEqual(rc, 0, err)
        self.assertFalse(os.path.exists(self.cache))


class TestSnapshotLruPrune(FmapTestBase):
    def test_prune_by_age_and_size_preserves_other_files(self):
        os.makedirs(self.cache, exist_ok=True)
        other_file = os.path.join(self.cache, "notes.txt")
        with open(other_file, "w", encoding="utf-8") as f:
            f.write("do not touch")

        old_snap = os.path.join(self.cache, "aaaaaaaa-111111111111.json")
        mid_snap = os.path.join(self.cache, "bbbbbbbb-222222222222.json")
        with open(old_snap, "w", encoding="utf-8") as f:
            f.write('{"path":"x","hash":"111111111111","sections":{}}' + " " * 200)
        with open(mid_snap, "w", encoding="utf-8") as f:
            f.write('{"path":"y","hash":"222222222222","sections":{}}' + " " * 200)

        now = time.time()
        os.utime(old_snap, (now - 1000, now - 1000))
        os.utime(mid_snap, (now - 10, now - 10))

        orig_age = fmap.SNAPSHOT_MAX_AGE_SECONDS
        orig_bytes = fmap.SNAPSHOT_MAX_BYTES
        try:
            # First prune by age (old_snap > 100s old, mid_snap stays)
            fmap.SNAPSHOT_MAX_AGE_SECONDS = 100
            fmap.SNAPSHOT_MAX_BYTES = 10 * 1024 * 1024
            p = self.write("live.md", "# Live\nok\n")
            rc, _, err = self.call(p)
            self.assertEqual(rc, 0, err)
            self.assertFalse(os.path.exists(old_snap))
            self.assertTrue(os.path.exists(mid_snap))
            self.assertTrue(os.path.exists(other_file))

            # Next prune by size (mid_snap evicted when cap is tiny)
            fmap.SNAPSHOT_MAX_BYTES = 100
            self.write("live.md", "# Live\nok v2\n")
            rc2, _, err2 = self.call(p)
            self.assertEqual(rc2, 0, err2)
            self.assertFalse(os.path.exists(mid_snap))
            self.assertTrue(os.path.exists(other_file))
        finally:
            fmap.SNAPSHOT_MAX_AGE_SECONDS = orig_age
            fmap.SNAPSHOT_MAX_BYTES = orig_bytes


class TestFind(FmapTestBase):
    def test_find_skips_ignored_dirs_sorts_exact_first_and_no_snapshots(self):
        self.write("src/app.py", "def parse_config():\n    pass\n\ndef parse():\n    pass\n")
        self.write("docs/guide.md", "# Parse\ninfo\n")
        self.write("node_modules/pkg/index.js", "function parse() {}\n")
        self.write(".git/hooks/check.py", "def parse():\n    pass\n")
        self.write("src/bin.py", b"def parse():\0\n", binary=True)

        rc, out, err = self.call("--find", "parse", self.dir)
        self.assertEqual(rc, 0, err)
        lines = out.splitlines()
        self.assertEqual(lines, [
            "docs/guide.md:L1-2 Parse",
            "src/app.py:L4-5 parse",
            "src/app.py:L1-2 parse_config",
        ])
        self.assertFalse(os.path.exists(self.cache))

    def test_find_caps_and_mutual_exclusion(self):
        for i in range(6):
            self.write(f"f{i}.py", f"def target_{i}():\n    pass\n")

        orig_files = fmap.FIND_MAX_FILES
        orig_results = fmap.FIND_MAX_RESULTS
        orig_bytes = fmap.FIND_MAX_FILE_BYTES
        orig_secs = fmap.FIND_MAX_SECONDS
        try:
            fmap.FIND_MAX_FILES = 2
            rc, out, err = self.call("--find", "target", self.dir)
            self.assertEqual(rc, 0, err)
            self.assertIn("... stopped: file limit (2 files)", out)

            fmap.FIND_MAX_FILES = 100
            fmap.FIND_MAX_RESULTS = 3
            rc2, out2, err2 = self.call("--find", "target", self.dir)
            self.assertEqual(rc2, 0, err2)
            self.assertIn("... stopped: result limit (3 results)", out2)

            fmap.FIND_MAX_RESULTS = 100
            fmap.FIND_MAX_FILE_BYTES = 5
            rc_sz, out_sz, _ = self.call("--find", "target", self.dir)
            self.assertEqual(rc_sz, 0)
            self.assertEqual(out_sz, "")

            fmap.FIND_MAX_FILE_BYTES = orig_bytes
            fmap.FIND_MAX_SECONDS = 0.0
            rc_tm, out_tm, _ = self.call("--find", "target", self.dir)
            self.assertEqual(rc_tm, 0)
            self.assertIn("... stopped: time limit", out_tm)
        finally:
            fmap.FIND_MAX_FILES = orig_files
            fmap.FIND_MAX_RESULTS = orig_results
            fmap.FIND_MAX_FILE_BYTES = orig_bytes
            fmap.FIND_MAX_SECONDS = orig_secs

        # Passing both --find and <path> exits 2
        rc3, _, err3 = self.call("extra.py", "--find", "target", self.dir)
        self.assertEqual(rc3, 2)
        self.assertTrue(err3)


class TestCsv(FmapTestBase):
    def test_csv_and_tsv_outline_and_section_rejected(self):
        long_cell = "x" * 250
        text = f"id,name,notes\n1,alice,{long_cell}\n2,bob,ok\n3,carol,ok\n4,dave,ok\n"
        p = self.write("data.csv", text)

        rc, out, err = self.call(p, "--no-snapshot")
        self.assertEqual(rc, 0, err)
        lines = out.splitlines()
        self.assertIn("| csv | hash ", lines[0])
        self.assertEqual(lines[1], "header: id,name,notes")
        self.assertEqual(lines[2], "rows: 4")
        self.assertEqual(len(lines), 6)  # header + header row + rows: N + 3 sample rows
        self.assertTrue(lines[3].endswith("..."))
        self.assertLessEqual(len(lines[3].split(": ", 1)[1]), 200)

        rc_sec, _, err_sec = self.call(p, "--section", "header", "--no-snapshot")
        self.assertEqual(rc_sec, 2)
        self.assertIn("not supported", err_sec)

        p_tsv = self.write("data.tsv", "k\tv\na\t1\nb\t2\n")
        rc_t, out_t, err_t = self.call(p_tsv, "--no-snapshot")
        self.assertEqual(rc_t, 0, err_t)
        self.assertIn("| csv | hash ", out_t.splitlines()[0])
        self.assertIn("rows: 2", out_t)


class TestEncodings(FmapTestBase):
    def test_utf8_bom_utf16_le_be_and_cp1252(self):
        # UTF-8 BOM on markdown and ps1
        p_md = self.write("u8.md", b"\xef\xbb\xbf# Title\nbody\n", binary=True)
        rc, out, err = self.call(p_md, "--json", "--no-snapshot")
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(out)["entries"][0]["name"], "Title")

        p_ps = self.write("u8.ps1", b"\xef\xbb\xbffunction Foo {\n}\n", binary=True)
        rc_ps, out_ps, _ = self.call(p_ps, "--json", "--no-snapshot")
        self.assertEqual(rc_ps, 0)
        self.assertEqual(json.loads(out_ps)["entries"][0]["start"], 1)

        # UTF-16 LE BOM (contains NUL bytes, must NOT be treated as binary)
        p_u16le = self.write("u16le.md", "# Heading\ntext\n".encode("utf-16"), binary=True)
        rc_le, out_le, err_le = self.call(p_u16le, "--json", "--no-snapshot")
        self.assertEqual(rc_le, 0, err_le)
        self.assertEqual(json.loads(out_le)["entries"][0]["name"], "Heading")

        # UTF-16 BE BOM
        p_u16be = self.write("u16be.md", b"\xfe\xff" + "# BigEndian\ntext\n".encode("utf-16-be"), binary=True)
        rc_be, out_be, err_be = self.call(p_u16be, "--json", "--no-snapshot")
        self.assertEqual(rc_be, 0, err_be)
        self.assertEqual(json.loads(out_be)["entries"][0]["name"], "BigEndian")

        # cp1252 non-UTF-8 bytes (0x93 / 0x94 smart quotes, 0xe9 e-acute)
        p_cp = self.write("win.md", b"# Caf\xe9 \x93Hi\x94\ntext\n", binary=True)
        rc_cp, out_cp, err_cp = self.call(p_cp, "--json", "--no-snapshot")
        self.assertEqual(rc_cp, 0, err_cp)
        self.assertEqual(json.loads(out_cp)["entries"][0]["name"], "Caf\u00e9 \u201cHi\u201d")


class TestLineCounting(FmapTestBase):
    def test_crlf_lf_lone_cr_no_final_newline_and_empty(self):
        p_lf = self.write("lf.md", b"# A\nline2\n## B\n", binary=True)
        p_crlf = self.write("crlf.md", b"# A\r\nline2\r\n## B\r\n", binary=True)
        p_no_nl = self.write("nonl.md", b"# A\nline2\n## B", binary=True)
        p_cr = self.write("cr.txt", b"a\rb\nc\n", binary=True)
        p_empty = self.write("empty.md", b"", binary=True)

        d_lf = json.loads(self.call(p_lf, "--json", "--no-snapshot")[1])
        d_crlf = json.loads(self.call(p_crlf, "--json", "--no-snapshot")[1])
        d_nonl = json.loads(self.call(p_no_nl, "--json", "--no-snapshot")[1])
        d_cr = json.loads(self.call(p_cr, "--json", "--no-snapshot")[1])
        d_empty = json.loads(self.call(p_empty, "--json", "--no-snapshot")[1])

        self.assertEqual(d_lf["lines"], 3)
        self.assertEqual(d_crlf["lines"], 3)
        self.assertEqual(d_nonl["lines"], 3)
        self.assertEqual(d_cr["lines"], 2)  # lone \r is NOT a line break
        self.assertEqual(d_empty["lines"], 0)


class TestMinifiedAndLongLines(FmapTestBase):
    def test_minified_outline_fallback_and_long_line_cut(self):
        long_js = "function a(){return 1;}" * 120  # 2760 chars
        p = self.write("bundle.js", long_js + "\n")

        rc, out, err = self.call(p, "--no-snapshot")
        self.assertEqual(rc, 0, err)
        self.assertIn("minified", out.lower())
        self.assertIn("(lines 1-1)", out)

        rc_l, out_l, err_l = self.call(p, "--lines", "1-1", "--no-snapshot")
        self.assertEqual(rc_l, 0, err_l)
        self.assertIn(f" ...[cut, {len(long_js)} chars]", out_l)


class TestErrorsAndBinary(FmapTestBase):
    def test_binary_missing_and_directory_exit_2(self):
        p_bin = self.write("a.bin", b"abc\0def", binary=True)
        rc, _, err = self.call(p_bin)
        self.assertEqual(rc, 2)
        self.assertIn("binary file, not outlined", err)

        rc_miss, _, err_miss = self.call(os.path.join(self.dir, "missing.md"))
        self.assertEqual(rc_miss, 2)
        self.assertTrue(err_miss)

        rc_dir, _, err_dir = self.call(self.dir)
        self.assertEqual(rc_dir, 2)
        self.assertTrue(err_dir)


class TestJsonAndHelp(FmapTestBase):
    def test_json_shape_and_hash(self):
        raw = b"# T\nx\n"
        p = self.write("j.md", raw, binary=True)
        expected_hash = hashlib.sha256(raw).hexdigest()[:12]
        rc, out, err = self.call(p, "--json", "--no-snapshot")
        self.assertEqual(rc, 0, err)
        d = json.loads(out)
        self.assertEqual(d, {
            "path": fmap.display_path(p),
            "lines": 2,
            "chars": 6,
            "kind": "markdown",
            "hash": expected_hash,
            "entries": [{"start": 1, "end": 2, "depth": 1, "name": "T", "path": "T"}],
        })

    def test_help_contains_examples_and_api_table(self):
        rc, out, err = self.call("--help")
        self.assertEqual(rc, 0, err)
        self.assertIn("Examples:", out)
        self.assertIn("--find", out)
        self.assertIn("get --outline", out)
        self.assertIn("If-None-Match", out)
        self.assertIn("Document `get` API equivalence:", out)


class TestBudgetTruncation(FmapTestBase):
    def test_outline_budget_truncation_marker(self):
        text = "".join(f"# Heading {i}\nbody\n" for i in range(1, 80))
        p = self.write("big.md", text)
        rc, out, err = self.call(p, "--max-chars", "300", "--no-snapshot")
        self.assertEqual(rc, 0, err)
        lines = out.splitlines()
        body = "\n".join(lines[1:])
        self.assertLessEqual(len(body), 300)
        self.assertTrue(lines[-1].startswith("... omitted: "))
        self.assertIn("continue: fmap ", lines[-1])
        self.assertIn("--lines ", lines[-1])


class TestPathHelpers(FmapTestBase):
    def test_display_path_windows_macos_and_tilde(self):
        # Pure string inputs: Windows-style and macOS-style
        win_raw = "C:\\Users\\x\\a.md"
        self.assertEqual(fmap.display_path(win_raw), "C:/Users/x/a.md")
        self.assertEqual(fmap.display_path(r"C:\projects\x\a.md"), "C:/projects/x/a.md")

        mac_raw = "/Users/x/a.md"
        self.assertEqual(fmap.display_path(mac_raw), "/Users/x/a.md")
        self.assertEqual(fmap.display_path("/opt/docs/a.md"), "/opt/docs/a.md")

        # Tilde expansion with HOME and USERPROFILE pointed at tmp dir
        orig_home = os.environ.get("HOME")
        orig_up = os.environ.get("USERPROFILE")
        try:
            os.environ["HOME"] = self.dir
            os.environ["USERPROFILE"] = self.dir
            expected = self.dir.replace("\\", "/") + "/a.md"
            self.assertEqual(fmap.display_path("~/a.md"), expected)
        finally:
            if orig_home is None:
                os.environ.pop("HOME", None)
            else:
                os.environ["HOME"] = orig_home
            if orig_up is None:
                os.environ.pop("USERPROFILE", None)
            else:
                os.environ["USERPROFILE"] = orig_up

    def test_split_path_section_windows_and_macos_styles(self):
        win_tok = "C:\\Users\\x\\a.md"
        mac_tok = "/Users/x/a.md"
        win_file = r"C:\projects\x\a.md"
        win_hash_file = r"C:\projects\x\c#guide.md"
        mac_file = "/opt/docs/a.md"
        mac_hash_file = "/opt/docs/c#guide.md"
        existing = {win_tok, mac_tok, win_file, win_hash_file, mac_file, mac_hash_file}

        def fake_is_file(candidate: str) -> bool:
            return candidate in existing

        self.assertEqual(fmap.split_path_section(f"{win_tok}#Intro", fake_is_file), (win_tok, "Intro"))
        self.assertEqual(fmap.split_path_section(f"{mac_tok}#Intro", fake_is_file), (mac_tok, "Intro"))

        self.assertEqual(fmap.split_path_section(f"{win_file}#Intro", fake_is_file), (win_file, "Intro"))
        self.assertEqual(fmap.split_path_section(win_hash_file, fake_is_file), (win_hash_file, None))
        self.assertEqual(fmap.split_path_section(f"{win_hash_file}#Tips", fake_is_file), (win_hash_file, "Tips"))

        self.assertEqual(fmap.split_path_section(f"{mac_file}#Intro", fake_is_file), (mac_file, "Intro"))
        self.assertEqual(fmap.split_path_section(mac_hash_file, fake_is_file), (mac_hash_file, None))
        self.assertEqual(fmap.split_path_section(f"{mac_hash_file}#Tips", fake_is_file), (mac_hash_file, "Tips"))


class TestV1Fixes(FmapTestBase):
    def test_duplicate_qualified_paths_suffixes_and_selection(self):
        # Multiple level-0 headings so # T does not trigger single-title-root
        text = (
            "# T\n"
            "## A\n"
            "first a\n"
            "## A\n"
            "second a\n"
            "## B\n"
            "only b\n"
            "# U\n"
            "tail\n"
        )
        p = self.write("dups.md", text)

        # Outline --json path field
        rc, out_json, err = self.call(p, "--json", "--no-snapshot")
        self.assertEqual(rc, 0, err)
        entries = json.loads(out_json)["entries"]
        self.assertEqual([e["path"] for e in entries], ["T", "T/A~1", "T/A~2", "T/B", "U"])

        # Plain A or T/A is ambiguous (exit 3) with ~1, ~2 shown in candidate list
        for sel in ("A", "T/A"):
            rc_amb, out_amb, _ = self.call(p, "--section", sel, "--no-snapshot")
            self.assertEqual(rc_amb, 3)
            self.assertIn(f"ambiguous: {sel}", out_amb)
            self.assertIn("T/A~1", out_amb)
            self.assertIn("T/A~2", out_amb)

        # Selecting by ~k (short name or qualified path)
        rc_s1, out_s1, _ = self.call(p, "--section", "A~1", "--no-snapshot")
        self.assertEqual(rc_s1, 0)
        self.assertIn("first a", out_s1)
        self.assertNotIn("second a", out_s1)

        rc_s2, out_s2, _ = self.call(p, "--section", "T/A~2", "--no-snapshot")
        self.assertEqual(rc_s2, 0)
        self.assertIn("second a", out_s2)
        self.assertNotIn("first a", out_s2)

        # --locate output uses ~k
        rc_loc, out_loc, _ = self.call(p, "--locate", "A~2", "--no-snapshot")
        self.assertEqual(rc_loc, 0)
        self.assertIn(" T/A~2 Read offset=4 limit=2", out_loc)

        # --grep enclosing path uses ~k
        rc_g, out_g, _ = self.call(p, "--grep", "(first|second) a", "--no-snapshot")
        self.assertEqual(rc_g, 0)
        glines = out_g.splitlines()[1:]
        self.assertEqual(glines, [
            "3: first a   [T/A~1]",
            "5: second a   [T/A~2]",
        ])

        # --find shows ~k
        rc_f, out_f, _ = self.call("--find", "A", self.dir)
        self.assertEqual(rc_f, 0)
        self.assertIn("dups.md:L2-3 T/A~1", out_f)
        self.assertIn("dups.md:L4-5 T/A~2", out_f)

        # --since section names use ~k
        rc_init, out_init, _ = self.call(p)
        self.assertEqual(rc_init, 0)
        h1 = out_init.splitlines()[0].rsplit("hash ", 1)[1]
        self.write("dups.md", text.replace("second a", "second a edited"))
        rc_since, out_since, _ = self.call(p, "--since", h1)
        self.assertEqual(rc_since, 0)
        self.assertIn("changed  T/A~2  Read offset=4 limit=2", out_since)
        self.assertIn("=== T/A~2 ===", out_since)

    def test_title_root_markdown_outline_paths_and_depth(self):
        text = (
            "---\n"
            "author: test\n"
            "---\n"
            "# DocTitle\n"
            "intro\n"
            "## Install\n"
            "steps\n"
            "### Windows\n"
            "win\n"
            "## Usage\n"
            "run\n"
        )
        p = self.write("title.md", text)

        # JSON paths and depths exclude DocTitle from children
        rc_j, out_j, err_j = self.call(p, "--json", "--no-snapshot")
        self.assertEqual(rc_j, 0, err_j)
        entries = json.loads(out_j)["entries"]
        self.assertEqual(
            [(e["start"], e["end"], e["depth"], e["name"], e["path"]) for e in entries],
            [
                (1, 3, 1, "front matter", "front matter"),
                (4, 11, 1, "DocTitle", "DocTitle"),
                (6, 9, 1, "Install", "Install"),
                (8, 9, 2, "Windows", "Install/Windows"),
                (10, 11, 1, "Usage", "Usage"),
            ],
        )

        # --depth 1 shows front matter, DocTitle (no [+k]), Install ([+1]), Usage
        rc_d1, out_d1, _ = self.call(p, "--depth", "1", "--no-snapshot")
        self.assertEqual(rc_d1, 0)
        self.assertEqual(out_d1.splitlines()[1:], [
            "L1-3 (3L)  front matter",
            "L4-11 (8L)  DocTitle",
            "L6-9 (4L)  Install [+1]",
            "L10-11 (2L)  Usage",
        ])

        # Title still selectable by its own name
        rc_t, out_t, _ = self.call(p, "--locate", "DocTitle", "--no-snapshot")
        self.assertEqual(rc_t, 0)
        self.assertIn(" DocTitle Read offset=4 limit=8", out_t)

        # Multiple level-0 headings: nothing changes
        p_multi = self.write("multi_h1.md", "# First\n## Sub\n# Second\n")
        entries_m = json.loads(self.call(p_multi, "--json", "--no-snapshot")[1])["entries"]
        self.assertEqual(
            [(e["depth"], e["path"]) for e in entries_m],
            [(1, "First"), (2, "First/Sub"), (1, "Second")],
        )

    def test_no_cache_alias_and_help(self):
        p = self.write("nc.md", "# Hello\nworld\n")
        rc, _, err = self.call(p, "--no-cache")
        self.assertEqual(rc, 0, err)
        self.assertFalse(os.path.exists(self.cache))

        rc_h, out_h, _ = self.call("--help")
        self.assertEqual(rc_h, 0)
        self.assertIn("(alias: --no-cache)", out_h)

    def test_grep_default_max_20(self):
        text = "# List\n" + "".join(f"match line {i}\n" for i in range(1, 26))
        p = self.write("g25.md", text)
        rc, out, err = self.call(p, "--grep", "match line", "--no-snapshot")
        self.assertEqual(rc, 0, err)
        body = out.splitlines()[1:]
        self.assertEqual(len(body), 21)  # 20 matches + "... 5 more"
        self.assertEqual(body[-1], "... 5 more")

        rc_h, out_h, _ = self.call("--help")
        self.assertEqual(rc_h, 0)
        self.assertIn("(default: 20)", out_h)

    def test_find_optional_dir_and_too_many_args(self):
        self.write("sub/mod.py", "def unique_sym():\n    return 42\n")
        orig_cwd = os.getcwd()
        try:
            os.chdir(self.dir)
            rc, out, err = self.call("--find", "unique_sym")
            self.assertEqual(rc, 0, err)
            self.assertEqual(out.splitlines(), ["sub/mod.py:L1-2 unique_sym"])
        finally:
            os.chdir(orig_cwd)

        # More than 2 values -> exit 2
        rc_many, _, err_many = self.call("--find", "a", "b", "c")
        self.assertEqual(rc_many, 2)
        self.assertTrue(err_many)

    def test_python_dot_selector_fallback(self):
        text = (
            "class Client:\n"
            "    def send(self):\n"
            "        return True\n\n"
            "    class Nested:\n"
            "        def run(self):\n"
            "            return False\n"
        )
        p = self.write("client.py", text)
        rc, out, err = self.call(p, "--section", "Client.send", "--no-snapshot")
        self.assertEqual(rc, 0, err)
        self.assertIn("Read offset=2 limit=2", out)
        self.assertIn("def send(self):", out)

        rc2, out2, err2 = self.call(p, "--locate", "Client.Nested.run", "--no-snapshot")
        self.assertEqual(rc2, 0, err2)
        self.assertIn(" Client/Nested/run Read offset=6 limit=2", out2)


class TestFix2GrepPerfAndOwnSince(FmapTestBase):
    def test_grep_200k_lines_20k_headings_under_10s(self):
        chunks = ["# BigDoc\n" + "".join(f"intro line {j}\n" for j in range(9))]
        for i in range(1, 20000):
            if i % 10 == 1:
                chunks.append(f"## Group {i}\n")
            else:
                chunks.append(f"### Section {i}\n")
            chunks.append(f"hit x in sec {i}\n")
            for j in range(8):
                chunks.append(f"filler line {j} of section {i}\n")
        text = "".join(chunks)
        self.assertEqual(text.count("\n"), 200000)
        p = self.write("huge.md", text)

        env = dict(os.environ, FMAP_CACHE_DIR=self.cache)
        t0 = time.monotonic()
        r = subprocess.run(
            [sys.executable, FMAP_SCRIPT, p, "--grep", "x", "--max", "3"],
            capture_output=True, text=True, encoding="utf-8",
            env=env, timeout=10, creationflags=NOFLAGS,
        )
        elapsed = time.monotonic() - t0
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertLess(elapsed, 10.0)

        body = r.stdout.splitlines()[1:]
        self.assertEqual(len(body), 4)  # 3 hits + "... K more"
        self.assertIn("   [Group 1]", body[0])
        self.assertIn("   [Group 1/Section 2]", body[1])
        self.assertIn("   [Group 1/Section 3]", body[2])
        self.assertEqual(body[3], "... 19996 more")

    def test_enclosing_index_matches_linear_scan(self):
        md = (
            "---\n"
            "k: v\n"
            "---\n"
            "# Title\n"
            "lead\n"
            "## Install\n"
            "steps\n"
            "### Windows\n"
            "win\n"
            "## Usage\n"
            "run\n"
        )
        lines = split_lines(md)
        _, entries, _ = build_outline("markdown", lines, md)
        idx = EnclosingIndex(entries)
        for ln in range(0, len(lines) + 3):
            self.assertIs(idx.find(ln), enclosing_entry(entries, ln))

        py = (
            "class A:\n"
            "    x = 1\n"
            "    def m(self):\n"
            "        return 1\n"
            "    y = 2\n"
            "    def n(self):\n"
            "        return 2\n"
        )
        py_lines = split_lines(py)
        _, py_entries, _ = build_outline("python", py_lines, py)
        py_idx = EnclosingIndex(py_entries)
        for ln in range(0, len(py_lines) + 3):
            self.assertIs(py_idx.find(ln), enclosing_entry(py_entries, ln))

        self.assertIsNone(EnclosingIndex([]).find(1))

    def test_since_markdown_nested_leaf_edit_only_prints_leaf(self):
        base = (
            "# DocTitle\n"
            "doc intro\n"
            "## Install\n"
            "install overview\n"
            "### Windows\n"
            "win v1\n"
            "### macOS\n"
            "mac v1\n"
            "## Usage\n"
            "usage v1\n"
        )
        p = self.write("guide.md", base)
        rc1, out1, err1 = self.call(p)
        self.assertEqual(rc1, 0, err1)
        h1 = out1.splitlines()[0].rsplit("hash ", 1)[1]

        # Snapshot format stores v=2 and 8-hex sha1 'own' per section
        snap_path = fmap.snapshot_file_path(p, h1)
        with open(snap_path, encoding="utf-8") as f:
            snap_data = json.load(f)
        self.assertEqual(snap_data["v"], fmap.SNAPSHOT_VERSION)
        for sec in snap_data["sections"].values():
            self.assertRegex(sec["own"], r"^[0-9a-f]{8}$")

        # Edit one line in nested ### Windows (and add a line to shift downstream line numbers)
        edited = base.replace("win v1\n", "win v2\nextra win line\n")
        self.write("guide.md", edited)
        rc2, out2, err2 = self.call(p, "--since", h1)
        self.assertEqual(rc2, 0, err2)
        body = out2.splitlines()[1:]
        self.assertEqual(body[0], "1 changed, 0 new, 0 removed")
        self.assertEqual(body[1], "changed  Install/Windows  Read offset=5 limit=3")
        self.assertEqual(body[2:], [
            "=== Install/Windows ===",
            "Read offset=5 limit=3",
            "### Windows",
            "win v2",
            "extra win line",
        ])
        self.assertNotIn("DocTitle", out2)
        self.assertNotIn("=== Install ===", out2)
        self.assertNotIn("macOS", out2)
        self.assertNotIn("Usage", out2)

        # Also verify multi-# markdown (without single title root)
        multi = "# Part1\np1\n## Sec\nsec intro\n### Leaf\nleaf v1\n# Part2\np2\n"
        pm = self.write("multi_h1.md", multi)
        h_m1 = self.call(pm)[1].splitlines()[0].rsplit("hash ", 1)[1]
        self.write("multi_h1.md", multi.replace("leaf v1", "leaf v2"))
        rc_m, out_m, err_m = self.call(pm, "--since", h_m1)
        self.assertEqual(rc_m, 0, err_m)
        mbody = out_m.splitlines()[1:]
        self.assertEqual(mbody[0], "1 changed, 0 new, 0 removed")
        self.assertEqual(mbody[1], "changed  Part1/Sec/Leaf  Read offset=5 limit=2")
        self.assertNotIn("=== Part1 ===", out_m)
        self.assertNotIn("=== Part1/Sec ===", out_m)

    def test_since_markdown_parent_own_text_edit_excludes_children(self):
        base = (
            "# DocTitle\n"
            "doc intro\n"
            "## Install\n"
            "install overview v1\n"
            "### Windows\n"
            "win steps\n"
            "### macOS\n"
            "mac steps\n"
        )
        p = self.write("parent.md", base)
        h1 = self.call(p)[1].splitlines()[0].rsplit("hash ", 1)[1]

        self.write("parent.md", base.replace("install overview v1", "install overview v2"))
        rc, out, err = self.call(p, "--since", h1)
        self.assertEqual(rc, 0, err)
        body = out.splitlines()[1:]
        self.assertEqual(body, [
            "1 changed, 0 new, 0 removed",
            "changed  Install  Read offset=3 limit=2",
            "=== Install ===",
            "Read offset=3 limit=2",
            "## Install",
            "install overview v2",
        ])
        self.assertNotIn("Windows", out)
        self.assertNotIn("win steps", out)
        self.assertNotIn("macOS", out)
        self.assertNotIn("DocTitle", out)

    def test_since_python_method_edit_and_class_own_edit(self):
        base = (
            '"""mod doc"""\n\n'
            "class Service:\n"
            "    rate = 1\n\n"
            "    def start(self):\n"
            "        return 'v1'\n\n"
            "    def stop(self):\n"
            "        return 'stopped'\n"
        )
        p = self.write("svc.py", base)
        h1 = self.call(p)[1].splitlines()[0].rsplit("hash ", 1)[1]

        # Edit method -> only the method reported
        self.write("svc.py", base.replace("return 'v1'", "return 'v2'"))
        rc, out, err = self.call(p, "--since", h1)
        self.assertEqual(rc, 0, err)
        body = out.splitlines()[1:]
        self.assertEqual(body, [
            "1 changed, 0 new, 0 removed",
            "changed  Service/start  Read offset=6 limit=2",
            "=== Service/start ===",
            "Read offset=6 limit=2",
            "    def start(self):",
            "        return 'v2'",
        ])
        self.assertNotIn("=== Service ===", out)
        self.assertNotIn("def stop", out)

        # Edit class attribute directly under class -> only class own lines reported
        h2 = out.splitlines()[0].rsplit("hash ", 1)[1]
        self.write("svc.py", base.replace("return 'v1'", "return 'v2'").replace("rate = 1", "rate = 2"))
        rc2, out2, err2 = self.call(p, "--since", h2)
        self.assertEqual(rc2, 0, err2)
        self.assertIn("1 changed, 0 new, 0 removed", out2)
        self.assertIn("=== Service ===", out2)
        self.assertIn("    rate = 2", out2)
        self.assertNotIn("def start", out2)
        self.assertNotIn("def stop", out2)

    def test_since_unchanged_multiple_removed_and_legacy_snapshot_fallback(self):
        base = "# Alpha\na1\n# Beta\nb1\n# Gamma\ng1\n"
        p = self.write("rem.md", base)
        h1 = self.call(p)[1].splitlines()[0].rsplit("hash ", 1)[1]

        # Unchanged file
        rc_u, out_u, err_u = self.call(p, "--since", h1)
        self.assertEqual(rc_u, 0, err_u)
        self.assertIn("unchanged", out_u)

        # Remove two sections, edit one, add one
        self.write("rem.md", "# Alpha\na2\n# Delta\nd1\n")
        rc_r, out_r, err_r = self.call(p, "--since", h1)
        self.assertEqual(rc_r, 0, err_r)
        rbody = out_r.splitlines()[1:]
        self.assertEqual(rbody[0], "1 changed, 1 new, 2 removed")
        self.assertIn("removed: Beta, Gamma", rbody)

        # Legacy snapshot without "v" / "own" falls back to outline
        legacy_hash = "deadbeef1234"
        legacy_path = fmap.snapshot_file_path(p, legacy_hash)
        os.makedirs(os.path.dirname(legacy_path), exist_ok=True)
        with open(legacy_path, "w", encoding="utf-8") as f:
            json.dump({"path": fmap.display_path(p), "hash": legacy_hash, "sections": {"Alpha": "000011112222"}}, f)
        rc_leg, out_leg, err_leg = self.call(p, "--since", legacy_hash)
        self.assertEqual(rc_leg, 0, err_leg)
        self.assertIn(f"no snapshot for {legacy_hash}; showing outline", out_leg)
        self.assertIn("L1-2 (2L)  Alpha", out_leg)


if __name__ == "__main__":
    unittest.main()
