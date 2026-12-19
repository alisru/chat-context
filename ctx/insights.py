"""Derived insights from chats.sqlite: Orphaned Canvases, Concept Evolution, Unfinished Ideas."""
import json
import os
import re
import sqlite3
from pathlib import Path
from typing import Any

try:
    from ctx.storage_codec import decompress_text
except ImportError:  # pragma: no cover
    from storage_codec import decompress_text  # type: ignore

_BLOB_SCAN_LIMIT = 5000


def _norm_title(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def _title_tokens(nt: str) -> set[str]:
    return {t for t in nt.split() if len(t) >= 2}


def _is_title_matched(nt: str, existing_titles: set[str], existing_tokens: list[set[str]]) -> bool:
    if not nt:
        return False
    if nt in existing_titles:
        return True
    nt_toks = _title_tokens(nt)
    if len(nt_toks) < 2:
        return False
    for et_toks in existing_tokens:
        if len(et_toks) < 2:
            continue
        inter = len(nt_toks & et_toks)
        if inter < 2:
            continue
        union = len(nt_toks | et_toks)
        if union and (inter / union) >= 0.75:
            return True
    return False


def _rows_to_dicts(cur: sqlite3.Cursor, rows: list[Any]) -> list[dict[str, Any]]:
    cols = [d[0] for d in (cur.description or ())]
    return [dict(zip(cols, r)) for r in rows]


def _table_exists(con: sqlite3.Connection, name: str) -> bool:
    return (
        con.execute(
            "SELECT 1 FROM sqlite_master WHERE type IN ('table', 'view') AND name = ?",
            (name,),
        ).fetchone()
        is not None
    )


def resolve_canvases_dir(canvases_dir: str | Path | None = None, workspace_root: Path | None = None) -> Path:
    """Resolve the local canvases folder from explicit arg, env var, config.json, or repo default."""
    repo_root = Path(__file__).resolve().parents[1]
    raw = str(canvases_dir).strip() if canvases_dir else ""
    if not raw:
        raw = os.environ.get("CHAT_CONTEXT_CANVASES_DIR", "").strip()
    if not raw:
        cfg_file = repo_root / "config.json"
        if cfg_file.is_file():
            try:
                cfg = json.loads(cfg_file.read_text(encoding="utf-8-sig"))
                if isinstance(cfg, dict) and isinstance(cfg.get("canvases_dir"), str):
                    raw = cfg["canvases_dir"].strip()
            except (OSError, json.JSONDecodeError):
                pass
    if raw:
        p = Path(raw).expanduser()
        return p if p.is_absolute() else (repo_root / p)
    base = Path(workspace_root) if workspace_root is not None else repo_root
    return base / "canvases"


def find_orphaned_canvases(con, workspace_root: Path | None = None, limit: int = 80, canvases_dir: str | Path | None = None):
    """Find canvases/artifacts in chats.sqlite not matched to any .md file in the configured local canvases folder."""
    if limit <= 0:
        return []
    canvases_dir = resolve_canvases_dir(canvases_dir=canvases_dir, workspace_root=workspace_root)
    existing_titles: set[str] = set()
    existing_tokens: list[set[str]] = []
    if canvases_dir.exists():
        for p in canvases_dir.rglob("*.md"):
            nt = _norm_title(p.stem)
            if nt:
                existing_titles.add(nt)
                toks = _title_tokens(nt)
                if len(toks) >= 2:
                    existing_tokens.append(toks)

    items = []
    seen = set()

    # 1. Explicit canvases table
    try:
        cur = con.execute(
            """
            SELECT cv.id, cv.chat_id, cv.title, cv.type, cv.updated,
                   CASE WHEN typeof(cv.content) = 'text' THEN substr(cv.content, 1, 240) ELSE cv.content END AS preview,
                   c.title AS chat_title, c.source, c.url
            FROM canvases cv
            JOIN chats c ON c.id = cv.chat_id
            ORDER BY cv.updated DESC
            LIMIT ?
            """,
            (max(limit * 4, 200),),
        )
        rows = _rows_to_dicts(cur, cur.fetchall())
    except sqlite3.OperationalError:
        rows = []
    for r in rows:
        t = (r["title"] or "").strip()
        nt = _norm_title(t)
        if not nt or nt in seen:
            continue
        seen.add(nt)
        if not _is_title_matched(nt, existing_titles, existing_tokens):
            preview_raw = decompress_text(r["preview"])[:240]
            items.append({
                "title": t,
                "kind": r["type"] or "canvas",
                "date": (r["updated"] or "")[:10],
                "chat_id": r["chat_id"],
                "chat_title": r["chat_title"],
                "source": r["source"],
                "url": r["url"] or "",
                "preview": preview_raw.replace("\n", " ").strip(),
            })
            if len(items) >= limit:
                return items[:limit]

    if not _table_exists(con, "messages") or not _table_exists(con, "chats"):
        return items[:limit]

    # 2. Takeout / chat mentions of Created Gemini Canvas titled ...
    mcur = con.execute(
        """
        SELECT m.chat_id, m.ts, m.text, c.title AS chat_title, c.source, c.started, c.url
        FROM messages m
        JOIN chats c ON c.id = m.chat_id
        WHERE typeof(m.text) = 'text' AND m.text LIKE '%Created Gemini Canvas titled%'
        ORDER BY COALESCE(m.ts, c.started, '') DESC
        LIMIT 600
        """
    )
    mrows = _rows_to_dicts(mcur, mcur.fetchall())

    if con.execute("SELECT 1 FROM messages WHERE typeof(text) = 'blob' LIMIT 1").fetchone():
        cand_cids: list[str] = []
        if _table_exists(con, "chunks_fts"):
            try:
                fts_rows = con.execute(
                    "SELECT DISTINCT chat_id FROM chunks_fts WHERE chunks_fts MATCH ? LIMIT 400",
                    ('"Created Gemini Canvas titled"',),
                ).fetchall()
                cand_cids = [str(fr[0]) for fr in fts_rows if fr[0]]
            except sqlite3.OperationalError:
                cand_cids = []

        if cand_cids:
            for off in range(0, len(cand_cids), 400):
                batch = cand_cids[off : off + 400]
                ph = ",".join("?" * len(batch))
                bcur = con.execute(
                    f"""
                    SELECT m.chat_id, m.ts, m.text, c.title AS chat_title, c.source, c.started, c.url
                    FROM messages m
                    JOIN chats c ON c.id = m.chat_id
                    WHERE typeof(m.text) = 'blob' AND m.chat_id IN ({ph})
                    ORDER BY COALESCE(m.ts, c.started, '') DESC
                    """,
                    batch,
                )
                for br in _rows_to_dicts(bcur, bcur.fetchall()):
                    dec = decompress_text(br["text"])
                    if "created gemini canvas titled" in dec.lower():
                        br["text"] = dec
                        mrows.append(br)
                        if len(mrows) >= 600:
                            break
                if len(mrows) >= 600:
                    break
        else:
            bcur = con.execute(
                """
                SELECT m.chat_id, m.ts, m.text, c.title AS chat_title, c.source, c.started, c.url
                FROM messages m
                JOIN chats c ON c.id = m.chat_id
                WHERE typeof(m.text) = 'blob'
                ORDER BY COALESCE(m.ts, c.started, '') DESC
                LIMIT ?
                """,
                (_BLOB_SCAN_LIMIT,),
            )
            for br in _rows_to_dicts(bcur, bcur.fetchall()):
                dec = decompress_text(br["text"])
                if "created gemini canvas titled" in dec.lower():
                    br["text"] = dec
                    mrows.append(br)
                    if len(mrows) >= 600:
                        break
        mrows.sort(key=lambda r: (r["ts"] or r["started"] or ""), reverse=True)

    for r in mrows:
        txt = r["text"] if isinstance(r["text"], str) else decompress_text(r["text"])
        for m in re.finditer(r"Created Gemini Canvas titled[\s\xa0]+([^\n\r#]{3,110})", txt):
            t = re.sub(r"\s+", " ", m.group(1)).strip(" *#:-")
            nt = _norm_title(t)
            if not nt or nt in seen:
                continue
            seen.add(nt)
            if not _is_title_matched(nt, existing_titles, existing_tokens):
                items.append({
                    "title": t,
                    "kind": "gemini_canvas",
                    "date": (r["ts"] or r["started"] or "")[:10],
                    "chat_id": r["chat_id"],
                    "chat_title": r["chat_title"],
                    "source": r["source"],
                    "url": r["url"] or "",
                    "preview": "",
                })
        if len(items) >= limit:
            break

    return items[:limit]


def trace_concept_evolution(con, term: str, limit: int = 50):
    """Return chronological appearances of `term` across chats with focused excerpts."""
    clean = (term or "").strip()
    if not clean or limit <= 0:
        return []
    if not _table_exists(con, "messages") or not _table_exists(con, "chats"):
        return []
    escaped = clean.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    like_pat = f"%{escaped}%"
    rx = re.compile(re.escape(clean), re.I)
    cur = con.execute(
        """
        WITH ranked AS (
            SELECT m.chat_id, m.idx, m.role, m.ts, m.text,
                   c.title AS chat_title, c.source, c.started, c.url,
                   ROW_NUMBER() OVER (
                       PARTITION BY m.chat_id
                       ORDER BY COALESCE(m.ts, c.started, '') ASC, m.idx ASC
                   ) AS rn
            FROM messages m
            JOIN chats c ON c.id = m.chat_id
            WHERE typeof(m.text) = 'text' AND m.text LIKE ? ESCAPE '\\'
        )
        SELECT chat_id, idx, role, ts, text, chat_title, source, started, url
        FROM ranked
        WHERE rn <= 2
        ORDER BY COALESCE(ts, started, '') ASC, idx ASC
        LIMIT ?
        """,
        (like_pat, limit * 2),
    )
    rows = _rows_to_dicts(cur, cur.fetchall())

    if con.execute("SELECT 1 FROM messages WHERE typeof(text) = 'blob' LIMIT 1").fetchone():
        blob_seen: dict[str, int] = {}
        cand_cids: list[str] = []
        if _table_exists(con, "chunks_fts"):
            try:
                fts_q = '"' + clean.replace('"', '""') + '"'
                fts_rows = con.execute(
                    "SELECT DISTINCT chat_id FROM chunks_fts WHERE chunks_fts MATCH ? LIMIT ?",
                    (fts_q, max(limit * 4, 200)),
                ).fetchall()
                cand_cids = [str(fr[0]) for fr in fts_rows if fr[0]]
            except sqlite3.OperationalError:
                cand_cids = []

        if cand_cids:
            for off in range(0, len(cand_cids), 400):
                batch = cand_cids[off : off + 400]
                ph = ",".join("?" * len(batch))
                bcur = con.execute(
                    f"""
                    SELECT m.chat_id, m.idx, m.role, m.ts, m.text,
                           c.title AS chat_title, c.source, c.started, c.url
                    FROM messages m
                    JOIN chats c ON c.id = m.chat_id
                    WHERE typeof(m.text) = 'blob' AND m.chat_id IN ({ph})
                    ORDER BY COALESCE(m.ts, c.started, '') ASC, m.idx ASC
                    """,
                    batch,
                )
                for br in _rows_to_dicts(bcur, bcur.fetchall()):
                    bcid = br["chat_id"]
                    if blob_seen.get(bcid, 0) >= 2:
                        continue
                    dec = decompress_text(br["text"])
                    if rx.search(dec):
                        blob_seen[bcid] = blob_seen.get(bcid, 0) + 1
                        br["text"] = dec
                        rows.append(br)
        else:
            bcur = con.execute(
                """
                SELECT m.chat_id, m.idx, m.role, m.ts, m.text,
                       c.title AS chat_title, c.source, c.started, c.url
                FROM messages m
                JOIN chats c ON c.id = m.chat_id
                WHERE typeof(m.text) = 'blob'
                ORDER BY COALESCE(m.ts, c.started, '') ASC, m.idx ASC
                LIMIT ?
                """,
                (_BLOB_SCAN_LIMIT,),
            )
            for br in _rows_to_dicts(bcur, bcur.fetchall()):
                bcid = br["chat_id"]
                if blob_seen.get(bcid, 0) >= 2:
                    continue
                dec = decompress_text(br["text"])
                if rx.search(dec):
                    blob_seen[bcid] = blob_seen.get(bcid, 0) + 1
                    br["text"] = dec
                    rows.append(br)
        rows.sort(key=lambda r: ((r["ts"] or r["started"] or ""), r["idx"] or 0))

    out = []
    seen_chats: dict[str, int] = {}
    for r in rows:
        cid = r["chat_id"]
        if seen_chats.get(cid, 0) >= 2:
            continue
        txt = r["text"] if isinstance(r["text"], str) else decompress_text(r["text"])
        m = rx.search(txt)
        if not m:
            continue
        seen_chats[cid] = seen_chats.get(cid, 0) + 1
        start = max(0, m.start() - 100)
        end = min(len(txt), m.end() + 200)
        excerpt = " ".join(txt[start:end].split())
        out.append({
            "date": (r["ts"] or r["started"] or "")[:10],
            "ts": (r["ts"] or r["started"] or "")[:19],
            "chat_id": cid,
            "chat_title": r["chat_title"],
            "source": r["source"],
            "role": r["role"],
            "url": r["url"] or "",
            "excerpt": excerpt,
        })
        if len(out) >= limit:
            break
    return out


_IDEA_RX = re.compile(
    r"\b(?:we should build|we should make|we need to build|can we build|can you build|i want to build|"
    r"next step|todo|haven't implemented|need a script|need to create|let's build)\b",
    re.I,
)


def find_unfinished_ideas(con, limit: int = 50):
    """Surface recurring or recent unbuilt tool/feature/paper ideas from user prompts."""
    if limit <= 0:
        return []
    if not _table_exists(con, "messages") or not _table_exists(con, "chats"):
        return []
    cur = con.execute(
        """
        SELECT m.chat_id, m.ts, m.text, c.title AS chat_title, c.source, c.started, c.url
        FROM messages m
        JOIN chats c ON c.id = m.chat_id
        WHERE m.role = 'user'
          AND typeof(m.text) = 'text'
          AND length(m.text) BETWEEN 20 AND 600
          AND (
            m.text LIKE '%we should build%'
            OR m.text LIKE '%we should make%'
            OR m.text LIKE '%we need to build%'
            OR m.text LIKE '%can we build%'
            OR m.text LIKE '%can you build%'
            OR m.text LIKE '%i want to build%'
            OR m.text LIKE '%next step%'
            OR m.text LIKE '%todo:%'
            OR m.text LIKE '%todo %'
            OR m.text LIKE '%haven''t implemented%'
            OR m.text LIKE '%need a script%'
            OR m.text LIKE '%need to create%'
            OR m.text LIKE '%let''s build%'
          )
        ORDER BY COALESCE(m.ts, c.started, '') DESC
        LIMIT 400
        """
    )
    rows = _rows_to_dicts(cur, cur.fetchall())

    if con.execute("SELECT 1 FROM messages WHERE role = 'user' AND typeof(text) = 'blob' LIMIT 1").fetchone():
        blob_hits = 0
        bcur = con.execute(
            """
            SELECT m.chat_id, m.ts, m.text, c.title AS chat_title, c.source, c.started, c.url
            FROM messages m
            JOIN chats c ON c.id = m.chat_id
            WHERE m.role = 'user' AND typeof(m.text) = 'blob'
            ORDER BY COALESCE(m.ts, c.started, '') DESC
            LIMIT ?
            """,
            (_BLOB_SCAN_LIMIT,),
        )
        for br in _rows_to_dicts(bcur, bcur.fetchall()):
            dec = decompress_text(br["text"])
            if 20 <= len(dec) <= 600 and _IDEA_RX.search(dec):
                br["text"] = dec
                rows.append(br)
                blob_hits += 1
                if blob_hits >= 400:
                    break
        rows.sort(key=lambda r: (r["ts"] or r["started"] or ""), reverse=True)

    out = []
    seen = set()
    for r in rows:
        raw_txt = r["text"] if isinstance(r["text"], str) else decompress_text(r["text"])
        txt = " ".join(raw_txt.split())
        if not _IDEA_RX.search(txt):
            continue
        key = txt.lower()[:80]
        if key in seen:
            continue
        seen.add(key)
        out.append({
            "date": (r["ts"] or r["started"] or "")[:10],
            "chat_id": r["chat_id"],
            "chat_title": r["chat_title"],
            "source": r["source"],
            "url": r["url"] or "",
            "prompt": txt[:260],
        })
        if len(out) >= limit:
            break
    return out
