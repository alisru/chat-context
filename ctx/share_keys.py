"""Scoped read-only public share keys for Chat Context MCP and Public REST API.

Allows sharing a read-only MCP URL (`/mcp/readonly?token=ctx_ro_...`),
public REST API (`/api/public/canvases?token=ctx_ro_...`), or web viewer
(`/public?token=ctx_ro_...`) scoped to specific canvases, topics, or read-only
resource types without ever allowing edits, uploads, or writes.
"""
from __future__ import annotations

import json
import os
import secrets
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from .db import DB_PATH

DATA_DIR = DB_PATH.parent
SHARE_KEYS_PATH = DATA_DIR / "share_keys.json"
_LOCK = threading.Lock()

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
    return Path(store_path) if store_path is not None else SHARE_KEYS_PATH


def _load_keys_unlocked(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and isinstance(raw.get("keys"), list):
            return [k for k in raw["keys"] if isinstance(k, dict)]
        if isinstance(raw, list):
            return [k for k in raw if isinstance(k, dict)]
    except Exception:
        return []
    return []


def _save_keys_unlocked(path: Path, keys: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"version": 1, "keys": keys}, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def normalize_scopes(scopes: Optional[list[str]]) -> list[str]:
    if not scopes:
        return ["canvases"]
    cleaned = []
    for s in scopes:
        val = str(s or "").strip().lower()
        if val in VALID_SCOPES and val not in cleaned:
            cleaned.append(val)
    return cleaned or ["canvases"]


def allowed_mcp_tools_for_key(key_rec: dict[str, Any]) -> tuple[str, ...]:
    scopes = normalize_scopes(key_rec.get("scopes"))
    out: list[str] = []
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
    exp = _parse_iso(key_rec.get("expires_at"))
    if exp is not None and datetime.now(timezone.utc) >= exp:
        return False
    return True


def create_share_key(
    label: str = "Shared Canvases (Read-Only)",
    scopes: Optional[list[str]] = None,
    canvas_ids: Optional[list[str]] = None,
    topic_ids: Optional[list[int]] = None,
    workspace: str = "default",
    expires_days: Optional[int] = None,
    store_path: Optional[Path] = None,
) -> dict[str, Any]:
    path = _store_path(store_path)
    clean_scopes = normalize_scopes(scopes)
    clean_canvas_ids = [str(c).strip() for c in (canvas_ids or []) if str(c).strip()]
    clean_topic_ids: list[int] = []
    for tid in (topic_ids or []):
        try:
            clean_topic_ids.append(int(tid))
        except (TypeError, ValueError):
            pass
    ws = str(workspace or "default").strip() or "default"
    now = datetime.now(timezone.utc)
    expires_at = None
    if expires_days is not None:
        try:
            days_f = float(expires_days)
            if days_f > 0:
                expires_at = (now + timedelta(days=days_f)).isoformat()
        except (TypeError, ValueError):
            pass

    rec = {
        "id": "sk_" + secrets.token_hex(4),
        "label": str(label or "Shared Canvases (Read-Only)").strip()[:120] or "Shared Canvases (Read-Only)",
        "token": "ctx_ro_" + secrets.token_urlsafe(24),
        "scopes": clean_scopes,
        "canvas_ids": clean_canvas_ids,
        "topic_ids": clean_topic_ids,
        "workspace": ws,
        "readonly": True,
        "revoked": False,
        "created_at": now.isoformat(),
        "expires_at": expires_at,
        "last_used_at": None,
        "use_count": 0,
    }
    with _LOCK:
        keys = _load_keys_unlocked(path)
        keys.insert(0, rec)
        _save_keys_unlocked(path, keys)
    return dict(rec)


def list_share_keys(store_path: Optional[Path] = None) -> list[dict[str, Any]]:
    path = _store_path(store_path)
    with _LOCK:
        keys = _load_keys_unlocked(path)
    out = []
    for k in keys:
        item = dict(k)
        item["active"] = is_key_active(k)
        item["allowed_mcp_tools"] = list(allowed_mcp_tools_for_key(k))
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
    with _LOCK:
        keys = _load_keys_unlocked(path)
        matched_idx = None
        for idx, k in enumerate(keys):
            stored_tok = str(k.get("token") or "")
            if stored_tok and secrets.compare_digest(stored_tok, tok):
                matched_idx = idx
                break
        if matched_idx is None:
            return None
        rec = keys[matched_idx]
        if not is_key_active(rec):
            return None
        if touch:
            rec["use_count"] = int(rec.get("use_count") or 0) + 1
            rec["last_used_at"] = _now_iso()
            _save_keys_unlocked(path, keys)
        result = dict(rec)
        result["active"] = True
        result["allowed_mcp_tools"] = list(allowed_mcp_tools_for_key(rec))
        return result


def revoke_share_key(key_id: str, store_path: Optional[Path] = None) -> bool:
    kid = str(key_id or "").strip()
    if not kid:
        return False
    path = _store_path(store_path)
    with _LOCK:
        keys = _load_keys_unlocked(path)
        for k in keys:
            if k.get("id") == kid:
                k["revoked"] = True
                _save_keys_unlocked(path, keys)
                return True
    return False


def delete_share_key(key_id: str, store_path: Optional[Path] = None) -> bool:
    kid = str(key_id or "").strip()
    if not kid:
        return False
    path = _store_path(store_path)
    with _LOCK:
        keys = _load_keys_unlocked(path)
        new_keys = [k for k in keys if k.get("id") != kid]
        if len(new_keys) == len(keys):
            return False
        _save_keys_unlocked(path, new_keys)
        return True
