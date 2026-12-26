import asyncio
import datetime
import gc
import hashlib
import html as _html
import inspect
import io
import json
import logging
import math
import os
import queue
import re
import secrets
import sqlite3
import string
import tempfile
import threading
import time
import urllib.parse
import zipfile
from collections import Counter, OrderedDict, deque
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal, Optional, Union

import numpy as np
from pydantic import BaseModel, ConfigDict, Field
from .storage_codec import decompress_text, reconstruct_chunks
from fastapi import Body, Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .db import (
    CANVASES_DIR,
    DB_PATH,
    DRAFTS_DIR,
    ROOT,
    SCRIBE_WRITE_LOCK,
    connect,
    connect_scribe,
    get_scribe_db_path,
    init_db,
    run_with_sqlite_retry,
)

logger = logging.getLogger("ctx.server")
from .embed import (
    rerank_texts,
    embed_pending,
    embed_texts,
    embed_query,
    load_chat_vectors,
    invalidate_vectors_cache,
    unload_model,
)
from .export import (
    chat_to_html,
    chat_to_markdown,
    chat_to_txt,
    export_chats_to_zip,
    fetch_all_chats,
    fetch_full_chat,
    sanitize_filename,
)
from .ingest import (
    AI_LOGS_DIR,
    INBOX,
    canonicalize_chat_ref,
    ingest_antigravity,
    ingest_folder,
    ingest_payload,
    is_chat_censored,
)
from .topics import _words, assign_new_chats_to_topics, recluster

@asynccontextmanager
async def _lifespan(_app: FastAPI):
    _start_worker()
    try:
        yield
    finally:
        try:
            _QUERY_EMBED_POOL.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass


_APP_VERSION = (ROOT / "VERSION").read_text(encoding="utf-8").strip() if (ROOT / "VERSION").is_file() else "0.0.0"
app = FastAPI(title="Chat Context", version=_APP_VERSION, lifespan=_lifespan)


def _content_disposition(filename: str) -> str:
    ascii_fallback = re.sub(r"[^\x20-\x7E]", "_", filename).replace('"', "'").replace("\\", "_")
    utf8_encoded = urllib.parse.quote(filename, safe="")
    return f'attachment; filename="{ascii_fallback}"; filename*=UTF-8\'\'{utf8_encoded}'


def _parse_int(val, default: int, *, min_val: int | None = None, max_val: int | None = None, name: str = "parameter") -> int:
    if val is None or val == "":
        out = default
    elif isinstance(val, bool):
        raise HTTPException(400, detail=f"Invalid integer for {name}")
    else:
        try:
            out = int(val)
        except (TypeError, ValueError):
            raise HTTPException(400, detail=f"Invalid integer for {name}")
    if min_val is not None:
        out = max(min_val, out)
    if max_val is not None:
        out = min(max_val, out)
    return out


def _validate_safe_dir(raw_path: str, *, allow_home: bool = False) -> Path:
    if not raw_path or not str(raw_path).strip() or "\x00" in raw_path:
        raise HTTPException(400, detail="Invalid directory path")
    candidate = Path(raw_path.strip())
    if ".." in candidate.parts:
        raise HTTPException(400, detail="Path traversal ('..') is not allowed")
    try:
        resolved = candidate.expanduser().resolve()
    except (OSError, RuntimeError, ValueError):
        raise HTTPException(400, detail="Invalid directory path")
    allowed_roots: list[Path] = [CANVASES_DIR.resolve(), ROOT.resolve()]
    try:
        from .config import get_allowed_folders
        allowed_roots.extend(p.resolve() for p in get_allowed_folders())
    except (ImportError, OSError, ValueError) as exc:
        logger.debug("Failed to load allowed_folders in _validate_safe_dir: %s", exc)
    if allow_home:
        allowed_roots.append(Path.home().resolve())
    if not any(resolved == base or resolved.is_relative_to(base) for base in allowed_roots):
        raise HTTPException(400, detail="Directory path must be within canvases or configured source folders")
    return resolved


def _load_or_create_api_token() -> str:
    tok_path = DB_PATH.parent / "api_token.txt"
    tok_path.parent.mkdir(parents=True, exist_ok=True)
    if tok_path.exists():
        t = tok_path.read_text(encoding="utf-8").strip()
        if t:
            return t
    t = secrets.token_urlsafe(24)
    try:
        fd = os.open(str(tok_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.write(fd, t.encode("utf-8"))
        finally:
            os.close(fd)
        return t
    except FileExistsError:
        t2 = tok_path.read_text(encoding="utf-8").strip()
        if t2:
            return t2
        tmp_fd, tmp_name = tempfile.mkstemp(dir=str(tok_path.parent), prefix=".api_token_", suffix=".tmp")
        try:
            os.write(tmp_fd, t.encode("utf-8"))
        finally:
            os.close(tmp_fd)
        os.replace(tmp_name, str(tok_path))
        return t


API_TOKEN = _load_or_create_api_token()

_SESSION_TTL_S = 86400 * 30
_MAX_SESSIONS = 50
_SESSIONS_LOCK = threading.Lock()
_UNLOCK_FAIL_LOCK = threading.Lock()
_UNLOCK_FAILS: dict[str, list[float]] = {}
_UNLOCK_WINDOW_S = 60.0
_UNLOCK_MAX_FAILS = 5
_UNLOCK_GLOBAL_MAX_FAILS = 25
_GDRIVE_OAUTH_LOCK = threading.Lock()
_GDRIVE_OAUTH_LAST_TS = 0.0
_GDRIVE_OAUTH_PROC = None
_GDRIVE_OAUTH_COOLDOWN_S = 15.0
_LOCAL_HOSTNAMES = frozenset({"127.0.0.1", "localhost", "::1", "[::1]"})


def _sessions_file() -> Path:
    return DB_PATH.parent / "sessions.json"


def _load_sessions_unlocked() -> dict[str, float]:
    now = time.time()
    p = _sessions_file()
    if not p.is_file():
        return {}
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return {
                str(k): float(v)
                for k, v in raw.items()
                if isinstance(k, str) and isinstance(v, (int, float)) and float(v) > now
            }
    except Exception as exc:
        logger.warning("Failed to parse %s: %s", p, exc)
        try:
            bak = p.with_name(f"{p.name}.corrupt.bak")
            p.replace(bak)
        except OSError:
            pass
    return {}


def _save_sessions_unlocked(sessions: dict[str, float]) -> None:
    p = _sessions_file()
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(p.parent), prefix=".sessions_", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(sessions, fh)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, p)
        try:
            os.chmod(p, 0o600)
        except OSError:
            pass
    except Exception as exc:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        logger.error("Failed to persist sessions to %s: %s", p, exc)
        raise


def _create_session_token() -> str:
    raw = "ctx_sess_" + secrets.token_urlsafe(32)
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    now = time.time()
    with _SESSIONS_LOCK:
        sessions = _load_sessions_unlocked()
        sessions[digest] = now + _SESSION_TTL_S
        if len(sessions) > _MAX_SESSIONS:
            keep = sorted(sessions.items(), key=lambda kv: kv[1], reverse=True)[:_MAX_SESSIONS]
            sessions = dict(keep)
        _save_sessions_unlocked(sessions)
    return raw


def _verify_session_token(c_tok: str) -> bool:
    if not c_tok or not c_tok.startswith("ctx_sess_"):
        return False
    digest = hashlib.sha256(c_tok.encode("utf-8")).hexdigest()
    now = time.time()
    with _SESSIONS_LOCK:
        sessions = _load_sessions_unlocked()
        for k, exp in sessions.items():
            if secrets.compare_digest(k, digest) and exp > now:
                return True
    return False


def _is_allowed_local_host(host_hdr: str, client_host: str = "") -> bool:
    raw = (host_hdr or "").strip().lower()
    if not raw:
        return client_host == "testclient"
    if raw.startswith("["):
        end = raw.find("]")
        hostname = raw[: end + 1] if end != -1 else raw
    else:
        hostname = raw.split(":", 1)[0]
    if hostname == "testserver":
        return client_host == "testclient"
    return hostname in _LOCAL_HOSTNAMES


_ALLOWED_EXT_IDS_CACHE: tuple[float, int, list[str]] = (0.0, 0, [])
_ALLOWED_EXT_IDS_LOCK = threading.Lock()
_EXT_ID_RE = re.compile(r"^[a-p]{32}$")
_UNPINNED_EXT_IDS: OrderedDict[str, float] = OrderedDict()
_UNPINNED_EXT_IDS_LOCK = threading.Lock()
_UNPINNED_EXT_IDS_MAX = 32


def _is_valid_extension_id(ext_id: str) -> bool:
    return bool(_EXT_ID_RE.fullmatch(str(ext_id or "").strip().lower()))


def _record_unpinned_extension_id(ext_id: str) -> bool:
    """Track recently seen valid unpinned Chrome extension IDs (returns True if newly added)."""
    clean = str(ext_id or "").strip().lower()
    if not _is_valid_extension_id(clean):
        return False
    now = time.time()
    with _UNPINNED_EXT_IDS_LOCK:
        is_new = clean not in _UNPINNED_EXT_IDS
        _UNPINNED_EXT_IDS[clean] = now
        _UNPINNED_EXT_IDS.move_to_end(clean)
        while len(_UNPINNED_EXT_IDS) > _UNPINNED_EXT_IDS_MAX:
            _UNPINNED_EXT_IDS.popitem(last=False)
    return is_new


def _get_unpinned_extension_ids() -> list[str]:
    with _UNPINNED_EXT_IDS_LOCK:
        return list(reversed(_UNPINNED_EXT_IDS.keys()))


def _clear_unpinned_extension_id(ext_id: str | None = None) -> None:
    with _UNPINNED_EXT_IDS_LOCK:
        if ext_id is None:
            _UNPINNED_EXT_IDS.clear()
        else:
            _UNPINNED_EXT_IDS.pop(str(ext_id).strip().lower(), None)


def _reset_allowed_extension_ids_cache() -> None:
    global _ALLOWED_EXT_IDS_CACHE
    with _ALLOWED_EXT_IDS_LOCK:
        _ALLOWED_EXT_IDS_CACHE = (0.0, 0, [])


def _get_allowed_extension_ids() -> list[str]:
    global _ALLOWED_EXT_IDS_CACHE
    now = time.monotonic()
    cfg_mtime_ns = 0
    try:
        from .config import CONFIG_PATH, load_config
        try:
            cfg_mtime_ns = CONFIG_PATH.stat().st_mtime_ns if CONFIG_PATH.exists() else 0
        except OSError:
            cfg_mtime_ns = 0
        with _ALLOWED_EXT_IDS_LOCK:
            cached_ts, cached_mtime_ns, cached_ids = _ALLOWED_EXT_IDS_CACHE
            if cached_mtime_ns == cfg_mtime_ns and (now - cached_ts) < 5.0:
                return list(cached_ids)
        raw = load_config().get("allowed_extension_ids")
        ids = [str(x).strip().lower() for x in raw if str(x).strip()] if isinstance(raw, list) else []
        with _ALLOWED_EXT_IDS_LOCK:
            _ALLOWED_EXT_IDS_CACHE = (now, cfg_mtime_ns, ids)
        return list(ids)
    except Exception:
        return []


def _client_rate_key(request: Request) -> str:
    host = request.client.host if request.client else "unknown"
    if host in ("127.0.0.1", "::1"):
        xff = (request.headers.get("x-forwarded-for") or "").strip()
        via = (request.headers.get("via") or "").strip()
        xfp = (request.headers.get("x-forwarded-proto") or "").strip()
        if xff:
            parts = [p.strip() for p in xff.split(",") if p.strip()]
            if parts:
                return parts[-1]
        if via or xfp:
            cf = (request.headers.get("cf-connecting-ip") or "").strip()
            if cf:
                return cf
    return host


def _is_https_request(request: Request) -> bool:
    return request.url.scheme == "https" or (request.headers.get("x-forwarded-proto") or "").lower() == "https"


@app.middleware("http")
async def _remote_auth_guard(request, call_next):
    # Allow direct local requests (dashboard & Chrome extension); require Bearer/session cookie for tunneled/remote traffic
    client_host = request.client.host if request.client else ""
    forwarded = (
        request.headers.get("cf-connecting-ip")
        or request.headers.get("x-forwarded-for")
        or request.headers.get("x-real-ip")
        or request.headers.get("x-forwarded-host")
        or request.headers.get("x-forwarded-proto")
        or request.headers.get("via")
        or request.headers.get("forwarded")
    )
    is_local = client_host in ("127.0.0.1", "::1", "testclient") and not forwarded
    host_hdr = (request.headers.get("host") or "").strip().lower()
    if is_local and not _is_allowed_local_host(host_hdr, client_host):
        return Response(status_code=403, content="Forbidden: invalid Host header for local request")
    path = request.url.path
    is_unlock_post = request.method == "POST" and path == "/api/auth/unlock"
    is_public_icon = request.method in ("GET", "HEAD") and path in ("/favicon.ico", "/icon.png", "/icon.svg")
    is_well_known_mcp = request.method in ("GET", "HEAD") and path in (
        "/.well-known/mcp.json",
        "/.well-known/mcp/server-card.json",
        "/.well-known/mcp/server-cards.json",
    )
    is_public_viewer = request.method == "GET" and path == "/public"
    is_public_api = path.startswith("/api/public/") or path == "/api/public"
    is_public_comments_post = request.method == "POST" and path == "/api/public/comments"
    is_app_harness_read = request.method == "GET" and (path.startswith("/app/") or path.startswith("/api/app/"))
    is_mcp_readonly_path = path in ("/mcp", "/mcp/readonly")
    is_mcp_scoped_path = path in ("/mcp/chats", "/mcp/canvases", "/mcp/files", "/mcp/git", "/mcp/dev")
    is_mcp_path = is_mcp_readonly_path or is_mcp_scoped_path
    allow_query_tok = is_mcp_path or is_public_api or is_public_viewer or is_app_harness_read

    auth_hdr = request.headers.get("authorization") or ""
    bearer_tok = auth_hdr[7:].strip() if auth_hdr[:7].lower() == "bearer " else ""
    q_tok = (request.query_params.get("token") or "").strip() if allow_query_tok else ""
    c_tok = request.cookies.get("ctx_session") or ""

    c_ok = _verify_session_token(c_tok)
    bearer_admin_ok = bool(bearer_tok) and secrets.compare_digest(bearer_tok, API_TOKEN)
    # Restrict admin ?token= to /mcp* (kept for MCP connector compatibility);
    # /public, /app/*, and /api/app/* only accept ctx_ro_... share keys via query param.
    q_admin_ok = bool(q_tok) and is_mcp_path and secrets.compare_digest(q_tok, API_TOKEN)

    request.state.auth_role = "admin" if (is_local or c_ok or bearer_admin_ok or q_admin_ok) else "anonymous"
    request.state.share_key = None

    # Enforce optional pinned Chrome extension ID allowlist if configured
    origin_hdr = (request.headers.get("origin") or "").strip()
    origin_low = origin_hdr.lower()
    allowed_ext_ids: list[str] = []
    if origin_low.startswith("chrome-extension://"):
        allowed_ext_ids = _get_allowed_extension_ids()
        if allowed_ext_ids:
            ext_id = urllib.parse.urlparse(origin_low).netloc
            if ext_id not in allowed_ext_ids:
                return Response(status_code=403, content="Forbidden: Chrome extension origin not in allowed_extension_ids")

    # CSRF defense-in-depth for cookie-authenticated or unauthenticated local state-changing requests.
    if (
        (c_ok or is_local)
        and not bearer_admin_ok
        and not q_admin_ok
        and request.method in ("POST", "PUT", "PATCH", "DELETE")
        and not is_unlock_post
    ):
        is_ext_origin = origin_low.startswith("chrome-extension://")
        sec_fetch = (request.headers.get("sec-fetch-site") or "").strip().lower()
        if is_ext_origin and not allowed_ext_ids:
            ext_id = urllib.parse.urlparse(origin_low).netloc
            is_new_id = _record_unpinned_extension_id(ext_id)
            if is_new_id or not getattr(app.state, "_warned_unpinned_ext_origin", False):
                app.state._warned_unpinned_ext_origin = True
                shown_id = ext_id if _is_valid_extension_id(ext_id) else "invalid-id"
                logger.warning(
                    "Unpinned chrome-extension:// origin (%s) allowed on state-changing request; "
                    "configure allowed_extension_ids in data/config.json (or click Pin Ext in Console) "
                    "to restrict extension access.",
                    shown_id,
                )
            if sec_fetch == "cross-site":
                return Response(status_code=403, content="Forbidden: cross-site request blocked for unpinned extension origin")
        elif not is_ext_origin:
            if origin_low == "null":
                return Response(status_code=403, content="Forbidden: opaque-origin request blocked on state-changing request")
            if sec_fetch == "cross-site":
                return Response(status_code=403, content="Forbidden: cross-site request blocked")
            if origin_hdr and host_hdr:
                origin_host = urllib.parse.urlparse(origin_hdr).netloc.lower()
                if origin_host and origin_host != host_hdr:
                    return Response(status_code=403, content="Forbidden: origin mismatch on state-changing request")

    # Check if a read-only share key (ctx_ro_...) was presented via Bearer or ?token=
    candidate_ro_tok = bearer_tok if bearer_tok.startswith("ctx_ro_") else (q_tok if q_tok.startswith("ctx_ro_") else "")
    if candidate_ro_tok and request.method != "OPTIONS":
        from .share_keys import verify_share_key
        key_rec = verify_share_key(candidate_ro_tok, touch=(request.method != "HEAD"))
        if not key_rec:
            return Response(status_code=401, content="Unauthorized: invalid, revoked, or expired read-only share key")
        request.state.auth_role = "readonly"
        request.state.share_key = key_rec
        # Strict allowlist: read-only keys can ONLY access /mcp, /mcp/readonly, GET /api/public/*,
        # POST /api/public/comments (only when student_mode is enabled), and GET /public
        allowed_ro = (
            (is_mcp_readonly_path and request.method in ("HEAD", "GET", "POST"))
            or (is_public_api and request.method == "GET")
            or (is_public_comments_post and bool(key_rec.get("student_mode")))
            or is_public_viewer
            or is_app_harness_read
        )
        if not allowed_ro:
            return Response(
                status_code=403,
                content="Forbidden: read-only share key cannot access this endpoint or perform write operations",
            )
        return await call_next(request)

    # /mcp/readonly and /api/public/* ALWAYS require a valid share key (even locally, never fall back to admin)
    if (path == "/mcp/readonly" or is_public_api) and request.method != "OPTIONS":
        return Response(status_code=401, content="Unauthorized: valid read-only share key (ctx_ro_...) required")

    if not is_local and request.method != "OPTIONS" and not is_unlock_post and not is_public_viewer and not is_public_icon and not is_well_known_mcp:
        if not (bearer_admin_ok or q_admin_ok or c_ok):
            accept = (request.headers.get("accept") or "").lower()
            if request.method == "GET" and "text/html" in accept:
                unlock_html = (
                    "<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'/>"
                    "<meta name='viewport' content='width=device-width,initial-scale=1'/>"
                    "<title>Chat Context — Unlock Remote Access</title>"
                    "<style>body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;"
                    "background:#0d1117;color:#e6edf3;font-family:-apple-system,BlinkMacSystemFont,sans-serif;padding:16px}"
                    ".card{max-width:400px;width:100%;background:#161b22;border:1px solid #30363d;border-radius:12px;padding:24px}"
                    "h1{font-size:18px;margin:0 0 8px}p{font-size:13px;color:#8b949e;margin:0 0 16px;line-height:1.45}"
                    "input{width:100%;box-sizing:border-box;padding:10px 12px;border-radius:8px;border:1px solid #30363d;"
                    "background:#0d1117;color:#e6edf3;font-size:14px;margin-bottom:12px}"
                    "button{width:100%;padding:10px 14px;border:0;border-radius:8px;background:#2f81f7;color:#fff;"
                    "font-size:14px;font-weight:600;cursor:pointer}</style></head><body><div class='card'>"
                    "<h1>Chat Context Remote Access</h1>"
                    "<p>Enter the token from <code>api_token.txt</code> on your host machine.</p>"
                    "<form method='POST' action='/api/auth/unlock'>"
                    "<input type='password' name='token' placeholder='Paste API token...' required autofocus/>"
                    "<button type='submit'>Unlock Dashboard</button></form></div></body></html>"
                )
                return Response(status_code=401, content=unlock_html, media_type="text/html")
            return Response(status_code=401, content="Unauthorized: valid Bearer token required")
    try:
        return await call_next(request)
    except Exception as _exc:
        logger.error("Unhandled route exception %s %s: %s", request.method, request.url.path, _exc)
        raise


@app.post("/api/auth/unlock")
async def auth_unlock(request: Request):
    rkey = _client_rate_key(request)
    now = time.monotonic()
    with _UNLOCK_FAIL_LOCK:
        for k in list(_UNLOCK_FAILS.keys()):
            kept = [ts for ts in _UNLOCK_FAILS[k] if now - ts < _UNLOCK_WINDOW_S]
            if kept:
                _UNLOCK_FAILS[k] = kept
            else:
                _UNLOCK_FAILS.pop(k, None)
        recent = _UNLOCK_FAILS.get(rkey, [])
        total_recent = sum(len(v) for v in _UNLOCK_FAILS.values())
        if len(recent) >= _UNLOCK_MAX_FAILS or total_recent >= _UNLOCK_GLOBAL_MAX_FAILS:
            raise HTTPException(status_code=429, detail="Too many failed unlock attempts. Try again in a minute.")

    _max_unlock_bytes = 16 * 1024
    cl_hdr = request.headers.get("content-length")
    if cl_hdr:
        try:
            if int(cl_hdr) > _max_unlock_bytes:
                raise HTTPException(status_code=413, detail="Request body too large")
        except ValueError:
            pass
    raw_body = await request.body()
    if len(raw_body) > _max_unlock_bytes:
        raise HTTPException(status_code=413, detail="Request body too large")
    ctype = (request.headers.get("content-type") or "").lower()
    tok = ""
    if "application/json" in ctype:
        try:
            parsed = json.loads(raw_body.decode("utf-8", errors="replace") or "{}")
            if isinstance(parsed, dict):
                tok = str(parsed.get("token") or "").strip()
        except (json.JSONDecodeError, TypeError):
            tok = ""
    else:
        form = urllib.parse.parse_qs(raw_body.decode("utf-8", errors="replace"), keep_blank_values=False)
        tok = str((form.get("token") or [""])[0]).strip()
    if not tok or not secrets.compare_digest(tok, API_TOKEN):
        with _UNLOCK_FAIL_LOCK:
            _UNLOCK_FAILS.setdefault(rkey, []).append(time.monotonic())
        raise HTTPException(status_code=401, detail="Invalid API token")
    with _UNLOCK_FAIL_LOCK:
        _UNLOCK_FAILS.pop(rkey, None)
    try:
        sess_tok = _create_session_token()
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"Failed to persist session: {exc}")
    resp = RedirectResponse(url="/", status_code=303)
    resp.set_cookie(
        key="ctx_session",
        value=sess_tok,
        httponly=True,
        samesite="strict",
        secure=_is_https_request(request),
        path="/",
        max_age=_SESSION_TTL_S,
    )
    return resp


# Register CORSMiddleware AFTER _remote_auth_guard so Starlette wraps auth responses (including 401s) with CORS headers.
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "https://gemini.google.com",
        "https://claude.ai",
        "https://chatgpt.com",
        "https://chat.openai.com",
        "https://notebooklm.google.com",
        "https://notebook.google.com",
    ],
    allow_origin_regex=r"^(chrome-extension://[a-p]{32}|https://(gemini\.google\.com|claude\.ai|chatgpt\.com|chat\.openai\.com|notebooklm\.google\.com|notebook\.google\.com))$",
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"],
    allow_headers=["Authorization", "Content-Type", "Accept", "Origin", "X-Requested-With", "Mcp-Session-Id", "Last-Event-Id"],
)
UI = ROOT / "ui"


@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    ico = UI / "icon.ico"
    if ico.is_file():
        return FileResponse(ico, media_type="image/x-icon")
    return Response(status_code=204)


@app.get("/icon.svg", include_in_schema=False)
async def app_icon_svg():
    svg = UI / "icon.svg"
    if svg.is_file():
        return FileResponse(svg, media_type="image/svg+xml")
    return Response(status_code=204)


@app.get("/icon.png", include_in_schema=False)
async def app_icon_png():
    png = UI / "icon.png"
    if png.is_file():
        return FileResponse(png, media_type="image/png")
    return Response(status_code=204)


def _build_mcp_server_card(request: Request) -> dict:
    """Build unauthenticated SEP-2127 MCP Server Card JSON (no tools list, no secrets)."""
    from .mcp_server import _get_server_icons

    base, _is_tunnel, _src = _resolve_public_base_url(request)
    icons = _get_server_icons()
    return {
        "$schema": "https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json",
        "name": "io.github.alisru/chat-context",
        "title": "Chat Context",
        "description": "Local-first AI memory, hybrid search, knowledge graph, skills library, and Living Canvases.",
        "version": _APP_VERSION,
        "websiteUrl": "https://github.com/alisru/chat-context",
        "repository": {"url": "https://github.com/alisru/chat-context", "source": "github"},
        "protocolVersions": ["2025-11-25"],
        "icons": icons,
        "remotes": [{"type": "streamable-http", "url": f"{base}/mcp"}],
        "authentication": {"type": "bearer", "required": True},
    }


@app.head("/.well-known/mcp.json", include_in_schema=False)
@app.head("/.well-known/mcp/server-card.json", include_in_schema=False)
@app.head("/.well-known/mcp/server-cards.json", include_in_schema=False)
async def mcp_server_card_head():
    return Response(status_code=200, media_type="application/json")


@app.get("/.well-known/mcp.json", include_in_schema=False)
@app.get("/.well-known/mcp/server-card.json", include_in_schema=False)
@app.get("/.well-known/mcp/server-cards.json", include_in_schema=False)
async def mcp_server_card(request: Request):
    return JSONResponse(
        content=_build_mcp_server_card(request),
        headers={"Cache-Control": "public, max-age=300"},
    )


def get_con():
    con = connect()
    try:
        yield con
    finally:
        con.close()


def get_scribe_con():
    con = connect_scribe(init=True)
    try:
        yield con
    finally:
        con.close()


@app.get("/")
def index():
    return FileResponse(UI / "index.html", headers={"Cache-Control": "no-store"})


@app.get("/api/plugins")
def api_plugins():
    from .plugins import get_loaded_plugins_info
    return get_loaded_plugins_info()


try:
    from .plugins import load_local_plugins as _load_local_plugins
    _load_local_plugins(app, connect)
except Exception as _plug_exc:
    logger.warning("Local plugin loader skipped: %s", _plug_exc)




@app.get("/api/insights/orphaned-canvases")
def api_orphaned_canvases(limit: int = 80, canvases_dir: str | None = None, con=Depends(get_con)):
    from .insights import find_orphaned_canvases
    safe_dir = str(_validate_safe_dir(canvases_dir)) if canvases_dir else None
    limit = max(1, min(int(limit), 500))
    return {"items": find_orphaned_canvases(con, limit=limit, canvases_dir=safe_dir)}


@app.get("/api/insights/concept-evolution")
def api_concept_evolution(term: str = "", limit: int = 50, con=Depends(get_con)):
    from .insights import trace_concept_evolution
    limit = max(1, min(int(limit), 500))
    return {"term": term, "items": trace_concept_evolution(con, term=term, limit=limit)}


@app.get("/api/insights/unfinished-ideas")
def api_unfinished_ideas(limit: int = 50, con=Depends(get_con)):
    from .insights import find_unfinished_ideas
    limit = max(1, min(int(limit), 500))
    return {"items": find_unfinished_ideas(con, limit=limit)}


@app.head("/mcp")
def mcp_head():
    return Response(status_code=200)


@app.get("/mcp")
async def mcp_info(request: Request):
    # If client requests an SSE stream on GET /mcp, hold a lightweight keepalive stream per MCP Streamable HTTP spec
    if "text/event-stream" in (request.headers.get("accept") or "").lower():
        sid = request.headers.get("mcp-session-id") or "chat-context-session-1"

        async def _sse_keepalive():
            yield ": connected\n\n"
            for _ in range(20):
                if await request.is_disconnected():
                    break
                await asyncio.sleep(15)
                yield ": ping\n\n"

        return StreamingResponse(
            _sse_keepalive(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Mcp-Session-Id": sid},
        )
    share_key = getattr(request.state, "share_key", None)
    if share_key:
        from .mcp_server import get_readonly_tools
        tool_list = get_readonly_tools(share_key)
        return {
            "name": "chat-context-readonly",
            "protocolVersion": "2025-11-25",
            "transport": "streamable-http",
            "endpoint": "/mcp/readonly",
            "mode": "readonly",
            "label": share_key.get("label"),
            "scopes": share_key.get("scopes", ["canvases"]),
            "tools": [t["name"] for t in tool_list],
        }
    from .mcp_server import TOOLS, get_compact_tools
    compact = (request.query_params.get("mode") or "").strip().lower() == "compact"
    tool_list = get_compact_tools() if compact else TOOLS
    return {
        "name": "chat-context-compact" if compact else "chat-context",
        "protocolVersion": "2025-11-25",
        "transport": "streamable-http",
        "endpoint": "/mcp",
        "mode": "compact" if compact else "full",
        "tools": [t["name"] for t in tool_list],
    }


_MCP_SESSION_CLIENTS_MAX = 256
_MCP_SESSION_CLIENTS_LOCK = threading.Lock()
_MCP_SESSION_CLIENTS: OrderedDict[str, str] = OrderedDict()


def _clean_mcp_label(val: object, max_len: int = 48) -> str:
    s = re.sub(r"[^A-Za-z0-9._:/#-]+", "-", str(val or "").strip()).strip("-")
    return s[:max_len]


def _mcp_session_key(request: Request) -> str:
    sid = (request.headers.get("mcp-session-id") or "").strip()
    if sid:
        return sid
    client_host = request.client.host if getattr(request, "client", None) else ""
    ua = (request.headers.get("user-agent") or "")[:64]
    if client_host or ua:
        return "fp:" + hashlib.sha256(f"{client_host}|{ua}".encode("utf-8", "ignore")).hexdigest()[:8]
    return ""


def _record_mcp_client_info(payload: dict, request: Request) -> None:
    """Remember params.clientInfo.name from MCP initialize payloads in a bounded map."""
    if not isinstance(payload, dict) or payload.get("method") != "initialize":
        return
    params = payload.get("params") if isinstance(payload.get("params"), dict) else {}
    client_info = params.get("clientInfo") if isinstance(params.get("clientInfo"), dict) else {}
    cname = _clean_mcp_label(client_info.get("name"), max_len=36)
    if not cname:
        return
    skey = _mcp_session_key(request)
    if not skey:
        return
    with _MCP_SESSION_CLIENTS_LOCK:
        _MCP_SESSION_CLIENTS[skey] = cname
        _MCP_SESSION_CLIENTS.move_to_end(skey)
        while len(_MCP_SESSION_CLIENTS) > _MCP_SESSION_CLIENTS_MAX:
            _MCP_SESSION_CLIENTS.popitem(last=False)


def resolve_mcp_agent_id(payload: dict, request: Request) -> str:
    """Resolve caller label: arguments.agent_id > X-Agent-Id > ?client= > clientInfo#sid > ''."""
    params = payload.get("params") if isinstance(payload, dict) and isinstance(payload.get("params"), dict) else {}
    args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
    explicit = _clean_mcp_label(args.get("agent_id"))
    if explicit:
        return explicit
    hdr = _clean_mcp_label(request.headers.get("x-agent-id"))
    if hdr:
        return hdr
    qclient = _clean_mcp_label(request.query_params.get("client"))
    if qclient:
        return qclient
    skey = _mcp_session_key(request)
    if skey:
        with _MCP_SESSION_CLIENTS_LOCK:
            cname = _MCP_SESSION_CLIENTS.get(skey, "")
        if cname:
            sid = (request.headers.get("mcp-session-id") or "").strip()
            if sid:
                suffix = _clean_mcp_label(sid[-4:], max_len=4)
                return f"{cname}#{suffix}" if suffix else cname
            return cname
    return ""


def _mcp_call_log_meta(payload: dict, request: Request, agent_id: Optional[str] = None) -> str:
    """Return compact sanitized metadata for tools/call and initialize logs (never logs bodies/secrets)."""
    if not isinstance(payload, dict):
        return ""
    method = payload.get("method")
    params = payload.get("params") if isinstance(payload.get("params"), dict) else {}
    if method == "initialize":
        parts: list[str] = []
        pv = _clean_mcp_label(params.get("protocolVersion"), max_len=24)
        if pv:
            parts.append(f"protocolVersion={pv}")
        cinfo = params.get("clientInfo") if isinstance(params.get("clientInfo"), dict) else {}
        cname = _clean_mcp_label(cinfo.get("name"), max_len=36)
        if cname:
            parts.append(f"client={cname}")
        cver = _clean_mcp_label(cinfo.get("version"), max_len=24)
        if cver:
            parts.append(f"clientVer={cver}")
        return (" " + " ".join(parts)) if parts else ""
    if method != "tools/call":
        return ""
    args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
    parts: list[str] = []
    tname = _clean_mcp_label(params.get("name"))
    if tname:
        parts.append(f"tool={tname}")
    tmode = _clean_mcp_label(args.get("mode"))
    if tmode:
        parts.append(f"mode={tmode}")
    agent = _clean_mcp_label(agent_id) if agent_id is not None else resolve_mcp_agent_id(payload, request)
    if agent:
        parts.append(f"agent={agent}")
    return (" " + " ".join(parts)) if parts else ""


def _mcp_tool_tag(payload: dict) -> str:
    """Return a compact tag like `canvases-patch_node` or `local_dev-read_file` for MCP log lines."""
    if not isinstance(payload, dict):
        return ""
    if payload.get("method") != "tools/call":
        return ""
    params = payload.get("params") if isinstance(payload.get("params"), dict) else {}
    args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
    tname = _clean_mcp_label(params.get("name")) or ""
    tmode = _clean_mcp_label(args.get("mode")) or ""
    if tname and tmode:
        return f"{tname}-{tmode}"
    return tname or tmode


def _mcp_extract_error_text(resp: object) -> str:
    """Extract a short single-line error description from an MCP JSON-RPC error or isError result."""
    if not isinstance(resp, dict):
        return ""
    if isinstance(resp.get("error"), dict):
        code = resp["error"].get("code")
        msg = str(resp["error"].get("message") or "").replace("\n", " ").strip()
        return f"err_code={code} err_msg={msg[:240]}"
    res = resp.get("result")
    if isinstance(res, dict) and res.get("isError"):
        parts: list[str] = []
        content = res.get("content")
        if isinstance(content, list):
            for item in content:
                if isinstance(item, dict) and item.get("text"):
                    parts.append(str(item["text"]))
        elif isinstance(content, str):
            parts.append(content)
        if not parts and res.get("message"):
            parts.append(str(res["message"]))
        msg = " ".join(parts).replace("\n", " ").strip()
        if not msg:
            msg = str(res)[:240].replace("\n", " ")
        return f"isError=True err_msg={msg[:240]}"
    return ""


def _ts_prefix() -> str:
    return datetime.datetime.now().strftime("[%H:%M:%S]")


from collections import deque as _deque

_MCP_TOKEN_LOCK = threading.Lock()
_MCP_TOKEN_STATS: dict[str, object] = {
    "calls": 0,
    "est_in_tok": 0,
    "est_out_tok": 0,
    "recent": _deque(maxlen=30),
    "heaviest": [],
}


def _mcp_record_and_attach_tokens(
    payload: object,
    resp: object,
    *,
    method: str,
    meta: str,
    dt_ms: float,
    route: str = "/mcp",
) -> str:
    """Estimate in/out tokens for an MCP call, attach _meta.token_estimate, and update rolling stats."""
    import json as _json
    try:
        in_chars = len(_json.dumps(payload, ensure_ascii=False, default=str)) if payload is not None else 0
    except Exception:
        in_chars = 0
    try:
        out_chars = len(_json.dumps(resp, ensure_ascii=False, default=str)) if resp is not None else 0
    except Exception:
        out_chars = 0
    est_in_tok = max(0, round(in_chars / 3.8))
    est_out_tok = max(0, round(out_chars / 3.8))

    if isinstance(resp, dict) and isinstance(resp.get("result"), dict):
        res_obj = resp["result"]
        content = res_obj.get("content")
        already_has_meta = False
        if isinstance(content, list) and content:
            last_c = content[-1]
            if isinstance(last_c, dict) and isinstance(last_c.get("text"), str) and '"_meta"' in last_c["text"]:
                already_has_meta = True
        if not already_has_meta:
            res_meta = res_obj.setdefault("_meta", {})
            if isinstance(res_meta, dict):
                res_meta["tok"] = {"in": est_in_tok, "out": est_out_tok}

    entry = {
        "ts": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "route": route,
        "method": method,
        "meta": meta.strip(),
        "dt_ms": round(dt_ms, 1),
        "est_in_tok": est_in_tok,
        "est_out_tok": est_out_tok,
        "out_chars": out_chars,
    }
    with _MCP_TOKEN_LOCK:
        _MCP_TOKEN_STATS["calls"] = int(_MCP_TOKEN_STATS["calls"]) + 1
        _MCP_TOKEN_STATS["est_in_tok"] = int(_MCP_TOKEN_STATS["est_in_tok"]) + est_in_tok
        _MCP_TOKEN_STATS["est_out_tok"] = int(_MCP_TOKEN_STATS["est_out_tok"]) + est_out_tok
        recent_dq = _MCP_TOKEN_STATS["recent"]
        recent_dq.append(entry)  # type: ignore[attr-defined]
        heaviest: list[dict] = list(_MCP_TOKEN_STATS["heaviest"])  # type: ignore[arg-type]
        heaviest.append(entry)
        heaviest.sort(key=lambda r: r.get("est_out_tok", 0), reverse=True)
        _MCP_TOKEN_STATS["heaviest"] = heaviest[:10]

    return f" tok_in=~{est_in_tok} tok_out=~{est_out_tok}"


@app.delete("/mcp")
def mcp_delete_session():
    """Acknowledge MCP Streamable HTTP session termination cleanly."""
    return Response(status_code=204)


@app.post("/mcp")
def mcp_http(request: Request, payload: dict = Body(...)):
    """Streamable HTTP MCP JSON-RPC 2.0 endpoint so any local or tunneled AI client can connect."""
    share_key = getattr(request.state, "share_key", None)
    t0 = time.perf_counter()
    method = payload.get("method", "")
    _record_mcp_client_info(payload, request)
    resolved_agent = resolve_mcp_agent_id(payload, request)
    meta = _mcp_call_log_meta(payload, request, agent_id=resolved_agent)
    tag = _mcp_tool_tag(payload)
    tag_suffix = f":{tag}" if tag else ""
    if method == "tools/call":
        print(f"{_ts_prefix()} [mcp:start{tag_suffix}] method={method}{meta} ro={bool(share_key)}", flush=True)
    try:
        if share_key:
            from .mcp_server import handle_readonly_jsonrpc
            resp = handle_readonly_jsonrpc(payload, share_key)
        else:
            from .mcp_server import handle_jsonrpc
            compact = (request.query_params.get("mode") or "").strip().lower() == "compact"
            resp = handle_jsonrpc(payload, compact=compact, default_agent_id=resolved_agent)
    except Exception as exc:
        dt_ms = (time.perf_counter() - t0) * 1000.0
        import traceback as _tb
        print(
            f"{_ts_prefix()} [mcp:err{tag_suffix}] method={method}{meta} ro={bool(share_key)} dt={dt_ms:.1f}ms exc={type(exc).__name__}: {exc}\n{_tb.format_exc()}",
            flush=True,
        )
        raise
    dt_ms = (time.perf_counter() - t0) * 1000.0
    err_info = _mcp_extract_error_text(resp)
    is_err = bool(err_info)
    err_part = f" {err_info}" if err_info else ""
    tok_part = _mcp_record_and_attach_tokens(payload, resp, method=method, meta=meta, dt_ms=dt_ms, route="/mcp")
    print(f"{_ts_prefix()} [mcp{tag_suffix}] method={method}{meta} ro={bool(share_key)} dt={dt_ms:.1f}ms has_resp={resp is not None}{tok_part}{err_part}", flush=True)
    if dt_ms >= 2000.0:
        print(f"{_ts_prefix()} [mcp:slow{tag_suffix}] method={method}{meta} ro={bool(share_key)} dt={dt_ms:.1f}ms{err_part}", flush=True)
    elif is_err:
        print(f"{_ts_prefix()} [mcp:err{tag_suffix}] method={method}{meta} ro={bool(share_key)} dt={dt_ms:.1f}ms{err_part}", flush=True)
    sid = request.headers.get("mcp-session-id") or "chat-context-session-1"
    if resp is None:
        return Response(status_code=202, headers={"Mcp-Session-Id": sid})
    return JSONResponse(content=resp, headers={"Mcp-Session-Id": sid})


@app.head("/mcp/readonly")
def mcp_readonly_head():
    return Response(status_code=200)


@app.get("/mcp/readonly")
async def mcp_readonly_info(request: Request):
    share_key = getattr(request.state, "share_key", None)
    if not share_key:
        raise HTTPException(401, "Valid read-only share key required")
    return await mcp_info(request)


@app.post("/mcp/readonly")
def mcp_readonly_http(request: Request, payload: dict = Body(...)):
    """Dedicated read-only MCP endpoint; strictly requires a valid share key and never permits writes."""
    share_key = getattr(request.state, "share_key", None)
    if not share_key:
        raise HTTPException(401, "Valid read-only share key required")
    t0 = time.perf_counter()
    method = payload.get("method", "") if isinstance(payload, dict) else ""
    _record_mcp_client_info(payload, request)
    resolved_agent = resolve_mcp_agent_id(payload, request)
    meta = _mcp_call_log_meta(payload, request, agent_id=resolved_agent)
    tag = _mcp_tool_tag(payload)
    tag_suffix = f":{tag}" if tag else ""
    if method == "tools/call":
        print(f"{_ts_prefix()} [mcp/ro:start{tag_suffix}] method={method}{meta} ro=True", flush=True)
    try:
        from .mcp_server import handle_readonly_jsonrpc
        resp = handle_readonly_jsonrpc(payload, share_key)
    except Exception as exc:
        dt_ms = (time.perf_counter() - t0) * 1000.0
        import traceback as _tb
        print(
            f"{_ts_prefix()} [mcp/ro:err{tag_suffix}] method={method}{meta} ro=True dt={dt_ms:.1f}ms exc={type(exc).__name__}: {exc}\n{_tb.format_exc()}",
            flush=True,
        )
        raise
    dt_ms = (time.perf_counter() - t0) * 1000.0
    err_info = _mcp_extract_error_text(resp)
    err_part = f" {err_info}" if err_info else ""
    tok_part = _mcp_record_and_attach_tokens(payload, resp, method=method, meta=meta, dt_ms=dt_ms, route="/mcp/readonly")
    print(f"{_ts_prefix()} [mcp/ro{tag_suffix}] method={method}{meta} ro=True dt={dt_ms:.1f}ms has_resp={resp is not None}{tok_part}{err_part}", flush=True)
    if dt_ms >= 2000.0:
        print(f"{_ts_prefix()} [mcp/ro:slow{tag_suffix}] method={method}{meta} ro=True dt={dt_ms:.1f}ms{err_part}", flush=True)
    elif err_info:
        print(f"{_ts_prefix()} [mcp/ro:err{tag_suffix}] method={method}{meta} ro=True dt={dt_ms:.1f}ms{err_part}", flush=True)
    sid = request.headers.get("mcp-session-id") or "chat-context-ro-1"
    if resp is None:
        return Response(status_code=202, headers={"Mcp-Session-Id": sid})
    return JSONResponse(content=resp, headers={"Mcp-Session-Id": sid})


def _register_scoped_mcp_routes(tier: str):
    route_path = f"/mcp/{tier}"

    @app.head(route_path, name=f"mcp_{tier}_head")
    def _scoped_head():
        return Response(status_code=200)

    @app.get(route_path, name=f"mcp_{tier}_info")
    async def _scoped_info(request: Request):
        if getattr(request.state, "auth_role", "") != "admin":
            raise HTTPException(403, f"Admin or local access required for {route_path}")
        if "text/event-stream" in (request.headers.get("accept") or "").lower():
            sid = request.headers.get("mcp-session-id") or f"chat-context-{tier}-1"

            async def _sse_keepalive():
                yield ": connected\n\n"
                for _ in range(20):
                    if await request.is_disconnected():
                        break
                    await asyncio.sleep(15)
                    yield ": ping\n\n"

            return StreamingResponse(
                _sse_keepalive(),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Mcp-Session-Id": sid},
            )
        from .mcp_server import get_scoped_tools
        tool_list = get_scoped_tools(tier)
        return {
            "name": f"chat-context-{tier}",
            "protocolVersion": "2025-11-25",
            "transport": "streamable-http",
            "endpoint": route_path,
            "tier": tier,
            "tools": [t["name"] for t in tool_list],
        }

    @app.post(route_path, name=f"mcp_{tier}_http")
    def _scoped_http(request: Request, payload: dict = Body(...)):
        if getattr(request.state, "auth_role", "") != "admin":
            raise HTTPException(403, f"Admin or local access required for {route_path}")
        from .mcp_server import handle_scoped_jsonrpc
        t0 = time.perf_counter()
        method = payload.get("method", "") if isinstance(payload, dict) else ""
        _record_mcp_client_info(payload, request)
        resolved_agent = resolve_mcp_agent_id(payload, request)
        meta = _mcp_call_log_meta(payload, request, agent_id=resolved_agent)
        tag = _mcp_tool_tag(payload)
        tag_suffix = f":{tag}" if tag else ""
        if method == "tools/call":
            print(f"{_ts_prefix()} [mcp/{tier}:start{tag_suffix}] method={method}{meta}", flush=True)
        try:
            resp = handle_scoped_jsonrpc(payload, tier, default_agent_id=resolved_agent)
        except Exception as exc:
            dt_ms = (time.perf_counter() - t0) * 1000.0
            import traceback as _tb
            print(
                f"{_ts_prefix()} [mcp/{tier}:err{tag_suffix}] method={method}{meta} dt={dt_ms:.1f}ms exc={type(exc).__name__}: {exc}\n{_tb.format_exc()}",
                flush=True,
            )
            raise
        dt_ms = (time.perf_counter() - t0) * 1000.0
        err_info = _mcp_extract_error_text(resp)
        err_part = f" {err_info}" if err_info else ""
        tok_part = _mcp_record_and_attach_tokens(payload, resp, method=method, meta=meta, dt_ms=dt_ms, route=route_path)
        print(f"{_ts_prefix()} [mcp/{tier}{tag_suffix}] method={method}{meta} dt={dt_ms:.1f}ms has_resp={resp is not None}{tok_part}{err_part}", flush=True)
        if dt_ms >= 2000.0:
            print(f"{_ts_prefix()} [mcp/{tier}:slow{tag_suffix}] method={method}{meta} dt={dt_ms:.1f}ms{err_part}", flush=True)
        elif err_info:
            print(f"{_ts_prefix()} [mcp/{tier}:err{tag_suffix}] method={method}{meta} dt={dt_ms:.1f}ms{err_part}", flush=True)
        sid = request.headers.get("mcp-session-id") or f"chat-context-{tier}-1"
        if resp is None:
            return Response(status_code=202, headers={"Mcp-Session-Id": sid})
        return JSONResponse(content=resp, headers={"Mcp-Session-Id": sid})


for _mcp_tier in ("chats", "canvases", "files", "git"):
    _register_scoped_mcp_routes(_mcp_tier)


@app.get("/api/mcp/stats")
def api_mcp_token_stats():
    """Return rolling MCP call counts, estimated tokens in/out, recent calls, and heaviest calls."""
    with _MCP_TOKEN_LOCK:
        return {
            "ok": True,
            "calls": _MCP_TOKEN_STATS["calls"],
            "est_in_tok": _MCP_TOKEN_STATS["est_in_tok"],
            "est_out_tok": _MCP_TOKEN_STATS["est_out_tok"],
            "est_total_tok": int(_MCP_TOKEN_STATS["est_in_tok"]) + int(_MCP_TOKEN_STATS["est_out_tok"]),
            "heaviest": list(_MCP_TOKEN_STATS["heaviest"]),  # type: ignore[arg-type]
            "recent": list(_MCP_TOKEN_STATS["recent"]),  # type: ignore[arg-type]
        }


# ── Optional Companion dev_runner_mcp Reverse Proxy (/mcp/dev) ───────────

_DEV_RUNNER_DEFAULTS = {
    "dev_runner_enabled": False,
    "dev_runner_url": "http://127.0.0.1:8770/mcp",
    "dev_runner_dir": "",
    "dev_runner_token_file": "",
}


def _load_dev_runner_config(root: Path | None = None) -> dict:
    """Load off-by-default dev_runner_mcp config from config.json with safe sibling fallbacks."""
    base_root = Path(root) if root is not None else ROOT
    raw: dict = {}
    if root is None:
        try:
            from .config import load_config
            loaded = load_config()
            if isinstance(loaded, dict):
                raw = loaded
        except Exception:
            raw = {}
    else:
        cfg_path = base_root / "config.json"
        if cfg_path.is_file():
            try:
                loaded = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
                if isinstance(loaded, dict):
                    raw = loaded
            except Exception:
                raw = {}
    enabled = bool(raw.get("dev_runner_enabled", _DEV_RUNNER_DEFAULTS["dev_runner_enabled"]))
    url = str(raw.get("dev_runner_url") or _DEV_RUNNER_DEFAULTS["dev_runner_url"]).strip()
    dr_dir = str(raw.get("dev_runner_dir") or "").strip()
    if not dr_dir:
        dr_dir = str((base_root.parent / "dev_runner_mcp"))
    tok_file = str(raw.get("dev_runner_token_file") or "").strip()
    if not tok_file:
        tok_file = str(Path(dr_dir) / "data" / "token.txt")
    return {
        "dev_runner_enabled": enabled,
        "dev_runner_url": url,
        "dev_runner_dir": dr_dir,
        "dev_runner_token_file": tok_file,
    }


def _is_loopback_http_url(url: str) -> bool:
    """Allow only http/https loopback targets (127.0.0.1, localhost, ::1) to prevent SSRF."""
    try:
        parsed = urllib.parse.urlparse(str(url or "").strip())
    except Exception:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    host = (parsed.hostname or "").strip().lower()
    return host in ("127.0.0.1", "localhost", "::1")


def _read_dev_runner_token(cfg: dict) -> str:
    """Read upstream bearer token from DEV_RUNNER_TOKEN env or dev_runner_token_file (never log)."""
    env_tok = os.environ.get("DEV_RUNNER_TOKEN", "").strip()
    if env_tok:
        return env_tok
    tf_str = str(cfg.get("dev_runner_token_file") or "").strip()
    if not tf_str:
        return ""
    try:
        tf = Path(tf_str)
        if tf.is_file():
            return tf.read_text(encoding="utf-8", errors="ignore").strip()
    except OSError:
        return ""
    return ""


@app.api_route(
    "/mcp/dev",
    methods=["HEAD", "GET", "POST", "DELETE", "OPTIONS"],
    name="mcp_dev_proxy",
)
async def mcp_dev_proxy(request: Request):
    """Admin-only loopback reverse proxy to optional companion dev_runner_mcp (/mcp/dev)."""
    import urllib.error
    import urllib.request

    if request.method == "OPTIONS":
        return Response(status_code=204)
    if getattr(request.state, "auth_role", "") != "admin" or getattr(request.state, "share_key", None):
        return JSONResponse(
            status_code=403,
            content={"ok": False, "error": "Admin or local access required for /mcp/dev"},
        )
    cfg = _load_dev_runner_config()
    if not cfg["dev_runner_enabled"]:
        return JSONResponse(
            status_code=403,
            content={
                "ok": False,
                "error": 'dev_runner_mcp proxy is disabled. Set "dev_runner_enabled": true in config.json to enable /mcp/dev.',
            },
        )
    target_url = cfg["dev_runner_url"]
    if not _is_loopback_http_url(target_url):
        return JSONResponse(
            status_code=400,
            content={
                "ok": False,
                "error": "dev_runner_url must be a loopback http(s) URL (127.0.0.1, localhost, or ::1).",
            },
        )

    if request.method == "HEAD":
        return Response(status_code=200)

    body = await request.body() if request.method in ("POST", "PUT", "PATCH", "DELETE") else None
    max_proxy_bytes = 16 * 1024 * 1024
    if body and len(body) > max_proxy_bytes:
        return JSONResponse(status_code=413, content={"ok": False, "error": "Request body exceeds 16 MB proxy limit"})
    fwd_headers: dict[str, str] = {}
    for hname in ("accept", "content-type", "mcp-session-id", "mcp-protocol-version"):
        hval = request.headers.get(hname)
        if hval:
            fwd_headers[hname.title()] = hval
    upstream_tok = _read_dev_runner_token(cfg)
    if upstream_tok:
        fwd_headers["Authorization"] = f"Bearer {upstream_tok}"

    class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    opener = urllib.request.build_opener(_NoRedirectHandler)
    t0 = time.perf_counter()
    upstream_req = urllib.request.Request(
        target_url,
        data=body if (body and len(body) > 0) else None,
        headers=fwd_headers,
        method=request.method,
    )

    def _do_proxy_call():
        with opener.open(upstream_req, timeout=30.0) as resp:
            raw_out = resp.read(max_proxy_bytes + 1)
            if len(raw_out) > max_proxy_bytes:
                raise ValueError("Upstream response exceeds 16 MB limit")
            status_c = int(getattr(resp, "status", 200) or 200)
            c_type = resp.headers.get("Content-Type") or "application/json"
            sess_id = resp.headers.get("Mcp-Session-Id") or ""
            return raw_out, status_c, c_type, sess_id

    try:
        resp_body, status_code, ct, sid = await asyncio.to_thread(_do_proxy_call)
    except ValueError as ve:
        return JSONResponse(status_code=502, content={"ok": False, "error": str(ve)})
    except urllib.error.HTTPError as he:
        resp_body = he.read(max_proxy_bytes) if hasattr(he, "read") else b""
        status_code = int(he.code or 502)
        ct = he.headers.get("Content-Type") if he.headers else "application/json"
        sid = he.headers.get("Mcp-Session-Id") if he.headers else ""
    except (urllib.error.URLError, OSError, TimeoutError):
        dt_ms = (time.perf_counter() - t0) * 1000.0
        print(f"[mcp/dev] method={request.method} status=502 dt={dt_ms:.1f}ms upstream_unavailable", flush=True)
        return JSONResponse(
            status_code=502,
            content={
                "ok": False,
                "error": f"dev_runner_mcp upstream unavailable at {target_url}. Start Dev Runner (:8770) first.",
            },
        )

    dt_ms = (time.perf_counter() - t0) * 1000.0
    print(f"[mcp/dev] method={request.method} status={status_code} dt={dt_ms:.1f}ms", flush=True)
    out_headers: dict[str, str] = {}
    if sid:
        out_headers["Mcp-Session-Id"] = sid
    return Response(content=resp_body, status_code=status_code, media_type=(ct or "application/json").split(";")[0].strip(), headers=out_headers)


# ── Admin Share Key Management (local / full admin token only) ─────────────

def _normalize_public_url(raw: str) -> str:
    s = str(raw or "").strip().rstrip("/")
    if not s:
        return ""
    if not s.startswith(("http://", "https://")):
        s = "https://" + s
    return s


_NGROK_API_CACHE: tuple[float, str] = (0.0, "")
_NGROK_API_LOCK = threading.Lock()
_VALID_FWD_HOST_RE = re.compile(r"^[A-Za-z0-9.-]+(?::\d{1,5})?$|^\[[0-9A-Fa-f:]+\](?::\d{1,5})?$")


def _probe_ngrok_live_url() -> str:
    global _NGROK_API_CACHE
    now = time.monotonic()
    with _NGROK_API_LOCK:
        if (now - _NGROK_API_CACHE[0]) < 10.0:
            return _NGROK_API_CACHE[1]
    found = ""
    try:
        import urllib.request
        with urllib.request.urlopen("http://127.0.0.1:4040/api/tunnels", timeout=0.25) as resp:
            if resp.status == 200:
                data = json.loads(resp.read().decode("utf-8", errors="ignore"))
                tunnels = data.get("tunnels") or []
                for t in tunnels:
                    pub = str(t.get("public_url") or "").strip()
                    if pub.startswith("https://"):
                        found = pub.rstrip("/")
                        break
                if not found:
                    for t in tunnels:
                        pub = str(t.get("public_url") or "").strip()
                        if pub:
                            found = pub.rstrip("/")
                            break
    except Exception:
        pass
    with _NGROK_API_LOCK:
        _NGROK_API_CACHE = (now, found)
    return found


def _resolve_public_base_url(request: Optional[Request] = None) -> tuple[str, bool, str]:
    """Detect the active public tunnel URL (forwarded host -> live ngrok API -> data/ngrok_url.txt / data/tunnel_url.txt -> config -> localhost).
    Returns (base_url, is_public_tunnel, source_label).
    """
    if request is not None:
        # 1. Request already came through a reverse proxy / tunnel
        xf_host = (request.headers.get("x-forwarded-host") or "").split(",")[0].strip()
        if (
            xf_host
            and _VALID_FWD_HOST_RE.fullmatch(xf_host)
            and not xf_host.lower().startswith(("127.0.0.1", "localhost", "[::1]"))
        ):
            raw_proto = (request.headers.get("x-forwarded-proto") or "https").split(",")[0].strip().lower()
            xf_proto = raw_proto if raw_proto in ("http", "https") else "https"
            return f"{xf_proto}://{xf_host}".rstrip("/"), True, "forwarded_header"

        req_host = (request.url.hostname or "").lower()
        if req_host and req_host not in ("127.0.0.1", "localhost", "::1", "testserver"):
            return str(request.base_url).rstrip("/"), True, "request_host"

    # 2. Live ngrok local inspector API (cached 10s so offline ngrok never stalls requests)
    live_ngrok = _probe_ngrok_live_url()
    if live_ngrok:
        return live_ngrok, True, "ngrok_live_api"

    # 3. Saved tunnel domain files (data/tunnel_url.txt, data/ngrok_url.txt)
    data_dir = DB_PATH.parent
    for fname in ("tunnel_url.txt", "ngrok_url.txt"):
        fpath = data_dir / fname
        try:
            if fpath.exists():
                for line in fpath.read_text(encoding="utf-8", errors="ignore").splitlines():
                    line = line.strip()
                    if line and not line.startswith("#"):
                        norm = _normalize_public_url(line)
                        if norm:
                            return norm, True, fname
        except Exception:
            pass

    # 4. config.json public_base_url / tunnel_url
    try:
        from .config import load_config
        cfg = load_config()
        for k in ("public_base_url", "tunnel_url"):
            val = _normalize_public_url(cfg.get(k) or "")
            if val:
                return val, True, f"config.{k}"
    except Exception:
        pass

    # 5. Fallback to local request base URL
    if request is not None:
        return str(request.base_url).rstrip("/"), False, "localhost"
    return "http://127.0.0.1:8767", False, "localhost"


@app.get("/api/share-keys")
def api_list_share_keys(request: Request, con=Depends(get_con)):
    from .share_keys import list_share_keys
    from .share_comments import count_open_comments_by_key
    base, is_tunnel, base_src = _resolve_public_base_url(request)
    keys = list_share_keys()
    open_counts = count_open_comments_by_key(con)
    for k in keys:
        tok = k.get("token", "")
        k["mcp_url"] = f"{base}/mcp/readonly?token={tok}"
        k["api_canvases_url"] = f"{base}/api/public/canvases?token={tok}"
        k["viewer_url"] = f"{base}/public?token={tok}"
        k["open_comments_count"] = int(open_counts.get(str(k.get("id") or ""), 0))
    return {
        "keys": keys,
        "public_base_url": base,
        "tunnel_detected": is_tunnel,
        "base_url_source": base_src,
    }


@app.get("/api/share-keys/picker-options")
def api_share_keys_picker_options(workspace: str = "default", q: str = "", limit: int = 200, con=Depends(get_con)):
    """Return selectable canvases, chats, memory notes, and skills for the Share Key picker UI."""
    from . import skills_library
    ws = (workspace or "default").strip() or "default"
    q_clean = (q or "").strip()
    lim = max(1, min(int(limit or 200), 500))
    like = f"%{_escape_like(q_clean)}%"

    cv_clauses = ["COALESCE(workspace, 'default') = ?"]
    cv_params: list = [ws]
    if q_clean:
        cv_clauses.append("(title LIKE ? ESCAPE '\\' OR id LIKE ? ESCAPE '\\')")
        cv_params.extend([like, like])
    canvases = [
        dict(r)
        for r in con.execute(
            f"SELECT id, title, type, updated FROM canvases WHERE {' AND '.join(cv_clauses)} ORDER BY updated DESC LIMIT ?",
            tuple(cv_params) + (lim,),
        ).fetchall()
    ]

    ch_clauses = ["COALESCE(workspace, 'default') = ?"]
    ch_params: list = [ws]
    if q_clean:
        ch_clauses.append("(title LIKE ? ESCAPE '\\' OR id LIKE ? ESCAPE '\\')")
        ch_params.extend([like, like])
    chats = [
        dict(r)
        for r in con.execute(
            f"SELECT id, title, source, updated, n_msgs FROM chats WHERE {' AND '.join(ch_clauses)} ORDER BY updated DESC LIMIT ?",
            tuple(ch_params) + (lim,),
        ).fetchall()
    ]

    mem_clauses = ["COALESCE(workspace, 'default') = ?", "COALESCE(status, 'active') = 'active'"]
    mem_params: list = [ws]
    if q_clean:
        mem_clauses.append("(title LIKE ? ESCAPE '\\' OR content LIKE ? ESCAPE '\\' OR category LIKE ? ESCAPE '\\')")
        mem_params.extend([like, like, like])
    memory = [
        dict(r)
        for r in con.execute(
            f"SELECT id, title, category, updated FROM memory_notes WHERE {' AND '.join(mem_clauses)} ORDER BY updated DESC LIMIT ?",
            tuple(mem_params) + (lim,),
        ).fetchall()
    ]

    raw_skills = skills_library.list_skills(query=q_clean, include_local_agents=False).get("skills", [])
    skills = [
        {"name": str(s.get("name") or ""), "description": str(s.get("description") or "")[:120]}
        for s in raw_skills[:lim]
        if s.get("name")
    ]
    return {
        "ok": True,
        "workspace": ws,
        "canvases": canvases,
        "chats": chats,
        "memory": memory,
        "skills": skills,
    }


@app.post("/api/share-keys")
def api_create_share_key(request: Request, body: dict = Body(default={})):
    from .share_keys import create_share_key
    b = body or {}
    rec = create_share_key(
        label=str(b.get("label") or "Shared Canvases (Read-Only)"),
        scopes=b.get("scopes") or ["canvases"],
        canvas_ids=b.get("canvas_ids") or [],
        chat_ids=b.get("chat_ids") or [],
        memory_ids=b.get("memory_ids") or [],
        skill_names=b.get("skill_names") or [],
        topic_ids=b.get("topic_ids") or [],
        workspace=str(b.get("workspace") or "default"),
        expires_days=b.get("expires_days"),
        student_mode=bool(b.get("student_mode", False)),
        student_name=str(b.get("student_name") or ""),
        comments_paused=bool(b.get("comments_paused", False)),
        max_comments_per_hour=b.get("max_comments_per_hour"),
        max_comments_per_day=b.get("max_comments_per_day"),
    )
    base, is_tunnel, base_src = _resolve_public_base_url(request)
    tok = rec["token"]
    rec["mcp_url"] = f"{base}/mcp/readonly?token={tok}"
    rec["api_canvases_url"] = f"{base}/api/public/canvases?token={tok}"
    rec["viewer_url"] = f"{base}/public?token={tok}"
    rec["open_comments_count"] = 0
    return {
        "ok": True,
        "key": rec,
        "public_base_url": base,
        "tunnel_detected": is_tunnel,
        "base_url_source": base_src,
    }


@app.patch("/api/share-keys/{key_id}")
def api_update_share_key(key_id: str, body: dict = Body(default={})):
    from .share_keys import update_share_key
    b = body or {}
    try:
        updated = update_share_key(
            key_id,
            label=b["label"] if "label" in b else None,
            student_mode=bool(b["student_mode"]) if "student_mode" in b else None,
            student_name=b["student_name"] if "student_name" in b else None,
            comments_paused=bool(b["comments_paused"]) if "comments_paused" in b else None,
            max_comments_per_hour=b["max_comments_per_hour"] if "max_comments_per_hour" in b else None,
            max_comments_per_day=b["max_comments_per_day"] if "max_comments_per_day" in b else None,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    if not updated:
        raise HTTPException(404, "Share key not found")
    return {"ok": True, "key": updated}


@app.post("/api/share-keys/{key_id}/revoke")
def api_revoke_share_key(key_id: str):
    from .share_keys import revoke_share_key
    if not revoke_share_key(key_id):
        raise HTTPException(404, "Share key not found")
    return {"ok": True, "id": key_id, "revoked": True}


@app.delete("/api/share-keys/{key_id}")
def api_delete_share_key(key_id: str):
    from .share_keys import delete_share_key
    if not delete_share_key(key_id):
        raise HTTPException(404, "Share key not found")
    return {"ok": True, "id": key_id, "deleted": True}


# ── Admin Student Questions & Comments Inbox ───────────────────────────────

@app.get("/api/share-comments")
def api_list_share_comments(
    share_key_id: str = "",
    canvas_id: str = "",
    status: str = "",
    kind: str = "",
    scope_filter: str = "",
    include_spam: bool = False,
    limit: int = 100,
    con=Depends(get_con),
):
    from .share_comments import list_share_comments
    from .share_keys import list_share_keys
    key_labels = {str(k.get("id") or ""): str(k.get("label") or "") for k in list_share_keys()}
    comments = list_share_comments(
        con,
        share_key_id=share_key_id,
        canvas_id=canvas_id if canvas_id else None,
        status=status,
        kind=kind,
        scope_filter=scope_filter,
        limit=limit,
        include_spam=include_spam or (status.strip().lower() == "spam"),
        include_internal=True,
    )
    for c in comments:
        c["share_key_label"] = key_labels.get(c["share_key_id"], c["share_key_id"])
    return {"ok": True, "count": len(comments), "comments": comments}


@app.post("/api/share-comments/{comment_id}/reply")
def api_reply_share_comment(comment_id: int, body: dict = Body(default={}), con=Depends(get_con)):
    from .share_comments import ShareCommentError, reply_share_comment
    b = body or {}
    try:
        updated = reply_share_comment(
            con,
            comment_id,
            str(b.get("reply") or ""),
            mark_status=str(b.get("status") or "answered"),
        )
    except ShareCommentError as exc:
        raise HTTPException(exc.status_code, exc.message)
    if not updated:
        raise HTTPException(404, "Comment not found")
    return {"ok": True, "comment": updated}


@app.patch("/api/share-comments/{comment_id}")
def api_update_share_comment(comment_id: int, body: dict = Body(default={}), con=Depends(get_con)):
    from .share_comments import ShareCommentError, update_share_comment_status
    b = body or {}
    try:
        updated = update_share_comment_status(con, comment_id, str(b.get("status") or ""))
    except ShareCommentError as exc:
        raise HTTPException(exc.status_code, exc.message)
    if not updated:
        raise HTTPException(404, "Comment not found")
    return {"ok": True, "comment": updated}


@app.delete("/api/share-comments/{comment_id}")
def api_delete_share_comment(comment_id: int, con=Depends(get_con)):
    from .share_comments import delete_share_comment
    if not delete_share_comment(con, comment_id):
        raise HTTPException(404, "Comment not found")
    return {"ok": True, "id": comment_id, "deleted": True}


# ── Public Read-Only REST API (strictly scoped by share key) ───────────────

def _require_share_key(request: Request, required_scope: Optional[str] = None) -> dict:
    key_rec = getattr(request.state, "share_key", None)
    if not key_rec:
        raise HTTPException(401, "Valid read-only share key required")
    if required_scope and required_scope not in (key_rec.get("scopes") or []):
        raise HTTPException(403, f"Read-only share key does not include '{required_scope}' scope")
    return key_rec


@app.get("/api/public/info")
def api_public_info(request: Request, con=Depends(get_con)):
    key_rec = _require_share_key(request)
    from .mcp_server import _readonly_list_canvases
    from .share_comments import make_form_token
    canvases_count = 0
    if "canvases" in (key_rec.get("scopes") or []):
        canvases_count = _readonly_list_canvases(con, key_rec, limit=200).get("count", 0)
    student_mode = bool(key_rec.get("student_mode"))
    comments_paused = bool(key_rec.get("comments_paused"))
    effective_name = str(
        key_rec.get("effective_author_name")
        or key_rec.get("student_name")
        or key_rec.get("label")
        or "Student"
    ).strip()
    out = {
        "readonly": True,
        "label": key_rec.get("label"),
        "scopes": key_rec.get("scopes", []),
        "allowed_mcp_tools": key_rec.get("allowed_mcp_tools", []),
        "workspace": key_rec.get("workspace", "default"),
        "canvases_count": canvases_count,
        "expires_at": key_rec.get("expires_at"),
        "student_mode": student_mode,
        "student_name": effective_name if student_mode else "",
        "comments_paused": comments_paused,
        "max_comments_per_hour": int(key_rec.get("max_comments_per_hour") or 12),
        "max_comments_per_day": int(key_rec.get("max_comments_per_day") or 60),
    }
    if student_mode and not comments_paused:
        out["form_token"] = make_form_token(str(key_rec.get("id") or ""), API_TOKEN)
    return out


@app.get("/api/public/comments")
def api_public_list_comments(
    request: Request,
    canvas_id: str = "",
    limit: int = 100,
    con=Depends(get_con),
):
    key_rec = _require_share_key(request)
    from .share_comments import list_share_comments, make_form_token
    if canvas_id and canvas_id != "__general__":
        if "canvases" not in (key_rec.get("scopes") or []):
            raise HTTPException(403, "Share key does not include 'canvases' scope")
        from .mcp_server import _readonly_get_canvas
        chk = _readonly_get_canvas(con, key_rec, canvas_id=canvas_id)
        if chk.get("error"):
            raise HTTPException(404, chk["error"])
    comments = list_share_comments(
        con,
        share_key_id=str(key_rec.get("id") or ""),
        canvas_id=canvas_id if canvas_id else None,
        limit=limit,
        include_spam=False,
        include_internal=False,
    )
    out = {
        "readonly": True,
        "student_mode": bool(key_rec.get("student_mode")),
        "comments_paused": bool(key_rec.get("comments_paused")),
        "count": len(comments),
        "comments": comments,
    }
    if key_rec.get("student_mode") and not key_rec.get("comments_paused"):
        out["form_token"] = make_form_token(str(key_rec.get("id") or ""), API_TOKEN)
    return out


@app.post("/api/public/comments")
async def api_public_create_comment(request: Request, con=Depends(get_con)):
    key_rec = _require_share_key(request)
    if not bool(key_rec.get("student_mode")):
        raise HTTPException(403, "Student mode is not enabled for this share link")
    sec_fetch = (request.headers.get("sec-fetch-site") or "").strip().lower()
    if sec_fetch == "cross-site":
        raise HTTPException(403, "Cross-site comment submission blocked")
    raw = await request.body()
    if len(raw) > 16 * 1024:
        raise HTTPException(413, "Comment payload too large")
    try:
        b = json.loads(raw.decode("utf-8")) if raw else {}
    except Exception:
        raise HTTPException(400, "Invalid JSON payload")
    if not isinstance(b, dict):
        raise HTTPException(400, "Request body must be a JSON object")

    canvas_id = str(b.get("canvas_id") or "").strip()
    canvas_title = ""
    if canvas_id == "__general__":
        canvas_id = ""
    if canvas_id:
        if "canvases" not in (key_rec.get("scopes") or []):
            raise HTTPException(403, "Share key does not include 'canvases' scope")
        from .mcp_server import _readonly_get_canvas
        cv = _readonly_get_canvas(con, key_rec, canvas_id=canvas_id)
        if cv.get("error"):
            raise HTTPException(404, "Canvas not found or not permitted by this share key")
        canvas_title = str(cv.get("title") or "")

    from .share_comments import ShareCommentError, make_form_token, submit_share_comment
    try:
        created = submit_share_comment(
            con,
            key_rec,
            body=str(b.get("body") or ""),
            kind=str(b.get("kind") or "question"),
            canvas_id=canvas_id,
            canvas_title=canvas_title,
            section_ref=str(b.get("section_ref") or ""),
            website=str(b.get("website") or ""),
            form_token=str(b.get("form_token") or ""),
            secret_key=API_TOKEN,
            client_ip=_client_rate_key(request),
        )
    except ShareCommentError as exc:
        headers = {"Retry-After": str(exc.retry_after)} if exc.retry_after else None
        return JSONResponse(
            status_code=exc.status_code,
            content={"ok": False, "error": exc.message, "code": exc.code},
            headers=headers,
        )
    return JSONResponse(
        status_code=201,
        content={
            "ok": True,
            "comment": created,
            "flagged_for_review": bool(created.get("flagged_for_review")),
            "form_token": make_form_token(str(key_rec.get("id") or ""), API_TOKEN),
        },
    )


@app.get("/api/public/canvases")
def api_public_canvases(request: Request, q: str = "", limit: int = 50, con=Depends(get_con)):
    key_rec = _require_share_key(request, "canvases")
    from .mcp_server import _readonly_list_canvases
    return _readonly_list_canvases(con, key_rec, query=q, limit=limit)


@app.get("/api/public/canvases/{canvas_id}")
def api_public_canvas_detail(canvas_id: str, request: Request, con=Depends(get_con)):
    key_rec = _require_share_key(request, "canvases")
    from .mcp_server import _readonly_get_canvas
    res = _readonly_get_canvas(con, key_rec, canvas_id=canvas_id)
    if res.get("error"):
        raise HTTPException(404, res["error"])
    return res


@app.get("/api/public/chats")
def api_public_chats(request: Request, q: str = "", limit: int = 30, con=Depends(get_con)):
    key_rec = _require_share_key(request, "chats")
    limit = max(1, min(int(limit or 30), 100))
    clauses = ["COALESCE(workspace, 'default') = ?"]
    params: list = [str(key_rec.get("workspace") or "default")]
    chat_ids = [str(c).strip() for c in (key_rec.get("chat_ids") or []) if str(c).strip()]
    if chat_ids:
        ph = ",".join("?" for _ in chat_ids)
        clauses.append(f"id IN ({ph})")
        params.extend(chat_ids)
    topic_ids = [int(t) for t in (key_rec.get("topic_ids") or []) if str(t).strip().isdigit()]
    if topic_ids:
        ph = ",".join("?" for _ in topic_ids)
        clauses.append(f"topic_id IN ({ph})")
        params.extend(topic_ids)
    if q.strip():
        clauses.append("title LIKE ? ESCAPE '\\'")
        params.append(f"%{_escape_like(q.strip())}%")
    rows = con.execute(
        f"SELECT id, title, source, updated, n_msgs, topic_id FROM chats WHERE {' AND '.join(clauses)} ORDER BY updated DESC LIMIT ?",
        tuple(params) + (limit,),
    ).fetchall()
    return {"readonly": True, "count": len(rows), "chats": [dict(r) for r in rows]}


@app.get("/api/public/chats/{chat_id}")
def api_public_chat_detail(chat_id: str, request: Request, con=Depends(get_con)):
    key_rec = _require_share_key(request, "chats")
    chat_ids = [str(c).strip() for c in (key_rec.get("chat_ids") or []) if str(c).strip()]
    if chat_ids and chat_id not in set(chat_ids):
        raise HTTPException(404, "Chat not found or not permitted by this share key")
    clauses = ["id = ?", "COALESCE(workspace, 'default') = ?"]
    params: list = [chat_id, str(key_rec.get("workspace") or "default")]
    topic_ids = [int(t) for t in (key_rec.get("topic_ids") or []) if str(t).strip().isdigit()]
    if topic_ids:
        ph = ",".join("?" for _ in topic_ids)
        clauses.append(f"topic_id IN ({ph})")
        params.extend(topic_ids)
    row = con.execute(
        f"SELECT id, title, source, updated, n_msgs, topic_id FROM chats WHERE {' AND '.join(clauses)}",
        tuple(params),
    ).fetchone()
    if not row:
        raise HTTPException(404, "Chat not found or not permitted by this share key")
    msgs = con.execute(
        "SELECT idx, role, text, ts FROM messages WHERE chat_id = ? ORDER BY idx",
        (chat_id,),
    ).fetchall()
    return {
        "readonly": True,
        "chat": dict(row),
        "messages": [
            {"idx": m["idx"], "role": m["role"], "ts": m["ts"], "text": decompress_text(m["text"] or "")}
            for m in msgs
        ],
    }


@app.get("/api/public/memory")
def api_public_memory(request: Request, limit: int = 50, con=Depends(get_con)):
    key_rec = _require_share_key(request, "memory")
    limit = max(1, min(int(limit or 50), 200))
    clauses = ["COALESCE(workspace, 'default') = ?", "COALESCE(status, 'active') = 'active'"]
    params: list = [str(key_rec.get("workspace") or "default")]
    memory_ids = [int(m) for m in (key_rec.get("memory_ids") or []) if str(m).strip().isdigit()]
    if memory_ids:
        ph = ",".join("?" for _ in memory_ids)
        clauses.append(f"id IN ({ph})")
        params.extend(memory_ids)
    rows = con.execute(
        f"SELECT id, title, content, tags, category, status, updated FROM memory_notes "
        f"WHERE {' AND '.join(clauses)} "
        f"ORDER BY updated DESC LIMIT ?",
        tuple(params) + (limit,),
    ).fetchall()
    return {"readonly": True, "count": len(rows), "notes": [dict(r) for r in rows]}


@app.get("/api/public/skills")
def api_public_skills(request: Request):
    key_rec = _require_share_key(request, "skills")
    from . import skills_library
    listing = skills_library.list_skills(include_local_agents=False)
    skills = listing.get("skills", [])
    allowed_skills = {str(s).strip().lower() for s in (key_rec.get("skill_names") or []) if str(s).strip()}
    if allowed_skills:
        skills = [s for s in skills if str(s.get("name") or "").strip().lower() in allowed_skills]
    return {"readonly": True, "skills": skills}


@app.get("/api/public/skills/{skill_name}")
def api_public_skill_detail(skill_name: str, request: Request):
    key_rec = _require_share_key(request, "skills")
    allowed_skills = {str(s).strip().lower() for s in (key_rec.get("skill_names") or []) if str(s).strip()}
    if allowed_skills and skill_name.strip().lower() not in allowed_skills:
        raise HTTPException(404, "Skill not found or not permitted by this share key")
    from . import skills_library
    res = skills_library.get_skill(skill_name, include_resources=False, include_local_agents=False)
    if not res.get("ok"):
        raise HTTPException(404, res.get("error", "Skill not found"))
    return {"readonly": True, "name": res.get("name"), "content": res.get("content")}


@app.get("/public")
def public_readonly_viewer():
    """Lightweight, self-contained Read-Only Canvas Viewer (with optional Student Mode Q&A)."""
    html = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"/><meta name="viewport" content="width=device-width,initial-scale=1"/>
<title>Chat Context - Shared View</title>
<style>
  :root{--bg:#0d1117;--panel:#161b22;--border:#30363d;--fg:#e6edf3;--muted:#8b949e;--accent:#58a6ff;--ok:#3fb950;--warn:#d29922;}
  *{box-sizing:border-box} body{margin:0;background:var(--bg);color:var(--fg);font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;height:100vh;display:flex;flex-direction:column}
  header{display:flex;align-items:center;gap:12px;padding:12px 18px;border-bottom:1px solid var(--border);background:var(--panel);flex-wrap:wrap}
  .badge{font-size:11px;padding:3px 8px;border-radius:999px;background:#1f6feb22;border:1px solid #388bfd55;color:#79c0ff;font-weight:600}
  .badge.student{background:#23863622;border-color:#3fb95066;color:#7ee787}
  .badge.paused{background:#9e6a0322;border-color:#d2992266;color:#e3b341}
  .wrap{display:flex;flex:1;min-height:0}
  aside{width:320px;border-right:1px solid var(--border);display:flex;flex-direction:column;background:var(--panel)}
  .search{padding:10px;border-bottom:1px solid var(--border)}
  .search input{width:100%;padding:8px 10px;border-radius:6px;border:1px solid var(--border);background:var(--bg);color:var(--fg);font-size:13px}
  .list{flex:1;overflow:auto;padding:8px}
  .item{padding:10px;border-radius:8px;cursor:pointer;border:1px solid transparent;margin-bottom:6px}
  .item:hover{background:#21262d}.item.active{background:#1f6feb22;border-color:#388bfd66}
  .item-title{font-size:13px;font-weight:600;margin-bottom:3px}.item-meta{font-size:11px;color:var(--muted)}
  main{flex:1;overflow:auto;padding:24px 32px;max-width:960px}
  pre.doc{white-space:pre-wrap;word-break:break-word;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:13px;line-height:1.6;background:var(--panel);border:1px solid var(--border);border-radius:10px;padding:18px}
  button{background:#21262d;color:var(--fg);border:1px solid var(--border);border-radius:6px;padding:6px 10px;font-size:12px;cursor:pointer}
  button:hover{background:#30363d}
  button.primary{background:#238636;border-color:#2ea043;color:#fff;font-weight:600}
  button.primary:hover{background:#2ea043}
  .qa-box{margin-top:20px;background:var(--panel);border:1px solid var(--border);border-radius:10px;padding:16px}
  .qa-box h3{margin:0 0 8px;font-size:15px}
  .qa-row{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:8px}
  .qa-input, .qa-textarea, .qa-select{background:var(--bg);color:var(--fg);border:1px solid var(--border);border-radius:6px;padding:8px 10px;font-size:13px;font-family:inherit}
  .qa-textarea{width:100%;min-height:84px;resize:vertical}
  .hp-field{position:absolute;left:-9999px;width:1px;height:1px;overflow:hidden;opacity:0}
  .qa-item{padding:12px;background:var(--bg);border:1px solid var(--border);border-radius:8px;margin-top:10px}
  .qa-meta{font-size:11px;color:var(--muted);display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:6px}
  .qa-tag{font-size:10px;padding:1px 6px;border-radius:999px;border:1px solid var(--border);text-transform:uppercase;font-weight:600}
  .qa-tag.question{color:#79c0ff;border-color:#388bfd55}.qa-tag.comment{color:#d2a8ff;border-color:#a371f755}
  .qa-tag.answered,.qa-tag.resolved{color:#7ee787;border-color:#3fb95055}.qa-tag.open{color:#e3b341;border-color:#d2992255}
  .qa-reply{margin-top:8px;padding:8px 10px;border-left:3px solid var(--ok);background:#0f1f14;border-radius:4px;font-size:12.5px;white-space:pre-wrap}
  .qa-msg{font-size:12px;margin-top:6px}.qa-msg.ok{color:#7ee787}.qa-msg.err{color:#f85149}
  .err{color:#f85149;padding:16px}
</style></head><body>
<header>
  <strong id="hdr-label">Shared Canvases</strong>
  <span id="hdr-badge" class="badge">READ-ONLY</span>
  <span id="hdr-meta" style="font-size:12px;color:var(--muted);margin-left:auto"></span>
</header>
<div class="wrap">
  <aside>
    <div id="general-nav" style="padding:8px 8px 0;display:none">
      <div class="item" id="btn-general-qa" style="margin-bottom:4px;border-color:#30363d">
        <div class="item-title">General Questions &amp; Comments</div>
        <div class="item-meta">Ask about anything in this share link</div>
      </div>
    </div>
    <div class="search"><input id="q" placeholder="Filter shared canvases..."/></div>
    <div id="list" class="list"></div>
  </aside>
  <main id="main"><p style="color:var(--muted)">Select a canvas on the left to read.</p></main>
</div>
<script>
const params = new URLSearchParams(location.search);
const tok = params.get('token') || '';
const listEl = document.getElementById('list');
const mainEl = document.getElementById('main');
const qEl = document.getElementById('q');
let items = [];
let shareInfo = {};
let formToken = '';
function esc(s){return String(s||'').replace(/[&<>"]/g, c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));}
async function api(path, opts){
  const sep = path.includes('?') ? '&' : '?';
  const r = await fetch(path + sep + 'token=' + encodeURIComponent(tok), opts);
  const txt = await r.text();
  let data = null;
  try { data = txt ? JSON.parse(txt) : null; } catch (_) {}
  if (!r.ok) throw new Error((data && (data.error || data.detail)) || txt || ('HTTP ' + r.status));
  return data;
}
function renderCommentItem(c){
  const st = esc(c.status || 'open');
  const kd = esc(c.kind || 'question');
  const sec = c.section_ref ? `<span>Section: ${esc(c.section_ref)}</span>` : '';
  const reply = c.owner_reply ? `<div class="qa-reply"><strong>Reply:</strong>\n${esc(c.owner_reply)}</div>` : '';
  return `<div class="qa-item">`
    + `<div class="qa-meta"><span class="qa-tag ${kd}">${kd}</span><span class="qa-tag ${st}">${st}</span>`
    + `<strong>${esc(c.author_name || 'Student')}</strong><span>${esc((c.created_at||'').slice(0,19).replace('T',' '))}</span>${sec}</div>`
    + `<div style="white-space:pre-wrap;word-break:break-word;font-size:13px;line-height:1.5">${esc(c.body||'')}</div>${reply}</div>`;
}
function buildQaSection(targetCanvasId, heading){
  const canPost = !!shareInfo.student_mode && !shareInfo.comments_paused;
  const pausedMsg = shareInfo.comments_paused ? `<p style="font-size:12px;color:#e3b341;margin:0 0 10px">Comments are currently paused for this share link.</p>` : '';
  const formHtml = canPost ? `
    <div style="position:relative">
      <div class="qa-row">
        <select id="qa-kind" class="qa-select"><option value="question">Question</option><option value="comment">Comment</option></select>
        ${targetCanvasId ? `<input id="qa-section" class="qa-input" maxlength="200" placeholder="Optional heading or line reference..." style="flex:1;min-width:180px"/>` : ''}
        <span style="font-size:11px;color:var(--muted);margin-left:auto">Posting as <strong>${esc(shareInfo.student_name || shareInfo.label || 'Student')}</strong></span>
      </div>
      <div class="hp-field" aria-hidden="true"><label>Website <input id="qa-website" name="website" tabindex="-1" autocomplete="off"/></label></div>
      <textarea id="qa-body" class="qa-textarea" maxlength="2000" placeholder="Write your question or comment (3 to 2000 characters)..."></textarea>
      <div class="qa-row" style="margin-top:8px;margin-bottom:0">
        <button id="qa-submit" class="primary" type="button">Submit</button>
        <span id="qa-count" style="font-size:11px;color:var(--muted)">0 / 2000</span>
        <span id="qa-status" class="qa-msg" style="margin-top:0"></span>
      </div>
    </div>` : pausedMsg;
  return `<section class="qa-box"><h3>${esc(heading)}</h3>${formHtml}<div id="qa-list" style="margin-top:12px"><p style="font-size:12px;color:var(--muted)">Loading...</p></div></section>`;
}
async function wireQaSection(targetCanvasId){
  const listTarget = document.getElementById('qa-list');
  const qs = targetCanvasId ? ('?canvas_id=' + encodeURIComponent(targetCanvasId)) : '?canvas_id=__general__';
  async function refresh(){
    if (!listTarget) return;
    try{
      const d = await api('/api/public/comments' + qs);
      if (d.form_token) formToken = d.form_token;
      const arr = d.comments || [];
      listTarget.innerHTML = arr.length ? arr.map(renderCommentItem).join('') : '<p style="font-size:12px;color:var(--muted);margin:0">No questions or comments yet.</p>';
    }catch(e){ listTarget.innerHTML = `<div class="qa-msg err">${esc(e.message)}</div>`; }
  }
  const bodyEl = document.getElementById('qa-body');
  const cntEl = document.getElementById('qa-count');
  const btnEl = document.getElementById('qa-submit');
  const stEl = document.getElementById('qa-status');
  if (bodyEl && cntEl){ bodyEl.oninput = () => { cntEl.textContent = `${bodyEl.value.length} / 2000`; }; }
  if (btnEl && bodyEl){
    btnEl.onclick = async () => {
      stEl.className = 'qa-msg';
      stEl.textContent = 'Sending...';
      btnEl.disabled = true;
      try{
        const secEl = document.getElementById('qa-section');
        const hpEl = document.getElementById('qa-website');
        const kdEl = document.getElementById('qa-kind');
        const res = await api('/api/public/comments', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({
            canvas_id: targetCanvasId || '',
            kind: kdEl ? kdEl.value : 'question',
            body: bodyEl.value,
            section_ref: secEl ? secEl.value : '',
            website: hpEl ? hpEl.value : '',
            form_token: formToken,
          }),
        });
        if (res.form_token) formToken = res.form_token;
        bodyEl.value = '';
        if (secEl) secEl.value = '';
        if (cntEl) cntEl.textContent = '0 / 2000';
        stEl.className = 'qa-msg ok';
        stEl.textContent = res.flagged_for_review ? 'Submitted for review (link check).' : 'Submitted.';
        await refresh();
      }catch(e){
        stEl.className = 'qa-msg err';
        stEl.textContent = e.message || 'Failed to submit.';
      }finally{ btnEl.disabled = false; }
    };
  }
  await refresh();
}
async function openGeneralQa(){
  document.querySelectorAll('.item').forEach(el=>el.classList.remove('active'));
  const gBtn = document.getElementById('btn-general-qa');
  if (gBtn) gBtn.classList.add('active');
  mainEl.innerHTML = `<h2 style="margin:0 0 6px;font-size:20px">General Questions &amp; Comments</h2>`
    + `<p style="font-size:12.5px;color:var(--muted);margin:0 0 8px">Messages here apply to the whole shared collection and are visible only to the owner and this link.</p>`
    + buildQaSection('', 'Ask a General Question or Leave a Comment');
  await wireQaSection('');
}
async function loadCanvas(id){
  document.querySelectorAll('.item').forEach(el=>el.classList.toggle('active', el.dataset.id===id));
  mainEl.innerHTML = '<p style="color:var(--muted)">Loading...</p>';
  try{
    const d = await api('/api/public/canvases/' + encodeURIComponent(id));
    const qaHtml = shareInfo.student_mode ? buildQaSection(id, 'Questions & Comments on This Canvas') : '';
    mainEl.innerHTML = `<div style="display:flex;align-items:center;gap:10px;margin-bottom:12px"><h2 style="margin:0;font-size:19px">${esc(d.title)}</h2><button id="btn-copy" style="margin-left:auto">Copy Markdown</button></div>`
      + `<div style="font-size:12px;color:var(--muted);margin-bottom:14px">${esc(d.type||'markdown')} · Updated ${esc((d.updated||'').slice(0,19).replace('T',' '))}</div>`
      + `<pre class="doc">${esc(d.content||'')}</pre>${qaHtml}`;
    document.getElementById('btn-copy').onclick = async () => {
      const btn = document.getElementById('btn-copy');
      const text = d.content || '';
      try {
        await navigator.clipboard.writeText(text);
        btn.textContent = 'Copied!';
      } catch (_) {
        const ta = document.createElement('textarea');
        ta.value = text;
        ta.style.position = 'fixed';
        ta.style.opacity = '0';
        document.body.appendChild(ta);
        ta.select();
        try { document.execCommand('copy'); btn.textContent = 'Copied!'; } catch (__) { btn.textContent = 'Copy failed'; }
        ta.remove();
      }
      setTimeout(() => { btn.textContent = 'Copy Markdown'; }, 1400);
    };
    if (shareInfo.student_mode) await wireQaSection(id);
  }catch(e){ mainEl.innerHTML = `<div class="err">${esc(e.message)}</div>`; }
}
function renderList(){
  const q = (qEl.value||'').toLowerCase();
  const filtered = items.filter(it => !q || (it.title||'').toLowerCase().includes(q) || (it.preview||'').toLowerCase().includes(q));
  listEl.innerHTML = filtered.length ? filtered.map(it =>
    `<div class="item" data-id="${esc(it.id)}"><div class="item-title">${esc(it.title)}</div><div class="item-meta">${esc(it.type||'markdown')} · ${it.chars||0} chars</div></div>`
  ).join('') : '<p style="color:var(--muted);padding:10px;font-size:12px">No matching canvases.</p>';
  listEl.querySelectorAll('.item').forEach(el => el.onclick = () => loadCanvas(el.dataset.id));
}
async function init(){
  if (!tok){ mainEl.innerHTML = '<div class="err">Missing ?token=ctx_ro_... in URL.</div>'; return; }
  try{
    shareInfo = await api('/api/public/info');
    if (shareInfo.form_token) formToken = shareInfo.form_token;
    document.getElementById('hdr-label').textContent = shareInfo.label || 'Shared Canvases';
    const badge = document.getElementById('hdr-badge');
    if (shareInfo.student_mode){
      badge.textContent = shareInfo.comments_paused
        ? `STUDENT (PAUSED) · ${shareInfo.student_name || shareInfo.label || 'Student'}`
        : `STUDENT MODE · ${shareInfo.student_name || shareInfo.label || 'Student'}`;
      badge.className = shareInfo.comments_paused ? 'badge paused' : 'badge student';
      const gNav = document.getElementById('general-nav');
      if (gNav) gNav.style.display = 'block';
      const gBtn = document.getElementById('btn-general-qa');
      if (gBtn) gBtn.onclick = openGeneralQa;
    }
    document.getElementById('hdr-meta').textContent = `Scopes: ${(shareInfo.scopes||[]).join(', ')} · ${shareInfo.canvases_count||0} canvases`;
    if ((shareInfo.scopes||[]).includes('canvases')){
      const data = await api('/api/public/canvases?limit=200');
      items = data.canvases || [];
      renderList();
    }
    if (items.length) await loadCanvas(items[0].id);
    else if (shareInfo.student_mode) await openGeneralQa();
  }catch(e){ mainEl.innerHTML = `<div class="err">Access denied: ${esc(e.message)}</div>`; }
}
qEl.addEventListener('input', renderList);
init();
</script></body></html>"""
    return Response(
        content=html,
        media_type="text/html",
        headers={
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY",
            "Content-Security-Policy": (
                "default-src 'none'; style-src 'unsafe-inline'; "
                "script-src 'unsafe-inline'; connect-src 'self'; "
                "frame-ancestors 'none'; base-uri 'none'"
            ),
        },
    )


@app.get("/api/tree")
def tree(include_canvas_containers: bool = False, compact: bool = False, con=Depends(get_con)):
    topics = [dict(r) for r in con.execute("SELECT id, name, user_named FROM topics ORDER BY name")]
    where_sql = "" if include_canvas_containers else "WHERE LOWER(COALESCE(c.source, '')) != 'local-canvas'"
    chats = [
        dict(r)
        for r in con.execute(
            f"""SELECT c.id, c.title, c.source, c.updated, c.n_msgs, c.topic_id, c.url,
                      COALESCE(cv_counts.n_canvases, 0) as n_canvases
               FROM chats c
               LEFT JOIN (
                   SELECT chat_id, COUNT(*) AS n_canvases
                   FROM canvases
                   GROUP BY chat_id
               ) cv_counts ON cv_counts.chat_id = c.id
               {where_sql}
               ORDER BY COALESCE(c.updated, datetime(c.src_mtime, 'unixepoch'), c.started) DESC"""
        )
    ]
    by = {}
    for c in chats:
        by.setdefault(c["topic_id"], []).append(c)
    for t in topics:
        member_chats = by.get(t["id"], [])
        t["chats"] = member_chats
        t["count"] = len(member_chats)
        t["updated"] = member_chats[0]["updated"] if member_chats else ""
    unsorted_chats = by.get(None, [])
    unsorted_updated = unsorted_chats[0]["updated"] if unsorted_chats else ""
    out_tree = {
        "topics": [t for t in topics if t["chats"]],
        "unsorted": unsorted_chats,
        "unsorted_updated": unsorted_updated,
        "recent": chats[:30],
    }
    if not compact:
        out_tree["all"] = chats
    return out_tree


_RECORDED_URL_PATTERNS = (
    re.compile(r"/(?:app|share|task|tasks|prompt|gem/[^/]+)/([a-zA-Z0-9_-]+)"),
    re.compile(r"claude\.ai/chat/([a-zA-Z0-9_-]+)"),
    re.compile(r"(?:chatgpt\.com|chat\.openai\.com)/(?:c|share)/([a-zA-Z0-9_-]+)"),
    re.compile(r"(?:notebooklm|notebook)\.google\.com/notebook/([a-zA-Z0-9_-]+)"),
)


@app.get("/api/chats/recorded-ids")
def recorded_chat_ids(con=Depends(get_con)):
    """Fast index-only lookup of all synced chat IDs and normalized titles for backfill."""
    rows = con.execute(
        "SELECT id, url, title FROM chats WHERE COALESCE(n_msgs, 0) > 0"
    ).fetchall()
    ids = set()
    titles = set()
    for r in rows:
        cid = (r["id"] or "").strip()
        if cid:
            ids.add(cid)
            for prefix in ("gemini-", "claude-", "chatgpt-", "notebooklm-"):
                if cid.startswith(prefix):
                    ids.add(cid[len(prefix):])
        u = (r["url"] or "").strip()
        if u:
            for pat in _RECORDED_URL_PATTERNS:
                m = pat.search(u)
                if m:
                    raw_id = m.group(1)
                    ids.add(raw_id)
                    if "claude.ai" in u:
                        ids.add("claude-" + raw_id)
                    elif "chatgpt.com" in u or "chat.openai.com" in u:
                        ids.add("chatgpt-" + raw_id)
                    elif "notebook" in u:
                        ids.add("notebooklm-" + raw_id)
                    else:
                        ids.add("gemini-" + raw_id)
        t = (r["title"] or "").strip().lower()
        if t and t not in ("new chat", "untitled", "untitled chat"):
            titles.add(" ".join(t.split()))
    id_list = sorted(ids)
    return {"ok": True, "ids": id_list, "titles": sorted(titles), "count": len(id_list)}


def _chunked(seq, size: int = 900):
    for start in range(0, len(seq), size):
        yield seq[start : start + size]


def _escape_like(val: str) -> str:
    return val.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _resolve_chat_row(con, cid: str, *, allow_tail_like: bool = False):
    candidates = [cid]
    if not any(cid.startswith(p) for p in ("gemini-", "claude-", "chatgpt-", "notebooklm-")):
        candidates.extend([f"gemini-{cid}", f"claude-{cid}", f"chatgpt-{cid}"])
    for cand in candidates:
        try:
            row = con.execute(
                "SELECT id, served_files_json FROM chats WHERE id=?", (cand,)
            ).fetchone()
        except sqlite3.OperationalError:
            row = con.execute("SELECT id FROM chats WHERE id=?", (cand,)).fetchone()
        if row:
            return row
    if allow_tail_like:
        raw_tail = cid.split("-", 1)[-1] if "-" in cid else cid
        if len(raw_tail) >= 6:
            esc_tail = _escape_like(raw_tail)
            try:
                return con.execute(
                    "SELECT id, served_files_json FROM chats WHERE url LIKE ? ESCAPE '\\' ORDER BY updated DESC LIMIT 1",
                    (f"%{esc_tail}%",),
                ).fetchone()
            except sqlite3.Error as exc:
                logger.debug("_resolve_chat_row tail lookup failed for %s: %s", cid, exc)
    return None


def _normalize_served_files(items: list, *, seen: set[str] | None = None) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    seen_set = seen if seen is not None else set()
    for sf in items:
        fn = str(sf.get("filename") if isinstance(sf, dict) else sf).strip()
        ft = str(sf.get("type") if isinstance(sf, dict) else "").strip()
        if fn and fn.lower() not in seen_set:
            seen_set.add(fn.lower())
            out.append({"filename": fn, "type": ft})
    return out


_ARTIFACT_SUMMARY_CAP = 5


def _attach_chat_artifacts_summary(con, items: list[dict], max_items: int = _ARTIFACT_SUMMARY_CAP) -> None:
    """Attach capped lightweight served_files and canvas_titles summaries to chat result items."""
    if not items:
        return
    cap = max(1, int(max_items or _ARTIFACT_SUMMARY_CAP))
    cids = []
    seen = set()
    for it in items:
        cid = str(it.get("chat_id") or it.get("id") or "").strip()
        if cid and cid not in seen:
            seen.add(cid)
            cids.append(cid)
    if not cids:
        return
    sf_map: dict[str, list[dict]] = {}
    for batch in _chunked(cids, 900):
        ph = ",".join("?" for _ in batch)
        try:
            for r in con.execute(f"SELECT id, served_files_json FROM chats WHERE id IN ({ph})", tuple(batch)):
                rid, raw = r[0], r[1]
                if raw:
                    try:
                        parsed = json.loads(raw)
                        if isinstance(parsed, list) and parsed:
                            sf_map[rid] = parsed
                    except (json.JSONDecodeError, TypeError) as exc:
                        logger.warning("Corrupt served_files_json for chat %s: %s", rid, exc)
        except sqlite3.Error as exc:
            logger.debug("served_files_json batch lookup skipped: %s", exc)
    cv_map: dict[str, list[str]] = {}
    for batch in _chunked(cids, 900):
        ph = ",".join("?" for _ in batch)
        try:
            for r in con.execute(
                f"SELECT chat_id, title FROM canvases WHERE chat_id IN ({ph}) ORDER BY updated DESC",
                tuple(batch),
            ):
                rcid, rtitle = r[0], (r[1] or "Untitled")
                lst = cv_map.setdefault(rcid, [])
                if rtitle not in lst:
                    lst.append(rtitle)
        except sqlite3.Error as exc:
            logger.debug("canvases batch lookup skipped: %s", exc)
    for it in items:
        cid = str(it.get("chat_id") or it.get("id") or "").strip()
        if cid in sf_map and "served_files" not in it:
            sf_list = sf_map[cid]
            it["served_files"] = sf_list[:cap]
            if len(sf_list) > cap:
                it["served_files_total"] = len(sf_list)
        if cid in cv_map and "canvas_titles" not in it:
            cv_list = cv_map[cid]
            it["canvas_titles"] = cv_list[:cap]
            if len(cv_list) > cap:
                it["canvas_titles_total"] = len(cv_list)


@app.get("/api/chat/{cid}/artifacts")
def chat_artifacts(cid: str, con=Depends(get_con)):
    """Return remembered served_files and canvases for a chat."""
    row = _resolve_chat_row(con, cid, allow_tail_like=True)
    if not row:
        return {"ok": True, "chat_id": cid, "served_files": [], "canvases": []}
    real_id = row["id"]
    served_files = []
    try:
        raw_sf = row["served_files_json"] if "served_files_json" in row.keys() else None
        if raw_sf:
            served_files = json.loads(raw_sf) or []
    except (json.JSONDecodeError, TypeError) as exc:
        logger.warning("Corrupt served_files_json for chat %s: %s", real_id, exc)
        served_files = []
    canvases = [
        dict(r)
        for r in con.execute(
            "SELECT id, title, type, updated, LENGTH(COALESCE(content,'')) AS char_len FROM canvases WHERE chat_id=? ORDER BY updated DESC",
            (real_id,),
        )
    ]
    return {"ok": True, "chat_id": real_id, "served_files": served_files, "canvases": canvases}


@app.post("/api/chat/{cid}/served-files")
def save_chat_served_files(cid: str, body: dict = Body(...), con=Depends(get_con)):
    """Merge and persist served_files metadata directly on a chat row."""
    files = (body or {}).get("served_files") or []
    if not isinstance(files, list):
        raise HTTPException(400, detail="served_files must be a list")
    row = _resolve_chat_row(con, cid, allow_tail_like=False)
    if not row:
        return {"ok": False, "saved": 0}
    real_id = row["id"]
    seen: set[str] = set()
    merged: list[dict[str, str]] = []
    raw_sf = row["served_files_json"] if "served_files_json" in row.keys() else None
    if raw_sf:
        try:
            prev = json.loads(raw_sf)
            if not isinstance(prev, list):
                raise TypeError("served_files_json is not a JSON list")
            merged.extend(_normalize_served_files(prev, seen=seen))
        except (json.JSONDecodeError, TypeError) as exc:
            logger.warning("Corrupt served_files_json on chat %s; refusing to overwrite: %s", real_id, exc)
            raise HTTPException(status_code=409, detail="Existing served_files_json is corrupt; refusing to overwrite")
    merged.extend(_normalize_served_files(files, seen=seen))
    payload_json = json.dumps(merged)
    for _attempt, _delay in enumerate((0.2, 0.5, 1.0, 2.0, 3.0, 0.0)):
        try:
            con.execute("UPDATE chats SET served_files_json=? WHERE id=?", (payload_json, real_id))
            con.commit()
            break
        except sqlite3.OperationalError as _lock_err:
            if ("locked" in str(_lock_err).lower() or "busy" in str(_lock_err).lower()) and _delay > 0:
                time.sleep(_delay)
                continue
            raise
    return {"ok": True, "chat_id": real_id, "served_files": merged, "saved": len(merged)}


@app.get("/api/chat/is-censored")
def check_is_censored(chat_id: Optional[str] = None, url: Optional[str] = None, con=Depends(get_con)):
    """Check if a chat or URL is currently censored."""
    return {"censored": is_chat_censored(con, chat_id=chat_id or "", url=url or "")}


@app.get("/api/chat/{cid}")
def chat(cid: str, con=Depends(get_con)):
    try:
        c = con.execute("SELECT id, title, source, started, updated, topic_id, url, served_files_json FROM chats WHERE id=?", (cid,)).fetchone()
    except sqlite3.OperationalError:
        c = con.execute("SELECT id, title, source, started, updated, topic_id, url FROM chats WHERE id=?", (cid,)).fetchone()
    if not c:
        sp = get_scribe_db_path()
        if sp.exists() and sp != DB_PATH:
            s_con = connect_scribe(init=False)
            try:
                try:
                    sc = s_con.execute("SELECT id, title, source, started, updated, topic_id, url, served_files_json FROM chats WHERE id=?", (cid,)).fetchone()
                except sqlite3.OperationalError:
                    sc = s_con.execute("SELECT id, title, source, started, updated, topic_id, url FROM chats WHERE id=?", (cid,)).fetchone()
                if sc:
                    return chat(cid, con=s_con)
            finally:
                s_con.close()
        raise HTTPException(404)
    served_files = []
    try:
        raw_sf = c["served_files_json"] if "served_files_json" in c.keys() else None
        if raw_sf:
            served_files = json.loads(raw_sf) or []
    except (json.JSONDecodeError, TypeError) as exc:
        logger.warning("Corrupt served_files_json for chat %s: %s", cid, exc)
        served_files = []
    msgs = [
        {**dict(r), "text": decompress_text(r["text"])}
        for r in con.execute("SELECT idx, role, ts, text FROM messages WHERE chat_id=? ORDER BY idx", (cid,))
    ]
    from .db import resolve_canvas_content
    canvases = [
        {**dict(r), "content": resolve_canvas_content(r["file_path"], r["content"])}
        for r in con.execute(
            "SELECT id, title, type, file_path, updated, content FROM canvases WHERE chat_id=? ORDER BY updated DESC",
            (cid,),
        )
    ]
    _existing_tbls = {
        r[0]
        for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    notebook_sources = (
        [
            dict(r)
            for r in con.execute(
                """SELECT s.*, cv.title AS matched_canvas_title, c2.title AS matched_chat_title
                   FROM notebook_sources s
                   LEFT JOIN canvases cv ON cv.id = s.matched_canvas_id
                   LEFT JOIN chats c2 ON c2.id = s.matched_chat_id
                   WHERE s.notebook_id=? ORDER BY s.is_checked DESC, s.match_score DESC, s.title ASC""",
                (cid,),
            )
        ]
        if "notebook_sources" in _existing_tbls
        else []
    )
    notebook_studio_items = []
    if "notebook_studio_items" in _existing_tbls:
        for r in con.execute(
            "SELECT * FROM notebook_studio_items WHERE notebook_id=? ORDER BY updated DESC, title ASC",
            (cid,),
        ):
            d = dict(r)
            try:
                d["correlated_sources"] = json.loads(d.pop("correlated_sources_json", "[]") or "[]")
            except (json.JSONDecodeError, TypeError):
                d["correlated_sources"] = []
            notebook_studio_items.append(d)

    # Reverse correlation: which NotebookLM notebooks/sources/studio items reference this chat or its canvases
    canvas_ids = [cv["id"] for cv in canvases]
    used_in_notebooks = []
    if c["source"] != "notebooklm" and "notebook_sources" in _existing_tbls:
        nb_clauses = ["s.matched_chat_id = ?"]
        nb_params = [cid]
        for batch in _chunked(canvas_ids, 900):
            ph = ",".join("?" for _ in batch)
            nb_clauses.append(f"s.matched_canvas_id IN ({ph})")
            nb_params.extend(batch)
        nb_rows = con.execute(
            f"""SELECT s.id AS source_id, s.notebook_id, s.title AS source_title, s.match_score,
                       s.matched_canvas_id, nb.title AS notebook_title
                FROM notebook_sources s
                JOIN chats nb ON nb.id = s.notebook_id
                WHERE {' OR '.join(nb_clauses)}
                ORDER BY s.match_score DESC""",
            tuple(nb_params),
        ).fetchall()
        nb_ids = list(dict.fromkeys(nr["notebook_id"] for nr in nb_rows if nr["notebook_id"]))
        studio_by_nb: dict[str, list[tuple[dict, set[str]]]] = {}
        if "notebook_studio_items" in _existing_tbls:
            for batch in _chunked(nb_ids, 900):
                ph = ",".join("?" for _ in batch)
                for st in con.execute(
                    f"SELECT id, notebook_id, title, media_type, duration, correlated_sources_json FROM notebook_studio_items WHERE notebook_id IN ({ph})",
                    tuple(batch),
                ):
                    corr_ids: set[str] = set()
                    raw_corr = st["correlated_sources_json"]
                    if raw_corr:
                        try:
                            parsed_corr = json.loads(raw_corr)
                            if isinstance(parsed_corr, list):
                                for item in parsed_corr:
                                    if isinstance(item, dict):
                                        sid = item.get("id") or item.get("source_id")
                                        if sid is not None:
                                            corr_ids.add(str(sid))
                                    elif item is not None:
                                        corr_ids.add(str(item))
                        except (json.JSONDecodeError, TypeError) as exc:
                            logger.warning("Corrupt correlated_sources_json in studio item %s: %s", st["id"], exc)
                    st_info = {"id": st["id"], "title": st["title"], "media_type": st["media_type"], "duration": st["duration"]}
                    studio_by_nb.setdefault(st["notebook_id"], []).append((st_info, corr_ids))
        for nr in nb_rows:
            nd = dict(nr)
            src_id_str = str(nr["source_id"])
            nd["studio_items"] = [
                st_info
                for st_info, corr_ids in studio_by_nb.get(nr["notebook_id"], ())
                if src_id_str in corr_ids
            ]
            used_in_notebooks.append(nd)

    media_items = []
    try:
        from .media_store import list_media_assets
        media_items = list_media_assets(con, chat_id=cid, limit=200)
    except Exception:
        media_items = []

    c_dict = {k: v for k, v in dict(c).items() if k != "served_files_json"}
    return {
        **c_dict,
        "messages": msgs,
        "canvases": canvases,
        "media": media_items,
        "served_files": served_files,
        "notebook_sources": notebook_sources,
        "notebook_studio_items": notebook_studio_items,
        "used_in_notebooks": used_in_notebooks,
    }


@app.get("/api/chat/{chat_id}/details")
def api_chat_details(
    chat_id: str,
    include_related_sessions: bool = True,
    related_limit: str | int | None = 4,
    token_budget: str | int | None = 3500,
    workspace: str | None = None,
):
    """Return structured Expanded Chat Details for the main Dashboard."""
    clean_chat_id = (chat_id or "").strip()
    if not clean_chat_id:
        raise HTTPException(status_code=400, detail="chat_id is required")
    clean_related_limit = _parse_int(related_limit, 4, min_val=0, max_val=20, name="related_limit")
    clean_budget = _parse_int(token_budget, 3500, min_val=256, max_val=32000, name="token_budget")
    clean_workspace = (workspace or "").strip() or None
    if clean_workspace and clean_workspace.lower() == "all":
        clean_workspace = None

    from .chat_continuation import ChatContinuationEngine
    con = connect()
    try:
        if not _resolve_chat_row(con, clean_chat_id, allow_tail_like=False):
            sp = get_scribe_db_path()
            if sp.exists() and sp != DB_PATH:
                s_con = connect_scribe(init=False)
                s_adopted = False
                try:
                    if _resolve_chat_row(s_con, clean_chat_id, allow_tail_like=False):
                        con.close()
                        con = s_con
                        s_adopted = True
                    else:
                        raise HTTPException(status_code=404, detail=f"Chat not found: {clean_chat_id}")
                finally:
                    if not s_adopted:
                        s_con.close()
            else:
                raise HTTPException(status_code=404, detail=f"Chat not found: {clean_chat_id}")
        res = ChatContinuationEngine(con).continue_chat(
            chat_name=clean_chat_id,
            include_related_sessions=bool(include_related_sessions),
            related_limit=clean_related_limit,
            token_budget=clean_budget,
            workspace=clean_workspace,
        )
        if not isinstance(res, dict) or not res.get("found"):
            raise HTTPException(
                status_code=404,
                detail=(res.get("error") if isinstance(res, dict) else None) or f"Chat '{clean_chat_id}' not found",
            )
        chat_meta = res.get("chat") or {}
        reflection = res.get("cross_session_reflection")
        if not isinstance(reflection, dict):
            reflection = {"related_sessions": [], "memory_notes": []}
        return {
            "ok": True,
            "chat_id": str(chat_meta.get("chat_id") or clean_chat_id),
            "chat": chat_meta,
            "original_goal": res.get("original_goal") or "",
            "locked_decisions": list(res.get("locked_decisions") or []),
            "open_loops": list(res.get("open_loops") or []),
            "linked_canvases": list(res.get("linked_canvases") or []),
            "cross_session_reflection": reflection,
            "estimated_tokens": int(res.get("estimated_tokens") or 0),
            "continuation_brief": str(res.get("continuation_brief") or ""),
        }
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("api_chat_details failed for %s: %s", clean_chat_id, exc)
        raise HTTPException(status_code=500, detail="Failed to load chat details")
    finally:
        con.close()


@app.post("/api/notebook/{cid}/correlate")
def api_correlate_notebook(cid: str, con=Depends(get_con)):
    from .ingest import correlate_notebook_data
    res = correlate_notebook_data(con, cid)
    con.commit()
    _bump_rev()
    return {"ok": True, **res}


@app.get("/api/notebook/{cid}/suggestions")
def api_notebook_suggestions(
    cid: str,
    limit: int = 15,
    include_canvases: bool = True,
    include_chats: bool = True,
    con=Depends(get_con),
):
    from .notebook_suggester import suggest_notebook_sources
    res = suggest_notebook_sources(
        con,
        notebook_id=cid,
        limit=max(1, min(int(limit), 50)),
        include_canvases=include_canvases,
        include_chats=include_chats,
        rev=STATUS.get("rev", 1),
    )
    if not res.get("ok"):
        raise HTTPException(404, detail=res.get("error", "Notebook not found"))
    return res


@app.get("/api/export/chat/{cid}")
def export_single_chat(cid: str, format: str = "markdown", con=Depends(get_con)):
    """Export a single conversation in Markdown, HTML, JSON, TXT, or ZIP format."""
    c = fetch_full_chat(con, cid)
    if not c:
        raise HTTPException(404, detail="Chat not found")

    fmt = format.lower()
    base_name = sanitize_filename(c.get("title") or c["id"], max_len=60)

    if fmt in ("md", "markdown"):
        content = chat_to_markdown(c)
        return Response(
            content=content,
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": _content_disposition(f"{base_name}.md")}
        )
    elif fmt == "html":
        content = chat_to_html(c)
        return Response(
            content=content,
            media_type="text/html; charset=utf-8",
            headers={"Content-Disposition": _content_disposition(f"{base_name}.html")}
        )
    elif fmt == "json":
        content = json.dumps(c, ensure_ascii=False, indent=2)
        return Response(
            content=content,
            media_type="application/json; charset=utf-8",
            headers={"Content-Disposition": _content_disposition(f"{base_name}.json")}
        )
    elif fmt in ("txt", "text"):
        content = chat_to_txt(c)
        return Response(
            content=content,
            media_type="text/plain; charset=utf-8",
            headers={"Content-Disposition": _content_disposition(f"{base_name}.txt")}
        )
    elif fmt == "zip":
        zip_bytes = export_chats_to_zip([c], format_type="markdown", group_by_topic=False)
        return Response(
            content=zip_bytes,
            media_type="application/zip",
            headers={"Content-Disposition": _content_disposition(f"{base_name}.zip")}
        )
    else:
        raise HTTPException(400, detail=f"Unsupported format: {format}")


@app.get("/api/export/all")
def export_all(
    format: str = "zip",
    group_by: str = "topic",
    ids: Optional[str] = None,
    con=Depends(get_con)
):
    """Export all conversations (or comma-separated list of IDs) as ZIP or JSON bundle."""
    chat_ids = [i.strip() for i in ids.split(",") if i.strip()] if ids else None
    chats = fetch_all_chats(con, chat_ids=chat_ids)
    if not chats:
        raise HTTPException(404, detail="No chats found to export")

    fmt = format.lower()
    now_str = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    group_topic = (group_by.lower() != "flat")

    if fmt == "zip":
        zip_bytes = export_chats_to_zip(chats, format_type="markdown", group_by_topic=group_topic)
        prefix = "chat_context_selected" if chat_ids else "chat_context_all_chats"
        return Response(
            content=zip_bytes,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{prefix}_{now_str}.zip"'}
        )
    elif fmt == "json":
        content = json.dumps(chats, ensure_ascii=False, indent=2)
        prefix = "chat_context_selected" if chat_ids else "chat_context_all_chats"
        return Response(
            content=content,
            media_type="application/json; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{prefix}_{now_str}.json"'}
        )
    else:
        raise HTTPException(400, detail=f"Bulk export only supports 'zip' or 'json' (got {format})")


@app.post("/api/export/selected")
def export_selected(body: dict = Body(...), con=Depends(get_con)):
    """Export an array of selected chat IDs as a ZIP or JSON bundle."""
    raw_ids = body.get("ids")
    if not isinstance(raw_ids, list):
        raise HTTPException(400, detail="ids must be a non-empty list of chat IDs")
    ids = [str(i).strip() for i in raw_ids if i is not None and str(i).strip()]
    if not ids:
        raise HTTPException(400, detail="No chat IDs provided")
    chats = fetch_all_chats(con, chat_ids=ids)
    if not chats:
        raise HTTPException(404, detail="No matching chats found")

    fmt = str(body.get("format") or "zip").lower()
    group_topic = str(body.get("group_by") or "topic").lower() != "flat"
    now_str = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")

    if fmt == "zip":
        zip_bytes = export_chats_to_zip(chats, format_type="markdown", group_by_topic=group_topic)
        return Response(
            content=zip_bytes,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="chat_context_selected_{now_str}.zip"'}
        )
    elif fmt == "json":
        content = json.dumps(chats, ensure_ascii=False, indent=2)
        return Response(
            content=content,
            media_type="application/json; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="chat_context_selected_{now_str}.json"'}
        )
    else:
        raise HTTPException(400, detail=f"Unsupported format: {fmt}")


@app.post("/api/export/sync-git")
def api_sync_chats_git():
    """Trigger on-demand export and push of all chats to Git."""
    from .export import sync_chats_to_git
    res = sync_chats_to_git()
    if not res.get("ok"):
        raise HTTPException(status_code=500, detail=res.get("message"))
    return res


@app.post("/api/export/sync-gdrive")
def api_sync_chats_gdrive():
    """Trigger on-demand export and sync of all chats to Google Drive via rclone."""
    from .export import sync_chats_to_gdrive
    res = sync_chats_to_gdrive()
    if not res.get("ok"):
        raise HTTPException(status_code=500, detail=res.get("message"))
    return res


def _delete_chat_cascade(con, chat_id: str) -> None:
    """Delete a chat's physical canvas files, dependent canvas/media/FTS records, secondary chat_id rows, and chats row."""
    safe_roots = (CANVASES_DIR.resolve(), ROOT.resolve())
    existing_tables = {
        r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }

    # 1. Delete canvas files (only within allowed roots)
    canvas_rows = con.execute("SELECT id, file_path FROM canvases WHERE chat_id=?", (chat_id,)).fetchall()
    canvas_ids = [r[0] for r in canvas_rows]
    for cr in canvas_rows:
        fp = cr[1]
        if fp:
            try:
                p = Path(fp).resolve()
                if not any(p.is_relative_to(base) for base in safe_roots):
                    continue
                if p.is_file():
                    p.unlink()
                meta_p = p.with_name(p.stem + ".meta.json")
                if meta_p.is_file():
                    meta_p.unlink()
            except OSError as exc:
                logger.warning("Failed to unlink canvas file %s during chat removal: %s", fp, exc)

    # 2. Canvas dependent records (chunked for SQLite parameter limit)
    if canvas_ids:
        for batch in _chunked(canvas_ids, 900):
            ph = ",".join("?" for _ in batch)
            if "canvas_versions" in existing_tables:
                con.execute(f"DELETE FROM canvas_versions WHERE canvas_id IN ({ph})", tuple(batch))
            if "canvas_patch_events" in existing_tables:
                con.execute(f"DELETE FROM canvas_patch_events WHERE canvas_id IN ({ph})", tuple(batch))

    # 3. Media assets (also removes stored files)
    if "media_assets" in existing_tables:
        try:
            from .media_store import delete_media_asset
            media_ids = [r[0] for r in con.execute("SELECT id FROM media_assets WHERE chat_id=?", (chat_id,)).fetchall()]
            for mid in media_ids:
                delete_media_asset(con, mid)
        except Exception as exc:
            logger.warning("Failed to delete media_assets during chat removal for %s: %s", chat_id, exc)

    # 4. FTS index entries for chunks
    if "chunks_fts" in existing_tables:
        try:
            chunk_rows = con.execute("SELECT id FROM chunks WHERE chat_id=?", (chat_id,)).fetchall()
            if chunk_rows:
                cids_del = [int(r[0]) for r in chunk_rows]
                for batch in _chunked(cids_del, 900):
                    texts_del = reconstruct_chunks(con, batch)
                    con.executemany(
                        "INSERT INTO chunks_fts(chunks_fts, rowid, text, chat_id) VALUES('delete', ?, ?, ?)",
                        [(cid_d, texts_del.get(cid_d, ""), chat_id) for cid_d in batch],
                    )
        except Exception as exc:
            logger.warning("Failed to prune chunks_fts during chat removal for %s: %s", chat_id, exc)

    # 5. Any table with a chat_id column — skip FTS5 virtual/shadow tables & quote identifiers
    _skip_tables = {"chats", "chunks_fts", "censored_chats", "sqlite_sequence", "sqlite_stat1", "sqlite_stat2", "sqlite_stat3", "sqlite_stat4"}
    for table in sorted(existing_tables):
        if table in _skip_tables or "_fts" in table.lower() or table.startswith("sqlite_"):
            continue
        q_table = '"' + table.replace('"', '""') + '"'
        try:
            cols = {r[1] for r in con.execute(f"PRAGMA table_info({q_table})").fetchall()}
            if "chat_id" in cols:
                con.execute(f"DELETE FROM {q_table} WHERE chat_id=?", (chat_id,))
        except sqlite3.OperationalError as exc:
            logger.warning("Skipping table %s during chat removal(%s): %s", table, chat_id, exc)

    # 6. The chat row itself
    con.execute("DELETE FROM chats WHERE id=?", (chat_id,))


@app.post("/api/chat/censor")
def censor_chat(body: dict = Body(...), con=Depends(get_con)):
    """Censors a chat: deletes it completely from database & canvases, and blacklists it from future ingestion."""
    chat_id = str(body.get("chat_id") or "").strip()
    raw_url = str(body.get("url") or "").strip()
    canon_id, norm_url, convo_id = canonicalize_chat_ref(chat_id, raw_url)
    url = norm_url or raw_url
    chat_id = chat_id or canon_id
    now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()

    # If chat_id not provided, try resolving from url or convo_id
    if not chat_id and url:
        row = con.execute("SELECT id FROM chats WHERE url=?", (url,)).fetchone()
        if row:
            chat_id = row["id"]
    if not chat_id and convo_id:
        esc_convo = _escape_like(convo_id)
        row = con.execute(
            "SELECT id FROM chats WHERE url LIKE ? ESCAPE '\\' OR id LIKE ? ESCAPE '\\'",
            (f"%{esc_convo}%", f"%{esc_convo}"),
        ).fetchone()
        if row:
            chat_id = row["id"]

    if not chat_id and not url:
        raise HTTPException(400, detail="Must provide chat_id or url to censor")

    # 1. Cascade-delete physical canvas files, canvas/media/FTS dependents, secondary chat_id rows, and chat row
    if chat_id:
        _delete_chat_cascade(con, chat_id)

    # 2. Add to censored_chats blacklist
    resolved_id = chat_id or f"censored-{hashlib.sha1(url.encode()).hexdigest()[:16]}"
    con.execute(
        """INSERT INTO censored_chats(chat_id, url, created_at)
           VALUES(?,?,?)
           ON CONFLICT(chat_id) DO UPDATE SET url=COALESCE(excluded.url, censored_chats.url)""",
        (resolved_id, url, now_iso)
    )
    con.commit()
    _bump_rev()
    return {"ok": True, "chat_id": resolved_id, "censored": True}


@app.delete("/api/chat/{chat_id}")
def delete_chat(chat_id: str, con=Depends(get_con)):
    """Deletes a chat and all dependent records/files. Does NOT blacklist future ingestion."""
    chat_id = chat_id.strip()
    row = con.execute("SELECT id FROM chats WHERE id=?", (chat_id,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Chat not found")

    _delete_chat_cascade(con, chat_id)
    con.commit()
    _bump_rev()
    return {"ok": True, "chat_id": chat_id, "deleted": True}



_SCRIBE_TABLE_READY: set[tuple[str, int]] = set()


def _ensure_scribe_table(con):
    db_file = ""
    ctime_ns = 0
    try:
        dl = con.execute("PRAGMA database_list").fetchone()
        db_file = str(dl[2] or "") if (dl and len(dl) >= 3) else ""
        if db_file:
            ctime_ns = int(os.stat(db_file).st_ctime_ns)
    except OSError:
        db_file = ""
    key = (db_file, ctime_ns) if db_file else None
    if key is not None and key in _SCRIBE_TABLE_READY:
        return
    with SCRIBE_WRITE_LOCK:
        if key is not None and key in _SCRIBE_TABLE_READY:
            return
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS scribe_entries (
                id TEXT PRIMARY KEY,
                chat_id TEXT NOT NULL,
                site TEXT,
                url TEXT,
                title TEXT,
                text TEXT,
                status TEXT DEFAULT 'draft',
                updated TEXT
            )
            """
        )
        con.commit()
        if key is not None:
            _SCRIBE_TABLE_READY.add(key)


def _sync_scribe_chat(con, chat_id: str, site: str, url: str, page_title: str, workspace: str = "default"):
    rows = con.execute(
        "SELECT id, site, url, title, text, status, updated FROM scribe_entries WHERE chat_id=? ORDER BY updated ASC",
        (chat_id,),
    ).fetchall()
    if not rows:
        try:
            from .index_guard import IndexProvenanceGuard
            IndexProvenanceGuard(con).atomic_replace_chat_chunks(chat_id, [])
        except Exception:
            con.execute("DELETE FROM chunks WHERE chat_id=?", (chat_id,))
        con.execute("DELETE FROM messages WHERE chat_id=?", (chat_id,))
        con.execute("DELETE FROM chats WHERE id=?", (chat_id,))
        con.commit()
        return {"ok": True, "deleted": True, "chat_id": chat_id}

    msgs = []
    best_title = page_title or url or site or "Web Note"
    for r in rows:
        if r["title"]:
            best_title = r["title"]
        st = (r["status"] or "draft").lower()
        tag = "Posted" if st == "posted" else "Draft"
        ts = (r["updated"] or "")[:19].replace("T", " ")
        msgs.append({
            "role": "user",
            "text": f"[{tag} on {r['site'] or site} — {ts}]\n{r['text'] or ''}",
            "ts": r["updated"] or "",
        })

    clean_title = f"[{site or 'web'}] {best_title}" if site and not best_title.lower().startswith(f"[{site.lower()}]") else best_title
    payload = {
        "id": chat_id,
        "source": "scribe",
        "title": clean_title[:180],
        "url": url,
        "workspace": workspace or "default",
        "messages": msgs,
        "is_manual": False,
    }
    ok, cid = ingest_payload(con, payload)
    try:
        from .embed import chunk_messages_with_spans
        from .index_guard import IndexProvenanceGuard
        spans = chunk_messages_with_spans([(m["role"], m["text"]) for m in msgs], chat_title=clean_title[:180])
        chunk_rows = [(i, sp[0], None) for i, sp in enumerate(spans)]
        IndexProvenanceGuard(con).atomic_replace_chat_chunks(cid, chunk_rows)
    except Exception:
        pass
    con.commit()
    return {"ok": ok, "chat_id": cid, "entries": len(rows)}


_DEFAULT_SCRIBE_SETTINGS = {
    "enabled": False,
    "captureMode": "all",
    "minChars": 30,
    "ignoredDomains": ["mail.google.com", "docs.google.com"],
    "updatedAt": 0,
}
_scribe_settings_lock = threading.Lock()


class ScribeSettingsPatch(BaseModel):
    model_config = ConfigDict(extra="ignore")
    enabled: Optional[bool] = None
    captureMode: Optional[Literal["all", "posted"]] = None
    minChars: Optional[int] = None
    ignoredDomains: Optional[Union[list[str], str]] = None
    updatedAt: Optional[int] = None


def _load_scribe_settings_unlocked() -> dict:
    p_cfg = DB_PATH.parent / "scribe_settings.json"
    out = dict(_DEFAULT_SCRIBE_SETTINGS)
    if p_cfg.exists():
        try:
            loaded = json.loads(p_cfg.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                out.update({k: v for k, v in loaded.items() if k in _DEFAULT_SCRIBE_SETTINGS})
        except (OSError, json.JSONDecodeError, TypeError) as exc:
            logger.warning("Failed to load scribe_settings.json: %s", exc)
    return out


def _load_scribe_settings() -> dict:
    with _scribe_settings_lock:
        return _load_scribe_settings_unlocked()


def _save_scribe_settings(patch: dict) -> dict:
    with _scribe_settings_lock:
        cur = _load_scribe_settings_unlocked()
        if "enabled" in patch and patch["enabled"] is not None:
            cur["enabled"] = bool(patch["enabled"])
        if "captureMode" in patch and patch["captureMode"] is not None:
            cur["captureMode"] = str(patch["captureMode"])
        if "minChars" in patch and patch["minChars"] is not None:
            cur["minChars"] = max(10, min(500, int(patch["minChars"])))
        if "ignoredDomains" in patch and patch["ignoredDomains"] is not None:
            raw_doms = patch["ignoredDomains"]
            if isinstance(raw_doms, str):
                cur["ignoredDomains"] = [x.strip().lower() for x in raw_doms.split(",") if x.strip()]
            elif isinstance(raw_doms, list):
                cur["ignoredDomains"] = [str(x).strip().lower() for x in raw_doms if str(x).strip()]
        if "updatedAt" in patch and patch["updatedAt"] is not None:
            cur["updatedAt"] = int(patch["updatedAt"])
        else:
            cur["updatedAt"] = int(time.time() * 1000)
        p_cfg = DB_PATH.parent / "scribe_settings.json"
        p_cfg.parent.mkdir(parents=True, exist_ok=True)
        tmp_fd, tmp_name = tempfile.mkstemp(dir=str(p_cfg.parent), prefix=".scribe_settings_", suffix=".tmp")
        try:
            with os.fdopen(tmp_fd, "w", encoding="utf-8") as fh:
                fh.write(json.dumps(cur, indent=2))
            os.replace(tmp_name, str(p_cfg))
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
        return cur


@app.get("/api/scribe/settings")
def api_get_scribe_settings(con=Depends(get_scribe_con)):
    cnt = 0
    try:
        cnt = int(con.execute("SELECT COUNT(*) FROM scribe_entries").fetchone()[0] or 0)
    except sqlite3.OperationalError:
        cnt = 0
    return {"ok": True, "settings": _load_scribe_settings(), "entries_count": cnt}


@app.post("/api/scribe/settings")
def api_save_scribe_settings(body: Union[ScribeSettingsPatch, dict] = Body(default_factory=ScribeSettingsPatch)):
    if isinstance(body, dict):
        validated = ScribeSettingsPatch.model_validate(body)
        patch = validated.model_dump(exclude_unset=True)
    else:
        patch = body.model_dump(exclude_unset=True)
    saved = _save_scribe_settings(patch)
    return {"ok": True, "settings": saved}


@app.post("/api/scribe/ingest")
def api_scribe_ingest(body: dict = Body(default={}), con=Depends(get_scribe_con)):
    _ensure_scribe_table(con)
    entry_id = str(body.get("id") or "").strip()
    text = str(body.get("text") or "").strip()
    url = str(body.get("url") or "").strip()
    site = str(body.get("site") or "").strip().lower()
    if not entry_id or not text:
        raise HTTPException(400, "Missing id or text")
    norm_url = url.split("#")[0].strip() or f"https://{site or 'web'}/{entry_id}"
    chat_id = f"scribe:{hashlib.sha1(norm_url.encode('utf-8', errors='replace')).hexdigest()[:16]}"
    title = str(body.get("context_title") or body.get("page_title") or norm_url).strip()[:180]
    status = str(body.get("status") or "draft").strip().lower()
    if status not in ("draft", "posted"):
        status = "draft"
    updated = str(body.get("posted_at") or body.get("updated_at") or datetime.datetime.now(datetime.timezone.utc).isoformat())
    def _do_ingest():
        con.execute(
            """
            INSERT INTO scribe_entries(id, chat_id, site, url, title, text, status, updated)
            VALUES(?,?,?,?,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET
                chat_id=excluded.chat_id,
                site=excluded.site,
                url=excluded.url,
                title=excluded.title,
                text=excluded.text,
                status=excluded.status,
                updated=excluded.updated
            """,
            (entry_id, chat_id, site, norm_url, title, text, status, updated),
        )
        return _sync_scribe_chat(con, chat_id, site, norm_url, title, workspace=str(body.get("workspace") or "default"))

    res = run_with_sqlite_retry(_do_ingest, con=con, lock=SCRIBE_WRITE_LOCK)
    return {"ok": True, "id": entry_id, **res}


@app.get("/api/scribe/entries")
def api_scribe_entries(
    q: str = "",
    site: str = "",
    status: str = "",
    limit: int = 200,
    offset: int = 0,
    con=Depends(get_scribe_con),
):
    """List and search Auto-Scribe entries from the single scribe.sqlite database."""
    _ensure_scribe_table(con)
    limit = max(1, min(500, int(limit)))
    offset = max(0, int(offset))
    where = []
    params: list = []
    if site and site.lower() != "all":
        where.append("LOWER(COALESCE(site, '')) = ?")
        params.append(site.strip().lower())
    if status and status.lower() != "all":
        where.append("LOWER(COALESCE(status, '')) = ?")
        params.append(status.strip().lower())
    if q and q.strip():
        like = f"%{q.strip()}%"
        where.append("(title LIKE ? OR text LIKE ? OR url LIKE ? OR site LIKE ?)")
        params.extend([like, like, like, like])
    where_sql = ("WHERE " + " AND ".join(where)) if where else ""
    total = int(con.execute(f"SELECT COUNT(*) FROM scribe_entries {where_sql}", params).fetchone()[0] or 0)
    rows = con.execute(
        f"""
        SELECT id, chat_id, site, url, title, text, status, updated
        FROM scribe_entries
        {where_sql}
        ORDER BY COALESCE(updated, '') DESC
        LIMIT ? OFFSET ?
        """,
        params + [limit, offset],
    ).fetchall()
    sites_rows = con.execute(
        "SELECT LOWER(COALESCE(site, 'web')), COUNT(*) FROM scribe_entries GROUP BY 1 ORDER BY 2 DESC"
    ).fetchall()
    return {
        "ok": True,
        "total": total,
        "sites": [{"site": r[0], "count": int(r[1])} for r in sites_rows if r[0]],
        "entries": [
            {
                "id": str(r["id"] or ""),
                "chat_id": str(r["chat_id"] or ""),
                "site": str(r["site"] or "web"),
                "url": str(r["url"] or ""),
                "title": str(r["title"] or r["url"] or r["id"] or "Untitled Note"),
                "text": str(r["text"] or ""),
                "status": str(r["status"] or "draft"),
                "updated": str(r["updated"] or ""),
            }
            for r in rows
        ],
    }


@app.post("/api/scribe/delete")
def api_scribe_delete(body: dict = Body(default={}), con=Depends(get_scribe_con)):
    _ensure_scribe_table(con)
    entry_id = str(body.get("id") or "").strip()
    if not entry_id:
        return {"ok": False}
    row = con.execute("SELECT chat_id, site, url, title FROM scribe_entries WHERE id=?", (entry_id,)).fetchone()
    if not row:
        return {"ok": True, "deleted": False}
    def _do_delete():
        con.execute("DELETE FROM scribe_entries WHERE id=?", (entry_id,))
        return _sync_scribe_chat(con, row["chat_id"], row["site"] or "", row["url"] or "", row["title"] or "")

    return run_with_sqlite_retry(_do_delete, con=con, lock=SCRIBE_WRITE_LOCK)


@app.post("/api/canvases/remediate")
def api_remediate_canvases(con=Depends(get_con)):
    from .ingest import remediate_legacy_canvas_extensions
    from .arm_organize import hydrate_gdrive_stubs
    res = remediate_legacy_canvas_extensions(con)
    hyd = hydrate_gdrive_stubs(con, ROOT, limit=50)
    res["gdrive_hydration"] = hyd
    if res.get("remediated") or hyd.get("hydrated"):
        _bump_rev()
    return res


@app.post("/api/canvases/hydrate-gdrive")
def api_hydrate_gdrive_canvases(payload: dict = Body(default={}), con=Depends(get_con)):
    from .arm_organize import hydrate_gdrive_stubs
    limit = _parse_int((payload or {}).get("limit"), 50, min_val=1, max_val=500, name="limit")
    canvas_id = str((payload or {}).get("canvas_id") or "").strip()
    res = hydrate_gdrive_stubs(con, ROOT, limit=limit, canvas_id=canvas_id)
    if res.get("hydrated"):
        _bump_rev()
    return res


@app.get("/api/sync/gdrive/accounts")
def api_list_gdrive_accounts():
    from .arm_organize import list_rclone_gdrive_remotes
    remotes = list_rclone_gdrive_remotes()
    return {"ok": True, "remotes": remotes, "count": len(remotes)}


@app.post("/api/sync/gdrive/add-account")
def api_add_gdrive_account(payload: dict = Body(default={})):
    import re as _re
    import subprocess as _sp
    import sys as _sys
    from .arm_organize import list_rclone_gdrive_remotes
    from .sync_setup_helper import resolve_tool

    rclone_bin = resolve_tool("rclone")
    if not rclone_bin:
        return {"ok": False, "detail": "rclone is not installed. Run Setup -> Cloud Sync first to install rclone."}

    existing = list_rclone_gdrive_remotes()
    raw_name = str((payload or {}).get("remote_name") or "").strip().rstrip(":")
    if not raw_name:
        idx = 2
        while f"drive{idx}" in existing:
            idx += 1
        remote_name = f"drive{idx}"
    else:
        remote_name = _re.sub(r"[^A-Za-z0-9_-]+", "_", raw_name).strip("_-")[:40]
        if not remote_name or remote_name.startswith("-"):
            raise HTTPException(400, detail="Invalid remote_name")

    global _GDRIVE_OAUTH_LAST_TS, _GDRIVE_OAUTH_PROC
    with _GDRIVE_OAUTH_LOCK:
        now = time.monotonic()
        if _GDRIVE_OAUTH_PROC is not None and _GDRIVE_OAUTH_PROC.poll() is None:
            raise HTTPException(429, detail="A Google Drive sign-in window is already active. Complete it first.")
        if now - _GDRIVE_OAUTH_LAST_TS < _GDRIVE_OAUTH_COOLDOWN_S:
            raise HTTPException(429, detail="Please wait a few seconds before adding another Google Drive account.")
        _GDRIVE_OAUTH_LAST_TS = now

    # Launch `rclone config create <remote_name> drive` asynchronously so browser OAuth sign-in opens cleanly
    def _launch_oauth():
        global _GDRIVE_OAUTH_PROC
        try:
            kwargs = {"stdout": _sp.DEVNULL, "stderr": _sp.DEVNULL}
            if _sys.platform == "win32":
                kwargs["creationflags"] = getattr(_sp, "CREATE_NO_WINDOW", 0)
            proc = _sp.Popen([rclone_bin, "config", "create", remote_name, "drive"], **kwargs)
            with _GDRIVE_OAUTH_LOCK:
                _GDRIVE_OAUTH_PROC = proc
        except Exception:
            pass

    threading.Thread(target=_launch_oauth, daemon=True).start()
    return {
        "ok": True,
        "remote_name": remote_name,
        "existing_remotes": existing,
        "message": (
            f"Launched browser OAuth sign-in for new Google Drive remote '{remote_name}'. "
            "Complete the Google sign-in in your browser, then click 'Hydrate Drive Stub Canvases'."
        ),
    }


@app.get("/api/canvas/{canvas_id}")
def canvas_detail(canvas_id: str, con=Depends(get_con)):
    row = con.execute(
        """
        SELECT cv.id, cv.chat_id, cv.title, cv.content, cv.type, cv.file_path, cv.updated,
               c.title AS chat_title, c.url AS chat_url, c.source AS chat_source
        FROM canvases cv
        LEFT JOIN chats c ON cv.chat_id = c.id
        WHERE cv.id=?
        """,
        (canvas_id,),
    ).fetchone()
    if not row:
        raise HTTPException(404)
    from .db import resolve_canvas_content
    out = dict(row)
    out["content"] = resolve_canvas_content(out.get("file_path"), out.get("content"))
    return out


@app.get("/api/canvas/{canvas_id}/export")
def api_canvas_export(
    canvas_id: str,
    format: str = "pdf",
    engine: str = "auto",
    con=Depends(get_con),
):
    from .doc_export import export_document
    res = export_document(con=con, canvas_id=canvas_id, fmt=format, engine=engine)
    if not res.get("ok"):
        err = str(res.get("error") or "Export failed")
        raise HTTPException(404 if "not found" in err.lower() else 400, err)
    out_file = Path(res["path"])
    media_types = {
        "pdf": "application/pdf",
        "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "html": "text/html; charset=utf-8",
    }
    return FileResponse(
        path=str(out_file),
        media_type=media_types.get(res.get("format", "pdf"), "application/octet-stream"),
        filename=out_file.name,
    )


@app.get("/api/canvas/{canvas_id}/outline")
def api_canvas_outline(canvas_id: str, con=Depends(get_con)):
    from .canvas_tree import get_canvas_outline
    res = get_canvas_outline(con, canvas_id=canvas_id)
    if res.get("error"):
        raise HTTPException(404, res["error"])
    return res


@app.get("/api/canvas/{canvas_id}/node/{node_id}")
def api_canvas_node(canvas_id: str, node_id: str, con=Depends(get_con)):
    from .canvas_tree import get_canvas_node
    res = get_canvas_node(con, canvas_id=canvas_id, node_id=node_id)
    if res.get("error"):
        raise HTTPException(404, res["error"])
    return res


@app.post("/api/canvas/{canvas_id}/patch-node")
def api_canvas_patch_node(canvas_id: str, body: dict = Body(default={}), con=Depends(get_con)):
    from .canvas_tree import patch_canvas_node
    b = body or {}
    res = patch_canvas_node(
        con,
        canvas_id=canvas_id,
        node_id=str(b.get("node_id") or ""),
        node_title=str(b.get("node_title") or ""),
        new_content=str(b.get("new_content") or ""),
        mode=str(b.get("mode") or "replace"),
        expected_hash=str(b.get("expected_hash") or ""),
        expected_doc_hash=str(b.get("expected_doc_hash") or ""),
        base_version=_parse_int(b.get("base_version"), 0, min_val=0, name="base_version"),
        anchor_text=str(b.get("anchor_text") or ""),
        context_before=str(b.get("context_before") or ""),
        context_after=str(b.get("context_after") or ""),
        operation_id=str(b.get("operation_id") or ""),
        start_line=_parse_int(b.get("start_line"), 0, min_val=0, name="start_line"),
        end_line=_parse_int(b.get("end_line"), 0, min_val=0, name="end_line"),
        push_live=bool(b.get("push_live", True)),
    )
    if res.get("error"):
        raise HTTPException(409 if (res.get("conflict") or "Hash mismatch" in str(res["error"])) else 404, res["error"])
    _bump_rev()
    return res


@app.get("/api/canvas-patches/pending")
def api_canvas_patches_pending(since_seq: int = 0, limit: int = 20, con=Depends(get_con)):
    """Lightweight poll endpoint for the Chrome extension CanvasPatchBridge to receive surgical MCP patches."""
    from .canvas_tree import list_pending_canvas_patches
    return list_pending_canvas_patches(con, since_seq=since_seq, limit=limit)


@app.post("/api/dom-snapshot/save")
async def api_dom_snapshot_save(request: Request):
    """Save a stripped DOM snapshot from the Chrome extension into data/exports/dom_samples/."""
    from .dom_snapshot import save_dom_snapshot
    _max_snap_bytes = 5 * 1024 * 1024
    cl_hdr = request.headers.get("content-length")
    if cl_hdr:
        try:
            if int(cl_hdr) > _max_snap_bytes:
                raise HTTPException(413, "DOM snapshot payload too large")
        except ValueError:
            pass
    raw_bytes = await request.body()
    if len(raw_bytes) > _max_snap_bytes:
        raise HTTPException(413, "DOM snapshot payload too large")
    try:
        body = json.loads(raw_bytes.decode("utf-8", errors="replace") or "{}")
    except (json.JSONDecodeError, ValueError):
        raise HTTPException(400, "Invalid JSON payload")
    if not isinstance(body, dict):
        raise HTTPException(400, "Expected JSON object payload")
    return save_dom_snapshot(
        html=str(body.get("html") or ""),
        url=str(body.get("url") or ""),
        host=str(body.get("host") or ""),
        title=str(body.get("title") or ""),
        selector=str(body.get("selector") or "main"),
        learned_rule=body.get("learned_rule"),
        extracted_preview=body.get("extracted_preview"),
        req_id=str(body.get("req_id") or ""),
    )


@app.get("/api/dom-snapshot/list")
def api_dom_snapshot_list(limit: int = 25, host: str = ""):
    """List saved DOM snapshots in data/exports/dom_samples/."""
    from .dom_snapshot import list_dom_snapshots
    return list_dom_snapshots(limit=limit, host_filter=host)


@app.get("/api/dom-snapshot/pending")
async def api_dom_snapshot_pending(wait_s: float = 0.0):
    """Return pending live DOM capture requests queued by the MCP server (supports optional long-poll)."""
    from .dom_snapshot import list_pending_dom_requests
    if wait_s and wait_s > 0:
        return await asyncio.to_thread(list_pending_dom_requests, wait_s=wait_s)
    return list_pending_dom_requests()


@app.post("/api/dom-snapshot/request")
async def api_dom_snapshot_request(request: Request):
    """Request a live DOM snapshot from an open Chrome tab via the extension."""
    from .dom_snapshot import request_live_dom_snapshot
    raw_bytes = await request.body()
    if raw_bytes:
        try:
            body = json.loads(raw_bytes.decode("utf-8", errors="replace"))
        except (json.JSONDecodeError, ValueError):
            raise HTTPException(400, "Invalid JSON payload")
        if not isinstance(body, dict):
            raise HTTPException(400, "Expected JSON object payload")
    else:
        body = {}
    raw_timeout = body.get("timeout_s")
    if raw_timeout is None or raw_timeout == "":
        timeout_s = 6.0
    elif isinstance(raw_timeout, bool):
        raise HTTPException(400, "Invalid timeout_s")
    else:
        try:
            timeout_s = float(raw_timeout)
        except (TypeError, ValueError):
            raise HTTPException(400, "Invalid timeout_s")
        if not math.isfinite(timeout_s):
            raise HTTPException(400, "Invalid timeout_s")
    timeout_s = max(0.5, min(30.0, timeout_s))
    return await asyncio.to_thread(
        request_live_dom_snapshot,
        host_filter=str(body.get("host_filter") or body.get("host") or body.get("url") or ""),
        selector=str(body.get("selector") or ""),
        timeout_s=timeout_s,
    )


_GENERIC_REL_STOPWORDS: frozenset[str] = frozenset({
    "chat", "chats", "context", "application", "app", "project", "projects",
    "server", "client", "code", "file", "files", "folder", "doc", "docs",
    "document", "documents", "mode", "agent", "agents", "model", "models",
    "prompt", "prompts", "system", "update", "updated", "create", "created",
    "write", "build", "review", "patch", "patches", "test", "fix", "issue",
    "problem", "question", "research", "analysis", "guide", "summary",
    "gemini", "claude", "chatgpt", "antigravity", "google", "web", "ui",
    "api", "data", "using", "make", "work", "section", "version",
})
_SEARCH_STOPWORDS: frozenset[str] = frozenset({
    "about", "the", "and", "for", "with", "from", "that", "this", "what",
    "which", "when", "where", "how", "why", "who", "please", "lets", "let",
    "make", "update", "find", "list", "show", "give", "draw", "write", "tell",
    "explain", "can", "you", "your", "are", "was", "were", "have", "has",
    "had", "not", "but", "into", "some", "like", "just", "want", "need",
})
_CODING_HINT_TOKENS: frozenset[str] = frozenset({
    "code", "python", "javascript", "typescript", "bug", "error", "server",
    "api", "sql", "sqlite", "css", "html", "extension", "function", "class",
    "script", "refactor", "pytest", "fastapi",
})
_WEB_SOURCES: tuple[str, ...] = ("gemini", "claude", "chatgpt", "notebooklm")
_CODING_SOURCES: tuple[str, ...] = ("antigravity", "claude-code", "codex-cli", "cursor", "gemini-cli")


def _extract_smart_canvas_preview(raw_content: str, ctype: str, title_low: str, q_clean: str, domain_tokens: list[str], fts_snip: str) -> str:
    """Extract readable preview for canvases: explicit summary/meta tag for HTML/code (else empty), clean prose for Markdown."""
    from .text_hygiene import clean_display_snippet

    ct_low = (ctype or "").lower()
    raw_str = str(raw_content or "")
    stripped_head = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", raw_str[:24576].strip())

    from .db import is_gdrive_stub
    if is_gdrive_stub(ct_low, stripped_head) or stripped_head.startswith("Google Workspace Artifact ("):
        return ""

    is_html_or_code = ct_low in ("html", "code") or bool(
        re.match(r"^(<!doctype|<html|<head|<style|<script|<div|<span|/\*|\{\s*\")", stripped_head, re.I)
    )

    if is_html_or_code:
        for pat in (
            r'<meta\s+[^>]*name=["\']description["\'][^>]*content=["\']([^"\']{8,320})["\']',
            r'<meta\s+[^>]*content=["\']([^"\']{8,320})["\'][^>]*name=["\']description["\']',
            r'<!--\s*summary:\s*([^-]{8,320}?)\s*-->',
            r'data-summary=["\']([^"\']{8,320})["\']',
            r'<summary[^>]*>([^<]{8,320})</summary>',
        ):
            m = re.search(pat, stripped_head, re.I)
            if m:
                return _html.unescape(" ".join(m.group(1).split()))[:260]
        return ""

    if q_clean and fts_snip:
        cand = _html.unescape(clean_display_snippet(fts_snip))[:260].strip()
        cand = re.sub(r"<[^>]*$", "", re.sub(r"<[^>]+>", " ", cand)).strip()
        if cand and not re.search(r"(:root\s*\{|--[a-z0-9-]+:|<!doctype|<meta\s+name=|items-center\s+justify-center|bg-gradient)", cand, re.I):
            return cand

    lines = stripped_head[:2000].splitlines()
    if lines and lines[0].lstrip("# ").strip().lower() == title_low:
        preview_src = "\n".join(lines[1:]).strip()
    else:
        preview_src = stripped_head[:2000]
    clean_prev = clean_display_snippet(preview_src)
    text_out = (clean_prev or preview_src)[:400]
    text_out = re.sub(r"!\[([^\]]*)\]\([^)]+\)", r"\1", text_out)
    text_out = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text_out)
    text_out = re.sub(r"^\s{0,3}#{1,6}\s+", "", text_out, flags=re.M)
    text_out = re.sub(r"(\*\*|__|`|\\)", "", text_out)
    text_out = " ".join(text_out.split()).strip()
    if q_clean and domain_tokens:
        return _query_centered_snippet(text_out, domain_tokens, max_chars=260)
    return text_out[:260].strip()


def _query_canvases(
    con,
    q: str = "",
    sort: str = "related",
    chat_url: str = "",
    context_text: str = "",
    k: int = 40,
) -> list[dict]:
    """Return non-empty Canvases ranked by relevance via canvases_fts (zero full-body LIKE scans)."""
    from .text_hygiene import clean_bridge_tokens, clean_display_snippet, sanitize_title

    limit_k = max(1, min(100, int(k or 40)))
    q_clean = (q or "").strip()
    sort_mode = (sort or "related").strip().lower()

    active_chat_id = ""
    active_chat_title = ""
    if chat_url:
        try:
            canon_id, norm_url, _ = canonicalize_chat_ref(url=chat_url)
            row_a = con.execute(
                "SELECT id, title FROM chats WHERE id=? OR url=? OR url=? LIMIT 1",
                (canon_id, norm_url, chat_url),
            ).fetchone()
            if row_a:
                active_chat_id = str(row_a["id"] or "")
                active_chat_title = str(row_a["title"] or "")
            elif canon_id:
                active_chat_id = canon_id
        except (sqlite3.Error, ValueError) as exc:
            logger.debug("_query_canvases active chat lookup failed: %s", exc)

    _CANVAS_NOISE = {"notebooklm", "notebook", "untitled", "chat", "sources", "studio", "media"}
    clean_title_seed = "" if (active_chat_title or "").strip().lower() in ("notebooklm notebook", "gemini notebook", "gemini chat", "new chat", "untitled") else (active_chat_title or "")
    seed = q_clean if q_clean else " ".join(x for x in (clean_title_seed, context_text or "") if x).strip()
    raw_tokens = clean_bridge_tokens(seed)
    domain_tokens = list(dict.fromkeys(
        t for t in raw_tokens
        if t not in _GENERIC_REL_STOPWORDS and t not in _SEARCH_STOPWORDS and t not in _CANVAS_NOISE
    ))[:8]
    if not domain_tokens:
        domain_tokens = list(dict.fromkeys(
            w for w in re.findall(r"[a-zA-Z0-9]{2,}", (q_clean or seed).lower())
            if w not in _SEARCH_STOPWORDS and w not in _CANVAS_NOISE
        ))[:6]
    phrase = " ".join(domain_tokens[:2]) if len(domain_tokens) >= 2 else (q_clean.lower() if len(q_clean) >= 4 else "")

    # Fast length check without allocating/trimming megabyte blobs per row
    from .db import gdrive_stub_sql
    base_where = (
        f"length(cv.content) >= 40 AND {gdrive_stub_sql('cv', exclude=True)} "
        "AND COALESCE(cv.title, '') NOT LIKE '%Sources & Studio Media' "
        "AND COALESCE(cv.title, '') NOT LIKE 'NotebookLM Viewer%'"
    )
    from .arm_organize import ensure_organize_columns, flatten_tags_list
    ensure_organize_columns(con)
    select_cols = (
        "cv.id, cv.chat_id, cv.title, cv.type, cv.file_path, cv.updated, "
        "COALESCE(cv.summary, '') AS summary, COALESCE(cv.tags_json, '{}') AS tags_json, "
        "COALESCE(cv.project_name, '') AS project_name, COALESCE(cv.summarized_at, '') AS summarized_at, "
        "substr(cv.content, 1, 3000) AS content, length(cv.content) AS char_len, "
        "c.title AS chat_title, c.url AS chat_url, c.source AS chat_source"
    )

    def _fts_canvas_fetch(tokens: list[str], lim: int, require_all_first: bool = True) -> list:
        fts_terms = [f'"{t.replace(chr(34), "")}"*' if len(t) >= 3 else f'"{t.replace(chr(34), "")}"' for t in tokens[:6] if t.replace(chr(34), "")]
        if not fts_terms:
            return []
        fts_sql = f"""
            SELECT {select_cols},
                   snippet(canvases_fts, 1, '', '', '...', 32) AS fts_snippet,
                   bm25(canvases_fts) AS bm25_rank
            FROM canvases_fts f
            JOIN canvases cv ON cv.rowid = f.rowid
            LEFT JOIN chats c ON cv.chat_id = c.id
            WHERE canvases_fts MATCH ? AND {base_where}
            ORDER BY bm25(canvases_fts) ASC, cv.updated DESC
            LIMIT ?
        """
        out_rows = []
        seen_ids: set[str] = set()
        try:
            if require_all_first and len(fts_terms) > 1:
                for r in con.execute(fts_sql, (" AND ".join(fts_terms), lim)).fetchall():
                    rid = str(r["id"])
                    if rid not in seen_ids:
                        seen_ids.add(rid)
                        out_rows.append(r)
                if len(out_rows) < min(lim, 12) and len(fts_terms) >= 3:
                    for r in con.execute(fts_sql, (" AND ".join(fts_terms[:3]), lim)).fetchall():
                        rid = str(r["id"])
                        if rid not in seen_ids:
                            seen_ids.add(rid)
                            out_rows.append(r)
                if len(out_rows) < min(lim, 12) and len(fts_terms) >= 2:
                    for r in con.execute(fts_sql, (" AND ".join(fts_terms[:2]), lim)).fetchall():
                        rid = str(r["id"])
                        if rid not in seen_ids:
                            seen_ids.add(rid)
                            out_rows.append(r)
            if len(out_rows) < min(lim, 20):
                for r in con.execute(fts_sql, (" OR ".join(fts_terms), lim)).fetchall():
                    rid = str(r["id"])
                    if rid not in seen_ids:
                        seen_ids.add(rid)
                        out_rows.append(r)
                        if len(out_rows) >= lim:
                            break
            return out_rows
        except sqlite3.Error as exc:
            logger.debug("canvases_fts query failed, falling back to title LIKE: %s", exc)
            # Safe title-only fallback (never full-body content LIKE scan)
            like_clauses = ["LOWER(COALESCE(cv.title, '')) LIKE ? ESCAPE '\\'" for _ in tokens[:4]]
            like_params = [f"%{_escape_like(t)}%" for t in tokens[:4]]
            if not like_clauses:
                return []
            try:
                return con.execute(
                    f"""SELECT {select_cols}, '' AS fts_snippet, 0.0 AS bm25_rank
                        FROM canvases cv
                        LEFT JOIN chats c ON cv.chat_id = c.id
                        WHERE ({' OR '.join(like_clauses)}) AND {base_where}
                        ORDER BY cv.updated DESC LIMIT ?""",
                    (*like_params, lim),
                ).fetchall()
            except sqlite3.Error as exc2:
                logger.debug("canvases title LIKE fallback failed: %s", exc2)
                return []

    if q_clean and domain_tokens:
        rows = _fts_canvas_fetch(domain_tokens, max(limit_k * 2, 80), require_all_first=True)
        # If FTS5 returned nothing (e.g. punctuation/substring query), try fast title-only LIKE
        if not rows:
            try:
                rows = con.execute(
                    f"""SELECT {select_cols}, '' AS fts_snippet, 0.0 AS bm25_rank
                        FROM canvases cv
                        LEFT JOIN chats c ON cv.chat_id = c.id
                        WHERE LOWER(COALESCE(cv.title, '')) LIKE ? ESCAPE '\\' AND {base_where}
                        ORDER BY cv.updated DESC LIMIT ?""",
                    (f"%{_escape_like(q_clean.lower())}%", limit_k),
                ).fetchall()
            except sqlite3.Error as exc:
                logger.debug("canvases title LIKE query failed: %s", exc)
                rows = []
    elif sort_mode == "title":
        # Fetch a wider window before sanitize_title() + Python alphabetical sort
        rows = con.execute(
            f"""SELECT {select_cols}, '' AS fts_snippet, 0.0 AS bm25_rank
                FROM canvases cv
                LEFT JOIN chats c ON cv.chat_id = c.id
                WHERE {base_where}
                ORDER BY LOWER(cv.title) ASC LIMIT ?""",
            (max(limit_k * 3, 200),),
        ).fetchall()
    elif sort_mode == "size":
        rows = con.execute(
            f"""SELECT {select_cols}, '' AS fts_snippet, 0.0 AS bm25_rank
                FROM canvases cv
                LEFT JOIN chats c ON cv.chat_id = c.id
                WHERE {base_where}
                ORDER BY length(cv.content) DESC LIMIT ?""",
            (limit_k,),
        ).fetchall()
    else:
        seen_cv: set[str] = set()
        rows = []
        if active_chat_id:
            for r in con.execute(
                f"""SELECT {select_cols}, '' AS fts_snippet, 0.0 AS bm25_rank
                    FROM canvases cv
                    LEFT JOIN chats c ON cv.chat_id = c.id
                    WHERE {base_where} AND cv.chat_id = ?
                    ORDER BY cv.updated DESC LIMIT ?""",
                (active_chat_id, limit_k),
            ).fetchall():
                seen_cv.add(str(r["id"]))
                rows.append(r)
        if sort_mode == "related" and domain_tokens:
            for r in _fts_canvas_fetch(domain_tokens[:6], max(limit_k * 2, 80), require_all_first=True):
                if str(r["id"]) not in seen_cv:
                    seen_cv.add(str(r["id"]))
                    rows.append(r)
        if len(rows) < limit_k:
            for r in con.execute(
                f"""SELECT {select_cols}, '' AS fts_snippet, 0.0 AS bm25_rank
                    FROM canvases cv
                    LEFT JOIN chats c ON cv.chat_id = c.id
                    WHERE {base_where}
                    ORDER BY cv.updated DESC LIMIT ?""",
                (max(limit_k * 2, 60),),
            ).fetchall():
                if str(r["id"]) not in seen_cv:
                    seen_cv.add(str(r["id"]))
                    rows.append(r)

    items = []
    for r in rows:
        raw_title = str(r["title"] or "Untitled Canvas")
        title_clean = _html.unescape(sanitize_title(raw_title))
        content_head = str(r["content"] or "")[:2000]
        fts_snip = str(r["fts_snippet"] or "").strip() if "fts_snippet" in r.keys() else ""
        title_low = title_clean.lower()
        body_low = (fts_snip + " " + content_head).lower()
        is_current = bool(active_chat_id and str(r["chat_id"] or "") == active_chat_id)

        score = 0.0
        if is_current:
            score = 1.0
        elif domain_tokens:
            t_hits = sum(1 for t in domain_tokens if t in title_low)
            b_hits = sum(1 for t in domain_tokens if t in body_low)
            t_cov = t_hits / max(1, min(len(domain_tokens), 4))
            b_cov = b_hits / max(1, min(len(domain_tokens), 4))
            # FTS5 matched it even if match was deeper than 2000 chars
            base_fts = 0.25 if fts_snip else 0.0
            score = min(0.98, max(base_fts, 0.65 * t_cov + 0.35 * b_cov))
            if phrase and len(phrase) >= 6:
                if phrase in title_low:
                    score = min(0.99, score + 0.25)
                elif phrase in body_low:
                    score = min(0.95, score + 0.12)
        if q_clean and score <= 0.0 and not is_current:
            continue

        preview = _extract_smart_canvas_preview(
            str(r["content"] or ""),
            str(r["type"] or "markdown"),
            title_low,
            q_clean,
            domain_tokens,
            fts_snip,
        )

        out_item = {
            "id": r["id"],
            "chat_id": r["chat_id"],
            "title": title_clean,
            "type": r["type"] or "markdown",
            "file_path": r["file_path"] or "",
            "updated": r["updated"] or "",
            "char_len": int(r["char_len"] or len(content_head)),
            "preview": preview,
            "chat_title": sanitize_title(str(r["chat_title"] or "")) if r["chat_title"] else "",
            "source": r["chat_source"] or "",
            "is_current_chat": is_current,
            "summary": str(r["summary"] or "").strip(),
            "has_summary": bool(str(r["summary"] or "").strip()),
            "tags": flatten_tags_list(r["tags_json"]),
            "project_name": str(r["project_name"] or "").strip(),
            "summarized_at": str(r["summarized_at"] or "").strip(),
        }
        if score > 0.0:
            out_item["score"] = round(score, 3)
        items.append(out_item)

    if sort_mode == "title":
        items.sort(key=lambda x: (x["title"].lower(), x.get("updated") or ""))
    elif sort_mode == "size":
        items.sort(key=lambda x: (x.get("char_len", 0), x.get("updated") or ""), reverse=True)
    elif sort_mode == "recent":
        items.sort(key=lambda x: x.get("updated") or "", reverse=True)
    else:  # "related"
        items.sort(
            key=lambda x: (
                1 if x.get("is_current_chat") else 0,
                x.get("score", 0.0),
                x.get("updated") or "",
            ),
            reverse=True,
        )
    return items[:limit_k]


# ── Local App & Canvas Harness (web -> local) ──────────────────────────────

def _load_canvas_for_harness(canvas_id: str, request: Request, con):
    key_rec = getattr(request.state, "share_key", None)
    if key_rec:
        if "canvases" not in (key_rec.get("scopes") or []):
            raise HTTPException(403, "Read-only share key does not include 'canvases' scope")
        from .mcp_server import _readonly_get_canvas
        res = _readonly_get_canvas(con, key_rec, canvas_id=canvas_id)
        if res.get("error"):
            raise HTTPException(404, res["error"])
        return res, True, (request.query_params.get("token") or "").strip()
    from .db import resolve_canvas_content
    row = con.execute(
        "SELECT id, chat_id, title, content, type, file_path, workspace, updated FROM canvases WHERE id = ?",
        (canvas_id,),
    ).fetchone()
    if not row:
        raise HTTPException(404, f"Canvas not found: {canvas_id}")
    out_cv = dict(row)
    out_cv["content"] = resolve_canvas_content(out_cv.get("file_path"), out_cv.get("content"))
    return out_cv, False, ""



@app.get("/control-panel")
def control_panel_page():
    from .app_harness import render_control_panel_html
    return HTMLResponse(content=render_control_panel_html())


@app.get("/api/control-panel/status")
def api_control_panel_status(request: Request, con=Depends(get_con)):
    from .app_harness import get_canvas_activity, get_open_viewer_ids, list_hosted_canvases
    base, is_tunnel, base_src = _resolve_public_base_url(request)
    chats_cnt = con.execute("SELECT COUNT(*) FROM chats").fetchone()[0]
    canvases_total_cnt = con.execute("SELECT COUNT(*) FROM canvases").fetchone()[0]
    indexed_files_cnt = con.execute("SELECT COUNT(*) FROM canvases WHERE chat_id LIKE 'local-canvases-%'").fetchone()[0]
    canvases_cnt = canvases_total_cnt - indexed_files_cnt
    recent = list_hosted_canvases(con, limit=40)
    from .sync_status import ensure_sync_columns, list_unsynced_chats
    ensure_sync_columns(con)
    recent_chats = [
        {
            "id": str(r[0] or ""),
            "title": str(r[1] or r[0] or "Untitled Chat"),
            "source": str(r[2] or ""),
            "updated": str(r[3] or ""),
            "url": str(r[4] or ""),
            "sync_status": str(r[5] or "synced"),
            "turn_count": int(r[6] or 0),
        }
        for r in con.execute(
            "SELECT id, title, source, updated, url, COALESCE(sync_status, 'synced'), COALESCE(n_msgs, 0) AS turn_count "
            "FROM chats ORDER BY updated DESC LIMIT 40"
        ).fetchall()
    ]
    unsynced_chats = list_unsynced_chats(con, limit=30)
    latest_evt, activity = get_canvas_activity(limit=20)
    open_viewers = get_open_viewer_ids()
    storage_summary = {}
    try:
        from .media_store import compute_storage_stats
        st = compute_storage_stats(con, max_age_s=30.0)
        storage_summary = {
            "total_human": st.get("total_human", "0 B"),
            "total_bytes": st.get("total_bytes", 0),
            "media_files": (st.get("buckets", {}).get("media_images") or {}).get("files", 0),
            "media_human": (st.get("buckets", {}).get("media_images") or {}).get("human", "0 B"),
        }
    except Exception:
        pass
    is_local_req = False
    try:
        chost = (request.client.host if request.client else "").strip().lower()
        host_hdr = (request.headers.get("host") or "").strip().lower().split(":", 1)[0]
        fwd_hdr = (
            request.headers.get("cf-connecting-ip")
            or request.headers.get("x-forwarded-for")
            or request.headers.get("x-real-ip")
            or request.headers.get("x-forwarded-host")
            or request.headers.get("x-forwarded-proto")
            or request.headers.get("via")
            or request.headers.get("forwarded")
        )
        sec_fetch = (request.headers.get("sec-fetch-site") or "").strip().lower()
        origin_hdr = (request.headers.get("origin") or "").strip()
        origin_ok = True
        if origin_hdr:
            origin_host = (urllib.parse.urlparse(origin_hdr).hostname or "").strip().lower()
            origin_ok = origin_host in _LOCAL_HOSTNAMES
        is_local_req = (
            chost in _LOCAL_HOSTNAMES
            and (host_hdr in _LOCAL_HOSTNAMES or (not host_hdr and chost == "testclient"))
            and not fwd_hdr
            and sec_fetch != "cross-site"
            and origin_ok
        )
    except Exception:
        is_local_req = False
    return {
        "ok": True,
        "port": 8767,
        "storage": storage_summary,
        "public_base_url": base,
        "tunnel_detected": is_tunnel,
        "base_url_source": base_src,
        "api_token": API_TOKEN if is_local_req else "",
        "allowed_extension_ids": _get_allowed_extension_ids() if is_local_req else [],
        "unpinned_extension_ids": _get_unpinned_extension_ids() if is_local_req else [],
        "counts": {
            "chats": chats_cnt,
            "canvases": canvases_cnt,
            "indexed_files": indexed_files_cnt,
            "canvases_total": canvases_total_cnt,
            "html_apps": sum(1 for x in recent if x["type"] == "html"),
            "markdown_docs": sum(1 for x in recent if x["type"] == "markdown"),
        },
        "active_event": latest_evt,
        "activity": activity,
        "open_viewers": open_viewers,
        "unsynced_count": len(unsynced_chats),
        "unsynced_chats": unsynced_chats,
        "recent_canvases": recent,
        "recent_chats": recent_chats,
    }


@app.get("/api/sync/unsynced")
def api_sync_unsynced(limit: int = 50, con=Depends(get_con)):
    from .sync_status import list_unsynced_chats
    items = list_unsynced_chats(con, limit=limit)
    return {"ok": True, "count": len(items), "chats": items}


@app.post("/api/sync/check")
def api_sync_check(body: dict = Body(default={}), con=Depends(get_con)):
    from .sync_status import check_chat_sync
    return check_chat_sync(
        con,
        chat_id=str(body.get("chat_id") or ""),
        title=str(body.get("title") or ""),
        last_turn_snippet=str(body.get("last_turn_snippet") or ""),
        source=str(body.get("source") or "gemini"),
        url=str(body.get("url") or ""),
        device=str(body.get("device") or "remote"),
        auto_flag=bool(body.get("auto_flag", True)),
    )


@app.post("/api/sync/push")
def api_sync_push(body: dict = Body(default={}), con=Depends(get_con)):
    from .sync_status import push_chat_snapshot
    return push_chat_snapshot(
        con,
        title=str(body.get("title") or ""),
        messages=body.get("messages") if isinstance(body.get("messages"), list) else None,
        summary=str(body.get("summary") or ""),
        chat_id=str(body.get("chat_id") or ""),
        source=str(body.get("source") or "gemini"),
        url=str(body.get("url") or ""),
        device=str(body.get("device") or "mobile"),
    )


_OPTIONAL_DEPS: dict[str, dict[str, str]] = {
    "pystray": {
        "pip": "pystray",
        "module": "pystray",
        "label": "System Tray Icon",
        "desc": "Adds Chat Context to the Windows notification tray overflow menu.",
    },
    "pywebview": {
        "pip": "pywebview",
        "module": "webview",
        "label": "Native WebView2 Window",
        "desc": "Enables the standalone WebView2 desktop window mode.",
    },
}


@app.get("/api/reviews/modes")
def api_get_review_modes():
    """Return approval mode ('auto' or 'review') for memory, board, file, and canvas writes."""
    from .db import get_all_write_modes
    return {"ok": True, "modes": get_all_write_modes()}


@app.post("/api/reviews/modes")
def api_set_review_mode(body: dict = Body(default={})):
    """Update approval mode for one scope ('memory', 'board', 'file', 'canvas')."""
    from .db import WRITE_MODE_SCOPES, get_all_write_modes, set_write_mode
    scope = str(body.get("scope") or "").strip().lower()
    mode = str(body.get("mode") or "").strip().lower()
    if scope not in WRITE_MODE_SCOPES:
        raise HTTPException(status_code=400, detail=f"scope must be one of {list(WRITE_MODE_SCOPES)}")
    if mode not in ("auto", "review"):
        raise HTTPException(status_code=400, detail="mode must be 'auto' or 'review'")
    saved = set_write_mode(scope, mode)
    return {"ok": True, "scope": scope, "mode": saved, "modes": get_all_write_modes()}


@app.get("/api/memory/write-mode")
def api_get_memory_write_mode():
    """Return current AI memory write mode ('auto' or 'review')."""
    from .db import get_memory_write_mode
    return {"ok": True, "mode": get_memory_write_mode()}


@app.post("/api/memory/write-mode")
def api_set_memory_write_mode(body: dict = Body(default={})):
    """Set AI memory write mode ('auto' commits immediately, 'review' stages in queue)."""
    from .db import set_memory_write_mode
    mode = str(body.get("mode") or "").strip().lower()
    if mode not in ("auto", "review"):
        raise HTTPException(status_code=400, detail="mode must be 'auto' or 'review'")
    saved = set_memory_write_mode(mode)
    return {"ok": True, "mode": saved}


@app.get("/api/memory/pending")
def api_list_pending_memory_writes(con=Depends(get_con)):
    """List AI memory writes awaiting human approval, with unified diff vs existing note."""
    from .db import ensure_pending_memory_writes_schema
    from .diff_merge import compute_unified_diff
    ensure_pending_memory_writes_schema(con)
    rows = con.execute(
        "SELECT id, title, content, tags, category, entity_key, workspace, status, created FROM pending_memory_writes WHERE status='pending' ORDER BY id DESC LIMIT 200"
    ).fetchall()
    items = []
    for r in rows:
        d = dict(r)
        existing = None
        ek = (d.get("entity_key") or "").strip()
        ws = (d.get("workspace") or "default").strip() or "default"
        try:
            if ek:
                existing = con.execute(
                    "SELECT id, title, content FROM memory_notes WHERE entity_key=? AND COALESCE(status,'active')='active' ORDER BY id DESC LIMIT 1",
                    (ek,),
                ).fetchone()
            if existing is None and d.get("title"):
                existing = con.execute(
                    "SELECT id, title, content FROM memory_notes WHERE lower(title)=lower(?) AND COALESCE(workspace,'default')=? AND COALESCE(status,'active')='active' ORDER BY id DESC LIMIT 1",
                    (d["title"], ws),
                ).fetchone()
        except Exception:
            existing = None
        old_text = str(existing["content"] or "") if existing else ""
        new_text = str(d.get("content") or "")
        diff = compute_unified_diff(
            old_text,
            new_text,
            from_label=f"existing#{existing['id']}" if existing else "/dev/null (new note)",
            to_label=f"pending#{d['id']}",
        )
        d["is_update"] = existing is not None
        d["existing_id"] = int(existing["id"]) if existing else None
        d["added_lines"] = diff["added_lines"]
        d["removed_lines"] = diff["removed_lines"]
        d["unified_diff"] = diff["unified_diff"]
        items.append(d)
    return {"ok": True, "items": items}


@app.post("/api/memory/pending/{pending_id}/approve")
def api_approve_pending_memory_write(pending_id: int, con=Depends(get_con)):
    """Approve and commit a staged AI memory write into memory_notes."""
    import json
    from datetime import datetime, timezone
    from .db import ensure_pending_memory_writes_schema
    from .mcp_server import _call_tool
    ensure_pending_memory_writes_schema(con)
    row = con.execute(
        "SELECT id, payload_json FROM pending_memory_writes WHERE id=? AND status='pending'",
        (pending_id,),
    ).fetchone()
    # Release any implicit transaction on this request connection BEFORE _call_tool
    # opens its own connection and executes BEGIN IMMEDIATE (prevents self-deadlock!).
    con.commit()
    if not row:
        raise HTTPException(status_code=404, detail="Pending write not found or already reviewed")
    payload = json.loads(row["payload_json"] or "{}")
    payload["_approved"] = True
    res = _call_tool("save_memory_note", payload)
    if isinstance(res, dict) and res.get("error"):
        return {"ok": False, "pending_id": pending_id, "error": res["error"]}
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    con.execute("UPDATE pending_memory_writes SET status='approved', reviewed_at=? WHERE id=?", (now, pending_id))
    con.commit()
    return {"ok": True, "pending_id": pending_id, "result": res}


@app.post("/api/memory/pending/approve-all")
def api_approve_all_pending_memory_writes(con=Depends(get_con)):
    """Approve and commit all pending AI memory writes."""
    import json
    from datetime import datetime, timezone
    from .db import ensure_pending_memory_writes_schema
    from .mcp_server import _call_tool
    ensure_pending_memory_writes_schema(con)
    rows = con.execute(
        "SELECT id, payload_json FROM pending_memory_writes WHERE status='pending' ORDER BY id ASC"
    ).fetchall()
    # Release any implicit transaction before _call_tool opens its own writer connection!
    con.commit()
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    approved = 0
    errors = []
    for row in rows:
        try:
            payload = json.loads(row["payload_json"] or "{}")
            payload["_approved"] = True
            res = _call_tool("save_memory_note", payload)
            if isinstance(res, dict) and res.get("error"):
                errors.append({"id": int(row["id"]), "error": res["error"]})
                continue
            con.execute("UPDATE pending_memory_writes SET status='approved', reviewed_at=? WHERE id=?", (now, int(row["id"])))
            con.commit()
            approved += 1
        except Exception as exc:
            errors.append({"id": int(row["id"]), "error": str(exc)})
            try:
                con.rollback()
            except Exception:
                pass
    return {"ok": True, "approved": approved, "errors": errors}


@app.post("/api/memory/pending/reject-all")
def api_reject_all_pending_memory_writes(con=Depends(get_con)):
    """Reject all pending AI memory writes without committing them."""
    from datetime import datetime, timezone
    from .db import ensure_pending_memory_writes_schema
    ensure_pending_memory_writes_schema(con)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    cur = con.execute(
        "UPDATE pending_memory_writes SET status='rejected', reviewed_at=? WHERE status='pending'",
        (now,),
    )
    con.commit()
    return {"ok": True, "rejected": int(cur.rowcount or 0)}


@app.post("/api/memory/pending/{pending_id}/reject")
def api_reject_pending_memory_write(pending_id: int, con=Depends(get_con)):
    """Reject a staged AI memory write without committing it."""
    from datetime import datetime, timezone
    from .db import ensure_pending_memory_writes_schema
    ensure_pending_memory_writes_schema(con)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    cur = con.execute(
        "UPDATE pending_memory_writes SET status='rejected', reviewed_at=? WHERE id=? AND status='pending'",
        (now, pending_id),
    )
    con.commit()
    if cur.rowcount == 0:
        raise HTTPException(status_code=404, detail="Pending write not found or already reviewed")
    return {"ok": True, "pending_id": pending_id, "status": "rejected"}


@app.get("/api/staged-edits")
def api_list_staged_edits(path: str = "", agent_id: str = ""):
    """List pending/conflicted staged local file edits from self_dev."""
    from .self_dev import list_staged_edits
    return list_staged_edits(path=path or None, agent_id=agent_id or None)


@app.post("/api/staged-edits/{staged_id}/apply")
def api_apply_staged_edit(staged_id: str):
    """Apply a staged local file edit by its staged_id."""
    from .self_dev import apply_staged_edit
    return apply_staged_edit(staged_id=staged_id)


@app.post("/api/staged-edits/{staged_id}/drop")
def api_drop_staged_edit(staged_id: str):
    """Discard a staged local file edit by its staged_id."""
    from .self_dev import drop_staged_edit
    return drop_staged_edit(staged_id=staged_id)


@app.get("/api/system/optional-deps")
def api_get_optional_deps():
    """Return install status for allowlisted optional desktop dependencies."""
    import importlib.util
    items = []
    for key, meta in _OPTIONAL_DEPS.items():
        installed = importlib.util.find_spec(meta["module"]) is not None
        items.append({
            "id": key,
            "pip": meta["pip"],
            "label": meta["label"],
            "desc": meta["desc"],
            "installed": installed,
        })
    return {"ok": True, "deps": items}


@app.post("/api/system/optional-deps/install")
def api_install_optional_dep(body: dict = Body(default={})):
    """Install one allowlisted optional desktop dependency into the active venv."""
    import importlib
    import subprocess
    import sys

    key = str(body.get("id") or "").strip().lower()
    meta = _OPTIONAL_DEPS.get(key)
    if not meta:
        raise HTTPException(status_code=400, detail=f"Unknown optional dependency: {key}")
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "pip", "install", meta["pip"]],
            capture_output=True,
            text=True,
            timeout=120,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
        )
        ok = proc.returncode == 0
        importlib.invalidate_caches()
        if not ok:
            return {
                "ok": False,
                "id": key,
                "error": (proc.stderr or proc.stdout or "pip install failed")[-600:],
            }
        return {"ok": True, "id": key, "label": meta["label"], "installed": True}
    except Exception as exc:
        return {"ok": False, "id": key, "error": str(exc)}


@app.get("/api/ui/window-mode")
def api_get_ui_window_mode():
    """Return the configured desktop UI window mode from config.json."""
    import json
    from .control_panel import _UI_WINDOW_MODES, get_ui_window_mode
    root_dir = Path(__file__).resolve().parent.parent
    mode = get_ui_window_mode(root_dir)
    return {
        "ok": True,
        "mode": mode,
        "modes": [{"id": k, "label": v} for k, v in _UI_WINDOW_MODES.items()],
    }


@app.post("/api/ui/window-mode")
def api_set_ui_window_mode(body: dict = Body(default={})):
    """Save ui_window_mode to config.json and optionally switch the live Main Workspace window."""
    import json
    from .control_panel import _UI_WINDOW_MODES, set_ui_window_mode
    root_dir = Path(__file__).resolve().parent.parent
    mode = str(body.get("mode") or "").strip().lower()
    if mode not in _UI_WINDOW_MODES:
        raise HTTPException(status_code=400, detail=f"Invalid mode: {mode}")
    saved = set_ui_window_mode(root_dir, mode)
    relaunch = bool(body.get("relaunch", False))
    if relaunch:
        cmd_path = root_dir / "data" / "supervisor_cmd.json"
        cmd_path.parent.mkdir(parents=True, exist_ok=True)
        cmd_path.write_text(
            json.dumps({"action": "relaunch_workspace", "mode": saved, "ts": time.time()}, indent=2),
            encoding="utf-8",
        )
    return {
        "ok": True,
        "mode": saved,
        "label": _UI_WINDOW_MODES[saved],
        "relaunched": relaunch,
    }


@app.post("/api/control-panel/action")
def api_control_panel_action(body: dict = Body(default={})):
    """Bridge Web Harness Control Panel buttons to the native supervisor & self-dev ops."""
    import json
    from .self_dev import (
        git_checkpoint,
        git_revert_last_checkpoint,
        load_dev_settings,
        save_dev_settings,
    )
    action = str(body.get("action") or "").strip().lower()
    if action == "git_checkpoint":
        return git_checkpoint(message=str(body.get("message") or "Manual checkpoint from Web Control Panel"))
    if action == "git_revert":
        return git_revert_last_checkpoint()
    if action == "get_dev_settings":
        return {"ok": True, "settings": load_dev_settings()}
    if action == "save_dev_settings":
        return {"ok": True, "settings": save_dev_settings(body.get("settings") or {})}
    if action == "show_console":
        root_dir = Path(__file__).resolve().parent.parent
        pid_path = root_dir / "data" / "control_panel.pid"
        pid_alive = False
        if pid_path.is_file():
            try:
                cp_pid = int(pid_path.read_text(encoding="utf-8").strip())
                if cp_pid > 0:
                    if os.name == "nt":
                        import subprocess
                        out = subprocess.check_output(
                            ["tasklist", "/FI", f"PID eq {cp_pid}", "/NH"],
                            text=True,
                            errors="ignore",
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                        )
                        pid_alive = str(cp_pid) in out and "no tasks" not in out.lower()
                    else:
                        os.kill(cp_pid, 0)
                        pid_alive = True
            except Exception:
                pid_alive = False
        if pid_alive:
            cmd_path = root_dir / "data" / "supervisor_cmd.json"
            cmd_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {"action": action, "ts": time.time(), "reason": str(body.get("reason") or "web_control_panel")}
            cmd_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            return {"ok": True, "queued": action}
        import subprocess
        import sys
        pyw = root_dir / ".venv" / "Scripts" / "pythonw.exe"
        exe = str(pyw) if pyw.is_file() else sys.executable
        kwargs: dict = {
            "cwd": str(root_dir),
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
        }
        if os.name == "nt":
            kwargs["creationflags"] = (
                getattr(subprocess, "CREATE_NO_WINDOW", 0)
                | getattr(subprocess, "DETACHED_PROCESS", 0)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            )
        else:
            kwargs["start_new_session"] = True
        subprocess.Popen([exe, "-m", "ctx.control_panel", "--console", "--no-autostart"], **kwargs)
        return {"ok": True, "spawned": True}
    if action in (
        "start_server",
        "restart_server",
        "stop_server",
        "start_ngrok",
        "restart_ngrok",
        "stop_ngrok",
        "shutdown_all",
    ):
        cmd_path = Path(__file__).resolve().parent.parent / "data" / "supervisor_cmd.json"
        cmd_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"action": action, "ts": time.time(), "reason": str(body.get("reason") or "web_control_panel")}
        cmd_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return {"ok": True, "queued": action}
    raise HTTPException(400, f"Unknown control panel action: {action}")



# ── Media Harvesting, Storage Settings, Size Stats & Converter ──────────────

@app.get("/media")
def media_manager_page():
    from .media_store import render_media_manager_html
    return HTMLResponse(content=render_media_manager_html())


@app.get("/api/storage/stats")
def api_storage_stats(con=Depends(get_con)):
    from .media_store import compute_storage_stats
    return compute_storage_stats(con)


@app.get("/api/storage/settings")
def api_get_storage_settings():
    from .media_store import load_storage_settings
    return {"ok": True, "settings": load_storage_settings()}


@app.post("/api/storage/settings")
def api_save_storage_settings(body: dict = Body(default={})):
    from .media_store import save_storage_settings
    return {"ok": True, "settings": save_storage_settings(body)}


@app.get("/api/media")
def api_list_media(chat_id: str = "", role: str = "", limit: int = 120, con=Depends(get_con)):
    from .media_store import list_media_assets
    items = list_media_assets(con, chat_id=chat_id, role=role, limit=limit)
    return {"ok": True, "count": len(items), "items": items}


@app.post("/api/media/upload")
def api_upload_media(body: dict = Body(default={}), con=Depends(get_con)):
    import base64
    from .media_store import load_storage_settings, save_media_asset
    raw_b64 = str(body.get("data_b64") or "").strip()
    if not raw_b64:
        raise HTTPException(400, "data_b64 is required")
    if "," in raw_b64 and raw_b64.startswith("data:"):
        raw_b64 = raw_b64.split(",", 1)[1]
    try:
        max_mb = max(1, min(100, int(load_storage_settings().get("max_image_mb", 15))))
    except (TypeError, ValueError):
        max_mb = 15
    max_b64_len = (max_mb * 1024 * 1024 * 4 // 3) + 1024
    if len(raw_b64) > max_b64_len * 2:
        raise HTTPException(413, f"Image payload exceeds max_image_mb limit ({max_mb} MB)")
    raw_b64 = "".join(raw_b64.split())
    if len(raw_b64) > max_b64_len:
        raise HTTPException(413, f"Image payload exceeds max_image_mb limit ({max_mb} MB)")
    try:
        raw_bytes = base64.b64decode(raw_b64, validate=True)
    except Exception as exc:
        raise HTTPException(400, f"Invalid base64 image data: {exc}")
    res = save_media_asset(
        con,
        raw_bytes=raw_bytes,
        chat_id=str(body.get("chat_id") or ""),
        role=str(body.get("role") or "unknown"),
        source_url=str(body.get("source_url") or ""),
        mime_hint=str(body.get("mime_type") or ""),
        filename_hint=str(body.get("filename") or ""),
        alt_text=str(body.get("alt_text") or ""),
        workspace=str(body.get("workspace") or "default"),
    )
    if not res.get("ok") and not res.get("skipped"):
        raise HTTPException(400, res.get("error") or "Failed to save media")
    return res


@app.get("/api/media/{media_id}/file")
def api_get_media_file(
    media_id: str,
    fmt: str = "",
    quality: int = 85,
    download: int = 0,
    con=Depends(get_con),
):
    from .media_store import _data_dir, convert_image_bytes, ensure_media_schema
    ensure_media_schema(con)
    row = con.execute("SELECT * FROM media_assets WHERE id = ?", (media_id,)).fetchone()
    if not row:
        raise HTTPException(404, f"Media not found: {media_id}")
    data_root = _data_dir().resolve()
    fp = (data_root / row["rel_path"]).resolve()
    if not fp.is_relative_to(data_root) or not fp.is_file():
        raise HTTPException(404, "Media file missing on disk")
    raw = fp.read_bytes()
    mime = row["mime_type"]
    ext = row["ext"]
    if fmt and fmt.strip().lower() not in ("", "original"):
        try:
            raw, mime, ext = convert_image_bytes(raw, fmt, quality=quality)
        except Exception as exc:
            raise HTTPException(400, str(exc))
    headers = {"X-Content-Type-Options": "nosniff"}
    safe_fname = re.sub(r"[^A-Za-z0-9._-]+", "_", f"{media_id}{ext}") or "media.bin"
    mime_l = str(mime or "").lower()
    is_active_media = ("svg" in mime_l) or ("html" in mime_l) or ("xml" in mime_l)
    if is_active_media:
        headers["Content-Security-Policy"] = "sandbox"
        headers["Content-Disposition"] = f'attachment; filename="{safe_fname}"'
    elif download:
        headers["Content-Disposition"] = f'attachment; filename="{safe_fname}"'
    return Response(content=raw, media_type=mime, headers=headers)


@app.post("/api/media/convert")
def api_convert_media(body: dict = Body(default={}), con=Depends(get_con)):
    from .media_store import convert_stored_media
    res = convert_stored_media(
        con,
        media_id=str(body.get("media_id") or "all"),
        target_format=str(body.get("target_format") or "webp"),
        quality=_parse_int(body.get("quality"), 85, min_val=1, max_val=100, name="quality"),
    )
    if not res.get("ok"):
        raise HTTPException(400, res.get("error") or "Conversion failed")
    return res


@app.delete("/api/media/{media_id}")
def api_delete_media(media_id: str, con=Depends(get_con)):
    from .media_store import delete_media_asset
    if not delete_media_asset(con, media_id):
        raise HTTPException(404, f"Media not found: {media_id}")
    return {"ok": True, "id": media_id, "deleted": True}


@app.post("/api/media/prune")
def api_prune_media(con=Depends(get_con)):
    from .media_store import prune_all_media
    return prune_all_media(con)


@app.get("/apps")
def apps_launcher_page():
    from .app_harness import render_apps_launcher_html
    return HTMLResponse(content=render_apps_launcher_html())


@app.get("/api/apps")
def api_list_hosted_apps(
    q: str = "",
    type: str = "",
    workspace: Optional[str] = None,
    limit: int = 120,
    con=Depends(get_con),
):
    from .app_harness import list_hosted_canvases
    items = list_hosted_canvases(con, query=q, artifact_type=type, workspace=workspace, limit=limit)
    return {"ok": True, "count": len(items), "items": items}


@app.post("/api/apps/save")
def api_save_hosted_app(body: dict = Body(default={}), con=Depends(get_con)):
    from .app_harness import save_hosted_canvas
    res = save_hosted_canvas(
        con,
        title=str(body.get("title") or ""),
        content=body.get("content"),
        canvas_id=str(body.get("canvas_id") or ""),
        artifact_type=str(body.get("artifact_type") or body.get("type") or ""),
        chat_id=str(body.get("chat_id") or ""),
        workspace=str(body.get("workspace") or "default"),
        project_name=str(body.get("project_name") or ""),
        tags=body.get("tags"),
        summary=str(body.get("summary") or ""),
        expected_doc_hash=str(body.get("expected_doc_hash") or ""),
        base_version_num=_parse_int(body.get("base_version"), 0, min_val=0, name="base_version"),
    )
    if res.get("error"):
        raise HTTPException(409 if res.get("conflict") else 400, res["error"])
    return res


@app.get("/app/{canvas_id}")
def app_harness_view(canvas_id: str, request: Request, con=Depends(get_con)):
    from .app_harness import render_app_harness_html, touch_canvas_viewer
    canvas, readonly, ro_tok = _load_canvas_for_harness(canvas_id, request, con)
    touch_canvas_viewer(canvas["id"])
    source_chat = None
    sc_id = str(canvas.get("chat_id") or "").strip()
    if sc_id:
        row = con.execute("SELECT id, title, url, source FROM chats WHERE id = ? LIMIT 1", (sc_id,)).fetchone()
        if row:
            source_chat = dict(row)
    return HTMLResponse(
        content=render_app_harness_html(canvas, readonly=readonly, ro_token=ro_tok, source_chat=source_chat),
        headers={"Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff"},
    )


@app.get("/app/{canvas_id}/raw")
def app_harness_raw(canvas_id: str, request: Request, flash_line: int = 0, flash_text: str = "", con=Depends(get_con)):
    from .app_harness import detect_artifact_type, mime_for_canvas
    canvas, _readonly, _ro_tok = _load_canvas_for_harness(canvas_id, request, con)
    body = str(canvas.get("content") or "")
    atype = detect_artifact_type(body, str(canvas.get("title") or ""), str(canvas.get("type") or ""))
    if atype == "html" and (flash_line > 0 or (flash_text or "").strip()):
        total_lines = max(1, body.count("\n") + 1)
        fl_json = (
            json.dumps({"line": int(flash_line or 0), "total": total_lines, "text": (flash_text or "").strip()[:120]})
            .replace("</", "<\\/")
            .replace("<!--", "<\\!--")
        )
        inject = (
            "<style>@keyframes _ccFlash{0%{outline:2px solid #38bdf8;background-color:rgba(56,189,248,0.28);}"
            "100%{outline:2px solid transparent;background-color:transparent;}}"
            "._cc-flash{animation:_ccFlash 1.8s ease-out;}</style>"
            f"<script>(function(){{var h={fl_json};function run(){{var target=null;"
            "if(h.text){var needle=h.text.toLowerCase();var els=document.querySelectorAll('h1,h2,h3,h4,h5,h6,p,li,blockquote,pre,tr,section,article,div,span');"
            "var bestLen=1e9;for(var i=0;i<els.length;i++){var el=els[i];if(el.closest('script,style'))continue;"
            "var t=(el.textContent||'').replace(/\\s+/g,' ').trim().toLowerCase();"
            "if(t.indexOf(needle)!==-1&&t.length<bestLen){target=el;bestLen=t.length;}}}"
            "if(target){target.scrollIntoView({behavior:'smooth',block:'center'});target.classList.add('_cc-flash');"
            "setTimeout(function(){target.classList.remove('_cc-flash');},1900);}"
            "else if(h.line>0){var ratio=Math.max(0,Math.min(1,(h.line-1)/Math.max(1,h.total)));"
            "var y=Math.max(0,Math.round(ratio*document.documentElement.scrollHeight-window.innerHeight*0.35));"
            "window.scrollTo({top:y,behavior:'smooth'});}}"
            "if(document.readyState==='loading'){document.addEventListener('DOMContentLoaded',function(){setTimeout(run,80);});}"
            "else{setTimeout(run,80);}}})();</script>"
        )
        low_body = body.lower()
        idx_close = low_body.rfind("</body>")
        if idx_close >= 0:
            body = body[:idx_close] + inject + body[idx_close:]
        else:
            body = body + inject
    return Response(
        content=body,
        media_type=mime_for_canvas(atype),
        headers={
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "sandbox allow-scripts allow-forms allow-modals allow-popups allow-downloads",
        },
    )


@app.get("/api/app/{canvas_id}/meta")
def api_app_harness_meta(canvas_id: str, request: Request, con=Depends(get_con)):
    from .app_harness import _cv_versions_table, compute_content_hash, detect_artifact_type, ensure_canvas_versions_schema, get_canvas_spotlight, touch_canvas_viewer
    canvas, readonly, _ro_tok = _load_canvas_for_harness(canvas_id, request, con)
    touch_canvas_viewer(canvas["id"])
    body = str(canvas.get("content") or "")
    atype = detect_artifact_type(body, str(canvas.get("title") or ""), str(canvas.get("type") or ""))
    ensure_canvas_versions_schema(con)
    tbl = _cv_versions_table(con)
    vrow = con.execute(
        f"SELECT COUNT(*), COALESCE(MAX(version_num), 0) FROM {tbl} WHERE canvas_id = ?",
        (canvas["id"],),
    ).fetchone()
    v_count = int(vrow[0] or 0) if vrow else 0
    v_latest = int(vrow[1] or 0) if vrow else 0
    return {
        "id": canvas["id"],
        "title": canvas.get("title") or canvas["id"],
        "type": atype,
        "updated": canvas.get("updated") or "",
        "content_hash": compute_content_hash(body),
        "char_count": len(body),
        "line_count": body.count("\n") + (1 if body else 0),
        "readonly": readonly,
        "version_count": v_count,
        "latest_version": v_latest,
        "spotlight": get_canvas_spotlight(canvas["id"]),
    }


@app.get("/api/app/{canvas_id}/versions")
def api_app_harness_versions(canvas_id: str, request: Request, limit: int = 50, con=Depends(get_con)):
    from .app_harness import list_canvas_versions
    canvas, readonly, _ro_tok = _load_canvas_for_harness(canvas_id, request, con)
    vers = list_canvas_versions(con, canvas["id"], limit=max(1, min(200, int(limit))))
    return {"ok": True, "canvas_id": canvas["id"], "readonly": readonly, "versions": vers}


@app.get("/api/app/{canvas_id}/diff")
def api_app_harness_diff(
    canvas_id: str,
    request: Request,
    from_v: int = 0,
    to_v: int = 0,
    con=Depends(get_con),
):
    """Return a unified diff (.patch) between any two canvas versions (defaults to prev -> latest)."""
    from .app_harness import _cv_versions_table, ensure_canvas_versions_schema, list_canvas_versions
    from .diff_merge import compute_unified_diff

    canvas, _ro, _ro_tok = _load_canvas_for_harness(canvas_id, request, con)
    cid = canvas["id"]
    ensure_canvas_versions_schema(con)
    tbl = _cv_versions_table(con)
    vers = list_canvas_versions(con, cid, limit=100)
    if not vers:
        return {"ok": True, "canvas_id": cid, "has_changes": False, "unified_diff": "", "versions": []}

    def _ver_text(vnum: int) -> tuple[str, str]:
        row = con.execute(
            f"SELECT content, content_hash FROM {tbl} WHERE canvas_id=? AND version_num=? LIMIT 1",
            (cid, vnum),
        ).fetchone()
        if not row:
            return "", ""
        return str(row["content"] or ""), str(row["content_hash"] or "")

    eff_to = int(to_v) if to_v else int(vers[0]["version_num"])
    if from_v:
        eff_from = int(from_v)
    elif len(vers) >= 2:
        eff_from = int(vers[1]["version_num"])
    else:
        eff_from = eff_to

    old_text, old_hash = _ver_text(eff_from)
    new_text, new_hash = _ver_text(eff_to)
    diff = compute_unified_diff(
        old_text,
        new_text,
        from_label=f"{cid}@v{eff_from} ({old_hash[:8]})",
        to_label=f"{cid}@v{eff_to} ({new_hash[:8]})",
    )
    return {
        "ok": True,
        "canvas_id": cid,
        "from_v": eff_from,
        "to_v": eff_to,
        "from_hash": old_hash,
        "to_hash": new_hash,
        **diff,
    }


@app.post("/api/app/{canvas_id}/merge")
def api_app_harness_merge(canvas_id: str, request: Request, body: dict = Body(default={}), con=Depends(get_con)):
    """Run a 3-way merge (base, ours=current, theirs=incoming) for a canvas."""
    from .app_harness import _cv_versions_table, ensure_canvas_versions_schema
    from .diff_merge import three_way_merge

    canvas, _ro, _ro_tok = _load_canvas_for_harness(canvas_id, request, con)
    cid = canvas["id"]
    ensure_canvas_versions_schema(con)
    tbl = _cv_versions_table(con)

    ours_text = str(canvas.get("content") or "")
    theirs_text = str(body.get("theirs_content") if "theirs_content" in body else body.get("incoming_content") or "")
    if "base_content" in body:
        base_text = str(body.get("base_content") or "")
    elif body.get("base_version"):
        brow = con.execute(
            f"SELECT content FROM {tbl} WHERE canvas_id=? AND version_num=? LIMIT 1",
            (cid, int(body["base_version"])),
        ).fetchone()
        base_text = str(brow["content"] or "") if brow else ours_text
    else:
        base_text = ours_text

    res = three_way_merge(
        base_text,
        ours_text,
        theirs_text,
        ours_label=f"ours ({cid})",
        theirs_label=str(body.get("theirs_label") or "theirs (incoming)"),
    )
    return {"ok": True, "canvas_id": cid, "current_hash": canvas.get("content_hash", ""), **res}


@app.post("/api/app/{canvas_id}/restore/{version_num}")
def api_app_harness_restore(canvas_id: str, version_num: int, con=Depends(get_con)):
    from .app_harness import restore_canvas_version
    res = restore_canvas_version(con, canvas_id, int(version_num))
    if res.get("error"):
        raise HTTPException(404, res["error"])
    return res


@app.post("/api/app/{canvas_id}/fork/{version_num}")
def api_app_harness_fork(canvas_id: str, version_num: int, body: dict = Body(default={}), con=Depends(get_con)):
    from .app_harness import fork_canvas_version
    new_title = str((body or {}).get("title") or "").strip()
    res = fork_canvas_version(con, canvas_id, int(version_num), new_title=new_title)
    if res.get("error"):
        raise HTTPException(404, res["error"])
    return res


@app.post("/api/app/{canvas_id}/open-popup")
def api_app_harness_open_popup(canvas_id: str, request: Request, con=Depends(get_con)):
    """Open a Canvas /app/<id> URL in a standalone native popup window (local-only)."""
    from urllib.parse import quote
    client_host = request.client.host if request.client else ""
    forwarded = (
        request.headers.get("cf-connecting-ip")
        or request.headers.get("x-forwarded-for")
        or request.headers.get("x-real-ip")
        or request.headers.get("x-forwarded-host")
        or request.headers.get("x-forwarded-proto")
        or request.headers.get("via")
        or request.headers.get("forwarded")
    )
    is_local = client_host in ("127.0.0.1", "::1", "testclient") and not forwarded
    if not is_local:
        raise HTTPException(403, "Popup launcher is local-only")
    row = con.execute("SELECT id, title FROM canvases WHERE id = ?", (canvas_id,)).fetchone()
    if not row:
        raise HTTPException(404, f"Canvas not found: {canvas_id}")
    title = str(row["title"] or row["id"] or "Chat Context")
    port = request.url.port or 8767
    url = f"http://127.0.0.1:{port}/app/{quote(str(row['id']), safe='')}"
    try:
        from .control_panel import open_app_popup
        open_app_popup(url, title=title)
        return {"ok": True, "url": url, "title": title}
    except Exception as exc:
        return {"ok": False, "url": url, "error": str(exc)}


@app.post("/api/app/{canvas_id}/focus")
def api_app_harness_focus(canvas_id: str, body: dict = Body(default={}), con=Depends(get_con)):
    """Focus/open a specific canvas window and scroll/highlight a target line, range, list of lines, or query."""
    from .app_harness import focus_canvas_spotlight
    raw_lines = body.get("lines")
    lines_list = [int(x) for x in raw_lines if isinstance(x, (int, str)) and str(x).isdigit()] if isinstance(raw_lines, list) else None
    res = focus_canvas_spotlight(
        con,
        canvas_id,
        line=_parse_int(body.get("line"), 0, min_val=0, name="line"),
        end_line=_parse_int(body.get("end_line"), 0, min_val=0, name="end_line"),
        lines=lines_list,
        query=str(body.get("query") or ""),
        node_title=str(body.get("node_title") or ""),
        note=str(body.get("note") or ""),
        highlight=bool(body.get("highlight", True)),
        clear=bool(body.get("clear", False)),
    )
    if not res.get("ok"):
        raise HTTPException(404, res.get("error") or f"Canvas not found: {canvas_id}")
    return res


@app.post("/api/app/{canvas_id}/share-link")
def api_app_harness_share_link(canvas_id: str, request: Request, con=Depends(get_con)):
    """Reuse or create a scoped read-only public share link for this canvas."""
    from urllib.parse import quote
    from .share_keys import create_share_key, list_share_keys

    row = con.execute("SELECT id, title FROM canvases WHERE id = ?", (canvas_id,)).fetchone()
    if not row:
        raise HTTPException(404, f"Canvas not found: {canvas_id}")
    cid = str(row["id"])
    title = str(row["title"] or cid)

    active_keys = [
        k for k in list_share_keys()
        if k.get("active")
        and set(k.get("scopes") or []) == {"canvases"}
        and not (k.get("topic_ids") or [])
    ]
    matched = next(
        (k for k in active_keys if list(k.get("canvas_ids") or []) == [cid]),
        None,
    )
    reused = matched is not None
    if matched is None:
        matched = create_share_key(
            label=f"Canvas: {title[:48]}",
            scopes=["canvases"],
            canvas_ids=[cid],
            workspace="default",
        )

    base, is_tunnel, base_src = _resolve_public_base_url(request)
    tok = str(matched["token"])
    share_url = f"{base}/app/{quote(cid, safe='')}?token={tok}"
    viewer_url = f"{base}/public?token={tok}"
    return {
        "ok": True,
        "canvas_id": cid,
        "share_url": share_url,
        "viewer_url": viewer_url,
        "public_base_url": base,
        "tunnel_detected": is_tunnel,
        "base_url_source": base_src,
        "reused": reused,
        "label": matched.get("label", ""),
    }


@app.post("/api/app/{canvas_id}/open-folder")
def api_app_harness_open_folder(canvas_id: str, request: Request, con=Depends(get_con)):
    """Open the canvas backing file's folder in the OS file explorer (local-only)."""
    import subprocess
    import sys

    client_host = request.client.host if request.client else ""
    forwarded = (
        request.headers.get("cf-connecting-ip")
        or request.headers.get("x-forwarded-for")
        or request.headers.get("x-real-ip")
        or request.headers.get("x-forwarded-host")
        or request.headers.get("x-forwarded-proto")
        or request.headers.get("via")
        or request.headers.get("forwarded")
    )
    is_local = client_host in ("127.0.0.1", "::1", "testclient") and not forwarded
    if not is_local:
        raise HTTPException(403, "Open Folder is local-only")

    if str(canvas_id or "") in (".", "..") or not re.match(r"^[A-Za-z0-9._-]+$", str(canvas_id or "")):
        raise HTTPException(400, "Invalid canvas_id format")

    row = con.execute(
        "SELECT id, chat_id, title, content, type, file_path, updated FROM canvases WHERE id = ?",
        (canvas_id,),
    ).fetchone()
    if not row:
        raise HTTPException(404, f"Canvas not found: {canvas_id}")

    from .config import get_allowed_folders
    root_dir = Path(__file__).resolve().parent.parent
    trusted_roots: list[str] = []
    for tr in [CANVASES_DIR, root_dir / "data", *get_allowed_folders()]:
        try:
            trusted_roots.append(os.path.normcase(str(Path(tr).resolve())))
        except (OSError, RuntimeError, ValueError):
            pass

    def _is_trusted_path(p: Path) -> bool:
        norm_p = os.path.normcase(str(p.resolve()))
        for tr in trusted_roots:
            try:
                if os.path.commonpath([norm_p, tr]) == tr:
                    return True
            except ValueError:
                continue
        return False

    raw_fp = str(row["file_path"] or "").strip()
    candidates: list[tuple[Path, str]] = []
    if raw_fp:
        p = Path(raw_fp)
        candidates.append((p, "original"))
        if not p.is_absolute():
            candidates.append((root_dir / p, "original"))
            candidates.append((CANVASES_DIR / p, "original"))
    for sub, kind in (
        ("data/canvases", "exported"),
        ("data/apps", "original"),
        ("data/uploads", "original"),
        ("data/working_cache", "working_cache"),
        ("data", "original"),
    ):
        base_dir = root_dir / sub
        if base_dir.is_dir():
            import glob as _glob
            _esc_cid = _glob.escape(canvas_id)
            _exact_cands = [base_dir / canvas_id, *base_dir.glob(f"{_esc_cid}.*")]
            for match in _exact_cands:
                if match.exists() and (match.name == canvas_id or match.stem == canvas_id):
                    candidates.append((match, kind))

    target: Optional[Path] = None
    source_kind = "original"
    for cand, kind in candidates:
        try:
            if cand.exists():
                resolved_cand = cand.resolve()
                if _is_trusted_path(resolved_cand):
                    target = resolved_cand
                    source_kind = kind
                    break
        except OSError:
            continue

    if target is None:
        from .app_harness import detect_artifact_type

        raw_content = row["content"]
        try:
            body = decompress_text(raw_content) if raw_content is not None else ""
        except Exception:
            body = str(raw_content or "")
        title_str = str(row["title"] or canvas_id)
        atype = detect_artifact_type(body, title_str, str(row["type"] or ""))
        ext_map = {"html": ".html", "markdown": ".md", "text": ".txt"}
        ext = ext_map.get(atype, "")
        if not ext:
            title_suffix = Path(title_str).suffix.lower()
            ext = title_suffix if (1 < len(title_suffix) <= 10 and title_suffix[1:].isalnum()) else ".txt"
        safe_id = re.sub(r'[\\/*?:"<>|]', "_", str(canvas_id)).strip(" .") or "canvas"
        env_db = os.environ.get("CHAT_CONTEXT_DB", "").strip()
        export_dir = (Path(env_db).resolve().parent / "canvases") if env_db else (root_dir / "data" / "canvases")
        try:
            export_dir.mkdir(parents=True, exist_ok=True)
            export_root = export_dir.resolve()
            export_path = (export_root / f"{safe_id}{ext}").resolve()
            if not export_path.is_relative_to(export_root):
                raise HTTPException(400, "Invalid export path for canvas")
            if not export_path.is_file() or export_path.read_text(encoding="utf-8", errors="replace") != body:
                export_path.write_text(body, encoding="utf-8")
            target = export_path
            source_kind = "exported"
        except HTTPException:
            raise
        except Exception as exc:
            return JSONResponse(
                status_code=500,
                content={"ok": False, "error": f"Failed to export local copy for canvas: {exc}"},
            )
    elif source_kind == "exported" and target.is_file():
        # Keep previously materialized local copy in sync with the latest DB content.
        raw_content = row["content"]
        try:
            body = decompress_text(raw_content) if raw_content is not None else ""
            if target.read_text(encoding="utf-8", errors="replace") != body:
                target.write_text(body, encoding="utf-8")
        except Exception:
            pass

    try:
        if os.name == "nt":
            if target.is_file():
                target_str = str(target)
                if any(ch in target_str for ch in ('"', "\r", "\n", "\x00")):
                    raise HTTPException(400, "Invalid characters in target path")
                subprocess.Popen(f'explorer.exe /select,"{target_str}"', shell=False)
            else:
                subprocess.Popen(["explorer.exe", str(target)], shell=False)
        elif sys.platform == "darwin":
            if target.is_file():
                subprocess.Popen(["open", "-R", str(target)])
            else:
                subprocess.Popen(["open", str(target)])
        else:
            folder = target.parent if target.is_file() else target
            subprocess.Popen(["xdg-open", str(folder)])
        return {
            "ok": True,
            "path": str(target),
            "is_file": target.is_file(),
            "source": source_kind,
            "exported": source_kind == "exported",
        }
    except Exception as exc:
        return JSONResponse(
            status_code=500,
            content={"ok": False, "error": f"Failed to open folder: {exc}", "path": str(target)},
        )

@app.get("/api/canvases/recent")
def recent_canvases(
    k: int = 40,
    limit: Optional[int] = None,
    q: str = "",
    sort: str = "related",
    chat_url: str = "",
    context_text: str = "",
    con=Depends(get_con),
):
    effective_k = max(1, min(200, int(limit if limit is not None else k)))
    return _query_canvases(con, q=q, sort=sort, chat_url=chat_url, context_text=context_text, k=effective_k)


@app.post("/api/canvases/query")
def query_canvases(body: dict = Body(default={}), con=Depends(get_con)):
    return _query_canvases(
        con,
        q=str(body.get("q") or ""),
        sort=str(body.get("sort") or "related"),
        chat_url=str(body.get("chat_url") or ""),
        context_text=str(body.get("context_text") or ""),
        k=_parse_int(body.get("k"), 40, min_val=1, max_val=100, name="k"),
    )

def _attach_chat_annotations(con, items: list[dict]) -> list[dict]:
    """Attach saved summary, general tags, project_name, and summarized_at onto chat result cards."""
    if not items:
        return items
    from .arm_organize import ensure_organize_columns, flatten_tags_list
    ensure_organize_columns(con)
    cids = list({str(it.get("chat_id") or it.get("id") or "") for it in items if (it.get("chat_id") or it.get("id"))})
    if not cids:
        return items
    def _derive_web_url(source: str, cid: str, raw_url: str) -> str:
        u = str(raw_url or "").strip()
        if u.startswith(("http://", "https://")):
            return u
        src = str(source or "").strip().lower()
        c = str(cid or "").strip()
        if not c:
            return ""
        if src == "gemini" or c.startswith("gemini-"):
            raw_id = c[7:] if c.startswith("gemini-") else c
            return f"https://gemini.google.com/app/{raw_id}" if raw_id else ""
        if src == "chatgpt" or c.startswith("chatgpt-"):
            raw_id = c[8:] if c.startswith("chatgpt-") else c
            return f"https://chatgpt.com/c/{raw_id}" if raw_id else ""
        if src == "claude" or c.startswith("claude-"):
            raw_id = c[7:] if c.startswith("claude-") else c
            return f"https://claude.ai/chat/{raw_id}" if raw_id else ""
        if src == "notebooklm" or c.startswith("notebooklm-"):
            raw_id = c[11:] if c.startswith("notebooklm-") else c
            return f"https://notebooklm.google.com/notebook/{raw_id}" if raw_id else ""
        return ""

    by_id: dict[str, dict] = {}
    for batch in _chunked(cids, 900):
        placeholders = ",".join("?" for _ in batch)
        rows = con.execute(
            f"SELECT id, COALESCE(source, '') AS source, COALESCE(url, '') AS url, "
            f"COALESCE(summary, '') AS summary, COALESCE(tags_json, '{{}}') AS tags_json, "
            f"COALESCE(project_name, '') AS project_name, COALESCE(summarized_at, '') AS summarized_at "
            f"FROM chats WHERE id IN ({placeholders})",
            batch,
        ).fetchall()
        for r in rows:
            by_id[str(r["id"])] = {
                "url": _derive_web_url(r["source"], r["id"], r["url"]),
                "summary": str(r["summary"] or "").strip(),
                "has_summary": bool(str(r["summary"] or "").strip()),
                "tags": flatten_tags_list(r["tags_json"]),
                "project_name": str(r["project_name"] or "").strip(),
                "summarized_at": str(r["summarized_at"] or "").strip(),
            }
    for it in items:
        cid = str(it.get("chat_id") or it.get("id") or "")
        ann = by_id.get(cid)
        if ann:
            it.update(ann)
    return items


@app.get("/api/tasks/board")
def tasks_board(
    project: str = "",
    sub_project: str = "",
    ready_only: bool = False,
    include_done: bool = False,
    con=Depends(get_con),
):
    """Trello-style Kanban + 8-Vertex Semantic Gluon board across projects and sub-projects."""
    from .task_board import get_trello_board
    return get_trello_board(
        con,
        project_name=project,
        sub_project=sub_project,
        ready_only=ready_only,
        include_done=include_done,
    )


@app.post("/api/tasks/create")
def tasks_create(body: dict = Body(...), con=Depends(get_con)):
    """Create a task or Semantic Gluon guardrail via the Dashboard (100% synced with MCP memory_notes)."""
    from . import mcp_server
    args = {
        "mode": "save",
        "title": str(body.get("title") or "").strip(),
        "content": str(body.get("content") or body.get("title") or "").strip(),
        "category": str(body.get("category") or "task").strip(),
        "project_name": str(body.get("project_name") or "").strip(),
        "sub_project": str(body.get("sub_project") or "").strip(),
        "task_status": str(body.get("task_status") or "").strip(),
        "priority": str(body.get("priority") or "p2").strip(),
        "gluon_vertex": str(body.get("gluon_vertex") or "can_be").strip(),
        "depends_on": body.get("depends_on") or [],
        "tags": body.get("tags") or [],
    }
    return mcp_server._call_tool("memory_notes", args)


@app.post("/api/tasks/move")
def tasks_move(body: dict = Body(...), con=Depends(get_con)):
    """Move a task card across Kanban columns or update its priority/project/vertex."""
    from . import mcp_server
    if body.get("note_id") is None:
        return {"error": "note_id is required"}
    args = {"mode": "update", "note_id": int(body["note_id"])}
    for k in ("task_status", "priority", "project_name", "sub_project", "gluon_vertex", "depends_on", "title", "content"):
        if k in body and body[k] is not None:
            args[k] = body[k]
    return mcp_server._call_tool("memory_notes", args)


@app.post("/api/tasks/supersede")
def tasks_supersede(body: dict = Body(...), con=Depends(get_con)):
    """Supersede an existing task/desire (old card transitions to was_like + cancelled)."""
    from . import mcp_server
    if body.get("old_note_id") is None:
        return {"error": "old_note_id is required"}
    args = {
        "mode": "supersede",
        "old_note_id": int(body["old_note_id"]),
        "title": str(body.get("title") or "").strip(),
        "content": str(body.get("content") or body.get("title") or "").strip(),
        "project_name": body.get("project_name"),
        "sub_project": body.get("sub_project"),
        "gluon_vertex": str(body.get("gluon_vertex") or "can_be").strip(),
        "task_status": str(body.get("task_status") or "todo").strip(),
    }
    return mcp_server._call_tool("memory_notes", args)


@app.post("/api/export/prompts")
def export_prompts_api(body: dict = Body(...)):
    """Export verbatim user prompts matching a subject/feature and return exact ask counts."""
    from . import mcp_server
    q = str(body.get("query") or "").strip()
    if not q:
        return {"error": "query is required"}
    return mcp_server._call_tool("get_chat", {
        "mode": "export_prompts",
        "query": q,
        "match_messages_only": bool(body.get("match_messages_only", True)),
        "match_mode": str(body.get("match_mode") or "keyword"),
        "clean": bool(body.get("clean", False)),
        "dedupe_repeated": bool(body.get("dedupe_repeated", False)),
        "source": str(body.get("source") or ""),
    })


@app.get("/api/organize/stamp")
def organize_stamp(con=Depends(get_con)):
    """Lightweight timestamp for automatic UI refresh when an AI saves summaries/tags via MCP."""
    from .arm_organize import ensure_organize_columns
    ensure_organize_columns(con)
    c_max = con.execute("SELECT COALESCE(MAX(summarized_at), '') FROM chats").fetchone()[0] or ""
    v_max = con.execute("SELECT COALESCE(MAX(summarized_at), '') FROM canvases").fetchone()[0] or ""
    latest = max(str(c_max), str(v_max))
    return {"latest_summarized_at": latest, "chats_latest": str(c_max), "canvases_latest": str(v_max)}


@app.post("/api/organize/save")
def organize_save(payload: dict = Body(...), con=Depends(get_con)):
    """Save single or batch AI-generated summaries, general tags, and project assignments (used by MCP & extension auto-reflector)."""
    from .arm_organize import save_annotation
    res = save_annotation(
        con,
        ROOT,
        target_type=str(payload.get("target_type") or "chat"),
        target_id=str(payload.get("target_id") or ""),
        summary=payload.get("summary"),
        topics=payload.get("topics"),
        tags=payload.get("tags"),
        project_name=payload.get("project_name"),
        items=payload.get("items"),
    )
    if res.get("updated", 0) > 0 or res.get("saved") or res.get("ok"):
        _bump_rev()
    return res



def _chunks(con, cid):
    try:
        rows = con.execute(
            "SELECT c.id, c.text, COALESCE(ce.emb, c.emb) AS emb "
            "FROM chunks c LEFT JOIN chunk_embeddings ce ON ce.chunk_id = c.id "
            "WHERE c.chat_id=? ORDER BY c.idx",
            (cid,),
        ).fetchall()
    except sqlite3.OperationalError:
        rows = con.execute("SELECT id, text, emb FROM chunks WHERE chat_id=? ORDER BY idx", (cid,)).fetchall()
    if not rows:
        return [], np.zeros((0, 384), dtype=np.float32)
    from .storage_codec import decode_emb_batch

    blobs = [r["emb"] for r in rows]
    mat, valid = decode_emb_batch(blobs)
    texts = []
    empty_ids = []
    for r in rows:
        t = decompress_text(r["text"])
        texts.append(t)
        if not t:
            empty_ids.append(int(r["id"]))
    if empty_ids:
        recon = reconstruct_chunks(con, empty_ids)
        texts = [recon.get(int(r["id"]), "") if not t else t for r, t in zip(rows, texts)]
    keep_idx = np.flatnonzero(valid)
    if len(keep_idx) == 0:
        return [], np.zeros((0, 384), dtype=np.float32)
    if len(keep_idx) != len(texts):
        texts = [texts[i] for i in keep_idx.tolist()]
        mat = mat[keep_idx]
    return texts, mat


def _why(a_chunks, b_chunks):
    """Closest passage pair between two chats + the words both passages share."""
    (at, av), (bt, bv) = a_chunks, b_chunks
    if not len(av) or not len(bv):
        return None
    sim = av @ bv.T
    i, j = np.unravel_index(int(np.argmax(sim)), sim.shape)
    wa, wb = Counter(_words(at[i])), Counter(_words(bt[j]))
    shared = sorted(set(wa) & set(wb), key=lambda w: wa[w] + wb[w], reverse=True)[:5]
    return {
        "shared": shared,
        "match": round(float(sim[i, j]), 3),
        "this": at[i][:300],
        "other": bt[j][:300],
    }



def _query_centered_snippet(text: str, tokens: list[str], max_chars: int = 260) -> str:
    from .text_hygiene import clean_display_snippet
    clean = clean_display_snippet(text or "")
    if not clean:
        return ""
    flat = " ".join(clean.split())
    if len(flat) <= max_chars:
        return flat
    low = flat.lower()
    best_pos = -1
    for tok in (tokens or []):
        if len(tok) < 2:
            continue
        p = low.find(tok.lower())
        if p != -1 and (best_pos == -1 or p < best_pos):
            best_pos = p
    if best_pos == -1:
        return flat[:max_chars].rstrip() + "…"
    start = max(0, best_pos - max_chars // 3)
    if start > 0:
        sp = flat.find(" ", start)
        if sp != -1 and sp < best_pos:
            start = sp + 1
    end = min(len(flat), start + max_chars)
    snip = flat[start:end].strip()
    if start > 0:
        snip = "…" + snip
    if end < len(flat):
        snip = snip.rstrip() + "…"
    return snip


def _hybrid_related_chats(
    con,
    cid: str | None,
    query_text: str,
    k: int = 40,
    is_web_context: bool = False,
    include_weak: bool = False,
) -> list[dict]:
    try:
        from .topic_matcher import find_related_chats_sqlite
        return find_related_chats_sqlite(
            con,
            cid=cid,
            query_text=query_text,
            k=k,
            is_web_context=is_web_context,
            rev=STATUS.get("rev", 1),
            include_weak=include_weak,
            coding_sources=tuple(_CODING_SOURCES),
            web_sources=tuple(_WEB_SOURCES),
        )
    except Exception as exc:
        logger.warning("find_related_chats_sqlite failed, falling back to legacy: %s", exc)
        return _legacy_hybrid_related_chats(con, cid=cid, query_text=query_text, k=k, is_web_context=is_web_context)


def _legacy_hybrid_related_chats(con, cid: str | None, query_text: str, k: int = 40, is_web_context: bool = False) -> list[dict]:
    from .text_hygiene import clean_bridge_tokens, extract_clean_bigrams, noise_score, sanitize_title
    ids, mat = load_chat_vectors(con, rev=STATUS.get("rev", 1))
    seed_parts = [query_text or ""]
    cid_topic_id = None
    if cid:
        row_c = con.execute("SELECT title, source, topic_id FROM chats WHERE id=?", (cid,)).fetchone()
        if row_c:
            if row_c["title"]:
                seed_parts.insert(0, str(row_c["title"]))
            if (row_c["source"] or "").lower() in _WEB_SOURCES:
                is_web_context = True
            cid_topic_id = row_c["topic_id"]
        cv_rows = con.execute("SELECT title FROM canvases WHERE chat_id=? LIMIT 5", (cid,)).fetchall()
        for cv in cv_rows:
            if cv["title"]:
                seed_parts.insert(0, str(cv["title"]))

    combined_seed = " ".join(seed_parts).strip()
    raw_bridge = clean_bridge_tokens(combined_seed)
    kw_tokens = [t for t in raw_bridge if t not in _GENERIC_REL_STOPWORDS][:12]
    if not kw_tokens:
        kw_tokens = [w for w in raw_bridge if len(w) >= 4][:6]
    kw_set = set(kw_tokens)
    phrases = extract_clean_bigrams(combined_seed)[:6]

    # 1. Semantic vector similarity map
    vec_scores: dict[str, float] = {}
    if len(mat):
        if cid and cid in ids:
            sims = mat @ mat[ids.index(cid)]
        elif combined_seed:
            try:
                qv = _QUERY_EMBED_POOL.submit(embed_texts, [combined_seed[:1000]]).result(timeout=1.5)[0]
                sims = mat @ qv
            except Exception:
                sims = None
        else:
            sims = None
        if sims is not None:
            for idx in np.argsort(-sims)[: max(k * 4, 80)]:
                other_id = ids[int(idx)]
                if cid and other_id == cid:
                    continue
                vec_scores[other_id] = max(0.0, float(sims[int(idx)]))

    # 2. Same-topic + Exact 2-word phrase + FTS5 + Title/Canvas keyword matching
    kw_scores: dict[str, float] = {}
    if cid_topic_id is not None:
        for row in con.execute(
            "SELECT id FROM chats WHERE topic_id=? ORDER BY updated DESC LIMIT 80",
            (cid_topic_id,),
        ).fetchall():
            ocid = str(row[0] or "")
            if ocid and ocid != cid:
                kw_scores[ocid] = max(kw_scores.get(ocid, 0.0), 0.55)

    for ph_str in phrases:
        pat = f"%{ph_str}%"
        for row in con.execute(
            "SELECT id FROM chats WHERE LOWER(COALESCE(title,'')) LIKE ? ORDER BY updated DESC LIMIT 60",
            (pat,),
        ).fetchall():
            ocid = str(row[0] or "")
            if ocid and ocid != cid:
                kw_scores[ocid] = max(kw_scores.get(ocid, 0.0), 0.85)
        for row in con.execute(
            "SELECT chat_id FROM canvases WHERE chat_id IS NOT NULL AND LOWER(COALESCE(title,'')) LIKE ? ORDER BY updated DESC LIMIT 40",
            (pat,),
        ).fetchall():
            ocid = str(row[0] or "")
            if ocid and ocid != cid:
                kw_scores[ocid] = max(kw_scores.get(ocid, 0.0), 0.85)
        try:
            for row in con.execute(
                'SELECT chat_id, bm25(chunks_fts) AS r FROM chunks_fts WHERE chunks_fts MATCH ? ORDER BY r ASC LIMIT 80',
                (f'"{ph_str}"',),
            ).fetchall():
                ocid = str(row[0] or "")
                if ocid and ocid != cid:
                    kw_scores[ocid] = max(kw_scores.get(ocid, 0.0), 0.75)
        except Exception:
            pass

    if kw_tokens:
        fts_q = " OR ".join(f'"{t}"*' for t in kw_tokens[:8] if len(t) >= 3)
        if fts_q:
            try:
                for row in con.execute(
                    "SELECT chat_id, bm25(chunks_fts) AS r FROM chunks_fts WHERE chunks_fts MATCH ? ORDER BY r ASC LIMIT 160",
                    (fts_q,),
                ).fetchall():
                    ocid = str(row[0] or "")
                    if cid and ocid == cid:
                        continue
                    # Cap single-OR FTS score at 0.55 so incidental 1-word matches don't tie with real topic matches
                    bm = min(0.55, math.log1p(abs(float(row[1] or 0.0))) / 4.2)
                    kw_scores[ocid] = max(kw_scores.get(ocid, 0.0), bm)
            except Exception:
                pass
            try:
                for row in con.execute(
                    "SELECT c.chat_id, bm25(canvases_fts) AS r FROM canvases_fts JOIN canvases c ON c.rowid = canvases_fts.rowid WHERE canvases_fts MATCH ? ORDER BY r ASC LIMIT 80",
                    (fts_q,),
                ).fetchall():
                    ocid = str(row[0] or "")
                    if cid and ocid == cid:
                        continue
                    bm = min(0.70, math.log1p(abs(float(row[1] or 0.0))) / 3.5)
                    kw_scores[ocid] = max(kw_scores.get(ocid, 0.0), bm)
            except Exception:
                pass

        # Title & Canvas-title LIKE boost for strong topical links (ordered by updated DESC)
        top_like = kw_tokens[:5]
        like_sql = " OR ".join("LOWER(COALESCE(title,'')) LIKE ?" for _ in top_like)
        like_params = [f"%{t}%" for t in top_like]
        for row in con.execute(f"SELECT id, title FROM chats WHERE {like_sql} ORDER BY updated DESC LIMIT 120", tuple(like_params)).fetchall():
            ocid = str(row[0])
            if cid and ocid == cid:
                continue
            t_toks = {t for t in clean_bridge_tokens(str(row[1] or "")) if t not in _GENERIC_REL_STOPWORDS}
            ov = len(kw_set & t_toks) / max(1, min(len(kw_set), 4))
            if ov > 0:
                kw_scores[ocid] = max(kw_scores.get(ocid, 0.0), min(1.0, 0.45 + 0.55 * ov))
        for row in con.execute(f"SELECT chat_id, title FROM canvases WHERE chat_id IS NOT NULL AND ({like_sql}) ORDER BY updated DESC LIMIT 80", tuple(like_params)).fetchall():
            ocid = str(row[0] or "")
            if not ocid or (cid and ocid == cid):
                continue
            t_toks = {t for t in clean_bridge_tokens(str(row[1] or "")) if t not in _GENERIC_REL_STOPWORDS}
            ov = len(kw_set & t_toks) / max(1, min(len(kw_set), 4))
            if ov > 0:
                kw_scores[ocid] = max(kw_scores.get(ocid, 0.0), min(1.0, 0.45 + 0.55 * ov))

    cand_ids = list(set(vec_scores.keys()) | set(kw_scores.keys()))
    if not cand_ids:
        recent = con.execute("SELECT id, title, updated, source FROM chats WHERE LOWER(COALESCE(source, '')) != 'local-canvas' ORDER BY updated DESC LIMIT ?", (k,)).fetchall()
        return [{"id": r["id"], "title": sanitize_title(r["title"]), "updated": r["updated"], "source": r["source"] or "gemini", "score": 0.0, "why": None} for r in recent if not cid or r["id"] != cid]

    meta_map: dict[str, dict] = {}
    cv_titles_by_chat: dict[str, list[str]] = {}
    for batch in _chunked(cand_ids, 900):
        ph = ",".join("?" for _ in batch)
        for r in con.execute(f"SELECT id, title, updated, source FROM chats WHERE id IN ({ph})", tuple(batch)).fetchall():
            meta_map[r["id"]] = dict(r)
        for r in con.execute(f"SELECT chat_id, title FROM canvases WHERE chat_id IN ({ph})", tuple(batch)).fetchall():
            if r["title"]:
                cv_titles_by_chat.setdefault(r["chat_id"], []).append(str(r["title"]))

    scored: list[tuple[float, str, dict, list[str]]] = []
    for ocid in cand_ids:
        meta = meta_map.get(ocid)
        if not meta:
            continue
        src_low = (meta.get("source") or "").lower()
        if src_low == "local-canvas":
            continue
        title = sanitize_title(meta.get("title") or ocid)
        meta["title"] = title
        v_sim = vec_scores.get(ocid, 0.0)
        k_sim = kw_scores.get(ocid, 0.0)
        raw_title_toks = clean_bridge_tokens(title + " " + " ".join(cv_titles_by_chat.get(ocid, [])))
        title_toks = {t for t in raw_title_toks if t not in _GENERIC_REL_STOPWORDS}
        shared = sorted(kw_set & title_toks)[:6]
        t_ov = len(shared) / max(1, min(len(kw_set), 4)) if kw_set else 0.0
        # Calibrate: pure vector with 0 keyword/title overlap is damped so unrelated chats don't cluster
        if k_sim == 0.0 and t_ov == 0.0:
            comb = v_sim * 0.42
        else:
            comb = min(0.99, (0.48 * k_sim) + (0.30 * t_ov) + (0.28 * v_sim))
        if is_web_context and src_low in _CODING_SOURCES and not (t_ov >= 0.5 and len(shared) >= 2):
            comb *= 0.58
        scored.append((comb, ocid, meta, shared))

    scored.sort(key=lambda x: x[0], reverse=True)
    top_scored = scored[:k]
    top_ocids = [ocid for _, ocid, _, _ in top_scored]
    chunks_by_chat: dict[str, list[tuple[int, str]]] = {}
    empty_cids: list[int] = []
    for batch in _chunked(top_ocids, 900):
        ph = ",".join("?" for _ in batch)
        q_sql = (
            "SELECT id, chat_id, text FROM ("
            "  SELECT id, chat_id, text, ROW_NUMBER() OVER (PARTITION BY chat_id ORDER BY idx ASC) AS rn"
            f"  FROM chunks WHERE chat_id IN ({ph})"
            ") WHERE rn <= 10"
        )
        for cr in con.execute(q_sql, tuple(batch)).fetchall():
            cid_int = int(cr[0])
            dec_txt = decompress_text(cr[2])
            if not dec_txt:
                empty_cids.append(cid_int)
            chunks_by_chat.setdefault(cr[1], []).append((cid_int, dec_txt))
    recon_map = reconstruct_chunks(con, empty_cids) if empty_cids else {}
    def _clean_card_snip(s: str) -> str:
        s = re.sub(r"(?:\s*>\s*){2,}", " ", s or "")
        s = re.sub(r"^\s*>\s*", "", s)
        s = re.sub(r"\s+", " ", s).strip()
        return s

    out = []
    for comb, ocid, meta, shared in top_scored:
        best_snip = ""
        fallback_snip = ""
        first_txt = ""
        for cid_int, dec_txt in chunks_by_chat.get(ocid, ()):
            txt = dec_txt or recon_map.get(cid_int, "")
            if not first_txt and txt:
                first_txt = txt
            if noise_score(txt) >= 0.50:
                continue
            low = txt.lower()
            has_kw = any(t in low for t in kw_tokens[:6])
            is_continue_stub = bool(re.match(r"^\s*(?:\[user\]\s*)?(?:see\s+and\s+)?continue\b", low)) and len(txt.strip()) < 160
            parts = re.split(r"\[assistant\]", txt, flags=re.IGNORECASE)
            if len(parts) > 1:
                ans = " ".join(parts[1:])
                if has_kw or not best_snip:
                    cand = _clean_card_snip(_query_centered_snippet(ans, kw_tokens, max_chars=240))
                    if len(cand) >= 25:
                        best_snip = cand
                        if has_kw:
                            break
            elif has_kw and not best_snip and not is_continue_stub:
                best_snip = _clean_card_snip(_query_centered_snippet(txt, kw_tokens, max_chars=240))
            elif not fallback_snip and not is_continue_stub:
                fallback_snip = _clean_card_snip(_query_centered_snippet(txt, kw_tokens, max_chars=240))
        if not best_snip:
            best_snip = fallback_snip or (_clean_card_snip(_query_centered_snippet(first_txt, kw_tokens, max_chars=240)) if first_txt else "")
        out.append({
            **meta,
            "score": round(comb, 3),
            "why": {
                "shared": shared,
                "match": round(comb, 3),
                "this": combined_seed[:160],
                "other": best_snip,
            },
        })
    return out


@app.get("/api/related/{cid}")
def related(cid: str, k: int = 40, include_weak: bool = False, con=Depends(get_con)):
    return _attach_chat_annotations(con, _hybrid_related_chats(con, cid=cid, query_text="", k=k, include_weak=include_weak))


@app.post("/api/related_live")
def related_live(body: dict = Body(...), con=Depends(get_con)):
    """Find related chats for a given chat_id, url, or free-text query from Gemini."""
    cid = str(body.get("chat_id") or "").strip() or None
    url = str(body.get("url") or "").strip() or None
    text = str(body.get("text") or "").strip()
    title = str(body.get("title") or "").strip()
    k = _parse_int(body.get("k"), 40, min_val=1, max_val=100, name="k")

    if not cid and url:
        canon_id, norm_url, _ = canonicalize_chat_ref(url=url)
        r = con.execute("SELECT id FROM chats WHERE id=? OR url=? OR url=? LIMIT 1", (canon_id, norm_url, url)).fetchone()
        if r:
            cid = r["id"]

    is_web_ctx = bool(url and any(h in url.lower() for h in ("gemini.google.com", "claude.ai", "chatgpt.com", "chat.openai.com", "notebooklm.google.com", "notebook.google.com")))
    include_weak = bool(body.get("include_weak", False))
    seed_text = text if (title and text.lower().startswith(title.lower())) else (f"{title} {text}").strip()
    return _attach_chat_annotations(con, _hybrid_related_chats(con, cid=cid, query_text=seed_text, k=k, is_web_context=is_web_ctx, include_weak=include_weak))


_chunk_index = (None, np.zeros(0, dtype=np.int64), None, None, None)
_chunks_lock = threading.Lock()

_pdx_index_cache = (None, None, None)
_pdx_lock = threading.Lock()


def _fallback_decode_emb_batch(blobs: list) -> tuple[np.ndarray, np.ndarray]:
    """Graceful fallback decoder for 388/386/1536/768/384-byte embedding blobs."""
    n = len(blobs)
    if n == 0:
        return np.zeros((0, 384), dtype=np.float32), np.zeros((0,), dtype=bool)
    mat = np.zeros((n, 384), dtype=np.float32)
    valid = np.zeros((n,), dtype=bool)
    for i, b in enumerate(blobs):
        if b is None:
            continue
        raw = bytes(b)
        ln = len(raw)
        if ln == 1536:
            mat[i] = np.frombuffer(raw, dtype="<f4", count=384)
            valid[i] = True
        elif ln == 768:
            mat[i] = np.frombuffer(raw, dtype="<f2", count=384).astype(np.float32)
            valid[i] = True
        elif ln == 388:
            scale = np.frombuffer(raw[:4], dtype="<f4", count=1)[0]
            mat[i] = np.frombuffer(raw[4:], dtype=np.int8, count=384).astype(np.float32) * scale
            valid[i] = True
        elif ln == 386:
            scale = float(np.frombuffer(raw[:2], dtype="<f2", count=1)[0])
            mat[i] = np.frombuffer(raw[2:], dtype=np.int8, count=384).astype(np.float32) * np.float32(scale)
            valid[i] = True
        elif ln == 384:
            mat[i] = np.frombuffer(raw, dtype=np.int8, count=384).astype(np.float32) / np.float32(127.0)
            valid[i] = True
    return mat, valid


def _format_chunk_index_return(ids, mat, abtt_mean, scales_f32, return_abtt: bool, return_scales: bool):
    if return_abtt and return_scales:
        return (ids, mat, abtt_mean, scales_f32)
    if return_scales:
        return (ids, mat, scales_f32)
    if return_abtt:
        return (ids, mat, abtt_mean)
    return (ids, mat)


def _get_chunk_index(con, return_abtt: bool = False, return_scales: bool = False):
    global _chunk_index
    current_rev = _get_rev()
    rev, cached_ids, cached_mat, cached_mean, cached_scales = (_chunk_index + (None,))[:5]
    if rev == current_rev and cached_mat is not None:
        return _format_chunk_index_return(cached_ids, cached_mat, cached_mean, cached_scales, return_abtt, return_scales)

    with _chunks_lock:
        current_rev = _get_rev()
        rev, cached_ids, cached_mat, cached_mean, cached_scales = (_chunk_index + (None,))[:5]
        if rev == current_rev and cached_mat is not None:
            return _format_chunk_index_return(cached_ids, cached_mat, cached_mean, cached_scales, return_abtt, return_scales)

        try:
            from .storage_codec import decode_emb_batch as _decode_fn
        except Exception:
            _decode_fn = _fallback_decode_emb_batch

        has_ce = False
        try:
            has_ce = (
                con.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='chunk_embeddings'"
                ).fetchone()
                is not None
            )
        except Exception:
            has_ce = False

        if has_ce:
            count_sql = (
                "SELECT count(*) FROM chunks c "
                "LEFT JOIN chunk_embeddings ce ON ce.chunk_id = c.id "
                "WHERE length(COALESCE(ce.emb, c.emb)) IN (388, 386, 1536, 768, 384)"
            )
            batch_sql = (
                "SELECT c.id, COALESCE(ce.emb, c.emb) FROM chunks c "
                "LEFT JOIN chunk_embeddings ce ON ce.chunk_id = c.id "
                "WHERE c.id > ? AND length(COALESCE(ce.emb, c.emb)) IN (388, 386, 1536, 768, 384) "
                "ORDER BY c.id ASC LIMIT 16384"
            )
        else:
            count_sql = "SELECT count(*) FROM chunks WHERE length(emb) IN (388, 386, 1536, 768, 384)"
            batch_sql = (
                "SELECT id, emb FROM chunks "
                "WHERE id > ? AND length(emb) IN (388, 386, 1536, 768, 384) "
                "ORDER BY id ASC LIMIT 16384"
            )

        total_est = int(con.execute(count_sql).fetchone()[0])
        if total_est <= 0:
            empty_ids = np.zeros(0, dtype=np.int64)
            _chunk_index = (current_rev, empty_ids, None, None, None)
            return _format_chunk_index_return(empty_ids, None, None, None, return_abtt, return_scales)

        try:
            # Pass 1: compute global mean incrementally in 16k batches without retaining float32 matrices
            sum_vec = np.zeros(384, dtype=np.float64)
            total_valid = 0
            last_id = -1
            while True:
                rows = con.execute(batch_sql, (last_id,)).fetchall()
                if not rows:
                    break
                last_id = int(rows[-1][0])
                blobs = [r[1] for r in rows]
                f32_b, vmask = _decode_fn(blobs)
                if vmask is not None and not bool(np.all(vmask)):
                    f32_b = f32_b[vmask]
                if len(f32_b) > 0:
                    sum_vec += f32_b.sum(axis=0, dtype=np.float64)
                    total_valid += len(f32_b)
                del rows, blobs, f32_b, vmask

            if total_valid == 0:
                empty_ids = np.zeros(0, dtype=np.int64)
                _chunk_index = (current_rev, empty_ids, None, None, None)
                return _format_chunk_index_return(empty_ids, None, None, None, return_abtt, return_scales)

            abtt_mean = (sum_vec / float(total_valid)).astype(np.float32) if total_valid >= 4 else np.zeros(384, dtype=np.float32)

            # Pass 2: quantize directly into pre-allocated int8 arrays in 16k batches
            ids = np.empty(total_valid, dtype=np.int64)
            mat = np.empty((total_valid, 384), dtype=np.int8)
            scales_f32 = np.empty(total_valid, dtype=np.float32)
            write_pos = 0
            last_id = -1
            while write_pos < total_valid:
                rows = con.execute(batch_sql, (last_id,)).fetchall()
                if not rows:
                    break
                last_id = int(rows[-1][0])
                blobs = [r[1] for r in rows]
                f32_b, vmask = _decode_fn(blobs)
                if vmask is None:
                    vidx = np.arange(len(rows), dtype=np.int64)
                else:
                    vidx = np.flatnonzero(vmask)
                if len(vidx) > 0:
                    rem = total_valid - write_pos
                    if len(vidx) > rem:
                        vidx = vidx[:rem]
                    k = len(vidx)
                    batch_f32 = f32_b[vidx].copy()
                    batch_f32 -= abtt_mean
                    norms = np.linalg.norm(batch_f32, axis=1, keepdims=True) + np.float32(1e-12)
                    batch_f32 /= norms
                    max_abs = np.max(np.abs(batch_f32), axis=1).astype(np.float32)
                    b_scales = np.where(max_abs > 1e-12, max_abs / np.float32(127.0), np.float32(1.0 / 127.0)).astype(np.float32)
                    batch_f32 /= b_scales[:, None]
                    mat[write_pos : write_pos + k] = np.clip(np.rint(batch_f32), -127.0, 127.0).astype(np.int8)
                    scales_f32[write_pos : write_pos + k] = b_scales
                    ids[write_pos : write_pos + k] = [int(rows[int(i)][0]) for i in vidx.tolist()]
                    write_pos += k
                    del batch_f32, norms, max_abs, b_scales
                del rows, blobs, f32_b, vmask, vidx

            if write_pos < total_valid:
                ids = ids[:write_pos]
                mat = mat[:write_pos]
                scales_f32 = scales_f32[:write_pos]
        except Exception as exc:
            logger.warning("Chunk index scan failed: %s", exc)
            empty_ids = np.zeros(0, dtype=np.int64)
            return _format_chunk_index_return(empty_ids, None, None, None, return_abtt, return_scales)

        _chunk_index = (current_rev, ids, mat, abtt_mean, scales_f32)
        return _format_chunk_index_return(ids, mat, abtt_mean, scales_f32, return_abtt, return_scales)


def _get_pdx_index(con):
    """Lazy loader for the Gen 7 FractalV7PDXAdapter sidecar (data/chunks.fractal_v7)
    or the legacy IncrementalPDXIndex sidecar (data/chunks.pdx).

    Returns None gracefully if neither sidecar is built, empty, or unavailable.
    """
    global _pdx_index_cache
    v7_dir = DB_PATH.parent / "chunks.fractal_v7"
    v7_meta = v7_dir / "adapter_meta.json"
    if v7_meta.exists():
        try:
            _v7_st = v7_meta.stat()
            v7_mtime = (_v7_st.st_mtime_ns, _v7_st.st_size)
            current_rev = _get_rev()
            _rev, cached_mtime, cached_idx = _pdx_index_cache
            if cached_mtime == v7_mtime and cached_idx is not None:
                return cached_idx
            with _pdx_lock:
                current_rev = _get_rev()
                _rev, cached_mtime, cached_idx = _pdx_index_cache
                if cached_mtime == v7_mtime and cached_idx is not None:
                    return cached_idx
                from .fractal_v7 import FractalV7PDXAdapter
                from .ram_telemetry import trace_ram_delta
                with trace_ram_delta("pdx_load", extra={"backend": "fractal_v7"}):
                    idx = FractalV7PDXAdapter.load_mmap(v7_dir, use_c_simd=True)
                if getattr(idx, "active_count", 0) > 0:
                    _pdx_index_cache = (current_rev, v7_mtime, idx)
                    return idx
        except Exception:
            pass

    pdx_path = DB_PATH.parent / "chunks.pdx"
    if not pdx_path.exists():
        return None
    try:
        st = pdx_path.stat()
        if st.st_size <= 0:
            return None
        mtime = st.st_mtime
    except Exception:
        return None

    current_rev = _get_rev()
    rev, cached_mtime, cached_idx = _pdx_index_cache
    if rev == current_rev and cached_mtime == mtime and cached_idx is not None:
        return cached_idx

    with _pdx_lock:
        current_rev = _get_rev()
        rev, cached_mtime, cached_idx = _pdx_index_cache
        if rev == current_rev and cached_mtime == mtime and cached_idx is not None:
            return cached_idx
        try:
            from .pdx_index import IncrementalPDXIndex
            if hasattr(IncrementalPDXIndex, "load"):
                idx = IncrementalPDXIndex.load(pdx_path)
            else:
                idx = IncrementalPDXIndex(pdx_path)
            count = 0
            try:
                count = len(idx)
            except Exception:
                for attr in ("n_vectors", "count", "size"):
                    val = getattr(idx, attr, None)
                    if isinstance(val, int):
                        count = val
                        break
                if count == 0:
                    ids_attr = getattr(idx, "ids", None)
                    if ids_attr is not None:
                        count = len(ids_attr)
            if count <= 0:
                _pdx_index_cache = (current_rev, mtime, None)
                return None
            _pdx_index_cache = (current_rev, mtime, idx)
            return idx
        except Exception:
            return None


def _fetch_chunk_meta(con, chunk_ids_list):
    """Fetch metadata for only the selected candidate chunk IDs (avoids keeping 40k+ dicts in RAM)."""
    if not chunk_ids_list:
        return []
    rows = []
    # SQLite parameter limit is 999 on older builds; batch in 900s
    for batch in _chunked(chunk_ids_list, 900):
        batch_ids = [int(cid) for cid in batch]
        placeholders = ",".join("?" for _ in batch_ids)
        sql = f"""
            SELECT k.id, k.chat_id, k.idx, k.text as full_text, c.title, c.source, c.topic_id, t.name as topic_name,
                   COALESCE(c.updated, datetime(c.src_mtime, 'unixepoch'), c.started, '') as updated
            FROM chunks k
            JOIN chats c ON k.chat_id = c.id
            LEFT JOIN topics t ON c.topic_id = t.id
            WHERE k.id IN ({placeholders})
        """
        for r in con.execute(sql, tuple(batch_ids)).fetchall():
            d = dict(r)
            dec = decompress_text(d.get("full_text"))
            d["full_text"] = dec
            d["preview"] = dec[:300]
            rows.append(d)
    missing_ids = [int(r["id"]) for r in rows if not r["full_text"]]
    if missing_ids:
        try:
            recon = reconstruct_chunks(con, missing_ids)
            for r in rows:
                if not r["full_text"]:
                    txt = recon.get(int(r["id"]), "")
                    r["full_text"] = txt
                    r["preview"] = txt[:300]
        except Exception as exc:
            logger.warning("reconstruct_chunks failed in _fetch_chunk_meta: %s", exc)
    return rows


def _fts5_safe_tokens(text: str) -> list[str]:
    _RESERVED = {"AND", "OR", "NOT", "NEAR"}
    out: list[str] = []
    seen: set[str] = set()
    for tok in re.findall(r"[A-Za-z0-9_]+", text or ""):
        if tok.upper() in _RESERVED:
            continue
        low = tok.lower()
        if low not in seen:
            seen.add(low)
            out.append(low)
    return out


def _filtered_chunk_ids(con, topic_id=None, source=None, chat_ids=None, must_words=None, workspace=None, since=None, role=None):
    """Return allowed chunk IDs from SQLite when metadata/phrase filters are active, or None if unfiltered.

    Never requires k.emb IS NOT NULL or length(k.emb) == 1536, and uses FTS5 phrase matching
    + title lookup instead of full-table INSTR(LOWER(k.text)) scans.
    """
    if topic_id is None and not source and not chat_ids and not must_words and not workspace and not since and not role:
        return None

    must_id_set: set[int] | None = None
    for raw_w in (must_words or []):
        w = (raw_w or "").strip().lower()
        if not w:
            continue
        w_ids: set[int] = set()
        toks = _fts5_safe_tokens(w)
        fts_ok = False
        if toks:
            try:
                if len(toks) > 1:
                    phrase_expr = '"' + " ".join(toks) + '"'
                elif len(toks[0]) >= 3:
                    phrase_expr = f'"{toks[0]}"*'
                else:
                    phrase_expr = f'"{toks[0]}"'
                fts_rows = con.execute(
                    "SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH ? LIMIT 5000",
                    (phrase_expr,),
                ).fetchall()
                w_ids.update(int(r[0]) for r in fts_rows)
                fts_ok = True
            except Exception:
                fts_ok = False
        # Also include chunks whose chat title contains the required phrase/word (small chats table)
        try:
            title_rows = con.execute(
                "SELECT k.id FROM chunks k JOIN chats c ON k.chat_id = c.id WHERE INSTR(LOWER(COALESCE(c.title, '')), ?) > 0 LIMIT 5000",
                (w,),
            ).fetchall()
            w_ids.update(int(r[0]) for r in title_rows)
        except Exception:
            pass
        # If FTS5 table failed completely, fall back safely on bounded recent chunks
        if not fts_ok and not w_ids:
            try:
                fb_rows = con.execute(
                    "SELECT k.id FROM chunks k WHERE INSTR(LOWER(k.text), ?) > 0 LIMIT 2000",
                    (w,),
                ).fetchall()
                w_ids.update(int(r[0]) for r in fb_rows)
            except Exception:
                pass
        if must_id_set is None:
            must_id_set = w_ids
        else:
            must_id_set &= w_ids
        if not must_id_set:
            return []

    clauses = []
    params = []
    if topic_id is not None:
        clauses.append("c.topic_id = ?")
        params.append(topic_id)
    if source:
        src_low = source.strip().lower()
        if src_low == "web":
            ph_s = ",".join("?" for _ in _WEB_SOURCES)
            clauses.append(f"LOWER(c.source) IN ({ph_s})")
            params.extend(_WEB_SOURCES)
        elif src_low == "coding":
            ph_s = ",".join("?" for _ in _CODING_SOURCES)
            clauses.append(f"LOWER(c.source) IN ({ph_s})")
            params.extend(_CODING_SOURCES)
        else:
            clauses.append("LOWER(c.source) = LOWER(?)")
            params.append(source)
    if workspace:
        clauses.append("COALESCE(c.workspace, 'default') = ?")
        params.append(workspace)
    if since:
        clauses.append("COALESCE(c.updated, c.started, '') >= ?")
        params.append(str(since).strip())
    if role:
        role_low = str(role).strip().lower()
        if role_low in ("user", "assistant", "system", "tool"):
            clauses.append("EXISTS (SELECT 1 FROM messages m WHERE m.chat_id = k.chat_id AND LOWER(m.role) = ?)")
            params.append(role_low)
    if chat_ids:
        chat_id_list = list(chat_ids)
        if len(chat_id_list) <= 900:
            placeholders = ",".join("?" for _ in chat_id_list)
            clauses.append(f"k.chat_id IN ({placeholders})")
            params.extend(chat_id_list)
        else:
            or_parts = []
            for batch in _chunked(chat_id_list, 900):
                ph = ",".join("?" for _ in batch)
                or_parts.append(f"k.chat_id IN ({ph})")
                params.extend(batch)
            clauses.append(f"({' OR '.join(or_parts)})")

    if not clauses:
        return list(must_id_set) if must_id_set is not None else None

    sql = f"SELECT k.id FROM chunks k JOIN chats c ON k.chat_id = c.id WHERE {' AND '.join(clauses)}"
    meta_ids = [int(r[0]) for r in con.execute(sql, tuple(params))]
    if must_id_set is not None:
        return [cid for cid in meta_ids if cid in must_id_set]
    return meta_ids


def _search_canvases_fts(con, domain_tokens: list[str], phrase: str = "", workspace: str | None = None, limit: int = 180) -> tuple[dict[str, dict], list[dict]]:
    """Search canvases using canvases_fts (with safe title-only fallback) instead of unindexed content LIKE."""
    from .text_hygiene import sanitize_title
    canvas_by_chat: dict[str, dict] = {}
    canvas_list: list[dict] = []
    if not domain_tokens:
        return canvas_by_chat, canvas_list

    fts_terms = [f'"{t.replace(chr(34), "")}"*' if len(t) >= 3 else f'"{t.replace(chr(34), "")}"' for t in domain_tokens[:6] if t.replace(chr(34), "")]
    if not fts_terms:
        return canvas_by_chat, canvas_list

    ws_clause = ""
    ws_params: list = []
    if workspace:
        ws_clause = " AND COALESCE(cv.workspace, 'default') = ?"
        ws_params.append(workspace)

    cv_rows = None
    try:
        if len(fts_terms) >= 2:
            and_expr = " AND ".join(fts_terms)
            cv_rows = con.execute(
                f"""SELECT cv.id, cv.chat_id, cv.title, substr(cv.content, 1, 2000) AS content, cv.type, cv.updated,
                           COALESCE(cv.workspace, 'default') AS workspace
                    FROM canvases_fts f
                    JOIN canvases cv ON cv.rowid = f.rowid
                    WHERE canvases_fts MATCH ?
                      AND length(cv.content) >= 60{ws_clause}
                    ORDER BY bm25(canvases_fts) ASC, cv.updated DESC
                    LIMIT ?""",
                (and_expr, *ws_params, int(limit)),
            ).fetchall()
        if not cv_rows:
            fts_expr = " OR ".join(fts_terms)
            cv_rows = con.execute(
                f"""SELECT cv.id, cv.chat_id, cv.title, substr(cv.content, 1, 2000) AS content, cv.type, cv.updated,
                           COALESCE(cv.workspace, 'default') AS workspace
                    FROM canvases_fts f
                    JOIN canvases cv ON cv.rowid = f.rowid
                    WHERE canvases_fts MATCH ?
                      AND length(cv.content) >= 60{ws_clause}
                    ORDER BY bm25(canvases_fts) ASC, cv.updated DESC
                    LIMIT ?""",
                (fts_expr, *ws_params, int(limit)),
            ).fetchall()
    except Exception:
        cv_rows = None

    if cv_rows is None:
        try:
            cv_like = " OR ".join("LOWER(COALESCE(cv.title, '')) LIKE ?" for _ in domain_tokens[:4])
            cv_params = [f"%{t}%" for t in domain_tokens[:4]]
            cv_rows = con.execute(
                f"""SELECT cv.id, cv.chat_id, cv.title, substr(cv.content, 1, 2000) AS content, cv.type, cv.updated,
                           COALESCE(cv.workspace, 'default') AS workspace
                    FROM canvases cv
                    WHERE ({cv_like}) AND length(cv.content) >= 60{ws_clause}
                    ORDER BY cv.updated DESC LIMIT ?""",
                (*cv_params, *ws_params, int(limit)),
            ).fetchall()
        except Exception:
            cv_rows = []

    seen_canvas_keys: set[tuple[str, str]] = set()
    for cr in cv_rows:
        c_cid = str(cr["chat_id"] or "")
        ct = sanitize_title(str(cr["title"] or ""))
        ct_low = ct.lower()
        cb = str(cr["content"] or "")
        t_cov = sum(1 for w in domain_tokens if w in ct_low) / max(len(domain_tokens), 1)
        c_boost = 0.10 + (0.08 * t_cov)
        if phrase and phrase in ct_low:
            c_boost = 0.22
        dedupe_key = (ct_low, hashlib.sha1(cb[:600].encode("utf-8", errors="ignore")).hexdigest()[:12])
        if len(canvas_list) < 6 and dedupe_key not in seen_canvas_keys:
            seen_canvas_keys.add(dedupe_key)
            canvas_list.append({
                "id": str(cr["id"] or ""),
                "chat_id": c_cid,
                "title": ct,
                "type": str(cr["type"] or ""),
                "updated": str(cr["updated"] or ""),
                "workspace": str(cr["workspace"] or "default"),
                "snippet": _query_centered_snippet(cb, domain_tokens, max_chars=220),
            })
        if not c_cid:
            continue
        prev = canvas_by_chat.get(c_cid)
        if prev is None or c_boost > prev["boost"]:
            canvas_by_chat[c_cid] = {
                "title": ct,
                "content": cb,
                "boost": c_boost,
                "title_cov": t_cov,
            }
    return canvas_by_chat, canvas_list


def _pick_substantive_snippet(con, cid, full_t: str, domain_tokens: list[str]) -> str:
    from .text_hygiene import noise_score
    raw = full_t or ""
    parts = re.split(r"\[assistant\]", raw, flags=re.IGNORECASE)
    if len(parts) > 1:
        best_seg = ""
        best_hits = -1
        for seg in parts[1:]:
            if noise_score(seg) >= 0.45:
                continue
            low = seg.lower()
            hits = sum(1 for tok in domain_tokens if tok in low)
            if hits > best_hits:
                cand = _query_centered_snippet(seg, domain_tokens, max_chars=260)
                if len(cand) >= 25:
                    best_hits = hits
                    best_seg = cand
        if best_seg:
            return best_seg
    return _query_centered_snippet(raw, domain_tokens, max_chars=260)


def _search(
    con,
    q: str,
    k: int = 25,
    sort: str = "relevance",
    mode: str = "hybrid",
    group_by: str = "chat",
    must_contain: str = "",
    min_score: float = 0.0,
    topic_id: int = None,
    source: str = None,
    chat_ids=None,
    workspace: str = None,
    rerank: bool = False,
    offset: int = 0,
    include_weak: bool = False,
    include_text: bool = True,
    return_meta: bool = False,
    role: str = None,
    since: str = None,
):
    from .text_hygiene import _STOPWORDS as _HYG_STOP, clean_display_snippet, noise_score, sanitize_title

    q = (q or "").strip()
    k = max(1, min(int(k or 25), 200))
    offset = max(0, int(offset or 0))
    if not q:
        if return_meta:
            return {
                "results": [],
                "total": 0,
                "total_count": 0,
                "offset": offset,
                "degraded": None,
                "diagnostics": {},
                "canvases": [],
            }
        return []

    # Parse quoted terms in query as mandatory: e.g. "god" "goal" -> must_contain
    quoted = re.findall(r'"([^"]+)"', q)
    clean_q = re.sub(r'"[^"]+"', ' ', q).strip() or q
    must_list = list(quoted)
    if must_contain:
        must_list.extend([w.strip() for w in re.split(r'[,; ]+', must_contain) if w.strip()])
    must_words = [w.lower() for w in must_list if len(w) > 1]

    # Retain 2-char domain terms (Q1..Q7, UI, DB, AI, 3D, OS, JS, TS) while stripping filler stopwords
    _STOP_2 = {"in", "on", "at", "to", "of", "is", "it", "as", "or", "by", "an", "be", "we", "he", "if", "so", "no", "do", "up", "my", "me"}
    clean_tokens = [
        w for w in re.findall(r"[a-zA-Z0-9]+", q.lower())
        if len(w) > 2 or (len(w) == 2 and w not in _STOP_2)
    ]
    domain_tokens = [w for w in clean_tokens if w not in _SEARCH_STOPWORDS and w not in _HYG_STOP] or clean_tokens
    phrase = " ".join(domain_tokens) if len(domain_tokens) >= 2 else ""
    has_coding_hint = any(w in _CODING_HINT_TOKENS for w in domain_tokens)
    src_filter_low = (source or "").strip().lower()

    degraded: str | None = None
    diagnostics: dict = {"engine": "legacy_fallback", "mode": mode}

    fts_dict = {}
    if domain_tokens and mode in ("hybrid", "exact", "semantic"):
        # Prefix wildcard on >=3-char tokens avoids FTS5 trailing-punctuation misses
        fts_terms = [f'"{t}"*' if len(t) >= 3 else f'"{t}"' for t in domain_tokens]
        if mode in ("hybrid", "exact"):
            try:
                if len(fts_terms) >= 2:
                    and_q = " AND ".join(fts_terms)
                    and_rows = con.execute(
                        "SELECT rowid, bm25(chunks_fts) as rank FROM chunks_fts WHERE chunks_fts MATCH ? ORDER BY rank ASC LIMIT 400",
                        (and_q,),
                    ).fetchall()
                    for r in and_rows:
                        fts_dict[r[0]] = r[1]
                or_q = " OR ".join(fts_terms)
                fts_rows = con.execute(
                    "SELECT rowid, bm25(chunks_fts) as rank FROM chunks_fts WHERE chunks_fts MATCH ? ORDER BY rank ASC LIMIT 1000",
                    (or_q,),
                ).fetchall()
                for r in fts_rows:
                    if r[0] not in fts_dict:
                        fts_dict[r[0]] = r[1]
            except Exception:
                pass

    allowed = _filtered_chunk_ids(
        con,
        topic_id=topic_id,
        source=source,
        chat_ids=chat_ids,
        must_words=must_words,
        workspace=workspace,
        since=since,
        role=role,
    )
    allowed_set = set(allowed) if allowed is not None else None

    effective_mode = mode
    sim_by_id: dict[int, float] = {}
    meta_rows = []

    if mode == "exact":
        diagnostics["engine"] = "fts5_exact"
        cand_ids = list(fts_dict.keys())
        if allowed_set is not None:
            cand_ids = [cid for cid in cand_ids if cid in allowed_set]
        if cand_ids:
            meta_rows = _fetch_chunk_meta(con, cand_ids)
    else:
        qv = None
        try:
            qv = embed_query(clean_q)
        except Exception as exc:
            degraded = "lexical_only"
            diagnostics["engine"] = "lexical_only"
            diagnostics["embed_error"] = str(exc)

        chunk_ids, mat, abtt_mean, scales_f32 = (np.zeros(0, dtype=np.int64), None, None, None)
        pdx_idx = None
        use_pdx_core = False
        if qv is not None:
            pdx_idx = _get_pdx_index(con)
            if (
                pdx_idx is not None
                and getattr(pdx_idx, "is_fitted", False)
                and getattr(pdx_idx, "active_count", 0) > 0
            ):
                use_pdx_core = True
                diagnostics["engine"] = "pdx_core"
            else:
                chunk_ids, mat, abtt_mean, scales_f32 = _get_chunk_index(con, return_abtt=True, return_scales=True)
                if mat is None or len(chunk_ids) == 0:
                    degraded = "lexical_only"
                    diagnostics["engine"] = "lexical_only"
                    diagnostics["embed_matrix_empty"] = True
                else:
                    diagnostics["engine"] = "int8_vector"

        if degraded == "lexical_only":
            # Graceful lexical fallback when embedder fails or chunk embeddings are empty
            if not fts_dict and domain_tokens:
                fts_terms = [f'"{t}"*' if len(t) >= 3 else f'"{t}"' for t in domain_tokens]
                try:
                    fts_rows = con.execute(
                        "SELECT rowid, bm25(chunks_fts) as rank FROM chunks_fts WHERE chunks_fts MATCH ? ORDER BY rank ASC LIMIT 1000",
                        (" OR ".join(fts_terms),),
                    ).fetchall()
                    fts_dict = {r[0]: r[1] for r in fts_rows}
                except Exception:
                    pass
            effective_mode = "exact"
            cand_ids = list(fts_dict.keys())
            if allowed_set is not None:
                cand_ids = [cid for cid in cand_ids if cid in allowed_set]
            if cand_ids:
                meta_rows = _fetch_chunk_meta(con, cand_ids)
        else:
            n_sub = 0
            sub_ids = np.zeros(0, dtype=np.int64)
            sims = np.zeros(0, dtype=np.float32)

            if use_pdx_core:
                p_cids, _p_chats, p_scores, _ = pdx_idx.search(
                    qv,
                    con=con,
                    top_k=max((k + offset) * 25, 500),
                    workspace=workspace,
                    return_bg_sample=False,
                )
                sim_by_id = {
                    int(cid): float(sc)
                    for cid, sc in zip(p_cids.tolist(), p_scores.tolist())
                    if (allowed_set is None or int(cid) in allowed_set)
                }
            else:
                if allowed is not None:
                    if not allowed:
                        sub_ids = np.zeros(0, dtype=np.int64)
                        sub_mat = np.zeros((0, 384), dtype=np.int8)
                        sub_scales = np.zeros(0, dtype=np.float32)
                    else:
                        mask = np.isin(chunk_ids, np.asarray(allowed, dtype=np.int64))
                        sub_ids = chunk_ids[mask]
                        sub_mat = mat[mask]
                        sub_scales = scales_f32[mask] if scales_f32 is not None else np.full(len(sub_ids), 1.0 / 127.0, dtype=np.float32)
                else:
                    sub_ids = chunk_ids
                    sub_mat = mat
                    sub_scales = scales_f32 if scales_f32 is not None else np.full(len(sub_ids), 1.0 / 127.0, dtype=np.float32)

                n_sub = len(sub_ids)
                if n_sub > 0:
                    qv_eff = np.asarray(qv, dtype=np.float32).reshape(-1)
                    if abtt_mean is not None:
                        q_c = qv_eff - np.asarray(abtt_mean, dtype=np.float32).reshape(-1)
                        qv_eff = (q_c / (float(np.linalg.norm(q_c)) + 1e-12)).astype(np.float32)
                    sims = np.empty(n_sub, dtype=np.float32)
                    for s in range(0, n_sub, 8192):
                        e = min(s + 8192, n_sub)
                        sims[s:e] = (sub_mat[s:e].astype(np.float32) * sub_scales[s:e, None]) @ qv_eff

                    cand_limit = min(n_sub, max((k + offset) * 25, 500))
                    if n_sub > cand_limit:
                        top_idx = np.argpartition(-sims, cand_limit - 1)[:cand_limit]
                    else:
                        top_idx = np.arange(n_sub)

                    sim_by_id = {int(sub_ids[idx]): float(sims[idx]) for idx in top_idx}

            # Include FTS5 matches (including un-embedded chunks) in hybrid mode
            if fts_dict:
                if allowed_set is not None:
                    extra_fts = [cid for cid in fts_dict if cid in allowed_set and cid not in sim_by_id]
                else:
                    extra_fts = [cid for cid in fts_dict if cid not in sim_by_id]
                if extra_fts:
                    if n_sub > 0 and mat is not None:
                        extra_mask = np.isin(sub_ids, np.asarray(extra_fts, dtype=np.int64))
                        for idx in np.flatnonzero(extra_mask):
                            sim_by_id[int(sub_ids[idx])] = float(sims[idx])
                    for cid in extra_fts:
                        if cid not in sim_by_id:
                            sim_by_id[cid] = 0.0

            if sim_by_id:
                meta_rows = _fetch_chunk_meta(con, list(sim_by_id.keys()))

    # Precompute matching Canvases per chat_id via canvases_fts
    canvas_by_chat, canvas_list = _search_canvases_fts(
        con, domain_tokens, phrase=phrase, workspace=workspace, limit=180
    )

    # Precompute Reciprocal Rank Fusion (RRF, k=60) rank maps
    sem_ranks = {cid_k: rank + 1 for rank, (cid_k, _) in enumerate(sorted(sim_by_id.items(), key=lambda x: x[1], reverse=True))}
    fts_ranks = {cid_k: rank + 1 for rank, (cid_k, _) in enumerate(sorted(fts_dict.items(), key=lambda x: x[1]))}
    _RRF_K = 60
    _RRF_MAX = 2.0 / (_RRF_K + 1)

    candidates = []
    for r in meta_rows:
        cid = r["id"]
        preview = r["preview"] or ""
        full_text = r["full_text"] if "full_text" in r.keys() and r["full_text"] else preview
        title = r["title"] or r["chat_id"]
        t_lower = (full_text + " " + title).lower()
        if must_words and not all(w in t_lower for w in must_words):
            continue

        sim = sim_by_id.get(cid, 0.0)
        bm = fts_dict.get(cid)
        token_hits = sum(1 for w in domain_tokens if w in t_lower)
        token_ratio = token_hits / max(len(domain_tokens), 1)

        title = sanitize_title(title)
        title_low = title.lower()
        title_hits = sum(1 for w in domain_tokens if w in title_low) / max(len(domain_tokens), 1)
        ns = noise_score(full_text)
        n_pen = round(0.35 * ns, 3) if ns >= 0.35 else 0.0
        full_low = full_text.lower()
        phrase_boost = 0.0
        if phrase:
            if phrase in title_low:
                phrase_boost += 0.18
            elif phrase in full_low:
                phrase_boost += 0.12

        if effective_mode == "exact":
            if bm is None:
                continue
            bm_norm = min(1.0, math.log1p(abs(bm)) / 3.5)
            raw_score = (0.42 * bm_norm) + (0.28 * token_ratio) + (0.22 * title_hits) + phrase_boost - n_pen
        elif effective_mode == "semantic":
            sem_floor = 0.20 if include_weak else 0.35
            if min_score == 0 and sim < sem_floor:
                continue
            raw_score = sim + (0.5 * phrase_boost) - n_pen
        else:  # hybrid
            hyb_floor = 0.22 if include_weak else 0.38
            if min_score == 0 and bm is None and token_hits == 0 and sim < hyb_floor:
                continue
            s_rank = sem_ranks.get(cid)
            f_rank = fts_ranks.get(cid)
            rrf = (1.0 / (_RRF_K + s_rank) if s_rank else 0.0) + (1.0 / (_RRF_K + f_rank) if f_rank else 0.0)
            rrf_norm = rrf / _RRF_MAX
            raw_score = (rrf_norm * 0.58) + (sim * 0.18) + (token_ratio * 0.12) + (title_hits * 0.10) + phrase_boost - n_pen
            if token_ratio == 1.0 and len(domain_tokens) >= 2:
                raw_score += 0.05

        src_val = (r["source"] or "gemini").lower()
        if src_filter_low != "coding" and not has_coding_hint and src_val in _CODING_SOURCES:
            raw_score *= 0.82
        raw_score = max(0.0, min(1.0, raw_score))

        final_score = round(raw_score, 3)
        if min_score > 0 and final_score < min_score:
            continue

        candidates.append({
            "id": cid,
            "chat_id": r["chat_id"],
            "title": title,
            "idx": r["idx"],
            "preview": preview,
            "updated": r["updated"],
            "source": r["source"] or "gemini",
            "topic_id": r["topic_id"],
            "topic_name": r["topic_name"] or "",
            "_raw_score": raw_score,
            "_noise": ns,
            "score": final_score,
            "sim": round(sim, 3),
            "has_fts": bm is not None,
        })

    total_count = 0
    if group_by == "chat":
        chats_map = {}
        for c in candidates:
            cid = c["chat_id"]
            if cid not in chats_map:
                chats_map[cid] = {
                    "chat_id": cid,
                    "title": c["title"],
                    "updated": c["updated"],
                    "source": c["source"],
                    "topic_id": c["topic_id"],
                    "topic_name": c["topic_name"],
                    "best_chunk": c,
                    "snip_chunk": c,
                    "matching_chunks": 1,
                    "max_score": c["score"],
                }
            else:
                chats_map[cid]["matching_chunks"] += 1
                if c["score"] > chats_map[cid]["max_score"]:
                    chats_map[cid]["max_score"] = c["score"]
                    chats_map[cid]["best_chunk"] = c
                cur_snip = chats_map[cid]["snip_chunk"]
                if (cur_snip.get("_noise", 0) >= 0.35 and c.get("_noise", 0) < 0.35) or (
                    c.get("_noise", 0) < 0.35 and c["score"] > cur_snip["score"]
                ):
                    chats_map[cid]["snip_chunk"] = c

        chat_results = []
        for cid, data in chats_map.items():
            best = data["best_chunk"]
            snip_c = best if best.get("_noise", 0) < 0.55 else data["snip_chunk"]
            cv_hit = canvas_by_chat.get(cid)
            cv_boost = cv_hit["boost"] if cv_hit else 0.0
            # Tiny diminishing-returns tiebreaker so huge chats cannot bury a better 1-chunk match
            multi_boost = min(0.012, math.log1p(max(0, data["matching_chunks"] - 1)) * 0.002)
            final_score = round(min(1.0, data["max_score"] + multi_boost + cv_boost), 3)
            res_item = {
                "chat_id": cid,
                "title": data["title"],
                "chunk_id": snip_c["id"],
                "preview": snip_c["preview"],
                "idx": best["idx"],
                "updated": data["updated"],
                "source": data["source"],
                "topic_id": data["topic_id"],
                "topic_name": data["topic_name"],
                "score": final_score,
                "matching_chunks": data["matching_chunks"],
            }
            if cv_hit:
                res_item["matched_canvas_title"] = cv_hit["title"]
            chat_results.append(res_item)

        if sort == "recent":
            chat_results.sort(key=lambda x: (x["updated"] or "", x["score"]), reverse=True)
        else:
            chat_results.sort(key=lambda x: x["score"], reverse=True)
        total_count = len(chat_results)
        top_items = chat_results[offset : offset + k]
    else:
        if sort == "recent":
            candidates.sort(key=lambda x: (x["updated"] or "", x.get("_raw_score", x["score"])), reverse=True)
        else:
            candidates.sort(key=lambda x: x.get("_raw_score", x["score"]), reverse=True)
        total_count = len(candidates)
        top_items = candidates[offset : offset + k]
        for it in top_items:
            it.pop("_raw_score", None)
            it.pop("_noise", None)

    meta_text_by_id = {int(r["id"]): (r.get("full_text") or r.get("preview") or "") for r in meta_rows if r.get("id") is not None}

    # Optional Stage-2 cross-encoder reranking on top candidates
    if (rerank or mode == "rerank") and top_items and q:
        cand_ids = [it.get("chunk_id", it.get("id")) for it in top_items if it.get("chunk_id", it.get("id")) is not None]
        if cand_ids:
            missing_rr = [int(cid) for cid in cand_ids if not meta_text_by_id.get(int(cid))]
            if missing_rr:
                meta_text_by_id.update(reconstruct_chunks(con, missing_rr))
            docs = [meta_text_by_id.get(int(cid), it.get("preview", "")) for cid, it in zip(cand_ids, top_items)]
            try:
                rr_scores = rerank_texts(q, docs)
            except Exception as exc:
                logger.debug("rerank_texts failed: %s", exc)
                rr_scores = None
            if rr_scores is not None and len(rr_scores) == len(top_items):
                for it, rs in zip(top_items, rr_scores):
                    it["rerank_score"] = round(float(rs), 4)
                top_items.sort(key=lambda x: x.get("rerank_score", x.get("score", 0.0)), reverse=True)

    # Fetch authentic full text only for the final top-k items
    if top_items:
        chunk_ids = [it.get("chunk_id", it.get("id")) for it in top_items if it.get("chunk_id", it.get("id")) is not None]
        if chunk_ids:
            missing_ft = [int(cid) for cid in chunk_ids if not meta_text_by_id.get(int(cid))]
            if missing_ft:
                meta_text_by_id.update(reconstruct_chunks(con, missing_ft))
            for it in top_items:
                cid = it.get("chunk_id", it.get("id"))
                full_t = meta_text_by_id.get(int(cid), it.get("preview", "")) if cid is not None else it.get("preview", "")
                if include_text:
                    it["text"] = full_t
                snip = _pick_substantive_snippet(con, cid, full_t, domain_tokens)
                cv_hit = canvas_by_chat.get(it.get("chat_id", ""))
                if cv_hit and (len(snip) < 35 or noise_score(full_t) >= 0.45 or cv_hit["title_cov"] >= 0.5):
                    cv_snip = _query_centered_snippet(cv_hit["content"], domain_tokens, max_chars=220)
                    if len(cv_snip) >= 25:
                        snip = f"🎨 [Canvas: {cv_hit['title']}] {cv_snip}"
                it["snippet"] = snip
                it.pop("chunk_id", None)
                it.pop("preview", None)

    if return_meta:
        _attach_chat_artifacts_summary(con, top_items)
        return {
            "results": _attach_chat_annotations(con, top_items),
            "total": total_count,
            "total_count": total_count,
            "offset": offset,
            "degraded": degraded,
            "diagnostics": diagnostics,
            "canvases": canvas_list,
        }
    return top_items


_prod_search_engine_lock = threading.Lock()
_prod_search_engine_instance = None


def _get_production_search_engine():
    global _prod_search_engine_instance
    if _prod_search_engine_instance is not None:
        return _prod_search_engine_instance
    with _prod_search_engine_lock:
        if _prod_search_engine_instance is not None:
            return _prod_search_engine_instance
        try:
            from .search_engine import ProductionSearchEngine
            _prod_search_engine_instance = ProductionSearchEngine()
        except Exception:
            _prod_search_engine_instance = None
        return _prod_search_engine_instance


from concurrent.futures import ThreadPoolExecutor as _EmbedPoolExecutor, TimeoutError as _EmbedTimeoutError
_QUERY_EMBED_POOL = _EmbedPoolExecutor(max_workers=1)
_QUERY_EMBED_INFLIGHT = threading.Event()


_EMBED_COOLDOWN_UNTIL: float = 0.0


def _embed_query_bounded(text: str, timeout_s: float = 3.5):
    global _EMBED_COOLDOWN_UNTIL
    if time.monotonic() < _EMBED_COOLDOWN_UNTIL:
        raise TimeoutError("Embedding worker in cooldown; degraded to lexical_only")
    if _QUERY_EMBED_INFLIGHT.is_set():
        raise TimeoutError("Embedding model warming/busy; degraded to lexical_only")
    _QUERY_EMBED_INFLIGHT.set()

    def _run():
        try:
            return embed_query(text)
        finally:
            _QUERY_EMBED_INFLIGHT.clear()

    try:
        fut = _QUERY_EMBED_POOL.submit(_run)
    except Exception:
        _QUERY_EMBED_INFLIGHT.clear()
        raise
    try:
        return fut.result(timeout=timeout_s)
    except _EmbedTimeoutError:
        _EMBED_COOLDOWN_UNTIL = time.monotonic() + 45.0
        try:
            from .ram_telemetry import log_ram_event
            log_ram_event("embed_query_timeout", extra={"timeout_s": timeout_s, "q_len": len(text or "")})
        except Exception:
            pass
        raise TimeoutError("Embedding model warming/busy; degraded to lexical_only")


@app.get("/api/search")
def search(
    q: str = "",
    k: int = 25,
    limit: Optional[int] = None,
    sort: str = "relevance",
    mode: str = "hybrid",
    group_by: str = "chat",
    must_contain: str = "",
    min_score: float = 0.0,
    topic_id: int = None,
    source: str = None,
    workspace: str = None,
    rerank: bool = False,
    offset: int = 0,
    include_weak: bool = False,
    include_text: bool = True,
    role: str = None,
    since: str = None,
    con=Depends(get_con),
):
    q_str = (q or "").strip()
    effective_k = limit if limit is not None else k
    k = max(1, min(int(effective_k if effective_k is not None else 25), 200))
    offset = max(0, int(offset or 0))
    if not math.isfinite(min_score):
        min_score = 0.0
    if not q_str:
        return {
            "results": [],
            "total": 0,
            "total_count": 0,
            "offset": offset,
            "degraded": None,
            "diagnostics": {},
            "canvases": [],
        }

    engine = _get_production_search_engine()
    if engine is not None:
        try:
            pdx_idx = _get_pdx_index(con)
            use_pdx = bool(
                pdx_idx is not None
                and getattr(pdx_idx, "is_fitted", False)
                and getattr(pdx_idx, "active_count", 0) > 0
            )
            if use_pdx:
                emb_ids, emb_mat, abtt_mean, emb_scales = (np.zeros(0, dtype=np.int64), None, None, None)
            else:
                emb_ids, emb_mat, abtt_mean, emb_scales = _get_chunk_index(con, return_abtt=True, return_scales=True)
            embed_failed = {"flag": False, "error": None}

            def _safe_embed(text: str):
                try:
                    return _embed_query_bounded(text, timeout_s=3.5)
                except Exception as exc:
                    embed_failed["flag"] = True
                    embed_failed["error"] = str(exc)
                    return None

            sp = get_scribe_db_path()
            query_scribe = bool(sp.exists() and sp != DB_PATH and (not source or source.lower() == "scribe"))
            search_kwargs = dict(
                mode=mode,
                limit=(k + offset) if query_scribe else k,
                offset=0 if query_scribe else offset,
                group_by=group_by,
                source=source,
                workspace=workspace,
                topic_id=topic_id,
                must_contain=must_contain,
                min_score=min_score,
                include_weak=include_weak,
                role=role,
                since=since,
                embed_fn=_safe_embed,
                emb_ids=emb_ids,
                emb_mat=emb_mat,
                abtt_mean=abtt_mean,
                emb_is_abtt_int8=True,
            )
            try:
                _sig_params = inspect.signature(engine.search).parameters
                if pdx_idx is not None and "pdx_index" in _sig_params:
                    search_kwargs["pdx_index"] = pdx_idx
                if emb_scales is not None and "emb_scales" in _sig_params:
                    search_kwargs["emb_scales"] = emb_scales
            except Exception:
                pass
            res = engine.search(con, q_str, **search_kwargs)
            items = list(res.get("results") or [])
            scribe_total_extra = 0
            if query_scribe:
                s_con = None
                try:
                    s_con = connect_scribe(init=False)
                    has_chats = s_con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chats'").fetchone()
                    if has_chats:
                        s_kwargs = dict(search_kwargs)
                        s_kwargs["limit"] = k + offset
                        s_kwargs["offset"] = 0
                        s_kwargs.pop("emb_ids", None)
                        s_kwargs.pop("emb_mat", None)
                        s_kwargs.pop("abtt_mean", None)
                        s_kwargs.pop("emb_scales", None)
                        s_kwargs.pop("pdx_index", None)
                        s_res = engine.search(s_con, q_str, **s_kwargs)
                        s_items = list(s_res.get("results") or [])
                        if s_items:
                            scribe_total_extra = int(s_res.get("total_count", len(s_items)))
                            s_missing = [
                                int(it["chunk_id"])
                                for it in s_items
                                if it.get("chunk_id") is not None
                                and (not str(it.get("snippet") or "").strip() or (include_text and not str(it.get("text") or "").strip()))
                            ]
                            if s_missing:
                                try:
                                    s_recon = reconstruct_chunks(s_con, s_missing)
                                    for it in s_items:
                                        cid_val = it.get("chunk_id")
                                        if cid_val is None:
                                            continue
                                        rt = s_recon.get(int(cid_val), "")
                                        if rt:
                                            if include_text and not str(it.get("text") or "").strip():
                                                it["text"] = rt
                                            if not str(it.get("snippet") or "").strip():
                                                it["snippet"] = _pick_substantive_snippet(s_con, cid_val, rt, _fts5_safe_tokens(q_str))
                                except Exception:
                                    pass
                            seen_keys = {(str(it.get("chat_id") or ""), str(it.get("chunk_id") or "")) for it in items}
                            for it in s_items:
                                it.setdefault("db", "scribe")
                                key = (str(it.get("chat_id") or ""), str(it.get("chunk_id") or ""))
                                if key not in seen_keys:
                                    seen_keys.add(key)
                                    items.append(it)
                            if sort == "recent":
                                items.sort(key=lambda x: (x.get("updated") or "", x.get("score", 0.0)), reverse=True)
                            else:
                                items.sort(key=lambda x: float(x.get("score") or 0.0), reverse=True)
                    items = items[offset : offset + k]
                except Exception:
                    items = items[offset : offset + k]
                finally:
                    if s_con is not None:
                        s_con.close()
            if sort == "recent" and items:
                items.sort(key=lambda x: (x.get("updated") or "", x.get("score", 0.0)), reverse=True)
            if (rerank or mode == "rerank") and items:
                docs = [str(it.get("text") or it.get("snippet") or it.get("title") or "") for it in items]
                try:
                    rr_scores = rerank_texts(q_str, docs)
                except Exception:
                    rr_scores = None
                if rr_scores is not None and len(rr_scores) == len(items):
                    for it, rs in zip(items, rr_scores):
                        it["rerank_score"] = round(float(rs), 4)
                    items.sort(key=lambda x: x.get("rerank_score", x.get("score", 0.0)), reverse=True)
            domain_tokens = _fts5_safe_tokens(q_str)
            main_items = [it for it in items if it.get("db") != "scribe"]
            missing_cids = [
                int(it["chunk_id"])
                for it in main_items
                if it.get("chunk_id") is not None
                and (not str(it.get("snippet") or "").strip() or (include_text and not str(it.get("text") or "").strip()))
            ]
            if missing_cids:
                try:
                    recon_map = reconstruct_chunks(con, missing_cids)
                    for it in main_items:
                        cid_val = it.get("chunk_id")
                        if cid_val is None:
                            continue
                        recon_t = recon_map.get(int(cid_val), "")
                        if not recon_t:
                            continue
                        if include_text and not str(it.get("text") or "").strip():
                            it["text"] = recon_t
                        if not str(it.get("snippet") or "").strip():
                            it["snippet"] = _pick_substantive_snippet(con, cid_val, recon_t, domain_tokens)
                except Exception:
                    pass
            if not include_text:
                for it in items:
                    if not it.get("snippet") and it.get("text"):
                        it["snippet"] = str(it["text"])[:260]
                    it.pop("text", None)
            phrase = " ".join(domain_tokens) if len(domain_tokens) >= 2 else ""
            _, canvas_list = _search_canvases_fts(
                con, domain_tokens, phrase=phrase, workspace=workspace, limit=20
            )
            degraded = res.get("degraded")
            if degraded is None and (embed_failed["flag"] or (mode != "exact" and not use_pdx and (emb_mat is None or len(emb_ids) == 0))):
                degraded = "lexical_only"
            diagnostics = dict(res.get("diagnostics") or {})
            if embed_failed["error"]:
                diagnostics["embed_error"] = embed_failed["error"]
            _attach_chat_artifacts_summary(con, main_items)
            _attach_chat_annotations(con, main_items)
            total_count = int(res.get("total_count", len(items))) + int(locals().get("scribe_total_extra", 0))
            return {
                "results": items,
                "total": total_count,
                "total_count": total_count,
                "offset": offset,
                "degraded": degraded,
                "diagnostics": diagnostics,
                "canvases": canvas_list,
            }
        except Exception as exc:
            logger.warning("ProductionSearchEngine failed, falling back to _search: %s", exc)
            _fallback_res = _search(
                con,
                q_str,
                k=k,
                sort=sort,
                mode=mode,
                group_by=group_by,
                must_contain=must_contain,
                min_score=min_score,
                topic_id=topic_id,
                source=source,
                workspace=workspace,
                rerank=rerank,
                offset=offset,
                include_weak=include_weak,
                include_text=include_text,
                return_meta=True,
                role=role,
                since=since,
            )
            if isinstance(_fallback_res, dict):
                _diag = dict(_fallback_res.get("diagnostics") or {})
                _diag["fallback_from"] = "ProductionSearchEngine"
                _diag["fallback_error"] = str(exc)[:200]
                _fallback_res["diagnostics"] = _diag
            return _fallback_res

    return _search(
        con,
        q_str,
        k=k,
        sort=sort,
        mode=mode,
        group_by=group_by,
        must_contain=must_contain,
        min_score=min_score,
        topic_id=topic_id,
        source=source,
        workspace=workspace,
        rerank=rerank,
        offset=offset,
        include_weak=include_weak,
        include_text=include_text,
        return_meta=True,
        role=role,
        since=since,
    )



@app.get("/api/search/stream")
async def search_stream(
    request: Request,
    q: str = "",
    k: int = 25,
    limit: Optional[int] = None,
    sort: str = "relevance",
    mode: str = "hybrid",
    group_by: str = "chat",
    must_contain: str = "",
    min_score: float = 0.0,
    topic_id: int = None,
    source: str = None,
    workspace: str = None,
    rerank: bool = False,
    offset: int = 0,
    include_weak: bool = False,
    include_text: bool = True,
    role: str = None,
    since: str = None,
):
    """2-stage SSE streaming search: instant FTS5 lexical hits first, then full hybrid/semantic."""
    q_str = (q or "").strip()
    effective_k = limit if limit is not None else k
    k = max(1, min(int(effective_k if effective_k is not None else 25), 200))
    offset = max(0, int(offset or 0))
    if not math.isfinite(min_score):
        min_score = 0.0
    mode_norm = (mode or "hybrid").strip().lower()

    def _sse(payload: dict) -> str:
        return "data: " + json.dumps(payload, ensure_ascii=False, default=str) + "\n\n"

    async def _gen():
        if not q_str:
            yield _sse({
                "stage": "final",
                "done": True,
                "results": [],
                "total": 0,
                "total_count": 0,
                "offset": offset,
                "degraded": None,
                "diagnostics": {},
                "canvases": [],
            })
            return

        def _run_search_stage(stage_mode: str, stage_rerank: bool, stage_offset: int):
            stage_con = connect()
            try:
                return search(
                    q=q_str,
                    k=k,
                    sort=sort,
                    mode=stage_mode,
                    group_by=group_by,
                    must_contain=must_contain,
                    min_score=min_score,
                    topic_id=topic_id,
                    source=source,
                    workspace=workspace,
                    rerank=stage_rerank,
                    offset=stage_offset,
                    include_weak=include_weak,
                    include_text=include_text,
                    role=role,
                    since=since,
                    con=stage_con,
                )
            finally:
                stage_con.close()

        try:
            stage1_error: str | None = None
            # Stage 1: Instant lexical FTS5 pass when hybrid/semantic on first page
            if mode_norm in ("hybrid", "semantic") and offset == 0:
                t0 = time.time()
                try:
                    lex_res = await asyncio.to_thread(_run_search_stage, "exact", False, 0)
                    if isinstance(lex_res, dict):
                        lex_payload = dict(lex_res)
                    else:
                        lex_payload = {"results": list(lex_res or []), "total_count": len(lex_res or [])}
                    lex_payload["stage"] = "lexical"
                    lex_payload["done"] = False
                    lex_payload["elapsed_ms"] = round((time.time() - t0) * 1000.0, 2)
                    yield _sse(lex_payload)
                except Exception as exc:
                    stage1_error = str(exc)
                    logger.warning("search_stream Stage 1 lexical pass failed: %s", exc)
                    yield _sse({
                        "stage": "lexical",
                        "done": False,
                        "results": [],
                        "total_count": 0,
                        "diagnostics": {"stage1_error": stage1_error},
                        "elapsed_ms": round((time.time() - t0) * 1000.0, 2),
                    })

            if await request.is_disconnected():
                return

            # Stage 2: Full requested search mode (hybrid / semantic / exact)
            t1 = time.time()
            final_res = await asyncio.to_thread(_run_search_stage, mode_norm, rerank, offset)
            if isinstance(final_res, dict):
                final_payload = dict(final_res)
            else:
                final_payload = {"results": list(final_res or []), "total_count": len(final_res or [])}
            if stage1_error:
                final_payload.setdefault("diagnostics", {})["stage1_error"] = stage1_error
            final_payload["stage"] = "final"
            final_payload["done"] = True
            final_payload["elapsed_ms"] = round((time.time() - t1) * 1000.0, 2)
            yield _sse(final_payload)
        except Exception as exc:
            yield _sse({"stage": "error", "done": True, "error": str(exc)})

    return StreamingResponse(
        _gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )

@app.get("/api/topics")
def list_topics(con=Depends(get_con)):
    rows = con.execute("""
        SELECT t.id, t.name, count(c.id) as count
        FROM topics t
        LEFT JOIN chats c ON t.id = c.topic_id
        GROUP BY t.id
        HAVING count > 0
        ORDER BY count DESC, t.name ASC
    """).fetchall()
    return [dict(r) for r in rows]


@app.get("/api/sources")
def list_sources(con=Depends(get_con)):
    rows = con.execute("SELECT DISTINCT source FROM chats WHERE source IS NOT NULL ORDER BY source").fetchall()
    return [r[0] for r in rows]



@app.post("/api/pack")
def pack(body: dict = Body(...), con=Depends(get_con)):
    """Build a paste-ready context pack.
    body: {query?: str, chat_ids?: [..], topic_id?: int, max_chars?: int}"""
    max_chars = _parse_int(body.get("max_chars"), 6000, min_val=200, max_val=500000, name="max_chars")
    full_raw = bool(body.get("full", False))
    raw_ids = body.get("chat_ids")
    if raw_ids is None:
        ids = []
    elif isinstance(raw_ids, list):
        ids = [str(i).strip() for i in raw_ids if i is not None and str(i).strip()]
    else:
        raise HTTPException(400, detail="chat_ids must be a list")
    if body.get("topic_id") is not None:
        tid_val = _parse_int(body.get("topic_id"), 0, name="topic_id")
        ids += [r["id"] for r in con.execute("SELECT id FROM chats WHERE topic_id=?", (tid_val,))]
    # Deduplicate while preserving selection order
    ids = list(dict.fromkeys(ids))
    q = str(body.get("query") or "").strip()

    try:
        from .arm_organize import ensure_organize_columns
        ensure_organize_columns(con)
    except Exception:
        pass

    def _load_chat_meta(target_ids: list[str]) -> dict[str, dict]:
        meta: dict[str, dict] = {}
        if not target_ids:
            return meta
        for batch in _chunked(target_ids, 900):
            ph = ",".join("?" for _ in batch)
            try:
                rows = con.execute(
                    f"SELECT id, title, started, COALESCE(summary, '') AS summary, "
                    f"COALESCE(project_name, '') AS project_name FROM chats WHERE id IN ({ph})",
                    tuple(batch),
                ).fetchall()
            except Exception:
                rows = con.execute(
                    f"SELECT id, title, started, '' AS summary, '' AS project_name FROM chats WHERE id IN ({ph})",
                    tuple(batch),
                ).fetchall()
            for r in rows:
                meta[str(r["id"])] = {
                    "title": str(r["title"] or r["id"]),
                    "started": str(r["started"] or ""),
                    "summary": str(r["summary"] or "").strip(),
                    "project_name": str(r["project_name"] or "").strip(),
                }
        return meta

    parts, used = [], 0
    header = "Context from my previous chats (use as background; ask if anything is unclear):\n"
    used = len(header)

    if q and ids:
        # Targeted multi-chat pack: include saved summary + top query-matching chunks per selected chat
        meta_by_id = _load_chat_meta(ids)
        hits = _search(
            con,
            q,
            k=max(24, min(120, len(ids) * 6)),
            group_by="chunk",
            chat_ids=ids,
            include_weak=True,
        )
        hits_by_chat: dict[str, list[dict]] = {}
        seen_snip: set[tuple[str, str]] = set()
        for h in hits:
            hcid = str(h.get("chat_id") or "")
            if not hcid:
                continue
            body_txt = (h.get("text") or h.get("snippet") or "").strip()
            if not body_txt:
                continue
            sig = (hcid, body_txt[:160])
            if sig in seen_snip:
                continue
            seen_snip.add(sig)
            bucket = hits_by_chat.setdefault(hcid, [])
            if len(bucket) < 3:
                bucket.append(h)

        per_chat_budget = max(400, (max_chars - used) // max(1, len(ids)))
        for idx_c, cid in enumerate(ids):
            c = meta_by_id.get(cid)
            if not c:
                continue
            remaining_chats = max(1, len(ids) - idx_c)
            remaining_total = max_chars - used
            if remaining_total <= 140:
                break
            budget = min(max(per_chat_budget, remaining_total // remaining_chats), remaining_total)
            proj_tag = f" | project: {c['project_name']}" if c["project_name"] else ""
            title_hdr = f"=== {c['title']} ({c['started'][:10]}{proj_tag}) [chat_id: {cid}] ===\n"
            block_parts = [title_hdr]
            block_len = len(title_hdr)

            if c["summary"]:
                sum_line = f"Summary: {c['summary']}\n"
                if block_len + len(sum_line) <= budget:
                    block_parts.append(sum_line)
                    block_len += len(sum_line)

            chat_hits = hits_by_chat.get(cid) or []
            added_excerpt = False
            for h in chat_hits:
                body_txt = (h.get("text") or h.get("snippet") or "").strip()
                score_val = h.get("score")
                chunk_hdr = f"[relevant excerpt, score {score_val}]\n" if score_val is not None else "[relevant excerpt]\n"
                avail = budget - block_len - len(chunk_hdr) - 2
                if avail <= 80:
                    break
                excerpt = body_txt if len(body_txt) <= avail else (body_txt[: max(60, avail - 4)].rstrip() + "...")
                seg = f"{chunk_hdr}{excerpt}\n"
                block_parts.append(seg)
                block_len += len(seg)
                added_excerpt = True

            if not added_excerpt:
                # Query matched no chunks in this explicitly selected chat: emit explicit no-match notice
                no_match_line = f"[no excerpts matched query {q!r}]\n"
                if block_len + len(no_match_line) <= budget:
                    block_parts.append(no_match_line)
                    block_len += len(no_match_line)

            block = "".join(block_parts)
            if used + len(block) > max_chars and parts:
                break
            parts.append(block)
            used += len(block) + 1
    elif q:
        hits = _search(con, q, k=40, chat_ids=None)
        hit_cids = list(dict.fromkeys(str(h.get("chat_id") or "") for h in hits if h.get("chat_id")))
        meta_by_id = _load_chat_meta(hit_cids)
        summary_shown: set[str] = set()
        for h in hits:
            hcid = str(h.get("chat_id") or "")
            body_txt = h.get("text") or h.get("snippet") or ""
            sum_prefix = ""
            if hcid and hcid not in summary_shown:
                s = (meta_by_id.get(hcid) or {}).get("summary", "")
                if s:
                    sum_prefix = f"Summary: {s}\n"
                    summary_shown.add(hcid)
            block = f"--- {h['title']} (chat {hcid[:8]}, relevance {h['score']}) ---\n{sum_prefix}{body_txt}\n"
            if used + len(block) > max_chars:
                break
            parts.append(block)
            used += len(block) + 1
    elif ids:
        from .ingest import sanitize_scraped_turn
        meta_by_id = _load_chat_meta(ids)
        per_chat_budget = max(400, (max_chars - used) // len(ids))
        for cid in ids:
            c = meta_by_id.get(cid)
            if not c:
                continue
            msgs = con.execute("SELECT idx, role, text FROM messages WHERE chat_id=? ORDER BY idx", (cid,)).fetchall()
            title_hdr = f"=== {c['title']} ({c['started'][:10]}) [chat_id: {cid}] ===\n"
            sum_line = f"Summary: {c['summary']}\n" if c["summary"] else ""
            budget = min(per_chat_budget, max_chars - used)
            if budget <= 200:
                break
            hdr_block = title_hdr + (sum_line if len(title_hdr) + len(sum_line) < budget - 80 else "")
            body_budget = max(100, budget - len(hdr_block) - 1)

            def _clean_turn_body(role_val: str, raw_blob) -> str:
                raw_txt = decompress_text(raw_blob)
                try:
                    cleaned = sanitize_scraped_turn(str(role_val or ""), raw_txt)
                    return cleaned if cleaned else raw_txt
                except Exception:
                    return raw_txt

            if full_raw or len(msgs) <= 6:
                full_text = "\n\n".join(
                    f"[{m['role']}] {_clean_turn_body(m['role'], m['text'])}" for m in msgs
                )
                if len(full_text) <= body_budget:
                    slice_text = full_text
                else:
                    half = body_budget // 2
                    slice_text = full_text[:half] + "\n\n... [middle truncated] ...\n\n" + full_text[-half:]
            else:
                def _cap_turn(txt: str, cap: int) -> str:
                    t = txt.strip()
                    if len(t) <= cap:
                        return t
                    return t[:cap].rstrip() + "..."

                open_cap = min(700, max(200, body_budget // 5))
                tail_cap = min(900, max(250, body_budget // 4))
                open_turns = []
                for m in msgs[:4]:
                    ct = _clean_turn_body(m["role"], m["text"]).strip()
                    if ct:
                        open_turns.append(f"[#{m['idx']} {m['role']}] {_cap_turn(ct, open_cap)}")
                    if len(open_turns) >= 2:
                        break
                tail_turns = []
                for m in reversed(msgs[-8:]):
                    ct = _clean_turn_body(m["role"], m["text"]).strip()
                    if ct:
                        tail_turns.append(f"[#{m['idx']} {m['role']}] {_cap_turn(ct, tail_cap)}")
                    if len(tail_turns) >= 4:
                        break
                tail_turns.reverse()
                omitted = max(0, len(msgs) - len(open_turns) - len(tail_turns))
                mid_note = (
                    f"... [{omitted} middle turns omitted — query /api/pack or get_chat(chat_id='{cid}') for specific turns] ..."
                    if omitted > 0
                    else ""
                )
                open_str = "\n\n".join(open_turns)
                # Fit tail turns inside remaining budget, dropping oldest of the tail if necessary
                while tail_turns:
                    candidate = "\n\n".join(p for p in (open_str, mid_note, "\n\n".join(tail_turns)) if p)
                    if len(candidate) <= body_budget:
                        break
                    tail_turns.pop(0)
                slice_text = "\n\n".join(p for p in (open_str, mid_note, "\n\n".join(tail_turns)) if p)
                if len(slice_text) > body_budget:
                    slice_text = slice_text[:body_budget].rstrip() + "..."
            block = hdr_block + slice_text + "\n"
            parts.append(block)
            used += len(block) + 1
    return PlainTextResponse(header + "\n".join(parts))


@app.post("/api/topic/rename")
def rename(body: dict = Body(...), con=Depends(get_con)):
    if "id" not in body or "name" not in body:
        raise HTTPException(400, detail="Both 'id' and 'name' are required")
    tid = _parse_int(body.get("id"), 0, name="id")
    name = str(body.get("name") or "").strip()
    if not name:
        raise HTTPException(400, detail="Topic 'name' cannot be empty")
    con.execute("UPDATE topics SET name=?, user_named=1 WHERE id=?", (name, tid))
    con.commit()
    _bump_rev()
    return {"ok": True}


@app.post("/api/topics/recluster")
def topics_recluster(threshold: float = 0.68, con=Depends(get_con)):
    if not math.isfinite(threshold) or not (0.0 < threshold <= 1.0):
        raise HTTPException(400, detail="threshold must be in (0, 1]")
    from .db import CHATS_WRITE_LOCK
    from .topics import recluster
    with CHATS_WRITE_LOCK:
        n = recluster(con, threshold=threshold)
    _bump_rev()
    return {"ok": True, "clusters": n}


@app.post("/api/chat/move")
def move(body: dict = Body(...), con=Depends(get_con)):
    chat_id = str(body.get("chat_id") or "").strip()
    if not chat_id:
        raise HTTPException(400, detail="'chat_id' is required")
    tid = body.get("topic_id")
    if tid is not None:
        tid = _parse_int(tid, 0, name="topic_id")
    elif body.get("new_topic"):
        new_topic = str(body.get("new_topic") or "").strip()
        if not new_topic:
            raise HTTPException(400, detail="'new_topic' cannot be empty")
        tid = con.execute("INSERT INTO topics(name, user_named) VALUES(?,1)", (new_topic,)).lastrowid
    con.execute("UPDATE chats SET topic_id=?, topic_locked=1 WHERE id=?", (tid, chat_id))
    con.commit()
    _bump_rev()
    return {"ok": True, "topic_id": tid}


STATUS = {"state": "idle", "done": 0, "total": 0, "last": None, "error": None, "rev": 1}
_rev_lock = threading.Lock()
_wake = threading.Event()
_threshold = 0.80
AUTO_SECONDS = 120


def _get_rev() -> int:
    with _rev_lock:
        return int(STATUS.get("rev", 1))


def _bump_rev():
    global _chunk_index, _pdx_index_cache
    with _rev_lock:
        STATUS["rev"] = int(STATUS.get("rev", 1)) + 1
    with _chunks_lock:
        _chunk_index = (None, np.zeros(0, dtype=np.int64), None, None, None)
    if not (DB_PATH.parent / "chunks.fractal_v7" / "adapter_meta.json").exists():
        with _pdx_lock:
            _pdx_index_cache = (None, None, None)
    invalidate_vectors_cache()


def _run_once():
    from .db import CHATS_WRITE_LOCK
    retry_delays = (0.5, 1.0, 2.0)
    for attempt in range(len(retry_delays) + 1):
        did_work = False
        STATUS.update(state="ingesting", done=0, total=0, error=None)
        con = connect()
        try:
            new_ag, skip_ag, fail_ag = ingest_antigravity(con)
            new_ai, skip_ai, fail_ai = ingest_folder(con, AI_LOGS_DIR)
            new_gchat, skip_gchat, fail_gchat = ingest_folder(con, AI_LOGS_DIR / "google_chat_log")
            INBOX.mkdir(parents=True, exist_ok=True)
            new_inbox, skip_inbox, fail_inbox = ingest_folder(con, INBOX)
            if con.in_transaction:
                with CHATS_WRITE_LOCK:
                    con.commit()

            new = new_ag + new_ai + new_gchat + new_inbox
            skip = skip_ag + skip_ai + skip_gchat + skip_inbox
            fail = fail_ag + fail_ai + fail_gchat + fail_inbox
            if new > 0:
                did_work = True

            STATUS["state"] = "embedding"
            from .ram_telemetry import trace_ram_delta
            with trace_ram_delta("worker_embed_pending", min_abs_delta_mb=5.0):
                embedded = embed_pending(con, STATUS, on_batch=_bump_rev)
            unload_model()

            if embedded > 0:
                did_work = True
                try:
                    v7_meta = DB_PATH.parent / "chunks.fractal_v7" / "adapter_meta.json"
                    should_rebuild = not v7_meta.exists()
                    if not should_rebuild:
                        meta_obj = json.loads(v7_meta.read_text(encoding="utf-8"))
                        cached_max_cid = int(meta_obj.get("max_chunk_id") or 0)
                        row_max = con.execute("SELECT COALESCE(MAX(id), 0) FROM chunks").fetchone()
                        db_max_cid = int(row_max[0]) if row_max else 0
                        if cached_max_cid == 0 or (db_max_cid - cached_max_cid) > 2000:
                            should_rebuild = True
                    if con.in_transaction:
                        con.commit()
                    if should_rebuild:
                        from .storage_migrate import build_fractal_v7_sidecar
                        with trace_ram_delta("worker_v7_rebuild"):
                            build_fractal_v7_sidecar(DB_PATH)
                except Exception as exc:
                    print(f"[v7 sidecar update skipped] {exc}")

            has_topics = bool(con.execute("SELECT 1 FROM topics LIMIT 1").fetchone())
            unassigned_count = con.execute("SELECT count(*) FROM chats WHERE topic_id IS NULL AND emb IS NOT NULL").fetchone()[0]
            if con.in_transaction:
                con.commit()

            # recluster() leaves singleton chats with topic_id=NULL (~39 in this corpus), so never
            # trigger full 5k x 5k recluster() on small unassigned counts — assign them to nearest
            # existing centroids instead. Full recluster() runs only on fresh DB, manual force, or >= 150 unassigned.
            if not has_topics or _force_now.is_set() or unassigned_count >= 150:
                STATUS["state"] = "grouping"
                with CHATS_WRITE_LOCK:
                    with trace_ram_delta("worker_recluster"):
                        recluster(con, _threshold)
                did_work = True
            elif unassigned_count >= 1:
                with CHATS_WRITE_LOCK:
                    with trace_ram_delta("worker_centroid_assign", min_abs_delta_mb=2.0):
                        assign_new_chats_to_topics(con, _threshold)
                did_work = True

            try:
                alias_cnt = con.execute("SELECT COUNT(*) FROM term_aliases").fetchone()[0]
                if new > 0 or alias_cnt == 0:
                    from .search_engine import extract_acronyms_from_db
                    with CHATS_WRITE_LOCK:
                        with trace_ram_delta("worker_extract_acronyms", min_abs_delta_mb=5.0):
                            extract_acronyms_from_db(con, persist=True, max_chunks=5000, scan_chunks=True)
            except Exception:
                pass
            STATUS["last"] = {"new": new, "unchanged": skip, "failed": fail, "embedded": embedded}
            if new or embedded:
                _bump_rev()
            return
        except sqlite3.OperationalError as e:
            msg = str(e).lower()
            if ("locked" in msg or "busy" in msg) and attempt < len(retry_delays):
                time.sleep(retry_delays[attempt])
                continue
            STATUS["error"] = str(e)
            print(f"[sync error] {e}")
            return
        except Exception as e:  # log and keep the worker alive
            STATUS["error"] = str(e)
            print(f"[sync error] {e}")
            return
        finally:
            con.close()
            STATUS["state"] = "idle"
            if did_work:
                gc.collect()


_last_run = 0.0
_MIN_INTERVAL = 30.0  # minimum seconds between background ingests
_force_now = threading.Event()


def _worker():
    global _last_run
    time.sleep(2.5)
    while True:
        _run_once()
        _last_run = time.time()
        # Wait up to AUTO_SECONDS or until woken by sync trigger
        _wake.wait(AUTO_SECONDS)
        _wake.clear()
        
        # If triggered manually via force_now, bypass the minimum interval delay
        if _force_now.is_set():
            _force_now.clear()
        else:
            elapsed = time.time() - _last_run
            if elapsed < _MIN_INTERVAL:
                time.sleep(_MIN_INTERVAL - elapsed)


_writer_queue: queue.Queue = queue.Queue(maxsize=256)
_graph_queue: queue.Queue = queue.Queue(maxsize=256)


_INLINE_CMD_RE = re.compile(
    r"^\s*ctx:(mem|memory|task|todo|skill|forget)\b[:\s]+(.+?)\s*$",
    re.IGNORECASE,
)


def _apply_inline_ctx_commands(con: sqlite3.Connection, payload: dict, chat_id: str) -> list[dict]:
    """Parse plain-text `ctx:mem`, `ctx:task`, `ctx:skill`, `ctx:forget` commands in user messages during ingest.

    Strictly scoped to persistent storage (`memory_notes`) with idempotent SQLite deduplication so
    re-ingesting the same chat never creates duplicate records.
    """
    msgs = payload.get("messages")
    if not isinstance(msgs, list) or not msgs:
        return []
    # Fast-path: skip DDL/write lock completely when no user message contains "ctx:"
    has_candidate = any(
        isinstance(m, dict)
        and str(m.get("role") or "").strip().lower() in ("user", "human", "me", "")
        and "ctx:" in str(m.get("text") or m.get("content") or "").lower()
        for m in msgs
    )
    if not has_candidate:
        return []
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS parsed_inline_commands (
            chat_id TEXT NOT NULL,
            msg_idx INTEGER NOT NULL,
            cmd_hash TEXT NOT NULL,
            cmd_type TEXT NOT NULL,
            payload TEXT,
            applied_at TEXT NOT NULL,
            PRIMARY KEY (chat_id, msg_idx, cmd_hash)
        )
        """
    )
    now_iso = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    workspace = str(payload.get("workspace") or "default").strip() or "default"
    applied: list[dict] = []
    for idx, m in enumerate(msgs):
        if not isinstance(m, dict):
            continue
        role = str(m.get("role") or "").strip().lower()
        if role not in ("user", "human", "me", ""):
            continue
        text = str(m.get("text") or m.get("content") or "")
        if "ctx:" not in text.lower():
            continue
        for raw_line in text.splitlines():
            match = _INLINE_CMD_RE.match(raw_line)
            if not match:
                continue
            cmd = match.group(1).lower()
            arg = match.group(2).strip()
            if not arg:
                continue
            norm_cmd = "mem" if cmd in ("mem", "memory") else ("task" if cmd in ("task", "todo") else cmd)
            chash = hashlib.sha256(f"{norm_cmd}:{arg}".encode("utf-8")).hexdigest()[:24]
            exists = con.execute(
                "SELECT 1 FROM parsed_inline_commands WHERE chat_id=? AND msg_idx=? AND cmd_hash=?",
                (chat_id, idx, chash),
            ).fetchone()
            if exists:
                continue

            if norm_cmd == "mem":
                title = (arg[:72] + ("..." if len(arg) > 72 else ""))
                con.execute(
                    "INSERT INTO memory_notes (title, content, tags, category, entity_key, status, workspace, created, updated) VALUES (?, ?, ?, ?, ?, 'active', ?, ?, ?)",
                    (title, arg, "inline_ctx,memory", "inline_memory", chat_id, workspace, now_iso, now_iso),
                )
            elif norm_cmd == "task":
                title = (arg[:72] + ("..." if len(arg) > 72 else ""))
                con.execute(
                    "INSERT INTO memory_notes (title, content, tags, category, entity_key, status, workspace, created, updated) VALUES (?, ?, ?, ?, ?, 'active', ?, ?, ?)",
                    (title, arg, "inline_ctx,task", "task", chat_id, workspace, now_iso, now_iso),
                )
            elif norm_cmd == "skill":
                if ":" in arg:
                    sk_name, sk_rule = arg.split(":", 1)
                else:
                    parts = arg.split(None, 1)
                    sk_name = parts[0]
                    sk_rule = parts[1] if len(parts) > 1 else arg
                sk_name = sk_name.strip().lower().replace(" ", "-")
                sk_rule = sk_rule.strip()
                if sk_rule:
                    con.execute(
                        "INSERT INTO memory_notes (title, content, tags, category, entity_key, status, workspace, created, updated) VALUES (?, ?, ?, ?, ?, 'active', ?, ?, ?)",
                        (f"skill:{sk_name}", sk_rule, f"inline_ctx,skill,{sk_name}", "skill_rule", sk_name, workspace, now_iso, now_iso),
                    )
            elif norm_cmd == "forget":
                like = f"%{arg}%"
                con.execute(
                    "UPDATE memory_notes SET status='archived', updated=? WHERE status='active' AND (title LIKE ? OR content LIKE ? OR tags LIKE ?)",
                    (now_iso, like, like, like),
                )

            con.execute(
                "INSERT INTO parsed_inline_commands (chat_id, msg_idx, cmd_hash, cmd_type, payload, applied_at) VALUES (?, ?, ?, ?, ?, ?)",
                (chat_id, idx, chash, norm_cmd, arg, now_iso),
            )
            applied.append({"type": norm_cmd, "payload": arg, "msg_idx": idx})
    if applied:
        con.commit()
    return applied


def _graph_worker_loop():
    """Low-priority background worker for chat graph indexing so live ingest bursts never stall."""
    from .graph import index_chat_graph

    retry_delays = (0.2, 0.5, 1.0, None)
    while True:
        chat_id, graph_chunks, graph_canvases = _graph_queue.get()
        try:
            con = connect()
            try:
                for _delay in retry_delays:
                    try:
                        index_chat_graph(con, chat_id, graph_chunks, graph_canvases)
                        break
                    except sqlite3.OperationalError as _oe:
                        if _delay is not None and any(k in str(_oe).lower() for k in ("locked", "busy")):
                            if con.in_transaction:
                                try:
                                    con.rollback()
                                except Exception:
                                    pass
                            time.sleep(_delay)
                            continue
                        raise
            finally:
                con.close()
        except Exception as ge:
            print(f"[graph] Non-fatal background graph indexing notice for {chat_id}: {ge}", flush=True)
        finally:
            _graph_queue.task_done()


def _writer_loop():
    retry_delays = (0.4, 0.8, 1.6, 3.2, 5.0)
    while True:
        payload = _writer_queue.get()
        try:
            last_err = None
            for attempt in range(len(retry_delays) + 1):
                con = connect()
                try:
                    con.execute("PRAGMA busy_timeout = 60000")
                    changed_info = {}
                    deferred_graph: list = []
                    from .db import CHATS_WRITE_LOCK
                    with CHATS_WRITE_LOCK:
                        ok, _res = ingest_payload(con, payload, changed_out=changed_info, defer_graph_out=deferred_graph)
                    if ok:
                        for g_item in deferred_graph:
                            try:
                                _graph_queue.put_nowait(g_item)
                            except queue.Full:
                                print(f"[graph] Queue full; skipped deferred graph index for {g_item[0]}", flush=True)
                        _res_str = str(_res or "")
                        _canon_res_cid = _res_str if (_res_str and not _res_str.startswith("censored-")) else ""
                        ing_cid = str(_canon_res_cid or changed_info.get("chat_id") or payload.get("chat_id") or payload.get("id") or "")
                        with CHATS_WRITE_LOCK:
                            try:
                                from .sync_status import mark_chat_synced
                                mark_chat_synced(
                                    con,
                                    ing_cid,
                                    title=str(payload.get("title") or ""),
                                    source=str(payload.get("source") or ""),
                                )
                            except Exception:
                                pass
                            try:
                                cmds_applied = _apply_inline_ctx_commands(con, payload, ing_cid)
                                if cmds_applied:
                                    print(f"[inline-cmd] Applied {len(cmds_applied)} ctx: command(s) from {ing_cid}: {[c['type'] for c in cmds_applied]}")
                            except Exception as ic_err:
                                print(f"[inline-cmd] Error parsing inline commands: {ic_err}")
                        try:
                            from . import skills_library
                            hres = skills_library.harvest_from_payload(payload)
                            if hres.get("harvested_count", 0) > 0:
                                print(f"[skills] Auto-scraped {hres['harvested_count']} skill(s) into skills/: {[x['slug'] for x in hres['harvested']]}")
                        except Exception:
                            pass
                    if ok and changed_info.get("changed"):
                        _bump_rev()
                        _wake.set()
                    last_err = None
                    break
                except sqlite3.OperationalError as e:
                    msg = str(e).lower()
                    if ("locked" in msg or "busy" in msg) and attempt < len(retry_delays):
                        last_err = e
                        time.sleep(retry_delays[attempt])
                        continue
                    raise
                finally:
                    con.close()
            if last_err is not None:
                print(f"[writer] Error ingesting queued payload after retries: {last_err}")
        except Exception as e:
            print(f"[writer] Error ingesting queued payload: {e}")
        finally:
            _writer_queue.task_done()


def _start_worker():
    init_db()
    try:
        from .ram_telemetry import start_ram_sampler
        start_ram_sampler(interval_s=60.0)
    except Exception:
        pass
    threading.Thread(target=_worker, daemon=True).start()
    threading.Thread(target=_writer_loop, daemon=True).start()
    threading.Thread(target=_graph_worker_loop, daemon=True).start()
    try:
        from .cloud_sync import cloud_sync
        cloud_sync.flush_on_startup()
    except Exception:
        pass
    def _startup_skill_harvest():
        try:
            from . import skills_library
            hres = skills_library.harvest_all_skills(overwrite=False)
            if hres.get("harvested_count", 0) > 0:
                print(f"[skills] Harvested {hres['harvested_count']} skill(s) into skills/ ({hres['total_in_library']} total)")
        except Exception:
            pass
    threading.Thread(target=_startup_skill_harvest, daemon=True).start()

    def _startup_remediate_canvases():
        rcon = None
        try:
            from .ingest import remediate_legacy_canvas_extensions
            rcon = connect()
            res = remediate_legacy_canvas_extensions(rcon)
            if res.get("remediated"):
                _bump_rev()
                print(f"[canvas-remediate] Fixed {res['remediated']} legacy .md canvas extension(s)", flush=True)
        except Exception:
            pass
        finally:
            if rcon is not None:
                try:
                    rcon.close()
                except Exception:
                    pass

    threading.Thread(target=_startup_remediate_canvases, daemon=True).start()


@app.get("/api/status")
def status():
    return STATUS


@app.get("/api/help")
def api_help(topic: str = "all"):
    from .help_guide import get_help
    return get_help(topic)


@app.post("/api/ingest/chat")
def ingest_chat(payload: dict = Body(...)):
    """Accepts JSON chat payload from browser extension or userscript and queues for single-writer DB ingest."""
    msgs = payload.get("messages")
    if not isinstance(msgs, list) or not msgs:
        raise HTTPException(400, detail="messages must be a non-empty list")
    try:
        _writer_queue.put_nowait(payload)
    except queue.Full:
        raise HTTPException(503, detail="ingest queue full; retry shortly")
    resp_body: dict = {"ok": True, "queued": True, "status": "accepted"}
    try:
        raw_url_in = str(payload.get("url") or "").strip()
        raw_id_in = str(payload.get("id") or payload.get("chat_id") or "").strip()
        if raw_url_in:
            canon_id, _, _ = canonicalize_chat_ref("", raw_url_in)
            if canon_id:
                resp_body["chat_id"] = canon_id
        if "chat_id" not in resp_body and raw_id_in:
            resp_body["chat_id"] = raw_id_in
    except Exception:
        pass
    return JSONResponse(resp_body, status_code=202)


@app.get("/api/workspaces")
def list_workspaces(con=Depends(get_con)):
    rows = con.execute(
        """
        SELECT DISTINCT COALESCE(workspace, 'default') AS ws FROM chats
        UNION
        SELECT DISTINCT COALESCE(workspace, 'default') AS ws FROM memory_notes
        ORDER BY ws ASC
        """
    ).fetchall()
    return {"workspaces": [r[0] for r in rows] or ["default"]}


@app.get("/api/graph/context")
def api_graph_context(seed: str = "", max_hops: int = 2, at_time: Optional[str] = None, limit: int = 25, con=Depends(get_con)):
    from .graph import graph_context
    max_hops = max(1, min(int(max_hops), 5))
    limit = max(1, min(int(limit), 200))
    return graph_context(con, seed_ref=seed, max_hops=max_hops, at_time=at_time, limit=limit)


@app.post("/api/watchers/run")
def api_run_watchers(workspace: str = "default", con=Depends(get_con)):
    from .config import load_config
    from .watchers import run_all_watchers
    cfg = load_config()
    ov = cfg.get("watcher_overrides") if isinstance(cfg.get("watcher_overrides"), dict) else {}
    dis = cfg.get("watcher_disabled") if isinstance(cfg.get("watcher_disabled"), list) else []
    roots = {k: Path(str(v)) for k, v in ov.items() if str(v).strip()}
    res = run_all_watchers(con, roots=roots, workspace=workspace, disabled=dis)
    changed = any(
        isinstance(v, dict)
        and (
            int(v.get("new") or 0) > 0
            or int(v.get("updated") or 0) > 0
            or int(v.get("changed") or 0) > 0
            or int(v.get("ingested") or 0) > 0
        )
        for v in (res or {}).values()
    )
    if changed:
        _bump_rev()
        _wake.set()
    return {"ok": True, "watchers": res}


@app.get("/api/config")
def api_get_config():
    from .config import load_config
    cfg = json.loads(json.dumps(load_config()))
    gs = cfg.get("gdrive_sync")
    if isinstance(gs, dict):
        for sk in ("oauth_client_secret", "picker_api_key"):
            if gs.get(sk):
                gs[sk] = "***REDACTED***"
    return cfg


@app.post("/api/config")
def api_set_config(body: dict = Body(...)):
    from .config import load_config, save_config
    cur = load_config()
    if isinstance(body, dict):
        incoming = json.loads(json.dumps(body))
        in_gs = incoming.get("gdrive_sync")
        cur_gs = cur.get("gdrive_sync") if isinstance(cur.get("gdrive_sync"), dict) else {}
        if isinstance(in_gs, dict):
            for sk in ("oauth_client_secret", "picker_api_key"):
                if in_gs.get(sk) == "***REDACTED***" and cur_gs.get(sk):
                    in_gs[sk] = cur_gs[sk]
        for pk in ("allowed_extension_ids", "allowed_folders", "dev_runner_enabled", "dev_runner_url"):
            incoming.pop(pk, None)
        cur.update(incoming)
    save_config(cur)
    _reset_allowed_extension_ids_cache()
    return {"ok": True, "config": api_get_config()}


@app.get("/api/security/extension-ids")
def api_get_extension_ids(request: Request):
    if getattr(request.state, "auth_role", "") != "admin" or getattr(request.state, "share_key", None):
        raise HTTPException(403, "Admin or local access required")
    from .config import CONFIG_PATH
    return {
        "ok": True,
        "config_path": str(CONFIG_PATH),
        "allowed_extension_ids": _get_allowed_extension_ids(),
        "unpinned_extension_ids": _get_unpinned_extension_ids(),
    }


@app.post("/api/security/pin-extension-id")
def api_pin_extension_id(request: Request, body: dict = Body(default={})):
    if getattr(request.state, "auth_role", "") != "admin" or getattr(request.state, "share_key", None):
        raise HTTPException(403, "Admin or local access required")
    origin_low = (request.headers.get("origin") or "").strip().lower()
    if origin_low.startswith("chrome-extension://"):
        raise HTTPException(403, "Extensions cannot pin themselves; approve from Console or data/config.json")
    ext_id = str((body or {}).get("extension_id") or "").strip().lower()
    if not _is_valid_extension_id(ext_id):
        raise HTTPException(400, "Invalid Chrome extension_id (expected 32 lowercase characters a-p)")
    from .config import CONFIG_PATH, load_config, save_config
    cfg = load_config()
    raw_ids = cfg.get("allowed_extension_ids")
    allowed = [str(x).strip().lower() for x in raw_ids if str(x).strip()] if isinstance(raw_ids, list) else []
    already_present = ext_id in allowed
    if not already_present:
        allowed.append(ext_id)
    cfg["allowed_extension_ids"] = allowed
    save_config(cfg)
    _reset_allowed_extension_ids_cache()
    _clear_unpinned_extension_id(ext_id)
    if allowed:
        app.state._warned_unpinned_ext_origin = False
    return {
        "ok": True,
        "pinned": ext_id,
        "already_present": already_present,
        "config_path": str(CONFIG_PATH),
        "allowed_extension_ids": allowed,
        "unpinned_extension_ids": _get_unpinned_extension_ids(),
    }


@app.get("/api/update/check")
def api_update_check():
    from .self_dev import check_git_update
    return check_git_update(ROOT)


@app.post("/api/update/apply")
def api_update_apply(body: dict = Body(default={})):
    from .self_dev import apply_git_update, request_server_restart
    install_deps = bool((body or {}).get("install_deps", False))
    res = apply_git_update(ROOT, install_deps=install_deps)
    if res.get("ok") and res.get("updated"):
        if res.get("deps_error"):
            res["restart"] = {
                "ok": False,
                "skipped": True,
                "error": f"Skipped auto-restart because dependency install failed: {res['deps_error']}",
            }
        else:
            try:
                restart_res = request_server_restart(
                    reason=f"Auto-update applied ({res.get('prev_head', '')} -> {res.get('new_head', '')})",
                    root_dir=ROOT,
                )
                res["restart"] = restart_res
            except Exception as exc:
                res["restart"] = {"ok": False, "error": str(exc)}
    return res


@app.get("/api/setup/status")
def api_setup_status():
    from .config import load_config
    from .db import CANVASES_DIR
    from .setup_mcp import build_server_entry, get_mcp_client_status
    from .watchers import get_watcher_targets

    cfg = load_config()
    raw_folders = cfg.get("allowed_folders") if isinstance(cfg.get("allowed_folders"), list) else []
    raw_writable = cfg.get("writable_folders") if isinstance(cfg.get("writable_folders"), list) else []

    def _norm_key(val: str) -> str:
        s = str(val or "").strip()
        if not s:
            return ""
        try:
            n = os.path.normcase(os.path.normpath(str(Path(s).expanduser())))
        except (OSError, RuntimeError, ValueError):
            n = os.path.normcase(os.path.normpath(s))
        return n.rstrip("\\/") if len(n) > 3 else n

    writable_keys = {_norm_key(w) for w in raw_writable if str(w).strip()}
    for w in raw_writable:
        try:
            writable_keys.add(_norm_key(str(Path(str(w)).expanduser().resolve())))
        except (OSError, RuntimeError, ValueError):
            pass
    writable_keys.discard("")

    source_folders = []
    for raw_p in raw_folders:
        p = Path(str(raw_p)).expanduser()
        p_keys = {_norm_key(str(raw_p))}
        try:
            p_keys.add(_norm_key(str(p.resolve())))
        except (OSError, RuntimeError, ValueError):
            pass
        source_folders.append({
            "path": str(raw_p),
            "resolved": str(p),
            "exists": p.is_dir(),
            "writable": bool(p_keys & writable_keys),
        })

    ver_file = ROOT / "VERSION"
    ver = ver_file.read_text(encoding="utf-8").strip() if ver_file.exists() else _APP_VERSION
    return {
        "version": ver,
        "default_canvases_dir": str(CANVASES_DIR),
        "default_canvases_exists": CANVASES_DIR.is_dir(),
        "mcp_clients": get_mcp_client_status(),
        "watcher_targets": get_watcher_targets(
            overrides=cfg.get("watcher_overrides") if isinstance(cfg.get("watcher_overrides"), dict) else None,
            disabled=cfg.get("watcher_disabled") if isinstance(cfg.get("watcher_disabled"), list) else None,
        ),
        "source_folders": source_folders,
        "writable_folders": [str(w) for w in raw_writable if str(w).strip()],
        "manual_mcp_json": json.dumps({"mcpServers": {"chat-context": build_server_entry()}}, indent=2),
    }



@app.post("/api/setup/watchers")
def api_setup_watchers(body: dict = Body(default={})):
    from .config import load_config, save_config
    from .watchers import get_watcher_targets

    wid = str((body or {}).get("id") or "").strip().lower()
    if not wid:
        raise HTTPException(400, "Watcher id is required")
    cfg = load_config()
    ov = cfg.get("watcher_overrides") if isinstance(cfg.get("watcher_overrides"), dict) else {}
    dis = [str(x).lower() for x in (cfg.get("watcher_disabled") or []) if str(x).strip()]

    if "path" in (body or {}):
        raw_p = str(body.get("path") or "").strip()
        if raw_p:
            ov[wid] = raw_p
        else:
            ov.pop(wid, None)
        cfg["watcher_overrides"] = ov

    if "enabled" in (body or {}):
        en = bool(body.get("enabled"))
        if en:
            dis = [x for x in dis if x != wid]
        elif wid not in dis:
            dis.append(wid)
        cfg["watcher_disabled"] = dis

    save_config(cfg)
    return {"ok": True, "watcher_targets": get_watcher_targets(overrides=ov, disabled=dis)}



@app.get("/api/fs/browse")
def api_fs_browse(path: str = ""):
    _P = Path

    home = str(_P.home())
    raw = (path or "").strip()
    if not raw:
        roots = []
        if os.name == "nt":
            for letter in string.ascii_uppercase:
                drv = f"{letter}:\\"
                if os.path.exists(drv):
                    roots.append({"name": drv, "path": drv})
        else:
            roots.append({"name": "/", "path": "/"})
        return {
            "ok": True,
            "current": "",
            "parent": "",
            "home": home,
            "dirs": [{"name": f"🏠 Home ({_P(home).name or home})", "path": home}] + roots,
        }

    p = _validate_safe_dir(raw, allow_home=True)
    if not p.exists() or not p.is_dir():
        raise HTTPException(400, f"Directory not found: {raw}")

    dirs = []
    skip_names = {"$recycle.bin", "system volume information", "node_modules", "__pycache__", ".git"}
    try:
        for entry in sorted(p.iterdir(), key=lambda x: x.name.lower()):
            if not entry.is_dir():
                continue
            low = entry.name.lower()
            if low in skip_names or entry.name.startswith("."):
                continue
            dirs.append({"name": entry.name, "path": str(entry)})
            if len(dirs) >= 250:
                break
    except PermissionError:
        pass

    parent = str(p.parent) if p.parent != p else ""
    return {
        "ok": True,
        "current": str(p),
        "parent": parent,
        "home": home,
        "dirs": dirs,
    }


@app.post("/api/fs/pick-folder")
def api_fs_pick_folder():
    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        selected = filedialog.askdirectory(title="Select Source Folder for Chat Context")
        root.destroy()
        if selected:
            return {"ok": True, "path": selected}
        return {"ok": False, "cancelled": True}
    except Exception as exc:
        return {"ok": False, "fallback": "browser", "error": str(exc)}


@app.post("/api/fs/pick-file")
def api_fs_pick_file():
    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        selected = filedialog.askopenfilename(
            title="Select AI Export File (Google Takeout / Claude / ChatGPT)",
            filetypes=[
                ("AI Exports", "*.zip *.json *.html *.htm *.md *.txt"),
                ("ZIP Archives", "*.zip"),
                ("JSON Files", "*.json"),
                ("HTML Files", "*.html *.htm"),
                ("All Files", "*.*"),
            ],
        )
        root.destroy()
        if selected:
            return {"ok": True, "path": selected}
        return {"ok": False, "cancelled": True}
    except Exception as exc:
        return {"ok": False, "fallback": "browser", "error": str(exc)}


@app.get("/api/sync/tools-status")
def api_sync_tools_status():
    from .sync_setup_helper import get_sync_tools_status
    return get_sync_tools_status()


@app.post("/api/sync/install-tool")
def api_sync_install_tool(body: dict = Body(default={})):
    from .sync_setup_helper import install_tool
    tool = str((body or {}).get("tool") or "").strip().lower()
    if not tool:
        raise HTTPException(400, "tool is required")
    try:
        return install_tool(tool)
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.get("/api/canvases/db-mode")
def api_get_canvases_db_mode():
    from .db import DB_PATH, get_canvases_db_path, is_separate_canvases_db
    cv_db = get_canvases_db_path()
    return {
        "ok": True,
        "separate_canvases_db": is_separate_canvases_db(),
        "chats_db_mb": round(DB_PATH.stat().st_size / (1024 * 1024), 2) if DB_PATH.exists() else 0.0,
        "canvases_db_mb": round(cv_db.stat().st_size / (1024 * 1024), 2) if cv_db.exists() else 0.0,
    }


@app.post("/api/canvases/db-mode")
def api_set_canvases_db_mode(body: dict = Body(default={})):
    from .db import migrate_canvases_db
    enable = bool((body or {}).get("separate_canvases_db", True))
    trim = bool((body or {}).get("trim_pointers", True))
    return migrate_canvases_db(enable=enable, trim_pointers=trim)


@app.post("/api/sync/connect-gdrive")
def api_sync_connect_gdrive(body: dict = Body(default={})):
    from .sync_setup_helper import connect_gdrive
    remote = str((body or {}).get("remote") or "gdrive").strip() or "gdrive"
    folder = str((body or {}).get("folder") or "Canvases").strip() or "Canvases"
    set_primary = bool((body or {}).get("set_primary", True))
    try:
        return connect_gdrive(remote_name=remote, folder_name=folder, set_primary=set_primary)
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/sync/disconnect-gdrive")
def api_sync_disconnect_gdrive(body: dict = Body(default={})):
    from .sync_setup_helper import disconnect_gdrive_remote
    remote = str((body or {}).get("remote") or "").strip()
    try:
        return disconnect_gdrive_remote(remote_name=remote)
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/sync/hydrate-gdrive-stubs")
def api_sync_hydrate_gdrive_stubs(con=Depends(get_con)):
    from .sync_setup_helper import hydrate_gdrive_stubs
    res = hydrate_gdrive_stubs(con=con)
    if res.get("hydrated", 0) > 0:
        _bump_rev()
    return res


@app.get("/api/drive-bridge/remotes")
def api_drive_bridge_remotes():
    from .drive_bridge import list_bridge_remotes
    return list_bridge_remotes()


@app.post("/api/drive-bridge/setup-folders")
def api_drive_bridge_setup_folders(body: dict = Body(default={})):
    from .drive_bridge import DEFAULT_BRIDGE_FOLDER, setup_bridge_folders
    data = body if isinstance(body, dict) else {}
    return setup_bridge_folders(
        remote=str(data.get("remote") or ""),
        folder_name=str(data.get("folder_name") or DEFAULT_BRIDGE_FOLDER),
        root_folder_id=str(data.get("root_folder_id") or ""),
        set_default=bool(data.get("set_default", False)),
    )


@app.get("/api/drive-bridge/files")
def api_drive_bridge_files(remote: str = "", bucket: str = "inbox"):
    from .drive_bridge import list_bridge_files
    return list_bridge_files(remote=remote, bucket=bucket)


@app.post("/api/drive-bridge/push")
def api_drive_bridge_push(body: dict = Body(default={})):
    from .drive_bridge import push_to_drive
    data = body if isinstance(body, dict) else {}
    return push_to_drive(
        local_path=str(data.get("local_path") or ""),
        remote=str(data.get("remote") or ""),
        bucket=str(data.get("bucket") or "outbox"),
        zip_folder=bool(data.get("zip_folder", False)),
        filename=str(data.get("filename") or ""),
        root_dir=ROOT,
    )


@app.post("/api/drive-bridge/pull")
def api_drive_bridge_pull(body: dict = Body(default={}), con=Depends(get_con)):
    from .drive_bridge import pull_from_drive
    data = body if isinstance(body, dict) else {}
    res = pull_from_drive(
        remote=str(data.get("remote") or ""),
        filename=str(data.get("filename") or ""),
        bucket=str(data.get("bucket") or "inbox"),
        project_name=str(data.get("project_name") or ""),
        register_zip=bool(data.get("register_zip", True)),
        con=con,
        root_dir=ROOT,
    )
    if res.get("ok") and res.get("registered_zip"):
        _bump_rev()
    return res


@app.post("/api/drive-bridge/transfer")
def api_drive_bridge_transfer(body: dict = Body(default={})):
    from .drive_bridge import transfer_between_drives
    data = body if isinstance(body, dict) else {}
    return transfer_between_drives(
        from_remote=str(data.get("from_remote") or ""),
        to_remote=str(data.get("to_remote") or ""),
        filename=str(data.get("filename") or ""),
        from_bucket=str(data.get("from_bucket") or "outbox"),
        to_bucket=str(data.get("to_bucket") or "inbox"),
        root_dir=ROOT,
    )


@app.post("/api/drive-bridge/delete")
def api_drive_bridge_delete(body: dict = Body(default={})):
    from .drive_bridge import delete_bridge_file
    data = body if isinstance(body, dict) else {}
    return delete_bridge_file(
        remote=str(data.get("remote") or ""),
        filename=str(data.get("filename") or ""),
        bucket=str(data.get("bucket") or "outbox"),
    )


@app.get("/api/sync/git-repos")
def api_sync_git_repos(repo_url: str = ""):
    from .sync_setup_helper import list_remote_git_repos
    return list_remote_git_repos(repo_url=repo_url)


@app.get("/api/sync/git-tree")
def api_sync_git_tree(repo_url: str = "", branch: str = "", path: str = ""):
    from .sync_setup_helper import browse_remote_git
    return browse_remote_git(repo_url=repo_url, branch=branch, path=path)


@app.post("/api/sync/connect-git")
def api_sync_connect_git(body: dict = Body(default={})):
    from .sync_setup_helper import connect_git
    action = str((body or {}).get("action") or "connect").strip().lower()
    repo_url = str((body or {}).get("repo_url") or "").strip()
    branch = str((body or {}).get("branch") or "main").strip() or "main"
    subpath = str((body or {}).get("subpath") or "").strip()
    try:
        return connect_git(action=action, repo_url=repo_url, branch=branch, subpath=subpath)
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/setup/folders")
def api_setup_folders(body: dict = Body(default={}), con=Depends(get_con)):
    from .config import load_config, save_config
    from .importers import import_canvases_folder

    action = str((body or {}).get("action") or "list").strip().lower()
    raw_path = str((body or {}).get("path") or "").strip()
    workspace = str((body or {}).get("workspace") or "default").strip() or "default"

    cfg = load_config()
    folders = [str(x) for x in (cfg.get("allowed_folders") or []) if str(x).strip()]

    def _norm_folder_key(p: str) -> str:
        val = str(p or "").strip()
        if not val:
            return ""
        try:
            norm = os.path.normcase(os.path.normpath(str(Path(val).expanduser())))
        except (OSError, RuntimeError, ValueError):
            norm = os.path.normcase(os.path.normpath(val))
        return norm.rstrip("\\/") if len(norm) > 3 else norm

    if action == "add":
        if not raw_path or "\x00" in raw_path:
            raise HTTPException(400, "Folder path is required")
        cand = Path(raw_path)
        if ".." in cand.parts:
            raise HTTPException(400, "Path traversal ('..') is not allowed")
        try:
            resolved = cand.expanduser().resolve()
        except (OSError, RuntimeError, ValueError):
            raise HTTPException(400, "Invalid folder path")
        if not resolved.exists() or not resolved.is_dir():
            raise HTTPException(400, f"Folder does not exist: {raw_path}")
        safe_dir = str(resolved)
        safe_key = _norm_folder_key(safe_dir)
        if not any(_norm_folder_key(f) == safe_key for f in folders):
            folders.append(safe_dir)
            cfg["allowed_folders"] = folders
            save_config(cfg)
    elif action == "remove":
        if not raw_path:
            raise HTTPException(400, "Folder path is required")
        target_keys = {_norm_folder_key(raw_path)}
        try:
            target_keys.add(_norm_folder_key(str(Path(raw_path).expanduser().resolve())))
        except (OSError, RuntimeError, ValueError):
            pass
        target_keys.discard("")
        kept: list[str] = []
        removed_count = 0
        for f in folders:
            f_keys = {_norm_folder_key(f)}
            try:
                f_keys.add(_norm_folder_key(str(Path(f).expanduser().resolve())))
            except (OSError, RuntimeError, ValueError):
                pass
            if target_keys & f_keys:
                removed_count += 1
            else:
                kept.append(f)
        if removed_count > 0:
            folders = kept
            cfg["allowed_folders"] = folders
            writable_list = [str(x) for x in (cfg.get("writable_folders") or []) if str(x).strip()]
            kept_writable: list[str] = []
            for w in writable_list:
                w_keys = {_norm_folder_key(w)}
                try:
                    w_keys.add(_norm_folder_key(str(Path(w).expanduser().resolve())))
                except (OSError, RuntimeError, ValueError):
                    pass
                if not (target_keys & w_keys):
                    kept_writable.append(w)
            if len(kept_writable) != len(writable_list):
                cfg["writable_folders"] = kept_writable
                try:
                    from .self_dev import load_self_dev_config, save_self_dev_config
                    sd_cfg = load_self_dev_config(ROOT)
                    sd_w = [str(x) for x in (sd_cfg.get("writable_folders") or []) if str(x).strip()]
                    sd_kept = []
                    for w in sd_w:
                        w_keys = {_norm_folder_key(w)}
                        try:
                            w_keys.add(_norm_folder_key(str(Path(w).expanduser().resolve())))
                        except (OSError, RuntimeError, ValueError):
                            pass
                        if not (target_keys & w_keys):
                            sd_kept.append(w)
                    if len(sd_kept) != len(sd_w):
                        save_self_dev_config({"writable_folders": sd_kept}, root_dir=ROOT)
                except Exception:
                    pass
            save_config(cfg)
        writable_keys = {_norm_folder_key(w) for w in (cfg.get("writable_folders") or []) if str(w).strip()}
        out_folders = []
        for f in folders:
            p = Path(f).expanduser()
            fk = {_norm_folder_key(f)}
            try:
                fk.add(_norm_folder_key(str(p.resolve())))
            except (OSError, RuntimeError, ValueError):
                pass
            out_folders.append({"path": f, "resolved": str(p), "exists": p.is_dir(), "writable": bool(fk & writable_keys)})
        if removed_count == 0:
            return {
                "ok": False,
                "removed": 0,
                "error": f"Folder not found in allowed_folders: {raw_path}",
                "source_folders": out_folders,
            }
        return {"ok": True, "removed": removed_count, "source_folders": out_folders}
    elif action == "set_writable":
        if not raw_path or "\x00" in raw_path:
            raise HTTPException(400, "Folder path is required")
        want_writable = bool((body or {}).get("writable", False))
        target_keys = {_norm_folder_key(raw_path)}
        try:
            target_keys.add(_norm_folder_key(str(Path(raw_path).expanduser().resolve())))
        except (OSError, RuntimeError, ValueError):
            pass
        target_keys.discard("")
        matched_entry = None
        for f in folders:
            f_keys = {_norm_folder_key(f)}
            try:
                f_keys.add(_norm_folder_key(str(Path(f).expanduser().resolve())))
            except (OSError, RuntimeError, ValueError):
                pass
            if target_keys & f_keys:
                matched_entry = f
                break
        if matched_entry is None:
            return {"ok": False, "error": f"Folder must be added to Source Folders first: {raw_path}"}
        writable_list = [str(x) for x in (cfg.get("writable_folders") or []) if str(x).strip()]
        kept_writable: list[str] = []
        for w in writable_list:
            w_keys = {_norm_folder_key(w)}
            try:
                w_keys.add(_norm_folder_key(str(Path(w).expanduser().resolve())))
            except (OSError, RuntimeError, ValueError):
                pass
            if not (target_keys & w_keys):
                kept_writable.append(w)
        if want_writable:
            try:
                resolved_entry = str(Path(matched_entry).expanduser().resolve())
            except (OSError, RuntimeError, ValueError):
                resolved_entry = matched_entry
            kept_writable.append(resolved_entry)
        cfg["writable_folders"] = kept_writable
        save_config(cfg)
        try:
            from .self_dev import load_self_dev_config, save_self_dev_config
            sd_cfg = load_self_dev_config(ROOT)
            sd_w = [str(x) for x in (sd_cfg.get("writable_folders") or []) if str(x).strip()]
            sd_kept: list[str] = []
            for w in sd_w:
                w_keys = {_norm_folder_key(w)}
                try:
                    w_keys.add(_norm_folder_key(str(Path(w).expanduser().resolve())))
                except (OSError, RuntimeError, ValueError):
                    pass
                if not (target_keys & w_keys):
                    sd_kept.append(w)
            if want_writable:
                try:
                    resolved_entry = str(Path(matched_entry).expanduser().resolve())
                except (OSError, RuntimeError, ValueError):
                    resolved_entry = matched_entry
                if _norm_folder_key(resolved_entry) not in {_norm_folder_key(x) for x in sd_kept}:
                    sd_kept.append(resolved_entry)
            save_self_dev_config({"writable_folders": sd_kept}, root_dir=ROOT)
        except Exception:
            pass
        writable_keys = {_norm_folder_key(w) for w in kept_writable}
        out_folders = []
        for f in folders:
            p = Path(f).expanduser()
            fk = {_norm_folder_key(f)}
            try:
                fk.add(_norm_folder_key(str(p.resolve())))
            except (OSError, RuntimeError, ValueError):
                pass
            out_folders.append({"path": f, "resolved": str(p), "exists": p.is_dir(), "writable": bool(fk & writable_keys)})
        return {
            "ok": True,
            "path": matched_entry,
            "writable": want_writable,
            "writable_folders": kept_writable,
            "source_folders": out_folders,
        }
    elif action == "scan":
        targets = list(folders)
        if not targets or (body or {}).get("include_default"):
            if str(CANVASES_DIR) not in targets:
                targets.append(str(CANVASES_DIR))
        results = []
        total_imported = 0
        for t in targets:
            try:
                r = import_canvases_folder(con, t, workspace=workspace)
                total_imported += int(r.get("imported", 0) or 0)
                results.append({"path": t, **r})
            except Exception as exc:
                results.append({"path": t, "error": str(exc), "imported": 0})
        if total_imported > 0:
            _bump_rev()
        return {"ok": True, "total_imported": total_imported, "results": results}

    writable_keys = {_norm_folder_key(w) for w in (cfg.get("writable_folders") or []) if str(w).strip()}
    out_folders = []
    for f in folders:
        p = Path(f).expanduser()
        fk = {_norm_folder_key(f)}
        try:
            fk.add(_norm_folder_key(str(p.resolve())))
        except (OSError, RuntimeError, ValueError):
            pass
        out_folders.append({"path": f, "resolved": str(p), "exists": p.is_dir(), "writable": bool(fk & writable_keys)})
    return {"ok": True, "source_folders": out_folders}


# ── Local Source Folder Git Controls (UI-driven, strictly local-only) ──────

@app.get("/api/folders/git/info")
def api_folders_git_info(path: str = ""):
    from .config import get_allowed_folders
    from .self_dev import git_repo_info
    if path.strip():
        safe = _validate_safe_dir(path)
        return git_repo_info(safe)
    results: dict[str, dict] = {}
    for f in get_allowed_folders():
        try:
            results[str(f)] = git_repo_info(f)
        except Exception as exc:
            results[str(f)] = {"ok": False, "is_repo": False, "error": str(exc)}
    return {"ok": True, "repos": results}


@app.get("/api/folders/git/status")
def api_folders_git_status(path: str = ""):
    from .self_dev import git_status
    safe = _validate_safe_dir(path) if path.strip() else ROOT
    return git_status(safe)


@app.get("/api/folders/git/diff")
def api_folders_git_diff(path: str = "", ref: str = ""):
    from .self_dev import git_diff
    safe = _validate_safe_dir(path) if path.strip() else ROOT
    return git_diff(safe, ref=ref)


@app.get("/api/folders/git/log")
def api_folders_git_log(path: str = "", limit: int = 15):
    from .self_dev import git_log
    safe = _validate_safe_dir(path) if path.strip() else ROOT
    return git_log(safe, limit=_parse_int(limit, 15, min_val=1, max_val=100, name="limit"))


@app.post("/api/folders/git/branch")
def api_folders_git_branch(body: dict = Body(default={})):
    from .self_dev import git_branches, git_create_branch, git_switch_branch
    b = body or {}
    raw_path = str(b.get("path") or "").strip()
    safe = _validate_safe_dir(raw_path) if raw_path else ROOT
    action = str(b.get("action") or "list").strip().lower()
    name = str(b.get("name") or "").strip()
    if action == "create":
        return git_create_branch(safe, name=name, checkout=bool(b.get("checkout", True)))
    if action == "switch":
        return git_switch_branch(safe, name=name)
    return git_branches(safe)


@app.post("/api/folders/git/commit")
def api_folders_git_commit(body: dict = Body(default={})):
    from .self_dev import git_commit
    b = body or {}
    raw_path = str(b.get("path") or "").strip()
    safe = _validate_safe_dir(raw_path) if raw_path else ROOT
    message = str(b.get("message") or "").strip()
    files = b.get("files")
    if files is not None and not isinstance(files, list):
        return {"ok": False, "error": "files must be a list of file paths"}
    return git_commit(safe, message=message, files=files)


@app.post("/api/folders/git/merge")
def api_folders_git_merge(body: dict = Body(default={})):
    from .self_dev import git_merge
    b = body or {}
    raw_path = str(b.get("path") or "").strip()
    safe = _validate_safe_dir(raw_path) if raw_path else ROOT
    source_branch = str(b.get("source_branch") or "").strip()
    return git_merge(safe, source_branch=source_branch)


@app.post("/api/folders/git/push")
def api_folders_git_push(body: dict = Body(default={})):
    from .self_dev import git_push
    b = body or {}
    raw_path = str(b.get("path") or "").strip()
    safe = _validate_safe_dir(raw_path) if raw_path else ROOT
    remote = str(b.get("remote") or "").strip() or None
    branch = str(b.get("branch") or "").strip() or None
    set_upstream = bool(b.get("set_upstream", False))
    return git_push(safe, remote=remote, branch=branch, set_upstream=set_upstream)


@app.post("/api/setup/mcp-client")
def api_setup_single_mcp_client(body: dict = Body(default={})):
    from .setup_mcp import get_client_targets, get_mcp_client_status, remove_client, setup_client
    cid = str((body or {}).get("id") or "").strip()
    action = str((body or {}).get("action") or "configure").strip().lower()
    target = next((t for t in get_client_targets() if t.id == cid), None)
    if not target:
        raise HTTPException(404, f"Unknown MCP client: {cid}")
    if action == "remove":
        res = remove_client(target)
    else:
        res = setup_client(target, create_missing=bool((body or {}).get("create_missing", True)))
    return {"ok": True, "result": res, "mcp_clients": get_mcp_client_status()}


@app.post("/api/setup-mcp")
def api_setup_mcp():
    from .setup_mcp import configure_all
    return {"ok": True, "results": configure_all()}


@app.post("/api/sync")
def sync(threshold: float = 0.80):
    if not math.isfinite(threshold) or not (0.0 < threshold <= 1.0):
        raise HTTPException(400, detail="threshold must be in (0, 1]")
    global _threshold
    _threshold = threshold
    _force_now.set()
    _wake.set()
    # Trigger cloud canvas sync immediately without 30s delay
    try:
        from .cloud_sync import cloud_sync
        cloud_sync.trigger_immediate()
    except Exception:
        pass
    return {"queued": True}




@app.post("/api/import/canvases")
def api_import_canvases(body: dict = Body(default={}), con=Depends(get_con)):
    from .importers import import_canvases_folder
    raw_folder = (body or {}).get("folder")
    folder = str(_validate_safe_dir(str(raw_folder))) if raw_folder else str(CANVASES_DIR)
    workspace = str((body or {}).get("workspace") or "default")
    res = import_canvases_folder(con, folder, workspace=workspace)
    if res.get("imported", 0) > 0:
        _bump_rev()
    return res


@app.post("/api/import/archive")
def api_import_archive(body: dict = Body(default={}), con=Depends(get_con)):
    """Auto-detect and ingest a single export file OR an entire folder of mixed exports
    (Google Takeout .zip/.html/.json, Claude .zip/.json, ChatGPT .zip/.json, CAS, .md/.txt)."""
    from .importers import import_archive_path
    raw_path = str((body or {}).get("path") or "").strip()
    if not raw_path:
        raise HTTPException(400, "path is required (file or folder path)")
    safe_path = str(_validate_safe_dir(raw_path))
    workspace = str((body or {}).get("workspace") or "default").strip() or "default"
    semantic_split = bool((body or {}).get("semantic_split", True))
    res = import_archive_path(safe_path, con=con, workspace=workspace, semantic_split=semantic_split)
    if res.get("imported_chats", 0) > 0 or res.get("canvases_found", 0) > 0:
        _bump_rev()
    return res


@app.post("/api/import/upload")
async def api_import_upload(
    request: Request,
    workspace: str = "default",
    semantic_split: bool = True,
    con=Depends(get_con),
):
    """Ingest one or more browser-uploaded export files (supports single file or webkitdirectory folder).
    Streams the request body to disk with incremental size enforcement and offloads parsing/import off the event loop.
    """
    import tempfile
    from email.parser import BytesParser
    from email.policy import default as email_default_policy
    from .importers import import_archive_path

    active_db_file = ""
    try:
        dl = con.execute("PRAGMA database_list").fetchone()
        if dl and len(dl) >= 3 and dl[2]:
            active_db_file = str(dl[2])
    except Exception:
        active_db_file = ""

    max_upload_bytes = 100 * 1024 * 1024
    raw_cl = (request.headers.get("content-length") or "").strip()
    if raw_cl.isdigit() and int(raw_cl) > max_upload_bytes:
        raise HTTPException(413, f"Upload exceeds maximum allowed size ({max_upload_bytes // (1024 * 1024)} MB)")

    content_type = request.headers.get("content-type", "")
    fallback_fname = request.headers.get("x-filename") or "upload.bin"

    with tempfile.TemporaryDirectory(prefix="ctx_upload_") as td:
        root = Path(td).resolve()
        spool_path = root / ".raw_upload.spool"
        total_bytes = 0
        with spool_path.open("wb") as sp:
            if "multipart/form-data" in content_type.lower():
                sp.write(f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("latin-1", errors="ignore"))
            async for chunk in request.stream():
                if not chunk:
                    continue
                total_bytes += len(chunk)
                if total_bytes > max_upload_bytes:
                    raise HTTPException(413, f"Upload exceeds maximum allowed size ({max_upload_bytes // (1024 * 1024)} MB)")
                sp.write(chunk)

        if total_bytes == 0:
            raise HTTPException(400, "At least one file is required")

        def _extract_and_import() -> dict:
            import shutil
            extract_root = root / "files"
            extract_root.mkdir(parents=True, exist_ok=True)
            saved = 0
            _win_reserved = {
                "CON", "PRN", "AUX", "NUL",
                *(f"COM{i}" for i in range(1, 10)),
                *(f"LPT{i}" for i in range(1, 10)),
            }

            def _resolve_dest(raw_fname: str) -> Optional[Path]:
                raw_name = raw_fname.replace("\\", "/")
                safe_parts = [
                    part
                    for part in raw_name.split("/")
                    if part and part not in (".", "..") and ":" not in part and "\x00" not in part
                ]
                if not safe_parts:
                    return None
                for part in safe_parts:
                    if part.split(".", 1)[0].strip().upper() in _win_reserved:
                        return None
                dest = extract_root.joinpath(*safe_parts).resolve()
                if not dest.is_relative_to(extract_root):
                    return None
                return dest

            def _save_part(raw_fname: str, data: bytes) -> bool:
                dest = _resolve_dest(raw_fname)
                if dest is None:
                    return False
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data)
                return True

            if "multipart/form-data" in content_type.lower():
                m_bound = re.search(r'boundary=(?:"([^"]+)"|([^;\s]+))', content_type, flags=re.IGNORECASE)
                boundary = (m_bound.group(1) or m_bound.group(2) or "").strip() if m_bound else ""
                if not boundary:
                    raise HTTPException(400, "Missing multipart boundary")
                delim = b"--" + boundary.encode("latin-1", errors="ignore")
                crlf_delim = b"\r\n" + delim
                _chunk_sz = 65536
                _max_hdr_bytes = 16384

                def _extract_filename(hdr_bytes: bytes) -> str:
                    hdr_text = hdr_bytes.decode("utf-8", errors="replace")
                    m_ext = re.search(r"filename\*\s*=\s*(?:UTF-8|utf-8)''([^;\r\n]+)", hdr_text)
                    if m_ext:
                        return urllib.parse.unquote(m_ext.group(1).strip())
                    m_fn = re.search(r'filename\s*=\s*(?:"([^"]*)"|([^;\r\n]+))', hdr_text, flags=re.IGNORECASE)
                    if m_fn:
                        return (m_fn.group(1) if m_fn.group(1) is not None else m_fn.group(2) or "").strip()
                    return ""

                with spool_path.open("rb") as sp:
                    buf = b""
                    eof = False

                    def _fill(need_len: int) -> None:
                        nonlocal buf, eof
                        while not eof and len(buf) < need_len:
                            c = sp.read(_chunk_sz)
                            if not c:
                                eof = True
                                break
                            buf += c

                    # Skip synthetic header + preamble up to first boundary
                    _fill(len(delim) + 4)
                    idx = buf.find(delim)
                    while idx < 0 and not eof:
                        buf = buf[-(len(delim) + 2):]
                        _fill(_chunk_sz)
                        idx = buf.find(delim)
                    if idx >= 0:
                        buf = buf[idx + len(delim):]
                        while True:
                            _fill(4)
                            if buf.startswith(b"--"):
                                break
                            if buf.startswith(b"\r\n"):
                                buf = buf[2:]
                            elif buf.startswith(b"\n"):
                                buf = buf[1:]
                            # Read part headers up to \r\n\r\n
                            hdr_end = buf.find(b"\r\n\r\n")
                            while hdr_end < 0 and not eof and len(buf) <= _max_hdr_bytes:
                                _fill(len(buf) + _chunk_sz)
                                hdr_end = buf.find(b"\r\n\r\n")
                            if hdr_end < 0:
                                break
                            hdr_bytes = buf[:hdr_end]
                            buf = buf[hdr_end + 4:]
                            fname = _extract_filename(hdr_bytes)
                            dest = _resolve_dest(fname) if fname else None
                            out_fh = None
                            try:
                                if dest is not None:
                                    dest.parent.mkdir(parents=True, exist_ok=True)
                                    out_fh = dest.open("wb")
                                hold = len(crlf_delim) + 4
                                while True:
                                    bpos = buf.find(crlf_delim)
                                    if bpos >= 0:
                                        if out_fh is not None and bpos > 0:
                                            out_fh.write(buf[:bpos])
                                        buf = buf[bpos + len(crlf_delim):]
                                        break
                                    if eof:
                                        if out_fh is not None and buf:
                                            out_fh.write(buf)
                                        buf = b""
                                        break
                                    if len(buf) > hold:
                                        flush_n = len(buf) - hold
                                        if out_fh is not None:
                                            out_fh.write(buf[:flush_n])
                                        buf = buf[flush_n:]
                                    _fill(len(buf) + _chunk_sz)
                                if out_fh is not None:
                                    out_fh.close()
                                    out_fh = None
                                    saved += 1
                            finally:
                                if out_fh is not None:
                                    out_fh.close()
            else:
                dest = _resolve_dest(str(fallback_fname))
                if dest is not None:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(spool_path), str(dest))
                    saved += 1

            try:
                spool_path.unlink()
            except OSError:
                pass

            if saved == 0:
                raise HTTPException(400, "No valid files uploaded")

            target_db_p = Path(active_db_file) if active_db_file else None
            worker_con = connect(db_path=target_db_p) if target_db_p is not None else connect()
            try:
                if target_db_p is not None and worker_con.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='chats'"
                ).fetchone() is None:
                    worker_con.close()
                    init_db(target_db_p)
                    worker_con = connect(db_path=target_db_p)
                return import_archive_path(extract_root, con=worker_con, workspace=workspace, semantic_split=semantic_split)
            finally:
                worker_con.close()

        res = await asyncio.to_thread(_extract_and_import)
    if res.get("imported_chats", 0) > 0 or res.get("canvases_found", 0) > 0:
        _bump_rev()
    return res


@app.get("/api/export/notebooklm")
def api_export_notebooklm(
    topic_id: Optional[int] = None,
    workspace: Optional[str] = None,
    since: Optional[str] = None,
    role: Optional[str] = None,
    max_chars: int = 350000,
    con=Depends(get_con),
):
    from .db import resolve_canvas_content
    max_chars = max(1000, min(int(max_chars or 350000), 5_000_000))
    clauses = ["1=1"]
    params = []
    if topic_id is not None:
        clauses.append("c.topic_id = ?")
        params.append(topic_id)
    if workspace:
        clauses.append("COALESCE(c.workspace, 'default') = ?")
        params.append(workspace)
    if since:
        clauses.append("COALESCE(c.updated, c.started, '') >= ?")
        params.append(str(since).strip())
    if role:
        role_low = str(role).strip().lower()
        if role_low in ("user", "assistant", "system", "tool"):
            clauses.append("EXISTS (SELECT 1 FROM messages m WHERE m.chat_id = c.id AND LOWER(m.role) = ?)")
            params.append(role_low)
    rows = con.execute(
        f"SELECT c.id, c.title, c.source, c.updated, c.url FROM chats c WHERE {' AND '.join(clauses)} ORDER BY COALESCE(c.updated, '') DESC LIMIT 200",
        tuple(params),
    ).fetchall()

    export_cids = [r["id"] for r in rows]
    msgs_by_chat: dict[str, list] = {}
    cvs_by_chat: dict[str, list] = {}
    for batch in _chunked(export_cids, 900):
        ph = ",".join("?" for _ in batch)
        for m in con.execute(f"SELECT chat_id, role, text FROM messages WHERE chat_id IN ({ph}) ORDER BY chat_id, idx", tuple(batch)).fetchall():
            msgs_by_chat.setdefault(m["chat_id"], []).append(m)
        for cv in con.execute(f"SELECT chat_id, title, file_path, content FROM canvases WHERE chat_id IN ({ph})", tuple(batch)).fetchall():
            cvs_by_chat.setdefault(cv["chat_id"], []).append(
                {"title": cv["title"], "content": resolve_canvas_content(cv["file_path"], cv["content"])}
            )

    parts = []
    part_idx = 1
    cur_buf = []
    cur_len = 0
    for r in rows:
        msgs = msgs_by_chat.get(r["id"], ())
        cvs = cvs_by_chat.get(r["id"], ())
        block = [f"# {r['title'] or r['id']} ({r['source']})"]
        if r["url"]:
            block.append(f"Source URL: {r['url']}")
        for m in msgs:
            block.append(f"\n**{m['role']}:** {decompress_text(m['text'])}")
        for cv in cvs:
            block.append(f"\n## Canvas: {cv['title']}\n{decompress_text(cv['content'])}")
        txt = "\n".join(block) + "\n\n---\n\n"
        if cur_buf and cur_len + len(txt) > max_chars:
            parts.append((f"notebooklm_source_{part_idx:02d}.md", "".join(cur_buf)))
            part_idx += 1
            cur_buf = []
            cur_len = 0
        cur_buf.append(txt)
        cur_len += len(txt)
    if cur_buf:
        parts.append((f"notebooklm_source_{part_idx:02d}.md", "".join(cur_buf)))

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for fname, content in parts:
            zf.writestr(fname, content.encode("utf-8"))
    return Response(
        content=buf.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": _content_disposition("chat_context_notebooklm_sources.zip")},
    )




# --- v1.8.0 Modular OOP Feature Endpoints ---
@app.get("/api/search/xray")
def api_search_xray(q: str = "", token_budget: int = 2000, limit: int = 10, workspace: str | None = None):
    from .fusion_search import FourArmFusionEngine
    token_budget = max(64, min(int(token_budget), 64000))
    limit = max(1, min(int(limit), 100))
    try:
        query_vec = _embed_query_bounded(q, timeout_s=1.8) if (q or "").strip() else None
    except Exception:
        query_vec = None
    con = connect()
    try:
        pdx_idx = _get_pdx_index(con)
        fusion_kwargs = {}
        try:
            if pdx_idx is not None and "pdx_index" in inspect.signature(FourArmFusionEngine.__init__).parameters:
                fusion_kwargs["pdx_index"] = pdx_idx
        except Exception:
            pass
        return FourArmFusionEngine(con, **fusion_kwargs).explain_query(
            q,
            token_budget=token_budget,
            query_vec=query_vec,
            limit=limit,
            workspace=workspace,
        )
    finally:
        con.close()


@app.get("/api/handoff/{chat_id}")
def api_handoff(chat_id: str, target: str = "markdown", token_budget: int = 1800, last_n_turns: int = 4):
    from .baton_handoff import BatonHandoffBuilder
    token_budget = max(128, min(int(token_budget), 64000))
    last_n_turns = max(1, min(int(last_n_turns), 50))
    con = connect()
    try:
        return BatonHandoffBuilder(con).build_handoff(chat_id, target=target, token_budget=token_budget, last_n_turns=last_n_turns)
    except ValueError as exc:
        status = 404 if "not found" in str(exc).lower() else 400
        raise HTTPException(status_code=status, detail=str(exc))
    finally:
        con.close()


@app.get("/api/radar")
def api_morning_radar(hours: int = 72, limit: int = 20, workspace: str | None = None):
    from .morning_radar import MorningRadarCompiler
    hours = max(1, min(int(hours), 8760))
    limit = max(1, min(int(limit), 200))
    con = connect()
    try:
        return MorningRadarCompiler(con).compile_window(hours=hours, workspace=workspace, limit=limit)
    finally:
        con.close()


@app.get("/api/ideas/stalled")
def api_stalled_ideas(min_turns: int = 6, days_quiet: int = 14, limit: int = 20, workspace: str | None = None):
    from .morning_radar import IdeaLifecycleAnalyzer
    min_turns = max(1, min(int(min_turns), 500))
    days_quiet = max(0, min(int(days_quiet), 3650))
    limit = max(1, min(int(limit), 200))
    con = connect()
    try:
        return IdeaLifecycleAnalyzer(con).find_stalled_ideas(min_turns=min_turns, days_quiet=days_quiet, limit=limit, workspace=workspace)
    finally:
        con.close()


def _reject_cross_origin_mutating_get(request: Request) -> None:
    sec_fetch = (request.headers.get("sec-fetch-site") or "").strip().lower()
    if sec_fetch == "cross-site":
        raise HTTPException(403, "Cross-origin state-changing GET blocked")
    origin_hdr = (request.headers.get("origin") or "").strip()
    if origin_hdr:
        origin_host = (urllib.parse.urlparse(origin_hdr).hostname or "").strip().lower()
        if origin_host and origin_host not in _LOCAL_HOSTNAMES:
            raise HTTPException(403, "Cross-origin state-changing GET blocked")


@app.get("/api/doctor")
def api_doctor(request: Request, fix: bool = False, auto_fix: bool = False, dry_run: bool = True, deep: bool = False):
    if (fix or auto_fix) and not dry_run:
        _reject_cross_origin_mutating_get(request)
    from .env_doctor import EnvironmentDoctor
    doc = EnvironmentDoctor(DB_PATH, ROOT)
    res = doc.repair(dry_run=dry_run) if (fix or auto_fix) else doc.diagnose(deep=deep)
    if isinstance(res, dict):
        try:
            from .ram_telemetry import get_ram_summary
            res["ram"] = get_ram_summary()
        except Exception:
            pass
    return res


@app.get("/api/ram")
def api_ram():
    """Return live process RAM usage, peaks, and recent telemetry events."""
    from .ram_telemetry import get_ram_summary
    return get_ram_summary()


@app.get("/api/ram/processes")
def api_ram_processes():
    """Return live breakdown of all Chat Context processes and their RAM usage."""
    from .ram_telemetry import list_cc_processes
    return list_cc_processes()


@app.get("/api/serendipity")
def api_serendipity(n: int = 3, min_sim: float = 0.25, max_sim: float = 0.65):
    if not (math.isfinite(min_sim) and math.isfinite(max_sim)):
        raise HTTPException(400, detail="min_sim and max_sim must be finite floats")
    n = max(1, min(int(n), 50))
    from .notebook_capsule import SerendipityEngine
    con = connect()
    try:
        return {"collisions": SerendipityEngine(con).find_creative_collisions(n=n, min_sim=min_sim, max_sim=max_sim)}
    finally:
        con.close()


@app.post("/api/active-tab")
def api_set_active_tab(payload: dict = Body(...)):
    """Record the currently focused AI browser tab URL/title from the Chrome extension."""
    from .chat_continuation import ActiveTabStore
    url = str(payload.get("url") or "").strip()
    if not url:
        return JSONResponse({"ok": False, "error": "url is required"}, status_code=400)
    store = ActiveTabStore()
    rec = store.record(
        url=url,
        title=str(payload.get("title") or ""),
        source=str(payload.get("source") or ""),
        chat_id=str(payload.get("chat_id") or ""),
    )
    con = connect()
    try:
        full = store.load(con) or rec
        return {"ok": True, **full}
    finally:
        con.close()


@app.get("/api/active-tab")
def api_get_active_tab():
    """Return the most recently focused AI browser tab tracked by the Chrome extension."""
    from .chat_continuation import ActiveTabStore
    con = connect()
    try:
        tab = ActiveTabStore().load(con)
        return {"ok": tab is not None, "active_tab": tab}
    finally:
        con.close()


_OPEN_TABS_LOCK = threading.Lock()
_OPEN_TABS_EVENT = threading.Event()
_OPEN_TABS_STATE: dict[str, Any] = {"tabs": [], "updated_at": 0.0}
_OPEN_TABS_CMD_QUEUE: deque[dict[str, Any]] = deque(maxlen=64)


def _enrich_open_tabs_with_db(con, tabs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    enriched: list[dict[str, Any]] = []
    lookup_ids: set[str] = set()
    lookup_urls: set[str] = set()
    staged: list[tuple[dict[str, Any], str, str, str]] = []
    for raw in tabs:
        if not isinstance(raw, dict):
            continue
        url = str(raw.get("url") or "").strip()
        if not url:
            continue
        tab_rec = {
            "tab_id": raw.get("tab_id"),
            "window_id": raw.get("window_id"),
            "title": str(raw.get("title") or "").strip(),
            "url": url,
            "active": bool(raw.get("active")),
            "discarded": bool(raw.get("discarded")),
            "frozen": bool(raw.get("frozen")),
            "status": str(raw.get("status") or "").strip(),
            "is_ai": bool(raw.get("is_ai", raw.get("is_ai_chat", False))),
            "is_ai_chat": bool(raw.get("is_ai_chat", raw.get("is_ai", False))),
            "group_id": int(raw.get("group_id")) if isinstance(raw.get("group_id"), (int, float)) else -1,
            "group_title": str(raw.get("group_title") or "").strip()[:60],
            "group_color": str(raw.get("group_color") or "").strip().lower()[:20],
            "group_collapsed": bool(raw.get("group_collapsed", False)),
            "chat_id": str(raw.get("chat_id") or "").strip(),
            "source": str(raw.get("source") or "").strip(),
        }
        canon_id, norm_url = "", ""
        try:
            canon_id, norm_url, src = canonicalize_chat_ref(url=url)
            if src and not tab_rec["source"]:
                tab_rec["source"] = str(src)
            if canon_id:
                lookup_ids.add(canon_id)
            if norm_url:
                lookup_urls.add(norm_url)
            lookup_urls.add(url)
        except Exception:
            pass
        staged.append((tab_rec, canon_id, norm_url, url))

    by_id: dict[str, Any] = {}
    by_url: dict[str, Any] = {}
    try:
        id_list = list(lookup_ids)
        for off in range(0, len(id_list), 500):
            batch = id_list[off : off + 500]
            ph = ",".join("?" for _ in batch)
            for r in con.execute(f"SELECT id, url, title, source FROM chats WHERE id IN ({ph})", tuple(batch)).fetchall():
                by_id[str(r["id"] or "")] = r
                if r["url"]:
                    by_url[str(r["url"])] = r
        url_list = [u for u in lookup_urls if u not in by_url]
        for off in range(0, len(url_list), 500):
            batch = url_list[off : off + 500]
            ph = ",".join("?" for _ in batch)
            for r in con.execute(f"SELECT id, url, title, source FROM chats WHERE url IN ({ph})", tuple(batch)).fetchall():
                by_id[str(r["id"] or "")] = r
                if r["url"]:
                    by_url[str(r["url"])] = r
    except Exception:
        pass

    for tab_rec, canon_id, norm_url, url in staged:
        row = by_id.get(canon_id) or by_url.get(norm_url) or by_url.get(url)
        if row:
            tab_rec["chat_id"] = str(row["id"] or "")
            if not tab_rec["title"]:
                tab_rec["title"] = str(row["title"] or "")
            if not tab_rec["source"]:
                tab_rec["source"] = str(row["source"] or "")
        elif canon_id and not tab_rec["chat_id"]:
            tab_rec["chat_id"] = canon_id
        enriched.append(tab_rec)
    return enriched


@app.post("/api/open-tabs")
def api_set_open_tabs(payload: dict = Body(...)):
    """Record the list of open AI browser tabs reported by the Chrome extension."""
    raw_tabs = payload.get("tabs") if isinstance(payload, dict) else None
    if not isinstance(raw_tabs, list):
        return JSONResponse({"ok": False, "error": "tabs list is required"}, status_code=400)
    con = connect()
    try:
        tabs = _enrich_open_tabs_with_db(con, raw_tabs)
    finally:
        con.close()
    now = time.time()
    with _OPEN_TABS_LOCK:
        _OPEN_TABS_STATE["tabs"] = tabs
        _OPEN_TABS_STATE["updated_at"] = now
    return {"ok": True, "count": len(tabs), "updated_at": now, "tabs": tabs}


@app.get("/tabs", response_class=HTMLResponse)
def page_tabs():
    """Serve the Virtual Tab Landscape tool directly inside the Chat Context app."""
    p = ROOT / "ui" / "tabs.html"
    if not p.is_file():
        return HTMLResponse("<h1>ui/tabs.html not found</h1>", status_code=404)
    return HTMLResponse(p.read_text(encoding="utf-8"))


@app.post("/api/tabs/open-popup")
def api_tabs_open_popup(request: Request):
    """Focus or open Virtual Tab Landscape (/tabs) in a standalone desktop window (local-only)."""
    client_host = request.client.host if request.client else ""
    forwarded = (
        request.headers.get("cf-connecting-ip")
        or request.headers.get("x-forwarded-for")
        or request.headers.get("x-real-ip")
        or request.headers.get("x-forwarded-host")
        or request.headers.get("x-forwarded-proto")
        or request.headers.get("via")
        or request.headers.get("forwarded")
    )
    is_local = client_host in ("127.0.0.1", "::1", "testclient") and not forwarded
    if not is_local:
        raise HTTPException(403, "Popup launcher is local-only")

    title = "Virtual Tab Landscape"
    port = request.url.port or 8767
    url = f"http://127.0.0.1:{port}/tabs"
    try:
        from .control_panel import (
            focus_standalone_window_win32,
            get_ui_window_mode,
            open_app_popup,
        )

        # Single-window invariant (ADR #4): focus existing window before spawning a new one.
        if focus_standalone_window_win32(title):
            return {"ok": True, "focused": True, "url": url, "title": title}

        cur_mode = get_ui_window_mode(ROOT)
        # Explicit Pop Out always launches a standalone window (never a regular browser tab).
        eff_mode = "app_shared" if cur_mode == "browser" else cur_mode
        open_app_popup(url, width=1360, height=860, title=title, mode=eff_mode)

        def _bring_front() -> None:
            for delay in (0.7, 1.0, 1.6):
                time.sleep(delay)
                if focus_standalone_window_win32(title):
                    break

        threading.Thread(target=_bring_front, name="cc-focus-tabs-popup", daemon=True).start()
        return {"ok": True, "focused": False, "mode": eff_mode, "url": url, "title": title}
    except Exception as exc:
        return {"ok": False, "url": url, "error": str(exc)}


@app.get("/api/open-tabs")
def api_get_open_tabs():
    """Return the most recently reported list of open AI browser tabs."""
    with _OPEN_TABS_LOCK:
        tabs = list(_OPEN_TABS_STATE.get("tabs") or [])
        updated_at = float(_OPEN_TABS_STATE.get("updated_at") or 0.0)
    return {"ok": True, "count": len(tabs), "updated_at": updated_at, "tabs": tabs}


def _drain_open_tab_commands(wait_s: float = 0.0) -> dict[str, Any]:
    with _OPEN_TABS_LOCK:
        if _OPEN_TABS_CMD_QUEUE:
            cmds = list(_OPEN_TABS_CMD_QUEUE)
            _OPEN_TABS_CMD_QUEUE.clear()
            _OPEN_TABS_EVENT.clear()
            return {"ok": True, "commands": cmds}
    if wait_s > 0:
        timeout = max(0.1, min(float(wait_s), 25.0))
        _OPEN_TABS_EVENT.wait(timeout=timeout)
        with _OPEN_TABS_LOCK:
            cmds = list(_OPEN_TABS_CMD_QUEUE)
            _OPEN_TABS_CMD_QUEUE.clear()
            _OPEN_TABS_EVENT.clear()
            return {"ok": True, "commands": cmds}
    return {"ok": True, "commands": []}


@app.get("/api/open-tabs/pending")
async def api_open_tabs_pending(wait_s: float = 0.0):
    """Long-poll endpoint for background.js to receive focus/refresh tab commands."""
    if wait_s and wait_s > 0:
        return await asyncio.to_thread(_drain_open_tab_commands, wait_s=wait_s)
    return _drain_open_tab_commands(wait_s=0.0)


@app.post("/api/open-tabs/focus")
def api_focus_open_tab(payload: dict = Body(...)):
    """Queue a browser tab focus command by tab_id/window_id, chat_id, or url."""
    tab_id = payload.get("tab_id")
    window_id = payload.get("window_id")
    chat_id = str(payload.get("chat_id") or "").strip()
    url = str(payload.get("url") or "").strip()

    matched = None
    with _OPEN_TABS_LOCK:
        tabs = list(_OPEN_TABS_STATE.get("tabs") or [])
        if tab_id is not None:
            matched = next((t for t in tabs if str(t.get("tab_id")) == str(tab_id)), None)
        elif chat_id:
            matched = next((t for t in tabs if t.get("chat_id") == chat_id), None)
        elif url:
            matched = next((t for t in tabs if t.get("url") == url or url in str(t.get("url") or "")), None)

        if matched:
            cmd = {
                "action": "focus",
                "tab_id": matched.get("tab_id"),
                "window_id": matched.get("window_id"),
            }
        elif tab_id is not None:
            cmd = {"action": "focus", "tab_id": tab_id, "window_id": window_id}
        else:
            return JSONResponse({"ok": False, "error": "No matching open tab found"}, status_code=404)

        _OPEN_TABS_CMD_QUEUE.append(cmd)
        _OPEN_TABS_EVENT.set()
    return {"ok": True, "queued": cmd, "tab": matched}


@app.post("/api/open-tabs/command")
def api_open_tabs_command(payload: dict = Body(...)):
    """Queue a browser tab management command: focus, close, close_window, open, move, group, ungroup, toggle_group, undo, refresh, or insert-only handover."""
    action = str(payload.get("action") or "").strip().lower()
    if action not in ("focus", "close", "close_window", "open", "move", "group", "ungroup", "toggle_group", "discard", "undo", "refresh", "reload_extension", "handover"):
        return JSONResponse({"ok": False, "error": f"Unsupported action: {action!r}"}, status_code=400)

    cmd: dict[str, Any] = {"action": action}
    if action == "open":
        url = str(payload.get("url") or "").strip()
        if not url:
            return JSONResponse({"ok": False, "error": "url is required for action='open'"}, status_code=400)
        cmd["url"] = url
        cmd["active"] = bool(payload.get("active", True))
        if payload.get("window_id") is not None:
            cmd["window_id"] = payload.get("window_id")
        if payload.get("discard"):
            cmd["discard"] = True
    elif action == "close_window":
        if payload.get("window_id") is None:
            return JSONResponse({"ok": False, "error": "window_id is required for action='close_window'"}, status_code=400)
        cmd["window_id"] = int(payload["window_id"])
    elif action == "toggle_group":
        if payload.get("group_id") is not None:
            cmd["group_id"] = int(payload["group_id"])
        if payload.get("window_id") is not None:
            cmd["window_id"] = int(payload["window_id"])
        if payload.get("title"):
            cmd["title"] = str(payload["title"]).strip()[:60]
        if cmd.get("group_id") is None and not (cmd.get("window_id") is not None and cmd.get("title")):
            return JSONResponse({"ok": False, "error": "group_id or (window_id + title) is required for toggle_group"}, status_code=400)
        cmd["collapsed"] = bool(payload.get("collapsed", True))
    elif action == "undo":
        uf = str(payload.get("undo_action") or "").strip().lower()
        if uf in ("close", "move", "group"):
            cmd["undo_action"] = uf
    elif action in ("refresh", "reload_extension"):
        pass
    elif action == "handover":
        text = str(payload.get("text") or "")
        if not text:
            return JSONResponse({"ok": False, "error": "text is required for action='handover'"}, status_code=400)
        return api_handover_open_tab(payload)
    else:
        raw_ids = payload.get("tab_ids")
        tab_ids = [int(x) for x in raw_ids if x is not None] if isinstance(raw_ids, list) else []
        if payload.get("tab_id") is not None and not tab_ids:
            tab_ids = [int(payload.get("tab_id"))]
        if not tab_ids:
            return JSONResponse({"ok": False, "error": "tab_id or tab_ids is required"}, status_code=400)
        if action == "focus":
            cmd["tab_id"] = tab_ids[0]
            if payload.get("window_id") is not None:
                cmd["window_id"] = payload.get("window_id")
        else:
            cmd["tab_ids"] = tab_ids
            if action in ("move", "group") and payload.get("window_id") is not None:
                cmd["window_id"] = int(payload.get("window_id"))
            if action == "move":
                if payload.get("index") is not None:
                    cmd["index"] = int(payload.get("index"))
                if payload.get("ungroup"):
                    cmd["ungroup"] = True
                if payload.get("group_id") is not None:
                    cmd["group_id"] = int(payload.get("group_id"))
                if payload.get("group_title"):
                    cmd["group_title"] = str(payload.get("group_title")).strip()[:60]
                if payload.get("group_color"):
                    cmd["group_color"] = _normalize_ghost_color(payload.get("group_color"))
                if "group_collapsed" in payload:
                    cmd["group_collapsed"] = bool(payload.get("group_collapsed"))
            if action == "group":
                if payload.get("group_id") is not None:
                    cmd["group_id"] = int(payload.get("group_id"))
                if payload.get("title"):
                    cmd["title"] = str(payload.get("title")).strip()[:60]
                if payload.get("color"):
                    cmd["color"] = _normalize_ghost_color(payload.get("color"))
                if "collapsed" in payload:
                    cmd["collapsed"] = bool(payload.get("collapsed"))

    with _OPEN_TABS_LOCK:
        _OPEN_TABS_CMD_QUEUE.append(cmd)
        _OPEN_TABS_EVENT.set()
    return {"ok": True, "queued": cmd}


_SAVED_WINDOWS_LOCK = threading.Lock()
_SAVED_WINDOWS_PATH = ROOT / "data" / "saved_windows.json"


def _load_saved_windows() -> list[dict[str, Any]]:
    try:
        if not _SAVED_WINDOWS_PATH.is_file():
            return []
        raw = json.loads(_SAVED_WINDOWS_PATH.read_text(encoding="utf-8"))
        return raw if isinstance(raw, list) else []
    except Exception:
        return []


def _write_saved_windows(items: list[dict[str, Any]]) -> None:
    _SAVED_WINDOWS_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = _SAVED_WINDOWS_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(items, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(_SAVED_WINDOWS_PATH)


@app.get("/api/open-tabs/windows")
def api_list_saved_windows():
    """List saved/compacted browser window snapshots stored in data/saved_windows.json."""
    with _SAVED_WINDOWS_LOCK:
        items = _load_saved_windows()
    return {"ok": True, "count": len(items), "windows": items, "path": str(_SAVED_WINDOWS_PATH)}


@app.post("/api/open-tabs/windows/save")
def api_save_open_window(payload: dict = Body(...)):
    """Save a live window's tabs to data/saved_windows.json, optionally closing the window afterward."""
    raw_wid = payload.get("window_id")
    if raw_wid is None:
        return JSONResponse({"ok": False, "error": "window_id is required"}, status_code=400)
    wid = int(raw_wid)
    name = str(payload.get("name") or f"Window {wid}").strip()[:100]
    project = str(payload.get("project") or "").strip()[:80]
    close_after = bool(payload.get("close", False))

    with _OPEN_TABS_LOCK:
        live_tabs = [t for t in (_OPEN_TABS_STATE.get("tabs") or []) if str(t.get("window_id")) == str(wid)]
    if not live_tabs:
        return JSONResponse({"ok": False, "error": f"No open AI tabs found for window_id={wid}"}, status_code=404)

    snap_tabs = [
        {
            "url": str(t.get("url") or ""),
            "title": str(t.get("title") or ""),
            "chat_id": str(t.get("chat_id") or ""),
            "source": str(t.get("source") or ""),
            "group_id": int(t.get("group_id", -1)) if isinstance(t.get("group_id"), (int, float)) else -1,
            "group_title": str(t.get("group_title") or ""),
            "group_color": str(t.get("group_color") or ""),
            "group_collapsed": bool(t.get("group_collapsed", False)),
        }
        for t in live_tabs
        if t.get("url")
    ]
    if not snap_tabs:
        return JSONResponse({"ok": False, "error": f"No savable tab URLs for window_id={wid}"}, status_code=400)

    snapshot_id = f"win_{int(time.time())}_{wid}"
    record = {
        "snapshot_id": snapshot_id,
        "window_id": wid,
        "name": name,
        "project": project,
        "saved_at": time.time(),
        "tab_count": len(snap_tabs),
        "tabs": snap_tabs,
    }
    with _SAVED_WINDOWS_LOCK:
        items = _load_saved_windows()
        items.append(record)
        _write_saved_windows(items)

    closed_queued = False
    if close_after:
        with _OPEN_TABS_LOCK:
            _OPEN_TABS_CMD_QUEUE.append({"action": "close_window", "window_id": wid})
            _OPEN_TABS_EVENT.set()
            closed_queued = True

    return {"ok": True, "snapshot": record, "closed_queued": closed_queued, "path": str(_SAVED_WINDOWS_PATH)}


@app.post("/api/open-tabs/windows/restore")
def api_restore_saved_window(payload: dict = Body(...)):
    """Queue restore_window command to reopen a saved window snapshot in Chrome."""
    sid = str(payload.get("snapshot_id") or "").strip()
    if not sid:
        return JSONResponse({"ok": False, "error": "snapshot_id is required"}, status_code=400)
    delete_after = bool(payload.get("delete", False))

    with _SAVED_WINDOWS_LOCK:
        items = _load_saved_windows()
        match = next((w for w in items if str(w.get("snapshot_id")) == sid), None)
        if not match:
            return JSONResponse({"ok": False, "error": f"Saved window not found: {sid}"}, status_code=404)
        if delete_after:
            items = [w for w in items if str(w.get("snapshot_id")) != sid]
            _write_saved_windows(items)

    cmd = {
        "action": "restore_window",
        "snapshot_id": sid,
        "tabs": list(match.get("tabs") or []),
        "focused": bool(payload.get("focused", True)),
    }
    with _OPEN_TABS_LOCK:
        _OPEN_TABS_CMD_QUEUE.append(cmd)
        _OPEN_TABS_EVENT.set()
    return {"ok": True, "queued": {"action": "restore_window", "snapshot_id": sid, "tab_count": len(cmd["tabs"])}, "deleted": delete_after}


@app.delete("/api/open-tabs/windows/{snapshot_id}")
def api_delete_saved_window(snapshot_id: str):
    """Delete a saved window snapshot from data/saved_windows.json."""
    sid = str(snapshot_id or "").strip()
    with _SAVED_WINDOWS_LOCK:
        items = _load_saved_windows()
        remaining = [w for w in items if str(w.get("snapshot_id")) != sid]
        if len(remaining) == len(items):
            return JSONResponse({"ok": False, "error": f"Saved window not found: {sid}"}, status_code=404)
        _write_saved_windows(remaining)
    return {"ok": True, "deleted": sid, "remaining": len(remaining)}


_GHOST_WINDOWS_LOCK = threading.Lock()
_GHOST_WINDOWS_PATH = ROOT / "data" / "ghost_windows.json"
_ALLOWED_TAB_GROUP_COLORS = {"grey", "blue", "red", "yellow", "green", "pink", "purple", "cyan", "orange"}


def _load_ghost_windows(*, strict: bool = False) -> list[dict[str, Any]]:
    if not _GHOST_WINDOWS_PATH.is_file():
        return []
    try:
        raw = json.loads(_GHOST_WINDOWS_PATH.read_text(encoding="utf-8"))
        if not isinstance(raw, list):
            if strict:
                raise ValueError("ghost_windows.json root is not a list")
            return []
        return raw
    except Exception:
        if strict:
            raise
        return []


def _write_ghost_windows(items: list[dict[str, Any]]) -> None:
    import tempfile
    _GHOST_WINDOWS_PATH.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(_GHOST_WINDOWS_PATH.parent),
        prefix=f".{_GHOST_WINDOWS_PATH.name}.",
        suffix=".tmp",
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(items, indent=2, ensure_ascii=False))
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(str(tmp_path), str(_GHOST_WINDOWS_PATH))
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


_UNDO_STATUS_LOCK = threading.Lock()
_UNDO_STATUS_STATE: dict[str, Any] = {
    "seq": 0,
    "ok": None,
    "action": "",
    "restored_count": 0,
    "failed_count": 0,
    "remaining_stack": 0,
    "message": "",
    "error": "",
    "ts": 0.0,
}


@app.post("/api/open-tabs/undo-result")
def api_post_open_tabs_undo_result(payload: dict = Body(...)):
    """Record the outcome of background.js executing an undo command for live UI feedback."""
    with _UNDO_STATUS_LOCK:
        seq = int(_UNDO_STATUS_STATE.get("seq") or 0) + 1
        _UNDO_STATUS_STATE.update({
            "seq": seq,
            "ok": bool(payload.get("ok", False)),
            "action": str(payload.get("action") or "")[:40],
            "restored_count": int(payload.get("restored_count") or 0),
            "failed_count": int(payload.get("failed_count") or 0),
            "remaining_stack": int(payload.get("remaining_stack") or 0),
            "message": str(payload.get("message") or "")[:240],
            "error": str(payload.get("error") or "")[:240],
            "ts": time.time(),
        })
        snap = dict(_UNDO_STATUS_STATE)
    return {"ok": True, "status": snap}


@app.get("/api/open-tabs/undo-status")
def api_get_open_tabs_undo_status():
    """Return the latest undo command execution status reported by background.js."""
    with _UNDO_STATUS_LOCK:
        snap = dict(_UNDO_STATUS_STATE)
    return {"ok": True, **snap}


def _slug_subgroup_id(raw: Any) -> str:
    s = re.sub(r"[^a-z0-9_-]+", "-", str(raw or "").strip().lower()).strip("-_")
    return s[:60]


def _normalize_ghost_subgroup(raw: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    title = str(raw.get("title") or raw.get("name") or raw.get("id") or "").strip()[:60]
    sid = _slug_subgroup_id(raw.get("id") or title)
    if not sid:
        return None
    return {
        "id": sid,
        "title": title or sid,
        "color": _normalize_ghost_color(raw.get("color") or "cyan"),
        "collapsed": bool(raw.get("collapsed", False)),
        "compacted": bool(raw.get("compacted", False)),
    }


def _normalize_ghost_subgroups(raw_list: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_list, list):
        return []
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw_list:
        ns = _normalize_ghost_subgroup(item)
        if not ns or ns["id"] in seen:
            continue
        seen.add(ns["id"])
        out.append(ns)
    return out


def _ghost_match_key(raw_url: str, chat_id: str = "") -> str:
    if chat_id:
        return f"chat:{str(chat_id).strip().lower()}"
    s = str(raw_url or "").strip()
    if not s:
        return ""
    m = re.search(r"gemini\.google\.com/(?:u/\d+/)?app/([a-zA-Z0-9_-]{8,})", s, re.I)
    if m:
        return f"chat:gemini-{m.group(1).lower()}"
    m = re.search(r"chat(?:gpt\.com|\.openai\.com)/c/([a-zA-Z0-9_-]{8,})", s, re.I)
    if m:
        return f"chat:chatgpt-{m.group(1).lower()}"
    m = re.search(r"claude\.ai/chat/([a-zA-Z0-9_-]{8,})", s, re.I)
    if m:
        return f"chat:claude-{m.group(1).lower()}"
    m = re.search(r"notebook(?:lm)?\.google\.com/notebook/([a-zA-Z0-9_-]{8,})", s, re.I)
    if m:
        return f"chat:notebooklm-{m.group(1).lower()}"
    try:
        from urllib.parse import parse_qsl, urlparse
        u = urlparse(s)
        drop = {"google_abuse", "fbclid", "gclid", "sxsrf", "sca_esv", "screen_view_count", "pli", "pageid"}
        kept = [(k, v) for k, v in parse_qsl(u.query, keep_blank_values=True) if not k.lower().startswith("utm_") and k.lower() not in drop]
        kept.sort()
        qs = "&".join(f"{k}={v}" for k, v in kept)
        path = u.path or ""
        if re.search(r"(^|\.)(docs|drive)\.google\.com$", u.netloc or "", re.I):
            path = re.sub(r"^(\/(?:document|spreadsheets|presentation|drive))\/u\/\d+(\/|$)", r"\1\2", path, flags=re.I)
        if len(path) > 1 and path.endswith("/"):
            path = path[:-1]
        frag = f"#{u.fragment}" if u.fragment.startswith("/") else ""
        return f"url:{u.scheme.lower()}://{u.netloc.lower()}{path}{('?' + qs) if qs else ''}{frag}"
    except Exception:
        return f"url:{s.lower()}"


def _normalize_ghost_tab(raw: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    url = str(raw.get("url") or "").strip()
    if not url or not re.match(r"^https?://", url, re.I):
        return None
    raw_tid = raw.get("tab_id")
    tab_id: int | None = None
    if isinstance(raw_tid, int) and not isinstance(raw_tid, bool):
        tab_id = raw_tid
    elif isinstance(raw_tid, str) and raw_tid.isdigit():
        tab_id = int(raw_tid)
    return {
        "url": url,
        "title": str(raw.get("title") or url).strip()[:300],
        "chat_id": str(raw.get("chat_id") or "").strip()[:120],
        "tab_id": tab_id,
        "source": str(raw.get("source") or "").strip()[:60],
        "dup_key": str(raw.get("dup_key") or "").strip()[:1500],
        "is_ai": bool(raw.get("is_ai", raw.get("is_ai_chat", False))),
        "sub_group": _slug_subgroup_id(raw.get("sub_group") or ""),
    }


def _normalize_ghost_mode(raw: Any, default: str = "active") -> str:
    m = str(raw or default).strip().lower()
    return m if m in ("active", "preview") else default


def _normalize_ghost_color(raw: Any) -> str:
    c = str(raw or "blue").strip().lower()
    return c if c in _ALLOWED_TAB_GROUP_COLORS else "blue"


@app.get("/api/open-tabs/ghosts")
def api_list_ghost_windows():
    """List persistent active ghost windows stored in data/ghost_windows.json."""
    with _GHOST_WINDOWS_LOCK:
        items = _load_ghost_windows(strict=False)
    return {"ok": True, "count": len(items), "ghosts": items, "path": str(_GHOST_WINDOWS_PATH)}


@app.post("/api/open-tabs/ghosts/apply")
def api_apply_ghost_window(payload: dict = Body(...)):
    """Persist an active ghost window image and queue opening/moving/grouping its tabs in Chrome."""
    raw_gid = str(payload.get("ghost_id") or "").strip()
    if not raw_gid:
        return JSONResponse({"ok": False, "error": "ghost_id is required"}, status_code=400)
    ghost_id = re.sub(r"[^A-Za-z0-9._-]+", "-", raw_gid)[:80]
    title = str(payload.get("title") or ghost_id).strip()[:100]
    color = _normalize_ghost_color(payload.get("color"))
    force_new_window = bool(payload.get("force_new_window", False))

    raw_tabs = payload.get("tabs")
    norm_tabs: list[dict[str, Any]] = []
    if isinstance(raw_tabs, list):
        for rt in raw_tabs:
            nt = _normalize_ghost_tab(rt)
            if nt:
                norm_tabs.append(nt)

    now = time.time()
    target_window_id: int | None = None
    raw_twid = payload.get("target_window_id")
    if isinstance(raw_twid, int) and not isinstance(raw_twid, bool):
        target_window_id = raw_twid
    elif isinstance(raw_twid, str) and raw_twid.isdigit():
        target_window_id = int(raw_twid)

    try:
        with _GHOST_WINDOWS_LOCK:
            items = _load_ghost_windows(strict=True)
            existing = next((g for g in items if str(g.get("ghost_id")) == ghost_id), None)
            if not norm_tabs and existing:
                norm_tabs = list(existing.get("tabs") or [])
            if not norm_tabs:
                return JSONResponse({"ok": False, "error": "At least one http(s) tab is required"}, status_code=400)
            if existing is None:
                norm_sgs = _normalize_ghost_subgroups(payload.get("sub_groups"))
                record: dict[str, Any] = {
                    "ghost_id": ghost_id,
                    "project_key": str(payload.get("project_key") or "").strip()[:60],
                    "title": title,
                    "color": color,
                    "mode": "active",
                    "window_id": target_window_id if not force_new_window else None,
                    "created_at": now,
                    "updated_at": now,
                    "last_applied_at": now,
                    "sub_groups": norm_sgs,
                    "tabs": norm_tabs,
                }
                items.append(record)
            else:
                if target_window_id is None and not force_new_window and existing.get("window_id") is not None:
                    try:
                        target_window_id = int(existing["window_id"])
                    except (TypeError, ValueError):
                        target_window_id = None
                existing["title"] = title
                existing["color"] = color
                existing["mode"] = "active"
                if payload.get("project_key"):
                    existing["project_key"] = str(payload.get("project_key")).strip()[:60]
                if "sub_groups" in payload and isinstance(payload.get("sub_groups"), list):
                    norm_sgs = _normalize_ghost_subgroups(payload.get("sub_groups"))
                    existing["sub_groups"] = norm_sgs
                else:
                    norm_sgs = _normalize_ghost_subgroups(existing.get("sub_groups"))
                existing["tabs"] = norm_tabs
                existing["updated_at"] = now
                existing["last_applied_at"] = now
                if force_new_window:
                    existing["window_id"] = None
                record = dict(existing)
            _write_ghost_windows(items)
    except Exception as exc:
        return JSONResponse({"ok": False, "error": f"Failed to persist ghost window: {exc}"}, status_code=500)

    cmd = {
        "action": "apply_ghost_window",
        "ghost_id": ghost_id,
        "title": title,
        "color": color,
        "target_window_id": None if force_new_window else target_window_id,
        "force_new_window": force_new_window,
        "sub_groups": norm_sgs,
        "tabs": norm_tabs,
    }
    with _OPEN_TABS_LOCK:
        _OPEN_TABS_CMD_QUEUE.append(cmd)
        _OPEN_TABS_EVENT.set()
    return {"ok": True, "ghost": record, "queued": {"action": "apply_ghost_window", "ghost_id": ghost_id, "tab_count": len(norm_tabs)}}


@app.post("/api/open-tabs/ghosts/save")
def api_save_ghost_window(payload: dict = Body(...)):
    """Create or update a persistent active ghost window record without dispatching a browser command."""
    raw_gid = str(payload.get("ghost_id") or "").strip()
    if not raw_gid:
        return JSONResponse({"ok": False, "error": "ghost_id is required"}, status_code=400)
    ghost_id = re.sub(r"[^A-Za-z0-9._-]+", "-", raw_gid)[:80]
    now = time.time()
    try:
        with _GHOST_WINDOWS_LOCK:
            items = _load_ghost_windows(strict=True)
            existing = next((g for g in items if str(g.get("ghost_id")) == ghost_id), None)
            if existing is None:
                raw_tabs = payload.get("tabs") if isinstance(payload.get("tabs"), list) else []
                norm_tabs = [nt for rt in raw_tabs if (nt := _normalize_ghost_tab(rt))]
                raw_wid = payload.get("window_id")
                wid = int(raw_wid) if isinstance(raw_wid, int) and not isinstance(raw_wid, bool) else None
                record: dict[str, Any] = {
                    "ghost_id": ghost_id,
                    "project_key": str(payload.get("project_key") or "").strip()[:60],
                    "title": str(payload.get("title") or ghost_id).strip()[:100],
                    "color": _normalize_ghost_color(payload.get("color")),
                    "mode": _normalize_ghost_mode(payload.get("mode"), "active"),
                    "window_id": wid,
                    "created_at": now,
                    "updated_at": now,
                    "last_applied_at": None,
                    "sub_groups": _normalize_ghost_subgroups(payload.get("sub_groups")),
                    "tabs": norm_tabs,
                }
                items.append(record)
            else:
                if "title" in payload and str(payload.get("title") or "").strip():
                    existing["title"] = str(payload["title"]).strip()[:100]
                if "color" in payload:
                    existing["color"] = _normalize_ghost_color(payload.get("color"))
                if "mode" in payload:
                    existing["mode"] = _normalize_ghost_mode(payload.get("mode"), existing.get("mode") or "active")
                if "project_key" in payload:
                    existing["project_key"] = str(payload.get("project_key") or "").strip()[:60]
                if "sub_groups" in payload and isinstance(payload.get("sub_groups"), list):
                    existing["sub_groups"] = _normalize_ghost_subgroups(payload.get("sub_groups"))
                if "window_id" in payload:
                    rw = payload.get("window_id")
                    if rw is None:
                        existing["window_id"] = None
                    elif isinstance(rw, int) and not isinstance(rw, bool):
                        existing["window_id"] = rw
                    elif isinstance(rw, str) and rw.isdigit():
                        existing["window_id"] = int(rw)
                if "tabs" in payload and isinstance(payload.get("tabs"), list):
                    existing["tabs"] = [nt for rt in payload["tabs"] if (nt := _normalize_ghost_tab(rt))]
                existing["updated_at"] = now
                record = dict(existing)
            _write_ghost_windows(items)
    except Exception as exc:
        return JSONResponse({"ok": False, "error": f"Failed to save ghost window: {exc}"}, status_code=500)
    return {"ok": True, "ghost": record, "path": str(_GHOST_WINDOWS_PATH)}


@app.post("/api/open-tabs/ghosts/save-batch")
def api_save_ghost_windows_batch(payload: dict = Body(...)):
    """Atomically persist preview ghost windows without touching any active ghost records."""
    raw_ghosts = payload.get("ghosts")
    if not isinstance(raw_ghosts, list):
        return JSONResponse({"ok": False, "error": "ghosts list is required"}, status_code=400)
    replace_previews = bool(payload.get("replace_previews", False))
    now = time.time()
    try:
        with _GHOST_WINDOWS_LOCK:
            items = _load_ghost_windows(strict=True)
            active_items = [g for g in items if _normalize_ghost_mode(g.get("mode"), "active") == "active"]
            active_ids = {str(g.get("ghost_id")) for g in active_items}
            if replace_previews:
                prev_map: dict[str, dict[str, Any]] = {}
                next_items = list(active_items)
            else:
                prev_map = {
                    str(g.get("ghost_id")): g
                    for g in items
                    if _normalize_ghost_mode(g.get("mode"), "active") == "preview"
                }
                next_items = list(items)
            by_id = {str(g.get("ghost_id")): g for g in next_items}
            saved_count = 0
            for rg in raw_ghosts:
                if not isinstance(rg, dict):
                    continue
                raw_gid = str(rg.get("ghost_id") or "").strip()
                if not raw_gid:
                    continue
                gid = re.sub(r"[^A-Za-z0-9._-]+", "-", raw_gid)[:80]
                if gid in active_ids:
                    continue
                norm_tabs = [nt for rt in (rg.get("tabs") or []) if (nt := _normalize_ghost_tab(rt))]
                prev_rec = prev_map.get(gid) or {}
                norm_sgs = (
                    _normalize_ghost_subgroups(rg.get("sub_groups"))
                    if isinstance(rg.get("sub_groups"), list)
                    else _normalize_ghost_subgroups(prev_rec.get("sub_groups"))
                )
                rec = {
                    "ghost_id": gid,
                    "project_key": str(rg.get("project_key") or "").strip()[:60],
                    "merge_into_ghost_id": str(rg.get("merge_into_ghost_id") or "").strip()[:80],
                    "title": str(rg.get("title") or gid).strip()[:100],
                    "color": _normalize_ghost_color(rg.get("color")),
                    "mode": "preview",
                    "window_id": None,
                    "created_at": float(prev_rec.get("created_at") or now),
                    "updated_at": now,
                    "last_applied_at": None,
                    "sub_groups": norm_sgs,
                    "tabs": norm_tabs,
                }
                if gid in by_id:
                    by_id[gid].update(rec)
                else:
                    next_items.append(rec)
                    by_id[gid] = rec
                saved_count += 1
            _write_ghost_windows(next_items)
    except Exception as exc:
        return JSONResponse({"ok": False, "error": f"Failed to batch-save preview ghosts: {exc}"}, status_code=500)
    return {"ok": True, "saved_count": saved_count, "total": len(next_items), "path": str(_GHOST_WINDOWS_PATH)}


@app.post("/api/open-tabs/ghosts/{ghost_id}/bound")
def api_bind_ghost_window(ghost_id: str, payload: dict = Body(...)):
    """Record the Chrome window_id and live tab_ids after background.js executes apply_ghost_window."""
    gid = re.sub(r"[^A-Za-z0-9._-]+", "-", str(ghost_id or "").strip())[:80]
    raw_wid = payload.get("window_id")
    if isinstance(raw_wid, bool) or raw_wid is None:
        return JSONResponse({"ok": False, "error": "window_id is required"}, status_code=400)
    try:
        wid = int(raw_wid)
    except (TypeError, ValueError):
        return JSONResponse({"ok": False, "error": "window_id must be an integer"}, status_code=400)

    tab_id_map = payload.get("tab_id_map") if isinstance(payload.get("tab_id_map"), dict) else {}
    now = time.time()
    try:
        with _GHOST_WINDOWS_LOCK:
            items = _load_ghost_windows(strict=True)
            match = next((g for g in items if str(g.get("ghost_id")) == gid), None)
            if not match:
                return JSONResponse({"ok": False, "error": f"Ghost window not found: {gid}"}, status_code=404)
            only_if_window_unset = bool(payload.get("only_if_window_unset", False))
            if not only_if_window_unset or match.get("window_id") is None:
                match["window_id"] = wid
            if not only_if_window_unset:
                match["mode"] = "active"
            match["updated_at"] = now
            match["last_applied_at"] = now
            match["last_moved_count"] = int(payload.get("moved_count") or 0)
            match["last_opened_count"] = int(payload.get("opened_count") or 0)
            match["last_discarded_count"] = int(payload.get("discarded_count") or 0)
            if tab_id_map:
                for t in match.get("tabs") or []:
                    dk = str(t.get("dup_key") or "")
                    u = str(t.get("url") or "")
                    ck = _ghost_match_key(u, str(t.get("chat_id") or ""))
                    new_tid = tab_id_map.get(ck) if ck else None
                    if new_tid is None and dk:
                        new_tid = tab_id_map.get(dk)
                    if new_tid is None:
                        new_tid = tab_id_map.get(u)
                    if isinstance(new_tid, int) and not isinstance(new_tid, bool):
                        t["tab_id"] = new_tid
            _write_ghost_windows(items)
            record = dict(match)
    except Exception as exc:
        return JSONResponse({"ok": False, "error": f"Failed to bind ghost window: {exc}"}, status_code=500)
    return {"ok": True, "ghost": record}


def _tabs_to_ghost_roster_and_subgroups(raw_tabs: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Convert live or saved-window tabs into normalized ghost tabs and sub_groups from Chrome tabGroups."""
    sgs: list[dict[str, Any]] = []
    sg_seen: dict[str, str] = {}
    roster: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    for t in raw_tabs:
        if not isinstance(t, dict):
            continue
        url = str(t.get("url") or "").strip()
        if not url or not re.match(r"^https?://", url, re.I):
            continue
        chat_id = str(t.get("chat_id") or "").strip()
        dup_key = str(t.get("dup_key") or "").strip() or _ghost_match_key(url, chat_id)
        dedupe_k = (dup_key or url).lower()
        if dedupe_k in seen_keys:
            continue
        seen_keys.add(dedupe_k)
        gt = str(t.get("group_title") or "").strip()[:60]
        sg_id = ""
        if gt:
            sg_id = sg_seen.get(gt.lower()) or _slug_subgroup_id(gt)
            if sg_id and gt.lower() not in sg_seen:
                sg_seen[gt.lower()] = sg_id
                if not any(x["id"] == sg_id for x in sgs):
                    sgs.append({
                        "id": sg_id,
                        "title": gt,
                        "color": _normalize_ghost_color(t.get("group_color") or "cyan"),
                        "collapsed": bool(t.get("group_collapsed", False)),
                        "compacted": False,
                    })
        raw_tid = t.get("tab_id")
        tab_id = int(raw_tid) if isinstance(raw_tid, int) and not isinstance(raw_tid, bool) else None
        roster.append({
            "url": url,
            "title": str(t.get("title") or url).strip()[:300],
            "chat_id": chat_id[:120],
            "tab_id": tab_id,
            "source": str(t.get("source") or "").strip()[:60],
            "dup_key": dup_key[:1500],
            "is_ai": bool(t.get("is_ai", t.get("is_ai_chat", False))),
            "sub_group": sg_id,
        })
    return roster, sgs


def _backup_ghost_windows(label: str = "reset") -> str:
    if not _GHOST_WINDOWS_PATH.is_file():
        return ""
    bdir = ROOT / "data" / "backups"
    bdir.mkdir(parents=True, exist_ok=True)
    ts = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    safe_lbl = re.sub(r"[^a-z0-9_-]+", "_", label.lower()).strip("_")[:24] or "reset"
    bpath = bdir / f"ghost_windows_{ts}_{safe_lbl}.json.bak"
    bpath.write_bytes(_GHOST_WINDOWS_PATH.read_bytes())
    return str(bpath)


@app.post("/api/open-tabs/ghosts/archive-window")
def api_archive_window_as_ghost(payload: dict = Body(...)):
    """Archive a live Chrome window directly into data/ghost_windows.json as a persistent GHOST · CLOSED card."""
    raw_wid = payload.get("window_id")
    if raw_wid is None or isinstance(raw_wid, bool):
        return JSONResponse({"ok": False, "error": "window_id is required"}, status_code=400)
    try:
        wid = int(raw_wid)
    except (TypeError, ValueError):
        return JSONResponse({"ok": False, "error": "window_id must be an integer"}, status_code=400)
    name = str(payload.get("name") or f"Archived Window {wid}").strip()[:100]
    color = _normalize_ghost_color(payload.get("color") or "purple")
    close_after = bool(payload.get("close", True))

    with _OPEN_TABS_LOCK:
        live_tabs = [t for t in (_OPEN_TABS_STATE.get("tabs") or []) if str(t.get("window_id")) == str(wid)]
    if not live_tabs:
        return JSONResponse({"ok": False, "error": f"No open tabs found for window_id={wid}"}, status_code=404)

    roster, sgs = _tabs_to_ghost_roster_and_subgroups(live_tabs)
    if not roster:
        return JSONResponse({"ok": False, "error": f"No http(s) tab URLs found for window_id={wid}"}, status_code=400)

    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:36] or str(wid)
    now = time.time()
    try:
        with _GHOST_WINDOWS_LOCK:
            items = _load_ghost_windows(strict=True)
            existing_ids = {str(g.get("ghost_id")) for g in items}
            base_gid = f"ghost-arch-{slug}"
            ghost_id = base_gid if base_gid not in existing_ids else f"{base_gid}-{int(now) % 10000}"
            record: dict[str, Any] = {
                "ghost_id": ghost_id,
                "project_key": slug,
                "title": name,
                "color": color,
                "mode": "active",
                "window_id": None,
                "archived_from_window_id": wid,
                "archived_at": now,
                "created_at": now,
                "updated_at": now,
                "last_applied_at": None,
                "sub_groups": sgs,
                "tabs": roster,
            }
            items.append(record)
            _write_ghost_windows(items)
    except Exception as exc:
        return JSONResponse({"ok": False, "error": f"Failed to archive window as ghost: {exc}"}, status_code=500)

    closed_queued = False
    if close_after:
        with _OPEN_TABS_LOCK:
            _OPEN_TABS_CMD_QUEUE.append({"action": "close_window", "window_id": wid})
            _OPEN_TABS_EVENT.set()
            closed_queued = True
    return {"ok": True, "ghost": record, "closed_queued": closed_queued, "tab_count": len(roster), "path": str(_GHOST_WINDOWS_PATH)}


@app.post("/api/open-tabs/windows/{snapshot_id}/to-ghost")
def api_convert_saved_window_to_ghost(snapshot_id: str, payload: dict = Body(default={})):
    """Move a saved_windows.json snapshot into data/ghost_windows.json as a persistent GHOST · CLOSED card."""
    sid = str(snapshot_id or "").strip()
    if not sid:
        return JSONResponse({"ok": False, "error": "snapshot_id is required"}, status_code=400)
    remove_snapshot = bool((payload or {}).get("delete_snapshot", True))
    with _SAVED_WINDOWS_LOCK:
        saved_items = _load_saved_windows()
        match = next((w for w in saved_items if str(w.get("snapshot_id")) == sid), None)
        if not match:
            return JSONResponse({"ok": False, "error": f"Saved window not found: {sid}"}, status_code=404)
        roster, sgs = _tabs_to_ghost_roster_and_subgroups(list(match.get("tabs") or []))
        if not roster:
            return JSONResponse({"ok": False, "error": "Saved window has no http(s) URLs"}, status_code=400)
        name = str((payload or {}).get("title") or match.get("name") or sid).strip()[:100]
        color = _normalize_ghost_color((payload or {}).get("color") or "teal")
        slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:36] or "saved"
        now = time.time()
        try:
            with _GHOST_WINDOWS_LOCK:
                g_items = _load_ghost_windows(strict=True)
                existing_ids = {str(g.get("ghost_id")) for g in g_items}
                base_gid = f"ghost-arch-{slug}"
                ghost_id = base_gid if base_gid not in existing_ids else f"{base_gid}-{int(now) % 10000}"
                record: dict[str, Any] = {
                    "ghost_id": ghost_id,
                    "project_key": slug,
                    "title": name,
                    "color": color,
                    "mode": "active",
                    "window_id": None,
                    "archived_from_window_id": match.get("window_id"),
                    "archived_at": float(match.get("saved_at") or now),
                    "created_at": float(match.get("saved_at") or now),
                    "updated_at": now,
                    "last_applied_at": None,
                    "sub_groups": sgs,
                    "tabs": roster,
                }
                g_items.append(record)
                _write_ghost_windows(g_items)
        except Exception as exc:
            return JSONResponse({"ok": False, "error": f"Failed to create ghost from snapshot: {exc}"}, status_code=500)
        if remove_snapshot:
            remaining = [w for w in saved_items if str(w.get("snapshot_id")) != sid]
            _write_saved_windows(remaining)
    return {"ok": True, "ghost": record, "deleted_snapshot": remove_snapshot, "tab_count": len(roster)}


@app.post("/api/open-tabs/ghosts/reset")
def api_reset_ghost_windows(payload: dict = Body(default={})):
    """Safely reset draft preview ghosts or all ghosts (with automatic backup in data/backups/). Never closes Chrome tabs."""
    scope = str((payload or {}).get("scope") or "previews").strip().lower()
    if scope not in ("previews", "all"):
        return JSONResponse({"ok": False, "error": f"Unsupported scope: {scope!r}. Use 'previews' or 'all'."}, status_code=400)
    try:
        with _GHOST_WINDOWS_LOCK:
            items = _load_ghost_windows(strict=True)
            backup_path = _backup_ghost_windows(f"reset_{scope}") if items else ""
            if scope == "previews":
                remaining = [g for g in items if _normalize_ghost_mode(g.get("mode"), "active") == "active"]
            else:
                remaining = []
            removed = len(items) - len(remaining)
            _write_ghost_windows(remaining)
    except Exception as exc:
        return JSONResponse({"ok": False, "error": f"Failed to reset ghosts: {exc}"}, status_code=500)
    return {"ok": True, "scope": scope, "removed": removed, "remaining": len(remaining), "backup_path": backup_path}


@app.delete("/api/open-tabs/ghosts/{ghost_id}")
def api_delete_ghost_window(ghost_id: str):
    """Remove a persistent active ghost window from data/ghost_windows.json (leaves live tabs open)."""
    gid = re.sub(r"[^A-Za-z0-9._-]+", "-", str(ghost_id or "").strip())[:80]
    try:
        with _GHOST_WINDOWS_LOCK:
            items = _load_ghost_windows(strict=True)
            remaining = [g for g in items if str(g.get("ghost_id")) != gid]
            if len(remaining) == len(items):
                return JSONResponse({"ok": False, "error": f"Ghost window not found: {gid}"}, status_code=404)
            _write_ghost_windows(remaining)
    except Exception as exc:
        return JSONResponse({"ok": False, "error": f"Failed to delete ghost window: {exc}"}, status_code=500)
    return {"ok": True, "deleted": gid, "remaining": len(remaining)}


@app.post("/api/open-tabs/ghosts/{ghost_id}/subgroups")
def api_upsert_ghost_subgroup(ghost_id: str, payload: dict = Body(...)):
    """Create or update a sub-project tab group inside a persistent ghost window."""
    gid = re.sub(r"[^A-Za-z0-9._-]+", "-", str(ghost_id or "").strip())[:80]
    ns = _normalize_ghost_subgroup(payload)
    if not ns:
        return JSONResponse({"ok": False, "error": "title or id is required for sub-group"}, status_code=400)
    now = time.time()
    try:
        with _GHOST_WINDOWS_LOCK:
            items = _load_ghost_windows(strict=True)
            match = next((g for g in items if str(g.get("ghost_id")) == gid), None)
            if not match:
                return JSONResponse({"ok": False, "error": f"Ghost window not found: {gid}"}, status_code=404)
            sgs = _normalize_ghost_subgroups(match.get("sub_groups"))
            ex = next((s for s in sgs if s["id"] == ns["id"]), None)
            if ex is None:
                sgs.append(ns)
            else:
                if "title" in payload and str(payload.get("title") or "").strip():
                    ex["title"] = ns["title"]
                if "color" in payload:
                    ex["color"] = ns["color"]
                if "collapsed" in payload:
                    ex["collapsed"] = bool(payload.get("collapsed"))
                if "compacted" in payload:
                    ex["compacted"] = bool(payload.get("compacted"))
            match["sub_groups"] = sgs
            match["updated_at"] = now
            _write_ghost_windows(items)
            record = dict(match)
    except Exception as exc:
        return JSONResponse({"ok": False, "error": f"Failed to save sub-group: {exc}"}, status_code=500)
    return {"ok": True, "subgroup": ns, "ghost": record}


@app.delete("/api/open-tabs/ghosts/{ghost_id}/subgroups/{sub_id}")
def api_delete_ghost_subgroup(ghost_id: str, sub_id: str, delete_tabs: bool = False):
    """Delete a sub-project tab group; returns its tabs to General unless delete_tabs=true."""
    gid = re.sub(r"[^A-Za-z0-9._-]+", "-", str(ghost_id or "").strip())[:80]
    sid = _slug_subgroup_id(sub_id)
    now = time.time()
    try:
        with _GHOST_WINDOWS_LOCK:
            items = _load_ghost_windows(strict=True)
            match = next((g for g in items if str(g.get("ghost_id")) == gid), None)
            if not match:
                return JSONResponse({"ok": False, "error": f"Ghost window not found: {gid}"}, status_code=404)
            sgs = _normalize_ghost_subgroups(match.get("sub_groups"))
            next_sgs = [s for s in sgs if s["id"] != sid]
            if len(next_sgs) == len(sgs):
                return JSONResponse({"ok": False, "error": f"Sub-group not found: {sid}"}, status_code=404)
            match["sub_groups"] = next_sgs
            if delete_tabs:
                match["tabs"] = [t for t in (match.get("tabs") or []) if _slug_subgroup_id(t.get("sub_group")) != sid]
            else:
                for t in match.get("tabs") or []:
                    if _slug_subgroup_id(t.get("sub_group")) == sid:
                        t["sub_group"] = ""
            match["updated_at"] = now
            _write_ghost_windows(items)
            record = dict(match)
    except Exception as exc:
        return JSONResponse({"ok": False, "error": f"Failed to delete sub-group: {exc}"}, status_code=500)
    return {"ok": True, "deleted": sid, "ghost": record}


@app.post("/api/open-tabs/ghosts/{ghost_id}/subgroups/{sub_id}/compact")
def api_compact_ghost_subgroup(ghost_id: str, sub_id: str):
    """Close live Chrome tabs belonging to a sub-project tab group while preserving them in ghost_windows.json."""
    gid = re.sub(r"[^A-Za-z0-9._-]+", "-", str(ghost_id or "").strip())[:80]
    sid = _slug_subgroup_id(sub_id)
    now = time.time()
    try:
        with _OPEN_TABS_LOCK:
            live_tabs = list(_OPEN_TABS_STATE.get("tabs") or [])
        with _GHOST_WINDOWS_LOCK:
            items = _load_ghost_windows(strict=True)
            match = next((g for g in items if str(g.get("ghost_id")) == gid), None)
            if not match:
                return JSONResponse({"ok": False, "error": f"Ghost window not found: {gid}"}, status_code=404)
            sgs = _normalize_ghost_subgroups(match.get("sub_groups"))
            sg = next((s for s in sgs if s["id"] == sid), None)
            if not sg:
                return JSONResponse({"ok": False, "error": f"Sub-group not found: {sid}"}, status_code=404)
            sub_tabs = [t for t in (match.get("tabs") or []) if _slug_subgroup_id(t.get("sub_group")) == sid]
            sub_ids: set[int] = set()
            sub_keys: set[str] = set()
            for st in sub_tabs:
                if isinstance(st.get("tab_id"), int):
                    sub_ids.add(st["tab_id"])
                mk = st.get("dup_key") or _ghost_match_key(str(st.get("url") or ""), str(st.get("chat_id") or ""))
                if mk:
                    sub_keys.add(mk)
            live_to_close: list[int] = []
            seen_live: set[int] = set()
            bound_wid = match.get("window_id")
            for lt in live_tabs:
                ltid = lt.get("tab_id")
                if not isinstance(ltid, int) or ltid in seen_live:
                    continue
                lt_key = _ghost_match_key(str(lt.get("url") or ""), str(lt.get("chat_id") or ""))
                hit = (ltid in sub_ids) or (bool(lt_key) and lt_key in sub_keys)
                if not hit and bound_wid is not None and str(lt.get("window_id")) == str(bound_wid):
                    gt = str(lt.get("group_title") or "").strip().lower()
                    if gt and gt == sg["title"].strip().lower():
                        hit = True
                if hit:
                    seen_live.add(ltid)
                    live_to_close.append(ltid)
            sg["compacted"] = True
            sg["collapsed"] = True
            match["sub_groups"] = sgs
            match["updated_at"] = now
            _write_ghost_windows(items)
            record = dict(match)
            sg_title = sg["title"]
    except Exception as exc:
        return JSONResponse({"ok": False, "error": f"Failed to compact sub-group: {exc}"}, status_code=500)

    cmd_queued = False
    if live_to_close:
        with _OPEN_TABS_LOCK:
            _OPEN_TABS_CMD_QUEUE.append({
                "action": "compact_subgroup",
                "ghost_id": gid,
                "sub_group_id": sid,
                "title": sg_title,
                "tab_ids": live_to_close,
            })
            _OPEN_TABS_EVENT.set()
            cmd_queued = True
    return {"ok": True, "ghost": record, "closing_count": len(live_to_close), "tab_ids": live_to_close, "queued": cmd_queued}


@app.post("/api/open-tabs/ghosts/{ghost_id}/subgroups/{sub_id}/reopen")
def api_reopen_ghost_subgroup(ghost_id: str, sub_id: str, payload: dict = Body(default={})):
    """Lazily reopen/move tabs belonging to a sub-project tab group into its dedicated Chrome tab group."""
    gid = re.sub(r"[^A-Za-z0-9._-]+", "-", str(ghost_id or "").strip())[:80]
    sid = _slug_subgroup_id(sub_id)
    force_new_window = bool((payload or {}).get("force_new_window", False))
    now = time.time()
    try:
        with _GHOST_WINDOWS_LOCK:
            items = _load_ghost_windows(strict=True)
            match = next((g for g in items if str(g.get("ghost_id")) == gid), None)
            if not match:
                return JSONResponse({"ok": False, "error": f"Ghost window not found: {gid}"}, status_code=404)
            sgs = _normalize_ghost_subgroups(match.get("sub_groups"))
            sg = next((s for s in sgs if s["id"] == sid), None)
            if not sg:
                return JSONResponse({"ok": False, "error": f"Sub-group not found: {sid}"}, status_code=404)
            sub_tabs = [nt for rt in (match.get("tabs") or []) if _slug_subgroup_id(rt.get("sub_group")) == sid and (nt := _normalize_ghost_tab(rt))]
            if not sub_tabs:
                return JSONResponse({"ok": False, "error": f"Sub-group '{sg['title']}' has no saved tabs"}, status_code=400)
            sg["compacted"] = False
            sg["collapsed"] = False
            match["sub_groups"] = sgs
            match["updated_at"] = now
            match["last_applied_at"] = now
            target_wid = None if force_new_window else match.get("window_id")
            ghost_title = str(match.get("title") or gid)[:100]
            _write_ghost_windows(items)
            record = dict(match)
            sg_copy = dict(sg)
    except Exception as exc:
        return JSONResponse({"ok": False, "error": f"Failed to reopen sub-group: {exc}"}, status_code=500)

    with _OPEN_TABS_LOCK:
        _OPEN_TABS_CMD_QUEUE.append({
            "action": "reopen_subgroup",
            "ghost_id": gid,
            "sub_group_id": sid,
            "ghost_title": ghost_title,
            "sub_title": sg_copy["title"],
            "color": sg_copy["color"],
            "target_window_id": target_wid,
            "force_new_window": force_new_window,
            "tabs": sub_tabs,
        })
        _OPEN_TABS_EVENT.set()
    return {"ok": True, "ghost": record, "queued": {"action": "reopen_subgroup", "sub_group_id": sid, "tab_count": len(sub_tabs)}}


@app.post("/api/open-tabs/handover")
def api_handover_open_tab(payload: dict = Body(...)):
    """Switch to an open AI tab and insert draft handover text (strictly insert-only, submit=False)."""
    text = str(payload.get("text") or "")
    if not text:
        return JSONResponse({"ok": False, "error": "text is required"}, status_code=400)
    tab_id = payload.get("tab_id")
    window_id = payload.get("window_id")
    chat_id = str(payload.get("chat_id") or "").strip()
    url = str(payload.get("url") or "").strip()

    matched = None
    with _OPEN_TABS_LOCK:
        tabs = list(_OPEN_TABS_STATE.get("tabs") or [])
        if tab_id is not None:
            matched = next((t for t in tabs if str(t.get("tab_id")) == str(tab_id)), None)
        elif chat_id:
            matched = next((t for t in tabs if t.get("chat_id") == chat_id), None)
        elif url:
            matched = next((t for t in tabs if t.get("url") == url or url in str(t.get("url") or "")), None)

        if matched:
            cmd = {
                "action": "handover",
                "tab_id": matched.get("tab_id"),
                "window_id": matched.get("window_id"),
                "text": text,
                "submit": False,
            }
        elif tab_id is not None:
            cmd = {
                "action": "handover",
                "tab_id": tab_id,
                "window_id": window_id,
                "text": text,
                "submit": False,
            }
        else:
            return JSONResponse({"ok": False, "error": "No matching open tab found"}, status_code=404)

        _OPEN_TABS_CMD_QUEUE.append(cmd)
        _OPEN_TABS_EVENT.set()
    return {"ok": True, "queued": cmd, "tab": matched}


@app.post("/api/open-tabs/read")
async def api_read_open_tab(request: Request):
    """Read visible text, Markdown, compact accessibility extract, or stripped DOM from an open Chrome tab."""
    from .tab_reader import (
        MAX_CHARS_DEFAULT,
        MAX_DEPTH_DEFAULT,
        VALID_FORMATS,
        normalize_format,
        request_tab_read_via_queue,
    )

    raw_bytes = await request.body()
    if raw_bytes:
        try:
            body = json.loads(raw_bytes.decode("utf-8", errors="replace"))
        except (json.JSONDecodeError, ValueError):
            raise HTTPException(400, "Invalid JSON payload")
        if not isinstance(body, dict):
            raise HTTPException(400, "Expected JSON object payload")
    else:
        body = {}

    fmt = normalize_format(str(body.get("format") or "markdown"))
    if fmt not in VALID_FORMATS:
        return JSONResponse(
            {"ok": False, "error": f"Unsupported format {fmt!r}. Choose one of: {', '.join(VALID_FORMATS)}"},
            status_code=400,
        )

    raw_tab_id = body.get("tab_id")
    tab_id: int | None = None
    if raw_tab_id not in (None, ""):
        try:
            tab_id = int(raw_tab_id)
        except (TypeError, ValueError):
            raise HTTPException(400, "Invalid tab_id")

    chat_id = str(body.get("chat_id") or "").strip()
    url_filter = str(body.get("url") or body.get("url_filter") or "").strip()

    if tab_id is None and chat_id:
        with _OPEN_TABS_LOCK:
            tabs = list(_OPEN_TABS_STATE.get("tabs") or [])
            matched = next((t for t in tabs if t.get("chat_id") == chat_id), None)
        if matched and matched.get("tab_id") is not None:
            tab_id = int(matched["tab_id"])
            if not url_filter:
                url_filter = str(matched.get("url") or "")
        else:
            return JSONResponse({"ok": False, "error": f"No open tab matched chat_id={chat_id!r}"}, status_code=404)

    raw_timeout = body.get("timeout_s")
    if raw_timeout in (None, ""):
        timeout_s = 8.0
    else:
        try:
            timeout_s = float(raw_timeout)
        except (TypeError, ValueError):
            raise HTTPException(400, "Invalid timeout_s")
        if not math.isfinite(timeout_s):
            raise HTTPException(400, "Invalid timeout_s")

    def _enqueue(cmd: dict[str, Any]) -> None:
        with _OPEN_TABS_LOCK:
            _OPEN_TABS_CMD_QUEUE.append(cmd)
            _OPEN_TABS_EVENT.set()

    return await asyncio.to_thread(
        request_tab_read_via_queue,
        _enqueue,
        tab_id=tab_id,
        url_filter=url_filter,
        fmt=fmt,
        selector=str(body.get("selector") or ""),
        query=str(body.get("query") or body.get("search") or ""),
        max_chars=body.get("max_chars", MAX_CHARS_DEFAULT),
        max_depth=body.get("max_depth", MAX_DEPTH_DEFAULT),
        include_links=bool(body.get("include_links", True)),
        diff=bool(body.get("diff", False)),
        offset=_parse_int(body.get("offset"), 0, min_val=0, name="offset"),
        timeout_s=timeout_s,
    )


@app.post("/api/open-tabs/read-result")
async def api_read_open_tab_result(request: Request):
    """Receive an extracted lean tab snapshot posted back by the Chrome extension."""
    from .tab_reader import complete_read_request

    _max_bytes = 2 * 1024 * 1024
    cl_hdr = request.headers.get("content-length")
    if cl_hdr:
        try:
            if int(cl_hdr) > _max_bytes:
                raise HTTPException(413, "Tab read payload too large")
        except ValueError:
            pass
    raw_bytes = await request.body()
    if len(raw_bytes) > _max_bytes:
        raise HTTPException(413, "Tab read payload too large")
    try:
        body = json.loads(raw_bytes.decode("utf-8", errors="replace") or "{}")
    except (json.JSONDecodeError, ValueError):
        raise HTTPException(400, "Invalid JSON payload")
    if not isinstance(body, dict):
        raise HTTPException(400, "Expected JSON object payload")
    req_id = str(body.get("req_id") or "").strip()
    if not req_id:
        return JSONResponse({"ok": False, "error": "req_id is required"}, status_code=400)
    res = complete_read_request(req_id, body)
    if not res.get("ok"):
        return JSONResponse(res, status_code=404)
    return res


@app.get("/api/continue")
def api_continue_chat(
    chat_name: str = "",
    include_related_sessions: bool = True,
    related_limit: int = 4,
    token_budget: int = 3500,
    workspace: str | None = None,
    engine: str = "paragon",
    compact: bool = False,
):
    from .chat_continuation import ChatContinuationEngine
    related_limit = max(0, min(int(related_limit), 20))
    token_budget = max(256, min(int(token_budget), 32000))
    eff_related = False if compact else include_related_sessions
    eff_budget = min(token_budget, 1500) if compact else token_budget
    con = connect()
    try:
        res = ChatContinuationEngine(con).continue_chat(
            chat_name=chat_name,
            include_related_sessions=eff_related,
            related_limit=0 if compact else related_limit,
            token_budget=eff_budget,
            workspace=workspace,
            engine=engine,
        )
        if compact and isinstance(res, dict) and isinstance(res.get("continuation_brief"), str):
            brief = re.sub(
                r"(?ms)^#{2,3}\s+(?:Linked Canvases|Sampled Turns|Related Sessions|Recent Raw Turns|Middle Arc Keyframes)\b.*?(?=^#{2,3}\s+|\Z)",
                "",
                res["continuation_brief"],
            ).strip()
            if len(brief) > 2200:
                cid_hint = (res.get("chat") or {}).get("id") or res.get("chat_id") or chat_name
                brief = brief[:2200].rstrip() + f"\n\n[Use get_chat(chat_id='{cid_hint}') for verbatim turns]"
            res["continuation_brief"] = brief
        return res
    finally:
        con.close()


@app.post("/api/continue")
def api_continue_chat_post(payload: dict = Body(default={})):
    chat_name = str(payload.get("chat_name") or payload.get("chat_id") or "").strip()
    return api_continue_chat(
        chat_name=chat_name,
        include_related_sessions=bool(payload.get("include_related_sessions", True)),
        related_limit=_parse_int(payload.get("related_limit"), 4, min_val=0, max_val=20, name="related_limit"),
        token_budget=_parse_int(payload.get("token_budget"), 3500, min_val=256, max_val=32000, name="token_budget"),
        workspace=payload.get("workspace"),
        engine=str(payload.get("engine") or "paragon"),
        compact=bool(payload.get("compact", False)),
    )


@app.post("/api/workspaces/toggle")
def api_workspace_toggle(payload: dict = Body(...)):
    from .workspace_router import WorkspaceRouter
    router = WorkspaceRouter(ROOT, DB_PATH)
    return router.set_capture_toggle(str(payload.get("workspace") or "default"), bool(payload.get("enabled", True)))


@app.get("/api/index/audit")
def api_index_audit(request: Request, repair: bool = False):
    if repair:
        _reject_cross_origin_mutating_get(request)
    from .index_guard import IndexProvenanceGuard
    con = connect()
    try:
        guard = IndexProvenanceGuard(con)
        guard.ensure_schema()
        out = {"audit": guard.audit_dual_index()}
        if repair:
            out["repaired"] = guard.repair_orphans()
        return out
    finally:
        con.close()


_TMP_PACKS_DIR = ROOT / "data" / "tmp_packs"
_SAFE_PACK_FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,180}$")
_PACK_FMT_ALIASES = {"md": "markdown", "markdown": "markdown", "xml": "xml", "plain": "plain", "txt": "plain", "text": "plain"}


def _normalize_pack_format(raw_fmt: str | None) -> str:
    key = (raw_fmt or "markdown").strip().lower()
    if key in _PACK_FMT_ALIASES:
        return _PACK_FMT_ALIASES[key]
    raise HTTPException(status_code=400, detail=f"Unsupported format {raw_fmt!r}. Supported formats: markdown, xml, plain")


def _cleanup_old_tmp_packs(packs_dir: Path, max_age_seconds: int = 86400) -> int:
    cleaned = 0
    if not packs_dir.exists():
        return 0
    now = time.time()
    for p in packs_dir.iterdir():
        try:
            if p.is_file() and not p.is_symlink() and (now - p.stat().st_mtime) > max_age_seconds:
                p.unlink(missing_ok=True)
                cleaned += 1
        except Exception:
            continue
    return cleaned


def _fallback_pack_compressed_db(
    con,
    *,
    query: str = "",
    chat_ids: list[str] | None = None,
    token_budget: int = 1200,
    fmt: str = "markdown",
    workspace: str | None = None,
) -> dict:
    """Decompression-safe context pack fallback for compressed SQLite databases."""
    char_budget = max(256, int(token_budget) * 4)
    terms = [t for t in re.findall(r"[a-z0-9_]{2,}", (query or "").lower())][:12]
    items: list[dict] = []
    parts: list[str] = []
    used_chars = 0

    target_ids = [str(c).strip() for c in (chat_ids or []) if str(c).strip()]
    rows = []
    try:
        if target_ids:
            rows = []
            for batch in _chunked(target_ids, 900):
                ph = ",".join("?" for _ in batch)
                rows.extend(
                    con.execute(
                        f"SELECT id, title, source, updated FROM chats WHERE id IN ({ph})",
                        tuple(batch),
                    ).fetchall()
                )
            order_idx = {cid: i for i, cid in enumerate(target_ids)}
            rows.sort(key=lambda r: order_idx.get(str(r["id"]), 999999))
        else:
            ws_cols = {str(r[1]).lower() for r in con.execute("PRAGMA table_info(chats)").fetchall()}
            if workspace and "workspace" in ws_cols:
                rows = con.execute(
                    "SELECT id, title, source, updated FROM chats WHERE workspace = ? ORDER BY COALESCE(updated, started, '') DESC LIMIT 40",
                    (workspace,),
                ).fetchall()
            else:
                rows = con.execute(
                    "SELECT id, title, source, updated FROM chats ORDER BY COALESCE(updated, started, '') DESC LIMIT 40"
                ).fetchall()
    except Exception:
        rows = []

    for r in rows:
        if used_chars >= char_budget:
            break
        cid = str(r["id"])
        title = str(r["title"] or cid).strip()
        source = str(r["source"] or "chat").strip()
        updated = str(r["updated"] or "").strip()
        try:
            mrows = con.execute(
                "SELECT role, text FROM messages WHERE chat_id = ? ORDER BY idx ASC LIMIT 80",
                (cid,),
            ).fetchall()
        except Exception:
            mrows = []
        decoded_turns = []
        for mr in mrows:
            txt = decompress_text(mr["text"]).strip()
            if txt:
                decoded_turns.append((str(mr["role"] or "user"), txt))
        if not decoded_turns:
            continue
        joined_lower = (title + " " + " ".join(t for _, t in decoded_turns)).lower()
        if terms and not target_ids and not any(term in joined_lower for term in terms):
            continue
        snippet_lines = [f"{role}: {txt[:600]}" for role, txt in decoded_turns[-8:]]
        body = "\n".join(snippet_lines)
        remaining = max(120, char_budget - used_chars)
        if len(body) > remaining:
            body = body[: max(60, remaining - 3)] + "..."
        items.append({
            "kind": "chat",
            "item_id": cid,
            "title": title,
            "content": body,
            "source": source,
            "updated": updated,
        })
        if fmt == "xml":
            esc_title = title.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
            esc_body = body.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            block = f'<chat id="{cid}" title="{esc_title}" source="{source}">\n{esc_body}\n</chat>'
        elif fmt == "plain":
            block = f"=== {title} ({source}) ===\n{body}"
        else:
            block = f"### {title} ({source})\n\n{body}"
        parts.append(block)
        used_chars += len(block) + 2

    if fmt == "xml":
        clipboard_text = "<context_pack>\n" + "\n".join(parts) + "\n</context_pack>" if parts else "<context_pack />"
    elif fmt == "plain":
        clipboard_text = "\n\n".join(parts)
    else:
        header = f"# Context Pack{f': {query}' if query else ''}\n\n" if parts else ""
        clipboard_text = header + "\n\n".join(parts)

    est_tokens = max(1, (len(clipboard_text) + 3) // 4) if clipboard_text else 0
    return {
        "ok": True,
        "query": query,
        "format": fmt,
        "estimated_tokens": est_tokens,
        "item_counts": {"notes": 0, "canvases": 0, "chats": len(items)},
        "items": items,
        "clipboard_text": clipboard_text,
    }


@app.get("/api/clipboard/pack")
def api_clipboard_pack(
    q: str = "",
    query: str | None = None,
    token_budget: str | int | None = 1200,
    budget_tokens: str | int | None = None,
    fmt: str | None = None,
    format: str | None = None,
    workspace: str | None = None,
    include_notes: bool = True,
    include_canvases: bool = True,
):
    effective_query = (q if (q or "").strip() else (query or "")).strip()
    raw_budget = budget_tokens if budget_tokens is not None else token_budget
    clean_budget = _parse_int(raw_budget, 1200, min_val=64, max_val=64000, name="token_budget")
    clean_fmt = _normalize_pack_format(fmt if (fmt or "").strip() else format)
    clean_workspace = (workspace or "").strip() or None
    if clean_workspace and clean_workspace.lower() == "all":
        clean_workspace = None

    from .clipboard_packager import ClipboardPackager
    con = connect()
    try:
        packager = ClipboardPackager(con)
        pack_kwargs = {
            "query": effective_query,
            "token_budget": clean_budget,
            "fmt": clean_fmt,
            "workspace": clean_workspace,
            "include_notes": bool(include_notes),
            "include_canvases": bool(include_canvases),
        }
        try:
            sig = inspect.signature(packager.pack_query)
            filtered_kwargs = {k: v for k, v in pack_kwargs.items() if k in sig.parameters}
        except Exception:
            filtered_kwargs = {
                "query": effective_query,
                "token_budget": clean_budget,
                "fmt": clean_fmt,
                "workspace": clean_workspace,
            }
        res = packager.pack_query(**filtered_kwargs)
        if isinstance(res, dict):
            if isinstance(res.get("clipboard_text"), (bytes, bytearray, memoryview)):
                res["clipboard_text"] = decompress_text(res["clipboard_text"])
            return {"ok": True, **res}
        return {"ok": True, "query": effective_query, "format": clean_fmt, "clipboard_text": str(res or "")}
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        try:
            fb = _fallback_pack_compressed_db(
                con,
                query=effective_query,
                token_budget=clean_budget,
                fmt=clean_fmt,
                workspace=clean_workspace,
            )
            fb["fallback"] = True
            return fb
        except Exception:
            return {
                "ok": False,
                "error": str(exc),
                "query": effective_query,
                "format": clean_fmt,
                "estimated_tokens": 0,
                "item_counts": {"notes": 0, "canvases": 0, "chats": 0},
                "items": [],
                "clipboard_text": "",
            }
    finally:
        con.close()



@app.post("/api/clipboard/pack")
def api_clipboard_pack_post(
    payload: dict | None = Body(default=None),
    q: str = "",
    query: str | None = None,
    token_budget: str | int | None = None,
    budget_tokens: str | int | None = None,
    fmt: str | None = None,
    format: str | None = None,
    workspace: str | None = None,
    include_notes: bool | None = None,
    include_canvases: bool | None = None,
):
    body = payload if isinstance(payload, dict) else {}
    return api_clipboard_pack(
        q=str(body.get("q", q) or ""),
        query=body.get("query", query),
        token_budget=body.get("token_budget", token_budget if token_budget is not None else 1200),
        budget_tokens=body.get("budget_tokens", budget_tokens),
        fmt=body.get("fmt", fmt),
        format=body.get("format", format),
        workspace=body.get("workspace", workspace),
        include_notes=body.get("include_notes", True if include_notes is None else include_notes),
        include_canvases=body.get("include_canvases", True if include_canvases is None else include_canvases),
    )

@app.post("/api/pack/file")
def api_pack_to_file(payload: dict = Body(default_factory=dict)):
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="JSON object payload required")

    raw_chat_ids = payload.get("chat_ids") or []
    if isinstance(raw_chat_ids, str):
        chat_ids = [c.strip() for c in raw_chat_ids.split(",") if c.strip()]
    elif isinstance(raw_chat_ids, list):
        chat_ids = [str(c).strip() for c in raw_chat_ids if str(c).strip()]
    else:
        raise HTTPException(status_code=400, detail="chat_ids must be a list of strings")

    query_text = str(payload.get("query") or payload.get("q") or "").strip()
    raw_budget = payload.get("budget_tokens") if payload.get("budget_tokens") is not None else payload.get("token_budget")
    clean_budget = _parse_int(raw_budget, 4000, min_val=64, max_val=128000, name="budget_tokens")
    clean_fmt = _normalize_pack_format(payload.get("format") or payload.get("fmt") or "markdown")
    clean_workspace = str(payload.get("workspace") or "").strip() or None
    if clean_workspace and clean_workspace.lower() == "all":
        clean_workspace = None

    packs_dir = _TMP_PACKS_DIR.resolve()
    packs_dir.mkdir(parents=True, exist_ok=True)

    con = connect()
    try:
        helper_fn = None
        try:
            from . import clipboard_packager as _cp_mod
            helper_fn = getattr(_cp_mod, "pack_to_temp_file", None)
        except Exception:
            helper_fn = None

        if callable(helper_fn):
            try:
                sig = inspect.signature(helper_fn)
                candidate_args = {
                    "con": con,
                    "chat_ids": chat_ids,
                    "query": query_text,
                    "budget_tokens": clean_budget,
                    "token_budget": clean_budget,
                    "format": clean_fmt,
                    "fmt": clean_fmt,
                    "workspace": clean_workspace,
                    "out_dir": packs_dir,
                    "tmp_dir": packs_dir,
                    "packs_dir": packs_dir,
                    "output_dir": packs_dir,
                }
                call_kwargs = {k: v for k, v in candidate_args.items() if k in sig.parameters}
                hres = helper_fn(**call_kwargs)
                if isinstance(hres, dict) and (hres.get("filename") or hres.get("path")):
                    fname = Path(str(hres.get("filename") or Path(str(hres["path"])).name)).name
                    fpath = Path(str(hres.get("path") or (packs_dir / fname))).resolve()
                    if fpath.is_relative_to(packs_dir) and fpath.is_file():
                        fbytes = int(hres.get("bytes") if hres.get("bytes") is not None else fpath.stat().st_size)
                        cleaned_old = int(hres.get("cleaned_old") or 0)
                        return {
                            "ok": True,
                            "filename": fname,
                            "download_url": f"/api/pack/file/{fname}",
                            "path": str(fpath),
                            "bytes": fbytes,
                            "cleaned_old": cleaned_old,
                            "format": clean_fmt,
                        }
            except Exception:
                pass

        cleaned_old = _cleanup_old_tmp_packs(packs_dir, max_age_seconds=86400)
        packed_text = ""
        if chat_ids:
            fb = _fallback_pack_compressed_db(
                con,
                query=query_text,
                chat_ids=chat_ids,
                token_budget=clean_budget,
                fmt=clean_fmt,
                workspace=clean_workspace,
            )
            packed_text = fb.get("clipboard_text") or ""
        else:
            from .clipboard_packager import ClipboardPackager
            try:
                res = ClipboardPackager(con).pack_query(
                    query=query_text,
                    token_budget=clean_budget,
                    fmt=clean_fmt,
                    workspace=clean_workspace,
                )
                packed_text = res.get("clipboard_text") or ""
                if isinstance(packed_text, (bytes, bytearray, memoryview)):
                    packed_text = decompress_text(packed_text)
            except Exception:
                fb = _fallback_pack_compressed_db(
                    con,
                    query=query_text,
                    token_budget=clean_budget,
                    fmt=clean_fmt,
                    workspace=clean_workspace,
                )
                packed_text = fb.get("clipboard_text") or ""

        ext = {"markdown": ".md", "xml": ".xml", "plain": ".txt"}.get(clean_fmt, ".md")
        ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d_%H%M%S")
        digest = hashlib.sha256(f"{ts}|{query_text}|{','.join(chat_ids)}|{len(packed_text)}".encode("utf-8")).hexdigest()[:8]
        filename = f"context_pack_{ts}_{digest}{ext}"
        out_path = (packs_dir / filename).resolve()
        if not out_path.is_relative_to(packs_dir):
            raise HTTPException(status_code=500, detail="Failed to resolve safe output path")
        encoded = packed_text.encode("utf-8")
        out_path.write_bytes(encoded)
        return {
            "ok": True,
            "filename": filename,
            "download_url": f"/api/pack/file/{filename}",
            "path": str(out_path),
            "bytes": len(encoded),
            "cleaned_old": cleaned_old,
            "format": clean_fmt,
        }
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to build context pack file: {exc}")
    finally:
        con.close()


@app.get("/api/pack/file/{filename}")
def api_download_pack_file(filename: str):
    if (
        not filename
        or "\x00" in filename
        or "/" in filename
        or "\\" in filename
        or ".." in filename
        or Path(filename).name != filename
        or not _SAFE_PACK_FILENAME_RE.fullmatch(filename)
    ):
        raise HTTPException(status_code=400, detail="Invalid filename")

    packs_dir = _TMP_PACKS_DIR.resolve()
    raw_target = packs_dir / filename
    if raw_target.is_symlink():
        raise HTTPException(status_code=404, detail="Pack file not found")
    target = raw_target.resolve()
    if target.parent != packs_dir or not target.is_relative_to(packs_dir):
        raise HTTPException(status_code=400, detail="Path traversal is not allowed")
    if target.is_symlink() or not target.is_file():
        raise HTTPException(status_code=404, detail="Pack file not found")

    suffix = target.suffix.lower()
    if suffix == ".md":
        media_type = "text/markdown; charset=utf-8"
    elif suffix == ".xml":
        media_type = "application/xml; charset=utf-8"
    else:
        media_type = "text/plain; charset=utf-8"

    return FileResponse(
        path=str(target),
        media_type=media_type,
        headers={"Content-Disposition": _content_disposition(filename)},
    )


@app.get("/api/command-center", response_class=HTMLResponse)
def api_command_center():
    from .visual_drawer import VisualDashboardRenderer
    return HTMLResponse(VisualDashboardRenderer().render_command_center_html())


@app.get("/api/tunnels")
def api_tunnels(provider: str = "cloudflare_quick", port: int = 8767):
    if not (1 <= int(port) <= 65535):
        raise HTTPException(status_code=400, detail="port must be between 1 and 65535")
    from .tunnel_and_hooks import TunnelManager
    try:
        launch = TunnelManager.build_launch_command(provider=provider, port=port)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {
        "detected": TunnelManager.detect_providers(),
        "launch": launch,
    }


@app.post("/api/sync/threeway")
def api_sync_threeway(payload: dict = Body(...)):
    from .sync_threeway import ThreeWayCanvasSync
    con = connect()
    try:
        syncer = ThreeWayCanvasSync(con)
        syncer.ensure_schema()
        return syncer.reconcile_canvas(
            canvas_id=str(payload.get("canvas_id") or "canvas-default"),
            local_text=str(payload.get("local_text") or ""),
            remote_text=str(payload.get("remote_text") or ""),
            file_path=str(payload.get("file_path") or ""),
        )
    finally:
        con.close()



@app.get("/api/council/compare")
def api_council_compare(chat_ids: str = ""):
    from .council_and_lineage import CouncilComparator
    ids = [c.strip() for c in (chat_ids or "").split(",") if c.strip()]
    if not ids:
        return {"chat_ids": [], "sources": [], "consensus": [], "divergences": [], "stance_summaries": []}
    con = connect()
    try:
        return CouncilComparator(con).compare(ids)
    finally:
        con.close()


@app.get("/api/chunk/{chunk_id}")
def api_get_chunk(chunk_id: int):
    from .text_hygiene import sanitize_title, strip_chunk_framing, strip_ui_chrome
    con = connect()
    try:
        row = con.execute(
            "SELECT c.id, c.chat_id, c.idx, c.text, COALESCE(ch.title, ''), COALESCE(ch.source, ''), ch.updated, COALESCE(ch.url, '') "
            "FROM chunks c LEFT JOIN chats ch ON ch.id = c.chat_id WHERE c.id = ?",
            (chunk_id,),
        ).fetchone()
        if not row:
            return JSONResponse({"error": "chunk_not_found"}, status_code=404)
        cid, chat_id, cidx, text, title, source, updated, url = row
        text = decompress_text(text)
        if not text:
            try:
                from .storage_codec import reconstruct_chunks
                text = reconstruct_chunks(con, [int(cid)]).get(int(cid), "")
            except Exception:
                text = ""
        msgs = con.execute(
            "SELECT idx, role, ts, text FROM messages WHERE chat_id = ? ORDER BY idx ASC LIMIT 12",
            (chat_id,),
        ).fetchall()
        return {
            "chunk_id": cid,
            "chat_id": chat_id,
            "chunk_idx": cidx,
            "title": sanitize_title(title or "") if title else str(chat_id),
            "source": source or "",
            "updated": updated or "",
            "url": url or "",
            "text": strip_ui_chrome(strip_chunk_framing(text or "")),
            "messages": [
                {"idx": r[0], "role": r[1], "ts": r[2], "text": strip_ui_chrome(decompress_text(r[3]))}
                for r in msgs
                if decompress_text(r[3]).strip()
            ],
        }
    finally:
        con.close()


@app.post("/api/triage")
def api_triage_set(payload: dict = Body(default={})):
    from datetime import datetime, timedelta, timezone
    item_key = str(payload.get("item_key") or "").strip()
    state = str(payload.get("state") or "done").strip().lower()
    if not item_key or state not in ("done", "dismissed", "snoozed", "active"):
        return JSONResponse({"error": "invalid_triage_request"}, status_code=400)
    snooze_days = _parse_int(payload.get("snooze_days"), 3, min_val=1, max_val=3650, name="snooze_days")
    now = datetime.now(timezone.utc)
    now_iso = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    snooze_until = ""
    if state == "snoozed":
        snooze_until = (now + timedelta(days=max(1, snooze_days))).strftime("%Y-%m-%dT%H:%M:%SZ")
    con = connect()
    try:
        con.execute(
            "CREATE TABLE IF NOT EXISTS triage_state ("
            "item_key TEXT PRIMARY KEY, state TEXT NOT NULL DEFAULT 'active', "
            "snooze_until TEXT DEFAULT '', updated TEXT NOT NULL)"
        )
        if state == "active":
            con.execute("DELETE FROM triage_state WHERE item_key = ?", (item_key,))
        else:
            con.execute(
                "INSERT INTO triage_state(item_key, state, snooze_until, updated) VALUES(?,?,?,?) "
                "ON CONFLICT(item_key) DO UPDATE SET state=excluded.state, snooze_until=excluded.snooze_until, updated=excluded.updated",
                (item_key, state, snooze_until, now_iso),
            )
        con.commit()
        return {"ok": True, "item_key": item_key, "state": state, "snooze_until": snooze_until}
    finally:
        con.close()


@app.delete("/api/triage/{item_key:path}")
def api_triage_clear(item_key: str):
    con = connect()
    try:
        try:
            con.execute("DELETE FROM triage_state WHERE item_key = ?", (item_key,))
            con.commit()
        except sqlite3.OperationalError as exc:
            if "no such table" not in str(exc).lower():
                raise
        return {"ok": True, "item_key": item_key, "state": "active"}
    finally:
        con.close()


@app.get("/api/council")
def api_council(q: str = "", window_hours: int = 48, limit: int = 8, workspace: str | None = None):
    from .council_and_lineage import CouncilComparator
    window_hours = max(1, min(int(window_hours), 8760))
    limit = max(1, min(int(limit), 100))
    con = connect()
    try:
        sessions = CouncilComparator(con).find_parallel_sessions(
            window_hours=window_hours, limit=limit, workspace=workspace
        )
        q_clean = (q or "").strip()
        if not q_clean:
            return {"parallel_sessions": sessions}

        q_low = q_clean.lower()
        q_tokens = [t for t in re.findall(r"[a-z0-9]+", q_low) if len(t) >= 2]
        matched = []
        for sess in sessions:
            parts = list(sess.get("shared_keywords") or []) + list(sess.get("sources") or [])
            for ch in sess.get("chats") or []:
                parts.append(str(ch.get("title") or ""))
                parts.append(str(ch.get("opening_prompt") or ""))
            haystack = " ".join(parts).lower()
            if q_low in haystack or (q_tokens and any(tok in haystack for tok in q_tokens)):
                matched.append(sess)

        filtered_by_query = bool(matched)
        out_sessions = matched if filtered_by_query else sessions

        from .baton_handoff import PastSelfCritic
        critic_result = PastSelfCritic(con).find_counter_evidence(
            proposal_text=q_clean,
            top_k=5,
            workspace=workspace,
        )
        return {
            "query": q_clean,
            "filtered_by_query": filtered_by_query,
            "parallel_sessions": out_sessions,
            "critic": critic_result,
        }
    finally:
        con.close()


@app.get("/api/lineage")
def api_lineage(term: str = "", window_size: int = 3, workspace: str | None = None):
    from .council_and_lineage import ConceptLineageEngine
    window_size = max(1, min(int(window_size), 50))
    con = connect()
    try:
        return ConceptLineageEngine(con).build_timeline(term=term, window_size=window_size, workspace=workspace)
    finally:
        con.close()


@app.get("/api/prompts/dna")
def api_prompts_dna(min_occurrences: int = 2, min_sim: float = 0.65, limit: int = 10, workspace: str | None = None):
    if not math.isfinite(min_sim):
        raise HTTPException(400, detail="min_sim must be a finite float")
    min_occurrences = max(1, min(int(min_occurrences), 100))
    limit = max(1, min(int(limit), 100))
    from .prompt_dna_telemetry import PromptDNAExtractor
    con = connect()
    try:
        return {
            "templates": PromptDNAExtractor(con).find_recurring_prompts(
                min_occurrences=min_occurrences, min_sim=min_sim, limit=limit, workspace=workspace
            )
        }
    finally:
        con.close()


@app.get("/api/seismograph")
def api_seismograph(days: int = 90, workspace: str | None = None):
    from .prompt_dna_telemetry import CognitiveTelemetryEngine
    days = max(1, min(int(days), 3650))
    con = connect()
    try:
        return CognitiveTelemetryEngine(con).compute_seismograph(days=days, workspace=workspace)
    finally:
        con.close()


@app.get("/api/chats/browse")
def api_chats_browse(
    q: str = "",
    source: str = "",
    limit: int = 100,
    offset: int = 0,
    workspace: str | None = None,
    include_canvas_containers: bool = False,
):
    """Fast paginated & searchable browse endpoint across all chats for the Command Center."""
    con = connect()
    try:
        limit = max(1, min(500, int(limit)))
        offset = max(0, int(offset))
        where = []
        params: list = []
        if workspace:
            where.append("COALESCE(c.workspace, 'default') = ?")
            params.append(workspace)
        if source and source.lower() != "all":
            where.append("LOWER(COALESCE(c.source, '')) = ?")
            params.append(source.strip().lower())
        elif not include_canvas_containers:
            where.append("LOWER(COALESCE(c.source, '')) != 'local-canvas'")
        if q and q.strip():
            like = f"%{_escape_like(q.strip())}%"
            where.append("(c.title LIKE ? ESCAPE '\\' OR c.id LIKE ? ESCAPE '\\' OR COALESCE(t.name, '') LIKE ? ESCAPE '\\')")
            params.extend([like, like, like])
        where_sql = ("WHERE " + " AND ".join(where)) if where else ""
        total = con.execute(
            f"SELECT COUNT(*) FROM chats c LEFT JOIN topics t ON t.id = c.topic_id {where_sql}",
            params,
        ).fetchone()[0]
        rows = con.execute(
            f"""
            SELECT c.id, c.title, c.source, c.updated, c.started, c.n_msgs, c.url, t.name,
                   (SELECT COUNT(*) FROM canvases cv WHERE cv.chat_id = c.id) AS canvas_count
            FROM chats c
            LEFT JOIN topics t ON t.id = c.topic_id
            {where_sql}
            ORDER BY COALESCE(c.updated, c.started, '') DESC
            LIMIT ? OFFSET ?
            """,
            params + [limit, offset],
        ).fetchall()
        src_rows = con.execute(
            "SELECT LOWER(COALESCE(source, 'unknown')), COUNT(*) FROM chats GROUP BY 1 ORDER BY 2 DESC"
        ).fetchall()
        return {
            "total": int(total),
            "offset": offset,
            "limit": limit,
            "sources": [{"source": r[0], "count": int(r[1])} for r in src_rows if r[0]],
            "chats": [
                {
                    "chat_id": str(r[0]),
                    "title": str(r[1] or "Untitled Chat"),
                    "source": str(r[2] or "unknown"),
                    "updated": str(r[3] or r[4] or ""),
                    "n_msgs": int(r[5] or 0),
                    "url": str(r[6] or ""),
                    "topic": str(r[7] or ""),
                    "canvases": int(r[8] or 0),
                }
                for r in rows
            ],
        }
    finally:
        con.close()


@app.get("/api/seismograph/day")
def api_seismograph_day(date: str, workspace: str | None = None):
    """Return all chats & canvases recorded on a specific YYYY-MM-DD date for Day Inspector."""
    con = connect()
    try:
        d = (date or "").strip()[:10]
        if not d:
            return {"date": "", "chats": [], "count": 0}
        esc_d = _escape_like(d)
        params: list = [f"{esc_d}%", f"{esc_d}%"]
        ws_sql = ""
        if workspace:
            ws_sql = " AND COALESCE(c.workspace, 'default') = ?"
            params.append(workspace)
        rows = con.execute(
            f"""
            SELECT c.id, c.title, c.source, c.updated, c.started, c.n_msgs, c.url, t.name,
                   (SELECT COUNT(*) FROM canvases cv WHERE cv.chat_id = c.id) AS canvas_count
            FROM chats c
            LEFT JOIN topics t ON t.id = c.topic_id
            WHERE (COALESCE(c.started, '') LIKE ? ESCAPE '\\' OR COALESCE(c.updated, '') LIKE ? ESCAPE '\\'){ws_sql}
            ORDER BY c.n_msgs DESC, COALESCE(c.updated, '') DESC
            LIMIT 60
            """,
            params,
        ).fetchall()
        return {
            "date": d,
            "count": len(rows),
            "chats": [
                {
                    "chat_id": str(r[0]),
                    "title": str(r[1] or "Untitled Chat"),
                    "source": str(r[2] or "unknown"),
                    "updated": str(r[3] or r[4] or ""),
                    "n_msgs": int(r[5] or 0),
                    "url": str(r[6] or ""),
                    "topic": str(r[7] or ""),
                    "canvases": int(r[8] or 0),
                }
                for r in rows
            ],
        }
    finally:
        con.close()


@app.get("/api/seismograph/topic")
def api_seismograph_topic(
    topic: str,
    days: int | None = None,
    window_only: bool = False,
    workspace: str | None = None,
    limit: int = 500,
):
    """Return all chats under a topic label (matching raw or sanitized name) for the Seismograph Topic Inspector."""
    from datetime import datetime, timedelta, timezone
    from .prompt_dna_telemetry import _parse_timestamp
    from .topics import sanitize_topic_label

    con = connect()
    try:
        target = (topic or "").strip()
        if not target:
            return {"topic": "", "count": 0, "total_count": 0, "window_count": 0, "days": None, "window_only": bool(window_only), "truncated": False, "chats": []}
        target_low = target.lower()
        limit = max(1, min(1000, int(limit)))
        all_topics = con.execute("SELECT id, name FROM topics").fetchall()
        matched_ids = [
            int(r[0])
            for r in all_topics
            if r[1] and (
                str(r[1]).strip().lower() == target_low
                or sanitize_topic_label(str(r[1])).strip().lower() == target_low
            )
        ]
        if not matched_ids:
            return {"topic": target, "count": 0, "total_count": 0, "window_count": 0, "days": int(days) if (days is not None and int(days) > 0) else None, "window_only": bool(window_only), "truncated": False, "chats": []}

        rows = []
        ws_sql = " AND COALESCE(c.workspace, 'default') = ?" if workspace else ""
        for batch in _chunked(matched_ids, 900):
            placeholders = ",".join("?" for _ in batch)
            params: list = list(batch)
            if workspace:
                params.append(workspace)
            rows.extend(
                con.execute(
                    f"""
                    SELECT c.id, c.title, c.source, c.updated, c.started, c.n_msgs, c.url, t.name,
                           (SELECT COUNT(*) FROM canvases cv WHERE cv.chat_id = c.id) AS canvas_count
                    FROM chats c
                    LEFT JOIN topics t ON t.id = c.topic_id
                    WHERE c.topic_id IN ({placeholders}){ws_sql}
                    ORDER BY COALESCE(c.updated, c.started, '') DESC, c.n_msgs DESC
                    """,
                    params,
                ).fetchall()
            )
        if len(matched_ids) > 900:
            rows.sort(key=lambda r: (str(r[3] or r[4] or ""), int(r[5] or 0)), reverse=True)

        days_clean = max(1, min(int(days), 3650)) if (days is not None and int(days) > 0) else None
        cutoff = (datetime.now(timezone.utc).date() - timedelta(days=days_clean - 1)) if days_clean else None
        total_count = len(rows)
        window_count = 0
        chats_all = []
        chats_win = []
        for r in rows:
            dt = _parse_timestamp(r[4]) or _parse_timestamp(r[3])
            in_win = bool(cutoff is not None and dt is not None and dt.date() >= cutoff)
            if in_win:
                window_count += 1
            rec = {
                "chat_id": str(r[0]),
                "title": str(r[1] or "Untitled Chat"),
                "source": str(r[2] or "unknown"),
                "updated": str(r[3] or r[4] or ""),
                "date": dt.date().isoformat() if dt else str(r[3] or r[4] or "")[:10],
                "n_msgs": int(r[5] or 0),
                "url": str(r[6] or ""),
                "topic": sanitize_topic_label(str(r[7] or "")) or str(r[7] or ""),
                "canvases": int(r[8] or 0),
                "in_window": in_win,
            }
            chats_all.append(rec)
            if in_win:
                chats_win.append(rec)

        pool = chats_win if (window_only and cutoff is not None) else chats_all
        shown = pool[:limit]
        return {
            "topic": target,
            "count": len(shown),
            "total_count": total_count,
            "window_count": window_count if cutoff is not None else total_count,
            "days": days_clean,
            "window_only": bool(window_only and cutoff is not None),
            "truncated": len(pool) > limit,
            "chats": shown,
        }
    finally:
        con.close()


@app.get("/api/seismograph/html", response_class=HTMLResponse)
def api_seismograph_html(days: int = 90, workspace: str | None = None):
    from .prompt_dna_telemetry import CognitiveTelemetryEngine
    days = max(1, min(int(days), 3650))
    con = connect()
    try:
        eng = CognitiveTelemetryEngine(con)
        data = eng.compute_seismograph(days=days, workspace=workspace)
        return HTMLResponse(eng.render_seismograph_html(data))
    finally:
        con.close()


def find_available_port(start_port: int = 8767, max_tries: int = 20) -> int:
    """Scans for an available TCP port on localhost starting at start_port."""
    import socket
    for port in range(start_port, start_port + max_tries):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    return start_port


@app.get("/api/skills")
def api_list_skills(q: str = "", include_local_agents: bool = True):
    from . import skills_library
    return skills_library.list_skills(query=q, include_local_agents=include_local_agents)


@app.get("/api/skills/{skill_name}")
def api_get_skill(skill_name: str, include_resources: bool = False, include_local_agents: bool = True):
    from . import skills_library
    res = skills_library.get_skill(skill_name, include_resources=include_resources, include_local_agents=include_local_agents)
    if not res.get("ok"):
        raise HTTPException(status_code=404, detail=res.get("error", "Skill not found"))
    return res


@app.post("/api/skills")
def api_save_skill(payload: dict = Body(default={})):
    from . import skills_library
    res = skills_library.save_skill_to_library(
        name=str(payload.get("name") or ""),
        content=str(payload.get("content") or ""),
        description=str(payload.get("description") or ""),
        resources=payload.get("resources") if isinstance(payload.get("resources"), dict) else None,
        overwrite=bool(payload.get("overwrite", False)),
    )
    if not res.get("ok"):
        raise HTTPException(status_code=409 if res.get("status") == "already_exists" else 400, detail=res.get("error", "Failed to save skill"))
    return res


@app.post("/api/skills/harvest")
def api_harvest_skills(payload: dict = Body(default={})):
    from . import skills_library
    body = payload if isinstance(payload, dict) else {}
    return skills_library.harvest_all_skills(
        overwrite=bool(body.get("overwrite", False)),
        include_bundled=bool(body.get("include_bundled", True)),
        include_local_agents=bool(body.get("include_local_agents", True)),
        include_archive=bool(body.get("include_archive", True)),
    )




# --- v2.3.0 Storage, Topic Tree & Geo Graph Endpoints ---

_STORAGE_STATS_LOCK = threading.Lock()
_STORAGE_STATS_CACHE: dict[tuple[str, int, int], tuple[float, dict]] = {}


def compute_storage_stats(con, db_path: Path | None = None) -> dict:
    """Compute exact SQLite storage metrics, table counts, embedding format breakdown, and estimated savings."""
    target_db = Path(db_path) if db_path is not None else DB_PATH
    db_bytes = target_db.stat().st_size if target_db.exists() else 0
    wal_path = Path(str(target_db) + "-wal")
    wal_bytes = wal_path.stat().st_size if wal_path.exists() else 0
    cache_key = (str(target_db), db_bytes, wal_bytes)
    now_mono = time.monotonic()
    with _STORAGE_STATS_LOCK:
        cached = _STORAGE_STATS_CACHE.get(cache_key)
        if cached and (now_mono - cached[0]) < 5.0:
            return dict(cached[1])
    pdx_path = target_db.parent / "chunks.pdx"
    pdx_bytes = pdx_path.stat().st_size if pdx_path.exists() else 0

    def _pragma_int(name: str) -> int:
        try:
            row = con.execute(f"PRAGMA {name}").fetchone()
            return int(row[0]) if row and row[0] is not None else 0
        except Exception:
            return 0

    page_size = _pragma_int("page_size")
    page_count = _pragma_int("page_count")
    freelist_count = _pragma_int("freelist_count")
    freelist_bytes = freelist_count * page_size

    table_counts: dict[str, int] = {}
    for tbl in ("chats", "messages", "chunks", "chunk_embeddings", "canvases", "kg_nodes", "kg_edges", "memory_notes"):
        try:
            row = con.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()
            table_counts[tbl] = int(row[0]) if row else 0
        except Exception:
            table_counts[tbl] = 0

    def _emb_breakdown(tbl: str) -> dict[str, int]:
        out = {
            "f32_1536": 0,
            "f16_768": 0,
            "int8_388": 0,
            "int8_386": 0,
            "int8_384": 0,
            "other": 0,
            "null": 0,
        }
        try:
            rows = con.execute(f"SELECT length(emb), COUNT(*) FROM {tbl} GROUP BY length(emb)").fetchall()
        except Exception:
            return out
        for ln, cnt in rows:
            c = int(cnt or 0)
            if ln is None:
                out["null"] += c
            elif ln == 1536:
                out["f32_1536"] += c
            elif ln == 768:
                out["f16_768"] += c
            elif ln == 388:
                out["int8_388"] += c
            elif ln == 386:
                out["int8_386"] += c
            elif ln == 384:
                out["int8_384"] += c
            else:
                out["other"] += c
        return out

    chunks_emb = _emb_breakdown("chunks")
    ce_emb = _emb_breakdown("chunk_embeddings")
    chats_emb = _emb_breakdown("chats")

    # Estimate savings from converting f32/f16 embeddings to 388-byte symmetric int8 + reclaiming freelist pages
    f32_total = chunks_emb["f32_1536"] + ce_emb["f32_1536"] + chats_emb["f32_1536"]
    f16_total = chunks_emb["f16_768"] + ce_emb["f16_768"] + chats_emb["f16_768"]
    emb_savings_bytes = f32_total * (1536 - 388) + f16_total * (768 - 388)
    estimated_savings_bytes = freelist_bytes + emb_savings_bytes

    res = {
        "ok": True,
        "db_path": str(target_db),
        "db_bytes": db_bytes,
        "db_mb": round(db_bytes / (1024 * 1024), 2),
        "wal_bytes": wal_bytes,
        "page_size": page_size,
        "page_count": page_count,
        "freelist_pages": freelist_count,
        "freelist_bytes": freelist_bytes,
        "table_counts": table_counts,
        "embedding_formats": {
            "chunks": chunks_emb,
            "chunk_embeddings": ce_emb,
            "chats": chats_emb,
        },
        "pdx_sidecar": {
            "exists": pdx_path.exists(),
            "bytes": pdx_bytes,
        },
        "estimated_savings_bytes": estimated_savings_bytes,
        "estimated_savings_mb": round(estimated_savings_bytes / (1024 * 1024), 2),
    }
    with _STORAGE_STATS_LOCK:
        if len(_STORAGE_STATS_CACHE) > 8:
            _STORAGE_STATS_CACHE.clear()
        _STORAGE_STATS_CACHE[cache_key] = (now_mono, res)
    return dict(res)


@app.get("/api/storage/db-stats")
def api_storage_db_stats(con=Depends(get_con)):
    return compute_storage_stats(con, DB_PATH)


@app.post("/api/storage/optimize")
def api_storage_optimize(payload: dict = Body(default={}), dry_run: bool = False):
    opts = dict(payload or {})
    effective_dry_run = bool(opts.get("dry_run", dry_run))
    try:
        from .storage_migrate import optimize_database
    except Exception as exc:
        raise HTTPException(status_code=501, detail=f"storage_migrate module not available: {exc}")

    call_kwargs: dict = {}
    try:
        sig_params = inspect.signature(optimize_database).parameters
        accepts_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig_params.values())
        candidate_opts = dict(opts)
        candidate_opts["dry_run"] = effective_dry_run
        for k, v in candidate_opts.items():
            if accepts_var_kw or k in sig_params:
                call_kwargs[k] = v
    except Exception:
        call_kwargs["dry_run"] = effective_dry_run

    t0 = time.time()
    result = optimize_database(DB_PATH, **call_kwargs)
    elapsed_ms = round((time.time() - t0) * 1000.0, 2)

    if not effective_dry_run:
        _bump_rev()

    if isinstance(result, dict):
        result.setdefault("ok", True)
        result.setdefault("dry_run", effective_dry_run)
        result.setdefault("elapsed_ms", elapsed_ms)
        return result
    return {"ok": True, "dry_run": effective_dry_run, "elapsed_ms": elapsed_ms, "result": result}


def _read_topic_tree_fallback(con) -> dict:
    """Fallback reader for topic_tree_nodes when ctx.geo_tree is not loaded."""
    try:
        rows = con.execute(
            "SELECT node_id, parent_id, depth, label, item_count, is_leaf FROM topic_tree_nodes ORDER BY depth ASC, item_count DESC"
        ).fetchall()
    except Exception:
        return {"nodes": [], "roots": [], "total_nodes": 0}
    nodes = [
        {
            "node_id": r["node_id"],
            "parent_id": r["parent_id"],
            "depth": int(r["depth"]),
            "label": r["label"] or "",
            "item_count": int(r["item_count"] or 0),
            "is_leaf": bool(r["is_leaf"]),
            "children": [],
        }
        for r in rows
    ]
    by_id = {n["node_id"]: n for n in nodes}
    roots = []
    for n in nodes:
        pid = n["parent_id"]
        if pid and pid in by_id:
            by_id[pid]["children"].append(n)
        else:
            roots.append(n)
    return {"roots": roots, "total_nodes": len(nodes)}


@app.get("/api/topics/tree")
def api_topics_tree(con=Depends(get_con)):
    try:
        from .geo_tree import Expanding777Tree
        if hasattr(Expanding777Tree, "get_hierarchy_json"):
            try:
                return Expanding777Tree.get_hierarchy_json(con)
            except TypeError:
                return Expanding777Tree(con).get_hierarchy_json(con)
    except Exception:
        pass
    return _read_topic_tree_fallback(con)


@app.post("/api/geo/rebuild")
def api_geo_rebuild(payload: dict = Body(default={})):
    opts = dict(payload or {})
    rebuild_tree = bool(opts.get("rebuild_tree", True))
    rebuild_graph = bool(opts.get("rebuild_graph", True))
    workspace = opts.get("workspace")
    t0 = time.time()
    out: dict = {"ok": True, "chats_indexed": 0, "tree": None, "graph": None}

    if workspace:
        from .db import get_workspace_db_path
        ws_str = str(workspace).strip()
        if "create_dirs" in inspect.signature(get_workspace_db_path).parameters:
            ws_db = get_workspace_db_path(ws_str, create_dirs=False)
        else:
            safe_ws = re.sub(r"[^a-zA-Z0-9_-]", "_", ws_str).strip("_").lower()
            ws_db = DB_PATH if (not safe_ws or safe_ws == "default") else (DB_PATH.parent / "workspaces" / safe_ws / "chats.sqlite")
        if not ws_db.exists():
            raise HTTPException(status_code=404, detail=f"Workspace database not found: {workspace}")
        con = connect(workspace=ws_str)
    else:
        con = connect()
    try:
        rows = con.execute(
            "SELECT id, emb, topic_id FROM chats WHERE emb IS NOT NULL AND length(emb) IN (388, 386, 1536, 768, 384)"
        ).fetchall()
        chat_ids: list[str] = []
        topic_ids: list = []
        vecs = np.zeros((0, 384), dtype=np.float32)
        if rows:
            blobs = [r["emb"] for r in rows]
            try:
                from .storage_codec import decode_emb_batch
                f32, valid_mask = decode_emb_batch(blobs)
            except Exception:
                f32, valid_mask = _fallback_decode_emb_batch(blobs)
            valid_indices = [i for i, ok in enumerate(valid_mask) if ok]
            if valid_indices:
                vecs = f32[valid_indices]
                chat_ids = [str(rows[i]["id"]) for i in valid_indices]
                topic_ids = [rows[i]["topic_id"] for i in valid_indices]
        out["chats_indexed"] = len(chat_ids)

        island_ids = list(topic_ids)
        if rebuild_tree:
            try:
                from .geo_tree import Expanding777Tree
                tree = Expanding777Tree()
                if len(chat_ids) > 0:
                    tree.fit_bulk(vecs, chat_ids)
                    try:
                        from .topics import _label_tree_nodes
                        _label_tree_nodes(con, tree, chat_ids, vecs)
                    except Exception:
                        pass
                tree.save_to_sqlite(con)
                # Prefer depth-1 tree membership as island IDs for gap-jumping bridges
                d1_map = {}
                try:
                    for r in con.execute("SELECT chat_id, depth1_id FROM topic_tree_membership").fetchall():
                        d1_map[str(r["chat_id"])] = r["depth1_id"]
                except Exception:
                    pass
                if d1_map:
                    island_ids = [d1_map.get(cid, tid) for cid, tid in zip(chat_ids, topic_ids)]
                node_count = int(con.execute("SELECT COUNT(*) FROM topic_tree_nodes").fetchone()[0])
                mem_count = int(con.execute("SELECT COUNT(*) FROM topic_tree_membership").fetchone()[0])
                out["tree"] = {"ok": True, "nodes": node_count, "members": mem_count}
            except Exception as exc:
                out["tree"] = {"ok": False, "error": str(exc)}

        if rebuild_graph:
            try:
                from .geo_graph import ImprovedGapJumpingGraph
                graph = ImprovedGapJumpingGraph()
                if len(chat_ids) > 0:
                    graph.build(vecs, chat_ids, island_ids=island_ids)
                graph.save_to_sqlite(con)
                edge_count = int(con.execute("SELECT COUNT(*) FROM chat_geo_edges").fetchone()[0])
                lm_count = int(con.execute("SELECT COUNT(*) FROM chat_geo_landmarks").fetchone()[0])
                out["graph"] = {"ok": True, "edges": edge_count, "landmarks": lm_count}
            except Exception as exc:
                out["graph"] = {"ok": False, "error": str(exc)}
    finally:
        con.close()

    if (out.get("tree") or {}).get("ok") or (out.get("graph") or {}).get("ok"):
        _bump_rev()
    out["elapsed_ms"] = round((time.time() - t0) * 1000.0, 2)
    return out


if __name__ == "__main__":
    import sys as _sys
    import uvicorn
    import webbrowser

    # Tee stdout/stderr to data/server_console.log so a reopened Control Panel picks up live logs
    try:
        _log_path = ROOT / "data" / "server_console.log"
        _log_path.parent.mkdir(parents=True, exist_ok=True)
        if _log_path.is_file() and _log_path.stat().st_size > 2_000_000:
            _tail = _log_path.read_bytes()[-500_000:]
            _log_path.write_bytes(_tail)
        _log_fp = open(_log_path, "a", encoding="utf-8", buffering=1, errors="replace")

        class _TeeStream:
            def __init__(self, orig, fp, is_err=False):
                self._orig = orig
                self._fp = fp
                self._is_err = bool(is_err)
                self._lock = threading.Lock()
                self._dirty = False
                self._has_nl = False
            def write(self, data):
                with self._lock:
                    try:
                        if self._orig:
                            self._orig.write(data)
                    except Exception:
                        pass
                    try:
                        if isinstance(data, str):
                            _safe_data = re.sub(r"([?&]token=)[^&\s\"']+", r"\1***", data)
                            _safe_data = re.sub(r"\b(Bearer\s+)\S+", r"\1***", _safe_data, flags=re.IGNORECASE)
                            _safe_data = re.sub(r"\b(ctx_ro_|ctx_sess_)[A-Za-z0-9_-]+", r"\1***", _safe_data)
                            if "\n" in data:
                                self._has_nl = True
                        else:
                            _safe_data = data
                            if b"\n" in data:
                                self._has_nl = True
                        self._fp.write(_safe_data)
                        self._dirty = True
                    except Exception:
                        pass
                return len(data)
            def flush(self):
                if not self._dirty or (not self._is_err and not self._has_nl):
                    return
                with self._lock:
                    if not self._dirty or (not self._is_err and not self._has_nl):
                        return
                    try:
                        if self._orig:
                            self._orig.flush()
                    except Exception:
                        pass
                    try:
                        self._fp.flush()
                    except Exception:
                        pass
                    self._dirty = False
                    self._has_nl = False
            def isatty(self):
                return False

        _sys.stdout = _TeeStream(_sys.stdout, _log_fp, is_err=False)
        _sys.stderr = _TeeStream(_sys.stderr, _log_fp, is_err=True)
    except Exception:
        pass

    port = find_available_port(start_port=8767, max_tries=20)
    _ver_file = ROOT / "VERSION"
    _app_ver = _ver_file.read_text(encoding="utf-8").strip() if _ver_file.is_file() else "0.0.0"
    print(f"\n[chat_context] v{_app_ver} — Server starting on http://127.0.0.1:{port}", flush=True)

    def _auto_package_version() -> None:
        try:
            from .self_dev import package_version_zip
            res = package_version_zip(root_dir=ROOT, version=_app_ver, force=False)
            if res.get("ok") and res.get("created"):
                kb = round((res.get("bytes") or 0) / 1024.0, 1)
                print(f"[version] Packaged release archive: versions/chat_context_v{_app_ver}.zip ({res.get('files', 0)} files, {kb} KB)", flush=True)
        except Exception as exc:
            print(f"[version] Auto-package skipped: {exc}", flush=True)

    threading.Thread(target=_auto_package_version, daemon=True).start()

    # Write active port to file so local launchers, scripts, and extension can read it
    port_file = ROOT / "data" / "server_port.txt"
    try:
        port_file.parent.mkdir(parents=True, exist_ok=True)
        port_file.write_text(str(port), encoding="utf-8")
    except Exception:
        pass

    import logging

    class _QuietPollAccessFilter(logging.Filter):
        _QUIET_PAT = re.compile(
            r'"(?:GET /api/(?:status|control-panel/status|organize/stamp|canvas-patches/pending|dom-snapshot/pending|open-tabs/pending|scribe/settings|storage/settings|app/[^/]+/meta)|POST /api/(?:active-tab|open-tabs))(?:\?[^ ]*)? HTTP/[\d.]+" 200\b'
        )
        def filter(self, record: logging.LogRecord) -> bool:
            try:
                msg = record.getMessage()
            except Exception:
                return True
            return not bool(self._QUIET_PAT.search(msg))

    logging.getLogger("uvicorn.access").addFilter(_QuietPollAccessFilter())

    # Open dashboard in default browser automatically on start (unless launched by Control Panel)
    if not os.environ.get("CHAT_CONTEXT_NO_BROWSER"):
        threading.Thread(target=lambda: (time.sleep(1.2), webbrowser.open(f"http://127.0.0.1:{port}")), daemon=True).start()

    uvicorn.run(app, host="127.0.0.1", port=port)

