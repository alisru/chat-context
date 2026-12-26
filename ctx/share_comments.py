"""Student-mode questions and comments for scoped public share keys with layered spam protection."""
from __future__ import annotations

import hashlib
import hmac
import re
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

VALID_KINDS: frozenset[str] = frozenset({"question", "comment"})
VALID_STATUSES: frozenset[str] = frozenset({"open", "answered", "resolved", "spam", "archived"})

MIN_BODY_LEN = 3
MAX_BODY_LEN = 2000
MAX_SECTION_REF_LEN = 200
MAX_REPLY_LEN = 2000

COOLDOWN_SECONDS = 10.0
MIN_SUBMIT_SECONDS = 2.0
MAX_FORM_TOKEN_AGE_SECONDS = 86400 * 7
GLOBAL_IP_HOURLY_LIMIT = 20
GLOBAL_IP_DAILY_LIMIT = 60
MAX_OPEN_PER_KEY = 50
MAX_URLS_BEFORE_SPAM_FLAG = 2

_URL_RE = re.compile(r"(?i)(?:https?://|www\.)\S+")
_REPEAT_CHAR_RE = re.compile(r"(\S)\1{11,}")
_WS_RE = re.compile(r"\s+")


class ShareCommentError(Exception):
    """Structured rejection error carrying an HTTP status code and user-safe message."""

    def __init__(self, status_code: int, message: str, *, code: str = "rejected", retry_after: int = 0):
        super().__init__(message)
        self.status_code = status_code
        self.message = message
        self.code = code
        self.retry_after = retry_after


def ensure_share_comments_schema(con: sqlite3.Connection) -> None:
    con.execute(
        """CREATE TABLE IF NOT EXISTS share_comments (
               id INTEGER PRIMARY KEY AUTOINCREMENT,
               share_key_id TEXT NOT NULL,
               author_name TEXT NOT NULL,
               workspace TEXT DEFAULT 'default',
               canvas_id TEXT DEFAULT '',
               canvas_title TEXT DEFAULT '',
               kind TEXT NOT NULL DEFAULT 'question',
               body TEXT NOT NULL,
               section_ref TEXT DEFAULT '',
               status TEXT NOT NULL DEFAULT 'open',
               owner_reply TEXT DEFAULT '',
               replied_at TEXT DEFAULT '',
               client_hash TEXT DEFAULT '',
               is_flagged INTEGER DEFAULT 0,
               flag_reason TEXT DEFAULT '',
               created_at TEXT NOT NULL
           )"""
    )
    con.execute("CREATE INDEX IF NOT EXISTS idx_share_comments_key ON share_comments(share_key_id, created_at DESC)")
    con.execute("CREATE INDEX IF NOT EXISTS idx_share_comments_canvas ON share_comments(canvas_id, created_at DESC)")
    con.execute("CREATE INDEX IF NOT EXISTS idx_share_comments_status ON share_comments(status, created_at DESC)")
    con.execute("CREATE INDEX IF NOT EXISTS idx_share_comments_client ON share_comments(client_hash, created_at DESC)")


def _now_utc(now_dt: Optional[datetime] = None) -> datetime:
    if now_dt is None:
        return datetime.now(timezone.utc)
    if now_dt.tzinfo is None:
        return now_dt.replace(tzinfo=timezone.utc)
    return now_dt.astimezone(timezone.utc)


def _clean_text(raw: Any, *, multiline: bool = False) -> str:
    s = str(raw or "")
    s = s.replace("\r\n", "\n").replace("\r", "\n")
    out_chars: list[str] = []
    for ch in s:
        code = ord(ch)
        if code == 0:
            continue
        if multiline and ch in ("\n", "\t"):
            out_chars.append(ch)
            continue
        if code < 32 or code == 127:
            out_chars.append(" ")
            continue
        out_chars.append(ch)
    cleaned = "".join(out_chars).strip()
    if not multiline:
        cleaned = _WS_RE.sub(" ", cleaned)
    return cleaned


def _norm_for_dedupe(text: str) -> str:
    return _WS_RE.sub(" ", text.lower()).strip()


def hash_client_ip(client_ip: str, secret_key: str = "") -> str:
    salt = secret_key[:16] if secret_key else "chat-context-public"
    raw = f"{salt}|{str(client_ip or 'unknown').strip()}".encode("utf-8", errors="ignore")
    return hashlib.sha256(raw).hexdigest()[:16]


def make_form_token(key_id: str, secret_key: str, *, now_ts: Optional[int] = None) -> str:
    ts = int(now_ts if now_ts is not None else time.time())
    msg = f"{str(key_id or '').strip()}:{ts}".encode("utf-8")
    sig = hmac.new(str(secret_key or "fallback").encode("utf-8"), msg, hashlib.sha256).hexdigest()[:24]
    return f"{ts}.{sig}"


def verify_form_token(
    key_id: str,
    token: str,
    secret_key: str,
    *,
    now_ts: Optional[float] = None,
    min_age_s: float = MIN_SUBMIT_SECONDS,
    max_age_s: float = MAX_FORM_TOKEN_AGE_SECONDS,
) -> None:
    tok = str(token or "").strip()
    if not tok or "." not in tok:
        raise ShareCommentError(400, "Invalid form token.", code="invalid_form_token")
    ts_str, sig = tok.split(".", 1)
    if not ts_str.isdigit() or not sig:
        raise ShareCommentError(400, "Invalid form token.", code="invalid_form_token")
    ts_val = int(ts_str)
    msg = f"{str(key_id or '').strip()}:{ts_val}".encode("utf-8")
    expected = hmac.new(str(secret_key or "fallback").encode("utf-8"), msg, hashlib.sha256).hexdigest()[:24]
    if not hmac.compare_digest(expected, sig):
        raise ShareCommentError(400, "Invalid form token.", code="invalid_form_token")
    cur = float(now_ts if now_ts is not None else time.time())
    age = cur - float(ts_val)
    if age < -5.0 or age > max_age_s:
        raise ShareCommentError(400, "Form session expired. Reload the page and try again.", code="form_expired")
    if age < min_age_s:
        wait_s = max(1, int(round(min_age_s - age)))
        raise ShareCommentError(
            429,
            "Submitted too quickly. Please wait a couple of seconds and try again.",
            code="submitted_too_fast",
            retry_after=wait_s,
        )


def _check_spam_heuristics(body: str) -> tuple[bool, str, bool]:
    """Return (hard_reject, reason, flag_as_spam)."""
    if not any(ch.isalnum() for ch in body):
        return True, "Message must contain readable text.", False
    if _REPEAT_CHAR_RE.search(body):
        return True, "Message looks like repeated-character spam.", False
    urls = _URL_RE.findall(body)
    if len(urls) > MAX_URLS_BEFORE_SPAM_FLAG:
        return False, "too_many_links", True
    return False, "", False


def _row_to_dict(row: Any, *, include_internal: bool = False) -> dict[str, Any]:
    d = dict(row)
    item: dict[str, Any] = {
        "id": int(d["id"]),
        "share_key_id": str(d.get("share_key_id") or ""),
        "author_name": str(d.get("author_name") or ""),
        "workspace": str(d.get("workspace") or "default"),
        "canvas_id": str(d.get("canvas_id") or ""),
        "canvas_title": str(d.get("canvas_title") or ""),
        "kind": str(d.get("kind") or "question"),
        "body": str(d.get("body") or ""),
        "section_ref": str(d.get("section_ref") or ""),
        "status": str(d.get("status") or "open"),
        "owner_reply": str(d.get("owner_reply") or ""),
        "replied_at": str(d.get("replied_at") or ""),
        "created_at": str(d.get("created_at") or ""),
    }
    if include_internal:
        item["is_flagged"] = bool(d.get("is_flagged"))
        item["flag_reason"] = str(d.get("flag_reason") or "")
    return item


def _parse_iso(ts: str) -> Optional[datetime]:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def submit_share_comment(
    con: sqlite3.Connection,
    key_rec: dict[str, Any],
    *,
    body: str,
    kind: str = "question",
    canvas_id: str = "",
    canvas_title: str = "",
    section_ref: str = "",
    website: str = "",
    form_token: str = "",
    secret_key: str = "",
    client_ip: str = "unknown",
    now_dt: Optional[datetime] = None,
) -> dict[str, Any]:
    ensure_share_comments_schema(con)
    if not bool(key_rec.get("student_mode")):
        raise ShareCommentError(403, "Student mode is not enabled for this share link.", code="student_mode_disabled")
    if bool(key_rec.get("comments_paused")):
        raise ShareCommentError(403, "Questions and comments are currently paused for this share link.", code="comments_paused")

    # Honeypot field: real users never fill it.
    if str(website or "").strip():
        raise ShareCommentError(400, "Submission rejected.", code="spam_honeypot")

    key_id = str(key_rec.get("id") or "").strip()
    now = _now_utc(now_dt)

    if form_token:
        verify_form_token(
            key_id,
            form_token,
            secret_key,
            now_ts=now.timestamp(),
            min_age_s=MIN_SUBMIT_SECONDS,
        )

    clean_kind = str(kind or "question").strip().lower()
    if clean_kind not in VALID_KINDS:
        raise ShareCommentError(400, "Kind must be 'question' or 'comment'.", code="invalid_kind")

    clean_body = _clean_text(body, multiline=True)
    if len(clean_body) < MIN_BODY_LEN:
        raise ShareCommentError(400, f"Message must be at least {MIN_BODY_LEN} characters.", code="too_short")
    if len(clean_body) > MAX_BODY_LEN:
        raise ShareCommentError(400, f"Message cannot exceed {MAX_BODY_LEN} characters.", code="too_long")

    clean_section = _clean_text(section_ref, multiline=False)[:MAX_SECTION_REF_LEN]
    clean_canvas_id = _clean_text(canvas_id, multiline=False)
    clean_canvas_title = _clean_text(canvas_title, multiline=False)[:200]

    hard_reject, spam_reason, flag_spam = _check_spam_heuristics(clean_body)
    if hard_reject:
        raise ShareCommentError(400, spam_reason, code="spam_rejected")

    c_hash = hash_client_ip(client_ip, secret_key)
    one_hour_ago = (now - timedelta(hours=1)).isoformat()
    one_day_ago = (now - timedelta(days=1)).isoformat()

    # Cooldown per share key + client hash
    last_row = con.execute(
        "SELECT created_at FROM share_comments WHERE share_key_id = ? AND client_hash = ? ORDER BY created_at DESC LIMIT 1",
        (key_id, c_hash),
    ).fetchone()
    if last_row:
        last_dt = _parse_iso(str(last_row[0] or ""))
        if last_dt is not None:
            elapsed = (now - last_dt).total_seconds()
            if elapsed < COOLDOWN_SECONDS:
                wait_s = max(1, int(round(COOLDOWN_SECONDS - elapsed)))
                raise ShareCommentError(
                    429,
                    f"Please wait {wait_s}s before posting again.",
                    code="cooldown",
                    retry_after=wait_s,
                )

    per_hour_cap = max(1, min(int(key_rec.get("max_comments_per_hour") or 12), 100))
    per_day_cap = max(per_hour_cap, min(int(key_rec.get("max_comments_per_day") or 60), 500))

    key_hr = int(
        con.execute(
            "SELECT COUNT(*) FROM share_comments WHERE share_key_id = ? AND created_at >= ?",
            (key_id, one_hour_ago),
        ).fetchone()[0]
    )
    if key_hr >= per_hour_cap:
        raise ShareCommentError(
            429,
            f"Hourly limit reached ({per_hour_cap} posts per hour for this link). Try again later.",
            code="rate_limit_key_hour",
            retry_after=600,
        )

    key_day = int(
        con.execute(
            "SELECT COUNT(*) FROM share_comments WHERE share_key_id = ? AND created_at >= ?",
            (key_id, one_day_ago),
        ).fetchone()[0]
    )
    if key_day >= per_day_cap:
        raise ShareCommentError(
            429,
            f"Daily limit reached ({per_day_cap} posts per day for this link). Try again tomorrow.",
            code="rate_limit_key_day",
            retry_after=3600,
        )

    ip_hr = int(
        con.execute(
            "SELECT COUNT(*) FROM share_comments WHERE client_hash = ? AND created_at >= ?",
            (c_hash, one_hour_ago),
        ).fetchone()[0]
    )
    if ip_hr >= GLOBAL_IP_HOURLY_LIMIT:
        raise ShareCommentError(
            429,
            "Too many submissions from your network recently. Try again later.",
            code="rate_limit_ip_hour",
            retry_after=600,
        )

    ip_day = int(
        con.execute(
            "SELECT COUNT(*) FROM share_comments WHERE client_hash = ? AND created_at >= ?",
            (c_hash, one_day_ago),
        ).fetchone()[0]
    )
    if ip_day >= GLOBAL_IP_DAILY_LIMIT:
        raise ShareCommentError(
            429,
            "Daily network submission limit reached. Try again tomorrow.",
            code="rate_limit_ip_day",
            retry_after=3600,
        )

    open_cnt = int(
        con.execute(
            "SELECT COUNT(*) FROM share_comments WHERE share_key_id = ? AND status = 'open'",
            (key_id,),
        ).fetchone()[0]
    )
    if open_cnt >= MAX_OPEN_PER_KEY and not flag_spam:
        raise ShareCommentError(
            429,
            "This share link has reached its open question limit. Wait for existing items to be reviewed.",
            code="open_queue_full",
        )

    # Duplicate suppression within 24 hours on the same link and target
    norm_body = _norm_for_dedupe(clean_body)
    recent_rows = con.execute(
        "SELECT body FROM share_comments WHERE share_key_id = ? AND canvas_id = ? AND created_at >= ? LIMIT 100",
        (key_id, clean_canvas_id, one_day_ago),
    ).fetchall()
    for r in recent_rows:
        if _norm_for_dedupe(str(r[0] or "")) == norm_body:
            raise ShareCommentError(
                409,
                "You already submitted this exact message in the last 24 hours.",
                code="duplicate",
            )

    author_name = str(
        key_rec.get("effective_author_name")
        or key_rec.get("student_name")
        or key_rec.get("label")
        or key_id
        or "Student"
    ).strip()[:80]
    ws = str(key_rec.get("workspace") or "default").strip() or "default"
    status = "spam" if flag_spam else "open"
    is_flagged = 1 if flag_spam else 0
    flag_reason = spam_reason if flag_spam else ""
    created_at = now.isoformat()

    cur = con.execute(
        """INSERT INTO share_comments
           (share_key_id, author_name, workspace, canvas_id, canvas_title, kind, body, section_ref,
            status, owner_reply, replied_at, client_hash, is_flagged, flag_reason, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '', '', ?, ?, ?, ?)""",
        (
            key_id,
            author_name,
            ws,
            clean_canvas_id,
            clean_canvas_title,
            clean_kind,
            clean_body,
            clean_section,
            status,
            c_hash,
            is_flagged,
            flag_reason,
            created_at,
        ),
    )
    con.commit()
    row = con.execute("SELECT * FROM share_comments WHERE id = ?", (int(cur.lastrowid),)).fetchone()
    out = _row_to_dict(row, include_internal=False)
    if flag_spam:
        out["flagged_for_review"] = True
    return out


def list_share_comments(
    con: sqlite3.Connection,
    *,
    share_key_id: str = "",
    canvas_id: Optional[str] = None,
    status: str = "",
    kind: str = "",
    scope_filter: str = "",
    workspace: str = "",
    limit: int = 100,
    include_spam: bool = False,
    include_internal: bool = False,
) -> list[dict[str, Any]]:
    ensure_share_comments_schema(con)
    lim = max(1, min(int(limit or 100), 300))
    clauses: list[str] = []
    params: list[Any] = []
    if share_key_id:
        clauses.append("share_key_id = ?")
        params.append(str(share_key_id).strip())
    if workspace:
        clauses.append("workspace = ?")
        params.append(str(workspace).strip())
    if canvas_id is not None:
        if canvas_id == "__general__":
            clauses.append("canvas_id = ''")
        else:
            clauses.append("canvas_id = ?")
            params.append(str(canvas_id).strip())
    if scope_filter == "general":
        clauses.append("canvas_id = ''")
    elif scope_filter == "canvas":
        clauses.append("canvas_id != ''")
    st = str(status or "").strip().lower()
    if st in VALID_STATUSES:
        clauses.append("status = ?")
        params.append(st)
    elif not include_spam:
        clauses.append("status != 'spam'")
    kd = str(kind or "").strip().lower()
    if kd in VALID_KINDS:
        clauses.append("kind = ?")
        params.append(kd)
    where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    rows = con.execute(
        f"SELECT * FROM share_comments {where_sql} ORDER BY id DESC LIMIT ?",
        tuple(params) + (lim,),
    ).fetchall()
    return [_row_to_dict(r, include_internal=include_internal) for r in rows]


def count_open_comments_by_key(con: sqlite3.Connection) -> dict[str, int]:
    ensure_share_comments_schema(con)
    rows = con.execute(
        "SELECT share_key_id, COUNT(*) FROM share_comments WHERE status = 'open' GROUP BY share_key_id"
    ).fetchall()
    return {str(r[0]): int(r[1]) for r in rows if r[0]}


def reply_share_comment(
    con: sqlite3.Connection,
    comment_id: int,
    reply_text: str,
    *,
    mark_status: str = "answered",
) -> Optional[dict[str, Any]]:
    ensure_share_comments_schema(con)
    clean_reply = _clean_text(reply_text, multiline=True)
    if len(clean_reply) > MAX_REPLY_LEN:
        raise ShareCommentError(400, f"Reply cannot exceed {MAX_REPLY_LEN} characters.", code="reply_too_long")
    st = str(mark_status or "answered").strip().lower()
    if st not in VALID_STATUSES:
        st = "answered"
    existing = con.execute("SELECT id FROM share_comments WHERE id = ?", (int(comment_id),)).fetchone()
    if not existing:
        return None
    replied_at = _now_utc().isoformat() if clean_reply else ""
    con.execute(
        "UPDATE share_comments SET owner_reply = ?, replied_at = ?, status = ? WHERE id = ?",
        (clean_reply, replied_at, st, int(comment_id)),
    )
    con.commit()
    row = con.execute("SELECT * FROM share_comments WHERE id = ?", (int(comment_id),)).fetchone()
    return _row_to_dict(row, include_internal=True) if row else None


def update_share_comment_status(
    con: sqlite3.Connection,
    comment_id: int,
    status: str,
) -> Optional[dict[str, Any]]:
    ensure_share_comments_schema(con)
    st = str(status or "").strip().lower()
    if st not in VALID_STATUSES:
        raise ShareCommentError(400, f"Invalid status '{st}'.", code="invalid_status")
    cur = con.execute(
        "UPDATE share_comments SET status = ? WHERE id = ?",
        (st, int(comment_id)),
    )
    con.commit()
    if cur.rowcount == 0:
        return None
    row = con.execute("SELECT * FROM share_comments WHERE id = ?", (int(comment_id),)).fetchone()
    return _row_to_dict(row, include_internal=True) if row else None


def delete_share_comment(con: sqlite3.Connection, comment_id: int) -> bool:
    ensure_share_comments_schema(con)
    cur = con.execute("DELETE FROM share_comments WHERE id = ?", (int(comment_id),))
    con.commit()
    return cur.rowcount > 0
