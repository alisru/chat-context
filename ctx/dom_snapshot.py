"""DOM snapshot storage & live Chrome-extension capture bridge for Chat Context."""
from __future__ import annotations

import json
import re
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DOM_SAMPLES_DIR = PROJECT_ROOT / "data" / "exports" / "dom_samples"
MAX_HTML_BYTES = 2 * 1024 * 1024  # 2 MB cap per snapshot

_LOCK = threading.Condition()
_PENDING_REQS: dict[str, dict[str, Any]] = {}
_COMPLETED_REQS: dict[str, dict[str, Any]] = {}
_REQ_TTL_S = 45.0

_STRIP_TAG_RE = re.compile(r"<(script|style|svg|noscript)\b[^>]*>.*?</\1>", re.IGNORECASE | re.DOTALL)


def _safe_host(host: str, url: str = "") -> str:
    raw = (host or "").strip()
    if not raw and url:
        try:
            raw = urlparse(url).hostname or ""
        except Exception:
            raw = ""
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "_", raw.lower()).strip("._-")
    return cleaned or "unknown_host"


def _prune_locked(now: float) -> None:
    stale_p = [k for k, v in _PENDING_REQS.items() if now - float(v.get("created_ts", 0)) > _REQ_TTL_S]
    for k in stale_p:
        _PENDING_REQS.pop(k, None)
    stale_c = [k for k, v in _COMPLETED_REQS.items() if now - float(v.get("saved_ts", 0)) > 120.0]
    for k in stale_c:
        _COMPLETED_REQS.pop(k, None)


def save_dom_snapshot(
    html: str,
    *,
    url: str = "",
    host: str = "",
    title: str = "",
    selector: str = "main",
    learned_rule: dict[str, Any] | None = None,
    extracted_preview: dict[str, Any] | None = None,
    req_id: str = "",
    samples_dir: Path | None = None,
) -> dict[str, Any]:
    """Sanitize and persist a stripped DOM snapshot + sidecar metadata JSON."""
    out_dir = Path(samples_dir) if samples_dir is not None else DOM_SAMPLES_DIR
    out_dir.mkdir(parents=True, exist_ok=True)

    safe_h = _safe_host(host, url)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    stem = f"{safe_h}_{ts}"
    html_path = out_dir / f"{stem}.html"
    if html_path.exists():
        stem = f"{stem}_{uuid.uuid4().hex[:6]}"
        html_path = out_dir / f"{stem}.html"
    meta_path = out_dir / f"{stem}.meta.json"

    clean_html = _STRIP_TAG_RE.sub("", str(html or ""))
    encoded = clean_html.encode("utf-8", errors="replace")
    truncated = False
    if len(encoded) > MAX_HTML_BYTES:
        encoded = encoded[:MAX_HTML_BYTES]
        clean_html = encoded.decode("utf-8", errors="ignore")
        truncated = True

    html_path.write_text(clean_html, encoding="utf-8", newline="\n")

    meta = {
        "host": safe_h,
        "url": str(url or ""),
        "title": str(title or ""),
        "selector": str(selector or "main"),
        "size_bytes": len(encoded),
        "truncated": truncated,
        "saved_at": datetime.now(timezone.utc).isoformat(),
        "html_path": str(html_path),
        "learned_rule": learned_rule if isinstance(learned_rule, dict) else None,
        "extracted_preview": extracted_preview if isinstance(extracted_preview, dict) else None,
    }
    meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    result = {"ok": True, **meta, "meta_path": str(meta_path)}
    if req_id:
        with _LOCK:
            _PENDING_REQS.pop(req_id, None)
            _COMPLETED_REQS[req_id] = {**result, "saved_ts": time.time()}
            _LOCK.notify_all()
    return result


def list_dom_snapshots(
    limit: int = 25,
    host_filter: str = "",
    samples_dir: Path | None = None,
) -> dict[str, Any]:
    """List saved DOM snapshots newest-first."""
    out_dir = Path(samples_dir) if samples_dir is not None else DOM_SAMPLES_DIR
    if not out_dir.is_dir():
        return {"ok": True, "dir": str(out_dir), "count": 0, "snapshots": []}

    filt = str(host_filter or "").strip().lower()
    items: list[dict[str, Any]] = []
    for f in sorted(out_dir.glob("*.html"), key=lambda p: p.stat().st_mtime, reverse=True):
        if filt and filt not in f.name.lower():
            continue
        meta_file = f.with_suffix(".meta.json")
        meta: dict[str, Any] = {}
        if meta_file.is_file():
            try:
                meta = json.loads(meta_file.read_text(encoding="utf-8", errors="replace"))
            except Exception:
                meta = {}
        items.append({
            "filename": f.name,
            "path": str(f),
            "host": meta.get("host") or f.stem.split("_")[0],
            "url": meta.get("url") or "",
            "title": meta.get("title") or "",
            "size_bytes": f.stat().st_size,
            "saved_at": meta.get("saved_at") or datetime.fromtimestamp(f.stat().st_mtime, tz=timezone.utc).isoformat(),
            "learned_rule": meta.get("learned_rule"),
            "extracted_preview": meta.get("extracted_preview"),
        })
        if len(items) >= max(1, min(int(limit or 25), 100)):
            break

    return {"ok": True, "dir": str(out_dir), "count": len(items), "snapshots": items}


def enqueue_dom_request(host_filter: str = "", selector: str = "") -> dict[str, Any]:
    """Queue a live DOM capture request for the Chrome extension background worker."""
    req_id = f"dom_{uuid.uuid4().hex[:12]}"
    entry = {
        "req_id": req_id,
        "host_filter": str(host_filter or "").strip().lower(),
        "selector": str(selector or "").strip(),
        "created_ts": time.time(),
    }
    with _LOCK:
        _prune_locked(time.time())
        _PENDING_REQS[req_id] = entry
        _LOCK.notify_all()
    return entry


def list_pending_dom_requests(wait_s: float = 0.0) -> dict[str, Any]:
    """Return active pending DOM capture requests for the Chrome extension (supports optional long-poll)."""
    clamped_wait = max(0.0, min(float(wait_s or 0.0), 25.0))
    deadline = time.time() + clamped_wait
    with _LOCK:
        while True:
            now = time.time()
            _prune_locked(now)
            reqs = list(_PENDING_REQS.values())
            if reqs or clamped_wait <= 0.0:
                break
            remaining = deadline - now
            if remaining <= 0.0:
                break
            _LOCK.wait(timeout=min(remaining, 1.0))
    return {"ok": True, "requests": reqs}


def request_live_dom_snapshot(
    host_filter: str = "",
    selector: str = "",
    timeout_s: float = 6.0,
    samples_dir: Path | None = None,
) -> dict[str, Any]:
    """Ask the Chrome extension to snapshot a matching open tab and wait up to timeout_s."""
    req = enqueue_dom_request(host_filter=host_filter, selector=selector)
    req_id = req["req_id"]
    deadline = time.time() + max(0.5, min(float(timeout_s or 6.0), 20.0))

    with _LOCK:
        while req_id not in _COMPLETED_REQS:
            remaining = deadline - time.time()
            if remaining <= 0:
                break
            _LOCK.wait(timeout=min(remaining, 0.5))
        done = _COMPLETED_REQS.pop(req_id, None)
        _PENDING_REQS.pop(req_id, None)

    if done is not None:
        done.pop("saved_ts", None)
        return done

    recent = list_dom_snapshots(limit=10, host_filter=host_filter, samples_dir=samples_dir)
    return {
        "ok": False,
        "timed_out": True,
        "req_id": req_id,
        "host_filter": host_filter,
        "hint": "No open browser tab responded in time. Open the target AI site in Chrome (with Chat Context Sync loaded) or click 'Save DOM' in the extension popup.",
        "recent_snapshots": recent.get("snapshots", []),
    }
