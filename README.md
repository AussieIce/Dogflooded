<div align="center">
  <br />
  <img src="https://raw.githubusercontent.com/AussieIce/Dogflooded/main/assets/logo.gif" width="128" height="128" alt="Dogflooded animated 8-bit pixel-art logo" />
  <h1>Dogflooded</h1>
  <p><strong>Zero-dependency local MCP server for surgical AST slicing, live SHA-256 session dedup, zero-target symbol edits, connected-app output compression, and AST answer grounding.</strong></p>
  <p>Works with Claude Code · Claude Desktop · Cursor · OpenAI Codex · Antigravity</p>
  <p>
    <a href="https://pypi.org/project/dogflooded/"><img src="https://img.shields.io/badge/PyPI-v1.7.0-0a84ff?style=flat-square" alt="PyPI v1.7.0" /></a>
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
  <img src="https://raw.githubusercontent.com/AussieIce/Dogflooded/main/assets/demo.svg" width="800" alt="Dogflooded v1.7.0 Terminal Demo" />
</div>

<br />

> [!IMPORTANT]
> **Free & Open Source — Permanently.** If AI helped build it, it stays free. Dogflooded is and will always remain free and open source under the [MIT License](https://github.com/AussieIce/Dogflooded/blob/main/LICENSE). It will never be put behind a paywall, requires no account or subscription, and will never be locked behind a company or third-party platform.

---

## Why Dogflooded

Most coding agents burn tokens and degrade answer quality in four predictable places: reading whole files for API lookups, overflowing 10 KB MCP tool buffers into multi-turn disk spills, echoing old `target` code in edits, and answering codebase questions with guessed signatures or blind caller breakage.

- **Scan typed APIs without bodies (`-93.7%`, `v1.7.0`)** — `vibe_slice(..., signatures_only=true)` extracts exact AST typed signatures, line spans, and 1-line docstrings across an entire 1,200+ line module in **~812 tokens** instead of 12,827.
- **MCP Spill-Guard & Cross-Flag Dedup (`-99.5%`, `v1.7.0`)** — Multi-target `vibe_slice` bursts enforce a 2,200-token Spill-Guard (eliminating `>10 KB` MCP host disk-spill round-trips without poisoning session dedup), while cross-flag SHA-256 subsumption deduplicates `skeleton`/`minify` re-reads of any symbol already in context down to **~69 tokens**.
- **AST Answer Grounding, Fact-Checking & Caller-Contract Guard (`-99.3%`, `v1.7.0`)** — `vibe_ship(action="ground", query="...")` builds a **~128-token** verified AST grounding card (`file:Lstart-Lend` citations, parameter arity contract, internal callers, AST edge-case hazards, test coverage, and repo invariants); `vibe_ship(action="verify_answer")` catches hallucinated files, out-of-range lines, unknown symbols, and call-arity mismatches in `<25 ms`; and `vibe_edit_and_ship` emits automatic `contract_warn` alerts whenever a signature change breaks internal callers.
- **Fold data, keep logic (`-95.2%`)** — `vibe_slice(..., skeleton=true, minify=true)` collapses `>=10`-line arrays, dicts, and string literals, drops blank lines, compresses indentation, and strips line-number padding while preserving 100% of signatures and control flow.
- **Stop echoing old code in edits (`-49.7%` output tokens)** — Patch by AST `symbol` or `start_line..end_line` (auto-ordered bottom-to-top across multi-span edits on the same file), guarded by `expect_sha256`.
- **Connected-App Compression (`v1.6.0` — Blender, Photoshop, Chrome)** — `vibe_run` auto-detects `blender` (**-99.6%**), `photoshop` (**-96.0%**), and `chrome` (**-97.0%**) CLI runs (plus `vibe_ship(action="filter_payload")` for saved dumps) while keeping 100% of errors and warnings.
- **Standardized `/compact` handoff & transcript leak audit** — `vibe_ship(action="compact")` emits a ~117-token state/git handoff and flushes stale dedup hashes; `vibe_ship(action="session_audit")` pinpoints multimodal image spam, full-file rewrite churn, and inline shell bloat.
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

See [`resources/external-clients.md`](https://github.com/AussieIce/Dogflooded/blob/main/resources/external-clients.md) for copy-paste JSON/TOML configs **plus the short `CLAUDE.md` / `AGENTS.md` / `.cursorrules` routing rule** so your agent automatically chooses `vibe_slice` and `vibe_ship(action="ground")` on `>250`-line files instead of reading whole files blindly.

**CLI quick commands:**
```bash
python scripts/vibe.py map .
python scripts/vibe.py slice path/to/file.py --signatures
python scripts/vibe.py slice path/to/file.py::MyFunc --skeleton --minify
python scripts/vibe.py ground path/to/file.py::MyFunc .
python scripts/vibe.py session-audit path/to/transcript.jsonl
```

</details>

---

## Benchmarks

### 1. Realistic Benchmark (vs. Careful Partial Reads)

**Task:** Locate and inspect `cmd_undo` and `_restore_from_snapshot_data` across `scripts/vibe_apply.py` and `scripts/vibe_codemod.py` (2,525 lines total).

| Approach | Tool Calls | Context Tokens | vs. Full Files | vs. Careful Partial Reads |
| :--- | ---: | ---: | ---: | ---: |
| Reading both files in full | 2 | 23,869 | baseline | — |
| Careful agent (`grep` + 3 manual partial reads, 205 lines) | 4 | 1,946 | -91.8% | baseline |
| **Dogflooded `v1.7.0`** (`search_queries` + `slice --raw-unredacted`) | **2** | **1,440** | **-94.0%** | **-26.0% & 2× fewer round-trips** |
| **Dogflooded `v1.7.0`** (`search_queries` + `slice --skeleton --minify`) | **2** | **1,184** | **-95.0%** | **-39.2% & 2× fewer round-trips** |
| **Dogflooded `v1.7.0`** repeat slice in same session (SHA-256 dedup) | **1** | **111** | **-99.5%** | **-94.3%** (unchanged bytes) |

### 2. Compression Results (180-Entry Data + Logic Module)

| Operation | Baseline | **Dogflooded `v1.7.0`** | Measured Reduction |
| :--- | ---: | ---: | :--- |
| Whole file read | 3,559 tok | — | baseline |
| Single symbol slice (logic scan) | 2,831 tok (full slice) | **135 tok** (`skeleton+minify`) | **-95.2%** vs full slice (**-96.2%** vs file) |
| Repeat symbol slice in same session | 2,831 tok (full slice) | **59 tok** (SHA-256 receipt) | **-97.9%** vs repeat slice |
| Edit tool-call **output** tokens | 5,675 output tok (`target`) | **2,857 output tok** (`symbol`) | **-49.7% expensive output tokens** |

### 3. Standardized `/compact` Handoff Benchmark

| Operation | Tokens | Measured Reduction |
| :--- | ---: | :--- |
| Raw full-file re-read after `/compact` | 16,302 tok | baseline |
| **`vibe_ship(action="compact")`** handoff + dedup flush | **117 tok** | **-99.3%** |
| Handoff + on-demand active symbol slice | **1,846 tok** | **-88.7%** (**0** stale dedup stubs) |

### 4. Connected-App Compression Benchmark (Blender, Photoshop, Chrome)

| Connected App / Payload | Raw Tokens | **Dogflooded `v1.7.0`** | Measured Reduction |
| :--- | ---: | ---: | :--- |
| **Blender** (300-frame render + vertex floats) | 11,350 tok | **47 tok** | **-99.6%** (errors preserved) |
| **Photoshop** (80-layer PSD + base64 preview) | 3,062 tok | **122 tok** | **-96.0%** (font warnings preserved) |
| **Chrome** (120-row DOM/a11y + base64) | 3,621 tok | **108 tok** | **-97.0%** (interactive nodes & errors preserved) |

### 5. `v1.7.0` Carbon-Proof Token Shield & AST Answer-Grounding Benchmark

| Operation | Baseline Tokens | **Dogflooded `v1.7.0`** | Measured Reduction |
| :--- | ---: | ---: | :--- |
| Whole-file API scan (`vibe_mcp_server.py`) vs **`vibe_slice(signatures_only=true)`** | 12,827 tok | **812 tok** | **-93.7%** |
| 4-symbol burst (`>10 KB` MCP disk-spill) vs **MCP Spill-Guard** | 4,856 tok | **2,200 tok** | **-54.7%** (**0** disk spills) |
| Verbatim slice -> `skeleton+minify` **cross-flag SHA-256 subsumption** | 12,827 tok | **69 tok** | **-99.5%** |
| Raw Q&A file reads vs **`vibe_ship(action="ground")` AST Answer Card** | 17,723 tok | **128 tok** | **-99.3%** |

**Verify on your own codebase in one command:**

```bash
python benchmarks/run_bench.py                 # Reproduce all five tables above live
python benchmarks/run_bench.py /path/to/repo   # Measure Dogflooded on your own repo
```

---

## Tools

`vibe_mcp_server.py` (backed by `scripts/vibe_mcp_cache.py` and `scripts/vibe_mcp_schemas.py`) exposes **6 lean MCP tools** to keep base prompt overhead low:

| Category | Tool | What It Does |
| :--- | :--- | :--- |
| **Core** | `vibe_orient` | AST symbol map, ranked context pack, call-graph trace, cycles, hotspots, heuristic audit, and session SHA-256 dedup |
| **Core** | `vibe_slice` | Multi-symbol / line-range slicing with **`signatures_only=true`**, `skeleton=true` literal folding, **2,200-tok MCP Spill-Guard**, **cross-flag SHA-256 dedup**, batch `search_queries`, and `raw_unredacted=true` |
| **Core** | `vibe_edit_and_ship` | Atomic multi-file apply/undo (zero-target AST `symbol` / bottom-to-top `start_line..end_line` edits with `expect_sha256`, **automatic `contract_warn` caller signature-drift alerts**) and dry-run codemods |
| **Core** | `vibe_ship` | Pre-ship verify gate, **`ground` AST answer card**, **`verify_answer` draft fact-checker**, `compact` handoff + dedup flush, `filter_payload` (Blender/Photoshop/Chrome), `session_audit`, semantic diff, `token_tree`, meter, and AST sharding |
| **Optional** | `vibe_run` | Timeout-protected (`120s`) compressed command runner with stack-trace folding, auto-detected `blender`/`photoshop`/`chrome` profiles, and localhost smoke probe |
| **Optional** | `vibe_generate` | Deterministic WCAG design tokens, project blueprints, and AST-derived test stubs |

---

## Safety & Limits

- **Dry-run by default** — Codemods (`rename`, `strip-debug`, `replace`) preview changes unless `apply=true` is explicitly passed.
- **Optimistic edit & caller-contract guards** — Symbol and line-span edits accept `expect_sha256` to abort safely if a file changed on disk, auto-sort multi-span line edits bottom-to-top, and warn immediately if a Python signature change breaks internal callers.
- **Process & network boundaries** — `vibe_run` kills timed-out process trees (`120s` default); `vibe_probe` blocks non-local hosts and remote redirects unless `--allow-remote` is set.
- **Hot-reloading** — Leaf command modules reload automatically on `mtime_ns` changes without restarting your editor.
- **Honest limits** — CWE/secret checks are regex heuristics (not full taint analysis), `verify_answer` validates static AST citations/signatures rather than runtime semantics, and code slicing cannot shrink long uncompacted chat history or images (use `vibe_ship(action="session_audit")` + `/compact`).

---

## Requirements

- **Python 3.10+** — Standard library only, zero `pip` dependencies (CI-tested on Python 3.10 & 3.12 across Ubuntu and Windows).
- **Node.js 18+** *(optional)* — Native TypeScript/JavaScript AST parsing via `scripts/vibe_ts_ast.mjs` (auto-skips `>2 MB` generated bundles).

## Tests

38 automated unit tests on Ubuntu and Windows CI:

```bash
python -m unittest discover -s tests -v
```
