"""Lean in-memory tab reader bridge for MCP TextContent responses (visible text, Markdown, a11y, compact DOM).

Coordinates live extraction requests between `ctx/server.py` and the Chrome extension
(`background.js`), redacts secrets before caching or returning, supports line-level
query filtering, pagination, and bounded LRU diff caching across repeated reads.
"""
from __future__ import annotations

import difflib
import threading
import time
import uuid
from collections import OrderedDict
from typing import Any, Callable

VALID_FORMATS: tuple[str, ...] = ("markdown", "text", "a11y", "dom")
MAX_CHARS_DEFAULT = 12000
MAX_CHARS_MIN = 500
MAX_CHARS_MAX = 60000
MAX_RAW_CHARS = 250000
MAX_DEPTH_DEFAULT = 12
MAX_DEPTH_MIN = 2
MAX_DEPTH_MAX = 30
REQ_TTL_S = 45.0
CACHE_MAX_ENTRIES = 32
CACHE_TTL_S = 3600.0

_LOCK = threading.Condition()
_PENDING: dict[str, dict[str, Any]] = {}
_COMPLETED: dict[str, dict[str, Any]] = {}
_READ_CACHE: OrderedDict[tuple[Any, ...], dict[str, Any]] = OrderedDict()


def normalize_format(raw_fmt: str | None) -> str:
    fmt = str(raw_fmt or "markdown").strip().lower()
    if fmt == "md":
        return "markdown"
    if fmt in ("accessibility", "aria"):
        return "a11y"
    if fmt in ("plain", "innertext", "visible_text"):
        return "text"
    return fmt


def clamp_max_chars(raw: Any) -> int:
    try:
        val = int(raw if raw not in (None, "") else MAX_CHARS_DEFAULT)
    except (TypeError, ValueError):
        val = MAX_CHARS_DEFAULT
    return max(MAX_CHARS_MIN, min(MAX_CHARS_MAX, val))


def clamp_max_depth(raw: Any) -> int:
    try:
        val = int(raw if raw not in (None, "") else MAX_DEPTH_DEFAULT)
    except (TypeError, ValueError):
        val = MAX_DEPTH_DEFAULT
    return max(MAX_DEPTH_MIN, min(MAX_DEPTH_MAX, val))


def _prune_locked(now: float) -> None:
    stale_p = [k for k, v in _PENDING.items() if now - float(v.get("created_ts", 0.0)) > REQ_TTL_S]
    for k in stale_p:
        _PENDING.pop(k, None)
    stale_c = [k for k, v in _COMPLETED.items() if now - float(v.get("completed_ts", 0.0)) > 60.0]
    for k in stale_c:
        _COMPLETED.pop(k, None)
    stale_cache = [k for k, v in _READ_CACHE.items() if now - float(v.get("ts", 0.0)) > CACHE_TTL_S]
    for k in stale_cache:
        _READ_CACHE.pop(k, None)
    while len(_READ_CACHE) > CACHE_MAX_ENTRIES:
        _READ_CACHE.popitem(last=False)


def register_read_request(meta: dict[str, Any] | None = None) -> str:
    """Register a pending read_tab request and return its req_id."""
    req_id = f"rt_{uuid.uuid4().hex[:12]}"
    with _LOCK:
        _prune_locked(time.time())
        _PENDING[req_id] = {"req_id": req_id, "created_ts": time.time(), **(meta or {})}
    return req_id


def complete_read_request(req_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Deliver a Chrome extension read_tab extraction result and wake the waiter."""
    rid = str(req_id or "").strip()
    if not rid:
        return {"ok": False, "error": "req_id is required"}
    with _LOCK:
        now = time.time()
        _prune_locked(now)
        if rid not in _PENDING:
            return {"ok": False, "error": "unknown_or_expired_req_id", "req_id": rid}
        _PENDING.pop(rid, None)
        _COMPLETED[rid] = {"payload": dict(payload or {}), "completed_ts": now}
        _LOCK.notify_all()
    return {"ok": True, "req_id": rid}


def cancel_read_request(req_id: str) -> None:
    rid = str(req_id or "").strip()
    if not rid:
        return
    with _LOCK:
        _PENDING.pop(rid, None)
        _COMPLETED.pop(rid, None)


def wait_for_read_request(req_id: str, timeout_s: float = 8.0) -> dict[str, Any] | None:
    """Wait up to timeout_s seconds for the Chrome extension to post the read_tab result."""
    clamped = max(0.2, min(float(timeout_s or 8.0), 25.0))
    deadline = time.time() + clamped
    with _LOCK:
        while req_id not in _COMPLETED:
            remaining = deadline - time.time()
            if remaining <= 0.0:
                break
            _LOCK.wait(timeout=min(remaining, 0.5))
        done = _COMPLETED.pop(req_id, None)
        _PENDING.pop(req_id, None)
    return done["payload"] if done is not None else None


def filter_by_query(text: str, query: str, fmt: str) -> tuple[str, int]:
    """Filter extracted lines by case-insensitive substring, keeping compact context."""
    needle = str(query or "").strip().lower()
    if not needle:
        return text, 0
    lines = text.splitlines()
    hit_indices = [idx for idx, line in enumerate(lines) if needle in line.lower()]
    if not hit_indices:
        return "", 0
    radius = 0 if fmt == "a11y" else 1
    keep: set[int] = set()
    for idx in hit_indices:
        for j in range(max(0, idx - radius), min(len(lines), idx + radius + 1)):
            keep.add(j)
    out_lines: list[str] = []
    prev_idx = -2
    for idx in sorted(keep):
        if idx > prev_idx + 1 and out_lines:
            out_lines.append("...")
        out_lines.append(lines[idx])
        prev_idx = idx
    return "\n".join(out_lines), len(hit_indices)


def _update_cache_and_diff(
    cache_key: tuple[Any, ...],
    new_text: str,
    want_diff: bool,
) -> tuple[str | None, bool, bool]:
    """Update bounded LRU snapshot cache and optionally build a unified diff vs previous read."""
    now = time.time()
    with _LOCK:
        _prune_locked(now)
        prev = _READ_CACHE.get(cache_key)
        prev_text = str(prev["content"]) if isinstance(prev, dict) else None
        _READ_CACHE[cache_key] = {"content": new_text, "ts": now}
        _READ_CACHE.move_to_end(cache_key)
        _prune_locked(now)

    if not want_diff:
        return None, False, False
    if prev_text is None:
        return None, False, True
    if prev_text == new_text:
        return "", True, False
    diff_lines = list(
        difflib.unified_diff(
            prev_text.splitlines(),
            new_text.splitlines(),
            fromfile="prev",
            tofile="curr",
            n=1,
            lineterm="",
        )
    )
    return "\n".join(diff_lines), False, False


def _paginate(text: str, offset: int, max_chars: int) -> tuple[str, int, int, bool, int | None]:
    total = len(text)
    start = max(0, min(int(offset or 0), total))
    end = min(total, start + max_chars)
    chunk = text[start:end]
    truncated = end < total
    next_offset = end if truncated else None
    return chunk, total, start, truncated, next_offset


def finalize_read_result(
    raw: dict[str, Any],
    *,
    fmt: str,
    selector: str = "",
    query: str = "",
    max_chars: int = MAX_CHARS_DEFAULT,
    offset: int = 0,
    diff: bool = False,
    max_depth: int = MAX_DEPTH_DEFAULT,
) -> dict[str, Any]:
    """Redact secrets, apply query filter/diff/pagination, and produce a lean JSON payload."""
    from .ingest import redact_secrets

    raw_url = str(raw.get("url") or "")
    clean_url = redact_secrets(raw_url)
    url_redacted = clean_url != raw_url

    if not raw.get("ok"):
        out_err: dict[str, Any] = {
            "ok": False,
            "error": str(raw.get("error") or "read_failed"),
            "format": fmt,
        }
        for k in ("tab_id", "window_id", "title", "selector", "detail", "hint"):
            if raw.get(k) not in (None, ""):
                out_err[k] = raw[k]
        if clean_url:
            out_err["url"] = clean_url
        if url_redacted:
            out_err["redacted"] = True
        return out_err

    raw_content = str(raw.get("content") or "")
    if len(raw_content) > MAX_RAW_CHARS:
        raw_content = raw_content[:MAX_RAW_CHARS]
        source_truncated = True
    else:
        source_truncated = bool(raw.get("source_truncated"))

    clean_content = redact_secrets(raw_content)
    redacted = url_redacted or (clean_content != raw_content)

    q_str = str(query or "").strip()
    filtered_content, query_matches = filter_by_query(clean_content, q_str, fmt)

    used_selector = str(raw.get("selector") or selector or "")
    cache_key = (raw.get("tab_id"), clean_url, fmt, used_selector, q_str.lower())
    diff_text, unchanged, is_baseline = _update_cache_and_diff(cache_key, filtered_content, bool(diff))

    base: dict[str, Any] = {
        "ok": True,
        "tab_id": raw.get("tab_id"),
        "window_id": raw.get("window_id"),
        "title": str(raw.get("title") or ""),
        "url": clean_url,
        "format": fmt,
        "selector": used_selector,
        "redacted": redacted,
    }
    if fmt in ("a11y", "dom"):
        base["max_depth"] = max_depth
    if q_str:
        base["query"] = q_str
        base["query_matches"] = query_matches
    if source_truncated:
        base["source_truncated"] = True

    if diff:
        base["diff"] = True
        if unchanged:
            base["unchanged"] = True
            base["content"] = ""
            base["total_chars"] = len(filtered_content)
            base["returned_chars"] = 0
            base["offset"] = 0
            base["truncated"] = False
            return base
        if is_baseline:
            base["diff_baseline"] = True
            payload_text = filtered_content
        else:
            base["unchanged"] = False
            payload_text = diff_text or ""
    else:
        payload_text = filtered_content

    chunk, total_chars, start_off, truncated, next_off = _paginate(payload_text, offset, max_chars)
    base["content"] = chunk
    base["total_chars"] = total_chars
    base["returned_chars"] = len(chunk)
    base["offset"] = start_off
    base["truncated"] = truncated
    if next_off is not None:
        base["next_offset"] = next_off
    return base


def request_tab_read_via_queue(
    enqueue_fn: Callable[[dict[str, Any]], None],
    *,
    tab_id: int | None = None,
    url_filter: str = "",
    fmt: str = "markdown",
    selector: str = "",
    query: str = "",
    max_chars: int = MAX_CHARS_DEFAULT,
    max_depth: int = MAX_DEPTH_DEFAULT,
    include_links: bool = True,
    diff: bool = False,
    offset: int = 0,
    timeout_s: float = 8.0,
) -> dict[str, Any]:
    """Queue a read_tab command onto the open-tabs channel and wait for the extension response."""
    norm_fmt = normalize_format(fmt)
    if norm_fmt not in VALID_FORMATS:
        return {
            "ok": False,
            "error": f"Unsupported format {fmt!r}. Choose one of: {', '.join(VALID_FORMATS)}",
        }
    eff_chars = clamp_max_chars(max_chars)
    eff_depth = clamp_max_depth(max_depth)
    eff_timeout = max(0.2, min(float(timeout_s or 8.0), 25.0))

    req_id = register_read_request({"tab_id": tab_id, "url_filter": url_filter, "format": norm_fmt})
    cmd: dict[str, Any] = {
        "action": "read_tab",
        "req_id": req_id,
        "format": norm_fmt,
        "selector": str(selector or "").strip(),
        "max_depth": eff_depth,
        "include_links": bool(include_links),
        "raw_cap": MAX_RAW_CHARS,
    }
    if tab_id is not None:
        cmd["tab_id"] = int(tab_id)
    if url_filter:
        cmd["url_filter"] = str(url_filter).strip()

    try:
        enqueue_fn(cmd)
    except Exception as exc:
        cancel_read_request(req_id)
        return {"ok": False, "error": f"Failed to queue read_tab command: {exc}"}

    raw = wait_for_read_request(req_id, timeout_s=eff_timeout)
    if raw is None:
        return {
            "ok": False,
            "timed_out": True,
            "error": "read_tab_timeout",
            "req_id": req_id,
            "hint": (
                "Chrome extension did not return tab content in time. "
                "Verify Chat Context Sync is reloaded in chrome://extensions, the target tab is open and not sleeping, "
                "and check tab_id or url via list_open_tabs."
            ),
        }

    return finalize_read_result(
        raw,
        fmt=norm_fmt,
        selector=str(selector or "").strip(),
        query=str(query or ""),
        max_chars=eff_chars,
        offset=int(offset or 0),
        diff=bool(diff),
        max_depth=eff_depth,
    )


def clear_read_cache() -> None:
    """Clear the in-memory diff cache (useful for tests)."""
    with _LOCK:
        _READ_CACHE.clear()
        _PENDING.clear()
        _COMPLETED.clear()
