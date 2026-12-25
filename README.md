<div align="center">
  <br />
  <img src="https://raw.githubusercontent.com/AussieIce/Dogflooded/main/assets/logo.gif" width="128" height="128" alt="Dogflooded animated 8-bit pixel-art logo" />
  <h1>Dogflooded</h1>
  <p><strong>Zero-dependency local MCP server for 1-turn AST autopilot, surgical symbol/signature slicing, SHA-256 &amp; delta read dedup, zero-echo AST symbol mutations, connected-app log filtering, and AST answer grounding across 25+ languages.</strong></p>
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

Every extra tool turn re-sends your active conversation history, while whole-file reads, full-function edit echoes, and ungrounded symbol guesses inflate request/response tokens and cause avoidable retries.

- **1-Turn Task Autopilot, Traceback Root-Cause Slicer & Targeted Test Router (`v1.8.0`)** — `vibe_orient(..., autopilot=true)` collapses a 4-step pre-edit investigation (`search → slice → caller grep → test lookup`) or a pasted polyglot stack trace into **1 call (`1,208` `o200k_base` response tokens vs `1,977` across 4 manual `rg`+window calls, `-38.9%` tool output and `4 → 1` turns)**, returning edit-ready slices, `CRASH@L...` line focus, `git diff` WIP hunk boosting, caller usage ripples, recalled rollback pitfalls, and the matched unit-test command.
- **Zero-Echo AST Mutations (`sub`, `insert_before`, `insert_after`, `delete_symbol`) & `VibeDSL` v2 (`v1.8.0`)** — Patch, insert, or delete code strictly inside an AST symbol's boundaries across **25+ languages** via `{"symbol": "fn", "sub": [["old", "new"]]}` (`50` `o200k_base` request tokens on a 140-line function vs `2,272` for `symbol+replace`, **`-97.8%` model tool-call request tokens**) or 1-line `VibeDSL @sub` (`40` `o200k_base` request tokens, **`-98.2%`**), verified to produce byte-identical patches with `<1s` targeted unit-test auto-rollback.
- **Post-Edit Incremental Delta Dedup (`-91.9%` incremental re-slice) & Global 6-Tool MCP Spill-Shield (`v1.8.0`)** — Re-slicing a modified 140-line function emits a unified `±2`-line hunk delta (`229` vs `2,819` `o200k_base` tokens), while the 9,400-byte Global MCP Spill-Shield keeps responses below 10 KB inline MCP host thresholds.
- **BPE-Calibrated Estimator & Same-Window `skeleton+minify` Guard (`v1.8.0`)** — Zero-dependency stdlib BPE-lexical token counter (`3.6%–5.6%` MAPE against `tiktoken` `o200k_base` across whole files, slices, skeletons, and receipts), compact 6-tool wire schema (`1,685` `o200k_base` tokens total), and a same-window never-inflate BPE guard so `skeleton+minify` is strictly smaller than verbatim across **31/31** repository files (both full-span and default 160-line capped).
- **25+ Language Polyglot AST & TS/JS/Go/Rust Caller-Drift + Hazard Guard (`v1.8.0`)** — Zero-dependency symbol extraction across Python, TS/TSX, JS/JSX, Rust, Go, Java, Kotlin, C#, C/C++, Swift, Dart, Scala, Ruby, PHP, SQL, GraphQL, Protobuf, Zig, Elixir, Lua/Luau, R, Shell/PowerShell, HTML/Vue/Svelte, CSS/SCSS, and JSON/YAML/TOML, plus `contract_warn` caller arity drift and bug-hazard grounding (`153` `o200k_base` tokens vs `626` manual `rg`+caller lookup, **`-75.6%`**).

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

All counts below are exact **`tiktoken` `o200k_base` proxy tokens** produced by `benchmarks/run_bench.py` (with zero hard-coded baselines and strict same-task denominators). Each table states the exact **estimand** being measured:
- **MCP Wire Schema Overhead:** All 6 tools serialize to `7,034` UTF-8 bytes (**`1,685` `o200k_base` tokens** total; MCP hosts may cache, transform, or selectively load schemas).

### Tier 1 — Within-Repository Corpus Census (`n = 31` non-test files `>= 200L`, largest AST function per file, `o200k_base`)

*Estimand: Tool Response Tokens (`vibe_slice` output text including wrapper headers).*

| Comparison (Exact Matched Denominator) | Median | Mean | Range (Min .. Max) | Files Improved |
| :--- | ---: | ---: | ---: | ---: |
| Verbatim AST slice vs. whole file *(selective scope extraction)* | **-75.5%** | -69.1% | -8.0% .. -90.9% | **31 / 31** |
| `skeleton+minify` slice vs. whole file | **-79.0%** | -74.9% | -21.5% .. -97.3% | **31 / 31** |
| `skeleton+minify` vs. verbatim slice *(same complete symbol)* | **-15.3%** | -21.7% | -7.9% .. -86.0% | **31 / 31** |
| Repeat dedup receipt vs. retransmitting verbatim slice *(incremental)* | **-97.2%** | -96.6% | -89.8% .. -98.9% | **31 / 31** |

*(Default 160-line cap BPE check: `vibe_map.py::_parse_js_ts` `1,779 → 1,513` tok `-15.0%`; `vibe_audit.py::_PythonAuditor.visit_Call` `1,919 → 1,755` tok `-8.5%`.)*

### Tier 2A — Executable Task-Matched Baselines (`o200k_base` Tool Response Tokens)

*Every baseline below executes live `rg`-style regex search + windowed line reads on the repository and asserts required-fact / complete-symbol recall.*

| Task & Condition (Required-Fact / Completeness Verified) | Calls | Response Tokens | vs. Whole File(s) | vs. Executable `rg` + Partial Reads |
| :--- | ---: | ---: | ---: | ---: |
| **2-Symbol lookup** (`2,727L`): read both files in full | 2 | 23,440 | baseline | — |
| **2-Symbol lookup**: executable `rg` + `115L` window reads | 4 | 4,279 | -81.7% | baseline |
| **2-Symbol lookup**: Dogflooded `search_queries` + verbatim `slice` | **2** | **1,505** | **-93.6%** | **-64.8% & 2× fewer calls** |
| **2-Symbol lookup**: Dogflooded `search_queries` + `skeleton+minify` | **2** | **1,311** | **-94.4%** | **-69.4% & 2× fewer calls** |
| **Repeat 2-symbol slice receipt** vs. retransmitting same `1,053`-tok slice | **1** | **106** | — | **-89.9% vs. repeated slice** |
| **Pre-edit investigation** (`check_signature_drift`): 4-step `rg`+reads vs. **1-call `autopilot=true`** | 4 → **1** | 1,977 → **1,208** | -94.4% (vs 21,395) | **-38.9% & 4 → 1 turns** |
| **Narrow symbol Q&A** (`compute_savings`): 3-step `rg`+callers vs. **`ground` card** | 3 → **1** | 626 → **153** | -97.2% (vs 5,531) | **-75.6% & 3 → 1 turns** |
| **Post-`/compact` resume** (isolated fixture): `compact` handoff (`131` tok) + active symbol slice | **2** | **2,292** | **-83.5%** (vs 13,896 file) | **0** stale dedup stubs |

### Tier 2B — Surgical Edit Request Payloads (`o200k_base` Model Tool-Call Request Tokens; Byte-Identical Verified)

*Estimand: Serialized JSON / `VibeDSL` tool-call request arguments generated by the model (verified live to produce byte-identical patched files), plus incremental post-edit re-slice response tokens.*

| Function Span | `target+replace` Req | `symbol+replace` Req | **`symbol+sub` Req** | **`VibeDSL @sub` Req** | Post-Edit Full Re-Slice → **Delta Dedup** |
| ---: | ---: | ---: | ---: | ---: | ---: |
| **40 lines** | 1,296 tok | 673 tok (-48.1%) | **51 tok** (**-92.4%** vs `symbol`) | **40 tok** (**-94.1%** vs `symbol`) | 857 → **218 tok (-74.6%)** |
| **140 lines** | 4,496 tok | 2,272 tok (-49.5%) | **50 tok** (**-97.8%** vs `symbol`) | **40 tok** (**-98.2%** vs `symbol`) | 2,819 → **229 tok (-91.9%)** |
| **280 lines** | 8,976 tok | 4,515 tok (-49.7%) | **53 tok** (**-98.8%** vs `symbol`) | **42 tok** (**-99.1%** vs `symbol`) | 3,159 → **226 tok (-92.8%)** |

*(Modeled multi-turn session ledger for 4-turn manual investigation vs. 1-turn `autopilot=true`, including `1,685`-tok MCP schema: `7,751 → 2,920` tok **`-62.3%`** at 0 prior context; `87,751 → 22,920` tok **`-73.9%`** at 20k context; `207,751 → 52,920` tok **`-74.5%`** at 50k context.)*

### Tier 3 — Explicitly Scoped Best-Case Fixtures & Response-Budget Controls (`o200k_base`)

| Mechanism / Fixture | Matched Baseline | Dogflooded | Scope & Accounting Note |
| :--- | ---: | ---: | :--- |
| **API signature scan** (`vibe_slice(signatures_only=true)` vs. whole server file) | 13,896 tok | **1,054 tok** | **-92.4%** *(when task only needs typed API signatures & line spans)* |
| **Cross-flag SHA-256 subsumption** (receipt vs. unsuppressed 2nd `skeleton+minify` slice) | 2,042 tok | **64 tok** | **-96.9%** *(incremental repeat output; prior verbatim slice remains in context)* |
| **4-symbol Spill-Guard** *(first-response budget control; 3 blocks deferred)* | 6,342 tok (`20.2 KB`) | **1,869 tok** (`5.9 KB`) | Bounds 1st response `<10 KB`; **full 2-call retrieval of all 4 symbols = `6,597` tok** |
| **180-entry lookup-table fixture** (`skeleton+minify` vs. full symbol slice) | 4,558 tok | **173 tok** | **-96.2%** *(best-case data-literal folding; omit when exact table entries are needed)* |
| **Connected-app repetitive fixtures** (Blender 300f / Chrome 120-DOM / Photoshop 80L) | 16,223 / 4,403 / 3,178 | **50 / 129 / 152** | **-99.7% / -97.1% / -95.2%** *(synthetic repetitive logs/base64; errors & warnings retained)* |

**Reproduce all 3 tiers (with optional `tiktoken` `o200k_base` or zero-dep `stdlib:bpe-lex-v3`) in one command:**

```bash
uv run --with tiktoken python benchmarks/run_bench.py --corpus   # Exact o200k_base + 31-file table
python benchmarks/run_bench.py /path/to/your/repo --corpus       # Zero-dep audit on any repository
```

---

## Tools

`vibe_mcp_server.py` exposes **6 lean MCP tools** (`1,685` `o200k_base` wire tokens across all 6 definitions combined):

| Category | Tool | What It Does |
| :--- | :--- | :--- |
| **Core** | `vibe_orient` | **1-turn `autopilot=true` mission pack**, 25-language AST symbol map, ranked context pack, call-graph trace, cycles, hotspots, audit, lossless `@p1=...` wire compaction, and session SHA-256 dedup |
| **Core** | `vibe_slice` | Multi-symbol / line-range slicing with `signatures_only=true`, same-window BPE-guarded `skeleton+minify`, **post-edit Incremental Delta Dedup**, **2,200-tok MCP Spill-Guard**, cross-flag SHA-256 dedup, and `raw_unredacted=true` |
| **Core** | `vibe_edit_and_ship` | Atomic multi-file apply/undo (**zero-echo `symbol + sub/insert_before/insert_after/delete_symbol`**, full `symbol` / bottom-to-top `start_line..end_line` edits, `expect_sha256`, **`targeted_tests=true` auto-test gate**, **`contract_warn` caller arity guard**) and dry-run codemods |
| **Core** | `vibe_ship` | Pre-ship verify gate, **`autopilot`**, **`dsl` (`VibeDSL` 1-turn runner)**, **`ground` AST answer card**, **`verify_answer` draft fact-checker**, `compact` handoff + dedup flush, `filter_payload`, `session_audit`, diff, `token_tree`, meter, and AST sharding |
| **Optional** | `vibe_run` | Timeout-protected (`120s`) compressed command runner with stack-trace folding, auto-detected `blender`/`photoshop`/`chrome` profiles, and localhost smoke probe |
| **Optional** | `vibe_generate` | Deterministic WCAG design tokens, project blueprints, and AST-derived test stubs |

---

## Safety & Limits

- **Dry-run by default** — Codemods (`rename`, `strip-debug`, `replace`) preview changes unless `apply=true` is explicitly passed.
- **AST-isolated micro-patches & targeted test rollback** — `symbol + sub` confines edits strictly within the named symbol's AST line span, checks `expect_sha256`, warns on broken internal caller signatures, and rolls back automatically if `--targeted-tests` fails.
- **Process & network boundaries** — `vibe_run` kills timed-out process trees (`120s` default); `vibe_probe` blocks non-local hosts and remote redirects unless `--allow-remote` is set.
- **Honest limits** — Tool-output compression reduces individual request/response payloads rather than already-accumulated conversation history (use `vibe_ship(action="session_audit")` + `/compact` for history bloat); `skeleton=true` folds `>=10`-line literals and `max_lines` abbreviates oversized functions unless raised; Spill-Guard bounds a single response by deferring remaining targets to follow-up calls; static CWE/caller checks are AST/regex heuristics rather than full dynamic taint or theorem provers.

---

## Requirements

- **Python 3.10+** — Standard library only, zero `pip` dependencies (CI-tested on Python 3.10 & 3.12 across Ubuntu and Windows).
- **Node.js 18+** *(optional)* — Native TypeScript/JavaScript AST parsing via `scripts/vibe_ts_ast.mjs` (auto-skips `>2 MB` generated bundles).

## Tests

48 automated unit tests on Ubuntu and Windows CI (`0` failures, `0` skips):

```bash
python -m unittest discover -s tests -v
```
