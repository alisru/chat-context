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
    con.execute(
        "UPDATE chats SET src_mtime=?, src_path=? WHERE id=?",
        (mtime, src_path, chat_id),
    )
    if commit:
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
            chat_id = f"lmstudio:{cf.stem}"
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
        ro_con = sqlite3.connect(f"file:{db_path.resolve()}?mode=ro", uri=True)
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
        ("jan", "Jan (Local LM)", _default_jan_threads_dir(), "*/messages.jsonl"),
        ("open_webui", "Open WebUI (Ollama)", _default_open_webui_db(), "webui.db"),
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
