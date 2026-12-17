---
name: walkingstick
description: Maintains a .status_log file tracking the main goal, current sub-task, and side quests to defer. Use at the start of every session and update automatically after every successful command or completed action to prevent context drift and token waste in long sessions.
---
# WalkingStick — Session State Tracker

Maintains `.status_log` at `/home/claude/workdesk/.status_log`.
Updated automatically after every successful command.
Never output the full log to the user unless asked — just confirm update with one line.

---

## .status_log Structure (Qqci-ordered)

```
# .status_log
UPDATED: <timestamp>

## Q1 — WHO: Session Identity
PROJECT: <project name>
USER: <user identifier if known>
SESSION_DEPTH: <depth:full / depth:standard / depth:brief>

## Q2 — WHAT: Main Goal
GOAL: <single sentence — what this session is trying to produce>
DELIVERABLES:
  - <file or output 1> — <status: pending / in-progress / done>
  - <file or output 2> — <status>

## Q3 — WHERE: Current Position
CURRENT_FILE: <file being worked on right now>
CURRENT_SECTION: <section or function within that file>
LAST_SUCCESSFUL_ACTION: <one line — what just completed>

## Q4 — WHY: Current Sub-task
SUBTASK: <what we are doing right now and why it matters to GOAL>

## Q5 — HOW: Next Action
NEXT_ACTION: <exact next step — specific enough to execute without re-reading the chat>

## Q6 — CAUSE: What Led Here
COMPLETED_STEPS:
  - <step 1 — done>
  - <step 2 — done>

## Q7 — EFFECT: Side Quests (Deferred)
SIDE_QUESTS:
  - <distraction or tangent to ignore for now — reason>
  - <unactioned item — which prompt it came from>
```

---

## Initialisation

At session start or on first trigger, create `/home/claude/workdesk/.status_log` with the above structure populated from context. If a previous `.status_log` exists, read it first and resume from last known state.

```bash
mkdir -p /home/claude/workdesk
```

---

## Update Protocol

After every successful command or completed action:

1. Read current `.status_log`
2. Update UPDATED timestamp
3. Move completed NEXT_ACTION to COMPLETED_STEPS
4. Update CURRENT_FILE, CURRENT_SECTION, LAST_SUCCESSFUL_ACTION
5. Write new NEXT_ACTION
6. Add any new distractions to SIDE_QUESTS
7. Write file
8. Confirm to user: `✓ status updated — [one line of what just completed]`

Never rewrite GOAL unless user explicitly changes it.
Never remove SIDE_QUESTS entries — they accumulate as a drift record.

---

## Refocus Protocol

When user says "refocus", "where were we", uploads a refocus file, or session shows signs of drift:

1. Read `.status_log`
2. Output to user:

```
GOAL: <goal>
CURRENT: <subtask>
NEXT: <next action>
DEFERRED: <count> side quests logged
```

3. Ask: "Continue with NEXT_ACTION?"

---

## Drift Detection

Signs of drift to catch and log to SIDE_QUESTS:
- User asks a question unrelated to current SUBTASK
- A new idea emerges mid-task that isn't blocking the current step
- User says "also" or "oh and" mid-task
- A correction is made that spawns a new thread
- Reply drafts generated when user didn't ask for them

When drift detected: log it, stay on SUBTASK, note it was deferred.

---

## Session End

On session end or when user says "done" / "that's it":
- Output full SIDE_QUESTS list
- Output full DELIVERABLES with statuses
- Ask if any SIDE_QUESTS should become the next session's GOAL
