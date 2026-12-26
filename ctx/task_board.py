"""Trello-style Kanban + 8-Vertex Semantic Gluon Task Manager backed by SQLite memory_notes.

Supports:
- Project & Sub-project hierarchy (e.g. project_name="Chat Context", sub_project="MCP Server")
- Parent-project constraint inheritance (is_not / cant_be on a root project guard all sub-projects)
- 8-Vertex Semantic Gluon topology (will_be, can_be, may_be, is_like, is_not, cant_be, wont_be, was_like, is)
- 4 Opposition Vectors with automatic contradiction cancellation / conflict flagging
- Beads-lite dependency tracking (depends_on) and `ready_only` unblocked-task filtering
"""
from __future__ import annotations

import json
import re
import sqlite3
from typing import Any

from .storage_codec import decompress_text


def _col(row: Any, key: str, idx: int) -> Any:
    if isinstance(row, sqlite3.Row) or isinstance(row, dict):
        return row[key]
    return row[idx]

VALID_TASK_STATUSES = ("backlog", "todo", "in_progress", "blocked", "done", "cancelled")
VALID_PRIORITIES = ("p0", "p1", "p2", "p3")
VALID_GLUON_VERTICES = (
    "will_be",   # Committed release destination / goal
    "can_be",    # Actionable capability / task
    "may_be",    # Speculative backlog / spike
    "is_like",   # Working precedent / reference pattern
    "is",        # Ground-truth current state
    "is_not",    # Hard anti-goal / guardrail
    "cant_be",   # Invariant impossibility / ceiling
    "wont_be",   # Pruned scope / rejected alternative
    "was_like",  # Retired / superseded legacy
)

# (positive_vertex, negative_vertex) -> (vector_name, severity, auto_task_status)
OPPOSITION_VECTORS: dict[tuple[str, str], tuple[str, str, str]] = {
    ("will_be", "cant_be"): ("Red Primary (Fatal Contradiction)", "fatal", "cancelled"),
    ("can_be", "is_not"): ("Green Primary (Boundary Breach)", "conflict", "blocked"),
    ("is_like", "wont_be"): ("Red Secondary (False Analogy)", "warning", ""),
    ("may_be", "was_like"): ("Green Secondary (Regression Loop)", "warning", ""),
}

_STOP = {
    "a", "an", "the", "to", "for", "of", "in", "on", "at", "is", "it", "be", "not",
    "we", "i", "you", "my", "and", "or", "with", "that", "this", "from", "into",
    "no", "do", "does", "must", "never", "avoid", "should", "will", "can", "may",
    "use", "using", "add", "build", "make", "task", "project", "feature", "system",
}


def _tokens(text: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9_]{3,}", (text or "").lower()) if t not in _STOP}


def split_project_path(project_name: str = "", sub_project: str = "") -> tuple[str, str]:
    """Allow shorthand 'Parent/Child' or 'Parent > Child' in project_name if sub_project is omitted."""
    p = (project_name or "").strip()
    s = (sub_project or "").strip()
    if p and not s:
        for sep in ("/", ">", "::"):
            if sep in p:
                parts = [x.strip() for x in p.split(sep, 1)]
                if parts[0] and parts[1]:
                    return parts[0], parts[1]
    return p, s


_ENSURED_TASK_DB_PATHS: set[str] = set()


def ensure_task_columns(con: sqlite3.Connection) -> None:
    """Idempotently add Trello task, project/sub-project, and Semantic Gluon columns to memory_notes."""
    db_path = ""
    try:
        for row in con.execute("PRAGMA database_list").fetchall():
            if row[1] == "main" and row[2]:
                db_path = str(row[2])
                break
    except sqlite3.OperationalError:
        db_path = ""
    if db_path and db_path in _ENSURED_TASK_DB_PATHS:
        return
    cols = {r[1] for r in con.execute("PRAGMA table_info(memory_notes)")}
    additions = [
        ("project_name", "TEXT DEFAULT ''"),
        ("sub_project", "TEXT DEFAULT ''"),
        ("task_status", "TEXT DEFAULT ''"),
        ("priority", "TEXT DEFAULT 'p2'"),
        ("gluon_vertex", "TEXT DEFAULT ''"),
        ("depends_on_json", "TEXT DEFAULT '[]'"),
        ("sem_id", "TEXT DEFAULT ''"),
        ("parent_id", "INTEGER DEFAULT 0"),
        ("author", "TEXT DEFAULT ''"),
    ]
    changed = False
    for col, col_def in additions:
        if col not in cols:
            con.execute(f"ALTER TABLE memory_notes ADD COLUMN {col} {col_def}")
            changed = True
    con.execute(
        "CREATE INDEX IF NOT EXISTS idx_memory_notes_project_task "
        "ON memory_notes(project_name, sub_project, task_status, status)"
    )
    con.execute(
        "CREATE INDEX IF NOT EXISTS idx_memory_notes_forum "
        "ON memory_notes(project_name, sub_project, parent_id, status)"
    )
    con.execute(
        "CREATE INDEX IF NOT EXISTS idx_memory_notes_sem_id "
        "ON memory_notes(sem_id)"
    )
    if changed:
        con.commit()
    if db_path:
        _ENSURED_TASK_DB_PATHS.add(db_path)


def slugify_board_segment(name: str, max_len: int = 48) -> str:
    """Short lowercase semantic slug for project/sub-project board IDs."""
    s = re.sub(r"[^a-z0-9]+", "-", (name or "").strip().lower()).strip("-")
    if len(s) > max_len:
        cut = s[:max_len].rstrip("-")
        if "-" in cut and len(cut.rsplit("-", 1)[0]) >= 6:
            cut = cut.rsplit("-", 1)[0]
        s = cut
    return s


def format_sem_id(project_name: str, sub_project: str, note_id: int) -> str:
    """Deterministic compact semantic ID: '<proj_slug>[/<sub_slug>]:<id>'."""
    p_slug = slugify_board_segment(project_name) or "general"
    s_slug = slugify_board_segment(sub_project)
    base = f"{p_slug}/{s_slug}" if s_slug else p_slug
    return f"{base}:{int(note_id)}"


def _short_ts(ts: str) -> str:
    s = str(ts or "").strip()
    if len(s) >= 10 and s[4] == "-" and s[7] == "-":
        return s[2:10]
    return s[:10]


def resolve_board_name(con: sqlite3.Connection, project_name: str = "", sub_project: str = "") -> tuple[str, str]:
    """Resolve exact name, 'Parent/Sub', or slug IDs to existing canonical project/sub-project names."""
    ensure_task_columns(con)
    p_in, s_in = split_project_path(project_name, sub_project)
    if not p_in:
        return "", s_in
    rows = con.execute(
        "SELECT DISTINCT project_name, sub_project FROM memory_notes "
        "WHERE COALESCE(project_name, '') != ''"
    ).fetchall()
    p_low = p_in.lower()
    p_slug_in = slugify_board_segment(p_in)
    matched_proj = ""
    subs_for_proj: list[str] = []
    for r in rows:
        rp = str(_col(r, "project_name", 0) or "")
        rs = str(_col(r, "sub_project", 1) or "")
        if rp.lower() == p_low or (p_slug_in and slugify_board_segment(rp) == p_slug_in):
            if not matched_proj or rp.lower() == p_low:
                matched_proj = rp
            if rs and rs not in subs_for_proj:
                subs_for_proj.append(rs)
    final_proj = matched_proj or p_in
    final_sub = s_in
    if s_in and subs_for_proj:
        s_low = s_in.lower()
        s_slug_in = slugify_board_segment(s_in)
        for rs in subs_for_proj:
            if rs.lower() == s_low or (s_slug_in and slugify_board_segment(rs) == s_slug_in):
                final_sub = rs
                break
    return final_proj, final_sub


def resolve_note_id(con: sqlite3.Connection, ref: Any) -> int:
    """Resolve integer ID, '#123', '123', or semantic ID 'proj/sub:123' to row id (or 0 if invalid)."""
    if ref is None or isinstance(ref, bool):
        return 0
    if isinstance(ref, int):
        return ref if ref > 0 else 0
    raw = str(ref).strip()
    if not raw:
        return 0
    if raw.startswith("#") and raw[1:].isdigit():
        return int(raw[1:])
    if raw.isdigit():
        return int(raw)
    if ":" in raw:
        tail = raw.rsplit(":", 1)[1].strip()
        if tail.isdigit():
            return int(tail)
    ensure_task_columns(con)
    row = con.execute("SELECT id FROM memory_notes WHERE sem_id = ? LIMIT 1", (raw,)).fetchone()
    return int(_col(row, "id", 0)) if row else 0


def get_forum_view(
    con: sqlite3.Connection,
    *,
    project_name: str = "",
    sub_project: str = "",
    note_ref: Any = None,
    query: str = "",
    include_done: bool = False,
    limit: int = 30,
    offset: int = 0,
) -> dict[str, Any]:
    """Token-lite project-indexed agent forum returning nested arrays with semantic IDs.

    - No project_name & no note_ref: compact board/sub-board directory.
    - project_name (or 'Parent/Sub' / slug): compact top-level posts (tasks + plain notes/posts) on that board.
    - note_ref (id or sem_id): single thread post + chronological reply array.
    """
    ensure_task_columns(con)
    lim = min(100, max(1, int(limit or 30)))
    off = max(0, int(offset or 0))

    # 1. Single thread + replies
    if note_ref not in (None, "", 0, "0"):
        nid = resolve_note_id(con, note_ref)
        if nid <= 0:
            return {"error": f"Invalid thread reference: {note_ref}"}
        head = con.execute(
            "SELECT id, sem_id, title, content, tags, category, project_name, sub_project, "
            "task_status, priority, gluon_vertex, depends_on_json, author, parent_id, "
            "status, superseded_by, updated FROM memory_notes WHERE id = ?",
            (nid,),
        ).fetchone()
        if not head:
            return {"error": f"Post not found: {note_ref}"}
        p_name = str(_col(head, "project_name", 6) or "")
        s_name = str(_col(head, "sub_project", 7) or "")
        sid = str(_col(head, "sem_id", 1) or "") or format_sem_id(p_name, s_name, int(_col(head, "id", 0)))
        tags_raw = str(_col(head, "tags", 4) or "")
        tags_list = [t.strip() for t in tags_raw.split(",") if t.strip()]
        deps = normalize_depends_on(_col(head, "depends_on_json", 11))
        rep_rows = con.execute(
            "SELECT id, author, updated, content FROM memory_notes "
            "WHERE parent_id = ? AND status = 'active' ORDER BY id ASC LIMIT ? OFFSET ?",
            (nid, lim + 1, off),
        ).fetchall()
        has_more = len(rep_rows) > lim
        rep_rows = rep_rows[:lim]
        head_body = decompress_text(_col(head, "content", 3))
        max_thread_chars = 16000
        used_chars = len(head_body)
        if used_chars > max_thread_chars:
            head_body = head_body[:max_thread_chars] + "...[truncated]"
            used_chars = len(head_body)
        replies = []
        trunc_replies = False
        for r in rep_rows:
            r_body = decompress_text(_col(r, "content", 3))
            if used_chars + len(r_body) > max_thread_chars and replies:
                trunc_replies = True
                has_more = True
                break
            if len(r_body) > 4000:
                r_body = r_body[:4000] + "...[truncated]"
            replies.append([str(_col(r, "id", 0)), str(_col(r, "author", 1) or ""), _short_ts(_col(r, "updated", 2)), r_body])
            used_chars += len(r_body)
        out: dict[str, Any] = {
            "tf": ["sem_id", "title", "st", "pri", "v", "by", "upd", "tags"],
            "t": [
                sid,
                str(_col(head, "title", 2) or ""),
                str(_col(head, "task_status", 8) or ""),
                str(_col(head, "priority", 9) or ""),
                str(_col(head, "gluon_vertex", 10) or ""),
                str(_col(head, "author", 12) or ""),
                _short_ts(_col(head, "updated", 16)),
                tags_list,
            ],
            "body": head_body,
            "f": ["id", "by", "upd", "body"],
            "r": replies,
        }
        if trunc_replies:
            out["truncated"] = True
        pid_val = int(_col(head, "parent_id", 13) or 0)
        if pid_val > 0:
            out["parent_id"] = pid_val
        if deps:
            out["deps"] = deps
        sup_by = _col(head, "superseded_by", 15)
        if sup_by is not None:
            out["sup"] = sup_by
        if has_more:
            out["next"] = off + lim
        return out

    # 2. Board directory (all project/sub-project boards as nested arrays)
    proj, sub = resolve_board_name(con, project_name, sub_project)
    if not proj:
        dir_rows = con.execute(
            "SELECT COALESCE(NULLIF(project_name, ''), '(Unassigned)') AS proj, "
            "COALESCE(sub_project, '') AS sub, "
            "SUM(CASE WHEN COALESCE(parent_id, 0) = 0 THEN 1 ELSE 0 END) AS posts, "
            "SUM(CASE WHEN COALESCE(parent_id, 0) > 0 THEN 1 ELSE 0 END) AS replies "
            "FROM memory_notes WHERE status = 'active' "
            "AND (COALESCE(project_name, '') != '' OR COALESCE(task_status, '') != '' "
            "OR COALESCE(gluon_vertex, '') != '' OR COALESCE(parent_id, 0) > 0) "
            "GROUP BY proj, sub ORDER BY proj ASC, sub ASC"
        ).fetchall()
        boards_map: dict[str, dict[str, Any]] = {}
        for dr in dir_rows:
            pk = str(_col(dr, "proj", 0))
            sk = str(_col(dr, "sub", 1))
            pc = int(_col(dr, "posts", 2) or 0)
            rc = int(_col(dr, "replies", 3) or 0)
            node = boards_map.setdefault(
                pk,
                {"slug": slugify_board_segment(pk) or "unassigned", "name": pk, "posts": 0, "replies": 0, "subs": []},
            )
            node["posts"] += pc
            node["replies"] += rc
            if sk:
                node["subs"].append([slugify_board_segment(sk), sk, pc, rc])
        boards = [
            [n["slug"], n["name"], n["posts"], n["replies"], n["subs"]]
            for n in boards_map.values()
        ]
        return {
            "f": ["slug", "name", "posts", "rep", "subs"],
            "sf": ["slug", "name", "posts", "rep"],
            "b": boards,
        }

    # 3. Posts listing for a single project (and optional sub-project)
    base_where = ["status = 'active'", "COALESCE(parent_id, 0) = 0", "LOWER(COALESCE(project_name, '')) = ?"]
    base_params: list[Any] = [proj.lower()]
    if sub:
        base_where.append("LOWER(COALESCE(sub_project, '')) = ?")
        base_params.append(sub.lower())
    q_str = (query or "").strip()
    if q_str:
        like = f"%{q_str}%"
        base_where.append("(title LIKE ? OR content LIKE ? OR tags LIKE ? OR sem_id LIKE ?)")
        base_params.extend([like, like, like, like])

    where = list(base_where)
    params = list(base_params)
    hidden_done = 0
    if not include_done:
        where.append("LOWER(COALESCE(task_status, '')) NOT IN ('done', 'cancelled')")
        hidden_done = int(
            con.execute(
                f"SELECT COUNT(*) FROM memory_notes WHERE {' AND '.join(base_where)} "
                "AND LOWER(COALESCE(task_status, '')) IN ('done', 'cancelled')",
                base_params,
            ).fetchone()[0]
        )

    total_n = int(
        con.execute(f"SELECT COUNT(*) FROM memory_notes WHERE {' AND '.join(where)}", params).fetchone()[0]
    )
    rows = con.execute(
        f"SELECT id, sem_id, title, sub_project, task_status, priority, gluon_vertex, author, updated "
        f"FROM memory_notes WHERE {' AND '.join(where)} "
        f"ORDER BY CASE LOWER(COALESCE(priority, 'p2')) WHEN 'p0' THEN 0 WHEN 'p1' THEN 1 WHEN 'p2' THEN 2 ELSE 3 END, "
        f"id DESC LIMIT ? OFFSET ?",
        (*params, lim, off),
    ).fetchall()

    post_ids = [int(_col(r, "id", 0)) for r in rows]
    rep_counts: dict[int, int] = {}
    if post_ids:
        ph = ",".join("?" for _ in post_ids)
        for rc in con.execute(
            f"SELECT parent_id, COUNT(*) FROM memory_notes "
            f"WHERE status = 'active' AND parent_id IN ({ph}) GROUP BY parent_id",
            tuple(post_ids),
        ).fetchall():
            rep_counts[int(_col(rc, 0, 0))] = int(_col(rc, 1, 1))

    posts_out = []
    for r in rows:
        rid = int(_col(r, "id", 0))
        r_sub = str(_col(r, "sub_project", 3) or "")
        tail_id = f"{slugify_board_segment(r_sub)}:{rid}" if (r_sub and not sub) else str(rid)
        posts_out.append([
            tail_id,
            str(_col(r, "title", 2) or ""),
            str(_col(r, "task_status", 4) or ""),
            str(_col(r, "priority", 5) or ""),
            str(_col(r, "gluon_vertex", 6) or ""),
            str(_col(r, "author", 7) or ""),
            rep_counts.get(rid, 0),
            _short_ts(_col(r, "updated", 8)),
        ])

    p_slug = slugify_board_segment(proj)
    board_key = f"{p_slug}/{slugify_board_segment(sub)}" if sub else p_slug
    resp: dict[str, Any] = {
        "b": board_key,
        "name": f"{proj}/{sub}" if sub else proj,
        "n": total_n,
        "f": ["id", "title", "st", "pri", "v", "by", "rep", "upd"],
        "p": posts_out,
    }
    if not include_done and hidden_done > 0:
        resp["hidden_done"] = hidden_done
    if not sub:
        sub_rows = con.execute(
            "SELECT sub_project, COUNT(*) FROM memory_notes "
            "WHERE status = 'active' AND COALESCE(parent_id, 0) = 0 "
            "AND LOWER(COALESCE(project_name, '')) = ? AND COALESCE(sub_project, '') != '' "
            "GROUP BY sub_project ORDER BY sub_project ASC",
            (proj.lower(),),
        ).fetchall()
        if sub_rows:
            resp["s"] = [[slugify_board_segment(_col(sr, 0, 0)), str(_col(sr, 0, 0)), int(_col(sr, 1, 1))] for sr in sub_rows]
    if (off + lim) < total_n:
        resp["next"] = off + lim
    return resp


def normalize_depends_on(raw: Any) -> list[int]:
    if not raw:
        return []
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            raw = [x.strip() for x in raw.split(",") if x.strip()]
    if not isinstance(raw, list):
        return []
    out: list[int] = []
    for x in raw:
        try:
            v = int(x)
            if v > 0 and v not in out:
                out.append(v)
        except (TypeError, ValueError):
            continue
    return out


def infer_default_status(gluon_vertex: str, explicit_status: str = "") -> str:
    st = (explicit_status or "").strip().lower()
    if st in VALID_TASK_STATUSES:
        return st
    v = (gluon_vertex or "").strip().lower()
    if v in ("will_be", "can_be"):
        return "todo"
    if v == "may_be":
        return "backlog"
    if v in ("wont_be", "was_like"):
        return "cancelled"
    return ""


def check_gluon_conflicts(
    con: sqlite3.Connection,
    *,
    project_name: str,
    sub_project: str,
    title: str,
    content: str,
    gluon_vertex: str,
    exclude_note_id: int | None = None,
) -> dict[str, Any]:
    """Evaluate 8-Vertex Semantic Gluon opposition vectors against active constraints in the project & sub-project."""
    ensure_task_columns(con)
    v = (gluon_vertex or "").strip().lower()
    if not v or v not in VALID_GLUON_VERTICES:
        return {"conflicts": [], "auto_status": ""}

    # Find opposing vertex to check against
    opposing_targets: list[tuple[str, str, str, str]] = []
    for (pos_v, neg_v), (vec_name, sev, auto_st) in OPPOSITION_VECTORS.items():
        if v == pos_v:
            opposing_targets.append((neg_v, vec_name, sev, auto_st))
        elif v == neg_v:
            opposing_targets.append((pos_v, vec_name, sev, ""))

    if not opposing_targets:
        return {"conflicts": [], "auto_status": ""}

    my_toks = _tokens(f"{title} {content}")
    if len(my_toks) < 2:
        return {"conflicts": [], "auto_status": ""}

    proj_low = (project_name or "").strip().lower()
    sub_low = (sub_project or "").strip().lower()

    conflicts: list[dict[str, Any]] = []
    auto_status = ""

    for opp_v, vec_name, sev, candidate_status in opposing_targets:
        # Parent project constraints (sub_project == '') inherit down into all sub-projects!
        where = ["status = 'active'", "LOWER(COALESCE(gluon_vertex, '')) = ?"]
        params: list[Any] = [opp_v]
        if proj_low:
            where.append("LOWER(COALESCE(project_name, '')) = ?")
            params.append(proj_low)
            if sub_low:
                where.append("(COALESCE(sub_project, '') = '' OR LOWER(sub_project) = ?)")
                params.append(sub_low)
        if exclude_note_id is not None:
            where.append("id != ?")
            params.append(int(exclude_note_id))

        rows = con.execute(
            f"SELECT id, title, content, project_name, sub_project, gluon_vertex, task_status "
            f"FROM memory_notes WHERE {' AND '.join(where)}",
            params,
        ).fetchall()

        for r in rows:
            r_id = _col(r, "id", 0)
            r_title = _col(r, "title", 1)
            r_content = decompress_text(_col(r, "content", 2))
            r_sub = _col(r, "sub_project", 4)
            r_gv = _col(r, "gluon_vertex", 5)
            opp_toks = _tokens(f"{r_title} {r_content}")
            overlap = sorted(my_toks & opp_toks)
            min_needed = 2 if len(opp_toks) >= 2 else 1
            if len(overlap) >= min_needed:
                conflicts.append({
                    "vector": vec_name,
                    "severity": sev,
                    "against_note_id": r_id,
                    "against_title": r_title,
                    "against_vertex": r_gv,
                    "inherited_from_parent": bool(sub_low and not (r_sub or "").strip()),
                    "overlap_tokens": overlap[:8],
                })
                if candidate_status == "cancelled":
                    auto_status = "cancelled"
                elif candidate_status == "blocked" and auto_status != "cancelled":
                    auto_status = "blocked"

    return {"conflicts": conflicts, "auto_status": auto_status}


def get_trello_board(
    con: sqlite3.Connection,
    *,
    project_name: str = "",
    sub_project: str = "",
    ready_only: bool = False,
    include_done: bool = False,
    limit: int = 100,
    compact: bool = False,
    full: bool = False,
    include_markdown: bool = False,
) -> dict[str, Any]:
    """Return a Trello-style Kanban board + 8-Vertex Semantic Gluon guardrails + project/sub-project tree."""
    ensure_task_columns(con)
    proj, sub = resolve_board_name(con, project_name, sub_project)
    proj_low = proj.lower()
    sub_low = sub.lower()

    # Build global project -> sub_project tree counts across active root notes with project or task fields
    tree_rows = con.execute(
        "SELECT COALESCE(NULLIF(project_name, ''), '(Unassigned)') AS proj, "
        "COALESCE(sub_project, '') AS sub, COUNT(*) AS cnt "
        "FROM memory_notes WHERE status='active' AND COALESCE(parent_id, 0) = 0 "
        "AND (project_name != '' OR task_status != '' OR gluon_vertex != '') "
        "GROUP BY proj, sub ORDER BY proj ASC, sub ASC"
    ).fetchall()
    project_tree: dict[str, dict[str, Any]] = {}
    for tr in tree_rows:
        p_key = str(_col(tr, "proj", 0))
        s_key = str(_col(tr, "sub", 1))
        node = project_tree.setdefault(p_key, {"total": 0, "sub_projects": {}})
        node["total"] += int(_col(tr, "cnt", 2))
        if s_key:
            node["sub_projects"][s_key] = node["sub_projects"].get(s_key, 0) + int(_col(tr, "cnt", 2))

    # Fetch matching active root notes (replies with parent_id > 0 are excluded from cards)
    where = [
        "status = 'active'",
        "COALESCE(parent_id, 0) = 0",
        "(task_status != '' OR gluon_vertex != '' OR LOWER(category) = 'task')",
    ]
    params: list[Any] = []
    if proj_low:
        where.append("LOWER(COALESCE(project_name, '')) = ?")
        params.append(proj_low)
    if sub_low:
        # Include parent-project guardrails (is_not / cant_be / wont_be) when scoped to a sub-project
        where.append(
            "(LOWER(COALESCE(sub_project, '')) = ? OR "
            "(COALESCE(sub_project, '') = '' AND LOWER(COALESCE(gluon_vertex, '')) IN ('is_not', 'cant_be', 'wont_be')))"
        )
        params.append(sub_low)

    rows = con.execute(
        f"SELECT id, title, content, tags, category, entity_key, project_name, sub_project, "
        f"task_status, priority, gluon_vertex, depends_on_json, updated "
        f"FROM memory_notes WHERE {' AND '.join(where)} "
        f"ORDER BY CASE priority WHEN 'p0' THEN 0 WHEN 'p1' THEN 1 WHEN 'p2' THEN 2 ELSE 3 END, id DESC LIMIT ?",
        (*params, min(300, max(1, int(limit or 100)))),
    ).fetchall()

    # Map note_id -> task_status only for dependency IDs referenced by the visible rows
    needed_dep_ids: set[int] = set()
    parsed_deps: dict[int, list[int]] = {}
    for r in rows:
        rid = int(_col(r, "id", 0))
        deps = normalize_depends_on(_col(r, "depends_on_json", 11))
        parsed_deps[rid] = deps
        needed_dep_ids.update(deps)

    all_status_map: dict[int, str] = {}
    if needed_dep_ids:
        dep_list = sorted(needed_dep_ids)
        for off in range(0, len(dep_list), 500):
            batch = dep_list[off : off + 500]
            ph = ",".join("?" for _ in batch)
            for r in con.execute(
                f"SELECT id, task_status FROM memory_notes WHERE status='active' AND id IN ({ph})",
                tuple(batch),
            ).fetchall():
                all_status_map[int(_col(r, "id", 0))] = str(_col(r, "task_status", 1) or "").lower()

    columns: dict[str, list[dict[str, Any]]] = {
        "untriaged": [],
        "backlog": [],
        "todo": [],
        "in_progress": [],
        "blocked": [],
        "done": [],
        "cancelled": [],
    }
    guardrails: list[dict[str, Any]] = []
    ready_tasks: list[dict[str, Any]] = []

    for r in rows:
        r_id = _col(r, "id", 0)
        gv = str(_col(r, "gluon_vertex", 10) or "").strip().lower()
        st = str(_col(r, "task_status", 8) or "").strip().lower()
        deps = parsed_deps.get(int(r_id), [])
        # Deleted/archived dependencies absent from all_status_map do not permanently lock dependents
        unmet_deps = [d for d in deps if d in all_status_map and all_status_map[d] != "done"]

        raw_content = decompress_text(_col(r, "content", 2))
        item = {
            "id": r_id,
            "title": _col(r, "title", 1),
            "content": raw_content if full else (raw_content[:200] + "..." if len(raw_content) > 200 else raw_content),
            "project_name": _col(r, "project_name", 6) or "",
            "sub_project": _col(r, "sub_project", 7) or "",
            "task_status": st,
            "priority": _col(r, "priority", 9) or "p2",
            "gluon_vertex": gv,
            "depends_on": deps,
            "unmet_dependencies": unmet_deps,
            "is_ready": (st in ("todo", "backlog") and len(unmet_deps) == 0),
            "tags": _col(r, "tags", 3) or "",
            "updated": _col(r, "updated", 12) or "",
        }

        if gv in ("is_not", "cant_be", "wont_be"):
            guardrails.append(item)
            continue

        if st in VALID_TASK_STATUSES:
            col = st
        elif gv == "may_be":
            col = "backlog"
        else:
            col = "untriaged"
            item["effective_column"] = "untriaged"
        if col in ("done", "cancelled") and not include_done:
            continue
        if unmet_deps and col in ("todo", "in_progress"):
            col = "blocked"
            item["effective_column"] = "blocked"
        if item["is_ready"]:
            ready_tasks.append(item)
        if ready_only and not item["is_ready"]:
            continue
        columns[col].append(item)

    # Render scannable Markdown Trello + Semantic Gluon board
    scope_label = f"{proj} / {sub}" if (proj and sub) else (proj or "All Projects")
    md_lines = [f"# Project Board — {scope_label}", ""]
    if guardrails:
        md_lines.append("## Active Guardrails (Constraint Space: is_not / cant_be / wont_be)")
        for g in guardrails:
            sp = f" [{g['sub_project']}]" if g["sub_project"] else " [Project-Wide]"
            md_lines.append(f"- **#{g['id']} [{g['gluon_vertex']}]**{sp} {g['title']}")
        md_lines.append("")
    for col_name in ("in_progress", "todo", "blocked", "backlog", "untriaged", "done", "cancelled"):
        col_items = columns[col_name]
        if not col_items:
            continue
        md_lines.append(f"## {col_name.replace('_', ' ').title()} ({len(col_items)})")
        for it in col_items:
            sub_tag = f" `{it['project_name']}/{it['sub_project']}`" if it["sub_project"] else (f" `{it['project_name']}`" if it["project_name"] else "")
            v_tag = f" [{it['gluon_vertex']}]" if it["gluon_vertex"] else ""
            dep_tag = f" (waiting on #{', #'.join(map(str, it['unmet_dependencies']))})" if it["unmet_dependencies"] else ""
            md_lines.append(f"- **#{it['id']}** ({it['priority']}){v_tag}{sub_tag} {it['title']}{dep_tag}")
        md_lines.append("")

    if compact:
        compact_guards = [
            [str(g["id"]), g["title"], g["gluon_vertex"], slugify_board_segment(g["sub_project"])]
            if g["sub_project"]
            else [str(g["id"]), g["title"], g["gluon_vertex"]]
            for g in guardrails
        ]
        # Unscoped compact board: return per-project status summary counts + top actionable P0/P1 IDs
        if not proj_low and not sub_low:
            counts_rows = con.execute(
                "SELECT COALESCE(NULLIF(project_name, ''), '(Unassigned)') AS proj, "
                "LOWER(COALESCE(task_status, '')) AS st, COUNT(*) AS cnt "
                "FROM memory_notes WHERE status='active' AND COALESCE(parent_id, 0) = 0 "
                "AND (task_status != '' OR gluon_vertex != '' OR LOWER(category) = 'task') "
                "GROUP BY proj, st ORDER BY proj ASC"
            ).fetchall()
            board_counts: dict[str, dict[str, int]] = {}
            for cr in counts_rows:
                p_slug = slugify_board_segment(str(_col(cr, "proj", 0)))
                st_key = str(_col(cr, "st", 1) or "")
                cnt_val = int(_col(cr, "cnt", 2))
                if st_key in ("todo", "in_progress", "blocked", "done") and cnt_val > 0:
                    b_entry = board_counts.setdefault(p_slug, {})
                    b_entry[st_key] = b_entry.get(st_key, 0) + cnt_val
            top_items: list[list[Any]] = []
            for col_name in ("in_progress", "todo"):
                for it in columns[col_name]:
                    if it["priority"] not in ("p0", "p1"):
                        continue
                    sub_s = slugify_board_segment(it["sub_project"])
                    p_s = slugify_board_segment(it["project_name"])
                    sid = (
                        f"{p_s}/{sub_s}:{it['id']}"
                        if (p_s and sub_s)
                        else (f"{p_s}:{it['id']}" if p_s else str(it["id"]))
                    )
                    row: list[Any] = [sid, it["title"], it["priority"]]
                    if col_name != "todo":
                        row.append(col_name)
                    top_items.append(row)
                    if len(top_items) >= 12:
                        break
                if len(top_items) >= 12:
                    break
            total_tasks = sum(
                len(columns[c])
                for c in ("in_progress", "todo", "blocked", "backlog", "untriaged", "done", "cancelled")
            )
            omitted = max(0, total_tasks - len(top_items))
            out_u: dict[str, Any] = {
                "scope": "*",
                "ready": len(ready_tasks),
                "total": total_tasks,
                "boards": board_counts,
                "top_f": ["id", "title", "pri"],
                "top": top_items,
            }
            if compact_guards:
                out_u["gf"] = ["id", "title", "v", "sub?"]
                out_u["g"] = compact_guards
            if omitted:
                out_u["omitted"] = omitted
            out_u["hint"] = "Pass scope=<board> or compact=False for full rows."
            return out_u

        compact_tasks: list[list[Any]] = []
        for col_name in ("in_progress", "todo", "blocked", "backlog", "untriaged", "done", "cancelled"):
            for it in columns[col_name]:
                sub_s = slugify_board_segment(it["sub_project"])
                p_s = slugify_board_segment(it["project_name"])
                sid = f"{p_s}/{sub_s}:{it['id']}" if (not proj and sub_s) else (f"{sub_s}:{it['id']}" if (not sub and sub_s) else str(it["id"]))
                t_row: list[Any] = [sid, it["title"], col_name, it["priority"]]
                if it["gluon_vertex"]:
                    t_row.append(it["gluon_vertex"])
                if it["unmet_dependencies"]:
                    if not it["gluon_vertex"]:
                        t_row.append("")
                    t_row.append(it["unmet_dependencies"])
                compact_tasks.append(t_row)
        out_s: dict[str, Any] = {
            "scope": f"{proj}/{sub}" if sub else proj,
            "ready": len(ready_tasks),
            "tf": ["id", "title", "col", "pri", "v?", "wait?"],
            "t": compact_tasks,
        }
        if compact_guards:
            out_s["gf"] = ["id", "title", "v", "sub?"]
            out_s["g"] = compact_guards
        scoped_pv = project_tree.get(proj)
        if scoped_pv:
            subs = {slugify_board_segment(sk): sc for sk, sc in scoped_pv["sub_projects"].items() if sc}
            p_entry: dict[str, Any] = {"n": scoped_pv["total"]}
            if subs:
                p_entry["subs"] = subs
            out_s["p"] = p_entry
        return out_s

    board_out: dict[str, Any] = {
        "scope": {"project_name": proj, "sub_project": sub},
        "projects": project_tree,
        "ready_count": len(ready_tasks),
        "untriaged_count": len(columns["untriaged"]),
        "ready_tasks": [{"id": t["id"], "title": t["title"], "priority": t["priority"]} for t in ready_tasks[:30]],
        "guardrails": guardrails,
        "columns": columns,
    }
    if include_markdown:
        board_out["markdown"] = "\n".join(md_lines).strip()
    return board_out
