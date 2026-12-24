# fmap

In my Claude Code sessions, `Read` produced 15 % of all tool-output text, and a lot of it was a big file read whole for the sake of one function. `fmap` prints the file's structure with exact line ranges first, then hands over only the part you ask for. On this repo's own `parsers.py`, getting one function costs 2,783 characters instead of 20,531.

![Characters read to find one function in parsers.py: whole file 20,531, outline plus section 2,783, outline only 2,005, section alone 778](docs/img/read-size.png)

It is plain Python 3.10+ (standard library only), deterministic, with no network and no model writing summaries. What you get back is the file's own lines.

## Outline, then the one part

```text
$ fmap fmap_lib/parsers.py
fmap_lib/parsers.py | 620 lines | 20531 chars | python | hash 5d234faf01d9
L1-1 (1L)  module docstring
L41-45 (5L)  def clip(s: str, n: int = 80) -> str
L48-51 (4L)  def cut_long_line(line: str, limit: int = LONG_LINE_LIMIT) -> str
...
$ fmap fmap_lib/parsers.py --section match_section
fmap_lib/parsers.py | 620 lines | 20531 chars | python | hash 5d234faf01d9
Read offset=477 limit=16
def match_section(entries: list[dict], query: str) -> tuple[str, dict | list[dict]]:
    """Match a section query against selectable entries.
...
```

The `Read offset=477 limit=16` line is there for agents: paste those two numbers into the editor's `Read` tool and you get the same lines, ready to edit.

## Then keep the hash

```mermaid
flowchart LR
  A["fmap FILE<br/>outline + hash"] --> B["section, lines or grep:<br/>only what you need"]
  B --> C["edit the file"]
  C --> D["--since HASH<br/>only what changed"]
  D --> B
```

Every run stores a hash per section. Later, `--since` shows just the sections that changed. Here I changed one default value in a copy of `parsers.py`:

```text
$ fmap p.py --since 5d234faf01d9
p.py | 620 lines | 20531 chars | python | hash c7ee0001bee7
1 changed, 0 new, 0 removed
changed  cut_preview  Read offset=54 limit=4
=== cut_preview ===
...
```

## Install

```bash
git clone https://github.com/Hydr0neFN/fmap.git
cd fmap
python3 fmap.py README.md      # run it from the clone
pip install .                  # or install the fmap command
```

## Flags

| flag | what you get |
|---|---|
| (none) | outline: Markdown, Python, JavaScript/TypeScript, PowerShell, JSON, YAML, CSV/TSV; other text in 100-line blocks |
| `--depth N`, `--json` | a shallower outline, or a machine-readable one |
| `--section NAME`, or `file#NAME` | that section's lines |
| `--locate NAME` | only the hash, path and `Read offset/limit` |
| `--lines A-B`, `--around LINE -C N` | a line range |
| `--grep REGEX` | case-insensitive matches, each with the section it sits in |
| `--since HASH` | changed, new and removed sections |
| `--find NAME [DIR]` | where a symbol or heading lives, across files |
| `--max-chars N` | output budget, 8000 by default; prints the command that continues |
| `--no-snapshot` | do not write the hash cache |

Two habits are deliberate. It never guesses: an ambiguous or missing name prints candidates and exits 3. And it never dumps a whole file by default.

Selector rules, output examples for each flag, limits and Windows notes are in [docs/reference.md](docs/reference.md). Tests: `pytest` (49 passed on macOS, 2026-12-22).

MIT, see [LICENSE](LICENSE).
