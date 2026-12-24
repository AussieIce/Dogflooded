---
name: vibe-overdrive
description: >-
  Dogflooded (Vibe Overdrive): local zero-dependency MCP server and Python/Node
  code-intelligence toolkit that cuts AI coding round-trips and read-token bloat
  via AST mapping, surgical symbol slicing, call-graph tracing, atomic 1-turn
  apply+ship, dry-run codemods, WCAG/blueprint/test scaffolds, 17-class CWE
  audit, secret redaction, prompt-injection tagging, and localhost runtime
  probing. Use for all coding, debugging, refactoring, security, UI, and
  Dogflooded / vibe-overdrive workflows.
---

# Dogflooded (Vibe Overdrive)

Prefer the 6 native **`vibe_*` MCP tools** from the **Dogflooded** (`vibe-overdrive`) MCP server (`vibe_orient`, `vibe_slice`, `vibe_edit_and_ship`, `vibe_generate`, `vibe_run`, `vibe_ship`) for <15ms in-RAM execution and zero shell quoting. CLI fallback: `python "<dogflooded>/scripts/vibe.py" <cmd>` (or set `VIBE_SCRIPTS_DIR`). Works in Antigravity, Claude Code, Claude Desktop, OpenAI Codex, and Cursor — see [resources/external-clients.md](./resources/external-clients.md).

## Non-Negotiable Rules
1. **1-turn orient**: Use `vibe_orient` or `vibe_ship(action="token_tree")` (`vibe.py batch . --pipe "context:<task>" "trace:<sym>:2" "cycles" "audit"`). Never read 5+ raw files blindly.
2. **Split tokens by complexity**: On >=4-file or >500L tasks, run `vibe.py split shard <path>` — route `local` ($0) to scripts, `flash_lite`/`flash` shards to subagents, reserve frontier strictly for high-CC/hub/security shards & typed skeletons. See [token-splitting.md](./references/token-splitting.md).
3. **Zero-target edits & no full-file rewrites**: For >20-line code edits, prefer `vibe_edit_and_ship` with `symbol` or `start_line..end_line` + `expect_sha256` (cuts ~50% output tokens by skipping old `Target` echoes). Never overwrite a >100-line file via `write_file(Overwrite=true)` when only 1–2 functions changed, and extract shared helpers instead of rewriting scratch/render scripts from scratch per iteration. Use `codemod` (`--include`/`--exclude`/`--files`, atomic `undo`) for cross-file renames.
4. **Slice, fold, batch visuals & compress noisy commands**: For >250L files use `vibe_slice` (`skeleton=true` folds >=10-line data arrays/dicts; live SHA-256 dedup skips unchanged repeat reads; pass `raw_unredacted=true` before verbatim edits). Stitch 4–6 lookdev/preview images into **1 contact sheet** before calling `read_file` (-75% multimodal context bloat). Wrap noisy test/build commands in `vibe_run` (RTK-style library-frame folding) and never stuff >10-line inline `python -c` scripts into shell commands.
5. **1-shot ship gate, session audit & memory**: Finish with `vibe_ship` (`action="ship"`, `"token_tree"`, or `"session_audit"` on a JSONL transcript to pinpoint image spam, rewrite churn, target echoes, and shell bloat). Log real bugs/invariants via `memory learn|invariant`.

## Unified Commands (`python "$V" <cmd>`)
- **Orient/Graph/Split**: `batch`, `ctx`, `map` (+ Node v24 TS/JS AST), `graph` (`trace|cycles|hotspots`), `slice` (`--minify --with-imports`), `search` (`--defs`), `split` (`shard|compact|experiment`)
- **0-Token Build/Edit**: `apply` (`apply|undo --rollback-on-block`), `codemod` (`rename|strip-debug|replace|undo`), `design` (`--theme obsidian --mode both --out tokens.css`), `scaffold` (`blueprint|test-stub`)
- **Verify/Security/Runtime**: `ship`, `audit` (`# vibe-ignore: CWE-XX`), `diff`, `verify`, `run` (`--cmd "..."`), `probe` (`<url> --api /health`)
- **Memory/Setup**: `memory`, `state`, `meter`, `handoff`, `doctor`, `setup` (`enable-hooks --profile safe|turbo|strict`, `init-config`)

## Playbooks (Load On Demand — 0 Tok Unused)
[token-splitting.md](./references/token-splitting.md) | [vibe-to-spec.md](./references/vibe-to-spec.md) | [vibe-archetypes.md](./references/vibe-archetypes.md) | [apex-reasoning.md](./references/apex-reasoning.md) | [token-economics.md](./references/token-economics.md) | [ui-craft.md](./references/ui-craft.md) | [architecture-patterns.md](./references/architecture-patterns.md) | [hooks-optional.md](./references/hooks-optional.md)
