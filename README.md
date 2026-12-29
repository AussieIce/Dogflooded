<div align="center">
  <br />
  <img src="https://raw.githubusercontent.com/AussieIce/Dogflooded/main/assets/logo.gif" width="128" height="128" alt="Dogflooded animated 8-bit pixel-art logo" />
  <h1>Dogflooded</h1>
  <p><strong>Zero-dependency local MCP server for 1-turn AST autopilot, intra-function AST branch slicing, BPE-native symbol/signature extraction, SHA-256 &amp; delta read dedup, zero-echo AST mutations, connected-app log filtering, and AST answer grounding across 25+ languages.</strong></p>
  <p>Works with Claude Code · Claude Desktop · Cursor · Windsurf · OpenAI Codex · Gemini CLI · Antigravity · VS Code Copilot · Cline · Roo Code · Zed · OpenCode (Grok / DeepSeek / Local)</p>
  <p>Pairs with <a href="https://github.com/AussieIce/Catflooded"><strong>Catflooded</strong></a> — zero-dependency OSS growth engine, 100-point Repo Auditor &amp; Anti-Slop Linter</p>
  <p>
    <a href="https://pypi.org/project/dogflooded/"><img src="https://img.shields.io/badge/PyPI-v1.9.2-0a84ff?style=flat-square" alt="PyPI v1.9.2" /></a>
    <a href="https://github.com/AussieIce/Dogflooded/actions/workflows/test.yml"><img src="https://img.shields.io/github/actions/workflow/status/AussieIce/Dogflooded/test.yml?style=flat-square&label=tests" alt="Tests" /></a>
    <a href="https://github.com/AussieIce/Dogflooded/blob/main/LICENSE"><img src="https://img.shields.io/badge/license-MIT-34c759?style=flat-square" alt="License: MIT" /></a>
    <a href="#requirements"><img src="https://img.shields.io/badge/python-3.10%2B%20stdlib%20only-1c1c1e?style=flat-square" alt="Python 3.10+" /></a>
    <a href="#quickstart"><img src="https://img.shields.io/badge/MCP-JSON--RPC%202.0-5e5ce6?style=flat-square" alt="MCP Compatible" /></a>
    <a href="https://github.com/AussieIce/Catflooded"><img src="https://img.shields.io/badge/Companion-Catflooded-ff9f0a?style=flat-square" alt="Companion: Catflooded" /></a>
  </p>
  <p>
    <a href="#quickstart">Quickstart</a> &nbsp;·&nbsp;
    <a href="#benchmarks">Benchmarks</a> &nbsp;·&nbsp;
    <a href="#tools">Tools</a> &nbsp;·&nbsp;
    <a href="#comparison">Comparison</a> &nbsp;·&nbsp;
    <a href="#safety--limits">Safety &amp; Limits</a> &nbsp;·&nbsp;
    <a href="#tests">Tests</a> &nbsp;·&nbsp;
    <a href="#companion-project-catflooded">Catflooded</a>
  </p>
  <br />
  <img src="https://raw.githubusercontent.com/AussieIce/Dogflooded/main/assets/demo.svg" width="800" alt="Dogflooded v1.9.2 Terminal Demo" />
</div>

<br />

> [!IMPORTANT]
> **Free & Open Source — Permanently.** If AI helped build it, it stays free. Dogflooded is and will always remain free and open source under the [MIT License](https://github.com/AussieIce/Dogflooded/blob/main/LICENSE). It will never be put behind a paywall, requires no account or subscription, and will never be locked behind a company or third-party platform.

---

## Why Dogflooded

Every extra tool turn re-sends your active conversation history, while whole-file reads, per-line numbering prefixes that break BPE newline+indent merges, full-function edit echoes, and ungrounded symbol guesses waste context and cause avoidable retries.

- **1-Turn Task Autopilot, Traceback Root-Cause Slicer & Targeted Test Router (`v1.8.0`)** — `vibe_orient(..., autopilot=true)` collapses a 4-step pre-edit investigation (`search → slice → caller grep → test lookup`) or a pasted polyglot stack trace into **1 call (`708` `o200k_base` response tokens vs. `1,977` across 4 manual `rg`+window calls, **`-64.2%` tool output** and `4 → 1` turns; **`-75.1%` to `-77.2%` modeled multi-turn session ledger**)**, returning edit-ready slices, `CRASH@L...` line focus, `git diff` WIP hunk boosting, caller usage ripples, recalled rollback pitfalls, and the matched unit-test command.
- **BPE-Native Un-Numbered Slicing, Deep AST X-Ray Skeletons & Intra-Function Branch Focus (`file::Sym?focus`, `v1.8.0`)** — Eliminates per-line `1255| ` prefixes by default on AST symbol slices so tokenizers preserve native `\n    ` single-token indentation merges (**`-82.0%` median verbatim slice** and **`-85.8%` median `skeleton+minify` slice** vs. whole files across all `31/31` repo files `>= 200L`, directly copy-pasteable for edits; opt-in `numbered=true` when line prefixes are needed). For 200–500 line monster functions, `file.py::BigFn?keyword` prunes unrelated AST `if/elif/for/try` branches (**`2,656 → 310` `o200k_base` tokens, `-88.3%` inside a single 288-line function**).
- **Zero-Echo AST Mutations (`sub`, `insert_before`, `insert_after`, `delete_symbol`) & `VibeDSL` v2 (`v1.8.0`)** — Patch, insert, or delete code strictly inside an AST symbol's boundaries across **25+ languages** via `{"symbol": "fn", "sub": [["old", "new"]]}` (`50` `o200k_base` request tokens on a 140-line function vs. `2,272` for `symbol+replace`, **`-97.8%` model tool-call request tokens**) or 1-line `VibeDSL @sub` (`40` `o200k_base` request tokens, **`-98.2%`**), verified to produce byte-identical patches with `<1s` targeted unit-test auto-rollback.
- **Ultra-Lean `1,035`-Token 6-Tool Schema, `46`-Token 1-Line Dedup Receipts & `-92.6%` Post-Edit Delta Dedup (`v1.8.0`)** — All 6 MCP tool definitions serialize to `4,049` bytes (**`1,035` `o200k_base` tokens**, `-47.8%` vs. `v1.7.0`), MCP responses omit vanity telemetry footers, unchanged repeat reads collapse to 1-line receipts (`46` tok, **`-97.3%` median** vs. repeated slice), and post-edit re-slices emit unified `±2`-line hunk deltas (`167` vs. `2,260` tok, **`-92.6%`**).
- **20 Connected-App Token Filters & 12-Agent 1-Command MCP Installer (`v1.9.2`)** — Auto-detects and compresses noisy logs & MCP payloads (even when wrapped inside `python`/`node`/shell scripts!) from **Blender/FFmpeg** (with explicit `[artifacts]` manifest and progress-line error guard), **PyTorch/TensorFlow/tqdm/HuggingFace ML training, Prisma/SQLAlchemy/Drizzle ORM floods, Photoshop/PSD, Chrome/Playwright, Figma, Unity, Unreal Engine, Godot, Roblox Studio, Xcode/Swift, Android/Gradle/logcat, Terraform/OpenTofu, AWS/GCP/Azure Cloud CLI, After Effects/DaVinci Resolve, Vite/Webpack/Next.js, Docker/Kubernetes, SQL/Supabase/BigQuery, Obsidian/Markdown, and GitHub Actions CI** while preserving every error/traceback/segfault/OOM/NaN. Includes `dogflooded-cli setup install-mcp <client> --write` for **12 AI coding agents** (`claude-code`, `claude-desktop`, `cursor`, `windsurf`, `codex`, `gemini-cli`, `antigravity`, `vscode-copilot`, `cline`, `roo-code`, `zed`, `opencode`).
- **25+ Language Polyglot AST & TS/JS/Go/Rust Caller-Drift + Hazard Guard (`v1.8.0`)** — Zero-dependency symbol extraction across Python, TS/TSX, JS/JSX, Rust, Go, Java, Kotlin, C#, C/C++, Swift, Dart, Scala, Ruby, PHP, SQL, GraphQL, Protobuf, Zig, Elixir, Lua/Luau, R, Shell/PowerShell, HTML/Vue/Svelte, CSS/SCSS, and JSON/YAML/TOML, plus `contract_warn` caller arity drift and bug-hazard grounding (`143` `o200k_base` tokens vs. `599` manual `rg`+caller lookup, **`-76.1%`**).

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
<summary><strong>Setup for all 12 AI Coding Agents (Claude, Cursor, Windsurf, Codex, Gemini CLI, Antigravity, VS Code Copilot, Cline, Roo Code, Zed, OpenCode)</strong></summary>

<br />

Print or auto-install the exact MCP config for any of the 12 supported agents in one command:
```bash
dogflooded-cli setup install-mcp --list
dogflooded-cli setup install-mcp cursor --write
dogflooded-cli setup install-mcp opencode --write
```

See [`resources/external-clients.md`](https://github.com/AussieIce/Dogflooded/blob/main/resources/external-clients.md) for copy-paste JSON/TOML configs **plus the short `CLAUDE.md` / `AGENTS.md` / `.cursorrules` routing rule** so your agent automatically uses 1-turn `autopilot`, `vibe_slice`, and symbol-scoped `sub` patches.

**CLI quick commands:**
```bash
python scripts/vibe.py autopilot "fix signature drift check" .
python scripts/vibe.py slice "scripts/vibe_audit.py::_PythonAuditor.visit_Call?subprocess"
python scripts/vibe.py dsl '@sig scripts/vibe_common.py; @ground compute_savings'
python scripts/vibe.py ground path/to/file.py::MyFunc .
python scripts/vibe.py session-audit path/to/transcript.jsonl
```

</details>

---

## Benchmarks

All counts below are exact **`tiktoken` `o200k_base` proxy tokens** produced by `benchmarks/run_bench.py` (zero hard-coded baselines, strict same-task denominators). Each table states the exact **estimand** measured:
- **MCP Wire Schema Overhead:** All 6 tools serialize to `4,049` UTF-8 bytes (**`1,035` `o200k_base` tokens** total, `-47.8%` vs. `v1.7.0`; MCP hosts may cache, transform, or selectively load schemas).

### Tier 1 — Within-Repository Corpus Census (`n = 31` non-test files `>= 200L`, largest AST function per file, `o200k_base`)

*Estimand: Tool Response Tokens (`vibe_slice` output text including wrapper headers).*

| Comparison (Exact Matched Denominator) | Median | Mean | Range (Min .. Max) | Files Improved |
| :--- | ---: | ---: | ---: | ---: |
| Verbatim AST slice vs. whole file *(BPE-native un-numbered)* | **-82.0%** | -76.8% | -30.7% .. -93.5% | **31 / 31** |
| `skeleton+minify` slice vs. whole file *(Deep AST X-Ray)* | **-85.8%** | -80.5% | -38.3% .. -98.6% | **31 / 31** |
| `skeleton+minify` vs. verbatim slice *(same complete symbol)* | **-12.1%** | -20.4% | -2.6% .. -89.4% | **31 / 31** |
| Repeat dedup receipt vs. retransmitting verbatim slice *(incremental)* | **-97.3%** | -96.7% | -88.8% .. -99.0% | **31 / 31** |

*(Default 160-line cap BPE check: `vibe_map.py::_parse_js_ts` `1,288 → 1,062` tok `-17.5%`.)*

### Tier 2A — Executable Task-Matched Baselines (`o200k_base` Tool Response Tokens)

*Every baseline below executes live `rg`-style regex search + windowed line reads on the repository and asserts required-fact / complete-symbol recall.*

| Task & Condition (Required-Fact / Completeness Verified) | Calls | Response Tokens | vs. Whole File(s) | vs. Executable `rg` + Partial Reads |
| :--- | ---: | ---: | ---: | ---: |
| **2-Symbol lookup** (`2,727L`): read both files in full | 2 | 23,440 | baseline | — |
| **2-Symbol lookup**: executable `rg` + `115L` window reads | 4 | 4,279 | -81.7% | baseline |
| **2-Symbol lookup**: Dogflooded `search_queries` + verbatim `slice` | **2** | **1,011** | **-95.7%** | **-76.4% & 2× fewer calls** |
| **2-Symbol lookup**: Dogflooded `search_queries` + `skeleton+minify` | **2** | **949** | **-96.0%** | **-77.8% & 2× fewer calls** |
| **Repeat 2-symbol slice receipt** vs. retransmitting same `847`-tok slice | **1** | **88** | — | **-89.6% vs. repeated slice** |
| **Pre-edit investigation** (`check_signature_drift`): 4-step `rg`+reads vs. **1-call `autopilot=true`** | 4 → **1** | 1,977 → **708** | -96.7% (vs 21,395) | **-64.2% & 4 → 1 turns** |
| **Narrow symbol Q&A** (`compute_savings`): 3-step `rg`+callers vs. **`ground` card** | 3 → **1** | 599 → **143** | -97.4% (vs 5,555) | **-76.1% & 3 → 1 turns** |
| **Post-`/compact` resume** (isolated fixture): `compact` handoff (`131` tok) + active symbol slice | **2** | **1,826** | **-87.1%** (vs 14,153 file) | **0** stale dedup stubs |

### Tier 2B — Surgical Edit Request Payloads (`o200k_base` Model Tool-Call Request Tokens; Byte-Identical Verified)

*Estimand: Serialized JSON / `VibeDSL` tool-call request arguments generated by the model (verified live to produce byte-identical patched files), plus incremental post-edit re-slice response tokens.*

| Function Span | `target+replace` Req | `symbol+replace` Req | **`symbol+sub` Req** | **`VibeDSL @sub` Req** | Post-Edit Full Re-Slice → **Delta Dedup** |
| ---: | ---: | ---: | ---: | ---: | ---: |
| **40 lines** | 1,296 tok | 673 tok (-48.1%) | **51 tok** (**-92.4%** vs `symbol`) | **40 tok** (**-94.1%** vs `symbol`) | 659 → **162 tok (-75.4%)** |
| **140 lines** | 4,496 tok | 2,272 tok (-49.5%) | **50 tok** (**-97.8%** vs `symbol`) | **40 tok** (**-98.2%** vs `symbol`) | 2,260 → **167 tok (-92.6%)** |
| **280 lines** | 8,976 tok | 4,515 tok (-49.7%) | **53 tok** (**-98.8%** vs `symbol`) | **42 tok** (**-99.1%** vs `symbol`) | 2,581 → **164 tok (-93.6%)** |

*(Modeled multi-turn session ledger for 4-turn manual investigation vs. 1-turn `autopilot=true`, including `1,035`-tok MCP schema: `7,751 → 1,770` tok **`-77.2%`** at 0 prior context; `87,751 → 21,770` tok **`-75.2%`** at 20k context; `207,751 → 51,770` tok **`-75.1%`** at 50k context.)*

### Tier 3 — Explicitly Scoped Intra-Function Focus, Structured Fixtures & Budget Controls (`o200k_base`)

| Mechanism / Fixture | Matched Baseline | Dogflooded | Scope & Accounting Note |
| :--- | ---: | ---: | :--- |
| **Intra-function AST branch focus** (`visit_Call?subprocess` vs. full 288L function) | 2,656 tok | **310 tok** | **-88.3%** *(keeps signature, matching AST branches & return inside oversized functions)* |
| **API signature scan** (`vibe_slice(signatures_only=true)` vs. whole server file) | 14,153 tok | **1,031 tok** | **-92.7%** *(when task only needs typed API signatures & line spans)* |
| **Cross-flag SHA-256 subsumption** (receipt vs. unsuppressed 2nd `skeleton+minify` slice) | 1,698 tok | **46 tok** | **-97.3%** *(incremental 1-line repeat receipt; prior verbatim slice remains in context)* |
| **4-symbol Spill-Guard** *(first-response budget control; 3 blocks deferred)* | 5,650 tok (`22.1 KB`) | **1,563 tok** (`5.8 KB`) | Bounds 1st response `<10 KB`; **full 2-call retrieval of all 4 symbols = `5,869` tok** |
| **180-entry lookup-table fixture** (`skeleton+minify` vs. full symbol slice) | 3,861 tok | **94 tok** | **-97.6%** *(best-case data-literal folding; omit when exact table entries are needed)* |
| **Connected-app repetitive fixtures** (Blender 300f / Chrome 120-DOM / Photoshop 80L) | 16,223 / 4,403 / 3,178 | **50 / 129 / 152** | **-99.7% / -97.1% / -95.2%** *(synthetic repetitive logs/base64; errors & warnings retained)* |

**Reproduce all 3 tiers (with optional `tiktoken` `o200k_base` or zero-dep `stdlib:bpe-lex-v3`) in one command:**

```bash
uv run --with tiktoken python benchmarks/run_bench.py --corpus   # Exact o200k_base + 31-file table
python benchmarks/run_bench.py /path/to/your/repo --corpus       # Zero-dep audit on any repository
```

---

## Tools

`vibe_mcp_server.py` exposes **6 ultra-lean MCP tools** (`1,035` `o200k_base` wire tokens across all 6 definitions combined):

| Category | Tool | What It Does |
| :--- | :--- | :--- |
| **Core** | `vibe_orient` | **1-turn `autopilot=true` mission pack** (with auto AST branch focus & traceback slicer), 25-language AST symbol map, ranked context pack, call-graph trace, cycles, hotspots, audit, and `@p1=...` wire compaction |
| **Core** | `vibe_slice` | BPE-native un-numbered symbol slicing (`numbered=true` opt-in), **`file::Sym?focus` intra-function AST branch slicing**, `signatures_only=true`, Deep AST X-Ray `skeleton+minify`, **`<2 ms` in-RAM `defs_only` locator**, **post-edit Incremental Delta Dedup**, **2,200-tok MCP Spill-Guard**, and cross-flag SHA-256 dedup |
| **Core** | `vibe_edit_and_ship` | Atomic multi-file apply/undo (**zero-echo `symbol + sub/insert_before/insert_after/delete_symbol`**, full `symbol` / bottom-to-top `start_line..end_line` edits, `expect_sha256`, **`targeted_tests=true` auto-test gate**, **`contract_warn` caller arity guard**) and dry-run codemods |
| **Core** | `vibe_ship` | Pre-ship verify gate, **`autopilot`**, **`dsl` (`VibeDSL` 1-turn runner)**, **`ground` AST answer card**, **`verify_answer` draft fact-checker**, `compact` handoff + dedup flush, `filter_payload`, `session_audit`, diff, `token_tree`, meter, and AST sharding |
| **Optional** | `vibe_run` | Timeout-protected (`120s`) compressed command runner with stack-trace folding, auto-detected **18 connected-app profiles** (even inside wrapper scripts, UTF-8 & Windows UTF-16LE), `cwd`/`path` support, and localhost smoke probe |
| **Optional** | `vibe_generate` | Deterministic WCAG design tokens, project blueprints, and AST-derived test stubs |

---

## Comparison

Honest tradeoffs against common alternatives:

| Approach | Zero Dependencies | 1-Turn AST Autopilot | Zero-Echo AST Edits | Connected-App Log Filters | Where Alternatives Win |
| :--- | :---: | :---: | :---: | :---: | :--- |
| **Dogflooded (MIT)** | Yes (stdlib) | Yes (25+ languages) | Yes (`symbol + sub` / `VibeDSL`) | Yes (18 apps + wrapper probing) | Best for cutting AI coding token spend and noisy tool logs across any MCP client |
| **Raw `rg` + Whole-File Reads** | Yes (built-in) | No (3–5 turns) | No (re-emits context lines) | No (raw stdout floods context) | Simpler for tiny `<150`-line files, configs, or quick 1-off grep lookups |
| **Cloud / Hosted Indexers** | No (API / account) | Varies (embedding RAG) | No (read-only retrieval) | No | Better for semantic search across massive monorepos with external docs |
| **Catflooded (Companion Repo)** | Yes (stdlib) | N/A (growth engine) | N/A | N/A | Use **Dogflooded** to **build & ship code** with -75% to -98% fewer tokens; use [Catflooded](https://github.com/AussieIce/Catflooded) to **audit & launch** what you built |

---

## Safety & Limits

- **Dry-run by default** — Codemods (`rename`, `strip-debug`, `replace`) preview changes unless `apply=true` is explicitly passed.
- **AST-isolated micro-patches & targeted test rollback** — `symbol + sub` confines edits strictly within the named symbol's AST line span, checks `expect_sha256`, warns on broken internal caller signatures, and rolls back automatically if `--targeted-tests` fails.
- **Process & network boundaries** — `vibe_run` kills timed-out process trees (`120s` default); `vibe_probe` blocks non-local hosts and remote redirects unless `--allow-remote` is set.
- **Honest limits** — Tool-output compression reduces individual request/response payloads rather than already-accumulated conversation history (use `vibe_ship(action="session_audit")` + `/compact` for history bloat); `skeleton=true` and `?focus` fold literals/unrelated branches and `max_lines` abbreviates oversized functions unless raised; Spill-Guard bounds a single response by deferring remaining targets to follow-up calls; static CWE/caller checks are AST/regex heuristics rather than full dynamic taint or theorem provers.

---

## Requirements

- **Python 3.10+** — Standard library only, zero `pip` dependencies (CI-tested on Python 3.10 & 3.12 across Ubuntu and Windows).
- **Node.js 18+** *(optional)* — Native TypeScript/JavaScript AST parsing via `scripts/vibe_ts_ast.mjs` (auto-skips `>2 MB` generated bundles).

## Tests

59 automated unit tests on Ubuntu and Windows CI (`0` failures, `0` skips):

```bash
python -m unittest discover -s tests -v
```

---

## Companion Project: Catflooded

Built something great with **Dogflooded** and ready to ship it to developers? Pair it with **[Catflooded](https://github.com/AussieIce/Catflooded)** — our zero-dependency open-source growth engine and AI agent skill.

| Stage | Tool | What It Handles |
| :--- | :--- | :--- |
| **Build & Ship** | **[Dogflooded](https://github.com/AussieIce/Dogflooded)** | Cut AI coding tokens up to 99%, AST slicing, zero-echo edits, 18 connected-app log filters |
| **Audit & Launch** | **[Catflooded](https://github.com/AussieIce/Catflooded)** | 100-point GitHub Repo Auditor, Live Trend Radar (HN, GitHub, Reddit, Dev.to), Viral Post Deconstructor & Anti-Slop Copy Linter |

```bash
# Try Catflooded in one command (MIT · Python 3.8+ stdlib only · zero API keys)
uvx catflooded --help
# or
pip install catflooded
```
