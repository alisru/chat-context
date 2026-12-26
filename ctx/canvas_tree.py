"""Structural Tree-Indexed Canvas Reader & Surgical Node Patcher.

Solves the brute-force full-document rewrite problem for large Canvases:
  1. get_canvas_outline(con, canvas_id) -> compact heading/symbol tree (~150 tokens)
  2. get_canvas_node(con, canvas_id, node_id) -> exact section/function text + line span + SHA-256
  3. patch_canvas_node(con, canvas_id, node_id, new_content, ...) -> surgical line-span patch
     that leaves untouched lines byte-for-byte identical, commits to SQLite, and enqueues
     a live push event (`canvas_patch_events`) for the Chrome extension's CanvasPatchBridge.
"""
from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import sqlite3
import tempfile
import time
from contextlib import contextmanager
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
    r"^\s*<(section|article|header|main|footer|nav|script|style|h1|h2|h3|div)\b([^>]*)>",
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
    in_script = False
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
            low = stripped.lower()
            if in_script:
                if "</script>" in low:
                    in_script = False
                    continue
                mj = _JS_SYMBOL_RE.match(ln)
                if mj and len(mj.group(1)) <= 6:
                    kind_kw = mj.group(2) or "const"
                    name = mj.group(3) or mj.group(4) or "anonymous"
                    kind = "js_class" if kind_kw == "class" else "js_function"
                    anchors.append((idx, kind, f"{kind_kw} {name}", 2 if len(mj.group(1)) <= 2 else 3))
                continue
            m = _HTML_BLOCK_RE.match(ln)
            if m:
                tag = m.group(1).lower()
                attrs = m.group(2) or ""
                id_m = re.search(r'id=["\']([^"\']+)["\']', attrs)
                if tag == "div" and not id_m:
                    continue
                label = f"<{tag}#{id_m.group(1)}>" if id_m else f"<{tag}>"
                lvl = 1 if tag in ("header", "main", "section", "footer", "script", "style", "h1") else 2
                anchors.append((idx, "html_block", label, lvl))
                if tag == "script" and "</script>" not in low and not re.search(r"\bsrc\s*=", attrs, re.IGNORECASE):
                    in_script = True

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
    compact: bool = True,
    limit: int = 120,
    offset: int = 0,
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
    filtered_count = len(nodes)
    off = max(0, int(offset or 0))
    lim = min(300, max(1, int(limit or 120)))
    sliced_nodes = nodes[off : off + lim]
    truncated = (off + len(sliced_nodes)) < filtered_count
    if compact:
        sliced_nodes = [
            {
                "node_id": n["node_id"],
                "title": n["title"],
                "level": n["level"],
                "start_line": n["start_line"],
                "end_line": n["end_line"],
                "sha256": n["sha256"],
            }
            for n in sliced_nodes
        ]
    out: dict[str, Any] = {
        "ok": True,
        "canvas_id": row["id"],
        "title": row["title"],
        "type": row["type"] or "markdown",
        "updated": row["updated"],
        "total_lines": len(lines),
        "total_chars": len(text),
        "doc_sha256": _sha256(text),
        "node_count": len(all_nodes),
        "filtered_count": filtered_count,
        "nodes": sliced_nodes,
    }
    if truncated:
        out["truncated"] = True
        out["next_offset"] = off + lim
    return out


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
    max_chars: int = 16000,
    offset: int = 0,
) -> dict[str, Any]:
    row = _fetch_canvas_row(con, canvas_id=canvas_id, title=title, workspace=workspace)
    if not row:
        return {"error": f"Canvas not found: {canvas_id or title}"}
    from .db import resolve_canvas_content
    text = resolve_canvas_content(row["file_path"], row["content"])
    lines = text.splitlines()
    total = len(lines)
    cap = min(40000, max(500, int(max_chars or 16000)))
    c_off = max(0, int(offset or 0))

    if start_line and start_line > 0:
        s = max(1, int(start_line))
        req_e = int(end_line) if end_line and end_line >= s else min(total, s + 79)
        e = min(total, req_e, s + 399)
        snippet_full = "\n".join(lines[s - 1 : e])
        node_hash = _sha256(snippet_full)
        snippet = snippet_full[c_off : c_off + cap]
        trunc = (c_off + len(snippet)) < len(snippet_full) or req_e > e
        if trunc and (c_off + len(snippet)) < len(snippet_full):
            snippet += f"\n...[truncated at {c_off + len(snippet)}/{len(snippet_full)} chars; pass offset={c_off + cap} to continue]..."
        res_ln: dict[str, Any] = {
            "ok": True,
            "canvas_id": row["id"],
            "title": row["title"],
            "node_id": f"lines:{s}-{e}",
            "start_line": s,
            "end_line": e,
            "sha256": node_hash,
            "content": snippet,
            "total_chars": len(snippet_full),
        }
        if trunc:
            res_ln["truncated"] = True
            if (c_off + cap) < len(snippet_full):
                res_ln["next_offset"] = c_off + cap
        return res_ln

    nodes = parse_canvas_outline(text, row["type"] or "")
    target = _resolve_node(nodes, node_id=node_id, node_title=node_title)
    if not target:
        return {
            "error": f"Node not found: {node_id or node_title}",
            "available_nodes": [{"node_id": n["node_id"], "title": n["title"]} for n in nodes[:40]],
        }
    snippet_full = "\n".join(lines[target["start_line"] - 1 : target["end_line"]])
    snippet = snippet_full[c_off : c_off + cap]
    trunc = (c_off + len(snippet)) < len(snippet_full)
    if trunc:
        snippet += f"\n...[truncated at {c_off + len(snippet)}/{len(snippet_full)} chars; pass offset={c_off + cap} to continue]..."
    res_node: dict[str, Any] = {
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
        "total_chars": len(snippet_full),
    }
    if trunc:
        res_node["truncated"] = True
        res_node["next_offset"] = c_off + cap
    return res_node


def _patch_ops_table(con) -> str:
    return f'"{_cv_schema(con)}".canvas_patch_ops'


def ensure_patch_ops_table(con) -> None:
    tbl = _patch_ops_table(con)
    con.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {tbl} (
            operation_id TEXT PRIMARY KEY,
            canvas_id TEXT NOT NULL,
            doc_sha256 TEXT NOT NULL,
            version_num INTEGER,
            patch_seq INTEGER,
            result_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """
    )


@contextmanager
def _tx_immediate(con):
    """Acquire CHATS_WRITE_LOCK and BEGIN IMMEDIATE (or nested SAVEPOINT)."""
    from .db import CHATS_WRITE_LOCK
    sp_name = f"_cc_canvas_patch_{id(con)}_{time.monotonic_ns()}"
    use_savepoint = False
    with CHATS_WRITE_LOCK:
        if con.in_transaction:
            use_savepoint = True
            con.execute(f"SAVEPOINT {sp_name}")
        else:
            delays = (0.05, 0.15, 0.35, 0.75, 1.5)
            last_err: Optional[Exception] = None
            for attempt in range(len(delays) + 1):
                try:
                    con.execute("BEGIN IMMEDIATE")
                    last_err = None
                    break
                except sqlite3.OperationalError as exc:
                    msg = str(exc).lower()
                    if "locked" not in msg and "busy" not in msg:
                        raise
                    last_err = exc
                    if attempt < len(delays):
                        time.sleep(delays[attempt])
            if last_err is not None:
                raise last_err
        try:
            yield
            if use_savepoint:
                con.execute(f"RELEASE SAVEPOINT {sp_name}")
            elif con.in_transaction:
                con.commit()
        except Exception:
            if con.in_transaction:
                if use_savepoint:
                    con.execute(f"ROLLBACK TO SAVEPOINT {sp_name}")
                    con.execute(f"RELEASE SAVEPOINT {sp_name}")
                else:
                    con.rollback()
            raise


_TOK_SPAN_RE = re.compile(r"\s+|\w+|[^\w\s]", re.UNICODE)


def _tokenize_with_spans(text: str) -> list[tuple[str, int, int]]:
    return [(m.group(0), m.start(), m.end()) for m in _TOK_SPAN_RE.finditer(text or "")]


def _line_col_span(text: str, start_char: int, end_char: int) -> tuple[int, int]:
    """Convert 0-based char offsets to 1-based inclusive (start_line, end_line)."""
    s = max(0, min(start_char, len(text)))
    e = max(s, min(end_char, len(text)))
    s_ln = text.count("\n", 0, s) + 1
    e_probe = e - 1 if (e > s and text[e - 1 : e] == "\n") else e
    e_ln = text.count("\n", 0, e_probe) + 1
    return s_ln, max(s_ln, e_ln)


def _snippet_around(text: str, start_char: int, end_char: int, radius_lines: int = 1) -> dict[str, Any]:
    norm = (text or "").replace("\r\n", "\n")
    norm_s = (text or "")[: max(0, start_char)].replace("\r\n", "\n")
    norm_e = (text or "")[: max(0, end_char)].replace("\r\n", "\n")
    lines = norm.split("\n")
    s_ln, e_ln = _line_col_span(norm, len(norm_s), len(norm_e))
    lo = max(1, s_ln - max(0, radius_lines))
    hi = min(len(lines), e_ln + max(0, radius_lines))
    return {
        "start_line": lo,
        "end_line": hi,
        "snippet": "\n".join(lines[lo - 1 : hi])[:800],
    }


def _find_anchor_matches(
    text: str,
    anchor_text: str,
    *,
    context_before: str = "",
    context_after: str = "",
    scope_start: int = 0,
    scope_end: Optional[int] = None,
) -> list[tuple[int, int]]:
    if not anchor_text:
        return []
    hi = len(text) if scope_end is None else min(len(text), scope_end)
    lo = max(0, scope_start)
    raw_hits: list[tuple[int, int]] = []
    pos = lo
    while True:
        idx = text.find(anchor_text, pos, hi)
        if idx == -1:
            break
        raw_hits.append((idx, idx + len(anchor_text)))
        pos = idx + 1
    if not raw_hits or (not context_before and not context_after):
        return raw_hits

    # Prefer strict adjacency first, then bounded window check
    strict: list[tuple[int, int]] = []
    windowed: list[tuple[int, int]] = []
    cb_pad = max(len(context_before) + 32, 64)
    ca_pad = max(len(context_after) + 32, 64)
    for s, e in raw_hits:
        ok_b_strict = (not context_before) or text[:s].endswith(context_before)
        ok_a_strict = (not context_after) or text[e:].startswith(context_after)
        if ok_b_strict and ok_a_strict:
            strict.append((s, e))
        ok_b_win = (not context_before) or (context_before in text[max(0, s - cb_pad) : s])
        ok_a_win = (not context_after) or (context_after in text[e : min(len(text), e + ca_pad)])
        if ok_b_win and ok_a_win:
            windowed.append((s, e))
    return strict if strict else windowed


def _current_version_num(con, canvas_id: str) -> int:
    schema = _cv_schema(con)
    try:
        row = con.execute(
            f'SELECT version_num FROM "{schema}".canvas_versions WHERE canvas_id = ? ORDER BY version_num DESC LIMIT 1',
            (canvas_id,),
        ).fetchone()
        return int(row[0]) if row and row[0] is not None else 0
    except sqlite3.OperationalError:
        return 0


def _find_base_version_text(
    con,
    canvas_id: str,
    *,
    base_version: int = 0,
    expected_doc_hash: str = "",
    anchor_text: str = "",
    context_before: str = "",
    context_after: str = "",
) -> tuple[str, int, str]:
    """Return (base_text, version_num, content_hash) from canvas_versions if available."""
    schema = _cv_schema(con)
    tbl = f'"{schema}".canvas_versions'
    try:
        if base_version and int(base_version) > 0:
            row = con.execute(
                f"SELECT content, version_num, content_hash FROM {tbl} WHERE canvas_id = ? AND version_num = ? LIMIT 1",
                (canvas_id, int(base_version)),
            ).fetchone()
            if row:
                return str(decompress_text(row[0]) or ""), int(row[1] or 0), str(row[2] or "")
            return "", 0, ""
        if expected_doc_hash:
            row = con.execute(
                f"SELECT content, version_num, content_hash FROM {tbl} WHERE canvas_id = ? AND content_hash = ? ORDER BY version_num DESC LIMIT 1",
                (canvas_id, str(expected_doc_hash).strip()),
            ).fetchone()
            if row:
                return str(decompress_text(row[0]) or ""), int(row[1] or 0), str(row[2] or "")
        if anchor_text:
            rows = con.execute(
                f"SELECT content, version_num, content_hash FROM {tbl} WHERE canvas_id = ? ORDER BY version_num DESC LIMIT 10",
                (canvas_id,),
            ).fetchall()
            for row in rows:
                txt = str(decompress_text(row[0]) or "")
                hits = _find_anchor_matches(
                    txt,
                    anchor_text,
                    context_before=context_before,
                    context_after=context_after,
                )
                if len(hits) == 1:
                    return txt, int(row[1] or 0), str(row[2] or "")
    except sqlite3.OperationalError:
        return "", 0, ""
    return "", 0, ""


def _line_char_offsets(lines_keepends: list[str]) -> list[int]:
    offs: list[int] = []
    acc = 0
    for ln in lines_keepends:
        offs.append(acc)
        acc += len(ln)
    offs.append(acc)
    return offs


def _rebase_anchor_via_history(
    base_text: str,
    cur_text: str,
    anchor_text: str,
    mode: str,
    *,
    context_before: str = "",
    context_after: str = "",
) -> dict[str, Any]:
    """Map a displaced anchor's positional boundary from base_text into cur_text.

    Never resurrects displaced wording as content; returns mapped (start, end)
    offsets strictly inside cur_text when the mapping is unique and deterministic.
    """
    b_hits = _find_anchor_matches(
        base_text,
        anchor_text,
        context_before=context_before,
        context_after=context_after,
    )
    if not b_hits:
        return {"ok": False, "reason": "anchor_not_in_base"}
    if len(b_hits) > 1:
        return {
            "ok": False,
            "reason": "ambiguous_anchor_in_base",
            "candidate_count": len(b_hits),
        }

    b_s, b_e = b_hits[0]
    b_lines = base_text.splitlines(keepends=True) or [base_text]
    c_lines = cur_text.splitlines(keepends=True) or [cur_text]
    b_offs = _line_char_offsets(b_lines)
    c_offs = _line_char_offsets(c_lines)

    b_ln_s = 0
    while b_ln_s + 1 < len(b_lines) and b_offs[b_ln_s + 1] <= b_s:
        b_ln_s += 1
    b_ln_e = b_ln_s
    end_probe = max(b_s, b_e - 1)
    while b_ln_e + 1 < len(b_lines) and b_offs[b_ln_e + 1] <= end_probe:
        b_ln_e += 1
    b_ln_e += 1  # exclusive

    sm_lines = difflib.SequenceMatcher(
        a=b_lines,
        b=c_lines,
        autojunk=(len(b_lines) + len(c_lines)) > 5000,
    )
    covering = [
        op for op in sm_lines.get_opcodes()
        if op[1] <= b_ln_s and b_ln_e <= op[2]
    ]
    if not covering:
        return {"ok": False, "reason": "ambiguous_anchor"}

    tag, i1, i2, j1, j2 = covering[0]
    b_span_start = b_offs[i1]
    c_span_start = c_offs[j1]
    if tag == "equal":
        delta = c_span_start - b_span_start
        cs, ce = b_s + delta, b_e + delta
        return {
            "ok": True,
            "start": cs,
            "end": ce,
            "mapped_text": cur_text[cs:ce],
            "rebase_reason": "historical_anchor_line_shifted",
        }
    if tag == "delete":
        return {"ok": False, "reason": "anchor_deleted", "hint_offset": c_span_start}
    if tag != "replace":
        return {"ok": False, "reason": "ambiguous_anchor", "hint_offset": c_span_start}

    # For replace/delete modes, never silently overwrite a modified anchor
    if mode not in ("insert_before", "insert_after"):
        return {
            "ok": False,
            "reason": "anchor_modified",
            "hint_start": c_offs[j1],
            "hint_end": c_offs[j2],
        }

    b_span = "".join(b_lines[i1:i2])
    c_span = "".join(c_lines[j1:j2])
    if (len(b_span) > 2000 and len(c_span) > 2000) or ((i2 - i1) > 8 and (j2 - j1) > 8):
        return {
            "ok": False,
            "reason": "ambiguous_anchor",
            "hint_start": c_offs[j1],
            "hint_end": c_offs[j2],
        }

    rel_s = b_s - b_span_start
    rel_e = b_e - b_span_start
    b_tok_spans = _tokenize_with_spans(b_span)
    c_tok_spans = _tokenize_with_spans(c_span)
    b_toks = [t[0] for t in b_tok_spans]
    c_toks = [t[0] for t in c_tok_spans]

    anc_idx = [k for k, (_tok, ts, te) in enumerate(b_tok_spans) if te > rel_s and ts < rel_e]
    if not anc_idx:
        return {"ok": False, "reason": "ambiguous_anchor", "hint_start": c_offs[j1], "hint_end": c_offs[j2]}
    tb1, tb2 = anc_idx[0], anc_idx[-1] + 1
    anchor_nw = [k for k in range(tb1, tb2) if not b_toks[k].isspace()]

    sm_tok = difflib.SequenceMatcher(
        a=b_toks,
        b=c_toks,
        autojunk=(len(b_toks) + len(c_toks)) > 500,
    )
    tok_ops = [op for op in sm_tok.get_opcodes() if op[1] <= tb1 and tb2 <= op[2]]
    if not tok_ops:
        return {"ok": False, "reason": "ambiguous_anchor", "hint_start": c_offs[j1], "hint_end": c_offs[j2]}

    ttag, ti1, ti2, tj1, tj2 = tok_ops[0]
    if ttag == "equal":
        cs_tok = tj1 + (tb1 - ti1)
        ce_tok = tj1 + (tb2 - ti1)
        cs = c_span_start + c_tok_spans[cs_tok][1]
        ce = c_span_start + c_tok_spans[ce_tok - 1][2]
        return {
            "ok": True,
            "start": cs,
            "end": ce,
            "mapped_text": cur_text[cs:ce],
            "rebase_reason": "historical_anchor_token_shifted",
        }
    if ttag == "delete":
        hint_pos = c_span_start + (c_tok_spans[tj1][1] if tj1 < len(c_tok_spans) else len(c_span))
        return {"ok": False, "reason": "anchor_deleted", "hint_start": hint_pos, "hint_end": hint_pos}
    if ttag != "replace":
        return {"ok": False, "reason": "ambiguous_anchor", "hint_start": c_offs[j1], "hint_end": c_offs[j2]}

    b_nw = [k for k in range(ti1, ti2) if not b_toks[k].isspace()]
    c_nw = [k for k in range(tj1, tj2) if not c_toks[k].isspace()]
    if not c_nw:
        hint_pos = c_span_start + (c_tok_spans[tj1][1] if tj1 < len(c_tok_spans) else len(c_span))
        return {"ok": False, "reason": "anchor_deleted", "hint_start": hint_pos, "hint_end": hint_pos}

    # Deterministic only when the anchor matches the whole replaced non-ws span
    # and the replacement is compact (e.g., 'supports' -> 'enables' or 'now enables').
    if anchor_nw == b_nw and len(c_nw) <= 4:
        cs = c_span_start + c_tok_spans[c_nw[0]][1]
        ce = c_span_start + c_tok_spans[c_nw[-1]][2]
        return {
            "ok": True,
            "start": cs,
            "end": ce,
            "mapped_text": cur_text[cs:ce],
            "rebase_reason": "historical_anchor_rebased",
            "displaced_anchor": anchor_text,
        }

    return {
        "ok": False,
        "reason": "ambiguous_anchor",
        "hint_start": c_span_start + c_tok_spans[c_nw[0]][1],
        "hint_end": c_span_start + c_tok_spans[c_nw[-1]][2],
    }


def _reorient_node_via_history(
    base_text: str,
    cur_text: str,
    canvas_type: str,
    *,
    node_id: str = "",
    node_title: str = "",
) -> Optional[dict[str, Any]]:
    """Re-locate an unchanged node in cur_text when unrelated edits shifted indices."""
    base_nodes = parse_canvas_outline(base_text, canvas_type)
    cur_nodes = parse_canvas_outline(cur_text, canvas_type)
    b_node = _resolve_node(base_nodes, node_id=node_id, node_title=node_title)
    if not b_node:
        return None
    # Match by exact title + exact slice sha256 (unchanged target section)
    same_both = [
        n for n in cur_nodes
        if n["title"].strip().lower() == b_node["title"].strip().lower()
        and n["sha256"] == b_node["sha256"]
    ]
    if len(same_both) == 1:
        return same_both[0]
    # Also accept unique node_id/title match when slice sha256 is unchanged
    same_hash = [n for n in cur_nodes if n["sha256"] == b_node["sha256"]]
    if len(same_hash) == 1 and node_title and b_node["title"].strip().lower() == node_title.strip().lower():
        return same_hash[0]
    return None


def _node_char_span(raw_text: str, start_line: int, end_line: int) -> tuple[int, int]:
    lines_ke = raw_text.splitlines(keepends=True)
    if not lines_ke:
        return 0, 0
    offs = _line_char_offsets(lines_ke)
    s_idx = max(0, min(start_line - 1, len(lines_ke) - 1))
    e_idx = max(s_idx + 1, min(end_line, len(lines_ke)))
    return offs[s_idx], offs[e_idx]


def patch_canvas_node(
    con,
    canvas_id: str = "",
    node_id: str = "",
    node_title: str = "",
    new_content: str = "",
    mode: str = "replace",
    expected_hash: str = "",
    expected_doc_hash: str = "",
    base_version: int = 0,
    base_text: str = "",
    anchor_text: str = "",
    context_before: str = "",
    context_after: str = "",
    operation_id: str = "",
    start_line: int = 0,
    end_line: int = 0,
    title: str = "",
    push_live: bool = True,
    workspace: Optional[str] = None,
    patches: Optional[list[dict[str, Any]]] = None,
    record_version: bool = False,
    version_note: str = "",
    editor_agent: str = "",
    editor_chat_id: str = "",
) -> dict[str, Any]:
    """Surgically patch a node, line range, text anchor, or batch inside BEGIN IMMEDIATE."""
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
                "anchor_text": anchor_text,
                "context_before": context_before,
                "context_after": context_after,
                "start_line": start_line,
                "end_line": end_line,
            }
        ]

    # Ensure canvas_versions DDL before BEGIN IMMEDIATE because it calls commit()
    if record_version:
        from .app_harness import ensure_canvas_versions_schema
        ensure_canvas_versions_schema(con)

    from .db import _is_safe_canvas_disk_path, make_canvas_db_content, resolve_canvas_content

    op_id = str(operation_id or "").strip()
    disk_target: Optional[Path] = None
    tmp_path: Optional[Path] = None
    fp_str = ""
    res: dict[str, Any] = {}

    with _tx_immediate(con):
        row = _fetch_canvas_row(con, canvas_id=canvas_id, title=title, workspace=workspace)
        if not row:
            return {"error": f"Canvas not found: {canvas_id or title}"}

        cid = str(row["id"])
        if op_id:
            ensure_patch_ops_table(con)
            op_tbl = _patch_ops_table(con)
            prev_op = con.execute(
                f"SELECT canvas_id, result_json FROM {op_tbl} WHERE operation_id = ? LIMIT 1",
                (op_id,),
            ).fetchone()
            if prev_op is not None:
                if str(prev_op[0]) != cid:
                    return {
                        "ok": False,
                        "error": f"operation_id '{op_id}' already used for a different canvas ({prev_op[0]}).",
                        "conflict": True,
                        "reason": "operation_id_conflict",
                    }
                replay = json.loads(str(prev_op[1]))
                replay["idempotent_replay"] = True
                return replay

        orig_text = resolve_canvas_content(row["file_path"], row["content"])
        orig_doc_hash = _sha256(orig_text)
        cur_vnum = _current_version_num(con, cid)
        eol = "\r\n" if ("\r\n" in orig_text) else "\n"
        raw_text = orig_text
        orig_total = len(orig_text.splitlines())
        applied: list[dict[str, Any]] = []
        rebase_notes: list[dict[str, Any]] = []

        exp_doc = str(expected_doc_hash or "").strip()
        resolved_base_text = str(base_text or "")
        resolved_base_ver = int(base_version or 0)
        doc_drifted = bool(exp_doc and exp_doc != orig_doc_hash)

        def _get_base_for(p_anchor: str = "", p_cb: str = "", p_ca: str = "") -> tuple[str, int]:
            nonlocal resolved_base_text, resolved_base_ver
            if resolved_base_text:
                return resolved_base_text, resolved_base_ver
            bt, bv, _bh = _find_base_version_text(
                con,
                cid,
                base_version=resolved_base_ver,
                expected_doc_hash=exp_doc,
                anchor_text=p_anchor,
                context_before=p_cb,
                context_after=p_ca,
            )
            if bt:
                resolved_base_text = bt
                resolved_base_ver = bv
            return bt, bv

        def _conflict_err(msg: str, reason: str, **extra: Any) -> dict[str, Any]:
            out: dict[str, Any] = {
                "ok": False,
                "error": msg,
                "conflict": True,
                "reason": reason,
                "doc_sha256": orig_doc_hash,
                "current_version_num": cur_vnum,
            }
            out.update(extra)
            return out

        # Preserve descending line-range batch ordering when all patches are pure line ranges
        ordered_patches: list[tuple[int, dict[str, Any]]] = list(enumerate(patch_list))
        if len(ordered_patches) > 1 and all(
            isinstance(p, dict)
            and int(p.get("start_line") or 0) > 0
            and not str(p.get("anchor_text") or "")
            for _, p in ordered_patches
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
            p_content = "" if p.get("new_content") is None else str(p.get("new_content"))
            p_hash = str(p.get("expected_hash") or "").strip()
            p_anchor = "" if p.get("anchor_text") is None else str(p.get("anchor_text"))
            p_cb = "" if p.get("context_before") is None else str(p.get("context_before"))
            p_ca = "" if p.get("context_after") is None else str(p.get("context_after"))
            p_start = int(p.get("start_line") or 0)
            p_end = int(p.get("end_line") or 0)

            # ---- Path A: Substring / Historical-Anchor Patch ----
            if p_anchor:
                eff_anchor = p_anchor.replace("\n", "\r\n") if (eol == "\r\n" and "\r\n" not in p_anchor and "\n" in p_anchor) else p_anchor
                eff_cb = p_cb.replace("\n", "\r\n") if (eol == "\r\n" and "\r\n" not in p_cb and "\n" in p_cb) else p_cb
                eff_ca = p_ca.replace("\n", "\r\n") if (eol == "\r\n" and "\r\n" not in p_ca and "\n" in p_ca) else p_ca
                eff_content = p_content.replace("\n", "\r\n") if (eol == "\r\n" and "\r\n" not in p_content and "\n" in p_content) else p_content

                scope_s, scope_e = 0, len(raw_text)
                scope_node_id = "anchor"
                if p_start > 0:
                    lines_now = raw_text.splitlines()
                    s_ln = max(1, p_start)
                    e_ln = min(len(lines_now), p_end if p_end >= s_ln else s_ln)
                    if lines_now:
                        scope_s, scope_e = _node_char_span(raw_text, s_ln, e_ln)
                    scope_node_id = f"lines:{s_ln}-{e_ln}"
                elif p_nid or p_nttl:
                    cur_nodes = parse_canvas_outline(raw_text, row["type"] or "")
                    tgt = _resolve_node(cur_nodes, node_id=p_nid, node_title=p_nttl)
                    if tgt:
                        scope_s, scope_e = _node_char_span(raw_text, tgt["start_line"], tgt["end_line"])
                        scope_node_id = tgt["node_id"]
                        if p_hash:
                            cur_slice = "\n".join(raw_text.splitlines()[tgt["start_line"] - 1 : tgt["end_line"]])
                            actual_h = _sha256(cur_slice)
                            if actual_h != p_hash and not doc_drifted and not resolved_base_text and not resolved_base_ver:
                                return _conflict_err(
                                    f"Patch {idx}: Hash mismatch on {tgt['node_id']}: expected {p_hash}, actual {actual_h}. Re-read node before patching.",
                                    "hash_mismatch",
                                    actual_hash=actual_h,
                                    conflict_node=tgt["node_id"],
                                    conflict_snippet=_snippet_around(raw_text, scope_s, scope_e, radius_lines=0),
                                )

                hits = _find_anchor_matches(
                    raw_text,
                    eff_anchor,
                    context_before=eff_cb,
                    context_after=eff_ca,
                    scope_start=scope_s,
                    scope_end=scope_e,
                )
                # If scoped search missed, check unscoped only when we have no strict slice hash
                if not hits and (scope_s > 0 or scope_e < len(raw_text)) and not p_hash:
                    hits = _find_anchor_matches(
                        raw_text,
                        eff_anchor,
                        context_before=eff_cb,
                        context_after=eff_ca,
                    )

                if len(hits) > 1:
                    cands = [_snippet_around(raw_text, hs, he, radius_lines=0) for hs, he in hits[:5]]
                    return _conflict_err(
                        f"Patch {idx}: Ambiguous anchor ({len(hits)} matches). Supply context_before/context_after or narrow node scope.",
                        "ambiguous_anchor",
                        candidate_count=len(hits),
                        candidates=cands,
                    )

                mapped_s: int
                mapped_e: int
                if len(hits) == 1:
                    mapped_s, mapped_e = hits[0]
                    if doc_drifted:
                        rebase_notes.append({
                            "index": idx,
                            "rebase_reason": "anchor_survived_drift",
                            "base_version": resolved_base_ver,
                        })
                else:
                    # Historical-anchor ("ghost text") rebasing against base text / canvas_versions
                    b_txt, b_ver = _get_base_for(eff_anchor, eff_cb, eff_ca)
                    if not b_txt:
                        return _conflict_err(
                            f"Patch {idx}: Anchor not found in current canvas and no matching base version was available for rebasing.",
                            "anchor_not_found",
                        )
                    b_eff_txt = b_txt.replace("\r\n", "\n") if (eol == "\n" and "\r\n" in b_txt) else b_txt
                    reb = _rebase_anchor_via_history(
                        b_eff_txt,
                        raw_text,
                        eff_anchor,
                        p_mode,
                        context_before=eff_cb,
                        context_after=eff_ca,
                    )
                    if not reb.get("ok"):
                        hs = int(reb.get("hint_start", reb.get("hint_offset", 0)) or 0)
                        he = int(reb.get("hint_end", hs) or hs)
                        return _conflict_err(
                            f"Patch {idx}: Hash mismatch / anchor rebase conflict ({reb.get('reason')}). Manual resolution required.",
                            str(reb.get("reason") or "ambiguous_anchor"),
                            base_version=b_ver,
                            candidate_count=reb.get("candidate_count"),
                            conflict_snippet=_snippet_around(raw_text, hs, he, radius_lines=1) if raw_text else None,
                        )
                    mapped_s = int(reb["start"])
                    mapped_e = int(reb["end"])
                    rebase_notes.append({
                        "index": idx,
                        "rebase_reason": reb["rebase_reason"],
                        "base_version": b_ver,
                        "displaced_anchor": eff_anchor[:80],
                        "mapped_text": str(reb.get("mapped_text") or "")[:80],
                    })

                s_ln, e_ln = _line_col_span(raw_text, mapped_s, mapped_e)
                if p_mode == "replace":
                    raw_text = raw_text[:mapped_s] + eff_content + raw_text[mapped_e:]
                elif p_mode == "insert_after":
                    raw_text = raw_text[:mapped_e] + eff_content + raw_text[mapped_e:]
                elif p_mode == "insert_before":
                    raw_text = raw_text[:mapped_s] + eff_content + raw_text[mapped_s:]
                else:  # delete
                    raw_text = raw_text[:mapped_s] + raw_text[mapped_e:]

                applied.append({
                    "index": idx,
                    "node_id": scope_node_id,
                    "node_title": p_nttl,
                    "mode": p_mode,
                    "old_line_span": [s_ln, e_ln],
                })
                continue

            # ---- Path B: Node / Line-Range Patch ----
            trailing_nl = raw_text.endswith("\n")
            lines = raw_text.splitlines()
            total = len(lines)

            if p_start and p_start > 0:
                s = max(1, p_start)
                if total > 0 and s > total:
                    return {"error": f"Patch {idx}: start_line ({s}) exceeds total lines ({total})"}
                e = min(total, p_end if p_end and p_end >= s else s)
                target_id = f"lines:{s}-{e}"
                current_slice = "\n".join(lines[s - 1 : e])
                if doc_drifted and not p_hash:
                    b_txt, b_ver = _get_base_for()
                    if b_txt:
                        b_lines = b_txt.splitlines()
                        if s <= len(b_lines):
                            b_slice = "\n".join(b_lines[s - 1 : min(len(b_lines), e)])
                            if _sha256(b_slice) != _sha256(current_slice):
                                cs, ce = _node_char_span(raw_text, s, e)
                                return _conflict_err(
                                    f"Patch {idx}: Hash mismatch on {target_id}: document drifted (expected doc {exp_doc}, actual {orig_doc_hash}) and target lines changed.",
                                    "hash_mismatch",
                                    actual_hash=_sha256(current_slice),
                                    base_version=b_ver,
                                    conflict_node=target_id,
                                    conflict_snippet=_snippet_around(raw_text, cs, ce, radius_lines=1),
                                )
                            rebase_notes.append({"index": idx, "rebase_reason": "unrelated_section_changed", "base_version": b_ver})
                    else:
                        return _conflict_err(
                            f"Patch {idx}: Hash mismatch: expected doc {exp_doc}, actual {orig_doc_hash}.",
                            "hash_mismatch",
                            actual_hash=_sha256(current_slice),
                            conflict_node=target_id,
                        )
            else:
                nodes = parse_canvas_outline(raw_text, row["type"] or "")
                target = _resolve_node(nodes, node_id=p_nid, node_title=p_nttl)
                reoriented = False
                b_ver_used = 0
                if doc_drifted and not p_hash:
                    b_txt, b_ver = _get_base_for()
                    b_ver_used = b_ver
                    if b_txt:
                        re_tgt = _reorient_node_via_history(
                            b_txt,
                            raw_text,
                            row["type"] or "",
                            node_id=p_nid,
                            node_title=p_nttl,
                        )
                        if re_tgt is not None:
                            target = re_tgt
                            reoriented = True
                        else:
                            if target:
                                cs, ce = _node_char_span(raw_text, target["start_line"], target["end_line"])
                                snap = _snippet_around(raw_text, cs, ce, radius_lines=0)
                            else:
                                snap = None
                            return _conflict_err(
                                f"Patch {idx}: Hash mismatch on {p_nid or p_nttl}: document drifted (expected doc {exp_doc}, actual {orig_doc_hash}) and target section changed or became ambiguous.",
                                "hash_mismatch",
                                base_version=b_ver,
                                conflict_node=target["node_id"] if target else (p_nid or p_nttl),
                                conflict_snippet=snap,
                            )
                    else:
                        return _conflict_err(
                            f"Patch {idx}: Hash mismatch: expected doc {exp_doc}, actual {orig_doc_hash}.",
                            "hash_mismatch",
                            conflict_node=target["node_id"] if target else (p_nid or p_nttl),
                        )

                if not target:
                    return {
                        "error": f"Patch {idx}: Node not found: {p_nid or p_nttl}",
                        "available_nodes": [{"node_id": n["node_id"], "title": n["title"]} for n in nodes[:40]],
                    }
                s = target["start_line"]
                e = target["end_line"]
                target_id = target["node_id"]
                current_slice = "\n".join(lines[s - 1 : e])
                if reoriented:
                    rebase_notes.append({
                        "index": idx,
                        "rebase_reason": "unrelated_section_changed",
                        "base_version": b_ver_used,
                        "resolved_node_id": target_id,
                    })

            if p_hash:
                actual_hash = _sha256(current_slice)
                if actual_hash != p_hash:
                    cs, ce = _node_char_span(raw_text, s, e) if raw_text else (0, 0)
                    return _conflict_err(
                        f"Patch {idx}: Hash mismatch on {target_id}: expected {p_hash}, actual {actual_hash}. Re-read node before patching.",
                        "hash_mismatch",
                        actual_hash=actual_hash,
                        conflict_node=target_id,
                        conflict_span=[s, e],
                        conflict_snippet=_snippet_around(raw_text, cs, ce, radius_lines=0) if raw_text else None,
                    )

            replacement_lines = p_content.splitlines()
            if p_mode == "replace":
                lines = lines[: s - 1] + replacement_lines + lines[e:]
            elif p_mode == "insert_after":
                lines = lines[:e] + replacement_lines + lines[e:]
            elif p_mode == "insert_before":
                lines = lines[: s - 1] + replacement_lines + lines[s - 1 :]
            else:  # delete
                lines = lines[: s - 1] + lines[e:]

            raw_text = eol.join(lines) + (eol if trailing_nl and lines else "")
            applied.append({
                "index": idx,
                "node_id": target_id,
                "node_title": p_nttl,
                "mode": p_mode,
                "old_line_span": [s, e],
            })

        assembled = raw_text
        now = _now_iso()
        doc_hash = _sha256(assembled)

        # Stage disk file first; os.replace runs ONLY AFTER SQLite commits so a rollback
        # never leaves the visible disk file ahead of the database.
        fp_str = str(row["file_path"] or "").strip()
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
            (stored_content, now, cid),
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
                (cid, row["title"], assembled, ev_node, ev_mode, doc_hash, now),
            )
            event_seq = cur.lastrowid
            con.execute(
                f"DELETE FROM {pe_tbl} WHERE seq NOT IN (SELECT seq FROM {pe_tbl} ORDER BY seq DESC LIMIT 100)"
            )

        vnum_out: Optional[int] = None
        if record_version:
            from .app_harness import record_canvas_version
            eff_note = version_note or (
                f"{len(applied)} patches" if len(applied) > 1 else (str(last_op.get("node_title") or "").strip()[:80] or "edited")
            )
            vnum_out = record_canvas_version(
                con,
                canvas_id=cid,
                title=str(row["title"] or cid),
                content=assembled,
                note=eff_note,
                content_hash=doc_hash,
                editor_agent=editor_agent,
                editor_chat_id=editor_chat_id,
                commit=False,
            )

        res = {
            "ok": True,
            "canvas_id": cid,
            "title": row["title"],
            "patched_node_id": last_op["node_id"],
            "mode": "batch" if len(applied) > 1 else last_op["mode"],
            "old_line_span": last_op["old_line_span"],
            "old_total_lines": orig_total,
            "new_total_lines": len(assembled.splitlines()),
            "doc_sha256": doc_hash,
            "pushed_live": bool(push_live),
            "patch_seq": event_seq,
            "updated": now,
        }
        if vnum_out is not None:
            res["version_num"] = vnum_out
        if len(applied) > 1:
            res["patches_applied"] = len(applied)
            res["applied"] = applied
        if rebase_notes:
            res["rebased"] = True
            res["rebase_info"] = rebase_notes
        if op_id:
            ensure_patch_ops_table(con)
            op_tbl = _patch_ops_table(con)
            con.execute(
                f"""
                INSERT INTO {op_tbl} (operation_id, canvas_id, doc_sha256, version_num, patch_seq, result_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (op_id, cid, doc_hash, vnum_out, event_seq, json.dumps(res), now),
            )

    # DB transaction committed — now publish the staged disk file atomically
    if disk_target is not None and tmp_path is not None:
        try:
            os.replace(tmp_path, disk_target)
        except OSError as exc:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            res["warning"] = f"Database committed, but failed to update disk file '{fp_str}': {exc}"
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
            snippet_raw = "\n".join(lines[s_idx:e_idx])
            snippet_capped = len(snippet_raw) > 800
            snippet = snippet_raw[:800] + ("..." if snippet_capped else "")
            hit: dict[str, Any] = {
                "line": line_num,
                "start_line": s_idx + 1,
                "end_line": e_idx,
                "match_text": m.group(0),
                "snippet": snippet,
                "span": "line",
                "span_size": eff_sz,
                "truncated": (s_idx > 0 or e_idx < len(lines) or snippet_capped),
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
