"""Local AI coding client transcript watchers (Claude Code, Codex CLI, Gemini CLI, Cursor, Windsurf, Cline, Roo Code, LM Studio)."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any

from .ingest import ingest_payload, redact_secrets


def _load_source_mtimes(con, source: str) -> dict[str, float]:
    """Preload {chat_id: src_mtime} for a source once per watcher pass."""
    try:
        rows = con.execute(
            "SELECT id, src_mtime FROM chats WHERE source = ? AND src_mtime IS NOT NULL",
            (source,),
        ).fetchall()
        return {str(r[0]): float(r[1]) for r in rows}
    except Exception:
        return {}


def _is_mtime_current(cache: dict[str, float], chat_id: str, mtime: float) -> bool:
    prev = cache.get(chat_id)
    return prev is not None and prev >= mtime


def _already_current(con, chat_id: str, mtime: float) -> bool:
    row = con.execute("SELECT src_mtime FROM chats WHERE id=?", (chat_id,)).fetchone()
    return bool(row and row["src_mtime"] is not None and float(row["src_mtime"]) >= mtime)


def _mark_mtime(con, chat_id: str, mtime: float, src_path: str, commit: bool = True) -> None:
    from .db import CHATS_WRITE_LOCK
    with CHATS_WRITE_LOCK:
        con.execute(
            "UPDATE chats SET src_mtime=?, src_path=? WHERE id=?",
            (mtime, src_path, chat_id),
        )
        # Always commit per item so watchers never hold a write transaction open across multi-file I/O.
        con.commit()


def _pick_config_dir(rel: str | Path) -> Path:
    home = Path.home()
    appdata = Path(os.environ.get("APPDATA") or (home / "AppData" / "Roaming"))
    mac_cfg = home / "Library" / "Application Support"
    linux_cfg = Path(os.environ.get("XDG_CONFIG_HOME") or (home / ".config"))
    rel_p = Path(rel)
    for base in (appdata, mac_cfg, linux_cfg):
        cand = base / rel_p
        if cand.exists():
            return cand
    if sys.platform == "win32" or os.name == "nt":
        return appdata / rel_p
    if sys.platform == "darwin":
        return mac_cfg / rel_p
    return linux_cfg / rel_p


def _extract_text_content(content: Any) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                t = item.get("text") or item.get("content") or ""
                if isinstance(t, str) and t.strip():
                    parts.append(t)
        return "\n".join(parts).strip()
    if isinstance(content, dict):
        return str(content.get("text") or content.get("content") or "").strip()
    return ""


def watch_claude_code(con, root: Path | None = None, workspace: str = "default") -> dict[str, int]:
    """Ingest Claude Code JSONL session logs from ~/.claude/projects/**/*.jsonl."""
    base = Path(root) if root is not None else (Path.home() / ".claude" / "projects")
    stats = {"new": 0, "skipped": 0, "failed": 0}
    if not base.exists():
        return stats

    mtime_cache = _load_source_mtimes(con, "claude-code")
    for f in sorted(base.rglob("*.jsonl")):
        if "subagents" in f.parts or f.name.startswith("agent-"):
            stats["skipped"] += 1
            continue
        try:
            mtime = f.stat().st_mtime
            chat_id = "claude-code-" + hashlib.sha1(str(f.resolve()).encode()).hexdigest()[:16]
            if _is_mtime_current(mtime_cache, chat_id, mtime):
                stats["skipped"] += 1
                continue

            msgs = []
            with f.open("r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    msg_obj = obj.get("message") if isinstance(obj.get("message"), dict) else obj
                    role = (msg_obj.get("role") or obj.get("type") or "").lower()
                    if role not in ("user", "assistant", "human", "model"):
                        continue
                    norm_role = "user" if role in ("user", "human") else "assistant"
                    txt = _extract_text_content(msg_obj.get("content") or obj.get("content") or obj.get("text") or "")
                    txt = redact_secrets(txt)
                    if txt:
                        msgs.append({"role": norm_role, "text": txt, "ts": obj.get("timestamp") or obj.get("ts")})

            if not msgs:
                stats["skipped"] += 1
                continue

            title = f"{f.parent.name}: {msgs[0]['text'].splitlines()[0][:70]}"
            ok, info = ingest_payload(con, {
                "id": chat_id,
                "source": "claude-code",
                "title": title,
                "messages": msgs,
                "workspace": workspace,
            })
            if ok and not str(info).startswith("censored-"):
                _mark_mtime(con, chat_id, mtime, str(f), commit=False)
                stats["new"] += 1
            else:
                stats["skipped"] += 1
        except Exception as exc:
            print(f"[watchers.claude_code] failed on {f}: {exc}", file=sys.stderr)
            stats["failed"] += 1
    if stats["new"] > 0:
        con.commit()
    return stats


def watch_codex_cli(con, root: Path | None = None, workspace: str = "default") -> dict[str, int]:
    """Ingest OpenAI Codex CLI session logs from ~/.codex/sessions/**/*.jsonl."""
    base = Path(root) if root is not None else (Path.home() / ".codex" / "sessions")
    stats = {"new": 0, "skipped": 0, "failed": 0}
    if not base.exists():
        return stats

    mtime_cache = _load_source_mtimes(con, "codex-cli")
    for f in sorted(base.rglob("*.jsonl")):
        try:
            mtime = f.stat().st_mtime
            chat_id = "codex-cli-" + hashlib.sha1(str(f.resolve()).encode()).hexdigest()[:16]
            if _is_mtime_current(mtime_cache, chat_id, mtime):
                stats["skipped"] += 1
                continue

            msgs = []
            with f.open("r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    payload = obj.get("payload") if isinstance(obj.get("payload"), dict) else obj
                    role = (payload.get("role") or obj.get("role") or "").lower()
                    if role not in ("user", "assistant"):
                        continue
                    txt = _extract_text_content(payload.get("content") or payload.get("text") or obj.get("text") or "")
                    txt = redact_secrets(txt)
                    if txt:
                        msgs.append({"role": role, "text": txt, "ts": obj.get("timestamp")})

            if not msgs:
                stats["skipped"] += 1
                continue

            title = f"Codex: {msgs[0]['text'].splitlines()[0][:75]}"
            ok, info = ingest_payload(con, {
                "id": chat_id,
                "source": "codex-cli",
                "title": title,
                "messages": msgs,
                "workspace": workspace,
            })
            if ok and not str(info).startswith("censored-"):
                _mark_mtime(con, chat_id, mtime, str(f), commit=False)
                stats["new"] += 1
            else:
                stats["skipped"] += 1
        except Exception as exc:
            print(f"[watchers.codex_cli] failed on {f}: {exc}", file=sys.stderr)
            stats["failed"] += 1
    if stats["new"] > 0:
        con.commit()
    return stats


def watch_gemini_cli(con, root: Path | None = None, workspace: str = "default") -> dict[str, int]:
    """Ingest Gemini CLI chat JSON logs from ~/.gemini/tmp/**/chats/*.json."""
    base = Path(root) if root is not None else (Path.home() / ".gemini" / "tmp")
    stats = {"new": 0, "skipped": 0, "failed": 0}
    if not base.exists():
        return stats

    mtime_cache = _load_source_mtimes(con, "gemini-cli")
    candidates = sorted(base.glob("*/chats/*.json")) if root is None else sorted(base.rglob("*.json"))
    if root is None and not candidates:
        candidates = [f for f in sorted(base.rglob("*.json")) if "chats" in f.parts]
    for f in candidates:
        if "chats" not in f.parts and root is None:
            continue
        try:
            mtime = f.stat().st_mtime
            chat_id = "gemini-cli-" + hashlib.sha1(str(f.resolve()).encode()).hexdigest()[:16]
            if _is_mtime_current(mtime_cache, chat_id, mtime):
                stats["skipped"] += 1
                continue

            data = json.loads(f.read_text(encoding="utf-8", errors="replace"))
            raw_msgs = data.get("messages") if isinstance(data, dict) else (data if isinstance(data, list) else [])
            msgs = []
            for m in raw_msgs or []:
                if not isinstance(m, dict):
                    continue
                r = (m.get("type") or m.get("role") or "user").lower()
                norm_role = "user" if r in ("user", "human") else "assistant"
                txt = redact_secrets(_extract_text_content(m.get("content") or m.get("text") or ""))
                if txt:
                    msgs.append({"role": norm_role, "text": txt, "ts": m.get("timestamp")})

            if not msgs:
                stats["skipped"] += 1
                continue

            title = (data.get("title") if isinstance(data, dict) else None) or f"Gemini CLI: {msgs[0]['text'].splitlines()[0][:70]}"
            ok, info = ingest_payload(con, {
                "id": chat_id,
                "source": "gemini-cli",
                "title": title,
                "messages": msgs,
                "workspace": workspace,
            })
            if ok and not str(info).startswith("censored-"):
                _mark_mtime(con, chat_id, mtime, str(f), commit=False)
                stats["new"] += 1
            else:
                stats["skipped"] += 1
        except Exception as exc:
            print(f"[watchers.gemini_cli] failed on {f}: {exc}", file=sys.stderr)
            stats["failed"] += 1
    if stats["new"] > 0:
        con.commit()
    return stats


def _watch_vscdb(
    con,
    base: Path,
    source: str,
    title_prefix: str,
    workspace: str = "default",
) -> dict[str, int]:
    """Shared read-only watcher for VS Code-fork state.vscdb SQLite stores (Cursor, Windsurf)."""
    stats = {"new": 0, "skipped": 0, "failed": 0}
    if not base.exists():
        return stats

    mtime_cache = _load_source_mtimes(con, source)
    for db_file in sorted(base.rglob("state.vscdb")):
        try:
            wal_file = db_file.with_name(db_file.name + "-wal")
            mtime = db_file.stat().st_mtime
            if wal_file.exists():
                mtime = max(mtime, wal_file.stat().st_mtime)
            try:
                existing_rows = con.execute(
                    "SELECT src_mtime FROM chats WHERE source = ? AND src_path = ? AND src_mtime IS NOT NULL",
                    (source, str(db_file)),
                ).fetchall()
                if existing_rows and all(float(r[0]) >= mtime for r in existing_rows):
                    stats["skipped"] += len(existing_rows)
                    continue
            except Exception:
                pass
            uri = f"{db_file.resolve().as_uri()}?mode=ro"
            cur_con = sqlite3.connect(uri, uri=True, timeout=1.0)
            try:
                rows = cur_con.execute(
                    "SELECT value FROM ItemTable WHERE key IN ('workbench.panel.aichat.view.aichat.chatdata', 'composer.composerData')"
                ).fetchall()
            finally:
                cur_con.close()

            any_tab_processed = False
            for (val,) in rows:
                if not val:
                    continue
                try:
                    parsed = json.loads(val)
                except json.JSONDecodeError:
                    continue
                tabs = parsed.get("tabs", []) if isinstance(parsed, dict) else []
                for tab_idx, tab in enumerate(tabs or []):
                    if not isinstance(tab, dict):
                        continue
                    tab_key = str(tab.get("tabId") or tab.get("id") or tab.get("composerId") or f"tab-{tab_idx}")
                    chat_id = f"{source}-" + hashlib.sha1(f"{db_file.resolve()}::{tab_key}".encode()).hexdigest()[:16]
                    if _is_mtime_current(mtime_cache, chat_id, mtime):
                        any_tab_processed = True
                        stats["skipped"] += 1
                        continue
                    tab_msgs = []
                    for bubble in tab.get("bubbles", []) or []:
                        if not isinstance(bubble, dict):
                            continue
                        btype = (bubble.get("type") or "").lower()
                        role = "user" if btype == "user" else "assistant"
                        txt = redact_secrets(_extract_text_content(bubble.get("text") or bubble.get("rawText") or ""))
                        if txt:
                            tab_msgs.append({"role": role, "text": txt})
                    if not tab_msgs:
                        continue
                    any_tab_processed = True
                    tab_title = str(tab.get("chatTitle") or tab.get("name") or tab.get("title") or "").strip()
                    title = f"{title_prefix}: {tab_title[:72]}" if tab_title else f"{title_prefix}: {tab_msgs[0]['text'].splitlines()[0][:72]}"
                    ok, info = ingest_payload(con, {
                        "id": chat_id,
                        "source": source,
                        "title": title,
                        "messages": tab_msgs,
                        "workspace": workspace,
                    })
                    if ok and not str(info).startswith("censored-"):
                        _mark_mtime(con, chat_id, mtime, str(db_file), commit=False)
                        stats["new"] += 1
                    else:
                        stats["skipped"] += 1

            if not any_tab_processed:
                stats["skipped"] += 1
        except Exception as exc:
            print(f"[watchers.{source}] failed on {db_file}: {exc}", file=sys.stderr)
            stats["failed"] += 1
    if stats["new"] > 0:
        con.commit()
    return stats


def watch_cursor_state(con, root: Path | None = None, workspace: str = "default") -> dict[str, int]:
    """Read-only watcher for Cursor state.vscdb SQLite stores (mode=ro URI, never locks Cursor)."""
    base = Path(root).expanduser() if root is not None else _pick_config_dir(Path("Cursor/User/workspaceStorage"))
    return _watch_vscdb(con, base=base, source="cursor", title_prefix="Cursor", workspace=workspace)


def watch_windsurf_state(con, root: Path | None = None, workspace: str = "default") -> dict[str, int]:
    """Read-only watcher for Windsurf state.vscdb SQLite stores."""
    base = Path(root).expanduser() if root is not None else _pick_config_dir(Path("Windsurf/User/workspaceStorage"))
    return _watch_vscdb(con, base=base, source="windsurf", title_prefix="Windsurf", workspace=workspace)


def watch_cline_tasks(
    con,
    root: Path | None = None,
    workspace: str = "default",
    *,
    include_cline: bool = True,
    include_roo_code: bool = True,
    roo_root: Path | None = None,
) -> dict[str, int]:
    """Ingest Cline / Roo Code task conversations (api_conversation_history.json)."""
    stats = {"new": 0, "skipped": 0, "failed": 0}
    bases: list[tuple[str, Path]] = []
    if root is not None:
        if include_cline:
            bases.append(("cline", Path(root).expanduser()))
    else:
        gs = _pick_config_dir(Path("Code/User/globalStorage"))
        if include_cline:
            bases.append(("cline", gs / "saoudrizwan.claude-dev" / "tasks"))
    if roo_root is not None:
        if include_roo_code:
            bases.append(("roo-code", Path(roo_root).expanduser()))
    elif root is None and include_roo_code:
        gs = _pick_config_dir(Path("Code/User/globalStorage"))
        bases.append(("roo-code", gs / "rooveterinaryinc.roo-cline" / "tasks"))

    for src_name, base in bases:
        if not base.exists():
            continue
        mtime_cache = _load_source_mtimes(con, src_name)
        label = "Roo Code" if src_name == "roo-code" else "Cline"
        for hist in sorted(base.glob("*/api_conversation_history.json")):
            try:
                mtime = hist.stat().st_mtime
                task_id = hist.parent.name
                chat_id = f"{src_name}:{task_id}"
                if _is_mtime_current(mtime_cache, chat_id, mtime):
                    stats["skipped"] += 1
                    continue

                raw = json.loads(hist.read_text(encoding="utf-8", errors="replace"))
                if not isinstance(raw, list) or not raw:
                    stats["skipped"] += 1
                    continue
                msgs = []
                for turn in raw:
                    if not isinstance(turn, dict):
                        continue
                    role = "user" if turn.get("role") == "user" else "assistant"
                    content = turn.get("content")
                    text = ""
                    if isinstance(content, str):
                        text = content
                    elif isinstance(content, list):
                        parts = [str(p.get("text") or "") for p in content if isinstance(p, dict) and p.get("type") == "text"]
                        text = "\n".join(x for x in parts if x).strip()
                    clean_txt = redact_secrets(text.strip())
                    if clean_txt:
                        msgs.append({"role": role, "text": clean_txt[:8000]})
                if not msgs:
                    stats["skipped"] += 1
                    continue
                title = f"{label}: {msgs[0]['text'].splitlines()[0][:72]}"
                ok, info = ingest_payload(con, {
                    "id": chat_id,
                    "source": src_name,
                    "title": title,
                    "workspace": workspace,
                    "messages": msgs,
                })
                if ok and not str(info).startswith("censored-"):
                    _mark_mtime(con, chat_id, mtime, str(hist), commit=False)
                    stats["new"] += 1
                else:
                    stats["skipped"] += 1
            except Exception as exc:
                print(f"[watchers.{src_name}] failed on {hist}: {exc}", file=sys.stderr)
                stats["failed"] += 1
    if stats["new"] > 0:
        con.commit()
    return stats


def watch_lm_studio(con, root: Path | None = None, workspace: str = "default") -> dict[str, int]:
    """Ingest LM Studio local conversations (~/.lmstudio/conversations/**/*.conversation.json)."""
    base = Path(root).expanduser() if root is not None else (Path.home() / ".lmstudio" / "conversations")
    stats = {"new": 0, "skipped": 0, "failed": 0}
    if not base.exists():
        return stats
    mtime_cache = _load_source_mtimes(con, "lmstudio")
    for cf in sorted(base.rglob("*.conversation.json")):
        try:
            mtime = cf.stat().st_mtime
            _path_h = hashlib.sha1(str(cf.resolve()).encode("utf-8", errors="replace")).hexdigest()[:8]
            chat_id = f"lmstudio:{cf.stem}-{_path_h}"
            if _is_mtime_current(mtime_cache, chat_id, mtime):
                stats["skipped"] += 1
                continue

            data = json.loads(cf.read_text(encoding="utf-8", errors="replace"))
            raw_msgs = data.get("messages") if isinstance(data, dict) else []
            if not isinstance(raw_msgs, list) or not raw_msgs:
                stats["skipped"] += 1
                continue
            msgs = []
            for m in raw_msgs:
                if not isinstance(m, dict):
                    continue
                versions = m.get("versions") if isinstance(m.get("versions"), list) else []
                if versions:
                    sel_idx = m.get("currentlySelected")
                    if isinstance(sel_idx, int) and 0 <= sel_idx < len(versions):
                        sel = versions[sel_idx]
                    else:
                        sel = versions[-1]
                    if not isinstance(sel, dict):
                        sel = m
                else:
                    sel = m
                role = "user" if str(sel.get("role") or m.get("role") or "").lower() == "user" else "assistant"
                content = sel.get("content")
                if isinstance(content, list):
                    text = "\n".join(str(p.get("text") or "") for p in content if isinstance(p, dict)).strip()
                else:
                    text = str(content or "").strip()
                clean_txt = redact_secrets(text)
                if clean_txt:
                    msgs.append({"role": role, "text": clean_txt[:8000]})
            if not msgs:
                stats["skipped"] += 1
                continue
            title = str(data.get("name") or "").strip() or f"LM Studio: {msgs[0]['text'].splitlines()[0][:64]}"
            ok, info = ingest_payload(con, {
                "id": chat_id,
                "source": "lmstudio",
                "title": title,
                "workspace": workspace,
                "messages": msgs,
            })
            if ok and not str(info).startswith("censored-"):
                _mark_mtime(con, chat_id, mtime, str(cf), commit=False)
                stats["new"] += 1
            else:
                stats["skipped"] += 1
        except Exception as exc:
            print(f"[watchers.lm_studio] failed on {cf}: {exc}", file=sys.stderr)
            stats["failed"] += 1
    if stats["new"] > 0:
        con.commit()
    return stats


def _default_jan_threads_dir() -> Path:
    home = Path.home()
    if sys.platform == "win32" or os.name == "nt":
        appdata = Path(os.environ.get("APPDATA") or (home / "AppData" / "Roaming"))
        return appdata / "Jan" / "data" / "threads"
    if sys.platform == "darwin":
        return home / "Library" / "Application Support" / "Jan" / "data" / "threads"
    xdg_data = Path(os.environ.get("XDG_DATA_HOME") or (home / ".local" / "share"))
    return xdg_data / "Jan" / "data" / "threads"


def watch_jan(con, root: Path | None = None, workspace: str = "default") -> dict[str, int]:
    """Ingest Jan local conversations (<Jan>/data/threads/*/messages.jsonl + thread.json)."""
    base = Path(root).expanduser() if root is not None else _default_jan_threads_dir()
    stats = {"new": 0, "skipped": 0, "failed": 0}
    if not base.exists():
        return stats
    mtime_cache = _load_source_mtimes(con, "jan")
    for msg_file in sorted(base.glob("*/messages.jsonl")):
        try:
            thread_dir = msg_file.parent
            mtime = msg_file.stat().st_mtime
            chat_id = f"jan:{thread_dir.name}"
            if _is_mtime_current(mtime_cache, chat_id, mtime):
                stats["skipped"] += 1
                continue
            msgs = []
            with msg_file.open("r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(obj, dict):
                        continue
                    raw_role = str(obj.get("role") or "").lower()
                    if raw_role not in ("user", "assistant", "human", "model"):
                        continue
                    role = "user" if raw_role in ("user", "human") else "assistant"
                    txt = redact_secrets(_extract_text_content(obj.get("content") or obj.get("text") or ""))
                    if txt:
                        msgs.append({"role": role, "text": txt[:8000]})
            if not msgs:
                stats["skipped"] += 1
                continue
            title = ""
            meta_file = thread_dir / "thread.json"
            if meta_file.is_file():
                try:
                    meta = json.loads(meta_file.read_text(encoding="utf-8", errors="replace"))
                    if isinstance(meta, dict):
                        title = str(meta.get("title") or meta.get("metadata", {}).get("title") or "").strip()
                except Exception:
                    title = ""
            if not title:
                title = f"Jan: {msgs[0]['text'].splitlines()[0][:64]}"
            ok, info = ingest_payload(con, {
                "id": chat_id,
                "source": "jan",
                "title": title,
                "workspace": workspace,
                "messages": msgs,
            })
            if ok and not str(info).startswith("censored-"):
                _mark_mtime(con, chat_id, mtime, str(msg_file), commit=False)
                stats["new"] += 1
            else:
                stats["skipped"] += 1
        except Exception as exc:
            print(f"[watchers.jan] failed on {msg_file}: {exc}", file=sys.stderr)
            stats["failed"] += 1
    if stats["new"] > 0:
        con.commit()
    return stats


def watch_continue_dev(con, root: Path | None = None, workspace: str = "default") -> dict[str, int]:
    """Ingest Continue.dev session JSON logs (~/.continue/sessions/*.json)."""
    base = Path(root).expanduser() if root is not None else (Path.home() / ".continue" / "sessions")
    stats = {"new": 0, "skipped": 0, "failed": 0}
    if not base.exists():
        return stats
    mtime_cache = _load_source_mtimes(con, "continue-dev")
    for sf in sorted(base.glob("*.json")):
        if sf.name == "sessions.json":
            continue
        try:
            mtime = sf.stat().st_mtime
            chat_id = f"continue-dev:{sf.stem}"
            if _is_mtime_current(mtime_cache, chat_id, mtime):
                stats["skipped"] += 1
                continue
            data = json.loads(sf.read_text(encoding="utf-8", errors="replace"))
            if not isinstance(data, dict):
                stats["skipped"] += 1
                continue
            history = data.get("history") if isinstance(data.get("history"), list) else []
            msgs = []
            for item in history:
                if not isinstance(item, dict):
                    continue
                m = item.get("message") if isinstance(item.get("message"), dict) else item
                raw_role = str(m.get("role") or "").lower()
                if raw_role not in ("user", "assistant", "human", "model"):
                    continue
                role = "user" if raw_role in ("user", "human") else "assistant"
                txt = redact_secrets(_extract_text_content(m.get("content") or ""))
                if txt:
                    msgs.append({"role": role, "text": txt[:8000]})
            if not msgs:
                stats["skipped"] += 1
                continue
            title = str(data.get("title") or "").strip() or f"Continue: {msgs[0]['text'].splitlines()[0][:64]}"
            ok, info = ingest_payload(con, {
                "id": chat_id,
                "source": "continue-dev",
                "title": title,
                "workspace": workspace,
                "messages": msgs,
            })
            if ok and not str(info).startswith("censored-"):
                _mark_mtime(con, chat_id, mtime, str(sf), commit=False)
                stats["new"] += 1
            else:
                stats["skipped"] += 1
        except Exception as exc:
            print(f"[watchers.continue_dev] failed on {sf}: {exc}", file=sys.stderr)
            stats["failed"] += 1
    if stats["new"] > 0:
        con.commit()
    return stats


def _default_open_webui_db() -> Path:
    home = Path.home()
    candidates = [
        home / ".open-webui" / "webui.db",
        _pick_config_dir(Path("open-webui/webui.db")),
    ]
    for c in candidates:
        if c.exists():
            return c
    return candidates[0]


def watch_open_webui(con, root: Path | None = None, workspace: str = "default") -> dict[str, int]:
    """Ingest Open WebUI / Ollama local conversations from SQLite webui.db (read-only)."""
    target = Path(root).expanduser() if root is not None else _default_open_webui_db()
    db_path = (target / "webui.db") if target.is_dir() else target
    stats = {"new": 0, "skipped": 0, "failed": 0}
    if not db_path.is_file():
        return stats
    mtime_cache = _load_source_mtimes(con, "open-webui")
    ro_con = None
    try:
        ro_con = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
        ro_con.row_factory = sqlite3.Row
        rows = ro_con.execute("SELECT id, title, chat, updated_at FROM chat").fetchall()
        for row in rows:
            try:
                raw_id = str(row["id"])
                chat_id = f"open-webui:{raw_id}"
                upd = float(row["updated_at"] or 0)
                if _is_mtime_current(mtime_cache, chat_id, upd):
                    stats["skipped"] += 1
                    continue
                payload = json.loads(row["chat"]) if isinstance(row["chat"], str) else {}
                if not isinstance(payload, dict):
                    stats["skipped"] += 1
                    continue
                raw_msgs = payload.get("messages")
                if not isinstance(raw_msgs, list):
                    hist_msgs = (payload.get("history") or {}).get("messages")
                    raw_msgs = list(hist_msgs.values()) if isinstance(hist_msgs, dict) else []
                msgs = []
                for m in raw_msgs:
                    if not isinstance(m, dict):
                        continue
                    raw_role = str(m.get("role") or "").lower()
                    if raw_role not in ("user", "assistant", "human", "model"):
                        continue
                    role = "user" if raw_role in ("user", "human") else "assistant"
                    txt = redact_secrets(_extract_text_content(m.get("content") or ""))
                    if txt:
                        msgs.append({"role": role, "text": txt[:8000]})
                if not msgs:
                    stats["skipped"] += 1
                    continue
                title = str(row["title"] or payload.get("title") or "").strip() or f"Open WebUI: {msgs[0]['text'].splitlines()[0][:64]}"
                ok, info = ingest_payload(con, {
                    "id": chat_id,
                    "source": "open-webui",
                    "title": title,
                    "workspace": workspace,
                    "messages": msgs,
                })
                if ok and not str(info).startswith("censored-"):
                    _mark_mtime(con, chat_id, upd, str(db_path), commit=False)
                    stats["new"] += 1
                else:
                    stats["skipped"] += 1
            except Exception as exc:
                print(f"[watchers.open_webui] failed on chat row: {exc}", file=sys.stderr)
                stats["failed"] += 1
    except Exception as exc:
        print(f"[watchers.open_webui] failed opening {db_path}: {exc}", file=sys.stderr)
        stats["failed"] += 1
    finally:
        if ro_con is not None:
            ro_con.close()
    if stats["new"] > 0:
        con.commit()
    return stats


def _default_ollama_desktop_db() -> Path:
    """Return the default Ollama Desktop SQLite database path."""
    home = Path.home()
    local_app = Path(os.environ.get("LOCALAPPDATA") or (home / "AppData" / "Local"))
    candidates = [
        local_app / "Ollama" / "db.sqlite",
        home / "Library" / "Application Support" / "Ollama" / "db.sqlite",
        home / ".local" / "share" / "ollama" / "db.sqlite",
    ]
    for c in candidates:
        if c.exists():
            return c
    return candidates[0] if sys.platform == "win32" else (candidates[1] if sys.platform == "darwin" else candidates[2])


def watch_ollama_desktop(con, root: Path | None = None, workspace: str = "default") -> dict[str, int]:
    """Ingest standalone Ollama Desktop conversations from db.sqlite (read-only)."""
    target = Path(root).expanduser() if root is not None else _default_ollama_desktop_db()
    db_path = (target / "db.sqlite") if target.is_dir() else target
    stats = {"new": 0, "skipped": 0, "failed": 0}
    if not db_path.is_file():
        return stats
    mtime_cache = _load_source_mtimes(con, "ollama")
    ro_con = None
    try:
        ro_con = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
        ro_con.row_factory = sqlite3.Row
        tables = {r[0] for r in ro_con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if "chats" not in tables and "messages" not in tables:
            return stats
        if "chats" in tables and "messages" in tables:
            chat_cols = {r[1] for r in ro_con.execute("PRAGMA table_info(chats)").fetchall()}
            msg_cols = {r[1] for r in ro_con.execute("PRAGMA table_info(messages)").fetchall()}
            if "id" not in chat_cols or "content" not in msg_cols:
                return stats
            fk_col = "chat_id" if "chat_id" in msg_cols else ("conversation_id" if "conversation_id" in msg_cols else "")
            if not fk_col:
                return stats
            role_col = "role" if "role" in msg_cols else ""
            order_col = "created_at" if "created_at" in msg_cols else ("id" if "id" in msg_cols else "rowid")
            title_col = "title" if "title" in chat_cols else ("name" if "name" in chat_cols else "")
            upd_col = "updated_at" if "updated_at" in chat_cols else ("created_at" if "created_at" in chat_cols else "")
            sel_cols = ["id"] + ([title_col] if title_col else []) + ([upd_col] if upd_col else [])
            rows = ro_con.execute(f"SELECT {', '.join(sel_cols)} FROM chats").fetchall()
            wal_path = db_path.with_name(db_path.name + "-wal")
            db_mtime = max(db_path.stat().st_mtime, wal_path.stat().st_mtime) if wal_path.is_file() else db_path.stat().st_mtime
            for row in rows:
                try:
                    raw_id = str(row["id"])
                    chat_id = f"ollama:{raw_id}"
                    upd = db_mtime
                    if upd_col and row[upd_col] is not None:
                        try:
                            upd = float(row[upd_col])
                        except (TypeError, ValueError):
                            upd = db_mtime
                    if _is_mtime_current(mtime_cache, chat_id, upd):
                        stats["skipped"] += 1
                        continue
                    msg_rows = ro_con.execute(
                        f"SELECT {role_col + ', ' if role_col else ''}content FROM messages WHERE {fk_col} = ? ORDER BY {order_col} ASC",
                        (row["id"],),
                    ).fetchall()
                    msgs = []
                    for mr in msg_rows:
                        raw_role = str(mr["role"] if role_col else "assistant").lower()
                        role = "user" if raw_role in ("user", "human") else "assistant"
                        txt = redact_secrets(_extract_text_content(mr["content"] or ""))
                        if txt:
                            msgs.append({"role": role, "text": txt[:8000]})
                    if not msgs:
                        stats["skipped"] += 1
                        continue
                    raw_title = str(row[title_col] or "").strip() if title_col else ""
                    title = raw_title or f"Ollama: {msgs[0]['text'].splitlines()[0][:64]}"
                    ok, info = ingest_payload(con, {
                        "id": chat_id,
                        "source": "ollama",
                        "title": title,
                        "workspace": workspace,
                        "messages": msgs,
                    })
                    if ok and not str(info).startswith("censored-"):
                        _mark_mtime(con, chat_id, upd, str(db_path), commit=False)
                        stats["new"] += 1
                    else:
                        stats["skipped"] += 1
                except Exception as exc:
                    print(f"[watchers.ollama_desktop] failed on chat row: {exc}", file=sys.stderr)
                    stats["failed"] += 1
    except Exception as exc:
        print(f"[watchers.ollama_desktop] failed opening {db_path}: {exc}", file=sys.stderr)
        stats["failed"] += 1
    finally:
        if ro_con is not None:
            ro_con.close()
    if stats["new"] > 0:
        con.commit()
    return stats


def _default_anything_llm_db() -> Path:
    """Return the default AnythingLLM Desktop SQLite database path."""
    home = Path.home()
    appdata = Path(os.environ.get("APPDATA") or (home / "AppData" / "Roaming"))
    xdg_config = Path(os.environ.get("XDG_CONFIG_HOME") or (home / ".config"))
    candidates = [
        appdata / "anythingllm-desktop" / "storage" / "anythingllm.db",
        home / "Library" / "Application Support" / "anythingllm-desktop" / "storage" / "anythingllm.db",
        xdg_config / "anythingllm-desktop" / "storage" / "anythingllm.db",
    ]
    for c in candidates:
        if c.exists():
            return c
    return candidates[0] if sys.platform == "win32" else (candidates[1] if sys.platform == "darwin" else candidates[2])


def watch_anything_llm(con, root: Path | None = None, workspace: str = "default") -> dict[str, int]:
    """Ingest AnythingLLM Desktop conversations from anythingllm.db (read-only)."""
    target = Path(root).expanduser() if root is not None else _default_anything_llm_db()
    db_path = (target / "anythingllm.db") if target.is_dir() else target
    stats = {"new": 0, "skipped": 0, "failed": 0}
    if not db_path.is_file():
        return stats
    mtime_cache = _load_source_mtimes(con, "anythingllm")
    ro_con = None
    try:
        ro_con = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
        ro_con.row_factory = sqlite3.Row
        tables = {r[0] for r in ro_con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if "workspace_chats" not in tables:
            return stats
        ws_names: dict[int, str] = {}
        if "workspaces" in tables:
            for wr in ro_con.execute("SELECT id, name, slug FROM workspaces").fetchall():
                ws_names[int(wr["id"])] = str(wr["name"] or wr["slug"] or f"Workspace {wr['id']}").strip()
        thread_names: dict[int, str] = {}
        if "workspace_threads" in tables:
            for tr in ro_con.execute("SELECT id, name FROM workspace_threads").fetchall():
                thread_names[int(tr["id"])] = str(tr["name"] or "").strip()
        chat_cols = {r[1] for r in ro_con.execute("PRAGMA table_info(workspace_chats)").fetchall()}
        thread_expr = "thread_id" if "thread_id" in chat_cols else "NULL AS thread_id"
        rows = ro_con.execute(
            f"SELECT id, workspaceId, {thread_expr}, prompt, response, createdAt FROM workspace_chats ORDER BY id ASC"
        ).fetchall()
        grouped: dict[tuple[int, int], list[sqlite3.Row]] = {}
        for row in rows:
            ws_id = int(row["workspaceId"] or 0)
            th_id = int(row["thread_id"] or 0) if row["thread_id"] is not None else 0
            grouped.setdefault((ws_id, th_id), []).append(row)
        wal_path = db_path.with_name(db_path.name + "-wal")
        db_mtime = max(db_path.stat().st_mtime, wal_path.stat().st_mtime) if wal_path.is_file() else db_path.stat().st_mtime
        for (ws_id, th_id), turns in grouped.items():
            try:
                chat_id = f"anythingllm:{ws_id}:{th_id}"
                if _is_mtime_current(mtime_cache, chat_id, db_mtime):
                    stats["skipped"] += 1
                    continue
                msgs = []
                for t in turns:
                    p_txt = redact_secrets(str(t["prompt"] or "").strip())
                    if p_txt:
                        msgs.append({"role": "user", "text": p_txt[:8000]})
                    raw_resp = t["response"]
                    r_txt = ""
                    if isinstance(raw_resp, str) and raw_resp.strip():
                        try:
                            parsed = json.loads(raw_resp)
                            if isinstance(parsed, dict):
                                r_txt = str(parsed.get("text") or "").strip()
                            else:
                                r_txt = raw_resp.strip()
                        except Exception:
                            r_txt = raw_resp.strip()
                    r_txt = redact_secrets(r_txt)
                    if r_txt:
                        msgs.append({"role": "assistant", "text": r_txt[:8000]})
                if not msgs:
                    stats["skipped"] += 1
                    continue
                ws_label = ws_names.get(ws_id) or f"Workspace {ws_id}"
                th_label = thread_names.get(th_id, "")
                title = f"AnythingLLM ({ws_label}): {th_label}" if th_label else f"AnythingLLM ({ws_label}): {msgs[0]['text'].splitlines()[0][:56]}"
                ok, info = ingest_payload(con, {
                    "id": chat_id,
                    "source": "anythingllm",
                    "title": title,
                    "workspace": workspace,
                    "messages": msgs,
                })
                if ok and not str(info).startswith("censored-"):
                    _mark_mtime(con, chat_id, db_mtime, str(db_path), commit=False)
                    stats["new"] += 1
                else:
                    stats["skipped"] += 1
            except Exception as exc:
                print(f"[watchers.anything_llm] failed on thread {(ws_id, th_id)}: {exc}", file=sys.stderr)
                stats["failed"] += 1
    except Exception as exc:
        print(f"[watchers.anything_llm] failed opening {db_path}: {exc}", file=sys.stderr)
        stats["failed"] += 1
    finally:
        if ro_con is not None:
            ro_con.close()
    if stats["new"] > 0:
        con.commit()
    return stats


def _default_bionic_dir() -> Path:
    """Return the default LM Studio Bionic session directory."""
    home = Path.home()
    candidates = [
        home / ".lmstudio" / "bionic",
        home / ".lmstudio" / "sessions",
    ]
    for c in candidates:
        if c.exists():
            return c
    return candidates[0]


def watch_lm_studio_bionic(con, root: Path | None = None, workspace: str = "default") -> dict[str, int]:
    """Ingest LM Studio Bionic session JSON/JSONL transcripts if present."""
    base = Path(root).expanduser() if root is not None else _default_bionic_dir()
    stats = {"new": 0, "skipped": 0, "failed": 0}
    if not base.exists():
        return stats
    mtime_cache = _load_source_mtimes(con, "bionic")
    for cf in sorted(p for p in base.rglob("*") if p.is_file() and p.suffix.lower() in (".json", ".jsonl")):
        try:
            mtime = cf.stat().st_mtime
            _path_h = hashlib.sha1(str(cf.resolve()).encode("utf-8", errors="replace")).hexdigest()[:8]
            chat_id = f"bionic:{cf.stem}-{_path_h}"
            if _is_mtime_current(mtime_cache, chat_id, mtime):
                stats["skipped"] += 1
                continue
            msgs = []
            title = ""
            if cf.suffix.lower() == ".jsonl":
                for ln in cf.read_text(encoding="utf-8", errors="replace").splitlines():
                    ln = ln.strip()
                    if not ln:
                        continue
                    try:
                        obj = json.loads(ln)
                    except Exception:
                        continue
                    if not isinstance(obj, dict):
                        continue
                    raw_role = str(obj.get("role") or "").lower()
                    if raw_role not in ("user", "assistant", "human", "model"):
                        continue
                    role = "user" if raw_role in ("user", "human") else "assistant"
                    txt = redact_secrets(_extract_text_content(obj.get("content") or obj.get("text") or ""))
                    if txt:
                        msgs.append({"role": role, "text": txt[:8000]})
            else:
                data = json.loads(cf.read_text(encoding="utf-8", errors="replace"))
                if not isinstance(data, dict):
                    stats["skipped"] += 1
                    continue
                raw_msgs = data.get("messages")
                if not isinstance(raw_msgs, list):
                    stats["skipped"] += 1
                    continue
                title = str(data.get("name") or data.get("title") or "").strip()
                for m in raw_msgs:
                    if not isinstance(m, dict):
                        continue
                    raw_role = str(m.get("role") or "").lower()
                    if raw_role not in ("user", "assistant", "human", "model"):
                        continue
                    role = "user" if raw_role in ("user", "human") else "assistant"
                    txt = redact_secrets(_extract_text_content(m.get("content") or m.get("text") or ""))
                    if txt:
                        msgs.append({"role": role, "text": txt[:8000]})
            if not msgs:
                stats["skipped"] += 1
                continue
            final_title = title or f"Bionic: {msgs[0]['text'].splitlines()[0][:64]}"
            ok, info = ingest_payload(con, {
                "id": chat_id,
                "source": "bionic",
                "title": final_title,
                "workspace": workspace,
                "messages": msgs,
            })
            if ok and not str(info).startswith("censored-"):
                _mark_mtime(con, chat_id, mtime, str(cf), commit=False)
                stats["new"] += 1
            else:
                stats["skipped"] += 1
        except Exception as exc:
            print(f"[watchers.lm_studio_bionic] failed on {cf}: {exc}", file=sys.stderr)
            stats["failed"] += 1
    if stats["new"] > 0:
        con.commit()
    return stats


def _default_msty_db() -> Path:
    """Return the default Msty Desktop SQLite database path (msty.db)."""
    home = Path.home()
    appdata = Path(os.environ.get("APPDATA") or (home / "AppData" / "Roaming"))
    xdg_config = Path(os.environ.get("XDG_CONFIG_HOME") or (home / ".config"))
    candidates = [
        appdata / "Msty" / "msty.db",
        home / "Library" / "Application Support" / "Msty" / "msty.db",
        xdg_config / "Msty" / "msty.db",
    ]
    for c in candidates:
        if c.exists():
            return c
    return candidates[0] if sys.platform == "win32" else (candidates[1] if sys.platform == "darwin" else candidates[2])


def _ingest_generic_sqlite_chats(
    con,
    db_path: Path,
    source: str,
    label: str,
    workspace: str = "default",
) -> dict[str, int]:
    """Read-only SQLite chat extractor that adapts to common chat/message schemas."""
    stats = {"new": 0, "skipped": 0, "failed": 0}
    if not db_path.is_file():
        return stats
    mtime_cache = _load_source_mtimes(con, source)
    ro_con = None
    try:
        ro_con = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
        ro_con.row_factory = sqlite3.Row
        tables = {r[0] for r in ro_con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        wal_path = db_path.with_name(db_path.name + "-wal")
        db_mtime = max(db_path.stat().st_mtime, wal_path.stat().st_mtime) if wal_path.is_file() else db_path.stat().st_mtime

        chat_tbl = next((t for t in ("chats", "conversations", "chat", "sessions", "threads") if t in tables), "")
        msg_tbl = next((t for t in ("messages", "chat_messages", "conversation_messages", "message") if t in tables), "")

        if chat_tbl and msg_tbl:
            chat_cols = {r[1] for r in ro_con.execute(f"PRAGMA table_info({chat_tbl})").fetchall()}
            msg_cols = {r[1] for r in ro_con.execute(f"PRAGMA table_info({msg_tbl})").fetchall()}
            fk_col = next((c for c in ("chat_id", "conversation_id", "session_id", "thread_id", "chatId", "conversationId") if c in msg_cols), "")
            txt_col = next((c for c in ("content", "text", "message", "body") if c in msg_cols), "")
            if fk_col and txt_col and "id" in chat_cols:
                role_col = next((c for c in ("role", "sender", "author", "type") if c in msg_cols), "")
                order_col = next((c for c in ("created_at", "createdAt", "timestamp", "id") if c in msg_cols), "rowid")
                title_col = next((c for c in ("title", "name", "subject") if c in chat_cols), "")
                upd_col = next((c for c in ("updated_at", "updatedAt", "created_at", "createdAt") if c in chat_cols), "")
                sel_cols = ["id"] + ([title_col] if title_col else []) + ([upd_col] if upd_col else [])
                rows = ro_con.execute(f"SELECT {', '.join(sel_cols)} FROM {chat_tbl}").fetchall()
                for row in rows:
                    try:
                        raw_id = str(row["id"])
                        chat_id = f"{source}:{raw_id}"
                        upd = db_mtime
                        if upd_col and row[upd_col] is not None:
                            try:
                                upd = float(row[upd_col])
                            except (TypeError, ValueError):
                                upd = db_mtime
                        if _is_mtime_current(mtime_cache, chat_id, upd):
                            stats["skipped"] += 1
                            continue
                        m_sel = (f"{role_col}, " if role_col else "") + txt_col
                        msg_rows = ro_con.execute(
                            f"SELECT {m_sel} FROM {msg_tbl} WHERE {fk_col} = ? ORDER BY {order_col} ASC",
                            (row["id"],),
                        ).fetchall()
                        msgs = []
                        for mr in msg_rows:
                            raw_role = str(mr[role_col] if role_col else "assistant").lower()
                            role = "user" if raw_role in ("user", "human", "prompt") else "assistant"
                            txt = redact_secrets(_extract_text_content(mr[txt_col] or ""))
                            if txt:
                                msgs.append({"role": role, "text": txt[:8000]})
                        if not msgs:
                            stats["skipped"] += 1
                            continue
                        raw_title = str(row[title_col] or "").strip() if title_col else ""
                        title = raw_title or f"{label}: {msgs[0]['text'].splitlines()[0][:64]}"
                        ok, info = ingest_payload(con, {
                            "id": chat_id,
                            "source": source,
                            "title": title,
                            "workspace": workspace,
                            "messages": msgs,
                        })
                        if ok and not str(info).startswith("censored-"):
                            _mark_mtime(con, chat_id, upd, str(db_path), commit=False)
                            stats["new"] += 1
                        else:
                            stats["skipped"] += 1
                    except Exception as exc:
                        print(f"[watchers.{source}] failed on chat row: {exc}", file=sys.stderr)
                        stats["failed"] += 1
        elif chat_tbl:
            chat_cols = {r[1] for r in ro_con.execute(f"PRAGMA table_info({chat_tbl})").fetchall()}
            blob_col = next((c for c in ("chat", "messages", "data", "content", "payload") if c in chat_cols), "")
            if blob_col and "id" in chat_cols:
                title_col = next((c for c in ("title", "name") if c in chat_cols), "")
                upd_col = next((c for c in ("updated_at", "updatedAt", "created_at", "createdAt") if c in chat_cols), "")
                sel_cols = ["id", blob_col] + ([title_col] if title_col else []) + ([upd_col] if upd_col else [])
                rows = ro_con.execute(f"SELECT {', '.join(sel_cols)} FROM {chat_tbl}").fetchall()
                for row in rows:
                    try:
                        raw_id = str(row["id"])
                        chat_id = f"{source}:{raw_id}"
                        upd = db_mtime
                        if upd_col and row[upd_col] is not None:
                            try:
                                upd = float(row[upd_col])
                            except (TypeError, ValueError):
                                upd = db_mtime
                        if _is_mtime_current(mtime_cache, chat_id, upd):
                            stats["skipped"] += 1
                            continue
                        raw_blob = row[blob_col]
                        parsed = json.loads(raw_blob) if isinstance(raw_blob, str) else raw_blob
                        raw_msgs = parsed if isinstance(parsed, list) else (parsed.get("messages") if isinstance(parsed, dict) else [])
                        if not isinstance(raw_msgs, list):
                            stats["skipped"] += 1
                            continue
                        msgs = []
                        for m in raw_msgs:
                            if not isinstance(m, dict):
                                continue
                            raw_role = str(m.get("role") or m.get("sender") or "").lower()
                            role = "user" if raw_role in ("user", "human", "prompt") else "assistant"
                            txt = redact_secrets(_extract_text_content(m.get("content") or m.get("text") or ""))
                            if txt:
                                msgs.append({"role": role, "text": txt[:8000]})
                        if not msgs:
                            stats["skipped"] += 1
                            continue
                        raw_title = str(row[title_col] or "").strip() if title_col else ""
                        title = raw_title or f"{label}: {msgs[0]['text'].splitlines()[0][:64]}"
                        ok, info = ingest_payload(con, {
                            "id": chat_id,
                            "source": source,
                            "title": title,
                            "workspace": workspace,
                            "messages": msgs,
                        })
                        if ok and not str(info).startswith("censored-"):
                            _mark_mtime(con, chat_id, upd, str(db_path), commit=False)
                            stats["new"] += 1
                        else:
                            stats["skipped"] += 1
                    except Exception as exc:
                        print(f"[watchers.{source}] failed on blob row: {exc}", file=sys.stderr)
                        stats["failed"] += 1
    except Exception as exc:
        print(f"[watchers.{source}] failed opening {db_path}: {exc}", file=sys.stderr)
        stats["failed"] += 1
    finally:
        if ro_con is not None:
            ro_con.close()
    if stats["new"] > 0:
        con.commit()
    return stats


def watch_msty(con, root: Path | None = None, workspace: str = "default") -> dict[str, int]:
    """Ingest Msty Desktop conversations from msty.db (read-only)."""
    target = Path(root).expanduser() if root is not None else _default_msty_db()
    db_path = (target / "msty.db") if target.is_dir() else target
    return _ingest_generic_sqlite_chats(con, db_path, source="msty", label="Msty", workspace=workspace)


def _default_gpt4all_dir() -> Path:
    """Return the default GPT4All data directory (holds saved chats and localdocs)."""
    home = Path.home()
    local_app = Path(os.environ.get("LOCALAPPDATA") or (home / "AppData" / "Local"))
    candidates = [
        local_app / "nomic.ai" / "GPT4All",
        home / "Library" / "Application Support" / "nomic.ai" / "GPT4All",
        home / ".local" / "share" / "nomic.ai" / "GPT4All",
    ]
    for c in candidates:
        if c.exists():
            return c
    return candidates[0] if sys.platform == "win32" else (candidates[1] if sys.platform == "darwin" else candidates[2])


def watch_gpt4all(con, root: Path | None = None, workspace: str = "default") -> dict[str, int]:
    """Ingest GPT4All local chat transcripts (*.json / *.chat) from the GPT4All data folder."""
    base = Path(root).expanduser() if root is not None else _default_gpt4all_dir()
    stats = {"new": 0, "skipped": 0, "failed": 0}
    if not base.exists():
        return stats
    mtime_cache = _load_source_mtimes(con, "gpt4all")
    candidates = sorted(p for p in base.rglob("*") if p.is_file() and p.suffix.lower() in (".chat", ".json"))
    for cf in candidates:
        try:
            name_low = cf.name.lower()
            if name_low.startswith(("models", "settings", "config")):
                continue
            mtime = cf.stat().st_mtime
            _path_h = hashlib.sha1(str(cf.resolve()).encode("utf-8", errors="replace")).hexdigest()[:8]
            chat_id = f"gpt4all:{cf.stem}-{_path_h}"
            if _is_mtime_current(mtime_cache, chat_id, mtime):
                stats["skipped"] += 1
                continue
            raw_text = cf.read_text(encoding="utf-8", errors="replace").strip()
            if not raw_text or not raw_text.startswith(("{", "[")):
                stats["skipped"] += 1
                continue
            data = json.loads(raw_text)
            raw_msgs = data if isinstance(data, list) else (data.get("messages") or data.get("chat") or [] if isinstance(data, dict) else [])
            if not isinstance(raw_msgs, list) or not raw_msgs:
                stats["skipped"] += 1
                continue
            msgs = []
            for m in raw_msgs:
                if not isinstance(m, dict):
                    continue
                raw_role = str(m.get("role") or ("user" if m.get("name") == "Prompt" else "assistant")).lower()
                role = "user" if raw_role in ("user", "human", "prompt") else "assistant"
                txt = redact_secrets(_extract_text_content(m.get("content") or m.get("value") or m.get("text") or ""))
                if txt:
                    msgs.append({"role": role, "text": txt[:8000]})
            if not msgs:
                stats["skipped"] += 1
                continue
            title = (str(data.get("name") or data.get("title") or "").strip() if isinstance(data, dict) else "") or f"GPT4All: {msgs[0]['text'].splitlines()[0][:64]}"
            ok, info = ingest_payload(con, {
                "id": chat_id,
                "source": "gpt4all",
                "title": title,
                "workspace": workspace,
                "messages": msgs,
            })
            if ok and not str(info).startswith("censored-"):
                _mark_mtime(con, chat_id, mtime, str(cf), commit=False)
                stats["new"] += 1
            else:
                stats["skipped"] += 1
        except Exception as exc:
            print(f"[watchers.gpt4all] failed on {cf}: {exc}", file=sys.stderr)
            stats["failed"] += 1
    if stats["new"] > 0:
        con.commit()
    return stats


def _default_askimo_db() -> Path:
    """Return the default Askimo Desktop SQLite database path (~/.askimo/askimo.db)."""
    return Path.home() / ".askimo" / "askimo.db"


def watch_askimo(con, root: Path | None = None, workspace: str = "default") -> dict[str, int]:
    """Ingest Askimo Desktop conversations from ~/.askimo/askimo.db (read-only)."""
    target = Path(root).expanduser() if root is not None else _default_askimo_db()
    db_path = (target / "askimo.db") if target.is_dir() else target
    return _ingest_generic_sqlite_chats(con, db_path, source="askimo", label="Askimo", workspace=workspace)


def watch_kilo_code(con, root: Path | None = None, workspace: str = "default") -> dict[str, int]:
    """Ingest Kilo Code (VS Code) task conversations (api_conversation_history.json)."""
    base = Path(root).expanduser() if root is not None else _pick_config_dir(Path("Code/User/globalStorage/kilocode.kilo-code/tasks"))
    stats = {"new": 0, "skipped": 0, "failed": 0}
    if not base.exists():
        return stats
    mtime_cache = _load_source_mtimes(con, "kilo-code")
    for hist in sorted(base.glob("*/api_conversation_history.json")):
        try:
            mtime = hist.stat().st_mtime
            chat_id = f"kilo-code:{hist.parent.name}"
            if _is_mtime_current(mtime_cache, chat_id, mtime):
                stats["skipped"] += 1
                continue
            raw = json.loads(hist.read_text(encoding="utf-8", errors="replace"))
            if not isinstance(raw, list) or not raw:
                stats["skipped"] += 1
                continue
            msgs = []
            for turn in raw:
                if not isinstance(turn, dict):
                    continue
                role = "user" if turn.get("role") == "user" else "assistant"
                content = turn.get("content")
                if isinstance(content, str):
                    text = content
                elif isinstance(content, list):
                    parts = [str(p.get("text") or "") for p in content if isinstance(p, dict) and p.get("type") == "text"]
                    text = "\n".join(x for x in parts if x).strip()
                else:
                    text = ""
                clean_txt = redact_secrets(text.strip())
                if clean_txt:
                    msgs.append({"role": role, "text": clean_txt[:8000]})
            if not msgs:
                stats["skipped"] += 1
                continue
            title = f"Kilo Code: {msgs[0]['text'].splitlines()[0][:72]}"
            ok, info = ingest_payload(con, {
                "id": chat_id,
                "source": "kilo-code",
                "title": title,
                "workspace": workspace,
                "messages": msgs,
            })
            if ok and not str(info).startswith("censored-"):
                _mark_mtime(con, chat_id, mtime, str(hist), commit=False)
                stats["new"] += 1
            else:
                stats["skipped"] += 1
        except Exception as exc:
            print(f"[watchers.kilo_code] failed on {hist}: {exc}", file=sys.stderr)
            stats["failed"] += 1
    if stats["new"] > 0:
        con.commit()
    return stats


def watch_antigravity(con, root: Path | None = None, workspace: str = "default") -> dict[str, int]:
    """Ingest Antigravity brain transcripts from ~/.gemini/antigravity/brain."""
    from .ingest import BRAIN, ingest_antigravity
    base = Path(root).expanduser() if root is not None else BRAIN
    if not base.exists():
        return {"new": 0, "skipped": 0, "failed": 0}
    new_ag, skip_ag, fail_ag = ingest_antigravity(con, brain=base)
    return {"new": int(new_ag), "skipped": int(skip_ag), "failed": int(fail_ag)}


def run_all_watchers(
    con,
    roots: dict[str, Path] | None = None,
    workspace: str = "default",
    disabled: set[str] | list[str] | None = None,
) -> dict[str, dict[str, int]]:
    """Run all enabled local AI coding client watchers and return per-client counts."""
    r = {k: (Path(v).expanduser() if v else None) for k, v in (roots or {}).items()}
    off = {str(x).lower() for x in (disabled or [])}
    out: dict[str, dict[str, int]] = {}
    if "antigravity" not in off:
        out["antigravity"] = watch_antigravity(con, root=r.get("antigravity"), workspace=workspace)
    if "claude_code" not in off:
        out["claude_code"] = watch_claude_code(con, root=r.get("claude_code"), workspace=workspace)
    if "codex_cli" not in off:
        out["codex_cli"] = watch_codex_cli(con, root=r.get("codex_cli"), workspace=workspace)
    if "gemini_cli" not in off:
        out["gemini_cli"] = watch_gemini_cli(con, root=r.get("gemini_cli"), workspace=workspace)
    if "cursor" not in off:
        out["cursor"] = watch_cursor_state(con, root=r.get("cursor"), workspace=workspace)
    if "windsurf" not in off:
        out["windsurf"] = watch_windsurf_state(con, root=r.get("windsurf"), workspace=workspace)
    if "cline" not in off or "roo_code" not in off:
        out["cline"] = watch_cline_tasks(
            con,
            root=r.get("cline"),
            roo_root=r.get("roo_code"),
            workspace=workspace,
            include_cline=("cline" not in off),
            include_roo_code=("roo_code" not in off),
        )
    if "kilo_code" not in off:
        out["kilo_code"] = watch_kilo_code(con, root=r.get("kilo_code"), workspace=workspace)
    if "continue_dev" not in off:
        out["continue_dev"] = watch_continue_dev(con, root=r.get("continue_dev"), workspace=workspace)
    if "lm_studio" not in off:
        out["lm_studio"] = watch_lm_studio(con, root=r.get("lm_studio"), workspace=workspace)
    if "jan" not in off:
        out["jan"] = watch_jan(con, root=r.get("jan"), workspace=workspace)
    if "open_webui" not in off:
        out["open_webui"] = watch_open_webui(con, root=r.get("open_webui"), workspace=workspace)
    if "ollama_desktop" not in off:
        out["ollama_desktop"] = watch_ollama_desktop(con, root=r.get("ollama_desktop"), workspace=workspace)
    if "anything_llm" not in off:
        out["anything_llm"] = watch_anything_llm(con, root=r.get("anything_llm"), workspace=workspace)
    if "lm_studio_bionic" not in off:
        out["lm_studio_bionic"] = watch_lm_studio_bionic(con, root=r.get("lm_studio_bionic"), workspace=workspace)
    if "msty" not in off:
        out["msty"] = watch_msty(con, root=r.get("msty"), workspace=workspace)
    if "gpt4all" not in off:
        out["gpt4all"] = watch_gpt4all(con, root=r.get("gpt4all"), workspace=workspace)
    if "askimo" not in off:
        out["askimo"] = watch_askimo(con, root=r.get("askimo"), workspace=workspace)
    return out


def get_watcher_targets(
    overrides: dict[str, str] | None = None,
    disabled: list[str] | set[str] | None = None,
) -> list[dict[str, object]]:
    """Return all local AI client transcript directories scanned by watchers and whether they exist."""
    home = Path.home()
    ov = overrides or {}
    off = {str(x).lower() for x in (disabled or [])}

    specs = [
        ("antigravity", "Antigravity", home / ".gemini" / "antigravity" / "brain", "*.md"),
        ("claude_code", "Claude Code", home / ".claude" / "projects", "*.jsonl"),
        ("codex_cli", "Codex CLI", home / ".codex" / "sessions", "*.jsonl"),
        ("gemini_cli", "Gemini CLI", home / ".gemini" / "tmp", "chats/*.json"),
        ("cursor", "Cursor", _pick_config_dir(Path("Cursor/User/workspaceStorage")), "state.vscdb"),
        ("windsurf", "Windsurf", _pick_config_dir(Path("Windsurf/User/workspaceStorage")), "state.vscdb"),
        ("cline", "Cline", _pick_config_dir(Path("Code/User/globalStorage/saoudrizwan.claude-dev/tasks")), "api_conversation_history.json"),
        ("roo_code", "Roo Code", _pick_config_dir(Path("Code/User/globalStorage/rooveterinaryinc.roo-cline/tasks")), "api_conversation_history.json"),
        ("kilo_code", "Kilo Code", _pick_config_dir(Path("Code/User/globalStorage/kilocode.kilo-code/tasks")), "api_conversation_history.json"),
        ("continue_dev", "Continue.dev", home / ".continue" / "sessions", "*.json"),
        ("lm_studio", "LM Studio", home / ".lmstudio" / "conversations", "*.conversation.json"),
        ("lm_studio_bionic", "LM Studio Bionic", _default_bionic_dir(), "*.json"),
        ("jan", "Jan (Local LM)", _default_jan_threads_dir(), "*/messages.jsonl"),
        ("open_webui", "Open WebUI (Ollama)", _default_open_webui_db(), "webui.db"),
        ("ollama_desktop", "Ollama Desktop", _default_ollama_desktop_db(), "db.sqlite"),
        ("anything_llm", "AnythingLLM Desktop", _default_anything_llm_db(), "anythingllm.db"),
        ("msty", "Msty Desktop", _default_msty_db(), "msty.db"),
        ("gpt4all", "GPT4All", _default_gpt4all_dir(), "*.chat, *.json"),
        ("askimo", "Askimo Desktop", _default_askimo_db(), "askimo.db"),
    ]
    out = []
    for cid, name, default_p, pat in specs:
        custom = str(ov.get(cid) or "").strip()
        p = Path(custom).expanduser() if custom else default_p
        out.append({
            "id": cid,
            "name": name,
            "path": str(p),
            "default_path": str(default_p),
            "is_custom": bool(custom),
            "enabled": cid not in off,
            "pattern": pat,
            "exists": p.exists(),
        })
    return out
