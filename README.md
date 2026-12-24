<div align="center">
  <br />
  <img src="https://raw.githubusercontent.com/AussieIce/Dogflooded/main/assets/logo.gif" width="128" height="128" alt="Dogflooded animated 8-bit pixel-art logo" />
  <h1>Dogflooded</h1>
  <p><strong>Zero-dependency local MCP server for surgical AST slicing, live SHA-256 session dedup, and zero-target symbol edits.</strong></p>
  <p>Works with Claude Code · Claude Desktop · Cursor · OpenAI Codex · Antigravity</p>
  <p>
    <a href="https://pypi.org/project/dogflooded/"><img src="https://img.shields.io/pypi/v/dogflooded?style=flat-square&color=0a84ff&label=PyPI" alt="PyPI" /></a>
    <a href="https://github.com/AussieIce/Dogflooded/actions/workflows/test.yml"><img src="https://img.shields.io/github/actions/workflow/status/AussieIce/Dogflooded/test.yml?style=flat-square&label=tests" alt="Tests" /></a>
    <a href="https://github.com/AussieIce/Dogflooded/blob/main/LICENSE"><img src="https://img.shields.io/badge/license-MIT-34c759?style=flat-square" alt="License: MIT" /></a>
    <a href="#requirements"><img src="https://img.shields.io/badge/python-3.10%2B%20stdlib%20only-1c1c1e?style=flat-square" alt="Python 3.10+" /></a>
    <a href="#quickstart"><img src="https://img.shields.io/badge/MCP-JSON--RPC%202.0-5e5ce6?style=flat-square" alt="MCP Compatible" /></a>
  </p>
  <p>
    <a href="#quickstart">Quickstart</a> &nbsp;·&nbsp;
    <a href="#benchmarks">Benchmarks</a> &nbsp;·&nbsp;
    <a href="#tools">Tools</a> &nbsp;·&nbsp;
    <a href="#safety--limits">Safety &amp; Limits</a> &nbsp;·&nbsp;
    <a href="#tests">Tests</a>
  </p>
  <br />
  <img src="https://raw.githubusercontent.com/AussieIce/Dogflooded/main/assets/demo.svg" width="800" alt="Dogflooded v1.5 Terminal Demo" />
</div>

<br />

> [!IMPORTANT]
> **Free & Open Source — Permanently.** If AI helped build it, it stays free. Dogflooded is and will always remain free and open source under the [MIT License](https://github.com/AussieIce/Dogflooded/blob/main/LICENSE). It will never be put behind a paywall, requires no account or subscription, and will never be locked behind a company or third-party platform.

---

## Why Dogflooded

Most coding agents burn tokens in three predictable places: reading giant data tables inside functions, re-reading unchanged symbols in the same session, and echoing old `target` code in expensive output tokens during edits.

- **Fold data, keep logic (`-95.2%`)** — `vibe_slice(..., skeleton=true, minify=true)` collapses `>=10`-line arrays, dicts, and string literals, drops blank lines, compresses 4-space indentation, and strips line-number padding while preserving 100% of signatures and control flow.
- **Never re-send unchanged code (`-97.9%`)** — Live SHA-256 session deduplication returns a compact 1-line receipt on repeat reads, auto-invalidates the instant a single byte changes on disk, and auto-expires via TTL / `.vibe/.session_epoch`.
- **Stop echoing old code in edits (`-49.7%` output tokens)** — Patch by AST `symbol` or `start_line..end_line`, guarded by the `expect_sha256` hash stamped in every slice header.
- **Audit real session token leaks (`v1.5`)** — `vibe_ship(action="session_audit")` scans Antigravity, Claude Code, or Codex JSONL transcripts to pinpoint multimodal image spam, full-file rewrite churn, `Target` echo waste, and inline shell bloat.
- **Standardized `/compact` handoff (`v1.5.2`)** — `vibe_ship(action="compact")` emits a ~116-token state/git handoff pack and flushes stale in-RAM session-dedup hashes (plus automatic 20-min TTL & `.vibe/.session_epoch` auto-flush) so post-`/compact` slicing cuts full-file re-reads by **-89.8%** with zero stale dedup stubs.
- **Zero dependencies** — Pure Python 3.10+ standard library for Python, Go, and Rust (optional Node.js 18+ for native TypeScript/JavaScript AST). No Docker, no vector DB, no API keys.

---

## Quickstart

### Run with `uvx` (zero install, zero clone)

```bash
uvx dogflooded
```

### Add to Claude Code

```bash
claude mcp add --scope user dogflooded -- uvx dogflooded
```

### Install with `pip`

```bash
pip install dogflooded
dogflooded --version
dogflooded-cli --help
```

<details>
<summary><strong>Setup for Claude Desktop, Cursor, OpenAI Codex &amp; Antigravity</strong></summary>

<br />

See [`resources/external-clients.md`](https://github.com/AussieIce/Dogflooded/blob/main/resources/external-clients.md) for copy-paste JSON/TOML configs **plus the short `CLAUDE.md` / `AGENTS.md` / `.cursorrules` routing rule** so your agent automatically chooses `vibe_slice` on `>250`-line files instead of ignoring lazy MCP tools.

**CLI quick commands:**
```bash
python scripts/vibe.py map .
python scripts/vibe.py slice path/to/file.py::MyFunc --skeleton
python scripts/vibe.py slice path/to/file.py::MyFunc --raw-unredacted
python scripts/vibe.py split experiment . --provider claude
```

</details>

---

## Benchmarks

### Realistic Benchmark (vs. Careful Partial Reads)

**Task:** Locate and inspect `cmd_undo` and `_restore_from_snapshot_data` across `scripts/vibe_apply.py` and `scripts/vibe_codemod.py` (2,488 lines total).

| Approach | Tool Calls | Context Tokens | vs. Full Files | vs. Careful Partial Reads |
| :--- | ---: | ---: | ---: | ---: |
| Reading both files in full | 2 | 23,404 | baseline | — |
| Careful agent (`grep` + 3 manual partial reads, 205 lines) | 4 | 1,946 | -91.7% | baseline |
| **Dogflooded `v1.5.2`** (`search_queries` + `slice --raw-unredacted`) | **2** | **1,440** | **-93.8%** | **-26.0% & 2× fewer round-trips** |
| **Dogflooded `v1.5.2`** (`search_queries` + `slice --skeleton --minify`) | **2** | **1,184** | **-94.9%** | **-39.2% & 2× fewer round-trips** |
| **Dogflooded `v1.5.2`** repeat slice in same session (SHA-256 dedup) | **1** | **111** | **-99.5%** | **-94.3%** (unchanged bytes) |

### Compression Results (180-Entry Data + Logic Module)

| Operation | Baseline | **Dogflooded `v1.5.2`** | Measured Reduction |
| :--- | ---: | ---: | :--- |
| Whole file read | 3,559 tok | — | baseline |
| Single symbol slice (logic scan) | 2,831 tok (full slice) | **135 tok** (`skeleton+minify`) | **-95.2%** vs full slice (**-96.2%** vs file) |
| Repeat symbol slice in same session | 2,831 tok (full slice) | **59 tok** (SHA-256 receipt) | **-97.9%** vs repeat slice |
| Edit tool-call **output** tokens | 5,675 output tok (`target`) | **2,857 output tok** (`symbol`) | **-49.7% expensive output tokens** |

### Standardized `/compact` Handoff Benchmark (`v1.5.2`)

**Task:** Resume work across `vibe_mcp_server.py` + `scripts/vibe_mcp_schemas.py` after `/compact` without hitting stale in-RAM session-dedup stubs.

| Operation | Tokens | Measured Reduction |
| :--- | ---: | :--- |
| Raw full-file re-read after `/compact` | 15,121 tok | baseline |
| **`vibe_ship(action="compact")`** handoff + dedup flush | **116 tok** | **-99.2%** |
| Handoff + on-demand active symbol slice | **1,544 tok** | **-89.8%** (**0** stale dedup stubs) |

**Verify on your own codebase in one command:**

```bash
python benchmarks/run_bench.py                 # Reproduce all three tables above live
python benchmarks/run_bench.py /path/to/repo   # Measure Dogflooded on your own repo
```

<details>
<summary><strong>View live terminal output</strong></summary>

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

</details>

---

## Tools

`vibe_mcp_server.py` (backed by `scripts/vibe_mcp_cache.py` and `scripts/vibe_mcp_schemas.py`) exposes **6 lean MCP tools** to keep base prompt overhead low:

| Category | Tool | What It Does |
| :--- | :--- | :--- |
| **Core** | `vibe_orient` | AST symbol map, ranked context pack, call-graph trace, cycles, hotspots, heuristic audit, and session SHA-256 dedup |
| **Core** | `vibe_slice` | Multi-symbol / line-range slicing with `skeleton=true` literal folding, batch `search_queries`, live SHA-256 dedup, and `raw_unredacted=true` |
| **Core** | `vibe_edit_and_ship` | Atomic multi-file apply/undo (including zero-target AST `symbol` / `start_line..end_line` edits with `expect_sha256`) and dry-run codemods |
| **Core** | `vibe_ship` | Pre-ship verify gate (changed-files baseline), semantic diff, `token_tree` repo breakdown, **`compact` handoff + dedup flush**, **`session_audit` transcript leak detector**, meter, and AST sharding |
| **Optional** | `vibe_run` | Timeout-protected (`120s`) compressed command runner with `site-packages`/`node_modules` stack-trace folding and localhost smoke probe |
| **Optional** | `vibe_generate` | Deterministic WCAG design tokens, project blueprints, and AST-derived test stubs |

---

## Safety & Limits

- **Dry-run by default** — Codemods (`rename`, `strip-debug`, `replace`) preview changes unless `apply=true` is explicitly passed.
- **Optimistic edit guards** — Symbol and line-span edits accept `expect_sha256` to abort safely if a file changed on disk.
- **Process & network boundaries** — `vibe_run` kills timed-out process trees (`120s` default); `vibe_probe` blocks non-local hosts and remote redirects unless `--allow-remote` is set.
- **Hot-reloading** — Leaf command modules reload automatically on `mtime_ns` changes without restarting your editor.
- **Output-token discipline** — `rules/AGENTS.md` routes `>20`-line code edits to zero-target `vibe_edit_and_ship`, noisy test/build runs to `vibe_run`, and multi-image lookdev checks to single contact sheets while keeping interactive/git commands on host tools.
- **Honest limits** — CWE/secret checks are regex heuristics (not full taint analysis), the MCP server handles requests synchronously, and code slicing cannot shrink long uncompacted chat history or images (use `vibe_ship(action="session_audit")` + `/compact`).

---

## Requirements

- **Python 3.10+** — Standard library only, zero `pip` dependencies (CI-tested on Python 3.10 & 3.12 across Ubuntu and Windows).
- **Node.js 18+** *(optional)* — Native TypeScript/JavaScript AST parsing via `scripts/vibe_ts_ast.mjs` (auto-skips `>2 MB` generated bundles).

## Tests

33 automated unit tests on Ubuntu and Windows CI:

```bash
python -m unittest discover -s tests -v
```
