"""Core outline parser and CLI tests for fmap (preserved and updated from v0).

Run from repo root: python3 -m unittest discover -s tests
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import fmap

FMAP_SCRIPT = os.path.join(REPO_ROOT, "fmap.py")
NOFLAGS = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


class FmapTestBase(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.dir = self._td.name
        self.cache = os.path.join(self.dir, "cache")
        self._orig_cache = os.environ.get("FMAP_CACHE_DIR")
        os.environ["FMAP_CACHE_DIR"] = self.cache
        self.addCleanup(self._restore_cache_env)

    def _restore_cache_env(self):
        if self._orig_cache is None:
            os.environ.pop("FMAP_CACHE_DIR", None)
        else:
            os.environ["FMAP_CACHE_DIR"] = self._orig_cache

    def write(self, relpath: str, content: str | bytes, binary: bool = False) -> str:
        full = os.path.join(self.dir, relpath)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "wb") as f:
            if binary:
                assert isinstance(content, bytes)
                f.write(content)
            else:
                assert isinstance(content, str)
                f.write(content.encode("utf-8"))
        return full

    def call(self, *args: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = fmap.main(list(args))
        return rc, out.getvalue(), err.getvalue()

    def json_entries(self, name: str, text: str) -> list[dict]:
        p = self.write(name, text)
        rc, out, err = self.call(p, "--json", "--no-snapshot")
        self.assertEqual(rc, 0, err)
        return json.loads(out)["entries"]


class TestOutlineKinds(FmapTestBase):
    def test_markdown_front_matter_fences_and_headings(self):
        text = (
            "---\n"
            "title: demo\n"
            "---\n"
            "# A\n"
            "text\n"
            "```\n"
            "# not a heading\n"
            "```\n"
            "    ~~~python\n"
            "## also not a heading\n"
            "    ~~~\n"
            "Setext ignored\n"
            "==============\n"
            "## B ##\n"
            "### C\n"
            "## D\n"
            "# E\n"
            "end\n"
        )
        entries = self.json_entries("a.md", text)
        self.assertEqual(
            [(e["start"], e["end"], e["depth"], e["name"], e["path"]) for e in entries],
            [
                (1, 3, 1, "front matter", "front matter"),
                (4, 16, 1, "A", "A"),
                (14, 15, 2, "B", "A/B"),
                (15, 15, 3, "C", "A/B/C"),
                (16, 16, 2, "D", "A/D"),
                (17, 18, 1, "E", "E"),
            ],
        )

    def test_markdown_outline_indent_and_span(self):
        p = self.write("b.md", "## A\n### B\n")
        rc, out, err = self.call(p, "--no-snapshot")
        self.assertEqual(rc, 0, err)
        lines = out.splitlines()
        self.assertIn("L1-2 (2L)  A", lines[1])
        self.assertIn("L2-2 (1L)    B", lines[2])

    def test_python_ast(self):
        text = (
            '"""doc"""\n'
            "import os\n\n"
            "@dec\n"
            "@dec2\n"
            "def f(a, b):\n"
            "    return 1\n\n"
            "class Foo:\n"
            "    x = 1\n\n"
            "    @property\n"
            "    def m(self):\n"
            "        pass\n\n"
            "    async def n(self):\n"
            "        pass\n\n"
            "async def g():\n"
            "    pass\n"
        )
        entries = self.json_entries("a.py", text)
        self.assertEqual(
            [(e["start"], e["end"], e["depth"], e["name"], e["path"]) for e in entries],
            [
                (1, 1, 1, "module docstring", "module docstring"),
                (4, 7, 1, "def f(a, b)", "f"),
                (9, 17, 1, "class Foo", "Foo"),
                (12, 14, 2, "def m(self)", "Foo/m"),
                (16, 17, 2, "async def n(self)", "Foo/n"),
                (19, 20, 1, "async def g()", "g"),
            ],
        )

    def test_python_syntax_error_fallback_top_level_only(self):
        text = (
            "def f(:\n"
            "    pass\n\n"
            "@dec\n"
            "class Foo:\n"
            "    def m(self):\n"
            "        pass\n\n"
            "def g(\n"
        )
        entries = self.json_entries("bad.py", text)
        self.assertEqual([(e["start"], e["name"], e["path"]) for e in entries], [
            (1, "def f(", "f"),
            (4, "class Foo", "Foo"),
            (9, "def g(", "g"),
        ])

    def test_javascript_and_typescript(self):
        text = (
            "import x from 'y';\n"
            "function a() {\n"
            "}\n"
            "export default class B {\n"
            "}\n"
            "const c = async (x) => {\n"
            "};\n"
            "let d = 5;\n"
            "  function inner() {}\n"
            "export async function e() {}\n"
        )
        entries = self.json_entries("a.ts", text)
        self.assertEqual([(e["start"], e["end"], e["path"]) for e in entries], [
            (2, 3, "a"),
            (4, 5, "B"),
            (6, 9, "c"),
            (10, 10, "e"),
        ])

    def test_powershell(self):
        text = (
            "param(\n"
            "  $x\n"
            ")\n"
            "Function Get-A {\n"
            "}\n"
            "filter B {\n"
            "}\n"
            "  function nested {}\n"
        )
        entries = self.json_entries("a.ps1", text)
        self.assertEqual([(e["start"], e["end"], e["name"], e["path"]) for e in entries], [
            (1, 3, "param block", "param block"),
            (4, 5, "function Get-A", "Get-A"),
            (6, 8, "filter B", "B"),
        ])

    def test_json_object_list_and_invalid(self):
        obj_text = '{\n  "a": {\n    "b": 1,\n    "a": "x: \\"b\\": y"\n  },\n  "b": [\n    1\n  ]\n}\n'
        self.assertEqual(
            [(e["start"], e["end"], e["name"]) for e in self.json_entries("a.json", obj_text)],
            [(2, 5, "a"), (6, 9, "b")],
        )
        self.assertEqual(
            [(e["start"], e["end"], e["name"]) for e in self.json_entries("l.json", "[\n1,\n2\n]\n")],
            [(1, 4, "[2 items]")],
        )
        self.assertEqual(
            [(e["start"], e["end"], e["name"]) for e in self.json_entries("bad.json", "{ nope\n")],
            [(1, 1, "(lines 1-1) { nope")],
        )

    def test_yaml(self):
        text = '# c\nname: x\nlist:\n  - a\n  - b: 1\n"quoted": 2\nlast: 3\n'
        self.assertEqual(
            [(e["start"], e["end"], e["name"]) for e in self.json_entries("a.yaml", text)],
            [(2, 2, "name"), (3, 5, "list"), (6, 6, '"quoted"'), (7, 7, "last")],
        )

    def test_fallback_blocks(self):
        text = "".join(f"line {i}\n" for i in range(1, 251))
        entries = self.json_entries("a.txt", text)
        self.assertEqual([(e["start"], e["end"], e["name"]) for e in entries], [
            (1, 100, "(lines 1-100) line 1"),
            (101, 200, "(lines 101-200) line 101"),
            (201, 250, "(lines 201-250) line 201"),
        ])


class TestSubprocessCli(FmapTestBase):
    def test_cli_subprocess_outline_and_tilde(self):
        p = self.write("demo.md", "# Title\nbody line\n## Sub\nmore\n")
        env = dict(os.environ, FMAP_CACHE_DIR=self.cache, HOME=self.dir, USERPROFILE=self.dir)
        r = subprocess.run(
            [sys.executable, FMAP_SCRIPT, p],
            capture_output=True, text=True, encoding="utf-8", env=env, creationflags=NOFLAGS,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = r.stdout.splitlines()
        self.assertIn("| 4 lines |", lines[0])
        self.assertIn("| markdown | hash ", lines[0])
        self.assertEqual(lines[1], "L1-4 (4L)  Title")
        self.assertEqual(lines[2], "L3-4 (2L)    Sub")

        r_tilde = subprocess.run(
            [sys.executable, FMAP_SCRIPT, "~/demo.md", "--json", "--no-snapshot"],
            capture_output=True, text=True, encoding="utf-8", env=env, creationflags=NOFLAGS,
        )
        self.assertEqual(r_tilde.returncode, 0, r_tilde.stderr)
        data = json.loads(r_tilde.stdout)
        self.assertEqual(data["entries"][0]["name"], "Title")
        self.assertNotIn("\\", data["path"])


if __name__ == "__main__":
    unittest.main()
