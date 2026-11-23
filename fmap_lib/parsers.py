"""File decoding, line splitting, outline parsers, and section matching for fmap."""
from __future__ import annotations

import ast
import bisect
import heapq
import json
import re

KINDS: dict[str, str] = {
    ".md": "markdown",
    ".markdown": "markdown",
    ".py": "python",
    ".js": "javascript",
    ".jsx": "javascript",
    ".ts": "javascript",
    ".tsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".ps1": "powershell",
    ".psm1": "powershell",
    ".json": "json",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".csv": "csv",
    ".tsv": "csv",
}

LONG_LINE_LIMIT = 2000

JS_RES = [
    re.compile(r"(?:export\s+(?:default\s+)?)?(?:async\s+)?(?:function\*?|class)\b"),
    re.compile(r"(?:export\s+)?(?:const|let|var)\s+\w+\s*=\s*(?:async\s+)?(?:function|\(|.*=>)"),
]
JS_NAME_RES = [
    re.compile(r"(?:export\s+(?:default\s+)?)?(?:async\s+)?(?:function\*?|class)\s+(\w+)"),
    re.compile(r"(?:export\s+)?(?:const|let|var)\s+(\w+)\s*="),
]


def clip(s: str, n: int = 80) -> str:
    s = s.strip()
    if len(s) <= n:
        return s
    return s[: max(1, n - 3)] + "..."


def cut_long_line(line: str, limit: int = LONG_LINE_LIMIT) -> str:
    if len(line) > limit:
        return f"{line[:limit]} ...[cut, {len(line)} chars]"
    return line


def cut_preview(line: str, limit: int = 200) -> str:
    if len(line) <= limit:
        return line
    return line[: limit - 3] + "..."


def is_binary_bytes(data: bytes) -> bool:
    """True when data has a NUL in the first 8 KB and no UTF-16 BOM."""
    if data.startswith(b"\xff\xfe") or data.startswith(b"\xfe\xff"):
        return False
    return b"\0" in data[:8192]


def decode_bytes(data: bytes) -> str:
    """Decode text bytes: UTF-16 BOM -> utf-16, UTF-8 (strip BOM), else cp1252."""
    if data.startswith(b"\xff\xfe") or data.startswith(b"\xfe\xff"):
        text = data.decode("utf-16", errors="replace")
    else:
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            text = data.decode("cp1252", errors="replace")
    if text.startswith("\ufeff"):
        text = text[1:]
    return text


def split_lines(text: str) -> list[str]:
    """Split on \\n only; \\r\\n counts as one break, lone \\r is not a break."""
    if not text:
        return []
    parts = text.split("\n")
    if parts[-1] == "":
        parts.pop()
        return [p[:-1] if p.endswith("\r") else p for p in parts]
    return [p[:-1] if p.endswith("\r") else p for p in parts[:-1]] + [parts[-1]]


def is_minified(lines: list[str]) -> bool:
    """Detect minified files where most characters live on >2000-char lines."""
    if not lines:
        return False
    long_chars = sum(len(line) for line in lines if len(line) > LONG_LINE_LIMIT)
    if long_chars == 0:
        return False
    total_chars = sum(len(line) for line in lines)
    return total_chars > 0 and (long_chars / total_chars) >= 0.5


def make_entry(
    start: int,
    depth: int,
    name: str,
    path: str | None = None,
    end: int | None = None,
    sort_level: int | None = None,
    selectable: bool = True,
) -> dict:
    return {
        "start": start,
        "end": end,
        "depth": depth,
        "name": name,
        "path": name if path is None else path,
        "_level": depth if sort_level is None else sort_level,
        "_selectable": selectable,
    }


def public_entry(e: dict) -> dict:
    return {
        "start": e["start"],
        "end": e["end"],
        "depth": e["depth"],
        "name": e["name"],
        "path": e["path"],
    }


def finalize(entries: list[dict], total_lines: int) -> list[dict]:
    entries = sorted(entries, key=lambda e: (e["start"], e["depth"]))
    open_stack: list[dict] = []
    for e in entries:
        while open_stack and e["_level"] <= open_stack[-1]["_level"]:
            prev = open_stack.pop()
            prev["end"] = max(e["start"] - 1, prev["start"])
        if e["end"] is None:
            open_stack.append(e)
        else:
            e["end"] = max(e["end"], e["start"])
    for prev in open_stack:
        prev["end"] = max(total_lines, prev["start"])

    # Disambiguate duplicate qualified paths with ~1, ~2, ... in file order
    counts: dict[str, int] = {}
    for e in entries:
        p = e["path"]
        counts[p] = counts.get(p, 0) + 1
    seen: dict[str, int] = {}
    for e in entries:
        p = e["path"]
        if counts[p] > 1:
            idx = seen.get(p, 0) + 1
            seen[p] = idx
            e["_base_path"] = p
            e["path"] = f"{p}~{idx}"
    return entries


def blocks(lines: list[str]) -> list[dict]:
    out: list[dict] = []
    for s in range(0, len(lines), 100):
        chunk = lines[s: s + 100]
        first = next((l.strip() for l in chunk if l.strip()), "")
        label = f"(lines {s + 1}-{s + len(chunk)}) {clip(first, 60)}"
        out.append(make_entry(s + 1, 1, label, path=f"lines {s + 1}-{s + len(chunk)}",
                              end=s + len(chunk), selectable=False))
    return out


def outline_markdown(lines: list[str]) -> list[dict]:
    out: list[dict] = []
    start_idx = 0
    if lines and lines[0].rstrip() == "---":
        for j in range(1, len(lines)):
            if lines[j].rstrip() in ("---", "..."):
                out.append(make_entry(1, 1, "front matter", "front matter", end=j + 1, sort_level=0))
                start_idx = j + 1
                break

    in_fence: str | None = None
    headings: list[tuple[int, int, str]] = []
    for k in range(start_idx, len(lines)):
        line = lines[k]
        ls = line.lstrip()
        if ls.startswith("```"):
            if in_fence is None:
                in_fence = "```"
            elif in_fence == "```":
                in_fence = None
            continue
        if ls.startswith("~~~"):
            if in_fence is None:
                in_fence = "~~~"
            elif in_fence == "~~~":
                in_fence = None
            continue
        if in_fence is not None or not ls.startswith("#"):
            continue

        m = re.match(r" {0,3}(#{1,6})(?:[ \t]+(.*?))?[ \t]*$", line)
        if not m:
            continue
        md_level = len(m.group(1))
        raw_text = m.group(2) or ""
        heading = re.sub(r"(?:^|[ \t]+)#+$", "", raw_text).strip() or "(empty)"
        heading = clip(heading, 100)
        headings.append((k + 1, md_level, heading))

    if not headings:
        return out

    top_count = sum(1 for _, lvl, _ in headings if lvl == 1)
    has_title_root = top_count == 1 and headings[0][1] == 1

    stack: list[tuple[int, dict]] = []
    for idx, (lineno, md_level, heading) in enumerate(headings):
        if has_title_root and idx == 0:
            entry = make_entry(lineno, 1, heading, heading, sort_level=md_level)
            entry["_title_root"] = True
            out.append(entry)
            continue

        while stack and stack[-1][0] >= md_level:
            stack.pop()
        if stack:
            parent = stack[-1][1]
            depth = parent["depth"] + 1
            qpath = f"{parent['path']}/{heading}"
        else:
            depth = 1
            qpath = heading

        entry = make_entry(lineno, depth, heading, qpath, sort_level=md_level)
        out.append(entry)
        stack.append((md_level, entry))
    return out


def outline_python(lines: list[str], text: str) -> list[dict]:
    out: list[dict] = []
    norm_text = text.replace("\r\n", "\n")
    try:
        tree = ast.parse(norm_text)
    except (SyntaxError, ValueError):
        tree = None

    if tree is not None:
        body = tree.body
        if (
            body
            and isinstance(body[0], ast.Expr)
            and isinstance(getattr(body[0], "value", None), ast.Constant)
            and isinstance(body[0].value.value, str)
        ):
            out.append(make_entry(body[0].lineno, 1, "module docstring", "module docstring",
                                  end=body[0].end_lineno))

        def add_node(node: ast.AST, depth: int, qpath: str) -> None:
            decs = getattr(node, "decorator_list", [])
            start = min([d.lineno for d in decs] + [node.lineno])
            sig = lines[node.lineno - 1].strip() if 1 <= node.lineno <= len(lines) else getattr(node, "name", "")
            label = clip(sig[:-1] if sig.endswith(":") else sig)
            out.append(make_entry(start, depth, label, qpath, end=node.end_lineno))

        def walk_body(nodes: list[ast.stmt], parent_path: str, depth: int) -> None:
            for node in nodes:
                if isinstance(node, ast.ClassDef):
                    qpath = f"{parent_path}/{node.name}" if parent_path else node.name
                    add_node(node, depth, qpath)
                    walk_body(node.body, qpath, depth + 1)
                elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    qpath = f"{parent_path}/{node.name}" if parent_path else node.name
                    add_node(node, depth, qpath)

        walk_body(body, "", 1)
        return out

    # Regex fallback on SyntaxError: top-level def/class only (incl. decorators)
    pend: int | None = None
    for k, line in enumerate(lines):
        if re.match(r"^@\w", line):
            pend = k + 1 if pend is None else pend
            continue
        m = re.match(r"^(async\s+def|def|class)\s+(\w+)", line)
        if not m:
            if line.strip() and not line.lstrip().startswith("#"):
                pend = None
            continue
        sig = line.strip()
        label = clip(sig[:-1] if sig.endswith(":") else sig)
        out.append(make_entry(pend or k + 1, 1, label, m.group(2)))
        pend = None
    return out


def outline_js(lines: list[str]) -> list[dict]:
    out: list[dict] = []
    for k, line in enumerate(lines):
        if any(r.match(line) for r in JS_RES):
            label = clip(line.rstrip("{ \t"))
            sym = label
            for nr in JS_NAME_RES:
                m = nr.match(line)
                if m:
                    sym = m.group(1)
                    break
            out.append(make_entry(k + 1, 1, label, sym))
    return out


def outline_ps(lines: list[str]) -> list[dict]:
    out: list[dict] = []
    seen_fn = False
    for k, line in enumerate(lines):
        m = re.match(r"(function|filter)\s+(\S+)", line, re.I)
        if m:
            seen_fn = True
            sym = m.group(2).rstrip("{")
            label = clip(f"{m.group(1).lower()} {sym}")
            out.append(make_entry(k + 1, 1, label, sym))
        elif not seen_fn and re.match(r"param\s*\(", line, re.I) and not any(e["name"] == "param block" for e in out):
            out.append(make_entry(k + 1, 1, "param block", "param block"))
    return out


def json_keys(text: str) -> list[tuple[int, str]]:
    """Return (1-based line, key) for each key of the root JSON object."""
    keys: list[tuple[int, str]] = []
    depth, line, i, n = 0, 1, 0, len(text)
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
                keys.append((start, text[i + 1: j]))
            i = j
        i += 1
    return keys


def outline_json(lines: list[str], text: str) -> list[dict] | None:
    data = json.loads(text)
    if isinstance(data, list):
        label = f"[{len(data)} items]"
        return [make_entry(1, 1, label, label, end=max(1, len(lines)))]
    if isinstance(data, dict):
        return [make_entry(s, 1, clip(k), clip(k)) for s, k in json_keys(text)]
    return None


def outline_yaml(lines: list[str]) -> list[dict]:
    out: list[dict] = []
    for k, line in enumerate(lines):
        m = re.match(r"""([A-Za-z0-9_"'-][^:#]*):""", line)
        if m:
            key = clip(m.group(1))
            out.append(make_entry(k + 1, 1, key, key))
    return out


def outline_csv(lines: list[str]) -> list[dict]:
    out: list[dict] = []
    if not lines:
        return out
    out.append(make_entry(1, 1, f"header: {cut_preview(lines[0], 200)}", "header", end=1, selectable=False))
    data_rows = max(0, len(lines) - 1)
    out.append(make_entry(2 if data_rows else 1, 1, f"rows: {data_rows}", "rows",
                          end=len(lines), selectable=False))
    for idx in range(1, min(4, len(lines))):
        out.append(make_entry(idx + 1, 1, cut_preview(lines[idx], 200), f"row {idx}",
                              end=idx + 1, selectable=False))
    return out


def build_outline(kind: str, lines: list[str], text: str) -> tuple[str, list[dict], bool]:
    """Return (resolved_kind, entries, is_minified_fallback)."""
    if kind == "csv":
        return "csv", outline_csv(lines), False
    if is_minified(lines):
        return kind, blocks(lines), True

    out: list[dict] | None = None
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
        return kind, blocks(lines), False
    return kind, finalize(out, len(lines)), False


def _match_section_once(selectable: list[dict], q: str) -> tuple[str, dict | list[dict]]:
    # (1) Exact match on whole qualified path (or base path before ~k)
    m1 = [
        e for e in selectable
        if e["path"].casefold() == q or e.get("_base_path", "").casefold() == q
    ]
    if len(m1) == 1:
        return "ok", m1[0]
    if len(m1) > 1:
        return "ambiguous", m1

    # (2) Exact match on entry leaf name or display name
    m2 = [
        e for e in selectable
        if e["path"].rsplit("/", 1)[-1].casefold() == q
        or e.get("_base_path", "").rsplit("/", 1)[-1].casefold() == q
        or e["name"].casefold() == q
    ]
    if len(m2) == 1:
        return "ok", m2[0]
    if len(m2) > 1:
        return "ambiguous", m2

    # (3) Unique prefix match on name or qualified path
    if "/" in q:
        m3 = [e for e in selectable if e["path"].casefold().startswith(q)]
    else:
        m3 = [
            e for e in selectable
            if e["path"].rsplit("/", 1)[-1].casefold().startswith(q)
            or e["name"].casefold().startswith(q)
        ]
    if len(m3) == 1:
        return "ok", m3[0]
    if len(m3) > 1:
        return "ambiguous", m3

    # (4) Not found: suggest up to 10 candidates
    subs = [e for e in selectable if q in e["path"].casefold() or q in e["name"].casefold()]
    seen = {id(e) for e in subs}
    candidates = list(subs)
    for e in selectable:
        if len(candidates) >= 10:
            break
        if id(e) not in seen:
            candidates.append(e)
            seen.add(id(e))
    return "not_found", candidates[:10]


def match_section(entries: list[dict], query: str) -> tuple[str, dict | list[dict]]:
    """Match a section query against selectable entries.

    Returns ("ok", entry), ("ambiguous", [entries]), or ("not_found", [candidates]).
    """
    selectable = [e for e in entries if e.get("_selectable", True)]
    q = query.strip().casefold()
    if not q or not selectable:
        return "not_found", selectable[:10]

    status, res = _match_section_once(selectable, q)
    if status == "not_found" and "." in q:
        status2, res2 = _match_section_once(selectable, q.replace(".", "/"))
        if status2 != "not_found":
            return status2, res2
    return status, res


def format_match_error(status: str, query: str, candidates: list[dict]) -> str:
    label = "ambiguous" if status == "ambiguous" else "not found"
    out = [f"{label}: {query}"]
    for e in candidates[:10]:
        out.append(f"  L{e['start']}-{e['end']}  {e['path']}")
    return "\n".join(out)


def enclosing_entry(entries: list[dict], lineno: int) -> dict | None:
    best: dict | None = None
    for e in entries:
        if e["start"] <= lineno <= e["end"]:
            if best is None:
                best = e
            elif e["depth"] > best["depth"]:
                best = e
            elif e["depth"] == best["depth"] and (e["end"] - e["start"]) < (best["end"] - best["start"]):
                best = e
    return best


class EnclosingIndex:
    """Precomputed O(log n) lookup for the deepest enclosing entry of a line."""

    def __init__(self, entries: list[dict]) -> None:
        self._starts: list[int] = []
        self._entries: list[dict | None] = []
        if not entries:
            return

        events: list[tuple[int, int]] = []
        for idx, e in enumerate(entries):
            events.append((e["start"], idx))
            events.append((e["end"] + 1, -1))
        events.sort(key=lambda item: item[0])

        # Min-heap items: (-depth, span, idx, end, entry)
        heap: list[tuple[int, int, int, int, dict]] = []
        i = 0
        n = len(events)
        while i < n:
            pos = events[i][0]
            while i < n and events[i][0] == pos:
                idx = events[i][1]
                if idx >= 0:
                    e = entries[idx]
                    heapq.heappush(heap, (-e["depth"], e["end"] - e["start"], idx, e["end"], e))
                i += 1
            while heap and heap[0][3] < pos:
                heapq.heappop(heap)
            winner = heap[0][4] if heap else None
            if not self._entries or self._entries[-1] is not winner:
                self._starts.append(pos)
                self._entries.append(winner)

    def find(self, lineno: int) -> dict | None:
        idx = bisect.bisect_right(self._starts, lineno) - 1
        if idx < 0:
            return None
        return self._entries[idx]


def compute_own_ranges(entries: list[dict]) -> list[list[tuple[int, int]]]:
    """Return own (non-child) inclusive 1-based line ranges aligned 1-to-1 with entries."""
    n = len(entries)
    if n == 0:
        return []

    order = sorted(
        range(n),
        key=lambda i: (entries[i]["start"], -entries[i]["end"], entries[i]["depth"], i),
    )

    child_spans: list[list[tuple[int, int]]] = [[] for _ in range(n)]
    stack: list[int] = []

    for idx in order:
        e = entries[idx]
        s, end = e["start"], e["end"]
        while stack and (
            entries[stack[-1]]["end"] < s
            or (
                entries[stack[-1]]["start"] == s
                and entries[stack[-1]]["end"] == end
                and entries[stack[-1]]["depth"] == e["depth"]
            )
        ):
            stack.pop()

        parent_idx: int | None = None
        for anc_idx in reversed(stack):
            anc = entries[anc_idx]
            if anc["end"] >= end:
                same_span = anc["start"] == s and anc["end"] == end
                if not same_span or anc["depth"] < e["depth"]:
                    parent_idx = anc_idx
                    break
        if parent_idx is not None:
            child_spans[parent_idx].append((s, end))
        stack.append(idx)

    own_ranges: list[list[tuple[int, int]]] = []
    for idx, e in enumerate(entries):
        s, end = e["start"], e["end"]
        spans = child_spans[idx]
        if not spans:
            own_ranges.append([(s, end)])
            continue
        merged: list[tuple[int, int]] = []
        for cs, ce in spans:
            if merged and cs <= merged[-1][1] + 1:
                if ce > merged[-1][1]:
                    merged[-1] = (merged[-1][0], ce)
            else:
                merged.append((cs, ce))
        cur = s
        parts: list[tuple[int, int]] = []
        for cs, ce in merged:
            if cur < cs:
                parts.append((cur, cs - 1))
            if ce + 1 > cur:
                cur = ce + 1
        if cur <= end:
            parts.append((cur, end))
        own_ranges.append(parts)
    return own_ranges
