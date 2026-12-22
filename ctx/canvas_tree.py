"""Structural Tree-Indexed Canvas Reader & Surgical Node Patcher.

Solves the brute-force full-document rewrite problem for large Canvases:
  1. get_canvas_outline(con, canvas_id) -> compact heading/symbol tree (~150 tokens)
  2. get_canvas_node(con, canvas_id, node_id) -> exact section/function text + line span + SHA-256
  3. patch_canvas_node(con, canvas_id, node_id, new_content, ...) -> surgical line-span patch
     that leaves untouched lines byte-for-byte identical, commits to SQLite, and enqueues
     a live push event (`canvas_patch_events`) for the Chrome extension's CanvasPatchBridge.
"""
from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from .db import decompress_text

_MD_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_PY_SYMBOL_RE = re.compile(r"^(\s*)(async\s+def|def|class)\s+([A-Za-z_][A-Za-z0-9_]*)")
_JS_SYMBOL_RE = re.compile(
    r"^(\s*)(?:export\s+(?:default\s+)?)?(?:(async\s+function|function|class)\s+([A-Za-z_$][A-Za-z0-9_$]*)|(?:const|let|var)\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*=\s*(?:async\s*)?(?:\([^)]*\)|[A-Za-z_$][A-Za-z0-9_$]*)\s*=>)"
)
_HTML_BLOCK_RE = re.compile(
    r"^\s*<(section|article|header|main|footer|nav|script|style|h1|h2|h3)\b([^>]*)>",
    re.IGNORECASE,
)


def _sha256(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()[:16]


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _cv_schema(con) -> str:
    """Return 'canvases_db' when separate canvases DB is attached, else 'main'."""
    try:
        for _seq, name, _fp in con.execute("PRAGMA database_list").fetchall():
            if name == "canvases_db":
                return "canvases_db"
    except Exception:
        pass
    return "main"


def _patch_events_table(con) -> str:
    return f'"{_cv_schema(con)}".canvas_patch_events'


def ensure_patch_events_table(con) -> None:
    tbl = _patch_events_table(con)
    con.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {tbl} (
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            canvas_id TEXT NOT NULL,
            title TEXT NOT NULL,
            content TEXT NOT NULL,
            node_id TEXT DEFAULT '',
            mode TEXT DEFAULT 'replace',
            sha256 TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """
    )


def _detect_format(text: str, canvas_type: str = "") -> str:
    ct = (canvas_type or "").lower()
    head = (text or "")[:800].lstrip()
    if ct in ("html", "text/html") or head.startswith("<!DOCTYPE html") or head.startswith("<html"):
        return "html"
    if ct in ("python", "py"):
        return "python"
    if ct in ("js", "javascript", "ts", "typescript", "jsx", "tsx"):
        return "js"
    # Heuristic detection when type is generic "code" or "markdown"
    lines = (text or "").splitlines()
    md_hits = sum(1 for ln in lines[:120] if _MD_HEADING_RE.match(ln))
    py_hits = sum(1 for ln in lines[:120] if _PY_SYMBOL_RE.match(ln))
    js_hits = sum(1 for ln in lines[:120] if _JS_SYMBOL_RE.match(ln))
    if ct == "markdown" and md_hits >= 1:
        return "markdown"
    if py_hits >= 2 and py_hits >= js_hits and md_hits == 0:
        return "python"
    if js_hits >= 2 and md_hits == 0:
        return "js"
    if md_hits >= 1:
        return "markdown"
    if py_hits >= 1:
        return "python"
    if js_hits >= 1:
        return "js"
    return "plain"


def parse_canvas_outline(text: str, canvas_type: str = "") -> list[dict[str, Any]]:
    """Parse text into a contiguous, non-overlapping list of addressable nodes (1-indexed lines)."""
    lines = (text or "").splitlines()
    total = len(lines)
    if total == 0:
        return []

    fmt = _detect_format(text, canvas_type)
    anchors: list[tuple[int, str, str, int]] = []  # (line_idx_0, kind, title, level)

    in_fence = False
    for idx, ln in enumerate(lines):
        stripped = ln.strip()
        if fmt == "markdown":
            if stripped.startswith("```") or stripped.startswith("~~~"):
                in_fence = not in_fence
                continue
            if not in_fence:
                m = _MD_HEADING_RE.match(ln)
                if m:
                    anchors.append((idx, "heading", m.group(2).strip(), len(m.group(1))))
        elif fmt == "python":
            m = _PY_SYMBOL_RE.match(ln)
            if m and len(m.group(1)) <= 4:
                indent_lvl = 1 if len(m.group(1)) == 0 else 2
                kind = "python_class" if m.group(2) == "class" else "python_def"
                anchors.append((idx, kind, f"{m.group(2)} {m.group(3)}", indent_lvl))
        elif fmt == "js":
            m = _JS_SYMBOL_RE.match(ln)
            if m and len(m.group(1)) <= 2:
                kind_kw = m.group(2) or "const"
                name = m.group(3) or m.group(4) or "anonymous"
                kind = "js_class" if kind_kw == "class" else "js_function"
                anchors.append((idx, kind, f"{kind_kw} {name}", 1 if len(m.group(1)) == 0 else 2))
        elif fmt == "html":
            m = _HTML_BLOCK_RE.match(ln)
            if m:
                tag = m.group(1).lower()
                attrs = m.group(2) or ""
                id_m = re.search(r'id=["\']([^"\']+)["\']', attrs)
                label = f"<{tag}#{id_m.group(1)}>" if id_m else f"<{tag}>"
                lvl = 1 if tag in ("header", "main", "section", "footer", "script", "style", "h1") else 2
                anchors.append((idx, "html_block", label, lvl))

    # Fallback: if no structural anchors found, chunk into 80-line blocks
    if not anchors:
        step = 80
        for start in range(0, total, step):
            first_nonempty = next((l.strip()[:60] for l in lines[start : min(total, start + 5)] if l.strip()), f"Lines {start + 1}-{min(total, start + step)}")
            anchors.append((start, "chunk", first_nonempty, 1))

    # If first anchor is not at line 0, add a preamble node
    if anchors[0][0] > 0:
        anchors.insert(0, (0, "preamble", "(Preamble / Top of Document)", 1))

    nodes: list[dict[str, Any]] = []
    for i, (start_idx, kind, title, level) in enumerate(anchors):
        end_idx = (anchors[i + 1][0] - 1) if (i + 1 < len(anchors)) else (total - 1)
        if end_idx < start_idx:
            end_idx = start_idx
        block_text = "\n".join(lines[start_idx : end_idx + 1])
        nodes.append({
            "node_id": f"n{i}",
            "kind": kind,
            "title": title,
            "level": level,
            "start_line": start_idx + 1,
            "end_line": end_idx + 1,
            "line_count": (end_idx - start_idx) + 1,
            "chars": len(block_text),
            "sha256": _sha256(block_text),
        })
    return nodes


def _fetch_canvas_row(con, canvas_id: str = "", title: str = "", workspace: Optional[str] = None):
    cid = str(canvas_id or "").strip()
    ttl = str(title or "").strip()
    if cid:
        if workspace:
            row = con.execute(
                "SELECT id, chat_id, title, content, type, file_path, workspace, updated FROM canvases WHERE id = ? AND COALESCE(workspace, 'default') = ?",
                (cid, workspace),
            ).fetchone()
            if row:
                return row
        return con.execute(
            "SELECT id, chat_id, title, content, type, file_path, workspace, updated FROM canvases WHERE id = ?",
            (cid,),
        ).fetchone()
    if ttl:
        clauses = ["(LOWER(title) = LOWER(?) OR title LIKE ?)"]
        params: list[Any] = [ttl, f"%{ttl}%"]
        if workspace:
            clauses.append("COALESCE(workspace, 'default') = ?")
            params.append(workspace)
        return con.execute(
            f"SELECT id, chat_id, title, content, type, file_path, workspace, updated FROM canvases WHERE {' AND '.join(clauses)} ORDER BY updated DESC LIMIT 1",
            tuple(params),
        ).fetchone()
    return None


def get_canvas_outline(con, canvas_id: str = "", title: str = "", workspace: Optional[str] = None) -> dict[str, Any]:
    row = _fetch_canvas_row(con, canvas_id=canvas_id, title=title, workspace=workspace)
    if not row:
        return {"error": f"Canvas not found: {canvas_id or title}"}
    from .db import resolve_canvas_content
    text = resolve_canvas_content(row["file_path"], row["content"])
    nodes = parse_canvas_outline(text, row["type"] or "")
    return {
        "ok": True,
        "canvas_id": row["id"],
        "title": row["title"],
        "type": row["type"] or "markdown",
        "updated": row["updated"],
        "total_lines": len(text.splitlines()),
        "total_chars": len(text),
        "doc_sha256": _sha256(text),
        "node_count": len(nodes),
        "nodes": nodes,
    }


def _resolve_node(nodes: list[dict[str, Any]], node_id: str = "", node_title: str = "") -> Optional[dict[str, Any]]:
    nid = str(node_id or "").strip()
    nttl = str(node_title or "").strip().lower()
    if nid:
        for n in nodes:
            if n["node_id"] == nid:
                return n
    if nttl:
        for n in nodes:
            if n["title"].strip().lower() == nttl:
                return n
        for n in nodes:
            if nttl in n["title"].strip().lower():
                return n
    return None


def get_canvas_node(
    con,
    canvas_id: str = "",
    node_id: str = "",
    node_title: str = "",
    start_line: int = 0,
    end_line: int = 0,
    title: str = "",
    workspace: Optional[str] = None,
) -> dict[str, Any]:
    row = _fetch_canvas_row(con, canvas_id=canvas_id, title=title, workspace=workspace)
    if not row:
        return {"error": f"Canvas not found: {canvas_id or title}"}
    from .db import resolve_canvas_content
    text = resolve_canvas_content(row["file_path"], row["content"])
    lines = text.splitlines()
    total = len(lines)

    if start_line and start_line > 0:
        s = max(1, int(start_line))
        e = min(total, int(end_line) if end_line and end_line >= s else min(total, s + 79))
        snippet = "\n".join(lines[s - 1 : e])
        return {
            "ok": True,
            "canvas_id": row["id"],
            "title": row["title"],
            "node_id": f"lines:{s}-{e}",
            "start_line": s,
            "end_line": e,
            "sha256": _sha256(snippet),
            "content": snippet,
        }

    nodes = parse_canvas_outline(text, row["type"] or "")
    target = _resolve_node(nodes, node_id=node_id, node_title=node_title)
    if not target:
        return {
            "error": f"Node not found: {node_id or node_title}",
            "available_nodes": [{"node_id": n["node_id"], "title": n["title"]} for n in nodes[:40]],
        }
    snippet = "\n".join(lines[target["start_line"] - 1 : target["end_line"]])
    return {
        "ok": True,
        "canvas_id": row["id"],
        "title": row["title"],
        "node_id": target["node_id"],
        "node_title": target["title"],
        "kind": target["kind"],
        "start_line": target["start_line"],
        "end_line": target["end_line"],
        "sha256": target["sha256"],
        "content": snippet,
    }


def patch_canvas_node(
    con,
    canvas_id: str = "",
    node_id: str = "",
    node_title: str = "",
    new_content: str = "",
    mode: str = "replace",
    expected_hash: str = "",
    start_line: int = 0,
    end_line: int = 0,
    title: str = "",
    push_live: bool = True,
    workspace: Optional[str] = None,
) -> dict[str, Any]:
    """Surgically patch a single node or line range in a Canvas, leaving untouched lines byte-for-byte intact."""
    row = _fetch_canvas_row(con, canvas_id=canvas_id, title=title, workspace=workspace)
    if not row:
        return {"error": f"Canvas not found: {canvas_id or title}"}

    mode_clean = str(mode or "replace").strip().lower()
    if mode_clean not in ("replace", "insert_after", "insert_before", "delete"):
        return {"error": f"Invalid mode '{mode_clean}'. Use replace, insert_after, insert_before, or delete."}

    from .db import resolve_canvas_content
    orig_text = resolve_canvas_content(row["file_path"], row["content"])
    eol = "\r\n" if ("\r\n" in orig_text) else "\n"
    trailing_nl = orig_text.endswith("\n")
    lines = orig_text.splitlines()
    total = len(lines)

    if start_line and start_line > 0:
        s = max(1, int(start_line))
        if total > 0 and s > total:
            return {"error": f"start_line ({s}) exceeds total lines ({total})"}
        e = min(total, int(end_line) if end_line and end_line >= s else s)
        target_id = f"lines:{s}-{e}"
        current_slice = eol.join(lines[s - 1 : e])
    else:
        nodes = parse_canvas_outline(orig_text, row["type"] or "")
        target = _resolve_node(nodes, node_id=node_id, node_title=node_title)
        if not target:
            return {
                "error": f"Node not found: {node_id or node_title}",
                "available_nodes": [{"node_id": n["node_id"], "title": n["title"]} for n in nodes[:40]],
            }
        s = target["start_line"]
        e = target["end_line"]
        target_id = target["node_id"]
        current_slice = "\n".join(lines[s - 1 : e])

    if expected_hash:
        actual_hash = _sha256(current_slice)
        if actual_hash != str(expected_hash).strip():
            return {
                "error": f"Hash mismatch on {target_id}: expected {expected_hash}, actual {actual_hash}. Re-read node before patching.",
                "actual_hash": actual_hash,
            }

    replacement_lines = (new_content or "").splitlines()
    if mode_clean == "replace":
        new_lines = lines[: s - 1] + replacement_lines + lines[e:]
    elif mode_clean == "insert_after":
        new_lines = lines[:e] + replacement_lines + lines[e:]
    elif mode_clean == "insert_before":
        new_lines = lines[: s - 1] + replacement_lines + lines[s - 1 :]
    else:  # delete
        new_lines = lines[: s - 1] + lines[e:]

    assembled = eol.join(new_lines) + (eol if trailing_nl and new_lines else "")
    now = _now_iso()
    doc_hash = _sha256(assembled)

    # Persist updated canvas content to disk (if file_path is a safe text file) and SQLite (pointer preview if on disk)
    from .db import _is_safe_canvas_disk_path, make_canvas_db_content
    fp_str = str(row["file_path"] or "").strip()
    if fp_str and str(row["type"] or "").lower() != "zip_bundle":
        try:
            fp_path = Path(fp_str).resolve()
            if _is_safe_canvas_disk_path(fp_path) and fp_path.is_file():
                with open(fp_path, "w", encoding="utf-8", newline="") as fh:
                    fh.write(assembled)
        except OSError as exc:
            return {"error": f"Failed to write canvas file '{fp_str}': {exc}"}
    stored_content = make_canvas_db_content(fp_str, assembled)
    con.execute(
        "UPDATE canvases SET content = ?, updated = ? WHERE id = ?",
        (stored_content, now, row["id"]),
    )

    event_seq = None
    if push_live:
        ensure_patch_events_table(con)
        pe_tbl = _patch_events_table(con)
        cur = con.execute(
            f"""
            INSERT INTO {pe_tbl} (canvas_id, title, content, node_id, mode, sha256, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (row["id"], row["title"], assembled, target_id, mode_clean, doc_hash, now),
        )
        event_seq = cur.lastrowid
        # Keep only the latest 100 patch events to avoid table bloat
        con.execute(
            f"DELETE FROM {pe_tbl} WHERE seq NOT IN (SELECT seq FROM {pe_tbl} ORDER BY seq DESC LIMIT 100)"
        )

    con.commit()
    return {
        "ok": True,
        "canvas_id": row["id"],
        "title": row["title"],
        "patched_node_id": target_id,
        "mode": mode_clean,
        "old_line_span": [s, e],
        "old_total_lines": total,
        "new_total_lines": len(new_lines),
        "doc_sha256": doc_hash,
        "pushed_live": bool(push_live),
        "patch_seq": event_seq,
        "updated": now,
    }


def list_pending_canvas_patches(con, since_seq: int = 0, limit: int = 20) -> dict[str, Any]:
    ensure_patch_events_table(con)
    pe_tbl = _patch_events_table(con)
    lim = max(1, min(int(limit or 20), 50))
    rows = con.execute(
        f"""
        SELECT seq, canvas_id, title, content, node_id, mode, sha256, created_at
        FROM {pe_tbl}
        WHERE seq > ?
        ORDER BY seq ASC
        LIMIT ?
        """,
        (int(since_seq or 0), lim),
    ).fetchall()
    patches = [dict(r) for r in rows]
    latest_seq = patches[-1]["seq"] if patches else int(since_seq or 0)
    return {"ok": True, "latest_seq": latest_seq, "patches": patches}
