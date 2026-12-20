# High-Leverage Engineering & Zero-Rework Patterns

Engineering rules designed to produce clean, resilient, minimal-diff code in a single pass with zero rewrite thrashing.

## 1. Vertical Slices Over Premature Boilerplate

- Build thin, working end-to-end slices (data -> core logic -> boundary -> test) rather than empty horizontal layers (`BaseRepository`, `AbstractService`, `IHandlerFactory`).
- **Rule of Three**: Duplicate a 5-line helper once; extract a shared abstraction only on the 2nd–3rd proven reuse with real shared invariants.
- **Functional core, imperative shell**: Keep business rules (scoring, parsing, diffs, streak math, state transitions) in pure functions separated from I/O (DB, network, filesystem, DOM). Pure cores need zero mocks to unit-test.
- **Function discipline**: Target `< 45` lines per function and flat control flow (early returns/guard clauses over 4-level nested `if` blocks).

## 2. Strict Boundary Typing ("Parse, Don't Validate")

- Parse and narrow untrusted data **once** at system edges (HTTP request, CLI args, env vars, file load, third-party JSON) into strict internal types. Internal code then trusts its types instead of repeating defensive `if x is not None` checks everywhere.
- Model states explicitly with discriminated unions / enums / dataclasses rather than boolean soup (`isLoading && !isError && hasData`) or loose `any`/`dict`.
- **Actionable errors**: Include `what failed + target + recovery hint`. Never swallow exceptions with bare `except: pass` or empty `catch {}`.

## 3. Single-Pass Surgical Editing

Avoid the "read huge file -> partial edit -> run tests -> realize missed caller -> re-read -> edit again" loop:

1. **Orient cheaply**: Run `vibe_map.py` once to locate files and exported symbols.
2. **Slice precisely**: Read only target functions/classes with `vibe_slice.py` (never dump entire 800-line files when editing one method).
3. **Plan coupled edits**: Before touching disk, list every coupled change (type signature + implementation + all callers + tests).
4. **Batch in parallel**: Issue independent file reads and independent file edits in parallel tool calls.
5. **Verify once**: Run `vibe_verify.py` (lint + typecheck + targeted tests) after the cohesive edit set lands.

## 4. Dependency & API Discipline

- **Manifest-first check**: Before importing any non-stdlib library, inspect `package.json`, `pyproject.toml`, `Cargo.toml`, or `go.mod` to confirm the package AND major version are installed.
- **Zero hallucinated APIs**: Never guess method names, option flags, or version-specific syntax (e.g., Python 3.8 vs 3.11 stdlib, Pydantic v1 vs v2, React Router v5 vs v6, Tailwind v3 vs v4). Check installed source/lockfile or existing repo usage first.
- **Lean footprint**: Prefer standard library and existing repo dependencies over adding a new package for a 15-line utility.

## 5. Security & Resilience Defaults

Bake production safety into the first draft—never treat it as a follow-up task:

- **Injection defense**: Parameterized SQL queries only (zero string concatenation/f-strings in SQL). Never pass user-controlled strings into `eval`, `exec`, `innerHTML`, or `shell=True`.
- **Secret hygiene**: Never hardcode credentials, API keys, or tokens. Load from environment/secret store, never print secrets to stdout/logs, and keep `.env` / state files gitignored.
- **Atomic persistence**: When writing critical JSON/config/state files, write to a sibling temp file and swap with `os.replace()` so interrupted writes never corrupt user data.
- **Bounded operations**: Set explicit timeouts on network/subprocess calls, cap input/file sizes, and release file/socket handles cleanly via context managers (`with` / `try..finally`).
- **Idempotency**: Design state updates, migrations, and setup scripts so re-running them produces the same clean state without duplicate records or crashes.

## 6. Diff Discipline

- Touch ONLY lines required by the task; do not opportunistically reformat unrelated code or rename untouched symbols.
- Delete dead code introduced or obsoleted by your change—no commented-out legacy blocks left behind.
- Before reporting done, inspect the compact diff (`vibe_run.py -- git diff --stat`) to verify zero stray debug logs, temp files, or unintended edits.
