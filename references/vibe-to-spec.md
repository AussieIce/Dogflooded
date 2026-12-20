# Vibe-to-Spec Architecture Engine

Convert casual 1-sentence prompts into high-precision execution plans before writing code. Eliminates guesswork, half-wired features, and rework loops.

## 1. Two-Tier Complexity Gate

Match planning ceremony to task blast radius:

| Tier | Scope | Required Plan |
| :--- | :--- | :--- |
| **Tier 1: Tiny Tweak** | Single file, isolated bugfix, style/copy tweak, `<= 30` LOC | **3-line mental plan**: `Target -> Change -> Verify`. Skip formal spec. |
| **Tier 2: Feature / App** | `> 1` file, new data model, new UI view, new API/CLI flow | **15-line Micro-Spec** (below) written before first edit. |

Never over-plan a 5-line fix; never freehand a multi-file feature.

## 2. The 15-Line Micro-Spec Template

Keep the entire spec under 15–20 lines (~200 tokens):

```markdown
### Micro-Spec: <Feature Name>
1. **Outcome & Loop**: <Who does what; what visibly/durably changes in 1–2 lines.>
2. **Data & Boundaries**: <Exact entity types/schema, storage/API contract, single source of truth.>
3. **Vertical File Plan**:
   - `path/a` — <create|edit>: <exact responsibility>
   - `path/b` — <create|edit>: <exact responsibility>
4. **Edge Cases**: <empty | loading | error | invalid input | offline/auth>
5. **Done Criteria**: <exact vibe_verify.py / test / runtime checks + visual checks>
```

### Rules for Each Section
- **Outcome & Loop**: State the core user loop end-to-end (trigger -> action -> feedback -> persisted state). No vague buzzwords ("intuitive", "modern", "robust").
- **Data & Boundaries**: Name exact fields, types, and persistence (`localStorage` key, SQLite table, JSON file, API payload). Eliminate ambiguous shapes before coding.
- **Vertical File Plan**: List ONLY files strictly needed to deliver the slice. No speculative `utils/`, `factories/`, or empty abstraction layers.
- **Edge Cases**: Explicitly handle at least 4 failure/boundary modes (empty state, invalid input, async loading/error, boundary values like `0`, timezone/midnight, or duplicate submit).
- **Done Criteria**: Concrete commands (`vibe_verify.py`, build, unit tests) plus observable behavior checks.

## 3. Worked Example

**Casual Prompt**: *"Build a slick habit tracker with streaks and dark mode."*

```markdown
### Micro-Spec: Habit Tracker (Streaks + Dark Mode)
1. **Outcome & Loop**: User creates daily habits, toggles today's completion with instant streak recalculation, and switches dark/light theme with persistence across reloads.
2. **Data & Boundaries**:
   - `Habit { id: string; name: string; color: AccentKey; completedDates: string[]; createdAt: string }` (`YYYY-MM-DD` local dates)
   - `Theme = "dark" | "light"` | Storage: `localStorage` keys `habits.v1`, `theme.v1` with schema guard on load.
   - Streak logic: pure function `calcStreak(dates, today)` counting contiguous days ending today or yesterday.
3. **Vertical File Plan**:
   - `src/styles/tokens.css` — edit: semantic dark/light CSS variables + `tabular-nums` utility
   - `src/lib/habits.ts` — create: `Habit` type, `calcStreak`, `loadHabits`/`saveHabits` with safe JSON fallback
   - `src/components/HabitRow.tsx` — create: accessible toggle, 7-day dot strip, streak badge, delete action
   - `src/App.tsx` — edit: header summary, add-habit form, filter/empty state, theme toggle
   - `src/lib/habits.test.ts` — create: streak edge cases (today, yesterday grace, gap, timezone date strings)
4. **Edge Cases**: Empty habit list (CTA empty state); blank/duplicate habit name (inline validation); corrupt `localStorage` JSON (reset safely, never crash); midnight rollover; keyboard-only toggle.
5. **Done Criteria**: `vibe_verify.py` passes (typecheck + `habits.test.ts` + build); dark/light contrast `>= 4.5:1`; reload preserves habits and theme.
```

## 4. Anti-Slop Pre-Flight Checklist

Verify all 7 before writing code:
- [ ] **Real wiring only**: Zero placeholder `// TODO`, dead `onClick={() => {}}`, or mocked-out core flows.
- [ ] **Verified dependencies**: Every third-party import confirmed in manifest (`package.json`, `pyproject.toml`, etc.) before use.
- [ ] **Single source of truth**: Derived values (streaks, totals, filtered lists) are computed, not duplicated in mutable state.
- [ ] **Explicit failure states**: Loading, empty, error, and invalid-input paths designed up front—not bolted on after.
- [ ] **Minimal file footprint**: Every planned file directly serves the user loop; zero speculative abstractions.
- [ ] **Existing patterns respected**: Checked repo structure via `vibe_map.py` and neighboring code via `vibe_slice.py` first.
- [ ] **Verifiable exit**: At least one automated check (`vibe_verify.py` / `vibe_run.py`) defined to prove completion.
