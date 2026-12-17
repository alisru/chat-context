---
name: chat-context-memory-bank
description: Use the chat-context MCP server as persistent working memory across sessions by reading pinned notes at startup and saving key decisions, preferences, and project state.
---

# Chat Context Memory Bank

Use this workflow to give stateless/web AI sessions persistent cross-thread memory.

## 1. Session Start Warm-Up
When starting a new thread on an ongoing project:
1. Call `list_memory_notes(limit=15)` to load pinned preferences, architectural decisions, and active context.
2. Call `get_recent_turns(limit_chats=3, turns_per_chat=4)` to see what the user was most recently working on.

## 2. Pinning & Versioning Decisions (Bi-Temporal Memory)
Whenever the user establishes a durable rule, architectural choice, or project milestone worth remembering across future chats:
- Call `save_memory_note(title="...", content="...", entity_key="...", category="decision|env|preference", tags="...", supersede_previous=true)` with concise, concrete facts (include exact file paths, URLs, or constraints rather than vague summaries).
- Use `update_memory_note(note_id, ...)` to refine a note's text, tags, or status (`active`, `superseded`, `archived`).
- Use `supersede_memory_note(old_note_id, title="...", content="...")` when an older fact changes so audit history is preserved without poisoning active recall.
- Use `list_memory_notes(at_time="2026-12-01T00:00:00Z", entity_key="...")` for point-in-time historical lookup.

## 3. Checking Before Re-Doing Work
Before proposing a new script, architecture, or doc, call `search_chats` or `list_memory_notes` to check if it was already built, rejected, or partially implemented in another AI client.
