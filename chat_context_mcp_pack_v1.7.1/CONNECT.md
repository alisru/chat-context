# Chat Context MCP — AI Connection Guide

Connect any local or web AI client to your unified **Chat Context** memory bank (`chats.sqlite`: Gemini, Takeout, ChatGPT, Claude, and Antigravity sessions).

---

## 1. Web AIs (Gemini Web, Claude.ai, Remote Agents)

- **Streamable HTTP MCP URL (with token):**
  `https://<YOUR_TUNNEL_DOMAIN>/mcp?token=<YOUR_API_TOKEN>`
- **Alternative (if the client supports custom Bearer headers):**
  - URL: `https://<YOUR_TUNNEL_DOMAIN>/mcp`
  - Header: `Authorization: Bearer <YOUR_API_TOKEN>`
- **ChatGPT Custom GPT Actions (OpenAPI):**
  - Schema URL: `https://<YOUR_TUNNEL_DOMAIN>/openapi.json?token=<YOUR_API_TOKEN>`

*(Your local API token is generated in `data/api_token.txt` on first run. Start `start_chat_context.bat` to launch both the FastAPI server on `127.0.0.1:8767` and `ngrok`, reading an optional static domain from `data/ngrok_url.txt`.)*

---

## 2. Local Desktop & IDE AIs (Antigravity, Claude Desktop, Cursor, Windsurf, VS Code)

### Option A — Local HTTP MCP (when `start_chat_context.bat` is running)
```json
{
  "mcpServers": {
    "chat-context": {
      "url": "http://127.0.0.1:8767/mcp"
    }
  }
}
```

### Option B — Stdio MCP (works even when the HTTP server is stopped)
```json
{
  "mcpServers": {
    "chat-context": {
      "command": "<PATH_TO_CHAT_CONTEXT>\\.venv\\Scripts\\python.exe",
      "args": ["-B", "-m", "ctx.mcp_server"],
      "cwd": "<PATH_TO_CHAT_CONTEXT>",
      "env": {
        "PYTHONPATH": "<PATH_TO_CHAT_CONTEXT>"
      }
    }
  }
}
```

---

## 3. Available Tools (19 Total)

| Tool | Purpose |
| :--- | :--- |
| `get_chat_by_url` | Fast O(1) lookup by chat URL (Gemini/Claude/ChatGPT) returning metadata, recent turns, and canvas summaries for self-preloading. |
| `get_digest` | Zero-cost extractive multi-resolution summary of any chat (`chat_id`/`url`) or topic cluster (`topic_id`/`topic_name`). |
| `list_recent` | List newest chats chronologically (`limit`, `source`, `since`, `until`). |
| `get_recent_turns` | Pull the last `N` turns of a chat or across the `N` newest chats. |
| `search_chats` | Hybrid FTS5 + semantic vector search (`mode`: `hybrid`/`semantic`/`exact`, `sort`: `relevance`/`recent`). |
| `get_chat` | Read transcript with `offset`, `max_messages`, `from_end=true` (for thread tails), and `clean=true`. |
| `list_canvases` | Search/list captured Canvas/artifact documents. |
| `get_canvas` | Read full content of a Canvas by ID or title. |
| `get_context_pack` | Build a token-budgeted context bundle from one or more `chat_id`s. |
| `get_related` | Find semantically similar chats for a given `chat_id`. |
| `list_topics` | List all clustered/named topics with chat counts. |
| `vft_timeline` | VFT milestones, monthly activity, concept emergences, and canvas deliverables. |
| `orphaned_canvases` | Canvases in `chats.sqlite` not yet matched to `.md` files in `_VFT MD`. |
| `concept_evolution` | Chronological trace of any term/concept across all chats. |
| `unfinished_ideas` | Unbuilt tools, scripts, and recurring proposals from user prompts. |
| `save_memory_note` | Pin or upsert a persistent note, decision, preference, or env note into `chats.sqlite` (supports `category`, `expires_at`, `supersede_previous`). |
| `update_memory_note` | Update an existing memory note's content, tags, category, or status (`active`/`superseded`/`archived`). |
| `supersede_memory_note` | Bi-temporal fact update: record a new active note and mark an older `note_id` as `superseded` without deleting history. |
| `list_memory_notes` | Query saved memory notes (defaults to `active`, non-expired notes). |

---

## 3. 1-Click Auto-Setup & New v1.7.0 Tools

Run once from the Chat Context folder to automatically configure **Claude Desktop, Claude Code, Cursor, Windsurf, Codex CLI, and Gemini CLI** (with atomic `.bak` backups):

```bash
python -m ctx.setup_mcp --all
```

### New in v1.7.0
- **`graph_context`**: Traverse the bi-temporal entity/canvas/chat knowledge graph (`kg_nodes` / `kg_edges`) around any entity key, coordinate (`Q1.1.1`), backticked symbol, or `chat_id`.
- **`export_rules_pack`**: Export active `memory_notes` directly into `.cursor/rules/chat-context.mdc`, `CLAUDE.md`, and `.windsurf/rules/chat-context.md`.
- **`workspace` scoping**: Isolate or filter chats, canvases, and memory notes by project workspace (`default` by default).
- **Local Client Watchers**: Auto-ingest transcripts from Claude Code, Codex CLI, Gemini CLI, and Cursor (`python -m ctx.watchers` or via the Setup drawer in the web UI).
