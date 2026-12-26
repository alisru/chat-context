"""
Guarded Self-Edit, Git Checkpointing, Test Runner, and Supervised Restart for Chat Context.

All write and restart capabilities are:
  1. Strictly OFF by default (controlled via data/self_dev_config.json or the native Control Panel).
  2. Strictly blocked on /mcp/readonly share keys.
  3. Scoped to an explicit `writable_folders` allowlist (never allowing .git/, .venv/, or data/).
  4. Protected by automatic Git checkpoint commits (before edits), timestamped file backups
     in data/backups/, and automatic py_compile / node --check rollback on syntax errors.
"""

from __future__ import annotations

import ast
import contextlib
import hashlib
import json
import os
import py_compile
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent

_FILE_LOCKS_GUARD = threading.Lock()
_FILE_LOCKS: dict[str, threading.Lock] = {}
_LEDGER_LOCK = threading.Lock()
_STAGED_LOCK = threading.Lock()
_RESTART_LOCK = threading.Lock()
_AGENT_ID_RE = re.compile(r"[^A-Za-z0-9._:/-]+")


def _norm_lock_key(path: Path | str) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


def _get_file_lock(norm_path: Path | str) -> threading.Lock:
    """Return a per-file threading.Lock keyed by normalized path."""
    key = _norm_lock_key(norm_path)
    with _FILE_LOCKS_GUARD:
        lock = _FILE_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _FILE_LOCKS[key] = lock
        return lock


def _sanitize_agent_id(agent_id: str) -> str:
    cleaned = _AGENT_ID_RE.sub("-", (agent_id or "").strip()).strip("-")[:64]
    return cleaned or "unknown"


def _edit_ledger_path(repo: Path) -> Path:
    return repo / "data" / "edit_ledger.jsonl"


def _append_edit_ledger(repo: Path, entry: dict[str, Any]) -> None:
    """Append one JSONL record to data/edit_ledger.jsonl under _LEDGER_LOCK."""
    ledger_path = _edit_ledger_path(repo)
    line = json.dumps(entry, ensure_ascii=False) + "\n"
    with _LEDGER_LOCK:
        try:
            ledger_path.parent.mkdir(parents=True, exist_ok=True)
            with open(ledger_path, "a", encoding="utf-8") as fh:
                fh.write(line)
                fh.flush()
        except Exception:
            pass


def read_edit_ledger(
    limit: int = 50,
    path: str | None = None,
    agent_id: str | None = None,
    root_dir: Path | None = None,
) -> dict[str, Any]:
    """Return newest matching entries from data/edit_ledger.jsonl (read-only)."""
    repo = Path(root_dir or ROOT_DIR).resolve()
    try:
        n = max(1, min(500, int(limit)))
    except Exception:
        n = 50
    ledger_path = _edit_ledger_path(repo)
    if not ledger_path.is_file():
        return {"ok": True, "count": 0, "entries": []}

    norm_filter_path = os.path.normcase(os.path.normpath(path.strip())) if (path or "").strip() else ""
    filter_agent = (agent_id or "").strip().lower()
    matched: list[dict[str, Any]] = []
    with _LEDGER_LOCK:
        try:
            raw_lines = ledger_path.read_text(encoding="utf-8", errors="replace").splitlines()
        except Exception as exc:
            return {"ok": False, "error": f"Failed to read edit ledger: {exc}"}

    for raw in reversed(raw_lines):
        raw = raw.strip()
        if not raw:
            continue
        try:
            obj = json.loads(raw)
        except Exception:
            continue
        if not isinstance(obj, dict):
            continue
        if norm_filter_path:
            entry_norm = os.path.normcase(os.path.normpath(str(obj.get("path") or "")))
            if norm_filter_path not in entry_norm:
                continue
        if filter_agent and str(obj.get("agent_id") or "").lower() != filter_agent:
            continue
        matched.append(obj)
        if len(matched) >= n:
            break
    return {"ok": True, "count": len(matched), "entries": matched}


def _staged_edits_path(repo: Path) -> Path:
    return repo / "data" / "staged_edits.json"


def _load_staged_edits_locked(repo: Path) -> list[dict[str, Any]]:
    sp = _staged_edits_path(repo)
    if not sp.is_file():
        return []
    try:
        data = json.loads(sp.read_text(encoding="utf-8", errors="replace"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save_staged_edits_locked(repo: Path, items: list[dict[str, Any]]) -> None:
    sp = _staged_edits_path(repo)
    sp.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write_text(sp, json.dumps(items, indent=2, ensure_ascii=False))


def _summarize_staged_entry(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": item.get("id", ""),
        "ts": item.get("ts", ""),
        "agent_id": item.get("agent_id", "unknown"),
        "path": item.get("path", ""),
        "mode": item.get("mode", "replace"),
        "hunks": len(item["edits"]) if isinstance(item.get("edits"), list) else 1,
        "expected_sha256": item.get("expected_sha256", ""),
        "reason": item.get("reason", ""),
        "status": item.get("status", "pending"),
        **({"error": item["error"]} if item.get("error") else {}),
    }


def _enqueue_staged_edit(repo: Path, entry: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    norm_t = _norm_lock_key(entry["path"])
    with _STAGED_LOCK:
        items = _load_staged_edits_locked(repo)
        items.append(entry)
        _save_staged_edits_locked(repo, items)
        pending = [
            _summarize_staged_entry(it)
            for it in items
            if it.get("status", "pending") == "pending" and _norm_lock_key(str(it.get("path") or "")) == norm_t
        ]
    return entry, pending


def list_staged_edits(
    path: str | None = None,
    agent_id: str | None = None,
    root_dir: Path | None = None,
) -> dict[str, Any]:
    """Return all pending/conflicted staged edits (optionally filtered by path / agent_id)."""
    repo = Path(root_dir or ROOT_DIR).resolve()
    norm_filter = _norm_lock_key(path.strip()) if (path or "").strip() else ""
    agent_filter = (agent_id or "").strip().lower()
    with _STAGED_LOCK:
        items = _load_staged_edits_locked(repo)
    out = []
    for it in items:
        if it.get("status", "pending") not in ("pending", "conflict"):
            continue
        if norm_filter and norm_filter not in _norm_lock_key(str(it.get("path") or "")):
            continue
        if agent_filter and str(it.get("agent_id") or "").lower() != agent_filter:
            continue
        out.append(_summarize_staged_entry(it))
    return {"ok": True, "count": len(out), "staged": out}


def apply_staged_edit(
    staged_id: str = "",
    path: str = "",
    root_dir: Path | None = None,
) -> dict[str, Any]:
    """Apply a staged edit by staged_id (or oldest pending for path) via locked patch_local_file."""
    repo = Path(root_dir or ROOT_DIR).resolve()
    cfg = load_self_dev_config(repo)
    if not cfg.get("allow_local_write"):
        return {
            "ok": False,
            "error": "Local file edits are disabled. Tick 'Allow MCP File Edits' in the Chat Context Control Panel first.",
        }
    sid = (staged_id or "").strip()
    raw_p = (path or "").strip()
    norm_p = ""
    if raw_p:
        resolved_t, _mr, _err = _resolve_writable_file(raw_p, cfg, repo)
        if resolved_t is not None:
            norm_p = _norm_lock_key(resolved_t)
        else:
            cand = Path(raw_p)
            if not cand.is_absolute():
                cand = repo / cand
            try:
                norm_p = _norm_lock_key(cand.resolve())
            except Exception:
                norm_p = _norm_lock_key(raw_p)
    if not sid and not norm_p:
        return {"ok": False, "error": "Provide staged_id or path to apply a staged edit"}

    with _STAGED_LOCK:
        items = _load_staged_edits_locked(repo)
        target_idx = None
        for idx, it in enumerate(items):
            st = it.get("status", "pending")
            if sid:
                if st in ("pending", "conflict") and str(it.get("id") or "") == sid:
                    target_idx = idx
                    break
            elif st == "pending" and norm_p and _norm_lock_key(str(it.get("path") or "")) == norm_p:
                target_idx = idx
                break
        if target_idx is None:
            return {"ok": False, "error": f"No pending staged edit found for {'id=' + sid if sid else 'path=' + path}"}
        items[target_idx] = dict(items[target_idx], status="applying")
        entry = dict(items[target_idx])
        _save_staged_edits_locked(repo, items)

    try:
        res = patch_local_file(
            path=str(entry.get("path") or ""),
            old_text=str(entry.get("old_text") or ""),
            new_text=str(entry.get("new_text") or ""),
            start_line=int(entry.get("start_line") or 0),
            end_line=int(entry.get("end_line") or 0),
            expected_sha256=str(entry.get("expected_sha256") or ""),
            create_if_missing=bool(entry.get("create_if_missing", False)),
            edits=entry.get("edits") if entry.get("edits") is not None else None,
            reason=str(entry.get("reason") or ""),
            agent_id=str(entry.get("agent_id") or ""),
            root_dir=repo,
            _bypass_stage=True,
        )
    except Exception as exc:
        res = {"ok": False, "error": str(exc)}

    with _STAGED_LOCK:
        items = _load_staged_edits_locked(repo)
        new_items: list[dict[str, Any]] = []
        for it in items:
            if str(it.get("id") or "") == str(entry.get("id") or ""):
                if res.get("ok"):
                    continue  # applied cleanly — remove from staging queue
                it = dict(it)
                it["status"] = "conflict"
                it["error"] = str(res.get("error") or "Apply failed")
            new_items.append(it)
        _save_staged_edits_locked(repo, new_items)

    if res.get("ok"):
        return {**res, "applied_staged_id": entry.get("id", "")}
    return {**res, "staged_id": entry.get("id", ""), "status": "conflict"}


def drop_staged_edit(staged_id: str, root_dir: Path | None = None) -> dict[str, Any]:
    """Remove a staged edit from data/staged_edits.json."""
    repo = Path(root_dir or ROOT_DIR).resolve()
    cfg = load_self_dev_config(repo)
    if not cfg.get("allow_local_write"):
        return {
            "ok": False,
            "error": "Local file edits are disabled. Tick 'Allow MCP File Edits' in the Chat Context Control Panel first.",
        }
    sid = (staged_id or "").strip()
    if not sid:
        return {"ok": False, "error": "staged_id is required"}
    with _STAGED_LOCK:
        items = _load_staged_edits_locked(repo)
        kept = [it for it in items if str(it.get("id") or "") != sid]
        if len(kept) == len(items):
            return {"ok": False, "error": f"Staged edit not found: {sid}"}
        _save_staged_edits_locked(repo, kept)
    return {"ok": True, "dropped_id": sid, "remaining": len(kept)}

_FORBIDDEN_PARTS = {".git", ".venv", "venv", "node_modules", "__pycache__", "data"}
_FORBIDDEN_FILENAMES = {
    "config.json",
    "api_token.txt",
    ".env",
    "self_dev_config.json",
    "share_keys.json",
    "sessions.json",
    "rclone.conf",
}
_FORBIDDEN_SUFFIXES = (
    ".sqlite", ".sqlite3", ".sqlite-wal", ".sqlite-shm", ".sqlite-journal",
    ".db", ".db-wal", ".db-shm", ".db-journal", "-journal",
    ".pem", ".key",
)
_DEFAULT_GITIGNORE = """# Auto-generated by Chat Context Control Panel Git Safety
.venv/
venv/
data/
__pycache__/
*.pyc
*.pyo
*.sqlite
*.sqlite-wal
*.sqlite-shm
*.db
*.log
node_modules/
"""


def _config_path(root_dir: Path | None = None) -> Path:
    env_p = os.environ.get("CHAT_CONTEXT_SELF_DEV_CONFIG")
    if env_p:
        return Path(env_p)
    base = Path(root_dir) if root_dir else ROOT_DIR
    return base / "data" / "self_dev_config.json"


def _restart_signal_path(root_dir: Path | None = None) -> Path:
    env_p = os.environ.get("CHAT_CONTEXT_RESTART_SIGNAL")
    if env_p:
        return Path(env_p)
    base = Path(root_dir) if root_dir else ROOT_DIR
    return base / "data" / "restart_request.json"


def load_self_dev_config(root_dir: Path | None = None) -> dict[str, Any]:
    cfg: dict[str, Any] = {
        "allow_local_write": False,
        "allow_mcp_restart": False,
        "auto_git_checkpoint": True,
        "auto_popup_on_edit": True,
        "writable_folders": [],
        "last_checkpoint_hash": "",
        "last_checkpoint_at": "",
    }
    p = _config_path(root_dir)
    if p.is_file():
        try:
            raw = json.loads(p.read_text(encoding="utf-8-sig"))
            if isinstance(raw, dict):
                cfg.update(raw)
        except Exception:
            pass
    # Also honour writable_folders saved by the Web UI in config.json (unless isolated via env override)
    if not os.environ.get("CHAT_CONTEXT_SELF_DEV_CONFIG"):
        base = Path(root_dir) if root_dir else ROOT_DIR
        main_cfg_path = base / "config.json"
        if main_cfg_path.is_file():
            try:
                main_raw = json.loads(main_cfg_path.read_text(encoding="utf-8-sig"))
                if isinstance(main_raw, dict) and isinstance(main_raw.get("writable_folders"), list):
                    seen: set[str] = set()
                    merged_w: list[str] = []
                    for item in list(main_raw["writable_folders"]) + list(cfg.get("writable_folders") or []):
                        s = str(item).strip()
                        if not s:
                            continue
                        k = os.path.normcase(os.path.normpath(s))
                        if k not in seen:
                            seen.add(k)
                            merged_w.append(s)
                    cfg["writable_folders"] = merged_w
            except Exception:
                pass
    if os.environ.get("CHAT_CONTEXT_ALLOW_LOCAL_WRITE") == "1":
        cfg["allow_local_write"] = True
    if os.environ.get("CHAT_CONTEXT_ALLOW_SELF_RESTART") == "1":
        cfg["allow_mcp_restart"] = True
    return cfg


def save_self_dev_config(cfg: dict[str, Any], root_dir: Path | None = None) -> dict[str, Any]:
    p = _config_path(root_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    merged = load_self_dev_config(root_dir)
    merged.update(cfg)
    _atomic_write_text(p, json.dumps(merged, indent=2))
    return merged


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


_SENTENCE_ABBREVS = {
    "mr", "mrs", "ms", "dr", "prof", "sr", "jr", "st", "vs", "etc",
    "e.g", "i.e", "fig", "no", "inc", "ltd", "approx", "dept", "vol", "al",
}

_ZOOM_DEFAULTS: dict[str, int] = {
    "word": 12,
    "sentence": 1,
    "line": 0,
    "block": 2,
    "turn": 0,
}


def _split_sentence_spans(text: str) -> list[tuple[int, int]]:
    """Split text into (start, end) spans on sentence boundaries and newlines without breaking decimals/abbreviations."""
    n = len(text)
    if n == 0:
        return []
    spans: list[tuple[int, int]] = []
    seg_start = 0
    for m in re.finditer(r"\r?\n+|(?P<punct>[.!?]+)(?P<ws>\s+)", text):
        punct = m.group("punct")
        if punct == ".":
            pre_idx = m.start()
            # Avoid splitting on decimals (e.g. "3. ") or common abbreviations / single-letter initials
            tok_m = re.search(r"([A-Za-z.]+)$", text[max(0, pre_idx - 16):pre_idx])
            if tok_m:
                tok_low = tok_m.group(1).lower()
                if tok_low in _SENTENCE_ABBREVS or (len(tok_low) == 1 and tok_low.isalpha()):
                    continue
            cut = m.start("ws")
        elif punct:
            cut = m.start("ws")
        else:
            cut = m.start()
        if cut > seg_start:
            s_a, s_b = seg_start, cut
            while s_a < s_b and text[s_a].isspace():
                s_a += 1
            while s_b > s_a and text[s_b - 1].isspace():
                s_b -= 1
            if s_b > s_a:
                spans.append((s_a, s_b))
        seg_start = m.end()
    if seg_start < n:
        s_a, s_b = seg_start, n
        while s_a < s_b and text[s_a].isspace():
            s_a += 1
        while s_b > s_a and text[s_b - 1].isspace():
            s_b -= 1
        if s_b > s_a:
            spans.append((s_a, s_b))
    return spans or [(0, n)]


def slice_match_span(
    text: str,
    match_start: int,
    match_end: int,
    zoom: str = "sentence",
    size: int | None = 1,
) -> dict[str, Any]:
    """Slice a sharp contextual window around [match_start, match_end] in `text`.

    Supported zoom levels:
      - "word": ±size words around match (defaults to 12 if size is None or <= 0)
      - "sentence": ±size sentences around match (defaults to 1 if size is None or < 0)
      - "line": matched line(s) plus ±size neighboring lines (defaults to 0)
      - "block": matched line(s) plus ±size neighboring lines (defaults to 2 if size is None or <= 0)
      - "turn": full text unchanged
    """
    src = text or ""
    n = len(src)
    z = str(zoom or "sentence").strip().lower()
    if z not in _ZOOM_DEFAULTS:
        z = "sentence"

    if z == "word":
        eff_size = int(size) if (size is not None and int(size) > 0) else _ZOOM_DEFAULTS["word"]
    elif z == "block":
        eff_size = int(size) if (size is not None and int(size) > 0) else _ZOOM_DEFAULTS["block"]
    elif z == "sentence":
        eff_size = int(size) if (size is not None and int(size) >= 0) else _ZOOM_DEFAULTS["sentence"]
    elif z == "line":
        eff_size = max(0, int(size)) if size is not None else 0
    else:
        eff_size = 0

    if n == 0:
        return {
            "snippet": "",
            "zoom": z,
            "span_size": eff_size,
            "full_chars": 0,
            "truncated": False,
        }

    m0 = max(0, min(int(match_start), n))
    m1 = max(m0, min(int(match_end), n))

    if z == "turn":
        return {
            "snippet": src,
            "zoom": z,
            "span_size": 0,
            "full_chars": n,
            "truncated": False,
        }

    if z == "word":
        toks = [(m.start(), m.end()) for m in re.finditer(r"\S+", src)]
        if not toks:
            return {
                "snippet": "",
                "zoom": z,
                "span_size": eff_size,
                "full_chars": n,
                "truncated": False,
            }
        i_first = None
        i_last = None
        for idx, (ts, te) in enumerate(toks):
            if te > m0 and ts < max(m1, m0 + 1):
                if i_first is None:
                    i_first = idx
                i_last = idx
        if i_first is None:
            # Match fell on whitespace; anchor on nearest token at or after m0
            for idx, (ts, _te) in enumerate(toks):
                if ts >= m0:
                    i_first = i_last = idx
                    break
            if i_first is None:
                i_first = i_last = len(toks) - 1
        assert i_last is not None
        lo = max(0, i_first - eff_size)
        hi = min(len(toks) - 1, i_last + eff_size)
        snippet = src[toks[lo][0]:toks[hi][1]]
        return {
            "snippet": snippet,
            "zoom": z,
            "span_size": eff_size,
            "full_chars": n,
            "truncated": (toks[lo][0] > 0 or toks[hi][1] < n),
        }

    if z == "sentence":
        segs = _split_sentence_spans(src)
        s_first = None
        s_last = None
        for idx, (ss, se) in enumerate(segs):
            if se > m0 and ss < max(m1, m0 + 1):
                if s_first is None:
                    s_first = idx
                s_last = idx
        if s_first is None:
            for idx, (ss, _se) in enumerate(segs):
                if ss >= m0:
                    s_first = s_last = idx
                    break
            if s_first is None:
                s_first = s_last = len(segs) - 1
        assert s_last is not None
        lo = max(0, s_first - eff_size)
        hi = min(len(segs) - 1, s_last + eff_size)
        c_start = segs[lo][0]
        c_end = segs[hi][1]
        snippet = src[c_start:c_end].strip()
        return {
            "snippet": snippet,
            "zoom": z,
            "span_size": eff_size,
            "full_chars": n,
            "truncated": (c_start > 0 or c_end < n),
        }

    # z in ("line", "block")
    lines = src.splitlines(keepends=True)
    if not lines:
        return {
            "snippet": "",
            "zoom": z,
            "span_size": eff_size,
            "full_chars": n,
            "truncated": False,
        }
    line_spans: list[tuple[int, int]] = []
    pos = 0
    for ln in lines:
        end_p = pos + len(ln)
        line_spans.append((pos, end_p))
        pos = end_p
    l_first = None
    l_last = None
    for idx, (ls, le) in enumerate(line_spans):
        if le > m0 and ls < max(m1, m0 + 1):
            if l_first is None:
                l_first = idx
            l_last = idx
    if l_first is None:
        l_first = l_last = len(line_spans) - 1
    assert l_last is not None
    lo = max(0, l_first - eff_size)
    hi = min(len(line_spans) - 1, l_last + eff_size)
    c_start = line_spans[lo][0]
    c_end = line_spans[hi][1]
    snippet = src[c_start:c_end].rstrip("\r\n")
    return {
        "snippet": snippet,
        "zoom": z,
        "span_size": eff_size,
        "start_line": lo + 1,
        "end_line": hi + 1,
        "full_chars": n,
        "truncated": (lo > 0 or hi < len(line_spans) - 1),
    }


def _run_git(repo_dir: Path, args: list[str], timeout: float = 20.0) -> subprocess.CompletedProcess:
    kwargs: dict[str, Any] = {
        "cwd": str(repo_dir),
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": timeout,
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.run(["git", *args], **kwargs)


def _find_enclosing_git_repo(start_dir: Path) -> Path | None:
    """Walk upward from start_dir and return the nearest directory containing .git (ignoring drive/filesystem roots)."""
    start = Path(start_dir).resolve()
    for parent in (start, *start.parents):
        if parent == parent.parent:
            continue
        if (parent / ".git").exists():
            return parent
    return None


def _ensure_git_repo(repo_dir: Path) -> tuple[bool, str]:
    if not shutil.which("git"):
        return False, "git executable not found on PATH"
    enclosing = _find_enclosing_git_repo(repo_dir)
    if enclosing is not None:
        repo_dir = enclosing
    git_dir = repo_dir / ".git"
    if not git_dir.exists():
        gitignore = repo_dir / ".gitignore"
        if not gitignore.exists():
            gitignore.write_text(_DEFAULT_GITIGNORE, encoding="utf-8")
        r = _run_git(repo_dir, ["init"])
        if r.returncode != 0:
            return False, (r.stderr or r.stdout or "git init failed").strip()
        # Ensure local user.name/email exist so commits never fail on fresh machines
        _run_git(repo_dir, ["config", "user.name", "Chat Context Control Panel"])
        _run_git(repo_dir, ["config", "user.email", "control-panel@chat-context.local"])
    else:
        # Ensure user.name/email are set locally if not set globally
        r_name = _run_git(repo_dir, ["config", "user.name"])
        if r_name.returncode != 0 or not r_name.stdout.strip():
            _run_git(repo_dir, ["config", "user.name", "Chat Context Control Panel"])
        r_mail = _run_git(repo_dir, ["config", "user.email"])
        if r_mail.returncode != 0 or not r_mail.stdout.strip():
            _run_git(repo_dir, ["config", "user.email", "control-panel@chat-context.local"])
    return True, ""


def _prune_checkpoint_refs(repo: Path, keep: int = 50) -> None:
    """Keep only the newest `keep` refs under refs/chat-context/checkpoints/."""
    r = _run_git(
        repo,
        [
            "for-each-ref",
            "--sort=-creatordate",
            "--format=%(refname)",
            "refs/chat-context/checkpoints",
        ],
    )
    if r.returncode != 0:
        return
    refs = [ln.strip() for ln in (r.stdout or "").splitlines() if ln.strip()]
    for stale_ref in refs[max(1, int(keep)):]:
        _run_git(repo, ["update-ref", "-d", stale_ref])


def git_checkpoint(repo_dir: Path | None = None, message: str = "") -> dict[str, Any]:
    """Snapshot uncommitted changes to refs/chat-context/checkpoints/ without committing on HEAD."""
    base = Path(repo_dir or ROOT_DIR).resolve()
    repo = _find_enclosing_git_repo(base) or base
    ok, err = _ensure_git_repo(repo)
    if not ok:
        return {"ok": False, "error": err}

    st = _run_git(repo, ["status", "--porcelain"])
    if st.returncode != 0:
        return {"ok": False, "error": (st.stderr or st.stdout or "git status failed").strip()}

    ts_utc = datetime.now(timezone.utc)
    ts = ts_utc.strftime("%Y-%m-%d %H:%M:%SZ")
    msg = (message or "").strip() or f"chore(checkpoint): pre-MCP snapshot {ts}"

    head_full = _run_git(repo, ["rev-parse", "--verify", "HEAD"])
    head_oid = head_full.stdout.strip() if head_full.returncode == 0 else ""
    head_hash = head_oid[:7]

    if not st.stdout.strip():
        return {
            "ok": True,
            "committed": False,
            "checkpointed": False,
            "clean": True,
            "commit_hash": head_hash,
            "message": "Working tree already clean",
        }

    # Build a temporary index snapshot so HEAD and the active branch index stay untouched.
    # Seeding from .git/index preserves Git's stat cache so `git add -A` only re-hashes dirty files.
    tmp_index = Path(tempfile.gettempdir()) / f"ctx_ckpt_idx_{os.getpid()}_{uuid.uuid4().hex[:8]}"
    env = dict(os.environ)
    env["GIT_INDEX_FILE"] = str(tmp_index)
    win_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        real_index = repo / ".git" / "index"
        has_unmerged = any(
            ln[:2] in ("DD", "AU", "UD", "UA", "DU", "AA", "UU")
            for ln in st.stdout.splitlines()
            if len(ln) >= 2
        )
        seeded_from_real = False
        if real_index.is_file() and not has_unmerged:
            try:
                shutil.copy2(real_index, tmp_index)
                seeded_from_real = True
            except OSError:
                seeded_from_real = False
        if not seeded_from_real and head_oid:
            subprocess.run(
                ["git", "read-tree", head_oid],
                cwd=str(repo),
                env=env,
                capture_output=True,
                text=True,
                timeout=20.0,
                creationflags=win_flags,
            )
        add_r = subprocess.run(
            ["git", "add", "-A"],
            cwd=str(repo),
            env=env,
            capture_output=True,
            text=True,
            timeout=30.0,
            creationflags=win_flags,
        )
        if add_r.returncode != 0 and seeded_from_real:
            # Fallback to a clean read-tree index if the copied index could not be updated.
            try:
                tmp_index.unlink(missing_ok=True)
            except OSError:
                pass
            if head_oid:
                subprocess.run(
                    ["git", "read-tree", head_oid],
                    cwd=str(repo),
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=20.0,
                    creationflags=win_flags,
                )
            add_r = subprocess.run(
                ["git", "add", "-A"],
                cwd=str(repo),
                env=env,
                capture_output=True,
                text=True,
                timeout=30.0,
                creationflags=win_flags,
            )
        if add_r.returncode != 0:
            return {"ok": False, "error": (add_r.stderr or add_r.stdout or "git add failed").strip()}

        tree_r = subprocess.run(
            ["git", "write-tree"],
            cwd=str(repo),
            env=env,
            capture_output=True,
            text=True,
            timeout=20.0,
            creationflags=win_flags,
        )
        if tree_r.returncode != 0 or not tree_r.stdout.strip():
            return {"ok": False, "error": (tree_r.stderr or tree_r.stdout or "git write-tree failed").strip()}
        tree_oid = tree_r.stdout.strip()

        commit_args = ["git", "commit-tree", tree_oid, "-m", msg]
        if head_oid:
            commit_args.extend(["-p", head_oid])
        ct_r = subprocess.run(
            commit_args,
            cwd=str(repo),
            env=env,
            capture_output=True,
            text=True,
            timeout=20.0,
            creationflags=win_flags,
        )
        if ct_r.returncode != 0 or not ct_r.stdout.strip():
            return {"ok": False, "error": (ct_r.stderr or ct_r.stdout or "git commit-tree failed").strip()}
        snap_oid = ct_r.stdout.strip()
    except subprocess.TimeoutExpired as exc:
        return {"ok": False, "error": f"git checkpoint timed out: {exc}"}
    finally:
        try:
            tmp_index.unlink(missing_ok=True)
        except OSError:
            pass

    ref_name = f"refs/chat-context/checkpoints/{ts_utc.strftime('%Y%m%dT%H%M%SZ')}_{uuid.uuid4().hex[:8]}"
    upd_r = _run_git(repo, ["update-ref", ref_name, snap_oid])
    if upd_r.returncode != 0:
        return {"ok": False, "error": (upd_r.stderr or upd_r.stdout or "git update-ref failed").strip()}
    _prune_checkpoint_refs(repo, keep=50)

    short_snap = snap_oid[:7]
    try:
        save_self_dev_config(
            {
                "last_checkpoint_hash": short_snap,
                "last_checkpoint_ref": ref_name,
                "last_checkpoint_at": ts,
            },
            root_dir=repo,
        )
    except Exception:
        pass
    return {
        "ok": True,
        "committed": False,
        "checkpointed": True,
        "clean": False,
        "commit_hash": short_snap,
        "checkpoint_oid": snap_oid,
        "checkpoint_ref": ref_name,
        "head_hash": head_hash,
        "message": msg,
    }


def git_rollback_to(repo_dir: Path | None = None, commit_hash: str = "") -> dict[str, Any]:
    """Restore tracked files cleanly from a saved checkpoint commit without destructive reset."""
    base = Path(repo_dir or ROOT_DIR).resolve()
    repo = _find_enclosing_git_repo(base) or base
    if not (repo / ".git").exists():
        return {"ok": False, "error": "No git repository found in project folder"}
    target = (commit_hash or "").strip()
    if not target:
        cfg = load_self_dev_config(repo)
        target = str(cfg.get("last_checkpoint_hash") or "HEAD").strip() or "HEAD"
    if not re.match(r"^[0-9a-fA-F]{4,40}$|^HEAD(?:~\d+)?$", target):
        return {"ok": False, "error": f"Invalid git ref: {target}"}

    try:
        chk = _run_git(repo, ["cat-file", "-e", f"{target}^{{commit}}"])
        if chk.returncode != 0:
            return {"ok": False, "error": f"Git commit not found: {target}"}
        r = _run_git(repo, ["restore", f"--source={target}", "--worktree", "--", "."])
        if r.returncode != 0:
            return {"ok": False, "error": (r.stderr or r.stdout or "git restore failed").strip()}
    except subprocess.TimeoutExpired as exc:
        return {"ok": False, "error": f"git rollback timed out: {exc}"}
    return {
        "ok": True,
        "restored_to": target,
    }


def _resolve_writable_file(path_str: str, cfg: dict[str, Any], root_dir: Path) -> tuple[Path | None, Path | None, str]:
    raw = (path_str or "").strip()
    if not raw:
        return None, None, "path is required"
    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = root_dir / candidate
    try:
        resolved = candidate.resolve()
    except Exception as exc:
        return None, None, f"Invalid path: {exc}"

    allowed_roots = [Path(f).resolve() for f in (cfg.get("writable_folders") or []) if str(f).strip()]
    if not allowed_roots:
        return None, None, "No writable_folders configured. Enable 'Allow MCP File Edits' in the Control Panel first."

    matched_root = None
    for ar in allowed_roots:
        try:
            rel = resolved.relative_to(ar)
            matched_root = ar
            for part in rel.parts:
                if part.lower() in _FORBIDDEN_PARTS:
                    return None, None, f"Refusing to modify protected path segment: {part}"
            low_name = resolved.name.lower()
            if (
                low_name in _FORBIDDEN_FILENAMES
                or low_name.startswith(".env.")
                or low_name.endswith(_FORBIDDEN_SUFFIXES)
            ):
                return None, None, f"Refusing to modify protected config/secret file: {resolved.name}"
            break
        except ValueError:
            continue

    if matched_root is None:
        return None, None, "Path is outside configured writable_folders allowlist"
    return resolved, matched_root, ""


def _validate_syntax(file_path: Path) -> tuple[bool, str]:
    suf = file_path.suffix.lower()
    if suf == ".py":
        try:
            py_compile.compile(str(file_path), doraise=True)
            return True, ""
        except Exception as exc:
            return False, str(exc)
    if suf in (".js", ".mjs", ".cjs") and shutil.which("node"):
        kw: dict[str, Any] = {"capture_output": True, "text": True, "timeout": 10}
        if os.name == "nt":
            kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            res = subprocess.run(["node", "--check", str(file_path)], **kw)
        except subprocess.TimeoutExpired:
            return False, "JS syntax check timed out after 10s"
        if res.returncode != 0:
            return False, (res.stderr or res.stdout or "JS syntax check failed").strip()
    return True, ""


def _validate_syntax_text(file_path: Path, text: str) -> tuple[bool, str]:
    """In-memory syntax validation prior to touching disk."""
    suf = file_path.suffix.lower()
    if suf == ".py":
        try:
            ast.parse(text, filename=str(file_path))
            return True, ""
        except SyntaxError as exc:
            return False, f"{exc.msg} (line {exc.lineno})"
    if suf == ".json":
        try:
            json.loads(text)
            return True, ""
        except Exception as exc:
            return False, str(exc)
    return True, ""


_VALID_HUNK_MODES = {"replace", "insert_after", "insert_before", "delete"}


def _apply_multi_hunk_edits(original: str, edits: list[dict[str, Any]]) -> tuple[str | None, str]:
    """Resolve all hunk spans against `original`, reject overlaps, and apply bottom-up.

    Each hunk accepts either:
      - `old_text`: exact unique substring match, OR
      - `start_line` (+ optional `end_line`, default `start_line`), optionally guarded by
        `expect_prefix` / `expect_contains`.
    """
    if not isinstance(edits, list) or not edits:
        return None, "edits must be a non-empty list of objects"

    line_offsets: list[tuple[int, int]] | None = None
    resolved_hunks: list[tuple[int, int, int, int, str, int]] = []
    for idx, edit in enumerate(edits):
        if not isinstance(edit, dict):
            return None, f"edit[{idx}] must be an object"
        old_text = str(edit.get("old_text") or "")
        new_text = str(edit.get("new_text") or "")
        mode = str(edit.get("mode") or "replace").strip().lower()
        if mode not in _VALID_HUNK_MODES:
            return None, f"edit[{idx}] has invalid mode {mode!r}; expected one of {sorted(_VALID_HUNK_MODES)}"
        raw_s = edit.get("start_line")
        raw_e = edit.get("end_line")
        has_line_range = raw_s not in (None, "", 0, "0")

        if old_text:
            count = original.count(old_text)
            if count == 0:
                return None, f"edit[{idx}] old_text not found in file"
            if count > 1:
                return None, f"edit[{idx}] old_text matched {count} times; provide more surrounding context"
            start = original.find(old_text)
            end = start + len(old_text)
            orig_slice = old_text
        elif has_line_range:
            if line_offsets is None:
                line_offsets = []
                pos = 0
                for ln_raw in original.splitlines(keepends=True):
                    line_offsets.append((pos, pos + len(ln_raw)))
                    pos += len(ln_raw)
            try:
                s_ln = int(raw_s)
                e_ln = int(raw_e) if raw_e not in (None, "", 0, "0") else s_ln
            except (TypeError, ValueError):
                return None, f"edit[{idx}] has invalid start_line/end_line"
            if s_ln < 1 or s_ln > len(line_offsets):
                return None, f"edit[{idx}] start_line {s_ln} out of range (1..{len(line_offsets)})"
            if e_ln < s_ln or e_ln > len(line_offsets):
                return None, f"edit[{idx}] end_line {e_ln} out of range ({s_ln}..{len(line_offsets)})"
            start = line_offsets[s_ln - 1][0]
            end = line_offsets[e_ln - 1][1]
            orig_slice = original[start:end]
            expect_prefix = str(edit.get("expect_prefix") or "")
            expect_contains = str(edit.get("expect_contains") or "")
            if expect_prefix and not orig_slice.lstrip().startswith(expect_prefix.strip()):
                actual_head = orig_slice.splitlines()[0][:80] if orig_slice else ""
                return None, f"edit[{idx}] expect_prefix mismatch at line {s_ln}: got {actual_head!r}"
            if expect_contains and expect_contains not in orig_slice:
                actual_head = orig_slice.splitlines()[0][:80] if orig_slice else ""
                return None, f"edit[{idx}] expect_contains mismatch at lines {s_ln}-{e_ln}: got {actual_head!r}"
            if mode == "replace" and new_text and not new_text.endswith("\n") and orig_slice.endswith("\n"):
                new_text = new_text + "\n"
        else:
            return None, f"edit[{idx}] requires non-empty old_text or start_line"

        if mode == "replace":
            rep_start, rep_end, rep_text = start, end, new_text
        elif mode == "delete":
            rep_start, rep_end, rep_text = start, end, ""
        elif mode == "insert_after":
            rep_start, rep_end, rep_text = end, end, new_text
        else:  # insert_before
            rep_start, rep_end, rep_text = start, start, new_text
        resolved_hunks.append((start, end, rep_start, rep_end, rep_text, idx))

    # Reject overlapping match spans before applying any mutation
    by_start = sorted(resolved_hunks, key=lambda h: (h[0], h[1]))
    for a, b in zip(by_start, by_start[1:]):
        if a[1] > b[0]:
            return None, f"Overlapping edit spans between edit[{a[5]}] and edit[{b[5]}]"

    # Apply bottom-up so earlier edits never shift later span indices
    updated = original
    for _ms, _me, rep_start, rep_end, rep_text, _idx in sorted(resolved_hunks, key=lambda h: (h[2], h[3]), reverse=True):
        updated = updated[:rep_start] + rep_text + updated[rep_end:]
    return updated, ""


def _compact_patch_path(target: Path, root: Path) -> str:
    try:
        return str(target.relative_to(root)).replace("\\", "/")
    except ValueError:
        return str(target)


def _atomic_write_text(target: Path, content: str) -> None:
    """Atomically write UTF-8 text via temp file + fsync + os.replace in the target directory."""
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target.name}.",
        suffix=".tmp",
        dir=str(target.parent),
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, target)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def patch_local_file(
    *,
    path: str,
    old_text: str = "",
    new_text: str = "",
    start_line: int = 0,
    end_line: int = 0,
    expected_sha256: str = "",
    create_if_missing: bool = False,
    edits: list[dict[str, Any]] | None = None,
    reason: str = "",
    agent_id: str = "",
    stage: bool = False,
    non_blocking: bool = False,
    compact: bool = False,
    _bypass_stage: bool = False,
    root_dir: Path | None = None,
) -> dict[str, Any]:
    repo = Path(root_dir or ROOT_DIR).resolve()
    cfg = load_self_dev_config(repo)
    if not cfg.get("allow_local_write"):
        return {
            "ok": False,
            "error": "Local file edits are disabled. Tick 'Allow MCP File Edits' in the Chat Context Control Panel first.",
        }

    target, matched_root, err = _resolve_writable_file(path, cfg, repo)
    if err or target is None or matched_root is None:
        return {"ok": False, "error": err or "Path rejected"}

    caller_id = _sanitize_agent_id(agent_id)
    staged_mode = "create" if create_if_missing else ("multi_hunk" if edits is not None else ("line_range" if start_line > 0 and end_line >= start_line else "replace"))

    # Pre-validate patch payload before staging so invalid requests cannot stall the queue
    if create_if_missing and not target.is_file():
        if target.exists():
            return {"ok": False, "error": f"Path exists and is not a file: {target}"}
        if expected_sha256:
            return {"ok": False, "error": "Cannot use expected_sha256 when creating a new file"}
        if old_text or start_line > 0 or end_line > 0 or edits is not None:
            return {"ok": False, "error": "old_text, edits, and start_line/end_line must be empty when creating a new file"}
    elif not create_if_missing:
        if not target.is_file():
            if target.exists():
                return {"ok": False, "error": f"Path exists and is not a file: {target}"}
            norm_t_chk = _norm_lock_key(target)
            with _STAGED_LOCK:
                has_pending_create = any(
                    it.get("status", "pending") == "pending"
                    and bool(it.get("create_if_missing"))
                    and _norm_lock_key(str(it.get("path") or "")) == norm_t_chk
                    for it in _load_staged_edits_locked(repo)
                )
            if not has_pending_create:
                return {"ok": False, "error": f"File not found: {target}"}
        if edits is not None:
            if old_text or start_line > 0 or end_line > 0:
                return {"ok": False, "error": "Do not combine edits with old_text or start_line/end_line"}
            if not isinstance(edits, list) or not edits:
                return {"ok": False, "error": "edits must be a non-empty list of objects"}
        elif not old_text and not (start_line > 0 and end_line >= start_line):
            return {"ok": False, "error": "Provide edits, old_text (unique match), or start_line + end_line"}

    def _stage_this_edit() -> dict[str, Any]:
        entry = {
            "id": uuid.uuid4().hex[:10],
            "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
            "agent_id": caller_id,
            "path": str(target),
            "mode": staged_mode,
            "old_text": old_text,
            "new_text": new_text,
            "start_line": start_line,
            "end_line": end_line,
            "edits": edits,
            "create_if_missing": bool(create_if_missing),
            "expected_sha256": expected_sha256,
            "reason": (reason or "").strip()[:240],
            "status": "pending",
        }
        saved, pending = _enqueue_staged_edit(repo, entry)
        return {
            "ok": True,
            "status": "staged",
            "staged_id": saved["id"],
            "agent_id": caller_id,
            "path": str(target),
            "pending_for_file": pending,
        }

    if not _bypass_stage:
        if stage:
            return _stage_this_edit()
        norm_target = _norm_lock_key(target)
        with _STAGED_LOCK:
            has_pending = any(
                it.get("status", "pending") == "pending" and _norm_lock_key(str(it.get("path") or "")) == norm_target
                for it in _load_staged_edits_locked(repo)
            )
        if has_pending:
            return _stage_this_edit()

    file_lock = _get_file_lock(target)
    acquired = file_lock.acquire(blocking=not non_blocking)
    if not acquired:
        return _stage_this_edit()
    try:
        if not _bypass_stage:
            norm_target = _norm_lock_key(target)
            with _STAGED_LOCK:
                has_pending = any(
                    it.get("status", "pending") == "pending" and _norm_lock_key(str(it.get("path") or "")) == norm_target
                    for it in _load_staged_edits_locked(repo)
                )
            if has_pending:
                return _stage_this_edit()
        if not target.is_file():
            if target.exists():
                return {"ok": False, "error": f"Path exists and is not a file: {target}"}
            if not create_if_missing:
                return {"ok": False, "error": f"File not found: {target}"}
            if expected_sha256:
                return {"ok": False, "error": "Cannot use expected_sha256 when creating a new file"}
            if old_text or start_line > 0 or end_line > 0:
                return {"ok": False, "error": "old_text and start_line/end_line must be empty when creating a new file"}

            target.parent.mkdir(parents=True, exist_ok=True)

            # 1. Auto Git checkpoint BEFORE creating the file
            checkpoint_info: dict[str, Any] = {}
            if cfg.get("auto_git_checkpoint", True):
                git_root = _find_enclosing_git_repo(target.parent) or matched_root
                rel = str(target.relative_to(git_root))
                msg = f"chore(checkpoint): pre-MCP create {rel}" + (f" ({reason.strip()[:60]})" if reason.strip() else "")
                checkpoint_info = git_checkpoint(git_root, msg)

            # 2. Atomic write + syntax validation (remove newly created file on syntax error)
            _atomic_write_text(target, new_text)
            syntax_ok, syntax_err = _validate_syntax(target)
            if not syntax_ok:
                try:
                    target.unlink(missing_ok=True)
                except OSError:
                    pass
                return {
                    "ok": False,
                    "rolled_back": True,
                    "error": f"Syntax validation failed — rolled back new file automatically: {syntax_err}",
                }

            new_hash = _sha256_text(new_text)
            _append_edit_ledger(repo, {
                "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
                "agent_id": caller_id,
                "path": str(target),
                "mode": "create",
                "hunks": 1,
                "sha_before": "",
                "sha_after": new_hash,
                "reason": (reason or "").strip()[:240],
                "backup": "",
            })
            if compact:
                out_c: dict[str, Any] = {
                    "ok": True,
                    "created": True,
                    "path": _compact_patch_path(target, matched_root),
                    "sha256": new_hash,
                }
                cp_h = str(checkpoint_info.get("commit_hash") or checkpoint_info.get("checkpoint_oid") or "")[:7]
                if cp_h:
                    out_c["ckpt"] = cp_h
                return out_c
            return {
                "ok": True,
                "created": True,
                "agent_id": caller_id,
                "path": str(target),
                "old_sha256": "",
                "new_sha256": new_hash,
                "backup_path": "",
                "checkpoint": checkpoint_info,
            }

        original = target.read_text(encoding="utf-8")
        old_hash = _sha256_text(original)
        if expected_sha256 and expected_sha256.strip() != old_hash:
            return {
                "ok": False,
                "error": "expected_sha256 mismatch — file changed since last read",
                "current_sha256": old_hash,
            }

        # Apply multi-hunk edits, exact unique text replace, OR 1-indexed inclusive line range replace
        edit_mode = "replace"
        hunk_count = 1
        if edits is not None:
            if old_text or start_line > 0 or end_line > 0:
                return {"ok": False, "error": "Do not combine edits with old_text or start_line/end_line"}
            updated_opt, edit_err = _apply_multi_hunk_edits(original, edits)
            if edit_err or updated_opt is None:
                # Quote-normalization fallback for over-escaped JSON string edits
                norm_edits = []
                for ed in edits:
                    if isinstance(ed, dict):
                        ed_copy = dict(ed)
                        if isinstance(ed_copy.get("old_text"), str) and '\\"' in ed_copy["old_text"]:
                            ed_copy["old_text"] = ed_copy["old_text"].replace('\\"', '"')
                        if isinstance(ed_copy.get("new_text"), str) and '\\"' in ed_copy["new_text"]:
                            ed_copy["new_text"] = ed_copy["new_text"].replace('\\"', '"')
                        norm_edits.append(ed_copy)
                    else:
                        norm_edits.append(ed)
                norm_opt, norm_err = _apply_multi_hunk_edits(original, norm_edits)
                if not norm_err and norm_opt is not None:
                    updated_opt, edit_err = norm_opt, None
            if edit_err or updated_opt is None:
                hint_line = 0
                first_old = next((str(e.get("old_text") or "") for e in edits if isinstance(e, dict) and e.get("old_text")), "")
                if first_old:
                    anchor = first_old.splitlines()[0].strip()[:40]
                    if anchor:
                        for i, ln in enumerate(original.splitlines(), 1):
                            if anchor in ln:
                                hint_line = i
                                break
                return {
                    "ok": False,
                    "error": edit_err or "Multi-hunk edit failed",
                    "current_sha256": old_hash,
                    **({"nearest_line_hint": hint_line} if hint_line else {}),
                }
            updated = updated_opt
            edit_mode = "multi_hunk"
            hunk_count = len(edits)
        elif old_text:
            count = original.count(old_text)
            if count == 0 and '\\"' in old_text:
                norm_old = old_text.replace('\\"', '"')
                if original.count(norm_old) == 1:
                    old_text = norm_old
                    new_text = new_text.replace('\\"', '"') if '\\"' in new_text else new_text
                    count = 1
            if count == 0:
                anchor = old_text.splitlines()[0].strip()[:40]
                hint_line = next((i for i, ln in enumerate(original.splitlines(), 1) if anchor and anchor in ln), 0)
                return {
                    "ok": False,
                    "error": "old_text not found in file",
                    "current_sha256": old_hash,
                    **({"nearest_line_hint": hint_line} if hint_line else {}),
                }
            if count > 1:
                return {
                    "ok": False,
                    "error": f"old_text matched {count} times; provide more surrounding context so it matches uniquely",
                    "current_sha256": old_hash,
                }
            updated = original.replace(old_text, new_text, 1)
            edit_mode = "replace"
            hunk_count = 1
        elif start_line > 0 and end_line >= start_line:
            lines = original.splitlines(keepends=True)
            if end_line > len(lines):
                return {"ok": False, "error": f"end_line {end_line} exceeds file length {len(lines)}"}
            replacement = new_text
            if replacement and not replacement.endswith("\n") and lines[end_line - 1].endswith("\n"):
                replacement += "\n"
            updated = "".join(lines[: start_line - 1]) + replacement + "".join(lines[end_line:])
            edit_mode = "line_range"
            hunk_count = 1
        else:
            return {"ok": False, "error": "Provide edits, old_text (unique match), or start_line + end_line"}

        # Pre-flight in-memory syntax validation (avoids checkpoint/backup/write on syntax error)
        pre_ok, pre_err = _validate_syntax_text(target, updated)
        if not pre_ok:
            return {
                "ok": False,
                "rolled_back": True,
                "error": f"Syntax validation failed before write: {pre_err}",
                "current_sha256": old_hash,
            }

        # 1. Auto Git checkpoint BEFORE touching the file
        checkpoint_info: dict[str, Any] = {}
        if cfg.get("auto_git_checkpoint", True):
            git_root = _find_enclosing_git_repo(target.parent) or matched_root
            rel = str(target.relative_to(git_root))
            msg = f"chore(checkpoint): pre-MCP edit {rel}" + (f" ({reason.strip()[:60]})" if reason.strip() else "")
            checkpoint_info = git_checkpoint(git_root, msg)

        # 2. Timestamped backup in data/backups/
        backup_dir = repo / "data" / "backups"
        backup_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
        short_h = old_hash[:8]
        backup_path = backup_dir / f"{ts}_{short_h}_{target.name}.bak"
        _atomic_write_text(backup_path, original)

        # 3. Atomically write new content & run syntax check (auto-rollback on error)
        _atomic_write_text(target, updated)
        syntax_ok, syntax_err = _validate_syntax(target)
        if not syntax_ok:
            _atomic_write_text(target, original)
            return {
                "ok": False,
                "rolled_back": True,
                "error": f"Syntax validation failed — rolled back automatically: {syntax_err}",
                "current_sha256": old_hash,
            }

        new_hash = _sha256_text(updated)
        _append_edit_ledger(repo, {
            "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
            "agent_id": caller_id,
            "path": str(target),
            "mode": edit_mode,
            "hunks": hunk_count,
            "sha_before": old_hash,
            "sha_after": new_hash,
            "reason": (reason or "").strip()[:240],
            "backup": str(backup_path),
        })
        if compact:
            out_p: dict[str, Any] = {
                "ok": True,
                "path": _compact_patch_path(target, matched_root),
                "hunks": hunk_count,
                "sha256": new_hash,
            }
            cp_h = str(checkpoint_info.get("commit_hash") or checkpoint_info.get("checkpoint_oid") or "")[:7]
            if cp_h:
                out_p["ckpt"] = cp_h
            return out_p
        return {
            "ok": True,
            "agent_id": caller_id,
            "path": str(target),
            "old_sha256": old_hash,
            "new_sha256": new_hash,
            "backup_path": str(backup_path),
            "checkpoint": checkpoint_info,
        }
    finally:
        file_lock.release()


def patch_local_files_batch(
    patches: list[dict[str, Any]],
    *,
    reason: str = "",
    agent_id: str = "",
    stage: bool = False,
    compact: bool = False,
    root_dir: Path | None = None,
) -> dict[str, Any]:
    """All-or-nothing multi-file atomic batch edit with deadlock-free sorted per-file locking.

    Phase 1 validates every target path, writable/forbidden guard, SHA-256 guard,
    hunk uniqueness/non-overlap, and in-memory syntax check BEFORE touching disk.
    Phase 2 checkpoints enclosing git repos, writes backups, atomically writes all
    modified files, and rolls back every already-written file if any write or
    post-write syntax check fails.
    """
    repo = Path(root_dir or ROOT_DIR).resolve()
    cfg = load_self_dev_config(repo)
    if not cfg.get("allow_local_write"):
        return {
            "ok": False,
            "error": "Local file edits are disabled. Tick 'Allow MCP File Edits' in the Chat Context Control Panel first.",
        }
    if not isinstance(patches, list) or not patches:
        return {"ok": False, "error": "patches must be a non-empty list of objects"}

    # stage=true (batch-wide or on any item) parks every patch; nothing is written to disk.
    if stage or any(isinstance(it, dict) and it.get("stage") for it in patches):
        queued: list[dict[str, Any]] = []
        for p_idx, item in enumerate(patches):
            if isinstance(item, dict):
                res = patch_local_file(
                    path=str(item.get("path") or ""),
                    old_text=str(item.get("old_text") or ""),
                    new_text=str(item.get("new_text") or ""),
                    start_line=int(item.get("start_line") or 0),
                    end_line=int(item.get("end_line") or 0),
                    expected_sha256=str(item.get("expected_sha256") or ""),
                    create_if_missing=bool(item.get("create_if_missing", False)),
                    edits=item.get("edits"),
                    reason=reason,
                    agent_id=str(item.get("agent_id") or "") or agent_id,
                    stage=True,
                    root_dir=repo,
                )
            else:
                res = {"ok": False, "error": "must be an object"}
            if res.get("status") != "staged":
                # All-or-nothing: remove what this batch already queued.
                for q in queued:
                    drop_staged_edit(q["staged_id"], root_dir=repo)
                return {"ok": False, "error": f"patches[{p_idx}]: {res.get('error') or 'could not stage'}"}
            queued.append({"staged_id": res["staged_id"], "path": res["path"]})
        return {"ok": True, "status": "staged", "count": len(queued), "staged": queued}

    batch_caller_id = _sanitize_agent_id(agent_id)
    resolved_items: list[tuple[int, dict[str, Any], Path, Path]] = []
    seen_targets: set[str] = set()
    grouped: dict[str, list[tuple[int, dict[str, Any], Path, Path]]] = {}
    for p_idx, item in enumerate(patches):
        if not isinstance(item, dict):
            return {"ok": False, "error": f"patches[{p_idx}] must be an object"}
        raw_path = str(item.get("path") or "").strip()
        target, matched_root, err = _resolve_writable_file(raw_path, cfg, repo)
        if err or target is None or matched_root is None:
            return {"ok": False, "error": f"patches[{p_idx}] ({raw_path}): {err or 'Path rejected'}", "failed_path": raw_path}
        norm_t = _norm_lock_key(target)
        grouped.setdefault(norm_t, []).append((p_idx, item, target, matched_root))
        seen_targets.add(norm_t)
    for norm_t, group in grouped.items():
        if len(group) == 1:
            p_idx, item, target, matched_root = group[0]
            resolved_items.append((p_idx, item, target, matched_root))
            continue
        # Multiple hunks for the same file: merge into one multi-hunk (edits) item
        first_idx, first_item, target, matched_root = group[0]
        edits: list[dict[str, Any]] = []
        sha_values: set[str] = set()
        for p_idx, item, _t, _r in group:
            if (
                item.get("edits") is not None
                or int(item.get("start_line") or 0) > 0
                or int(item.get("end_line") or 0) > 0
                or bool(item.get("create_if_missing"))
            ):
                return {"ok": False, "error": f"patches[{p_idx}] ({target}): multiple hunks for one file must be old_text/new_text pairs; combine them into one patches item with edits=[...]", "failed_path": str(target)}
            old_text = str(item.get("old_text") or "")
            if not old_text:
                return {"ok": False, "error": f"patches[{p_idx}] ({target}): same-file hunk is missing old_text", "failed_path": str(target)}
            edits.append({"old_text": old_text, "new_text": str(item.get("new_text") or "")})
            sha = str(item.get("expected_sha256") or "").strip()
            if sha:
                sha_values.add(sha)
        if len(sha_values) > 1:
            return {"ok": False, "error": f"patches for {target}: conflicting expected_sha256 values across same-file hunks", "failed_path": str(target)}
        merged = dict(first_item)
        merged.pop("old_text", None)
        merged.pop("new_text", None)
        merged["edits"] = edits
        if sha_values:
            merged["expected_sha256"] = next(iter(sha_values))
        else:
            merged.pop("expected_sha256", None)
        resolved_items.append((first_idx, merged, target, matched_root))

    staged: list[dict[str, Any]] = []
    with contextlib.ExitStack() as lock_stack:
        for norm_key in sorted(seen_targets):
            lock_stack.enter_context(_get_file_lock(norm_key))

        # Prevent batch edits from jumping ahead of pending staged edits on any target file
        with _STAGED_LOCK:
            blocking_staged = [
                _summarize_staged_entry(it)
                for it in _load_staged_edits_locked(repo)
                if it.get("status", "pending") == "pending"
                and _norm_lock_key(str(it.get("path") or "")) in seen_targets
            ]
        if blocking_staged:
            return {
                "ok": False,
                "status": "blocked_by_staged",
                "error": f"Pending staged edit(s) exist for {len(blocking_staged)} target file(s); apply or drop them before running a batch edit",
                "pending_staged": blocking_staged,
            }

        # Phase 1: full in-memory validation for every file
        for p_idx, item, target, matched_root in resolved_items:
            create_if_missing = bool(item.get("create_if_missing", False))
            edits_list = item.get("edits")
            old_text = str(item.get("old_text") or "")
            new_text = str(item.get("new_text") or "")
            start_line = int(item.get("start_line") or 0)
            end_line = int(item.get("end_line") or 0)
            exp_sha = str(item.get("expected_sha256") or "").strip()
            item_agent_id = _sanitize_agent_id(str(item.get("agent_id") or "") or batch_caller_id)

            is_create = False
            hunk_count = 1
            if not target.is_file():
                if target.exists():
                    return {"ok": False, "error": f"patches[{p_idx}] ({target}): Path exists and is not a file", "failed_path": str(target)}
                if not create_if_missing:
                    return {"ok": False, "error": f"File not found: {target}", "failed_path": str(target)}
                if exp_sha:
                    return {"ok": False, "error": f"patches[{p_idx}] ({target}): Cannot use expected_sha256 when creating a new file", "failed_path": str(target)}
                if old_text or start_line > 0 or end_line > 0 or edits_list is not None:
                    return {"ok": False, "error": f"patches[{p_idx}] ({target}): old_text, edits, and start_line/end_line must be empty when creating a new file", "failed_path": str(target)}
                is_create = True
                original = ""
                old_hash = ""
                updated = new_text
            else:
                original = target.read_text(encoding="utf-8")
                old_hash = _sha256_text(original)
                if exp_sha and exp_sha != old_hash:
                    return {
                        "ok": False,
                        "error": f"expected_sha256 mismatch for {target}",
                        "failed_path": str(target),
                        "current_sha256": old_hash,
                    }

                if edits_list is not None:
                    if old_text or start_line > 0 or end_line > 0:
                        return {"ok": False, "error": f"patches[{p_idx}] ({target}): do not combine edits with old_text or start_line/end_line", "failed_path": str(target)}
                    updated_opt, edit_err = _apply_multi_hunk_edits(original, edits_list)
                    if edit_err or updated_opt is None:
                        return {"ok": False, "error": f"patches[{p_idx}] ({target}): {edit_err}", "failed_path": str(target)}
                    updated = updated_opt
                    hunk_count = len(edits_list)
                elif old_text:
                    cnt = original.count(old_text)
                    if cnt == 0:
                        return {"ok": False, "error": f"patches[{p_idx}] ({target}): old_text not found", "failed_path": str(target)}
                    if cnt > 1:
                        return {"ok": False, "error": f"patches[{p_idx}] ({target}): old_text matched {cnt} times", "failed_path": str(target)}
                    updated = original.replace(old_text, new_text, 1)
                elif start_line > 0 and end_line >= start_line:
                    lines = original.splitlines(keepends=True)
                    if end_line > len(lines):
                        return {"ok": False, "error": f"patches[{p_idx}] ({target}): end_line {end_line} exceeds file length {len(lines)}", "failed_path": str(target)}
                    replacement = new_text
                    if replacement and not replacement.endswith("\n") and lines[end_line - 1].endswith("\n"):
                        replacement += "\n"
                    updated = "".join(lines[: start_line - 1]) + replacement + "".join(lines[end_line:])
                else:
                    return {"ok": False, "error": f"patches[{p_idx}] ({target}): provide edits, old_text, or start_line+end_line", "failed_path": str(target)}

            pre_ok, pre_err = _validate_syntax_text(target, updated)
            if not pre_ok:
                return {
                    "ok": False,
                    "rolled_back": False,
                    "error": f"patches[{p_idx}] ({target}): syntax validation failed before write: {pre_err}",
                    "failed_path": str(target),
                }

            staged.append({
                "target": target,
                "matched_root": matched_root,
                "created": is_create,
                "original": original,
                "updated": updated,
                "old_hash": old_hash,
                "new_hash": _sha256_text(updated),
                "hunks": hunk_count,
                "agent_id": item_agent_id,
            })

        # Phase 2: checkpoints (once per unique git root) + backups + atomic writes with rollback
        checkpoints: dict[str, dict[str, Any]] = {}
        if cfg.get("auto_git_checkpoint", True):
            for entry in staged:
                git_root = _find_enclosing_git_repo(entry["target"].parent) or entry["matched_root"]
                gk = os.path.normcase(str(git_root))
                if gk not in checkpoints:
                    msg = f"chore(checkpoint): pre-MCP batch edit ({len(staged)} file(s))" + (f" ({reason.strip()[:60]})" if reason.strip() else "")
                    checkpoints[gk] = git_checkpoint(git_root, msg)

        backup_dir = repo / "data" / "backups"
        backup_dir.mkdir(parents=True, exist_ok=True)
        written: list[dict[str, Any]] = []
        results: list[dict[str, Any]] = []

        try:
            for entry in staged:
                target = entry["target"]
                backup_path_str = ""
                if entry.get("created"):
                    target.parent.mkdir(parents=True, exist_ok=True)
                else:
                    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
                    backup_path = backup_dir / f"{ts}_{entry['old_hash'][:8]}_{target.name}.bak"
                    _atomic_write_text(backup_path, entry["original"])
                    backup_path_str = str(backup_path)
                _atomic_write_text(target, entry["updated"])
                entry["backup_path"] = backup_path_str
                written.append(entry)
                syn_ok, syn_err = _validate_syntax(target)
                if not syn_ok:
                    raise ValueError(f"Post-write syntax validation failed for {target}: {syn_err}")
                results.append({
                    "path": str(target),
                    "created": bool(entry.get("created")),
                    "agent_id": entry["agent_id"],
                    "old_sha256": entry["old_hash"],
                    "new_sha256": entry["new_hash"],
                    "backup_path": backup_path_str,
                })
        except Exception as exc:
            for entry in reversed(written):
                try:
                    if entry.get("created"):
                        entry["target"].unlink(missing_ok=True)
                    else:
                        _atomic_write_text(entry["target"], entry["original"])
                except Exception:
                    pass
            return {
                "ok": False,
                "rolled_back": True,
                "error": f"Batch edit failed — rolled back {len(written)} written file(s): {exc}",
            }

        for entry in written:
            _append_edit_ledger(repo, {
                "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
                "agent_id": entry["agent_id"],
                "path": str(entry["target"]),
                "mode": "batch_create" if entry.get("created") else "batch",
                "hunks": entry["hunks"],
                "sha_before": entry["old_hash"],
                "sha_after": entry["new_hash"],
                "reason": (reason or "").strip()[:240],
                "backup": entry.get("backup_path", ""),
            })

    if compact:
        compact_files: list[dict[str, Any]] = []
        for entry in written:
            item_c: dict[str, Any] = {
                "path": _compact_patch_path(entry["target"], entry["matched_root"]),
                "hunks": entry["hunks"],
                "sha256": entry["new_hash"],
            }
            if entry.get("created"):
                item_c["created"] = True
            compact_files.append(item_c)
        out_b: dict[str, Any] = {"ok": True, "count": len(compact_files), "files": compact_files}
        for cp in checkpoints.values():
            cp_h = str(cp.get("commit_hash") or cp.get("checkpoint_oid") or "")[:7]
            if cp_h:
                out_b["ckpt"] = cp_h
                break
        return out_b

    return {
        "ok": True,
        "count": len(results),
        "files": results,
        "checkpoints": list(checkpoints.values()),
    }


def write_server_state(
    state: str,
    *,
    reason: str = "",
    restart_seq: int = 0,
    port: int | None = None,
    root_dir: Path | None = None,
) -> dict[str, Any]:
    """Atomically write data/server_state.json for MCP waiting-room / client state checks."""
    repo = Path(root_dir or ROOT_DIR).resolve()
    norm_state = str(state or "stopped").strip().lower()
    if norm_state not in ("running", "restarting", "stopped"):
        norm_state = "stopped"
    payload = {
        "state": norm_state,
        "wait": norm_state == "restarting",
        "retry": norm_state == "restarting",
        "retry_after_s": 3 if norm_state == "restarting" else 0,
        "restart_seq": int(restart_seq or 0),
        "reason": (reason or "").strip()[:240],
        "port": int(port) if port is not None else int(os.environ.get("CHAT_CONTEXT_PORT") or 8767),
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
    }
    state_path = _resolve_server_state_path(repo)
    state_path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write_text(state_path, json.dumps(payload, indent=2, ensure_ascii=False))
    return payload


def _resolve_server_state_path(root_dir: Path | None = None) -> Path:
    """Resolve server_state.json path, honoring CHAT_CONTEXT_SERVER_STATE_PATH override."""
    override = str(os.environ.get("CHAT_CONTEXT_SERVER_STATE_PATH") or "").strip()
    if override:
        return Path(override).expanduser().resolve()
    repo = Path(root_dir or ROOT_DIR).resolve()
    return repo / "data" / "server_state.json"


def _waiting_room_bypassed_for_tests(root_dir: Path | None = None) -> bool:
    """Return True when running inside a unittest subprocess unless explicitly disabled."""
    raw = str(os.environ.get("CHAT_CONTEXT_SKIP_WAITING_ROOM") or "").strip().lower()
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    if root_dir is not None:
        try:
            if Path(root_dir).resolve() != ROOT_DIR.resolve():
                return False
        except OSError:
            pass
    if os.environ.get("CHAT_CONTEXT_UNITTEST") == "1":
        return True
    # Also detect pytest/unittest test runners if env wasn't explicitly set
    if "PYTEST_CURRENT_TEST" in os.environ:
        return True
    argv_low = [str(a).lower() for a in (sys.argv or ())]
    return any("unittest" in a or "pytest" in a for a in argv_low)


def read_server_state(root_dir: Path | None = None) -> dict[str, Any]:
    """Read data/server_state.json and report waiting-room guidance ('running', 'restarting', 'stopped')."""
    state_path = _resolve_server_state_path(root_dir)
    if not state_path.is_file():
        return {
            "ok": True,
            "state": "unknown",
            "wait": False,
            "retry": False,
            "retry_after_s": 0,
            "message": "Server state file not present yet",
        }
    try:
        raw = json.loads(state_path.read_text(encoding="utf-8", errors="replace"))
        if not isinstance(raw, dict):
            raise ValueError("Invalid server_state.json payload")
    except Exception as exc:
        return {"ok": False, "state": "unknown", "wait": False, "retry": False, "error": str(exc)}
    st = str(raw.get("state") or "unknown").strip().lower()
    if st == "restarting":
        msg = "Server is restarting; wait and retry"
        wait = True
        retry = True
    elif st == "stopped":
        msg = "Server is stopped; do not wait"
        wait = False
        retry = False
    elif st == "running":
        msg = "Server is running"
        wait = False
        retry = True
    else:
        msg = "Server state unknown"
        wait = False
        retry = False
    return {
        "ok": True,
        **raw,
        "state": st,
        "wait": wait,
        "retry": retry,
        "message": msg,
    }


def wait_for_server_ready(
    *,
    max_wait_s: float = 8.0,
    poll_interval_s: float = 0.5,
    port: int | None = None,
    root_dir: Path | None = None,
) -> dict[str, Any]:
    """Bounded MCP waiting room: pass if running, wait if restarting, fail fast if stopped."""
    import urllib.request

    repo = Path(root_dir or ROOT_DIR).resolve()
    if _waiting_room_bypassed_for_tests(root_dir=root_dir):
        return {
            "ok": True,
            "state": "test_isolated",
            "wait": False,
            "retry": True,
            "waited_s": 0.0,
            "message": "Bypassed waiting room for isolated unit test run",
        }
    snap = read_server_state(repo)
    st = str(snap.get("state") or "unknown").strip().lower()
    target_port = int(port or snap.get("port") or os.environ.get("CHAT_CONTEXT_PORT") or 8767)
    status_url = f"http://127.0.0.1:{target_port}/api/status"

    def _probe_port() -> bool:
        try:
            with urllib.request.urlopen(status_url, timeout=1.0) as resp:
                return 200 <= int(getattr(resp, "status", 200)) < 500
        except Exception:
            return False

    if st == "stopped":
        return {
            "ok": False,
            "state": "stopped",
            "wait": False,
            "retry": False,
            "waited_s": 0.0,
            "error": "Server is stopped; do not wait.",
        }

    if st == "running" or _probe_port():
        return {
            "ok": True,
            "state": "running",
            "wait": False,
            "retry": True,
            "waited_s": 0.0,
            "message": "Server is running",
        }

    if st != "restarting":
        return {
            "ok": True,
            "state": st,
            "wait": False,
            "retry": True,
            "waited_s": 0.0,
            "message": snap.get("message") or "Proceeding without waiting-room state",
        }

    deadline = time.time() + max(0.5, float(max_wait_s))
    interval = max(0.1, float(poll_interval_s))
    waited = 0.0
    while time.time() < deadline:
        time.sleep(interval)
        waited = round(time.time() - (deadline - max(0.5, float(max_wait_s))), 2)
        cur = read_server_state(repo)
        cur_st = str(cur.get("state") or "").strip().lower()
        if cur_st == "stopped":
            return {
                "ok": False,
                "state": "stopped",
                "wait": False,
                "retry": False,
                "waited_s": waited,
                "error": "Server stopped during restart; do not wait.",
            }
        if _probe_port() or cur_st == "running":
            return {
                "ok": True,
                "state": "running",
                "wait": False,
                "retry": True,
                "waited_s": waited,
                "message": "Server is running",
            }

    return {
        "ok": False,
        "state": "restarting",
        "wait": True,
        "retry": True,
        "retry_after_s": 3,
        "waited_s": round(max(0.5, float(max_wait_s)), 2),
        "error": "Server is restarting; wait and retry.",
    }


def run_local_tests(
    *,
    pattern: str = "test_*.py",
    root_dir: Path | None = None,
    timeout: float = 45.0,
) -> dict[str, Any]:
    repo = Path(root_dir or ROOT_DIR).resolve()
    cfg = load_self_dev_config(repo)
    if not cfg.get("allow_local_write") and not cfg.get("allow_mcp_restart"):
        return {
            "ok": False,
            "error": "Self-dev tools are disabled. Enable 'Allow MCP File Edits' or 'Allow MCP Restart' in the Control Panel first.",
        }
    raw_pat = (pattern or "test_*.py").strip()
    patterns = [p.strip() for p in raw_pat.split(",") if p.strip()]
    if not patterns:
        patterns = ["test_*.py"]
    for pat in patterns:
        if not re.match(r"^[A-Za-z0-9_*.-]+$", pat):
            return {"ok": False, "error": f"Invalid test pattern: {pat}"}

    t0 = time.time()
    py = sys.executable
    if py.lower().endswith("pythonw.exe"):
        cand = py[:-11] + "python.exe"
        if os.path.isfile(cand):
            py = cand
    env = dict(os.environ)
    env["CHAT_CONTEXT_UNITTEST"] = "1"
    kwargs: dict[str, Any] = {
        "cwd": str(repo),
        "capture_output": True,
        "text": True,
        "timeout": timeout,
        "env": env,
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if len(patterns) == 1:
        cmd = [py, "-m", "unittest", "discover", "-s", "tests", "-p", patterns[0], "-q"]
    else:
        runner_code = (
            "import sys, unittest; "
            "loader = unittest.TestLoader(); "
            "suite = unittest.TestSuite(); "
            "[suite.addTests(loader.discover('tests', pattern=p)) for p in sys.argv[1:]]; "
            "res = unittest.TextTestRunner(verbosity=1).run(suite); "
            "raise SystemExit(0 if res.wasSuccessful() else 1)"
        )
        cmd = [py, "-c", runner_code, *patterns]
    try:
        res = subprocess.run(cmd, **kwargs)
    except subprocess.TimeoutExpired as exc:
        def _as_text(val: Any) -> str:
            if isinstance(val, bytes):
                return val.decode("utf-8", errors="replace")
            return str(val or "")

        partial = (_as_text(exc.stdout) + "\n" + _as_text(exc.stderr)).strip()
        return {
            "ok": False,
            "timed_out": True,
            "timeout_s": timeout,
            "returncode": -1,
            "patterns": patterns,
            "elapsed_s": round(time.time() - t0, 2),
            "error": (
                f"Test run exceeded {timeout:.1f}s timeout. "
                "Pass targeted comma-separated test files (e.g. pattern='test_a.py,test_b.py') for faster runs."
            ),
            "output": partial[-4000:],
        }
    combined = ((res.stdout or "") + "\n" + (res.stderr or "")).strip()
    return {
        "ok": res.returncode == 0,
        "returncode": res.returncode,
        "patterns": patterns,
        "elapsed_s": round(time.time() - t0, 2),
        "output": combined[-4000:],
    }


_LOG_QUERY_TOKEN_RE = re.compile(r"([?&](?:token|api_key|key)=)([^&\s\"'\]\)]+)", re.IGNORECASE)
_LOG_BEARER_TOKEN_RE = re.compile(r"(Authorization[ \t]*:[ \t]*Bearer[ \t]+)([^\s\"',;\]\)]+)", re.IGNORECASE)
_LOG_COOKIE_SESSION_RE = re.compile(r"(\bctx_session=)([^;\s\"']+)", re.IGNORECASE)
_LOG_SHARE_KEY_RE = re.compile(r"\bctx_ro_[A-Za-z0-9_-]{8,}\b")
_LOG_API_KEY_PREFIX_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:"
    r"sk-(?:ant-|proj-|svcacct-|or-)?[A-Za-z0-9_-]{20,}"
    r"|sk_(?:live|test)_[0-9A-Za-z]{16,}"
    r"|AIza[0-9A-Za-z_-]{20,}"
    r"|(?:ghp|gho|ghu|ghs|ghr)_[0-9A-Za-z]{20,}"
    r"|github_pat_[0-9A-Za-z_]{20,}"
    r"|xox[baprs]-[0-9A-Za-z-]{10,}"
    r"|(?:AKIA|ASIA)[0-9A-Z]{16}"
    r")(?![A-Za-z0-9])"
)


def mask_secrets_in_log(text: str, api_token: str = "") -> str:
    """Always mask query tokens, Bearer tokens, session cookies, share keys, API keys, and exact API_TOKEN matches in log text."""
    if not text:
        return text
    out = _LOG_QUERY_TOKEN_RE.sub(r"\1[HIDDEN]", text)
    out = _LOG_BEARER_TOKEN_RE.sub(r"\1[HIDDEN]", out)
    out = _LOG_COOKIE_SESSION_RE.sub(r"\1[HIDDEN]", out)
    out = _LOG_SHARE_KEY_RE.sub("[HIDDEN_SHARE_KEY]", out)
    out = _LOG_API_KEY_PREFIX_RE.sub("[HIDDEN_KEY]", out)
    tok = (api_token or "").strip()
    if tok and len(tok) >= 4:
        out = out.replace(tok, "[HIDDEN]")
    return out


def _read_current_api_token(root_dir: Path | None = None) -> str:
    repo = Path(root_dir or ROOT_DIR).resolve()
    for env_name in ("CHAT_CONTEXT_TOKEN", "API_TOKEN"):
        val = (os.environ.get(env_name) or "").strip()
        if val:
            return val
    tok_file = repo / "data" / "api_token.txt"
    try:
        if tok_file.is_file():
            return tok_file.read_text(encoding="utf-8", errors="ignore").strip()
    except Exception:
        pass
    return ""


_POLL_NOISE_RE = re.compile(
    r'"GET /(?:api/open-tabs(?:/windows|/ghosts)?|api/staged-edits|api/memory/pending|api/reviews/modes|api/share-comments(?:\?[^"]*)?|api/tree\?compact=1|api/status|api/organize/stamp|favicon\.ico)\s+HTTP/1\.\d"\s+200\b',
    re.IGNORECASE,
)
_LOG_ERROR_RE = re.compile(
    r"(?:error|exception|traceback|failed|err_code=|isError=True|\b50\d\b|\b40[134]\b|warning|slow|malformed)",
    re.IGNORECASE,
)


def read_console_logs(
    lines: int = 40,
    root_dir: Path | None = None,
    *,
    query: str = "",
    errors_only: bool = False,
    raw: bool = False,
) -> dict[str, Any]:
    """Return the last N (1-500) console log lines, ALWAYS masked for API tokens/secrets.

    By default collapses repetitive 200 OK polling noise unless `raw=True`.
    """
    repo = Path(root_dir or ROOT_DIR).resolve()
    try:
        n = max(1, min(500, int(lines)))
    except Exception:
        n = 40

    candidates = [
        ("console_masked.log", repo / "data" / "console_masked.log"),
        ("server_console.log", repo / "data" / "server_console.log"),
    ]
    existing = [(name, p) for name, p in candidates if p.is_file()]
    if not existing:
        return {"ok": True, "source": None, "line_count": 0, "text": ""}

    # Pick the most recently updated log source so live console & server output stay fresh.
    source_name, log_path = max(existing, key=lambda item: item[1].stat().st_mtime)
    try:
        fsize = log_path.stat().st_size
        start_pos = max(0, fsize - (262144 if (query or errors_only or not raw) else 131072))
        with open(log_path, "r", encoding="utf-8", errors="replace") as lf:
            if start_pos > 0:
                lf.seek(start_pos)
                lf.readline()  # avoid returning a truncated leading line
            chunk = lf.read()
    except Exception as exc:
        return {"ok": False, "error": f"Failed to read console log: {exc}"}

    all_lines = chunk.splitlines()
    omitted_poll = 0
    if raw:
        selected = all_lines[-n:]
    else:
        filtered = all_lines
        if errors_only:
            filtered = [ln for ln in filtered if _LOG_ERROR_RE.search(ln)]
        q_str = str(query or "").strip()
        if q_str:
            try:
                q_rx = re.compile(q_str, re.IGNORECASE)
                filtered = [ln for ln in filtered if q_rx.search(ln)]
            except re.error:
                q_low = q_str.lower()
                filtered = [ln for ln in filtered if q_low in ln.lower()]
        collapsed: list[str] = []
        poll_run = 0
        for ln in filtered:
            if not q_str and _POLL_NOISE_RE.search(ln):
                poll_run += 1
                omitted_poll += 1
                continue
            if poll_run:
                collapsed.append(f"[... {poll_run} polling line(s) omitted ...]")
                poll_run = 0
            collapsed.append(ln)
        if poll_run:
            collapsed.append(f"[... {poll_run} polling line(s) omitted ...]")
        selected = collapsed[-n:]

    api_token = _read_current_api_token(repo)
    masked_lines = [mask_secrets_in_log(ln, api_token=api_token) for ln in selected]
    out: dict[str, Any] = {
        "ok": True,
        "source": source_name,
        "line_count": len(masked_lines),
        "text": "\n".join(masked_lines),
    }
    if omitted_poll > 0:
        out["omitted_poll_lines"] = omitted_poll
    return out


def request_server_restart(reason: str = "", root_dir: Path | None = None) -> dict[str, Any]:
    repo = Path(root_dir or ROOT_DIR).resolve()
    cfg = load_self_dev_config(repo)
    if not cfg.get("allow_mcp_restart"):
        return {
            "ok": False,
            "error": "MCP server restarts are disabled. Tick 'Allow MCP Restart' in the Chat Context Control Panel first.",
        }

    # Optional pre-restart Git checkpoint if enabled
    checkpoint_info: dict[str, Any] = {}
    if cfg.get("auto_git_checkpoint", True):
        checkpoint_info = git_checkpoint(repo, f"chore(checkpoint): pre-MCP restart ({reason.strip()[:60] or 'requested'})")

    sig_path = _restart_signal_path(repo)
    sig_path.parent.mkdir(parents=True, exist_ok=True)
    with _RESTART_LOCK:
        prev_seq = 0
        if sig_path.is_file():
            try:
                prev_seq = int(json.loads(sig_path.read_text(encoding="utf-8-sig")).get("seq", 0))
            except Exception:
                prev_seq = 0

        payload = {
            "seq": prev_seq + 1,
            "reason": (reason or "MCP requested restart").strip(),
            "requested_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "checkpoint_hash": checkpoint_info.get("commit_hash", ""),
        }
        _atomic_write_text(sig_path, json.dumps(payload, indent=2))
    return {"ok": True, "queued": True, **payload}


def read_restart_signal(root_dir: Path | None = None) -> dict[str, Any] | None:
    sig_path = _restart_signal_path(root_dir)
    if not sig_path.is_file():
        return None
    try:
        data = json.loads(sig_path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


_ZIP_EXCLUDE_DIRS = {
    ".git", ".venv", "venv", "data", "__pycache__", "node_modules", "versions",
    ".pytest_cache", ".mypy_cache", "canvases", "canvases - Copy", "drafts", "inbox",
    "dev_archive", "plugins",
}
_ZIP_EXCLUDE_REL_PATHS = {
    "ctx/timeline.py",
    "ui/timeline.html",
    "mcp_skill_pack/skills/chat-context-vft-research/SKILL.md",
}
_ZIP_EXCLUDE_EXTS = {".pyc", ".pyo", ".sqlite", ".sqlite-wal", ".sqlite-shm", ".db", ".log", ".zip", ".bak"}
_ZIP_EXCLUDE_FILENAMES = {
    ".env",
    "config.json",
    "api_token.txt",
    "rclone.conf",
    "sessions.json",
    "share_keys.json",
}


def package_version_zip(
    root_dir: Path | None = None,
    version: str | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Create versions/chat_context_v<VERSION>.zip directly inside the repo (creating versions/ if needed)."""
    import zipfile

    repo = Path(root_dir or ROOT_DIR).resolve()
    ver = (version or "").strip()
    if not ver:
        vf = repo / "VERSION"
        ver = vf.read_text(encoding="utf-8").strip() if vf.is_file() else "0.0.0"
    safe_ver = re.sub(r"[^A-Za-z0-9._-]", "_", ver) or "0.0.0"
    versions_dir = repo / "versions"
    versions_dir.mkdir(parents=True, exist_ok=True)
    zip_path = versions_dir / f"chat_context_v{safe_ver}.zip"
    if zip_path.is_file() and not force:
        return {
            "ok": True,
            "version": ver,
            "path": str(zip_path),
            "created": False,
            "bytes": zip_path.stat().st_size,
        }

    file_count = 0
    tmp_path = versions_dir / f".chat_context_v{safe_ver}.zip.tmp"
    with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for dirpath, dirnames, filenames in os.walk(repo):
            dirnames[:] = sorted(d for d in dirnames if d not in _ZIP_EXCLUDE_DIRS)
            for fn in sorted(filenames):
                fn_low = fn.lower()
                if fn_low in _ZIP_EXCLUDE_FILENAMES or fn_low.startswith(".env."):
                    continue
                fp = Path(dirpath) / fn
                if fp.suffix.lower() in _ZIP_EXCLUDE_EXTS:
                    continue
                rel = fp.relative_to(repo).as_posix()
                if rel in _ZIP_EXCLUDE_REL_PATHS or "chat-context-vft-research" in rel:
                    continue
                zf.write(fp, arcname=f"chat_context_v{safe_ver}/{rel}")
                file_count += 1
    tmp_path.replace(zip_path)
    return {
        "ok": True,
        "version": ver,
        "path": str(zip_path),
        "created": True,
        "files": file_count,
        "bytes": zip_path.stat().st_size,
    }


# Compatibility aliases used by ctx/server.py /api/control-panel/action
load_dev_settings = load_self_dev_config
save_dev_settings = save_self_dev_config
git_revert_last_checkpoint = git_rollback_to


# ── Git Helpers (scoped to enclosing repo; safe non-force push, NO force/reset) ──

_SAFE_BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/\-]{0,120}$")
_SAFE_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/\-~^]{0,120}$")
_SAFE_REMOTE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]{0,80}$")


def _validate_branch_name(name: str) -> tuple[bool, str]:
    s = (name or "").strip()
    if not s:
        return False, "Branch name is required"
    if not _SAFE_BRANCH_RE.match(s):
        return False, f"Invalid branch name: {s!r}"
    if ".." in s or "@{" in s or "//" in s or s.endswith("/") or s.endswith(".") or s.endswith(".lock"):
        return False, f"Unsafe branch name: {s!r}"
    if s.startswith("-"):
        return False, f"Branch name cannot start with '-': {s!r}"
    return True, s


def _resolve_git_repo(path: str | Path | None) -> tuple[Path | None, str]:
    if not shutil.which("git"):
        return None, "git executable not found on PATH"
    raw = str(path or "").strip()
    if not raw:
        start = ROOT_DIR.resolve()
    else:
        try:
            start = Path(raw).expanduser().resolve()
        except (OSError, RuntimeError, ValueError) as exc:
            return None, f"Invalid path: {exc}"
    if start.is_file():
        start = start.parent
    repo = _find_enclosing_git_repo(start)
    if repo is None:
        return None, ""
    return repo, ""


def _parse_porcelain_status(repo: Path) -> tuple[list[dict[str, str]], str]:
    r = _run_git(repo, ["status", "--porcelain"])
    if r.returncode != 0:
        return [], (r.stderr or r.stdout or "git status failed").strip()
    files: list[dict[str, str]] = []
    for line in (r.stdout or "").splitlines():
        if not line.strip():
            continue
        code = line[:2].strip() or "?"
        fpath = line[3:].strip() if len(line) > 3 else line.strip()
        files.append({"status": code, "path": fpath})
    return files, ""


def _current_branch(repo: Path) -> str:
    r = _run_git(repo, ["rev-parse", "--abbrev-ref", "HEAD"])
    if r.returncode != 0:
        return ""
    return (r.stdout or "").strip()


def _list_local_branches(repo: Path) -> list[str]:
    r = _run_git(repo, ["branch", "--format=%(refname:short)"])
    if r.returncode != 0:
        return []
    return [line.strip() for line in (r.stdout or "").splitlines() if line.strip()]


def _list_remotes(repo: Path) -> list[str]:
    r = _run_git(repo, ["remote"])
    if r.returncode != 0:
        return []
    return [line.strip() for line in (r.stdout or "").splitlines() if line.strip()]


def _branch_upstream(repo: Path, branch: str = "") -> str:
    ref = f"{branch}@{{u}}" if branch else "@{u}"
    r = _run_git(repo, ["rev-parse", "--abbrev-ref", "--symbolic-full-name", ref])
    if r.returncode != 0:
        return ""
    return (r.stdout or "").strip()


def _ahead_behind(repo: Path, branch: str = "") -> tuple[int, int, str]:
    upstream = _branch_upstream(repo, branch)
    if not upstream:
        return 0, 0, ""
    head_ref = branch if branch else "HEAD"
    r = _run_git(repo, ["rev-list", "--left-right", "--count", f"{upstream}...{head_ref}"])
    if r.returncode != 0:
        return 0, 0, upstream
    parts = (r.stdout or "").strip().split()
    if len(parts) >= 2:
        try:
            return int(parts[1]), int(parts[0]), upstream
        except ValueError:
            pass
    return 0, 0, upstream


def check_git_update(repo_root: str | Path | None = None, fetch_timeout: float = 15.0) -> dict[str, Any]:
    """Safely fetch upstream and report whether fast-forward updates are available."""
    base = Path(repo_root or ROOT_DIR).resolve()
    if not shutil.which("git"):
        return {"ok": False, "update_available": False, "error": "git executable not found on PATH"}
    repo = _find_enclosing_git_repo(base)
    if repo is None:
        return {"ok": False, "update_available": False, "error": f"Not a git repository: {base}"}

    files, st_err = _parse_porcelain_status(repo)
    if st_err:
        return {"ok": False, "update_available": False, "error": st_err}
    dirty_count = len(files)
    branch = _current_branch(repo)
    if not branch or branch == "HEAD":
        return {
            "ok": True,
            "update_available": False,
            "behind": 0,
            "ahead": 0,
            "dirty": dirty_count > 0,
            "dirty_count": dirty_count,
            "branch": branch or "HEAD",
            "upstream": "",
            "fetch_warning": "Detached HEAD; no upstream branch tracked.",
        }

    _pre_ahead, _pre_behind, upstream = _ahead_behind(repo, branch)
    fetch_warning = ""
    if upstream:
        parts = upstream.split("/", 1)
        remote_name = parts[0]
        remote_branch = parts[1] if len(parts) > 1 else branch
        try:
            fr = _run_git(repo, ["fetch", "--quiet", remote_name, remote_branch], timeout=fetch_timeout)
            if fr.returncode != 0:
                fetch_warning = (fr.stderr or fr.stdout or "git fetch failed").strip()[:240]
        except subprocess.TimeoutExpired:
            fetch_warning = f"git fetch timed out after {int(fetch_timeout)}s"
        except Exception as exc:
            fetch_warning = str(exc)[:240]

    ahead, behind, upstream = _ahead_behind(repo, branch)
    return {
        "ok": True,
        "update_available": behind > 0,
        "behind": behind,
        "ahead": ahead,
        "dirty": dirty_count > 0,
        "dirty_count": dirty_count,
        "branch": branch,
        "upstream": upstream,
        **({"fetch_warning": fetch_warning} if fetch_warning else {}),
    }


_UPDATE_LOCK = threading.Lock()


def apply_git_update(
    repo_root: str | Path | None = None,
    *,
    install_deps: bool = False,
    pull_timeout: float = 30.0,
) -> dict[str, Any]:
    """Safely fast-forward update via `git pull --ff-only` (refuses dirty tree or diverged history)."""
    if not _UPDATE_LOCK.acquire(blocking=False):
        return {"ok": False, "updated": False, "error": "An update is already in progress."}
    try:
        return _apply_git_update_locked(repo_root, install_deps=install_deps, pull_timeout=pull_timeout)
    finally:
        _UPDATE_LOCK.release()


def _apply_git_update_locked(
    repo_root: str | Path | None = None,
    *,
    install_deps: bool = False,
    pull_timeout: float = 30.0,
) -> dict[str, Any]:
    base = Path(repo_root or ROOT_DIR).resolve()
    if not shutil.which("git"):
        return {"ok": False, "updated": False, "error": "git executable not found on PATH"}
    repo = _find_enclosing_git_repo(base)
    if repo is None:
        return {"ok": False, "updated": False, "error": f"Not a git repository: {base}"}

    files, st_err = _parse_porcelain_status(repo)
    if st_err:
        return {"ok": False, "updated": False, "error": st_err}
    if files:
        return {
            "ok": False,
            "updated": False,
            "dirty": True,
            "dirty_count": len(files),
            "error": f"Working tree has {len(files)} uncommitted change(s). Commit or stash before updating.",
        }

    branch = _current_branch(repo)
    if not branch or branch == "HEAD":
        return {"ok": False, "updated": False, "error": "Detached HEAD — checkout a branch before updating."}

    _ahead, _behind, upstream = _ahead_behind(repo, branch)
    if not upstream:
        return {"ok": False, "updated": False, "error": f"Branch '{branch}' has no upstream tracking branch configured."}

    head_before_r = _run_git(repo, ["rev-parse", "--short", "HEAD"])
    prev_head = (head_before_r.stdout or "").strip() if head_before_r.returncode == 0 else ""

    req_path = repo / "requirements.txt"
    req_before = _sha256_text(req_path.read_text(encoding="utf-8", errors="replace")) if req_path.is_file() else ""

    parts = upstream.split("/", 1)
    remote_name = parts[0]
    remote_branch = parts[1] if len(parts) > 1 else branch
    try:
        pr = _run_git(repo, ["pull", "--ff-only", remote_name, remote_branch], timeout=pull_timeout)
    except subprocess.TimeoutExpired:
        return {"ok": False, "updated": False, "error": f"git pull --ff-only timed out after {int(pull_timeout)}s"}
    except Exception as exc:
        return {"ok": False, "updated": False, "error": f"git pull --ff-only failed: {exc}"}

    if pr.returncode != 0:
        err_msg = (pr.stderr or pr.stdout or "git pull --ff-only failed").strip()[:400]
        return {"ok": False, "updated": False, "prev_head": prev_head, "error": err_msg}

    head_after_r = _run_git(repo, ["rev-parse", "--short", "HEAD"])
    new_head = (head_after_r.stdout or "").strip() if head_after_r.returncode == 0 else ""
    req_after = _sha256_text(req_path.read_text(encoding="utf-8", errors="replace")) if req_path.is_file() else ""
    req_changed = req_before != req_after

    deps_installed = False
    deps_error = ""
    if install_deps and req_changed and req_path.is_file():
        try:
            pip_res = subprocess.run(
                [sys.executable, "-m", "pip", "install", "-r", str(req_path)],
                cwd=str(repo),
                capture_output=True,
                text=True,
                timeout=180,
                **({"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if os.name == "nt" else {}),
            )
            deps_installed = pip_res.returncode == 0
            if not deps_installed:
                deps_error = (pip_res.stderr or pip_res.stdout or "pip install failed").strip()[:300]
        except Exception as exc:
            deps_error = str(exc)[:300]

    return {
        "ok": True,
        "updated": bool(prev_head and new_head and prev_head != new_head),
        "branch": branch,
        "upstream": upstream,
        "prev_head": prev_head,
        "new_head": new_head,
        "requirements_changed": req_changed,
        **({"deps_installed": deps_installed} if install_deps and req_changed else {}),
        **({"deps_error": deps_error} if deps_error else {}),
    }


def git_repo_info(path: str | Path | None = None) -> dict[str, Any]:
    """Return compact metadata for the enclosing git repository of `path`."""
    repo, err = _resolve_git_repo(path)
    if err:
        return {"ok": False, "is_repo": False, "error": err}
    if repo is None:
        return {
            "ok": True,
            "is_repo": False,
            "repo_root": "",
            "repo_name": "",
            "branch": "",
            "dirty_count": 0,
            "branches": [],
            "remote_url": "",
            "has_remote": False,
            "remotes": [],
            "upstream": "",
            "ahead": 0,
            "behind": 0,
        }
    files, st_err = _parse_porcelain_status(repo)
    if st_err:
        return {"ok": False, "is_repo": True, "repo_root": str(repo), "error": st_err}
    branch = _current_branch(repo)
    branches = _list_local_branches(repo)
    remotes = _list_remotes(repo)
    primary_remote = "origin" if "origin" in remotes else (remotes[0] if remotes else "")
    remote_url = ""
    if primary_remote:
        rem_r = _run_git(repo, ["remote", "get-url", primary_remote])
        remote_url = (rem_r.stdout or "").strip() if rem_r.returncode == 0 else ""
    ahead, behind, upstream = _ahead_behind(repo, branch if branch and branch != "HEAD" else "")
    return {
        "ok": True,
        "is_repo": True,
        "repo_root": str(repo),
        "repo_name": repo.name,
        "branch": branch,
        "dirty_count": len(files),
        "branches": branches,
        "remote_url": remote_url,
        "has_remote": bool(remotes),
        "remotes": remotes,
        "upstream": upstream,
        "ahead": ahead,
        "behind": behind,
    }


def git_status(path: str | Path | None = None) -> dict[str, Any]:
    """Return working-tree status for the enclosing git repository of `path`."""
    repo, err = _resolve_git_repo(path)
    if err:
        return {"ok": False, "error": err}
    if repo is None:
        return {"ok": True, "is_repo": False, "branch": "", "dirty_count": 0, "files": [], "has_remote": False, "ahead": 0, "behind": 0, "upstream": ""}
    files, st_err = _parse_porcelain_status(repo)
    if st_err:
        return {"ok": False, "error": st_err}
    branch = _current_branch(repo)
    remotes = _list_remotes(repo)
    ahead, behind, upstream = _ahead_behind(repo, branch if branch and branch != "HEAD" else "")
    return {
        "ok": True,
        "is_repo": True,
        "repo_root": str(repo),
        "repo_name": repo.name,
        "branch": branch,
        "dirty_count": len(files),
        "files": files[:200],
        "has_remote": bool(remotes),
        "remotes": remotes,
        "upstream": upstream,
        "ahead": ahead,
        "behind": behind,
    }


def git_diff(path: str | Path | None = None, ref: str = "", max_chars: int = 16000) -> dict[str, Any]:
    """Return unified diff for the enclosing git repo (working tree, or against `ref`)."""
    repo, err = _resolve_git_repo(path)
    if err:
        return {"ok": False, "error": err}
    if repo is None:
        return {"ok": False, "error": "Not inside a git repository"}
    target_ref = (ref or "").strip()
    args = ["diff"]
    if target_ref:
        sep = "..." if "..." in target_ref else (".." if ".." in target_ref else "")
        if sep:
            parts = target_ref.split(sep)
            if len(parts) != 2 or not all(
                p and not p.startswith("-") and ".." not in p and _SAFE_REF_RE.match(p)
                for p in parts
            ):
                return {"ok": False, "error": f"Invalid git ref: {target_ref!r}"}
        elif not _SAFE_REF_RE.match(target_ref) or target_ref.startswith("-"):
            return {"ok": False, "error": f"Invalid git ref: {target_ref!r}"}
        args.append(target_ref)
    r = _run_git(repo, args)
    if r.returncode != 0:
        return {"ok": False, "error": (r.stderr or r.stdout or "git diff failed").strip()}
    diff_text = r.stdout or ""
    # If working tree diff is empty and no ref provided, include staged diff so user sees pending commits
    if not diff_text and not target_ref:
        r_cached = _run_git(repo, ["diff", "--cached"])
        if r_cached.returncode == 0 and r_cached.stdout:
            diff_text = r_cached.stdout
    cap = max(1000, min(int(max_chars or 16000), 64000))
    truncated = len(diff_text) > cap
    if truncated:
        diff_text = diff_text[:cap] + f"\n... [diff truncated at {cap} chars]"
    return {
        "ok": True,
        "is_repo": True,
        "repo_root": str(repo),
        "branch": _current_branch(repo),
        "ref": target_ref,
        "diff": diff_text,
        "truncated": truncated,
    }


def git_log(path: str | Path | None = None, limit: int = 15) -> dict[str, Any]:
    """Return recent local commit history for the enclosing git repo."""
    repo, err = _resolve_git_repo(path)
    if err:
        return {"ok": False, "error": err}
    if repo is None:
        return {"ok": False, "error": "Not inside a git repository"}
    n = max(1, min(int(limit or 15), 100))
    fmt = "%h%x1f%an%x1f%ai%x1f%s"
    r = _run_git(repo, ["log", f"-n{n}", f"--pretty=format:{fmt}"])
    if r.returncode != 0:
        return {"ok": False, "error": (r.stderr or r.stdout or "git log failed").strip()}
    commits: list[dict[str, str]] = []
    for line in (r.stdout or "").splitlines():
        parts = line.split("\x1f")
        if len(parts) >= 4:
            commits.append({
                "hash": parts[0],
                "author": parts[1],
                "date": parts[2],
                "subject": parts[3],
            })
    return {
        "ok": True,
        "is_repo": True,
        "repo_root": str(repo),
        "branch": _current_branch(repo),
        "commits": commits,
    }


def git_branches(path: str | Path | None = None) -> dict[str, Any]:
    """List local branches and the active branch for the enclosing git repo."""
    repo, err = _resolve_git_repo(path)
    if err:
        return {"ok": False, "error": err}
    if repo is None:
        return {"ok": False, "error": "Not inside a git repository"}
    return {
        "ok": True,
        "is_repo": True,
        "repo_root": str(repo),
        "branch": _current_branch(repo),
        "branches": _list_local_branches(repo),
    }


def git_create_branch(path: str | Path | None = None, name: str = "", checkout: bool = True) -> dict[str, Any]:
    """Create a new local branch (strictly validated name), optionally checking it out."""
    ok_name, clean_or_err = _validate_branch_name(name)
    if not ok_name:
        return {"ok": False, "error": clean_or_err}
    bname = clean_or_err
    repo, err = _resolve_git_repo(path)
    if err:
        return {"ok": False, "error": err}
    if repo is None:
        return {"ok": False, "error": "Not inside a git repository"}
    existing = _list_local_branches(repo)
    if bname in existing:
        return {"ok": False, "error": f"Branch '{bname}' already exists"}
    cmd = ["checkout", "-b", bname] if checkout else ["branch", bname]
    r = _run_git(repo, cmd)
    if r.returncode != 0:
        return {"ok": False, "error": (r.stderr or r.stdout or "git branch create failed").strip()}
    return {
        "ok": True,
        "repo_root": str(repo),
        "created_branch": bname,
        "branch": _current_branch(repo),
        "branches": _list_local_branches(repo),
    }


def git_switch_branch(path: str | Path | None = None, name: str = "") -> dict[str, Any]:
    """Switch to an existing local branch. Refuses if the working tree is dirty."""
    ok_name, clean_or_err = _validate_branch_name(name)
    if not ok_name:
        return {"ok": False, "error": clean_or_err}
    bname = clean_or_err
    repo, err = _resolve_git_repo(path)
    if err:
        return {"ok": False, "error": err}
    if repo is None:
        return {"ok": False, "error": "Not inside a git repository"}
    files, st_err = _parse_porcelain_status(repo)
    if st_err:
        return {"ok": False, "error": st_err}
    if files:
        return {
            "ok": False,
            "error": f"Working tree has {len(files)} uncommitted change(s). Commit or stash before switching branches.",
            "dirty_count": len(files),
        }
    r = _run_git(repo, ["checkout", bname])
    if r.returncode != 0:
        return {"ok": False, "error": (r.stderr or r.stdout or "git checkout failed").strip()}
    return {
        "ok": True,
        "repo_root": str(repo),
        "branch": _current_branch(repo),
        "branches": _list_local_branches(repo),
    }


def _normalize_commit_files(repo: Path, files: Any) -> tuple[list[str] | None, str]:
    """Validate optional file list for selective git commit. Returns (None, '') when omitted."""
    if files is None:
        return None, ""
    if not isinstance(files, (list, tuple)):
        return None, "files must be a list of file paths"
    if len(files) == 0:
        return None, "files list cannot be empty (omit files to commit all changes)"
    repo_res = repo.resolve()
    out: list[str] = []
    seen: set[str] = set()
    for raw in files:
        if not isinstance(raw, str):
            return None, f"Invalid file entry (must be a string): {raw!r}"
        s = raw.strip()
        if not s:
            return None, "File path cannot be empty"
        if any(ch in s for ch in ("\x00", "\r", "\n")):
            return None, f"Unsafe characters in file path: {s!r}"
        p = Path(s)
        try:
            resolved = p.resolve(strict=False) if p.is_absolute() else (repo_res / p).resolve(strict=False)
        except (OSError, RuntimeError, ValueError) as exc:
            return None, f"Invalid file path {s!r}: {exc}"
        if not resolved.is_relative_to(repo_res):
            return None, f"File path is outside repository root: {s!r}"
        rel_path = resolved.relative_to(repo_res)
        if not rel_path.parts or rel_path.parts[0] == ".git":
            return None, f"Refusing to commit repository root or .git path: {s!r}"
        rel_posix = rel_path.as_posix()
        if rel_posix not in seen:
            seen.add(rel_posix)
            out.append(rel_posix)
    return out, ""


def git_commit(
    path: str | Path | None = None,
    message: str = "",
    files: list[str] | tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """Commit local changes (or only specified `files`) to the active branch (HEAD)."""
    repo, err = _resolve_git_repo(path)
    if err:
        return {"ok": False, "error": err}
    if repo is None:
        return {"ok": False, "error": "Not inside a git repository"}
    ok, repo_err = _ensure_git_repo(repo)
    if not ok:
        return {"ok": False, "error": repo_err}

    rel_files, files_err = _normalize_commit_files(repo, files)
    if files_err:
        return {"ok": False, "error": files_err}

    st = _run_git(repo, ["status", "--porcelain"])
    if st.returncode != 0:
        return {"ok": False, "error": (st.stderr or st.stdout or "git status failed").strip()}

    head = _run_git(repo, ["rev-parse", "--short", "HEAD"])
    head_hash = head.stdout.strip() if head.returncode == 0 else ""
    branch = _current_branch(repo)

    if not st.stdout.strip():
        return {
            "ok": True,
            "committed": False,
            "clean": True,
            "commit_hash": head_hash,
            "repo_root": str(repo),
            "branch": branch,
            "message": "Working tree already clean",
        }

    if rel_files is not None:
        add_r = _run_git(repo, ["add", "-A", "--", *rel_files], timeout=30.0)
    else:
        add_r = _run_git(repo, ["add", "-A"], timeout=30.0)
    if add_r.returncode != 0:
        return {"ok": False, "error": (add_r.stderr or add_r.stdout or "git add failed").strip()}

    if rel_files is not None:
        diff_chk = _run_git(repo, ["diff", "--cached", "--quiet", "--", *rel_files], timeout=15.0)
        if diff_chk.returncode == 0:
            return {
                "ok": True,
                "committed": False,
                "clean": False,
                "commit_hash": head_hash,
                "repo_root": str(repo),
                "branch": branch,
                "files": rel_files,
                "message": "No changes to commit for specified files",
            }
        if diff_chk.returncode not in (0, 1):
            return {"ok": False, "error": (diff_chk.stderr or diff_chk.stdout or "git diff --cached failed").strip()}

    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")
    msg = (message or "").strip() or f"chore: MCP commit {ts}"
    if rel_files is not None:
        commit_r = _run_git(repo, ["commit", "--only", "-m", msg, "--", *rel_files], timeout=30.0)
    else:
        commit_r = _run_git(repo, ["commit", "-m", msg], timeout=30.0)
    if commit_r.returncode != 0:
        return {"ok": False, "error": (commit_r.stderr or commit_r.stdout or "git commit failed").strip()}

    new_head = _run_git(repo, ["rev-parse", "--short", "HEAD"])
    new_hash = new_head.stdout.strip() if new_head.returncode == 0 else head_hash
    st_after = _run_git(repo, ["status", "--porcelain"])
    is_clean = st_after.returncode == 0 and not st_after.stdout.strip()
    res: dict[str, Any] = {
        "ok": True,
        "committed": True,
        "clean": is_clean,
        "commit_hash": new_hash,
        "repo_root": str(repo),
        "branch": branch,
        "message": msg,
    }
    if rel_files is not None:
        res["files"] = rel_files
    return res


def git_merge(path: str | Path | None = None, source_branch: str = "") -> dict[str, Any]:
    """Merge `source_branch` into the current branch. Refuses when dirty; reports conflicts cleanly."""
    ok_name, clean_or_err = _validate_branch_name(source_branch)
    if not ok_name:
        return {"ok": False, "error": clean_or_err}
    src = clean_or_err
    repo, err = _resolve_git_repo(path)
    if err:
        return {"ok": False, "error": err}
    if repo is None:
        return {"ok": False, "error": "Not inside a git repository"}
    cur = _current_branch(repo)
    if src == cur:
        return {"ok": False, "error": f"Cannot merge branch '{src}' into itself"}
    files, st_err = _parse_porcelain_status(repo)
    if st_err:
        return {"ok": False, "error": st_err}
    if files:
        return {
            "ok": False,
            "error": f"Working tree has {len(files)} uncommitted change(s). Commit changes before merging.",
            "dirty_count": len(files),
        }
    r = _run_git(repo, ["merge", "--no-edit", src])
    output = ((r.stdout or "") + "\n" + (r.stderr or "")).strip()
    if len(output) > 8000:
        output = output[:8000] + "\n... [merge output truncated at 8000 chars]"
    if r.returncode != 0:
        has_conflict = "conflict" in output.lower() or "merge conflict" in output.lower()
        return {
            "ok": False,
            "conflict": has_conflict,
            "repo_root": str(repo),
            "branch": cur,
            "source_branch": src,
            "error": output or "git merge failed",
        }
    head = _run_git(repo, ["rev-parse", "--short", "HEAD"])
    return {
        "ok": True,
        "conflict": False,
        "repo_root": str(repo),
        "branch": cur,
        "source_branch": src,
        "commit_hash": (head.stdout or "").strip() if head.returncode == 0 else "",
        "output": output,
    }


def _validate_remote_name(name: str) -> tuple[bool, str]:
    s = (name or "").strip()
    if not s:
        return False, "Remote name is required"
    if not _SAFE_REMOTE_RE.match(s) or ".." in s or s.startswith("-"):
        return False, f"Invalid remote name: {s!r}"
    return True, s


def git_push(
    path: str | Path | None = None,
    remote: str | None = None,
    branch: str | None = None,
    set_upstream: bool = False,
) -> dict[str, Any]:
    """Safely push commits to a configured remote (strictly non-force; never --force / -f)."""
    repo, err = _resolve_git_repo(path)
    if err:
        return {"ok": False, "remote": "", "branch": "", "stdout": "", "stderr": "", "error": err, "message": err}
    if repo is None:
        msg = "Not inside a git repository"
        return {"ok": False, "remote": "", "branch": "", "stdout": "", "stderr": "", "error": msg, "message": msg}

    remotes = _list_remotes(repo)
    if not remotes:
        cur_branch = _current_branch(repo)
        msg = "No git remote configured for this repository."
        return {
            "ok": False,
            "repo_root": str(repo),
            "remote": "",
            "branch": cur_branch,
            "stdout": "",
            "stderr": "",
            "error": msg,
            "message": msg,
        }

    if remote and str(remote).strip():
        ok_rem, rem_or_err = _validate_remote_name(str(remote))
        if not ok_rem:
            return {
                "ok": False,
                "repo_root": str(repo),
                "remote": str(remote).strip(),
                "branch": "",
                "stdout": "",
                "stderr": "",
                "error": rem_or_err,
                "message": rem_or_err,
            }
        target_remote = rem_or_err
        if target_remote not in remotes:
            msg = f"Remote '{target_remote}' not found. Available remotes: {', '.join(remotes)}"
            return {
                "ok": False,
                "repo_root": str(repo),
                "remote": target_remote,
                "branch": "",
                "stdout": "",
                "stderr": "",
                "error": msg,
                "message": msg,
            }
    else:
        target_remote = "origin" if "origin" in remotes else remotes[0]

    if branch and str(branch).strip():
        ok_br, br_or_err = _validate_branch_name(str(branch))
        if not ok_br:
            return {
                "ok": False,
                "repo_root": str(repo),
                "remote": target_remote,
                "branch": str(branch).strip(),
                "stdout": "",
                "stderr": "",
                "error": br_or_err,
                "message": br_or_err,
            }
        target_branch = br_or_err
    else:
        target_branch = _current_branch(repo)
        if not target_branch or target_branch == "HEAD":
            msg = "Detached HEAD: specify a branch or switch to a branch before pushing."
            return {
                "ok": False,
                "repo_root": str(repo),
                "remote": target_remote,
                "branch": target_branch,
                "stdout": "",
                "stderr": "",
                "error": msg,
                "message": msg,
            }

    upstream = _branch_upstream(repo, target_branch)
    cmd = ["push"]
    used_set_upstream = False
    if not upstream:
        if set_upstream:
            cmd.extend(["-u", target_remote, target_branch])
            used_set_upstream = True
        else:
            msg = (
                f"Branch '{target_branch}' has no upstream tracking branch. "
                f"Pass set_upstream=True to run 'git push -u {target_remote} {target_branch}'."
            )
            return {
                "ok": False,
                "needs_upstream": True,
                "repo_root": str(repo),
                "remote": target_remote,
                "branch": target_branch,
                "stdout": "",
                "stderr": "",
                "error": msg,
                "message": msg,
            }
    else:
        cmd.extend([target_remote, target_branch])

    try:
        r = _run_git(repo, cmd, timeout=60.0)
    except subprocess.TimeoutExpired:
        msg = f"git push to {target_remote}/{target_branch} timed out after 60s."
        return {
            "ok": False,
            "repo_root": str(repo),
            "remote": target_remote,
            "branch": target_branch,
            "stdout": "",
            "stderr": "",
            "error": msg,
            "message": msg,
        }

    stdout = (r.stdout or "").strip()
    stderr = (r.stderr or "").strip()
    combined = (stdout + "\n" + stderr).strip()
    if r.returncode != 0:
        err_msg = stderr or stdout or "git push failed"
        return {
            "ok": False,
            "repo_root": str(repo),
            "remote": target_remote,
            "branch": target_branch,
            "stdout": stdout,
            "stderr": stderr,
            "error": err_msg,
            "message": err_msg,
        }

    if "everything up-to-date" in combined.lower():
        msg = f"{target_remote}/{target_branch} is already up-to-date."
    elif used_set_upstream:
        msg = f"Pushed {target_branch} to {target_remote} (upstream set)."
    else:
        msg = f"Pushed {target_branch} to {target_remote}."

    return {
        "ok": True,
        "repo_root": str(repo),
        "remote": target_remote,
        "branch": target_branch,
        "set_upstream": used_set_upstream,
        "stdout": stdout,
        "stderr": stderr,
        "message": msg,
    }


def _create_windows_lnk(
    lnk_path: Path,
    target_path: Path,
    *,
    arguments: str = "",
    working_dir: Path | None = None,
    icon_path: Path | None = None,
    description: str = "",
    window_style: int = 1,
) -> tuple[bool, str]:
    """Create a Windows .lnk shortcut via PowerShell WScript.Shell using env vars (zero shell interpolation)."""
    if os.name != "nt":
        return False, "Windows .lnk creation is only supported on Windows"
    ps_script = (
        "$ws = New-Object -ComObject WScript.Shell; "
        "$sc = $ws.CreateShortcut($env:CC_LNK_PATH); "
        "$sc.TargetPath = $env:CC_LNK_TARGET; "
        "if ($env:CC_LNK_ARGS) { $sc.Arguments = $env:CC_LNK_ARGS }; "
        "if ($env:CC_LNK_WORKDIR) { $sc.WorkingDirectory = $env:CC_LNK_WORKDIR }; "
        "if ($env:CC_LNK_ICON) { $sc.IconLocation = $env:CC_LNK_ICON }; "
        "if ($env:CC_LNK_DESC) { $sc.Description = $env:CC_LNK_DESC }; "
        "$sc.WindowStyle = [int]$env:CC_LNK_STYLE; "
        "$sc.Save()"
    )
    env = dict(os.environ)
    env["CC_LNK_PATH"] = str(lnk_path)
    env["CC_LNK_TARGET"] = str(target_path)
    env["CC_LNK_ARGS"] = arguments or ""
    env["CC_LNK_WORKDIR"] = str(working_dir or target_path.parent)
    env["CC_LNK_ICON"] = f"{icon_path},0" if icon_path else ""
    env["CC_LNK_DESC"] = description or ""
    env["CC_LNK_STYLE"] = str(int(window_style or 1))
    kwargs: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "timeout": 20.0,
        "env": env,
        "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0),
    }
    res = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", ps_script],
        **kwargs,
    )
    if res.returncode != 0:
        return False, (res.stderr or res.stdout or "Failed to create Windows shortcut").strip()
    return True, ""


def setup_app_shortcuts(
    *,
    target_dir: str | Path | None = None,
    icon_path: str | Path | None = None,
    shortcuts: list[dict[str, Any]] | None = None,
    set_folder_icon: bool = True,
    dry_run: bool = False,
    root_dir: Path | None = None,
) -> dict[str, Any]:
    """Create icon-branded Windows .lnk app shortcuts and optional Explorer folder icon (desktop.ini)."""
    repo = Path(root_dir or ROOT_DIR).resolve()
    cfg = load_self_dev_config(repo)
    if not cfg.get("allow_local_write"):
        return {
            "ok": False,
            "error": "Local file edits are disabled. Tick 'Allow MCP File Edits' in the Chat Context Control Panel first.",
        }

    dest_dir = Path(target_dir).expanduser().resolve() if target_dir else repo
    allowed_roots = [Path(f).resolve() for f in (cfg.get("writable_folders") or []) if str(f).strip()]
    if not allowed_roots:
        return {"ok": False, "error": "No writable_folders configured. Enable 'Allow MCP File Edits' in the Control Panel first."}
    if not any(dest_dir == ar or dest_dir.is_relative_to(ar) for ar in allowed_roots):
        return {"ok": False, "error": f"target_dir is outside configured writable_folders allowlist: {dest_dir}"}
    if not dest_dir.is_dir():
        return {"ok": False, "error": f"target_dir not found: {dest_dir}"}

    if icon_path:
        ico = Path(icon_path)
        if not ico.is_absolute():
            ico = dest_dir / ico
        ico = ico.resolve()
    else:
        ico = (dest_dir / "ui" / "icon.ico").resolve()
        if not ico.is_file():
            ico = (repo / "ui" / "icon.ico").resolve()
    if not ico.is_file():
        return {"ok": False, "error": f"Icon file not found: {ico}"}

    pyw = dest_dir / ".venv" / "Scripts" / "pythonw.exe"
    if shortcuts is None:
        specs: list[dict[str, Any]] = [
            {
                "name": "Chat Context",
                "target": str(dest_dir / "start_chat_context.bat"),
                "args": "",
                "description": "Launch Chat Context + optional ngrok tunnel",
                "window_style": 7,
            },
            {
                "name": "Chat Context Control Panel",
                "target": str(pyw) if pyw.is_file() else str(dest_dir / "start_control_panel.bat"),
                "args": "-m ctx.control_panel" if pyw.is_file() else "",
                "description": "Launch Chat Context Control Panel & Main Workspace",
                "window_style": 1 if pyw.is_file() else 7,
            },
            {
                "name": "Chat Context Tray",
                "target": str(pyw) if pyw.is_file() else str(dest_dir / "start_tray.pyw"),
                "args": "-B -m ctx.tray" if pyw.is_file() else "",
                "description": "Start Chat Context silently in the system tray",
                "window_style": 1,
            },
        ]
    else:
        specs = list(shortcuts)

    planned: list[dict[str, Any]] = []
    for idx, sc in enumerate(specs):
        if not isinstance(sc, dict):
            return {"ok": False, "error": f"shortcuts[{idx}] must be an object"}
        raw_name = str(sc.get("name") or "").strip()
        if not raw_name or any(ch in raw_name for ch in ('\\', '/', ':', '*', '?', '"', '<', '>', '|')):
            return {"ok": False, "error": f"shortcuts[{idx}] has invalid name: {raw_name!r}"}
        lnk_name = raw_name if raw_name.lower().endswith(".lnk") else f"{raw_name}.lnk"
        lnk_path = (dest_dir / lnk_name).resolve()
        if not lnk_path.is_relative_to(dest_dir):
            return {"ok": False, "error": f"shortcuts[{idx}] path escapes target_dir"}
        raw_tgt = str(sc.get("target") or "").strip()
        if not raw_tgt:
            return {"ok": False, "error": f"shortcuts[{idx}] requires target"}
        tgt_p = Path(raw_tgt)
        if not tgt_p.is_absolute():
            tgt_p = dest_dir / tgt_p
        tgt_p = tgt_p.resolve()
        raw_ico = str(sc.get("icon") or "").strip()
        if raw_ico:
            sc_ico_p = Path(raw_ico)
            if not sc_ico_p.is_absolute():
                sc_ico_p = dest_dir / sc_ico_p
            sc_ico = sc_ico_p.resolve()
            if not sc_ico.is_file():
                return {"ok": False, "error": f"shortcuts[{idx}] icon file not found: {sc_ico}"}
        else:
            sc_ico = ico
        planned.append({
            "name": lnk_name,
            "lnk_path": lnk_path,
            "target": tgt_p,
            "args": str(sc.get("args") or ""),
            "description": str(sc.get("description") or ""),
            "icon": sc_ico,
            "window_style": int(sc.get("window_style") or 1),
        })

    if dry_run or os.name != "nt":
        return {
            "ok": True,
            "dry_run": True,
            "platform": os.name,
            "target_dir": str(dest_dir),
            "icon": str(ico),
            "set_folder_icon": bool(set_folder_icon),
            "shortcuts": [
                {"name": p["name"], "lnk_path": str(p["lnk_path"]), "target": str(p["target"]), "args": p["args"], "icon": str(p["icon"])}
                for p in planned
            ],
        }

    created: list[dict[str, str]] = []
    for p in planned:
        ok_sc, err_sc = _create_windows_lnk(
            p["lnk_path"],
            p["target"],
            arguments=p["args"],
            working_dir=dest_dir,
            icon_path=p["icon"],
            description=p["description"],
            window_style=p["window_style"],
        )
        if not ok_sc:
            return {"ok": False, "error": f"Failed creating {p['name']}: {err_sc}", "created": created}
        created.append({"name": p["name"], "lnk_path": str(p["lnk_path"]), "target": str(p["target"]), "icon": str(p["icon"])})

    folder_icon_applied = False
    if set_folder_icon:
        ini_path = dest_dir / "desktop.ini"
        try:
            rel_ico = str(ico.relative_to(dest_dir)) if ico.is_relative_to(dest_dir) else str(ico)
        except ValueError:
            rel_ico = str(ico)
        ini_content = (
            "[.ShellClassInfo]\r\n"
            f"IconResource={rel_ico},0\r\n"
            f"IconFile={rel_ico}\r\n"
            "IconIndex=0\r\n"
            "InfoTip=Chat Context — Local-First AI Memory & MCP Hub\r\n"
        )
        attrib_kwargs: dict[str, Any] = {
            "capture_output": True,
            "text": True,
            "timeout": 10.0,
            "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0),
        }
        if ini_path.exists():
            subprocess.run(["attrib", "-s", "-h", "-r", str(ini_path)], **attrib_kwargs)
        ini_path.write_text(ini_content, encoding="utf-8", newline="")
        subprocess.run(["attrib", "+s", "+h", str(ini_path)], **attrib_kwargs)
        subprocess.run(["attrib", "+r", str(dest_dir)], **attrib_kwargs)
        try:
            import ctypes
            ctypes.windll.shell32.SHChangeNotify(0x00001000, 0x0005, str(dest_dir), None)
        except Exception:
            pass
        folder_icon_applied = True

    return {
        "ok": True,
        "target_dir": str(dest_dir),
        "icon": str(ico),
        "folder_icon_applied": folder_icon_applied,
        "count": len(created),
        "shortcuts": created,
    }


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Chat Context self-dev CLI helpers")
    parser.add_argument("--setup-shortcuts", action="store_true", help="Create icon-branded Windows .lnk shortcuts and folder icon")
    parser.add_argument("--target-dir", default="", help="Optional target folder (defaults to repo root)")
    parser.add_argument("--no-folder-icon", action="store_true", help="Skip desktop.ini folder icon setup")
    ns = parser.parse_args()
    if ns.setup_shortcuts:
        out = setup_app_shortcuts(
            target_dir=(ns.target_dir or None),
            set_folder_icon=(not ns.no_folder_icon),
        )
        print(json.dumps(out, indent=2))
        raise SystemExit(0 if out.get("ok") else 1)
