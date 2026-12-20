# Shot-1 Production Blueprints (Vibe-Coding Archetypes)

Pick the matching archetype before writing code. Nail structure, contracts, and polish in Pass 1 with zero rewrite thrashing.

## 1. Full-Stack Web App / SaaS
- **Structure**: Organize by vertical feature slices (`features/<domain>/{schema,service,ui}`) over empty horizontal layers.
- **Design System**: Generate verified tokens to disk first (`vibe_design.py --theme <preset> --mode both --out src/styles/tokens.css`); zero magic hex values.
- **Contracts**: Define schema-first request/response types (Zod/Pydantic/dataclass) at the API boundary; share inferred types with UI forms.
- **Auth & Data Boundary**: Enforce auth/ownership checks server-side on every mutation and scoped query; never trust client role flags or IDs.
- **UI Craft**: Ship optimistic updates for mutations plus all 4 states (skeleton loading, CTA-driven empty state, inline retryable error, non-blocking toast).
- **Smoke Test**: One happy-path CRUD test + one auth/validation rejection test before handoff.

## 2. Interactive Dashboard / Data Viz
- **Visual Hierarchy**: Lead with 1 hero KPI strip (`font-variant-numeric: tabular-nums`) + 1 primary chart + 1 structured detail table; ban uniform 3x3 card walls.
- **Zero-Clutter Charts**: Direct-label key series, trim redundant gridlines/legends, format units consistently (`$12.4K`, `+4.2%`), and provide exact hover tooltips.
- **URL-Synced State**: Store active date range, filters, sort column, and search query in URL search params so views are shareable, reload-safe, and back-button friendly.
- **Responsive Grid**: Fluid CSS Grid (`repeat(auto-fit, minmax(220px, 1fr))` for KPIs, asymmetric 2-col main/inspector on desktop, clean single-column stack at `375px`).
- **Data Stress**: Handle `0` rows, `999,999+` figures, null metrics (`—`), and long labels (`truncate`) without layout shift.

## 3. CLI / Developer Tool
- **UX & Subcommands**: Flat verb-noun subcommands (`init`, `scan`, `run`), clear `--help` with examples, sensible defaults, and short flags only for top actions.
- **Dual Output Modes**: Clean scannable human output by default; `--json` emits strict parseable JSON to `stdout` with zero banners/spinners mixed in.
- **Stream Discipline**: Data goes to `stdout`; progress, warnings, and actionable errors (`error: <what> — <fix>`) go to `stderr`.
- **Deterministic Exit Codes**: `0` success, `1` runtime/operational failure, `2` invalid CLI args/config; never leak raw tracebacks on expected user errors.
- **Safety & Portability**: UTF-8 stdio reconfiguration, `pathlib` paths, dry-run/confirm flags for destructive writes, atomic temp-file swap (`os.replace`).

## 4. Backend API / Service
- **Typed DTOs**: Parse and validate inputs once at route entry into strict DTOs; return explicit response schemas (never leak raw ORM/DB rows or stack traces).
- **Uniform Error Envelope**: Return `{ "error": { "code", "message", "details", "request_id" } }` with accurate HTTP status codes (`400/401/403/404/409/422/500`).
- **Idempotent Writes**: Support `Idempotency-Key` or natural-key upserts for create/payment/webhook endpoints; wrap multi-step writes in DB transactions.
- **Ops Defaults**: Ship `GET /health` (liveness/readiness), structured JSON request logging, explicit downstream timeouts, and parameterized queries only.
- **Verification**: Targeted integration tests hitting real router + in-memory/ephemeral DB covering success, validation error, conflict, and auth guard.

## 5. Interactive Canvas / Game / Creative Tool
- **Decoupled Architecture**: Split pure fixed-timestep simulation (`sim.ts`/`engine.py` using `dt` accumulator, e.g. `1/60s`) from stateless canvas/WebGL rendering (`render.ts`).
- **Crisp DPR Scaling**: Resize backing store to `Math.floor(rect.width * devicePixelRatio)` and apply `ctx.setTransform(dpr, 0, 0, dpr, 0, 0)` on `ResizeObserver`.
- **Unified Input Map**: Normalize keyboard, mouse/pointer (`setPointerCapture`), and touch into semantic actions (`move`, `pan`, `zoom`, `undo`); prevent scroll hijack on canvas.
- **Tactile HUD**: Float minimal translucent controls/stats (`tabular-nums`, `pointer-events: none` on passive overlays, real `<button>`s for tools, `Esc`/shortcut hints).
- **Lifecycle Hygiene**: Guard `requestAnimationFrame` with clean start/pause/dispose hooks and clamp frame `dt <= 0.05s` so tab-switching never teleports entities.

## Shot-1 Pre-Flight Rule
- Before coding: pick archetype -> emit design tokens (`vibe_design.py`, if UI) -> write core types/schemas -> build 1 thin vertical slice -> run `vibe_verify.py`.
