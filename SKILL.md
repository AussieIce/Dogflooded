---
name: vibe-overdrive
description: >-
  Dogflooded (Vibe Overdrive) v1.8.0: local zero-dependency MCP server and
  25-language AST code-intelligence toolkit that makes frontier models feel
  like infinite tokens via 1-turn Task Autopilot, VibeDSL micro-patches,
  symbol-scoped `sub` edits (-97.8% edit request tok), post-edit delta slice dedup
  (-91.9%), targeted unit-test gates, connected-app filtering, and AST answer
  grounding. Use for all coding, Q&A, debugging, refactoring, security, UI,
  and Dogflooded / vibe-overdrive workflows.
---

# Dogflooded (Vibe Overdrive v1.8.0 — Infinite Carbon Edition)

Prefer the 6 native **`vibe_*` MCP tools** from the **Dogflooded** (`vibe-overdrive`) MCP server (`vibe_orient`, `vibe_slice`, `vibe_edit_and_ship`, `vibe_generate`, `vibe_run`, `vibe_ship`) for <15ms in-RAM execution and zero shell quoting. CLI fallback: `python "<dogflooded>/scripts/vibe.py" <cmd>` (or set `VIBE_SCRIPTS_DIR`). Works in Antigravity, Claude Code, Claude Desktop, OpenAI Codex, and Cursor — see [resources/external-clients.md](./resources/external-clients.md).

## Non-Negotiable Rules
1. **1-Turn Task Autopilot & AST Grounding**: Eliminate 4-turn investigation loops (each extra turn re-sends the entire conversation history!). Call `vibe_orient(path=..., query="<task>", autopilot=true)` (or `vibe_ship(action="autopilot", query="<task>")`) to get edit-ready slices + `sha256` + AST caller contracts + targeted fast-test command in **1 call (708 o200k_base tok vs 1,977 across 4 manual rg+window calls, -64.2% tool I/O, -75.1% to -77.2% modeled session ledger)**. For Q&A on specific symbols, run `vibe_ship(action="ground", query="<file::sym>")` (143 tok, -76.1% vs manual rg+callers) or `vibe_slice(..., signatures_only=true)` (-92.7% vs whole file), or zoom inside 200+ line functions via `vibe_slice(targets=["file.py::BigFn?keyword"])` (-88.3%), and verify complex draft answers via `vibe_ship(action="verify_answer", query="<draft>")`.
2. **Symbol-Scoped Micro-Sub (`-97.8%` edit request tok) & `VibeDSL` (`-98.2%` edit request tok)**: Never echo an entire 100-line function body just to change 1–5 lines inside it! Use `vibe_edit_and_ship` with `{"file": "a.py", "symbol": "Func", "expect_sha256": "...", "sub": [["old_expr", "new_expr"]]}` (`targeted_tests=true` runs matched unit tests in <1s and auto-rolls back on regression), OR batch multi-op inspect + micro-patches in 1 turn via `vibe_ship(action="dsl", query='@sub a.py::Func "old" -> "new"; @verify targeted')`. Never overwrite a >100-line file via `write_file(Overwrite=true)` when only 1–2 functions changed.
3. **Minimal-code ladder & high-signal answers**: Climb YAGNI first — skip speculative work → reuse existing repo helper → stdlib → native platform feature → 1-line fix → minimal diff (never cut validation, error handling, security, or a11y). Zero sycophantic preamble ("Great question!", "Let's dive in"); lead directly with grounded `file:Lstart-Lend` facts, caller blast radius, or minimal diffs (<=3 short lines unless depth is requested).
4. **Slice, delta-dedup, spill-guard, batch visuals & compress connected apps**: For >250L files across 25+ languages (Python, TS/JS, Rust, Go, Java, Kotlin, C#, C/C++, Swift, Dart, Scala, Ruby, PHP, SQL, GraphQL, Proto, Zig, Elixir, R) use `vibe_slice` (`signatures_only=true` for API scans; `skeleton=true` folds >=10-line literals; unchanged repeat reads hit SHA-256 dedup, and post-edit re-reads emit `-91.5%` unified delta hunks; pass `raw_unredacted=true` when full verbatim text is needed). Stitch 4–6 lookdev images into **1 contact sheet** (-75% multimodal bloat). Wrap noisy test/build/Blender/Photoshop/Chrome CLI runs in `vibe_run`.
5. **Standardized `/compact` & ship gate**: Trigger `/compact` when context >100k (~60%), >=15–20 turns into a task, switching phases, or >=4 images accumulate. Run `vibe_ship(action="compact")` first to emit a tight handoff and flush session-dedup caches; after `/compact`, slice only active targets on demand.
6. **Split tokens by complexity**: On >=4-file or >500L tasks, run `vibe.py split shard <path>` — route `local` ($0) to scripts, `flash_lite`/`flash` shards to subagents, reserve frontier strictly for high-CC/hub/security shards. See [token-splitting.md](./references/token-splitting.md).

## Unified Commands (`python "$V" <cmd>`)
- **Autopilot/DSL/Orient**: `autopilot`, `dsl`, `batch`, `ctx`, `map` (25+ langs + Node TS/JS AST), `graph` (`trace|cycles|hotspots`), `slice` (`--signatures --skeleton --minify`), `search` (`--defs`), `split` (`shard|compact|experiment`)
- **0-Token Build/Edit**: `apply` (`symbol+sub`, `--targeted-tests`, `--rollback-on-block`, `undo`), `codemod` (`rename|strip-debug|replace|undo`), `design`, `scaffold` (`blueprint|test-stub`)
- **Verify/Grounding/Runtime**: `ship`, `ground` (`<sym>` or `--verify "<draft>"`), `audit`, `diff`, `verify`, `run`, `app-filter`, `session-audit`, `probe`
- **Memory/Setup**: `memory`, `state`, `meter`, `handoff`, `doctor`, `setup`

## Playbooks (Load On Demand — 0 Tok Unused)
[token-splitting.md](./references/token-splitting.md) | [vibe-to-spec.md](./references/vibe-to-spec.md) | [vibe-archetypes.md](./references/vibe-archetypes.md) | [apex-reasoning.md](./references/apex-reasoning.md) | [token-economics.md](./references/token-economics.md) | [ui-craft.md](./references/ui-craft.md) | [architecture-patterns.md](./references/architecture-patterns.md) | [hooks-optional.md](./references/hooks-optional.md)
