---
name: task-desire-goal-tracker
description: "Simple, mode-locked task assignment, desire, and goal tracking. Captures what the user wants, hard anti-goals (DO NOT), assigned tasks with verifiable done-when criteria, size thresholds, and supersession pruning. Use on /task commands, mul"
---

### task

Simple, mode-locked task assignment, desire, and goal tracking. Captures what the user wants, hard anti-goals (DO NOT), assigned tasks with verifiable done-when criteria, size thresholds, and supersession pruning. Use on /task commands, multi-step sprints, audits, or turning messy requests into clean tracked tasks.

#### Instructions

# Task, Desire & Goal Tracker

Keeps work simple and grounded: turn requests into clear desires, hard anti-goals, assigned tasks, and verifiable outcomes without framework bloat.

## Step 1: Turn-1 Mode Lock

State your active mode before editing files or running builds:

- `AUDIT`: Read-only review. Zero code edits, zero builds, zero zips, zero version bumps.

- `DOC`: Single document/spec output delivered directly (never buried inside a `.zip`).

- `PATCH`: Minimal fix for the named bug/UI item.

- `RELEASE`: Full QA gate, version bump, handover, and packaged source archive.

Never escalate `AUDIT`, `DOC`, or `PATCH` into `RELEASE` unless explicitly asked.

## Step 2: Size Threshold

- **Small (`<= 3` files or `< 1` hour):** Skip task-board ceremony. Read the target file + `DO NOT` bans, make the minimal fix, verify with a real assertion or 1 cropped screenshot, done.

- **Large (new feature, multi-step sprint, or multi-agent pass):** Break into the 4-bucket tracker below before executing.

## Step 3: 4-Bucket Task & Desire Breakdown

Track every multi-step request concisely in plain text or `MASTER_SPEC.md` / `BACKLOG.json`:

1. **Goals / Desires:** What the user actually wants (observable outcomes, not vague adjectives like "better").

2. **Anti-Goals (`DO NOT`):** Explicit bans, rejected ideas, and things NOT to touch or invent.

3. **Assigned Tasks:** Disjoint, concrete tasks (1 owner per file/slice when using parallel agents). Each task needs a single clear **Done When** check.

4. **Superseded / Intentionally Removed:** Items the user killed or replaced. Delete them from active tasks immediately so zombie tasks never return.

## Step 4: Comparative Goal Check ("Better / Faster / Cleaner")

Whenever the user asks to improve something vaguely:

- Anchor to a measurable **before-baseline** (speed, layout alignment, pixel count, clutter count).

- Verify the **after-state** against real live behavior and anti-goals (never unit mocks alone).

## Completion Gate

- Never mark a task done on dead `getShared()` singletons, syntax-only checks, or isolated unit tests.

- Require live UI/Canvas/IPC execution, zero anti-goal violations, and cropped screenshot proof for UI work.

- If a requirement conflicts with an earlier locked goal, stop and ask instead of guessing.

- On `/learn`, update the affected skill immediately with `skills:update_skill`.

See more
