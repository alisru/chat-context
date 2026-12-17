---
name: oop-feature-slicer
description: Decompose monolithic JavaScript or Electron codebases into modular, single-responsibility OOP feature files and enforce ownership boundaries. Use when refactoring large files, adding new features in isolated classes, wiring a central state transition dispatcher, or assigning disjoint file scopes to parallel coding agents.
---
# OOP Feature Slicer

Refocuses application development around isolated, single-responsibility OOP feature modules so each feature lives in its own file and multiple agents can work in parallel without clobbering each other's code.

## When to Use

- Adding a new feature to a project that has large monolithic files (1,000+ lines).
- Extracting a tangled subsystem (hit-testing, card rendering, auto-sizing, zoom math, state transitions) into its own class.
- Setting up `OWNERSHIP.json` and `scripts/verify_boundaries.js`.
- Splitting work across multiple `git worktree` agents with zero merge conflicts.

## Steps

### 1. Define a Vertical Feature Slice

Create a dedicated directory and class per feature under `renderer/features/<slice>/` (for example: `renderer/features/git-card-actions/GitCardActionRenderer.js`, `renderer/features/auto-size/AutoSizeEngine.js`, `renderer/features/state/SpatialStateDispatcher.js`).

Each class must have:

- A single clear responsibility and explicit constructor dependencies (no hidden global mutation when avoidable).
- Pure calculation methods separated from Canvas/DOM side effects so logic is directly unit-testable in Node.
- Defensive guards for null/undefined inputs, NaN dimensions, and missing IPC APIs.

### 2. Keep Monoliths as Thin Orchestrators

- Do not add new 100+ line feature blocks directly inside monolithic files (`landscape-canvas2d.js`, `landscape-scene.js`, `renderer.js`).
- Instead, instantiate the OOP feature class and delegate calls to it via a clean, minimal method call (1 to 5 lines in the orchestrator).
- Expose the class cleanly for both browser/Electron (`window.PeekFeatures = window.PeekFeatures || {}`) and Node tests (`if (typeof module !== 'undefined') module.exports = ...`) when running without a bundler.

### 3. Route Cross-Feature Mutexes Through a State Dispatcher

When two features are mutually exclusive (for example, `Readable Text` vs. `Clamped Interior Scale`), never scatter `localStorage.setItem` toggles across multiple files. Route every mode switch through a single `SpatialStateDispatcher` class that clears conflicting flags atomically.

### 4. Register Ownership and Verify Boundaries

1. Add the slice and its owned file paths to `OWNERSHIP.json`.
2. Wire new `<script>` tags in `index.html` (and any single-file interactive harness builder) before the orchestrator scripts that consume them.
3. Run `node scripts/verify_boundaries.js` and `node -c` on every new and modified JS file.

### 5. Assign Disjoint Scopes for Parallel Agents

When spawning parallel subagents on `git worktree` branches:

- Assign each agent its own OOP feature file(s) under `renderer/features/<slice>/`.
- Restrict orchestrator wiring edits to either a single integration pass or non-overlapping regions so merges stay clean.

## Gotchas

- In classic non-ESM Electron renderer setups, always check `<script>` load order in `index.html` and harness build scripts so classes load before orchestrators instantiate them.
- Avoid circular dependencies between feature classes; pass shared metrics or callbacks via constructor injection.
