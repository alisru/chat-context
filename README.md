<!-- mcp-name: io.github.alisru/chat-context -->
# Chat Context `v2.11.9`

> *Developed by and for people with short-term memory loss — and that includes AI.*

**Local-first AI memory, cross-platform chat & Canvas archive, Gen-7 Fractal vector search, surgical Canvas tree patching, read-only public share keys, and an 18-tool compact MCP server (15 core + 3 routers; 69 full tools)** for Gemini, Claude, ChatGPT, Antigravity, Cursor, Windsurf, and NotebookLM.

Everything runs on your own machine in SQLite + compact local indexes — zero cloud lock-in, zero surveillance daemons, zero background API bills.

## Highlights in `v2.11.9`

- **Native Desktop Control Panel (`ctx/control_panel.py`)**: Dedicated desktop window with live server/MCP logs, Start/Restart/Stop, ngrok tunnel management, MCP dev safety toggles, Git checkpoint/rollback, and clean shutdown on close.
- **Multi-Account Google Drive Stub Hydration (`ctx/sync_setup_helper.py`, `ctx/ingest.py`)**: Automatically hydrates `gdrive_link` stubs at ingest time (plus parallel bulk hydration across all linked `rclone` Drive accounts).
- **Remote Git Repo & Folder Browser + Direct OS Source Picker (`ui/index.html`, `ctx/server.py`)**: Browse GitHub repos, branches, and remote folders directly in Settings, and add local Source Folders in one click via the OS folder picker.

- **AI-Driven Delta Summarization & General Tagging (`canvases`)**: Connected AIs pull only unsummarized chats or canvases via `queue_unsummarized` (with embedded 1-step instructions) and write concise summaries, general tags, and project buckets straight back into SQLite via `save_annotation` — no copy-paste loops, no offline API keys.
- **Live Summary & Tag Visibility + Auto-Refresh**: Side Drawer cards (Canvases, Related, Search) display `✓ Summarized` / `○ No summary` badges, `📁` project pills, `#tag` pills, and inline summaries, and auto-refresh via `/api/organize/stamp` the moment an AI saves an annotation over MCP.
- **Reflective `✨ Summary` Button**: Click `✨ Summary` on any Canvas or Chat card in the Chrome Side Drawer to prompt the AI to summarize, tag, and save directly back into Chat Context over MCP.
- **Safe MCP ZIP Uploads (`canvases(mode="upload_zip")`)**: Let an AI hand a `.zip` bundle back directly into `data/mcp_uploads/<project>/` with zip-slip & archive-bomb validation, automatic text preview indexing, and Canvas registration.
- **Message-Level Verbatim Prompt Exporter (`get_chat(mode="export_prompts", match_messages_only=True)`)**: Filter individual `role="user"` prompts across your history (`keyword`, `exact`, `regex`, or `semantic`), write a 100% verbatim chronological `.md` or `.json` file to disk, and get an exact `ask_counts` receipt (`total_matching_prompts`, `unique_chats`, `first_asked`, `last_asked`, `per_chat_counts`).
- **Surgical Canvas Tree Patcher & Live Gemini DOM Bridge (`ctx/canvas_tree.py`, `canvas_patch_bridge.js`)**: Read compact heading/symbol outlines (`get_canvas_outline`), fetch a single section (`get_canvas_node`), and commit SHA-256-guarded surgical patches (`patch_canvas_node`) that inject live into Gemini's open `immersive-panel` Canvas without rewriting untouched lines.
- **Scoped Read-Only Public Share Keys (`ctx/share_keys.py`, `/mcp/readonly`, `/api/public/*`, `/public`)**: Share specific canvases (or Chats/Memory/Skills) via read-only MCP, Public REST API, or a dark-mode browser viewer with automatic ngrok/tunnel URL detection, local `file_path` stripping, zero write/upload permissions, and instant revocation.
- **Unified Multi-Platform Export Ingestion (`ctx/importers.py`, `/api/import/archive`, `/api/import/upload`)**: Drop Google Takeout `.zip`/HTML/JSON, ChatGPT `conversations.json`/`.zip`, Claude exports, CAS, and `.md`/`.txt` into one mixed folder (or pick a single file) with native OS pickers and zero-dependency stdlib browser uploads.
- **Gen-7 Fractal SearchBody (`ctx/fractal_v7/`, default `fractal_v7_pdx74_simd`)**: Upgrades Gen-6 with Kadanoff-Baker C-SIMD PDX-74 (`pdx_tail_simd.c`), Ion-Channel Organelle gates (`AnisotropyIonGate` + `TombstoneGate`), and VFT Duality Motion chunking (**229/229** unit tests passing).
- **Gen-6 Fractal SearchBody (`ctx/fractal_v6/`)**: Pure NumPy + SQLite vector search reaching **0.9980 Recall@10** at **1,000,000 × 384-d** vectors in **1.35 ms** p50 (`FractalInt8`) or **2.31 ms** p50 in just **70.6 MB** RAM (`FractalPDX`, 74 B/vector), strictly single-threaded (`OPENBLAS_NUM_THREADS=1`).
- **Context-Window Circuit-Breakers**: Hard character caps and offset pagination on `get_canvas`, `get_chat`, `get_chats_bulk`, `read_file`, and `get_context_pack` so no single MCP call can blow up an AI's context window.
- **18-Tool Compact Default MCP Surface (15 Core + 3 Routers)**: Packs all **69 full tools** (available via `--full`) behind a compact default schema surface with 15 core tools and 3 mode routers.

## Quick Start

### 1. Prerequisites
- Python **3.10+**
- Google Chrome / Edge / Brave (for the browser capture extension)

### 2. Install Dependencies
```bash
python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# macOS / Linux:
source .venv/bin/activate

pip install -r requirements.txt
```

### 3. Start the Local Server (or System Tray)
```bash
# Run the web Dashboard + API on http://127.0.0.1:8767
python -m ctx.server

# Or launch with the Windows/desktop system tray icon
python -m ctx.tray
```
Open **http://127.0.0.1:8767** in your browser to view the Dashboard.

### 4. Load the Chrome Extension
1. Open `chrome://extensions` and enable **Developer mode**.
2. Click **Load unpacked** and select `extension/chrome_extension/`.
3. Open Gemini, Claude, ChatGPT, or NotebookLM — chats, Canvases, and served files sync automatically to your local server, and the Side Drawer gives you live Related chats, Search, Canvases, and Topics.

### 5. Connect Your AI Clients (1-Click MCP Setup)
```bash
# Auto-configure Claude Desktop, Cursor, Windsurf, VS Code, Gemini CLI, Claude Code, Antigravity, etc.
python -m ctx.setup_mcp
```
For web-based AI clients that require a remote HTTPS MCP endpoint (such as Gemini web custom MCP), run a tunnel (`cloudflared tunnel --url http://127.0.0.1:8767`) and paste the generated HTTPS URL into your client's MCP settings. See [`docs/install.html`](docs/install.html) for step-by-step screenshots and tunnel setup.

## The Compact MCP Tool Surface (18 Tools: 15 Core + 3 Routers)

| Tool | Modes / Actions | Purpose |
| :--- | :--- | :--- |
| `list_recent` | — | Chronological list of recent chats with source/date filters. |
| `get_chat` | `single`, `bulk`, `export_prompts`, `recent_turns` | Turn-sliced reading (`offset`, `max_messages`, `from_end`), bulk extraction, and verbatim user-prompt export (`match_messages_only=True` + `ask_counts`). |
| `get_context_pack` | — | Token-budgeted excerpt bundle from one or more chats for a query. |
| `search_chats` | `hybrid`, `related` | Hybrid FTS5 + vector search (with role/source/date filters) and related-chat discovery. |
| `continue_chat` | `continue`, `digest`, `handoff` | Beginning/Middle/End continuation arc, extractive digest, or cross-AI baton handoff packet. |
| `canvases` | `list`, `get`, `list_files`, `read_file`, `upload_zip`, `queue_unsummarized`, `save_annotation`, `assign_project`, `list_by_project`, `get_taxonomy` | Read Canvases & local allowed folders/ZIPs, safely upload ZIP bundles, and run AI-driven delta summarization, general tagging, and project organization. |
| `memory_notes` | `list`, `save`, `update`, `supersede` | Bi-temporal persistent memory notes with supersession history. |
| `skills` | `list`, `get`, `save`, `sync` | Reusable `SKILL.md` library synced across local agent folders. |
| `notebook` | `overview`, `suggest_sources` | Inspect captured NotebookLM sources/studio items and suggest missing local chats/canvases. |
| `cross_ai_insights` | `council`, `critic` | Compare parallel Gemini/Claude/ChatGPT threads or check proposals against past superseded lessons. |
| `idea_and_lineage` | `radar`, `stalled`, `unfinished`, `concept_evolution` | Surface open loops, stalled threads, unbuilt ideas, and concept evolution. |
| `graph_context` | — | 1–2 hop knowledge-graph traversal from a chat, canvas, file path, or concept. |

Run `python -m ctx.mcp_server --full` to expose all 69 full tools instead of the default 18-tool compact surface (15 core + 3 routers).

## Documentation

- [**In-Depth User Guide & Complete Function Reference (`docs/02_USER_GUIDE.md`)**](docs/02_USER_GUIDE.md) — Complete installation, configuration, Dashboard, Extension, Auto-Scribe, MCP tool schemas, CLI, and troubleshooting.
- [**Overview & Feature Catalog (`docs/01_OVERVIEW_AND_FEATURES.md`)**](docs/01_OVERVIEW_AND_FEATURES.md) — Capability breakdown through `v2.10.0`.
- [**Visual Install, Tunnel & Cloud Sync Guide (`docs/install.html`)**](docs/install.html) — Step-by-step browser-viewable setup page.
- [**Product Overview & Interactive Demo (`docs/landing.html`)**](docs/landing.html) — Interactive showcase with live Dashboard & Side Drawer previews and benchmark tables.
- [**Architecture Deep Dives**](docs/03_ARCHITECTURE_AND_HOW_IT_WORKS.md) — Internal design, [Search & Skills (`v2.2`)](docs/05_SEARCH_AND_SKILLS_ARCHITECTURE_V2.2.md), and [Storage & Geometry (`v2.3`)](docs/06_STORAGE_AND_GEOMETRY_ARCHITECTURE_V2.3.md).
- [**Full Changelog (`CHANGELOG.md`)**](CHANGELOG.md) — Release history from `v1.7.0` through `v2.10.0`.

## Running Tests

```bash
python -m unittest discover -s tests -p "test_*.py"
```
All **215 unit tests** run in ~4 seconds with zero external network calls.

## Credits & License

- **Author:** Jarrod Hamilton ([@alisru](https://github.com/alisru))
- **License:** [MIT License](LICENSE) — free to use, modify, and distribute with attribution.

## Support / Donations

If you find Chat Context useful, sponsorship/donation links will be listed here (configure `.github/FUNDING.yml` to enable the GitHub **Sponsor** button).
