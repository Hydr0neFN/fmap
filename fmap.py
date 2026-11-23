#!/usr/bin/env python3
"""fmap: a token-cheap outline and partial-read tool for large text files,
built for coding agents and humans.

Deterministic, CPU-only, stdlib-only, no network.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
from typing import Callable

from fmap_lib.parsers import (
    KINDS,
    LONG_LINE_LIMIT,
    build_outline,
    cut_long_line,
    decode_bytes,
    format_match_error,
    is_binary_bytes,
    match_section,
    public_entry,
    split_lines,
)
from fmap_lib.render import (
    build_range_items,
    compute_section_hashes,
    fit_budget,
    format_header,
    render_grep_body,
    render_locate_body,
    render_outline_body,
    render_sections_body,
    render_since_body,
)

FIND_EXTS: set[str] = {
    ".md", ".markdown", ".py",
    ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs",
    ".ps1", ".psm1",
}

SKIP_DIRS: set[str] = {
    ".git", "node_modules", "venv", ".venv", "env",
    "__pycache__", "dist", "build", ".mypy_cache", ".tox", "target",
}

DEFAULT_MAX_CHARS = 8000
DEFAULT_GREP_MAX = 20
DEFAULT_AROUND_CTX = 10

SNAPSHOT_VERSION = 2
SNAPSHOT_MAX_AGE_SECONDS = 7 * 24 * 3600
SNAPSHOT_MAX_BYTES = 50 * 1024 * 1024
SNAPSHOT_FILE_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{12}\.json$")

FIND_MAX_FILE_BYTES = 2 * 1024 * 1024
FIND_MAX_FILES = 3000
FIND_MAX_SECONDS = 10.0
FIND_MAX_RESULTS = 100


def display_path(path: str) -> str:
    """Expand ~ and normalize path separators to forward slashes for display."""
    return os.path.expanduser(path).replace("\\", "/")


def split_path_section(
    raw: str,
    is_file: Callable[[str], bool] = os.path.isfile,
) -> tuple[str, str | None]:
    """Split <path>#<section> shorthand.

    If the whole argument is an existing file, use it as-is. Otherwise split at
    the first '#' whose left part is an existing file.
    """
    if is_file(os.path.expanduser(raw)):
        return raw, None
    idx = 0
    while True:
        pos = raw.find("#", idx)
        if pos == -1:
            break
        left = raw[:pos]
        right = raw[pos + 1:]
        if left and is_file(os.path.expanduser(left)):
            return left, right
        idx = pos + 1
    return raw, None


def cache_dir() -> str:
    return os.environ.get("FMAP_CACHE_DIR") or os.path.join(os.path.expanduser("~"), ".cache", "fmap")


def realpath_key(expanded_path: str) -> str:
    rp = os.path.normcase(os.path.realpath(expanded_path))
    return hashlib.sha1(rp.encode("utf-8", errors="replace")).hexdigest()[:8]


def snapshot_file_path(expanded_path: str, hash12: str) -> str:
    return os.path.join(cache_dir(), f"{realpath_key(expanded_path)}-{hash12}.json")


def prune_snapshots(cdir: str, keep_file: str | None = None) -> None:
    """Remove own snapshot files older than SNAPSHOT_MAX_AGE_SECONDS or above SNAPSHOT_MAX_BYTES."""
    try:
        names = os.listdir(cdir)
    except OSError:
        return
    now = time.time()
    keep_norm = os.path.normcase(os.path.abspath(keep_file)) if keep_file else None
    remaining: list[tuple[float, int, str]] = []
    for name in names:
        if not SNAPSHOT_FILE_RE.match(name):
            continue
        full = os.path.join(cdir, name)
        try:
            st = os.stat(full)
        except OSError:
            continue
        is_keep = keep_norm is not None and os.path.normcase(os.path.abspath(full)) == keep_norm
        if not is_keep and (now - st.st_mtime) > SNAPSHOT_MAX_AGE_SECONDS:
            try:
                os.remove(full)
            except OSError:
                pass
            continue
        remaining.append((st.st_mtime, st.st_size, full))

    total_size = sum(item[1] for item in remaining)
    if total_size > SNAPSHOT_MAX_BYTES:
        remaining.sort(key=lambda item: item[0])
        for _, size, full in remaining:
            if total_size <= SNAPSHOT_MAX_BYTES:
                break
            if keep_norm is not None and os.path.normcase(os.path.abspath(full)) == keep_norm:
                continue
            try:
                os.remove(full)
                total_size -= size
            except OSError:
                pass


def write_snapshot(expanded_path: str, disp: str, hash12: str, lines: list[str], entries: list[dict]) -> None:
    cdir = cache_dir()
    target = snapshot_file_path(expanded_path, hash12)
    payload = {
        "v": SNAPSHOT_VERSION,
        "path": disp,
        "hash": hash12,
        "sections": compute_section_hashes(lines, entries),
    }
    try:
        os.makedirs(cdir, exist_ok=True)
        tmp = f"{target}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
        os.replace(tmp, target)
        prune_snapshots(cdir, keep_file=target)
    except OSError:
        pass


def load_snapshot(expanded_path: str, hash12: str) -> dict | None:
    target = snapshot_file_path(expanded_path, hash12)
    try:
        with open(target, encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict) or data.get("v") != SNAPSHOT_VERSION:
            return None
        sections = data.get("sections")
        if not isinstance(sections, dict):
            return None
        for sec in sections.values():
            if not isinstance(sec, dict) or not isinstance(sec.get("own"), str):
                return None
        try:
            os.utime(target, None)
        except OSError:
            pass
        return data
    except (OSError, ValueError):
        return None


def run_find(query: str, root_dir: str, max_chars: int) -> tuple[int, str, str]:
    expanded = os.path.expanduser(root_dir)
    if not os.path.exists(expanded):
        return 2, "", f"fmap: directory not found: {root_dir}"
    if not os.path.isdir(expanded):
        return 2, "", f"fmap: not a directory: {root_dir}"

    q = query.strip().casefold()
    if not q:
        return 2, "", "fmap: --find NAME must not be empty"

    t0 = time.monotonic()
    scanned = 0
    hits: list[tuple[int, str, int, int, str]] = []
    stopped_reason: str | None = None

    for dirpath, dirnames, filenames in os.walk(expanded):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        filenames.sort()
        for fname in filenames:
            ext = os.path.splitext(fname)[1].lower()
            if ext not in FIND_EXTS:
                continue
            if (time.monotonic() - t0) >= FIND_MAX_SECONDS:
                stopped_reason = f"time limit ({FIND_MAX_SECONDS:g}s)"
                break
            if scanned >= FIND_MAX_FILES:
                stopped_reason = f"file limit ({FIND_MAX_FILES} files)"
                break

            full = os.path.join(dirpath, fname)
            try:
                if os.path.getsize(full) > FIND_MAX_FILE_BYTES:
                    continue
                scanned += 1
                with open(full, "rb") as f:
                    data = f.read()
            except OSError:
                continue

            if is_binary_bytes(data):
                continue
            text = decode_bytes(data)
            lines = split_lines(text)
            kind = KINDS.get(ext, "text")
            _, entries, minified = build_outline(kind, lines, text)
            if minified:
                continue

            rel = os.path.relpath(full, expanded).replace("\\", "/")
            for e in entries:
                if not e.get("_selectable", True):
                    continue
                qpath_cf = e["path"].casefold()
                leaf_cf = qpath_cf.rsplit("/", 1)[-1]
                name_cf = e["name"].casefold()
                if q == leaf_cf or q == qpath_cf or q == name_cf:
                    prio = 0
                elif q in leaf_cf or q in name_cf or q in qpath_cf:
                    prio = 1
                else:
                    continue
                hits.append((prio, rel, e["start"], e["end"], e["path"]))
                if len(hits) >= FIND_MAX_RESULTS:
                    stopped_reason = f"result limit ({FIND_MAX_RESULTS} results)"
                    break
            if stopped_reason:
                break
        if stopped_reason:
            break

    hits.sort(key=lambda item: (item[0], item[1], item[2]))
    out_lines = [f"{rel}:L{start}-{end} {qpath}" for _, rel, start, end, qpath in hits]
    if stopped_reason:
        out_lines.append(f"... stopped: {stopped_reason}")

    if not out_lines:
        return 0, "", ""
    items = [
        (line, f"... omitted: {len(out_lines) - idx} find results; continue: narrow query or directory")
        for idx, line in enumerate(out_lines)
    ]
    return 0, fit_budget(items, max_chars), ""


def parse_line_range(spec: str) -> tuple[int, int] | None:
    m = re.fullmatch(r"(\d+)(?:-(\d+))?", spec.strip())
    if not m:
        return None
    a = int(m.group(1))
    b = int(m.group(2)) if m.group(2) is not None else a
    if a < 1 or b < a:
        return None
    return a, b


HELP_EPILOG = """\
Examples:
  fmap README.md                        # outline (default)
  fmap README.md --depth 1              # top-level entries with [+k] hidden counts
  fmap README.md --json                 # machine-readable outline JSON
  fmap README.md --section "Install"    # read a section (or: fmap README.md#Install)
  fmap README.md --locate "Install"     # hash, path, range, and Read offset/limit only
  fmap app.py --lines 40-80             # read 1-based inclusive line range
  fmap app.py --around 55 -C 15         # read 15 lines before and after line 55
  fmap app.py --grep "def parse"        # case-insensitive regex with enclosing path
  fmap README.md --since a1b2c3d4e5f6   # sections changed since an earlier header hash
  fmap --find parse_file src/           # cross-file symbol lookup under a directory

Document `get` API equivalence:
  fmap flag / output          Document `get` API equivalent
  --------------------------  --------------------------------------
  (default) / outline         get --outline
  --section NAME              get --section NAME
  --grep REGEX --max N        get --grep REGEX --max N
  header `hash <12hex>`       etag
  --since HASH                conditional get (If-None-Match style)
"""


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="fmap",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "A token-cheap outline and partial-read tool for large text files, "
            "built for coding agents and humans.\n"
            "Default mode prints the structural outline (never the whole file). "
            "Use --find NAME [DIR] instead of <path> for cross-file lookup."
        ),
        epilog=HELP_EPILOG,
    )
    ap.add_argument("path", nargs="?", help="file path, or <path>#<section> shorthand (omitted with --find)")
    ap.add_argument("--depth", type=int, metavar="N", help="show outline entries up to depth N (1 = top level)")
    ap.add_argument("--json", action="store_true", help="outline as JSON")
    ap.add_argument("--section", action="append", metavar="NAME",
                    help="read section body verbatim with Read offset/limit line (repeatable)")
    ap.add_argument("--locate", action="append", metavar="NAME",
                    help="print hash, path, qualified path, and Read offset/limit only (repeatable)")
    ap.add_argument("--lines", metavar="A-B", help="read 1-based inclusive line range A-B")
    ap.add_argument("--around", type=int, metavar="LINE", help="read lines around LINE (+/- -C context)")
    ap.add_argument("-C", "--context", type=int, default=DEFAULT_AROUND_CTX, metavar="N",
                    help="context lines for --around (default: 10)")
    ap.add_argument("--grep", metavar="REGEX", help="case-insensitive regex search (whole file or --section scope)")
    ap.add_argument("--max", type=int, default=DEFAULT_GREP_MAX, metavar="N",
                    help="max matches for --grep (default: 20)")
    ap.add_argument("--since", metavar="HASH", help="show sections changed since a prior 12-hex header hash")
    ap.add_argument("--find", nargs="+", metavar=("NAME", "DIR"),
                    help="cross-file symbol lookup under DIR (default: .; replaces <path>)")
    ap.add_argument("--max-chars", type=int, default=DEFAULT_MAX_CHARS, metavar="N",
                    help="output budget in chars, header excluded (default: 8000)")
    ap.add_argument("--no-snapshot", dest="no_snapshot", action="store_true",
                    help="do not write snapshot cache (alias: --no-cache)")
    ap.add_argument("--no-cache", dest="no_snapshot", action="store_true", help=argparse.SUPPRESS)
    return ap


def _reconfigure_streams() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def main(argv: list[str] | None = None) -> int:
    _reconfigure_streams()
    ap = build_parser()
    try:
        args = ap.parse_args(argv)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 0

    if args.max_chars is not None and args.max_chars < 1:
        print("fmap: --max-chars must be >= 1", file=sys.stderr)
        return 2
    if args.depth is not None and args.depth < 1:
        print("fmap: --depth must be >= 1", file=sys.stderr)
        return 2
    if args.context < 0:
        print("fmap: -C/--context must be >= 0", file=sys.stderr)
        return 2
    if args.max < 1:
        print("fmap: --max must be >= 1", file=sys.stderr)
        return 2

    if args.find is not None:
        if args.path is not None:
            print("fmap: --find replaces <path>; do not pass both", file=sys.stderr)
            return 2
        if len(args.find) > 2:
            print("fmap: --find takes NAME [DIR] (at most 2 arguments)", file=sys.stderr)
            return 2
        if any([args.json, args.section, args.locate, args.lines, args.around is not None,
                args.grep is not None, args.since is not None, args.depth is not None]):
            print("fmap: --find cannot be combined with single-file options", file=sys.stderr)
            return 2
        find_dir = args.find[1] if len(args.find) == 2 else "."
        rc, out, err = run_find(args.find[0], find_dir, args.max_chars)
        if err:
            print(err, file=sys.stderr)
        if out:
            print(out)
        return rc

    if args.path is None:
        ap.print_usage(sys.stderr)
        print("fmap: error: <path> is required (or use --find NAME [DIR])", file=sys.stderr)
        return 2

    raw_path, hash_section = split_path_section(args.path)
    sections: list[str] = []
    if hash_section is not None:
        sections.append(hash_section)
    if args.section:
        sections.extend(args.section)

    has_section = bool(sections)
    has_locate = bool(args.locate)
    has_lines = args.lines is not None
    has_around = args.around is not None
    has_grep = args.grep is not None
    has_since = args.since is not None
    has_json = bool(args.json)

    if has_grep and (has_locate or has_lines or has_around or has_since or has_json):
        print("fmap: --grep cannot be combined with --locate, --lines, --around, --since, or --json",
              file=sys.stderr)
        return 2

    exclusive_count = sum([
        has_locate,
        has_lines,
        has_around,
        has_since,
        has_json,
        has_section and not has_grep,
        has_grep,
    ])
    if exclusive_count > 1:
        print("fmap: mutually exclusive mode options; choose one mode (only --grep + --section combine)",
              file=sys.stderr)
        return 2

    expanded = os.path.expanduser(raw_path)
    disp = display_path(raw_path)

    if not os.path.exists(expanded):
        print(f"fmap: file not found: {disp}", file=sys.stderr)
        return 2
    if os.path.isdir(expanded):
        print(f"fmap: is a directory: {disp}", file=sys.stderr)
        return 2

    try:
        with open(expanded, "rb") as f:
            data = f.read()
    except OSError as exc:
        print(f"fmap: cannot read {disp}: {exc}", file=sys.stderr)
        return 2

    if is_binary_bytes(data):
        print("binary file, not outlined", file=sys.stderr)
        return 2

    hash12 = hashlib.sha256(data).hexdigest()[:12]
    text = decode_bytes(data)
    lines = split_lines(text)
    raw_kind = KINDS.get(os.path.splitext(expanded)[1].lower(), "text")
    kind, entries, minified = build_outline(raw_kind, lines, text)

    compiled_grep: re.Pattern[str] | None = None
    if has_grep:
        try:
            compiled_grep = re.compile(args.grep, re.IGNORECASE)
        except re.error as exc:
            print(f"fmap: invalid regex: {exc}", file=sys.stderr)
            return 2

    if (has_section or has_locate) and kind == "csv":
        print("fmap: --section/--locate not supported for csv files; use --lines or --grep", file=sys.stderr)
        return 2

    parsed_range: tuple[int, int] | None = None
    if has_lines:
        parsed_range = parse_line_range(args.lines)
        if parsed_range is None:
            print(f"fmap: invalid --lines range: {args.lines}", file=sys.stderr)
            return 2
        if not lines:
            print(f"fmap: file is empty: {disp}", file=sys.stderr)
            return 2
        a, b = parsed_range
        if a > len(lines):
            print(f"fmap: start line {a} exceeds file length ({len(lines)} lines)", file=sys.stderr)
            return 2
        parsed_range = (a, min(b, len(lines)))

    around_range: tuple[int, int] | None = None
    if has_around:
        if args.around < 1:
            print("fmap: --around LINE must be >= 1", file=sys.stderr)
            return 2
        if not lines:
            print(f"fmap: file is empty: {disp}", file=sys.stderr)
            return 2
        a = max(1, args.around - args.context)
        b = min(len(lines), args.around + args.context)
        if a > len(lines):
            print(f"fmap: line {args.around} (with -C {args.context}) is past end of file ({len(lines)} lines)",
                  file=sys.stderr)
            return 2
        around_range = (a, b)

    matched_sections: list[dict] = []
    if has_section:
        for q in sections:
            status, res = match_section(entries, q)
            if status != "ok":
                print(format_match_error(status, q, res))  # type: ignore[arg-type]
                return 3
            matched_sections.append(res)  # type: ignore[arg-type]

    matched_locates: list[dict] = []
    if has_locate:
        for q in args.locate:
            status, res = match_section(entries, q)
            if status != "ok":
                print(format_match_error(status, q, res))  # type: ignore[arg-type]
                return 3
            matched_locates.append(res)  # type: ignore[arg-type]

    header = format_header(disp, len(lines), len(text), kind, hash12)

    if has_json:
        if not args.no_snapshot:
            write_snapshot(expanded, disp, hash12, lines, entries)
        vis_entries = [
            public_entry(e) for e in entries
            if args.depth is None or e["depth"] <= args.depth
        ]
        payload = {
            "path": disp,
            "lines": len(lines),
            "chars": len(text),
            "kind": kind,
            "hash": hash12,
            "entries": vis_entries,
        }
        print(json.dumps(payload, ensure_ascii=False))
        return 0

    if has_since:
        target = args.since.strip().lower()
        snap = None if target == hash12 else load_snapshot(expanded, target)
        body = render_since_body(
            snap, disp, kind, hash12, args.since, lines, entries, minified, args.depth, args.max_chars
        )
        if not args.no_snapshot:
            write_snapshot(expanded, disp, hash12, lines, entries)
    else:
        if not args.no_snapshot:
            write_snapshot(expanded, disp, hash12, lines, entries)
        if has_grep:
            assert compiled_grep is not None
            body = render_grep_body(
                disp, lines, entries, compiled_grep,
                matched_sections if has_section else None,
                args.max, args.max_chars,
            )
        elif has_section:
            body = render_sections_body(disp, lines, matched_sections, args.max_chars)
        elif has_locate:
            body = render_locate_body(disp, hash12, matched_locates, args.max_chars)
        elif has_lines:
            assert parsed_range is not None
            body = fit_budget(build_range_items(disp, lines, parsed_range[0], parsed_range[1]), args.max_chars)
        elif has_around:
            assert around_range is not None
            body = fit_budget(build_range_items(disp, lines, around_range[0], around_range[1]), args.max_chars)
        else:
            body = render_outline_body(disp, kind, lines, entries, minified, args.depth, args.max_chars)

    if body:
        print(f"{header}\n{body}")
    else:
        print(header)
    return 0


if __name__ == "__main__":
    sys.exit(main())
