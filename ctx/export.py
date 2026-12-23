"""Export Suite for Chat Context: single chat and bulk export in Markdown, JSON, HTML, TXT, and ZIP formats."""
import argparse
import datetime
import html
import io
import json
import re
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional

from .db import DATA_ROOT, ROOT, connect, resolve_canvas_content

try:
    from .storage_codec import decompress_text
except Exception:  # pragma: no cover
    def decompress_text(val: Any) -> str:
        if val is None:
            return ""
        if isinstance(val, (bytes, bytearray, memoryview)):
            return bytes(val).decode("utf-8", errors="replace")
        return str(val)


_WIN_RESERVED_NAMES = frozenset({
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
})


def sanitize_filename(name: str, max_len: int = 80) -> str:
    """Sanitize string for safe filenames across OSes."""
    s = re.sub(r'[\x00-\x1f\\/*?:"<>|]', '_', str(name or '')).strip()
    s = re.sub(r'\s+', ' ', s)
    s = s.strip('. ')
    s = s[:max_len].strip('. ')
    if not s or s.upper() in _WIN_RESERVED_NAMES or s.split(".", 1)[0].strip().upper() in _WIN_RESERVED_NAMES:
        return f"_{s}" if s else "untitled"
    return s


_CANVAS_TYPE_EXT: Dict[str, str] = {
    "markdown": "md", "md": "md", "document": "md", "doc": "md",
    "html": "html", "htm": "html", "web": "html", "artifact": "html",
    "react": "jsx", "jsx": "jsx", "tsx": "tsx",
    "javascript": "js", "js": "js",
    "typescript": "ts", "ts": "ts",
    "python": "py", "py": "py",
    "css": "css", "scss": "scss",
    "json": "json", "yaml": "yaml", "yml": "yaml",
    "sql": "sql", "svg": "svg", "xml": "xml",
    "mermaid": "mmd", "mmd": "mmd",
    "text": "txt", "txt": "txt", "plain": "txt", "code": "txt",
}


def _canvas_extension(cv: Dict[str, Any]) -> str:
    raw_type = str(cv.get("type") or "markdown").strip().lower()
    if raw_type in _CANVAS_TYPE_EXT:
        return _CANVAS_TYPE_EXT[raw_type]
    fpath = str(cv.get("file_path") or "").strip()
    if fpath:
        suf = Path(fpath).suffix.lstrip(".").lower()
        if suf and suf.isalnum() and len(suf) <= 8:
            return suf
    return "md"


def _unique_chat_relpath(
    chat: Dict[str, Any],
    ext: str,
    group_by_topic: bool,
    seen_paths: set,
    topic_max_len: int = 50,
    title_max_len: int = 60,
) -> Path:
    topic_folder = sanitize_filename(chat.get("topic_name") or "Unsorted", max_len=topic_max_len) if group_by_topic else ""
    cid = str(chat.get("id") or "unknown")
    safe_cid = re.sub(r"[^A-Za-z0-9_-]", "_", cid).strip("_") or "unknown"
    uid_suffix = safe_cid[-8:] if len(safe_cid) >= 8 else safe_cid
    base_filename = sanitize_filename(chat.get("title") or cid, max_len=title_max_len)
    stem = f"{base_filename}_{uid_suffix}"
    rel = Path(topic_folder) / f"{stem}.{ext}" if topic_folder else Path(f"{stem}.{ext}")
    counter = 2
    while rel.as_posix().lower() in seen_paths:
        rel = (
            Path(topic_folder) / f"{stem}_{counter}.{ext}"
            if topic_folder
            else Path(f"{stem}_{counter}.{ext}")
        )
        counter += 1
    seen_paths.add(rel.as_posix().lower())
    return rel


def format_timestamp(ts: Optional[str]) -> str:
    if not ts:
        return ""
    s = str(ts).strip()
    if not s:
        return ""
    try:
        dt = datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt.strftime("%Y-%m-%d %H:%M")
    except Exception:
        return s.replace("T", " ").split(".")[0]


def chat_to_markdown(chat: Dict[str, Any]) -> str:
    """Convert chat object to high-fidelity Markdown with frontmatter."""
    cid = chat.get("id", "")
    title = chat.get("title") or "Untitled Chat"
    source = chat.get("source") or "gemini"
    url = chat.get("url") or ""
    topic = chat.get("topic_name") or "Unsorted"
    started = chat.get("started") or ""
    updated = chat.get("updated") or ""
    messages = chat.get("messages") or []
    canvases = chat.get("canvases") or []

    safe_url = url if re.match(r"^https?://", str(url or ""), re.I) else ""
    exported_at = datetime.datetime.now(datetime.timezone.utc).isoformat()
    frontmatter = (
        "---\n"
        f"id: {json.dumps(str(cid), ensure_ascii=False)}\n"
        f"title: {json.dumps(str(title), ensure_ascii=False)}\n"
        f"source: {json.dumps(str(source), ensure_ascii=False)}\n"
        f"url: {json.dumps(str(safe_url), ensure_ascii=False)}\n"
        f"topic: {json.dumps(str(topic), ensure_ascii=False)}\n"
        f"started: {json.dumps(str(started), ensure_ascii=False)}\n"
        f"updated: {json.dumps(str(updated), ensure_ascii=False)}\n"
        f"messages_count: {len(messages)}\n"
        f"canvases_count: {len(canvases)}\n"
        f"exported_at: {json.dumps(exported_at, ensure_ascii=False)}\n"
        "---\n\n"
        f"# {title}\n\n"
        f"- **Source:** {source.capitalize()}\n"
        f"- **Topic:** {topic}\n"
        f"- **Original URL:** {f'[{safe_url}]({safe_url})' if safe_url else 'N/A'}\n"
        f"- **Started:** {format_timestamp(started)}\n"
        f"- **Updated:** {format_timestamp(updated)}\n"
        f"- **Messages:** {len(messages)}\n\n"
    )
    if canvases:
        frontmatter += "## Attached Canvases\n\n"
        for cv in canvases:
            c_title = cv.get("title") or "Untitled Canvas"
            c_type = cv.get("type") or "markdown"
            frontmatter += f"- **Canvas: {c_title}** ({c_type})\n"
        frontmatter += "\n---\n\n"
    else:
        frontmatter += "---\n\n"

    blocks = []
    for m in messages:
        role = (m.get("role") or "assistant").capitalize()
        ts = format_timestamp(m.get("ts"))
        header = f"### {role}" + (f" ({ts})" if ts else "")
        text = decompress_text(m.get("text")).strip()
        blocks.append(f"{header}\n\n{text}")

    body = "\n\n---\n\n".join(blocks)
    return frontmatter + body + "\n"


def chat_to_txt(chat: Dict[str, Any]) -> str:
    """Convert chat object to clean plain text."""
    title = chat.get("title") or "Untitled Chat"
    source = chat.get("source") or "gemini"
    url = chat.get("url") or ""
    topic = chat.get("topic_name") or "Unsorted"
    started = chat.get("started") or ""
    updated = chat.get("updated") or ""
    messages = chat.get("messages") or []

    out = [
        "=" * 70,
        f"TITLE: {title}",
        f"SOURCE: {source.upper()} | TOPIC: {topic}",
        f"URL: {url}",
        f"TIMESTAMPS: Started: {started} | Updated: {updated}",
        f"MESSAGES: {len(messages)}",
        "=" * 70,
        ""
    ]

    for m in messages:
        role = (m.get("role") or "assistant").upper()
        ts = format_timestamp(m.get("ts"))
        out.append(f"[{role}]" + (f" ({ts})" if ts else ""))
        out.append("-" * 40)
        out.append(decompress_text(m.get("text")).strip())
        out.append("")
        out.append("")

    return "\n".join(out)


def chat_to_html(chat: Dict[str, Any]) -> str:
    """Convert chat object to a beautiful, standalone dark-mode HTML document."""
    title = html.escape(chat.get("title") or "Untitled Chat")
    source = html.escape((chat.get("source") or "gemini").capitalize())
    url = chat.get("url") or ""
    topic = html.escape(chat.get("topic_name") or "Unsorted")
    started = format_timestamp(chat.get("started"))
    updated = format_timestamp(chat.get("updated"))
    messages = chat.get("messages") or []
    canvases = chat.get("canvases") or []

    msgs_html = []
    for m in messages:
        role = (m.get("role") or "assistant").lower()
        safe_role = re.sub(r"[^a-z0-9_-]", "", role) or "assistant"
        role_label = html.escape("You" if role == "user" else ("Assistant" if role == "assistant" else role.capitalize()))
        ts = format_timestamp(m.get("ts"))
        raw_text = decompress_text(m.get("text"))
        escaped_text = html.escape(raw_text)

        # Highlight code blocks
        escaped_text = re.sub(
            r'```([a-zA-Z0-9_-]*)\r?\n(.*?)```',
            lambda m_cb: f'<pre class="code-block"><code class="lang-{m_cb.group(1) or "plaintext"}">{m_cb.group(2)}</code></pre>',
            escaped_text,
            flags=re.DOTALL
        )

        msgs_html.append(f"""
        <div class="message-card {safe_role}">
          <div class="message-meta">
            <span class="role-badge {safe_role}">{role_label}</span>
            {f'<span class="timestamp">{html.escape(ts)}</span>' if ts else ''}
          </div>
          <div class="message-body">{escaped_text}</div>
        </div>
        """)

    canvases_html = ""
    if canvases:
        cv_items = []
        for cv in canvases:
            c_title = html.escape(cv.get("title") or "Untitled Canvas")
            c_type = html.escape(cv.get("type") or "markdown")
            c_content = html.escape(decompress_text(cv.get("content")))
            cv_items.append(f"""
            <details class="canvas-item">
              <summary><strong>{c_title}</strong> <span class="badge">{c_type}</span></summary>
              <pre class="canvas-content"><code>{c_content}</code></pre>
            </details>
            """)
        canvases_html = f"""
        <section class="canvases-section">
          <h3>Attached Canvases ({len(canvases)})</h3>
          {"".join(cv_items)}
        </section>
        """

    safe_url = url if re.match(r"^https?://", url or "", re.I) else ""
    url_html = f'<p><a href="{html.escape(safe_url)}" target="_blank" rel="noreferrer" class="web-link">🔗 Open Original Conversation</a></p>' if safe_url else ''

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{title} — Chat Context Export</title>
<style>
  :root {{
    --bg: #0d1117;
    --card-bg: #161b22;
    --border: #30363d;
    --text: #e6edf3;
    --dim: #8b949e;
    --user-bg: #1f293d;
    --user-border: #38bdf8;
    --assistant-bg: #161b22;
    --assistant-border: #30363d;
    --acc: #38bdf8;
  }}
  body {{
    background: var(--bg);
    color: var(--text);
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
    margin: 0;
    padding: 24px 16px;
    line-height: 1.6;
    display: flex;
    justify-content: center;
  }}
  .container {{
    max-width: 860px;
    width: 100%;
  }}
  header {{
    border-bottom: 1px solid var(--border);
    padding-bottom: 20px;
    margin-bottom: 24px;
  }}
  h1 {{
    margin: 0 0 10px 0;
    font-size: 24px;
    color: #f0f6fc;
  }}
  .meta-bar {{
    display: flex;
    gap: 16px;
    flex-wrap: wrap;
    font-size: 13px;
    color: var(--dim);
  }}
  .web-link {{
    color: var(--acc);
    text-decoration: none;
    font-size: 13px;
  }}
  .web-link:hover {{ text-decoration: underline; }}
  .canvases-section {{
    background: #111620;
    border: 1px solid #1e293b;
    border-radius: 8px;
    padding: 16px;
    margin-bottom: 24px;
  }}
  .canvases-section h3 {{ margin-top: 0; font-size: 16px; }}
  .canvas-item {{ margin-bottom: 10px; cursor: pointer; }}
  .canvas-content {{
    background: #090d13;
    padding: 12px;
    border-radius: 6px;
    overflow-x: auto;
    font-size: 12px;
    white-space: pre-wrap;
  }}
  .message-card {{
    border-radius: 8px;
    padding: 16px 20px;
    margin-bottom: 18px;
    border: 1px solid var(--border);
    background: var(--card-bg);
  }}
  .message-card.user {{
    background: var(--user-bg);
    border-color: #2e4466;
  }}
  .message-meta {{
    display: flex;
    justify-content: space-between;
    align-items: center;
    margin-bottom: 10px;
  }}
  .role-badge {{
    font-size: 11px;
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.5px;
    padding: 2px 8px;
    border-radius: 4px;
  }}
  .role-badge.user {{ background: #0369a1; color: #f0f9ff; }}
  .role-badge.assistant {{ background: #232d3d; color: #94a3b8; }}
  .timestamp {{ font-size: 11px; color: var(--dim); }}
  .message-body {{
    font-size: 14.5px;
    white-space: pre-wrap;
    word-break: break-word;
  }}
  pre.code-block {{
    background: #090d13;
    border: 1px solid #21262d;
    border-radius: 6px;
    padding: 12px;
    overflow-x: auto;
    font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
    font-size: 13px;
  }}
  @media print {{
    body {{ background: #fff; color: #000; }}
    .message-card {{ border: 1px solid #ccc; background: #fafafa; page-break-inside: avoid; }}
    .message-card.user {{ background: #f0f4f8; }}
    pre.code-block {{ background: #eee; border: 1px solid #ccc; }}
  }}
</style>
</head>
<body>
<div class="container">
  <header>
    <h1>{title}</h1>
    <div class="meta-bar">
      <span><strong>Source:</strong> {source}</span>
      <span><strong>Topic:</strong> {topic}</span>
      {f'<span><strong>Started:</strong> {html.escape(started)}</span>' if started else ''}
      {f'<span><strong>Updated:</strong> {html.escape(updated)}</span>' if updated else ''}
      <span><strong>Turns:</strong> {len(messages)}</span>
    </div>
    {url_html}
  </header>
  {canvases_html}
  <main>
    {"".join(msgs_html)}
  </main>
</div>
</body>
</html>
"""


def fetch_full_chat(con, chat_id: str) -> Optional[Dict[str, Any]]:
    """Fetch complete chat record with topic name, messages, and canvases."""
    row = con.execute(
        """SELECT c.id, c.title, c.source, c.started, c.updated, c.url, c.topic_id,
                  t.name as topic_name
           FROM chats c
           LEFT JOIN topics t ON c.topic_id = t.id
           WHERE c.id = ?""",
        (chat_id,)
    ).fetchone()

    if not row:
        return None

    c = dict(row)
    msgs = []
    for r in con.execute(
        "SELECT idx, role, ts, text FROM messages WHERE chat_id=? ORDER BY idx", (chat_id,)
    ).fetchall():
        md = dict(r)
        md["text"] = decompress_text(md.get("text"))
        msgs.append(md)
    c["messages"] = msgs

    cvs = []
    for r in con.execute(
        "SELECT id, title, type, file_path, updated, content FROM canvases WHERE chat_id=? ORDER BY updated DESC",
        (chat_id,)
    ).fetchall():
        cvd = dict(r)
        cvd["content"] = resolve_canvas_content(cvd.get("file_path"), decompress_text(cvd.get("content")))
        cvs.append(cvd)
    c["canvases"] = cvs
    return c


def fetch_all_chats(con, chat_ids: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    """Fetch multiple full chat records (or all chats if chat_ids is None)."""
    if chat_ids:
        rows = []
        if len(chat_ids) <= 900:
            placeholders = ",".join("?" for _ in chat_ids)
            rows = con.execute(
                f"""SELECT c.id, c.title, c.source, c.started, c.updated, c.url, c.topic_id,
                           t.name as topic_name
                    FROM chats c
                    LEFT JOIN topics t ON c.topic_id = t.id
                    WHERE c.id IN ({placeholders})
                    ORDER BY COALESCE(c.updated, datetime(c.src_mtime, 'unixepoch'), c.started) DESC""",
                tuple(chat_ids)
            ).fetchall()
        else:
            for off in range(0, len(chat_ids), 900):
                batch = chat_ids[off : off + 900]
                placeholders = ",".join("?" for _ in batch)
                rows.extend(
                    con.execute(
                        f"""SELECT c.id, c.title, c.source, c.started, c.updated, c.src_mtime, c.url, c.topic_id,
                                   t.name as topic_name
                            FROM chats c
                            LEFT JOIN topics t ON c.topic_id = t.id
                            WHERE c.id IN ({placeholders})""",
                        tuple(batch)
                    ).fetchall()
                )
            def _row_sort_ts(r) -> str:
                if r["updated"]:
                    return str(r["updated"])
                if r["src_mtime"] is not None:
                    try:
                        return datetime.datetime.fromtimestamp(float(r["src_mtime"]), tz=datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
                    except (TypeError, ValueError, OSError):
                        pass
                return str(r["started"] or "")
            rows.sort(key=_row_sort_ts, reverse=True)
    else:
        rows = con.execute(
            """SELECT c.id, c.title, c.source, c.started, c.updated, c.url, c.topic_id,
                      t.name as topic_name
               FROM chats c
               LEFT JOIN topics t ON c.topic_id = t.id
               ORDER BY COALESCE(c.updated, datetime(c.src_mtime, 'unixepoch'), c.started) DESC"""
        ).fetchall()

    result = [dict(r) for r in rows]
    if not result:
        return result

    all_cids = [c["id"] for c in result]
    msgs_by_cid: Dict[str, List[Dict[str, Any]]] = {cid: [] for cid in all_cids}
    cvs_by_cid: Dict[str, List[Dict[str, Any]]] = {cid: [] for cid in all_cids}

    for off in range(0, len(all_cids), 900):
        batch = all_cids[off : off + 900]
        ph = ",".join("?" for _ in batch)
        for m in con.execute(
            f"SELECT chat_id, idx, role, ts, text FROM messages WHERE chat_id IN ({ph}) ORDER BY chat_id, idx",
            tuple(batch),
        ).fetchall():
            md = dict(m)
            cid_m = md.pop("chat_id")
            md["text"] = decompress_text(md.get("text"))
            if cid_m in msgs_by_cid:
                msgs_by_cid[cid_m].append(md)

        for cv in con.execute(
            f"SELECT chat_id, id, title, type, file_path, updated, content FROM canvases WHERE chat_id IN ({ph}) ORDER BY chat_id, updated DESC",
            tuple(batch),
        ).fetchall():
            cvd = dict(cv)
            cid_cv = cvd.pop("chat_id")
            cvd["content"] = resolve_canvas_content(cvd.get("file_path"), decompress_text(cvd.get("content")))
            if cid_cv in cvs_by_cid:
                cvs_by_cid[cid_cv].append(cvd)

    for c in result:
        cid = c["id"]
        c["messages"] = msgs_by_cid[cid]
        c["canvases"] = cvs_by_cid[cid]
    return result


def export_chats_to_zip(
    chats: List[Dict[str, Any]],
    format_type: str = "markdown",
    group_by_topic: bool = True,
    out_path: Optional[Path] = None,
) -> bytes:
    """Pack chats into a ZIP archive (streamed to out_path or SpooledTemporaryFile)."""
    target_path = Path(out_path) if out_path is not None else None
    if target_path is not None:
        target_path.parent.mkdir(parents=True, exist_ok=True)
        buf = target_path.open("wb")
    else:
        buf = tempfile.SpooledTemporaryFile(max_size=16 * 1024 * 1024)
    seen_paths = set()
    try:
      with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        manifest_entries = []
        ext = "md" if format_type == "markdown" else ("html" if format_type == "html" else ("json" if format_type == "json" else "txt"))

        for c in chats:
            rel_path = _unique_chat_relpath(c, ext, group_by_topic, seen_paths, topic_max_len=50, title_max_len=60)
            archive_path = rel_path.as_posix()
            topic_folder = rel_path.parent.as_posix() if group_by_topic and rel_path.parent != Path(".") else ""
            cid = str(c.get("id") or "unknown")
            safe_cid = re.sub(r'[^A-Za-z0-9_-]', '_', cid).strip('_') or "unknown"
            uid_suffix = safe_cid[-8:] if len(safe_cid) >= 8 else safe_cid

            if format_type == "markdown":
                content = chat_to_markdown(c)
            elif format_type == "html":
                content = chat_to_html(c)
            elif format_type == "json":
                content = json.dumps(c, ensure_ascii=False, indent=2)
            else:
                content = chat_to_txt(c)

            zf.writestr(archive_path, content.encode("utf-8"))

            # Also export attached canvases into a canvases subfolder if markdown/html
            if c.get("canvases"):
                cv_folder = f"{topic_folder}/canvases" if topic_folder else "canvases"
                for cv in c["canvases"]:
                    c_title = sanitize_filename(cv.get("title") or "canvas", max_len=50)
                    cv_ext = _canvas_extension(cv)
                    cv_path = f"{cv_folder}/{c_title}_{uid_suffix}.{cv_ext}"
                    cv_counter = 2
                    while cv_path.lower() in seen_paths:
                        cv_path = f"{cv_folder}/{c_title}_{uid_suffix}_{cv_counter}.{cv_ext}"
                        cv_counter += 1
                    seen_paths.add(cv_path.lower())
                    zf.writestr(cv_path, resolve_canvas_content(cv.get("file_path"), decompress_text(cv.get("content"))).encode("utf-8"))

            manifest_entries.append({
                "id": c.get("id"),
                "title": c.get("title"),
                "source": c.get("source"),
                "topic": c.get("topic_name") or "Unsorted",
                "messages_count": len(c.get("messages") or []),
                "canvases_count": len(c.get("canvases") or []),
                "file": archive_path
            })

        # Add manifest.json and README.md to archive root
        manifest_doc = {
            "exported_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "total_chats": len(chats),
            "format": format_type,
            "chats": manifest_entries
        }
        zf.writestr("manifest.json", json.dumps(manifest_doc, indent=2).encode("utf-8"))

        readme_doc = f"""# Chat Context Bulk Export

- **Exported At:** {datetime.datetime.now(datetime.timezone.utc).isoformat()}
- **Total Conversations:** {len(chats)}
- **Format:** {format_type.upper()}
- **Structure:** {'Grouped by Topic folders' if group_by_topic else 'Flat directory'}

Inspect `manifest.json` for a machine-readable directory of all chats in this archive.
"""
        zf.writestr("README.md", readme_doc.encode("utf-8"))

      if target_path is not None:
          return b""
      buf.seek(0)
      return buf.read()
    finally:
        buf.close()


def export_all_to_directory(dest_dir: Path, by_topic: bool = True) -> int:
    """Exports all chats from SQLite to a clean directory of Markdown files."""
    con = connect()
    try:
        chats = fetch_all_chats(con)
    finally:
        con.close()

    dest_root = dest_dir.resolve()
    dest_root.mkdir(parents=True, exist_ok=True)
    seen_paths = set()
    count = 0
    for c in chats:
        rel_path = _unique_chat_relpath(c, "md", by_topic, seen_paths, topic_max_len=80, title_max_len=80)
        target_file = (dest_root / rel_path).resolve()
        if not target_file.is_relative_to(dest_root):
            continue
        target_file.parent.mkdir(parents=True, exist_ok=True)
        target_file.write_text(chat_to_markdown(c), encoding="utf-8")
        count += 1
    return count


def sync_chats_to_gdrive(source_dir: Optional[Path] = None) -> Dict[str, Any]:
    """Exports all chats to Markdown and syncs them to Google Drive via rclone."""
    import subprocess
    from .config import get_chat_gdrive_config

    cfg = get_chat_gdrive_config()
    export_rel = cfg.get("export_dir", "exports/chats")
    target_dir = source_dir or (DATA_ROOT / export_rel)
    count = export_all_to_directory(target_dir, by_topic=True)

    rclone_remote = str(cfg.get("rclone_remote", "gdrive") or "").strip().strip(":")
    folder_name = str(cfg.get("folder_name", "AI_Chats") or "").strip().strip("/")
    root_folder_id = str(cfg.get("root_folder_id", "") or "").strip()
    if not rclone_remote or rclone_remote.startswith("-") or any(ch in rclone_remote for ch in ("\x00", "\n", "\r")):
        return {"ok": False, "count": count, "error": "Invalid rclone_remote", "message": "Invalid rclone_remote configured in config.json"}
    if folder_name.startswith("-") or any(ch in folder_name for ch in ("\x00", "\n", "\r")):
        return {"ok": False, "count": count, "error": "Invalid folder_name", "message": "Invalid folder_name configured in config.json"}
    if root_folder_id and (root_folder_id.startswith("-") or any(ch in root_folder_id for ch in ("\x00", "\n", "\r"))):
        return {"ok": False, "count": count, "error": "Invalid root_folder_id", "message": "Invalid root_folder_id configured in config.json"}
    target_dest = f"{rclone_remote}:{folder_name}"

    cmd = [
        "rclone", "copy",
        "--tpslimit", "5", "--contimeout", "15s", "--timeout", "120s",
    ]
    if root_folder_id:
        cmd.extend(["--drive-root-folder-id", root_folder_id])
    cmd.extend(["--", str(target_dir), target_dest])

    try:
        res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
        if res.returncode == 0:
            return {
                "ok": True,
                "count": count,
                "dest": target_dest,
                "message": f"Successfully exported {count} chats and synced to Google Drive ({target_dest})"
            }
        else:
            return {
                "ok": False,
                "count": count,
                "error": res.stderr.strip() or "rclone returned non-zero exit code",
                "message": f"Exported {count} chats locally, but Google Drive sync failed: {res.stderr.strip()}"
            }
    except FileNotFoundError:
        return {
            "ok": False,
            "count": count,
            "error": "rclone CLI not found on system PATH",
            "message": f"Exported {count} chats to '{target_dir}', but rclone is not installed to sync to Google Drive."
        }
    except Exception as e:
        return {
            "ok": False,
            "count": count,
            "error": str(e),
            "message": f"Export error: {e}"
        }


def sync_chats_to_git(repo_dir: Optional[Path] = None) -> Dict[str, Any]:
    """Exports all chats to Markdown, commits them to a local git repo, and pushes to remote."""
    import subprocess
    from .config import get_chat_git_config

    cfg = get_chat_git_config()
    export_rel = cfg.get("export_dir", "exports/chats")
    target_dir = repo_dir or (DATA_ROOT / export_rel)
    count = export_all_to_directory(target_dir, by_topic=True)

    git_remote = str(cfg.get("remote", "origin") or "").strip()
    git_branch = str(cfg.get("branch", "main") or "").strip()
    for lbl, val in (("remote", git_remote), ("branch", git_branch)):
        if not val or val.startswith("-") or ".." in val or any(ch in val for ch in ("\x00", "\n", "\r")):
            return {
                "ok": False,
                "count": count,
                "error": f"Invalid git {lbl}: {val!r}",
                "message": f"Invalid git {lbl} configured in config.json",
            }

    if not (target_dir / ".git").exists():
        repo_url = str(cfg.get("repo_url", "") or "").strip()
        if not repo_url:
            return {
                "ok": False,
                "count": count,
                "error": "Git repository not initialized and no repo_url configured",
                "message": f"Exported {count} chats to '{target_dir}'. Configure repo_url in config.json or run 'python setup_sync.py' to initialize Git."
            }
        if repo_url.startswith("-") or any(ch in repo_url for ch in ("\x00", "\n", "\r")) or repo_url.lower().startswith("ext::"):
            return {
                "ok": False,
                "count": count,
                "error": f"Invalid repo_url: {repo_url!r}",
                "message": "Invalid repo_url configured in config.json",
            }
        try:
            init_res = subprocess.run(
                ["git", "init", "-b", git_branch],
                cwd=target_dir, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
            )
            if init_res.returncode != 0:
                raise RuntimeError((init_res.stderr or init_res.stdout or "git init failed").strip())
            rem_res = subprocess.run(
                ["git", "remote", "add", "--", git_remote, repo_url],
                cwd=target_dir, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
            )
            if rem_res.returncode != 0:
                raise RuntimeError((rem_res.stderr or rem_res.stdout or "git remote add failed").strip())
        except Exception as err:
            return {
                "ok": False,
                "count": count,
                "error": str(err),
                "message": f"Failed to initialize Git in {target_dir}: {err}"
            }

    try:
        status_res = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=target_dir,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15
        )
        has_changes = bool(status_res.stdout.strip())
        if has_changes:
            subprocess.run(["git", "add", "."], cwd=target_dir, check=True, timeout=20)
            now_label = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
            commit_msg = f"auto(chats): sync {count} conversations ({now_label})"
            commit_res = subprocess.run(
                ["git", "commit", "-m", commit_msg],
                cwd=target_dir,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=20
            )
            if commit_res.returncode == 0:
                push_res = subprocess.run(
                    ["git", "push", git_remote, git_branch],
                    cwd=target_dir,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=60
                )
                if push_res.returncode == 0:
                    return {
                        "ok": True,
                        "count": count,
                        "committed": True,
                        "pushed": True,
                        "message": f"Successfully exported {count} chats, committed, and pushed to {git_remote}/{git_branch}"
                    }
                else:
                    return {
                        "ok": False,
                        "count": count,
                        "committed": True,
                        "pushed": False,
                        "error": push_res.stderr.strip(),
                        "message": f"Committed {count} chats locally, but git push failed: {push_res.stderr.strip()}"
                    }
            else:
                return {
                    "ok": False,
                    "count": count,
                    "error": commit_res.stderr.strip(),
                    "message": f"Git commit failed: {commit_res.stderr.strip()}"
                }
        else:
            return {
                "ok": True,
                "count": count,
                "committed": False,
                "pushed": False,
                "message": f"All {count} chats are already up-to-date in Git. Working tree clean."
            }
    except FileNotFoundError:
        return {
            "ok": False,
            "count": count,
            "error": "git CLI not found on system PATH",
            "message": f"Exported {count} chats to '{target_dir}', but git is not installed to push."
        }
    except Exception as e:
        return {
            "ok": False,
            "count": count,
            "error": str(e),
            "message": f"Git sync error: {e}"
        }


def cli_main():
    """CLI runner for chat exporting."""
    parser = argparse.ArgumentParser(description="Export Chat Context conversations.")
    parser.add_argument("--chat", type=str, help="Specific chat ID to export.")
    parser.add_argument("--all", action="store_true", help="Export all chats in the database.")
    parser.add_argument("--format", type=str, choices=["markdown", "json", "html", "txt", "zip"], default="markdown", help="Export format.")
    parser.add_argument("--out", type=str, default="./exports", help="Output directory or target zip file.")
    parser.add_argument("--flat", action="store_true", help="Do not group into topic subfolders.")
    parser.add_argument("--sync-git", action="store_true", help="Export all chats and sync/push to configured Git repository.")
    parser.add_argument("--sync-gdrive", action="store_true", help="Export all chats and sync to configured Google Drive folder via rclone.")

    args = parser.parse_args()

    if args.sync_git:
        print("Exporting chats and pushing to Git...")
        res = sync_chats_to_git()
        print(res.get("message"))
        sys.exit(0 if res.get("ok") else 1)

    if args.sync_gdrive:
        print("Exporting chats and syncing to Google Drive...")
        res = sync_chats_to_gdrive()
        print(res.get("message"))
        sys.exit(0 if res.get("ok") else 1)

    con = connect()
    try:
        out_path = Path(args.out)

        if args.chat:
            c = fetch_full_chat(con, args.chat)
            if not c:
                print(f"Error: Chat '{args.chat}' not found.")
                sys.exit(1)

            fname = sanitize_filename(c.get("title") or c["id"])
            if args.format == "zip" or out_path.suffix.lower() == ".zip":
                p = out_path if out_path.suffix.lower() == ".zip" else out_path / f"{fname}.zip"
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(export_chats_to_zip([c], format_type="markdown", group_by_topic=False))
            else:
                out_path.mkdir(parents=True, exist_ok=True)
                if args.format == "markdown":
                    p = out_path / f"{fname}.md"
                    p.write_text(chat_to_markdown(c), encoding="utf-8")
                elif args.format == "html":
                    p = out_path / f"{fname}.html"
                    p.write_text(chat_to_html(c), encoding="utf-8")
                elif args.format == "json":
                    p = out_path / f"{fname}.json"
                    p.write_text(json.dumps(c, ensure_ascii=False, indent=2), encoding="utf-8")
                elif args.format == "txt":
                    p = out_path / f"{fname}.txt"
                    p.write_text(chat_to_txt(c), encoding="utf-8")

            print(f"Successfully exported 1 chat to: {p.resolve()}")

        elif args.all:
            chats = fetch_all_chats(con)
            print(f"Found {len(chats)} chats in database.")

            if args.format == "zip" or out_path.suffix.lower() == ".zip":
                target_zip = out_path if out_path.suffix.lower() == ".zip" else out_path / f"chat_context_export_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}.zip"
                target_zip.parent.mkdir(parents=True, exist_ok=True)
                export_chats_to_zip(chats, format_type="markdown", group_by_topic=not args.flat, out_path=target_zip)
                print(f"Successfully exported {len(chats)} chats to ZIP: {target_zip.resolve()}")

            elif args.format == "json":
                target_file = out_path if out_path.suffix.lower() == ".json" else out_path / "all_chats.json"
                target_file.parent.mkdir(parents=True, exist_ok=True)
                with target_file.open("w", encoding="utf-8") as fh:
                    fh.write("[\n")
                    for idx_c, c in enumerate(chats):
                        if idx_c:
                            fh.write(",\n")
                        json.dump(c, fh, ensure_ascii=False, indent=2)
                    fh.write("\n]\n")
                print(f"Successfully exported {len(chats)} chats to JSON: {target_file.resolve()}")

            else:
                # Multi-file directory export
                out_root = out_path.resolve()
                out_root.mkdir(parents=True, exist_ok=True)
                ext = "md" if args.format == "markdown" else ("html" if args.format == "html" else "txt")
                seen_paths = set()
                for c in chats:
                    rel_path = _unique_chat_relpath(c, ext, not args.flat, seen_paths, topic_max_len=80, title_max_len=80)
                    target_file = (out_root / rel_path).resolve()
                    if not target_file.is_relative_to(out_root):
                        continue
                    target_file.parent.mkdir(parents=True, exist_ok=True)

                    if args.format == "markdown":
                        target_file.write_text(chat_to_markdown(c), encoding="utf-8")
                    elif args.format == "html":
                        target_file.write_text(chat_to_html(c), encoding="utf-8")
                    else:
                        target_file.write_text(chat_to_txt(c), encoding="utf-8")

                print(f"Successfully exported {len(chats)} files to directory: {out_root}")

        else:
            parser.print_help()
    finally:
        con.close()



def export_rules_pack(con, target_dir, workspace: str | None = None, limit: int = 30) -> dict:
    """Export active memory_notes as IDE rules for Cursor, Claude Code, and Windsurf."""
    import datetime as _dt

    root = Path(target_dir).expanduser().resolve()
    now_iso = _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    clauses = [
        "COALESCE(status, 'active') = 'active'",
        "(expires_at IS NULL OR expires_at = '' OR expires_at > ?)",
    ]
    params: list = [now_iso]
    if workspace:
        clauses.append("COALESCE(workspace, 'default') = ?")
        params.append(workspace.strip())
    params.append(max(1, min(int(limit), 100)))

    rows = con.execute(
        f"""
        SELECT id, title, content, category, tags, entity_key, updated
        FROM memory_notes
        WHERE {' AND '.join(clauses)}
        ORDER BY updated DESC
        LIMIT ?
        """,
        tuple(params),
    ).fetchall()

    ws_label = (workspace or "all workspaces").strip()
    lines = [
        f"# Chat Context Active Memory Rules ({ws_label})",
        f"_Generated: {now_iso} | Active notes: {len(rows)}_",
        "",
    ]
    if not rows:
        lines.append("No active memory notes found.")
    else:
        for r in rows:
            cat = r["category"] or "general"
            ek = f" [`{r['entity_key']}`]" if r["entity_key"] else ""
            lines.append(f"## {r['title']} ({cat}){ek}")
            lines.append(decompress_text(r["content"]).strip())
            if r["tags"]:
                lines.append(f"- Tags: `{r['tags']}`")
            lines.append("")

    body = "\n".join(lines).strip() + "\n"
    written = []

    # 1. Cursor (.cursor/rules/chat-context.mdc)
    cursor_path = root / ".cursor" / "rules" / "chat-context.mdc"
    cursor_path.parent.mkdir(parents=True, exist_ok=True)
    cursor_content = (
        "---\n"
        "description: Active project memory & decisions synced from Chat Context\n"
        "alwaysApply: true\n"
        "---\n\n"
        + body
    )
    cursor_path.write_text(cursor_content, encoding="utf-8")
    written.append(str(cursor_path))

    # 2. Windsurf (.windsurf/rules/chat-context.md)
    windsurf_path = root / ".windsurf" / "rules" / "chat-context.md"
    windsurf_path.parent.mkdir(parents=True, exist_ok=True)
    windsurf_content = (
        "---\n"
        "trigger: always_on\n"
        "---\n\n"
        + body
    )
    windsurf_path.write_text(windsurf_content, encoding="utf-8")
    written.append(str(windsurf_path))

    # 3. Claude Code (CLAUDE.md) — preserve existing sections outside markers
    claude_path = root / "CLAUDE.md"
    start_marker = "<!-- chat-context:rules:start -->"
    end_marker = "<!-- chat-context:rules:end -->"
    block = f"{start_marker}\n{body}{end_marker}\n"
    if claude_path.exists():
        existing = claude_path.read_text(encoding="utf-8", errors="replace")
        if start_marker in existing and end_marker in existing:
            pre = existing.split(start_marker, 1)[0]
            post = existing.split(end_marker, 1)[1].lstrip("\n")
            new_claude = pre + block + (("\n" + post) if post else "")
        else:
            new_claude = existing.rstrip() + "\n\n" + block
    else:
        new_claude = block
    claude_path.write_text(new_claude, encoding="utf-8")
    written.append(str(claude_path))

    return {
        "ok": True,
        "workspace": workspace or "all",
        "note_count": len(rows),
        "files_written": written,
    }

if __name__ == "__main__":
    cli_main()

