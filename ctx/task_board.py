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
    if changed:
        con.commit()
    if db_path:
        _ENSURED_TASK_DB_PATHS.add(db_path)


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
) -> dict[str, Any]:
    """Return a Trello-style Kanban board + 8-Vertex Semantic Gluon guardrails + project/sub-project tree."""
    ensure_task_columns(con)
    proj, sub = split_project_path(project_name, sub_project)
    proj_low = proj.lower()
    sub_low = sub.lower()

    # Build global project -> sub_project tree counts across active notes with project or task fields
    tree_rows = con.execute(
        "SELECT COALESCE(NULLIF(project_name, ''), '(Unassigned)') AS proj, "
        "COALESCE(sub_project, '') AS sub, COUNT(*) AS cnt "
        "FROM memory_notes WHERE status='active' AND (project_name != '' OR task_status != '' OR gluon_vertex != '') "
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

    # Fetch matching active notes
    where = ["status = 'active'", "(task_status != '' OR gluon_vertex != '' OR LOWER(category) = 'task')"]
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

        item = {
            "id": r_id,
            "title": _col(r, "title", 1),
            "content": decompress_text(_col(r, "content", 2)),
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

        col = st if st in columns else ("backlog" if gv == "may_be" else "todo")
        if col == "done" and not include_done:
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
    for col_name in ("in_progress", "todo", "blocked", "backlog", "done", "cancelled"):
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

    return {
        "scope": {"project_name": proj, "sub_project": sub},
        "projects": project_tree,
        "ready_count": len(ready_tasks),
        "ready_tasks": ready_tasks[:30],
        "guardrails": guardrails,
        "columns": columns,
        "markdown": "\n".join(md_lines).strip(),
    }
