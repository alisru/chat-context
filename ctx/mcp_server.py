"""Stdio + HTTP MCP server (JSON-RPC 2.0) exposing chat_context as a full AI memory bank."""
import datetime
import io
import itertools
import json
import os
import re
import sys
import tempfile
import threading
import time
from pathlib import Path

from . import db
from .db import connect, init_db
from contextlib import contextmanager
from .export import export_rules_pack
from .graph import graph_context as _kg_graph_context
from .ingest import canonicalize_chat_ref, sanitize_scraped_turn
from .storage_codec import decompress_text


@contextmanager
def _write_tx(con):
    from .db import CHATS_WRITE_LOCK
    import sqlite3 as _sqlite3
    started = False
    with CHATS_WRITE_LOCK:
        if not con.in_transaction:
            delays = (0.3, 0.8, 1.5, 3.0)
            last_err = None
            for attempt in range(len(delays) + 1):
                try:
                    con.execute("BEGIN IMMEDIATE")
                    started = True
                    last_err = None
                    break
                except _sqlite3.OperationalError as exc:
                    msg = str(exc).lower()
                    if "locked" not in msg and "busy" not in msg:
                        raise
                    last_err = exc
                    if attempt < len(delays):
                        time.sleep(delays[attempt])
            if last_err is not None:
                raise last_err
        try:
            yield
            if started:
                con.commit()
        except Exception:
            if started and con.in_transaction:
                con.rollback()
            raise
from .insights import find_orphaned_canvases, find_unfinished_ideas, trace_concept_evolution


_mcp_fast_recall_lock = threading.Lock()
_mcp_fast_recall_singleton: tuple[tuple[str, int, int], object] | None = None


def _get_mcp_fast_recall_service(con=None):
    global _mcp_fast_recall_singleton
    from .fast_recall import FastRecallService
    db_path_str = str(db.DB_PATH)
    try:
        mtime_ns = os.stat(db.DB_PATH).st_mtime_ns
    except OSError:
        mtime_ns = 0
    try:
        wal_mtime_ns = os.stat(f"{db_path_str}-wal").st_mtime_ns
    except OSError:
        wal_mtime_ns = 0
    key = (db_path_str, mtime_ns, wal_mtime_ns)
    with _mcp_fast_recall_lock:
        if _mcp_fast_recall_singleton is not None and _mcp_fast_recall_singleton[0] == key:
            return _mcp_fast_recall_singleton[1]
        svc = FastRecallService(None)
        _mcp_fast_recall_singleton = (key, svc)
        return svc


def _clean_text(txt: str) -> str:
    return sanitize_scraped_turn("", txt or "")


def _norm_ts(ts: str) -> str:
    s = (ts or "").strip()
    if not s:
        return ""
    if len(s) == 10 and s[4] == "-" and s[7] == "-":
        return f"{s}T00:00:00Z"
    try:
        dt = datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return dt.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return s


def _norm_tags(val) -> str:
    if val is None:
        return ""
    if isinstance(val, (list, tuple, set)):
        return ", ".join(str(x).strip() for x in val if str(x).strip())
    return str(val).strip()


def _until_bound(until: str) -> str:
    u = (until or "").strip()
    if not u:
        return ""
    if len(u) == 10 and u[4] == "-" and u[7] == "-":
        return u + "~"
    return u


_FTS_RESERVED = {"AND", "OR", "NOT", "NEAR"}


def _build_fts_tokens(q: str) -> list[str]:
    raw_toks = [t for t in re.findall(r"[A-Za-z0-9_]+", q or "") if t.upper() not in _FTS_RESERVED]
    return [f'"{tok}"*' if len(tok) >= 3 else f'"{tok}"' for tok in raw_toks]


_PROTECTED_FILENAMES = {
    "api_token.txt",
    "share_keys.json",
    "self_dev_config.json",
    "sessions.json",
    "config.json",
    "rclone.conf",
    ".env",
}
_PROTECTED_SUFFIXES = (
    ".sqlite", ".sqlite3", ".sqlite-wal", ".sqlite-shm", ".sqlite-journal",
    ".db", ".db-wal", ".db-shm", ".db-journal", "-journal",
    ".pem", ".key",
)


def _is_protected_path(p: Path) -> bool:
    name_low = p.name.lower()
    if name_low in _PROTECTED_FILENAMES:
        return True
    if name_low.startswith(".env."):
        return True
    return any(part.lower() == ".git" for part in p.parts)


def _resolve_safe_export_path(raw_out: str, default_dir: Path) -> tuple[Path | None, str | None]:
    raw_str = str(raw_out)
    if "\x00" in raw_str:
        return None, "Invalid export path: null byte not allowed"
    out_p = Path(raw_str).expanduser()
    if not out_p.is_absolute():
        out_p = default_dir / out_p
    resolved = out_p.resolve()
    if _is_protected_path(resolved) or resolved.name.lower().endswith(_PROTECTED_SUFFIXES):
        return None, f"Refusing to write to protected filename or database path: {resolved}"
    from .config import get_allowed_folders
    data_dir = (db.ROOT / "data").resolve()
    allowed_roots = [
        (data_dir / "exports").resolve(),
        (data_dir / "capsules").resolve(),
        (data_dir / "prompt_exports").resolve(),
        (data_dir / "tmp_packs").resolve(),
        default_dir.resolve(),
        Path(tempfile.gettempdir()).resolve(),
        *get_allowed_folders(),
    ]
    if not any(resolved == r or resolved.is_relative_to(r) for r in allowed_roots):
        return None, f"out_path is outside allowed export directories (exports/capsules/tmp or allowed_folders): {resolved}"
    return resolved, None


_CURRENT_CHAT_ALIASES = {"current", "this", "this chat", "active", "active tab", "here"}


def _resolve_chat_id(con, *, chat_id: str = "", url: str = "", chat_name: str = "") -> tuple[str | None, str | None]:
    cid = str(chat_id or "").strip()
    raw_url = str(url or "").strip()
    cname = str(chat_name or "").strip()

    for candidate in (cid, raw_url, cname):
        if candidate.lower() in _CURRENT_CHAT_ALIASES:
            from .chat_continuation import ActiveTabStore
            active = ActiveTabStore().load(con)
            if not active or not active.get("url"):
                return None, "No active browser tab tracked yet. Focus a Gemini/Claude/ChatGPT tab with the Chrome extension enabled."
            raw_url = str(active["url"])
            cid = ""
            break

    if cid:
        row = con.execute("SELECT id FROM chats WHERE id = ? LIMIT 1", (cid,)).fetchone()
        if row:
            return row["id"], None
        if "http" in cid or "/" in cid:
            raw_url = cid
            cid = ""

    if raw_url:
        canon_id, norm_url, convo_id = canonicalize_chat_ref(url=raw_url)
        row = con.execute(
            "SELECT id FROM chats WHERE id = ? OR url = ? OR url = ? LIMIT 1",
            (canon_id, norm_url, raw_url),
        ).fetchone()
        if not row and convo_id:
            row = con.execute(
                "SELECT id FROM chats WHERE id LIKE ? OR url LIKE ? LIMIT 1",
                (f"%-{convo_id}", f"%/{convo_id}%"),
            ).fetchone()
        if row:
            return row["id"], None
        return None, f"Chat not found in DB for URL: {raw_url}"

    if cname:
        if "http" in cname or "/" in cname:
            canon_id, norm_url, convo_id = canonicalize_chat_ref(url=cname)
            row = con.execute(
                "SELECT id FROM chats WHERE id = ? OR url = ? OR url = ? LIMIT 1",
                (canon_id, norm_url, cname),
            ).fetchone()
            if row:
                return row["id"], None
        row = con.execute(
            "SELECT id FROM chats WHERE id = ? OR lower(title) = lower(?) LIMIT 1",
            (cname, cname),
        ).fetchone()
        if not row:
            row = con.execute(
                "SELECT id FROM chats WHERE title LIKE ? ORDER BY COALESCE(updated, started, '') DESC LIMIT 1",
                (f"%{cname}%",),
            ).fetchone()
        if row:
            return row["id"], None
        return None, f"Chat not found: {cname}"

    return None, None


def _fetch_chat_messages(
    con,
    cid: str,
    max_messages: int,
    offset: int,
    from_end: bool,
    do_clean: bool,
    max_chars: int = 40000,
) -> dict:
    total = con.execute("SELECT COUNT(*) FROM messages WHERE chat_id=?", (cid,)).fetchone()[0]
    eff_offset = max(0, total - max_messages) if from_end else max(0, offset)
    msgs = con.execute(
        "SELECT idx, role, ts, text FROM messages WHERE chat_id=? ORDER BY idx LIMIT ? OFFSET ?",
        (cid, max_messages, eff_offset),
    ).fetchall()
    char_budget = min(120000, max(2000, int(max_chars or 40000)))
    msg_list = []
    used_chars = 0
    truncated = False
    for m in msgs:
        raw_txt = decompress_text(m["text"])
        body_txt = _clean_text(raw_txt) if do_clean else raw_txt
        if msg_list and (used_chars + len(body_txt) > char_budget):
            truncated = True
            break
        if len(body_txt) > char_budget:
            body_txt = body_txt[:char_budget] + f"\n...[message truncated at {char_budget} chars]..."
            truncated = True
        msg_list.append({
            "idx": m["idx"],
            "role": m["role"],
            "ts": m["ts"],
            "text": body_txt,
        })
        used_chars += len(body_txt)
        if truncated:
            break
    next_offset = (eff_offset + len(msg_list)) if (eff_offset + len(msg_list) < total) else None
    return {
        "total_messages": total,
        "offset": eff_offset,
        "returned": len(msg_list),
        "chars_returned": used_chars,
        "truncated": truncated,
        "next_offset": next_offset,
        "messages": msg_list,
    }


def _ensure_notes_table(con):
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS memory_notes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            content TEXT NOT NULL,
            tags TEXT DEFAULT '',
            category TEXT DEFAULT 'general',
            entity_key TEXT DEFAULT '',
            status TEXT DEFAULT 'active',
            superseded_by INTEGER REFERENCES memory_notes(id),
            valid_from TEXT,
            valid_to TEXT,
            expires_at TEXT,
            workspace TEXT DEFAULT 'default',
            room_id INTEGER DEFAULT 0,
            omega_tier INTEGER DEFAULT 3,
            memory_tier TEXT DEFAULT 'active',
            created TEXT NOT NULL,
            updated TEXT NOT NULL
        )
        """
    )
    cols = {r[1] for r in con.execute("PRAGMA table_info(memory_notes)")}
    for col_name, col_def in (
        ("workspace", "TEXT DEFAULT 'default'"),
        ("room_id", "INTEGER DEFAULT 0"),
        ("omega_tier", "INTEGER DEFAULT 3"),
        ("memory_tier", "TEXT DEFAULT 'active'"),
    ):
        if col_name not in cols:
            try:
                con.execute(f"ALTER TABLE memory_notes ADD COLUMN {col_name} {col_def}")
            except Exception as exc:
                print(f"[mcp_server._ensure_notes_table] alter {col_name}: {exc}", file=sys.stderr)


TOOLS = [
    {
        "name": "list_recent",
        "description": "List the most recent chats chronologically (newest first), with optional source and date-range filters.",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "default": 10, "description": "Max chats to return (1-50)"},
                "source": {"type": "string", "default": "", "description": "Optional filter: gemini, antigravity, claude, chatgpt"},
                "since": {"type": "string", "default": "", "description": "Optional start date/ISO prefix (e.g. 2026-12-01)"},
                "until": {"type": "string", "default": "", "description": "Optional end date/ISO prefix (e.g. 2026-12-07)"},
            },
        },
    },
    {
        "name": "list_open_tabs",
        "description": "List AI chat tabs currently open in the browser (reported by the Chrome extension via /api/open-tabs), enriched with canonical chat_id and source.",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {},
        },
    },
    {
        "name": "focus_tab",
        "description": "Switch the browser to an open AI chat tab via /api/open-tabs/focus, matching by tab_id, chat_id, or url.",
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "tab_id": {"type": "integer", "description": "Chrome tab_id from list_open_tabs"},
                "window_id": {"type": "integer", "description": "Optional Chrome window_id"},
                "chat_id": {"type": "string", "description": "Canonical chat_id to match against open tabs"},
                "url": {"type": "string", "description": "Exact or partial URL to match against open tabs"},
            },
        },
    },
    {
        "name": "get_recent_turns",
        "description": "Fetch the last N turns of a specific chat OR across the most recent chats for instant working-memory catchup.",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "chat_id": {"type": "string", "default": "", "description": "Optional chat_id; if omitted, pulls from the most recent chats"},
                "limit_chats": {"type": "integer", "default": 5, "description": "Number of recent chats when chat_id is omitted"},
                "turns_per_chat": {"type": "integer", "default": 6, "description": "Number of trailing messages per chat"},
            },
        },
    },
    {
        "name": "search_chats",
        "description": "Search across all archived AI chats using hybrid FTS5 + vector search, sortable by relevance or recency.",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search query"},
                "k": {"type": "integer", "default": 10, "description": "Max results (1-50)"},
                "mode": {"type": "string", "enum": ["hybrid", "semantic", "exact"], "default": "hybrid"},
                "sort": {"type": "string", "enum": ["relevance", "recent"], "default": "relevance"},
                "group_by": {"type": "string", "enum": ["chat", "chunk"], "default": "chat", "description": "Group results by chat or return individual chunks"},
                "source": {"type": "string", "default": "", "description": "Optional source filter (gemini, claude, chatgpt, notebooklm, web, coding, antigravity, claude-code, codex-cli, cursor, gemini-cli)"},
                "workspace": {"type": "string", "default": "", "description": "Optional workspace filter"},
                "rerank": {"type": "boolean", "default": False, "description": "Enable Stage-2 cross-encoder reranking"},
                "offset": {"type": "integer", "default": 0, "description": "0-based pagination offset"},
                "include_weak": {"type": "boolean", "default": False, "description": "Include borderline/weak matches"},
                "role": {"type": "string", "enum": ["", "user", "assistant"], "default": "", "description": "Optional speaker role filter ('user' for your own messages, 'assistant' for AI responses)"},
                "since": {"type": "string", "default": "", "description": "Optional ISO date/timestamp lower bound (e.g. 2026-12-01)"},
                "include_text": {"type": "boolean", "default": False, "description": "Include full chunk body text (defaults to false to return clean 260-char snippets and save tokens)"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "get_chat_by_url",
        "description": "Fast O(1) lookup of a chat by its URL (for self-preloading current chat context/env parameters without slow search). Extracts canonical ID from Gemini/Claude/ChatGPT URLs and returns metadata, recent turns, and attached canvas summaries.",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "Full or partial chat URL (e.g. https://gemini.google.com/app/<id>), or 'current' / 'this' to automatically use the active browser tab tracked by the Chrome extension."},
                "max_messages": {"type": "integer", "default": 40, "description": "Max messages to return (1-200)"},
                "offset": {"type": "integer", "default": 0, "description": "0-based message index offset (ignored when from_end=true)"},
                "from_end": {"type": "boolean", "default": True, "description": "If true (default), returns the last max_messages turns"},
                "clean": {"type": "boolean", "default": True, "description": "Strip scraped UI prefixes like 'You said'"},
                "include_canvases": {"type": "boolean", "default": True, "description": "Include summaries of canvases attached to this chat"},
            },
            "required": ["url"],
        },
    },
    {
        "name": "get_chat",
        "description": "Fetch metadata and messages for a chat_id, supporting offset pagination and from_end=true to read the tail of long threads.",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "chat_id": {"type": "string", "description": "Canonical chat ID (e.g. gemini-...)"},
                "chat_ids": {"type": "array", "items": {"type": "string"}, "description": "Optional bulk list of chat IDs (routes to get_chats_bulk)"},
                "max_messages": {"type": "integer", "default": 80},
                "offset": {"type": "integer", "default": 0, "description": "0-based message index offset"},
                "from_end": {"type": "boolean", "default": False, "description": "If true, returns the last max_messages turns"},
                "clean": {"type": "boolean", "default": True, "description": "Strip scraped UI prefixes like 'You said'"},
                "roles": {"type": "array", "items": {"type": "string"}, "description": "Optional role filter when using bulk chat_ids (e.g. ['user'])"},
                "out_path": {"type": "string", "description": "Optional file path (.md or .json) to write bulk output directly to disk and return a compact receipt"},
            },
        },
    },
    {
        "name": "get_chats_bulk",
        "description": "Pull multiple chats in one token-efficient pass by chat_ids or search/source/date filter, with optional role filtering (e.g. user prompts only), deduplication, and direct-to-file export (out_path) returning only a compact receipt.",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "chat_ids": {"type": "array", "items": {"type": "string"}, "description": "Explicit list of chat IDs to pull"},
                "query": {"type": "string", "description": "Optional FTS5/title search query to select matching chats"},
                "source": {"type": "string", "description": "Optional source filter (gemini, claude, chatgpt, antigravity, notebooklm)"},
                "since": {"type": "string", "description": "Optional ISO date lower bound"},
                "until": {"type": "string", "description": "Optional ISO date upper bound"},
                "order": {"type": "string", "enum": ["asc", "desc"], "default": "asc", "description": "Chronological order (asc = from the beginning)"},
                "limit": {"type": "integer", "default": 25, "description": "Max chats to include (1-200)"},
                "max_messages_per_chat": {"type": "integer", "default": 200, "description": "Max messages per chat (1-2000)"},
                "roles": {"type": "array", "items": {"type": "string"}, "description": "Optional role filter (e.g. ['user'])"},
                "clean": {"type": "boolean", "default": True, "description": "Strip scraped UI artifacts"},
                "dedupe_repeated": {"type": "boolean", "default": True, "description": "Deduplicate repeated scraped turns within a chat"},
                "out_path": {"type": "string", "description": "Optional .md or .json path (or 'auto') to write directly to disk instead of flooding context"}
            }
        }
    },
    {
        "name": "export_prompts_doc",
        "description": "Collate all user prompts (or selected roles) matching a query/topic/source chronologically from the beginning directly into a Markdown or JSON file on disk, returning only a compact receipt.",
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Topic, project, or FTS5 search query (e.g. 'peek explorer')"},
                "chat_ids": {"type": "array", "items": {"type": "string"}, "description": "Optional explicit chat IDs"},
                "source": {"type": "string", "description": "Optional source filter"},
                "since": {"type": "string", "description": "Optional ISO date lower bound"},
                "until": {"type": "string", "description": "Optional ISO date upper bound"},
                "roles": {"type": "array", "items": {"type": "string"}, "default": ["user"], "description": "Roles to include (default ['user'])"},
                "limit": {"type": "integer", "default": 50, "description": "Max chats to scan (1-200)"},
                "clean": {"type": "boolean", "default": True},
                "dedupe_repeated": {"type": "boolean", "default": True},
                "include_parable": {"type": "boolean", "default": False, "description": "Attach Parableic 8-vertex modal summary per chat"},
                "match_messages_only": {"type": "boolean", "default": False, "description": "Filter individual messages matching query (with exact ask-count receipt) instead of dumping all turns from matched chats"},
                "match_mode": {"type": "string", "enum": ["keyword", "exact", "regex", "semantic"], "default": "keyword", "description": "Matching mode when match_messages_only=true"},
                "span": {"type": "string", "enum": ["turn", "word", "sentence"], "default": "turn", "description": "Zoom window around matched text when match_messages_only=true"},
                "span_size": {"type": "integer", "description": "Optional window radius for span='word' (default 12) or 'sentence' (default 1)"},
                "out_path": {"type": "string", "description": "Output file path (.md or .json); defaults to data/exports/<slug>_prompts.md"}
            }
        }
    },
    {
        "name": "list_canvases",
        "description": "Search or list captured Canvas/artifact documents (which appear as [[CANVAS:...]] in transcripts).",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "default": "", "description": "Optional title/content filter"},
                "chat_id": {"type": "string", "default": "", "description": "Optional chat_id filter"},
                "workspace": {"type": "string", "default": "", "description": "Optional workspace filter"},
                "limit": {"type": "integer", "default": 25},
            },
        },
    },
    {
        "name": "get_canvas",
        "description": "Read the full content of a captured Canvas/artifact by its canvas id or title.",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "canvas_id": {"type": "string", "description": "Canvas ID or exact/partial title"},
            },
            "required": ["canvas_id"],
        },
    },
    {
        "name": "get_canvas_outline",
        "description": "Return a compact structural outline tree (headings, Python/JS symbols, HTML blocks, or line chunks) of a Canvas without loading its full text.",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "canvas_id": {"type": "string", "description": "Canvas ID or exact/partial title"},
            },
            "required": ["canvas_id"],
        },
    },
    {
        "name": "get_canvas_node",
        "description": "Fetch only a single section/symbol node (or line range) from a Canvas by node_id (e.g. 'n2') or node_title, plus its SHA-256 hash.",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "canvas_id": {"type": "string", "description": "Canvas ID or exact/partial title"},
                "node_id": {"type": "string", "default": "", "description": "Node ID from get_canvas_outline (e.g. 'n2')"},
                "node_title": {"type": "string", "default": "", "description": "Optional heading/symbol title match"},
                "start_line": {"type": "integer", "default": 0, "description": "Optional 1-indexed start line"},
                "end_line": {"type": "integer", "default": 0, "description": "Optional 1-indexed end line"},
            },
            "required": ["canvas_id"],
        },
    },
    {
        "name": "patch_canvas_node",
        "description": "Surgically replace, insert before/after, or delete a single node/line-range in a Canvas without rewriting untouched lines, and push the live update to the open Gemini Canvas tab via the browser extension.",
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "canvas_id": {"type": "string", "description": "Canvas ID or exact/partial title"},
                "node_id": {"type": "string", "default": "", "description": "Node ID from get_canvas_outline (e.g. 'n2')"},
                "node_title": {"type": "string", "default": "", "description": "Optional heading/symbol title match"},
                "new_content": {"type": "string", "default": "", "description": "Replacement or inserted text for this node"},
                "mode": {"type": "string", "enum": ["replace", "insert_after", "insert_before", "delete"], "default": "replace"},
                "expected_hash": {"type": "string", "default": "", "description": "Optional SHA-256 hash from get_canvas_node for optimistic concurrency check"},
                "start_line": {"type": "integer", "default": 0},
                "end_line": {"type": "integer", "default": 0},
                "push_live": {"type": "boolean", "default": True, "description": "Push assembled update to open Gemini Canvas tab"},
            },
            "required": ["canvas_id"],
        },
    },
    {
        "name": "save_canvas",
        "description": "Create or overwrite a local hosted Canvas / interactive HTML web app / Markdown doc in SQLite and return its live clickable Local App Harness URL (/app/<id>) with auto-reload — works with any MCP connector without needing Gemini's built-in Canvas.",
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Canvas or app title (e.g. 'Budget Calculator.html' or 'Architecture Spec.md')"},
                "content": {"type": "string", "description": "Full HTML, Markdown, or code content to host locally"},
                "canvas_id": {"type": "string", "default": "", "description": "Optional existing canvas_id to update in place (leave blank to create a new hosted app/canvas)"},
                "artifact_type": {"type": "string", "enum": ["", "html", "markdown", "code", "text"], "default": "", "description": "Optional explicit type (auto-detected from content/title if omitted)"},
                "chat_id": {"type": "string", "default": "", "description": "Optional chat_id to link this canvas to"},
                "workspace": {"type": "string", "default": "default"},
            },
            "required": ["title", "content"],
        },
    },
    {
        "name": "patch_local_file",
        "description": "Guarded local file edit inside allowed writable_folders (OFF by default; enable in Control Panel). Automatically commits a Git safety checkpoint before editing, saves a backup, and runs py_compile / node --check with auto-rollback on syntax errors.",
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Relative or absolute path inside writable_folders"},
                "old_text": {"type": "string", "default": "", "description": "Exact unique text to replace (preferred)"},
                "new_text": {"type": "string", "default": "", "description": "Replacement text"},
                "start_line": {"type": "integer", "default": 0, "description": "1-based start line (if not using old_text)"},
                "end_line": {"type": "integer", "default": 0, "description": "1-based inclusive end line (if not using old_text)"},
                "expected_sha256": {"type": "string", "default": "", "description": "Optional optimistic concurrency SHA-256 guard"},
                "agent_id": {"type": "string", "default": "", "description": "Optional caller/agent identifier recorded in data/edit_ledger.jsonl"},
                "stage": {"type": "boolean", "default": False, "description": "Explicitly park this edit in the staging queue instead of applying immediately"},
                "non_blocking": {"type": "boolean", "default": False, "description": "If the file lock is busy, stage this edit instead of waiting"},
                "create_if_missing": {"type": "boolean", "default": False, "description": "Create the file atomically inside writable_folders if it does not exist yet"},
                "edits": {
                    "type": "array",
                    "description": "Optional multi-hunk atomic edits for a single file (each item: {old_text, new_text, mode?: replace|insert_after|insert_before|delete})",
                    "items": {
                        "type": "object",
                        "properties": {
                            "old_text": {"type": "string"},
                            "new_text": {"type": "string", "default": ""},
                            "mode": {"type": "string", "enum": ["replace", "insert_after", "insert_before", "delete"], "default": "replace"},
                        },
                        "required": ["old_text"],
                    },
                },
                "patches": {
                    "type": "array",
                    "description": "Optional all-or-nothing multi-file batch edits (each item: {path, edits?|old_text?, new_text?, expected_sha256?})",
                    "items": {"type": "object"},
                },
                "reason": {"type": "string", "default": "", "description": "Short reason included in the automatic Git checkpoint commit message"},
            },
            "required": [],
        },
    },
    {
        "name": "run_local_tests",
        "description": "Run local unittest suite (OFF by default; requires MCP dev toggle in Control Panel) to verify edits before requesting a server restart.",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "pattern": {"type": "string", "default": "test_*.py", "description": "Test filename glob pattern (e.g. 'test_app_harness.py')"},
            },
        },
    },
    {
        "name": "request_server_restart",
        "description": "Ask the native Chat Context Control Panel supervisor to cleanly restart ctx.server (OFF by default; requires 'Allow MCP Restart' in Control Panel; commits a Git checkpoint first when Auto Git Checkpoint is on).",
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "reason": {"type": "string", "default": "", "description": "Short description of why a restart is requested"},
            },
        },
    },
    {
        "name": "sync_chat",
        "description": "Check whether the current chat is synced in SQLite (by comparing last_turn_snippet), auto-flag out_of_sync chats from mobile/other devices, push a mobile/remote chat snapshot, or list unsynced chats.",
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "mode": {"type": "string", "enum": ["check", "push", "list_unsynced"], "default": "check"},
                "chat_id": {"type": "string", "default": ""},
                "title": {"type": "string", "default": ""},
                "last_turn_snippet": {"type": "string", "default": "", "description": "Short snippet from the previous turn to verify SQLite freshness"},
                "messages": {"type": "array", "items": {"type": "object"}, "description": "Optional [{role, text}] turns for mode='push'"},
                "summary": {"type": "string", "default": "", "description": "Optional summary for mode='push'"},
                "source": {"type": "string", "default": "gemini"},
                "url": {"type": "string", "default": ""},
                "device": {"type": "string", "default": "mobile"},
                "auto_flag": {"type": "boolean", "default": True},
            },
        },
    },
    {
        "name": "get_context_pack",
        "description": "Assemble a token-budgeted context bundle from one or more chat_ids.",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "chat_ids": {"type": "array", "items": {"type": "string"}, "description": "List of chat_ids to pack"},
                "query": {"type": "string", "default": "", "description": "Optional focus question"},
                "max_chars": {"type": "integer", "default": 12000},
            },
            "required": ["chat_ids"],
        },
    },
    {
        "name": "get_related",
        "description": "Find semantically related chats for a given chat_id.",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "chat_id": {"type": "string"},
                "k": {"type": "integer", "default": 8},
                "include_weak": {"type": "boolean", "default": False, "description": "Include borderline/weak related chats"},
            },
            "required": ["chat_id"],
        },
    },
    {
        "name": "list_topics",
        "description": "List auto-clustered and user-named topics with chat counts.",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "orphaned_canvases",
        "description": "List canvases/artifacts created in chats that do not yet match any local .md file in your canvases folder.",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "default": 40},
                "canvases_dir": {"type": "string", "description": "Optional local folder path to scan for existing .md files (overrides config.json canvases_dir)."},
            },
        },
    },
    {
        "name": "concept_evolution",
        "description": "Trace chronological appearances and evolution of a concept or term across chats.",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "term": {"type": "string", "description": "Concept or keyword to trace"},
                "limit": {"type": "integer", "default": 30},
            },
            "required": ["term"],
        },
    },
    {
        "name": "unfinished_ideas",
        "description": "Surface unbuilt tools, scripts, or recurring ideas proposed in user prompts.",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {"limit": {"type": "integer", "default": 30}},
        },
    },
    {
        "name": "save_memory_note",
        "description": "Pin a persistent memory note, decision, preference, or summary into the Chat Context memory bank (upserts active note if title matches unless supersede_previous=true).",
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "content": {"type": "string"},
                "tags": {"type": "string", "default": ""},
                "category": {"type": "string", "default": "general", "description": "e.g. general, preference, decision, env, project"},
                "entity_key": {"type": "string", "default": "", "description": "Canonical grouping key for bi-temporal fact tracking (e.g. project.version)"},
                "valid_from": {"type": "string", "default": "", "description": "Optional real-world validity start ISO timestamp"},
                "valid_to": {"type": "string", "default": "", "description": "Optional real-world validity end ISO timestamp"},
                "expires_at": {"type": "string", "default": "", "description": "Optional ISO expiry timestamp"},
                "workspace": {"type": "string", "default": "default", "description": "Optional workspace name"},
                "room_id": {"type": "integer", "default": 0, "description": "Optional memory room ID"},
                "omega_tier": {"type": "integer", "default": 3, "description": "Optional priority/importance tier (1-5)"},
                "supersede_previous": {"type": "boolean", "default": False, "description": "If true and an active note has the same entity_key or title, mark the old one superseded and link to the new one"},
            },
            "required": ["title", "content"],
        },
    },
    {
        "name": "update_memory_note",
        "description": "Update an existing memory note's content, tags, category, or status ('active' | 'superseded' | 'archived').",
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "note_id": {"type": "integer"},
                "title": {"type": "string", "default": ""},
                "content": {"type": "string", "default": ""},
                "tags": {"type": "string", "default": ""},
                "category": {"type": "string", "default": ""},
                "status": {"type": "string", "default": ""},
            },
            "required": ["note_id"],
        },
    },
    {
        "name": "supersede_memory_note",
        "description": "Bi-temporal fact update: record a new active memory note and mark an older note_id as superseded without deleting history.",
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "old_note_id": {"type": "integer", "description": "Existing note ID being replaced"},
                "title": {"type": "string"},
                "content": {"type": "string"},
                "tags": {"type": "string", "default": ""},
                "category": {"type": "string", "default": ""},
            },
            "required": ["old_note_id", "title", "content"],
        },
    },
    {
        "name": "list_memory_notes",
        "description": "Read saved memory notes from the Chat Context memory bank (defaults to active, non-expired notes).",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "default": ""},
                "status": {"type": "string", "default": "active", "description": "'active', 'superseded', 'archived', or 'all'"},
                "category": {"type": "string", "default": ""},
                "entity_key": {"type": "string", "default": ""},
                "workspace": {"type": "string", "default": "", "description": "Optional workspace filter"},
                "at_time": {"type": "string", "default": "", "description": "Optional ISO timestamp for point-in-time bi-temporal recall"},
                "include_expired": {"type": "boolean", "default": False, "description": "Whether to include expired notes"},
                "limit": {"type": "integer", "default": 20},
            },
        },
    },
    {
        "name": "get_digest",
        "description": "Zero-cost extractive multi-resolution digest for a chat (by chat_id or url) or topic cluster (by topic_id or topic_name): opening intent, attached canvases, and latest turns.",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "chat_id": {"type": "string", "default": ""},
                "url": {"type": "string", "default": ""},
                "topic_id": {"type": "integer", "default": 0},
                "topic_name": {"type": "string", "default": ""},
            },
        },
    },
    {
        "name": "graph_context",
        "description": "Traverse the bi-temporal entity/canvas/chat knowledge graph around a seed entity key, coordinate, symbol, or chat_id.",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "seed": {"type": "string", "description": "Seed ref_id or node_type:ref_id (e.g. 'Q1.1.1', 'chat:gemini-abc', 'topics/pe')"},
                "max_hops": {"type": "integer", "default": 2},
                "at_time": {"type": "string", "description": "Optional ISO timestamp for bi-temporal point-in-time graph traversal"},
                "limit": {"type": "integer", "default": 25},
            },
            "required": ["seed"],
        },
    },
    {
        "name": "export_rules_pack",
        "description": "Export active memory notes into .cursor/rules/chat-context.mdc, CLAUDE.md, and .windsurf/rules/chat-context.md in a project folder.",
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "target_dir": {"type": "string", "description": "Target project directory path"},
                "workspace": {"type": "string", "description": "Optional workspace filter (e.g. 'default')"},
                "limit": {"type": "integer", "default": 30},
            },
            "required": ["target_dir"],
        },
    },
    {
        "name": "import_canvases_folder",
        "description": "Import standalone .md/.txt/.html canvas files from a local folder into Chat Context's canvases table and knowledge graph.",
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "folder_path": {"type": "string", "description": "Folder containing .md/.txt/.html canvas files (defaults to canvases/)"},
                "workspace": {"type": "string", "default": "default"},
            },
        },
    },
    {
        "name": "get_notebook_overview",
        "description": "Get structured NotebookLM sources (with matched originating Chat/Canvas links) and Studio media items (type, duration, source count, transcript, correlated grounding sources).",
        "annotations": {"readOnlyHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "chat_id": {"type": "string", "default": "", "description": "Canonical notebooklm-<id>"},
                "url": {"type": "string", "default": "", "description": "NotebookLM URL"},
            },
        },
    },
    {
        "name": "suggest_notebook_sources",
        "description": "Extract a ranked list of topic tags describing what a NotebookLM notebook is about, and suggest relevant local Canvases and Chats that are NOT yet included in that notebook.",
        "annotations": {"readOnlyHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "chat_id": {"type": "string", "default": "", "description": "Canonical notebooklm-<id>"},
                "url": {"type": "string", "default": "", "description": "NotebookLM URL"},
                "limit": {"type": "integer", "default": 15, "description": "Max suggested canvases and chats to return (1-50)"},
                "include_canvases": {"type": "boolean", "default": True, "description": "Include missing local canvases"},
                "include_chats": {"type": "boolean", "default": True, "description": "Include missing local chats"},
            },
        },
    },
    {
        "name": "explain_retrieval",
        "description": "4-Arm Hybrid Search + AI Blind-Spot X-Ray showing per-arm hits, RRF contributions, token-budget cutoffs, and filtered stale notes.",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search query to analyze"},
                "token_budget": {"type": "integer", "default": 2000},
                "limit": {"type": "integer", "default": 10},
                "workspace": {"type": "string"}
            },
            "required": ["query"]
        }
    },
    {
        "name": "check_memory_conflicts",
        "description": "Contradiction & Drift Radar: scan active memory_notes for polarity flips, migrations, or duplicates before saving.",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "content": {"type": "string"},
                "entity_key": {"type": "string", "default": ""},
                "workspace": {"type": "string", "default": "default"}
            },
            "required": ["title", "content"]
        }
    },
    {
        "name": "cascade_delete_memory",
        "description": "Cascading Provenance Delete: recursively archive a bad source memory and all derived children/KG descendants.",
        "annotations": {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "note_id": {"type": "integer"},
                "reason": {"type": "string", "default": ""},
                "dry_run": {"type": "boolean", "default": True}
            },
            "required": ["note_id"]
        }
    },
    {
        "name": "build_baton_handoff",
        "description": "One-Click Cross-AI Baton Pass: build a token-budgeted handoff packet (goal, locked decisions, canvases, last turns) formatted for markdown, claude_code, cursor, or web_chat.",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "chat_id": {"type": "string"},
                "target": {"type": "string", "default": "markdown"},
                "token_budget": {"type": "integer", "default": 1800},
                "last_n_turns": {"type": "integer", "default": 4}
            },
            "required": ["chat_id"]
        }
    },
    {
        "name": "past_self_critic",
        "description": "'What Would Past-Me Say?': search past superseded decisions, lessons, and post-mortems for counter-evidence against a proposal.",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "proposal_text": {"type": "string"},
                "top_k": {"type": "integer", "default": 5},
                "workspace": {"type": "string"}
            },
            "required": ["proposal_text"]
        }
    },
    {
        "name": "get_morning_radar",
        "description": "Zero-Effort Morning Radar: sub-50ms local briefing of open loops, topic bursts, and orphan canvases.",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "hours": {"type": "integer", "default": 72},
                "limit": {"type": "integer", "default": 10},
                "workspace": {"type": "string"}
            }
        }
    },
    {
        "name": "find_stalled_ideas",
        "description": "Idea Half-Life & Graveyard Resurrector: find high-investment threads that never became a Canvas.",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "min_turns": {"type": "integer", "default": 6},
                "days_quiet": {"type": "integer", "default": 14},
                "limit": {"type": "integer", "default": 10},
                "workspace": {"type": "string"}
            }
        }
    },
    {
        "name": "run_doctor",
        "description": "Self-Healing Environment Doctor: check SQLite WAL/FTS5 health, config.json safety, and MCP client configs.",
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "fix": {"type": "boolean", "default": False},
                "dry_run": {"type": "boolean", "default": True}
            }
        }
    },
    {
        "name": "sync_project_rules",
        "description": "Live Workspace Rules Mirror: sync active memory_notes into CLAUDE.md (<=180 lines), .cursor/rules/chat-context.mdc, GEMINI.md, and AGENTS.md inside fenced markers.",
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo_path": {"type": "string"},
                "project_tag": {"type": "string", "default": ""},
                "dry_run": {"type": "boolean", "default": False}
            },
            "required": ["repo_path"]
        }
    },
    {
        "name": "sync_oplog_and_inbox",
        "description": "WAL-Safe Multi-Device Delta Oplog replay + Drop-Box Inbox Ingestor scan.",
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace": {"type": "string", "default": "default"}
            }
        }
    },
    {
        "name": "export_memory_capsule",
        "description": "Export a self-contained, privacy-scrubbed .capsule.html file with live search for a topic or query.",
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "query_or_topic": {"type": "string"},
                "out_path": {"type": "string"},
                "scrub": {"type": "boolean", "default": True}
            },
            "required": ["query_or_topic"]
        }
    },
    {
        "name": "find_serendipity_bridges",
        "description": "Serendipity Engine: discover unconnected cross-topic chat pairs in the mid-band similarity zone.",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "n": {"type": "integer", "default": 3},
                "min_sim": {"type": "number", "default": 0.25},
                "max_sim": {"type": "number", "default": 0.65}
            }
        }
    },

    {
        "name": "continue_chat",
        "description": "Continue any past chat by name, partial title, ID, or URL. Fuzzy-resolves the chat and runs the Paragon continuation engine (default; optional engine='v57' chronological semantic packet), extracting the original goal, locked decisions, open loops, canvases, related sessions, and newer memory updates within token_budget.",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "chat_name": {"type": "string", "description": "Chat title, partial name, chat_id, URL, or 'current' / 'this' to continue the active browser tab tracked by the Chrome extension."},
                "include_related_sessions": {"type": "boolean", "default": True, "description": "Reflect on other related chat sessions and newer memory notes"},
                "related_limit": {"type": "integer", "default": 4, "description": "Max related chat sessions to include in reflection"},
                "token_budget": {"type": "integer", "default": 3500, "description": "Target token budget for the continuation brief"},
                "workspace": {"type": "string", "description": "Optional workspace filter"}
            },
            "required": ["chat_name"]
        }
    },

    {
        "name": "manage_workspaces",
        "description": "List isolated workspaces, inspect active process-pinned workspace, or toggle capture on/off per workspace (R1).",
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "op": {"type": "string", "enum": ["list", "resolve", "set_capture"], "default": "list"},
                "workspace": {"type": "string", "description": "Workspace/project name"},
                "enabled": {"type": "boolean", "description": "Capture toggle when op='set_capture'"}
            }
        }
    },
    {
        "name": "audit_index_provenance",
        "description": "Audit SQLite chunks/FTS5 dual-index integrity, check embedding model provenance, and optionally repair orphans (R2).",
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "expected_model_id": {"type": "string", "default": "BAAI/bge-small-en-v1.5"},
                "expected_dim": {"type": "integer", "default": 384},
                "repair_orphans": {"type": "boolean", "default": False}
            }
        }
    },
    {
        "name": "fast_recall_draft",
        "description": "Sub-15ms passive recall for an in-progress draft prompt, returning top past chats, canvases, active notes, and an injectable whisper snippet (E1).",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "Draft text currently being typed"},
                "exclude_url": {"type": "string", "default": ""},
                "top_k": {"type": "integer", "default": 3},
                "workspace": {"type": "string"}
            },
            "required": ["text"]
        }
    },
    {
        "name": "pack_clipboard_context",
        "description": "Pack top matching memory notes, canvases, and chat excerpts strictly within a token budget in markdown, xml, or plain format (E2).",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "token_budget": {"type": "integer", "default": 1200},
                "fmt": {"type": "string", "enum": ["markdown", "xml", "plain"], "default": "markdown"},
                "workspace": {"type": "string"}
            },
            "required": ["query"]
        }
    },
    {
        "name": "check_tunnels_and_hooks",
        "description": "Detect zero-signup tunnel providers (Cloudflare Quick / Tailscale Funnel) and optionally dry-run the write-time memory hook pipeline (R4 + R5).",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "provider": {"type": "string", "default": "cloudflare_quick"},
                "port": {"type": "integer", "default": 8767},
                "test_record": {"type": "object", "description": "Optional memory note dict to test through pre-write secret/schema hooks"}
            }
        }
    },
    {
        "name": "reconcile_canvas_threeway",
        "description": "Run SHA-256 3-way diff3 reconciliation for a canvas or scan a local folder for modified/new canvas files (P2).",
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "canvas_id": {"type": "string"},
                "local_text": {"type": "string"},
                "remote_text": {"type": "string"},
                "folder_path": {"type": "string", "description": "Optional local folder to scan instead of single-canvas reconcile"}
            }
        }
    },
    {
        "name": "compare_ai_council",
        "description": "Discover parallel cross-platform AI sessions (Gemini vs Claude vs ChatGPT) or compare specific chat_ids for consensus, unique insights, and divergences (E3).",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "chat_ids": {"type": "array", "items": {"type": "string"}},
                "window_hours": {"type": "integer", "default": 48},
                "limit": {"type": "integer", "default": 8},
                "workspace": {"type": "string"}
            }
        }
    },
    {
        "name": "trace_concept_lineage",
        "description": "Build a Concept Time-Machine timeline with sliding-window TF-IDF drift, auto-detected inflection points, era keywords, and linked canvases (E4).",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "term": {"type": "string"},
                "window_size": {"type": "integer", "default": 3},
                "workspace": {"type": "string"}
            },
            "required": ["term"]
        }
    },
    {
        "name": "extract_prompt_dna",
        "description": "Cluster recurring near-duplicate user prompts and extract reusable {{var_N}} prompt templates (E5).",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "min_occurrences": {"type": "integer", "default": 2},
                "min_sim": {"type": "number", "default": 0.65},
                "limit": {"type": "integer", "default": 10},
                "workspace": {"type": "string"}
            }
        }
    },
    {
        "name": "compute_thought_seismograph",
        "description": "Compute daily curiosity spikes, peak flow hours, platform breakdown, exploring-vs-shipping ratio, and cross-pollination bridges (E6).",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "days": {"type": "integer", "default": 90},
                "workspace": {"type": "string"}
            }
        }
    },

]


TOOLS.extend([
    {
        "name": "list_skills",
        "description": "List reusable AI skills (SKILL.md) stored in Chat Context's central skills/ library (and optionally local Claude/Antigravity/Cursor skill folders) so any connected AI can discover and install them without copy-pasting.",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Optional filter keyword on skill name or description.", "default": ""},
                "include_local_agents": {"type": "boolean", "description": "Also discover skills from ~/.claude/skills, ~/.gemini/antigravity/skills, and ~/.cursor/skills.", "default": True},
            },
        },
    },
    {
        "name": "get_skill",
        "description": "Fetch the verbatim SKILL.md content (and optional bundled resource files) for a skill from Chat Context's central library so the AI can directly install/save it into its own skill system without the user copy-pasting.",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Skill name or slug (e.g., 'dialectical-discovery-lab')."},
                "include_resources": {"type": "boolean", "description": "Include text content of bundled resource files (scripts/references) up to 64 KB each.", "default": False},
                "include_local_agents": {"type": "boolean", "default": True},
            },
            "required": ["name"],
        },
    },
    {
        "name": "save_skill_to_library",
        "description": "Save or update a reusable SKILL.md (and optional resource files) into Chat Context's central skills/ library so other connected AIs (Gemini, Claude, Cursor, Antigravity) can fetch and install it.",
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Skill name or slug."},
                "content": {"type": "string", "description": "Full SKILL.md content (YAML frontmatter added automatically if omitted)."},
                "description": {"type": "string", "description": "Short description if frontmatter is omitted.", "default": ""},
                "resources": {"type": "object", "description": "Optional map of relative_path -> text_content for bundled resources."},
                "overwrite": {"type": "boolean", "description": "Overwrite if skill already exists in library.", "default": False},
            },
            "required": ["name", "content"],
        },
    },
    {
        "name": "sync_skills_to_local_agents",
        "description": "Mirror skills from Chat Context's central skills/ library directly into local coding agent skill folders (~/.claude/skills, ~/.gemini/antigravity/skills, ~/.cursor/skills, or custom directory paths).",
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "targets": {"type": "array", "items": {"type": "string"}, "description": "Agent keys ('claude', 'antigravity', 'cursor') or custom paths."},
                "skill_names": {"type": "array", "items": {"type": "string"}, "description": "Optional subset of skill names to sync (defaults to all)."},
                "overwrite": {"type": "boolean", "default": True},
            },
        },
    },
    {
        "name": "get_topic_tree",
        "description": "Return the hierarchical 7x7x7 geometric topic tree (Topic -> Subtopic -> Micro-cluster) with item counts and labels.",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace": {"type": "string", "description": "Optional workspace name (defaults to 'default')."},
            },
        },
    },
    {
        "name": "get_storage_stats",
        "description": "Return SQLite database size, page/freelist metrics, table row counts, embedding format breakdown, PDX sidecar status, and estimated optimization savings.",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace": {"type": "string", "description": "Optional workspace name (defaults to 'default')."},
            },
        },
    },
    {
        "name": "organize_items",
        "description": "AI-driven delta summarization, general tagging, and project organization for canvases and chats.",
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "mode": {"type": "string", "enum": ["queue_unsummarized", "save_annotation", "assign_project", "list_by_project", "get_taxonomy", "hydrate_gdrive"], "default": "queue_unsummarized"},
                "kind": {"type": "string", "enum": ["canvases", "chats"], "default": "canvases"},
                "target_type": {"type": "string", "enum": ["canvas", "chat"]},
                "target_id": {"type": "string"},
                "summary": {"type": "string"},
                "topics": {"type": "array", "items": {"type": "object"}},
                "tags": {"type": "object"},
                "project_name": {"type": "string"},
                "tag": {"type": "string"},
                "sort_by": {"type": "string", "default": "updated"},
                "preset": {"type": "string", "default": "general"},
                "items": {"type": "array", "items": {"type": "object"}},
                "limit": {"type": "integer", "default": 20},
            },
        },
    },
    {
        "name": "upload_zip_artifact",
        "description": "Safely upload a base64 or local .zip bundle into data/mcp_uploads/ with zip-slip protection and register it in canvases.",
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "filename": {"type": "string"},
                "zip_b64": {"type": "string"},
                "source_path": {"type": "string"},
                "project_name": {"type": "string"},
                "title": {"type": "string"},
                "summary": {"type": "string"},
                "tags": {"type": "object"},
                "workspace": {"type": "string", "default": "default"},
            },
        },
    },
    {
        "name": "help",
        "description": "Single-source concise guide for Chat Context MCP tools, scoped endpoints, safe editing, search/reading, desktop UI, and /mcp/dev.",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "topic": {
                    "type": "string",
                    "enum": ["overview", "editing", "reading", "ui", "dev_runner", "all"],
                    "default": "overview",
                    "description": "Help topic to read, or 'all' for the full index and sections.",
                },
            },
        },
    },
])

_COMPACT_CORE_NAMES = {
    "help",
    "search_chats",
    "get_chat", "get_chats_bulk", "export_prompts_doc",
    "get_recent_turns",
    "list_recent",
    "list_open_tabs",
    "focus_tab",
    "get_digest",
    "get_canvas",
    "save_memory_note",
    "list_memory_notes",
    "get_morning_radar",
    "continue_chat",
}

_COMPACT_GROUPS = {
    "context_explore": {
        "description": "Explore chats, canvases, topics, timelines, knowledge graph, NotebookLM, X-Ray search, stalled ideas, and serendipity bridges.",
        "actions": [
            "get_chat_by_url", "list_canvases", "get_context_pack", "get_related",
            "list_topics", "orphaned_canvases", "concept_evolution",
            "unfinished_ideas", "graph_context", "explain_retrieval",
            "get_notebook_overview", "suggest_notebook_sources", "find_stalled_ideas", "find_serendipity_bridges",
            "fast_recall_draft", "pack_clipboard_context", "compare_ai_council",
            "trace_concept_lineage", "extract_prompt_dna", "compute_thought_seismograph",
            "get_topic_tree",
        ],
    },
    "memory_manage": {
        "description": "Update, supersede, conflict-check, cascade-delete, export, or mirror memory notes and project rules.",
        "actions": [
            "update_memory_note", "supersede_memory_note", "check_memory_conflicts",
            "cascade_delete_memory", "export_rules_pack", "sync_project_rules",
        ],
    },
    "context_ops": {
        "description": "Run diagnostics (run_doctor), cross-AI baton handoffs, past-self critic, oplog/inbox sync, memory capsule export, or canvas folder import.",
        "actions": [
            "build_baton_handoff", "past_self_critic", "run_doctor",
            "sync_oplog_and_inbox", "export_memory_capsule", "import_canvases_folder",
            "manage_workspaces", "audit_index_provenance", "check_tunnels_and_hooks",
            "reconcile_canvas_threeway", "list_skills", "get_skill", "save_skill_to_library", "sync_skills_to_local_agents",
            "get_storage_stats",
         "organize_items", "upload_zip_artifact", "get_canvas_outline", "get_canvas_node", "patch_canvas_node", "save_canvas", "patch_local_file", "run_local_tests", "request_server_restart", "sync_chat",],
    },
}



CORE_TOOLS = [
    {
        "name": "list_recent",
        "description": "List the most recent chats chronologically (newest first), with optional source and date-range filters.",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "default": 10},
                "source": {"type": "string", "description": "Optional source filter (gemini, claude, chatgpt, antigravity, notebooklm)"},
                "since": {"type": "string", "description": "Optional ISO date lower bound"},
                "until": {"type": "string", "description": "Optional ISO date upper bound"},
            },
        },
    },
    {
        "name": "list_open_tabs",
        "description": "List AI chat tabs currently open in the browser (reported by the Chrome extension via /api/open-tabs), enriched with canonical chat_id and source.",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {},
        },
    },
    {
        "name": "focus_tab",
        "description": "Switch the browser to an open AI chat tab via /api/open-tabs/focus, matching by tab_id, chat_id, or url.",
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "tab_id": {"type": "integer", "description": "Chrome tab_id from list_open_tabs"},
                "window_id": {"type": "integer", "description": "Optional Chrome window_id"},
                "chat_id": {"type": "string", "description": "Canonical chat_id to match against open tabs"},
                "url": {"type": "string", "description": "Exact or partial URL to match against open tabs"},
            },
        },
    },
    {
        "name": "get_chat",
        "description": "Read chats in one of 4 modes: 'single' (by chat_id or url), 'bulk' (multiple chat_ids or query/source/date, supports clean=false verbatim & out_path), 'export_prompts' (chronological user prompts written straight to out_path), or 'recent_turns' (trailing turns).",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "mode": {"type": "string", "enum": ["single", "bulk", "export_prompts", "recent_turns"], "default": "single"},
                "chat_id": {"type": "string", "description": "Canonical chat ID or URL (single / recent_turns)"},
                "url": {"type": "string", "description": "Optional chat URL (single mode)"},
                "chat_ids": {"type": "array", "items": {"type": "string"}, "description": "Bulk list of chat IDs"},
                "query": {"type": "string", "description": "Search/topic filter for bulk or export_prompts"},
                "source": {"type": "string", "description": "Optional source filter"},
                "since": {"type": "string"},
                "until": {"type": "string"},
                "order": {"type": "string", "enum": ["asc", "desc"], "default": "asc"},
                "limit": {"type": "integer", "default": 25},
                "limit_chats": {"type": "integer", "default": 5},
                "turns_per_chat": {"type": "integer", "default": 6},
                "max_messages": {"type": "integer", "default": 80},
                "max_messages_per_chat": {"type": "integer", "default": 2000},
                "offset": {"type": "integer", "default": 0},
                "from_end": {"type": "boolean", "default": False},
                "clean": {"type": "boolean", "default": True, "description": "Set false for 100% verbatim raw messages"},
                "dedupe_repeated": {"type": "boolean", "default": True, "description": "Set false to keep repeated scraped turns verbatim"},
                "exclude_subagents": {"type": "boolean", "description": "Skip spawned subagent prompts (default true in export_prompts, false in bulk)"},
                "roles": {"type": "array", "items": {"type": "string"}, "description": "Optional role filter (e.g. ['user'])"},
                "include_parable": {"type": "boolean", "default": False},
                "match_messages_only": {"type": "boolean", "default": False, "description": "Filter only individual messages matching query + return ask-count receipt"},
                "match_mode": {"type": "string", "enum": ["keyword", "exact", "regex", "semantic"], "default": "keyword"},
                "span": {"type": "string", "enum": ["turn", "word", "sentence"], "default": "turn", "description": "Zoom window around matched text when match_messages_only=true"},
                "span_size": {"type": "integer", "description": "Optional window radius for span='word' (default 12) or 'sentence' (default 1)"},
                "out_path": {"type": "string", "description": "Optional .md/.json path (or 'auto') to write directly to disk and return a compact receipt"},
            },
        },
    },
    {
        "name": "get_context_pack",
        "description": "Assemble a token-budgeted excerpt bundle from one or more chat_ids for a query.",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "chat_ids": {"type": "array", "items": {"type": "string"}},
                "query": {"type": "string", "default": ""},
                "max_chars": {"type": "integer", "default": 12000},
            },
            "required": ["chat_ids"],
        },
    },
    {
        "name": "search_chats",
        "description": "Search across archived AI chats ('hybrid' FTS5+vector search, or 'related' to find chats similar to a chat_id).",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "mode": {"type": "string", "enum": ["hybrid", "related"], "default": "hybrid"},
                "query": {"type": "string"},
                "chat_id": {"type": "string", "description": "Required when mode='related'"},
                "k": {"type": "integer", "default": 10},
                "sort": {"type": "string", "enum": ["relevance", "recent"], "default": "relevance"},
                "source": {"type": "string"},
                "workspace": {"type": "string"},
                "role": {"type": "string", "enum": ["", "user", "assistant"], "default": ""},
                "since": {"type": "string"},
                "include_text": {"type": "boolean", "default": False},
            },
        },
    },
    {
        "name": "continue_chat",
        "description": "Resume or summarize a chat ('continue' Paragon / optional v57 decision & open-loop packet, 'digest' quick extractive summary, or 'handoff' cross-AI baton packet).",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "mode": {"type": "string", "enum": ["continue", "digest", "handoff"], "default": "continue"},
                "chat_name": {"type": "string"},
                "chat_id": {"type": "string"},
                "url": {"type": "string"},
                "topic_name": {"type": "string"},
                "target": {"type": "string", "default": "markdown"},
                "token_budget": {"type": "integer", "default": 3500},
                "engine": {"type": "string", "enum": ["paragon", "v57"], "default": "paragon"},
            },
        },
    },
    {
        "name": "canvases",
        "description": "Captured Canvases, live HTML/doc apps ('save'), show/scroll/highlight a canvas spot ('focus'), surgical section patches ('outline', 'get_node', 'patch_node'), PDF/DOCX/HTML export ('export'), zip uploads ('upload_zip'), and project/tag organization.",
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "mode": {"type": "string", "enum": ["list", "get", "save", "focus", "delete", "merge", "audit_cleanup", "export", "outline", "get_node", "patch_node", "search", "diff", "merge_preview", "upload_zip", "queue_unsummarized", "save_annotation", "assign_project", "list_by_project", "get_taxonomy", "hydrate_gdrive"], "default": "list"},
                "line": {"type": "integer", "default": 0, "description": "1-based line number to scroll/highlight for mode='focus'"},
                "end_line": {"type": "integer", "default": 0, "description": "Optional inclusive end line number for mode='focus'"},
                "lines": {"type": "array", "items": {"type": "integer"}, "description": "Optional list of 1-based line numbers to highlight (supports multiple non-contiguous hunks) for mode='focus'"},
                "note": {"type": "string", "default": "", "description": "Optional banner label describing the highlighted spot for mode='focus'"},
                "highlight": {"type": "boolean", "default": True, "description": "Keep the focused section highlighted in the canvas viewer for mode='focus'"},
                "clear": {"type": "boolean", "default": False, "description": "Clear any active spotlight highlight on the canvas for mode='focus'"},
                "source_canvas_ids": {"type": "array", "items": {"type": "string"}, "description": "Source canvas IDs to merge into canvas_id (or delete) for mode='merge'"},
                "delete_sources": {"type": "boolean", "default": False, "description": "Delete source canvases after merging for mode='merge'"},
                "delete_file": {"type": "boolean", "default": False, "description": "Also delete local markdown/html file on disk when deleting a canvas"},
                "format": {"type": "string", "enum": ["pdf", "docx", "html"], "default": "pdf", "description": "Output format for mode='export'"},
                "engine": {"type": "string", "enum": ["auto", "browser", "pandoc", "builtin"], "default": "auto", "description": "Export engine for mode='export'"},
                "out_path": {"type": "string", "default": "", "description": "Optional output file path for mode='export'"},
                "from_version": {"type": "integer", "default": 0, "description": "Optional base version number for mode='diff' / 'merge_preview'"},
                "to_version": {"type": "integer", "default": 0, "description": "Optional target version number for mode='diff'"},
                "base_content": {"type": "string", "default": "", "description": "Optional explicit base text for mode='merge_preview'"},
                "incoming_content": {"type": "string", "default": "", "description": "Incoming text to 3-way merge for mode='merge_preview'"},
                "canvas_id": {"type": "string"},
                "content": {"type": "string", "default": "", "description": "Full HTML/MD/code"},
                "artifact_type": {"type": "string", "enum": ["", "html", "markdown", "code", "text"], "default": ""},
                "node_id": {"type": "string", "default": ""},
                "node_title": {"type": "string", "default": ""},
                "new_content": {"type": "string", "default": ""},
                "patch_mode": {"type": "string", "enum": ["replace", "insert_after", "insert_before", "delete"], "default": "replace"},
                "patches": {"type": "array", "items": {"type": "object"}, "description": "Optional sequential batch of patch objects for mode='patch_node' (each with node_id/node_title/start_line, new_content, mode/patch_mode, optional expected_hash)"},
                "expected_hash": {"type": "string", "default": ""},
                "max_level": {"type": "integer", "default": 0, "description": "Optional max heading level (1-6) filter for mode='outline'"},
                "pending_only": {"type": "boolean", "default": False, "description": "Return only nodes containing [Pending] or [ ] for mode='outline'"},
                "compact": {"type": "boolean", "default": False, "description": "Omit verbose metadata fields in mode='outline'"},
                "push_live": {"type": "boolean", "default": True},
                "filename": {"type": "string"},
                "zip_b64": {"type": "string"},
                "source_path": {"type": "string"},
                "project_name": {"type": "string"},
                "title": {"type": "string"},
                "summary": {"type": "string"},
                "tags": {"type": "object"},
                "kind": {"type": "string", "enum": ["canvases", "chats"], "default": "canvases"},
                "target_type": {"type": "string", "enum": ["canvas", "chat"]},
                "target_id": {"type": "string"},
                "topics": {"type": "array", "items": {"type": "object"}},
                "tag": {"type": "string"},
                "sort_by": {"type": "string", "enum": ["updated", "first_seen", "title", "type", "project"], "default": "updated"},
                "preset": {"type": "string", "default": "general"},
                "items": {"type": "array", "items": {"type": "object"}},
                "query": {"type": "string", "default": ""},
                "match_mode": {"type": "string", "enum": ["keyword", "exact", "regex"], "default": "keyword", "description": "Match mode for mode='search'"},
                "span": {"type": "string", "enum": ["word", "sentence", "line"], "default": "word", "description": "Window unit around each match for mode='search'"},
                "span_size": {"type": "integer", "description": "Optional window radius for mode='search': word (default 12), sentence (default 1), or line (default 1)"},
                "prefix_chars": {"type": "integer", "default": 200, "description": "Max characters of content prefix returned per duplicate group in audit_cleanup"},
                "include_ids": {"type": "boolean", "default": True, "description": "Whether to return full comma-separated canvas IDs in audit_cleanup"},
                "chat_id": {"type": "string", "default": ""},
                "workspace": {"type": "string", "default": ""},
                "limit": {"type": "integer", "default": 25},
            },
        },
    },
    {
        "name": "local_dev",
        "description": "Local repo files ('list_files', 'read_file', 'grep_files', 'patch_file'), staging/ledger ('read_ledger', 'list_staged', 'apply_staged', 'drop_staged'), tests ('run_tests'), logs ('read_logs'), restarts ('restart_server'), frame/DOM captures ('capture_frames', 'capture_dom'), and shortcuts ('setup_shortcuts').",
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "mode": {"type": "string", "enum": ["list_files", "read_file", "grep_files", "patch_file", "run_tests", "restart_server", "read_logs", "read_ledger", "list_staged", "apply_staged", "drop_staged", "capture_frames", "capture_dom", "setup_shortcuts"], "default": "list_files"},
                "path": {"type": "string", "description": "File or folder inside allowed_folders"},
                "items": {"type": "array", "items": {"type": "object"}, "description": "Batch read_file slices or shortcut items"},
                "query": {"type": "string", "default": ""},
                "glob": {"type": "string", "default": "*"},
                "recursive": {"type": "boolean", "default": False},
                "max_per_file": {"type": "integer", "default": 0},
                "files_only": {"type": "boolean", "default": False},
                "compact": {"type": "boolean", "default": False},
                "zoom": {"type": "string", "enum": ["line", "word", "sentence", "block", "outline"], "default": "line"},
                "context": {"type": "integer"},
                "zip_entry": {"type": "string", "default": ""},
                "offset": {"type": "integer", "default": 0},
                "start_line": {"type": "integer", "default": 0},
                "end_line": {"type": "integer", "default": 0},
                "limit": {"type": "integer", "default": 25},
                "old_text": {"type": "string", "default": ""},
                "new_text": {"type": "string", "default": ""},
                "expected_sha256": {"type": "string", "default": ""},
                "create_if_missing": {"type": "boolean", "default": False},
                "edits": {"type": "array", "items": {"type": "object"}},
                "patches": {"type": "array", "items": {"type": "object"}},
                "reason": {"type": "string", "default": ""},
                "agent_id": {"type": "string", "default": ""},
                "staged_id": {"type": "string", "default": ""},
                "stage": {"type": "boolean", "default": False},
                "non_blocking": {"type": "boolean", "default": False},
                "pattern": {"type": "string", "default": "test_*.py"},
                "lines": {"type": "integer", "default": 100},
                "url": {"type": "string", "default": "", "description": "Localhost URL for capture_frames (default http://127.0.0.1:5173/viewer.html)"},
                "spell_id": {"type": "string", "default": "", "description": "Optional spell ID (e.g. 'FD03', 'WD01') to select in viewer.html"},
                "grade": {"type": "integer", "default": 0, "description": "Optional grade 1-7 to select in viewer.html"},
                "frames": {"type": "integer", "default": 4, "description": "Number of canvas frames (1-9) to stitch into a contact sheet"},
                "interval_ms": {"type": "integer", "default": 750, "description": "Delay between frames in ms (150-5000)"},
                "warmup_ms": {"type": "integer", "default": 450, "description": "Initial warmup delay after reset in ms"},
                "canvas_selector": {"type": "string", "default": "#simACanvas", "description": "Canvas CSS selector to capture"},
                "return_image": {"type": "boolean", "default": True, "description": "Return MCP image content block alongside JSON summary"},
            },
        },
    },
    {
        "name": "git",
        "description": "Git controls for configured source folders & enclosing repos ('info', 'status', 'diff', 'log', 'branches', 'create_branch', 'switch_branch', 'commit', 'merge', 'push'). Safe non-force push only: no --force, no force-delete, no hard reset.",
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "mode": {
                    "type": "string",
                    "enum": ["info", "status", "diff", "log", "branches", "create_branch", "switch_branch", "commit", "merge", "push"],
                    "default": "status",
                },
                "path": {"type": "string", "default": "", "description": "Folder or file path inside allowed_folders or repo root"},
                "name": {"type": "string", "default": "", "description": "Branch name for create_branch / switch_branch"},
                "source_branch": {"type": "string", "default": "", "description": "Source branch to merge into current branch"},
                "message": {"type": "string", "default": "", "description": "Commit message for mode='commit'"},
                "ref": {"type": "string", "default": "", "description": "Optional git ref for mode='diff'"},
                "remote": {"type": "string", "default": "", "description": "Optional remote name for mode='push' (defaults to 'origin' or configured remote)"},
                "branch": {"type": "string", "default": "", "description": "Optional branch name for mode='push' (defaults to current branch)"},
                "set_upstream": {"type": "boolean", "default": False, "description": "Set upstream tracking branch (-u) on first push if no upstream exists"},
                "checkout": {"type": "boolean", "default": True, "description": "Whether to checkout newly created branch"},
                "limit": {"type": "integer", "default": 15, "description": "Max commits for mode='log'"},
            },
        },
    },
    {
        "name": "memory_notes",
        "description": "Persistent bi-temporal memory notes & Trello/Semantic-Gluon project task board ('list', 'save', 'update', 'supersede', 'board', 'ready').",
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "mode": {"type": "string", "enum": ["list", "save", "update", "supersede", "board", "ready"], "default": "list"},
                "project_name": {"type": "string", "description": "Project name (supports 'Parent/Sub' shorthand)"},
                "sub_project": {"type": "string", "description": "Optional sub-project name"},
                "task_status": {"type": "string", "enum": ["backlog", "todo", "in_progress", "blocked", "done", "cancelled"]},
                "priority": {"type": "string", "enum": ["p0", "p1", "p2", "p3"]},
                "gluon_vertex": {"type": "string", "enum": ["will_be", "can_be", "may_be", "is_like", "is", "is_not", "cant_be", "wont_be", "was_like"]},
                "depends_on": {"type": "array", "items": {"type": "integer"}, "description": "Blocker memory_note IDs"},
                "include_done": {"type": "boolean", "default": False},
                "note_id": {"type": "integer"},
                "old_note_id": {"type": "integer"},
                "query": {"type": "string"},
                "title": {"type": "string"},
                "content": {"type": "string"},
                "tags": {"type": "array", "items": {"type": "string"}},
                "category": {"type": "string"},
                "status": {"type": "string"},
                "limit": {"type": "integer", "default": 20},
            },
        },
    },
    {
        "name": "skills",
        "description": "Discover, read, save, or sync reusable SKILL.md files ('list', 'get', 'save', 'sync').",
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "mode": {"type": "string", "enum": ["list", "get", "save", "sync"], "default": "list"},
                "name": {"type": "string"},
                "query": {"type": "string"},
                "content": {"type": "string"},
                "description": {"type": "string"},
                "targets": {"type": "array", "items": {"type": "string"}},
                "overwrite": {"type": "boolean", "default": False},
            },
        },
    },
    {
        "name": "notebook",
        "description": "Inspect NotebookLM sources/media ('overview') or suggest missing local chats/canvases ('suggest_sources').",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "mode": {"type": "string", "enum": ["overview", "suggest_sources"], "default": "overview"},
                "chat_id": {"type": "string"},
                "url": {"type": "string"},
                "limit": {"type": "integer", "default": 15},
            },
        },
    },
    {
        "name": "cross_ai_insights",
        "description": "Compare parallel Gemini/Claude/ChatGPT threads ('council') or check a proposal against past superseded lessons ('critic').",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "mode": {"type": "string", "enum": ["council", "critic"], "default": "council"},
                "chat_ids": {"type": "array", "items": {"type": "string"}},
                "proposal_text": {"type": "string"},
                "window_hours": {"type": "integer", "default": 48},
                "limit": {"type": "integer", "default": 8},
                "top_k": {"type": "integer", "default": 5},
            },
        },
    },
    {
        "name": "idea_and_lineage",
        "description": "Surface open loops ('radar'), stalled threads ('stalled'), unbuilt ideas ('unfinished'), or how a concept evolved ('concept_evolution').",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "mode": {"type": "string", "enum": ["radar", "stalled", "unfinished", "concept_evolution"], "default": "radar"},
                "term": {"type": "string"},
                "hours": {"type": "integer", "default": 72},
                "min_turns": {"type": "integer", "default": 6},
                "days_quiet": {"type": "integer", "default": 14},
                "limit": {"type": "integer", "default": 20},
            },
        },
    },
    {
        "name": "graph_context",
        "description": "Traverse 1-2 hops from a file path, Q.q.c coordinate, entity key, or chat_id across linked chats, canvases, and notes.",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "seed": {"type": "string"},
                "max_hops": {"type": "integer", "default": 2},
                "at_time": {"type": "string"},
                "limit": {"type": "integer", "default": 25},
            },
            "required": ["seed"],
        },
    },
    {
        "name": "drive_bridge",
        "description": "Multi-account Google Drive file bridge for ZIPs and images via rclone ('list_remotes', 'setup_folders', 'list_files', 'push', 'pull', 'transfer', 'delete'). Jailed to per-remote bridge folders (inbox/outbox/images).",
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "mode": {
                    "type": "string",
                    "enum": ["list_remotes", "setup_folders", "list_files", "push", "pull", "transfer", "delete"],
                    "default": "list_remotes",
                },
                "remote": {"type": "string", "description": "Configured rclone Drive remote name, alias, Google email, or trimmed Gmail handle"},
                "from_remote": {"type": "string", "description": "Source remote (name, alias, or email) for mode='transfer'"},
                "to_remote": {"type": "string", "description": "Destination remote (name, alias, or email) for mode='transfer'"},
                "alias": {"type": "string", "description": "Optional short alias for mode='setup_folders'"},
                "bucket": {"type": "string", "enum": ["inbox", "outbox", "images"], "default": "outbox"},
                "from_bucket": {"type": "string", "enum": ["inbox", "outbox", "images"], "default": "outbox"},
                "to_bucket": {"type": "string", "enum": ["inbox", "outbox", "images"], "default": "inbox"},
                "filename": {"type": "string", "description": "Base filename inside the bridge bucket (no path separators)"},
                "local_path": {"type": "string", "description": "Local file or folder inside allowed_folders for mode='push'"},
                "zip_folder": {"type": "boolean", "default": False, "description": "If true, zip local_path directory before pushing"},
                "project_name": {"type": "string", "description": "Optional project folder name under data/mcp_uploads/ for mode='pull'"},
                "register_zip": {"type": "boolean", "default": True, "description": "Validate and register pulled .zip via upload_zip_artifact"},
                "folder_name": {"type": "string", "default": "ChatContext_Bridge", "description": "Bridge folder name for mode='setup_folders'"},
                "root_folder_id": {"type": "string", "default": "", "description": "Optional existing Drive folder ID for mode='setup_folders'"},
                "set_default": {"type": "boolean", "default": False, "description": "Set this remote as default_remote in mode='setup_folders'"},
            },
        },
    },
    {
        "name": "help",
        "description": "Single-source concise guide for Chat Context MCP tools, scoped endpoints, safe editing, search/reading, desktop UI, and /mcp/dev.",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "topic": {
                    "type": "string",
                    "enum": ["overview", "editing", "reading", "ui", "dev_runner", "all"],
                    "default": "overview",
                    "description": "Help topic to read, or 'all' for the full index and sections.",
                },
            },
        },
    },
]

def get_compact_tools():
    core = [t for t in TOOLS if t.get("name") in _COMPACT_CORE_NAMES]
    grouped = []
    for gname, spec in _COMPACT_GROUPS.items():
        grouped.append({
            "name": gname,
            "description": spec["description"],
            "annotations": {"readOnlyHint": gname == "context_explore", "destructiveHint": False, "idempotentHint": True},
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": spec["actions"],
                        "description": "Sub-tool action to execute.",
                    },
                    "args": {
                        "type": "object",
                        "description": "Arguments dictionary for the selected action.",
                    },
                },
                "required": ["action"],
            },
        })
    return core + grouped


_SECRET_MASKED_TOOLS = frozenset("""list_recent list_open_tabs get_recent_turns search_chats get_chat_by_url get_chat get_chats_bulk get_context_pack get_related continue_chat graph_context concept_evolution unfinished_ideas explain_retrieval find_serendipity_bridges compare_ai_council trace_concept_lineage past_self_critic cross_ai_insights idea_and_lineage fast_recall_draft pack_clipboard_context get_digest build_baton_handoff find_stalled_ideas get_morning_radar search_canvas_snippets""".split())


def _mask_secrets_deep(obj):
    from .ingest import redact_secrets
    if isinstance(obj, str):
        return redact_secrets(obj) if len(obj) > 8 else obj
    if isinstance(obj, list):
        return [_mask_secrets_deep(x) for x in obj]
    if isinstance(obj, dict):
        return {k: _mask_secrets_deep(v) for k, v in obj.items()}
    return obj


def _est_tokens_chars(text: str) -> int:
    return max(1, (len(text) + 3) // 4) if text else 0


def _safe_int(val, default: int = 0) -> int:
    if val in (None, ""):
        return default
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


def _attach_token_estimate(out: object, raw_json: str | None = None) -> tuple[object, int, int, str | None]:
    """Attach _meta.est_tokens and _meta.chars to dict tool outputs with a single JSON serialization."""
    if isinstance(out, dict) and isinstance(out.get("_mcp_content"), list):
        total_chars = sum(
            len(str(item.get("text") or ""))
            for item in out["_mcp_content"]
            if isinstance(item, dict) and item.get("type") == "text"
        )
        return out, _est_tokens_chars(" " * total_chars) if total_chars else 0, total_chars, None
    raw = raw_json if raw_json is not None else json.dumps(out, ensure_ascii=False, default=str)
    chars = len(raw)
    est = _est_tokens_chars(raw)
    if isinstance(out, dict):
        meta = dict(out.get("_meta") or {}) if isinstance(out.get("_meta"), dict) else {}
        meta["est_tokens"] = est
        meta["chars"] = chars
        out["_meta"] = meta
        return out, est, chars, None
    return out, est, chars, raw


def _format_tool_result(out: object) -> dict:
    """Wrap any MCP tool output into a JSON-RPC result with est_tokens metadata."""
    out, est, chars, pre_raw = _attach_token_estimate(out)
    if isinstance(out, dict) and isinstance(out.get("_mcp_content"), list):
        content = list(out["_mcp_content"])
        content.append({"type": "text", "text": json.dumps({"_meta": {"est_tokens": est, "chars": chars}}, ensure_ascii=False)})
        res_payload = {"content": content}
    elif isinstance(out, dict):
        res_payload = {"content": [{"type": "text", "text": json.dumps(out, ensure_ascii=False, default=str)}]}
    else:
        res_payload = {
            "content": [
                {"type": "text", "text": pre_raw if pre_raw is not None else json.dumps(out, ensure_ascii=False, default=str)},
                {"type": "text", "text": json.dumps({"_meta": {"est_tokens": est, "chars": chars}, "est_tokens": est}, ensure_ascii=False)},
            ]
        }
    if isinstance(out, dict) and out.get("error"):
        res_payload["isError"] = True
    return res_payload


def _call_tool(name: str, args: dict):
    """Defense in depth: mask secrets in chat-reading tool output, failing closed on errors."""
    out = _call_tool_raw(name, args)
    if str(name) in _SECRET_MASKED_TOOLS:
        try:
            return _mask_secrets_deep(out)
        except Exception as exc:
            print(f"[mcp_server._call_tool] secret masking failed for {name}: {exc}", file=sys.stderr)
            return {"error": f"Output withheld: secret redaction failed for {name}"}
    return out


def _call_tool_raw(name: str, args: dict):
    args = args if isinstance(args, dict) else {}
    if name in _COMPACT_GROUPS:
        action = str(args.get("action") or "")
        if action not in _COMPACT_GROUPS[name]["actions"]:
            return {"error": f"Unknown action '{action}' for {name}"}
        raw_sub = args.get("args")
        if raw_sub is not None and not isinstance(raw_sub, dict):
            return {"error": f"Invalid 'args' for {name}.{action}: expected object"}
        sub_args = dict(raw_sub) if isinstance(raw_sub, dict) else {}
        for k, v in args.items():
            if k not in ("action", "args") and k not in sub_args:
                sub_args[k] = v
        return _call_tool(action, sub_args)
    from .server import pack as api_pack, related as api_related, search as api_search
    # Unified 12-tool mode routing (preserves all legacy tool names as internal aliases)
    _mode = str(args.get("mode") or "").strip().lower()
    if name == "get_chat":
        if _mode == "bulk" or (not _mode and args.get("chat_ids")):
            name = "get_chats_bulk"
        elif _mode == "export_prompts":
            name = "export_prompts_doc"
        elif _mode == "recent_turns":
            name = "get_recent_turns"
        elif _mode in ("sync_check", "sync_push", "list_unsynced"):
            name = "sync_chat"
            args = dict(args, mode=("check" if _mode == "sync_check" else ("push" if _mode == "sync_push" else "list_unsynced")))
        elif _mode == "single" and not args.get("chat_id") and args.get("url"):
            name = "get_chat_by_url"
        elif not _mode and not args.get("chat_id") and args.get("url"):
            name = "get_chat_by_url"
    elif name == "search_chats" and _mode == "related":
        name = "get_related"
    elif name == "continue_chat":
        if _mode == "digest":
            name = "get_digest"
        elif _mode == "handoff":
            name = "build_baton_handoff"
        elif not args.get("chat_name") and (args.get("chat_id") or args.get("url")):
            args = dict(args, chat_name=args.get("chat_id") or args.get("url"))
    elif name == "local_dev":
        _local_dev_map = {
            "list_files": "list_files",
            "read_file": "read_file",
            "grep_files": "grep_files",
            "patch_file": "patch_local_file",
            "run_tests": "run_local_tests",
            "restart_server": "request_server_restart",
            "read_logs": "read_console_logs",
            "read_ledger": "read_edit_ledger",
            "list_staged": "list_staged_edits",
            "apply_staged": "apply_staged_edit",
            "drop_staged": "drop_staged_edit",
            "capture_frames": "capture_frames",
            "capture_dom": "capture_dom",
            "setup_shortcuts": "setup_app_shortcuts",
        }
        if _mode and _mode not in _local_dev_map:
            return {"error": f"Unknown mode '{_mode}' for local_dev"}
        name = _local_dev_map.get(_mode, "list_files")
    elif name == "canvases":
        if _mode == "upload_zip":
            name = "upload_zip_artifact"
        elif _mode == "save":
            name = "save_canvas"
        elif _mode == "focus":
            name = "focus_canvas"
        elif _mode == "patch_file":
            name = "patch_local_file"
        elif _mode == "run_tests":
            name = "run_local_tests"
        elif _mode == "restart_server":
            name = "request_server_restart"
        elif _mode == "read_logs":
            name = "read_console_logs"
        elif _mode == "read_ledger":
            name = "read_edit_ledger"
        elif _mode == "list_staged":
            name = "list_staged_edits"
        elif _mode == "apply_staged":
            name = "apply_staged_edit"
        elif _mode == "drop_staged":
            name = "drop_staged_edit"
        elif _mode == "setup_shortcuts":
            name = "setup_app_shortcuts"
        elif _mode == "outline":
            name = "get_canvas_outline"
        elif _mode == "search":
            name = "search_canvas_snippets"
        elif _mode == "get_node":
            name = "get_canvas_node"
        elif _mode == "patch_node":
            name = "patch_canvas_node"
            if "patch_mode" in args:
                args = dict(args, mode=args.get("patch_mode"))
        elif _mode == "diff":
            name = "diff_canvas"
        elif _mode == "merge_preview":
            name = "merge_canvas_preview"
        elif _mode == "delete":
            name = "delete_canvas"
        elif _mode == "merge":
            name = "merge_canvases"
        elif _mode == "audit_cleanup":
            name = "audit_canvas_cleanup"
        elif _mode == "export":
            name = "export_canvas"
        elif _mode in ("queue_unsummarized", "save_annotation", "assign_project", "list_by_project", "get_taxonomy", "hydrate_gdrive"):
            name = "organize_items"
        elif _mode in ("list_files", "read_file", "grep_files"):
            name = _mode
        elif _mode in ("list", "get") or not _mode:
            name = "get_canvas" if (_mode == "get" or (not _mode and args.get("canvas_id"))) else "list_canvases"
        else:
            return {"error": f"Unknown mode '{_mode}' for canvases"}
    elif name == "memory_notes":
        _mem_map = {
            "list": "list_memory_notes",
            "save": "save_memory_note",
            "update": "update_memory_note",
            "supersede": "supersede_memory_note",
            "board": "get_task_board",
            "ready": "get_task_board",
        }
        if _mode and _mode not in _mem_map:
            return {"error": f"Unknown mode '{_mode}' for memory_notes"}
        name = _mem_map.get(_mode, "list_memory_notes")
        if _mode == "ready":
            args = dict(args, ready_only=True)
    elif name == "skills":
        _skills_map = {
            "list": "list_skills",
            "get": "get_skill",
            "save": "save_skill_to_library",
            "sync": "sync_skills_to_local_agents",
        }
        if _mode and _mode not in _skills_map:
            return {"error": f"Unknown mode '{_mode}' for skills"}
        name = _skills_map.get(_mode, "list_skills")
    elif name == "notebook":
        _nb_map = {
            "overview": "get_notebook_overview",
            "suggest_sources": "suggest_notebook_sources",
        }
        if _mode and _mode not in _nb_map:
            return {"error": f"Unknown mode '{_mode}' for notebook"}
        name = _nb_map.get(_mode, "get_notebook_overview")
    elif name == "cross_ai_insights":
        _cai_map = {
            "council": "compare_ai_council",
            "critic": "past_self_critic",
        }
        if _mode and _mode not in _cai_map:
            return {"error": f"Unknown mode '{_mode}' for cross_ai_insights"}
        name = _cai_map.get(_mode, "compare_ai_council")
    elif name == "idea_and_lineage":
        _ial_map = {
            "radar": "get_morning_radar",
            "stalled": "find_stalled_ideas",
            "unfinished": "unfinished_ideas",
            "concept_evolution": "concept_evolution",
        }
        if _mode and _mode not in _ial_map:
            return {"error": f"Unknown mode '{_mode}' for idea_and_lineage"}
        name = _ial_map.get(_mode, "get_morning_radar")

    if name in ("list_skills", "get_skill", "save_skill_to_library", "sync_skills_to_local_agents"):
        from . import skills_library
        if name == "list_skills":
            if bool(args.get("harvest", False)):
                skills_library.harvest_all_skills(overwrite=False)
            return skills_library.list_skills(
                query=str(args.get("query") or ""),
                include_local_agents=bool(args.get("include_local_agents", True)),
            )
        if name == "get_skill":
            sname = str(args.get("name") or "").strip()
            if not sname:
                return {"error": "name is required"}
            return skills_library.get_skill(
                name=sname,
                include_resources=bool(args.get("include_resources", False)),
                include_local_agents=bool(args.get("include_local_agents", True)),
            )
        if name == "save_skill_to_library":
            sname = str(args.get("name") or "").strip()
            scontent = str(args.get("content") or "")
            if not sname or not scontent.strip():
                return {"error": "name and content are required"}
            return skills_library.save_skill_to_library(
                name=sname,
                content=scontent,
                description=str(args.get("description") or ""),
                resources=args.get("resources") if isinstance(args.get("resources"), dict) else None,
                overwrite=bool(args.get("overwrite", False)),
            )
        if name == "sync_skills_to_local_agents":
            return skills_library.sync_skills_to_local_agents(
                targets=args.get("targets") if isinstance(args.get("targets"), list) else None,
                skill_names=args.get("skill_names") if isinstance(args.get("skill_names"), list) else None,
                overwrite=bool(args.get("overwrite", True)),
            )

    if name == "request_server_restart":
        from .self_dev import request_server_restart
        return request_server_restart(reason=str(args.get("reason") or ""))

    if name in ("list_open_tabs", "focus_tab"):
        import urllib.error
        import urllib.request
        port = 8767
        try:
            pf = db.ROOT / "data" / "server_port.txt"
            if pf.is_file():
                raw_p = pf.read_text(encoding="utf-8").strip()
                if raw_p.isdigit():
                    port = int(raw_p)
        except (OSError, ValueError):
            pass
        base = f"http://127.0.0.1:{port}"
        try:
            if name == "list_open_tabs":
                req = urllib.request.Request(f"{base}/api/open-tabs", method="GET")
            else:
                payload = {}
                if args.get("tab_id") is not None:
                    payload["tab_id"] = args.get("tab_id")
                if args.get("window_id") is not None:
                    payload["window_id"] = args.get("window_id")
                if args.get("chat_id"):
                    payload["chat_id"] = str(args.get("chat_id")).strip()
                if args.get("url"):
                    payload["url"] = str(args.get("url")).strip()
                if not payload:
                    return {"ok": False, "error": "Provide at least one of tab_id, chat_id, or url."}
                req = urllib.request.Request(
                    f"{base}/api/open-tabs/focus",
                    data=json.dumps(payload).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
            with urllib.request.urlopen(req, timeout=5) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="ignore")
            try:
                return json.loads(body)
            except Exception:
                return {"ok": False, "error": f"HTTP {exc.code}: {body[:200]}"}
        except Exception as exc:
            return {"ok": False, "error": f"Failed to reach {base}: {exc}"}

    con = connect()
    try:
        if name == "list_recent":
            lim = min(50, max(1, _safe_int(args.get("limit"), 10)))
            src = (args.get("source") or "").strip()
            since = (args.get("since") or "").strip()
            until = (args.get("until") or "").strip()
            where, params = ["1=1"], []
            if src:
                where.append("c.source = ?")
                params.append(src)
            if since:
                where.append("COALESCE(c.updated, c.started, '') >= ?")
                params.append(since)
            if until:
                where.append("COALESCE(c.updated, c.started, '') <= ?")
                params.append(_until_bound(until))
            sql = f"""
                SELECT c.id, c.source, c.title, c.started, c.updated, c.n_msgs, c.url,
                       (SELECT m.text FROM messages m WHERE m.chat_id = c.id ORDER BY m.idx DESC LIMIT 1) AS last_turn_preview
                FROM chats c
                WHERE {' AND '.join(where)}
                ORDER BY COALESCE(c.updated, datetime(c.src_mtime, 'unixepoch'), c.started, '') DESC
                LIMIT ?
            """
            rows = con.execute(sql, (*params, lim)).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                if d.get("last_turn_preview") is not None:
                    d["last_turn_preview"] = decompress_text(d["last_turn_preview"])[:180]
                out.append(d)
            return out

        if name == "get_recent_turns":
            raw_cid = (args.get("chat_id") or "").strip()
            raw_url = (args.get("url") or "").strip()
            turns = min(40, max(1, _safe_int(args.get("turns_per_chat"), 6)))
            if raw_cid or raw_url:
                resolved_cid, err = _resolve_chat_id(con, chat_id=raw_cid, url=raw_url)
                if err:
                    return {"error": err}
                cids = [resolved_cid] if resolved_cid else []
            else:
                lim_c = min(15, max(1, int(args.get("limit_chats", 5))))
                cids = [
                    r[0]
                    for r in con.execute(
                        "SELECT id FROM chats ORDER BY COALESCE(updated, datetime(src_mtime, 'unixepoch'), started, '') DESC LIMIT ?",
                        (lim_c,),
                    ).fetchall()
                ]
            out = []
            for c_id in cids:
                chat = con.execute("SELECT id, source, title, started, updated, n_msgs, url FROM chats WHERE id=?", (c_id,)).fetchone()
                if not chat:
                    continue
                msgs = con.execute(
                    "SELECT idx, role, ts, text FROM messages WHERE chat_id=? ORDER BY idx DESC LIMIT ?",
                    (c_id, turns),
                ).fetchall()
                msgs_asc = [
                    {"idx": m["idx"], "role": m["role"], "ts": m["ts"], "text": _clean_text(decompress_text(m["text"]))}
                    for m in reversed(msgs)
                ]
                out.append({"chat": dict(chat), "recent_turns": msgs_asc})
            return out

        if name == "search_chats":
            q = str(args.get("query") or "").strip()
            if not q:
                return {"error": "query is required"}
            return api_search(
                q=q,
                k=min(50, max(1, int(args.get("k", 10)))),
                sort=args.get("sort", "relevance"),
                mode=args.get("mode", "hybrid"),
                group_by=args.get("group_by", "chat"),
                source=(args.get("source") or "") or None,
                workspace=(args.get("workspace") or "") or None,
                rerank=bool(args.get("rerank", False)),
                offset=max(0, int(args.get("offset", 0))),
                include_weak=bool(args.get("include_weak", False)),
                role=(args.get("role") or "") or None,
                since=(args.get("since") or "") or None,
                include_text=bool(args.get("include_text", False)),
                con=con,
            )

        if name == "get_chat_by_url":
            raw_url = (args.get("url") or "").strip()
            active_tab_meta = None
            if raw_url.lower() in {"", "current", "this", "this chat", "active", "active tab", "here"}:
                from .chat_continuation import ActiveTabStore
                active_tab_meta = ActiveTabStore().load(con)
                if not active_tab_meta:
                    return {"error": "No active browser tab tracked yet. Focus a Gemini/Claude/ChatGPT tab with the Chrome extension enabled."}
                raw_url = str(active_tab_meta.get("url") or "")
            if not raw_url:
                return {"error": "url is required"}
            canon_id, norm_url, convo_id = canonicalize_chat_ref(url=raw_url)
            chat = con.execute(
                "SELECT id, source, title, started, updated, n_msgs, url FROM chats WHERE id = ? OR url = ? OR url = ? LIMIT 1",
                (canon_id, norm_url, raw_url),
            ).fetchone()
            if not chat and convo_id:
                chat = con.execute(
                    "SELECT id, source, title, started, updated, n_msgs, url FROM chats WHERE id LIKE ? OR url LIKE ? LIMIT 1",
                    (f"%-{convo_id}", f"%/{convo_id}%"),
                ).fetchone()
            if not chat:
                return {
                    "error": f"Chat not found in DB yet for URL: {raw_url}",
                    "in_db": False,
                    "canonical_id": canon_id,
                    "normalized_url": norm_url,
                    "active_tab": active_tab_meta,
                }
            cid = chat["id"]
            max_m = min(200, max(1, int(args.get("max_messages", 40))))
            from_end = bool(args.get("from_end", True))
            offset = max(0, int(args.get("offset", 0)))
            do_clean = bool(args.get("clean", True))
            fetched = _fetch_chat_messages(con, cid, max_m, offset, from_end, do_clean)
            result = {
                "chat": dict(chat),
                **fetched,
            }
            if args.get("include_canvases", True):
                cvs = con.execute(
                    "SELECT id, title, type, updated, length(content) AS chars FROM canvases WHERE chat_id=? ORDER BY updated DESC",
                    (cid,),
                ).fetchall()
                result["canvases"] = [dict(c) for c in cvs]
            return result

        def _run_bulk_extract(b_args: dict, default_roles=None, force_file: bool = False):
            req_ids = [str(x).strip() for x in (b_args.get("chat_ids") or []) if str(x).strip()]
            q_str = str(b_args.get("query") or "").strip()
            src_filter = str(b_args.get("source") or "").strip().lower()
            since = str(b_args.get("since") or "").strip()
            until = str(b_args.get("until") or "").strip()
            order = "desc" if str(b_args.get("order") or "asc").lower() == "desc" else "asc"
            lim = min(200, max(1, int(b_args.get("limit", 50 if force_file else 25))))
            default_max_m = 2000 if force_file else 200
            max_m = min(5000, max(1, int(b_args.get("max_messages_per_chat", b_args.get("max_messages", default_max_m)))))
            do_clean = bool(b_args.get("clean", True))
            dedupe = bool(b_args.get("dedupe_repeated", True))
            exclude_subagents = bool(b_args.get("exclude_subagents", force_file))
            roles_raw = b_args.get("roles") if b_args.get("roles") is not None else default_roles
            role_set = {str(r).strip().lower() for r in roles_raw if str(r).strip()} if roles_raw else None
            include_parable = bool(b_args.get("include_parable", False))

            chats_rows = []
            if req_ids:
                placeholders = ",".join("?" for _ in req_ids)
                rows_map = {
                    r["id"]: r
                    for r in con.execute(
                        f"SELECT id, source, title, started, updated, n_msgs, url FROM chats WHERE id IN ({placeholders})",
                        req_ids,
                    ).fetchall()
                }
                chats_rows = [rows_map[i] for i in req_ids if i in rows_map]
            else:
                where, params = ["1=1"], []
                if src_filter:
                    where.append("LOWER(c.source) = ?")
                    params.append(src_filter)
                if since:
                    where.append("COALESCE(c.started, c.updated, '') >= ?")
                    params.append(since)
                if until:
                    where.append("COALESCE(c.started, c.updated, '') <= ?")
                    params.append(_until_bound(until))
                _msg_only = bool(b_args.get("match_messages_only", False))
                _mmode = str(b_args.get("match_mode") or "keyword").strip().lower()
                if q_str and not (_msg_only and _mmode in ("regex", "semantic")):
                    like_q = f"%{q_str.lower()}%"
                    where.append(
                        "(LOWER(COALESCE(c.title, '')) LIKE ? OR c.id IN "
                        "(SELECT DISTINCT chat_id FROM chunks_fts WHERE chunks_fts MATCH ?) "
                        "OR c.id IN (SELECT DISTINCT chat_id FROM messages WHERE LOWER(text) LIKE ?))"
                    )
                    fts_toks = _build_fts_tokens(q_str)
                    fts_q = " AND ".join(fts_toks) if fts_toks else q_str
                    params.extend([like_q, fts_q, like_q])
                ord_sql = "ASC" if order == "asc" else "DESC"
                try:
                    chats_rows = con.execute(
                        f"SELECT c.id, c.source, c.title, c.started, c.updated, c.n_msgs, c.url "
                        f"FROM chats c WHERE {' AND '.join(where)} "
                        f"ORDER BY COALESCE(c.started, c.updated, '') {ord_sql} LIMIT ?",
                        (*params, lim),
                    ).fetchall()
                except Exception:
                    where_fb, params_fb = ["1=1"], []
                    if src_filter:
                        where_fb.append("LOWER(c.source) = ?")
                        params_fb.append(src_filter)
                    if q_str:
                        where_fb.append("LOWER(COALESCE(c.title, '')) LIKE ?")
                        params_fb.append(f"%{q_str.lower()}%")
                    chats_rows = con.execute(
                        f"SELECT c.id, c.source, c.title, c.started, c.updated, c.n_msgs, c.url "
                        f"FROM chats c WHERE {' AND '.join(where_fb)} "
                        f"ORDER BY COALESCE(c.started, c.updated, '') {ord_sql} LIMIT ?",
                        (*params_fb, lim),
                    ).fetchall()

            results = []
            total_msgs = 0
            parable_mod = None
            if include_parable:
                from . import parable_engine as parable_mod

            _subagent_title_re = re.compile(r"^(?:Parable Cell (?:Cookoff|Model)|Gen-\d+ Agent \d+|Agent \d+\b)", re.I)
            _subagent_body_re = re.compile(r"^\s*(?:You are (?:Agent|Subagent)\b|Your gender ratio is\b|Working directory:\s*(?:/|[A-Za-z]:\\)|<Automated subagent)", re.I)

            for ch in chats_rows:
                cid_i = ch["id"]
                if exclude_subagents:
                    t_title = str(ch["title"] or "")
                    if _subagent_title_re.match(t_title):
                        continue
                    first_m = con.execute(
                        "SELECT text FROM messages WHERE chat_id=? ORDER BY idx LIMIT 1",
                        (cid_i,),
                    ).fetchone()
                    if first_m and _subagent_body_re.match(decompress_text(first_m["text"])[:240]):
                        continue

                if role_set:
                    r_placeholders = ",".join("?" for _ in role_set)
                    rows_m = con.execute(
                        f"SELECT idx, role, ts, text FROM messages WHERE chat_id=? AND LOWER(COALESCE(role, '')) IN ({r_placeholders}) ORDER BY idx LIMIT ?",
                        (cid_i, *sorted(role_set), max_m),
                    ).fetchall()
                else:
                    rows_m = con.execute(
                        "SELECT idx, role, ts, text FROM messages WHERE chat_id=? ORDER BY idx LIMIT ?",
                        (cid_i, max_m),
                    ).fetchall()
                seen_texts = set()
                msgs_out = []
                for m in rows_m:
                    r_low = str(m["role"] or "").lower()
                    if role_set and r_low not in role_set:
                        continue
                    txt = decompress_text(m["text"])
                    if do_clean:
                        txt = _clean_text(txt)
                    txt_norm = txt.strip()
                    if not txt_norm:
                        continue
                    if dedupe:
                        sig = (r_low, txt_norm)
                        if sig in seen_texts:
                            continue
                        seen_texts.add(sig)
                    msgs_out.append({
                        "idx": m["idx"],
                        "role": m["role"],
                        "ts": m["ts"],
                        "text": txt_norm,
                    })
                if bool(b_args.get("match_messages_only", False)) and q_str:
                    from .arm_organize import filter_matching_messages
                    _span_raw = b_args.get("span_size")
                    _span_size = int(_span_raw) if _span_raw not in (None, "") else None
                    msgs_out = filter_matching_messages(
                        msgs_out,
                        query=q_str,
                        match_mode=str(b_args.get("match_mode") or "keyword"),
                        min_score=float(b_args.get("min_score") or 0.25),
                        span=str(b_args.get("span") or "turn"),
                        span_size=_span_size,
                    )
                    if not msgs_out:
                        continue
                if not msgs_out and role_set:
                    continue
                total_msgs += len(msgs_out)
                entry = {
                    "chat": dict(ch),
                    "returned": len(msgs_out),
                    "messages": msgs_out,
                }
                if parable_mod is not None and msgs_out:
                    ps = parable_mod.run_parable_session(msgs_out)
                    entry["parable"] = {
                        "will_be": ps.get("will_be", []),
                        "is_not": ps.get("is_not", []),
                        "can_be": ps.get("can_be", []),
                        "cant_be": ps.get("cant_be", []),
                        "pivots": len(ps.get("pivots", [])),
                        "cancelled": len(ps.get("cancelled", [])),
                    }
                results.append(entry)

            out_p = b_args.get("out_path")
            if force_file and not out_p:
                slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", q_str or "bulk")[:40].strip("_") or "bulk"
                out_p = str(db.ROOT / "data" / "exports" / f"{slug}_prompts.md")
            elif out_p == "auto":
                slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", q_str or "bulk")[:40].strip("_") or "bulk"
                out_p = str(db.ROOT / "data" / "exports" / f"{slug}_bulk.md")

            if out_p:
                out_file, path_err = _resolve_safe_export_path(str(out_p), db.ROOT / "data" / "exports")
                if path_err or out_file is None:
                    return {"error": path_err or "Invalid out_path"}
                out_file.parent.mkdir(parents=True, exist_ok=True)
                if str(out_file).lower().endswith(".json"):
                    payload = json.dumps({"chats_matched": len(results), "messages_returned": total_msgs, "chats": results}, indent=2, ensure_ascii=False)
                else:
                    md_lines = [
                        f"# Chat Context Bulk Export ({len(results)} chats, {total_msgs} messages)",
                        "",
                    ]
                    if q_str:
                        md_lines.extend([f"- Query: `{q_str}`", ""])
                    for item in results:
                        ch = item["chat"]
                        md_lines.append(f"## {ch.get('title') or ch['id']} (`{ch['id']}`, {ch.get('source')}, {ch.get('started') or ch.get('updated') or ''})")
                        md_lines.append("")
                        for m in item["messages"]:
                            md_lines.append(f"### [{m['idx']}] {m['role']} ({m.get('ts') or ''})")
                            md_lines.append(m["text"])
                            md_lines.append("")
                        if "parable" in item:
                            md_lines.append(f"- **Parable Summary**: will_be={len(item['parable']['will_be'])}, is_not={len(item['parable']['is_not'])}, pivots={item['parable']['pivots']}")
                            md_lines.append("")
                    payload = "\n".join(md_lines)
                out_file.write_text(payload, encoding="utf-8")
                from .arm_organize import build_ask_count_receipt
                _ask_receipt = build_ask_count_receipt(results)
                return {
                    "mode": "file_export",
                    "out_path": str(out_file),
                    "chats_matched": len(results),
                    "messages_returned": total_msgs,
                    "bytes_written": len(payload.encode("utf-8")),
                    "match_messages_only": bool(b_args.get("match_messages_only", False)),
                    "ask_counts": _ask_receipt,
                    "chat_summaries": [
                        {"id": r["chat"]["id"], "title": r["chat"].get("title"), "source": r["chat"].get("source"), "messages": r["returned"]}
                        for r in results[:20]
                    ],
                }
            inline_budget = min(120000, max(4000, int(b_args.get("max_chars", 48000))))
            safe_chats = []
            used_inline = 0
            inline_msgs = 0
            inline_trunc = False
            for item in results:
                kept_msgs = []
                for m in item.get("messages", []):
                    t_m = m.get("text") or ""
                    if (used_inline + len(t_m) > inline_budget) and inline_msgs > 0:
                        inline_trunc = True
                        break
                    if len(t_m) > inline_budget:
                        t_m = t_m[:inline_budget] + f"\n...[truncated at {inline_budget} chars]..."
                        inline_trunc = True
                    kept_msgs.append({**m, "text": t_m})
                    used_inline += len(t_m)
                    inline_msgs += 1
                    if inline_trunc:
                        break
                if kept_msgs:
                    safe_chats.append({**item, "returned": len(kept_msgs), "messages": kept_msgs})
                if inline_trunc:
                    break
            out_inline = {
                "mode": "inline",
                "chats_matched": len(results),
                "chats_returned": len(safe_chats),
                "messages_returned": inline_msgs,
                "chars_returned": used_inline,
                "truncated": inline_trunc,
                "chats": safe_chats,
            }
            if inline_trunc:
                out_inline["hint"] = "Inline bulk output capped to protect AI context window; pass out_path='auto' to export full transcripts to disk."
            return out_inline

        if name == "get_chats_bulk":
            return _run_bulk_extract(args)

        if name == "export_prompts_doc":
            return _run_bulk_extract(args, default_roles=["user"], force_file=True)

        if name == "get_chat":
            if args.get("chat_ids"):
                return _run_bulk_extract(args)
            cid = str(args.get("chat_id") or "").strip()
            if not cid:
                return {"error": "chat_id is required"}
            chat = con.execute("SELECT id, source, title, started, updated, n_msgs, url FROM chats WHERE id=?", (cid,)).fetchone()
            if not chat and ("http" in cid or "/" in cid):
                canon_id, norm_url, _ = canonicalize_chat_ref(url=cid)
                chat = con.execute(
                    "SELECT id, source, title, started, updated, n_msgs, url FROM chats WHERE id = ? OR url = ? LIMIT 1",
                    (canon_id, norm_url),
                ).fetchone()
                if chat:
                    cid = chat["id"]
            active_con = con
            s_con = None
            try:
                if not chat:
                    from .db import DB_PATH, connect_scribe, get_scribe_db_path
                    sp = get_scribe_db_path()
                    if sp.exists() and sp != DB_PATH:
                        s_con = connect_scribe(init=False)
                        chat = s_con.execute("SELECT id, source, title, started, updated, n_msgs, url FROM chats WHERE id=?", (cid,)).fetchone()
                        if not chat and ("http" in cid or "/" in cid):
                            canon_id, norm_url, _ = canonicalize_chat_ref(url=cid)
                            chat = s_con.execute(
                                "SELECT id, source, title, started, updated, n_msgs, url FROM chats WHERE id = ? OR url = ? LIMIT 1",
                                (canon_id, norm_url),
                            ).fetchone()
                            if chat:
                                cid = chat["id"]
                        if chat:
                            active_con = s_con
                if not chat:
                    return {"error": f"Chat not found: {cid}"}
                max_m = min(200, max(1, int(args.get("max_messages", 80))))
                from_end = bool(args.get("from_end", False))
                offset = max(0, int(args.get("offset", 0)))
                do_clean = bool(args.get("clean", True))
                max_c = min(120000, max(2000, int(args.get('max_chars', 40000))))
                fetched = _fetch_chat_messages(active_con, cid, max_m, offset, from_end, do_clean, max_chars=max_c)
                return {
                    "chat": dict(chat),
                    **fetched,
                }
            finally:
                if s_con is not None:
                    s_con.close()

        if name == "list_canvases":
            q = (args.get("query") or "").strip()
            cid = (args.get("chat_id") or "").strip()
            ws = (args.get("workspace") or "").strip()
            lim = min(60, max(1, int(args.get("limit", 25))))
            where, params = ["1=1"], []
            if cid:
                where.append("cv.chat_id = ?")
                params.append(cid)
            if ws:
                where.append("COALESCE(cv.workspace, 'default') = ?")
                params.append(ws)
            def _fmt_canvas_rows(rows_in):
                formatted = []
                for r in rows_in:
                    d = dict(r)
                    ctype = d.pop("_content_type", "text")
                    raw_prev = d.get("preview")
                    dec_prev = decompress_text(raw_prev)
                    if ctype == "blob":
                        d["chars"] = len(dec_prev)
                    d["preview"] = dec_prev[:220]
                    formatted.append(d)
                return formatted

            select_cols = (
                "cv.id, cv.chat_id, cv.title, cv.type, cv.updated, length(cv.content) AS chars, "
                "typeof(cv.content) AS _content_type, "
                "CASE WHEN typeof(cv.content) = 'blob' THEN cv.content ELSE substr(cv.content, 1, 220) END AS preview, "
                "COALESCE(cv.workspace, 'default') AS workspace, "
                "c.title AS chat_title, COALESCE(c.url, '') AS url"
            )
            if q:
                fts_tokens = _build_fts_tokens(q)
                if fts_tokens:
                    fts_sql = (
                        f"SELECT {select_cols} FROM canvases_fts f "
                        f"JOIN canvases cv ON cv.rowid = f.rowid "
                        f"LEFT JOIN chats c ON c.id = cv.chat_id "
                        f"WHERE canvases_fts MATCH ? AND {' AND '.join(where)} "
                        f"ORDER BY bm25(canvases_fts) ASC, cv.updated DESC LIMIT ?"
                    )
                    try:
                        # Tier 1: strict AND
                        rows = con.execute(fts_sql, (" AND ".join(fts_tokens), *params, lim)).fetchall()
                        # Tier 2: relax to OR if AND yielded 0 rows
                        if not rows and len(fts_tokens) > 1:
                            rows = con.execute(fts_sql, (" OR ".join(fts_tokens), *params, lim)).fetchall()
                        if rows:
                            return _fmt_canvas_rows(rows)
                    except Exception as exc:
                        print(f"[mcp_server.list_canvases] FTS fallback: {exc}", file=sys.stderr)
                where.append("cv.title LIKE ?")
                params.append(f"%{q}%")
            rows = con.execute(
                f"""
                SELECT {select_cols}
                FROM canvases cv
                LEFT JOIN chats c ON c.id = cv.chat_id
                WHERE {' AND '.join(where)}
                ORDER BY cv.updated DESC
                LIMIT ?
                """,
                (*params, lim),
            ).fetchall()
            return _fmt_canvas_rows(rows)

        if name == "get_canvas":
            key = (args.get("canvas_id") or "").strip()
            if not key:
                return {"error": "canvas_id is required"}
            row = con.execute(
                "SELECT id, chat_id, title, type, file_path, updated, content FROM canvases WHERE id = ? OR lower(title) = lower(?) LIMIT 1",
                (key, key),
            ).fetchone()
            if not row:
                row = con.execute(
                    "SELECT id, chat_id, title, type, file_path, updated, content FROM canvases WHERE title LIKE ? ORDER BY updated DESC LIMIT 1",
                    (f"%{key}%",),
                ).fetchone()
            if not row:
                return {"error": f"Canvas not found: {key}"}
            from .db import resolve_canvas_content
            d = dict(row)
            full_content = resolve_canvas_content(d.get("file_path"), d.get("content"))
            total_chars = len(full_content)
            c_off = max(0, int(args.get("offset", 0)))
            c_max = min(120000, max(1000, int(args.get("max_chars", 32000))))
            chunk = full_content[c_off : c_off + c_max]
            c_trunc = (c_off + len(chunk)) < total_chars
            if c_trunc:
                chunk += f"\n...[canvas truncated at {c_off + len(chunk)}/{total_chars} chars; pass offset={c_off + c_max} to continue]..."
            d["content"] = chunk
            d["total_chars"] = total_chars
            d["offset"] = c_off
            d["truncated"] = c_trunc
            d["next_offset"] = (c_off + c_max) if c_trunc else None
            return d

        if name == "focus_canvas":
            from .app_harness import focus_canvas_spotlight
            cid = (args.get("canvas_id") or "").strip()
            if not cid:
                return {"error": "canvas_id is required"}
            raw_lines = args.get("lines")
            lines_list = [int(x) for x in raw_lines if isinstance(x, (int, str)) and str(x).isdigit()] if isinstance(raw_lines, list) else None
            return focus_canvas_spotlight(
                con,
                cid,
                line=int(args.get("line") or 0),
                end_line=int(args.get("end_line") or 0),
                lines=lines_list,
                query=str(args.get("query") or ""),
                node_title=str(args.get("node_title") or ""),
                note=str(args.get("note") or ""),
                highlight=bool(args.get("highlight", True)),
                clear=bool(args.get("clear", False)),
            )

        if name == "diff_canvas":
            from .app_harness import _cv_versions_table, ensure_canvas_versions_schema, list_canvas_versions
            from .diff_merge import compute_unified_diff
            cid = (args.get("canvas_id") or "").strip()
            if not cid:
                return {"error": "canvas_id is required"}
            ensure_canvas_versions_schema(con)
            tbl = _cv_versions_table(con)
            vers = list_canvas_versions(con, cid, limit=100)
            if not vers:
                return {"ok": True, "canvas_id": cid, "has_changes": False, "unified_diff": ""}
            to_v = int(args.get("to_version") or vers[0]["version_num"])
            from_v = int(args.get("from_version") or (vers[1]["version_num"] if len(vers) >= 2 else to_v))
            def _vt(vn: int):
                r = con.execute(f"SELECT content, content_hash FROM {tbl} WHERE canvas_id=? AND version_num=? LIMIT 1", (cid, vn)).fetchone()
                return (str(r["content"] or ""), str(r["content_hash"] or "")) if r else ("", "")
            ot, oh = _vt(from_v)
            nt, nh = _vt(to_v)
            d = compute_unified_diff(ot, nt, from_label=f"{cid}@v{from_v} ({oh[:8]})", to_label=f"{cid}@v{to_v} ({nh[:8]})")
            return {"ok": True, "canvas_id": cid, "from_v": from_v, "to_v": to_v, "from_hash": oh, "to_hash": nh, **d}

        if name == "audit_canvas_cleanup":
            lim = min(200, max(1, int(args.get("limit", 50))))
            prefix_chars = min(2000, max(0, int(args.get("prefix_chars", 200))))
            compact = bool(args.get("compact", False))
            include_ids = False if compact else bool(args.get("include_ids", True))
            if compact and "prefix_chars" not in args:
                prefix_chars = 120
            # Scope to non-external canvases (exclude local-canvases-* imported files unless requested)
            scope_where = "chat_id NOT LIKE 'local-canvases-%'"
            total_scanned = con.execute(f"SELECT COUNT(*) FROM canvases WHERE {scope_where}").fetchone()[0]
            empty_rows = con.execute(
                f"SELECT id, title, chat_id, type, updated FROM canvases WHERE ({scope_where}) AND (content IS NULL OR trim(content) = '') ORDER BY updated DESC LIMIT ?",
                (0 if compact else lim,),
            ).fetchall()
            empty_total = con.execute(
                f"SELECT COUNT(*) FROM canvases WHERE ({scope_where}) AND (content IS NULL OR trim(content) = '')"
            ).fetchone()[0]
            empty_by_type_rows = con.execute(
                f"""
                SELECT COALESCE(type, 'unknown') AS type, COUNT(*) AS cnt
                FROM canvases
                WHERE ({scope_where}) AND (content IS NULL OR trim(content) = '')
                GROUP BY type
                ORDER BY cnt DESC
                """
            ).fetchall()
            dup_hash_groups = con.execute(
                f"""
                SELECT SUBSTR(content, 1, 2000) AS match_key, COUNT(*) AS cnt, GROUP_CONCAT(id, ',') AS ids, MIN(title) AS sample_title
                FROM canvases
                WHERE ({scope_where}) AND content IS NOT NULL AND trim(content) != ''
                GROUP BY match_key
                HAVING COUNT(*) > 1
                ORDER BY cnt DESC
                LIMIT ?
                """,
                (lim,),
            ).fetchall()
            dup_title_groups = con.execute(
                f"""
                SELECT title, COUNT(*) AS cnt, GROUP_CONCAT(id, ',') AS ids
                FROM canvases
                WHERE ({scope_where}) AND title IS NOT NULL AND trim(title) != ''
                GROUP BY title
                HAVING COUNT(*) > 1
                ORDER BY cnt DESC
                LIMIT ?
                """,
                (lim,),
            ).fetchall()
            dup_content_out = []
            for r in dup_hash_groups:
                ids_str = str(r["ids"] or "")
                item = {
                    "cnt": r["cnt"],
                    "sample_title": r["sample_title"],
                }
                if prefix_chars > 0:
                    item["content_prefix"] = str(r["match_key"] or "")[:prefix_chars]
                if include_ids:
                    item["ids"] = ids_str
                else:
                    sample_ids = ids_str.split(",")[:3]
                    item["sample_ids"] = sample_ids
                dup_content_out.append(item)
            dup_title_out = []
            for r in dup_title_groups:
                ids_str = str(r["ids"] or "")
                item = {
                    "title": r["title"],
                    "cnt": r["cnt"],
                }
                if include_ids:
                    item["ids"] = ids_str
                else:
                    item["sample_ids"] = ids_str.split(",")[:3]
                dup_title_out.append(item)
            return {
                "ok": True,
                "scope": "non-external canvases (excluding local-canvases-*)",
                "compact": compact,
                "total_scanned": total_scanned,
                "empty_total": empty_total,
                "empty_by_type": [dict(r) for r in empty_by_type_rows],
                "empty_stubs": [] if compact else [dict(r) for r in empty_rows],
                "duplicate_content_hash_groups": dup_content_out,
                "duplicate_title_groups": dup_title_out,
            }

        if name == "delete_canvas":
            cids = []
            raw_cid = (args.get("canvas_id") or args.get("target_id") or "").strip()
            if raw_cid:
                cids.append(raw_cid)
            for s in (args.get("source_canvas_ids") or []):
                s_id = str(s or "").strip()
                if s_id and s_id not in cids:
                    cids.append(s_id)
            if not cids:
                return {"error": "canvas_id (or source_canvas_ids) is required"}
            delete_file = bool(args.get("delete_file", False))
            deleted = []
            not_found = []
            files_deleted = []
            warnings = []
            from .config import get_allowed_folders
            _del_roots = [(db.ROOT / "canvases").resolve(), *(p.resolve() for p in get_allowed_folders())]
            with _write_tx(con):
                for cid in cids:
                    row = con.execute("SELECT id, title, file_path FROM canvases WHERE id=? LIMIT 1", (cid,)).fetchone()
                    if not row:
                        not_found.append(cid)
                        continue
                    fp = str(row["file_path"] or "").strip()
                    con.execute("DELETE FROM canvases WHERE id=?", (cid,))
                    try:
                        con.execute("DELETE FROM canvas_versions WHERE canvas_id=?", (cid,))
                    except Exception as exc:
                        print(f"[mcp_server.delete_canvas] canvas_versions cleanup failed for {cid}: {exc}", file=sys.stderr)
                        warnings.append(f"canvas_versions cleanup failed for {cid}")
                    deleted.append({"id": cid, "title": str(row["title"] or ""), "file_path": fp})
                    if delete_file and fp:
                        try:
                            p = Path(fp).expanduser().resolve()
                            if _is_protected_path(p) or p.name.lower().endswith(_PROTECTED_SUFFIXES):
                                warnings.append(f"Refused to delete protected path: {p}")
                            elif not any(p != r and p.is_relative_to(r) for r in _del_roots):
                                warnings.append(f"Refused to delete path outside allowed folders: {p}")
                            elif p.is_file():
                                p.unlink()
                                files_deleted.append(str(p))
                        except Exception as exc:
                            print(f"[mcp_server.delete_canvas] unlink failed for {fp}: {exc}", file=sys.stderr)
                            warnings.append(f"Failed to delete file for {cid}: {exc}")
                if deleted:
                    try:
                        con.execute("DELETE FROM canvases_fts WHERE rowid NOT IN (SELECT rowid FROM canvases)")
                    except Exception as exc:
                        print(f"[mcp_server.delete_canvas] canvases_fts cleanup failed: {exc}", file=sys.stderr)
                        warnings.append("canvases_fts cleanup failed")
            res_del = {"ok": True, "deleted": deleted, "not_found": not_found, "files_deleted": files_deleted}
            if warnings:
                res_del["warnings"] = warnings
            return res_del

        if name == "merge_canvases":
            from .app_harness import save_hosted_canvas
            target_id = (args.get("canvas_id") or args.get("target_id") or "").strip()
            src_ids = [str(s or "").strip() for s in (args.get("source_canvas_ids") or []) if str(s or "").strip()]
            src_ids = [s for s in src_ids if s != target_id]
            if not src_ids:
                return {"error": "source_canvas_ids is required (list of canvas IDs to merge)"}
            target_row = con.execute("SELECT id, title, content, type, chat_id, workspace, project_name, summary FROM canvases WHERE id=? LIMIT 1", (target_id,)).fetchone() if target_id else None
            parts = []
            if target_row and str(target_row["content"] or "").strip():
                parts.append(str(target_row["content"] or "").strip())
            merged_sources = []
            for sid in src_ids:
                sr = con.execute("SELECT id, title, content, file_path FROM canvases WHERE id=? LIMIT 1", (sid,)).fetchone()
                if not sr:
                    continue
                body = str(sr["content"] or "").strip()
                if body:
                    parts.append(f"\n\n---\n\n<!-- Merged from {sid}: {sr['title']} -->\n\n{body}")
                merged_sources.append({"id": sid, "title": str(sr["title"] or ""), "file_path": str(sr["file_path"] or "")})
            if not merged_sources:
                return {"error": "No matching source canvases found"}
            merged_content = str(args.get("content") or "").strip() or "\n\n".join(parts)
            title = str(args.get("title") or (target_row["title"] if target_row else merged_sources[0]["title"]) or "Merged Canvas")
            saved = save_hosted_canvas(
                con,
                title=title,
                content=merged_content,
                canvas_id=target_id,
                artifact_type=str(args.get("artifact_type") or (target_row["type"] if target_row else "markdown") or "markdown"),
                chat_id=str(args.get("chat_id") or (target_row["chat_id"] if target_row else "") or ""),
                workspace=str(args.get("workspace") or (target_row["workspace"] if target_row else "default") or "default"),
                project_name=str(args.get("project_name") or (target_row["project_name"] if target_row else "") or ""),
                summary=str(args.get("summary") or (target_row["summary"] if target_row else "") or ""),
            )
            deleted_sources = []
            if bool(args.get("delete_sources", False)):
                with _write_tx(con):
                    for ms in merged_sources:
                        con.execute("DELETE FROM canvases WHERE id=?", (ms["id"],))
                        try:
                            con.execute("DELETE FROM canvas_versions WHERE canvas_id=?", (ms["id"],))
                        except Exception as exc:
                            print(f"[mcp_server.merge_canvases] canvas_versions cleanup failed for {ms['id']}: {exc}", file=sys.stderr)
                        deleted_sources.append(ms["id"])
                    if deleted_sources:
                        try:
                            con.execute("DELETE FROM canvases_fts WHERE rowid NOT IN (SELECT rowid FROM canvases)")
                        except Exception as exc:
                            print(f"[mcp_server.merge_canvases] canvases_fts cleanup failed: {exc}", file=sys.stderr)
            return {"ok": True, "target": saved, "merged_sources": merged_sources, "deleted_sources": deleted_sources}

        if name == "merge_canvas_preview":
            from .app_harness import _cv_versions_table, ensure_canvas_versions_schema, load_canvas_for_harness
            from .diff_merge import three_way_merge
            cid = (args.get("canvas_id") or "").strip()
            if not cid:
                return {"error": "canvas_id is required"}
            row = con.execute("SELECT id, content, content_hash FROM canvases WHERE id=? LIMIT 1", (cid,)).fetchone()
            if not row:
                return {"error": f"Canvas not found: {cid}"}
            ours = str(row["content"] or "")
            theirs = str(args.get("incoming_content") or args.get("content") or "")
            ensure_canvas_versions_schema(con)
            tbl = _cv_versions_table(con)
            if args.get("base_content"):
                base = str(args.get("base_content") or "")
            elif args.get("from_version") or args.get("base_version"):
                bv = int(args.get("from_version") or args.get("base_version"))
                br = con.execute(f"SELECT content FROM {tbl} WHERE canvas_id=? AND version_num=? LIMIT 1", (cid, bv)).fetchone()
                base = str(br["content"] or "") if br else ours
            else:
                base = ours
            res = three_way_merge(base, ours, theirs, ours_label=f"ours ({cid})", theirs_label="theirs (incoming)")
            return {"ok": True, "canvas_id": cid, "current_hash": str(row["content_hash"] or ""), **res}

        if name == "get_canvas_outline":
            from .canvas_tree import get_canvas_outline
            key = (args.get("canvas_id") or args.get("title") or "").strip()
            if not key:
                return {"error": "canvas_id is required"}
            o_kw = {
                "workspace": args.get("workspace") or None,
                "max_level": int(args.get("max_level") or 0),
                "query": str(args.get("query") or ""),
                "pending_only": bool(args.get("pending_only", False)),
                "compact": bool(args.get("compact", False)),
            }
            res = get_canvas_outline(con, canvas_id=key, **o_kw)
            if res.get("error"):
                res = get_canvas_outline(con, title=key, **o_kw)
            return res

        if name == "search_canvas_snippets":
            from .canvas_tree import search_canvas_snippets
            key = (args.get("canvas_id") or args.get("title") or "").strip()
            if not key:
                return {"error": "canvas_id is required"}
            _span_raw = args.get("span_size")
            _span_size = _safe_int(_span_raw, 0) if _span_raw not in (None, "") else None
            s_kw = {
                "query": str(args.get("query") or ""),
                "match_mode": str(args.get("match_mode") or "keyword"),
                "span": str(args.get("span") or "word"),
                "span_size": _span_size,
                "limit": max(1, _safe_int(args.get("limit"), 25)),
                "workspace": args.get("workspace") or None,
            }
            res = search_canvas_snippets(con, canvas_id=key, **s_kw)
            if res.get("error") and "Canvas not found" in str(res.get("error")):
                res = search_canvas_snippets(con, title=key, **s_kw)
            return res

        if name == "get_canvas_node":
            from .canvas_tree import get_canvas_node
            key = (args.get("canvas_id") or args.get("title") or "").strip()
            if not key:
                return {"error": "canvas_id is required"}
            res = get_canvas_node(
                con,
                canvas_id=key,
                node_id=args.get("node_id") or "",
                node_title=args.get("node_title") or "",
                start_line=int(args.get("start_line") or 0),
                end_line=int(args.get("end_line") or 0),
                workspace=args.get("workspace") or None,
            )
            if res.get("error") and "Canvas not found" in str(res.get("error")):
                res = get_canvas_node(
                    con,
                    title=key,
                    node_id=args.get("node_id") or "",
                    node_title=args.get("node_title") or "",
                    start_line=int(args.get("start_line") or 0),
                    end_line=int(args.get("end_line") or 0),
                    workspace=args.get("workspace") or None,
                )
            return res

        if name == "patch_canvas_node":
            from .canvas_tree import patch_canvas_node
            key = (args.get("canvas_id") or args.get("title") or "").strip()
            if not key:
                return {"error": "canvas_id is required"}
            pmode = args.get("patch_mode") or args.get("mode") or "replace"
            if pmode == "patch_node":
                pmode = "replace"
            p_batch = args.get("patches") if isinstance(args.get("patches"), list) else None
            p_kw = {
                "node_id": args.get("node_id") or "",
                "node_title": args.get("node_title") or "",
                "new_content": args.get("new_content") or "",
                "mode": pmode,
                "expected_hash": args.get("expected_hash") or "",
                "start_line": int(args.get("start_line") or 0),
                "end_line": int(args.get("end_line") or 0),
                "push_live": bool(args.get("push_live", True)),
                "workspace": args.get("workspace") or None,
                "patches": p_batch,
            }
            res = patch_canvas_node(con, canvas_id=key, **p_kw)
            if res.get("error") and "Canvas not found" in str(res.get("error")):
                res = patch_canvas_node(con, title=key, **p_kw)
            if res.get("ok") and res.get("canvas_id"):
                from .app_harness import (
                    _compute_changed_lines,
                    _cv_versions_table,
                    _resolve_urls_for_canvas,
                    list_canvas_versions,
                    record_canvas_activity,
                    record_canvas_version,
                    set_canvas_spotlight,
                )
                if res.get("patches_applied"):
                    patch_note = f"{res['patches_applied']} patches"
                else:
                    patch_note = str(args.get("node_title") or "").strip()[:80] or "edited"
                row_c = con.execute("SELECT title, content FROM canvases WHERE id = ?", (res["canvas_id"],)).fetchone()
                if row_c is not None:
                    new_body = str(row_c[1] or "")
                    vnum = record_canvas_version(
                        con,
                        canvas_id=res["canvas_id"],
                        title=str(row_c[0] or res.get("title") or res["canvas_id"]),
                        content=new_body,
                        note=patch_note,
                        editor_agent=str(args.get("agent_id") or ""),
                        editor_chat_id=str(args.get("chat_id") or ""),
                    )
                    res["version_num"] = vnum
                    try:
                        changed_lines: list[int] = []
                        vers = list_canvas_versions(con, res["canvas_id"], limit=2)
                        if len(vers) >= 2:
                            tbl = _cv_versions_table(con)
                            prev_row = con.execute(
                                f"SELECT content FROM {tbl} WHERE canvas_id = ? AND version_num = ?",
                                (res["canvas_id"], int(vers[1]["version_num"])),
                            ).fetchone()
                            if prev_row is not None:
                                changed_lines = _compute_changed_lines(str(prev_row[0] or ""), new_body)
                        s_ln = int(res.get("start_line") or 0)
                        e_ln = int(res.get("end_line") or s_ln or 0)
                        if changed_lines or s_ln > 0:
                            set_canvas_spotlight(
                                res["canvas_id"],
                                lines=changed_lines or None,
                                line=0 if changed_lines else s_ln,
                                end_line=0 if changed_lines else e_ln,
                                note=f"Patched: {patch_note}",
                                highlight=True,
                            )
                    except Exception:
                        pass
                record_canvas_activity(
                    canvas_id=res["canvas_id"],
                    title=res.get("title") or res["canvas_id"],
                    artifact_type=res.get("type") or "markdown",
                    action="patched",
                    content_hash=res.get("new_hash") or "",
                )
                res.update(_resolve_urls_for_canvas(res["canvas_id"]))
            return res

        if name == "save_canvas":
            from .app_harness import save_hosted_canvas
            return save_hosted_canvas(
                con,
                title=str(args.get("title") or ""),
                content=args.get("content") if args.get("content") is not None else args.get("new_content"),
                canvas_id=str(args.get("canvas_id") or ""),
                artifact_type=str(args.get("artifact_type") or args.get("type") or ""),
                chat_id=str(args.get("chat_id") or ""),
                workspace=str(args.get("workspace") or "default"),
                editor_agent=str(args.get("agent_id") or ""),
                project_name=str(args.get("project_name") or ""),
                tags=args.get("tags"),
                summary=str(args.get("summary") or ""),
            )

        if name == "patch_local_file":
            if args.get("patches") is not None:
                from .self_dev import patch_local_files_batch
                return patch_local_files_batch(
                    patches=args.get("patches") or [],
                    reason=str(args.get("reason") or ""),
                    agent_id=str(args.get("agent_id") or ""),
                    stage=bool(args.get("stage", False)),
                )
            from .self_dev import patch_local_file
            return patch_local_file(
                path=str(args.get("path") or ""),
                old_text=str(args.get("old_text") or ""),
                new_text=str(args.get("new_text") or ""),
                start_line=int(args.get("start_line") or 0),
                end_line=int(args.get("end_line") or 0),
                expected_sha256=str(args.get("expected_sha256") or ""),
                create_if_missing=bool(args.get("create_if_missing", False)),
                edits=args.get("edits") if "edits" in args else None,
                reason=str(args.get("reason") or ""),
                agent_id=str(args.get("agent_id") or ""),
                stage=bool(args.get("stage", False)),
                non_blocking=bool(args.get("non_blocking", False)),
            )

        if name == "run_local_tests":
            from .self_dev import run_local_tests
            return run_local_tests(pattern=str(args.get("pattern") or "test_*.py"))

        if name == "capture_frames":
            from .frame_capture import capture_viewer_frames
            return capture_viewer_frames(
                url=str(args.get("url") or ""),
                spell_id=str(args.get("spell_id") or args.get("query") or ""),
                grade=int(args.get("grade") or 0),
                frames=int(args.get("frames") or 4),
                interval_ms=int(args.get("interval_ms") or 750),
                warmup_ms=int(args.get("warmup_ms") or 450),
                canvas_selector=str(args.get("canvas_selector") or "#simACanvas"),
                return_image=bool(args.get("return_image", True)),
            )

        if name == "capture_dom":
            from .dom_snapshot import list_dom_snapshots, request_live_dom_snapshot
            host_filter = str(args.get("url") or args.get("query") or "").strip()
            if args.get("files_only") or host_filter.lower() == "list":
                return list_dom_snapshots(limit=int(args.get("limit") or 25), host_filter="" if host_filter.lower() == "list" else host_filter)
            sel = str(args.get("canvas_selector") or "").strip()
            if sel == "#simACanvas":
                sel = ""
            return request_live_dom_snapshot(host_filter=host_filter, selector=sel, timeout_s=6.0)

        if name == "request_server_restart":
            from .self_dev import request_server_restart
            return request_server_restart(reason=str(args.get("reason") or ""))

        if name == "read_console_logs":
            from .self_dev import read_console_logs
            return read_console_logs(lines=args.get("lines", 100))

        if name == "read_edit_ledger":
            from .self_dev import read_edit_ledger
            return read_edit_ledger(
                limit=args.get("limit", 50),
                path=(str(args.get("path") or "") or None),
                agent_id=(str(args.get("agent_id") or "") or None),
            )

        if name == "list_staged_edits":
            from .self_dev import list_staged_edits
            return list_staged_edits(
                path=(str(args.get("path") or "") or None),
                agent_id=(str(args.get("agent_id") or "") or None),
            )

        if name == "apply_staged_edit":
            from .self_dev import apply_staged_edit
            return apply_staged_edit(
                staged_id=str(args.get("staged_id") or ""),
                path=str(args.get("path") or ""),
            )

        if name == "drop_staged_edit":
            from .self_dev import drop_staged_edit
            return drop_staged_edit(staged_id=str(args.get("staged_id") or ""))

        if name == "setup_app_shortcuts":
            from .self_dev import setup_app_shortcuts
            return setup_app_shortcuts(
                target_dir=(str(args.get("path") or "").strip() or None),
                shortcuts=(args.get("items") if isinstance(args.get("items"), list) and args.get("items") else None),
            )

        if name == "git" or name in (
            "git_info", "git_repo_info", "git_status", "git_diff", "git_log",
            "git_branches", "git_create_branch", "git_switch_branch", "git_commit", "git_merge", "git_push",
        ):
            from .config import get_allowed_folders
            from . import self_dev as _sd

            gmode = str(args.get("mode") or "status").strip().lower() if name == "git" else name.removeprefix("git_")
            if gmode == "repo_info":
                gmode = "info"
            raw_path = str(args.get("path") or "").strip()
            target_path = Path(raw_path).expanduser().resolve() if raw_path else db.ROOT.resolve()
            allowed_roots = [db.ROOT.resolve(), *(p.resolve() for p in get_allowed_folders())]
            if not any(target_path == ar or target_path.is_relative_to(ar) for ar in allowed_roots):
                return {"ok": False, "error": f"Path is outside allowed_folders: {target_path}"}

            if gmode == "info":
                return _sd.git_repo_info(target_path)
            if gmode == "status":
                return _sd.git_status(target_path)
            if gmode == "diff":
                return _sd.git_diff(target_path, ref=str(args.get("ref") or ""))
            if gmode == "log":
                return _sd.git_log(target_path, limit=int(args.get("limit") or 15))
            if gmode == "branches":
                return _sd.git_branches(target_path)

            if gmode in ("create_branch", "switch_branch", "commit", "merge", "push"):
                sd_cfg = _sd.load_self_dev_config(db.ROOT)
                if not sd_cfg.get("allow_local_write"):
                    return {
                        "ok": False,
                        "error": f"Mutating git mode '{gmode}' is disabled. Tick 'Allow MCP File Edits' in the Chat Context Control Panel first.",
                    }
                writable_roots = [
                    Path(f).resolve()
                    for f in (sd_cfg.get("writable_folders") or [])
                    if str(f).strip()
                ]
                if not any(target_path == wr or target_path.is_relative_to(wr) for wr in writable_roots):
                    return {
                        "ok": False,
                        "error": f"Path is outside configured writable_folders for mutating git mode '{gmode}': {target_path}",
                    }

            if gmode == "create_branch":
                return _sd.git_create_branch(
                    target_path,
                    name=str(args.get("name") or ""),
                    checkout=bool(args.get("checkout", True)),
                )
            if gmode == "switch_branch":
                return _sd.git_switch_branch(target_path, name=str(args.get("name") or ""))
            if gmode == "commit":
                return _sd.git_commit(target_path, message=str(args.get("message") or ""))
            if gmode == "merge":
                return _sd.git_merge(target_path, source_branch=str(args.get("source_branch") or ""))
            if gmode == "push":
                return _sd.git_push(
                    target_path,
                    remote=str(args.get("remote") or "").strip() or None,
                    branch=str(args.get("branch") or "").strip() or None,
                    set_upstream=bool(args.get("set_upstream", False)),
                )
            return {"ok": False, "error": f"Unknown git mode: {gmode}"}

        if name == "sync_chat":
            from .sync_status import check_chat_sync, list_unsynced_chats, push_chat_snapshot
            smode = str(args.get("mode") or "check").strip().lower()
            if smode == "list_unsynced":
                items = list_unsynced_chats(con, limit=int(args.get("limit") or 50))
                return {"ok": True, "count": len(items), "chats": items}
            if smode == "push":
                return push_chat_snapshot(
                    con,
                    title=str(args.get("title") or ""),
                    messages=args.get("messages") if isinstance(args.get("messages"), list) else None,
                    summary=str(args.get("summary") or ""),
                    chat_id=str(args.get("chat_id") or ""),
                    source=str(args.get("source") or "gemini"),
                    url=str(args.get("url") or ""),
                    device=str(args.get("device") or "mobile"),
                )
            return check_chat_sync(
                con,
                chat_id=str(args.get("chat_id") or ""),
                title=str(args.get("title") or ""),
                last_turn_snippet=str(args.get("last_turn_snippet") or ""),
                source=str(args.get("source") or "gemini"),
                url=str(args.get("url") or ""),
                device=str(args.get("device") or "mobile"),
                auto_flag=bool(args.get("auto_flag", True)),
            )

        if name == "get_context_pack":
            raw_cids = args.get("chat_ids")
            if isinstance(raw_cids, str) and raw_cids.strip():
                cids = [raw_cids.strip()]
            elif isinstance(raw_cids, list):
                cids = [str(c).strip() for c in raw_cids if str(c).strip()]
            else:
                cids = []
            if not cids:
                return {"error": "chat_ids is required"}
            q = args.get("query") or ""
            max_chars = min(30000, max(1000, int(args.get("max_chars", 12000))))
            res = api_pack({"chat_ids": cids, "query": q, "max_chars": max_chars}, con=con)
            if hasattr(res, "body"):
                return res.body.decode("utf-8", errors="replace")
            return res

        if name == "get_related":
            cid = str(args.get("chat_id") or "").strip()
            if not cid:
                return {"error": "chat_id is required"}
            return api_related(
                cid,
                k=int(args.get("k", 8)),
                include_weak=bool(args.get("include_weak", False)),
                con=con,
            )

        if name == "help":
            from .help_guide import get_help
            return get_help(str(args.get("topic") or "overview"))

        if name == "list_topics":
            rows = con.execute(
                "SELECT t.id, t.name, COUNT(c.id) AS count FROM topics t LEFT JOIN chats c ON t.id=c.topic_id GROUP BY t.id HAVING count > 0 ORDER BY count DESC"
            ).fetchall()
            return [dict(r) for r in rows]

        if name == "get_topic_tree":
            ws = str(args.get("workspace") or "").strip() or None
            target_db = db.get_workspace_db_path(ws) if ws else db.DB_PATH
            ws_con = None
            active_con = con
            try:
                if target_db != db.DB_PATH:
                    if not target_db.exists():
                        return {"error": f"Workspace database not found: {ws}"}
                    ws_con = connect(db_path=target_db)
                    active_con = ws_con
                try:
                    from .geo_tree import Expanding777Tree
                    return Expanding777Tree.get_hierarchy_json(active_con)
                except Exception:
                    try:
                        rows = active_con.execute(
                            "SELECT node_id, parent_id, depth, label, item_count, is_leaf FROM topic_tree_nodes ORDER BY depth ASC, item_count DESC"
                        ).fetchall()
                        return {"nodes": [dict(r) for r in rows], "total_nodes": len(rows)}
                    except Exception as exc:
                        return {"error": f"topic_tree unavailable: {exc}"}
            finally:
                if ws_con is not None:
                    ws_con.close()

        if name == "get_storage_stats":
            ws = str(args.get("workspace") or "").strip() or None
            target_db = db.get_workspace_db_path(ws) if ws else db.DB_PATH
            ws_con = None
            active_con = con
            try:
                if target_db != db.DB_PATH:
                    if not target_db.exists():
                        return {"error": f"Workspace database not found: {ws}"}
                    ws_con = connect(db_path=target_db)
                    active_con = ws_con
                from .server import compute_storage_stats
                return compute_storage_stats(active_con, target_db)
            except Exception as exc:
                return {"error": f"storage_stats unavailable: {exc}"}
            finally:
                if ws_con is not None:
                    ws_con.close()


        if name == "orphaned_canvases":
            return find_orphaned_canvases(con, limit=int(args.get("limit", 40)), canvases_dir=args.get("canvases_dir"))

        if name == "concept_evolution":
            term = str(args.get("term") or "").strip()
            if not term:
                return {"error": "term is required"}
            return trace_concept_evolution(con, term=term, limit=int(args.get("limit", 30)))

        if name == "unfinished_ideas":
            return find_unfinished_ideas(con, limit=int(args.get("limit", 30)))

        if name == "save_memory_note":
            _ensure_notes_table(con)
            now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            title = str(args.get("title") or "").strip()
            content = str(args.get("content") or "").strip()
            if not title or not content:
                return {"error": "title and content are required"}
            tags = _norm_tags(args.get("tags"))
            category = (args.get("category") or "general").strip()
            entity_key = (args.get("entity_key") or "").strip()
            workspace = (args.get("workspace") or "default").strip() or "default"
            valid_from = _norm_ts(args.get("valid_from") or "") or now
            valid_to = _norm_ts(args.get("valid_to") or "") or None
            expires_at = _norm_ts(args.get("expires_at") or "") or None
            supersede_prev = bool(args["supersede_previous"]) if "supersede_previous" in args else bool(entity_key)

            # Human-in-the-loop write trust boundary (inspired by memhub pending_writes):
            # separate approval modes for 'board' (tasks/project board) vs 'memory' (notes).
            if not args.get("_approved"):
                from .db import get_write_mode, stage_pending_memory_write
                _is_board = bool(str(category or "").lower() in ("task", "guardrail", "desire", "anti_desire") or args.get("project_name"))
                _scope = "board" if _is_board else "memory"
                if get_write_mode(_scope) == "review":
                    staged = stage_pending_memory_write(
                        con,
                        title=title,
                        content=content,
                        tags=tags,
                        category=category,
                        entity_key=entity_key,
                        workspace=workspace,
                        payload={
                            "title": title,
                            "content": content,
                            "tags": tags,
                            "category": category,
                            "entity_key": entity_key,
                            "workspace": workspace,
                            "valid_from": valid_from,
                            "valid_to": valid_to,
                            "expires_at": expires_at,
                            "supersede_previous": supersede_prev,
                        },
                    )
                    return {
                        "ok": True,
                        "staged": True,
                        "scope": _scope,
                        "pending_id": staged["id"],
                        "status": "pending_review",
                        "message": f"Staged in Reviews tab ({_scope}_write_mode=review). Approve in Reviews tab.",
                    }

            guard = None
            gate_action = "save"
            gate_target_id = None
            gate_reason = ""
            room_id = _safe_int(args.get("room_id"), 0)
            omega_tier = _safe_int(args.get("omega_tier"), 3)
            try:
                from .memory_guard import MemoryLifecycleGuard
                guard = MemoryLifecycleGuard(con)
                if hasattr(guard, "evaluate_write_gate"):
                    gate = guard.evaluate_write_gate(
                        title=title,
                        content=content,
                        entity_key=entity_key,
                        tags=tags,
                        workspace=workspace,
                        category=category,
                    )
                    if isinstance(gate, dict):
                        gate_action = str(gate.get("action") or "save")
                        gate_target_id = gate.get("target_id")
                        gate_reason = str(gate.get("reason") or "")
                        if gate.get("room_id") is not None:
                            room_id = int(gate["room_id"])
                        if gate.get("omega_tier") is not None:
                            omega_tier = int(gate["omega_tier"])
            except Exception as exc:
                print(f"[mcp_server.save_memory_note] MemoryLifecycleGuard unavailable: {exc}", file=sys.stderr)
                guard = None

            if gate_action == "ignore":
                return {
                    "ok": True,
                    "skipped": True,
                    "action": "ignore",
                    "reason": gate_reason or "Skipped as duplicate or chatter",
                    "target_id": gate_target_id,
                    "room_id": room_id,
                    "omega_tier": omega_tier,
                }

            if gate_action == "blocked_locked":
                return {
                    "ok": False,
                    "blocked": True,
                    "action": "blocked_locked",
                    "locked_note_id": gate_target_id,
                    "reason": gate_reason or "Overwrite refused: conflicting memory note is locked",
                }

            if gate_action == "flip_opposite":
                _is_task_or_bug = (
                    str(category or "").strip().lower() == "bug"
                    or any(args.get(k) is not None for k in ("project_name", "sub_project", "task_status", "priority", "gluon_vertex", "depends_on"))
                    or bool(re.search(r"^\s*bug_id\s*:", str(content or ""), re.M | re.I))
                )
                if _is_task_or_bug and not entity_key:
                    gate_action = "save"

            _has_task_args = any(args.get(k) is not None for k in ("project_name", "sub_project", "task_status", "priority", "gluon_vertex", "depends_on"))
            _task_fields: dict | None = None
            if _has_task_args:
                from .task_board import (
                    check_gluon_conflicts,
                    ensure_task_columns,
                    infer_default_status,
                    normalize_depends_on,
                    split_project_path,
                )
                ensure_task_columns(con)
                p_name, sub_p = split_project_path(str(args.get("project_name") or ""), str(args.get("sub_project") or ""))
                gv = str(args.get("gluon_vertex") or "").strip().lower()
                t_stat = infer_default_status(gv, str(args.get("task_status") or ""))
                prio = str(args.get("priority") or "p2").strip().lower()
                deps = normalize_depends_on(args.get("depends_on"))
                _task_fields = {
                    "project_name": p_name,
                    "sub_project": sub_p,
                    "task_status": t_stat,
                    "priority": prio,
                    "gluon_vertex": gv,
                    "depends_on": deps,
                    "depends_on_json": json.dumps(deps),
                }

            result_payload: dict = {}
            if gate_action == "flip_opposite":
                superseded_ids: list[int] = []
                with _write_tx(con):
                    if gate_target_id is not None:
                        con.execute(
                            "UPDATE memory_notes SET status='superseded', valid_to=COALESCE(valid_to, ?), updated=? WHERE id=? AND COALESCE(status,'active')='active'",
                            (now, now, int(gate_target_id)),
                        )
                        superseded_ids.append(int(gate_target_id))
                    if entity_key:
                        ex_ek = con.execute(
                            "SELECT id FROM memory_notes WHERE entity_key=? AND COALESCE(workspace,'default')=? AND COALESCE(status,'active')='active' ORDER BY id DESC LIMIT 1",
                            (entity_key, workspace),
                        ).fetchone()
                        if ex_ek and int(ex_ek["id"]) not in superseded_ids:
                            con.execute(
                                "UPDATE memory_notes SET status='superseded', valid_to=COALESCE(valid_to, ?), updated=? WHERE id=?",
                                (now, now, int(ex_ek["id"])),
                            )
                            superseded_ids.append(int(ex_ek["id"]))
                    cur = con.execute(
                        "INSERT INTO memory_notes(title, content, tags, category, entity_key, status, valid_from, valid_to, expires_at, workspace, room_id, omega_tier, memory_tier, created, updated) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (title, content, tags, category, entity_key, "active", valid_from, valid_to, expires_at, workspace, room_id, omega_tier, "active", now, now),
                    )
                    new_id = cur.lastrowid
                    for sid in superseded_ids:
                        con.execute("UPDATE memory_notes SET superseded_by=? WHERE id=?", (new_id, sid))
                    if _task_fields is not None:
                        conf = check_gluon_conflicts(
                            con,
                            project_name=_task_fields["project_name"],
                            sub_project=_task_fields["sub_project"],
                            title=title,
                            content=content,
                            gluon_vertex=_task_fields["gluon_vertex"],
                            exclude_note_id=new_id,
                        )
                        if conf["auto_status"]:
                            _task_fields["task_status"] = conf["auto_status"]
                        con.execute(
                            "UPDATE memory_notes SET project_name=?, sub_project=?, task_status=?, priority=?, gluon_vertex=?, depends_on_json=? WHERE id=?",
                            (_task_fields["project_name"], _task_fields["sub_project"], _task_fields["task_status"], _task_fields["priority"], _task_fields["gluon_vertex"], _task_fields["depends_on_json"], int(new_id)),
                        )
                        _task_fields["gluon_conflicts"] = conf["conflicts"]
                result_payload = {
                    "ok": True,
                    "id": new_id,
                    "created": now,
                    "action": "flip_opposite",
                    "superseded_id": int(gate_target_id) if gate_target_id is not None else (superseded_ids[0] if superseded_ids else None),
                    "room_id": room_id,
                    "omega_tier": omega_tier,
                    "reason": gate_reason,
                }
            else:
                with _write_tx(con):
                    if entity_key:
                        existing = con.execute(
                            "SELECT id FROM memory_notes WHERE entity_key=? AND COALESCE(workspace,'default')=? AND COALESCE(status,'active')='active' ORDER BY id DESC LIMIT 1",
                            (entity_key, workspace),
                        ).fetchone()
                    else:
                        existing = con.execute(
                            "SELECT id FROM memory_notes WHERE lower(title)=lower(?) AND COALESCE(workspace,'default')=? AND COALESCE(status,'active')='active' ORDER BY id DESC LIMIT 1",
                            (title, workspace),
                        ).fetchone()
                    if existing and not supersede_prev:
                        con.execute(
                            "UPDATE memory_notes SET title=?, content=?, tags=COALESCE(NULLIF(?,''), tags), category=?, entity_key=COALESCE(NULLIF(?,''), entity_key), workspace=?, valid_from=?, valid_to=?, expires_at=?, room_id=?, omega_tier=?, memory_tier='active', updated=? WHERE id=?",
                            (title, content, tags, category, entity_key, workspace, valid_from, valid_to, expires_at, room_id, omega_tier, now, existing["id"]),
                        )
                        note_id_saved = existing["id"]
                        result_payload = {
                            "ok": True,
                            "id": note_id_saved,
                            "updated": now,
                            "mode": "upserted",
                            "action": gate_action,
                            "room_id": room_id,
                            "omega_tier": omega_tier,
                        }
                    else:
                        if existing and supersede_prev:
                            con.execute(
                                "UPDATE memory_notes SET status='superseded', valid_to=COALESCE(valid_to, ?), updated=? WHERE id=?",
                                (now, now, existing["id"]),
                            )
                        cur = con.execute(
                            "INSERT INTO memory_notes(title, content, tags, category, entity_key, status, valid_from, valid_to, expires_at, workspace, room_id, omega_tier, memory_tier, created, updated) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (title, content, tags, category, entity_key, "active", valid_from, valid_to, expires_at, workspace, room_id, omega_tier, "active", now, now),
                        )
                        new_id = cur.lastrowid
                        note_id_saved = new_id
                        if existing and supersede_prev:
                            con.execute("UPDATE memory_notes SET superseded_by=? WHERE id=?", (new_id, existing["id"]))
                        result_payload = {
                            "ok": True,
                            "id": note_id_saved,
                            "created": now,
                            "action": gate_action,
                            "superseded_id": existing["id"] if (existing and supersede_prev) else None,
                            "room_id": room_id,
                            "omega_tier": omega_tier,
                        }
                    if _task_fields is not None:
                        conf = check_gluon_conflicts(
                            con,
                            project_name=_task_fields["project_name"],
                            sub_project=_task_fields["sub_project"],
                            title=title,
                            content=content,
                            gluon_vertex=_task_fields["gluon_vertex"],
                            exclude_note_id=note_id_saved,
                        )
                        if conf["auto_status"]:
                            _task_fields["task_status"] = conf["auto_status"]
                        con.execute(
                            "UPDATE memory_notes SET project_name=?, sub_project=?, task_status=?, priority=?, gluon_vertex=?, depends_on_json=? WHERE id=?",
                            (_task_fields["project_name"], _task_fields["sub_project"], _task_fields["task_status"], _task_fields["priority"], _task_fields["gluon_vertex"], _task_fields["depends_on_json"], int(note_id_saved)),
                        )
                        _task_fields["gluon_conflicts"] = conf["conflicts"]

            if guard is not None and hasattr(guard, "enforce_room_cap"):
                try:
                    demoted_ids = list(guard.enforce_room_cap(room_id, workspace=workspace, max_slots=7) or [])
                    if demoted_ids:
                        result_payload["demoted_ids"] = demoted_ids
                except Exception:
                    pass
            if _task_fields is not None:
                result_payload.update({
                    "project_name": _task_fields["project_name"],
                    "sub_project": _task_fields["sub_project"],
                    "task_status": _task_fields["task_status"],
                    "priority": _task_fields["priority"],
                    "gluon_vertex": _task_fields["gluon_vertex"],
                    "depends_on": _task_fields["depends_on"],
                    "gluon_conflicts": _task_fields.get("gluon_conflicts", []),
                })
            return result_payload

        if name == "update_memory_note":
            import sqlite3 as _sqlite3
            _ensure_notes_table(con)
            if args.get("note_id") is None:
                return {"error": "note_id is required"}
            nid = _safe_int(args.get("note_id"), -1)
            if nid < 0:
                return {"error": f"Invalid note_id: {args.get('note_id')}"}
            _ALLOWED_NOTE_STATUSES = {"active", "superseded", "archived"}
            raw_status = args.get("status")
            validated_status = None
            if raw_status is not None and str(raw_status).strip() != "":
                validated_status = str(raw_status).strip().lower()
                if validated_status not in _ALLOWED_NOTE_STATUSES:
                    return {"error": f"Invalid status '{raw_status}'; expected one of: active, archived, superseded"}
            _has_task_args = any(args.get(k) is not None for k in ("project_name", "sub_project", "task_status", "priority", "gluon_vertex", "depends_on"))
            if _has_task_args:
                from .task_board import ensure_task_columns, normalize_depends_on, split_project_path
                ensure_task_columns(con)
            try:
                with _write_tx(con):
                    row = con.execute("SELECT * FROM memory_notes WHERE id=?", (nid,)).fetchone()
                    if not row:
                        return {"error": f"Memory note not found: {nid}"}
                    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                    new_tags = _norm_tags(args.get("tags")) if args.get("tags") is not None else row["tags"]
                    con.execute(
                        "UPDATE memory_notes SET title=?, content=?, tags=?, category=?, status=?, updated=? WHERE id=?",
                        (
                            (args.get("title") or "").strip() or row["title"],
                            (args.get("content") or "").strip() or row["content"],
                            new_tags,
                            (args.get("category") or "").strip() or row["category"],
                            validated_status if validated_status is not None else row["status"],
                            now,
                            nid,
                        ),
                    )
                    if _has_task_args:
                        row_keys = set(row.keys())
                        p_in = args.get("project_name") if args.get("project_name") is not None else ((row["project_name"] if "project_name" in row_keys else "") or "")
                        s_in = args.get("sub_project") if args.get("sub_project") is not None else ((row["sub_project"] if "sub_project" in row_keys else "") or "")
                        p_name, sub_p = split_project_path(str(p_in), str(s_in))
                        t_stat = str(args.get("task_status") if args.get("task_status") is not None else ((row["task_status"] if "task_status" in row_keys else "") or "")).strip().lower()
                        prio = str(args.get("priority") if args.get("priority") is not None else ((row["priority"] if "priority" in row_keys else "p2") or "p2")).strip().lower()
                        gv = str(args.get("gluon_vertex") if args.get("gluon_vertex") is not None else ((row["gluon_vertex"] if "gluon_vertex" in row_keys else "") or "")).strip().lower()
                        deps_json = json.dumps(normalize_depends_on(args.get("depends_on"))) if args.get("depends_on") is not None else ((row["depends_on_json"] if "depends_on_json" in row_keys else "[]") or "[]")
                        con.execute(
                            "UPDATE memory_notes SET project_name=?, sub_project=?, task_status=?, priority=?, gluon_vertex=?, depends_on_json=? WHERE id=?",
                            (p_name, sub_p, t_stat, prio, gv, deps_json, nid),
                        )
            except _sqlite3.IntegrityError as exc:
                return {"ok": False, "error": f"Cannot update memory note {nid}: {exc}"}
            return {"ok": True, "id": nid, "updated": now}

        if name == "supersede_memory_note":
            _ensure_notes_table(con)
            if args.get("old_note_id") is None:
                return {"error": "old_note_id is required"}
            new_title = str(args.get("title") or "").strip()
            new_content = str(args.get("content") or "").strip()
            if not new_title or not new_content:
                return {"error": "title and content are required"}
            old_id = _safe_int(args.get("old_note_id"), -1)
            if old_id < 0:
                return {"error": f"Invalid old_note_id: {args.get('old_note_id')}"}
            from .task_board import ensure_task_columns, infer_default_status, normalize_depends_on, split_project_path
            ensure_task_columns(con)
            with _write_tx(con):
                old_row = con.execute("SELECT * FROM memory_notes WHERE id=?", (old_id,)).fetchone()
                if not old_row:
                    return {"error": f"Old memory note not found: {old_id}"}
                if (old_row["status"] or "active") != "active":
                    return {"error": f"Note {old_id} is already {old_row['status']}; only active notes can be superseded"}
                now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                cat = (args.get("category") or "").strip() or old_row["category"] or "general"
                old_keys = set(old_row.keys())
                ekey = old_row["entity_key"] if "entity_key" in old_keys else ""
                old_ws = (old_row["workspace"] if "workspace" in old_keys else None) or "default"
                old_room = _safe_int(old_row["room_id"] if "room_id" in old_keys else 0, 0)
                old_omega = _safe_int(old_row["omega_tier"] if "omega_tier" in old_keys else 3, 3)
                new_tags = _norm_tags(args.get("tags")) if args.get("tags") is not None else (old_row["tags"] or "")
                con.execute(
                    "UPDATE memory_notes SET status='superseded', valid_to=COALESCE(valid_to, ?), updated=? WHERE id=?",
                    (now, now, old_id),
                )
                cur = con.execute(
                    "INSERT INTO memory_notes(title, content, tags, category, entity_key, status, valid_from, workspace, room_id, omega_tier, memory_tier, created, updated) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (new_title, new_content, new_tags, cat, ekey or "", "active", now, old_ws, old_room, old_omega, "active", now, now),
                )
                new_id = cur.lastrowid
                con.execute("UPDATE memory_notes SET superseded_by=? WHERE id=?", (new_id, old_id))
                old_gv = str(old_row["gluon_vertex"] or "") if "gluon_vertex" in old_keys else ""
                old_ts = str(old_row["task_status"] or "") if "task_status" in old_keys else ""
                old_prio = str(old_row["priority"] or "p2").strip().lower() if "priority" in old_keys else "p2"
                old_deps_json = str(old_row["depends_on_json"] or "[]") if "depends_on_json" in old_keys else "[]"
                if old_gv or old_ts:
                    con.execute("UPDATE memory_notes SET gluon_vertex='was_like', task_status='cancelled' WHERE id=?", (old_id,))
                p_in = args.get("project_name") if args.get("project_name") is not None else (old_row["project_name"] if "project_name" in old_keys else "")
                s_in = args.get("sub_project") if args.get("sub_project") is not None else (old_row["sub_project"] if "sub_project" in old_keys else "")
                p_name, sub_p = split_project_path(str(p_in or ""), str(s_in or ""))
                new_gv = str(args.get("gluon_vertex") or old_gv or "").strip().lower()
                new_prio = str(args.get("priority") if args.get("priority") is not None else old_prio).strip().lower()
                new_deps_json = json.dumps(normalize_depends_on(args.get("depends_on"))) if args.get("depends_on") is not None else old_deps_json
                new_ts = infer_default_status(new_gv, str(args.get("task_status") if args.get("task_status") is not None else old_ts))
                if p_name or sub_p or new_gv or new_ts or new_prio != "p2" or new_deps_json not in ("", "[]"):
                    con.execute(
                        "UPDATE memory_notes SET project_name=?, sub_project=?, gluon_vertex=?, task_status=?, priority=?, depends_on_json=? WHERE id=?",
                        (p_name, sub_p, new_gv, new_ts, new_prio, new_deps_json, new_id),
                    )
            return {"ok": True, "new_id": new_id, "superseded_id": old_id, "updated": now}

        if name == "list_memory_notes":
            _ensure_notes_table(con)
            q = (args.get("query") or "").strip()
            at_time = _norm_ts(args.get("at_time") or "")
            status = (args.get("status") or ("all" if at_time else "active")).strip().lower()
            category = (args.get("category") or "").strip()
            entity_key = (args.get("entity_key") or "").strip()
            workspace = (args.get("workspace") or "").strip()
            include_expired = bool(args.get("include_expired", False))
            lim = min(50, max(1, _safe_int(args.get("limit"), 20)))
            now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            where, params = ["1=1"], []
            if not include_expired:
                where.append("(m.expires_at IS NULL OR m.expires_at = '' OR m.expires_at > ?)")
                params.append(now)
            if at_time:
                where.append("COALESCE(NULLIF(m.valid_from, ''), m.created) <= ?")
                params.append(at_time)
                where.append("(m.valid_to IS NULL OR m.valid_to = '' OR m.valid_to > ?)")
                params.append(at_time)
            if status != "all":
                where.append("COALESCE(m.status, 'active') = ?")
                params.append(status)
            if category:
                where.append("COALESCE(m.category, 'general') = ?")
                params.append(category)
            if entity_key:
                where.append("COALESCE(m.entity_key, '') = ?")
                params.append(entity_key)
            if workspace:
                where.append("COALESCE(m.workspace, 'default') = ?")
                params.append(workspace)
            rows = None
            if q:
                try:
                    fts_tokens = _build_fts_tokens(q)
                    if fts_tokens:
                        fts_expr = " AND ".join(fts_tokens)
                        rows = con.execute(
                            f"SELECT m.id, m.title, m.content, m.tags, m.category, m.entity_key, m.status, m.superseded_by, m.valid_from, m.valid_to, m.expires_at, m.workspace, m.created, m.updated, bm25(memory_notes_fts) AS _bm25 FROM memory_notes_fts f JOIN memory_notes m ON m.id = f.rowid WHERE memory_notes_fts MATCH ? AND {' AND '.join(where)} ORDER BY bm25(memory_notes_fts) ASC, m.updated DESC LIMIT ?",
                            (fts_expr, *params, max(lim * 2, lim)),
                        ).fetchall()
                except Exception as exc:
                    print(f"[mcp_server.list_memory_notes] FTS fallback: {exc}", file=sys.stderr)
                    rows = None
                if rows is None:
                    where.append("(m.title LIKE ? OR m.content LIKE ? OR m.tags LIKE ? OR m.entity_key LIKE ?)")
                    params.extend([f"%{q}%", f"%{q}%", f"%{q}%", f"%{q}%"])
            if rows is None:
                rows = con.execute(
                    f"SELECT m.id, m.title, m.content, m.tags, m.category, m.entity_key, m.status, m.superseded_by, m.valid_from, m.valid_to, m.expires_at, m.workspace, m.created, m.updated FROM memory_notes m WHERE {' AND '.join(where)} ORDER BY CASE WHEN m.superseded_by IS NOT NULL OR COALESCE(m.status,'active') != 'active' THEN 1 ELSE 0 END ASC, m.updated DESC LIMIT ?",
                    (*params, lim),
                ).fetchall()
            out_notes = []
            for r in rows:
                d = dict(r)
                raw_bm25 = d.pop("_bm25", None)
                is_sup = bool(d.get("superseded_by") is not None or str(d.get("status") or "active").lower() in ("superseded", "cancelled", "retired"))
                d["is_superseded"] = is_sup
                if raw_bm25 is not None:
                    # SQLite bm25() is negative (more negative = better match).
                    base = abs(float(raw_bm25)) / (1.0 + abs(float(raw_bm25)))
                    d["recall_score"] = round(base - (0.4 if is_sup else 0.0), 4)
                out_notes.append(d)
            if q and any("recall_score" in d for d in out_notes):
                out_notes.sort(key=lambda d: (d.get("recall_score", 0.0), str(d.get("updated") or "")), reverse=True)
            return out_notes[:lim]

        if name == "get_digest":
            cid = (args.get("chat_id") or "").strip()
            raw_url = (args.get("url") or "").strip()
            topic_id = int(args.get("topic_id") or 0)
            topic_name = (args.get("topic_name") or "").strip()
            if raw_url and not cid:
                canon_id, norm_url, _ = canonicalize_chat_ref(url=raw_url)
                r = con.execute("SELECT id FROM chats WHERE id=? OR url=? LIMIT 1", (canon_id, norm_url)).fetchone()
                if r:
                    cid = r["id"]
            if cid:
                c = con.execute("SELECT id, source, title, started, updated, n_msgs, url FROM chats WHERE id=?", (cid,)).fetchone()
                if not c:
                    return {"error": f"Chat not found: {cid}"}
                first_msgs = con.execute("SELECT idx, role, text FROM messages WHERE chat_id=? ORDER BY idx ASC LIMIT 2", (cid,)).fetchall()
                last_msgs = con.execute("SELECT idx, role, text FROM messages WHERE chat_id=? ORDER BY idx DESC LIMIT 3", (cid,)).fetchall()
                cvs = con.execute("SELECT id, title, type, length(content) AS chars, updated FROM canvases WHERE chat_id=? ORDER BY updated DESC", (cid,)).fetchall()
                return {
                    "kind": "chat_digest",
                    "chat": dict(c),
                    "opening": [{"idx": m["idx"], "role": m["role"], "text": _clean_text(decompress_text(m["text"]))[:400]} for m in first_msgs],
                    "latest": [{"idx": m["idx"], "role": m["role"], "text": _clean_text(decompress_text(m["text"]))[:400]} for m in reversed(last_msgs)],
                    "canvases": [dict(cv) for cv in cvs],
                }
            if topic_name and not topic_id:
                tr = con.execute("SELECT id, name FROM topics WHERE lower(name) LIKE lower(?) LIMIT 1", (f"%{topic_name}%",)).fetchone()
                if tr:
                    topic_id = tr["id"]
            if topic_id:
                tr = con.execute("SELECT id, name FROM topics WHERE id=?", (topic_id,)).fetchone()
                if not tr:
                    return {"error": f"Topic not found: {topic_id}"}
                chats = con.execute(
                    "SELECT id, title, updated, n_msgs FROM chats WHERE topic_id=? ORDER BY COALESCE(updated, started, '') DESC LIMIT 15",
                    (topic_id,),
                ).fetchall()
                cvs = con.execute(
                    "SELECT cv.id, cv.title, cv.chat_id, cv.updated FROM canvases cv JOIN chats c ON c.id=cv.chat_id WHERE c.topic_id=? ORDER BY cv.updated DESC LIMIT 15",
                    (topic_id,),
                ).fetchall()
                return {
                    "kind": "topic_digest",
                    "topic": dict(tr),
                    "recent_chats": [dict(x) for x in chats],
                    "canvases": [dict(x) for x in cvs],
                }
            return {"error": "Provide chat_id, url, topic_id, or topic_name"}

        if name == "graph_context":
            seed = str(args.get("seed") or "").strip()
            if not seed:
                return {"error": "seed is required"}
            return _kg_graph_context(
                con,
                seed_ref=seed,
                max_hops=int(args.get("max_hops", 2)),
                at_time=_norm_ts(args.get("at_time") or "") or None,
                limit=int(args.get("limit", 25)),
            )

        if name == "export_rules_pack":
            target_dir = str(args.get("target_dir") or "").strip()
            if not target_dir:
                return {"error": "target_dir is required"}
            return export_rules_pack(
                con,
                target_dir=target_dir,
                workspace=(args.get("workspace") or "").strip() or None,
                limit=int(args.get("limit", 30)),
            )

        if name == "import_canvases_folder":
            from .db import CANVASES_DIR
            from .importers import import_canvases_folder
            folder = (args.get("folder_path") or "").strip() or str(CANVASES_DIR)
            ws = (args.get("workspace") or "default").strip() or "default"
            return import_canvases_folder(con, folder, workspace=ws)

        if name == "get_notebook_overview":
            cid = (args.get("chat_id") or "").strip()
            raw_url = (args.get("url") or "").strip()
            if not cid and raw_url:
                canon_id, norm_url, _ = canonicalize_chat_ref(url=raw_url)
                row = con.execute("SELECT id FROM chats WHERE id=? OR url=? LIMIT 1", (canon_id, norm_url)).fetchone()
                cid = row["id"] if row else canon_id
            if not cid:
                return {"error": "Provide chat_id or url for a NotebookLM notebook"}
            nb = con.execute("SELECT id, title, source, started, updated, url FROM chats WHERE id=?", (cid,)).fetchone()
            if not nb:
                return {"error": f"Notebook not found: {cid}"}
            srcs = [
                dict(r)
                for r in con.execute(
                    """SELECT s.*, cv.title AS matched_canvas_title, c2.title AS matched_chat_title
                       FROM notebook_sources s
                       LEFT JOIN canvases cv ON cv.id = s.matched_canvas_id
                       LEFT JOIN chats c2 ON c2.id = s.matched_chat_id
                       WHERE s.notebook_id=? ORDER BY s.is_checked DESC, s.match_score DESC, s.title ASC""",
                    (cid,),
                ).fetchall()
            ]
            studio = []
            for r in con.execute("SELECT * FROM notebook_studio_items WHERE notebook_id=? ORDER BY updated DESC, title ASC", (cid,)).fetchall():
                d = dict(r)
                try:
                    d["correlated_sources"] = json.loads(d.pop("correlated_sources_json", "[]") or "[]")
                except Exception:
                    d["correlated_sources"] = []
                studio.append(d)
            return {"notebook": dict(nb), "sources": srcs, "studio_items": studio}

        if name == "suggest_notebook_sources":
            from .notebook_suggester import suggest_notebook_sources
            cid = (args.get("chat_id") or "").strip()
            url = (args.get("url") or "").strip()
            if not cid and url:
                cid, _, _ = canonicalize_chat_ref(url=url)
            if not cid:
                return {"error": "Provide chat_id or url for a NotebookLM notebook"}
            return suggest_notebook_sources(
                con,
                notebook_id=cid,
                limit=max(1, min(int(args.get("limit", 15)), 50)),
                include_canvases=bool(args.get("include_canvases", True)),
                include_chats=bool(args.get("include_chats", True)),
            )

        if name == "explain_retrieval":
            q_text = str(args.get("query") or "").strip()
            if not q_text:
                return {"error": "query is required"}
            from .fusion_search import FourArmFusionEngine
            query_vec = None
            if q_text.strip():
                try:
                    from .embed import embed_query
                    query_vec = embed_query(q_text)
                except Exception:
                    query_vec = None
            eng = FourArmFusionEngine(con)
            return eng.explain_query(
                query=q_text,
                token_budget=int(args.get("token_budget") or 2000),
                query_vec=query_vec,
                limit=int(args.get("limit") or 10),
                workspace=args.get("workspace"),
            )

        if name == "check_memory_conflicts":
            title = str(args.get("title") or "").strip()
            content = str(args.get("content") or "").strip()
            if not title or not content:
                return {"error": "title and content are required"}
            from .memory_guard import MemoryLifecycleGuard
            guard = MemoryLifecycleGuard(con)
            return {
                "conflicts": guard.scan_conflicts(
                    title=title,
                    content=content,
                    entity_key=str(args.get("entity_key") or ""),
                    workspace=str(args.get("workspace") or "default"),
                )
            }

        if name == "cascade_delete_memory":
            if args.get("note_id") is None:
                return {"error": "note_id is required"}
            from .memory_guard import MemoryLifecycleGuard
            guard = MemoryLifecycleGuard(con)
            return guard.cascade_delete(
                note_id=int(args["note_id"]),
                reason=str(args.get("reason") or ""),
                dry_run=bool(args.get("dry_run", True)),
            )

        if name == "build_baton_handoff":
            cid, err = _resolve_chat_id(
                con,
                chat_id=str(args.get("chat_id") or ""),
                url=str(args.get("url") or ""),
                chat_name=str(args.get("chat_name") or ""),
            )
            if err:
                return {"error": err}
            if not cid:
                return {"error": "chat_id, url, or chat_name is required"}
            from .baton_handoff import BatonHandoffBuilder
            builder = BatonHandoffBuilder(con)
            return builder.build_handoff(
                chat_id=cid,
                target=str(args.get("target") or "markdown"),
                token_budget=int(args.get("token_budget") or 1800),
                last_n_turns=int(args.get("last_n_turns") or 4),
            )

        if name == "past_self_critic":
            proposal = str(args.get("proposal_text") or "").strip()
            if not proposal:
                return {"error": "proposal_text is required"}
            from .baton_handoff import PastSelfCritic
            critic = PastSelfCritic(con)
            return critic.find_counter_evidence(
                proposal_text=proposal,
                top_k=int(args.get("top_k") or 5),
                workspace=args.get("workspace"),
            )

        if name == "get_morning_radar":
            from .morning_radar import MorningRadarCompiler
            compiler = MorningRadarCompiler(con)
            return compiler.compile_window(
                hours=int(args.get("hours") or 72),
                workspace=args.get("workspace"),
                limit=int(args.get("limit") or 10),
            )

        if name == "find_stalled_ideas":
            from .morning_radar import IdeaLifecycleAnalyzer
            analyzer = IdeaLifecycleAnalyzer(con)
            return analyzer.find_stalled_ideas(
                min_turns=int(args.get("min_turns") or 6),
                days_quiet=int(args.get("days_quiet") or 14),
                limit=int(args.get("limit") or 10),
                workspace=args.get("workspace"),
            )

        if name == "run_doctor":
            from .env_doctor import EnvironmentDoctor
            doc = EnvironmentDoctor(db.DB_PATH, db.ROOT)
            return doc.repair(dry_run=bool(args.get("dry_run", True))) if args.get("fix") else doc.diagnose()

        if name == "sync_project_rules":
            repo_path = str(args.get("repo_path") or "").strip()
            if not repo_path:
                return {"error": "repo_path is required"}
            from .env_doctor import ProjectRulesMirror
            mirror = ProjectRulesMirror(con)
            return mirror.sync_repo(
                repo_path=repo_path,
                project_tag=str(args.get("project_tag") or ""),
                dry_run=bool(args.get("dry_run", False)),
            )

        if name == "sync_oplog_and_inbox":
            from .oplog_sync import DeltaOplogManager, InboxIngestor
            oplog = DeltaOplogManager(con, db.ROOT / "data" / "oplog")
            inbox = InboxIngestor(con, db.ROOT / "inbox")
            return {
                "oplog": oplog.replay_remote_oplogs(),
                "inbox": inbox.scan_and_ingest(workspace=str(args.get("workspace") or "default")),
            }

        if name == "export_memory_capsule":
            q = str(args.get("query_or_topic") or "").strip()
            if not q:
                return {"error": "query_or_topic is required"}
            from .notebook_capsule import MemoryCapsuleExporter
            exporter = MemoryCapsuleExporter(con)
            raw_out = args.get("out_path") or str(db.ROOT / "data" / "capsules" / f"{re.sub(r'[^a-zA-Z0-9_-]+', '_', q)[:40]}.capsule.html")
            safe_out, path_err = _resolve_safe_export_path(str(raw_out), db.ROOT / "data" / "capsules")
            if path_err or safe_out is None:
                return {"error": path_err or "Invalid out_path"}
            return exporter.export_capsule(query_or_topic=q, out_path=str(safe_out), scrub=bool(args.get("scrub", True)))

        if name == "find_serendipity_bridges":
            from .notebook_capsule import SerendipityEngine
            se = SerendipityEngine(con)
            return {
                "collisions": se.find_creative_collisions(
                    n=int(args.get("n") or 3),
                    min_sim=float(args.get("min_sim") or 0.25),
                    max_sim=float(args.get("max_sim") or 0.65),
                )
            }

        if name == "list_files":
            import fnmatch
            from .config import get_allowed_folders
            roots = get_allowed_folders()
            req_path = str(args.get("path") or "").strip()
            glob_pat = str(args.get("glob") or "*").strip() or "*"
            query_pat = str(args.get("query") or "").strip().lower()
            lim = min(200, max(1, int(args.get("limit") or 50)))
            offset_n = max(0, int(args.get("offset") or 0))
            recursive = bool(args.get("recursive")) if "recursive" in args else (glob_pat != "*")
            skip_dirs = {".git", "node_modules", "__pycache__", ".venv", "venv"}
            scan_roots = roots
            if req_path:
                raw_p = Path(req_path).expanduser()
                if not raw_p.is_absolute():
                    matched = None
                    for base in [db.ROOT, *roots]:
                        p = (base / raw_p).resolve()
                        if any(p == r or p.is_relative_to(r) for r in roots) and p.exists():
                            matched = p
                            break
                    if matched is None:
                        return {"error": f"Relative folder not found in allowed_folders: {req_path}", "allowed_folders": [str(r) for r in roots]}
                    cand = matched
                else:
                    cand = raw_p.resolve()
                if not any(cand == r or cand.is_relative_to(r) for r in roots):
                    return {"error": "Path is outside configured allowed_folders", "allowed_folders": [str(r) for r in roots]}
                if not cand.exists() or not cand.is_dir():
                    return {"error": f"Folder not found: {cand}"}
                scan_roots = [cand]
            dirs_out = []
            files_out = []
            for root in scan_roots:
                if not recursive:
                    try:
                        entries = sorted(root.iterdir(), key=lambda p: p.name.lower())
                    except OSError:
                        entries = []
                    for entry in entries:
                        if entry.name.startswith(".") or entry.name in skip_dirs:
                            continue
                        if entry.is_dir():
                            dirs_out.append({"name": entry.name, "path": str(entry), "root": str(root)})
                        elif entry.is_file():
                            if glob_pat != "*" and not fnmatch.fnmatch(entry.name.lower(), glob_pat.lower()):
                                continue
                            if query_pat and query_pat not in str(entry).lower():
                                continue
                            try:
                                st = entry.stat()
                            except OSError:
                                continue
                            files_out.append({
                                "name": entry.name,
                                "path": str(entry),
                                "root": str(root),
                                "size": st.st_size,
                                "ext": entry.suffix.lower(),
                            })
                else:
                    for dirpath, dirnames, filenames in os.walk(root):
                        dirnames[:] = [d for d in sorted(dirnames) if d not in skip_dirs and not d.startswith(".")]
                        if Path(dirpath) == root:
                            for d in dirnames:
                                dirs_out.append({"name": d, "path": str(Path(dirpath) / d), "root": str(root)})
                        for fn in sorted(filenames):
                            if fn.startswith("."):
                                continue
                            if glob_pat != "*" and not fnmatch.fnmatch(fn.lower(), glob_pat.lower()):
                                continue
                            if query_pat and query_pat not in str(Path(dirpath) / fn).lower():
                                continue
                            fp = Path(dirpath) / fn
                            try:
                                st = fp.stat()
                            except OSError:
                                continue
                            files_out.append({
                                "name": fn,
                                "path": str(fp),
                                "root": str(root),
                                "size": st.st_size,
                                "ext": fp.suffix.lower(),
                            })
            total_files = len(files_out)
            paged_files = files_out[offset_n : offset_n + lim]
            if bool(args.get("compact", False)):
                paged_files = [{k: v for k, v in f.items() if k != "root"} for f in paged_files]
                resp_list = {
                    "dirs": [{"name": d["name"], "path": d["path"]} for d in dirs_out[:200]],
                    "dir_count": len(dirs_out),
                    "total_files": total_files,
                    "offset": offset_n,
                    "count": len(paged_files),
                    "has_more": (offset_n + lim) < total_files,
                    "files": paged_files,
                }
                if not req_path:
                    resp_list["allowed_folders"] = [str(r) for r in roots]
                return resp_list
            return {
                "allowed_folders": [str(r) for r in roots],
                "dirs": dirs_out[:200],
                "dir_count": len(dirs_out),
                "total_files": total_files,
                "offset": offset_n,
                "count": len(paged_files),
                "has_more": (offset_n + lim) < total_files,
                "files": paged_files,
            }

        if name == "grep_files":
            import fnmatch
            import time as _time
            from .config import get_allowed_folders
            roots = get_allowed_folders()
            pat = str(args.get("query") or args.get("pattern") or "").strip()
            if not pat:
                return {"error": "query (or pattern) is required for grep_files"}
            req_path = str(args.get("path") or "").strip()
            glob_pat = str(args.get("glob") or "*").strip() or "*"
            lim = min(200, max(1, int(args.get("limit") or 50)))
            max_per_file = max(0, int(args.get("max_per_file") or 0))
            timeout_s = min(30.0, max(1.0, float(args.get("timeout_s") or 12.0)))
            max_files = min(20000, max(100, int(args.get("max_files") or 4000)))
            deadline = _time.monotonic() + timeout_s
            truncated = False
            truncation_reason = ""
            files_only = bool(args.get("files_only", False))
            compact_grep = bool(args.get("compact", False))
            skip_long_lines = _safe_int(args.get("skip_long_lines"), 0)
            zoom_mode = str(args.get("zoom") or "line").strip().lower()
            if zoom_mode not in ("line", "word", "sentence", "block"):
                zoom_mode = "line"
            _ctx_raw = args.get("context")
            try:
                _ctx_val = int(_ctx_raw) if _ctx_raw not in (None, "") else 0
            except (TypeError, ValueError):
                _ctx_val = 0
            _ctx_defaults = {"line": 0, "sentence": 1, "word": 10, "block": 2}
            eff_context = _ctx_val if _ctx_val > 0 else _ctx_defaults[zoom_mode]
            use_zoom_slicer = (zoom_mode != "line") or (eff_context > 0)
            from .self_dev import slice_match_span
            skip_dirs = {
                ".git", "node_modules", "__pycache__", ".venv", "venv", "data",
                "canvases", "canvases - Copy", "dev_archive", "benchmarks", "drawing_board", "exports", "versions", "backups",
            }
            if req_path:
                req_parts_lower = {p.lower() for p in Path(req_path).parts}
                skip_dirs = {d for d in skip_dirs if d.lower() not in req_parts_lower or d.lower() == ".git"}
            skip_dirs_lower = {d.lower() for d in skip_dirs}
            targets = []
            if req_path:
                raw_p = Path(req_path).expanduser()
                if not raw_p.is_absolute():
                    matched = None
                    for base in [db.ROOT, *roots]:
                        p = (base / raw_p).resolve()
                        if any(p == r or p.is_relative_to(r) for r in roots) and p.exists():
                            matched = p
                            break
                    if matched is None:
                        return {"error": f"Path not found in allowed_folders: {req_path}", "allowed_folders": [str(r) for r in roots]}
                    cand = matched
                else:
                    cand = raw_p.resolve()
                if not any(cand == r or cand.is_relative_to(r) for r in roots):
                    return {"error": "Path is outside configured allowed_folders", "allowed_folders": [str(r) for r in roots]}
                targets = [cand]
            else:
                targets = roots
            try:
                rx = re.compile(pat, re.IGNORECASE)
            except re.error:
                rx = re.compile(re.escape(pat), re.IGNORECASE)
            matches = []
            matched_files: list[str] = []
            seen_files: set[str] = set()
            files_scanned = 0
            text_exts = {".py", ".html", ".js", ".css", ".json", ".md", ".txt", ".bat", ".sh", ".yml", ".yaml", ".toml", ".sql"}

            def _scan_one(fp: Path):
                nonlocal files_scanned, truncated, truncation_reason
                if truncated:
                    return
                if _time.monotonic() >= deadline:
                    truncated = True
                    truncation_reason = f"timeout ({timeout_s:.1f}s)"
                    return
                if files_scanned >= max_files:
                    truncated = True
                    truncation_reason = f"max_files ({max_files})"
                    return
                if files_only:
                    if len(matched_files) >= lim:
                        return
                elif len(matches) >= lim:
                    return
                if fp.suffix.lower() not in text_exts or _is_protected_path(fp):
                    return
                if glob_pat != "*" and not fnmatch.fnmatch(fp.name.lower(), glob_pat.lower()):
                    return
                try:
                    if fp.stat().st_size > 2 * 1024 * 1024:
                        return
                    files_scanned += 1
                    file_hits = 0
                    if files_only:
                        with fp.open("r", encoding="utf-8", errors="replace") as fh:
                            for line in fh:
                                if rx.search(line):
                                    fp_str = str(fp)
                                    if fp_str not in seen_files:
                                        seen_files.add(fp_str)
                                        matched_files.append(fp_str)
                                    return
                    elif not use_zoom_slicer:
                        with fp.open("r", encoding="utf-8", errors="replace") as fh:
                            for ln, line in enumerate(fh, 1):
                                if skip_long_lines > 0 and len(line) > skip_long_lines:
                                    continue
                                if rx.search(line):
                                    matches.append({
                                        "path": str(fp),
                                        "line_num": ln,
                                        "snippet": line.rstrip("\r\n")[:240],
                                    })
                                    file_hits += 1
                                    if len(matches) >= lim:
                                        return
                                    if max_per_file and file_hits >= max_per_file:
                                        return
                    else:
                        content = fp.read_text(encoding="utf-8", errors="replace")
                        pos = 0
                        for ln, line in enumerate(content.splitlines(keepends=True), 1):
                            if skip_long_lines > 0 and len(line) > skip_long_lines:
                                pos += len(line)
                                continue
                            m = rx.search(line)
                            if m:
                                sliced = slice_match_span(
                                    content,
                                    pos + m.start(),
                                    pos + m.end(),
                                    zoom=zoom_mode,
                                    size=eff_context,
                                )
                                matches.append({
                                    "path": str(fp),
                                    "line_num": ln,
                                    "snippet": sliced["snippet"][:1200],
                                    "zoom": sliced["zoom"],
                                    "span_size": sliced["span_size"],
                                })
                                file_hits += 1
                                if len(matches) >= lim:
                                    return
                                if max_per_file and file_hits >= max_per_file:
                                    return
                            pos += len(line)
                except OSError:
                    return

            for t in targets:
                if truncated or (files_only and len(matched_files) >= lim) or (not files_only and len(matches) >= lim):
                    break
                if t.is_file():
                    _scan_one(t)
                elif t.is_dir():
                    for dirpath, dirnames, filenames in os.walk(t):
                        if _time.monotonic() >= deadline:
                            truncated = True
                            truncation_reason = f"timeout ({timeout_s:.1f}s)"
                            break
                        dirnames[:] = [d for d in sorted(dirnames) if d.lower() not in skip_dirs_lower and not d.startswith(".")]
                        for fn in sorted(filenames):
                            if fn.startswith("."):
                                continue
                            _scan_one(Path(dirpath) / fn)
                            if truncated or (files_only and len(matched_files) >= lim) or (not files_only and len(matches) >= lim):
                                break
                        if truncated or (files_only and len(matched_files) >= lim) or (not files_only and len(matches) >= lim):
                            break
            extra_meta = {"truncated": True, "truncation_reason": truncation_reason} if truncated else {}
            if files_only:
                return {"query": pat, "files_scanned": files_scanned, "count": len(matched_files), "files": matched_files, **extra_meta}
            if compact_grep:
                grouped: dict[str, list[dict]] = {}
                for m_item in matches:
                    grouped.setdefault(m_item["path"], []).append({k: v for k, v in m_item.items() if k != "path"})
                return {"query": pat, "files_scanned": files_scanned, "count": len(matches), "grouped": grouped, **extra_meta}
            return {"query": pat, "files_scanned": files_scanned, "count": len(matches), "matches": matches, **extra_meta}

        if name == "read_file":
            import hashlib as _hashlib
            import zipfile
            from .config import get_allowed_folders
            roots = get_allowed_folders()
            batch_reqs = args.get("items") if isinstance(args.get("items"), list) and args.get("items") else (
                args.get("files") if isinstance(args.get("files"), list) and args.get("files") else None
            )

            def _read_one_file(spec: dict, budget_chars: int = 32000) -> dict:
                req_path = str(spec.get("path") or "").strip()
                if not req_path:
                    return {"error": "path is required", "allowed_folders": [str(r) for r in roots]}
                cand = Path(req_path).expanduser()
                if not cand.is_absolute():
                    matched = None
                    for base in [db.ROOT, *roots]:
                        p = (base / cand).resolve()
                        if any(p == r or p.is_relative_to(r) for r in roots) and p.exists():
                            matched = p
                            break
                    if matched is None:
                        return {"error": f"Relative path not found in allowed_folders: {req_path}", "allowed_folders": [str(r) for r in roots]}
                    cand = matched
                else:
                    cand = cand.resolve()
                    if not any(cand == r or cand.is_relative_to(r) for r in roots):
                        return {"error": "Path is outside configured allowed_folders", "allowed_folders": [str(r) for r in roots]}
                if not cand.exists() or not cand.is_file():
                    return {"error": f"File not found: {cand}"}
                if _is_protected_path(cand):
                    return {"error": f"Access denied to protected file: {cand.name}"}
                zip_entry = str(spec.get("zip_entry") or "").strip()
                outline_only = bool(spec.get("outline", False)) or str(spec.get("zoom") or "").strip().lower() == "outline"
                if outline_only and cand.suffix.lower() != ".zip":
                    raw_full = cand.read_text(encoding="utf-8", errors="replace")
                    file_sha256 = _hashlib.sha256(raw_full.encode("utf-8", errors="replace")).hexdigest()
                    total_lines = raw_full.count("\n") + (1 if raw_full and not raw_full.endswith("\n") else 0)
                    symbols: list[dict] = []
                    ext_l = cand.suffix.lower()
                    if ext_l == ".py":
                        try:
                            import ast as _ast
                            tree = _ast.parse(raw_full, filename=str(cand))
                            for node in tree.body:
                                if isinstance(node, (_ast.FunctionDef, _ast.AsyncFunctionDef, _ast.ClassDef)):
                                    kind = "class" if isinstance(node, _ast.ClassDef) else ("async def" if isinstance(node, _ast.AsyncFunctionDef) else "def")
                                    end_ln = getattr(node, "end_lineno", node.lineno) or node.lineno
                                    symbols.append({"line": node.lineno, "end_line": end_ln, "kind": kind, "name": node.name})
                                    if isinstance(node, _ast.ClassDef):
                                        for sub in node.body:
                                            if isinstance(sub, (_ast.FunctionDef, _ast.AsyncFunctionDef)):
                                                sub_end = getattr(sub, "end_lineno", sub.lineno) or sub.lineno
                                                symbols.append({"line": sub.lineno, "end_line": sub_end, "kind": "method", "name": f"{node.name}.{sub.name}"})
                        except SyntaxError:
                            pass
                    if not symbols:
                        sym_rx = re.compile(
                            r"^\s*(?:(?:export\s+)?(?:async\s+)?function\s+([A-Za-z0-9_$]+)|class\s+([A-Za-z0-9_$]+)|(?:const|let|var)\s+([A-Za-z0-9_$]+)\s*=\s*(?:async\s*)?\(|@app\.(?:get|post|put|delete|patch)\([\"']([^\"']+)[\"']|def\s+([A-Za-z0-9_]+)|#{1,3}\s+(.+))"
                        )
                        for ln_no, ln_txt in enumerate(raw_full.splitlines(), 1):
                            m = sym_rx.match(ln_txt)
                            if m:
                                label = next((g for g in m.groups() if g), "").strip()[:100]
                                if label:
                                    symbols.append({"line": ln_no, "name": label})
                    return {
                        "path": str(cand),
                        "outline": True,
                        "total_lines": total_lines,
                        "sha256": file_sha256,
                        "symbol_count": len(symbols),
                        "symbols": symbols[:300],
                    }
                start_line = int(spec.get("start_line") or 0)
                end_line = int(spec.get("end_line") or 0)
                if start_line > 0:
                    offset = start_line - 1
                    if end_line >= start_line:
                        lim = min(1000, max(1, end_line - start_line + 1))
                    else:
                        lim = min(1000, max(1, int(spec.get("limit") or 250)))
                else:
                    offset = max(0, int(spec.get("offset") or 0))
                    lim = min(1000, max(1, int(spec.get("limit") or 250)))
                max_stream_bytes = 512 * 1024

                def _stream_lines(text_stream):
                    collected = []
                    collected_bytes = 0
                    truncated = False
                    has_more = False
                    for idx, raw_line in enumerate(itertools.islice(text_stream, offset, offset + lim + 1)):
                        if idx == lim:
                            has_more = True
                            break
                        line = raw_line.rstrip("\r\n")
                        line_bytes = len(line.encode("utf-8", errors="replace"))
                        if collected_bytes + line_bytes > max_stream_bytes:
                            remaining = max(0, max_stream_bytes - collected_bytes)
                            if remaining > 0:
                                collected.append(line[:remaining])
                            truncated = True
                            has_more = True
                            break
                        collected.append(line)
                        collected_bytes += line_bytes + 1
                    return collected, has_more, truncated

                file_sha256 = None
                total_lines = None
                if cand.suffix.lower() == ".zip":
                    with zipfile.ZipFile(cand, "r") as zf:
                        if not zip_entry:
                            entries = [
                                {"name": info.filename, "size": info.file_size, "compressed_size": info.compress_size}
                                for info in zf.infolist()
                                if not info.is_dir() and not _is_protected_path(Path(info.filename))
                            ]
                            return {"path": str(cand), "type": "zip", "entry_count": len(entries), "entries": entries[:200]}
                        norm_entry = str(zip_entry).replace("\\", "/")
                        if (
                            norm_entry.startswith("/")
                            or ".." in norm_entry.split("/")
                            or _is_protected_path(Path(norm_entry))
                        ):
                            return {"error": f"Access denied to protected or unsafe zip entry: {zip_entry}"}
                        try:
                            zf.getinfo(zip_entry)
                        except KeyError:
                            return {"error": f"Entry not found in zip: {zip_entry}"}
                        with zf.open(zip_entry, "r") as zraw:
                            with io.TextIOWrapper(zraw, encoding="utf-8", errors="replace") as ztext:
                                sliced, has_more, byte_truncated = _stream_lines(ztext)
                else:
                    hasher = _hashlib.sha256()
                    sliced = []
                    collected_bytes = 0
                    byte_truncated = False
                    has_more = False
                    total_lines = 0
                    with cand.open("r", encoding="utf-8", errors="replace") as ftext:
                        for ln_idx, raw_line in enumerate(ftext):
                            total_lines += 1
                            hasher.update(raw_line.encode("utf-8", errors="replace"))
                            if ln_idx < offset:
                                continue
                            if ln_idx >= offset + lim:
                                has_more = True
                                continue
                            if byte_truncated:
                                has_more = True
                                continue
                            line = raw_line.rstrip("\r\n")
                            line_bytes = len(line.encode("utf-8", errors="replace"))
                            if collected_bytes + line_bytes > max_stream_bytes:
                                remaining = max(0, max_stream_bytes - collected_bytes)
                                if remaining > 0:
                                    sliced.append(line[:remaining])
                                byte_truncated = True
                                has_more = True
                                continue
                            sliced.append(line)
                            collected_bytes += line_bytes + 1
                    file_sha256 = hasher.hexdigest()

                from .ingest import redact_secrets
                raw_joined = "\n".join(sliced)
                body = redact_secrets(raw_joined)
                was_redacted = body != raw_joined
                if len(body) > budget_chars:
                    body = body[:budget_chars] + f"\n...[truncated at {budget_chars} chars]..."
                elif byte_truncated:
                    body = body + f"\n...[truncated at {max_stream_bytes // 1024}KB stream cap]..."
                return {
                    "path": str(cand),
                    "zip_entry": zip_entry or None,
                    "offset": offset,
                    "returned_lines": len(sliced),
                    "total_lines": total_lines,
                    "sha256": file_sha256,
                    "has_more": has_more,
                    "redacted": was_redacted,
                    "content": body,
                }

            if batch_reqs is not None:
                results_batch = []
                remaining_chars = 120000
                for spec in batch_reqs[:20]:
                    if not isinstance(spec, dict):
                        results_batch.append({"error": "Each item must be an object with path"})
                        continue
                    item_budget = max(2000, min(32000, remaining_chars))
                    res_item = _read_one_file(spec, budget_chars=item_budget)
                    results_batch.append(res_item)
                    remaining_chars = max(0, remaining_chars - len(str(res_item.get("content") or "")))
                    if remaining_chars <= 0:
                        break
                return {
                    "batch": True,
                    "count": len(results_batch),
                    "truncated_batch": len(batch_reqs) > len(results_batch),
                    "files": results_batch,
                }

            return _read_one_file(args, budget_chars=64000)

        if name == "continue_chat":
            chat_name = str(args.get("chat_name") or "").strip()
            if not chat_name:
                return {"error": "chat_name is required"}
            from .chat_continuation import ChatContinuationEngine
            eng = ChatContinuationEngine(con)
            res = eng.continue_chat(
                chat_name=chat_name,
                include_related_sessions=bool(args.get("include_related_sessions", True)),
                related_limit=int(args.get("related_limit") or 4),
                token_budget=int(args.get("token_budget") or 3500),
                workspace=args.get("workspace"),
                engine=str(args.get("engine") or "paragon"),
            )
            try:
                cid = (res.get("chat") or {}).get("id") or res.get("chat_id")
                if cid:
                    sf_row = con.execute("SELECT served_files_json FROM chats WHERE id=?", (cid,)).fetchone()
                    if sf_row and sf_row[0]:
                        sf_list = json.loads(sf_row[0])
                        if sf_list:
                            res["served_files"] = sf_list
            except Exception:
                pass
            return res

        if name == "manage_workspaces":
            from .workspace_router import WorkspaceRouter
            router = WorkspaceRouter(db.ROOT, db.DB_PATH)
            op = str(args.get("op") or "list")
            if op == "set_capture":
                return router.set_capture_toggle(str(args.get("workspace") or "default"), bool(args.get("enabled", True)))
            if op == "resolve":
                eff, overridden = router.resolve_workspace(args.get("workspace"))
                return {"effective_workspace": eff, "was_pinned_override": overridden, "pinned_workspace": router.pinned_workspace}
            return {"pinned_workspace": router.pinned_workspace, "workspaces": router.list_workspaces()}

        if name == "audit_index_provenance":
            from .index_guard import IndexProvenanceGuard
            guard = IndexProvenanceGuard(con)
            guard.ensure_schema()
            audit = guard.audit_dual_index()
            prov = guard.check_provenance(
                expected_model_id=str(args.get("expected_model_id") or "BAAI/bge-small-en-v1.5"),
                expected_dim=int(args.get("expected_dim") or 384),
            )
            repaired = guard.repair_orphans() if bool(args.get("repair_orphans", False)) else None
            return {"audit": audit, "provenance": prov, "repaired": repaired}

        if name == "fast_recall_draft":
            draft_text = str(args.get("text") or "").strip()
            if not draft_text:
                return {"error": "text is required"}
            svc = _get_mcp_fast_recall_service(con)
            return svc.render_whisper_snippet(
                draft_text=draft_text,
                exclude_url=str(args.get("exclude_url") or ""),
                top_k=int(args.get("top_k") or 3),
                workspace=args.get("workspace"),
                con=con,
            )

        if name == "pack_clipboard_context":
            q = str(args.get("query") or "").strip()
            if not q:
                return {"error": "query is required"}
            from .clipboard_packager import ClipboardPackager
            pkg = ClipboardPackager(con)
            return pkg.pack_query(
                query=q,
                token_budget=int(args.get("token_budget") or 1200),
                fmt=str(args.get("fmt") or "markdown"),
                workspace=args.get("workspace"),
            )

        if name == "check_tunnels_and_hooks":
            from .tunnel_and_hooks import TunnelManager, MemoryHookPipeline
            detected = TunnelManager.detect_providers()
            provider = str(args.get("provider") or detected.get("recommended") or "cloudflare_quick")
            launch = TunnelManager.build_launch_command(provider=provider, port=int(args.get("port") or 8767))
            hook_test = None
            if isinstance(args.get("test_record"), dict):
                hook_test = MemoryHookPipeline.create_default().run_pre_write(args["test_record"])
            return {"detected": detected, "launch": launch, "hook_test": hook_test}

        if name == "reconcile_canvas_threeway":
            from .sync_threeway import ThreeWayCanvasSync
            syncer = ThreeWayCanvasSync(con)
            syncer.ensure_schema()
            if args.get("folder_path"):
                return syncer.scan_local_folder(Path(str(args["folder_path"])))
            return syncer.reconcile_canvas(
                canvas_id=str(args.get("canvas_id") or "canvas-default"),
                local_text=str(args.get("local_text") or ""),
                remote_text=str(args.get("remote_text") or ""),
            )

        if name == "compare_ai_council":
            from .council_and_lineage import CouncilComparator
            comp = CouncilComparator(con)
            cids = args.get("chat_ids")
            if isinstance(cids, list) and len(cids) >= 2:
                return comp.compare([str(c) for c in cids])
            return {
                "parallel_sessions": comp.find_parallel_sessions(
                    window_hours=int(args.get("window_hours") or 48),
                    limit=int(args.get("limit") or 8),
                    workspace=args.get("workspace"),
                )
            }

        if name == "trace_concept_lineage":
            term = str(args.get("term") or "").strip()
            if not term:
                return {"error": "term is required"}
            from .council_and_lineage import ConceptLineageEngine
            eng = ConceptLineageEngine(con)
            return eng.build_timeline(
                term=term,
                window_size=int(args.get("window_size") or 3),
                workspace=args.get("workspace"),
            )

        if name == "extract_prompt_dna":
            from .prompt_dna_telemetry import PromptDNAExtractor
            ext = PromptDNAExtractor(con)
            return {
                "templates": ext.find_recurring_prompts(
                    min_occurrences=int(args.get("min_occurrences") or 2),
                    min_sim=float(args.get("min_sim") or 0.65),
                    limit=int(args.get("limit") or 10),
                    workspace=args.get("workspace"),
                )
            }

        if name == "compute_thought_seismograph":
            from .prompt_dna_telemetry import CognitiveTelemetryEngine
            tel = CognitiveTelemetryEngine(con)
            return tel.compute_seismograph(
                days=int(args.get("days") or 90),
                workspace=args.get("workspace"),
            )

        if name == "get_task_board":
            _ensure_notes_table(con)
            from .task_board import get_trello_board
            return get_trello_board(
                con,
                project_name=str(args.get("project_name") or ""),
                sub_project=str(args.get("sub_project") or ""),
                ready_only=bool(args.get("ready_only", False)),
                include_done=bool(args.get("include_done", False)),
                limit=int(args.get("limit") or 100),
            )

        if name == "drive_bridge":
            from .drive_bridge import dispatch_drive_bridge
            return dispatch_drive_bridge(
                mode=str(args.get("mode") or "list_remotes"),
                args=args,
                con=con,
                root_dir=db.ROOT,
            )

        if name == "export_canvas":
            from .doc_export import export_document
            return export_document(
                con=con,
                canvas_id=str(args.get("canvas_id") or ""),
                content=str(args.get("content") or ""),
                title=str(args.get("title") or ""),
                artifact_type=str(args.get("artifact_type") or ""),
                fmt=str(args.get("format") or "pdf"),
                out_path=str(args.get("out_path") or ""),
                engine=str(args.get("engine") or "auto"),
            )

        if name == "upload_zip_artifact":
            from .arm_organize import upload_zip_artifact
            return upload_zip_artifact(
                con,
                db.ROOT,
                filename=str(args.get("filename") or ""),
                zip_b64=str(args.get("zip_b64") or ""),
                source_path=str(args.get("source_path") or ""),
                project_name=str(args.get("project_name") or args.get("project") or ""),
                title=str(args.get("title") or ""),
                summary=str(args.get("summary") or ""),
                tags=args.get("tags"),
                workspace=str(args.get("workspace") or "default"),
            )

        if name == "organize_items":
            from .arm_organize import get_taxonomy, hydrate_gdrive_stubs, list_by_project, queue_unsummarized, save_annotation
            m_org = str(args.get("mode") or "queue_unsummarized").strip().lower()
            if m_org == "hydrate_gdrive":
                return hydrate_gdrive_stubs(
                    con,
                    db.ROOT,
                    limit=int(args.get("limit") or 25),
                    canvas_id=str(args.get("canvas_id") or ""),
                )
            if m_org == "get_taxonomy":
                return get_taxonomy(db.ROOT, preset=str(args.get("preset") or "general"))
            if m_org == "save_annotation":
                return save_annotation(
                    con,
                    db.ROOT,
                    target_type=str(args.get("target_type") or "canvas"),
                    target_id=str(args.get("target_id") or ""),
                    summary=args.get("summary"),
                    topics=args.get("topics"),
                    tags=args.get("tags"),
                    project_name=args.get("project_name"),
                    items=args.get("items"),
                )
            if m_org == "assign_project":
                return save_annotation(
                    con,
                    db.ROOT,
                    target_type=str(args.get("target_type") or "canvas"),
                    target_id=str(args.get("target_id") or ""),
                    project_name=str(args.get("project_name") or ""),
                    items=args.get("items"),
                )
            if m_org == "list_by_project":
                return list_by_project(
                    con,
                    kind=str(args.get("kind") or "canvases"),
                    project=str(args.get("project_name") or args.get("project") or ""),
                    tag=str(args.get("tag") or ""),
                    sort_by=str(args.get("sort_by") or "updated"),
                    limit=int(args.get("limit") or 50),
                )
            return queue_unsummarized(
                con,
                kind=str(args.get("kind") or "canvases"),
                limit=int(args.get("limit") or 20),
                project=str(args.get("project_name") or args.get("project") or ""),
                workspace=str(args.get("workspace") or ""),
            )

        return {"error": f"Unknown tool: {name}"}
    finally:
        con.close()


def _inject_default_agent_id(tname: str, targs: dict, default_agent_id: str) -> dict:
    """Attach default_agent_id only for attribution modes (never read/filter modes)."""
    d = str(default_agent_id or "").strip()
    if not d or str(targs.get("agent_id") or "").strip():
        return targs
    mode = str(targs.get("mode") or "").strip().lower()
    if (
        (tname == "canvases" and mode in ("patch_file", "apply_staged", "drop_staged", "save", "patch_node"))
        or (tname == "local_dev" and mode in ("patch_file", "apply_staged", "drop_staged"))
        or tname in ("patch_file", "patch_local_file", "save_canvas", "patch_canvas_node")
    ):
        out = dict(targs)
        out["agent_id"] = d
        return out
    return targs


def handle_jsonrpc(req: dict, compact: bool = False, full: bool | None = None, default_agent_id: str = ""):
    """Handle one MCP JSON-RPC 2.0 request dict; returns response dict or None for notifications."""
    if not isinstance(req, dict):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
    req_id = req.get("id")
    raw_method = req.get("method")
    if not isinstance(raw_method, str) or not raw_method.strip():
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32600, "message": "Invalid Request: method must be a non-empty string"}}
    method = raw_method
    raw_params = req.get("params")
    if raw_params is not None and not isinstance(raw_params, dict):
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": "Invalid params: expected object"}}
    params = raw_params if isinstance(raw_params, dict) else {}

    if method == "notifications/initialized" or method.startswith("notifications/"):
        return None
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": params.get("protocolVersion") or "2025-11-25",
                "capabilities": {"tools": {"listChanged": False}, "resources": {"listChanged": False}},
                "serverInfo": {
                    "name": "chat-context-compact" if compact else "chat-context",
                    "version": _read_app_version(),
                    "icons": [
                        {"src": "/icon.png", "mimeType": "image/png", "sizes": ["any"]},
                        {"src": "/icon.svg", "mimeType": "image/svg+xml", "sizes": ["any"]},
                    ],
                },
            },
        }
    if method == "tools/list":
        if compact:
            tools_payload = get_compact_tools()
        elif full is True:
            tools_payload = TOOLS
        elif full is False:
            tools_payload = CORE_TOOLS
        else:
            use_full = os.environ.get("CHAT_CONTEXT_MCP_FULL", "").strip().lower() in ("1", "true", "yes")
            tools_payload = TOOLS if use_full else CORE_TOOLS
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": tools_payload}}
    if method == "resources/list":
        from . import skills_library
        listing = skills_library.list_skills(include_local_agents=True)
        resources = [
            {
                "uri": s["uri"],
                "name": s["name"],
                "description": s["description"],
                "mimeType": "text/markdown",
            }
            for s in listing.get("skills", [])
        ]
        return {"jsonrpc": "2.0", "id": req_id, "result": {"resources": resources}}
    if method == "resources/read":
        from . import skills_library
        uri = str(params.get("uri") or "")
        slug = uri[len("skill://"):] if uri.startswith("skill://") else uri
        res = skills_library.get_skill(slug, include_resources=False, include_local_agents=False)
        if not res.get("ok"):
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32002, "message": res.get("error", "Skill not found")}}
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "contents": [{"uri": res["uri"], "mimeType": "text/markdown", "text": res["content"]}]
            },
        }
    if method == "tools/call":
        tname = str(params.get("name") or "").strip()
        if not tname:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"isError": True, "content": [{"type": "text", "text": json.dumps({"error": "Tool name is required"})}]},
            }
        raw_targs = params.get("arguments")
        if raw_targs is None:
            targs = {}
        elif isinstance(raw_targs, dict):
            targs = raw_targs
        else:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"isError": True, "content": [{"type": "text", "text": "Tool arguments must be a JSON object"}]},
            }
        try:
            call_args = _inject_default_agent_id(tname, targs, default_agent_id)
            out = _call_tool(tname, call_args)
            res_payload = _format_tool_result(out)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": res_payload,
            }
        except Exception as e:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"isError": True, "content": [{"type": "text", "text": str(e)}]},
            }
    if req_id is None:
        return None
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}


def get_readonly_tools(key_rec: dict) -> list[dict]:
    """Return ONLY the read-only MCP tool schemas permitted by a share key."""
    from .share_keys import allowed_mcp_tools_for_key
    allowed = set(allowed_mcp_tools_for_key(key_rec or {}))
    return [t for t in TOOLS if t.get("name") in allowed]


def _readonly_canvas_scope_sql(key_rec: dict):
    """Build SQL WHERE clauses and params enforcing workspace, canvas_ids, and topic_ids."""
    clauses = ["COALESCE(cv.workspace, 'default') = ?"]
    params: list = [str((key_rec or {}).get("workspace") or "default")]
    canvas_ids = [str(c).strip() for c in ((key_rec or {}).get("canvas_ids") or []) if str(c).strip()]
    if canvas_ids:
        ph = ",".join("?" for _ in canvas_ids)
        clauses.append(f"cv.id IN ({ph})")
        params.extend(canvas_ids)
    topic_ids = [int(t) for t in ((key_rec or {}).get("topic_ids") or []) if str(t).strip().isdigit()]
    if topic_ids:
        ph = ",".join("?" for _ in topic_ids)
        clauses.append(f"c.topic_id IN ({ph})")
        params.extend(topic_ids)
    return clauses, params


def _readonly_list_canvases(con, key_rec: dict, query: str = "", limit: int = 50) -> dict:
    from .db import decompress_text
    limit = max(1, min(int(limit or 50), 200))
    clauses, params = _readonly_canvas_scope_sql(key_rec)
    q = str(query or "").strip()
    if q:
        like = f"%{q}%"
        clauses.append("(cv.title LIKE ? OR cv.content LIKE ? OR c.title LIKE ?)")
        params.extend([like, like, like])
    sql = (
        "SELECT cv.id, cv.chat_id, cv.title, cv.type, cv.updated, cv.content, "
        "c.title AS chat_title, c.source AS chat_source, c.topic_id "
        "FROM canvases cv LEFT JOIN chats c ON cv.chat_id = c.id "
        f"WHERE {' AND '.join(clauses)} "
        "ORDER BY cv.updated DESC LIMIT ?"
    )
    rows = con.execute(sql, tuple(params) + (limit,)).fetchall()
    items = []
    for r in rows:
        txt = decompress_text(r["content"] or "")
        items.append({
            "id": r["id"],
            "title": r["title"],
            "type": r["type"] or "markdown",
            "updated": r["updated"],
            "chat_title": r["chat_title"],
            "chat_source": r["chat_source"],
            "chars": len(txt),
            "preview": txt[:260],
        })
    return {"readonly": True, "count": len(items), "canvases": items}


def _readonly_get_canvas(con, key_rec: dict, canvas_id: str = "", title: str = "") -> dict:
    from .db import decompress_text
    clauses, params = _readonly_canvas_scope_sql(key_rec)
    cid = str(canvas_id or "").strip()
    ttl = str(title or "").strip()
    if not cid and not ttl:
        return {"error": "Provide canvas_id or title"}
    if cid:
        clauses.append("cv.id = ?")
        params.append(cid)
    else:
        clauses.append("(LOWER(cv.title) = LOWER(?) OR cv.title LIKE ?)")
        params.extend([ttl, f"%{ttl}%"])
    sql = (
        "SELECT cv.id, cv.chat_id, cv.title, cv.content, cv.type, cv.updated, "
        "c.title AS chat_title, c.source AS chat_source, c.topic_id "
        "FROM canvases cv LEFT JOIN chats c ON cv.chat_id = c.id "
        f"WHERE {' AND '.join(clauses)} "
        "ORDER BY cv.updated DESC LIMIT 1"
    )
    row = con.execute(sql, tuple(params)).fetchone()
    if not row:
        return {"error": "Canvas not found or not permitted by this read-only share key"}
    return {
        "readonly": True,
        "id": row["id"],
        "title": row["title"],
        "type": row["type"] or "markdown",
        "updated": row["updated"],
        "chat_title": row["chat_title"],
        "chat_source": row["chat_source"],
        "content": decompress_text(row["content"] or ""),
    }


def handle_readonly_jsonrpc(req: dict, key_rec: dict, con_override=None):
    """Strictly read-only MCP JSON-RPC 2.0 handler enforced for public share keys.
    Never exposes or executes write, edit, upload, delete, or local filesystem tools.
    """
    from .share_keys import allowed_mcp_tools_for_key, normalize_scopes

    if not isinstance(req, dict):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
    req_id = req.get("id")
    raw_method = req.get("method")
    if not isinstance(raw_method, str) or not raw_method.strip():
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32600, "message": "Invalid Request: method must be a non-empty string"}}
    method = raw_method
    raw_params = req.get("params")
    if raw_params is not None and not isinstance(raw_params, dict):
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": "Invalid params: expected object"}}
    params = raw_params if isinstance(raw_params, dict) else {}

    scopes = set(normalize_scopes((key_rec or {}).get("scopes")))
    allowed_tools = set(allowed_mcp_tools_for_key(key_rec or {}))

    if method == "notifications/initialized" or method.startswith("notifications/"):
        return None
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": params.get("protocolVersion") or "2025-11-25",
                "capabilities": {"tools": {"listChanged": False}, "resources": {"listChanged": False}},
                "serverInfo": {
                    "name": "chat-context-readonly",
                    "version": _read_app_version(),
                    "icons": [
                        {"src": "/icon.png", "mimeType": "image/png", "sizes": ["any"]},
                        {"src": "/icon.svg", "mimeType": "image/svg+xml", "sizes": ["any"]},
                    ],
                },
            },
        }
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": get_readonly_tools(key_rec)}}
    if method == "resources/list":
        if "skills" not in scopes:
            return {"jsonrpc": "2.0", "id": req_id, "result": {"resources": []}}
        from . import skills_library
        listing = skills_library.list_skills(include_local_agents=False)
        ro_skills = {str(s).strip().lower() for s in ((key_rec or {}).get("skill_names") or []) if str(s).strip()}
        resources = [
            {
                "uri": s["uri"],
                "name": s["name"],
                "description": s["description"],
                "mimeType": "text/markdown",
            }
            for s in listing.get("skills", [])
            if not ro_skills or str(s.get("name") or "").strip().lower() in ro_skills
        ]
        return {"jsonrpc": "2.0", "id": req_id, "result": {"resources": resources}}
    if method == "resources/read":
        if "skills" not in scopes:
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32003, "message": "Read-only share key does not include 'skills' scope"}}
        from . import skills_library
        uri = str(params.get("uri") or "")
        slug = uri[len("skill://"):] if uri.startswith("skill://") else uri
        ro_skills = {str(s).strip().lower() for s in ((key_rec or {}).get("skill_names") or []) if str(s).strip()}
        if ro_skills and slug.strip().lower() not in ro_skills:
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32003, "message": "Skill outside share key scope"}}
        res = skills_library.get_skill(slug, include_resources=False, include_local_agents=False)
        if not res.get("ok"):
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32002, "message": res.get("error", "Skill not found")}}
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"contents": [{"uri": res["uri"], "mimeType": "text/markdown", "text": res["content"]}]},
        }
    if method == "tools/call":
        tname = str(params.get("name") or "").strip()
        if tname not in allowed_tools:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {
                    "code": -32003,
                    "message": f"Read-only share key does not permit tool '{tname}'. Allowed tools: {sorted(allowed_tools)}",
                },
            }
        raw_targs = params.get("arguments")
        if raw_targs is not None and not isinstance(raw_targs, dict):
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": "Invalid params: arguments must be an object"}}
        targs = dict(raw_targs) if isinstance(raw_targs, dict) else {}
        # Force workspace pin so callers cannot escape to other workspaces
        targs["workspace"] = str((key_rec or {}).get("workspace") or "default")

        try:
            if tname in ("list_canvases", "get_canvas"):
                con = con_override if con_override is not None else connect(workspace=targs["workspace"])
                try:
                    if tname == "list_canvases":
                        out = _readonly_list_canvases(
                            con,
                            key_rec,
                            query=targs.get("query") or targs.get("q") or "",
                            limit=int(targs.get("limit") or 50),
                        )
                    else:
                        out = _readonly_get_canvas(
                            con,
                            key_rec,
                            canvas_id=targs.get("canvas_id") or targs.get("id") or "",
                            title=targs.get("title") or "",
                        )
                finally:
                    if con_override is None:
                        con.close()
            else:
                # Strip any file-write output paths on read-only share keys
                for _out_k in ("out_path", "output_path", "save_path"):
                    targs.pop(_out_k, None)
                if tname == "get_skill":
                    targs["include_local_agents"] = False
                ro_topics = [int(t) for t in ((key_rec or {}).get("topic_ids") or []) if str(t).isdigit()]
                ro_chats = {str(c).strip() for c in ((key_rec or {}).get("chat_ids") or []) if str(c).strip()}
                ro_memory = {int(m) for m in ((key_rec or {}).get("memory_ids") or []) if str(m).isdigit()}
                ro_skills = {str(s).strip().lower() for s in ((key_rec or {}).get("skill_names") or []) if str(s).strip()}
                ro_ws = str((key_rec or {}).get("workspace") or "").strip()
                if tname == "get_skill" and ro_skills:
                    req_skill = str(targs.get("name") or "").strip().lower()
                    if req_skill not in ro_skills:
                        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32003, "message": "Skill outside share key scope"}}
                if tname in ("get_chat", "get_digest"):
                    if tname == "get_chat":
                        mode_val = str(targs.get("mode") or "single").strip().lower()
                        if mode_val not in {"", "single", "recent_turns", "turns"}:
                            return {
                                "jsonrpc": "2.0",
                                "id": req_id,
                                "error": {
                                    "code": -32003,
                                    "message": f"Read-only share key does not permit get_chat mode '{mode_val}'",
                                },
                            }
                    if ro_ws or ro_topics or ro_chats:
                        chk_con = con_override if con_override is not None else connect(workspace=targs["workspace"])
                        try:
                            target_cid, _ = _resolve_chat_id(
                                chk_con,
                                chat_id=str(targs.get("chat_id") or targs.get("id") or ""),
                                url=str(targs.get("url") or ""),
                                chat_name=str(targs.get("chat_name") or targs.get("title") or ""),
                            )
                            if ro_chats and (not target_cid or target_cid not in ro_chats):
                                return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32003, "message": "Chat outside share key chat_ids scope"}}
                            if not target_cid and (ro_ws or ro_topics):
                                return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32003, "message": "Explicit chat_id, url, or chat_name required under scoped share key"}}
                            if target_cid:
                                crow = chk_con.execute(
                                    "SELECT COALESCE(workspace, 'default'), topic_id FROM chats WHERE id = ?",
                                    (target_cid,),
                                ).fetchone()
                                if crow:
                                    if ro_ws and str(crow[0]) != ro_ws:
                                        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32003, "message": "Chat outside share key workspace"}}
                                    if ro_topics and (crow[1] is None or int(crow[1]) not in ro_topics):
                                        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32003, "message": "Chat outside share key topic scope"}}
                        finally:
                            if con_override is None:
                                chk_con.close()
                if tname in ("search_chats", "list_recent") and len(ro_topics) == 1:
                    targs["topic_id"] = ro_topics[0]
                out = _call_tool(tname, targs)
                if tname in ("search_chats", "list_recent") and (ro_topics or ro_chats or ro_ws):
                    allowed_tset = set(ro_topics)
                    topic_lookup_map: dict[str, int | None] = {}
                    if allowed_tset:
                        _cand_items = out if isinstance(out, list) else (
                            [it for lk in ("results", "chats", "items") if isinstance(out, dict) and isinstance(out.get(lk), list) for it in out[lk]]
                        )
                        _missing_cids = [
                            str(it.get("chat_id") or it.get("id") or "").strip()
                            for it in _cand_items
                            if isinstance(it, dict) and it.get("topic_id") is None and str(it.get("chat_id") or it.get("id") or "").strip()
                        ]
                        if _missing_cids:
                            _lcon = con_override if con_override is not None else connect(workspace=targs["workspace"])
                            try:
                                _ph = ",".join("?" for _ in _missing_cids)
                                for _r in _lcon.execute(f"SELECT id, topic_id FROM chats WHERE id IN ({_ph})", _missing_cids).fetchall():
                                    topic_lookup_map[str(_r[0])] = int(_r[1]) if _r[1] is not None else None
                            finally:
                                if con_override is None:
                                    _lcon.close()
                    def _keep_chat_item(item: Any) -> bool:
                        if not isinstance(item, dict):
                            return False
                        item_cid = str(item.get("chat_id") or item.get("id") or "").strip()
                        if ro_chats and item_cid not in ro_chats:
                            return False
                        if allowed_tset:
                            tid = item.get("topic_id") if item.get("topic_id") is not None else topic_lookup_map.get(item_cid)
                            if tid is None or int(tid) not in allowed_tset:
                                return False
                        if ro_ws and item.get("workspace") is not None and str(item.get("workspace") or "default") != ro_ws:
                            return False
                        return True
                    if isinstance(out, list):
                        out = [it for it in out if _keep_chat_item(it)]
                    elif isinstance(out, dict):
                        for lk in ("results", "chats", "items"):
                            if isinstance(out.get(lk), list):
                                out[lk] = [it for it in out[lk] if _keep_chat_item(it)]
                if tname == "list_memory_notes" and ro_memory:
                    if isinstance(out, list):
                        out = [
                            item for item in out
                            if isinstance(item, dict) and str(item.get("id") or "").isdigit() and int(item["id"]) in ro_memory
                        ]
                    elif isinstance(out, dict):
                        for lk in ("notes", "items", "results"):
                            if isinstance(out.get(lk), list):
                                out[lk] = [
                                    item for item in out[lk]
                                    if isinstance(item, dict) and str(item.get("id") or "").isdigit() and int(item["id"]) in ro_memory
                                ]
                                if "count" in out:
                                    out["count"] = len(out[lk])
                if tname == "list_skills" and ro_skills and isinstance(out, dict) and isinstance(out.get("skills"), list):
                    out["skills"] = [
                        s for s in out["skills"]
                        if isinstance(s, dict) and str(s.get("name") or "").strip().lower() in ro_skills
                    ]
                    if "count" in out:
                        out["count"] = len(out["skills"])
            res_payload = _format_tool_result(out)
            return {"jsonrpc": "2.0", "id": req_id, "result": res_payload}
        except Exception as e:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"isError": True, "content": [{"type": "text", "text": str(e)}]},
            }
    if req_id is None:
        return None
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}


def _read_app_version() -> str:
    """Read version from repo-root VERSION file."""
    try:
        v = (Path(__file__).resolve().parent.parent / "VERSION").read_text(encoding="utf-8").strip()
        if v:
            return v
    except OSError:
        pass
    return "0.0.0"


# ── Per-URL MCP Permission Tiers (/mcp/chats, /mcp/canvases, /mcp/files, /mcp/git) ──

MCP_TIERS = ("chats", "canvases", "files", "git")

_TIER_CHAT_TOOLS = frozenset({
    "help",
    "list_recent",
    "list_open_tabs",
    "focus_tab",
    "get_chat",
    "get_chat_by_url",
    "get_chats_bulk",
    "get_recent_turns",
    "get_context_pack",
    "search_chats",
    "get_related",
    "continue_chat",
    "get_digest",
    "build_baton_handoff",
    "sync_chat",
    "export_prompts_doc",
    "list_topics",
    "concept_evolution",
    "unfinished_ideas",
    "get_morning_radar",
    "find_stalled_ideas",
    "compare_ai_council",
    "past_self_critic",
    "cross_ai_insights",
    "idea_and_lineage",
})

_TIER_CANVAS_MODES = frozenset({
    "list",
    "get",
    "save",
    "export",
    "outline",
    "get_node",
    "patch_node",
    "upload_zip",
    "queue_unsummarized",
    "save_annotation",
    "assign_project",
    "list_by_project",
    "get_taxonomy",
    "hydrate_gdrive",
})

_TIER_CANVAS_DIRECT_TOOLS = frozenset({
    "list_canvases",
    "get_canvas",
    "get_canvas_outline",
    "get_canvas_node",
    "patch_canvas_node",
    "save_canvas",
    "export_canvas",
    "upload_zip_artifact",
    "organize_items",
    "orphaned_canvases",
})

_TIER_FILE_MODES = _TIER_CANVAS_MODES | frozenset({
    "list_files",
    "read_file",
    "grep_files",
    "patch_file",
    "read_ledger",
    "list_staged",
    "apply_staged",
    "drop_staged",
})

_TIER_FILE_DIRECT_TOOLS = _TIER_CANVAS_DIRECT_TOOLS | frozenset({
    "list_files",
    "read_file",
    "grep_files",
    "patch_local_file",
    "read_edit_ledger",
    "list_staged_edits",
    "apply_staged_edit",
    "drop_staged_edit",
    "drive_bridge",
})

_TIER_GIT_MODES = _TIER_FILE_MODES

_TIER_GIT_DIRECT_TOOLS = frozenset({
    "git",
    "git_info",
    "git_repo_info",
    "git_status",
    "git_diff",
    "git_log",
    "git_branches",
    "git_create_branch",
    "git_switch_branch",
    "git_commit",
    "git_merge",
    "git_push",
})


def _clone_tool_with_modes(tool_def: dict, allowed_modes: frozenset[str], description_suffix: str = "") -> dict:
    import copy
    t = copy.deepcopy(tool_def)
    props = t.get("inputSchema", {}).get("properties", {})
    if "mode" in props and isinstance(props["mode"].get("enum"), list):
        filtered = [m for m in props["mode"]["enum"] if m in allowed_modes]
        props["mode"]["enum"] = filtered
        if props["mode"].get("default") not in filtered and filtered:
            props["mode"]["default"] = filtered[0]
    if description_suffix:
        t["description"] = (t.get("description") or "").rstrip() + f" {description_suffix}"
    return t


def get_scoped_tools(tier: str) -> list[dict]:
    """Return ONLY the MCP tool schemas (with filtered mode enums) allowed for `tier`."""
    t = (tier or "").strip().lower()
    if t not in MCP_TIERS:
        return []
    out: list[dict] = []
    for tool in CORE_TOOLS:
        name = tool.get("name", "")
        if name in _TIER_CHAT_TOOLS:
            out.append(tool)
        elif name == "canvases":
            if t == "canvases":
                out.append(_clone_tool_with_modes(tool, _TIER_CANVAS_MODES, "[Tier: canvases — no local file or Git access]"))
            elif t == "files":
                out.append(_clone_tool_with_modes(tool, _TIER_FILE_MODES, "[Tier: files — local files enabled, no Git/restart]"))
            elif t == "git":
                out.append(_clone_tool_with_modes(tool, _TIER_GIT_MODES, "[Tier: git — local files & Git enabled, no restart]"))
        elif name == "drive_bridge" and t in ("files", "git"):
            out.append(tool)
        elif name == "local_dev" and t in ("files", "git"):
            out.append(_clone_tool_with_modes(tool, _TIER_FILE_MODES if t == "files" else _TIER_GIT_MODES, f"[Tier: {t} — local file/staging tools enabled, no restart/tests/logs/capture]"))
        elif name == "git" and t == "git":
            out.append(tool)
    return out


def _check_tier_permission(tier: str, tname: str, targs: dict) -> tuple[bool, str]:
    """Verify whether (tool_name, args) is allowed on the given MCP tier."""
    t = (tier or "").strip().lower()
    if t not in MCP_TIERS:
        return False, f"Unknown MCP tier: {tier!r}"

    # Chat tools are allowed on all 4 tiers
    if tname in _TIER_CHAT_TOOLS:
        return True, ""

    # Explicitly block server restart, test runner, console logs, frame capture & shortcut setup on all scoped tiers
    if tname in ("request_server_restart", "run_local_tests", "read_console_logs", "capture_frames", "capture_dom", "setup_app_shortcuts"):
        return False, f"Tool '{tname}' is not permitted on /mcp/{t} (requires full /mcp admin endpoint)"

    # Unified canvases / local_dev tools: strictly enforce mode allowlist
    if tname == "local_dev":
        if t not in ("files", "git"):
            return False, f"Tool 'local_dev' is not permitted on /mcp/{t} (requires /mcp/files or /mcp/git)"
        mode = str((targs or {}).get("mode") or "list_files").strip().lower()
        allowed_modes = _TIER_FILE_MODES if t == "files" else _TIER_GIT_MODES
        if mode not in allowed_modes:
            return False, f"local_dev mode '{mode}' is not permitted on /mcp/{t}. Allowed modes: {sorted(allowed_modes)}"
        return True, ""

    if tname == "canvases":
        if t == "chats":
            return False, "Tool 'canvases' is not permitted on /mcp/chats (chats only)"
        mode = str((targs or {}).get("mode") or ("get" if (targs or {}).get("canvas_id") else "list")).strip().lower()
        if t == "canvases":
            allowed_modes = _TIER_CANVAS_MODES
        elif t == "files":
            allowed_modes = _TIER_FILE_MODES
        else:  # git
            allowed_modes = _TIER_GIT_MODES
        if mode not in allowed_modes:
            return False, f"canvases mode '{mode}' is not permitted on /mcp/{t}. Allowed modes: {sorted(allowed_modes)}"
        return True, ""

    # Direct canvas aliases
    if tname in _TIER_CANVAS_DIRECT_TOOLS:
        if t == "chats":
            return False, f"Tool '{tname}' is not permitted on /mcp/chats (chats only)"
        return True, ""

    # Direct local file aliases
    if tname in _TIER_FILE_DIRECT_TOOLS:
        if t in ("chats", "canvases"):
            return False, f"Tool '{tname}' is not permitted on /mcp/{t} (requires /mcp/files or /mcp/git)"
        return True, ""

    # Git tool and direct git_* aliases
    if tname in _TIER_GIT_DIRECT_TOOLS:
        if t != "git":
            return False, f"Git tool '{tname}' is not permitted on /mcp/{t} (requires /mcp/git or full /mcp)"
        return True, ""

    return False, f"Tool '{tname}' is not permitted on /mcp/{t}"


def handle_scoped_jsonrpc(req: dict, tier: str, default_agent_id: str = ""):
    """MCP JSON-RPC 2.0 handler strictly scoped to one of: chats, canvases, files, git."""
    t = (tier or "").strip().lower()
    if t not in MCP_TIERS:
        return {"jsonrpc": "2.0", "id": req.get("id") if isinstance(req, dict) else None, "error": {"code": -32602, "message": f"Invalid MCP tier: {tier}"}}
    if not isinstance(req, dict):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
    req_id = req.get("id")
    raw_method = req.get("method")
    if not isinstance(raw_method, str) or not raw_method.strip():
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32600, "message": "Invalid Request: method must be a non-empty string"}}
    method = raw_method
    raw_params = req.get("params")
    if raw_params is not None and not isinstance(raw_params, dict):
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": "Invalid params: expected object"}}
    params = raw_params if isinstance(raw_params, dict) else {}

    if method == "notifications/initialized" or method.startswith("notifications/"):
        return None
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": params.get("protocolVersion") or "2025-11-25",
                "capabilities": {"tools": {"listChanged": False}, "resources": {"listChanged": False}},
                "serverInfo": {
                    "name": f"chat-context-{t}",
                    "version": _read_app_version() if "_read_app_version" in globals() else "2.11.6",
                    "icons": [
                        {"src": "/icon.png", "mimeType": "image/png", "sizes": ["any"]},
                        {"src": "/icon.svg", "mimeType": "image/svg+xml", "sizes": ["any"]},
                    ],
                },
            },
        }
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": get_scoped_tools(t)}}
    if method == "resources/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"resources": []}}
    if method == "tools/call":
        tname = str(params.get("name") or "").strip()
        if not tname:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": "Tool name is required"},
            }
        raw_targs = params.get("arguments")
        targs = dict(raw_targs) if isinstance(raw_targs, dict) else {}
        allowed, reason = _check_tier_permission(t, tname, targs)
        if not allowed:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32003, "message": reason},
            }
        try:
            call_args = _inject_default_agent_id(tname, targs, default_agent_id)
            out = _call_tool(tname, call_args)
            res_payload = _format_tool_result(out)
            return {"jsonrpc": "2.0", "id": req_id, "result": res_payload}
        except Exception as e:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"isError": True, "content": [{"type": "text", "text": str(e)}]},
            }
    if req_id is None:
        return None
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}


def main():
    if hasattr(sys.stdin, "reconfigure"):
        try:
            sys.stdin.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    rpc_out = sys.stdout
    if sys.stderr is not None:
        sys.stdout = sys.stderr
    else:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if "--full" in sys.argv or "--advanced" in sys.argv:
        cli_full: bool | None = True
    elif "--core" in sys.argv:
        cli_full = False
    else:
        cli_full = None
    try:
        init_db()
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                req = json.loads(line)
            except Exception:
                rpc_out.write(json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}) + "\n")
                rpc_out.flush()
                continue
            try:
                resp = handle_jsonrpc(req, full=cli_full)
            except Exception as exc:
                print(f"[mcp_server.main] JSON-RPC error: {exc}", file=sys.stderr)
                req_id = req.get("id") if isinstance(req, dict) else None
                resp = {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32603, "message": str(exc)}}
            if resp is None:
                continue
            rpc_out.write(json.dumps(resp, ensure_ascii=False, default=str) + "\n")
            rpc_out.flush()
    finally:
        sys.stdout = rpc_out


if __name__ == "__main__":
    main()
