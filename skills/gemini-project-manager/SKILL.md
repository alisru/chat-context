---
name: gemini-project-manager
description: "Coordinate autonomous task execution, desire tracking, and comparative goal verification in Gemini task mode using the Semantic Gluon database. Anchors vague goals like 'better' against empirical baselines, detects vector contradictions, ma"
---

### gemini-project-manager

Coordinate autonomous task execution, desire tracking, and comparative goal verification in Gemini task mode using the Semantic Gluon database. Anchors vague goals like 'better' against empirical baselines, detects vector contradictions, manages tasks, and tracks project evolution.

#### Instructions

# Gemini Project Manager

Coordinate autonomous task execution, desire tracking, and comparative goal verification in Gemini task mode.

## Summary

The Gemini Project Manager integrates the 8-vertex Semantic Gluon topology into Gemini task execution workflows. It allows the agent to:

- Ground subjective or vague goals (e.g. 'make it better', 'faster', 'cleaner') into rigorous, falsifiable criteria.

- Automatically cancel unviable desires when they collide with invariant constraints along opposition vectors.

- Maintain dual persistence across SQLite and JSON (`semantic_project.db` and `project_desires.json`).

- Track task supersession and evolutionary lineage across long-running projects.

## When to Use

- When operating in Gemini task mode on a multi-step project or system build.

- When the user asks for qualitative improvements like "better", "faster", "simpler", or "cleaner".

- When decomposing high-level requirements into desires, anti-desires, and executable tasks.

- When managing persistent project state, task statuses, and historical audit logs.

## Comparative Goal Anchoring Protocol (Testing "Better")

Whenever a vague or comparative goal is introduced (e.g. "make the search better"):

### 1. Extract the 4-Point Anchor

- Predicate: The comparative claim (e.g. better, faster, more scalable).

- Target Dimension: The measurable variable (e.g. latency, memory footprint, recall score).

- Baseline (`was_like`): What was previously accepted or measured (e.g. 120ms latency at 40% recall).

- Boundary Guardrail (`is_not`): The ceiling or side-effect threshold that immediately refutes the claim (e.g. memory must not exceed 50MB and zero cloud API reliance).

- Exemplar Template (`is_like`): The proven architectural pattern (e.g. inverted index with BM25).

### 2. Register via Python API or CLI

Execute via semantic project database commands:

- `anchor-comparative` with project, desire, predicate, dimension, baseline, and boundary parameters.

- `verify-comparative` with the achieved result, checking whether the baseline was surpassed and whether any boundaries were breached.

### 3. Evaluate Verification Status

- If the implementation breaches the `is_not` boundary: Status becomes `invalidated_by_boundary` and the desire is marked `conflicted`. A feature cannot be "better" if it violates an explicit anti-desire.

- If it surpasses the `was_like` baseline without breaching boundaries: Status becomes `verified_true`.

- If it fails to outperform the baseline: Status becomes `refuted_false`.

## Task Execution & Lifecycle

### Adding Desires and Anti-Desires

- Assign positive objectives to `will_be` (committed target) or `can_be` (active capability).

- Assign constraints and taboos to `cant_be` (physical/system limits) or `is_not` (hard taboos).

### Vector Conflict Detection

The engine checks opposition lines:

- `will_be` vs `cant_be` (Red Primary): Fatal contradiction. Automatically cancels the desire and attached tasks.

- `can_be` vs `is_not` (Green Primary): Boundary breach. Flags task as conflicted and pauses execution.

### Task Updates & Supersession

- Mark subtasks `in_progress` and `completed` as execution proceeds.

- When a task or approach is replaced by a better design, call `supersede` to demote the old desire to `was_like` while recording the lineage.

## Gotchas

- Never leave a comparative word like "better" unanchored. Without a `was_like` baseline and an `is_not` guardrail, the agent will hallucinate satisfaction.

- Do not bypass auto-cancellations. If a goal collides with an invariant constraint, refactor the design before executing code.

See more
