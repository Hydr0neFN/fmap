"""Output rendering and budget enforcement for fmap."""
from __future__ import annotations

import hashlib
import re

from fmap_lib.parsers import cut_long_line, cut_preview, enclosing_entry


def quote_arg(s: str) -> str:
    """Quote a shell argument only if it contains whitespace."""
    return f'"{s}"' if any(ch.isspace() for ch in s) else s


def format_header(disp: str, line_count: int, char_count: int, kind: str, hash12: str) -> str:
    return f"{disp} | {line_count} lines | {char_count} chars | {kind} | hash {hash12}"


def compute_section_hashes(lines: list[str], entries: list[dict]) -> dict[str, str]:
    out: dict[str, str] = {}
    for e in entries:
        sec_text = "\n".join(lines[e["start"] - 1: e["end"]])
        out[e["path"]] = hashlib.sha256(sec_text.encode("utf-8")).hexdigest()[:12]
    return out


def fit_budget(items: list[tuple[str, str]], max_chars: int) -> str:
    """Join lines within max_chars; append continuation marker when truncated.

    Each item is (line_text, omit_marker_if_stopped_before_this_item).
    """
    if not items:
        return ""
    total = sum(len(text) for text, _ in items) + len(items) - 1
    if total <= max_chars:
        return "\n".join(text for text, _ in items)

    kept: list[str] = []
    used = 0
    for idx, (text, marker) in enumerate(items):
        next_marker = items[idx + 1][1] if idx + 1 < len(items) else ""
        add_len = len(text) + (1 if kept else 0)
        reserve = (1 + len(next_marker)) if next_marker else 0
        if used + add_len + reserve <= max_chars:
            kept.append(text)
            used += add_len
        else:
            kept.append(marker)
            return "\n".join(kept)
    return "\n".join(kept)


def render_outline_body(
    disp: str,
    kind: str,
    lines: list[str],
    entries: list[dict],
    minified_fallback: bool,
    depth_limit: int | None,
    max_chars: int,
) -> str:
    qdisp = quote_arg(disp)
    items: list[tuple[str, str]] = []

    if kind == "csv":
        if not lines:
            items.append(("rows: 0", f"... omitted: csv preview; continue: fmap {qdisp} --lines 1-1"))
        else:
            data_rows = max(0, len(lines) - 1)
            raw_rows: list[tuple[str, int]] = [
                (f"header: {cut_preview(lines[0], 200)}", 1),
                (f"rows: {data_rows}", 2 if data_rows else 1),
            ]
            for idx in range(1, min(4, len(lines))):
                raw_rows.append((f"L{idx + 1}: {cut_preview(lines[idx], 200)}", idx + 1))
            for pos, (text_line, start_ln) in enumerate(raw_rows):
                rem = len(raw_rows) - pos
                marker = f"... omitted: {rem} csv lines; continue: fmap {qdisp} --lines {start_ln}-{len(lines)}"
                items.append((text_line, marker))
        return fit_budget(items, max_chars)

    if minified_fallback:
        items.append((
            "(minified file: outline fell back to line blocks)",
            f"... omitted: outline; continue: fmap {qdisp} --lines 1-{max(1, len(lines))}",
        ))

    visible: list[tuple[dict, int]] = []
    for i, e in enumerate(entries):
        if depth_limit is not None and e["depth"] > depth_limit:
            continue
        hidden = 0
        if depth_limit is not None and e["depth"] == depth_limit and not e.get("_title_root"):
            for j in range(i + 1, len(entries)):
                if entries[j]["depth"] <= depth_limit:
                    break
                hidden += 1
        visible.append((e, hidden))

    total_vis = len(visible)
    for pos, (e, hidden) in enumerate(visible):
        span = e["end"] - e["start"] + 1
        indent = "  " * (e["depth"] - 1)
        suffix = f" [+{hidden}]" if hidden > 0 else ""
        line_str = f"L{e['start']}-{e['end']} ({span}L)  {indent}{e['name']}{suffix}"
        rem = total_vis - pos
        end_line = visible[-1][0]["end"]
        marker = (
            f"... omitted: {rem} entries (L{e['start']}-{end_line}); "
            f"continue: fmap {qdisp} --lines {e['start']}-{end_line}"
        )
        items.append((line_str, marker))

    return fit_budget(items, max_chars)


def build_range_items(
    disp: str,
    lines: list[str],
    start: int,
    end: int,
    header_prefix: list[tuple[str, str]] | None = None,
    extra_sections: int = 0,
    sec_label: str | None = None,
) -> list[tuple[str, str]]:
    qdisp = quote_arg(disp)
    items: list[tuple[str, str]] = []
    if header_prefix:
        items.extend(header_prefix)
    count = end - start + 1
    read_line = f"Read offset={start} limit={count}"
    if sec_label:
        omit_before = f"... omitted: section {sec_label}; continue: fmap {qdisp} --section {quote_arg(sec_label)}"
    else:
        omit_before = f"... omitted: {count} lines (L{start}-{end}); continue: fmap {qdisp} --lines {start}-{end}"
    items.append((read_line, omit_before))

    for ln in range(start, end + 1):
        rem_lines = end - ln + 1
        extra_note = f" and {extra_sections} more section(s)" if extra_sections else ""
        marker = (
            f"... omitted: {rem_lines} lines (L{ln}-{end}){extra_note}; "
            f"continue: fmap {qdisp} --lines {ln}-{end}"
        )
        items.append((cut_long_line(lines[ln - 1]), marker))
    return items


def render_sections_body(
    disp: str,
    lines: list[str],
    matched: list[dict],
    max_chars: int,
) -> str:
    qdisp = quote_arg(disp)
    multi = len(matched) > 1
    items: list[tuple[str, str]] = []
    for idx, entry in enumerate(matched):
        rem_after = len(matched) - idx - 1
        prefix: list[tuple[str, str]] = []
        if multi:
            sep_marker = (
                f"... omitted: {len(matched) - idx} section(s); "
                f"continue: fmap {qdisp} --section {quote_arg(entry['path'])}"
            )
            prefix.append((f"=== {entry['path']} ===", sep_marker))
        items.extend(
            build_range_items(
                disp,
                lines,
                entry["start"],
                entry["end"],
                header_prefix=prefix,
                extra_sections=rem_after,
                sec_label=entry["path"] if multi else None,
            )
        )
    return fit_budget(items, max_chars)


def render_locate_body(disp: str, hash12: str, matched: list[dict], max_chars: int) -> str:
    qdisp = quote_arg(disp)
    items: list[tuple[str, str]] = []
    total = len(matched)
    for idx, entry in enumerate(matched):
        count = entry["end"] - entry["start"] + 1
        line_str = f"{hash12} {disp} {entry['path']} Read offset={entry['start']} limit={count}"
        marker = (
            f"... omitted: {total - idx} locations; "
            f"continue: fmap {qdisp} --section {quote_arg(entry['path'])}"
        )
        items.append((line_str, marker))
    return fit_budget(items, max_chars)


def render_grep_body(
    disp: str,
    lines: list[str],
    entries: list[dict],
    pattern: re.Pattern[str],
    scoped_sections: list[dict] | None,
    grep_max: int,
    max_chars: int,
) -> str:
    if scoped_sections:
        line_nums: list[int] = []
        seen: set[int] = set()
        for sec in scoped_sections:
            for ln in range(sec["start"], sec["end"] + 1):
                if ln not in seen:
                    seen.add(ln)
                    line_nums.append(ln)
    else:
        line_nums = list(range(1, len(lines) + 1))

    hits: list[tuple[int, str]] = []
    for ln in line_nums:
        raw_line = lines[ln - 1]
        if pattern.search(raw_line):
            enc = enclosing_entry(entries, ln)
            tag = f"   [{enc['path']}]" if enc is not None else ""
            hits.append((ln, f"{ln}: {cut_preview(raw_line, 200)}{tag}"))

    if not hits:
        return ""

    shown = hits[:grep_max]
    more = len(hits) - len(shown)
    qdisp = quote_arg(disp)
    items: list[tuple[str, str]] = []
    for idx, (ln, text_line) in enumerate(shown):
        rem = len(hits) - idx
        marker = f"... omitted: {rem} matches; continue: fmap {qdisp} --lines {ln}-{len(lines)}"
        items.append((text_line, marker))
    if more > 0:
        last_ln = hits[grep_max][0]
        items.append((
            f"... {more} more",
            f"... omitted: {more} matches; continue: fmap {qdisp} --lines {last_ln}-{len(lines)}",
        ))
    return fit_budget(items, max_chars)


def render_since_body(
    snap: dict | None,
    disp: str,
    kind: str,
    hash12: str,
    since_hash: str,
    lines: list[str],
    entries: list[dict],
    minified_fallback: bool,
    depth_limit: int | None,
    max_chars: int,
) -> str:
    target = since_hash.strip().lower()
    if target == hash12:
        return f"unchanged since {since_hash}"

    if snap is None:
        note = f"no snapshot for {since_hash}; showing outline"
        rem_budget = max(0, max_chars - len(note) - 1)
        outline_body = render_outline_body(
            disp, kind, lines, entries, minified_fallback, depth_limit, rem_budget
        )
        return f"{note}\n{outline_body}" if outline_body else note

    old_sections: dict[str, str] = snap.get("sections", {})
    cur_hashes = compute_section_hashes(lines, entries)
    entry_by_path: dict[str, dict] = {e["path"]: e for e in entries}

    diffs: list[tuple[str, str, dict | None]] = []
    for e in entries:
        p = e["path"]
        if p not in old_sections:
            diffs.append(("new", p, e))
        elif old_sections[p] != cur_hashes[p]:
            diffs.append(("changed", p, e))
    for p in old_sections:
        if p not in entry_by_path:
            diffs.append(("removed", p, None))

    qdisp = quote_arg(disp)
    items: list[tuple[str, str]] = []
    items.append((
        f"changed: {len(diffs)} sections",
        f"... omitted: diff; continue: fmap {qdisp} --lines 1-{max(1, len(lines))}",
    ))

    for idx, (status, qpath, entry) in enumerate(diffs):
        if entry is not None:
            count = entry["end"] - entry["start"] + 1
            line_str = f"{status}  {qpath}  Read offset={entry['start']} limit={count}"
            marker = f"... omitted: {len(diffs) - idx} diff entries; continue: fmap {qdisp} --section {quote_arg(qpath)}"
        else:
            line_str = f"removed  {qpath}"
            marker = f"... omitted: {len(diffs) - idx} diff entries; continue: fmap {qdisp} --lines 1-{max(1, len(lines))}"
        items.append((line_str, marker))

    body_entries = [entry for status, _, entry in diffs if status in ("changed", "new") and entry is not None]
    for idx, entry in enumerate(body_entries):
        rem_after = len(body_entries) - idx - 1
        sep_marker = (
            f"... omitted: {len(body_entries) - idx} changed section(s); "
            f"continue: fmap {qdisp} --section {quote_arg(entry['path'])}"
        )
        items.extend(
            build_range_items(
                disp,
                lines,
                entry["start"],
                entry["end"],
                header_prefix=[(f"=== {entry['path']} ===", sep_marker)],
                extra_sections=rem_after,
                sec_label=entry["path"],
            )
        )
    return fit_budget(items, max_chars)
