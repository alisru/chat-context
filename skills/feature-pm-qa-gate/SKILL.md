---
name: feature-pm-qa-gate
description: "Engineering project management and 4-pillar anti-regression QA gate for software features, Electron/desktop/web apps, and multi-agent bug hunts. Use whenever implementing a new feature, fixing bugs, refactoring UI or backend code, or runnin"
---

### feature-pm-qa

Engineering project management and 4-pillar anti-regression QA gate for software features, Electron/desktop/web apps, and multi-agent bug hunts. Use whenever implementing a new feature, fixing bugs, refactoring UI or backend code, or running a multi-agent codebase audit so every change ships with OOP compartmentalization, live end-to-end wiring, dedicated per-feature test suites, zero-silent-catch structured console error logging, machine-checked invariants, and direct headless Chromium visual verification.

#### Instructions

# Feature PM & QA Gate

Enforces a 4-pillar anti-regression engineering operating system so every feature or fix is compartmentalized into modular OOP files, wired end-to-end into live UI/Canvas/IPC paths with zero zombie duplicates, backed by its own dedicated test suite, instrumented with structured console error logging (zero silent catches), checked against machine-verifiable invariants, and visually verified in headless Chromium before shipping.

## When to Use

- Building any new UI feature, IPC handler, interaction gesture, or layout mode.

- Fixing bugs reported from live testing, videos, or screenshots.

- Refactoring monolithic files into isolated OOP feature modules.

- Running a multi-agent bug hunt or preparing a release build and testing harness.

## Pillar 1: OOP Feature Compartmentalization, Live Wiring & Anti-Zombie Cleanup

1. Register every feature slice in `OWNERSHIP.json` with its owned files and zero overlaps.

2. Put new feature logic in dedicated OOP classes under `renderer/features/<slice>/` rather than appending to 3,000+ line monoliths.

3. **Mandatory End-to-End Live Wiring:** An OOP module is NEVER "done" when it only passes isolated unit tests. It must be wired into its live call-sites (DOM, Canvas2D, WebGL2, Settings, or IPC) and verified active at runtime.

4. **Anti-Zombie Cleanup:** Whenever promoting or replacing a UI mode/control (e.g., promoting tile styles to View Modes), purge duplicate submenus, retired options, and disconnected toggles across ALL menus (`hud-toolbar.js`, `renderer.js`, `settings-modal.js`) so contradictory states cannot coexist.

5. Route cross-feature state mutexes through `SpatialStateDispatcher` so toggling one mode reliably clears conflicting flags.

6. Run `node scripts/verify_boundaries.js` before committing and give parallel agents strictly disjoint file scopes.

## Pillar 2: Zero-Silent-Catch Structured Console Error Logging & Safe Patching

1. Every OOP feature class must use `FeatureLogger` (or structured `console.error('[PEEK:<Feature>:<method>:ERROR]', msg, { context, error })` and `console.warn`).

2. Never write empty `catch {}` or `catch (_) {}` blocks anywhere in feature modules or core files. Every caught exception must log its feature name, method name, relevant context, and stack trace before falling back safely.

3. **Zero Blind Global Replaces:** Never run blind global `.replace()` calls across files (such as prepending `this._logger.error(...)` everywhere without verifying `catch (err)` scope and class properties). Assert exact match counts (`count === expected`) and run syntax + unit tests immediately after patching.

4. `scripts/verify_boundaries.js` enforces the Zero-Silent-Catch Gate statically across all JS files.

## Pillar 3: Mandatory Per-Feature Testing & Direct Live Chromium Visual Gate

Every feature MUST ship with its own dedicated test file under `tests/features/<FeatureName>.test.js` AND live runtime verification before it can be marked complete:

1. **Contract and Edge-Case Design:** Enumerate happy paths, empty/null/NaN inputs, rapid repeated triggers, viewport resize, zoom extremes, focus/blur cancellation, and error paths.

2. **Per-Feature Automated Test File:** Create `tests/features/<FeatureName>.test.js` exporting `run()` covering happy paths, edge cases, and throwing paths verifying structured error logging.

3. **Direct Live Chromium Smoke & Visual Screenshot Audit:** Exercise the exact changed menus, submenus, toggles, and Canvas2D/WebGL2 renderers inside headless Chromium, assert zero uncaught JS errors, assert that toggling a mode visibly changes rendered DOM/Canvas pixels/state (not a no-op), and **directly inspect screenshots** with `view_file` to catch clipped text, missing icons, or duplicate menu items before packaging.

4. **Release Gate:** Run `node scripts/release_gate.js` to chain syntax checks (`node -c`), ownership boundaries, Zero-Silent-Catch Gate, static invariants (`verify_invariants.js --static`), all per-feature test suites (`run_feature_tests.js`), harness parity build, Live Chromium UI Gate, and `BUILD_MANIFEST.json` generation.

## Pillar 4: Machine-Checked Invariants and Session Boot Hygiene

1. Encode every locked user rule, retired UI purge, and regression fix in `INVARIANTS.json`. Anti-tamper rule: agents may add invariants, never delete or weaken existing ones without explicit user approval.

2. Run `node scripts/session_boot.js` at the start of every fresh or post-compaction session.

3. Keep `BACKLOG.json`, `PROPOSALS.json`, `HANDOVER.md` (60 lines max), and append-only `CHANGELOG.md` updated at every release.

## Gotchas

- Never reuse an older release's smoke test as a substitute for testing a brand-new or fixed UI feature; always add a dedicated test AND inspect a live Chromium screenshot of the exact changed surface.

- Never claim a bug is fixed until the failing case is reproduced first (`BASE_FAIL -> HEAD_PASS`) and visually confirmed.

- Never ship a release if any gate, invariant, or visual check fails; disclose exact raw pass/fail counts.

See more
