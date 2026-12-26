"""Cross-device chat sync freshness check, out-of-sync flagging, and MCP snapshot push."""
from __future__ import annotations

import hashlib
import re
import sqlite3
import time
from typing import Any

from .storage_codec import decompress_text


def _iso_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _norm_text(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "").strip().lower())


_SYNC_COLS_READY: set[str] = set()


def ensure_sync_columns(con: sqlite3.Connection) -> None:
    try:
        db_row = con.execute("PRAGMA database_list").fetchone()
        db_key = str(db_row[2] or "") if db_row and len(db_row) >= 3 else ""
    except sqlite3.Error:
        db_key = ""
    if db_key and db_key in _SYNC_COLS_READY:
        return
    cols = {r[1] for r in con.execute("PRAGMA table_info(chats)").fetchall()}
    changed = False
    if "sync_status" not in cols:
        con.execute("ALTER TABLE chats ADD COLUMN sync_status TEXT DEFAULT 'synced'")
        changed = True
    if "sync_note" not in cols:
        con.execute("ALTER TABLE chats ADD COLUMN sync_note TEXT DEFAULT ''")
        changed = True
    if "sync_checked_at" not in cols:
        con.execute("ALTER TABLE chats ADD COLUMN sync_checked_at TEXT DEFAULT ''")
        changed = True
    if changed:
        con.commit()
    if db_key:
        _SYNC_COLS_READY.add(db_key)


def _resolve_chat_row(
    con: sqlite3.Connection,
    *,
    chat_id: str = "",
    title: str = "",
    source: str = "",
) -> tuple[str, str, str, str, str] | None:
    cid = str(chat_id or "").strip()
    if cid:
        row = con.execute(
            "SELECT id, COALESCE(title,''), COALESCE(source,''), COALESCE(updated,''), COALESCE(sync_status,'synced') "
            "FROM chats WHERE id = ?",
            (cid,),
        ).fetchone()
        if row:
            return tuple(row)
    ttl = str(title or "").strip()
    if ttl:
        if source:
            row = con.execute(
                "SELECT id, COALESCE(title,''), COALESCE(source,''), COALESCE(updated,''), COALESCE(sync_status,'synced') "
                "FROM chats WHERE LOWER(COALESCE(title,'')) = LOWER(?) AND LOWER(COALESCE(source,'')) = LOWER(?) "
                "ORDER BY COALESCE(updated,'') DESC LIMIT 1",
                (ttl, source),
            ).fetchone()
            if row:
                return tuple(row)
        row = con.execute(
            "SELECT id, COALESCE(title,''), COALESCE(source,''), COALESCE(updated,''), COALESCE(sync_status,'synced') "
            "FROM chats WHERE LOWER(COALESCE(title,'')) = LOWER(?) "
            "ORDER BY COALESCE(updated,'') DESC LIMIT 1",
            (ttl,),
        ).fetchone()
        if row:
            return tuple(row)
    return None


def _snippet_matches_recent(con: sqlite3.Connection, chat_id: str, snippet: str) -> tuple[bool, int, str]:
    rows = con.execute(
        "SELECT idx, role, text FROM messages WHERE chat_id = ? ORDER BY idx DESC LIMIT 3",
        (chat_id,),
    ).fetchall()
    total = con.execute("SELECT COUNT(*) FROM messages WHERE chat_id = ?", (chat_id,)).fetchone()[0]
    latest_preview = decompress_text(rows[0][2])[:140] if rows else ""
    needle = _norm_text(snippet)
    if not needle:
        return (total > 0, int(total), latest_preview)
    probe = needle[:120]
    for _idx, _role, txt in rows:
        hay = _norm_text(decompress_text(txt))
        if not hay:
            continue
        if probe in hay or hay in probe or (len(probe) >= 24 and probe[:48] in hay):
            return (True, int(total), latest_preview)
    return (False, int(total), latest_preview)


def check_chat_sync(
    con: sqlite3.Connection,
    *,
    chat_id: str = "",
    title: str = "",
    last_turn_snippet: str = "",
    source: str = "gemini",
    url: str = "",
    device: str = "remote",
    auto_flag: bool = True,
) -> dict[str, Any]:
    """Check whether a chat in SQLite has the latest turn; auto-flag out_of_sync if behind or absent."""
    ensure_sync_columns(con)
    now = _iso_now()
    row = _resolve_chat_row(con, chat_id=chat_id, title=title, source=source)

    if row is None:
        cid = str(chat_id or "").strip()
        if not cid:
            basis = f"{source}:{title or last_turn_snippet[:64] or now}"
            cid = f"unsynced-{hashlib.sha256(basis.encode('utf-8')).hexdigest()[:10]}"
        if auto_flag:
            note = f"Not yet ingested ({device})"
            cols = {r[1] for r in con.execute("PRAGMA table_info(chats)").fetchall()}
            if "url" in cols:
                con.execute(
                    "INSERT INTO chats (id, source, title, started, updated, n_msgs, sync_status, sync_note, sync_checked_at, url) "
                    "VALUES (?, ?, ?, ?, ?, 0, 'out_of_sync', ?, ?, ?) "
                    "ON CONFLICT(id) DO UPDATE SET sync_status='out_of_sync', sync_note=excluded.sync_note, sync_checked_at=excluded.sync_checked_at",
                    (cid, source or "gemini", title or cid, now, now, note, now, url or ""),
                )
            else:
                con.execute(
                    "INSERT INTO chats (id, source, title, started, updated, n_msgs, sync_status, sync_note, sync_checked_at) "
                    "VALUES (?, ?, ?, ?, ?, 0, 'out_of_sync', ?, ?) "
                    "ON CONFLICT(id) DO UPDATE SET sync_status='out_of_sync', sync_note=excluded.sync_note, sync_checked_at=excluded.sync_checked_at",
                    (cid, source or "gemini", title or cid, now, now, note, now),
                )
            con.commit()
        return {
            "ok": True,
            "synced": False,
            "status": "out_of_sync",
            "reason": "chat_not_found_in_db",
            "chat_id": cid,
            "title": title or cid,
            "stored_turns": 0,
            "flagged": bool(auto_flag),
        }

    cid, r_title, r_source, r_updated, r_status = row
    matched, total_turns, latest_preview = _snippet_matches_recent(con, cid, last_turn_snippet)

    if matched:
        con.execute("UPDATE chats SET sync_checked_at = ? WHERE id = ?", (now, cid))
        con.commit()
        return {
            "ok": True,
            "synced": True,
            "status": r_status or "synced",
            "reason": "latest_turn_present",
            "chat_id": cid,
            "title": r_title,
            "source": r_source,
            "stored_turns": total_turns,
            "updated": r_updated,
        }

    if auto_flag:
        note = f"Missing latest turn ({device})"
        con.execute(
            "UPDATE chats SET sync_status = 'out_of_sync', sync_note = ?, sync_checked_at = ? WHERE id = ?",
            (note, now, cid),
        )
        con.commit()

    return {
        "ok": True,
        "synced": False,
        "status": "out_of_sync" if auto_flag else (r_status or "synced"),
        "reason": "missing_latest_turn",
        "chat_id": cid,
        "title": r_title,
        "source": r_source,
        "stored_turns": total_turns,
        "latest_stored_snippet": latest_preview,
        "flagged": bool(auto_flag),
    }


def push_chat_snapshot(
    con: sqlite3.Connection,
    *,
    title: str,
    messages: list[dict[str, Any]] | None = None,
    summary: str = "",
    chat_id: str = "",
    source: str = "gemini",
    url: str = "",
    device: str = "mobile",
) -> dict[str, Any]:
    """Store turns or a summary from a remote/mobile device into SQLite as mcp_snapshot."""
    ensure_sync_columns(con)
    now = _iso_now()
    ttl = str(title or "").strip() or "Untitled Remote Chat"
    row = _resolve_chat_row(con, chat_id=chat_id, title=ttl, source=source)

    if row is not None:
        cid = row[0]
    else:
        cid = str(chat_id or "").strip()
        if not cid:
            cid = f"snap-{hashlib.sha256(f'{source}:{ttl}'.encode('utf-8')).hexdigest()[:10]}"
        cols = {r[1] for r in con.execute("PRAGMA table_info(chats)").fetchall()}
        if "url" in cols:
            con.execute(
                "INSERT INTO chats (id, source, title, started, updated, n_msgs, sync_status, sync_note, sync_checked_at, url) "
                "VALUES (?, ?, ?, ?, ?, 0, 'mcp_snapshot', ?, ?, ?)",
                (cid, source or "gemini", ttl, now, now, f"Snapshot from {device}", now, url or ""),
            )
        else:
            con.execute(
                "INSERT INTO chats (id, source, title, started, updated, n_msgs, sync_status, sync_note, sync_checked_at) "
                "VALUES (?, ?, ?, ?, ?, 0, 'mcp_snapshot', ?, ?)",
                (cid, source or "gemini", ttl, now, now, f"Snapshot from {device}", now),
            )

    existing_rows = con.execute(
        "SELECT idx, text FROM messages WHERE chat_id = ? ORDER BY idx ASC", (cid,)
    ).fetchall()
    existing_norms = {_norm_text(r[1]) for r in existing_rows}
    next_idx = (existing_rows[-1][0] + 1) if existing_rows else 0

    to_insert: list[tuple[str, str]] = []
    if isinstance(messages, list):
        for m in messages:
            if not isinstance(m, dict):
                continue
            role = str(m.get("role") or "user").strip().lower()
            if role not in ("user", "assistant", "system", "model"):
                role = "user"
            if role == "model":
                role = "assistant"
            txt = str(m.get("text") or m.get("content") or "").strip()
            if txt and _norm_text(txt) not in existing_norms:
                existing_norms.add(_norm_text(txt))
                to_insert.append((role, txt))
    if summary and summary.strip():
        s_txt = f"[MCP {device} snapshot summary] {summary.strip()}"
        if _norm_text(s_txt) not in existing_norms:
            existing_norms.add(_norm_text(s_txt))
            to_insert.append(("assistant", s_txt))

    inserted = 0
    for role, txt in to_insert:
        con.execute(
            "INSERT OR IGNORE INTO messages (chat_id, idx, role, ts, text) VALUES (?, ?, ?, ?, ?)",
            (cid, next_idx, role, now, txt),
        )
        next_idx += 1
        inserted += 1

    total_turns = con.execute("SELECT COUNT(*) FROM messages WHERE chat_id = ?", (cid,)).fetchone()[0]
    con.execute(
        "UPDATE chats SET title = COALESCE(NULLIF(?, ''), title), updated = ?, n_msgs = ?, "
        "sync_status = 'mcp_snapshot', sync_note = ?, sync_checked_at = ? WHERE id = ?",
        (ttl, now, int(total_turns), f"Snapshot from {device} ({inserted} new turns)", now, cid),
    )
    con.commit()
    return {
        "ok": True,
        "status": "mcp_snapshot",
        "chat_id": cid,
        "title": ttl,
        "inserted_turns": inserted,
        "total_turns": int(total_turns),
    }


def mark_chat_synced(
    con: sqlite3.Connection,
    chat_id: str,
    *,
    title: str = "",
    source: str = "",
) -> None:
    """Upgrade a chat to synced after full browser ingest and clean up matching unsynced/snap stubs."""
    ensure_sync_columns(con)
    now = _iso_now()
    cid = str(chat_id or "").strip()
    if cid:
        con.execute(
            "UPDATE chats SET sync_status = 'synced', sync_note = '', sync_checked_at = ? WHERE id = ?",
            (now, cid),
        )
    ttl = str(title or "").strip()
    if ttl and cid:
        # Remove temporary unsynced-/snap- stub with the exact same title so there are no duplicates
        stubs = con.execute(
            "SELECT id FROM chats WHERE id != ? AND (id LIKE 'unsynced-%' OR id LIKE 'snap-%') "
            "AND LOWER(COALESCE(title,'')) = LOWER(?)",
            (cid, ttl),
        ).fetchall()
        for (sid,) in stubs:
            con.execute("DELETE FROM messages WHERE chat_id = ?", (sid,))
            con.execute("DELETE FROM chats WHERE id = ?", (sid,))
    con.commit()


def list_unsynced_chats(con: sqlite3.Connection, limit: int = 50) -> list[dict[str, Any]]:
    ensure_sync_columns(con)
    cols = {r[1] for r in con.execute("PRAGMA table_info(chats)").fetchall()}
    url_sel = "COALESCE(url, '')" if "url" in cols else "''"
    rows = con.execute(
        f"SELECT id, COALESCE(title,''), COALESCE(source,''), COALESCE(updated,''), "
        f"COALESCE(sync_status,'synced'), COALESCE(sync_note,''), COALESCE(sync_checked_at,''), {url_sel}, "
        f"(SELECT COUNT(*) FROM messages m WHERE m.chat_id = chats.id) "
        f"FROM chats WHERE COALESCE(sync_status,'synced') IN ('out_of_sync', 'mcp_snapshot') "
        f"ORDER BY COALESCE(sync_checked_at, updated, '') DESC LIMIT ?",
        (max(1, min(200, int(limit))),),
    ).fetchall()
    return [
        {
            "id": str(r[0]),
            "title": str(r[1] or r[0]),
            "source": str(r[2] or ""),
            "updated": str(r[3] or ""),
            "sync_status": str(r[4] or "out_of_sync"),
            "sync_note": str(r[5] or ""),
            "sync_checked_at": str(r[6] or ""),
            "url": str(r[7] or ""),
            "turn_count": int(r[8] or 0),
        }
        for r in rows
    ]
