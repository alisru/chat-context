"""
Local App & Canvas Harness (web -> local).

Hosts any SQLite Canvas (interactive HTML/JS web apps, Markdown docs, or code)
directly from Chat Context at:
  - GET /apps                      — Launcher / shelf for all local apps & canvases
  - GET /app/{canvas_id}           — Live interactive harness with auto-reload on MCP edits
  - GET /app/{canvas_id}/raw       — Direct hosted HTML / Markdown / code file
  - GET /api/app/{canvas_id}/meta  — Lightweight hash/timestamp endpoint for live reload

Works both locally (http://127.0.0.1:8767/app/<id>) and over ngrok/Tailscale tunnels,
and supports scoped read-only sharing via ?token=ctx_ro_...
"""

from __future__ import annotations

import hashlib
import html as _html
import json
import os
import re
import secrets
import threading
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

HARNESS_CHAT_ID = "local-app-harness"

_ACTIVITY_LOCK = threading.Lock()
_ACTIVITY_SEQ = 0
_ACTIVITY_LOG: deque[dict[str, Any]] = deque(maxlen=40)
_OPEN_VIEWER_PINGS: dict[str, float] = {}


def touch_canvas_viewer(canvas_id: str) -> None:
    if not canvas_id:
        return
    import time as _time
    with _ACTIVITY_LOCK:
        _OPEN_VIEWER_PINGS[canvas_id] = _time.time()


def is_canvas_viewer_open(canvas_id: str, max_age_s: float = 9.0) -> bool:
    if not canvas_id:
        return False
    import time as _time
    now = _time.time()
    with _ACTIVITY_LOCK:
        last = _OPEN_VIEWER_PINGS.get(canvas_id, 0.0)
        return (now - last) <= max_age_s


def get_open_viewer_ids(max_age_s: float = 9.0) -> list[str]:
    import time as _time
    now = _time.time()
    with _ACTIVITY_LOCK:
        return [cid for cid, ts in _OPEN_VIEWER_PINGS.items() if (now - ts) <= max_age_s]


_VERSIONS_SCHEMA_READY: set[tuple[str, str]] = set()
_HARNESS_CHAT_READY: set[str] = set()


def _main_db_file(con) -> str:
    try:
        for _seq, name, fp in con.execute("PRAGMA database_list").fetchall():
            if name == "main":
                return str(fp or "")
    except Exception:
        pass
    return ""


def _cv_schema(con) -> str:
    """Return 'canvases_db' when separate canvases DB is attached, else 'main'."""
    try:
        for _seq, name, _fp in con.execute("PRAGMA database_list").fetchall():
            if name == "canvases_db":
                return "canvases_db"
    except Exception:
        pass
    return "main"


def _cv_versions_table(con) -> str:
    return f'"{_cv_schema(con)}".canvas_versions'


def ensure_canvas_versions_schema(con) -> None:
    schema = _cv_schema(con)
    db_file = _main_db_file(con)
    cache_key = (db_file, schema)
    if db_file and cache_key in _VERSIONS_SCHEMA_READY:
        return
    con.execute(
        f"""
        CREATE TABLE IF NOT EXISTS "{schema}".canvas_versions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            canvas_id TEXT NOT NULL,
            version_num INTEGER NOT NULL,
            title TEXT NOT NULL,
            content TEXT NOT NULL,
            content_hash TEXT NOT NULL,
            note TEXT DEFAULT '',
            created TEXT NOT NULL,
            editor_agent TEXT DEFAULT '',
            editor_chat_id TEXT DEFAULT '',
            editor_chat_title TEXT DEFAULT ''
        )
        """
    )
    existing_cols = {
        str(r[1])
        for r in con.execute(f'PRAGMA "{schema}".table_info(canvas_versions)').fetchall()
    }
    for col_name in ("editor_agent", "editor_chat_id", "editor_chat_title"):
        if col_name not in existing_cols:
            try:
                con.execute(f'ALTER TABLE "{schema}".canvas_versions ADD COLUMN {col_name} TEXT DEFAULT \'\'')
            except Exception:
                pass
    con.execute(f'CREATE INDEX IF NOT EXISTS "{schema}".idx_cv_canvas ON canvas_versions(canvas_id, version_num DESC)')
    con.commit()
    if db_file:
        _VERSIONS_SCHEMA_READY.add(cache_key)


def record_canvas_version(
    con,
    *,
    canvas_id: str,
    title: str,
    content: str,
    note: str = "",
    content_hash: str = "",
    editor_agent: str = "",
    editor_chat_id: str = "",
    editor_chat_title: str = "",
    commit: bool = True,
) -> int:
    ensure_canvas_versions_schema(con)
    tbl = _cv_versions_table(con)
    chash = content_hash or compute_content_hash(content)
    last = con.execute(
        f"SELECT version_num, content_hash FROM {tbl} WHERE canvas_id = ? ORDER BY version_num DESC LIMIT 1",
        (canvas_id,),
    ).fetchone()
    if last and last["content_hash"] == chash:
        return int(last["version_num"])
    next_v = (int(last["version_num"]) + 1) if last else 1
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    ag = str(editor_agent or "").strip()[:80]
    cid_chat = str(editor_chat_id or "").strip()
    if cid_chat == HARNESS_CHAT_ID:
        cid_chat = ""
    ctitle = str(editor_chat_title or "").strip()[:160]
    if cid_chat and (not ctitle or not ag):
        try:
            crow = con.execute("SELECT title, source FROM chats WHERE id = ? LIMIT 1", (cid_chat,)).fetchone()
            if crow:
                if not ctitle and crow["title"]:
                    ctitle = str(crow["title"]).strip()[:160]
                if not ag and crow["source"]:
                    ag = str(crow["source"]).strip()[:80]
        except Exception:
            pass
    con.execute(
        f"""
        INSERT INTO {tbl} (canvas_id, version_num, title, content, content_hash, note, created, editor_agent, editor_chat_id, editor_chat_title)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (canvas_id, next_v, title or canvas_id, content, chash, (note or "")[:200], now, ag, cid_chat[:120], ctitle),
    )
    if commit:
        con.commit()
    return next_v


def list_canvas_versions(con, canvas_id: str, limit: int = 50) -> list[dict[str, Any]]:
    ensure_canvas_versions_schema(con)
    tbl = _cv_versions_table(con)
    rows = con.execute(
        f"""
        SELECT version_num, title, content_hash, note, created, LENGTH(content) AS char_count,
               COALESCE(editor_agent, '') AS editor_agent,
               COALESCE(editor_chat_id, '') AS editor_chat_id,
               COALESCE(editor_chat_title, '') AS editor_chat_title
        FROM {tbl}
        WHERE canvas_id = ?
        ORDER BY version_num DESC
        LIMIT ?
        """,
        (canvas_id, max(1, min(int(limit or 50), 200))),
    ).fetchall()
    return [dict(r) for r in rows]


def restore_canvas_version(con, canvas_id: str, version_num: int) -> dict[str, Any]:
    ensure_canvas_versions_schema(con)
    tbl = _cv_versions_table(con)
    row = con.execute(
        f"SELECT * FROM {tbl} WHERE canvas_id = ? AND version_num = ?",
        (canvas_id, int(version_num)),
    ).fetchone()
    if not row:
        return {"ok": False, "error": f"Version v{version_num} not found for {canvas_id}"}
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    existing_cv = con.execute("SELECT file_path FROM canvases WHERE id = ? LIMIT 1", (canvas_id,)).fetchone()
    fp_val = str(existing_cv["file_path"] or "").strip() if existing_cv and existing_cv["file_path"] else ""
    db_content_val = row["content"]
    clear_fp = False
    if fp_val:
        from .db import _is_safe_canvas_disk_path, make_canvas_db_content
        p_fp = Path(fp_val)
        if _is_safe_canvas_disk_path(p_fp):
            try:
                tmp_fp = p_fp.with_suffix(p_fp.suffix + ".tmp")
                tmp_fp.write_text(str(row["content"] or ""), encoding="utf-8")
                os.replace(tmp_fp, p_fp)
                db_content_val = make_canvas_db_content(fp_val, str(row["content"] or ""))
            except OSError:
                clear_fp = True
        else:
            clear_fp = True
    if clear_fp:
        con.execute(
            "UPDATE canvases SET title = ?, content = ?, file_path = NULL, updated = ? WHERE id = ?",
            (row["title"], db_content_val, now, canvas_id),
        )
    else:
        con.execute(
            "UPDATE canvases SET title = ?, content = ?, updated = ? WHERE id = ?",
            (row["title"], db_content_val, now, canvas_id),
        )
    con.commit()
    new_v = record_canvas_version(
        con,
        canvas_id=canvas_id,
        title=row["title"],
        content=row["content"],
        note=f"restored from v{version_num}",
        editor_agent="user",
    )
    record_canvas_activity(
        canvas_id=canvas_id,
        title=row["title"],
        artifact_type=detect_artifact_type(row["content"], row["title"]),
        action=f"restored v{version_num}",
        content_hash=row["content_hash"],
    )
    return {
        "ok": True,
        "canvas_id": canvas_id,
        "restored_from": int(version_num),
        "version_num": new_v,
        "content_hash": row["content_hash"],
    }


def fork_canvas_version(con, canvas_id: str, version_num: int, new_title: str = "") -> dict[str, Any]:
    ensure_canvas_versions_schema(con)
    tbl = _cv_versions_table(con)
    row = con.execute(
        f"SELECT * FROM {tbl} WHERE canvas_id = ? AND version_num = ?",
        (canvas_id, int(version_num)),
    ).fetchone()
    if not row:
        return {"ok": False, "error": f"Version v{version_num} not found for {canvas_id}"}
    orig = con.execute("SELECT title, type, chat_id, workspace FROM canvases WHERE id = ?", (canvas_id,)).fetchone()
    orig_title = (orig["title"] if orig and orig["title"] else row["title"]) or canvas_id
    orig_type = (orig["type"] if orig and orig["type"] else "") or detect_artifact_type(row["content"], orig_title)
    orig_chat_id = (orig["chat_id"] if orig and orig["chat_id"] else "") or ""
    orig_ws = (orig["workspace"] if orig and orig["workspace"] else "default") or "default"
    fork_title = (new_title or "").strip() or f"{orig_title} (v{int(version_num)} fork)"
    res = save_hosted_canvas(
        con,
        title=fork_title,
        content=str(row["content"] or ""),
        artifact_type=orig_type,
        chat_id=orig_chat_id,
        workspace=orig_ws,
        editor_agent="user",
        version_note=f"forked from v{int(version_num)}",
    )
    if res.get("ok"):
        res["forked_from"] = canvas_id
        res["forked_version"] = int(version_num)
    return res



_FOCUS_LOCK = threading.Lock()
_LAST_FOCUS_TS = 0.0


def _norm_win_title(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


_FOCUS_TITLE_EXCLUDES = (
    "google gemini",
    "console control panel",
    "chat context control panel",
    "visual studio code",
    "powershell",
    "cmd exe",
)


def _score_canvas_window_title(
    raw_title: str,
    *,
    title_hints: list[str] | tuple[str, ...] = (),
    pid_match: bool = False,
) -> int:
    """Score a top-level Win32 window title for canvas viewer matching (0 = ignore)."""
    norm = _norm_win_title(raw_title)
    if not pid_match and any(bad in norm for bad in _FOCUS_TITLE_EXCLUDES):
        return 0
    score = 0
    if pid_match:
        score += 200
    is_harness = "chat context harness" in norm
    # Never match normal browser tabs (e.g. "Join the Gift Train - Brave") unless
    # they are an actual Canvas Harness window or match a tracked popup PID.
    if not is_harness and not pid_match:
        return 0
    if is_harness:
        score += 100
    norm_hints = [_norm_win_title(h) for h in title_hints if _norm_win_title(h)]
    hint_matched = False
    for h_norm in norm_hints:
        if h_norm in norm:
            score += 120
            hint_matched = True
            break
    # CRITICAL: When specific title_hints were provided (e.g. a newly edited canvas),
    # never match a *different* open Canvas Harness window just because it contains
    # "chat context harness" or shares the same Chromium browser PID — otherwise
    # new canvases hijack an unrelated open window instead of popping open!
    if norm_hints and not hint_matched and not pid_match:
        return 0
    if "live showcase" in norm:
        score += 40
    return score


def focus_canvas_window_win32(
    title_hint: str = "",
    *,
    canvas_id: str = "",
    pids: tuple[int, ...] | list[int] | set[int] | None = None,
    bypass_throttle: bool = False,
) -> bool:
    """Best-effort native Windows foreground focus for the Chat Context canvas viewer window."""
    import sys
    global _LAST_FOCUS_TS
    if sys.platform != "win32":
        return False

    now = time.monotonic()
    with _FOCUS_LOCK:
        if not bypass_throttle and (now - _LAST_FOCUS_TS) < 0.6:
            return False
        _LAST_FOCUS_TS = now

    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        user32.EnumWindows.argtypes = [EnumWindowsProc, wintypes.LPARAM]
        user32.EnumWindows.restype = wintypes.BOOL
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.IsWindowVisible.restype = wintypes.BOOL
        user32.IsIconic.argtypes = [wintypes.HWND]
        user32.IsIconic.restype = wintypes.BOOL
        user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.ShowWindow.restype = wintypes.BOOL
        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetWindowTextLengthW.restype = ctypes.c_int
        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int
        user32.GetForegroundWindow.argtypes = []
        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
        user32.AttachThreadInput.restype = wintypes.BOOL
        user32.BringWindowToTop.argtypes = [wintypes.HWND]
        user32.BringWindowToTop.restype = wintypes.BOOL
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        user32.SetForegroundWindow.restype = wintypes.BOOL
        user32.SetWindowPos.argtypes = [
            wintypes.HWND, wintypes.HWND,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.UINT,
        ]
        user32.SetWindowPos.restype = wintypes.BOOL
        user32.keybd_event.argtypes = [wintypes.BYTE, wintypes.BYTE, wintypes.DWORD, ctypes.c_size_t]
        user32.keybd_event.restype = None
        has_switch = hasattr(user32, "SwitchToThisWindow")
        if has_switch:
            user32.SwitchToThisWindow.argtypes = [wintypes.HWND, wintypes.BOOL]
            user32.SwitchToThisWindow.restype = None
        kernel32.GetCurrentThreadId.argtypes = []
        kernel32.GetCurrentThreadId.restype = wintypes.DWORD

        hints = [h for h in (title_hint, canvas_id) if h]
        pid_set = {int(p) for p in (pids or ()) if p}
        candidates: list[tuple[int, int, str]] = []

        @EnumWindowsProc
        def _enum_cb(hwnd, _lparam):
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            raw = buf.value or ""
            pid_match = False
            if pid_set:
                win_pid = wintypes.DWORD(0)
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(win_pid))
                pid_match = int(win_pid.value) in pid_set
            score = _score_canvas_window_title(raw, title_hints=hints, pid_match=pid_match)
            if score > 0:
                candidates.append((score, int(hwnd or 0), raw))
            return True

        user32.EnumWindows(_enum_cb, 0)
        if not candidates:
            print(f"[focus] no matching canvas window for hint={title_hint!r} cid={canvas_id!r}", flush=True)
            return False

        candidates.sort(key=lambda x: x[0], reverse=True)
        score, hwnd_val, win_title = candidates[0]
        hwnd = wintypes.HWND(hwnd_val)

        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE

        fg_hwnd = user32.GetForegroundWindow()
        fg_tid = user32.GetWindowThreadProcessId(fg_hwnd, None) if fg_hwnd else 0
        tgt_tid = user32.GetWindowThreadProcessId(hwnd, None)
        cur_tid = kernel32.GetCurrentThreadId()

        attached_fg = bool(fg_tid and fg_tid != cur_tid and user32.AttachThreadInput(fg_tid, cur_tid, True))
        attached_tgt = bool(tgt_tid and tgt_tid != cur_tid and tgt_tid != fg_tid and user32.AttachThreadInput(tgt_tid, cur_tid, True))
        ok_top = False
        ok_notop = False
        ok_fg = False
        used_switch = False
        try:
            ctypes.set_last_error(0)
            HWND_TOPMOST = wintypes.HWND(-1)
            HWND_NOTOPMOST = wintypes.HWND(-2)
            SWP_FLAGS = 0x0002 | 0x0001 | 0x0040  # SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW
            ok_top = bool(user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_FLAGS))
            ok_notop = bool(user32.SetWindowPos(hwnd, HWND_NOTOPMOST, 0, 0, 0, 0, SWP_FLAGS))
            user32.BringWindowToTop(hwnd)
            ok_fg = bool(user32.SetForegroundWindow(hwnd))
            if not ok_fg or int(user32.GetForegroundWindow() or 0) != hwnd_val:
                # Fallback 1: brief Alt press/release relaxes Windows foreground lock
                VK_MENU, KEYEVENTF_KEYUP = 0x12, 0x0002
                user32.keybd_event(VK_MENU, 0, 0, 0)
                ok_fg = bool(user32.SetForegroundWindow(hwnd))
                user32.keybd_event(VK_MENU, 0, KEYEVENTF_KEYUP, 0)
            if int(user32.GetForegroundWindow() or 0) != hwnd_val and has_switch:
                # Fallback 2: SwitchToThisWindow(hwnd, fAltTab=True)
                user32.SwitchToThisWindow(hwnd, True)
                used_switch = True
        finally:
            if attached_tgt:
                user32.AttachThreadInput(tgt_tid, cur_tid, False)
            if attached_fg:
                user32.AttachThreadInput(fg_tid, cur_tid, False)

        after_fg_val = int(user32.GetForegroundWindow() or 0)
        print(
            f"[focus] score={score} hwnd={hwnd_val:#x} title={win_title!r} "
            f"top={ok_top} notop={ok_notop} fg={ok_fg} switch={used_switch} "
            f"active_after={after_fg_val:#x} err={ctypes.get_last_error()} candidates={len(candidates)}",
            flush=True,
        )
        return after_fg_val == hwnd_val or (ok_top and ok_notop)
    except Exception as exc:
        print(f"[focus] error hint={title_hint!r}: {exc}", flush=True)
        return False


_focus_canvas_window_win32 = focus_canvas_window_win32


def record_canvas_activity(
    *,
    canvas_id: str,
    title: str,
    artifact_type: str,
    action: str,
    content_hash: str,
) -> dict[str, Any]:
    global _ACTIVITY_SEQ
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with _ACTIVITY_LOCK:
        _ACTIVITY_SEQ += 1
        evt = {
            "seq": _ACTIVITY_SEQ,
            "canvas_id": canvas_id,
            "title": title or canvas_id,
            "type": artifact_type or "text",
            "action": action,
            "content_hash": content_hash or "",
            "updated_at": now,
            "app_path": f"/app/{canvas_id}",
        }
        _ACTIVITY_LOG.appendleft(evt)
    threading.Thread(
        target=focus_canvas_window_win32,
        args=(title or canvas_id,),
        kwargs={"canvas_id": canvas_id},
        daemon=True,
    ).start()
    return dict(evt)


def get_canvas_activity(limit: int = 20) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    with _ACTIVITY_LOCK:
        items = list(_ACTIVITY_LOG)[: max(1, min(limit, 40))]
        latest = dict(items[0]) if items else None
        return latest, [dict(x) for x in items]


_SPOTLIGHT_LOCK = threading.Lock()
_SPOTLIGHT_SEQ = 0
_CANVAS_SPOTLIGHTS: dict[str, dict[str, Any]] = {}


def resolve_spotlight_lines(
    content: str,
    *,
    line: int = 0,
    end_line: int = 0,
    query: str = "",
    node_title: str = "",
) -> tuple[int, int, str]:
    """Resolve a target line range and preview snippet inside canvas content."""
    lines = (content or "").replace("\r\n", "\n").split("\n")
    total = max(1, len(lines))
    if line and int(line) > 0:
        ln = max(1, min(int(line), total))
        end_ln = max(ln, min(int(end_line or ln), total))
        preview = (lines[ln - 1] if ln - 1 < len(lines) else "").strip()[:120]
        return ln, end_ln, preview

    nt = (node_title or "").strip().lower()
    if nt:
        for i, raw in enumerate(lines, start=1):
            s = raw.strip()
            if s.startswith("#") and nt in s.lower():
                return i, i, s[:120]
        for i, raw in enumerate(lines, start=1):
            if nt in raw.lower():
                return i, i, raw.strip()[:120]

    q = (query or "").strip().lower()
    if q:
        for i, raw in enumerate(lines, start=1):
            if q in raw.lower():
                return i, i, raw.strip()[:120]

    return 0, 0, ""


def _compute_changed_lines(old_text: str, new_text: str) -> list[int]:
    """Return sorted 1-based line numbers in new_text that were inserted or replaced."""
    import difflib
    old_lines = (old_text or "").replace("\r\n", "\n").split("\n")
    new_lines = (new_text or "").replace("\r\n", "\n").split("\n")
    sm = difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False)
    changed: list[int] = []
    for tag, _i1, _i2, j1, j2 in sm.get_opcodes():
        if tag in ("insert", "replace"):
            changed.extend(range(j1 + 1, j2 + 1))
    return sorted({n for n in changed if n > 0})


def set_canvas_spotlight(
    canvas_id: str,
    *,
    line: int = 0,
    end_line: int = 0,
    lines: list[int] | None = None,
    query: str = "",
    note: str = "",
    highlight: bool = True,
    clear: bool = False,
) -> dict[str, Any]:
    """Store or clear a live scroll/highlight spotlight directive for a canvas."""
    global _SPOTLIGHT_SEQ
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    norm_lines = [] if clear else sorted({int(x) for x in (lines or []) if int(x) > 0})
    eff_line = 0 if clear else int(line or 0)
    eff_end = 0 if clear else int(end_line or eff_line or 0)
    if not clear and norm_lines and eff_line <= 0:
        eff_line = norm_lines[0]
        eff_end = norm_lines[-1]
    with _SPOTLIGHT_LOCK:
        _SPOTLIGHT_SEQ += 1
        sp: dict[str, Any] = {
            "seq": _SPOTLIGHT_SEQ,
            "canvas_id": canvas_id,
            "active": not clear,
            "line": eff_line,
            "end_line": eff_end,
            "lines": norm_lines,
            "query": "" if clear else str(query or ""),
            "note": "" if clear else str(note or ""),
            "highlight": False if clear else bool(highlight),
            "updated_at": now,
        }
        _CANVAS_SPOTLIGHTS[canvas_id] = sp
        return dict(sp)


def get_canvas_spotlight(canvas_id: str) -> dict[str, Any] | None:
    with _SPOTLIGHT_LOCK:
        sp = _CANVAS_SPOTLIGHTS.get(canvas_id)
        return dict(sp) if sp else None


def focus_canvas_spotlight(
    con,
    canvas_id: str,
    *,
    line: int = 0,
    end_line: int = 0,
    lines: list[int] | None = None,
    query: str = "",
    node_title: str = "",
    note: str = "",
    highlight: bool = True,
    clear: bool = False,
) -> dict[str, Any]:
    """Show/focus a specific canvas window and scroll/highlight a target spot."""
    from .db import resolve_canvas_content
    row = con.execute(
        "SELECT id, title, content, file_path, type FROM canvases WHERE id = ?",
        (canvas_id,),
    ).fetchone()
    if not row:
        return {"ok": False, "error": f"Canvas not found: {canvas_id}"}
    cid = str(row["id"])
    title = str(row["title"] or cid)
    body = str(resolve_canvas_content(row["file_path"], row["content"]) or "")
    atype = detect_artifact_type(body, title, str(row["type"] or ""))
    eff_lines = sorted({int(x) for x in (lines or []) if int(x) > 0})
    eff_note = str(note or "")
    if clear:
        res_line, res_end, matched_text = 0, 0, ""
        eff_lines = []
    elif eff_lines:
        res_line, res_end = eff_lines[0], eff_lines[-1]
        all_lines = body.replace("\r\n", "\n").split("\n")
        matched_text = (all_lines[res_line - 1] if 0 <= res_line - 1 < len(all_lines) else "").strip()[:120]
    elif not line and not query and not node_title:
        res_line, res_end, matched_text = 0, 0, ""
        try:
            vers = list_canvas_versions(con, cid, limit=2)
            if len(vers) >= 2:
                tbl = _cv_versions_table(con)
                prev_row = con.execute(
                    f"SELECT content FROM {tbl} WHERE canvas_id = ? AND version_num = ?",
                    (cid, int(vers[1]["version_num"])),
                ).fetchone()
                prev_body = str(prev_row["content"] or "") if prev_row else ""
                eff_lines = _compute_changed_lines(prev_body, body)
                if eff_lines:
                    res_line, res_end = eff_lines[0], eff_lines[-1]
                    all_lines = body.replace("\r\n", "\n").split("\n")
                    matched_text = (all_lines[res_line - 1] if 0 <= res_line - 1 < len(all_lines) else "").strip()[:120]
                    if not eff_note:
                        eff_note = f"Latest changes ({len(eff_lines)} line{'s' if len(eff_lines) != 1 else ''})"
        except Exception:
            pass
    else:
        res_line, res_end, matched_text = resolve_spotlight_lines(
            body,
            line=line,
            end_line=end_line,
            query=query,
            node_title=node_title,
        )
    sp = set_canvas_spotlight(
        cid,
        line=res_line,
        end_line=res_end,
        lines=eff_lines,
        query=query or node_title,
        note=eff_note,
        highlight=highlight,
        clear=clear,
    )
    record_canvas_activity(
        canvas_id=cid,
        title=title,
        artifact_type=atype,
        action="clear_spotlight" if clear else "spotlight",
        content_hash=compute_content_hash(body),
    )
    return {
        "ok": True,
        "canvas_id": cid,
        "title": title,
        "line": res_line,
        "end_line": res_end,
        "lines": eff_lines,
        "matched_text": matched_text,
        "spotlight": sp,
    }


_HTML_RE = re.compile(r"^\s*(?:<!doctype\s+html\b|<html\b|<head\b|<body\b|<svg\b)", re.I)
_CODE_EXTS = {
    ".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx",
    ".css", ".json", ".sql", ".sh", ".bash", ".yaml", ".yml",
    ".toml", ".rs", ".go", ".java", ".c", ".cpp", ".h", ".hpp",
}


def compute_content_hash(content: str) -> str:
    return hashlib.sha256((content or "").encode("utf-8")).hexdigest()[:16]


def detect_artifact_type(content: str, title: str = "", explicit_type: str = "") -> str:
    et = (explicit_type or "").strip().lower()
    if et in ("html", "webapp", "web_app", "app"):
        return "html"
    if et in ("markdown", "md", "doc", "document"):
        return "markdown"
    if et in ("code", "python", "javascript", "typescript", "json", "css", "sql"):
        return "code"
    if et in ("text", "txt"):
        return "text"

    tl = (title or "").strip().lower()
    if tl.endswith((".html", ".htm")):
        return "html"
    if tl.endswith((".md", ".markdown")):
        return "markdown"
    for ext in _CODE_EXTS:
        if tl.endswith(ext):
            return "code"

    body = content or ""
    if _HTML_RE.search(body):
        return "html"
    if "<script" in body.lower() and ("<div" in body.lower() or "<style" in body.lower() or "<canvas" in body.lower()):
        return "html"
    if re.search(r"(?m)^#{1,6}\s+\S", body):
        return "markdown"
    return "text"


def _slugify(title: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (title or "canvas").lower()).strip("-")
    slug = slug[:36].strip("-") or "canvas"
    return slug


def _ensure_host_chat(con, chat_id: str, workspace: str = "default") -> str:
    cid = (chat_id or "").strip()
    if cid:
        row = con.execute("SELECT id FROM chats WHERE id = ?", (cid,)).fetchone()
        if row:
            return cid
    # Only skip chats.sqlite when the canvases table itself resolves to separate canvases_db (no FK to chats)
    try:
        from .db import find_table_schema
        if find_table_schema(con, "canvases") == "canvases_db":
            return HARNESS_CHAT_ID
    except Exception:
        pass
    db_file = _main_db_file(con)
    if db_file and db_file in _HARNESS_CHAT_READY:
        return HARNESS_CHAT_ID
    # Pure read check first so save_canvas never acquires a write lock on chats.sqlite when already seeded
    existing = con.execute("SELECT id FROM chats WHERE id = ?", (HARNESS_CHAT_ID,)).fetchone()
    if existing:
        if db_file:
            _HARNESS_CHAT_READY.add(db_file)
        return HARNESS_CHAT_ID
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    con.execute(
        """
        INSERT OR IGNORE INTO chats (id, source, title, started, updated, n_msgs, workspace)
        VALUES (?, 'local', 'Local App & Canvas Harness', ?, ?, 0, ?)
        """,
        (HARNESS_CHAT_ID, now, now, workspace or "default"),
    )
    con.commit()
    if db_file:
        _HARNESS_CHAT_READY.add(db_file)
    return HARNESS_CHAT_ID


def _resolve_urls_for_canvas(canvas_id: str) -> dict[str, str]:
    local_base = "http://127.0.0.1:8767"
    return {
        "local_url": f"{local_base}/app/{canvas_id}",
        "raw_url": f"{local_base}/app/{canvas_id}/raw",
    }


def save_hosted_canvas(
    con,
    *,
    title: str,
    content: str,
    canvas_id: str = "",
    artifact_type: str = "",
    chat_id: str = "",
    workspace: str = "default",
    editor_agent: str = "",
    version_note: str = "",
    project_name: str = "",
    tags: Any = None,
    summary: str = "",
    expected_doc_hash: str = "",
    base_version_num: int = 0,
) -> dict[str, Any]:
    title_clean = (title or "").strip()
    if not title_clean:
        return {"error": "title is required"}
    if content is None:
        return {"error": "content is required"}
    text = str(content)
    ws = (workspace or "default").strip() or "default"
    cid = (canvas_id or "").strip()
    proj_clean = (project_name or "").strip()
    summary_clean = (summary or "").strip()
    norm_tags: dict[str, list[str]] = {}
    if tags:
        try:
            from .arm_organize import _normalize_tags
            norm_tags = _normalize_tags(tags)
        except Exception:
            norm_tags = {}
    created = False

    t_start = time.perf_counter()
    timings: dict[str, float] = {}
    stage = "init"
    try:
        t0 = time.perf_counter()
        prev_content = ""
        if cid:
            stage = "lookup_existing"
            existing = con.execute("SELECT id, chat_id, type, workspace, content, file_path FROM canvases WHERE id = ?", (cid,)).fetchone()
            if existing:
                host_chat_id = existing["chat_id"] or _ensure_host_chat(con, chat_id, ws)
                try:
                    from .db import resolve_canvas_content
                    prev_content = str(resolve_canvas_content(existing["file_path"], existing["content"]) or "")
                except Exception:
                    prev_content = str(existing["content"] or "")
                if not artifact_type and existing["type"]:
                    resolved_type = existing["type"]
                else:
                    resolved_type = detect_artifact_type(text, title_clean, artifact_type)
                ws = existing["workspace"] or ws
            else:
                host_chat_id = _ensure_host_chat(con, chat_id, ws)
                resolved_type = detect_artifact_type(text, title_clean, artifact_type)
                created = True
        else:
            stage = "ensure_chat"
            cid = f"app-{_slugify(title_clean)}-{secrets.token_hex(3)}"
            host_chat_id = _ensure_host_chat(con, chat_id, ws)
            resolved_type = detect_artifact_type(text, title_clean, artifact_type)
            created = True
        timings["ensure_chat"] = (time.perf_counter() - t0) * 1000.0

        stage = "db_commit"
        t0 = time.perf_counter()
        ensure_canvas_versions_schema(con)
        if proj_clean or norm_tags or summary_clean:
            try:
                from .arm_organize import ensure_organize_columns
                ensure_organize_columns(con)
            except Exception:
                pass
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        chash = compute_content_hash(text)
        import sqlite3 as _sqlite3
        from .db import CHATS_WRITE_LOCK

        last_err: Exception | None = None
        vnum = 1
        exp_doc = str(expected_doc_hash or "").strip()
        exp_ver = int(base_version_num or 0)
        for attempt in range(6):
            started_tx = False
            try:
                with CHATS_WRITE_LOCK:
                    if not con.in_transaction:
                        con.execute("BEGIN IMMEDIATE")
                        started_tx = True
                    # Re-read inside the write transaction so stale full saves cannot silently overwrite concurrent edits
                    if cid and not created and (exp_doc or exp_ver):
                        cur_row = con.execute(
                            "SELECT content, file_path FROM canvases WHERE id = ? LIMIT 1",
                            (cid,),
                        ).fetchone()
                        if cur_row is not None:
                            try:
                                from .db import resolve_canvas_content
                                cur_body = str(resolve_canvas_content(cur_row["file_path"], cur_row["content"]) or "")
                            except Exception:
                                cur_body = str(cur_row["content"] or "")
                            cur_hash = compute_content_hash(cur_body)
                            tbl_v = _cv_versions_table(con)
                            vrow = con.execute(
                                f"SELECT version_num FROM {tbl_v} WHERE canvas_id = ? ORDER BY version_num DESC LIMIT 1",
                                (cid,),
                            ).fetchone()
                            cur_vnum = int(vrow[0]) if vrow and vrow[0] is not None else 0
                            if exp_doc and exp_doc != cur_hash:
                                if started_tx and con.in_transaction:
                                    con.rollback()
                                return {
                                    "ok": False,
                                    "conflict": True,
                                    "reason": "hash_mismatch",
                                    "error": f"Hash mismatch: canvas '{cid}' changed (expected {exp_doc}, actual {cur_hash}).",
                                    "actual_hash": cur_hash,
                                    "current_version_num": cur_vnum,
                                }
                            if exp_ver and cur_vnum and cur_vnum != exp_ver:
                                if started_tx and con.in_transaction:
                                    con.rollback()
                                return {
                                    "ok": False,
                                    "conflict": True,
                                    "reason": "version_mismatch",
                                    "error": f"Version mismatch: canvas '{cid}' is at v{cur_vnum}, expected v{exp_ver}.",
                                    "actual_hash": cur_hash,
                                    "current_version_num": cur_vnum,
                                }
                            prev_content = cur_body
                    _prev_fp_row = con.execute("SELECT file_path FROM canvases WHERE id = ? LIMIT 1", (cid,)).fetchone()
                    _existing_fp = str(_prev_fp_row["file_path"] or "").strip() if _prev_fp_row and _prev_fp_row["file_path"] else ""
                    _db_text_val = text
                    _keep_fp: str | None = None
                    if _existing_fp:
                        from .db import _is_safe_canvas_disk_path, make_canvas_db_content
                        _p_ex = Path(_existing_fp)
                        if _is_safe_canvas_disk_path(_p_ex):
                            try:
                                _tmp_ex = _p_ex.with_suffix(_p_ex.suffix + ".tmp")
                                _tmp_ex.write_text(text, encoding="utf-8")
                                os.replace(_tmp_ex, _p_ex)
                                _db_text_val = make_canvas_db_content(_existing_fp, text)
                                _keep_fp = _existing_fp
                            except OSError:
                                _keep_fp = None
                    con.execute(
                        """
                        INSERT INTO canvases (id, chat_id, title, content, type, file_path, workspace, updated)
                        VALUES (?, ?, ?, ?, ?, NULL, ?, ?)
                        ON CONFLICT(id) DO UPDATE SET
                            title = excluded.title,
                            content = excluded.content,
                            type = excluded.type,
                            file_path = ?,
                            workspace = excluded.workspace,
                            updated = excluded.updated
                        """,
                        (cid, host_chat_id, title_clean, _db_text_val, resolved_type, ws, now, _keep_fp),
                    )
                    if proj_clean or norm_tags or summary_clean:
                        set_parts: list[str] = []
                        set_params: list[Any] = []
                        if proj_clean:
                            set_parts.append("project_name = ?")
                            set_params.append(proj_clean)
                        if norm_tags:
                            set_parts.append("tags_json = ?")
                            set_params.append(json.dumps(norm_tags, ensure_ascii=False))
                        if summary_clean:
                            set_parts.append("summary = ?")
                            set_params.append(summary_clean)
                        if set_parts:
                            set_params.append(cid)
                            con.execute(f"UPDATE canvases SET {', '.join(set_parts)} WHERE id = ?", tuple(set_params))
                        if proj_clean and host_chat_id and host_chat_id != HARNESS_CHAT_ID:
                            con.execute(
                                "UPDATE chats SET project_name = ? WHERE id = ? AND COALESCE(project_name, '') = ''",
                                (proj_clean, host_chat_id),
                            )
                    vnum = record_canvas_version(
                        con,
                        canvas_id=cid,
                        title=title_clean,
                        content=text,
                        note=version_note or ("created" if created else "saved"),
                        content_hash=chash,
                        editor_agent=editor_agent,
                        editor_chat_id=(chat_id or (host_chat_id if host_chat_id != HARNESS_CHAT_ID else "")),
                        commit=False,
                    )
                    if started_tx and con.in_transaction:
                        con.commit()
                last_err = None
                break
            except _sqlite3.OperationalError as exc:
                last_err = exc
                if started_tx and con.in_transaction:
                    try:
                        con.rollback()
                    except Exception:
                        pass
                if ("locked" not in str(exc).lower() and "busy" not in str(exc).lower()) or attempt == 5:
                    raise
                time.sleep(0.08 * (2 ** attempt))
        if last_err is not None:
            raise last_err
        timings["db_commit"] = (time.perf_counter() - t0) * 1000.0
        timings["version"] = 0.0

        stage = "record_activity"
        t0 = time.perf_counter()
        if not created and prev_content != text:
            try:
                changed_lines = _compute_changed_lines(prev_content, text)
                if changed_lines:
                    set_canvas_spotlight(
                        cid,
                        lines=changed_lines,
                        note=f"Updated ({len(changed_lines)} changed line{'s' if len(changed_lines) != 1 else ''})",
                        highlight=True,
                    )
            except Exception:
                pass
        record_canvas_activity(
            canvas_id=cid,
            title=title_clean,
            artifact_type=resolved_type,
            action="created" if created else "updated",
            content_hash=chash,
        )
        timings["activity"] = (time.perf_counter() - t0) * 1000.0

        stage = "resolve_urls"
        t0 = time.perf_counter()
        urls = _resolve_urls_for_canvas(cid)
        timings["urls"] = (time.perf_counter() - t0) * 1000.0

        total_ms = (time.perf_counter() - t_start) * 1000.0
        if total_ms >= 500.0:
            parts = " ".join(f"{k}={v:.1f}ms" for k, v in timings.items())
            print(f"[canvas:save] slow id={cid} total={total_ms:.1f}ms {parts}", flush=True)
    except Exception as exc:
        try:
            con.rollback()
        except Exception:
            pass
        total_ms = (time.perf_counter() - t_start) * 1000.0
        print(
            f"[canvas:save:err] stage={stage} id={cid or '(new)'} total={total_ms:.1f}ms err={type(exc).__name__}: {exc}",
            flush=True,
        )
        raise
    out_res = {
        "ok": True,
        "created": created,
        "canvas_id": cid,
        "chat_id": host_chat_id,
        "title": title_clean,
        "type": resolved_type,
        "workspace": ws,
        "updated": now,
        "version_num": vnum,
        "content_hash": chash,
        "char_count": len(text),
        "line_count": text.count("\n") + (1 if text else 0),
        **urls,
    }
    if proj_clean:
        out_res["project_name"] = proj_clean
    if norm_tags:
        out_res["tags"] = norm_tags
    return out_res


def list_hosted_canvases(
    con,
    *,
    query: str = "",
    artifact_type: str = "",
    workspace: Optional[str] = None,
    limit: int = 120,
) -> list[dict[str, Any]]:
    limit = max(1, min(int(limit or 120), 500))
    clauses = []
    params: list[Any] = []
    if workspace:
        clauses.append("COALESCE(workspace, 'default') = ?")
        params.append(workspace)
    if query and query.strip():
        like = f"%{query.strip()}%"
        clauses.append("(title LIKE ? OR id LIKE ? OR content LIKE ?)")
        params.extend([like, like, like])
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    rows = con.execute(
        f"""
        SELECT id, chat_id, title, content, type, workspace, updated
        FROM canvases
        {where}
        ORDER BY updated DESC
        LIMIT ?
        """,
        (*params, limit),
    ).fetchall()

    items: list[dict[str, Any]] = []
    want_type = (artifact_type or "").strip().lower()
    for r in rows:
        body = r["content"] or ""
        atype = detect_artifact_type(body, r["title"] or "", r["type"] or "")
        if want_type and want_type != "all" and atype != want_type:
            continue
        items.append({
            "id": r["id"],
            "chat_id": r["chat_id"],
            "title": r["title"] or r["id"],
            "type": atype,
            "raw_type": r["type"] or atype,
            "workspace": r["workspace"] or "default",
            "updated": r["updated"] or "",
            "char_count": len(body),
            "line_count": body.count("\n") + (1 if body else 0),
            "content_hash": compute_content_hash(body),
            "app_path": f"/app/{r['id']}",
            "raw_path": f"/app/{r['id']}/raw",
        })
    return items


def mime_for_canvas(artifact_type: str) -> str:
    if artifact_type == "html":
        return "text/html; charset=utf-8"
    if artifact_type == "markdown":
        return "text/markdown; charset=utf-8"
    return "text/plain; charset=utf-8"


def ext_for_canvas(artifact_type: str, title: str = "") -> str:
    tl = (title or "").strip().lower()
    for ext in (".html", ".htm", ".md", ".py", ".js", ".ts", ".json", ".css", ".sql", ".txt"):
        if tl.endswith(ext):
            return ""
    if artifact_type == "html":
        return ".html"
    if artifact_type == "markdown":
        return ".md"
    return ".txt"


def render_apps_launcher_html() -> str:
    return """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Chat Context — Local App &amp; Canvas Harness</title>
<style>
  :root {
    --bg: #0b0f17;
    --panel: #111827;
    --panel2: #161f30;
    --border: #253047;
    --text: #e5edf7;
    --muted: #8b9bb4;
    --cyan: #22d3ee;
    --emerald: #34d399;
    --indigo: #818cf8;
    --amber: #fbbf24;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    background: var(--bg);
    color: var(--text);
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    min-height: 100vh;
  }
  header {
    position: sticky;
    top: 0;
    z-index: 20;
    background: rgba(11, 15, 23, 0.92);
    backdrop-filter: blur(10px);
    border-bottom: 1px solid var(--border);
    padding: 12px 20px;
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
  }
  .brand { display: flex; align-items: center; gap: 10px; font-weight: 700; font-size: 16px; }
  .pill {
    font-size: 11px;
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    padding: 3px 8px;
    border-radius: 999px;
    border: 1px solid rgba(34, 211, 238, 0.35);
    background: rgba(34, 211, 238, 0.1);
    color: var(--cyan);
  }
  .actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
  .btn {
    appearance: none;
    border: 1px solid var(--border);
    background: var(--panel2);
    color: var(--text);
    padding: 7px 12px;
    border-radius: 8px;
    font-size: 12px;
    font-weight: 600;
    cursor: pointer;
    text-decoration: none;
    display: inline-flex;
    align-items: center;
    gap: 6px;
  }
  .btn:hover { border-color: var(--cyan); color: #fff; }
  .btn-primary {
    background: var(--cyan);
    color: #06101a;
    border-color: var(--cyan);
  }
  .btn-primary:hover { filter: brightness(1.08); color: #06101a; }
  main { max-width: 1240px; margin: 0 auto; padding: 20px; }
  .toolbar {
    display: flex;
    flex-wrap: wrap;
    gap: 10px;
    align-items: center;
    justify-content: space-between;
    margin-bottom: 18px;
  }
  .search {
    flex: 1;
    min-width: 240px;
    max-width: 460px;
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 9px;
    padding: 9px 12px;
    color: var(--text);
    font-size: 13px;
  }
  .search:focus { outline: none; border-color: var(--cyan); }
  .filters { display: flex; gap: 6px; flex-wrap: wrap; }
  .filter-btn {
    border: 1px solid var(--border);
    background: var(--panel);
    color: var(--muted);
    padding: 6px 11px;
    border-radius: 8px;
    font-size: 12px;
    font-weight: 600;
    cursor: pointer;
  }
  .filter-btn.active {
    background: rgba(34, 211, 238, 0.14);
    border-color: rgba(34, 211, 238, 0.5);
    color: #fff;
  }
  .grid {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(300px, 1fr));
    gap: 14px;
  }
  .card {
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 12px;
    padding: 15px;
    display: flex;
    flex-direction: column;
    gap: 10px;
    transition: border-color 0.15s ease;
  }
  .card:hover { border-color: rgba(34, 211, 238, 0.45); }
  .card-top { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
  .badge {
    font-size: 10px;
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    text-transform: uppercase;
    padding: 2px 7px;
    border-radius: 6px;
    font-weight: 700;
  }
  .badge-html { background: rgba(52, 211, 153, 0.14); color: var(--emerald); border: 1px solid rgba(52, 211, 153, 0.35); }
  .badge-markdown { background: rgba(34, 211, 238, 0.14); color: var(--cyan); border: 1px solid rgba(34, 211, 238, 0.35); }
  .badge-code { background: rgba(129, 140, 248, 0.14); color: var(--indigo); border: 1px solid rgba(129, 140, 248, 0.35); }
  .badge-text { background: rgba(251, 191, 36, 0.14); color: var(--amber); border: 1px solid rgba(251, 191, 36, 0.35); }
  .card-title { font-size: 14px; font-weight: 700; color: #fff; word-break: break-word; line-height: 1.35; }
  .card-meta { font-size: 11px; color: var(--muted); font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }
  .card-actions { display: flex; gap: 6px; flex-wrap: wrap; margin-top: auto; padding-top: 4px; }
  .empty {
    text-align: center;
    padding: 48px 20px;
    color: var(--muted);
    border: 1px dashed var(--border);
    border-radius: 12px;
  }
  .modal-backdrop {
    position: fixed;
    inset: 0;
    background: rgba(5, 8, 15, 0.78);
    display: none;
    align-items: center;
    justify-content: center;
    padding: 16px;
    z-index: 50;
  }
  .modal-backdrop.open { display: flex; }
  .modal {
    width: 100%;
    max-width: 680px;
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 14px;
    padding: 18px;
    display: flex;
    flex-direction: column;
    gap: 12px;
  }
  .modal h2 { margin: 0; font-size: 16px; }
  .modal input, .modal select, .modal textarea {
    width: 100%;
    background: var(--bg);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 9px 11px;
    color: var(--text);
    font-size: 13px;
    font-family: inherit;
  }
  .modal textarea {
    min-height: 240px;
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    font-size: 12px;
    resize: vertical;
  }
  .row { display: flex; gap: 10px; }
  .toast {
    position: fixed;
    right: 18px;
    bottom: 18px;
    background: #102432;
    border: 1px solid var(--cyan);
    color: #fff;
    padding: 9px 14px;
    border-radius: 9px;
    font-size: 12px;
    display: none;
    z-index: 60;
  }
</style>
</head>
<body>
<header>
  <div class="brand">
    <span>Local App &amp; Canvas Harness</span>
    <span class="pill">web &rarr; local</span>
  </div>
  <div class="actions">
    <a class="btn" href="/">&larr; Dashboard</a>
    <button class="btn btn-primary" id="new-app-btn">+ New Hosted App / Canvas</button>
  </div>
</header>

<main>
  <div class="toolbar">
    <input id="search-input" class="search" type="search" placeholder="Filter hosted apps, HTML tools, Markdown docs, or code..." />
    <div class="filters">
      <button class="filter-btn active" data-type="all">All</button>
      <button class="filter-btn" data-type="html">HTML Apps</button>
      <button class="filter-btn" data-type="markdown">Markdown</button>
      <button class="filter-btn" data-type="code">Code</button>
    </div>
  </div>
  <div id="grid" class="grid"></div>
  <div id="empty" class="empty" style="display:none;">
    No hosted apps or canvases match yet. Ask any MCP-connected AI to call <code>save_canvas</code> (or <code>canvases(mode="save")</code>), or click <strong>+ New Hosted App / Canvas</strong> above.
  </div>
</main>

<div id="modal-backdrop" class="modal-backdrop">
  <div class="modal">
    <div style="display:flex;justify-content:space-between;align-items:center;">
      <h2>Create Local Hosted App / Canvas</h2>
      <button class="btn" id="close-modal-btn">Close</button>
    </div>
    <div class="row">
      <input id="new-title" placeholder="Title (e.g. Budget Calculator.html or Spec.md)" style="flex:2;" />
      <select id="new-type" style="flex:1;">
        <option value="">Auto-detect</option>
        <option value="html">HTML Web App</option>
        <option value="markdown">Markdown Doc</option>
        <option value="code">Code</option>
        <option value="text">Plain Text</option>
      </select>
    </div>
    <textarea id="new-content" placeholder="Paste HTML, Markdown, or code here..."></textarea>
    <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;">
      <input type="file" id="new-file-input" style="max-width:260px;padding:5px;" />
      <button class="btn btn-primary" id="save-new-btn">Save &amp; Open Live</button>
    </div>
  </div>
</div>

<div id="toast" class="toast"></div>

<script>
let currentType = "all";
let debounceTimer = null;

function showToast(msg) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.style.display = "block";
  clearTimeout(window.__toastT);
  window.__toastT = setTimeout(() => { el.style.display = "none"; }, 2200);
}

function esc(s) {
  return String(s || "").replace(/[&<>"']/g, c => ({ "&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;" }[c]));
}

async function loadApps() {
  const q = document.getElementById("search-input").value.trim();
  const params = new URLSearchParams();
  if (q) params.set("q", q);
  if (currentType && currentType !== "all") params.set("type", currentType);
  const res = await fetch("/api/apps?" + params.toString());
  const data = await res.json();
  const items = data.items || [];
  const grid = document.getElementById("grid");
  const empty = document.getElementById("empty");
  if (!items.length) {
    grid.innerHTML = "";
    empty.style.display = "block";
    return;
  }
  empty.style.display = "none";
  grid.innerHTML = items.map(it => {
    const badgeCls = "badge badge-" + String(it.type || "text").replace(/[^a-z0-9_-]/gi, "");
    const url = location.origin + it.app_path;
    return `
      <div class="card">
        <div class="card-top">
          <span class="${badgeCls}">${esc(it.type)}</span>
          <span class="card-meta">#${esc((it.content_hash || "").slice(0, 8))}</span>
        </div>
        <div class="card-title">${esc(it.title)}</div>
        <div class="card-meta">${it.line_count} lines &bull; ${it.char_count.toLocaleString()} chars &bull; ${esc((it.updated || "").slice(0, 16).replace("T", " "))}</div>
        <div class="card-actions">
          <a class="btn btn-primary" href="${esc(it.app_path)}">Open Live</a>
          <a class="btn" href="${esc(it.raw_path)}" target="_blank" rel="noopener noreferrer">Raw</a>
          <button class="btn copy-btn" data-url="${esc(url)}">Copy URL</button>
        </div>
      </div>
    `;
  }).join("");
  grid.querySelectorAll(".copy-btn").forEach(btn => {
    btn.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(btn.getAttribute("data-url"));
        showToast("Copied live app URL");
      } catch {
        showToast("Copy failed");
      }
    });
  });
}

document.querySelectorAll(".filter-btn").forEach(btn => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".filter-btn").forEach(b => b.classList.remove("active"));
    btn.classList.add("active");
    currentType = btn.getAttribute("data-type") || "all";
    loadApps();
  });
});

document.getElementById("search-input").addEventListener("input", () => {
  clearTimeout(debounceTimer);
  debounceTimer = setTimeout(loadApps, 180);
});

const modal = document.getElementById("modal-backdrop");
document.getElementById("new-app-btn").addEventListener("click", () => modal.classList.add("open"));
document.getElementById("close-modal-btn").addEventListener("click", () => modal.classList.remove("open"));
modal.addEventListener("click", (e) => { if (e.target === modal) modal.classList.remove("open"); });

document.getElementById("new-file-input").addEventListener("change", async (e) => {
  const f = e.target.files && e.target.files[0];
  if (!f) return;
  if (!document.getElementById("new-title").value.trim()) {
    document.getElementById("new-title").value = f.name;
  }
  document.getElementById("new-content").value = await f.text();
});

document.getElementById("save-new-btn").addEventListener("click", async () => {
  const title = document.getElementById("new-title").value.trim();
  const content = document.getElementById("new-content").value;
  const type = document.getElementById("new-type").value;
  if (!title || !content.trim()) {
    showToast("Title and content are required");
    return;
  }
  const res = await fetch("/api/apps/save", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ title, content, artifact_type: type })
  });
  const data = await res.json();
  if (!res.ok || data.error) {
    showToast(data.error || "Failed to save");
    return;
  }
  location.href = "/app/" + encodeURIComponent(data.canvas_id);
});

loadApps();
</script>
</body>
</html>
"""


def render_app_harness_html(
    canvas: dict[str, Any],
    *,
    readonly: bool = False,
    ro_token: str = "",
    source_chat: dict[str, Any] | None = None,
) -> str:
    cid = str(canvas["id"])
    title = str(canvas.get("title") or cid)
    body = str(canvas.get("content") or "")
    atype = detect_artifact_type(body, title, str(canvas.get("type") or ""))
    from urllib.parse import quote as _url_quote
    chash = compute_content_hash(body)
    cid_q = _url_quote(cid, safe="")
    token_q = f"?token={_url_quote(ro_token, safe='')}" if (readonly and ro_token) else ""
    raw_src = f"/app/{cid_q}/raw{token_q}"
    meta_src = f"/api/app/{cid_q}/meta{token_q}"
    dl_name = title + ext_for_canvas(atype, title)

    sc = source_chat if isinstance(source_chat, dict) else {}
    sc_id = str(sc.get("id") or canvas.get("chat_id") or "").strip()
    sc_title = str(sc.get("title") or sc_id or "Source Chat").strip()
    sc_url = str(sc.get("url") or "").strip()
    sc_source = str(sc.get("source") or "").strip().lower()
    has_real_chat = bool(sc_id) and sc_source != "local-canvas"
    sc_href = sc_url if (sc_url.startswith("http://") or sc_url.startswith("https://")) else (f"/?chat={_url_quote(sc_id, safe='')}" if has_real_chat else "")

    initial_payload = json.dumps({
        "id": cid,
        "title": title,
        "type": atype,
        "content": body,
        "content_hash": chash,
        "readonly": bool(readonly),
        "raw_src": raw_src,
        "meta_src": meta_src,
        "download_name": dl_name,
        "source_chat_id": "" if readonly else (sc_id if has_real_chat else ""),
        "source_chat_title": "" if readonly else (sc_title if has_real_chat else ""),
        "source_chat_url": "" if readonly else (sc_url if has_real_chat else ""),
    }).replace("</", "<\\/")

    back_btn = "" if readonly else '<a class="btn" href="/apps">&larr; Apps</a>'
    ro_badge = '<span class="pill pill-ro">Read-Only Share</span>' if readonly else '<span class="pill pill-live" id="live-pill">Live Reload</span>'
    outline_btn = "" if (readonly or atype == "html") else '<button class="btn" id="outline-btn">Outline</button>'
    source_chat_btn = ""
    sbs_btn = ""
    if not readonly and has_real_chat:
        if sc_href:
            target_attr = ' target="_blank" rel="noopener"' if sc_href.startswith("http") else ""
            source_chat_btn = f'<a class="btn" href="{_html.escape(sc_href)}"{target_attr} title="Open source chat: {_html.escape(sc_title)}">&#128172; Source Chat &#8599;</a>'
        sbs_btn = '<button class="btn" id="sbs-btn" title="Toggle Side-by-Side with Source Chat">&#9707; Side-by-Side</button>'

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>{_html.escape(title)} — Chat Context Harness</title>
<style>
  :root {{
    --bg: #0b0f17;
    --bar: #101624;
    --panel: #131b2c;
    --border: #253047;
    --text: #e5edf7;
    --muted: #8b9bb4;
    --cyan: #22d3ee;
    --emerald: #34d399;
  }}
  * {{ box-sizing: border-box; }}
  html, body {{ margin: 0; padding: 0; height: 100%; background: var(--bg); color: var(--text); font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; overflow: hidden; }}
  .shell {{ display: flex; flex-direction: column; height: 100vh; width: 100vw; }}
  .topbar {{
    min-height: 44px;
    height: auto;
    background: var(--bar);
    border-bottom: 1px solid var(--border);
    padding: 6px 12px;
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 8px 10px;
  }}
  .topbar.hidden {{ display: none; }}
  .left, .right {{ display: flex; flex-wrap: wrap; align-items: center; gap: 6px 8px; min-width: 0; }}
  .chat-pane {{
    width: 38%;
    min-width: 280px;
    max-width: 560px;
    background: #0d1320;
    border-right: 1px solid var(--border);
    display: none;
    flex-direction: column;
    min-height: 0;
  }}
  .chat-pane.open {{ display: flex; }}
  .chat-pane-head {{
    padding: 8px 12px;
    border-bottom: 1px solid var(--border);
    background: var(--bar);
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    font-size: 12px;
    font-weight: 700;
  }}
  .chat-pane-body {{
    flex: 1;
    overflow-y: auto;
    padding: 12px;
    display: flex;
    flex-direction: column;
    gap: 10px;
  }}
  .chat-turn {{
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 9px 11px;
    background: #121a2a;
    font-size: 12.5px;
    line-height: 1.5;
    white-space: pre-wrap;
    word-break: break-word;
  }}
  .chat-turn.user {{ background: #182336; border-color: rgba(34, 211, 238, 0.25); }}
  .chat-turn-role {{ font-size: 10px; font-weight: 700; text-transform: uppercase; letter-spacing: 0.06em; color: var(--muted); margin-bottom: 4px; }}
  .title {{
    font-size: 13px;
    font-weight: 700;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
    max-width: 340px;
  }}
  .pill {{
    font-size: 10px;
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    padding: 2px 7px;
    border-radius: 999px;
    border: 1px solid var(--border);
    color: var(--muted);
    white-space: nowrap;
  }}
  .pill-live {{ border-color: rgba(52, 211, 153, 0.4); color: var(--emerald); background: rgba(52, 211, 153, 0.1); }}
  .pill-ro {{ border-color: rgba(34, 211, 238, 0.4); color: var(--cyan); background: rgba(34, 211, 238, 0.1); }}
  .btn {{
    appearance: none;
    border: 1px solid var(--border);
    background: var(--panel);
    color: var(--text);
    padding: 5px 9px;
    border-radius: 7px;
    font-size: 11px;
    font-weight: 600;
    cursor: pointer;
    text-decoration: none;
    white-space: nowrap;
  }}
  .btn:hover {{ border-color: var(--cyan); color: #fff; }}
  .btn.active {{ border-color: var(--cyan); background: rgba(34, 211, 238, 0.14); color: #fff; }}
  .workspace {{ flex: 1; min-height: 0; display: flex; position: relative; }}
  .outline {{
    width: 260px;
    min-width: 220px;
    background: #0e1421;
    border-right: 1px solid var(--border);
    overflow-y: auto;
    padding: 12px;
    display: none;
  }}
  .outline.open {{ display: block; }}
  .outline h3 {{ margin: 0 0 10px; font-size: 11px; text-transform: uppercase; letter-spacing: 0.08em; color: var(--muted); }}
  .outline-item {{
    display: block;
    width: 100%;
    text-align: left;
    background: transparent;
    border: 0;
    color: var(--text);
    padding: 5px 6px;
    border-radius: 6px;
    font-size: 12px;
    cursor: pointer;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }}
  .outline-item:hover {{ background: rgba(34, 211, 238, 0.12); color: var(--cyan); }}
  .stage {{ flex: 1; min-width: 0; min-height: 0; position: relative; overflow: auto; }}
  #app-frame {{ width: 100%; height: 100%; border: 0; display: block; background: #fff; }}
  .doc-wrap {{ max-width: 880px; margin: 0 auto; padding: 28px 24px 64px; line-height: 1.65; font-size: 15px; }}
  .doc-wrap h1, .doc-wrap h2, .doc-wrap h3 {{ color: #fff; margin-top: 1.5em; margin-bottom: 0.5em; line-height: 1.25; }}
  .doc-wrap h1 {{ font-size: 28px; border-bottom: 1px solid var(--border); padding-bottom: 8px; }}
  .doc-wrap h2 {{ font-size: 21px; }}
  .doc-wrap h3 {{ font-size: 17px; }}
  .doc-wrap pre {{
    background: #0d1117;
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 14px;
    overflow-x: auto;
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    font-size: 12.5px;
    line-height: 1.5;
  }}
  .doc-wrap code {{
    background: rgba(148, 163, 184, 0.14);
    padding: 2px 5px;
    border-radius: 4px;
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    font-size: 0.9em;
  }}
  .doc-wrap pre code {{ background: transparent; padding: 0; }}
  .doc-wrap blockquote {{ border-left: 3px solid var(--cyan); margin: 12px 0; padding: 4px 14px; color: var(--muted); }}
  .doc-wrap a {{ color: var(--cyan); }}
  .doc-wrap hr {{ border: 0; border-top: 1px solid var(--border); margin: 22px 0; }}
  .doc-wrap .md-table-wrap {{ overflow-x: auto; margin: 18px 0; border: 1px solid #263248; border-radius: 10px; background: #0d1320; box-shadow: 0 2px 10px rgba(0,0,0,0.22); }}
  .doc-wrap table {{ width: 100%; border-collapse: collapse; font-size: 13.5px; line-height: 1.55; }}
  .doc-wrap th, .doc-wrap td {{ padding: 10px 14px; border-bottom: 1px solid #1e293b; border-right: 1px solid rgba(38,50,72,0.55); text-align: left; vertical-align: top; }}
  .doc-wrap th:last-child, .doc-wrap td:last-child {{ border-right: 0; }}
  .doc-wrap tbody tr:last-child td {{ border-bottom: 0; }}
  .doc-wrap th {{ background: #141e33; color: #f8fafc; font-weight: 600; font-size: 12.5px; letter-spacing: 0.02em; white-space: nowrap; }}
  .doc-wrap tbody tr:nth-child(even) td {{ background: rgba(148, 163, 184, 0.035); }}
  .doc-wrap tbody tr:hover td {{ background: rgba(56, 189, 248, 0.06); }}
  .doc-wrap ol, .doc-wrap ul {{ padding-left: 22px; margin: 10px 0; }}
  .doc-wrap li {{ margin: 4px 0; }}
  .doc-wrap li.task-item {{ list-style: none; margin-left: -18px; display: flex; align-items: flex-start; gap: 8px; }}
  .doc-wrap li.task-item input {{ margin-top: 4px; accent-color: var(--cyan); }}
  .doc-wrap img {{ max-width: 100%; border-radius: 8px; border: 1px solid var(--border); margin: 10px 0; }}
  .doc-wrap del {{ color: var(--muted); text-decoration: line-through; }}
  .code-view {{
    margin: 0;
    padding: 18px 20px;
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    font-size: 12.5px;
    line-height: 1.55;
    white-space: pre;
    overflow: auto;
    color: #dbeafe;
  }}
  .code-view .src-line {{ display: block; min-height: 1.55em; }}
  .restore-bar {{
    position: fixed;
    top: 8px;
    right: 10px;
    z-index: 40;
    display: none;
    background: rgba(16, 22, 36, 0.9);
    border: 1px solid var(--border);
    color: var(--text);
    padding: 4px 9px;
    border-radius: 999px;
    font-size: 11px;
    cursor: pointer;
  }}
  .restore-bar.visible {{ display: block; }}
  @keyframes ccFlashEdit {{
    0% {{ background-color: rgba(56, 189, 248, 0.32); box-shadow: 0 0 0 3px rgba(56, 189, 248, 0.25); }}
    100% {{ background-color: transparent; box-shadow: 0 0 0 0 rgba(56, 189, 248, 0); }}
  }}
  .flash-highlight {{ animation: ccFlashEdit 1.6s ease-out; border-radius: 6px; }}
  .spotlight-highlight {{
    background-color: rgba(34, 211, 238, 0.16) !important;
    border-left: 3px solid #22d3ee !important;
    padding-left: 10px;
    border-radius: 4px;
    box-shadow: 0 0 0 1px rgba(34, 211, 238, 0.28);
  }}
  #spotlight-banner {{
    display: none;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    padding: 6px 14px;
    background: #0c2233;
    border-bottom: 1px solid rgba(34, 211, 238, 0.45);
    color: #cffafe;
    font-size: 12px;
    flex-shrink: 0;
  }}
  #spotlight-banner.visible {{ display: flex; }}
  #spotlight-banner .sp-text {{ overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }}
  #spotlight-banner .sp-actions {{ display: flex; align-items: center; gap: 6px; flex-shrink: 0; }}
  .doc-wrap .math-block {{
    margin: 14px 0; padding: 10px 14px; overflow-x: auto; text-align: center;
    background: rgba(15, 23, 42, 0.65); border: 1px solid #1e293b; border-radius: 8px;
  }}
  .doc-wrap .math-inline {{ padding: 0 1px; }}
  .doc-wrap .katex {{ font-size: 1.05em; color: #f1f5f9; }}
  .btn:disabled {{ opacity: 0.4; cursor: not-allowed; }}
  .diff-modal {{
    position: fixed; inset: 0; z-index: 90; display: none;
    background: rgba(2, 6, 23, 0.78); align-items: center; justify-content: center; padding: 20px;
  }}
  .diff-modal.open {{ display: flex; }}
  .diff-card {{
    width: min(1040px, 95vw); max-height: 86vh; display: flex; flex-direction: column;
    background: #0f172a; border: 1px solid #334155; border-radius: 10px; overflow: hidden;
    box-shadow: 0 24px 60px rgba(0,0,0,0.65);
  }}
  .diff-head {{
    display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap;
    padding: 10px 14px; background: #141e33; border-bottom: 1px solid #263248; font-size: 12px;
  }}
  .diff-body {{
    flex: 1; overflow: auto; padding: 12px 14px; margin: 0;
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12px; line-height: 1.5;
    white-space: pre; background: #090e1a;
  }}
  .dl-add {{ color: #86efac; background: rgba(34, 197, 94, 0.14); display: block; padding: 0 6px; }}
  .dl-del {{ color: #fca5a5; background: rgba(239, 68, 68, 0.15); display: block; padding: 0 6px; }}
  .dl-hunk {{ color: #7dd3fc; background: rgba(56, 189, 248, 0.10); display: block; padding: 2px 6px; margin-top: 4px; font-weight: 600; }}
  .dl-ctx {{ color: #cbd5e1; display: block; padding: 0 6px; }}
</style>
<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/katex.min.css" crossorigin="anonymous">
<script defer src="https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/katex.min.js" crossorigin="anonymous" onload="if(window._ccRerenderOnKatex)window._ccRerenderOnKatex()"></script>
</head>
<body>
<div class="shell">
  <div class="topbar" id="topbar">
    <div class="left">
      {back_btn}
      <span class="title" id="canvas-title">{_html.escape(title)}</span>
      <span class="pill" id="type-pill">{_html.escape(atype.upper())}</span>
      <span class="pill" id="hash-pill">#{_html.escape(chash[:8])}</span>
      <span class="pill" id="tok-pill" title="Estimated token count">~{max(1, round(len(body or '') / (3.2 if atype in ('html', 'code') else 4.0))):,} tok</span>
      {"" if readonly else '<button class="btn" id="undo-btn" title="Undo to previous version (Ctrl+Z)" disabled>↶</button><button class="btn" id="redo-btn" title="Redo to newer version (Ctrl+Y)" disabled>↷</button><button class="btn" id="diff-btn" title="View unified diff &amp; export .patch">Diff</button><select id="ver-select" class="btn" style="padding:3px 6px;max-width:340px;" title="Canvas Version History"><option value="">v1</option></select><button class="btn" id="fork-ver-btn" title="Create a new canvas from the currently selected version">Fork</button>'}
      <button class="btn" id="move-spotlight-btn" style="display:none;border-color:rgba(34,211,238,0.55);color:#67e8f9;" title="Scroll to highlighted spotlight / recent changes">📍 Move to Spotlight</button>
      {ro_badge}
    </div>
    <div class="right">
      {source_chat_btn}
      {sbs_btn}
      {outline_btn}
      <button class="btn active" id="mode-render-btn">{"Live App" if atype == "html" else "Rendered"}</button>
      <button class="btn" id="mode-source-btn">Source</button>
      <a class="btn" href="{_html.escape(raw_src)}" target="_blank" rel="noopener noreferrer">Raw</a>
      <button class="btn" id="download-btn">Download</button>
      {"" if readonly else '<button class="btn" id="open-folder-btn" title="Reveal backing file in Explorer">Open Folder</button>'}
      <button class="btn" id="copy-url-btn" title="Copy public read-only share link">Share</button>
      <button class="btn" id="hide-bar-btn" title="Full viewport">Hide Bar</button>
    </div>
  </div>
  <div id="spotlight-banner">
    <span class="sp-text" id="spotlight-text"></span>
    <span class="sp-actions">
      <button class="btn" id="spotlight-jump-btn" style="padding:2px 8px;">Move to Spotlight</button>
      <button class="btn" id="spotlight-clear-btn" style="padding:2px 8px;">✕ Clear</button>
    </span>
  </div>
  <div class="workspace">
    <aside class="chat-pane" id="chat-pane">
      <div class="chat-pane-head">
        <span id="chat-pane-title" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">Source Chat</span>
        <button class="btn" id="chat-pane-close" style="padding:2px 7px;">&times;</button>
      </div>
      <div class="chat-pane-body" id="chat-pane-body"><div style="font-size:12px;color:#8b9bb4;">Loading source chat...</div></div>
    </aside>
    <aside class="outline" id="outline-pane">
      <h3>Outline</h3>
      <div id="outline-list"></div>
    </aside>
    <div class="stage" id="stage"></div>
  </div>
</div>
<button class="restore-bar" id="restore-bar-btn">Show Harness Bar</button>
<div class="diff-modal" id="diff-modal">
  <div class="diff-card">
    <div class="diff-head">
      <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
        <strong>Unified Diff</strong>
        <select id="diff-from-sel" class="btn" style="padding:2px 6px;"></select>
        <span style="color:#94a3b8;">→</span>
        <select id="diff-to-sel" class="btn" style="padding:2px 6px;"></select>
        <span id="diff-stats" style="color:#94a3b8;font-size:11px;"></span>
      </div>
      <div style="display:flex;align-items:center;gap:6px;">
        <button class="btn" id="diff-copy-btn">Copy .patch</button>
        <button class="btn" id="diff-dl-btn">Download .patch</button>
        <button class="btn" id="diff-close-btn">✕</button>
      </div>
    </div>
    <div class="diff-body" id="diff-body">Loading diff...</div>
  </div>
</div>

<script>
const STATE = {initial_payload};
let viewMode = (STATE.type === "code" || STATE.type === "text") ? "source" : "render";

function escHtml(s) {{
  return String(s || "").replace(/[&<>"']/g, c => ({{ "&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;" }}[c]));
}}

function renderMarkdown(md) {{
  const lines = String(md || "").replace(/\\r\\n/g, "\\n").split("\\n");
  let out = [];
  let inCode = false;
  let codeBuf = [];
  let listTag = "";

  const flushList = () => {{ if (listTag) {{ out.push("</" + listTag + ">"); listTag = ""; }} }};
  const mathSlots = [];
  const stashMath = (tex, displayMode) => {{
    const idx = mathSlots.length;
    mathSlots.push({{ tex, displayMode }});
    return `@@CCMATH_${{idx}}@@`;
  }};
  const renderMathHtml = (tex, displayMode) => {{
    if (window.katex && typeof window.katex.renderToString === "function") {{
      try {{
        return window.katex.renderToString(tex, {{ displayMode, throwOnError: false, strict: false }});
      }} catch (_) {{}}
    }}
    return displayMode
      ? `<pre><code>${{escHtml(tex)}}</code></pre>`
      : `<code class="math-inline">${{escHtml(tex)}}</code>`;
  }};
  const protectInlineMath = (s) => {{
    // Protect inline code spans first so `$` inside backticks is never parsed as math
    const codeSpans = [];
    let t = String(s || "").replace(/`([^`]+)`/g, (m) => {{
      const k = codeSpans.length;
      codeSpans.push(m);
      return `@@CCCODE_${{k}}@@`;
    }});
    t = t.replace(/\\\\\\((.+?)\\\\\\)/g, (_, tex) => stashMath(tex, false));
    t = t.replace(/\\$\\$([\\s\\S]+?)\\$\\$/g, (_, tex) => stashMath(tex.trim(), true));
    t = t.replace(/(?<![\\\\$\\w])\\$(?!\\s)([^$\\n]+?)(?<!\\s)\\$(?![\\d\\w$])/g, (_, tex) => stashMath(tex, false));
    return t.replace(/@@CCCODE_(\\d+)@@/g, (_, k) => codeSpans[Number(k)]);
  }};
  const inlineFmt = (s) => escHtml(protectInlineMath(s))
    .replace(/!\\[([^\\]]*)\\]\\((https?:\\/\\/[^)]+)\\)/g, '<img src="$2" alt="$1" loading="lazy">')
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\\*\\*([^*]+)\\*\\*/g, "<strong>$1</strong>")
    .replace(/~~([^~]+)~~/g, "<del>$1</del>")
    .replace(/(^|[^*])\\*([^*\\n]+)\\*(?!\\*)/g, "$1<em>$2</em>")
    .replace(/\\[([^\\]]+)\\]\\((https?:\\/\\/[^)]+)\\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>')
    .replace(/(^|[\\s(>])(https?:\\/\\/[^\\s<)]+)/g, '$1<a href="$2" target="_blank" rel="noopener">$2</a>')
    .replace(/@@CCMATH_(\\d+)@@/g, (_, k) => {{
      const m = mathSlots[Number(k)];
      if (!m) return "";
      const rendered = renderMathHtml(m.tex, m.displayMode);
      return m.displayMode ? `<div class="math-block">${{rendered}}</div>` : `<span class="math-inline">${{rendered}}</span>`;
    }});

  const splitTableRow = (row) => {{
    let r = row.trim();
    if (r.startsWith("|")) r = r.slice(1);
    if (r.endsWith("|") && !r.endsWith("\\\\|")) r = r.slice(0, -1);
    return r.split(/(?<!\\\\)\\|/).map(c => c.replace(/\\\\\\|/g, "|").trim());
  }};
  const isTableSep = (row) => {{
    const t = row.trim();
    if (!t.includes("|")) return false;
    const cells = splitTableRow(t);
    return cells.length > 0 && cells.every(c => /^:?-{{2,}}:?$/.test(c));
  }};
  const getAlign = (cell) => {{
    const c = cell.trim();
    if (c.startsWith(":") && c.endsWith(":")) return "center";
    if (c.endsWith(":")) return "right";
    return "left";
  }};
  const nextNonBlank = (startIdx) => {{
    let j = startIdx;
    while (j < lines.length && !lines[j].trim()) j++;
    return j;
  }};

  for (let i = 0; i < lines.length; i++) {{
    const line = lines[i];
    const trimmed = line.trim();
    if (trimmed.startsWith("```")) {{
      flushList();
      if (!inCode) {{ inCode = true; codeBuf = []; window._ccCodeStart = i + 1; }}
      else {{
        inCode = false;
        out.push(`<pre data-line="${{window._ccCodeStart || (i+1)}}"><code>` + escHtml(codeBuf.join("\\n")) + "</code></pre>");
      }}
      continue;
    }}
    if (inCode) {{ codeBuf.push(line); continue; }}
    // Multi-line display math blocks: $$ ... $$ or \\[ ... \\]
    if (trimmed === "$$" || trimmed === "\\\\[") {{
      flushList();
      const closeTok = trimmed === "$$" ? "$$" : "\\\\]";
      const startLn = i + 1;
      const buf = [];
      while (i + 1 < lines.length && lines[i + 1].trim() !== closeTok) {{
        i += 1;
        buf.push(lines[i]);
      }}
      if (i + 1 < lines.length) i += 1;
      out.push(`<div class="math-block" data-line="${{startLn}}">${{renderMathHtml(buf.join("\\n").trim(), true)}}</div>`);
      continue;
    }}
    if ((trimmed.startsWith("$$") && trimmed.endsWith("$$") && trimmed.length > 4) || (trimmed.startsWith("\\\\[") && trimmed.endsWith("\\\\]") && trimmed.length > 4)) {{
      flushList();
      const tex = trimmed.slice(2, -2).trim();
      out.push(`<div class="math-block" data-line="${{i+1}}">${{renderMathHtml(tex, true)}}</div>`);
      continue;
    }}
    if (/^(\\*{{3,}}|-{{3,}}|_{{3,}})$/.test(trimmed)) {{
      flushList();
      out.push(`<hr data-line="${{i+1}}">`);
      continue;
    }}
    const sepIdx = trimmed.includes("|") ? nextNonBlank(i + 1) : -1;
    if (sepIdx > i && sepIdx < lines.length && isTableSep(lines[sepIdx])) {{
      flushList();
      const headers = splitTableRow(trimmed);
      const aligns = splitTableRow(lines[sepIdx]).map(getAlign);
      let tbl = `<div class="md-table-wrap" data-line="${{i+1}}"><table><thead><tr>`;
      headers.forEach((h, idx) => {{
        const al = aligns[idx] || "left";
        const style = al !== "left" ? ` style="text-align:${{al}}"` : "";
        tbl += `<th${{style}}>${{inlineFmt(h)}}</th>`;
      }});
      tbl += "</tr></thead><tbody>";
      i = sepIdx;
      while (true) {{
        const nextIdx = nextNonBlank(i + 1);
        if (nextIdx >= lines.length) break;
        const nt = lines[nextIdx].trim();
        if (!nt.includes("|") || !nt.startsWith("|")) {{
          if (nextIdx === i + 1 && nt.includes("|") && !/^#/.test(nt)) {{
          }} else {{
            break;
          }}
        }}
        i = nextIdx;
        const rowCells = splitTableRow(lines[i]);
        tbl += `<tr data-line="${{i+1}}">`;
        headers.forEach((_, idx) => {{
          const al = aligns[idx] || "left";
          const style = al !== "left" ? ` style="text-align:${{al}}"` : "";
          tbl += `<td${{style}}>${{inlineFmt(rowCells[idx] !== undefined ? rowCells[idx] : "")}}</td>`;
        }});
        tbl += "</tr>";
      }}
      tbl += "</tbody></table></div>";
      out.push(tbl);
      continue;
    }}
    const hm = line.match(/^(#{{1,6}})\\s+(.*)$/);
    if (hm) {{
      flushList();
      const lvl = hm[1].length;
      out.push(`<h${{lvl}} data-line="${{i+1}}">${{inlineFmt(hm[2])}}</h${{lvl}}>`);
      continue;
    }}
    const tm = line.match(/^\\s*[-*]\\s+\\[([ xX])\\]\\s+(.*)$/);
    if (tm) {{
      if (listTag !== "ul") {{ flushList(); out.push("<ul>"); listTag = "ul"; }}
      const chk = tm[1].toLowerCase() === "x" ? " checked" : "";
      out.push(`<li class="task-item" data-line="${{i+1}}"><input type="checkbox" disabled${{chk}}><span>${{inlineFmt(tm[2])}}</span></li>`);
      continue;
    }}
    const lm = line.match(/^\\s*[-*]\\s+(.*)$/);
    if (lm) {{
      if (listTag !== "ul") {{ flushList(); out.push("<ul>"); listTag = "ul"; }}
      out.push(`<li data-line="${{i+1}}">${{inlineFmt(lm[1])}}</li>`);
      continue;
    }}
    const om = line.match(/^\\s*\\d+\\.\\s+(.*)$/);
    if (om) {{
      if (listTag !== "ol") {{ flushList(); out.push("<ol>"); listTag = "ol"; }}
      out.push(`<li data-line="${{i+1}}">${{inlineFmt(om[1])}}</li>`);
      continue;
    }}
    flushList();
    if (trimmed.startsWith(">")) {{
      out.push(`<blockquote data-line="${{i+1}}">${{inlineFmt(line.replace(/^\\s*>\\s?/, ""))}}</blockquote>`);
    }} else if (trimmed) {{
      out.push(`<p data-line="${{i+1}}">${{inlineFmt(line)}}</p>`);
    }}
  }}
  flushList();
  if (inCode) out.push("<pre><code>" + escHtml(codeBuf.join("\\n")) + "</code></pre>");
  return '<div class="doc-wrap">' + out.join("\\n") + "</div>";
}}

function _renderSourceLines(text) {{
  const lines = String(text || "").replace(/\\r\\n/g, "\\n").split("\\n");
  return '<pre class="code-view">' + lines.map((ln, idx) => `<span class="src-line" data-line="${{idx + 1}}">${{escHtml(ln)}}</span>`).join("") + "</pre>";
}}

function renderStage(flashLine = 0, flashText = "") {{
  const stage = document.getElementById("stage");
  document.getElementById("mode-render-btn").classList.toggle("active", viewMode === "render");
  document.getElementById("mode-source-btn").classList.toggle("active", viewMode === "source");
  if (viewMode === "source") {{
    stage.innerHTML = _renderSourceLines(STATE.content);
    return;
  }}
  if (STATE.type === "html") {{
    let bust = (STATE.raw_src.includes("?") ? "&" : "?") + "v=" + encodeURIComponent(STATE.content_hash);
    if (flashLine > 0) bust += "&flash_line=" + encodeURIComponent(String(flashLine));
    if (flashText) bust += "&flash_text=" + encodeURIComponent(String(flashText));
    stage.innerHTML = `<iframe id="app-frame" src="${{escHtml(STATE.raw_src + bust)}}" sandbox="allow-scripts allow-forms allow-modals allow-popups allow-downloads"></iframe>`;
    return;
  }}
  if (STATE.type === "markdown") {{
    stage.innerHTML = renderMarkdown(STATE.content);
    return;
  }}
  stage.innerHTML = _renderSourceLines(STATE.content);
}}

document.getElementById("mode-render-btn").addEventListener("click", () => {{ viewMode = "render"; renderStage(); if (_activeSpotlight) _applySpotlight(_activeSpotlight, false); }});
document.getElementById("mode-source-btn").addEventListener("click", () => {{ viewMode = "source"; renderStage(); if (_activeSpotlight) _applySpotlight(_activeSpotlight, false); }});

document.getElementById("download-btn").addEventListener("click", () => {{
  const blob = new Blob([STATE.content], {{ type: "text/plain;charset=utf-8" }});
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = STATE.download_name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}});

const shareBtn = document.getElementById("copy-url-btn");
if (shareBtn) {{
  shareBtn.addEventListener("click", async () => {{
    const orig = "Share";
    if (STATE.readonly) {{
      try {{
        await navigator.clipboard.writeText(location.href);
        shareBtn.textContent = "Copied link!";
      }} catch {{
        shareBtn.textContent = "Copy failed";
      }}
      setTimeout(() => {{ shareBtn.textContent = orig; }}, 2200);
      return;
    }}
    shareBtn.textContent = "Sharing...";
    try {{
      const res = await fetch("/api/app/" + encodeURIComponent(STATE.id) + "/share-link", {{
        method: "POST",
        headers: {{ "Content-Type": "application/json" }},
        body: "{{}}"
      }});
      const data = await res.json();
      if (!res.ok || !data || !data.share_url) {{
        throw new Error((data && (data.error || data.detail)) || "Failed to create share link");
      }}
      try {{
        await navigator.clipboard.writeText(data.share_url);
      }} catch {{
        prompt("Copy this share link:", data.share_url);
      }}
      if (data.tunnel_detected) {{
        shareBtn.textContent = "Copied share link";
        shareBtn.title = "Copied public read-only link: " + data.share_url;
      }} else {{
        shareBtn.textContent = "Copied (local-only)";
        shareBtn.title = "No tunnel detected — link is local-only until ngrok/tunnel starts: " + data.share_url;
      }}
    }} catch (err) {{
      shareBtn.textContent = "Share failed";
      shareBtn.title = String(err && err.message || err);
    }}
    setTimeout(() => {{ shareBtn.textContent = orig; }}, 2600);
  }});
}}

const openFolderBtn = document.getElementById("open-folder-btn");
if (openFolderBtn) {{
  openFolderBtn.addEventListener("click", async () => {{
    const orig = "Open Folder";
    openFolderBtn.textContent = "Opening...";
    try {{
      const res = await fetch("/api/app/" + encodeURIComponent(STATE.id) + "/open-folder", {{
        method: "POST",
        headers: {{ "Content-Type": "application/json" }},
        body: "{{}}"
      }});
      const data = await res.json();
      if (res.ok && data && data.ok) {{
        openFolderBtn.textContent = "Opened!";
        openFolderBtn.title = data.path || "Opened in file explorer";
      }} else {{
        openFolderBtn.textContent = "No local file";
        openFolderBtn.title = (data && (data.error || data.detail)) || "No backing local file found.";
      }}
    }} catch (err) {{
      openFolderBtn.textContent = "Failed";
      openFolderBtn.title = String(err && err.message || err);
    }}
    setTimeout(() => {{ openFolderBtn.textContent = orig; }}, 2200);
  }});
}}

document.getElementById("hide-bar-btn").addEventListener("click", () => {{
  document.getElementById("topbar").classList.add("hidden");
  document.getElementById("restore-bar-btn").classList.add("visible");
}});
document.getElementById("restore-bar-btn").addEventListener("click", () => {{
  document.getElementById("topbar").classList.remove("hidden");
  document.getElementById("restore-bar-btn").classList.remove("visible");
}});

const outlineBtn = document.getElementById("outline-btn");
if (outlineBtn) {{
  outlineBtn.addEventListener("click", async () => {{
    const pane = document.getElementById("outline-pane");
    pane.classList.toggle("open");
    if (!pane.classList.contains("open")) return;
    try {{
      const res = await fetch("/api/canvas/" + encodeURIComponent(STATE.id) + "/outline");
      const data = await res.json();
      const nodes = data.nodes || [];
      const list = document.getElementById("outline-list");
      list.innerHTML = nodes.map(n => `
        <button class="outline-item" data-line="${{Number(n.start_line) || 0}}" style="padding-left:${{6 + Math.max(0, (Number(n.level) || 1) - 1) * 10}}px;">
          ${{escHtml(n.title || n.node_id)}}
        </button>
      `).join("") || '<div style="font-size:12px;color:#8b9bb4;">No outline headings found.</div>';
      list.querySelectorAll(".outline-item").forEach(b => {{
        b.addEventListener("click", () => {{
          const ln = b.getAttribute("data-line");
          const target = document.querySelector(`[data-line="${{ln}}"]`);
          if (target) target.scrollIntoView({{ behavior: "smooth", block: "start" }});
        }});
      }});
    }} catch {{}}
  }});
}}

function _firstChangedHint(oldText, newText) {{
  const a = String(oldText || "").replace(/\\r\\n/g, "\\n").split("\\n");
  const b = String(newText || "").replace(/\\r\\n/g, "\\n").split("\\n");
  const n = Math.max(a.length, b.length);
  let line = 0;
  for (let i = 0; i < n; i++) {{
    if (a[i] !== b[i]) {{
      line = i + 1;
      break;
    }}
  }}
  let text = "";
  if (line > 0) {{
    const end = Math.min(b.length, line + 14);
    for (let j = line - 1; j < end; j++) {{
      const stripped = String(b[j] || "").replace(/<[^>]+>/g, " ").replace(/\\s+/g, " ").trim();
      if (stripped.length >= 4 && !/^[\\{{\\}}\\[\\]();,.:=\\-+*/]+$/.test(stripped)) {{
        text = stripped.slice(0, 80);
        break;
      }}
    }}
  }}
  return {{ line, text }};
}}

function _scrollToAndFlashLine(lineNo) {{
  if (!lineNo || lineNo <= 0) return;
  const nodes = Array.from(document.querySelectorAll("#stage [data-line]"));
  if (!nodes.length) return;
  let best = nodes[0];
  for (const el of nodes) {{
    const ln = Number(el.getAttribute("data-line") || 0);
    if (ln <= lineNo) best = el;
    else break;
  }}
  best.scrollIntoView({{ behavior: "smooth", block: "center" }});
  best.classList.remove("flash-highlight");
  void best.offsetWidth;
  best.classList.add("flash-highlight");
  best.addEventListener("animationend", () => best.classList.remove("flash-highlight"), {{ once: true }});
}}

let _lastSpotlightSeq = 0;
let _activeSpotlight = null;
let _spotlightHunks = [];
let _spotlightHunkIdx = 0;

function _computeChangedLines(prevText, nextText) {{
  const a = String(prevText || "").replace(/\\r\\n/g, "\\n").split("\\n");
  const b = String(nextText || "").replace(/\\r\\n/g, "\\n").split("\\n");
  const out = [];
  let i = 0, j = 0;
  while (j < b.length) {{
    if (i < a.length && a[i] === b[j]) {{
      i++; j++;
      continue;
    }}
    let matchA = -1, matchB = -1;
    const look = 40;
    for (let db = 0; db < look && (j + db) < b.length; db++) {{
      for (let da = 0; da < look && (i + da) < a.length; da++) {{
        if (a[i + da] === b[j + db] && b[j + db].trim() !== "") {{
          if (matchB < 0 || (da + db) < (matchA - i + matchB - j)) {{
            matchA = i + da;
            matchB = j + db;
          }}
        }}
      }}
      if (matchB >= 0 && db > 4) break;
    }}
    if (matchB >= 0) {{
      for (let k = j; k < matchB; k++) out.push(k + 1);
      i = matchA;
      j = matchB;
    }} else {{
      out.push(j + 1);
      j++;
      if (i < a.length) i++;
    }}
  }}
  return out;
}}

function _syncSpotlightButtons() {{
  const topBtn = document.getElementById("move-spotlight-btn");
  const banBtn = document.getElementById("spotlight-jump-btn");
  const active = Boolean(_activeSpotlight && _activeSpotlight.active);
  const label = (_spotlightHunks.length > 1)
    ? `📍 Move to Spotlight (${{_spotlightHunkIdx + 1}}/${{_spotlightHunks.length}})`
    : "📍 Move to Spotlight";
  const banLabel = (_spotlightHunks.length > 1)
    ? `Move to Spotlight (${{_spotlightHunkIdx + 1}}/${{_spotlightHunks.length}})`
    : "Move to Spotlight";
  if (topBtn) {{
    topBtn.style.display = active ? "inline-flex" : "none";
    topBtn.textContent = label;
  }}
  if (banBtn) banBtn.textContent = banLabel;
}}

function _clearSpotlightDom() {{
  document.querySelectorAll("#stage .spotlight-highlight").forEach(el => el.classList.remove("spotlight-highlight"));
  const banner = document.getElementById("spotlight-banner");
  if (banner) banner.classList.remove("visible");
  const topBtn = document.getElementById("move-spotlight-btn");
  if (topBtn) topBtn.style.display = "none";
  _spotlightHunks = [];
  _spotlightHunkIdx = 0;
}}

function _findSpotlightTargets(sp) {{
  const nodes = Array.from(document.querySelectorAll("#stage [data-line]"));
  if (!nodes.length) return [];
  if (Array.isArray(sp.lines) && sp.lines.length > 0) {{
    const lineNums = sp.lines.map(Number).filter(n => n > 0).sort((x, y) => x - y);
    const hits = new Set();
    for (const targetLn of lineNums) {{
      let best = null;
      for (let i = 0; i < nodes.length; i++) {{
        const ln = Number(nodes[i].getAttribute("data-line") || 0);
        if (ln <= targetLn) best = nodes[i];
        else break;
      }}
      if (best) hits.add(best);
    }}
    return nodes.filter(el => hits.has(el));
  }}
  const startLn = Number(sp.line || 0);
  const endLn = Math.max(startLn, Number(sp.end_line || startLn));
  if (startLn > 0) {{
    const hits = [];
    for (let i = 0; i < nodes.length; i++) {{
      const el = nodes[i];
      const ln = Number(el.getAttribute("data-line") || 0);
      const nextLn = (i + 1 < nodes.length) ? Number(nodes[i + 1].getAttribute("data-line") || ln) : ln;
      if (ln >= startLn && ln <= endLn) {{
        hits.push(el);
      }} else if (ln < startLn && nextLn > startLn) {{
        hits.push(el);
      }}
    }}
    if (!hits.length) {{
      let best = nodes[0];
      for (const el of nodes) {{
        if (Number(el.getAttribute("data-line") || 0) <= startLn) best = el;
        else break;
      }}
      hits.push(best);
    }}
    return hits;
  }}
  const q = String(sp.query || "").trim().toLowerCase();
  if (q) {{
    const hit = nodes.find(el => (el.textContent || "").toLowerCase().includes(q));
    if (hit) return [hit];
  }}
  return [];
}}

function _groupSpotlightHunks(targets) {{
  const allNodes = Array.from(document.querySelectorAll("#stage [data-line]"));
  const hunks = [];
  let lastIdx = -999;
  for (const el of targets) {{
    const idx = allNodes.indexOf(el);
    if (!hunks.length || idx > lastIdx + 1) {{
      hunks.push([el]);
    }} else {{
      hunks[hunks.length - 1].push(el);
    }}
    lastIdx = idx;
  }}
  return hunks;
}}

function _moveToSpotlight(advance = false) {{
  if (!_spotlightHunks.length) return;
  if (advance && _spotlightHunks.length > 1) {{
    _spotlightHunkIdx = (_spotlightHunkIdx + 1) % _spotlightHunks.length;
  }}
  const grp = _spotlightHunks[_spotlightHunkIdx] || _spotlightHunks[0];
  const first = grp[0];
  if (first) {{
    first.scrollIntoView({{ behavior: "smooth", block: "center" }});
    for (const el of grp) {{
      el.classList.remove("flash-highlight");
      void el.offsetWidth;
      el.classList.add("flash-highlight");
      el.addEventListener("animationend", () => el.classList.remove("flash-highlight"), {{ once: true }});
    }}
  }}
  _syncSpotlightButtons();
}}

function _applySpotlight(sp, shouldScroll = true) {{
  if (sp && sp.seq) _lastSpotlightSeq = sp.seq;
  _clearSpotlightDom();
  if (!sp || !sp.active) {{
    _activeSpotlight = null;
    return;
  }}
  _activeSpotlight = sp;
  const targets = _findSpotlightTargets(sp);
  if (targets.length) {{
    if (sp.highlight !== false) {{
      targets.forEach(el => el.classList.add("spotlight-highlight"));
    }}
    _spotlightHunks = _groupSpotlightHunks(targets);
    _spotlightHunkIdx = 0;
    if (shouldScroll) _moveToSpotlight(false);
  }}
  const banner = document.getElementById("spotlight-banner");
  const txt = document.getElementById("spotlight-text");
  if (banner && txt) {{
    let loc = "";
    if (_spotlightHunks.length > 1) {{
      loc = `${{_spotlightHunks.length}} changed section${{_spotlightHunks.length === 1 ? "" : "s"}}`;
    }} else if (Array.isArray(sp.lines) && sp.lines.length > 1) {{
      loc = `L${{sp.lines[0]}}–L${{sp.lines[sp.lines.length - 1]}}`;
    }} else if (sp.line > 0) {{
      loc = (sp.end_line && sp.end_line > sp.line ? `L${{sp.line}}–L${{sp.end_line}}` : `L${{sp.line}}`);
    }} else if (sp.query) {{
      loc = `“${{sp.query}}”`;
    }}
    const label = sp.note ? `${{loc ? loc + " · " : ""}}${{sp.note}}` : (loc ? `Focused at ${{loc}}` : "Focused section");
    txt.textContent = "📍 " + label;
    banner.classList.add("visible");
  }}
  _syncSpotlightButtons();
}}

document.getElementById("move-spotlight-btn")?.addEventListener("click", () => _moveToSpotlight(true));
document.getElementById("spotlight-jump-btn")?.addEventListener("click", () => _moveToSpotlight(true));
document.getElementById("spotlight-clear-btn")?.addEventListener("click", async () => {{
  _clearSpotlightDom();
  _activeSpotlight = null;
  try {{
    await fetch("/api/app/" + encodeURIComponent(STATE.id) + "/focus", {{
      method: "POST",
      headers: {{ "Content-Type": "application/json" }},
      body: JSON.stringify({{ clear: true }}),
    }});
  }} catch (_) {{}}
}});

window._ccRerenderOnKatex = () => {{
  if (STATE.type === "markdown" && viewMode === "render") {{
    renderStage();
    if (_activeSpotlight) _applySpotlight(_activeSpotlight, false);
  }}
}};

// Live-reload poller: picks up MCP save_canvas / patch_canvas_node edits automatically
async function pollLiveUpdate(skipVersionRefresh = false) {{
  if (document.hidden) return;
  try {{
    const res = await fetch(STATE.meta_src, {{ cache: "no-store" }});
    if (!res.ok) return;
    const meta = await res.json();
    let appliedSpotlight = false;
    if (meta.content_hash && meta.content_hash !== STATE.content_hash) {{
      const prevContent = STATE.content;
      const rawRes = await fetch(STATE.raw_src + (STATE.raw_src.includes("?") ? "&" : "?") + "v=" + encodeURIComponent(meta.content_hash), {{ cache: "no-store" }});
      if (rawRes.ok) {{
        const nextContent = await rawRes.text();
        const changed = _firstChangedHint(prevContent, nextContent);
        const changedLines = _computeChangedLines(prevContent, nextContent);
        STATE.content = nextContent;
        STATE.content_hash = meta.content_hash;
        if (meta.title) {{
          STATE.title = meta.title;
          document.getElementById("canvas-title").textContent = meta.title;
        }}
        document.getElementById("hash-pill").textContent = "#" + meta.content_hash.slice(0, 8);
        const tokPill = document.getElementById("tok-pill");
        if (tokPill) {{
          const div = (STATE.type === "html" || STATE.type === "code") ? 3.2 : 4.0;
          const est = Math.max(1, Math.round((nextContent || "").length / div));
          tokPill.textContent = "~" + est.toLocaleString() + " tok";
        }}
        const pill = document.getElementById("live-pill");
        if (pill) {{
          pill.textContent = changedLines.length > 0 ? `Updated (${{changedLines.length}}L)` : (changed.line > 0 ? `Updated L${{changed.line}}` : "Updated Live");
          setTimeout(() => {{ pill.textContent = "Live Reload"; }}, 2400);
        }}
        renderStage(changed.line, changed.text);
        if (meta.spotlight && meta.spotlight.seq && meta.spotlight.seq !== _lastSpotlightSeq) {{
          _applySpotlight(meta.spotlight, true);
          appliedSpotlight = true;
        }} else if (changedLines.length > 0 && (viewMode === "source" || (STATE.type === "markdown" && viewMode === "render") || STATE.type === "code" || STATE.type === "text")) {{
          _applySpotlight({{
            seq: _lastSpotlightSeq,
            active: true,
            lines: changedLines,
            note: `Updated (${{changedLines.length}} changed line${{changedLines.length === 1 ? "" : "s"}})`,
            highlight: true,
          }}, true);
          appliedSpotlight = true;
        }}
        if (!skipVersionRefresh) loadVersions();
      }}
    }}
    if (!appliedSpotlight && meta.spotlight && meta.spotlight.seq && meta.spotlight.seq !== _lastSpotlightSeq) {{
      _applySpotlight(meta.spotlight, true);
    }}
  }} catch {{}}
}}
setInterval(pollLiveUpdate, 1500);

const UNDO_STATE = {{ versions: [], idx: 0 }};
function _syncUndoRedoButtons() {{
  const uBtn = document.getElementById("undo-btn");
  const rBtn = document.getElementById("redo-btn");
  if (uBtn) uBtn.disabled = UNDO_STATE.idx >= UNDO_STATE.versions.length - 1;
  if (rBtn) rBtn.disabled = UNDO_STATE.idx <= 0;
  const sel = document.getElementById("ver-select");
  if (sel && UNDO_STATE.versions[UNDO_STATE.idx]) {{
    sel.value = String(UNDO_STATE.versions[UNDO_STATE.idx].version_num ?? "");
  }}
}}

async function _stepVersion(newIdx) {{
  if (newIdx < 0 || newIdx >= UNDO_STATE.versions.length) return;
  const v = UNDO_STATE.versions[newIdx];
  const vnum = v && v.version_num;
  if (!vnum) return;
  const res = await fetch("/api/app/" + encodeURIComponent(STATE.id) + "/restore/" + encodeURIComponent(vnum), {{ method: "POST" }});
  if (res.ok) {{
    UNDO_STATE.idx = newIdx;
    _syncUndoRedoButtons();
    await pollLiveUpdate(true);
  }}
}}

function _fmtEditorAgent(ag) {{
  const s = String(ag || "").trim();
  if (!s) return "";
  const low = s.toLowerCase();
  if (low.includes("claude")) return "Claude";
  if (low.includes("gemini")) return "Gemini";
  if (low.includes("chatgpt") || low.includes("openai") || low.includes("gpt")) return "ChatGPT";
  if (low.includes("antigravity")) return "Antigravity";
  if (low === "user") return "You";
  return s.slice(0, 20);
}}

function _fmtVersionLabel(v) {{
  const hashShort = String(v.content_hash || "").slice(0, 6);
  const agent = _fmtEditorAgent(v.editor_agent);
  const ctitle = String(v.editor_chat_title || "").trim();
  const rawNote = String(v.note || "").trim();
  const cleanNote = /^patch_canvas_node\\s*\\(/i.test(rawNote) ? "edited" : rawNote;
  const parts = [`v${{v.version_num}}`];
  if (agent) parts.push(agent);
  if (ctitle) {{
    parts.push(`"${{ctitle.length > 26 ? ctitle.slice(0, 25) + "…" : ctitle}}"`);
  }} else if (!agent) {{
    parts.push(`#${{hashShort}}`);
  }}
  if (cleanNote && (cleanNote !== "edited" || !agent)) {{
    parts.push(cleanNote);
  }}
  return parts.join(" · ");
}}

async function loadVersions() {{
  const sel = document.getElementById("ver-select");
  if (!sel || STATE.readonly) return;
  try {{
    const res = await fetch("/api/app/" + encodeURIComponent(STATE.id) + "/versions", {{ cache: "no-store" }});
    if (!res.ok) return;
    const data = await res.json();
    const vers = data.versions || [];
    if (!vers.length) return;
    UNDO_STATE.versions = vers;
    UNDO_STATE.idx = 0;
    sel.innerHTML = "";
    vers.forEach((v, idx) => {{
      const opt = document.createElement("option");
      opt.value = String(v.version_num ?? "");
      if (idx === 0) opt.selected = true;
      opt.textContent = _fmtVersionLabel(v);
      const tipParts = [`v${{v.version_num}}`, `#${{String(v.content_hash || "").slice(0, 8)}}`];
      if (v.editor_agent) tipParts.push(`editor: ${{v.editor_agent}}`);
      if (v.editor_chat_title) tipParts.push(`chat: ${{v.editor_chat_title}}`);
      if (v.note) tipParts.push(v.note);
      if (v.created) tipParts.push(v.created);
      opt.title = tipParts.join(" · ");
      sel.appendChild(opt);
    }});
    _syncUndoRedoButtons();
  }} catch {{}}
}}
const undoBtn = document.getElementById("undo-btn");
const redoBtn = document.getElementById("redo-btn");
if (undoBtn) undoBtn.addEventListener("click", () => _stepVersion(UNDO_STATE.idx + 1));
if (redoBtn) redoBtn.addEventListener("click", () => _stepVersion(UNDO_STATE.idx - 1));
document.addEventListener("keydown", (e) => {{
  const tag = (e.target && e.target.tagName || "").toLowerCase();
  if (tag === "input" || tag === "textarea" || (e.target && e.target.isContentEditable)) return;
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "z" && !e.shiftKey) {{
    e.preventDefault();
    _stepVersion(UNDO_STATE.idx + 1);
  }} else if ((e.ctrlKey || e.metaKey) && (e.key.toLowerCase() === "y" || (e.key.toLowerCase() === "z" && e.shiftKey))) {{
    e.preventDefault();
    _stepVersion(UNDO_STATE.idx - 1);
  }}
}});
const verSel = document.getElementById("ver-select");
if (verSel) {{
  verSel.addEventListener("change", async () => {{
    const vnum = verSel.value;
    if (!vnum) return;
    const found = UNDO_STATE.versions.findIndex(v => String(v.version_num) === String(vnum));
    if (found >= 0) {{
      await _stepVersion(found);
    }} else {{
      const res = await fetch("/api/app/" + encodeURIComponent(STATE.id) + "/restore/" + encodeURIComponent(vnum), {{ method: "POST" }});
      if (res.ok) {{
        await pollLiveUpdate(true);
        await loadVersions();
      }}
    }}
  }});
}}
const forkVerBtn = document.getElementById("fork-ver-btn");
if (forkVerBtn) {{
  forkVerBtn.addEventListener("click", async () => {{
    const vnum = (verSel && verSel.value) || (UNDO_STATE.versions[UNDO_STATE.idx] && UNDO_STATE.versions[UNDO_STATE.idx].version_num) || 1;
    const defTitle = `${{STATE.title}} (v${{vnum}} fork)`;
    const chosen = prompt("New canvas title for fork from v" + vnum + ":", defTitle);
    if (chosen === null) return;
    const orig = forkVerBtn.textContent;
    forkVerBtn.disabled = true;
    forkVerBtn.textContent = "Forking...";
    try {{
      const res = await fetch("/api/app/" + encodeURIComponent(STATE.id) + "/fork/" + encodeURIComponent(vnum), {{
        method: "POST",
        headers: {{ "Content-Type": "application/json" }},
        body: JSON.stringify({{ title: chosen.trim() || defTitle }}),
      }});
      const data = await res.json();
      if (!res.ok || !data || !data.canvas_id) {{
        throw new Error((data && (data.error || data.detail)) || "Fork failed");
      }}
      location.href = "/app/" + encodeURIComponent(data.canvas_id);
    }} catch (err) {{
      alert("Fork failed: " + String(err && err.message || err));
      forkVerBtn.disabled = false;
      forkVerBtn.textContent = orig;
    }}
  }});
}}
const sbsBtn = document.getElementById("sbs-btn");
const chatPane = document.getElementById("chat-pane");
const chatPaneClose = document.getElementById("chat-pane-close");
let chatPaneLoaded = false;
async function toggleSideBySide() {{
  if (!chatPane || !STATE.source_chat_id) return;
  const open = chatPane.classList.toggle("open");
  if (sbsBtn) sbsBtn.classList.toggle("active", open);
  if (!open || chatPaneLoaded) return;
  const titleEl = document.getElementById("chat-pane-title");
  if (titleEl && STATE.source_chat_title) titleEl.textContent = STATE.source_chat_title;
  const bodyEl = document.getElementById("chat-pane-body");
  try {{
    const res = await fetch("/api/chat/" + encodeURIComponent(STATE.source_chat_id), {{ cache: "no-store" }});
    if (!res.ok) throw new Error("HTTP " + res.status);
    const data = await res.json();
    const msgs = data.messages || [];
    if (!msgs.length) {{
      bodyEl.innerHTML = '<div style="font-size:12px;color:#8b9bb4;">No messages found in source chat.</div>';
    }} else {{
      bodyEl.innerHTML = msgs.map(m => {{
        const role = String(m.role || "user").toLowerCase();
        const cls = role === "user" ? "chat-turn user" : "chat-turn";
        return `<div class="${{cls}}"><div class="chat-turn-role">${{escHtml(role)}}</div><div>${{escHtml(m.text || "")}}</div></div>`;
      }}).join("");
    }}
    chatPaneLoaded = true;
  }} catch (e) {{
    bodyEl.innerHTML = '<div style="font-size:12px;color:#f87171;">Failed to load source chat.</div>';
  }}
}}
if (sbsBtn) sbsBtn.addEventListener("click", toggleSideBySide);
if (chatPaneClose) chatPaneClose.addEventListener("click", () => {{
  if (chatPane) chatPane.classList.remove("open");
  if (sbsBtn) sbsBtn.classList.remove("active");
}});

loadVersions();
renderStage();
setTimeout(() => pollLiveUpdate(true), 250);

// Unified Diff Viewer & .patch export
let _lastPatchText = "";
const diffBtn = document.getElementById("diff-btn");
const diffModal = document.getElementById("diff-modal");
const diffBody = document.getElementById("diff-body");
const diffStats = document.getElementById("diff-stats");
const diffFromSel = document.getElementById("diff-from-sel");
const diffToSel = document.getElementById("diff-to-sel");

function _populateDiffSelects() {{
  if (!diffFromSel || !diffToSel) return;
  const vers = UNDO_STATE.versions || [];
  const opts = vers.map(v => `<option value="${{v.version_num}}">v${{v.version_num}} · #${{String(v.content_hash || "").slice(0, 6)}}</option>`).join("");
  diffFromSel.innerHTML = opts;
  diffToSel.innerHTML = opts;
  if (vers.length >= 2) {{
    diffFromSel.value = String(vers[1].version_num);
    diffToSel.value = String(vers[0].version_num);
  }} else if (vers.length === 1) {{
    diffFromSel.value = String(vers[0].version_num);
    diffToSel.value = String(vers[0].version_num);
  }}
}}

async function _loadDiffView() {{
  if (!diffBody) return;
  const fv = diffFromSel ? diffFromSel.value : "";
  const tv = diffToSel ? diffToSel.value : "";
  diffBody.textContent = "Loading diff...";
  try {{
    const qs = new URLSearchParams();
    if (fv) qs.set("from_v", fv);
    if (tv) qs.set("to_v", tv);
    const res = await fetch("/api/app/" + encodeURIComponent(STATE.id) + "/diff?" + qs.toString(), {{ cache: "no-store" }});
    const d = await res.json();
    _lastPatchText = d.unified_diff || "";
    if (diffStats) diffStats.textContent = d.has_changes ? `+${{d.added_lines || 0}} / -${{d.removed_lines || 0}} lines` : "No differences";
    if (!d.has_changes || !_lastPatchText) {{
      diffBody.innerHTML = '<span class="dl-ctx">No differences between selected versions.</span>';
      return;
    }}
    diffBody.innerHTML = _lastPatchText.split("\\n").map(line => {{
      const safe = escHtml(line);
      if (line.startsWith("@@")) return `<span class="dl-hunk">${{safe}}</span>`;
      if (line.startsWith("+") && !line.startsWith("+++")) return `<span class="dl-add">${{safe}}</span>`;
      if (line.startsWith("-") && !line.startsWith("---")) return `<span class="dl-del">${{safe}}</span>`;
      return `<span class="dl-ctx">${{safe}}</span>`;
    }}).join("");
  }} catch (e) {{
    diffBody.textContent = "Failed to load diff.";
  }}
}}

if (diffBtn && diffModal) {{
  diffBtn.addEventListener("click", async () => {{
    await loadVersions();
    _populateDiffSelects();
    diffModal.classList.add("open");
    await _loadDiffView();
  }});
  diffFromSel?.addEventListener("change", _loadDiffView);
  diffToSel?.addEventListener("change", _loadDiffView);
  document.getElementById("diff-close-btn")?.addEventListener("click", () => diffModal.classList.remove("open"));
  diffModal.addEventListener("click", (e) => {{ if (e.target === diffModal) diffModal.classList.remove("open"); }});
  document.getElementById("diff-copy-btn")?.addEventListener("click", async (e) => {{
    if (!_lastPatchText) return;
    try {{
      await navigator.clipboard.writeText(_lastPatchText);
      const b = e.target; b.textContent = "Copied!"; setTimeout(() => {{ b.textContent = "Copy .patch"; }}, 1400);
    }} catch {{}}
  }});
  document.getElementById("diff-dl-btn")?.addEventListener("click", () => {{
    if (!_lastPatchText) return;
    const blob = new Blob([_lastPatchText], {{ type: "text/x-diff;charset=utf-8" }});
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `${{STATE.id}}.patch`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  }});
}}
</script>
</body>
</html>
"""


def render_control_panel_html() -> str:
    return """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Chat Context — Control Panel</title>
<style>
  :root {
    --bg: #080c14;
    --bar: #0e1422;
    --panel: #111827;
    --panel2: #162033;
    --border: #243047;
    --text: #e5edf7;
    --muted: #8b9bb4;
    --cyan: #22d3ee;
    --emerald: #34d399;
    --indigo: #818cf8;
    --amber: #fbbf24;
  }
  * { box-sizing: border-box; }
  html, body {
    margin: 0;
    padding: 0;
    height: 100%;
    background: var(--bg);
    color: var(--text);
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    overflow: hidden;
  }
  .app { display: flex; flex-direction: column; height: 100vh; width: 100vw; }
  .topbar {
    min-height: 48px;
    background: var(--bar);
    border-bottom: 1px solid var(--border);
    padding: 6px 12px;
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
  }
  .group { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; min-width: 0; }
  .dot { width: 9px; height: 9px; border-radius: 50%; background: var(--emerald); box-shadow: 0 0 8px rgba(52,211,153,0.75); }
  .brand { font-size: 13px; font-weight: 800; letter-spacing: 0.01em; color: #fff; }
  .pill {
    font-size: 11px;
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    padding: 3px 8px;
    border-radius: 999px;
    border: 1px solid var(--border);
    background: var(--panel);
    color: var(--muted);
    white-space: nowrap;
  }
  .pill-ok { border-color: rgba(52,211,153,0.4); color: var(--emerald); background: rgba(52,211,153,0.09); }
  .pill-tunnel { border-color: rgba(34,211,238,0.4); color: var(--cyan); background: rgba(34,211,238,0.09); cursor: pointer; }
  .btn {
    appearance: none;
    border: 1px solid var(--border);
    background: var(--panel2);
    color: var(--text);
    padding: 5px 10px;
    border-radius: 7px;
    font-size: 11px;
    font-weight: 600;
    cursor: pointer;
    text-decoration: none;
    display: inline-flex;
    align-items: center;
    gap: 5px;
    white-space: nowrap;
  }
  .btn:hover { border-color: var(--cyan); color: #fff; }
  .btn-primary { background: var(--cyan); color: #05111b; border-color: var(--cyan); }
  .btn-primary:hover { filter: brightness(1.08); color: #05111b; }
  .toggle-lbl {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    font-size: 11px;
    color: var(--muted);
    background: var(--panel);
    border: 1px solid var(--border);
    padding: 4px 8px;
    border-radius: 7px;
    cursor: pointer;
    user-select: none;
  }
  .toggle-lbl input { margin: 0; accent-color: var(--cyan); }
  .body { flex: 1; min-height: 0; display: flex; }
  .sidebar {
    width: 280px;
    min-width: 240px;
    background: #0c1220;
    border-right: 1px solid var(--border);
    display: flex;
    flex-direction: column;
    min-height: 0;
  }
  .sidebar.collapsed { display: none; }
  .side-head { padding: 10px; border-bottom: 1px solid var(--border); display: flex; flex-direction: column; gap: 8px; }
  .search {
    width: 100%;
    background: var(--bg);
    border: 1px solid var(--border);
    border-radius: 7px;
    padding: 7px 9px;
    color: var(--text);
    font-size: 12px;
  }
  .search:focus { outline: none; border-color: var(--cyan); }
  .filters { display: flex; gap: 4px; }
  .fbtn {
    flex: 1;
    border: 1px solid var(--border);
    background: var(--panel);
    color: var(--muted);
    border-radius: 6px;
    padding: 4px 0;
    font-size: 10px;
    font-weight: 700;
    cursor: pointer;
  }
  .fbtn.active { border-color: var(--cyan); background: rgba(34,211,238,0.14); color: #fff; }
  .list { flex: 1; overflow-y: auto; padding: 8px; display: flex; flex-direction: column; gap: 5px; }
  .item {
    border: 1px solid transparent;
    background: rgba(17,24,39,0.65);
    border-radius: 8px;
    padding: 8px 9px;
    cursor: pointer;
    display: flex;
    flex-direction: column;
    gap: 4px;
    text-align: left;
  }
  .item:hover { border-color: var(--border); background: var(--panel2); }
  .item.active { border-color: rgba(34,211,238,0.55); background: rgba(34,211,238,0.1); }
  .item-top { display: flex; align-items: center; justify-content: space-between; gap: 6px; }
  .item-title { font-size: 12px; font-weight: 700; color: #fff; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .item-meta { font-size: 10px; color: var(--muted); font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }
  .b-html { color: var(--emerald); }
  .b-markdown { color: var(--cyan); }
  .b-code { color: var(--indigo); }
  .b-text { color: var(--amber); }
  .activity {
    border-top: 1px solid var(--border);
    padding: 8px 10px;
    max-height: 150px;
    overflow-y: auto;
    background: #090e19;
  }
  .activity h4 { margin: 0 0 6px; font-size: 10px; text-transform: uppercase; letter-spacing: 0.08em; color: var(--muted); }
  .act-row { font-size: 11px; color: var(--muted); padding: 3px 0; display: flex; justify-content: space-between; gap: 6px; cursor: pointer; }
  .act-row:hover { color: #fff; }
  .stage { flex: 1; min-width: 0; min-height: 0; position: relative; background: #0b0f17; display: flex; flex-direction: column; }
  #viewer-frame { flex: 1; width: 100%; height: 100%; border: 0; display: block; }
  .empty-stage {
    margin: auto;
    max-width: 460px;
    text-align: center;
    padding: 28px;
    color: var(--muted);
    line-height: 1.55;
    font-size: 13px;
  }
  .empty-stage h2 { color: #fff; font-size: 17px; margin: 0 0 8px; }
  .toast {
    position: fixed;
    right: 16px;
    bottom: 16px;
    background: #0f2433;
    border: 1px solid var(--cyan);
    color: #fff;
    padding: 8px 13px;
    border-radius: 8px;
    font-size: 12px;
    display: none;
    z-index: 60;
  }
</style>
</head>
<body>
<div class="app">
  <div class="topbar">
    <div class="group">
      <button class="btn" id="toggle-side-btn" title="Toggle sidebar">&#9776;</button>
      <span class="dot" id="srv-dot"></span>
      <span class="brand">Chat Context Control Panel</span>
      <span class="pill pill-ok" id="counts-pill">Loading...</span>
      <span class="pill pill-tunnel" id="tunnel-pill" title="Click to copy MCP URL">Local :8767</span>
    </div>
    <div class="group">
      <label class="toggle-lbl" title="Automatically switch main viewer when an AI saves or patches a Canvas">
        <input type="checkbox" id="auto-follow" checked />
        <span>Auto-Follow AI Edits</span>
      </label>
      <label class="toggle-lbl" title="Automatically pop out a floating window when an AI saves or patches a Canvas">
        <input type="checkbox" id="auto-popup" />
        <span>Auto-Popout Window</span>
      </label>
      <button class="btn btn-primary" id="popout-btn">Pop Out Canvas &#8599;</button>
      <a class="btn" href="/apps">Apps Shelf</a>
      <a class="btn" href="/">Main Workspace</a>
      <a class="btn" href="/api/command-center">Command Center</a>
    </div>
  </div>

  <div class="body">
    <aside class="sidebar" id="sidebar">
      <div class="side-head">
        <input id="filter-q" class="search" type="search" placeholder="Filter canvases &amp; HTML apps..." />
        <div class="filters">
          <button class="fbtn active" data-t="all">All</button>
          <button class="fbtn" data-t="html">HTML</button>
          <button class="fbtn" data-t="markdown">MD</button>
          <button class="fbtn" data-t="code">Code</button>
        </div>
      </div>
      <div id="canvas-list" class="list"></div>
      <div class="activity">
        <h4>Live MCP Canvas Activity</h4>
        <div id="activity-list"><div class="act-row">Waiting for MCP save/patch...</div></div>
      </div>
    </aside>

    <main class="stage" id="stage">
      <div class="empty-stage" id="empty-stage">
        <h2>Ready for Live Canvases &amp; Apps</h2>
        <p>Pick a Canvas from the left sidebar, or ask Gemini / Claude / Cursor over MCP to call <code>save_canvas</code> or <code>patch_canvas_node</code>. It will pop right up here with live auto-reload.</p>
      </div>
      <iframe id="viewer-frame" style="display:none;"></iframe>
    </main>
  </div>
</div>
<div id="toast" class="toast"></div>

<script>
let allCanvases = [];
let activeCanvasId = "";
let lastSeenSeq = 0;
let currentFilterType = "all";
let currentMcpUrl = location.origin + "/mcp";

function esc(s) {
  return String(s || "").replace(/[&<>"']/g, c => ({ "&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;" }[c]));
}

function toast(msg) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.style.display = "block";
  clearTimeout(window.__cpToast);
  window.__cpToast = setTimeout(() => { el.style.display = "none"; }, 2200);
}

function openCanvasInStage(cid, forceReload) {
  if (!cid) return;
  const frame = document.getElementById("viewer-frame");
  const empty = document.getElementById("empty-stage");
  const targetUrl = "/app/" + encodeURIComponent(cid);
  if (activeCanvasId !== cid || forceReload) {
    activeCanvasId = cid;
    frame.src = targetUrl + (forceReload ? ("?t=" + Date.now()) : "");
  }
  empty.style.display = "none";
  frame.style.display = "block";
  renderList();
}

function popoutCanvas(cid) {
  const target = cid || activeCanvasId;
  if (!target) {
    toast("Select or save a Canvas first");
    return;
  }
  if (window.__ctxOpenPopups && window.__ctxOpenPopups[target] && !window.__ctxOpenPopups[target].closed) {
    window.__ctxOpenPopups[target].focus();
    return;
  }
  const win = window.open(
    "/app/" + encodeURIComponent(target),
    "ctx_canvas_" + target.replace(/[^a-zA-Z0-9_]/g, "_"),
    "popup,width=1200,height=820,resizable=yes,scrollbars=yes"
  );
  if (win) {
    window.__ctxOpenPopups = window.__ctxOpenPopups || {};
    window.__ctxOpenPopups[target] = win;
  }
  if (win) win.focus();
  else toast("Popup blocked by browser — allow popups for 127.0.0.1:8767");
}

function renderList() {
  const q = document.getElementById("filter-q").value.trim().toLowerCase();
  const listEl = document.getElementById("canvas-list");
  const filtered = allCanvases.filter(c => {
    if (currentFilterType !== "all" && c.type !== currentFilterType) return false;
    if (q && !(c.title || "").toLowerCase().includes(q) && !(c.id || "").toLowerCase().includes(q)) return false;
    return true;
  });
  if (!filtered.length) {
    listEl.innerHTML = '<div style="padding:12px;font-size:12px;color:#8b9bb4;">No canvases match.</div>';
    return;
  }
  listEl.innerHTML = filtered.map(c => {
    const cls = "item" + (c.id === activeCanvasId ? " active" : "");
    const bcls = "b-" + String(c.type || "text").replace(/[^a-z0-9_-]/gi, "");
    return `
      <button class="${cls}" data-id="${esc(c.id)}">
        <div class="item-top">
          <span class="item-title">${esc(c.title)}</span>
          <span class="item-meta ${bcls}">${esc((c.type || "text").toUpperCase())}</span>
        </div>
        <div class="item-meta">${c.line_count}L &bull; #${esc((c.content_hash || "").slice(0, 7))}</div>
      </button>
    `;
  }).join("");
  listEl.querySelectorAll(".item").forEach(btn => {
    btn.addEventListener("click", () => openCanvasInStage(btn.getAttribute("data-id"), false));
  });
}

function renderActivity(events) {
  const el = document.getElementById("activity-list");
  if (!events || !events.length) {
    el.innerHTML = '<div class="act-row">Waiting for MCP save/patch...</div>';
    return;
  }
  el.innerHTML = events.slice(0, 8).map(ev => `
    <div class="act-row" data-id="${esc(ev.canvas_id)}">
      <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;"><strong>${esc(ev.action)}</strong> ${esc(ev.title)}</span>
      <span style="flex-shrink:0;">${esc((ev.updated_at || "").slice(11, 19))}</span>
    </div>
  `).join("");
  el.querySelectorAll(".act-row").forEach(r => {
    r.addEventListener("click", () => openCanvasInStage(r.getAttribute("data-id"), false));
  });
}

let _lastCpSig = "";
async function pollStatus() {
  if (document.hidden) return;
  try {
    const res = await fetch("/api/control-panel/status", { cache: "no-store" });
    if (!res.ok) return;
    const data = await res.json();
    const counts = data.counts || {};
    const idxFiles = counts.indexed_files || 0;
    document.getElementById("counts-pill").textContent = idxFiles > 0
      ? `${counts.chats || 0} chats · ${counts.canvases || 0} canvases · ${idxFiles} files`
      : `${counts.chats || 0} chats · ${counts.canvases || 0} canvases`;

    const base = data.public_base_url || location.origin;
    currentMcpUrl = base.replace(/\\/+$/, "") + "/mcp";
    const tpill = document.getElementById("tunnel-pill");
    tpill.textContent = data.tunnel_detected ? ("Tunnel: " + base.replace(/^https?:\\/\\//, "")) : "Local :8767";

    const nextSig = JSON.stringify([data.active_event?.seq, (data.recent_canvases || []).length, (data.recent_canvases || [])[0]?.updated, (data.activity || []).length]);
    if (nextSig !== _lastCpSig) {
      _lastCpSig = nextSig;
      allCanvases = data.recent_canvases || [];
      renderList();
      renderActivity(data.activity || []);
    }

    const evt = data.active_event;
    if (evt && evt.seq && evt.seq > lastSeenSeq) {
      const firstLoad = lastSeenSeq === 0;
      lastSeenSeq = evt.seq;
      if (!firstLoad || !activeCanvasId) {
        if (document.getElementById("auto-follow").checked) {
          openCanvasInStage(evt.canvas_id, !firstLoad);
          if (!firstLoad) {
            toast(`Canvas ${evt.action}: ${evt.title}`);
            try { window.focus(); } catch {}
            const stageEl = document.getElementById("stage") || document.querySelector("iframe");
            if (stageEl && typeof stageEl.focus === "function") {
              try { stageEl.focus(); } catch {}
            }
          }
        }
        if (!firstLoad && document.getElementById("auto-popup").checked) {
          popoutCanvas(evt.canvas_id);
        }
      }
    } else if (!activeCanvasId && allCanvases.length) {
      openCanvasInStage(allCanvases[0].id, false);
    }
  } catch (e) {
    document.getElementById("srv-dot").style.background = "#ef4444";
  }
}

document.getElementById("toggle-side-btn").addEventListener("click", () => {
  document.getElementById("sidebar").classList.toggle("collapsed");
});
document.getElementById("popout-btn").addEventListener("click", () => popoutCanvas());
document.getElementById("tunnel-pill").addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText(currentMcpUrl);
    toast("Copied MCP URL: " + currentMcpUrl);
  } catch {}
});
document.getElementById("filter-q").addEventListener("input", renderList);
document.querySelectorAll(".fbtn").forEach(btn => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".fbtn").forEach(b => b.classList.remove("active"));
    btn.classList.add("active");
    currentFilterType = btn.getAttribute("data-t") || "all";
    renderList();
  });
});

pollStatus();
setInterval(pollStatus, 3000);
</script>
</body>
</html>
"""
