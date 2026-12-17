---
name: chat-context-self-preload
description: Fast O(1) self-lookup and pre-loading of the current chat's own ID, environment parameters, recent turns, and attached canvases directly from its URL without slow search.
---

# Chat Context Self-Preload

Use this skill at session start or after context compaction when you know your current chat URL (or conversation ID) and want to immediately pre-load your own chat context, environment parameters, or attached canvases without running slow keyword/vector searches.

## Instant Self-Lookup by URL

Call `get_chat_by_url` with your current URL (supports Gemini, Claude, and ChatGPT URLs):

```json
{
  "url": "https://gemini.google.com/app/<conversation_id>",
  "max_messages": 40,
  "from_end": true,
  "include_canvases": true
}
```

What this returns in a single O(1) indexed SQLite lookup:
- **`chat`**: Canonical `id` (e.g. `gemini-<id>`), `source`, `title`, `started`, `updated`, `n_msgs`, and normalized `url`.
- **`messages`**: The last `max_messages` turns (with `from_end: true`), cleaned of scraped UI prefixes (`You said`, etc.).
- **`canvases`**: List of attached Canvas/artifact IDs, titles, types, and sizes in this chat.

## Follow-Up Pre-Loading Patterns

1. **Read earlier turns (environment setup / initial prompt)**:
   Once you have `chat.id` (or using the same `url`), call `get_chat_by_url` with `from_end: false, offset: 0, max_messages: 20` to read the opening prompt and environment parameters.
2. **Load an attached Canvas**:
   Pick a `canvas.id` from the returned `canvases` array and call `get_canvas(canvas_id="...")`.
3. **Load pinned env/project notes**:
   Pair with `list_memory_notes(query="")` to pull any pinned preferences or environment notes.
4. **Fallback if URL is unavailable**:
   If you do not have your current URL in context, call `list_recent(limit=3)` or `get_recent_turns(limit_chats=3, turns_per_chat=6)` to locate your active thread.

## Fast Multi-Resolution Digest
- Use `get_digest(chat_id=...)` or `get_digest(url=...)` for zero-cost extractive summaries before calling `get_chat`.
