"""Scoped read-only public share keys for Chat Context MCP and Public REST API.

Allows sharing a read-only MCP URL (`/mcp/readonly?token=ctx_ro_...`),
public REST API (`/api/public/canvases?token=ctx_ro_...`), or web viewer
(`/public?token=ctx_ro_...`) scoped to specific canvases, topics, or read-only
resource types without ever allowing edits, uploads, or writes.
"""
from __future__ import annotations

import atexit
import copy
import json
import math
import os
import secrets
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from .db import DB_PATH
from .workspace_router import WorkspaceRouter

DATA_DIR = DB_PATH.parent
SHARE_KEYS_PATH = DATA_DIR / "share_keys.json"
_LOCK = threading.Lock()
_TOUCH_FLUSH_INTERVAL_S = 30.0
_PENDING_TOUCHES: dict[str, dict[str, dict[str, Any]]] = {}
_LAST_FLUSH_TS: dict[str, float] = {}
_KEYS_CACHE: dict[str, tuple[tuple[int, int, int, int], list[dict[str, Any]]]] = {}


def _flush_touches_unlocked(path: Path, force: bool = False) -> None:
    pkey = str(path)
    pending = _PENDING_TOUCHES.get(pkey)
    if not pending:
        return
    now_mono = time.monotonic()
    last = _LAST_FLUSH_TS.get(pkey, 0.0)
    if not force and (now_mono - last) < _TOUCH_FLUSH_INTERVAL_S:
        return
    keys = _load_keys_unlocked(path, strict=True)
    changed = False
    for k in keys:
        kid = str(k.get("id") or "")
        delta = pending.get(kid)
        if delta:
            k["use_count"] = int(k.get("use_count") or 0) + int(delta.get("count") or 0)
            if delta.get("last_used_at"):
                k["last_used_at"] = delta["last_used_at"]
            changed = True
    _PENDING_TOUCHES.pop(pkey, None)
    _LAST_FLUSH_TS[pkey] = now_mono
    if changed:
        _save_keys_unlocked(path, keys)


def _flush_all_pending_touches() -> None:
    with _LOCK:
        for pkey in list(_PENDING_TOUCHES.keys()):
            try:
                _flush_touches_unlocked(Path(pkey), force=True)
            except Exception:
                pass


atexit.register(_flush_all_pending_touches)

VALID_SCOPES: frozenset[str] = frozenset({"canvases", "chats", "memory", "skills"})

SCOPE_TO_READONLY_MCP_TOOLS: dict[str, tuple[str, ...]] = {
    "canvases": ("list_canvases", "get_canvas"),
    "chats": ("list_recent", "search_chats", "get_chat", "get_digest", "list_topics"),
    "memory": ("list_memory_notes",),
    "skills": ("list_skills", "get_skill"),
}

ALL_READONLY_MCP_TOOLS: frozenset[str] = frozenset(
    t for tools in SCOPE_TO_READONLY_MCP_TOOLS.values() for t in tools
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_iso(ts: Optional[str]) -> Optional[datetime]:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def _store_path(store_path: Optional[Path] = None) -> Path:
    if store_path is not None:
        return Path(store_path)
    env_p = os.environ.get("CHAT_CONTEXT_SHARE_KEYS_PATH", "").strip()
    if env_p:
        return Path(env_p)
    return SHARE_KEYS_PATH


def _load_keys_unlocked(path: Path, strict: bool = False) -> list[dict[str, Any]]:
    pkey = str(path)
    try:
        st = path.stat()
    except FileNotFoundError:
        _KEYS_CACHE.pop(pkey, None)
        return []
    except OSError as exc:
        _KEYS_CACHE.pop(pkey, None)
        if strict:
            raise RuntimeError(f"Refusing to overwrite unreadable share_keys store {path}: {exc}") from exc
        return []
    cache_key = (st.st_mtime_ns, st.st_size, st.st_ino, st.st_ctime_ns)
    cached = _KEYS_CACHE.get(pkey)
    if cached is not None and cached[0] == cache_key:
        return copy.deepcopy(cached[1])
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and isinstance(raw.get("keys"), list):
            parsed = [k for k in raw["keys"] if isinstance(k, dict)]
            _KEYS_CACHE[pkey] = (cache_key, copy.deepcopy(parsed))
            return copy.deepcopy(parsed)
        if isinstance(raw, list):
            parsed = [k for k in raw if isinstance(k, dict)]
            _KEYS_CACHE[pkey] = (cache_key, copy.deepcopy(parsed))
            return copy.deepcopy(parsed)
        if strict:
            raise ValueError(f"Unexpected share_keys.json format in {path}")
    except Exception as exc:
        _KEYS_CACHE.pop(pkey, None)
        if strict:
            raise RuntimeError(f"Refusing to overwrite unreadable share_keys store {path}: {exc}") from exc
        return []
    return []


def _save_keys_unlocked(path: Path, keys: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({"version": 1, "keys": keys}, indent=2, ensure_ascii=False)
    fd, tmp_name = tempfile.mkstemp(
        dir=path.parent,
        prefix=f".{path.name}.",
        suffix=".tmp",
    )
    tmp = Path(tmp_name)
    try:
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        for attempt in range(5):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:
                if os.name != "nt" or attempt == 4:
                    raise
                time.sleep(0.01 * (attempt + 1))
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    _KEYS_CACHE.pop(str(path), None)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def normalize_scopes(scopes: Optional[list[str]]) -> list[str]:
    if scopes is None:
        return ["canvases"]
    cleaned: list[str] = []
    for s in scopes:
        val = str(s or "").strip().lower()
        if val in VALID_SCOPES and val not in cleaned:
            cleaned.append(val)
    return cleaned


def allowed_mcp_tools_for_key(key_rec: dict[str, Any]) -> tuple[str, ...]:
    scopes = normalize_scopes(key_rec.get("scopes"))
    out: list[str] = ["help"]
    for sc in scopes:
        for tool_name in SCOPE_TO_READONLY_MCP_TOOLS.get(sc, ()):
            if tool_name not in out:
                out.append(tool_name)
    return tuple(out)


def is_key_active(key_rec: dict[str, Any]) -> bool:
    if not isinstance(key_rec, dict):
        return False
    if key_rec.get("revoked"):
        return False
    raw_exp = key_rec.get("expires_at")
    if raw_exp is not None and str(raw_exp).strip() != "":
        exp = _parse_iso(raw_exp)
        if exp is None or datetime.now(timezone.utc) >= exp:
            return False
    return True


def _coerce_int_id(raw: Any, field_name: str) -> int:
    if isinstance(raw, bool):
        raise ValueError(f"Invalid {field_name} value (bool not allowed): {raw!r}")
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str):
        s = raw.strip()
        if s:
            try:
                return int(s)
            except ValueError as exc:
                raise ValueError(f"Invalid {field_name} value: {raw!r}") from exc
    raise ValueError(f"Invalid {field_name} value: {raw!r}")


def _coerce_bounded_int(raw: Any, default: int, min_val: int, max_val: int, field_name: str) -> int:
    if raw is None or raw == "":
        return default
    val = _coerce_int_id(raw, field_name)
    return max(min_val, min(val, max_val))


def _with_student_defaults(rec: dict[str, Any]) -> dict[str, Any]:
    rec["student_mode"] = bool(rec.get("student_mode", False))
    rec["student_name"] = str(rec.get("student_name") or "").strip()[:80]
    rec["comments_paused"] = bool(rec.get("comments_paused", False))
    rec["max_comments_per_hour"] = _coerce_bounded_int(rec.get("max_comments_per_hour"), 12, 1, 100, "max_comments_per_hour")
    rec["max_comments_per_day"] = _coerce_bounded_int(rec.get("max_comments_per_day"), 60, 1, 500, "max_comments_per_day")
    rec["effective_author_name"] = rec["student_name"] or str(rec.get("label") or rec.get("id") or "Student").strip()[:80]
    return rec


def create_share_key(
    label: str = "Shared Canvases (Read-Only)",
    scopes: Optional[list[str]] = None,
    canvas_ids: Optional[list[str]] = None,
    chat_ids: Optional[list[str]] = None,
    memory_ids: Optional[list[int]] = None,
    skill_names: Optional[list[str]] = None,
    topic_ids: Optional[list[int]] = None,
    workspace: str = "default",
    expires_days: Optional[int] = None,
    student_mode: bool = False,
    student_name: str = "",
    comments_paused: bool = False,
    max_comments_per_hour: Optional[int] = None,
    max_comments_per_day: Optional[int] = None,
    store_path: Optional[Path] = None,
) -> dict[str, Any]:
    path = _store_path(store_path)
    clean_scopes = normalize_scopes(scopes)
    if not clean_scopes:
        raise ValueError("No valid scopes provided")
    clean_canvas_ids = [str(c).strip() for c in (canvas_ids or []) if str(c).strip()]
    clean_chat_ids = [str(c).strip() for c in (chat_ids or []) if str(c).strip()]
    clean_memory_ids: list[int] = [
        _coerce_int_id(mid, "memory_ids") for mid in (memory_ids or [])
    ]
    clean_skill_names = [str(s).strip() for s in (skill_names or []) if str(s).strip()]
    clean_topic_ids: list[int] = [
        _coerce_int_id(tid, "topic_ids") for tid in (topic_ids or [])
    ]
    ws = WorkspaceRouter.slugify(str(workspace or "default"))
    now = datetime.now(timezone.utc)
    expires_at = None
    if expires_days is not None:
        try:
            days_f = float(expires_days)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Invalid expires_days: {expires_days!r}") from exc
        if not math.isfinite(days_f) or days_f <= 0:
            raise ValueError(f"expires_days must be a finite positive number, got {expires_days!r}")
        try:
            expires_at = (now + timedelta(days=days_f)).isoformat()
        except OverflowError as exc:
            raise ValueError(f"expires_days is out of range: {expires_days!r}") from exc

    clean_student_mode = bool(student_mode)
    clean_student_name = str(student_name or "").strip()[:80]
    clean_paused = bool(comments_paused)
    clean_per_hour = _coerce_bounded_int(max_comments_per_hour, 12, 1, 100, "max_comments_per_hour")
    clean_per_day = max(
        clean_per_hour,
        _coerce_bounded_int(max_comments_per_day, 60, 1, 500, "max_comments_per_day"),
    )

    rec = {
        "id": "sk_" + secrets.token_hex(4),
        "label": str(label or "Shared Canvases (Read-Only)").strip()[:120] or "Shared Canvases (Read-Only)",
        "token": "ctx_ro_" + secrets.token_urlsafe(24),
        "scopes": clean_scopes,
        "canvas_ids": clean_canvas_ids,
        "chat_ids": clean_chat_ids,
        "memory_ids": clean_memory_ids,
        "skill_names": clean_skill_names,
        "topic_ids": clean_topic_ids,
        "workspace": ws,
        "readonly": True,
        "student_mode": clean_student_mode,
        "student_name": clean_student_name,
        "comments_paused": clean_paused,
        "max_comments_per_hour": clean_per_hour,
        "max_comments_per_day": clean_per_day,
        "revoked": False,
        "created_at": now.isoformat(),
        "expires_at": expires_at,
        "last_used_at": None,
        "use_count": 0,
    }
    with _LOCK:
        _flush_touches_unlocked(path, force=True)
        keys = _load_keys_unlocked(path, strict=True)
        keys.insert(0, rec)
        _save_keys_unlocked(path, keys)
    return _with_student_defaults(copy.deepcopy(rec))


def update_share_key(
    key_id: str,
    *,
    label: Optional[str] = None,
    student_mode: Optional[bool] = None,
    student_name: Optional[str] = None,
    comments_paused: Optional[bool] = None,
    max_comments_per_hour: Optional[int] = None,
    max_comments_per_day: Optional[int] = None,
    store_path: Optional[Path] = None,
) -> Optional[dict[str, Any]]:
    kid = str(key_id or "").strip()
    if not kid:
        return None
    path = _store_path(store_path)
    with _LOCK:
        try:
            _flush_touches_unlocked(path, force=True)
        except Exception:
            pass
        keys = _load_keys_unlocked(path, strict=True)
        for k in keys:
            if k.get("id") == kid:
                if label is not None:
                    new_lbl = str(label).strip()[:120]
                    if new_lbl:
                        k["label"] = new_lbl
                if student_mode is not None:
                    k["student_mode"] = bool(student_mode)
                if student_name is not None:
                    k["student_name"] = str(student_name).strip()[:80]
                if comments_paused is not None:
                    k["comments_paused"] = bool(comments_paused)
                if max_comments_per_hour is not None:
                    k["max_comments_per_hour"] = _coerce_bounded_int(
                        max_comments_per_hour, 12, 1, 100, "max_comments_per_hour"
                    )
                if max_comments_per_day is not None:
                    k["max_comments_per_day"] = _coerce_bounded_int(
                        max_comments_per_day, 60, 1, 500, "max_comments_per_day"
                    )
                if int(k.get("max_comments_per_day") or 60) < int(k.get("max_comments_per_hour") or 12):
                    k["max_comments_per_day"] = int(k.get("max_comments_per_hour") or 12)
                _save_keys_unlocked(path, keys)
                out = _with_student_defaults(copy.deepcopy(k))
                out["active"] = is_key_active(out)
                out["allowed_mcp_tools"] = list(allowed_mcp_tools_for_key(out))
                return out
    return None


def list_share_keys(store_path: Optional[Path] = None) -> list[dict[str, Any]]:
    path = _store_path(store_path)
    with _LOCK:
        keys = _load_keys_unlocked(path)
        pending = _PENDING_TOUCHES.get(str(path), {})
        out = []
        for k in keys:
            item = copy.deepcopy(k)
            delta = pending.get(str(k.get("id") or ""))
            if delta:
                item["use_count"] = int(item.get("use_count") or 0) + int(delta.get("count") or 0)
                if delta.get("last_used_at"):
                    item["last_used_at"] = delta["last_used_at"]
            item["active"] = is_key_active(item)
            item["allowed_mcp_tools"] = list(allowed_mcp_tools_for_key(item))
            _with_student_defaults(item)
            out.append(item)
    return out


def verify_share_key(
    token: str,
    store_path: Optional[Path] = None,
    touch: bool = True,
) -> Optional[dict[str, Any]]:
    tok = str(token or "").strip()
    if not tok or not tok.startswith("ctx_ro_"):
        return None
    path = _store_path(store_path)
    pkey = str(path)
    with _LOCK:
        keys = _load_keys_unlocked(path)
        matched_idx = None
        for idx, k in enumerate(keys):
            stored_tok = str(k.get("token") or "")
            if stored_tok and secrets.compare_digest(stored_tok, tok) and matched_idx is None:
                matched_idx = idx
        if matched_idx is None:
            return None
        rec = keys[matched_idx]
        if not is_key_active(rec):
            return None
        pending_map = _PENDING_TOUCHES.get(pkey, {})
        kid = str(rec.get("id") or "")
        cur_delta = pending_map.get(kid) or {"count": 0, "last_used_at": None}
        if touch:
            now_iso = _now_iso()
            cur_delta = {"count": int(cur_delta["count"]) + 1, "last_used_at": now_iso}
            _PENDING_TOUCHES.setdefault(pkey, {})[kid] = cur_delta
            if pkey not in _LAST_FLUSH_TS:
                _LAST_FLUSH_TS[pkey] = time.monotonic()
            pending_count = int(cur_delta["count"])
            try:
                _flush_touches_unlocked(path, force=False)
            except Exception:
                pass
        else:
            pending_count = int(cur_delta["count"])
        result = copy.deepcopy(rec)
        result["use_count"] = int(rec.get("use_count") or 0) + pending_count
        if cur_delta.get("last_used_at"):
            result["last_used_at"] = cur_delta["last_used_at"]
        result["active"] = True
        result["allowed_mcp_tools"] = list(allowed_mcp_tools_for_key(rec))
        _with_student_defaults(result)
        return result


def revoke_share_key(key_id: str, store_path: Optional[Path] = None) -> bool:
    kid = str(key_id or "").strip()
    if not kid:
        return False
    path = _store_path(store_path)
    pkey = str(path)
    with _LOCK:
        try:
            _flush_touches_unlocked(path, force=True)
        except Exception:
            pass
        keys = _load_keys_unlocked(path, strict=True)
        for k in keys:
            if k.get("id") == kid:
                k["revoked"] = True
                _save_keys_unlocked(path, keys)
                if pkey in _PENDING_TOUCHES:
                    _PENDING_TOUCHES[pkey].pop(kid, None)
                return True
    return False


def delete_share_key(key_id: str, store_path: Optional[Path] = None) -> bool:
    kid = str(key_id or "").strip()
    if not kid:
        return False
    path = _store_path(store_path)
    pkey = str(path)
    with _LOCK:
        keys = _load_keys_unlocked(path, strict=True)
        new_keys = [k for k in keys if k.get("id") != kid]
        if len(new_keys) == len(keys):
            return False
        _save_keys_unlocked(path, new_keys)
        if pkey in _PENDING_TOUCHES:
            _PENDING_TOUCHES[pkey].pop(kid, None)
        return True
