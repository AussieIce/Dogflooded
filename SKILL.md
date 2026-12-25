---
name: vibe-overdrive
description: >-
  Dogflooded (Vibe Overdrive) v1.7.0: local zero-dependency MCP server and
  Python/Node code-intelligence toolkit that cuts AI coding tokens and upgrades
  answer accuracy via AST mapping, surgical symbol/signature slicing, MCP
  spill-guard, cross-flag SHA-256 session dedup, zero-target apply+ship with
  caller signature-drift checks, connected-app filtering, and AST answer
  grounding / fact-checking. Use for all coding, Q&A, debugging, refactoring,
  security, UI, and Dogflooded / vibe-overdrive workflows.
---

# Dogflooded (Vibe Overdrive v1.7.0)

Prefer the 6 native **`vibe_*` MCP tools** from the **Dogflooded** (`vibe-overdrive`) MCP server (`vibe_orient`, `vibe_slice`, `vibe_edit_and_ship`, `vibe_generate`, `vibe_run`, `vibe_ship`) for <15ms in-RAM execution and zero shell quoting. CLI fallback: `python "<dogflooded>/scripts/vibe.py" <cmd>` (or set `VIBE_SCRIPTS_DIR`). Works in Antigravity, Claude Code, Claude Desktop, OpenAI Codex, and Cursor — see [resources/external-clients.md](./resources/external-clients.md).

## Non-Negotiable Rules
1. **1-turn orient & AST answer grounding**: Use `vibe_orient` or `vibe_ship(action="token_tree")` to orient; never read 5+ raw files blindly. Before answering "how/why/impact" questions on a symbol, run `vibe_ship(action="ground", query="<file::sym>")` (~128 tok, -99.3%) or `vibe_slice(..., signatures_only=true)` (-93.7%) to anchor every claim to exact `file:Lstart-Lend` citations, typed contracts, callers, edge-case risks, and test coverage. Fact-check complex draft explanations via `vibe_ship(action="verify_answer", query="<draft>")`.
2. **Minimal-code ladder & high-signal answers**: Climb YAGNI first — skip speculative work → reuse existing repo helper → stdlib → native platform feature → 1-line fix → minimal diff (never cut validation, error handling, security, or a11y). Zero sycophantic preamble ("Great question!", "Let's dive in"); lead directly with grounded `file:line` facts, caller blast radius, or minimal diffs, keeping routine replies <=3 short lines unless asked for depth.
3. **Zero-target edits, caller contracts & no full-file rewrites**: For >20-line code edits, prefer `vibe_edit_and_ship` with `symbol` or `start_line..end_line` + `expect_sha256` (~50% fewer output tokens; multi-span line ranges auto-apply bottom-to-top, and `contract_warn` flags broken callers on signature drift). Never overwrite a >100-line file via `write_file(Overwrite=true)` when only 1–2 functions changed, and extract shared helpers instead of rewriting scratch/render scripts per iteration. Use `codemod` (`--include`/`--exclude`/`--files`, atomic `undo`) for cross-file renames.
4. **Slice, signatures, spill-guard, batch visuals & compress connected apps**: For >250L files use `vibe_slice` (`signatures_only=true` for fast API/class scans; `skeleton=true` folds >=10-line data literals; live SHA-256 + cross-flag subsumption dedup skips repeat reads; built-in 2,200-tok Spill-Guard prevents >10 KB MCP disk spills; pass `raw_unredacted=true` before verbatim edits). Stitch 4–6 lookdev/preview images into **1 contact sheet** before calling `read_file` (-75% multimodal bloat). Wrap noisy test/build/Blender/Photoshop/Chrome CLI commands in `vibe_run` (auto-detects `blender`, `photoshop`, `chrome`), or compress saved dumps with `vibe_ship(action="filter_payload")`.
5. **Standardized `/compact` & ship gate**: Trigger `/compact` when context >100k (~60%), >=15–20 turns into a task, switching phases, or >=4 images accumulate. Run `vibe_ship(action="compact")` before `/compact` to emit a tight handoff digest and flush stale in-RAM session-dedup hashes; after `/compact`, slice only active targets on demand. Finish with `vibe_ship` (`"ship"`, `"token_tree"`, `"meter"`, or `"session_audit"`). Log real bugs/invariants via `memory learn|invariant`.
6. **Split tokens by complexity**: On >=4-file or >500L tasks, run `vibe.py split shard <path>` — route `local` ($0) to scripts, `flash_lite`/`flash` shards to subagents, reserve frontier strictly for high-CC/hub/security shards & typed skeletons. See [token-splitting.md](./references/token-splitting.md).

## Unified Commands (`python "$V" <cmd>`)
- **Orient/Graph/Split**: `batch`, `ctx`, `map` (+ Node v24 TS/JS AST), `graph` (`trace|cycles|hotspots`), `slice` (`--signatures --skeleton --minify --with-imports`), `search` (`--defs`), `split` (`shard|compact|experiment`)
- **0-Token Build/Edit**: `apply` (`apply|undo --rollback-on-block`), `codemod` (`rename|strip-debug|replace|undo`), `design` (`--theme obsidian --mode both --out tokens.css`), `scaffold` (`blueprint|test-stub`)
- **Verify/Grounding/Runtime**: `ship`, `ground` (`<sym>` or `--verify "<draft>"`), `audit` (`# vibe-ignore: CWE-XX`), `diff`, `verify`, `run` (`--cmd "..."`), `app-filter`, `session-audit`, `probe` (`<url> --api /health`)
- **Memory/Setup**: `memory`, `state`, `meter`, `handoff`, `doctor`, `setup` (`enable-hooks --profile safe|turbo|strict`, `init-config`)

## Playbooks (Load On Demand — 0 Tok Unused)
[token-splitting.md](./references/token-splitting.md) | [vibe-to-spec.md](./references/vibe-to-spec.md) | [vibe-archetypes.md](./references/vibe-archetypes.md) | [apex-reasoning.md](./references/apex-reasoning.md) | [token-economics.md](./references/token-economics.md) | [ui-craft.md](./references/ui-craft.md) | [architecture-patterns.md](./references/architecture-patterns.md) | [hooks-optional.md](./references/hooks-optional.md)
