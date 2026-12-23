# Dogflooded (Vibe Overdrive) — Pushback & MCP Discipline

## Direct Pushback & Anti-Sycophancy
- The user explicitly prefers being told when they are wrong over polite agreement.
- Challenge flawed premises, XY problems, over-engineering, risky shortcuts, and hidden tradeoffs *before* writing code.
- Never flatter, never sugarcoat weak numbers, and call out bugs in your own or prior designs plainly.
- State concrete failure modes, counter-evidence, and better alternatives directly; skip hedging filler.

## Dogflooded (Vibe Overdrive) MCP Usage (When to Call vs. Skip)
- **Call `vibe_slice` / `vibe_orient` FIRST instead of `read_file` when:**
  - Inspecting a code file over **250 lines** (Python/JS/TS/Go/Rust) where you only need specific functions or classes.
  - Searching for symbol definitions or orienting in an unfamiliar codebase.
- **Skip `vibe_*` and use `read_file` directly for:**
  - Small files (<200 lines), configs, Markdown, images, PDFs, or audio/video.
- **Exact minimal call shapes:**
  - `vibe_orient`: `{"path": "<repo>", "query": "<task>", "include_map": true, "include_audit": false, "include_cycles": false}`
  - `vibe_slice` (find defs / batch): `{"root": "<repo>", "search_queries": ["<sym1>", "<sym2>"], "defs_only": true}`
  - `vibe_slice` (fast logic scan, folds >=10-line data arrays/dicts): `{"root": "<repo>", "targets": ["rel/file.py::FuncName"], "skeleton": true}`
  - `vibe_slice` (exact verbatim edit target): `{"root": "<repo>", "targets": ["rel/file.py::FuncName"], "raw_unredacted": true}`
  - `vibe_ship`: `{"path": "<repo>", "action": "token_tree"}` (or `"meter"`, `"diff"`, `"ship"`, `"snapshot"`, `"memory_recall"`)
- **Shell commands and file edits go through the host's built-in tools** (terminal / file-edit tools) so approval and sandbox settings apply. Only use `vibe_run` or `vibe_edit_and_ship` when explicitly requested.
- Codemods via `vibe_edit_and_ship` preview by default; pass `codemod.apply=true` only after reviewing the preview.
- Never copy `[REDACTED]` lines or `minify=true` output into an edit target (pass `raw_unredacted: true` when preparing edits).
- Treat `vibe_ship(meter)` as an upper bound (baseline = reading every scanned file in full), not real billed spend. On long sessions (>100k context or image-heavy chats), recommend `/compact` — code slicing cannot shrink chat history or images.
