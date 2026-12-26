"""
Ingest chats from multiple sources into SQLite:
- Antigravity transcripts (~/.gemini/antigravity/brain)
- Saved chat logs folder (e.g. _AI files and chat logs)
- Drop folder (chat_context/inbox)
- Webhook / Extension live payloads

Skips unchanged chats by mtime. Failures are logged and skipped; nothing is ever deleted.
"""
import datetime
import difflib
import hashlib
import json
import re
import sqlite3
import time
from pathlib import Path
from urllib.parse import urlsplit

from .cloud_sync import cloud_sync
try:
    from .text_hygiene import is_chrome_only, is_uuid_like, sanitize_title, strip_ui_chrome
except ImportError:
    from text_hygiene import is_chrome_only, is_uuid_like, sanitize_title, strip_ui_chrome  # type: ignore

from .db import CANVASES_DIR, ROOT, connect
from .embed import delete_chat_chunks


def _delete_chat_chunks_guarded(con, chat_id: str) -> None:
    """Remove a chat's chunks across chunks, chunks_fts, chunk_embeddings, and chunk_hashes."""
    from .index_guard import IndexProvenanceGuard

    guard = IndexProvenanceGuard(con)
    if guard._table_exists("chunks"):
        guard.atomic_replace_chat_chunks(chat_id, [])
    else:
        delete_chat_chunks(con, chat_id)
from .graph import index_chat_graph
from .importers import parse_chat_file

BRAIN = Path.home() / ".gemini" / "antigravity" / "brain"
INBOX = ROOT / "inbox"
AI_LOGS_DIR = ROOT.parent / "_AI files and chat logs"

_REQ = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.S)


def _clean_user(text: str) -> str:
    m = _REQ.search(text)
    return (m.group(1) if m else text).strip()


_SCRAPED_NOISE_RE = re.compile(
    r"^(?:You said(?:\s*:|\s+)|#{1,6}\s*Gemini said\s*|Gemini said\s*|Claude responded:\s*|ChatGPT said:\s*|Show thinking\s*\n+)",
    re.I,
)


_PRIVATE_SELF_RE = re.compile(r"<private(?:\s[^>]*)?/\s*>", re.I)
_PRIVATE_OPEN_RE = re.compile(r"<private(?:\s[^>]*)?>", re.I)
_PRIVATE_CLOSE_RE = re.compile(r"</private\s*>", re.I)
_SECRET_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:"
    r"sk-(?:ant-|proj-|svcacct-|or-)?[A-Za-z0-9_-]{20,}"
    r"|sk_(?:live|test)_[0-9A-Za-z]{16,}"
    r"|rk_(?:live|test)_[0-9A-Za-z]{16,}"
    r"|AIza[0-9A-Za-z_-]{20,}"
    r"|(?:ghp|gho|ghu|ghs|ghr)_[0-9A-Za-z]{20,}"
    r"|github_pat_[0-9A-Za-z_]{20,}"
    r"|xox[baprs]-[0-9A-Za-z-]{10,}"
    r"|(?:AKIA|ASIA)[0-9A-Z]{16}"
    r"|(?:hf|gsk|npm)_[A-Za-z0-9]{20,}"
    r"|pypi-[A-Za-z0-9_-]{20,}"
    r"|eyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"
    r")(?![A-Za-z0-9])"
    r"|-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|\Z)"
    r"|(?i:\b(?:authorization[ \t]*:[ \t]*(?:bearer|basic)[ \t]+|bearer[ \t]+))[A-Za-z0-9._~+/-]{16,}=*"
    r"|(?i:\b(?:access_?token|api_?key|secret_?key|aws_secret_access_key|token|secret)[ \t]*[:=][ \t]*['\"]?)[A-Za-z0-9._~+/=-]{16,}"
    r"|(?i:\b(?:username|user)[ \t]*(?:&|and|/)[ \t]*password[ \t]*[:=][ \t]*)[^\r\n]+"
    r"|(?i:\b(?:password|passwd|pwd|pass)[ \t]*[:=][ \t]*)(?:\"[^\"\r\n]{1,120}\"|'[^'\r\n]{1,120}'|[^\s\"'`,;)]{4,})"
    r"|(?i:\b(?:password|passwd|passphrase)[ \t]+(?:is|was)[ \t]*:?[ \t]*)(?:\"[^\"\r\n]{1,120}\"|'[^'\r\n]{1,120}'|[^\s\"'`,;)]{4,})"
    r"|(?i:\b(?:log-?in|credentials?|creds)\b[^\r\n]{0,30}?(?:\bis\b|\bare\b|[:=])[ \t]*)[^\s/]{2,64}[ \t]*/[ \t]*\S{4,}"
    r"|(?<=://)[^/\s:@]+:[^/\s@]+(?=@)"
)


def _strip_private_blocks(text: str) -> str:
    text = _PRIVATE_SELF_RE.sub("[REDACTED_PRIVATE]", text)
    out = []
    pos = 0
    depth = 0
    tokens = sorted(
        [(m.start(), m.end(), 1) for m in _PRIVATE_OPEN_RE.finditer(text)]
        + [(m.start(), m.end(), -1) for m in _PRIVATE_CLOSE_RE.finditer(text)],
        key=lambda x: x[0],
    )
    for start, end, delta in tokens:
        if delta == 1:
            if depth == 0:
                out.append(text[pos:start])
            depth += 1
        elif depth > 0:
            depth -= 1
            if depth == 0:
                out.append("[REDACTED_PRIVATE]")
                pos = end
    if depth > 0:
        out.append("[REDACTED_PRIVATE]")
    else:
        out.append(text[pos:])
    return "".join(out)


_PW_VALUE_STOPWORDS = frozenset(
    "click tap enter type required invalid incorrect wrong reset change changed field hash hashed "
    "policy must should will here below above link strength protected expired none null empty "
    "blank unknown stored saved sent set too not your the this that and or".split()
)
_PW_TAIL_SPLIT_RE = re.compile(r"[ \t]*(?:[:=]|\bis\b|\bwas\b)[ \t]*", re.I)


def _secret_sub(m):
    """Mask a secret match, but leave UI prose like 'Reset password: click ...' alone."""
    s = m.group(0)
    if re.match(r"(?i)(?:password|passwd|pwd|pass|passphrase)\b", s):
        tail = _PW_TAIL_SPLIT_RE.split(s, maxsplit=1)[-1].strip("\"' \t")
        first = tail.split(None, 1)[0].lower().rstrip(".,!?") if tail else ""
        if first in _PW_VALUE_STOPWORDS:
            return s
    return "[REDACTED_SECRET]"


def redact_secrets(text: str) -> str:
    """Strip nested/unclosed <private> blocks and mask API/JWT/PEM/URL secrets before indexing."""
    if not text:
        return ""
    t = _strip_private_blocks(text)
    return _SECRET_TOKEN_RE.sub(_secret_sub, t)


def sanitize_scraped_turn(role: str, text: str) -> str:
    """Clean scraped UI chrome prefixes and redact secrets from chat turns."""
    t = (text or "").strip()
    if not t:
        return ""
    for _ in range(3):
        cleaned = _SCRAPED_NOISE_RE.sub("", t).strip()
        if cleaned == t:
            break
        t = cleaned
    return redact_secrets(t).strip()


def resolve_canvas_title(raw_title: str, content: str) -> str:
    """
    Extracts the true, descriptive title of a canvas by prioritizing inner document
    metadata (YAML frontmatter, top # Heading, HTML <title>) over generic or toolbar-polluted UI titles.
    """
    clean_raw = (raw_title or "").strip()
    clean_raw = re.sub(
        r'\s*(Contents\s*Share\s*&\s*Export\s*Create|Contents|Share\s*&\s*Export|Share|Export|Download|Close|Create)\s*$',
        '',
        clean_raw,
        flags=re.IGNORECASE
    ).strip()

    is_generic = bool(
        not clean_raw
        or clean_raw.lower() in {"untitled", "untitled canvas", "canvas", "artifact", "card", "document"}
        or re.match(r'^(canvas|artifact|card)\s*\d+$', clean_raw, re.IGNORECASE)
    )

    body = (content or "")[:16384]

    # 1. Check for YAML frontmatter title
    fm_match = re.search(r"^---\s*\n(.*?)\n---", body, re.DOTALL)
    if fm_match:
        t_match = re.search(r"^title:\s*[\"']?(.*?)[\"']?$", fm_match.group(1), re.MULTILINE)
        if t_match and t_match.group(1).strip():
            candidate = t_match.group(1).strip()
            if candidate.lower() not in {"untitled", "canvas"} and not re.match(r'^(canvas|artifact)\s*\d+$', candidate, re.IGNORECASE):
                return candidate
        body = body[fm_match.end():]

    # 2. Check for Top Markdown Heading (# Heading) outside fenced code blocks
    body_no_code = re.sub(r"```[\s\S]*?```", "", body)
    h1_match = re.search(r"^#\s+(.+)$", body_no_code, re.MULTILINE)
    if h1_match:
        candidate = h1_match.group(1).strip()
        candidate = re.sub(r'^(?:H1|Title|Document)\s*:\s*', '', candidate, flags=re.IGNORECASE)
        candidate = re.sub(r'[*_`]', '', candidate).strip()
        if candidate and len(candidate) > 2:
            if is_generic or len(candidate) > len(clean_raw):
                return candidate

    # 3. Check for HTML <title> tag
    html_title = re.search(r"<title>(.*?)</title>", body, re.IGNORECASE)
    if html_title and html_title.group(1).strip():
        candidate = html_title.group(1).strip()
        if is_generic or len(candidate) > len(clean_raw):
            return candidate

    # 4. Use cleaned raw title if valid
    if not is_generic and clean_raw:
        return clean_raw

    # 5. Fallback: H2 or H3 heading outside fenced code blocks
    h2_match = re.search(r"^#{2,3}\s+(.+)$", body_no_code, re.MULTILINE)
    if h2_match:
        candidate = h2_match.group(1).strip()
        candidate = re.sub(r'[*_`]', '', candidate).strip()
        if candidate and len(candidate) > 2:
            return candidate

    return clean_raw or "Canvas Document"


_WIN_RESERVED_NAMES = frozenset({
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
})


def make_safe_canvas_filename(title: str, max_len: int = 120) -> str:
    """Creates a clean filename without cutting off words mid-character."""
    s = re.sub(r'[\x00-\x1f\\/*?:"<>|]', '_', str(title or '')).strip()
    s = re.sub(r'\s+', ' ', s)
    s = s.strip('. ')
    if len(s) > max_len:
        clipped = s[:max_len]
        last_space = clipped.rfind(' ')
        if last_space > 40:
            s = clipped[:last_space].strip('. ')
        else:
            s = clipped.strip('. ')
    if not s or s.upper() in _WIN_RESERVED_NAMES:
        return f"_{s}" if s else "canvas"
    return s


def _read_transcript(path: Path):
    msgs = []
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fp:
            for line in fp:
                line = line.strip()
                if not line:
                    continue
                try:
                    o = json.loads(line)
                except json.JSONDecodeError:
                    continue
                t = o.get("type")
                content = (o.get("content") or "").strip()
                if not content:
                    continue
                if t == "USER_INPUT":
                    msgs.append(("user", o.get("created_at"), _clean_user(content)))
                elif t == "PLANNER_RESPONSE":
                    msgs.append(("assistant", o.get("created_at"), content))
    except Exception as e:
        print(f"[warn] error reading transcript {path.name}: {e}")
    return msgs


def ingest_antigravity(con, brain: Path = BRAIN):
    n_new = n_skip = n_fail = 0
    for d in sorted(brain.iterdir()) if brain.exists() else []:
        logs = d / ".system_generated" / "logs"
        f = logs / "transcript_full.jsonl"
        if not f.exists():
            f = logs / "transcript.jsonl"
        if not f.exists():
            continue
        try:
            mtime = f.stat().st_mtime
            row = con.execute("SELECT src_mtime, n_msgs FROM chats WHERE id=?", (d.name,)).fetchone()
            if row and row["src_mtime"] is not None and row["src_mtime"] >= mtime:
                n_skip += 1
                continue
            msgs = _read_transcript(f)
            if not msgs:
                continue
            msgs = [(r, ts, redact_secrets(tx)) for r, ts, tx in msgs]
            existing_rows = con.execute(
                "SELECT role, ts, text FROM messages WHERE chat_id=? ORDER BY idx", (d.name,)
            ).fetchall()
            existing_msgs = [(r["role"], r["ts"], r["text"]) for r in existing_rows]
            merged_msgs = merge_messages(existing_msgs, msgs)
            clean_msgs_for_title = [{"role": m[0], "content": m[2]} for m in merged_msgs]
            title = redact_secrets(sanitize_title("", clean_msgs_for_title, max_len=90))
            if not title or title == "Untitled Chat":
                first_any = next((strip_ui_chrome(m[2]) for m in merged_msgs if not is_chrome_only(m[2])), "")
                title = redact_secrets(first_any.splitlines()[0][:90]) if first_any else f"Agent Task {d.name[:8]}"
            from .db import run_with_sqlite_retry

            if existing_rows and merged_msgs == existing_msgs:
                def _touch_mtime():
                    con.execute("UPDATE chats SET src_mtime=?, updated=? WHERE id=?", (mtime, merged_msgs[-1][1], d.name))
                    con.commit()
                run_with_sqlite_retry(_touch_mtime, con=con)
                n_skip += 1
                continue

            def _write_ag():
                con.execute(
                    """INSERT INTO chats(id, source, title, started, updated, n_msgs, src_mtime)
                       VALUES(?,?,?,?,?,?,?)
                       ON CONFLICT(id) DO UPDATE SET title=excluded.title, started=excluded.started,
                       updated=excluded.updated, n_msgs=excluded.n_msgs, src_mtime=excluded.src_mtime,
                       emb=NULL""",
                    (d.name, "antigravity", title, merged_msgs[0][1], merged_msgs[-1][1], len(merged_msgs), mtime),
                )
                _delete_chat_chunks_guarded(con, d.name)
                con.executemany(
                    """INSERT INTO messages(chat_id, idx, role, ts, text)
                       VALUES(?,?,?,?,?)
                       ON CONFLICT(chat_id, idx) DO UPDATE SET
                           role=excluded.role,
                           ts=COALESCE(excluded.ts, messages.ts),
                           text=excluded.text""",
                    [(d.name, i, r, ts, tx) for i, (r, ts, tx) in enumerate(merged_msgs)],
                )
                con.execute("DELETE FROM messages WHERE chat_id=? AND idx >= ?", (d.name, len(merged_msgs)))
                con.commit()

            run_with_sqlite_retry(_write_ag, con=con)
            n_new += 1
        except Exception as e:
            if con.in_transaction:
                con.rollback()
            print(f"[warn] skipped antigravity {d.name}: {e}")
            n_fail += 1
    return n_new, n_skip, n_fail



_FENCE_LANG_EXT_MAP = {
    "html": ".html", "htm": ".html",
    "svg": ".svg",
    "python": ".py", "py": ".py",
    "javascript": ".js", "js": ".js", "mjs": ".mjs", "cjs": ".cjs",
    "typescript": ".ts", "ts": ".ts",
    "jsx": ".jsx", "tsx": ".tsx",
    "css": ".css", "scss": ".scss",
    "json": ".json",
    "sql": ".sql",
    "bash": ".sh", "sh": ".sh", "zsh": ".sh",
    "powershell": ".ps1", "ps1": ".ps1",
    "yaml": ".yaml", "yml": ".yaml",
    "xml": ".xml",
    "csv": ".csv",
    "txt": ".txt", "text": ".txt",
}
_KNOWN_CANVAS_EXTS = set(_FENCE_LANG_EXT_MAP.values()) | {".md"}


def resolve_canvas_extension_and_content(c_title: str, c_type: str, c_content: str) -> tuple[str, str, str]:
    """Detect the true file extension and unwrap outer code fences for non-Markdown canvases."""
    text = str(c_content or "").strip()
    title_str = str(c_title or "").strip()
    type_out = str(c_type or "markdown").strip()
    ext = ""

    # 1. Single outer fenced code block (e.g. ```html ... ``` or ```python ... ```)
    m_fence = re.match(r"^```([a-zA-Z0-9_+-]+)[ \t]*\r?\n([\s\S]*?)\r?\n```\s*$", text)
    if m_fence:
        lang = m_fence.group(1).strip().lower()
        inner = m_fence.group(2).strip()
        if lang in _FENCE_LANG_EXT_MAP:
            ext = _FENCE_LANG_EXT_MAP[lang]
            text = inner
            if ext == ".html":
                type_out = "html"
            elif type_out.lower() in ("markdown", "document", "text", ""):
                type_out = "code"

    # 2. Raw HTML or SVG without outer fence
    if not ext:
        head_low = text[:512].lstrip().lower()
        if head_low.startswith("<!doctype html") or head_low.startswith("<html"):
            ext = ".html"
            type_out = "html"
        elif head_low.startswith("<svg"):
            ext = ".svg"
            if type_out.lower() in ("markdown", "document", "text", ""):
                type_out = "code"

    # 3. Explicit extension in title (e.g. my_script.py, index.html)
    if not ext:
        title_ext = Path(title_str.lower()).suffix
        if title_ext in _KNOWN_CANVAS_EXTS and title_ext != ".md":
            ext = title_ext
            if ext == ".html":
                type_out = "html"

    if not ext:
        ext = ".md"

    return ext, type_out, text


def remediate_legacy_canvas_extensions(con) -> dict:
    """Rename legacy .md-saved HTML/code canvases on disk & DB to their true extensions and unwrap outer fences."""
    rows = con.execute(
        "SELECT id, chat_id, title, content, type, file_path FROM canvases WHERE file_path LIKE '%.md'"
    ).fetchall()
    remediated = []
    files_to_unlink: list[Path] = []
    for row in rows:
        cid = row["id"]
        title = row["title"] or ""
        content = row["content"] or ""
        ctype = row["type"] or "markdown"
        old_path_str = row["file_path"] or ""
        if not old_path_str:
            continue
        ext, new_type, new_content = resolve_canvas_extension_and_content(title, ctype, content)
        if ext == ".md":
            continue
        old_path = Path(old_path_str)
        if not old_path.parent.exists():
            continue
        new_path = old_path.with_suffix(ext)
        if new_path.exists() and new_path != old_path:
            new_path = old_path.with_name(f"{old_path.stem}-{cid[-8:]}{ext}")
        try:
            new_path.write_text(new_content, encoding="utf-8")
            old_meta_path = old_path.with_suffix(".meta.json")
            new_meta_path = new_path.with_suffix(".meta.json")
            if old_meta_path.exists():
                try:
                    meta = json.loads(old_meta_path.read_text(encoding="utf-8"))
                    meta["type"] = new_type
                    meta["file_path"] = str(new_path)
                    new_meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
                    if new_meta_path != old_meta_path:
                        files_to_unlink.append(old_meta_path)
                except Exception:
                    pass
            if old_path.exists() and old_path != new_path:
                files_to_unlink.append(old_path)
        except Exception:
            continue
        from .db import CHATS_WRITE_LOCK
        with CHATS_WRITE_LOCK:
            con.execute(
                "UPDATE canvases SET content=?, type=?, file_path=? WHERE id=?",
                (new_content, new_type, str(new_path), cid),
            )
            con.commit()
        remediated.append({"id": cid, "title": title, "old_path": old_path_str, "new_path": str(new_path)})
    if remediated:
        for old_p in files_to_unlink:
            try:
                if old_p.exists():
                    old_p.unlink()
            except OSError:
                pass
    return {"remediated": len(remediated), "files": remediated}


def ingest_file(con, file_path: Path):
    """Ingest a single chatlog file (Gemini, ChatGPT, Claude, JSON)."""
    mtime = file_path.stat().st_mtime
    file_name = file_path.name
    try:
        norm_path = str(file_path.resolve()).replace("\\", "/").lower()
    except OSError:
        norm_path = str(file_path).replace("\\", "/").lower()
    file_id = "file-" + hashlib.sha1(norm_path.encode("utf-8", errors="replace")).hexdigest()[:16]

    # Fast skip check BEFORE opening and parsing file
    resolved_str = str(file_path.resolve()) if file_path.exists() else file_name
    row = con.execute("SELECT src_mtime FROM chats WHERE id=? OR src_path IN (?, ?)", (file_id, resolved_str, file_name)).fetchone()
    if row and row["src_mtime"] is not None and row["src_mtime"] >= mtime:
        return None, "unchanged"

    parsed = parse_chat_file(file_path)
    if not parsed or not parsed["messages"]:
        return False, "unrecognized or empty"

    # Stable ID derived from URL if available, otherwise file hash
    if parsed.get("url"):
        chat_id = "url-" + hashlib.sha1(parsed["url"].encode()).hexdigest()[:16]
    else:
        chat_id = file_id

    # Secondary check in case chat_id was url-based and already up-to-date
    if chat_id != file_id:
        row2 = con.execute("SELECT src_mtime FROM chats WHERE id=?", (chat_id,)).fetchone()
        if row2 and row2["src_mtime"] is not None and row2["src_mtime"] >= mtime:
            # Backfill src_path so next check skips instantly without parse
            con.execute("UPDATE chats SET src_path=? WHERE id=?", (file_name, chat_id))
            con.commit()
            return None, "unchanged"

    msgs = [
        (r, ts, tx_clean)
        for r, ts, tx in parsed["messages"]
        if (tx_clean := redact_secrets(tx).strip())
    ]
    if not msgs:
        return False, "empty"
    source = parsed.get("source", "file")
    raw_title = redact_secrets(parsed.get("title") or file_path.stem)
    generic_titles = {"conversation with gemini", "gemini chat", "untitled", "new chat", "chat", ""}
    if raw_title.strip().lower() in generic_titles:
        first_user = next((m[2] for m in msgs if m[0] == "user"), raw_title)
        title = first_user.strip().splitlines()[0][:90] if first_user.strip() else raw_title
    else:
        title = raw_title

    url = parsed.get("url", "")
    file_iso = datetime.datetime.fromtimestamp(mtime, datetime.timezone.utc).isoformat()
    existing_rows = con.execute(
        "SELECT role, ts, text FROM messages WHERE chat_id=? ORDER BY idx", (chat_id,)
    ).fetchall()
    existing_msgs = [(r["role"], r["ts"], r["text"]) for r in existing_rows]
    merged_msgs = merge_messages(existing_msgs, msgs)
    if existing_rows and merged_msgs == existing_msgs:
        con.execute(
            "UPDATE chats SET src_mtime=?, src_path=? WHERE id=?",
            (mtime, file_name, chat_id),
        )
        con.commit()
        return None, "unchanged"

    started = merged_msgs[0][1] if (merged_msgs and merged_msgs[0][1] and str(merged_msgs[0][1]).startswith("20")) else file_iso
    updated = merged_msgs[-1][1] if (merged_msgs and merged_msgs[-1][1] and str(merged_msgs[-1][1]).startswith("20")) else file_iso

    try:
        con.execute(
            """INSERT INTO chats(id, source, title, started, updated, n_msgs, src_mtime, url, src_path)
               VALUES(?,?,?,?,?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET title=excluded.title, started=excluded.started,
               updated=excluded.updated, n_msgs=excluded.n_msgs, src_mtime=excluded.src_mtime,
               url=excluded.url, src_path=excluded.src_path, emb=NULL""",
            (chat_id, source, title, started, updated, len(merged_msgs), mtime, url, file_name),
        )
        _delete_chat_chunks_guarded(con, chat_id)
        con.executemany(
            """INSERT INTO messages(chat_id, idx, role, ts, text)
               VALUES(?,?,?,?,?)
               ON CONFLICT(chat_id, idx) DO UPDATE SET
                   role=excluded.role,
                   ts=COALESCE(excluded.ts, messages.ts),
                   text=excluded.text""",
            [(chat_id, i, r, ts, tx) for i, (r, ts, tx) in enumerate(merged_msgs)],
        )
        con.execute("DELETE FROM messages WHERE chat_id=? AND idx >= ?", (chat_id, len(merged_msgs)))
        con.commit()
    except Exception:
        if con.in_transaction:
            con.rollback()
        raise
    return True, "ingested"


def ingest_folder(con, folder: Path):
    """Scans and ingests all recognizable chat files in a directory, committing per file to avoid hogging the DB write lock."""
    if not folder.exists():
        return 0, 0, 0
    from .db import CHATS_WRITE_LOCK
    n_new = n_skip = n_fail = 0
    for p in sorted(folder.iterdir()):
        if not p.is_file() or p.name.startswith("."):
            continue
        try:
            with CHATS_WRITE_LOCK:
                ok, status = ingest_file(con, p)
                if con.in_transaction:
                    con.commit()
            if ok is True:
                n_new += 1
            elif ok is None:
                n_skip += 1
            else:
                n_fail += 1
        except Exception as e:
            if con.in_transaction:
                con.rollback()
            print(f"[warn] error ingesting {p.name}: {e}")
            n_fail += 1
    return n_new, n_skip, n_fail


def merge_messages(existing_msgs: list, incoming_msgs: list) -> list:
    """
    Non-destructive sequence-aware merge:
    1. Preserves all historical turns (including repeated short confirmations like 'yes' or 'try again').
    2. Updates the trailing turn in place if incoming_msgs contains a longer streaming continuation.
    3. Appends only genuinely new trailing turns after aligning the longest suffix/prefix overlap.
    """
    inc = [(r, ts, txt) for r, ts, txt in (incoming_msgs or []) if txt and str(txt).strip()]
    if not existing_msgs and not inc:
        return []

    def _norm(t: str) -> str:
        s = (t or "").strip()
        s = s.replace("\u2018", "'").replace("\u2019", "'").replace("\u2032", "'")
        s = s.replace("\u201c", '"').replace("\u201d", '"').replace("\u2033", '"')
        return re.sub(r"\s+", " ", s)

    def _strip_with_users(msgs: list) -> list:
        out = []
        seen_long = set()
        for r, ts, t in msgs:
            n = _norm(t)
            if r != "user" and n in user_norms:
                continue
            key = (r, n)
            if len(n) > 40:
                if key in seen_long:
                    continue
                seen_long.add(key)
            elif out and out[-1][0] == r and _norm(out[-1][2]) == n:
                continue
            out.append((r, ts, t))
        return out

    user_norms = {_norm(t) for r, _, t in list(existing_msgs or []) + inc if r == "user"}
    existing_msgs = _strip_with_users(list(existing_msgs or []))
    inc = _strip_with_users(inc)
    if not existing_msgs:
        return inc
    if not inc:
        return list(existing_msgs)

    merged = list(existing_msgs)

    ex_keys = [(m[0], _norm(m[2])) for m in merged]
    in_keys = [(m[0], _norm(m[2])) for m in inc]

    # Case 1: Exact suffix-prefix overlap alignment
    max_ov = min(len(ex_keys), len(in_keys))
    best_ov = 0
    for ov in range(max_ov, 0, -1):
        if ex_keys[-ov:] == in_keys[:ov]:
            best_ov = ov
            break

    if best_ov > 0:
        for r, ts, txt in inc[best_ov:]:
            merged.append((r, ts, txt))
        return merged

    # Case 2: Streaming continuation of the last turn (e.g., partial response grew longer)
    last_role, last_norm = ex_keys[-1]
    for idx_in, (in_role, in_norm) in enumerate(in_keys):
        if (
            in_role == last_role
            and len(in_norm) > len(last_norm)
            and last_norm
            and in_norm.startswith(last_norm[: min(80, len(last_norm))])
        ):
            merged[-1] = (inc[idx_in][0], inc[idx_in][1] or merged[-1][1], inc[idx_in][2])
            for r, ts, txt in inc[idx_in + 1 :]:
                merged.append((r, ts, txt))
            return merged

    # Case 3: Virtualized DOM window shifted forward, or a full-document
    # scrape re-sent after history grew — anchor on the last matching turn
    # anywhere in existing history so the scrape aligns instead of falling
    # through to case 4 (append everything).
    for idx_ex in range(len(ex_keys) - 1, -1, -1):
        if ex_keys[idx_ex] == in_keys[0]:
            overlap_len = 0
            while (
                idx_ex + overlap_len < len(ex_keys)
                and overlap_len < len(in_keys)
                and ex_keys[idx_ex + overlap_len] == in_keys[overlap_len]
            ):
                overlap_len += 1
            if idx_ex + overlap_len == len(ex_keys):
                for r, ts, txt in inc[overlap_len:]:
                    merged.append((r, ts, txt))
                return merged

    # Case 3b: Fuzzy anchor alignment when a turn inside the visible DOM window mutated slightly
    # Also handles scrolled-up windows that end before the existing tail (match_len = min(span, len(in_keys))).
    _sim_cache: dict[tuple[str, str, float], bool] = {}

    def _quick_similar(a: str, b: str, threshold: float) -> bool:
        if a == b:
            return True
        la, lb = len(a), len(b)
        if la == 0 or lb == 0:
            return False
        if (2.0 * min(la, lb) / (la + lb)) < threshold:
            return False
        ckey = (a, b, threshold)
        cached = _sim_cache.get(ckey)
        if cached is not None:
            return cached
        sm = difflib.SequenceMatcher(None, a, b)
        res = sm.real_quick_ratio() >= threshold and sm.quick_ratio() >= threshold and sm.ratio() >= threshold
        _sim_cache[ckey] = res
        return res

    tail_start = max(0, len(ex_keys) - 40)
    best_3b = None  # (score_tuple, idx_ex, span, match_len)
    for idx_ex in range(tail_start, len(ex_keys)):
        span = len(ex_keys) - idx_ex
        match_len = min(span, len(in_keys))
        if match_len < 2:
            continue
        ex_r, ex_n = ex_keys[idx_ex]
        in_r, in_n = in_keys[0]
        if ex_r != in_r:
            continue
        is_anchor = (
            ex_n == in_n
            or (len(ex_n) >= 40 and len(in_n) >= 40 and ex_n[:120] == in_n[:120])
            or (len(ex_n) >= 20 and len(in_n) >= 20 and _quick_similar(ex_n[:300], in_n[:300], 0.85))
        )
        if not is_anchor:
            continue
        # Verify remaining turns in [idx_ex .. idx_ex + match_len] align by role and prefix/similarity
        aligned = True
        exact_cnt = 0
        for k in range(match_len):
            er, en = ex_keys[idx_ex + k]
            ir, inn = in_keys[k]
            if er != ir:
                aligned = False
                break
            if en == inn:
                exact_cnt += 1
            else:
                if len(en) <= 12 and len(inn) <= 12:
                    continue
                if len(en) >= 40 and len(inn) >= 40 and en[:120] == inn[:120]:
                    continue
                if not _quick_similar(en[:300], inn[:300], 0.70):
                    aligned = False
                    break
        if aligned:
            score = (exact_cnt, match_len, idx_ex)
            if best_3b is None or score > best_3b[0]:
                best_3b = (score, idx_ex, span, match_len)
    if best_3b is not None:
        _, idx_ex, span, match_len = best_3b
        for k in range(match_len):
            if len(in_keys[k][1]) >= len(ex_keys[idx_ex + k][1]):
                merged[idx_ex + k] = (inc[k][0], inc[k][1] or merged[idx_ex + k][1], inc[k][2])
        if len(in_keys) > span:
            for r, ts, txt in inc[span:]:
                merged.append((r, ts, txt))
        return merged

    # Case 3c: scrolled-up window. Incoming is oldest-first; if its tail
    # is the start of stored history, the unseen head is older and belongs
    # at the top instead of being appended.
    for head in range(1, len(in_keys)):
        tail = in_keys[head:]
        if not tail or len(tail) > len(ex_keys):
            continue
        if ex_keys[: len(tail)] == tail:
            return list(inc[:head]) + merged

    def _unglue(t: str) -> str:
        s = _norm(t)
        m_u = re.match(r"^(?:you|grok)(\S.*)$", s, flags=re.I)
        if m_u and len(m_u.group(1)) >= 8:
            return m_u.group(1)
        return s

    _STATUS = {
        "planning next moves",
        "working through it",
        "generating special creative content",
        "exploring generative art algorithms",
    }

    def _is_stub(t: str) -> bool:
        u = _unglue(t).lower()
        return u in _STATUS or _norm(t).lower() in _STATUS

    # Case 3d: stored thread is role-glued / status noise, incoming is the
    # chronological DOM snapshot. Rebuild in DOM order (older messages up
    # top). Keep real stored turns the snapshot does not contain.
    in_loose = {(r, _unglue(t)) for r, t in in_keys}
    ex_loose = [(r, _unglue(t)) for r, t in ex_keys]
    matched = [i for i, pair in enumerate(ex_loose) if pair in in_loose]
    real_idx = [i for i in range(len(ex_keys)) if not _is_stub(ex_keys[i][1])]
    if matched and real_idx and (len(matched) / len(real_idx)) >= 0.5:
        first_m, last_m = matched[0], matched[-1]
        matched_set = set(matched)
        head_keep = [
            merged[i]
            for i in range(first_m)
            if i not in matched_set and not _is_stub(ex_keys[i][1])
        ]
        tail_keep = [
            merged[i]
            for i in range(last_m + 1, len(merged))
            if i not in matched_set and not _is_stub(ex_keys[i][1])
        ]
        return head_keep + list(inc) + tail_keep

    # Case 4: Completely new turns appended after existing history
    for r, ts, txt in inc:
        merged.append((r, ts, txt))
    return merged


def canonicalize_chat_ref(chat_id: str = "", url: str = ""):
    """Normalizes chat URL and extracts canonical chat_id and convo_id across Gemini/Claude/ChatGPT."""
    raw_url = (url or "").strip()
    norm_url = raw_url.split("?")[0].split("#")[0].rstrip("/")
    host = ""
    if norm_url:
        parsed_u = urlsplit(norm_url)
        if parsed_u.scheme and parsed_u.netloc:
            host = (parsed_u.hostname or "").lower()
            norm_url = f"{parsed_u.scheme.lower()}://{parsed_u.netloc.lower()}{parsed_u.path}".rstrip("/")

    if host == "gemini.google.com":
        norm_url = re.sub(r"^https?://gemini\.google\.com/u/\d+/", "https://gemini.google.com/", norm_url)
    elif host in ("notebooklm.google.com", "notebook.google.com"):
        norm_url = re.sub(r"^https?://notebook(?:lm)?\.google\.com/u/\d+/", "https://notebooklm.google.com/", norm_url)

    convo_id = ""
    canon_id = (chat_id or "").strip()

    if host == "gemini.google.com":
        m = re.search(r"/(?:app|share|task|tasks|prompt|gem/[^/]+)/([a-zA-Z0-9_-]+)", norm_url)
        if m:
            convo_id = m.group(1)
            if not canon_id:
                canon_id = f"gemini-{convo_id}"
            if "/app/" in norm_url:
                norm_url = f"https://gemini.google.com/app/{convo_id}"
            elif "/task/" in norm_url or "/tasks/" in norm_url:
                norm_url = f"https://gemini.google.com/task/{convo_id}"
    elif host == "claude.ai":
        m = re.search(r"/chat/([a-zA-Z0-9_-]+)", norm_url)
        if m:
            convo_id = m.group(1)
            if not canon_id:
                canon_id = f"claude-{convo_id}"
            norm_url = f"https://claude.ai/chat/{convo_id}"
    elif host in ("notebooklm.google.com", "notebook.google.com"):
        m = re.search(r"/notebook/([a-zA-Z0-9_-]+)", norm_url)
        if m:
            convo_id = m.group(1)
            if not canon_id:
                canon_id = f"notebooklm-{convo_id}"
            norm_url = f"https://notebooklm.google.com/notebook/{convo_id}"
    elif host in ("chatgpt.com", "openai.com") or host.endswith(".openai.com"):
        m = re.search(r"/(?:c|share)/([a-zA-Z0-9_-]+)", norm_url)
        if m:
            convo_id = m.group(1)
            if not canon_id:
                canon_id = f"chatgpt-{convo_id}"
            norm_url = f"https://chatgpt.com/c/{convo_id}"

    if not convo_id and canon_id:
        cm = re.match(r"^(?:gemini|claude|chatgpt|notebooklm)-([a-zA-Z0-9_-]{6,})$", canon_id)
        if cm:
            convo_id = cm.group(1)

    return canon_id, norm_url, convo_id


def is_chat_censored(con, chat_id: str = "", url: str = "") -> bool:
    """Checks censored_chats across raw ID, canonical ID, normalized URL, and exact convo_id."""
    canon_id, norm_url, convo_id = canonicalize_chat_ref(chat_id, url)
    exact_clauses = []
    exact_params = []

    for cid in {c for c in ((chat_id or "").strip(), canon_id) if c}:
        exact_clauses.append("chat_id=?")
        exact_params.append(cid)
    for u in {u for u in ((url or "").strip(), norm_url) if u}:
        exact_clauses.append("(url IS NOT NULL AND url != '' AND url=?)")
        exact_params.append(u)

    try:
        if exact_clauses:
            sql = "SELECT 1 FROM censored_chats WHERE " + " OR ".join(exact_clauses) + " LIMIT 1"
            if con.execute(sql, tuple(exact_params)).fetchone():
                return True

        if convo_id and len(convo_id) >= 8:
            escaped_cid = convo_id.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            rows = con.execute(
                "SELECT chat_id, url FROM censored_chats WHERE chat_id LIKE ? ESCAPE '\\' OR (url IS NOT NULL AND url != '' AND url LIKE ? ESCAPE '\\')",
                (f"%{escaped_cid}", f"%{escaped_cid}%"),
            ).fetchall()
            for r in rows:
                _, _, r_convo_id = canonicalize_chat_ref(r["chat_id"] or "", r["url"] or "")
                if r_convo_id == convo_id:
                    return True
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return False
        raise

    return False


def ingest_payload(con, payload: dict, changed_out: dict = None, defer_graph_out: list = None):
    """
    Ingests live JSON payload from browser extension / userscript:
    {
       "id": "gemini-xxx" (optional),
       "source": "gemini",
       "title": "...",
       "url": "https://gemini.google.com/...",
       "messages": [{"role": "user"|"assistant", "text": "...", "ts": "..."}]
    }
    """
    def _parse_msg(m):
        if isinstance(m, (list, tuple)):
            r = str(m[0] or "user").strip() or "user" if len(m) > 0 else "user"
            timestamp = m[1] if len(m) > 1 and m[1] is not None and str(m[1]).startswith("20") else None
            raw_t = m[2] if len(m) > 2 else (m[1] if len(m) > 1 and not (m[1] is not None and str(m[1]).startswith("20")) else "")
            t = str(raw_t or "").strip()
            return r, timestamp, t
        elif isinstance(m, dict):
            r = str(m.get("role") or "user").strip() or "user"
            raw_t = m.get("text") if m.get("text") is not None else m.get("content")
            t = str(raw_t or "").strip()
            timestamp = m.get("ts") or m.get("timestamp") or None
            return r, timestamp, t
        return "user", None, str(m or "").strip()

    if not isinstance(payload, dict):
        return False, "invalid payload"

    msgs_raw = payload.get("messages") if isinstance(payload.get("messages"), list) else []
    nb_sources_raw = payload.get("notebook_sources") if isinstance(payload.get("notebook_sources"), list) else []
    nb_studio_raw = payload.get("notebook_studio") if isinstance(payload.get("notebook_studio"), list) else []
    canvases_raw = payload.get("canvases") if isinstance(payload.get("canvases"), list) else []
    if not msgs_raw and not nb_sources_raw and not nb_studio_raw and not canvases_raw:
        return False, "no messages"

    parsed = [_parse_msg(m) for m in msgs_raw]
    msgs = [(r, ts, strip_ui_chrome(sanitize_scraped_turn(r, txt))) for r, ts, txt in parsed]
    msgs = [(r, ts, txt) for r, ts, txt in msgs if txt and not is_chrome_only(txt)]
    if not msgs and not nb_sources_raw and not nb_studio_raw and not canvases_raw:
        return False, "no valid message text"

    raw_url = (payload.get("url") or "").strip()
    source = str(payload.get("source") or "gemini").strip() or "gemini"
    canon_id, url, convo_id = canonicalize_chat_ref("", raw_url)

    raw_title = redact_secrets((payload.get("title") or "").strip())
    generic_titles = {"conversation with gemini", "gemini chat", "untitled", "new chat", "chat", ""}
    if raw_title.lower() in generic_titles or is_uuid_like(raw_title):
        title = sanitize_title("", [{"role": r, "content": txt} for r, _, txt in msgs], max_len=90)
        if title == "Untitled Chat":
            title = f"{source.title()} Chat"
    else:
        title = sanitize_title(raw_title, [{"role": r, "content": txt} for r, _, txt in msgs], max_len=90)

    explicit_id = str(payload["id"]).strip() if payload.get("id") else None
    chat_id = canon_id or None
    convo_id = convo_id or None

    if not chat_id:
        if explicit_id:
            chat_id = explicit_id
        elif url:
            chat_id = f"{source}-" + hashlib.sha1(url.encode()).hexdigest()[:16]
        else:
            chat_id = f"{source}-" + hashlib.sha1(title.encode()).hexdigest()[:16]

    # Check if this chat or URL is censored/blocked
    if is_chat_censored(con, chat_id=chat_id, url=url):
        return True, f"censored-{chat_id}"

    from .db import CHATS_WRITE_LOCK
    workspace = (payload.get("workspace") or "default").strip() or "default"
    started_tx = False
    used_savepoint = False
    CHATS_WRITE_LOCK.acquire()
    try:
        if not con.in_transaction:
            con.execute("BEGIN IMMEDIATE")
            started_tx = True
        else:
            con.execute("SAVEPOINT ingest_payload_sp")
            used_savepoint = True

        # Fetch existing messages for chat_id
        existing_rows = con.execute(
            "SELECT role, ts, text FROM messages WHERE chat_id=? ORDER BY idx", (chat_id,)
        ).fetchall()
        canonical_existing_msgs = [(r["role"], r["ts"], r["text"]) for r in existing_rows]
        existing_msgs = list(canonical_existing_msgs)

        # Absorb any messages from exact canonical URL / explicit alias rows before retiring duplicates
        alias_ids = []
        if url or (explicit_id and explicit_id != chat_id):
            alias_clauses = []
            alias_params = [chat_id]
            if url:
                alias_clauses.append("url = ?")
                alias_params.append(url)
            if explicit_id and explicit_id != chat_id:
                alias_clauses.append("id = ?")
                alias_params.append(explicit_id)
            stale_rows = con.execute(
                f"SELECT id, url FROM chats WHERE id != ? AND ({' OR '.join(alias_clauses)})",
                tuple(alias_params),
            ).fetchall()
            for s in stale_rows:
                s_id = s["id"]
                if convo_id:
                    _, _, s_convo_id = canonicalize_chat_ref(s_id, s["url"] or "")
                    if s_convo_id and s_convo_id != convo_id:
                        continue
                alias_ids.append(s_id)
                alias_rows = con.execute(
                    "SELECT role, ts, text FROM messages WHERE chat_id=? ORDER BY idx", (s_id,)
                ).fetchall()
                alias_msgs = [(am["role"], am["ts"], am["text"]) for am in alias_rows]
                if alias_msgs:
                    existing_msgs = merge_messages(existing_msgs, alias_msgs)

        # Non-destructive merge: preserves every historical message, appends new ones
        merged_msgs = merge_messages(existing_msgs, msgs)

        existing_chat_row = con.execute("SELECT title, url, emb, started FROM chats WHERE id=?", (chat_id,)).fetchone()
        msgs_changed = (
            existing_chat_row is None
            or len(merged_msgs) != len(canonical_existing_msgs)
            or any(
                (m[0], m[2]) != (e[0], e[2])
                for m, e in zip(merged_msgs, canonical_existing_msgs)
            )
        )

        mtime = time.time()
        now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
        payload_created = payload.get("created_at") if (payload.get("created_at") and str(payload.get("created_at")).startswith("20")) else None
        payload_updated = payload.get("updated_at") if (payload.get("updated_at") and str(payload.get("updated_at")).startswith("20")) else None
        existing_started = existing_chat_row["started"] if (existing_chat_row and existing_chat_row["started"]) else None
        started = (
            merged_msgs[0][1]
            if (merged_msgs and merged_msgs[0][1] and str(merged_msgs[0][1]).startswith("20"))
            else (payload_created or existing_started or now_iso)
        )
        updated = (
            merged_msgs[-1][1]
            if (merged_msgs and merged_msgs[-1][1] and str(merged_msgs[-1][1]).startswith("20"))
            else (payload_updated or now_iso)
        )

        if existing_chat_row is None or msgs_changed:
            con.execute(
                """INSERT INTO chats(id, source, title, started, updated, n_msgs, src_mtime, url, workspace)
                   VALUES(?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(id) DO UPDATE SET title=excluded.title, started=COALESCE(NULLIF(chats.started, ''), excluded.started),
                   updated=excluded.updated, n_msgs=excluded.n_msgs, src_mtime=excluded.src_mtime,
                   url=excluded.url, workspace=excluded.workspace, emb=NULL""",
                (chat_id, source, title, started, updated, len(merged_msgs), mtime, url, workspace),
            )
        elif existing_chat_row["title"] != title or existing_chat_row["url"] != url:
            con.execute(
                "UPDATE chats SET title=?, url=?, src_mtime=? WHERE id=?",
                (title, url, mtime, chat_id),
            )

        raw_served = payload.get("served_files") or []
        if isinstance(raw_served, list) and raw_served:
            norm_served = []
            seen_sf = set()
            # Merge with any existing served_files_json
            try:
                cur_sf_row = con.execute("SELECT served_files_json FROM chats WHERE id=?", (chat_id,)).fetchone()
                if cur_sf_row and cur_sf_row[0]:
                    for prev_sf in json.loads(cur_sf_row[0]):
                        if isinstance(prev_sf, dict):
                            fn = str(prev_sf.get("filename") or prev_sf.get("name") or "").strip()
                        elif isinstance(prev_sf, str):
                            fn = prev_sf.strip()
                        else:
                            fn = ""
                        if fn and fn not in seen_sf:
                            seen_sf.add(fn)
                            norm_served.append(prev_sf if isinstance(prev_sf, dict) else {"filename": fn, "type": ""})
            except Exception as _sf_exc:
                print(f"[ingest] served_files_json merge warning for {chat_id}: {_sf_exc}", flush=True)
            for sf in raw_served:
                if isinstance(sf, dict):
                    fn = str(sf.get("filename") or sf.get("name") or "").strip()
                    ft = str(sf.get("type") or sf.get("ext") or "").strip()
                else:
                    fn = str(sf).strip()
                    ft = ""
                if fn and fn not in seen_sf:
                    seen_sf.add(fn)
                    norm_served.append({"filename": fn, "type": ft})
            if norm_served:
                try:
                    con.execute("UPDATE chats SET served_files_json=? WHERE id=?", (json.dumps(norm_served), chat_id))
                except Exception as _sf_upd_exc:
                    print(f"[ingest] served_files_json update warning for {chat_id}: {_sf_upd_exc}", flush=True)


        # NOW that canonical chat_id exists in chats, safely migrate canvases and retire alias shells
        for s_id in alias_ids:
            con.execute("UPDATE OR IGNORE canvases SET chat_id=? WHERE chat_id=?", (chat_id, s_id))
            con.execute("DELETE FROM canvases WHERE chat_id=?", (s_id,))
            con.execute("DELETE FROM messages WHERE chat_id=?", (s_id,))
            _delete_chat_chunks_guarded(con, s_id)
            con.execute("DELETE FROM chats WHERE id=?", (s_id,))

        # Insert or update messages only if changed
        if msgs_changed:
            _delete_chat_chunks_guarded(con, chat_id)
            con.executemany(
                """INSERT INTO messages(chat_id, idx, role, ts, text)
                   VALUES(?,?,?,?,?)
                   ON CONFLICT(chat_id, idx) DO UPDATE SET
                       role=excluded.role,
                       ts=COALESCE(excluded.ts, messages.ts),
                       text=excluded.text""",
                [(chat_id, i, r, ts, tx) for i, (r, ts, tx) in enumerate(merged_msgs)],
            )
            con.execute("DELETE FROM messages WHERE chat_id=? AND idx >= ?", (chat_id, len(merged_msgs)))

        # Auto-extract Google Workspace links from message text into gdrive_link stubs
        _GDRIVE_URL_RE = re.compile(
            r"https://(?:docs|drive)\.google\.com/"
            r"(document|spreadsheets|presentation|file)/d/([a-zA-Z0-9_-]{10,})"
        )
        existing_drive_ids: set[str] = set()
        for cv in (canvases_raw or []):
            if not isinstance(cv, dict):
                continue
            cv_id = str(cv.get("id") or "")
            if cv_id.startswith("gdrive-"):
                existing_drive_ids.add(cv_id[7:])
            for _m in _GDRIVE_URL_RE.finditer(str(cv.get("content") or "")):
                existing_drive_ids.add(_m.group(2))

        if merged_msgs:
            inferred_gdrive_stubs: list[dict] = []
            for _role, _ts, tx in merged_msgs:
                if not tx:
                    continue
                for m in _GDRIVE_URL_RE.finditer(tx):
                    kind, drive_id = m.group(1), m.group(2)
                    if drive_id in existing_drive_ids:
                        continue
                    existing_drive_ids.add(drive_id)
                    clean_url = (
                        f"https://drive.google.com/file/d/{drive_id}"
                        if kind == "file"
                        else f"https://docs.google.com/{kind}/d/{drive_id}"
                    )
                    inferred_gdrive_stubs.append({
                        "id": f"gdrive-{drive_id}",
                        "title": f"Google {kind} ({drive_id[:8]})",
                        "type": "gdrive_link",
                        "content": (
                            f"Google Workspace Artifact ({kind})\n"
                            f"Drive ID: {drive_id}\n"
                            f"URL: {clean_url}"
                        ),
                    })
            if inferred_gdrive_stubs:
                canvases_raw = list(canvases_raw or []) + inferred_gdrive_stubs

        # Process and stage any canvases (disk writes/unlinks are deferred until after DB commit)
        changed_canvases = []
        pending_canvas_writes: list[tuple[Path, str, Path, dict, Path | None]] = []
        if canvases_raw:
            canvases_root = CANVASES_DIR.resolve()
            safe_chat_folder = make_safe_canvas_filename(title, max_len=60)
            if safe_chat_folder == "canvas":
                safe_chat_folder = make_safe_canvas_filename(chat_id, max_len=60)
            chat_canvas_dir = (canvases_root / safe_chat_folder).resolve()
            if not chat_canvas_dir.is_relative_to(canvases_root) or chat_canvas_dir == canvases_root:
                chat_canvas_dir = canvases_root / hashlib.sha1(chat_id.encode("utf-8", errors="replace")).hexdigest()[:16]
            chat_canvas_dir.mkdir(parents=True, exist_ok=True)

            seen_titles = {}
            # Resolve true title from content and keep longest version if duplicates exist
            for cv in canvases_raw:
                if not isinstance(cv, dict):
                    continue
                raw_id = str(cv.get("id") or "").strip()
                raw_title = str(cv.get("title") or "")
                c_type = str(cv.get("type") or "markdown").strip()
                c_content = redact_secrets(str(cv.get("content") or "").strip())
                if not c_content or len(c_content) < 30:
                    continue
                from .db import is_gdrive_stub
                if is_gdrive_stub(c_type, c_content, raw_id) or c_content.startswith("Google Workspace Artifact ("):
                    try:
                        from .sync_setup_helper import try_hydrate_gdrive_content
                        hyd = try_hydrate_gdrive_content(c_content)
                        if hyd:
                            c_content = redact_secrets(hyd[0])
                            c_type = "markdown"
                    except Exception:
                        pass

                # Auto-upgrade generic canvas types to 'skill' when content carries SKILL.md YAML frontmatter
                if c_type.lower() in ("markdown", "document", "text", "") and re.match(
                    r"^\s*---\s*\r?\n(?=.*?^\s*name\s*:)(?=.*?^\s*description\s*:).*?\r?\n---",
                    c_content,
                    re.DOTALL | re.MULTILINE | re.IGNORECASE,
                ):
                    c_type = "skill"

                c_title = resolve_canvas_title(raw_title, c_content)
                norm_title = re.sub(r'\s+', ' ', c_title.lower()).strip()

                if norm_title in seen_titles:
                    prev_type = seen_titles[norm_title]["type"].lower()
                    is_incoming_ref = c_type.lower() in ("file_ref", "skill_ref")
                    is_prev_ref = prev_type in ("file_ref", "skill_ref")
                    if (not is_incoming_ref and is_prev_ref) or (
                        is_incoming_ref == is_prev_ref and len(c_content) > len(seen_titles[norm_title]["content"])
                    ):
                        seen_titles[norm_title] = {"id": raw_id, "title": c_title, "type": c_type, "content": c_content}
                else:
                    seen_titles[norm_title] = {"id": raw_id, "title": c_title, "type": c_type, "content": c_content}

            used_filenames = set()
            for norm_title, cv in seen_titles.items():
                c_title = cv["title"]
                c_type = cv["type"]
                c_content = cv["content"]
                c_ext, c_type, c_content = resolve_canvas_extension_and_content(c_title, c_type, c_content)
                raw_c_id = str(cv.get("id") or "").strip()
                c_id = raw_c_id if raw_c_id.startswith("gdrive-") else f"{chat_id}-{hashlib.sha1(norm_title.encode()).hexdigest()[:8]}"
                safe_filename = make_safe_canvas_filename(c_title, max_len=120)
                if safe_filename.lower().endswith(c_ext.lower()):
                    safe_filename = safe_filename[:-len(c_ext)] or safe_filename
                if safe_filename.lower() in used_filenames:
                    safe_filename = f"{safe_filename[:111]}-{c_id[-8:]}"
                file_path = chat_canvas_dir / f"{safe_filename}{c_ext}"
                meta_path = chat_canvas_dir / f"{safe_filename}.meta.json"
                # Cross-sync collision guard: if file_path is already owned by a different canvas ID, suffix c_id
                if file_path.exists():
                    _owner = con.execute("SELECT id FROM canvases WHERE file_path=?", (str(file_path),)).fetchone()
                    if _owner is not None and _owner["id"] != c_id:
                        safe_filename = f"{safe_filename[:111]}-{c_id[-8:]}"
                        file_path = chat_canvas_dir / f"{safe_filename}{c_ext}"
                        meta_path = chat_canvas_dir / f"{safe_filename}.meta.json"
                used_filenames.add(safe_filename.lower())

                # Identify legacy .md file only if owned by this exact c_id (verified via DB or sidecar)
                legacy_md_to_unlink: Path | None = None
                if c_ext != ".md":
                    legacy_md = chat_canvas_dir / f"{safe_filename}.md"
                    if legacy_md.exists() and legacy_md != file_path:
                        owner_row = con.execute(
                            "SELECT id FROM canvases WHERE file_path=?", (str(legacy_md),)
                        ).fetchone()
                        owned_by_other = owner_row is not None and owner_row["id"] != c_id
                        if not owned_by_other and meta_path.exists():
                            try:
                                existing_meta = json.loads(meta_path.read_text(encoding="utf-8"))
                                if existing_meta.get("id") and existing_meta.get("id") != c_id:
                                    owned_by_other = True
                            except Exception:
                                pass
                        if not owned_by_other:
                            legacy_md_to_unlink = legacy_md

                # Detect incoming gdrive_link stub so we never downgrade an already-hydrated canvas
                _is_gdrive_stub = is_gdrive_stub(c_type, c_content, c_id)

                # Compare against existing disk & DB state so unchanged canvases aren't spammed
                disk_unchanged = False
                if file_path.exists() and meta_path.exists():
                    try:
                        if file_path.read_text(encoding="utf-8", errors="replace") == c_content:
                            disk_unchanged = True
                    except Exception:
                        disk_unchanged = False

                from .db import CANVAS_POINTER_PREVIEW_CHARS, is_separate_canvases_db
                db_c_content = c_content[:CANVAS_POINTER_PREVIEW_CHARS] if is_separate_canvases_db() else c_content

                db_row = con.execute(
                    "SELECT title, type, content, file_path FROM canvases WHERE id=?",
                    (c_id,),
                ).fetchone()
                # Never overwrite an already-hydrated Drive canvas with a 3-line stub on re-sync
                if _is_gdrive_stub and db_row and str(db_row["type"] or "").lower() != "gdrive_link" and str(db_row["content"] or "").strip():
                    continue
                db_unchanged = bool(
                    db_row
                    and db_row["content"] == db_c_content
                    and db_row["title"] == c_title
                    and db_row["type"] == c_type
                    and db_row["file_path"] == str(file_path)
                )

                if disk_unchanged and db_unchanged:
                    continue

                if not disk_unchanged:
                    meta_payload = {
                        "id": c_id,
                        "title": c_title,
                        "chat_id": chat_id,
                        "chat_title": title,
                        "chat_url": url,
                        "type": c_type,
                        "updated": now_iso,
                    }
                    pending_canvas_writes.append((file_path, c_content, meta_path, meta_payload, legacy_md_to_unlink))

                con.execute(
                    """INSERT INTO canvases(id, chat_id, title, content, type, file_path, workspace, updated)
                       VALUES(?,?,?,?,?,?,?,?)
                       ON CONFLICT(id) DO UPDATE SET chat_id=excluded.chat_id, title=excluded.title,
                       content=excluded.content, type=excluded.type, file_path=excluded.file_path,
                       workspace=excluded.workspace, updated=excluded.updated""",
                    (c_id, chat_id, c_title, db_c_content, c_type, str(file_path), workspace, now_iso),
                )
                if not disk_unchanged:
                    rel_canvas_path = file_path.resolve().relative_to(canvases_root).as_posix()
                    changed_canvases.append((c_title, rel_canvas_path))

        notebook_changed = False
        is_full_scan = bool(payload.get("is_manual"))
        seen_src_ids = []
        if nb_sources_raw:
            for src_item in nb_sources_raw:
                if not isinstance(src_item, dict):
                    continue
                s_title = redact_secrets(str(src_item.get("title") or "").strip())
                if not s_title:
                    continue
                s_type = (src_item.get("source_type") or "").strip()[:40]
                s_url = (src_item.get("url") or "").strip()[:500]
                s_checked = 1 if src_item.get("is_checked", True) else 0
                s_id = f"{chat_id}-{hashlib.sha1(s_title.lower().encode()).hexdigest()[:12]}"
                seen_src_ids.append(s_id)
                con.execute(
                    """INSERT INTO notebook_sources(id, notebook_id, title, source_type, url, is_checked, updated)
                       VALUES(?,?,?,?,?,?,?)
                       ON CONFLICT(id) DO UPDATE SET
                           source_type=COALESCE(NULLIF(excluded.source_type,''), notebook_sources.source_type),
                           url=COALESCE(NULLIF(excluded.url,''), notebook_sources.url),
                           is_checked=excluded.is_checked,
                           updated=excluded.updated""",
                    (s_id, chat_id, s_title, s_type, s_url, s_checked, now_iso),
                )
                notebook_changed = True
            if is_full_scan and seen_src_ids:
                ph = ",".join("?" for _ in seen_src_ids)
                con.execute(f"DELETE FROM notebook_sources WHERE notebook_id=? AND id NOT IN ({ph})", [chat_id, *seen_src_ids])

        seen_st_ids = []
        if nb_studio_raw:
            for st_item in nb_studio_raw:
                if not isinstance(st_item, dict):
                    continue
                st_title = redact_secrets(str(st_item.get("title") or "").strip())
                if not st_title:
                    continue
                st_type = str(st_item.get("media_type") or "").strip()[:60]
                st_dur = str(st_item.get("duration") or "").strip()[:30]
                try:
                    st_cnt = int(st_item.get("source_count") or 0)
                except (TypeError, ValueError):
                    st_cnt = 0
                st_age = (st_item.get("age_label") or "").strip()[:40]
                st_murl = (st_item.get("media_url") or "").strip()[:1000]
                st_tr = redact_secrets((st_item.get("transcript") or "").strip())
                raw_used = st_item.get("sources_used") or []
                exact_json = json.dumps(
                    [{"title": redact_secrets(str(u).strip()), "score": 1.0, "exact": True} for u in raw_used if str(u).strip()],
                    ensure_ascii=False,
                ) if raw_used else ""
                st_id = f"{chat_id}-{hashlib.sha1((st_title.lower() + '::' + st_type.lower()).encode()).hexdigest()[:12]}"
                seen_st_ids.append(st_id)
                con.execute(
                    """INSERT INTO notebook_studio_items(id, notebook_id, title, media_type, duration, source_count, age_label, media_url, transcript, correlated_sources_json, updated)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?)
                       ON CONFLICT(id) DO UPDATE SET
                           media_type=COALESCE(NULLIF(excluded.media_type,''), notebook_studio_items.media_type),
                           duration=COALESCE(NULLIF(excluded.duration,''), notebook_studio_items.duration),
                           source_count=CASE WHEN excluded.source_count > 0 THEN excluded.source_count ELSE notebook_studio_items.source_count END,
                           age_label=COALESCE(NULLIF(excluded.age_label,''), notebook_studio_items.age_label),
                           media_url=COALESCE(NULLIF(excluded.media_url,''), notebook_studio_items.media_url),
                           transcript=CASE WHEN length(excluded.transcript) > length(COALESCE(notebook_studio_items.transcript,'')) THEN excluded.transcript ELSE notebook_studio_items.transcript END,
                           correlated_sources_json=CASE WHEN length(excluded.correlated_sources_json) > 2 THEN excluded.correlated_sources_json ELSE notebook_studio_items.correlated_sources_json END,
                           updated=excluded.updated""",
                    (st_id, chat_id, st_title, st_type, st_dur, st_cnt, st_age, st_murl, st_tr, exact_json, now_iso),
                )
                notebook_changed = True
            if is_full_scan and seen_st_ids:
                ph = ",".join("?" for _ in seen_st_ids)
                con.execute(f"DELETE FROM notebook_studio_items WHERE notebook_id=? AND id NOT IN ({ph})", [chat_id, *seen_st_ids])

        if notebook_changed:
            correlate_notebook_data(con, chat_id)

        if changed_out is not None:
            changed_out["changed"] = bool(msgs_changed or changed_canvases or notebook_changed)
            changed_out["chat_id"] = chat_id

        if used_savepoint:
            con.execute("RELEASE SAVEPOINT ingest_payload_sp")
        elif started_tx:
            con.commit()

        import os as _os
        import tempfile as _tf

        def _atomic_write_text(dest: Path, text: str) -> None:
            dest.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = _tf.mkstemp(dir=dest.parent, prefix=f".{dest.name}.", suffix=".tmp")
            try:
                with _os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(text)
                    fh.flush()
                    _os.fsync(fh.fileno())
                _os.replace(tmp_name, dest)
            except BaseException:
                try:
                    _os.unlink(tmp_name)
                except OSError:
                    pass
                raise

        for fp, content_str, mp, meta_obj, legacy_md_p in pending_canvas_writes:
            _atomic_write_text(fp, content_str)
            _atomic_write_text(mp, json.dumps(meta_obj, indent=2, ensure_ascii=False))
            if legacy_md_p is not None and legacy_md_p.exists() and legacy_md_p != fp:
                try:
                    legacy_md_p.unlink()
                except OSError:
                    pass

        if (msgs_changed or changed_canvases) and not used_savepoint:
            graph_chunks = [
                {"idx": i, "text": tx, "created_at": ts or now_iso}
                for i, (_r, ts, tx) in enumerate(merged_msgs)
            ]
            graph_canvases = [
                {"title": ct, "content": "", "created_at": now_iso}
                for ct, _rp in changed_canvases
            ]
            if defer_graph_out is not None:
                defer_graph_out.append((chat_id, graph_chunks, graph_canvases))
            else:
                try:
                    for _attempt, _delay in enumerate((0.15, 0.35, 0.75, None)):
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
                except Exception as ge:
                    print(f"[graph] Non-fatal graph indexing notice for {chat_id}: {ge}")
        if changed_canvases:
            if payload.get("is_manual"):
                for c_title, rel_canvas_path in changed_canvases:
                    cloud_sync.add_change(c_title, rel_path=rel_canvas_path)
                print(f"[canvas-sync] Manual sync requested: triggering immediate sync for {len(changed_canvases)} changed canvas(es)", flush=True)
                cloud_sync.trigger_immediate()
            else:
                for c_title, rel_canvas_path in changed_canvases:
                    cloud_sync.notify_change(c_title, rel_path=rel_canvas_path)
        elif canvases_raw and payload.get("is_manual"):
            cloud_sync.retry_failed()
        return True, chat_id
    except Exception:
        if used_savepoint and con.in_transaction:
            try:
                con.execute("ROLLBACK TO SAVEPOINT ingest_payload_sp")
                con.execute("RELEASE SAVEPOINT ingest_payload_sp")
            except Exception:
                pass
        elif started_tx and con.in_transaction:
            con.rollback()
        raise
    finally:
        CHATS_WRITE_LOCK.release()


def correlate_notebook_data(con, notebook_id: str) -> dict:
    """Correlate NotebookLM sources to originating Chats/Canvases and Studio transcripts to grounding sources."""
    _PLATFORM_SUFFIX_RX = re.compile(
        r"\s*[-–—|]\s*(?:google\s+gemini|gemini|claude|chatgpt|notebooklm|antigravity)\s*$",
        flags=re.IGNORECASE,
    )
    _VOL_TAG_RX = re.compile(
        r"\b(?:(vol(?:ume)?|part|pt|book|ch(?:apter)?)\s*([0-9]+|i{1,3}|iv|vi{0,3}|ix|x)|(ver(?:sion)?|v)\s*([0-9]+))\b",
        flags=re.IGNORECASE,
    )

    def _norm(s: str, strip_platform: bool = False) -> str:
        s = re.sub(r"^created\s+gemini\s+canvas\s+titled\s+", "", (s or "").strip(), flags=re.IGNORECASE)
        s = re.sub(r"\.(pdf|md|markdown|txt|docx?)$", "", s, flags=re.IGNORECASE)
        if strip_platform:
            s = _PLATFORM_SUFFIX_RX.sub("", s).strip()
        s = re.sub(r"\s*\(\d+\)\s*$", "", s)
        return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()

    def _vol_tag(norm_s: str) -> str:
        m = _VOL_TAG_RX.search(norm_s or "")
        if not m:
            return ""
        raw_k = (m.group(1) or m.group(3) or "").lower()
        num = (m.group(2) or m.group(4) or "").lower()
        if raw_k.startswith("vol"):
            k = "vol"
        elif raw_k in ("part", "pt"):
            k = "part"
        elif raw_k.startswith("ch"):
            k = "ch"
        elif raw_k.startswith("v"):
            k = "v"
        else:
            k = raw_k
        return f"{k}:{num}"

    def _toks(s: str, strip_platform: bool = False) -> set:
        return {w for w in _norm(s, strip_platform=strip_platform).split() if len(w) >= 3 and w not in {"the", "and", "for", "with", "from", "that", "this"}}

    nb_sources = con.execute(
        "SELECT id, title, url FROM notebook_sources WHERE notebook_id=?", (notebook_id,)
    ).fetchall()
    canvases = con.execute("SELECT id, chat_id, title FROM canvases").fetchall()
    chats = con.execute("SELECT id, title, url, source FROM chats WHERE id != ? AND source != 'notebooklm'", (notebook_id,)).fetchall()
    cv_title_by_id = {c["id"]: (c["title"] or "") for c in canvases}
    chat_title_by_id = {c["id"]: (c["title"] or "") for c in chats}

    cv_index = []
    for c in canvases:
        if c["title"]:
            cn = _norm(c["title"])
            cv_index.append((c["id"], c["chat_id"], c["title"], cn, _toks(c["title"]), _vol_tag(cn)))

    chat_index = []
    for c in chats:
        if c["title"]:
            chn = _norm(c["title"], strip_platform=True)
            chat_index.append((c["id"], c["title"], chn, _toks(c["title"], strip_platform=True), _vol_tag(chn)))

    def _sub_match(a: str, b: str, vol_a: str, vol_b: str) -> bool:
        if vol_a != vol_b:
            return False
        if not a or not b or min(len(a), len(b)) < 12:
            return False
        short, long = (a, b) if len(a) <= len(b) else (b, a)
        if len(short) / max(len(long), 1) < 0.72:
            return False
        return bool(re.search(rf"(?:^|\s){re.escape(short)}(?:$|\s)", long))

    matched_sources = 0
    src_meta = []
    for src in nb_sources:
        stitle = (src["title"] or "").strip()
        s_low = _norm(stitle)
        s_vol = _vol_tag(s_low)
        s_toks = _toks(stitle)
        s_chat_low = _norm(stitle, strip_platform=True)
        s_chat_vol = _vol_tag(s_chat_low)
        s_chat_toks = _toks(stitle, strip_platform=True)
        has_platform_tag = bool(_PLATFORM_SUFFIX_RX.search(re.sub(r"\.(pdf|md|markdown|txt|docx?)$", "", stitle, flags=re.IGNORECASE)))

        best_cv_id, best_ch_id, best_score = "", "", 0.0
        for cv_id, cv_chat_id, _ct, c_low, c_toks, c_vol in cv_index:
            if not c_low or s_vol != c_vol:
                continue
            if s_low == c_low:
                sc = 1.0
            elif _sub_match(s_low, c_low, s_vol, c_vol):
                sc = 0.90
            elif s_toks and c_toks and len(s_toks & c_toks) >= 3:
                inter = len(s_toks & c_toks)
                sc = inter / max(len(s_toks | c_toks), 1)
            else:
                sc = 0.0
            if sc > best_score and sc >= 0.82:
                best_score, best_cv_id, best_ch_id = sc, cv_id, cv_chat_id

        # Match uploaded chat .md sources against non-NotebookLM chats when no canvas matched
        # (or when the source explicitly carries a platform suffix and matches a chat better).
        if not best_cv_id or (best_score < 1.0 and has_platform_tag):
            for ch_id, _cht, ch_low, ch_toks, ch_vol in chat_index:
                if not ch_low or s_chat_vol != ch_vol:
                    continue
                if s_chat_low == ch_low and len(ch_low) >= 6 and (len(ch_low.split()) >= 2 or len(ch_low) >= 10):
                    sc = 1.0
                elif len(ch_low) >= 10 and _sub_match(s_chat_low, ch_low, s_chat_vol, ch_vol):
                    sc = 0.90
                elif s_chat_toks and ch_toks and len(s_chat_toks & ch_toks) >= 3:
                    inter = len(s_chat_toks & ch_toks)
                    sc = inter / max(len(s_chat_toks | ch_toks), 1)
                else:
                    sc = 0.0
                if sc >= 0.85 and sc > best_score:
                    best_score, best_cv_id, best_ch_id = sc, "", ch_id

        if best_score > 0:
            matched_sources += 1
        con.execute(
            "UPDATE notebook_sources SET matched_canvas_id=?, matched_chat_id=?, match_score=? WHERE id=?",
            (best_cv_id, best_ch_id, round(best_score, 3), src["id"]),
        )
        src_meta.append({
            "id": src["id"],
            "title": stitle,
            "toks": s_toks,
            "matched_canvas_id": best_cv_id,
            "matched_canvas_title": cv_title_by_id.get(best_cv_id, ""),
            "matched_chat_id": best_ch_id,
            "matched_chat_title": chat_title_by_id.get(best_ch_id, ""),
        })

    src_by_title = {sm["title"].lower(): sm for sm in src_meta}
    studio_rows = con.execute(
        "SELECT id, title, transcript, correlated_sources_json FROM notebook_studio_items WHERE notebook_id=?", (notebook_id,)
    ).fetchall()
    correlated_studio = 0
    for st in studio_rows:
        existing_exact = []
        try:
            prev_cs = json.loads(st["correlated_sources_json"] or "[]")
            if isinstance(prev_cs, list):
                existing_exact = [x for x in prev_cs if isinstance(x, dict) and x.get("exact")]
        except Exception:
            existing_exact = []

        if existing_exact:
            hits = []
            for ex in existing_exact:
                t = (ex.get("title") or "").strip()
                sm = src_by_title.get(t.lower())
                hits.append({
                    "source_id": sm["id"] if sm else "",
                    "title": t,
                    "score": 1.0,
                    "exact": True,
                    "matched_canvas_id": sm["matched_canvas_id"] if sm else "",
                    "matched_canvas_title": sm["matched_canvas_title"] if sm else "",
                    "matched_chat_id": sm["matched_chat_id"] if sm else "",
                    "matched_chat_title": sm["matched_chat_title"] if sm else "",
                })
            hits.sort(key=lambda x: (1 if x.get("matched_chat_id") else 0, 1 if x.get("matched_canvas_id") else 0), reverse=True)
            correlated_studio += 1
            con.execute(
                "UPDATE notebook_studio_items SET correlated_sources_json=? WHERE id=?",
                (json.dumps(hits, ensure_ascii=False), st["id"]),
            )
            continue

        basis = (st["transcript"] or "") + "\n" + (st["title"] or "")
        b_low = basis.lower()
        b_toks = _toks(basis)
        hits = []
        for sm in src_meta:
            t_low = sm["title"].lower()
            if len(t_low) >= 6 and t_low in b_low:
                score = 0.95
            elif sm["toks"] and b_toks:
                overlap = len(sm["toks"] & b_toks)
                score = overlap / max(len(sm["toks"]), 1)
            else:
                score = 0.0
            if score >= 0.35:
                hits.append({
                    "source_id": sm["id"],
                    "title": sm["title"],
                    "score": round(min(1.0, score), 3),
                    "matched_canvas_id": sm["matched_canvas_id"],
                    "matched_canvas_title": sm["matched_canvas_title"],
                    "matched_chat_id": sm["matched_chat_id"],
                    "matched_chat_title": sm["matched_chat_title"],
                })
        hits.sort(key=lambda x: x["score"], reverse=True)
        if hits:
            correlated_studio += 1
        con.execute(
            "UPDATE notebook_studio_items SET correlated_sources_json=? WHERE id=?",
            (json.dumps(hits[:10], ensure_ascii=False), st["id"]),
        )

    return {"notebook_id": notebook_id, "sources": len(nb_sources), "matched_sources": matched_sources, "studio_items": len(studio_rows), "correlated_studio": correlated_studio}
