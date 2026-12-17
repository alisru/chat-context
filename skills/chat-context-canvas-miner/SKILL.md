---
name: chat-context-canvas-miner
description: Resolve [[CANVAS:...]] placeholders, read full Canvas bodies, find unexported artifacts, and surface unfinished tool/paper ideas via chat-context MCP.
---

# Chat Context Canvas & Idea Miner

## 1. Reading Full Canvas Content
Transcripts from scraped Gemini chats show `[[CANVAS: <title>]]` placeholders instead of the full document body.
- Call `list_canvases(query="...", chat_id="...")` to locate the artifact.
- Call `get_canvas(canvas_id="<id or title>")` to retrieve the full unredacted text.

## 2. Finding Unexported Canvases (`orphaned_canvases`)
- Call `orphaned_canvases(limit=40)` to list Canvas documents created in chats that do not yet match any `.md` file in `canvases/`.
- Pair with `get_canvas` to inspect and export any valuable drafts.

## 3. Surfacing Unbuilt Proposals (`unfinished_ideas`)
- Call `unfinished_ideas(limit=30)` to extract recurring `"we should build..."` / `"need a script..."` / `"todo"` prompts across past sessions.
