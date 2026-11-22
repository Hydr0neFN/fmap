#!/usr/bin/env python3
"""fmap: structural outline of a text file with 1-based inclusive line ranges.

Deterministic, CPU-only, no network, no LLM. Results are cached by file hash.
Cache root: env FMAP_CACHE_DIR, else ~/.cache/fmap/<first 2 hex>/<sha256>.json.
"""
import argparse, ast, hashlib, json, os, re, sys

VERSION = "2"  # 2: BOM stripped before outlining
KINDS = {".md": "markdown", ".markdown": "markdown", ".py": "python", ".js": "javascript", ".jsx": "javascript",
         ".ts": "javascript", ".tsx": "javascript", ".mjs": "javascript", ".cjs": "javascript",
         ".ps1": "powershell", ".psm1": "powershell", ".json": "json", ".yaml": "yaml", ".yml": "yaml"}
MAX_SHOW, SHOW_FIRST = 200, 150


def clip(s, n=80):
    s = s.strip()
    return s if len(s) <= n else s[: n - 3] + "..."


def ent(start, level, label, end=None):
    return {"start": start, "end": end, "level": level, "label": label}


def finalize(entries, n):
    entries = sorted(entries, key=lambda e: e["start"])
    for i, e in enumerate(entries):
        if e["end"] is None:
            e["end"] = n
            for o in entries[i + 1:]:
                if o["level"] <= e["level"]:
                    e["end"] = o["start"] - 1
                    break
        e["end"] = max(e["end"], e["start"])
    return entries


def blocks(lines):
    out = []
    for s in range(0, len(lines), 100):
        chunk = lines[s:s + 100]
        first = next((l.strip() for l in chunk if l.strip()), "")
        out.append(ent(s + 1, 0, "(lines %d-%d) %s" % (s + 1, s + len(chunk), clip(first, 60)), s + len(chunk)))
    return out


def outline_markdown(lines):
    out, fence, i = [], None, 0
    if lines and lines[0].rstrip() == "---":
        for j in range(1, len(lines)):
            if lines[j].rstrip() in ("---", "..."):
                out.append(ent(1, 0, "front matter", j + 1))
                i = j + 1
                break
    heads = []
    for k in range(i, len(lines)):
        line = lines[k]
        f = re.match(r" {0,3}(`{3,}|~{3,})", line)
        if fence:
            if f and f.group(1)[0] == fence[0] and len(f.group(1)) >= len(fence) and not line.strip().strip(fence[0]):
                fence = None
            continue
        if f:
            fence = f.group(1)
            continue
        m = re.match(r" {0,3}(#{1,6})(?:[ \t]+(.*?))?[ \t]*$", line)
        if m:
            heads.append((k + 1, len(m.group(1)), re.sub(r"\s+#+$", "", m.group(2) or "").strip() or "(empty)"))
    if heads:
        low = min(h[1] for h in heads)
        out += [ent(s, lv - low, clip(t, 100)) for s, lv, t in heads]
    return out


def outline_python(lines, text):
    out = []
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        tree = None
    if tree is not None:
        b = tree.body
        if b and isinstance(b[0], ast.Expr) and isinstance(getattr(b[0], "value", None), ast.Constant) \
                and isinstance(b[0].value.value, str):
            out.append(ent(b[0].lineno, 0, "module docstring", b[0].end_lineno))

        def add(node, level):
            start = min([d.lineno for d in node.decorator_list] + [node.lineno])
            sig = lines[node.lineno - 1].strip()
            out.append(ent(start, level, clip(sig[:-1] if sig.endswith(":") else sig), node.end_lineno))

        for node in b:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                add(node, 0)
                if isinstance(node, ast.ClassDef):
                    for m in node.body:
                        if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef)):
                            add(m, 1)
        return out
    pend, in_class, mind = None, False, None
    for k, line in enumerate(lines):
        if re.match(r"\s*@\w", line):
            pend = k + 1 if pend is None else pend
            continue
        m = re.match(r"(\s*)(async\s+def|def|class)\s+\w", line)
        if not m:
            continue
        ind, is_cls = len(m.group(1).expandtabs(4)), m.group(2) == "class"
        if ind == 0:
            level, in_class, mind = 0, is_cls, None
        elif in_class and not is_cls:
            mind = ind if mind is None else mind
            if ind != mind:
                continue
            level = 1
        else:
            continue
        sig = line.strip()
        out.append(ent(pend or k + 1, level, clip(sig[:-1] if sig.endswith(":") else sig)))
        pend = None
    return out


JS_RES = [re.compile(r"(?:export\s+(?:default\s+)?)?(?:async\s+)?(?:function\*?|class)\b"),
          re.compile(r"(?:export\s+)?(?:const|let|var)\s+\w+\s*=\s*(?:async\s+)?(?:function|\(|.*=>)")]


def outline_js(lines):
    return [ent(k + 1, 0, clip(l.rstrip("{ \t"))) for k, l in enumerate(lines) if any(r.match(l) for r in JS_RES)]


def outline_ps(lines):
    out, seen_fn = [], False
    for k, l in enumerate(lines):
        m = re.match(r"(function|filter)\s+(\S+)", l, re.I)
        if m:
            seen_fn = True
            out.append(ent(k + 1, 0, clip("%s %s" % (m.group(1).lower(), m.group(2).rstrip("{")))))
        elif not seen_fn and re.match(r"param\s*\(", l, re.I) and not any(e["label"] == "param block" for e in out):
            out.append(ent(k + 1, 0, "param block"))
    return out


def json_keys(text):
    """(line, key) of each key of the root object, honouring strings and nesting."""
    keys, depth, line, i, n = [], 0, 1, 0, len(text)
    while i < n:
        c = text[i]
        if c == "\n":
            line += 1
        elif c in "{[":
            depth += 1
        elif c in "}]":
            depth -= 1
        elif c == '"':
            j, start = i + 1, line
            while j < n and text[j] != '"':
                if text[j] == "\\":
                    j += 1
                elif text[j] == "\n":
                    line += 1
                j += 1
            k = j + 1
            while k < n and text[k] in " \t\r\n":
                k += 1
            if depth == 1 and k < n and text[k] == ":":
                keys.append((start, text[i + 1:j]))
            i = j
        i += 1
    return keys


def outline_json(lines, text):
    data = json.loads(text.lstrip("﻿"))
    if isinstance(data, list):
        return [ent(1, 0, "[%d items]" % len(data), len(lines))]
    if isinstance(data, dict):
        return [ent(s, 0, clip(k)) for s, k in json_keys(text.lstrip("﻿"))]
    return None


def outline_yaml(lines):
    out = []
    for k, l in enumerate(lines):
        m = re.match(r"""([A-Za-z0-9_"'-][^:#]*):""", l)
        if m:
            out.append(ent(k + 1, 0, clip(m.group(1))))
    return out


def build(kind, lines, text):
    out = None
    if kind == "markdown":
        out = outline_markdown(lines)
    elif kind == "python":
        out = outline_python(lines, text)
    elif kind == "javascript":
        out = outline_js(lines)
    elif kind == "powershell":
        out = outline_ps(lines)
    elif kind == "yaml":
        out = outline_yaml(lines)
    elif kind == "json":
        try:
            out = outline_json(lines, text)
        except ValueError:
            out = None
        if out is None:
            kind = "text"
    else:
        kind = "text"
    if not out:
        out = blocks(lines)
    return kind, finalize(out, len(lines))


def render(path, res, as_json):
    if as_json:
        return json.dumps(dict(path=path, **res), ensure_ascii=False)
    rows = ["%s | %d lines | %d chars | %s" % (path, res["lines"], res["chars"], res["kind"])]
    es = res["entries"]
    rows += ["L%d-%d  %s%s" % (e["start"], e["end"], "  " * e["level"], e["label"]) for e in es[:SHOW_FIRST if len(es) > MAX_SHOW else None]]
    if len(es) > MAX_SHOW:
        rows.append("... %d more entries (use --json for all)" % (len(es) - SHOW_FIRST))
    return "\n".join(rows)


def cache_file(data, kind):
    root = os.environ.get("FMAP_CACHE_DIR") or os.path.join(os.path.expanduser("~"), ".cache", "fmap")
    h = hashlib.sha256(data + b"\0" + VERSION.encode() + b"\0" + kind.encode()).hexdigest()
    return os.path.join(root, h[:2], h + ".json")


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="fmap.py", formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Print a structural outline of a text file with 1-based inclusive line ranges.",
        epilog="Example:\n  python3 ~/.claude/bin/fmap.py ~/.claude/REFERENCE.md\n"
               "  REFERENCE.md | 900 lines | 61000 chars | markdown\n"
               "  L1-12  # Title\n  L13-40    ## Section\n"
               "then Read the file with offset/limit for the range you need")
    ap.add_argument("path")
    ap.add_argument("--json", action="store_true", help="machine-readable output, all entries")
    ap.add_argument("--no-cache", action="store_true", help="skip cache read and write")
    a = ap.parse_args(argv)
    a.path = os.path.expanduser(a.path)
    if not os.path.exists(a.path):
        print("fmap: file not found: %s" % a.path, file=sys.stderr)
        return 2
    if os.path.isdir(a.path):
        print("fmap: is a directory: %s" % a.path, file=sys.stderr)
        return 2
    try:
        with open(a.path, "rb") as f:
            data = f.read()
    except OSError as e:
        print("fmap: cannot read %s: %s" % (a.path, e), file=sys.stderr)
        return 2
    if b"\0" in data[:8192]:
        print("binary file, not outlined", file=sys.stderr)
        return 2
    kind = KINDS.get(os.path.splitext(a.path)[1].lower(), "text")
    cf, res = cache_file(data, kind), None
    if not a.no_cache:
        try:
            with open(cf, encoding="utf-8") as f:
                res = json.load(f)
            if not isinstance(res["entries"], list) or "lines" not in res:
                res = None
        except (OSError, ValueError, KeyError, TypeError):
            res = None
    if res is None:
        text = data.decode("utf-8", errors="replace").lstrip(chr(0xFEFF))
        lines = text.split("\n")
        if lines and lines[-1] == "":
            lines.pop()
        lines = [l.rstrip("\r") for l in lines]
        k2, entries = build(kind, lines, text)
        res = {"lines": len(lines), "chars": len(text), "kind": k2, "entries": entries}
        if not a.no_cache:
            try:
                os.makedirs(os.path.dirname(cf), exist_ok=True)
                tmp = "%s.%d.tmp" % (cf, os.getpid())
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(res, f)
                os.replace(tmp, cf)
            except OSError:
                pass
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    print(render(a.path, res, a.json))
    return 0


if __name__ == "__main__":
    sys.exit(main())
