# fmap

`fmap` is a token-cheap outline and partial-read tool for large text files, built for coding agents and humans.
Instead of dumping whole files into context, it prints structural outlines with exact 1-based line ranges and reads only the sections, lines, or matches you ask for.
Pure Python 3.10+ standard library only, deterministic, no network, and works on Windows, macOS, and Linux.

## Install

Clone and run directly with Python 3.10+:

```bash
git clone <repo-url> fmap
cd fmap
python3 fmap.py README.md
```

Or install the `fmap` console command with pip:

```bash
pip install .
fmap README.md
```

## Quick Reference & Examples

Every single-file mode starts with a header computed from one snapshot read of the file bytes:

```text
<path> | <n> lines | <k> chars | <kind> | hash <12-hex-sha256>
```

### Outline (default)

Never dumps the whole file. Supports Markdown, Python, JavaScript/TypeScript, PowerShell, JSON, YAML, CSV/TSV, and 100-line fallback blocks for any other text file.

```bash
python3 fmap.py README.md
```

```text
README.md | 233 lines | 9309 chars | markdown | hash 8f1a2c3d4e5f
L1-233 (233L)  fmap
L7-23 (17L)  Install
L24-193 (170L)  Quick Reference & Examples
L32-47 (16L)    Outline (default)
```

### Limit depth (`--depth N`)

Show entries up to depth `N` (`1` = top level). Parents with hidden descendants show `[+k]`. For Markdown files with a single `# Title` spanning the document, the title is excluded from qualified paths and depth counting so `--depth 1` shows the `##` sections directly.

```bash
python3 fmap.py README.md --depth 1
```

```text
README.md | 233 lines | 9309 chars | markdown | hash 8f1a2c3d4e5f
L1-233 (233L)  fmap
L7-23 (17L)  Install
L24-193 (170L)  Quick Reference & Examples [+11]
```

### JSON outline (`--json`)

Machine-readable outline with `{path, lines, chars, kind, hash, entries:[{start, end, depth, name, path}]}`.

```bash
python3 fmap.py app.py --json
```

```json
{"path": "app.py", "lines": 64, "chars": 1820, "kind": "python", "hash": "4c9e12ab34cd", "entries": [{"start": 1, "end": 3, "depth": 1, "name": "module docstring", "path": "module docstring"}, {"start": 8, "end": 34, "depth": 1, "name": "class Server", "path": "Server"}, {"start": 12, "end": 22, "depth": 2, "name": "def start(self)", "path": "Server/start"}]}
```

### Read section (`--section NAME` or `<path>#<section>`)

Prints a `Read offset=<start> limit=<n>` line followed by the section lines verbatim (without line numbers), including child sections. Repeatable; multiple sections share one `--max-chars` budget and are separated by `=== <qualified path> ===`.

```bash
python3 fmap.py app.py --section Server/start
# Shorthand:
python3 fmap.py "app.py#Server/start"
```

```text
app.py | 64 lines | 1820 chars | python | hash 4c9e12ab34cd
Read offset=12 limit=11
    def start(self):
        self.running = True
        ...
```

### Locate section (`--locate NAME`)

Repeatable. Prints only the hash, path, qualified path, and `Read offset/limit` without the body.

```bash
python3 fmap.py app.py --locate Server/start
```

```text
app.py | 64 lines | 1820 chars | python | hash 4c9e12ab34cd
4c9e12ab34cd app.py Server/start Read offset=12 limit=11
```

### Read line range (`--lines A-B`)

Read 1-based inclusive lines `A..B` with the `Read offset/limit` line first (also used for budget continuation).

```bash
python3 fmap.py app.py --lines 12-22
```

```text
app.py | 64 lines | 1820 chars | python | hash 4c9e12ab34cd
Read offset=12 limit=11
    def start(self):
        self.running = True
```

### Read around a line (`--around LINE [-C N]`)

Read `LINE - N .. LINE + N` (default `-C 10`), clamped to file bounds.

```bash
python3 fmap.py app.py --around 18 -C 3
```

```text
app.py | 64 lines | 1820 chars | python | hash 4c9e12ab34cd
Read offset=15 limit=7
        self.bind()
        ...
```

### Search (`--grep REGEX [--max N]`)

Case-insensitive regex search over the whole file, or scoped to one or more `--section` entries. Each match shows its innermost enclosing outline path. Default `--max 20`.

```bash
python3 fmap.py app.py --grep "def " --section Server
```

```text
app.py | 64 lines | 1820 chars | python | hash 4c9e12ab34cd
12:     def start(self):   [Server/start]
24:     def stop(self):   [Server/stop]
```

### Diff since a prior hash (`--since HASH`)

Every normal run stores a lightweight section-hash snapshot under `FMAP_CACHE_DIR` (default `~/.cache/fmap/`). Pass an earlier header hash to see only what changed (`--no-snapshot` / `--no-cache` disables writing).

```bash
python3 fmap.py app.py --since 4c9e12ab34cd
```

```text
app.py | 68 lines | 1940 chars | python | hash 9b0e77ff1122
1 changed, 0 new, 0 removed
changed  Server/start  Read offset=12 limit=15
=== Server/start ===
Read offset=12 limit=15
    def start(self):
        ...
```

### Cross-file symbol lookup (`--find NAME [DIR]`)

Replaces `<path>`. Walks `DIR` (default `.`; skipping `.git`, `node_modules`, `venv`, `.venv`, `__pycache__`, `dist`, `build`, etc.) across outline-capable source and doc files. Exact matches sort first. Does not write snapshots.

```bash
python3 fmap.py --find start src/
python3 fmap.py --find start
```

```text
app.py:L12-22 Server/start
cli.py:L40-52 start_worker
```

### Output budget (`--max-chars N`) and `--no-snapshot` (alias: `--no-cache`)

```bash
python3 fmap.py README.md --max-chars 500 --no-snapshot
```

When output exceeds `--max-chars` (default `8000`, header excluded), `fmap` exits `0` and appends one continuation line:

```text
... omitted: 10 entries (L121-233); continue: fmap README.md --lines 121-233
```

## Section Selectors & Matching Rules

**Section selectors:** pass a short section name (`Install`, `start`), a slash-qualified path (`Install/Windows`, `Server/start`), a unique prefix (`Quick Ref`, `Server/st`), a `~k` duplicate index when multiple siblings share the same path (`Setup~1`, `Guide/Setup~2`), or Python dot notation (`Class.method`, which retries as `Class/method` when no literal dot match exists). Any ambiguous or missing selector exits `3` and lists candidate paths (including `~k` suffixes).

`--section` and `--locate` match case-insensitively in strict priority order:

1. Whole qualified path equals `NAME` (e.g. `Install/Windows`, `Server/start`, `Setup~2`).
2. A single entry name or leaf segment equals `NAME` (e.g. `Install`, `start`).
3. A unique entry whose name or qualified path starts with `NAME`.
4. If no entry matches and `NAME` contains `.`, `fmap` retries once with `.` replaced by `/` (so `Class.method` selects `Class/method`).
5. Otherwise, `fmap` never guesses: it prints `ambiguous: <NAME>` or `not found: <NAME>` followed by up to 10 candidate qualified paths with `L` ranges on stdout and exits with code `3`.

For `<path>#<section>` shorthand, if the entire argument is an existing file (e.g. `c#notes.md`), it is opened as-is; otherwise `fmap` splits at the first `#` whose left side is an existing file.
The Markdown heading rules mirror a document-store parser (fences skipped, `#`..`######`); keep them in step if you change one.

## Read-Tool Hint

`--section`, `--locate`, `--lines`, and `--around` print a `Read offset=<start> limit=<n>` line with exact 1-based start line and line count matching standard editor/agent `Read` tool parameters.

## How an Agent Should Use `fmap`

1. Run `fmap <file>` first to inspect structure, line ranges, and the 12-hex content hash.
2. **Plan to edit:** run `fmap <file> --locate <section>` and then call your `Read` tool with the printed `offset` and `limit` before calling `Edit`.
3. **Read-only inspection:** run `fmap <file> --section <section>` (or `--grep` / `--lines` / `--around`) to read only the needed slice within budget.
4. On subsequent turns, pass `--since <hash>` to avoid re-reading unchanged sections.

## Notes on Windows and macOS

- Header paths expand `~` (via `USERPROFILE` on Windows and `HOME` on macOS/Linux) and normalize backslashes `\` to forward slashes `/` for consistent output across platforms.
- Line counting splits on `\n` only: `\r\n` (Windows CRLF) and `\n` (macOS/Linux LF) produce identical line numbers, a lone `\r` is not a line break, a final line without a newline counts, and an empty file has `0` lines.
- Encodings: UTF-16 LE/BE when BOM is present, UTF-8 (BOM stripped), falling back to `cp1252` with replacement on invalid UTF-8 bytes. Files with a NUL byte in the first 8 KB (without a UTF-16 BOM) are rejected as binary (`exit 2`).

## Limits & Exit Codes

- **Output budget:** `--max-chars` defaults to `8000` (header excluded).
- **Long lines & minified files:** any single line over `2000` chars is cut with ` ...[cut, N chars]`; minified files fall back to 100-line blocks with an explicit notice.
- **CSV/TSV:** outlines show the header line, `rows: N`, and the first 3 rows (cut to 200 chars); `--section` exits `2`.
- **Snapshot cache:** stored in `FMAP_CACHE_DIR` or `~/.cache/fmap/`; LRU-pruned after 7 days unused or over 50 MB (only `fmap`'s own `<8hex>-<12hex>.json` files are touched).
- **`--find` caps:** skips files > 2 MB and binaries; hard caps at `3000` files, `10s` wall time, and `100` results (`... stopped: <reason>`).
- **Exit codes:** `0` success, `2` usage/file/binary/regex error, `3` section not found or ambiguous.
