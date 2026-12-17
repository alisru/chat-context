---
name: chat-context-recall
description: Search, browse chronologically, and read full or trailing transcripts across all archived AI chats (Gemini, Takeout, ChatGPT, Claude, Antigravity) using the chat-context MCP server.
---

# Chat Context Recall

Use this workflow whenever the user references past conversations, recent work, or cross-platform history.

## 1. Catching up on recent work ("What were we just doing?")
- Call `list_recent(limit=5)` (optionally filtered by `source` or `since`/`until` dates like `"2026-12-01"`).
- To immediately see the latest messages across recent sessions without opening each thread separately, call:
  `get_recent_turns(limit_chats=5, turns_per_chat=4)`

## 2. Finding a specific topic or thread
- Call `search_chats(query="...", k=10, mode="hybrid", sort="relevance")`.
- Use `mode="exact"` for exact identifiers, file names, error strings, or rare terms.
- Use `sort="recent"` when the user cares about the latest discussion rather than oldest/densest match.

## 3. Reading long threads cleanly
- **Tail of a long thread:** Call `get_chat(chat_id=..., max_messages=40, from_end=true)` instead of reading from `idx: 0`.
- **Paginating forward:** Use `offset` and check `total_messages` in the response.
- **Fast extractive digest:** Use `get_digest(chat_id=...)` (or `url=...`, `topic_id=...`, `topic_name=...`) for an instant summary of opening intent, canvases, and latest turns before pulling raw messages.
- **Bundling multiple threads:** Use `get_context_pack(chat_ids=[...], query="...", max_chars=12000)` to get a focused, token-budgeted excerpt pack.
