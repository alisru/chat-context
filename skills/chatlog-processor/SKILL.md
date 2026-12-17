---
name: chatlog-processor
description: Process raw chatlogs into categorised, attributed documents. Use this skill whenever the user uploads or pastes a chatlog, conversation export, or transcript and wants it broken down, extracted, organised, or turned into reference documents. Trigger for: "process this chat", "extract my ideas from this", "make docs from this log", "break this down", "I explained something in this chat", "my reasoning is in this log", "turn this into notes". Also trigger when the user has a long chat history with an AI assistant and wants to recover their own thinking from it. Always use this skill for multi-document extraction, topic identification, or authorship-clean extraction tasks.
---

# Chatlog Processor — Workdesk Protocol

A full workdesk for breaking down chatlogs into clean, attributed, categorised documents.

---

## Core Principles

**Attribution is everything.** The user's ideas are not the AI's ideas. Every line must be tracked to its source before synthesis. Contamination of user voice with AI phrasing is the primary failure mode.

**Notes are not the output.** Scratch notes, POI flags, task lists, and breakpoint logs are internal working tools — they live in `/home/claude/workdesk/` and are never presented as deliverables unless explicitly asked for.

**Breakpoints prevent data loss.** Long logs must be chunked. Each chunk is committed to the working doc before the next is read. Never try to hold a full long log in one pass.

**Ask before multiplying documents.** If multiple topic documents are identified, surface them to the user and confirm before creating all of them.

---

## Workdesk Setup

Before starting any log, initialise the workdesk:

```bash
mkdir -p /home/claude/workdesk
```

The workdesk contains:

| File | Purpose |
|------|---------|
| `task.md` | Current job — what docs are being built, log source, status |
| `poi.md` | Points of interest — flagged concepts, unresolved questions, cross-references |
| `attribution.md` | Running [U] / [AI] tagged pass before synthesis |
| `breakpoint.log` | Chunk progress tracker — which lines have been processed |
| `scratch.md` | Freeform working notes — anything that doesn't fit elsewhere |

These are never output to the user unless asked. They exist only in `/home/claude/workdesk/`.

---

## Phase 0 — Scan and Plan

Read the full log (or first chunk if long). Write `task.md`:

```
SOURCE: <filename or description>
LOG LENGTH: <approx lines>
CHUNK STRATEGY: <single pass / chunked at line X, Y, Z>
IDENTIFIED TOPICS: <list>
PROPOSED DOCUMENTS:
  - doc1: <title and 1-line description>
  - doc2: <title and 1-line description>
  ...
STATUS: planning
```

Then surface the proposed documents to the user:

> "I can see [N] distinct topics in this log. I'm thinking of building:
> 1. [doc title] — [what it covers]
> 2. [doc title] — [what it covers]
> Want all of these, a subset, or something different?"

Wait for confirmation before proceeding.

---

## Phase 1 — Attribution Pass

For each chunk, do a raw attribution pass into `attribution.md`. Tag every substantive unit:

- `[U]` — User's own statement, idea, reasoning, or phrasing
- `[AI]` — AI response, explanation, backing physics, reformulation
- `[U+AI]` — User idea that the AI reformulated (check carefully — keep user's phrasing, use AI content as backing only)
- `[SKIP]` — Off-topic, admin chatter, fighting with the AI about formatting, etc.

Flag POIs into `poi.md`:
```
POI: <line range> — <what it is> — <which doc it belongs to>
```

Update `breakpoint.log`:
```
CHUNK 1: lines 1-150 — DONE
CHUNK 2: lines 151-300 — IN PROGRESS
```

**Commit each chunk to the working doc before reading the next chunk.**

---

## Phase 2 — Extraction Rules

When pulling `[U]` content into documents:

**Keep:**
- User's exact phrasing where it carries the idea
- User's ASCII diagrams, code blocks, formulas verbatim
- User's named concepts (even if non-standard)
- User's corrections to AI responses — these are definitional

**Strip:**
- AI's restatements of the user's idea (unless uniquely clarifying)
- AI's moralising, verdict blocks, "would you like me to..." offers
- Admin exchanges (LaTeX complaints, formatting fights, etc.)
- AI's structural scan / phase output headers unless user explicitly built those

**Fold in as backing:**
- AI's physics/math derivations that support a user concept
- AI's named formulas that the user was working toward
- Mark these clearly as supporting material, not user-originated

**Never:**
- Rephrase the user's phrasing to sound cleaner
- Import AI phrasing as if it were user phrasing
- Drop a user correction because the AI's original version sounded better

---

## Phase 3 — Document Assembly

Assemble each confirmed document from the extracted `[U]` blocks plus folded-in backing.

Structure each document:

```
# [Document Title]
*[one-line scope description]*

---

## [Section]

[User concept in user's words]

[Backing physics/math folded in below, clearly demarcated]

...
```

For formulas: use the user's preferred notation (Unicode, not LaTeX, unless user specified otherwise).

---

## Phase 4 — Multi-Document Prompt

If more than one document is being built, after completing the first, surface a status check:

> "Doc 1 ([title]) is done. Moving to Doc 2 ([title]) — [one line of what it covers]. Still want this one, or adjustments?"

This prevents wasted work on a document the user no longer wants.

---

## Phase 5 — Output

Write final docs to `/mnt/user-data/outputs/` and call `present_files`.

Update `task.md` STATUS to COMPLETE.

Clean summary to user: what was built, what was skipped, any unresolved POIs that need follow-up.

---

## Breakpoint Protocol for Long Logs

If a log exceeds ~200 lines or ~4 major topic shifts:

1. Before starting, write the full chunk plan to `breakpoint.log`
2. After each chunk: write a one-line commit note and the extracted content to the working doc
3. If context is getting full, stop, present what's done, and tell the user where to resume: "Processed lines 1–180. Lines 181+ still to go — upload the rest or tell me to continue."
4. Never attempt a full long log in one mental pass — chunk it even if it seems manageable

---

## Scratch Notes — When to Use

Write to `scratch.md` when:
- You notice a cross-reference between two sections that needs flagging
- You're unsure whether something is `[U]` or `[AI]` — note it, decide later
- A concept appears incomplete in one section but is resolved later in the log
- You want to track something for the user's benefit without cluttering the output doc

---

## Attribution Contamination Check

Before finalising any document, run a quick self-check:

- Does any line sound more like an AI explanation than a person working through an idea? → Flag it
- Does any line use vocabulary the user never used? → Strip or mark as backing
- Does any section read like a lecture rather than working notes? → It's AI content, not user content
- Would the user recognise every sentence as their own thinking? → That's the bar

---

## Quick Reference — Common Patterns

| Situation | Action |
|-----------|--------|
| User fighting AI about formatting | `[SKIP]` entire exchange |
| AI gives physics backing for user's idea | `[AI]` — fold in as backing below user's statement |
| User corrects AI's paraphrase | User's correction = `[U]` definition. AI's version = discard |
| User pastes their own formula/code | `[U]` verbatim — never reformat |
| AI's structural scan / verdict block | `[SKIP]` unless user explicitly built that format |
| User's question to AI | Often `[SKIP]` — but check if the question itself defines a concept |
| Long AI explanation following a one-line user prompt | User prompt = `[U]`, AI response = `[AI]` backing if relevant |
