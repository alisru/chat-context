---
name: task
description: "Manage project tasks, desires, and anti-desires using the Semantic Gluon 8-Vertex Modal Topology engine (via MCP or local semantic_project.db + project_desires.json fallback). Automatically tracks goals, anchors comparative improvements ('b"
---

### task

Manage project tasks, desires, and anti-desires using the Semantic Gluon 8-Vertex Modal Topology engine (via MCP or local semantic_project.db + project_desires.json fallback). Automatically tracks goals, anchors comparative improvements ('better'), enforces boundary defense, verifies live integration before closing tasks, and cancels unviable paths.

#### Instructions

# Semantic Gluon Task & Project Manager

The `/task` workflow coordinates autonomous task execution, desire tracking, and topological boundary defense using the **Semantic Gluon 8-Vertex Topology Engine** (`semantic-gluon` MCP, with automatic local SQLite/JSON fallback).

## Quick Command Guide

| User Input | Action / Tool Call |
| --- | --- |
| /task (or /task board, /task status) | Display the active 8-vertex project board (gluon_render_board or local DB query). |
| /task list | List all tracked projects (gluon_list_projects). |
| /task add <goal> | Register a desire (will_be/can_be/may_be/is_like) or anti-desire (is_not/cant_be/wont_be/was_like). |
| /task todo <task desc> | Attach an actionable step under the active desire (gluon_add_task). |
| /task done <task_id> | Mark completed ONLY after live wiring, tests, and anti-desire checks pass (gluon_update_task). |
| /task start <task_id> | Mark in_progress (gluon_update_task). |
| /task avoid <boundary/taboo> | Register an anti-desire at vertex is_not or cant_be. |
| /task better <metric/goal> | Anchor "better" against a was_like baseline and is_not ceiling (gluon_anchor_comparative). |
| /task verify <comp_id> | Verify comparative anchor with empirical live measurements (gluon_verify_comparative). |
| /task supersede <old> <new> | Retire old desire into was_like history (gluon_supersede_desire). |
| /task conflicts | Audit opposition lines (gluon_detect_conflicts). |
| /task process <type> <item_id> | Run dynamic process (productive, reductive, constructive, regressive). |

## Dual-Mode Persistence (MCP + Local Fallback)

1. Use `semantic-gluon` MCP tools when available in the current runtime.

2. When `semantic-gluon` MCP is not mounted (e.g., sandbox VM), maintain `semantic_project.db` (SQLite) and `project_desires.json` directly in the project root with identical 8-vertex tables (`desires`, `tasks`, `comparatives`, `conflicts`) so tracking never stalls.

## Automated Desire & Anti-Desire Tracking

1. **Positive Goals (Desires):** Committed futures -> `will_be`, active feasible steps -> `can_be`, speculative ideas -> `may_be`, proven templates -> `is_like`.

2. **Hard Limits & Taboos (Anti-Desires):** Forbidden side effects / UI taboos (e.g., duplicate menus, rejected modes, text clipping, silent catches) -> `is_not`; physical/architectural limits -> `cant_be`; pruned scope -> `wont_be`; obsolete legacy -> `was_like`.

3. **Completion Gate (Zero Premature Closure):** Never mark a task `completed` on isolated unit tests alone. Before closing any task, verify:

- Live end-to-end wiring into the real app/UI/IPC path.

- Zero violations of every registered `is_not` and `wont_be` anti-desire.

- Passing automated + visual/DOM checks.

## Topological Contradiction Opposition Lines

1. **`will_be` vs `cant_be` (Red Primary - Fatal Contradiction):** Automatically cancels the unviable desire and attached tasks.

2. **`can_be` vs `is_not` (Green Primary - Boundary Violation):** Marks desire/task `conflicted` and pauses until the boundary violation is removed.

3. **`is_like` vs `wont_be` (Red Secondary - False Analogy):** Flags mimicking a rejected pattern or resurrected zombie UI.

4. **`may_be` vs `was_like` (Green Secondary - Regression Risk):** Flags duplicating an obsolete legacy failure.

## The 4 Dynamic Laws of Action

1. **Reductive (`cant_be` -> `is_not`):** Collapses an impossibility into a hard boundary invariant.

2. **Productive (`can_be` -> `will_be`):** Elevates a verified capability into a committed target goal.

3. **Regressive (`wont_be` -> `was_like`):** Retires rejected scope or superseded UI into historical precedent (and triggers anti-zombie cleanup).

4. **Constructive (`may_be` -> `is_like`):** Crystallizes a validated hypothesis into a reusable working template.

See more
