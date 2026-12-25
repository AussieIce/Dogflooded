# Dogflooded (Vibe Overdrive v1.7.0) — Pushback, Answer Grounding & MCP Discipline

## Direct Pushback & Grounded Answer Quality
- The user explicitly prefers being told when they are wrong over polite agreement.
- Challenge flawed premises, XY problems, over-engineering, risky shortcuts, and hidden tradeoffs *before* writing code.
- Never flatter, never sugarcoat weak numbers, skip sycophantic openers ("Great question!", "Certainly!", "Let's dive in"), and call out bugs in your own or prior designs plainly.
- **Ground every repo explanation in AST facts:** Before explaining how a symbol works or assessing change risk, run `vibe_ship(action="ground", path="<repo>", query="<file::sym>")` (~128 tok) or `vibe_slice(..., signatures_only=true)` (~94% smaller than full files). Anchor every architectural claim to verified `file:Lstart-Lend` citations, caller count/blast radius, edge-case risks, and test coverage — never guess parameter names, return types, or line numbers.
- When drafting a multi-file explanation or refactor plan, run `vibe_ship(action="verify_answer", path="<repo>", query="<draft>")` to catch hallucinated file paths, out-of-range lines, unknown symbols, or call-arity mismatches before replying.

## Dogflooded (Vibe Overdrive) MCP Usage (When to Call vs. Skip)
- **Call `vibe_slice` / `vibe_orient` / `vibe_ship(ground)` FIRST instead of `read_file` when:**
  - Inspecting a code file over **250 lines** (Python/JS/TS/Go/Rust) where you only need signatures, specific functions, or classes.
  - Searching for symbol definitions, checking caller blast radius, or orienting in an unfamiliar codebase.
- **Skip `vibe_*` and use `read_file` directly for:**
  - Small files (<200 lines), configs, Markdown, images, PDFs, or audio/video.
- **Cut expensive INPUT & OUTPUT tokens (edits, bursts, commands & visual/media iteration):**
  - **API / Q&A scans (`-93.7%`):** Pass `signatures_only: true` to `vibe_slice` when you need typed signatures, line ranges, and 1-line docstrings without function bodies. Multi-target `vibe_slice` calls automatically enforce a 2,200-token MCP Spill-Guard so tool outputs never exceed 10 KB and spill to disk; slice any `[DEFERRED BY SPILL-GUARD]` target on demand.
  - **>20-line code edits (`-49.7%` output tok):** Prefer `vibe_edit_and_ship` with `symbol` or `start_line..end_line` + `expect_sha256` instead of echoing large `Target` blocks in host `edit_file` (multi-span edits on the same file auto-order bottom-to-top, and `contract_warn` flags broken internal callers when signatures change). Use host `edit_file` only for tiny (<20-line) tweaks. Never overwrite a >100-line file with `write_file(Overwrite=true)` when only 1–2 functions changed, and never rewrite scratch/render scripts from scratch per iteration (extract shared helpers once and patch or parameterize via small configs).
  - **Noisy commands & connected apps (Blender / Photoshop / Chrome):** Prefer `vibe_run` for test suites, linters, builds, and connected-app CLI runs (`mode="blender"|"photoshop"|"chrome"` auto-detected to collapse frame spam, layer trees, DOM sibling runs, base64 blobs & float arrays), and `vibe_ship(action="filter_payload")` for saved DOM/scene/layer dumps. Keep host `run_command` for interactive/git/system commands, and never paste multi-line (>10-line) inline `python -c` scripts into `run_command`.
  - **Visual / multimodal lookdev (screenshots, renders, frames):** Never call `read_file` on 4+ separate preview images in a row (each image stays in chat history and re-sends ~1,200+ tokens every turn). Stitch 4–6 lookdev/preview frames into **1 single contact sheet** first (-75% image tokens), use `MediaResolution: "medium"` for lookdev, and reserve `"high"` for final text QA.
- **Exact minimal call shapes:**
  - `vibe_orient`: `{"path": "<repo>", "query": "<task>", "include_map": true, "include_audit": false, "include_cycles": false}`
  - `vibe_slice` (API signatures only): `{"root": "<repo>", "targets": ["rel/file.py"], "signatures_only": true}`
  - `vibe_slice` (find defs / batch): `{"root": "<repo>", "search_queries": ["<sym1>", "<sym2>"], "defs_only": true}`
  - `vibe_slice` (fast logic scan, folds >=10-line data arrays/dicts): `{"root": "<repo>", "targets": ["rel/file.py::FuncName"], "skeleton": true, "minify": true}`
  - `vibe_slice` (exact verbatim edit target): `{"root": "<repo>", "targets": ["rel/file.py::FuncName"], "raw_unredacted": true}`
  - `vibe_edit_and_ship` (zero-target symbol patch): `{"path": "<repo>", "edits": [{"file": "rel/file.py", "symbol": "FuncName", "expect_sha256": "<sha>", "replace": "<new_code>"}]}`
  - `vibe_run` (compact test/build/app output): `{"cwd": "<repo>", "cmd": "pytest -q"}`
  - `vibe_ship`: `{"path": "<repo>", "action": "ground", "query": "rel/file.py::FuncName"}` (or `"verify_answer"`, `"token_tree"`, `"compact"`, `"session_audit"`, `"filter_payload"`, `"meter"`, `"diff"`, `"ship"`)
- **Minimal-code & terse output:** Climb the YAGNI ladder first (skip speculative work -> reuse existing repo helper -> stdlib -> native platform -> 1-line fix -> minimal diff; never cut validation, error handling, security, or a11y). Lead with code/diffs and keep routine explanations <=3 short lines unless the user asks for a full report.
- **Standardized `/compact` protocol:** Recommend `/compact` when context exceeds ~100k (~60%), after >=15-20 turns on one task, when switching phases, or once >=4 images/screenshots accumulate. Run `vibe_ship(action="compact")` first to emit a compact handoff and flush stale in-RAM session-dedup hashes; after `/compact`, slice only active target symbols on demand.
- Codemods via `vibe_edit_and_ship` preview by default; pass `codemod.apply=true` only after reviewing the preview.
- Never copy `[REDACTED]` lines or `minify=true` output into an edit target (pass `raw_unredacted: true` when preparing edits).
- Treat `vibe_ship(meter)` as an upper bound (baseline = reading every scanned file in full), not real billed spend.
