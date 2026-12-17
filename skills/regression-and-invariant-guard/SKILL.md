---
name: regression-and-invariant-guard
description: "Audit version-to-version diffs for regressions, anti-zombie UI leftovers, and Canvas2D/WebGL2 parity drift; encode locked rules into INVARIANTS.json; and run static and headless Chromium invariant verification. Use when comparing old and ne"
---

### regression-invariant-guard

Audit version-to-version diffs for regressions, anti-zombie UI leftovers, and Canvas2D/WebGL2 parity drift; encode locked rules into INVARIANTS.json; and run static and headless Chromium invariant verification. Use when comparing old and new app versions, locking in bug fixes, preventing deleted or rejected features from returning, or running pre-release anti-regression checks.

#### Instructions

# Regression and Invariant Guard

Turns hard-won bug fixes, retired UI purges, and locked user preferences into executable static and runtime checks so regressions and zombie controls are caught automatically before any build ships.

## When to Use

- Comparing a known-good reference release against the current branch for regressions and newly introduced bugs.

- Encoding a newly fixed bug, rejected mode purge, or locked user rule into `INVARIANTS.json`.

- Running pre-commit static invariant checks or full Chromium runtime verification.

- Auditing whether a deleted or superseded legacy feature was only half-removed.

## Steps

### 1. Run a Version-to-Version & Anti-Zombie Audit

When comparing `old_ref` against `HEAD` (or after replacing/promoting a UI feature):

1. Diff the file list and line counts (`git diff --stat` or `diff -rq`).

2. **Anti-Zombie Grep Sweep:** Whenever retiring a mode, control, or submenu, grep the ENTIRE repo (`renderer/`, `css/`, `index.html`, `settings-modal.js`, `hud-toolbar.js`, `landscape-canvas2d.js`, `landscape-webgl2.js`) for every label, ID, and legacy handler so rejected options and duplicate submenus never survive alongside promoted modes.

3. Classify every behavioral change into:

- **Regression / Zombie Leftover:** Working behavior that broke, or rejected UI/modes left behind creating contradictory menus or no-op toggles.

- **New Bug:** Defect introduced by new code (e.g., Canvas2D missing a new View Mode renderer, or CSS/Canvas text clipping).

- **Intentional Change:** Matches a `locked` item in `BACKLOG.json` or an approved `PROPOSALS.json` entry.

4. Record line-numbered findings with severity (`P0` crash/data-loss/broken core UX, `P1` broken feature/hit-test/zombie UI/no-op toggle, `P2` parity/edge case, `P3` copy/polish).

### 2. Encode Every Locked Rule in `INVARIANTS.json`

Each invariant entry includes:

- `id`: Stable unique identifier (e.g., `INV-001-no-inline-peek-drawers`).

- `title`: Clear statement of the rule.

- `locked`: `true` (cannot be deleted or weakened without explicit user approval).

- `check_type`: `forbid_pattern`, `require_pattern`, `node_unit`, or `chromium_runtime`.

- `files`: Target file paths or globs.

- `pattern` / `checks`: Exact executable check.

### 3. Run Static and Live Runtime Verification

1. Run `node scripts/verify_invariants.js --static` after every edit batch (must exit 0).

2. Run headless Chromium runtime checks verifying both **DOM state AND actual rendered Canvas/UI effect** (toggling a mode must visibly update the rendered frame, not just flip a `data-*` attribute).

3. Never silence, weaken, or delete a failing invariant; fix the code causing the violation.

## Gotchas

- Half-removed features and duplicate submenus are a top source of regressions: always add a `forbid_pattern` invariant to `INVARIANTS.json` whenever a rejected mode or duplicate menu is purged.

- Always check Native DOM, Landscape Canvas2D, AND Landscape WebGL2 paths plus `hitTest` vs. render math so a View Mode never works in one backend while silently falling back or clipping in another.

See more
