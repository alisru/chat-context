---
name: chat-context-project-manager
description: Use Chat Context's persistent memory_notes as a Trello-style project & sub-project task manager powered by the 8-Vertex Semantic Gluon topology (desires, anti-desires, dependency tracking, and automatic contradiction cancellation). Trigger when starting a work session, planning features, tracking tasks across projects/sub-projects, checking unblocked work, or closing out completed tasks.
---

# Chat Context Memory Project Manager (Trello + Semantic Gluon)

Operate Chat Context's `memory_notes` MCP tool as a persistent, cross-AI Kanban board with **Project / Sub-Project hierarchy**, **dependency tracking**, and **8-Vertex Semantic Gluon guardrails**.

## Session Workflow

### 1. Session Start — Check the Board & Unblocked Work
Before writing code or starting a new feature, inspect the active project board and guardrails:
```json
memory_notes(mode="board", project_name="<Project>", sub_project="<Optional Sub-Project>")
```
Or fetch only unblocked, ready-to-work tasks:
```json
memory_notes(mode="ready", project_name="<Project>")
```
Always read the returned **`guardrails`** (`is_not`, `cant_be`, `wont_be`) first — parent-project constraints automatically inherit down into every sub-project.

### 2. Capture Tasks, Goals & Anti-Desires
Record work using `memory_notes(mode="save", ...)` with explicit project hierarchy and Semantic Gluon vertices:

- **Solution Space (Inclusive)**:
  - `gluon_vertex="will_be"` → Committed release target (`task_status="todo"`)
  - `gluon_vertex="can_be"` → Actionable task (`task_status="todo"` or `"in_progress"`)
  - `gluon_vertex="may_be"` → Speculative idea / spike (`task_status="backlog"`)
  - `gluon_vertex="is_like"` → Working precedent / reference pattern
- **Constraint Space (Exclusive — Guardrails)**:
  - `gluon_vertex="is_not"` → Non-negotiable anti-goal (e.g., *"No offline LLM API bills"*)
  - `gluon_vertex="cant_be"` → Invariant impossibility / hard ceiling
  - `gluon_vertex="wont_be"` → Pruned scope / consciously rejected path
  - `gluon_vertex="was_like"` → Retired / superseded legacy approach

Use **`project_name`** + **`sub_project`** (or shorthand `project_name="Chat Context/MCP Server"`) and **`depends_on=[<note_id>, ...]`** whenever a task is blocked by another task.

### 3. Respect Automatic Opposition Detection
When you save a task or goal, Chat Context automatically checks the 4 Semantic Gluon opposition vectors against active constraints in the project and parent project:
- **Red Primary (`will_be` vs `cant_be`)**: Fatal contradiction → auto-marked `cancelled`. Do not build it; refactor or escalate to the user.
- **Green Primary (`can_be` vs `is_not`)**: Boundary breach → auto-marked `blocked`. Propose a compliant alternative.
- **Red Secondary (`is_like` vs `wont_be`)** / **Green Secondary (`may_be` vs `was_like`)**: Warning flags for false analogies or regression loops.

### 4. Definition of Done — Update or Supersede
Never leave the board stale at the end of a session:
- Move active tasks with `memory_notes(mode="update", note_id=..., task_status="in_progress" | "done" | "blocked")`.
- When a new design or task replaces an old one, **never delete the old one** — call `memory_notes(mode="supersede", old_note_id=..., title=..., content=..., project_name=..., sub_project=..., gluon_vertex="can_be")`. The old note automatically transitions to `was_like` + `cancelled` so future sessions remember *why* it was retired.
