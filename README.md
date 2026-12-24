<div align="center">
  <img src="assets/logo.gif" width="128" height="128" alt="Dogflooded animated 8-bit pixel-art logo" />
  <h1>Dogflooded (Vibe Overdrive)</h1>
  <p>
    <a href="https://github.com/AussieIce/Dogflooded/releases"><img src="https://img.shields.io/github/v/release/AussieIce/Dogflooded?color=orange" alt="Release" /></a>
    <a href="https://github.com/AussieIce/Dogflooded/actions/workflows/test.yml"><img src="https://github.com/AussieIce/Dogflooded/actions/workflows/test.yml/badge.svg" alt="Tests" /></a>
    <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-blue.svg" alt="License: MIT" /></a>
    <a href="#requirements"><img src="https://img.shields.io/badge/Python-3.10%2B%20stdlib%20only-green.svg" alt="Python 3.10+" /></a>
    <a href="#quickstart"><img src="https://img.shields.io/badge/MCP-JSON--RPC%202.0-purple.svg" alt="MCP Compatible" /></a>
  </p>
</div>

**Stop paying 5× output tokens to echo old code — and stop re-sending unchanged files into context.**

Local, **zero-dependency** Python 3.10+ MCP server (`v1.3.0`, optional Node.js for TS/JS AST) for surgical AST slicing, data-literal folding (`-94.5%`), live SHA-256 session read dedup (`-97.5%`), and zero-target symbol edits (`-49.7%` output tokens).

Works with **Antigravity**, **Claude Code**, **Claude Desktop**, **OpenAI Codex CLI**, and **Cursor**.

![Dogflooded v1.3.0 Terminal Demo](assets/demo.svg)

> [!IMPORTANT]
> **Free & Open Source — Permanently.** If AI helped build it, it stays free. Dogflooded is and will always remain free and open source under the [MIT License](LICENSE). It will never be put behind a paywall, requires no account or subscription, and will never be locked behind a company or third-party platform. If any site charges money or requires sign-up to access Dogflooded, it is not affiliated with this project.

---

## Realistic Benchmark (Not a Full-Repo Strawman)

**Task:** Locate and inspect `cmd_undo` and `_restore_from_snapshot_data` across `scripts/vibe_apply.py` and `scripts/vibe_codemod.py` (2,488 lines total in this repo).

| Approach | Tool Calls | Context Tokens | vs. Full Files | vs. Careful Partial Reads |
| :--- | ---: | ---: | ---: | ---: |
| Reading both files in full | 2 | 23,404 | baseline | — |
| Careful agent (`grep` + 3 manual line-range reads, 205 lines) | 4 | 1,946 | -91.7% | baseline |
| **Dogflooded `v1.3`** (`search_queries` + `slice --raw-unredacted`) | **2** | **1,440** | **-93.8%** | **-26.0% & 2× fewer round-trips** |
| **Dogflooded `v1.3`** (`search_queries` + `slice --skeleton --minify`) | **2** | **1,361** | **-94.2%** | **-30.1% & 2× fewer round-trips** |
| **Dogflooded `v1.3`** repeat slice in same session (live SHA-256 dedup) | **1** | **138** | **-99.4%** | **-92.9%** (unchanged bytes) |

> **What this actually saves:** Against a naive agent that reads whole files, savings are large (~80–95%). Against a careful agent already using grep, partial reads, and prompt caching, the main wins are **fewer tool round-trips**, **exact AST boundaries**, **data-literal folding**, **session-level deduplication**, and **eliminating `target` echoing in edit output tokens**.

### v1.3.0 Compression Results (180-Entry Data + Logic Module)

Measured on a 3,559-token Python module with a 180-entry embedded lookup table and control flow (`scripts/vibe_slice.py`, `vibe_mcp_server.py`, `scripts/vibe_apply.py`):

| Operation | Baseline | **`v1.3.0`** | Measured Reduction |
| :--- | ---: | ---: | :--- |
| Whole file read | 3,559 tok | — | baseline |
| Single symbol slice (logic scan) | 2,831 tok (full slice) | **156 tok** (`skeleton=true, minify=true`) | **-94.5%** vs full slice (**-95.6%** vs file) |
| Repeat symbol slice in same session (unchanged) | 2,831 tok (full slice) | **72 tok** (live SHA-256 dedup receipt) | **-97.5%** vs repeat slice (auto-invalidates on 1-byte edit) |
| Edit tool-call **output** tokens (`target` vs `symbol`) | 5,675 output tok | **2,857 output tok** (`symbol` + `expect_sha256`) | **-49.7% expensive output tokens** |

**Reproduce these numbers yourself (or benchmark your own repo) in 1 command:**
```bash
python benchmarks/run_bench.py                 # Reproduce both README tables live
python benchmarks/run_bench.py /path/to/repo   # Measure Dogflooded on your own codebase
```

### Real Output Example (`v1.3.0`)

```console
$ python scripts/vibe.py slice vibe_mcp_server.py::_resolve_scripts_dir --raw-unredacted --no-telemetry

=== vibe_mcp_server.py::_resolve_scripts_dir [L38-55 | sha256=ce68a6a9df01] ===
  36| # ---------------------------------------------------------------------------
  37|
  38| def _resolve_scripts_dir() -> Path:
  39|     env_dir = os.environ.get("VIBE_SCRIPTS_DIR", "").strip()
  40|     if env_dir:
  41|         p = Path(env_dir).expanduser()
  42|         if p.is_dir():
  43|             return p
  44|     here = Path(__file__).resolve().parent
  45|     candidates = [
  46|         here / "scripts",
  47|         Path.home() / ".gemini" / "config" / "skills" / "vibe-overdrive" / "scripts",
  48|         Path.home() / ".claude" / "skills" / "vibe-overdrive" / "scripts",
  49|         Path.home() / ".codex" / "skills" / "vibe-overdrive" / "scripts",
  50|         here.parent.parent / "skills" / "vibe-overdrive" / "scripts",
  51|     ]
  52|     for cand in candidates:
  53|         if cand.is_dir():
  54|             return cand
  55|     return candidates[1]
  56|
  57|
[vibe: ~268 tok vs ~11,217 raw | -97.6% | 1 file(s)]
```

---

## Core Tools vs. Optional Utilities

The MCP server (`vibe_mcp_server.py`, backed by `scripts/vibe_mcp_cache.py` and `scripts/vibe_mcp_schemas.py`) exposes **6 tools** — 4 core code-intelligence/edit tools and 2 optional utilities:

### Core Engine
| Tool | Purpose |
| :--- | :--- |
| `vibe_orient` | AST symbol map, ranked context pack, call-graph trace, circular imports, hotspots, heuristic audit, and live SHA-256 session dedup |
| `vibe_slice` | Surgical multi-symbol / line-range extractor with `skeleton=true` literal folding (`>=10`-line arrays/dicts), batch `search_queries`, live SHA-256 session dedup, and `raw_unredacted=true` verbatim mode |
| `vibe_edit_and_ship` | Atomic multi-file apply/undo (including zero-target AST `symbol` / `start_line`..`end_line` patching with `expect_sha256` guards) and dry-run-by-default codemods (`rename`, `strip-debug`, `replace`) |
| `vibe_ship` | Verification gate (changed-files baseline), Git or Git-free semantic diff, `token_tree` repo breakdown, token meter, session handoff, and AST sharding (`--provider gemini\|claude\|openai`) |

### Optional Utilities
| Tool | Purpose |
| :--- | :--- |
| `vibe_run` | Timeout-protected (`120s` default) compressed command runner with library stack-trace folding (`site-packages` / `node_modules`) and localhost-only HTTP smoke prober |
| `vibe_generate` | Deterministic WCAG design tokens, project blueprints, and AST-derived test stubs |

### Safety Defaults & Known Limits
- **Dry-run codemods:** `rename`, `strip-debug`, and `replace` preview by default unless `apply=true` is explicitly passed.
- **Optimistic edit guards:** Symbol and line-span edits accept `expect_sha256` (printed in every `vibe_slice` header) to abort safely if a file changed on disk.
- **Process safety:** `vibe_run` kills timed-out process trees (`120s` default) and never inherits MCP stdin.
- **Localhost probe guard:** `vibe_probe` blocks non-local hosts and remote redirects unless `--allow-remote` is passed.
- **Hot-reloading:** Leaf command modules automatically reload on `mtime_ns` changes without restarting your IDE.
- **Host approval preserved:** `rules/AGENTS.md` keeps shell commands and file edits on your host agent's built-in approval/sandbox tools.
- **Honest limits:** The CWE audit and secret/injection scrubbers are regex heuristics (not full taint/dataflow analysis), `vibe_mcp_server.py` handles requests synchronously, and code slicing cannot shrink long uncompacted chat history or images.

---

## Requirements

- **Python 3.10+** (standard library only — zero `pip` dependencies; tested in CI on Python 3.10 & 3.12 on Linux and Windows)
- **Node.js 18+** *(optional)* — enables native TypeScript/JavaScript AST parsing via `scripts/vibe_ts_ast.mjs` (auto-skips `>2 MB` generated bundles)

---

## Quickstart

### 1-Command Install (`uvx` or `pip`, zero dependencies)
```bash
# Run MCP server directly without cloning (requires uv):
uvx --from git+https://github.com/AussieIce/Dogflooded dogflooded

# Or install globally with pip / pipx:
pip install git+https://github.com/AussieIce/Dogflooded
dogflooded --version
dogflooded-cli --help
```

### Claude Code
```bash
claude mcp add --scope user dogflooded -- uvx --from git+https://github.com/AussieIce/Dogflooded dogflooded
# Or from a local clone:
claude mcp add --scope user dogflooded -- python "/path/to/Dogflooded/vibe_mcp_server.py"
```

### Claude Desktop / Cursor / OpenAI Codex / Antigravity
See [`resources/external-clients.md`](resources/external-clients.md) for copy-paste configs **and the short `CLAUDE.md` / `AGENTS.md` / `.cursorrules` routing rule** so your agent actually calls `vibe_orient` / `vibe_slice` instead of ignoring lazy MCP tools.

### CLI
```bash
python scripts/vibe.py map .
python scripts/vibe.py slice path/to/file.py::MyFunc --skeleton
python scripts/vibe.py slice path/to/file.py::MyFunc --raw-unredacted
python scripts/vibe.py split experiment . --provider claude
```

---

## Tests

29 automated unit tests (Python 3.10 & 3.12 on Ubuntu and Windows CI):

```bash
python -m unittest discover -s tests -v
```
