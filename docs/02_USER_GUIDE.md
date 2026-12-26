# Chat Context `v2.10.0` — Complete Install, Usage & Function Reference

This guide covers everything you need to install, configure, and use **Chat Context `v2.10.0`**: the local server, Chrome extension, Web Dashboard, Auto-Scribe, Gen-6 Fractal search backend, cloud/Git sync, and every MCP tool and parameter.

---

## 1. Installation

### 1.1 System Requirements
- **OS**: Windows 10/11, macOS 12+, or Linux (x86_64 / ARM64)
- **Python**: 3.10 or newer
- **Browser**: Chrome, Edge, Brave, or any Chromium browser (for automatic capture & Side Drawer)
- **RAM**: ~150–400 MB typical (Gen-6 `FractalPDX` holds 1,000,000 vectors in 70.6 MB RAM)

### 1.2 Extract & Create Virtual Environment
Unzip `chat_context_v2.10.0_release.zip` to a permanent folder (for example `C:\Tools\chat_context` or `~/chat_context`), then create a Python virtual environment and install dependencies:

```bash
cd chat_context_v2.10.0
python -m venv .venv

# Windows (PowerShell)
.venv\Scripts\Activate.ps1

# macOS / Linux
source .venv/bin/activate

pip install -r requirements.txt
```

### 1.3 Start the Local Server
```bash
# Foreground server on http://127.0.0.1:8787
python -m ctx.server

# Or run with the desktop System Tray controller
python -m ctx.tray
```
Verify the server is healthy by opening **http://127.0.0.1:8787** (Dashboard) or visiting `http://127.0.0.1:8787/api/organize/stamp`.

### 1.4 Install the Chrome Extension
1. Navigate to `chrome://extensions` in your browser.
2. Toggle **Developer mode** ON (top right).
3. Click **Load unpacked** and select the `extension/chrome_extension` folder inside your Chat Context directory.
4. Pin the **Chat Context** icon to your toolbar.
5. Refresh any open Gemini, Claude, ChatGPT, or NotebookLM tab.

> **Upgrading from an earlier version?** Overwrite your files (or extract the drop-in patch), restart `python -m ctx.server`, and click the **Reload (↻)** icon on the Chat Context extension card in `chrome://extensions`. The database automatically runs idempotent `ALTER TABLE` migrations on startup — your existing chats and canvases are preserved.

### 1.5 Connect AI Clients (MCP Setup)
Run the automated configurator to register Chat Context with up to 10+ local AI clients (Claude Desktop, Cursor, Windsurf, VS Code, Claude Code, Gemini CLI, Antigravity, Zed, etc.):

```bash
python -m ctx.setup_mcp
```

**Manual stdio MCP entry** (if configuring a custom client):
```json
{
  "mcpServers": {
    "chat-context": {
      "command": "/path/to/.venv/bin/python",
      "args": ["-m", "ctx.mcp_server"]
    }
  }
}
```
Append `"--full"` to `args` if you want all 64 individual tools exposed flat instead of the default 13-tool compact core (`~2,724` tokens).

**Remote HTTPS MCP (for Gemini web or cloud-hosted MCP clients)**:
```bash
cloudflared tunnel --url http://127.0.0.1:8787
```
Copy the `https://<random>.trycloudflare.com/mcp` URL into your client's custom MCP connector. See `docs/install.html` for named persistent tunnels and auth token setup.

---

## 2. Configuration (`config.json` / `ctx/config.py`)

Chat Context stores user settings in `config.json` at the repo root (auto-created with safe defaults):

| Key | Default | Description |
| :--- | :--- | :--- |
| `port` | `8787` | Local FastAPI server port (`127.0.0.1`). |
| `search_backend` | `"auto"` | Vector search backend: `"auto"`, `"fractal_int8"`, `"fractal_pdx"`, or `"sqlite"`. |
| `allowed_folders` | `[]` | Local directories that `canvases(mode="list_files" / "read_file")` is allowed to inspect read-only. |
| `auto_scribe_enabled` | `false` | Optional separate `scribe.sqlite` draft/input capture across web textareas. |
| `workspace` | `"default"` | Default logical workspace name for filtering chats, canvases, and memory notes. |

---

## 3. Using the Chrome Extension & Side Drawer

The extension runs automatically on **Gemini**, **Claude**, **ChatGPT**, and **NotebookLM**:

- **Automatic Capture**: Every conversation turn, Canvas/Artifact document, served file attachment, and NotebookLM source list is synced silently to your local SQLite database (`data/context.db`).
- **Side Drawer Tabs**:
  - **📌 Related**: Live semantic + keyword matches related to your active conversation.
  - **🔎 Search**: Instant hybrid search across all past chats, messages, and Canvases.
  - **🎨 Canvases**: Browse all captured Canvases & uploaded ZIP bundles, filter by current chat, sort by Related / Recent / A-Z / Largest, or preview HTML/Markdown/Code inline.
  - **🗂️ Topics**: Navigate your auto-clustered topic hierarchy.
- **Summary Badges, General Tags & Auto-Refresh (`v2.10.0`)**:
  - Every Chat and Canvas card displays either a green **`✓ Summarized`** badge or **`○ No summary`**, along with its **`📁 project`** pill, **`#tag`** pills, and saved AI summary.
  - Click **`✨ Summary`** (or **`↻ Re-summarize`**) on any Canvas or Chat card to insert a ready-to-send prompt asking your active AI to inspect the item and save its summary, general tags, and project back via MCP (`canvases(mode="save_annotation", ...)`).
  - While the Side Drawer is open, it checks `/api/organize/stamp` every 8 seconds and **automatically updates** cards the moment an AI saves annotations over MCP — no manual refresh needed.
- **Action Buttons on Cards**:
  - **📥 Insert Full / Insert Brief**: Pastes the full Canvas or a compact continuation brief directly into your active AI composer.
  - **🔗 Link**: Inserts a clean MCP reference ID so the AI can read it on demand without bloating your prompt.
  - **▶ Continue**: Generates a compact Paragon (or optional `v57`) continuation brief with original goal, locked decisions, and open loops.
  - **👁️ View / 🧭 Dashboard**: Opens inline or jumps directly to that chat/Canvas in the local Web Dashboard.

---

## 4. Using the Web Dashboard (`http://127.0.0.1:8787`)

- **Global Hybrid Search**: Combines SQLite FTS5 BM25 with semantic vector search (`FractalInt8` / `FractalPDX`), supporting filters by source (`gemini`, `claude`, `chatgpt`, `antigravity`, `notebooklm`), speaker role (`user` / `assistant`), topic, and date range.
- **Canvas & File Explorer**: Inspect rendered Markdown, live sandboxed HTML previews, code files, and uploaded ZIP bundles (`data/mcp_uploads/`).
- **Memory Notes & Skills Library**: Browse, edit, and supersede bi-temporal memory notes, or manage reusable `SKILL.md` files synced to local agents.
- **Morning Radar & Analytics**: Review stalled threads, open loops, and cross-AI council comparisons.

---

## 5. Complete MCP Tool Reference (12 Core Tools)

By default, `python -m ctx.mcp_server` exposes **12 compact core tools** (`10,897` chars / `~2,724` tokens) with built-in context-window circuit-breakers so no tool call can overwhelm an AI's context window.

### 5.1 `list_recent`
Lists the most recent chats chronologically (newest first).
- **Parameters**: `limit` (default `20`), `source` (`gemini` / `claude` / `chatgpt` / `antigravity` / `notebooklm`), `since`, `until`, `workspace`.

### 5.2 `get_chat`
Reads chats in 4 modes (`mode`):
1. **`single`** *(default)*: Fetch turns from one chat by `chat_id` or `url`.
   - **Turn slicing**: Use `offset` (0-based turn index), `max_messages` (default `80`), and `from_end=True` to read any exact turn range `[X..Y]`.
   - **Circuit-breaker**: Hard-capped at `40,000` chars default (`120,000` max) with `next_offset` pagination.
2. **`recent_turns`**: Fetch trailing turns across one or multiple chats (`limit_chats`, `turns_per_chat`).
3. **`bulk`**: Pull multiple chats by `chat_ids` or `query`/`source`/`since`/`until`. Pass `out_path="auto"` (or a `.md`/`.json` path) to write directly to `data/exports/` and return only a compact receipt. Inline output is capped at `48,000` chars.
4. **`export_prompts`**: Export chronological user prompts on a subject directly to disk.
   - **Verbatim mode**: Set `clean=False` and `dedupe_repeated=False` to preserve 100% raw user text including repeated asks.
   - **Message-level filtering & ask counts (`v2.10.0`)**: Set **`match_messages_only=True`** and **`match_mode`** (`"keyword"`, `"exact"`, `"regex"`, or `"semantic"`) to export *only* the individual `role="user"` prompts matching your query (not unrelated turns from those chats). Returns an **`ask_counts`** receipt:
     ```json
     {
       "total_matching_prompts": 14,
       "unique_chats": 6,
       "first_asked": "2026-09-12T04:15:00Z",
       "last_asked": "2026-12-14T03:20:00Z",
       "per_chat_counts": [...]
     }
     ```

### 5.3 `get_context_pack`
Assembles a token-budgeted excerpt bundle (`12,000` chars default, `30,000` max) from one or more `chat_ids` targeted to a specific `query`.

### 5.4 `search_chats`
- **`mode="hybrid"`** *(default)*: Hybrid FTS5 + Gen-6 vector search. Supports `query`, `k`, `source`, `role` (`"user"` / `"assistant"`), `since`, `until`, `workspace`.
- **`mode="related"`**: Find chats semantically related to a given `chat_id`.

### 5.5 `continue_chat`
- **`mode="continue"`**: Paragon (default) or `v57` continuation packet extracting goal, locked decisions, open loops, canvases, and related sessions.
- **`mode="digest"`**: Fast extractive summary of a chat.
- **`mode="handoff"`**: Cross-AI baton handoff packet formatted for pasting or passing to a different AI model.

### 5.6 `canvases`
Unified Canvas, local file, ZIP upload, and AI organization hub:
- **`mode="list"`**: Search or list captured Canvases (`query`, `chat_id`, `workspace`, `limit`).
- **`mode="get"`**: Read a Canvas by `canvas_id` (hard-capped at `32,000` chars default, `120,000` max, with `offset`/`next_offset` pagination).
- **`mode="list_files"` / `"read_file"`**: Read-only browsing of files and `.zip` entries inside configured `allowed_folders` (`path`, `glob`, `zip_entry`, `offset`; capped at `32,000` chars).
- **`mode="upload_zip"` (`v2.10.0`)**: Safely upload a `.zip` bundle via `zip_b64` (base64) or `source_path`, with optional `filename`, `project_name`, `title`, `summary`, `tags`. Enforces zip-slip protection (`..` / absolute paths blocked) and archive-bomb size limits (`25 MB` zip / `60 MB` extracted), stores under `data/mcp_uploads/<project>/`, indexes text previews, and registers a searchable Canvas.
- **`mode="queue_unsummarized"` (`v2.10.0`)**: Delta-only queue returning `canvases` or `chats` (`kind`) that are missing summaries/tags or were updated after `summarized_at`, together with compact previews and an embedded `instructions` block telling the AI how to annotate and batch-save in one step.
- **`mode="save_annotation"` (`v2.10.0`)**: Save AI-generated `summary`, `topics` (for chats), general `tags` (flat list `["mcp", "search"]` or grouped map), and `project_name` for a single item (`target_type`, `target_id`) or a batch (`items=[...]`).
- **`mode="assign_project"` (`v2.10.0`)**: Assign or move one or more canvases/chats into a named `project_name`.
- **`mode="list_by_project"` (`v2.10.0`)**: Filter canvases or chats by `project_name` and/or `tag`, sorted by `updated`, `first_seen`, `title`, `type`, or `project`, with per-project counts.
- **`mode="get_taxonomy"` (`v2.10.0`)**: Returns the active tag taxonomy (`preset="general"` by default, or any custom preset supplied by an enabled local plugin) merged with any custom sub-tags learned in `data/taxonomy.json`.

### 5.7 `memory_notes`
Persistent bi-temporal notes (`mode`: `list`, `save`, `update`, `supersede`). Superseding an outdated note preserves audit history while marking only the latest fact active.

### 5.8 `skills`
Manage reusable `SKILL.md` agent playbooks (`mode`: `list`, `get`, `save`, `sync`). `sync` mirrors saved skills into local agent directories.

### 5.9 `notebook`
- **`mode="overview"`**: Inspect captured NotebookLM sources and studio items.
- **`mode="suggest_sources"`**: Recommends local chats and Canvases that belong in a NotebookLM notebook but haven't been added yet.

### 5.10 `cross_ai_insights`
- **`mode="council"`**: Compare how Gemini, Claude, and ChatGPT approached the same topic across parallel threads.
- **`mode="critic"`**: Check a new proposal against past superseded decisions and lessons learned.

### 5.11 `idea_and_lineage`
- **`mode="radar"`**: Daily open loops and active threads.
- **`mode="stalled"`**: Threads that went quiet before resolution.
- **`mode="unfinished"`**: Unbuilt ideas and deferred tasks.
- **`mode="concept_evolution"`**: Chronological trace of how a concept evolved across your chats.

### 5.12 `graph_context`
Traverses 1–2 hops across the local knowledge graph (`kg_nodes` / `kg_edges`) starting from a chat, Canvas, file path, or concept.

---

## 6. CLI Utilities, Sync & Troubleshooting

### Useful CLI Commands
```bash
# Run environment diagnostics (Python version, SQLite FTS5, embeddings, port availability)
python -m ctx.env_doctor

# Configure Google Drive or Git backup/sync for your data directory
python setup_sync.py

# Run the full unit test suite (215 tests)
python -m unittest discover -s tests -p "test_*.py"
```

### Key Local REST Endpoints
- `GET /api/canvases/recent` & `POST /api/canvases/query` — Ranked Canvases with `summary`, `has_summary`, `tags`, `project_name`, `summarized_at`.
- `POST /api/related_live` & `GET /api/related/{cid}` — Related chats enriched with saved annotations.
- `GET /api/search` — Full hybrid search API.
- `GET /api/organize/stamp` — Returns `latest_summarized_at` for zero-overhead live UI auto-refresh.

### Common Troubleshooting
- **Extension shows old version or old layout**: Open `chrome://extensions`, click **Reload (↻)** on Chat Context, and hard-refresh (`Ctrl+Shift+R`) your Gemini/Claude tab.
- **Gemini `@`-mentions menu shows a broken image icon next to Chat Context**: Gemini's custom-MCP `@` menu currently renders `<img class="at-mentions-v2-item-icon" src="">` (empty `src`) because Gemini does not yet populate icons from MCP `serverInfo.icons` for custom connectors (this is a Gemini UI bug, not an ngrok/hosting problem). Reload the **Chat Context Sync** Chrome extension in `chrome://extensions` and refresh Gemini — `content.js` automatically replaces the empty-`src` broken icon with the crisp inline Chat Context SVG.
- **Refreshing MCP connector metadata in Gemini**: Use **Remove** (then hard-reload and re-add your `/mcp?token=...` URL) rather than **Disconnect**; Disconnect keeps cached connector metadata whereas Remove forces a clean `initialize` + `tools/list` sync.
- **Server port `8787` already in use**: Close any existing `ctx.tray` or `ctx.server` process, or change `"port"` in `config.json`.
- **AI client doesn't see new `v2.10.0` modes**: Restart your AI desktop client (Claude Desktop / Cursor / etc.) so it re-fetches `tools/list` from `ctx.mcp_server`.
- **Database locked errors**: Ensure only one `ctx.server` instance is running against `data/context.db`.

## Importing Exports, Sharing Read-Only Canvases & Live Canvas Patching (v2.10.0)
### Bulk Export Ingestion (Single File or Mixed Folder)
Open **Dashboard → Setup & Tools → Import AI Exports (Google Takeout · Claude · ChatGPT)**. Pick a single `.zip`/`.json`/`.html`/`.md` file or a folder containing exports from all platforms together, then click **Ingest Path** (or use **Upload Files / Upload Folder** from the browser).

### Read-Only Public Share Keys (MCP, API & Web Viewer)
Open **Dashboard → Setup & Tools → Read-Only Public Share Keys (MCP & API)**, choose scopes (`Canvases` by default) and optional specific Canvas IDs or expiry days, and click **Create Read-Only Key**. Chat Context automatically detects your active ngrok/tunnel URL and provides one-click **Copy MCP Link**, **Copy API Link**, **Open Viewer**, and **Revoke** buttons.

### Surgical Canvas Tree Patching
When iterating on a large Canvas, an MCP-connected AI can call `canvases(mode="outline")`, read one node via `canvases(mode="get_node", node_id="n2")`, and apply a targeted edit via `canvases(mode="patch_node")`. If that Canvas is open in Gemini's side panel, the Chrome extension's `CanvasPatchBridge` injects the updated document live within ~2.5 seconds.
