"""Tests for bin/fmap.py (structural outline with line ranges).

Run: cd ~/.claude/hooks/tests && python3 -m unittest test_fmap
fmap runs as a real subprocess; files and the cache live in temp dirs.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

FMAP = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "bin", "fmap.py")
NOFLAGS = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


class FmapCase(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.dir = self._td.name
        self.cache = os.path.join(self.dir, "cache")

    def write(self, name, text, binary=False):
        p = os.path.join(self.dir, name)
        with open(p, "wb") as f:
            f.write(text if binary else text.encode("utf-8"))
        return p

    def run_fmap(self, *args):
        env = dict(os.environ, FMAP_CACHE_DIR=self.cache)
        return subprocess.run([sys.executable, FMAP, *args], capture_output=True, text=True, encoding="utf-8",
                              env=env, creationflags=NOFLAGS)

    def entries(self, name, text):
        r = self.run_fmap(self.write(name, text), "--json", "--no-cache")
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)["entries"]

    def spans(self, name, text):
        return [(e["start"], e["end"], e["label"]) for e in self.entries(name, text)]


class TestBomAndHome(FmapCase):
    def test_bom_markdown_heading_on_line_1(self):
        self.assertEqual(self.spans("b.md", "﻿# Title\ntext\n## Sub\n"), [(1, 3, "Title"), (3, 3, "Sub")])

    def test_bom_ps1_first_function(self):
        sp = self.spans("b.ps1", "﻿function Foo {\n}\nfunction Bar {\n}\n")
        self.assertEqual([s[2] for s in sp], ["function Foo", "function Bar"])
        self.assertEqual(sp[0][0], 1)

    def test_tilde_path_expands(self):
        self.write("t.md", "# Home\n")
        env = dict(os.environ, FMAP_CACHE_DIR=self.cache, HOME=self.dir, USERPROFILE=self.dir)
        r = subprocess.run([sys.executable, FMAP, "~/t.md", "--json", "--no-cache"], capture_output=True,
                           text=True, encoding="utf-8", env=env, creationflags=NOFLAGS)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["entries"][0]["label"], "Home")


class TestKinds(FmapCase):
    def test_markdown(self):
        text = "---\ntitle: x\n---\n# A\ntext\n```\n# not a heading\n```\n## B\n### C\n## D\n# E\nend\n"
        self.assertEqual(self.spans("a.md", text), [
            (1, 3, "front matter"), (4, 11, "A"), (9, 10, "B"), (10, 10, "C"), (11, 11, "D"), (12, 13, "E")])
        self.assertEqual([e["level"] for e in self.entries("a.md", text)], [0, 0, 1, 2, 1, 0])

    def test_markdown_indent_below_shallowest(self):
        r = self.run_fmap(self.write("b.md", "## A\n### B\n"), "--no-cache")
        self.assertIn("L1-2  A", r.stdout)
        self.assertIn("L2-2    B", r.stdout)

    def test_python_ast(self):
        text = ('"""doc"""\nimport os\n\n@dec\n@dec2\ndef f(a, b):\n    return 1\n\nclass Foo:\n    x = 1\n\n'
                '    @property\n    def m(self):\n        pass\n\n    async def n(self):\n        pass\n\n'
                'async def g():\n    pass\n')
        self.assertEqual(self.spans("a.py", text), [
            (1, 1, "module docstring"), (4, 7, "def f(a, b)"), (9, 17, "class Foo"),
            (12, 14, "def m(self)"), (16, 17, "async def n(self)"), (19, 20, "async def g()")])

    def test_python_syntax_error_fallback(self):
        text = ("def f(:\n    pass\n\n@dec\nclass Foo:\n    def m(self):\n        pass\n    def k(self):\n"
                "        pass\n\ndef g(\n")
        s = self.spans("bad.py", text)
        self.assertEqual([x[2] for x in s], ["def f(", "class Foo", "def m(self)", "def k(self)", "def g("])
        self.assertEqual(s[1][0], 4)  # decorator starts the range
        self.assertEqual(s[2][:2], (6, 7))

    def test_js(self):
        text = ("import x from 'y';\nfunction a() {\n}\nexport default class B {\n}\nconst c = async (x) => {\n};\n"
                "let d = 5;\n  function inner() {}\nexport async function e() {}\n")
        s = self.spans("a.ts", text)
        self.assertEqual([x[:2] for x in s], [(2, 3), (4, 5), (6, 9), (10, 10)])
        self.assertTrue(s[0][2].startswith("function a"))

    def test_ps1(self):
        text = "param(\n  $x\n)\nFunction Get-A {\n}\nfilter B {\n}\n  function nested {}\n"
        s = self.spans("a.ps1", text)
        self.assertEqual([x[:2] for x in s], [(1, 3), (4, 5), (6, 8)])
        self.assertEqual(s[0][2], "param block")
        self.assertTrue(s[1][2].startswith("function Get-A"))
        self.assertTrue(s[2][2].startswith("filter B"))

    def test_json_nested_key_not_matched(self):
        text = '{\n  "a": {\n    "b": 1,\n    "a": "x: \\"b\\": y"\n  },\n  "b": [\n    1\n  ]\n}\n'
        self.assertEqual(self.spans("a.json", text), [(2, 5, "a"), (6, 9, "b")])

    def test_json_list_root(self):
        self.assertEqual(self.spans("l.json", "[\n1,\n2\n]\n"), [(1, 4, "[2 items]")])

    def test_json_invalid_falls_back_to_blocks(self):
        self.assertEqual(self.spans("bad.json", "{ nope\n"), [(1, 1, "(lines 1-1) { nope")])

    def test_yaml(self):
        text = "# c\nname: x\nlist:\n  - a\n  - b: 1\n\"quoted\": 2\nlast: 3\n"
        self.assertEqual(self.spans("a.yaml", text),
                         [(2, 2, "name"), (3, 5, "list"), (6, 6, '"quoted"'), (7, 7, "last")])

    def test_fallback_blocks(self):
        text = "".join("line %d\n" % i for i in range(1, 251))
        self.assertEqual(self.spans("a.txt", text), [
            (1, 100, "(lines 1-100) line 1"), (101, 200, "(lines 101-200) line 101"),
            (201, 250, "(lines 201-250) line 201")])


class TestCli(FmapCase):
    def test_header_and_line_format(self):
        p = self.write("a.md", "# T\nx\n")
        r = self.run_fmap(p, "--no-cache")
        self.assertEqual(r.returncode, 0)
        out = r.stdout.splitlines()
        self.assertEqual(out[0], "%s | 2 lines | 6 chars | markdown" % p)
        self.assertEqual(out[1], "L1-2  T")

    def test_json_shape(self):
        p = self.write("a.md", "# T\nx\n")
        d = json.loads(self.run_fmap(p, "--json", "--no-cache").stdout)
        self.assertEqual(d, {"path": p, "lines": 2, "chars": 6, "kind": "markdown",
                             "entries": [{"start": 1, "end": 2, "level": 0, "label": "T"}]})

    def test_cache_hit(self):
        p = self.write("a.md", "# T\nx\n")
        self.assertEqual(self.run_fmap(p).returncode, 0)
        files = [os.path.join(r, f) for r, _, fs in os.walk(self.cache) for f in fs]
        self.assertEqual(len(files), 1)
        self.assertRegex(os.path.relpath(files[0], self.cache).replace("\\", "/"), r"^[0-9a-f]{2}/[0-9a-f]{64}\.json$")
        with open(files[0], encoding="utf-8") as f:
            d = json.load(f)
        d["entries"][0]["label"] = "FROM-CACHE"
        with open(files[0], "w", encoding="utf-8") as f:
            json.dump(d, f)
        self.assertIn("FROM-CACHE", self.run_fmap(p).stdout)
        self.assertNotIn("FROM-CACHE", self.run_fmap(p, "--no-cache").stdout)

    def test_no_cache_writes_nothing(self):
        self.run_fmap(self.write("a.md", "# T\n"), "--no-cache")
        self.assertFalse(os.path.exists(self.cache))

    def test_binary_exit_2(self):
        r = self.run_fmap(self.write("a.bin", b"abc\0def", binary=True))
        self.assertEqual(r.returncode, 2)
        self.assertIn("binary file, not outlined", r.stderr)

    def test_missing_and_directory_exit_2(self):
        self.assertEqual(self.run_fmap(os.path.join(self.dir, "nope.md")).returncode, 2)
        self.assertEqual(self.run_fmap(self.dir).returncode, 2)

    def test_truncation_over_200(self):
        p = self.write("big.md", "".join("# H%d\n" % i for i in range(250)))
        out = self.run_fmap(p, "--no-cache").stdout.splitlines()
        self.assertEqual(len(out), 1 + 150 + 1)
        self.assertEqual(out[-1], "... 100 more entries (use --json for all)")
        self.assertEqual(len(json.loads(self.run_fmap(p, "--json", "--no-cache").stdout)["entries"]), 250)

    def test_exactly_200_not_truncated(self):
        p = self.write("e.md", "".join("# H%d\n" % i for i in range(200)))
        self.assertEqual(len(self.run_fmap(p, "--no-cache").stdout.splitlines()), 201)

    def test_help_has_example(self):
        r = self.run_fmap("--help")
        self.assertEqual(r.returncode, 0)
        self.assertIn("Example", r.stdout)
        self.assertIn("offset/limit", r.stdout)


if __name__ == "__main__":
    unittest.main()
