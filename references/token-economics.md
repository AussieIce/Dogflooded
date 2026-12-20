# The "Infinite Tokens" Playbook (v3 Apex Economics & Routing)

Maximize intelligence per token by replacing multi-turn reads, boilerplate generation, and raw logs with single-shot compressed tools, zero-token generators, and tiered subagent routing.

## 1. The 6 Token Killers & v3 Apex Counters

| # | Token Killer | v3 Apex Counter | Typical Savings |
| :- | :--- | :--- | :--- |
| 1 | **Multi-turn orientation** (tree + grep + memory + git reads) | `vibe_context.py` (1-shot orient + auto-recalled memory/invariants) | **80–93%** |
| 2 | **Blind whole-file reads** (dumping 500–2k lines to trace calls) | `vibe_map.py` + `vibe_graph.py` (call-graph/hotspots) -> `vibe_slice.py` | **75–92%** |
| 3 | **LLM emitting boilerplate/tokens** (CSS themes, CRUD, test stubs) | `vibe_design.py` + `vibe_scaffold.py` (deterministic 0-token gen) | **90–100% out** |
| 4 | **Raw test/build/diff noise** (ANSI spam, 400 passing lines, lockfiles) | `vibe_run.py` + `vibe_ship.py` (1-shot verify + diff + cycle gate) | **85–97%** |
| 5 | **Context rot & re-reading** (losing decisions past 40% context) | `.vibe/STATE.md` + `vibe_state.py handoff` + `vibe_memory.py` | **70–85%** |
| 6 | **Frontier model doing bulk work** (expensive tokens on grep/stubs) | **Tiered Subagent Routing** (`flash_lite` / `flash` / Frontier) | **60–90% cost** |

**Golden Rule**: If a raw file read, command output, or generated boilerplate would exceed **~1,500 tokens (~5,500 chars)**, STOP and route it through `vibe_context.py`, `vibe_slice.py`, `vibe_scaffold.py`, `vibe_design.py`, or `vibe_run.py`.

## 2. Tiered Subagent Routing Matrix

Delegate to the cheapest model tier capable of zero-rework execution:

| Model Tier | Best Used For | Prompting Pattern |
| :--- | :--- | :--- |
| **`flash_lite`** (ultra-fast fan-out) | File triage, log scanning, mechanical migrations, test stubs, doc/config generation | Narrow disjoint files, exact contract, <=10-line output cap. |
| **`flash`** (fast workhorse) | Single-module implementation, unit tests, isolated bugfixes, independent Critic pass | Pass Micro-Spec slice + target paths + `vibe_ship.py` check. |
| **Frontier (`inherit` / `pro`)** | Architecture, 3-Hypothesis debugging, call-graph refactoring, security & final synthesis | Keep context pristine; never dump raw logs or whole files. |

**Briefing Hygiene**: Pass paths, symbol names, contracts, and expected output shape—never paste whole files into subagent prompts.

## 3. Context Ceiling Protocol & Live Dollar Meter

Long contexts suffer quadratic attention cost and recall decay. Reset whenever ANY threshold triggers:
- Context crosses **~40%** (or **~15 tool rounds**).
- Completing one milestone before starting the next.
- Catching yourself re-reading a file already inspected this session.

### 3-Step Clean Reset & Savings Meter
1. **Persist**: Run `vibe_state.py handoff` (writes `<350`-token `.vibe/STATE.md`) and log durable rules via `vibe_memory.py learn` / `invariant`.
2. **Meter real savings**: Run `vibe_state.py meter --price-in 3.00` (optional `--price-out 15.00`) to see tokens saved and exact USD saved across tools.
3. **Compact & resume**: Run `/compact` (or new chat), then orient in 1 call via `vibe_context.py`—zero history replay.

## 4. v3 Apex Token-Budget Targets

| Task Size | Examples | Target Budget | Fast-Path Pipeline |
| :--- | :--- | :--- | :--- |
| **Small Fix** | Bugfix, CLI flag, single-file edit | **`< 3k` tokens** | `vibe_context.py` -> `vibe_graph.py trace` -> `vibe_slice.py` -> edit -> `vibe_ship.py` |
| **Feature** | Multi-file feature + tests + UI | **`< 12k` tokens** | `vibe_context.py` -> Micro-Spec -> `vibe_design.py`/`vibe_scaffold.py` -> `vibe_ship.py` |
| **Full App** | Vertical-slice app + styling + tests | **`< 28k` tokens** | Contract -> parallel disjoint `flash` swarm -> `vibe_ship.py` + Critic pass |

## 5. High-Signal Communication Rules

- Zero filler preamble; lead with action, diff summary, verification pass/fail, and next concrete step.
- Never `cat` full `.vibe/logs/*.log` files into context; slice only the failing window if needed.
- Prefer 1-shot composite tools (`vibe_context.py`, `vibe_ship.py`) over chaining 3–5 separate shell calls.
