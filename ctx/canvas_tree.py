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


def get_canvas_outline(
    con,
    canvas_id: str = "",
    title: str = "",
    workspace: Optional[str] = None,
    max_level: int = 0,
    query: str = "",
    pending_only: bool = False,
    compact: bool = False,
) -> dict[str, Any]:
    row = _fetch_canvas_row(con, canvas_id=canvas_id, title=title, workspace=workspace)
    if not row:
        return {"error": f"Canvas not found: {canvas_id or title}"}
    from .db import resolve_canvas_content
    text = resolve_canvas_content(row["file_path"], row["content"])
    lines = text.splitlines()
    all_nodes = parse_canvas_outline(text, row["type"] or "")
    nodes = all_nodes
    if max_level and int(max_level) > 0:
        ml = int(max_level)
        nodes = [n for n in nodes if int(n.get("level", 1)) <= ml]
    q = str(query or "").strip().lower()
    if q:
        nodes = [n for n in nodes if q in str(n.get("title") or "").lower()]
    if pending_only:
        filtered = []
        for n in nodes:
            snippet = "\n".join(lines[n["start_line"] - 1 : n["end_line"]])
            if "[pending]" in snippet.lower() or "[ ]" in snippet:
                filtered.append(n)
        nodes = filtered
    if compact:
        nodes = [
            {
                "node_id": n["node_id"],
                "title": n["title"],
                "level": n["level"],
                "start_line": n["start_line"],
                "end_line": n["end_line"],
                "sha256": n["sha256"],
            }
            for n in nodes
        ]
    return {
        "ok": True,
        "canvas_id": row["id"],
        "title": row["title"],
        "type": row["type"] or "markdown",
        "updated": row["updated"],
        "total_lines": len(lines),
        "total_chars": len(text),
        "doc_sha256": _sha256(text),
        "node_count": len(all_nodes),
        "filtered_count": len(nodes),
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
    patches: Optional[list[dict[str, Any]]] = None,
) -> dict[str, Any]:
    """Surgically patch a single node, line range, or sequential batch of patches in a Canvas."""
    row = _fetch_canvas_row(con, canvas_id=canvas_id, title=title, workspace=workspace)
    if not row:
        return {"error": f"Canvas not found: {canvas_id or title}"}

    if patches is not None:
        if not isinstance(patches, list) or not patches:
            return {"error": "patches must be a non-empty list of patch objects."}
        patch_list = patches
    else:
        patch_list = [
            {
                "node_id": node_id,
                "node_title": node_title,
                "new_content": new_content,
                "mode": mode,
                "expected_hash": expected_hash,
                "start_line": start_line,
                "end_line": end_line,
            }
        ]

    import os
    import tempfile
    from .db import resolve_canvas_content
    orig_text = resolve_canvas_content(row["file_path"], row["content"])
    eol = "\r\n" if ("\r\n" in orig_text) else "\n"
    trailing_nl = orig_text.endswith("\n")
    lines = orig_text.splitlines()
    orig_total = len(lines)
    applied: list[dict[str, Any]] = []

    # B07-08: When batch contains only explicit line-range patches, reject overlaps
    # and apply in descending start_line order so original snapshot line numbers stay valid.
    ordered_patches: list[tuple[int, dict[str, Any]]] = list(enumerate(patch_list))
    if len(ordered_patches) > 1 and all(
        isinstance(p, dict) and int(p.get("start_line") or 0) > 0 for _, p in ordered_patches
    ):
        spans: list[tuple[int, int, int]] = []
        for orig_idx, p in ordered_patches:
            ps = max(1, int(p.get("start_line") or 0))
            pe = max(ps, int(p.get("end_line") or ps))
            spans.append((ps, pe, orig_idx))
        spans_sorted = sorted(spans, key=lambda x: (x[0], x[1]))
        for i in range(1, len(spans_sorted)):
            prev_s, prev_e, prev_i = spans_sorted[i - 1]
            cur_s, cur_e, cur_i = spans_sorted[i]
            if cur_s <= prev_e:
                return {
                    "error": f"Overlapping line-range patches ({prev_i}: {prev_s}-{prev_e} and {cur_i}: {cur_s}-{cur_e})."
                }
        ordered_patches = sorted(
            ordered_patches,
            key=lambda item: (int(item[1].get("start_line") or 0), int(item[1].get("end_line") or 0)),
            reverse=True,
        )

    for idx, p in ordered_patches:
        if not isinstance(p, dict):
            return {"error": f"Patch at index {idx} must be an object."}
        p_mode = str(p.get("patch_mode") or p.get("mode") or "replace").strip().lower()
        if p_mode == "patch_node":
            p_mode = "replace"
        if p_mode not in ("replace", "insert_after", "insert_before", "delete"):
            return {"error": f"Invalid mode '{p_mode}' at patch {idx}. Use replace, insert_after, insert_before, or delete."}

        p_nid = str(p.get("node_id") or "").strip()
        p_nttl = str(p.get("node_title") or "").strip()
        p_content = p.get("new_content") or ""
        p_hash = str(p.get("expected_hash") or "").strip()
        p_start = int(p.get("start_line") or 0)
        p_end = int(p.get("end_line") or 0)
        total = len(lines)

        if p_start and p_start > 0:
            s = max(1, p_start)
            if total > 0 and s > total:
                return {"error": f"Patch {idx}: start_line ({s}) exceeds total lines ({total})"}
            e = min(total, p_end if p_end and p_end >= s else s)
            target_id = f"lines:{s}-{e}"
            current_slice = "\n".join(lines[s - 1 : e])
        else:
            current_text = eol.join(lines)
            nodes = parse_canvas_outline(current_text, row["type"] or "")
            target = _resolve_node(nodes, node_id=p_nid, node_title=p_nttl)
            if not target:
                return {
                    "error": f"Patch {idx}: Node not found: {p_nid or p_nttl}",
                    "available_nodes": [{"node_id": n["node_id"], "title": n["title"]} for n in nodes[:40]],
                }
            s = target["start_line"]
            e = target["end_line"]
            target_id = target["node_id"]
            current_slice = "\n".join(lines[s - 1 : e])

        if p_hash:
            actual_hash = _sha256(current_slice)
            if actual_hash != p_hash:
                return {
                    "error": f"Patch {idx}: Hash mismatch on {target_id}: expected {p_hash}, actual {actual_hash}. Re-read node before patching.",
                    "actual_hash": actual_hash,
                }

        replacement_lines = str(p_content).splitlines()
        if p_mode == "replace":
            lines = lines[: s - 1] + replacement_lines + lines[e:]
        elif p_mode == "insert_after":
            lines = lines[:e] + replacement_lines + lines[e:]
        elif p_mode == "insert_before":
            lines = lines[: s - 1] + replacement_lines + lines[s - 1 :]
        else:  # delete
            lines = lines[: s - 1] + lines[e:]

        applied.append({
            "index": idx,
            "node_id": target_id,
            "node_title": p_nttl,
            "mode": p_mode,
            "old_line_span": [s, e],
        })

    assembled = eol.join(lines) + (eol if trailing_nl and lines else "")
    now = _now_iso()
    doc_hash = _sha256(assembled)

    # Persist updated canvas content atomically to disk (temp + os.replace) and SQLite
    from .db import _is_safe_canvas_disk_path, make_canvas_db_content
    fp_str = str(row["file_path"] or "").strip()
    disk_target: Optional[Path] = None
    tmp_path: Optional[Path] = None
    if fp_str and str(row["type"] or "").lower() != "zip_bundle":
        try:
            fp_path = Path(fp_str).resolve()
            if _is_safe_canvas_disk_path(fp_path) and fp_path.is_file():
                disk_target = fp_path
                fd, tmp_name = tempfile.mkstemp(
                    prefix=f".{fp_path.name}.",
                    suffix=".tmp",
                    dir=str(fp_path.parent),
                )
                tmp_path = Path(tmp_name)
                with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
                    fh.write(assembled)
        except OSError as exc:
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
            return {"error": f"Failed to stage canvas file '{fp_str}': {exc}"}
    stored_content = make_canvas_db_content(fp_str, assembled)
    con.execute(
        "UPDATE canvases SET content = ?, updated = ? WHERE id = ?",
        (stored_content, now, row["id"]),
    )

    last_op = applied[-1]
    event_seq = None
    if push_live:
        ensure_patch_events_table(con)
        pe_tbl = _patch_events_table(con)
        ev_node = ",".join(a["node_id"] for a in applied) if len(applied) > 1 else last_op["node_id"]
        ev_mode = "batch" if len(applied) > 1 else last_op["mode"]
        cur = con.execute(
            f"""
            INSERT INTO {pe_tbl} (canvas_id, title, content, node_id, mode, sha256, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (row["id"], row["title"], assembled, ev_node, ev_mode, doc_hash, now),
        )
        event_seq = cur.lastrowid
        con.execute(
            f"DELETE FROM {pe_tbl} WHERE seq NOT IN (SELECT seq FROM {pe_tbl} ORDER BY seq DESC LIMIT 100)"
        )

    if disk_target is not None and tmp_path is not None:
        try:
            os.replace(tmp_path, disk_target)
        except OSError as exc:
            try:
                con.rollback()
            except Exception:
                pass
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            return {"error": f"Failed to write canvas file '{fp_str}': {exc}"}

    con.commit()
    res: dict[str, Any] = {
        "ok": True,
        "canvas_id": row["id"],
        "title": row["title"],
        "patched_node_id": last_op["node_id"],
        "mode": "batch" if len(applied) > 1 else last_op["mode"],
        "old_line_span": last_op["old_line_span"],
        "old_total_lines": orig_total,
        "new_total_lines": len(lines),
        "doc_sha256": doc_hash,
        "pushed_live": bool(push_live),
        "patch_seq": event_seq,
        "updated": now,
    }
    if len(applied) > 1:
        res["patches_applied"] = len(applied)
        res["applied"] = applied
    return res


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


def search_canvas_snippets(
    con,
    canvas_id: str = "",
    title: str = "",
    query: str = "",
    match_mode: str = "keyword",
    span: str = "word",
    span_size: Optional[int] = None,
    limit: int = 25,
    workspace: Optional[str] = None,
) -> dict[str, Any]:
    """Search a Canvas for keyword/exact/regex matches and return windowed snippets.

    Span modes (matching get_chat):
      - 'word': slice +-span_size words around each match (default 12)
      - 'sentence': slice +-span_size sentences around each match (default 1)
      - 'line': slice +-span_size lines around each match (default 1)
    """
    q = str(query or "").strip()
    if not q:
        return {"error": "query is required"}

    row = _fetch_canvas_row(con, canvas_id=canvas_id, title=title, workspace=workspace)
    if not row:
        return {"error": f"Canvas not found: {canvas_id or title}"}

    from .db import resolve_canvas_content
    from .self_dev import slice_match_span

    text = resolve_canvas_content(row["file_path"], row["content"])
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    mode = str(match_mode or "keyword").strip().lower()
    if mode not in ("keyword", "exact", "regex"):
        mode = "keyword"
    span_mode = str(span or "word").strip().lower()
    if span_mode not in ("word", "sentence", "line"):
        span_mode = "word"

    if span_mode == "word":
        eff_sz = int(span_size) if (span_size is not None and int(span_size) > 0) else 12
    else:
        eff_sz = int(span_size) if (span_size is not None and int(span_size) >= 0) else 1

    lim = max(1, min(int(limit or 25), 100))

    if mode == "regex":
        if len(q) > 256:
            return {"error": "Regex pattern too long (max 256 characters)"}
        if re.search(r"\((?:[^()\\]|\\.)*[+*](?:[^()\\]|\\.)*\)\s*[+*]", q):
            return {"error": f"Unsafe nested-quantifier regex rejected: '{q}'"}
        try:
            rx = re.compile(q, re.IGNORECASE)
        except re.error as exc:
            return {"error": f"Invalid regex '{q}': {exc}"}
    elif mode == "exact":
        rx = re.compile(re.escape(q), re.IGNORECASE)
    else:
        # keyword: prefer full phrase match, else match any non-empty query term
        phrase_rx = re.compile(re.escape(q), re.IGNORECASE)
        if phrase_rx.search(text):
            rx = phrase_rx
        else:
            toks = [t for t in re.split(r"\s+", q) if t]
            if not toks:
                return {"error": "query is required"}
            rx = re.compile("|".join(re.escape(t) for t in toks), re.IGNORECASE)

    nodes = parse_canvas_outline(text, row["type"] or "")

    def _enclosing_node(line_num: int) -> Optional[dict[str, Any]]:
        for n in reversed(nodes):
            if n["start_line"] <= line_num <= n["end_line"]:
                return n
        return None

    matches: list[dict[str, Any]] = []
    total_matches = 0
    for m in rx.finditer(text):
        total_matches += 1
        if len(matches) >= lim:
            continue
        m_start, m_end = m.start(), m.end()
        line_num = text.count("\n", 0, m_start) + 1
        enc = _enclosing_node(line_num)

        if span_mode == "line":
            s_idx = max(0, (line_num - 1) - eff_sz)
            e_idx = min(len(lines), line_num + eff_sz)
            snippet = "\n".join(lines[s_idx:e_idx])
            hit: dict[str, Any] = {
                "line": line_num,
                "start_line": s_idx + 1,
                "end_line": e_idx,
                "match_text": m.group(0),
                "snippet": snippet,
                "span": "line",
                "span_size": eff_sz,
                "truncated": (s_idx > 0 or e_idx < len(lines)),
            }
        else:
            sliced = slice_match_span(text, m_start, m_end, zoom=span_mode, size=eff_sz)
            hit = {
                "line": line_num,
                "match_text": m.group(0),
                "snippet": sliced["snippet"],
                "span": sliced["zoom"],
                "span_size": sliced["span_size"],
                "full_chars": sliced["full_chars"],
                "truncated": sliced["truncated"],
            }

        if enc is not None:
            hit["node_id"] = enc["node_id"]
            hit["node_title"] = enc["title"]
        matches.append(hit)

    return {
        "ok": True,
        "canvas_id": row["id"],
        "title": row["title"],
        "query": q,
        "match_mode": mode,
        "span": span_mode,
        "span_size": eff_sz,
        "total_matches": total_matches,
        "returned_matches": len(matches),
        "matches": matches,
    }
