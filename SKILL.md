---
name: vibe-overdrive
description: >-
  Vibe Overdrive v6 (Hardened + Token-Splitting Apex): cuts token spend 90-99%
  via unified `vibe.py` CLI, 1-turn multi-engine batching, AST token-splitting &
  complexity-routed subagent tiering, Node v24 TS/JS AST, semantic+memory
  context packs, atomic 1-turn apply+ship, zero-token WCAG design/app/test
  scaffolds & scoped codemods, 17-class CWE/supply-chain audit, read-boundary
  secret redaction, prompt-injection tagging, and localhost runtime probing.
  Use for all coding, debugging, refactoring, security, UI, and vibe-coding.
---

# Vibe Overdrive v6.1 (Frozen Production Release)

Prefer the 6 native **`vibe_*` MCP tools** from the `vibe-overdrive` MCP server (`vibe_orient`, `vibe_slice`, `vibe_edit_and_ship`, `vibe_generate`, `vibe_run`, `vibe_ship`) for <15ms in-RAM execution and zero shell quoting. CLI fallback: `python "<vibe-overdrive>/scripts/vibe.py" <cmd>` (or set `VIBE_SCRIPTS_DIR`). Works in Antigravity, Claude Code, Claude Desktop, OpenAI Codex, and Cursor — see [resources/external-clients.md](./resources/external-clients.md).

## Non-Negotiable Rules
1. **1-turn orient**: `vibe.py batch . --pipe "context:<task>" "trace:<sym>:2" "cycles" "audit"` (semantic synonyms + trigrams + auto-recalled Reflexion lessons). Never read 5+ raw files.
2. **Split tokens by complexity**: On >=4-file or >500L tasks, run `vibe.py split shard <path>` — route `local` ($0) to scripts, `flash_lite`/`flash` shards to subagents, reserve frontier strictly for high-CC/hub/security shards & typed skeletons. See [token-splitting.md](./references/token-splitting.md).
3. **Zero-token writes & 1-turn apply+ship**: Use `design`, `scaffold`, `codemod` (`--include`/`--exclude`/`--files`, atomic `undo`), and `apply` (`--spec <json|-> --rollback-on-block` edits + verifies in **ONE turn**).
4. **Slice, probe & compress**: For >150L files use `slice` (omit `--minify` on lines you will edit verbatim; `--minify` marks gaps with `... (N omitted)`, keeps `# WARNING`/`# INVARIANT`, auto-redacts secrets & tags injections). Wrap noisy commands in `run`; smoke-test web/API apps with `probe`.
5. **1-shot ship gate & memory**: Finish with `vibe_ship` / `vibe.py ship .` (verify + Git or Git-free `.vibe/snapshot_baseline.json` symbol diff/blast-radius + 17-class CWE audit + cycles + \$ meter; `--snapshot` refreshes baseline). Log real bugs/invariants via `memory learn|invariant`.

## Unified Commands (`python "$V" <cmd>`)
- **Orient/Graph/Split**: `batch`, `ctx`, `map` (+ Node v24 TS/JS AST), `graph` (`trace|cycles|hotspots`), `slice` (`--minify --with-imports`), `search` (`--defs`), `split` (`shard|compact|experiment`)
- **0-Token Build/Edit**: `apply` (`apply|undo --rollback-on-block`), `codemod` (`rename|strip-debug|replace|undo`), `design` (`--theme obsidian --mode both --out tokens.css`), `scaffold` (`blueprint|test-stub`)
- **Verify/Security/Runtime**: `ship`, `audit` (`# vibe-ignore: CWE-XX`), `diff`, `verify`, `run` (`--cmd "..."`), `probe` (`<url> --api /health`)
- **Memory/Setup**: `memory`, `state`, `meter`, `handoff`, `doctor`, `setup` (`enable-hooks --profile safe|turbo|strict`, `init-config`)

## Playbooks (Load On Demand — 0 Tok Unused)
[token-splitting.md](./references/token-splitting.md) | [vibe-to-spec.md](./references/vibe-to-spec.md) | [vibe-archetypes.md](./references/vibe-archetypes.md) | [apex-reasoning.md](./references/apex-reasoning.md) | [token-economics.md](./references/token-economics.md) | [ui-craft.md](./references/ui-craft.md) | [architecture-patterns.md](./references/architecture-patterns.md) | [hooks-optional.md](./references/hooks-optional.md)
