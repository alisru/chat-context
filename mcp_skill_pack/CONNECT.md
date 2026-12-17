# Chat Context MCP — AI Connection Guide (v2.9.7)

Connect any local or web AI client to your unified **Chat Context** memory bank (`chats.sqlite`: Gemini, Takeout, ChatGPT, Claude, NotebookLM, and Antigravity sessions).

## 1. Web AIs (Gemini Web, Claude.ai, Remote Agents)

* **Streamable HTTP MCP URL (with token):**
  `https://<YOUR_TUNNEL_DOMAIN>/mcp?token=<YOUR_API_TOKEN>`

* **Alternative (if the client supports custom Bearer headers):**

  * URL: `https://<YOUR_TUNNEL_DOMAIN>/mcp`

  * Header: `Authorization: Bearer <YOUR_API_TOKEN>`

* **ChatGPT Custom GPT Actions (OpenAPI):**

  * Schema URL: `https://<YOUR_TUNNEL_DOMAIN>/openapi.json?token=<YOUR_API_TOKEN>`

*(Your local API token is generated in `data/api_token.txt` on first run. Start `start_chat_context.bat` to launch the FastAPI server on `127.0.0.1:8767`, or use `start_tray.pyw` for the system tray supervisor and quick tunnels.)*

## 2. Local Desktop & IDE AIs (Antigravity, Claude Desktop, Cursor, Windsurf, VS Code)

### Option A — Local HTTP MCP (when the server is running)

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

> **Full / Advanced Mode (54 Tools):** By default, Chat Context exposes **12 consolidated core tools** (`CORE_TOOLS`) so tool schemas stay lean and fast. To expose all **54** individual tools, pass `--full` or `--advanced` in `args` (e.g. `["-B", "-m", "ctx.mcp_server", "--full"]`) or set `CHAT_CONTEXT_MCP_FULL=1` in `env`. All 54 legacy tool names remain supported as internal aliases regardless of mode.

## 3. Default Core Tools (12 Consolidated Tools)

| Tool | Modes & Purpose |
| ----- | ----- |
| `list_recent` | List newest chats chronologically (`limit`, `source`, `since`, `until`, `workspace`). |
| `get_chat` | `mode='single' \| 'bulk' \| 'export_prompts' \| 'recent_turns'`. Read transcripts (`offset`, `max_messages`, `from_end`, `clean`, `dedupe_repeated`), fetch bulk `chat_ids` with SQL-level `roles` filtering before `LIMIT`, or write clean/verbatim prompt archives straight to `out_path` (with `exclude_subagents` filtering and a compact receipt). |
| `get_context_pack` | Build a token-budgeted context bundle from one or more `chat_id`s. |
| `search_chats` | `mode='hybrid' \| 'related'`. Hybrid FTS5 + semantic vector search (`sort`: `relevance`/`recent`) or semantically related chats for a `chat_id`. |
| `continue_chat` | `mode='continue' \| 'digest' \| 'handoff'`. Gen-4 Parableic 8-Vertex continuation brief, O(1) URL lookup, extractive chat/topic digests, or cross-AI baton handoff packets. |
| `canvases` | `action='list' \| 'get'`. Search/list captured Canvas/artifact documents or read full Canvas content by ID or title. |
| `memory_notes` | `action='list' \| 'save' \| 'update' \| 'supersede'`. Query, pin, update, or bi-temporally supersede persistent notes/decisions in `chats.sqlite`. |
| `skills` | `action='list' \| 'get' \| 'save' \| 'sync'`. Discover `SKILL.md` files in `skills/` and local agent folders, fetch verbatim content, save new skills, or mirror skills to Claude/Cursor/Antigravity. |
| `notebook` | `action='overview' \| 'suggest_sources'`. Inspect captured NotebookLM sources/Studio media or extract topic tags and missing local Canvases/Chats. |
| `cross_ai_insights` | `action='council' \| 'critic'`. Discover parallel cross-platform AI sessions (Gemini vs Claude vs ChatGPT) or run `past_self_critic` against superseded decisions. |
| `idea_and_lineage` | `action='radar' \| 'stalled' \| 'unfinished' \| 'concept_evolution'`. Morning radar, stalled high-investment threads, unbuilt proposals, or chronological term evolution. |
| `graph_context` | Traverse the bi-temporal entity/canvas/chat knowledge graph (`kg_nodes` / `kg_edges`) around an entity key, coordinate (`Q1.1.1`), symbol, or `chat_id`. |

## 4. 1-Click Auto-Setup & Full Mode (54 Tools)

Run once from the Chat Context folder to automatically configure **Claude Desktop, Claude Code, Cursor, Windsurf, Codex CLI, and Gemini CLI** (with atomic `.bak` backups):

```bash
python -m ctx.setup_mcp --all
```

When `--full`, `--advanced`, or `CHAT_CONTEXT_MCP_FULL=1` is enabled, all **54** specialized tools are exposed individually—including `get_chat_by_url`, `get_chats_bulk`, `export_prompts_doc`, `get_digest`, `build_baton_handoff`, `check_memory_conflicts`, `cascade_delete_memory`, `export_rules_pack`, `export_memory_capsule`, `list_topics`, `get_topic_tree`, `orphaned_canvases`, `reconcile_canvas_threeway`, `import_canvases_folder`, `explain_retrieval`, `trace_concept_lineage`, `extract_prompt_dna`, `compute_thought_seismograph`, `find_serendipity_bridges`, `run_doctor`, `audit_index_provenance`, `get_storage_stats`, `sync_oplog_and_inbox`, `check_tunnels_and_hooks`, and `manage_workspaces`.

Native MCP `resources/list` and `resources/read` (`skill://<slug>`) are also active in both default and full modes.
