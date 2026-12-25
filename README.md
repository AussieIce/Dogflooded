<div align="center">
  <br />
  <img src="https://raw.githubusercontent.com/AussieIce/Dogflooded/main/assets/logo.gif" width="128" height="128" alt="Dogflooded animated 8-bit pixel-art logo" />
  <h1>Dogflooded</h1>
  <p><strong>Zero-dependency local MCP server for 1-turn AST autopilot, surgical symbol/signature slicing, SHA-256 &amp; delta read dedup, symbol-scoped micro-edits, connected-app compression, and AST answer grounding across 25+ languages.</strong></p>
  <p>Works with Claude Code · Claude Desktop · Cursor · OpenAI Codex · Gemini CLI · Antigravity</p>
  <p>
    <a href="https://pypi.org/project/dogflooded/"><img src="https://img.shields.io/badge/PyPI-v1.8.0-0a84ff?style=flat-square" alt="PyPI v1.8.0" /></a>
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
  <img src="https://raw.githubusercontent.com/AussieIce/Dogflooded/main/assets/demo.svg" width="800" alt="Dogflooded v1.8.0 Terminal Demo" />
</div>

<br />

> [!IMPORTANT]
> **Free & Open Source — Permanently.** If AI helped build it, it stays free. Dogflooded is and will always remain free and open source under the [MIT License](https://github.com/AussieIce/Dogflooded/blob/main/LICENSE). It will never be put behind a paywall, requires no account or subscription, and will never be locked behind a company or third-party platform.

---

## Why Dogflooded

Every extra tool turn re-sends your **entire** conversation history, while full-file reads, full-function edit echoes, and ungrounded code guesses burn tokens and degrade task accuracy.

- **1-Turn Task Autopilot, Traceback Root-Cause Slicer & Targeted Test Router (`-74.9%` billed session tokens, `v1.8.0`)** — `vibe_orient(..., autopilot=true)` collapses a 4-turn investigation (`orient → search → slice → ground → find tests`) or a pasted polyglot stack trace into **one `<50 ms` call (~1,083 tok vs 42,610 raw, `-97.5%`)** with edit-ready slices, `CRASH@L...` line focus, `git diff` WIP hunk boosting, caller usage ripples, recalled rollback pitfalls, and the exact fast unit-test command — saving **~152,117 billed session tokens** on a 50k-token chat.
- **Zero-Echo AST Mutations (`sub`, `insert_before`, `insert_after`, `delete_symbol`) & `VibeDSL` v2 (`-98.5%` output tok, `v1.8.0`)** — Patch, insert, or delete code strictly inside an AST symbol's boundaries across **25+ languages** via `{"symbol": "fn", "sub": [["old", "new"]]}` (`36` out tok), `insert_before`/`insert_after`, `delete_symbol: true`, or 1-line `VibeDSL` (`@sub`, `@before`, `@after`, `@del_sym`, `@trace_err`) in **24 output tokens** instead of echoing 1,596 tokens of full function body, with `<1s` targeted unit-test auto-rollback and `.vibe/AUTO_PITFALLS.jsonl` self-immunization.
- **Post-Edit Incremental Delta Dedup (`-91.5%`) & Global 6-Tool MCP Spill-Shield (`v1.8.0`)** — Re-slicing a modified function emits only `±2` changed hunk lines (`[DELTA FROM PREVIOUS SLICE]`), while the 9,400-byte Global MCP Spill-Shield applies lossless `@p1=...` wire compaction and safe line caps across all 6 MCP tools so responses never trigger `>10 KB` host disk spills.
- **25+ Language Polyglot AST & TS/JS/Go/Rust Caller-Drift + Hazard Guard (`v1.8.0`)** — Zero-dependency symbol extraction across Python, TS/TSX, JS/JSX, Rust, Go, Java, Kotlin, C#, C/C++, Swift, Dart, Scala, Ruby, PHP, SQL, GraphQL, Protobuf, Zig, Elixir, Lua/Luau, R, Shell/PowerShell, HTML/Vue/Svelte, CSS/SCSS, and JSON/YAML/TOML, plus polyglot `contract_warn` caller arity drift and bug-hazard grounding (`JSON.parse` without `try/catch`, `any` escapes, `.unwrap()` panics, ignored Go errors).
- **AST Answer Grounding, Fact-Checking & Caller-Contract Guard (`-99.3%`, `v1.7.0`)** — `vibe_ship(action="ground")` builds a ~136-token verified AST answer card (`file:Lstart-Lend`, arity, callers, edge-case hazards, test coverage); `verify_answer` catches hallucinated files, lines, and call arities in `<25 ms`; `vibe_edit_and_ship` warns immediately when a signature change breaks internal callers.
- **Scan Typed APIs (`-93.8%`) & MCP Spill-Guard (`0` disk spills)** — `vibe_slice(..., signatures_only=true)` scans 1,300+ line APIs in ~877 tokens, and the 2,200-token Spill-Guard prevents `>10 KB` multi-target MCP disk spills.
- **Connected-App Compression (Blender `-99.6%`, Chrome `-97.0%`, Photoshop `-96.0%`) & `/compact` Handoff (`-99.3%`)** — Built into `vibe_run` and `vibe_ship` with zero external dependencies.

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
<summary><strong>Setup for Claude Desktop, Cursor, OpenAI Codex, Gemini CLI &amp; Antigravity</strong></summary>

<br />

See [`resources/external-clients.md`](https://github.com/AussieIce/Dogflooded/blob/main/resources/external-clients.md) for copy-paste JSON/TOML configs **plus the short `CLAUDE.md` / `AGENTS.md` / `.cursorrules` routing rule** so your agent automatically uses 1-turn `autopilot`, `vibe_slice`, and symbol-scoped `sub` patches.

**CLI quick commands:**
```bash
python scripts/vibe.py autopilot "fix signature drift check" .
python scripts/vibe.py dsl '@sig scripts/vibe_common.py; @ground compute_savings'
python scripts/vibe.py slice path/to/file.py --signatures
python scripts/vibe.py ground path/to/file.py::MyFunc .
python scripts/vibe.py session-audit path/to/transcript.jsonl
```

</details>

---

## Benchmarks

### 1. `v1.8.0` Infinite-Carbon Benchmark (1-Turn Autopilot, Symbol-Sub, Delta Dedup & VibeDSL)

| Operation | Baseline Tokens | **Dogflooded `v1.8.0`** | Measured Reduction |
| :--- | ---: | ---: | :--- |
| Raw 3-file pre-edit reads vs **1-call `vibe_orient(autopilot=true)`** | 42,610 tok | **1,083 tok** | **-97.5%** |
| 4-turn investigation on 50k chat vs **1-turn Autopilot (total billed)** | 203,200 tok | **51,083 tok** | **-74.9%** (**-152,117 tok saved**) |
| 140-line fn surgical edit **OUTPUT** (`symbol+replace` vs **`symbol+sub`**) | 1,596 out tok | **36 out tok** | **-97.7% expensive output tokens** |
| 140-line fn surgical edit **OUTPUT** (`symbol+replace` vs **`VibeDSL @sub`**) | 1,596 out tok | **24 out tok** | **-98.5% expensive output tokens** |
| Post-edit 140-line re-slice vs **Incremental Delta Slice Dedup** | 1,791 tok | **152 tok** | **-91.5%** (`±2` changed lines) |

### 2. Realistic Benchmark (vs. Careful Partial Reads — 2,614 Lines)

| Approach | Tool Calls | Context Tokens | vs. Full Files | vs. Careful Partial Reads |
| :--- | ---: | ---: | ---: | ---: |
| Reading both files in full | 2 | 25,025 | baseline | — |
| Careful agent (`grep` + 3 manual partial reads, 205 lines) | 4 | 1,946 | -92.2% | baseline |
| **Dogflooded `v1.8.0`** (`search_queries` + `slice --raw-unredacted`) | **2** | **1,440** | **-94.2%** | **-26.0% & 2× fewer round-trips** |
| **Dogflooded `v1.8.0`** (`search_queries` + `slice --skeleton --minify`) | **2** | **1,184** | **-95.3%** | **-39.2% & 2× fewer round-trips** |
| **Dogflooded `v1.8.0`** repeat slice in same session (SHA-256 dedup) | **1** | **111** | **-99.6%** | **-94.3%** (unchanged bytes) |

### 3. Carbon-Proof Shield & AST Answer-Grounding Benchmark

| Operation | Baseline Tokens | **Dogflooded `v1.8.0`** | Measured Reduction |
| :--- | ---: | ---: | :--- |
| Whole-file API scan (`vibe_mcp_server.py`) vs **`vibe_slice(signatures_only=true)`** | 14,204 tok | **877 tok** | **-93.8%** |
| 4-symbol burst (`>10 KB` MCP disk-spill) vs **MCP Spill-Guard** | 5,330 tok | **1,465 tok** | **-72.5%** (**0** disk spills) |
| Verbatim slice -> `skeleton+minify` **cross-flag SHA-256 subsumption** | 14,204 tok | **69 tok** | **-99.5%** |
| Raw Q&A file reads vs **`vibe_ship(action="ground")` AST Answer Card** | 19,156 tok | **136 tok** | **-99.3%** |

### 4. Connected-App Compression & Standardized `/compact` Handoff

| Operation / Connected App | Raw Baseline | **Dogflooded `v1.8.0`** | Measured Reduction |
| :--- | ---: | ---: | :--- |
| **Blender** (300-frame render + vertex floats) | 11,350 tok | **47 tok** | **-99.6%** (errors preserved) |
| **Chrome** (120-row DOM/a11y + base64) | 3,621 tok | **108 tok** | **-97.0%** (interactive nodes preserved) |
| **Photoshop** (80-layer PSD + base64 preview) | 3,062 tok | **122 tok** | **-96.0%** (font warnings preserved) |
| **`vibe_ship(action="compact")`** handoff + dedup flush | 17,844 tok | **118 tok** | **-99.3%** (**0** stale dedup stubs) |

**Verify all 6 benchmark tables on your own machine in one command:**

```bash
python benchmarks/run_bench.py                 # Reproduce the full benchmark suite live
python benchmarks/run_bench.py /path/to/repo   # Measure Dogflooded on your own repo
```

---

## Tools

`vibe_mcp_server.py` exposes **6 lean MCP tools** to keep base prompt overhead near zero:

| Category | Tool | What It Does |
| :--- | :--- | :--- |
| **Core** | `vibe_orient` | **1-turn `autopilot=true` mission pack**, 25-language AST symbol map, ranked context pack, call-graph trace, cycles, hotspots, audit, lossless `@p1=...` wire compaction, and session SHA-256 dedup |
| **Core** | `vibe_slice` | Multi-symbol / line-range slicing with `signatures_only=true`, `skeleton=true` literal folding, **post-edit Incremental Delta Dedup**, **2,200-tok MCP Spill-Guard**, cross-flag SHA-256 dedup, and `raw_unredacted=true` |
| **Core** | `vibe_edit_and_ship` | Atomic multi-file apply/undo (**symbol-scoped `sub` micro-patches**, full `symbol` / bottom-to-top `start_line..end_line` edits, `expect_sha256`, **`targeted_tests=true` auto-test gate**, **`contract_warn` caller arity guard**) and dry-run codemods |
| **Core** | `vibe_ship` | Pre-ship verify gate, **`autopilot`**, **`dsl` (`VibeDSL` 1-turn runner)**, **`ground` AST answer card**, **`verify_answer` draft fact-checker**, `compact` handoff + dedup flush, `filter_payload`, `session_audit`, diff, `token_tree`, meter, and AST sharding |
| **Optional** | `vibe_run` | Timeout-protected (`120s`) compressed command runner with stack-trace folding, auto-detected `blender`/`photoshop`/`chrome` profiles, and localhost smoke probe |
| **Optional** | `vibe_generate` | Deterministic WCAG design tokens, project blueprints, and AST-derived test stubs |

---

## Safety & Limits

- **Dry-run by default** — Codemods (`rename`, `strip-debug`, `replace`) preview changes unless `apply=true` is explicitly passed.
- **AST-isolated micro-patches & targeted test rollback** — `symbol + sub` confines edits strictly within the named symbol's AST line span, checks `expect_sha256`, warns on broken internal caller signatures, and rolls back automatically if `--targeted-tests` fails.
- **Process & network boundaries** — `vibe_run` kills timed-out process trees (`120s` default); `vibe_probe` blocks non-local hosts and remote redirects unless `--allow-remote` is set.
- **Honest limits** — CWE/secret checks are regex heuristics (not full taint analysis), non-Python/TS languages use structural AST/block parsers rather than full type-checkers, and code slicing cannot shrink uncompacted chat history or images (use `vibe_ship(action="session_audit")` + `/compact`).

---

## Requirements

- **Python 3.10+** — Standard library only, zero `pip` dependencies (CI-tested on Python 3.10 & 3.12 across Ubuntu and Windows).
- **Node.js 18+** *(optional)* — Native TypeScript/JavaScript AST parsing via `scripts/vibe_ts_ast.mjs` (auto-skips `>2 MB` generated bundles).

## Tests

47 automated unit tests on Ubuntu and Windows CI:

```bash
python -m unittest discover -s tests -v
```
