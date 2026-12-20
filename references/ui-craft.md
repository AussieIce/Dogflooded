# Studio-Grade UI & Aesthetic Elevation (Anti-AI-Slop Playbook)

Concrete design-engineering rules that eliminate generic "AI template" output and ship cohesive, tactile interfaces on the first pass.

## 1. Design-Token-First Color System

Never scatter magic hex codes across components. Define semantic tokens once in root CSS variables or Tailwind theme config:

```css
:root {
  --bg-canvas: #0c0e12;      /* app backdrop (never harsh #000) */
  --bg-surface: #141820;     /* cards, sidebars, panels */
  --bg-elevated: #1c222e;    /* popovers, hover surfaces */
  --border-subtle: rgba(255, 255, 255, 0.08);
  --border-strong: rgba(255, 255, 255, 0.16);
  --ink-primary: #f3f5f8;    /* headings & primary copy */
  --ink-secondary: #9aa4b2;  /* metadata, secondary labels */
  --accent: #3b82f6;         /* 1 intentional primary accent */
  --accent-hover: #2563eb;
  --success: #22c55e; --warn: #f59e0b; --danger: #ef4444;
}
```

- **Contrast floor**: `>= 4.5:1` for body text, `>= 3:1` for large headings, icons, and focus rings.
- **Restrained palette**: 1 neutral ramp + 1 primary accent + semantic status colors. Ban unprompted purple/pink neon gradients and rainbow status pills.
- **Dark mode depth**: Communicate elevation via subtle lightness steps + `1px` hairline borders, not heavy blurred drop shadows.

## 2. Typography Hierarchy

- **Font pairing**: Pair a crisp geometric/grotesk display face (e.g. `Plus Jakarta Sans`, `Space Grotesk`, `Satoshi`, or clean system stack) with a legible body face (`Inter`, `IBM Plex Sans`, system-ui) and monospace for code/IDs.
- **Headings**: Tight letter-spacing (`-0.02em` to `-0.03em`), compact line-height (`1.1–1.2`), clear scale jump (`1.5x–2.5x` over body).
- **Body copy**: `14px–16px`, line-height `1.5–1.65`, readable measure (`max-width: 65ch`).
- **Numeric alignment**: ALWAYS apply `font-variant-numeric: tabular-nums` to KPIs, counters, prices, tables, streaks, and timers so digits align vertically and never jitter on update.

## 3. Spatial Rhythm & Visual Focal Hierarchy

- **8px scale**: Use multiples of `4px/8px` (`4, 8, 12, 16, 24, 32, 48, 64`). Outer container padding (`24px–48px`) > section gaps (`24px–32px`) > sibling gaps (`8px–12px`).
- **Break the "identical card wall"**: Establish ONE clear focal point per view (e.g., primary workspace + compact side inspector, hero metric strip + structured list, or asymmetric bento). Never dump a uniform 3x3 grid of identical boxed cards.
- **Surface restraint**: Use whitespace and subtle dividers before wrapping every sub-element in another nested card border.
- **Responsive integrity**: Design mobile-first stack (`375px`) scaling cleanly to desktop (`1280px+`) with zero horizontal scrollbars or clipped labels.

## 4. Interaction, Motion & State Craft

- **Micro-transitions**: `150ms–220ms cubic-bezier(0.2, 0, 0, 1)` targeting ONLY cheap properties (`transform`, `opacity`, `background-color`, `border-color`). Never use `transition: all`. Honor `@media (prefers-reduced-motion: reduce)`.
- **Full interactive states**: Every clickable element defines `default`, `hover`, `active` (tactile `scale(0.98)` or darker fill), `focus-visible` (`2px solid var(--accent)` with `2px` offset), and `disabled` (`opacity: 0.45; cursor: not-allowed`).
- **Keyboard & semantic HTML**: Use real `<button>`, `<a>`, `<input>`, `<label>`—never clickable `<div>`s. Support `Tab`, `Enter`/`Space`, and `Esc` to close modals/drawers.
- **Mandatory 4 UI states** (never ship only the happy path):
  1. **Loading**: Layout-matched skeleton shimmer or inline spinner—never a blank white flash.
  2. **Empty**: Crisp icon + 1-line explanation + single primary CTA to create the first item.
  3. **Error**: Inline recovery banner with clear cause + Retry button—never `window.alert()` or silent failure.
  4. **Feedback**: Optimistic updates or compact non-blocking toast for mutations (save, delete, copy).

## 5. Pre-Ship UI Self-Critique

Run this 6-point audit before declaring UI work done:
1. **Squint test**: Is there one clear visual anchor, or do all elements shout at equal volume?
2. **Token hygiene**: Are all colors, radii, and spacing pulled from tokens (zero rogue hex values)?
3. **Data stress**: Does layout survive long titles (`truncate`/`line-clamp`), `0` items, `99,999` counts (`tabular-nums`), and narrow viewports?
4. **Dead controls**: Does every visible button, tab, filter, and link perform real behavior?
5. **Keyboard pass**: Can the core user loop complete without a mouse, with visible focus rings?
6. **Polish details**: Icons aligned optically with text (`flex items-center gap-2`), consistent border-radius (`6–12px`), crisp alignment across columns.
