"""Claude Code / Gemini CLI / Codex hook handler (SessionStart, UserPromptSubmit, PostToolUse, PreCompact)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

from .db import connect, init_db
from .ingest import ingest_payload, redact_secrets


def _format_session_start(con, workspace: str = "default") -> str:
    notes = con.execute(
        """
        SELECT title, content, category FROM memory_notes
        WHERE COALESCE(status, 'active') = 'active'
          AND COALESCE(workspace, 'default') = ?
        ORDER BY updated DESC LIMIT 5
        """,
        (workspace,),
    ).fetchall()
    chats = con.execute(
        """
        SELECT id, title, source, updated FROM chats
        WHERE COALESCE(workspace, 'default') = ?
        ORDER BY COALESCE(updated, started, '') DESC LIMIT 3
        """,
        (workspace,),
    ).fetchall()

    parts = []
    if notes:
        parts.append("[Chat Context Active Memory]")
        for n in notes:
            parts.append(f"- {n['title']} ({n['category']}): {(n['content'] or '')[:160]}")
    if chats:
        parts.append("[Recent Chats]")
        for c in chats:
            parts.append(f"- {c['title'] or c['id']} ({c['source']})")
    return "\n".join(parts)


def _search_prompt_context(con, prompt: str, limit: int = 3, workspace: str | None = None) -> str:
    tokens = [t.strip() for t in prompt.replace('"', " ").split() if len(t.strip()) >= 3][:6]
    if not tokens:
        return ""
    fts_q = " OR ".join(f'"{t}"' for t in tokens)
    lines = []
    ws_filter_m = " AND COALESCE(m.workspace, 'default') = ?" if workspace else ""
    ws_params_m = (fts_q, workspace, limit) if workspace else (fts_q, limit)
    try:
        note_rows = con.execute(
            f"""
            SELECT m.title, m.content FROM memory_notes_fts f
            JOIN memory_notes m ON m.id = f.rowid
            WHERE memory_notes_fts MATCH ? AND COALESCE(m.status, 'active') = 'active'{ws_filter_m}
            LIMIT ?
            """,
            ws_params_m,
        ).fetchall()
        for r in note_rows:
            lines.append(f"[Memory: {r['title']}] {(r['content'] or '')[:180]}")
    except Exception:
        pass
    ws_filter_c = " AND COALESCE(c.workspace, 'default') = ?" if workspace else ""
    ws_params_c = (fts_q, workspace, limit) if workspace else (fts_q, limit)
    try:
        chunk_rows = con.execute(
            f"""
            SELECT c.title, ch.text FROM chunks_fts f
            JOIN chunks ch ON ch.id = f.rowid
            JOIN chats c ON c.id = ch.chat_id
            WHERE chunks_fts MATCH ?{ws_filter_c}
            LIMIT ?
            """,
            ws_params_c,
        ).fetchall()
        for r in chunk_rows:
            lines.append(f"[Chat: {r['title']}] {(r['text'] or '')[:180]}")
    except Exception:
        pass
    return "\n".join(lines)


def _extract_transcript_text(content) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        chunks = []
        for item in content:
            if isinstance(item, str):
                if item.strip():
                    chunks.append(item.strip())
            elif isinstance(item, dict):
                t = item.get("text") or item.get("content")
                if isinstance(t, str) and t.strip():
                    chunks.append(t.strip())
        return "\n".join(chunks).strip()
    if content is None:
        return ""
    return str(content).strip()


def handle_hook_event(con, event: str, payload: dict | None = None) -> dict:
    """Process a hook event and return the hookSpecificOutput JSON dictionary."""
    data = payload if isinstance(payload, dict) else {}
    ev = str(event or "").strip()
    raw_ws = str(data.get("workspace") or "").strip()
    workspace = raw_ws or "default"

    if ev == "SessionStart":
        ctx = _format_session_start(con, workspace=workspace)
        return {
            "hookSpecificOutput": {
                "hookEventName": "SessionStart",
                "additionalContext": ctx,
            }
        }

    if ev == "UserPromptSubmit":
        prompt = redact_secrets(str(data.get("prompt") or ""))
        ctx = _search_prompt_context(con, prompt, workspace=raw_ws or None)
        return {
            "hookSpecificOutput": {
                "hookEventName": "UserPromptSubmit",
                "additionalContext": ctx,
            }
        }

    if ev == "PostToolUse":
        tool_name = str(data.get("tool_name") or "")
        return {
            "hookSpecificOutput": {
                "hookEventName": "PostToolUse",
                "recorded": bool(tool_name),
            }
        }

    if ev == "PreCompact":
        t_path = data.get("transcript_path")
        session_id = str(data.get("session_id") or "compact-session")
        ingested = False
        if isinstance(t_path, (str, Path)) and str(t_path).strip():
            tp = Path(t_path)
            if tp.is_file():
                msgs = []
                max_bytes = 50 * 1024 * 1024
                bytes_read = 0
                with tp.open("r", encoding="utf-8", errors="replace") as fh:
                    for line in fh:
                        bytes_read += len(line)
                        if bytes_read > max_bytes:
                            break
                        if not line.strip():
                            continue
                        try:
                            obj = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        if not isinstance(obj, dict):
                            continue
                        inner = obj.get("message") if isinstance(obj.get("message"), dict) else obj
                        role = str(inner.get("role") or obj.get("role") or obj.get("type") or "user").lower()
                        if role in ("user", "assistant"):
                            raw_content = inner.get("content") if "content" in inner else (inner.get("text") if "text" in inner else obj.get("text"))
                            txt = _extract_transcript_text(raw_content)
                            if txt:
                                msgs.append({"role": role, "text": txt})
                if msgs:
                    ok, _ = ingest_payload(con, {
                        "id": f"hook-{session_id}",
                        "source": "claude-code",
                        "title": next((m.get("text", "").splitlines()[0][:80] for m in msgs if m.get("role") == "user" and m.get("text")), f"Claude Session {session_id[:8]}"),
                        "messages": msgs,
                        "workspace": workspace,
                    })
                    ingested = bool(ok)
        return {
            "hookSpecificOutput": {
                "hookEventName": "PreCompact",
                "ingested": ingested,
            }
        }

    return {"hookSpecificOutput": {"hookEventName": ev}}


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdin, "reconfigure"):
        try:
            sys.stdin.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    args = argv if argv is not None else sys.argv[1:]
    event = args[0] if args else "SessionStart"
    raw_in = ""
    if not sys.stdin.isatty():
        raw_in = sys.stdin.read()
    try:
        parsed = json.loads(raw_in) if raw_in.strip() else {}
    except json.JSONDecodeError:
        parsed = {}
    payload = parsed if isinstance(parsed, dict) else {}

    out_stream = sys.stdout
    sys.stdout = sys.stderr
    try:
        init_db()
        con = connect()
        try:
            out = handle_hook_event(con, event, payload)
        finally:
            con.close()
    finally:
        sys.stdout = out_stream

    out_stream.write(json.dumps(out, ensure_ascii=False) + "\n")
    out_stream.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
