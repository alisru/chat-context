"""Single-source help guide powering both the MCP `help` tool and the UI `? Guide` drawer."""

from __future__ import annotations

from typing import Any

HELP_TOPICS: dict[str, dict[str, Any]] = {
    "quickstart": {
        "title": "Quickstart & First Win",
        "summary": "60-second setup, Chrome extension capture, MCP connection, and a 2-minute first-win checklist.",
        "markdown": (
            "1. Start the server (`python -m ctx.server` on `127.0.0.1:8767`) and open the Control Panel or Dashboard.\n"
            "2. Load `extension/chrome_extension` in `chrome://extensions` (Developer mode -> Load unpacked) and refresh your AI tab.\n"
            "3. Run `python -m ctx.setup_mcp` (supports `--status` and `--dry-run`) or connect your MCP client to `/mcp` (use `/mcp/readonly` for `ctx_ro_...` share keys).\n\n"
            "First 2-minute check:\n"
            "- Open the side drawer -> **Related** -> check 1-3 chats -> **Insert Pack** (or **Copy Pack**).\n"
            "- Save a Markdown doc or HTML app to Canvas and verify live reload plus version history.\n"
            "- Open **Console** if auto-popup or tunneling needs a check."
        ),
    },
    "overview": {
        "title": "Overview & Endpoints",
        "summary": "What Chat Context exposes, which scoped endpoint to use, and which tool to reach for first.",
        "markdown": (
            "Chat Context indexes your local AI chats, captured canvases, memory notes, and local project files "
            "behind a local HTTP + Streamable HTTP MCP server.\n\n"
            "Scoped MCP endpoints:\n"
            "- `/mcp` — Full admin toolset (reads, canvases, local_dev, git, memory, skills).\n"
            "- `/mcp/readonly` — Share-key read-only subset (`ctx_ro_...` keys only; always includes `help`).\n"
            "- `/mcp/chats` — Chat search, reading, digests, topics, and lineage tools.\n"
            "- `/mcp/canvases` — Chat tools + canvas read/save/outline/node-patch tools.\n"
            "- `/mcp/files` — Canvas tools + `canvases` file/staging/ledger modes (and direct `list_files`, `read_file`, `grep_files`, `patch_local_file`, `drive_bridge`).\n"
            "- `/mcp/git` — File tools + `git` inspection and safe non-force commits/pushes.\n"
            "- `/mcp/dev` — Optional admin-only loopback proxy to `dev_runner_mcp` (off by default).\n\n"
            "Start here:\n"
            "- Find past context: `search_chats(query=...)` or `get_context_pack(query=...)`.\n"
            "- Read a known thread: `get_chat(mode='single', chat_id=...)`.\n"
            "- Inspect code (full `/mcp`): `local_dev(mode='grep_files', path='ctx', query=...)` then batch `read_file` (on `/mcp/files`, use `canvases` or direct aliases).\n"
            "- Safe code edit (full `/mcp`): `local_dev(mode='patch_file', agent_id='...', patches=[...])` (on `/mcp/files`, use `canvases(mode='patch_file', ...)` or `patch_local_file`)."
        ),
    },
    "editing": {
        "title": "Safe Editing & Git",
        "summary": "Atomic `patch_file` hunks, `agent_id`, staging queue, protected files, and UTF-8 rules.",
        "markdown": (
            "Use `local_dev(mode='patch_file', agent_id='<name>', reason='...', patches=[...])` on full `/mcp` (or `canvases(mode='patch_file', ...)` / `patch_local_file` on `/mcp/files` & `/mcp/git`) for all local edits.\n\n"
            "Best practices:\n"
            "- Pass a descriptive `agent_id` on every `patch_file` call for ledger tracking.\n"
            "- Batch multiple files in a single `patches` array with `expected_sha256` from `read_file`.\n"
            "- Multiple hunks for the SAME file in one batch are merged automatically into one multi-hunk edit; "
            "or pass a single item per file with `edits=[{old_text, new_text}, ...]` directly.\n"
            "- Always check `git(mode='status')` before committing so unrelated concurrent edits stay untouched.\n"
            "- If a file is locked or needs review, pass `stage=true` and inspect with `list_staged`, `apply_staged`, or `drop_staged`.\n"
            "- Run targeted tests via `local_dev(mode='run_tests', pattern='test_a.py,test_b.py')`.\n"
            "- Queue a restart after Python edits via `local_dev(mode='restart_server', reason='...')`.\n\n"
            "Protected files & directories (blocked from `patch_file`):\n"
            "- Files: `config.json`, `api_token.txt`, `.env`, and `self_dev_config.json`.\n"
            "- Directories: `.git`, `.venv`, `venv`, `node_modules`, `__pycache__`, and `data`.\n\n"
            "Windows encoding note:\n"
            "- Always write `config.json` as UTF-8 **without BOM** (Chat Context readers also use `utf-8-sig` defensively)."
        ),
    },
    "reading": {
        "title": "Reading & Search",
        "summary": "When to use `search_chats` vs. `get_context_pack`, `grep_files`, `get_chat`, and pagination.",
        "markdown": (
            "Choose the narrowest read call to keep context tight:\n\n"
            "- `search_chats(mode='hybrid', query=...)` — Ranked chat hits across FTS5 + vector embeddings; "
            "use `mode='related'` with `chat_id` for similar threads.\n"
            "- `get_context_pack(chat_ids=[...], query=...)` — Token-budgeted excerpt bundle from selected chats.\n"
            "- `get_chat(mode='single', chat_id=...)` — Read one chat (supports `recent_turns`, `bulk`, `export_prompts`).\n"
            "- `list_recent(limit=..., source=..., since=..., until=...)` — Chronological listing (newest first).\n"
            "- `local_dev(mode='grep_files', path='ctx', query=...)` — Scoped regex/text search; always pass a narrow `path`.\n"
            "- `local_dev(mode='read_file', items=[{path, start_line, end_line, zoom}])` — Batch read slices; "
            "use `zoom='outline'` on large files (`ctx/server.py`, `ctx/mcp_server.py`, `ui/index.html`).\n"
            "- Canvases: `canvases(mode='outline', canvas_id=...)` then `get_node` / `patch_node` instead of reading whole HTML files.\n"
            "- `local_dev(mode='list_files', ...)` — filter with `glob` (fnmatch on filename) or `query` "
            "(case-insensitive substring on full path); `compact=true` trims fields.\n"
            "- Paginate with `offset` and `limit` on `list_files` / `grep_files` / `list` calls."
        ),
    },
    "ui": {
        "title": "Desktop UI & Console",
        "summary": "Quick navigation map for the web app, Console controls, Source Folders, Skills, and Canvases.",
        "markdown": (
            "Main navigation areas:\n"
            "- **Chats view** — Semantic search bar, `Sync`, `Export All`, Workspace filter, and `Auto-Popup Canvases on AI Edit` toggle.\n"
            "- **Canvases & Hosted Apps** — Captured HTML/Markdown/code artifacts with live preview and surgical section patching.\n"
            "- **Console (`ctx/control_panel.py`)** — Server start/stop/restart, live logs, Start/Stop **Dev Runner (`:8770`)**, "
            "Show/Copy API token, Copy Public MCP URL, and Check Update.\n"
            "- **Source Folders** — Configured local folders allowed for `local_dev` file reads/edits and Git controls.\n"
            "- **Skills** — Reusable `SKILL.md` library browseable via UI and MCP (`skills` tool / `/api/skills`).\n"
            "- **`? Guide` drawer** — Opens this single-source guide inside the UI (`GET /api/help`)."
        ),
    },
    "dev_runner": {
        "title": "Dev Runner (/mcp/dev)",
        "summary": "Running allowlisted scripts and detached dev services via the optional `/mcp/dev` proxy.",
        "markdown": (
            "Chat Context keeps `dev_runner_mcp` in a separate process (`127.0.0.1:8770`) so Chat Context restarts "
            "never kill running dev servers.\n\n"
            "Setup:\n"
            "1. Set `\"dev_runner_enabled\": true` in `config.json` (off by default).\n"
            "2. Start Dev Runner (`:8770`) from the Chat Context Console.\n"
            "3. Connect remote MCP clients to `https://<your-tunnel>/mcp/dev?token=<admin-token>` "
            "(admin token required; read-only `ctx_ro_...` keys are rejected).\n\n"
            "Available tools on `/mcp/dev`:\n"
            "- `list_scripts` — Inspect allowlisted scripts/services, arg regex rules, timeouts, and running status.\n"
            "- `run_script(name, extra_args, timeout)` — Run an allowlisted one-shot script with validated args.\n"
            "- `manage_service(action, name)` — `start`, `stop`, `restart`, `status`, or `logs` for allowlisted services."
        ),
    },
}


def get_help(topic: str = "overview") -> dict[str, Any]:
    """Return structured help content for a topic, 'all', or available topic list on unknown input."""
    key = str(topic or "overview").strip().lower()
    available = list(HELP_TOPICS.keys())
    if key == "all":
        return {
            "ok": True,
            "topic": "all",
            "available_topics": available,
            "index": list(available),
            "sections": HELP_TOPICS,
        }
    entry = HELP_TOPICS.get(key)
    if entry is None:
        return {
            "ok": False,
            "error": f"Unknown help topic: {key!r}",
            "available_topics": available,
            "hint": f"Use topic='all' or one of: {', '.join(available)}",
        }
    return {
        "ok": True,
        "topic": key,
        "available_topics": available,
        "title": entry["title"],
        "summary": entry["summary"],
        "markdown": entry["markdown"],
    }
