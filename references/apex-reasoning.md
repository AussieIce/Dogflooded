# Apex Reasoning Protocols (Test-Time Compute & Adversarial Craft)

Four structured reasoning loops that elevate single-pass coding into principal-engineer precision without bloating context.

## 1. 3-Hypothesis Scientific Debugging (Zero Shotgun Patching)

Never patch a symptom on sight. Execute this 6-step loop on every non-trivial bug:
1. **Observe**: Capture exact failing command, exit code, and minimal error line (`vibe_run.py` / `vibe_verify.py`).
2. **Hypothesize**: Write **3 distinct, falsifiable root-cause hypotheses** ranked by probability (H1 > H2 > H3).
3. **Trace**: Run `vibe_graph.py trace <sym>` to inspect 2-hop callers/callees and verify data flow across module boundaries.
4. **Discriminate**: Run **ONE** targeted check (or slice 1 symbol via `vibe_slice.py`) designed to falsify 2 hypotheses at once.
5. **Fix**: Apply the minimal surgical root-cause fix — never silence errors or duplicate state.
6. **Immunize**: Record the permanent lesson via `vibe_memory.py learn "<root cause & prevention>"` + add a regression test.

## 2. 5-Vector Adversarial Critic Gate (Attack Before Shipping)

Before reporting completion, actively try to break your own change across all 5 vectors:

| # | Vector | What to Attack | Primary Tool / Check |
| :- | :--- | :--- | :--- |
| 1 | **Correctness & Edge Cases** | Null/empty/0/negative, Unicode/cp1252, timezone/DST, concurrency, boundary sizes | `vibe_scaffold.py test-stub` + targeted tests |
| 2 | **Blast Radius & Cycles** | Unintended caller breakage, circular imports, orphaned exports, schema drift | `vibe_ship.py` / `vibe_diff.py` / `vibe_graph.py cycles` |
| 3 | **Security & Trust Boundaries** | Untrusted input parsing, missing authz, secret leakage, SQL/shell/path injection | Inspect boundary slices; never raw-interp shell/SQL |
| 4 | **Complexity & Performance** | Hidden O(n^2) loops, god-functions (CC > 15), N+1 queries, redundant disk/net I/O | `vibe_graph.py hotspots` |
| 5 | **Craft & Ergonomics** | UI 4-state coverage (default/loading/empty/error), WCAG AA contrast, crisp CLI/API errors | `vibe_design.py` + error-path smoke check |

**Independent Critic Rule**: On high-stakes changes (auth, billing, data migration, core infra) or **>= 5 modified files**, spawn an independent `flash` or `research` Critic subagent fed **ONLY** `vibe_ship.py` / `vibe_diff.py` output + acceptance criteria. Fresh eyes catch blind spots; fix every real defect before presenting to the user.

## 3. Disjoint Parallel Swarming Protocol

When a build touches **>= 3 independent modules**, fan out safely instead of serializing:
1. **Lock Interfaces First**: Write the shared contract (types, CLI flags, JSON schema, or base helper) in 1 upfront step before spawning workers.
2. **Partition by Disjoint Ownership**: Assign each worker an **exclusive file list** — zero overlapping writes.
3. **Match Tier to Complexity**:
   - `flash_lite`: Bounded mechanical modules, test stubs, docs, config templates.
   - `flash`: Independent feature modules, CLI scripts, UI components with clear specs.
   - `inherit` (Frontier): Core orchestration, subtle concurrency/security, final synthesis.
4. **Minimal Briefings**: Pass only file ownership, interface contract, constraints, and smoke-test command — never paste whole files.
5. **Single Integrated Gate**: After all workers finish, run **one** `vibe_ship.py` pass to verify the combined system, import graph, cycles, and diff.

## 4. Reflexion Loop (Never Make the Same Mistake Twice)

Convert every friction point into permanent institutional memory:
- **Triggers**: Runtime/version mismatch (e.g., Python 3.8 syntax), OS/shell quirk (PowerShell 5.1 vs bash, cp1252 stdio), undocumented API behavior, flaky test assumption, or subtle architecture invariant.
- **Action**: Immediately persist it with:
  - `vibe_memory.py invariant "<hard rule that must never be violated>"` (for strict constraints)
  - `vibe_memory.py learn "<gotcha -> exact workaround>"` (for debugging/integration lessons)
- **Payoff**: `vibe_context.py` automatically surfaces relevant invariants & lessons in every future turn and fresh session — turning one-time pain into zero-cost foresight.

## 5. Escalation Triggers (When to Pause & Think Deeper)

- **2 failed fixes on the same bug** -> STOP patching; re-run Protocol 1 from scratch with fresh hypotheses.
- **Hotspot CC > 15 or new import cycle** -> Refactor seam before adding more logic.
- **Ambiguous irreversible action** (destructive migration, public API break, security policy) -> State exact options & trade-offs in <= 5 lines and confirm.
