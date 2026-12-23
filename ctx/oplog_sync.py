"""Chat Context v1.8.0 — Feature 6: WAL-Safe Multi-Device Delta Oplog & Drop-Box Inbox Ingestor.

Pure Python 3.10+ stdlib module providing:
- HLCClock: Hybrid Logical Clock ("{ms:013d}-{counter:04d}-{device_id}")
- DeltaOplogManager: fsync-safe JSONL oplog writer & idempotent last-HLC-wins replayer
- FileParser hierarchy: MarkdownParser, TextParser, JsonChatParser, HtmlStripParser
- InboxIngestor: drop-box directory scanner ingesting files into chats/messages/canvases
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import shutil
import socket
import sqlite3
import tempfile
import threading
import time
from typing import Any, Callable, ClassVar
import uuid

_MAX_HLC_COUNTER = 9999
_DEVICE_ID_RE = re.compile(r"[^A-Za-z0-9_]")
_NOTE_KEY_SEP = "\x1f"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _ts_to_iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sanitize_device_id(raw: str) -> str:
    cleaned = _DEVICE_ID_RE.sub("_", raw.strip()).strip("_")
    if not cleaned:
        raise ValueError("device_id must contain alphanumeric characters")
    return cleaned


def _default_device_id() -> str:
    host = _DEVICE_ID_RE.sub("_", socket.gethostname()).strip("_") or "device"
    return f"{host[:24]}_{uuid.getnode():012x}"[-32:]


def _canonical_event_hash(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as h:
            json.dump(data, h, indent=2, sort_keys=True, ensure_ascii=False)
            h.write("\n")
            h.flush()
            os.fsync(h.fileno())
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


class HLCClock:
    """Hybrid Logical Clock producing sortable "{ms:013d}-{counter:04d}-{device_id}" strings."""

    def __init__(self, device_id: str, *, clock_fn: Callable[[], int] | None = None) -> None:
        self.device_id = _sanitize_device_id(device_id)
        self._clock_fn = clock_fn or (lambda: int(time.time() * 1000))
        self._last_ms = 0
        self._counter = 0
        self._lock = threading.Lock()

    @staticmethod
    def parse(hlc: str) -> tuple[int, int, str]:
        if not isinstance(hlc, str):
            raise ValueError(f"Malformed HLC: {hlc!r}")
        parts = hlc.split("-", 2)
        if (
            len(parts) != 3
            or not (parts[0].isascii() and parts[0].isdigit())
            or not (parts[1].isascii() and parts[1].isdigit())
            or not parts[2]
        ):
            raise ValueError(f"Malformed HLC: {hlc!r}")
        return int(parts[0]), int(parts[1]), parts[2]

    @classmethod
    def compare(cls, left: str, right: str) -> int:
        pl, pr = cls.parse(left), cls.parse(right)
        return -1 if pl < pr else (1 if pl > pr else 0)

    def _fmt(self) -> str:
        return f"{self._last_ms:013d}-{self._counter:04d}-{self.device_id}"

    def _roll(self) -> None:
        if self._counter > _MAX_HLC_COUNTER:
            self._last_ms += 1
            self._counter = 0

    def tick(self) -> str:
        with self._lock:
            now_ms = int(self._clock_fn())
            if now_ms > self._last_ms:
                self._last_ms, self._counter = now_ms, 0
            else:
                self._counter += 1
                self._roll()
            return self._fmt()

    def update(self, remote_hlc: str) -> str:
        r_ms, r_cnt, _ = self.parse(remote_hlc)
        with self._lock:
            now_ms = int(self._clock_fn())
            new_ms = max(now_ms, self._last_ms, r_ms)
            if new_ms == self._last_ms and new_ms == r_ms:
                self._counter = max(self._counter, r_cnt) + 1
            elif new_ms == self._last_ms:
                self._counter += 1
            elif new_ms == r_ms:
                self._counter = r_cnt + 1
            else:
                self._counter = 0
            self._last_ms = new_ms
            self._roll()
            return self._fmt()


class DeltaOplogManager:
    """WAL-safe multi-device JSONL oplog writer and idempotent last-HLC-wins replayer."""

    STATE_FILENAME: ClassVar[str] = ".applied_state.json"
    _SUPPORTED_OPS: ClassVar[frozenset[str]] = frozenset({"upsert", "insert", "update", "status_change", "supersede", "archive"})
    _STATUS_ONLY_OPS: ClassVar[frozenset[str]] = frozenset({"status_change", "supersede", "archive"})

    def __init__(self, conn: sqlite3.Connection, oplog_dir: Path | str, device_id: str | None = None) -> None:
        self.conn = conn
        self.oplog_dir = Path(oplog_dir)
        self.oplog_dir.mkdir(parents=True, exist_ok=True)
        self.device_id = _sanitize_device_id(device_id or _default_device_id())
        self.clock = HLCClock(self.device_id)
        self.oplog_path = self.oplog_dir / f"{self.device_id}.jsonl"
        self.state_path = self.oplog_dir / self.STATE_FILENAME
        self._lock = threading.Lock()
        persisted_last = self._load_state().get("last_hlc") or ""
        if persisted_last:
            try:
                self.clock.update(persisted_last)
            except ValueError:
                pass

    def append_event(self, op: str, table: str, record: dict[str, Any]) -> dict[str, Any]:
        hlc = self.clock.tick()
        body = {"hlc": hlc, "device_id": self.device_id, "op": op.strip().lower(), "table": table.strip(), "record": record}
        event = {**body, "sha256": _canonical_event_hash(body)}
        line = json.dumps(event, sort_keys=True, ensure_ascii=False)
        with self._lock:
            self.oplog_dir.mkdir(parents=True, exist_ok=True)
            with self.oplog_path.open("a", encoding="utf-8") as h:
                h.write(line + "\n")
                h.flush()
                os.fsync(h.fileno())
        return event

    def _load_state(self) -> dict[str, Any]:
        default = {"applied_hashes": [], "applied_hlcs": [], "note_hlcs": {}, "last_hlc": ""}
        if not self.state_path.exists():
            return default
        try:
            raw = json.loads(self.state_path.read_text(encoding="utf-8", errors="replace"))
        except (OSError, json.JSONDecodeError):
            return default
        if not isinstance(raw, dict):
            return default
        hashes = [str(x) for x in raw.get("applied_hashes", []) if isinstance(x, str)] if isinstance(raw.get("applied_hashes"), list) else []
        hlcs = [str(x) for x in raw.get("applied_hlcs", []) if isinstance(x, str)] if isinstance(raw.get("applied_hlcs"), list) else []
        raw_note_hlcs = raw.get("note_hlcs")
        note_hlcs: dict[str, str] = {}
        if isinstance(raw_note_hlcs, dict):
            for k, v in raw_note_hlcs.items():
                if isinstance(k, str) and isinstance(v, str):
                    try:
                        HLCClock.parse(v)
                        note_hlcs[k] = v
                    except ValueError:
                        pass
        last_hlc = raw.get("last_hlc") if isinstance(raw.get("last_hlc"), str) else ""
        if last_hlc:
            try:
                HLCClock.parse(last_hlc)
            except ValueError:
                last_hlc = ""
        return {
            "applied_hashes": hashes,
            "applied_hlcs": hlcs,
            "note_hlcs": note_hlcs,
            "last_hlc": last_hlc,
        }

    def _apply_memory_note(self, op: str, rec: dict[str, Any]) -> str:
        title = str(rec.get("title") or "").strip()
        if not title:
            return "skipped"
        ws = str(rec.get("workspace") or "default").strip() or "default"
        row = self.conn.execute(
            "SELECT id, content, tags, category, entity_key, status, superseded_by, valid_from, valid_to "
            "FROM memory_notes WHERE title = ? AND workspace = ? ORDER BY id DESC LIMIT 1",
            (title, ws),
        ).fetchone()
        if row:
            rid, c_content, c_tags, c_cat, c_ek, c_st, c_sup, c_vf, c_vu = row
            now_upd = rec.get("updated") or _utc_now_iso()
            if op in self._STATUS_ONLY_OPS:
                new_st = str(rec.get("status") or ("archived" if op == "archive" else "superseded" if op == "supersede" else c_st))
                self.conn.execute(
                    "UPDATE memory_notes SET status = ?, superseded_by = ?, valid_to = ?, updated = ? WHERE id = ?",
                    (new_st, rec.get("superseded_by", c_sup), rec.get("valid_to", c_vu), now_upd, rid),
                )
                return "updated"
            new_ek = str(rec.get("entity_key", c_ek) or "")
            new_st = str(rec.get("status", c_st) or "active")
            if new_ek and new_st == "active":
                self.conn.execute(
                    "UPDATE memory_notes SET status = 'superseded', valid_to = COALESCE(NULLIF(valid_to, ''), ?) "
                    "WHERE entity_key = ? AND status = 'active' AND COALESCE(workspace, 'default') = ? AND id != ?",
                    (now_upd, new_ek, ws, rid),
                )
            self.conn.execute(
                "UPDATE memory_notes SET content=?, tags=?, category=?, entity_key=?, status=?, superseded_by=?, valid_from=?, valid_to=?, updated=? WHERE id=?",
                (
                    str(rec.get("content", c_content)), str(rec.get("tags", c_tags)),
                    str(rec.get("category", c_cat)), new_ek,
                    new_st, rec.get("superseded_by", c_sup),
                    rec.get("valid_from", c_vf), rec.get("valid_to", c_vu), now_upd, rid,
                ),
            )
            return "updated"
        if op in self._STATUS_ONLY_OPS and "content" not in rec:
            return "skipped"
        now_ins = rec.get("updated") or _utc_now_iso()
        new_ek = str(rec.get("entity_key") or "")
        new_st = str(rec.get("status") or "active")
        if new_ek and new_st == "active":
            self.conn.execute(
                "UPDATE memory_notes SET status = 'superseded', valid_to = COALESCE(NULLIF(valid_to, ''), ?) "
                "WHERE entity_key = ? AND status = 'active' AND COALESCE(workspace, 'default') = ?",
                (now_ins, new_ek, ws),
            )
        self.conn.execute(
            "INSERT INTO memory_notes (title, content, tags, category, entity_key, status, superseded_by, valid_from, valid_to, workspace, created, updated) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                title, str(rec.get("content", "")), str(rec.get("tags", "")),
                str(rec.get("category") or "general"), new_ek,
                new_st, rec.get("superseded_by"),
                rec.get("valid_from") or _utc_now_iso(), rec.get("valid_to"), ws,
                rec.get("created") or _utc_now_iso(), now_ins,
            ),
        )
        return "inserted"

    def replay_remote_oplogs(self) -> dict[str, Any]:
        with self._lock:
            state = self._load_state()
            seen_hashes_order: list[str] = list(state["applied_hashes"])
            seen_hashes: set[str] = set(seen_hashes_order)
            seen_hlcs: set[str] = set(state["applied_hlcs"])
            batch_hashes: set[str] = set(seen_hashes)
            batch_hlcs: set[str] = set(seen_hlcs)
            note_hlcs: dict[str, str] = dict(state["note_hlcs"])
            last_hlc: str = state["last_hlc"]

            pending: list[tuple[str, dict[str, Any]]] = []
            files_scanned = events_read = skipped_dup = skipped_stale = inserted = updated = 0

            for path in sorted(self.oplog_dir.glob("*.jsonl")):
                if not path.is_file():
                    continue
                files_scanned += 1
                for raw_line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                    line = raw_line.strip()
                    if not line:
                        continue
                    events_read += 1
                    try:
                        ev = json.loads(line)
                        if not isinstance(ev, dict):
                            continue
                        hlc = str(ev["hlc"])
                        HLCClock.parse(hlc)
                        body = {
                            "hlc": hlc,
                            "device_id": ev.get("device_id", ""),
                            "op": str(ev.get("op", "")).strip().lower(),
                            "table": str(ev.get("table", "")).strip(),
                            "record": ev.get("record"),
                        }
                        expected_sha = _canonical_event_hash(body)
                        provided_sha = ev.get("sha256")
                        if provided_sha is not None and str(provided_sha) != expected_sha:
                            continue
                        sha = expected_sha
                    except Exception:
                        continue
                    if sha in batch_hashes or hlc in batch_hlcs:
                        skipped_dup += 1
                        continue
                    batch_hashes.add(sha)
                    batch_hlcs.add(hlc)
                    ev["sha256"] = sha
                    pending.append((hlc, ev))

            pending.sort(key=lambda item: HLCClock.parse(item[0]))
            clock_updates: list[str] = []
            with self.conn:
                for hlc, ev in pending:
                    sha = ev["sha256"]
                    if ev.get("device_id") != self.device_id:
                        clock_updates.append(hlc)
                    if not last_hlc or HLCClock.compare(hlc, last_hlc) > 0:
                        last_hlc = hlc
                    op = str(ev.get("op", "")).lower()
                    table = str(ev.get("table", ""))
                    rec = ev.get("record") if isinstance(ev.get("record"), dict) else {}
                    if table == "memory_notes" and op in self._SUPPORTED_OPS and rec.get("title"):
                        ws = str(rec.get("workspace") or "default").strip() or "default"
                        nkey = f"{ws}{_NOTE_KEY_SEP}{str(rec['title']).strip()}"
                        prev = note_hlcs.get(nkey)
                        if prev and HLCClock.compare(hlc, prev) <= 0:
                            skipped_stale += 1
                        else:
                            out = self._apply_memory_note(op, rec)
                            if out == "inserted":
                                inserted += 1
                                note_hlcs[nkey] = hlc
                            elif out == "updated":
                                updated += 1
                                note_hlcs[nkey] = hlc
                    if sha not in seen_hashes:
                        seen_hashes.add(sha)
                        seen_hashes_order.append(sha)
                    seen_hlcs.add(hlc)
            for hlc in clock_updates:
                self.clock.update(hlc)

            _MAX_STATE_ENTRIES = 50000
            _trimmed_hlcs = sorted(seen_hlcs, key=HLCClock.parse)[-_MAX_STATE_ENTRIES:]
            _trimmed_note_hlcs = note_hlcs
            if len(note_hlcs) > _MAX_STATE_ENTRIES:
                _sorted_notes = sorted(note_hlcs.items(), key=lambda kv: HLCClock.parse(kv[1]))
                _trimmed_note_hlcs = dict(_sorted_notes[-_MAX_STATE_ENTRIES:])
            _atomic_write_json(
                self.state_path,
                {
                    "applied_hashes": seen_hashes_order[-_MAX_STATE_ENTRIES:],
                    "applied_hlcs": _trimmed_hlcs,
                    "note_hlcs": _trimmed_note_hlcs,
                    "last_hlc": last_hlc,
                },
            )
            return {
                "files_scanned": files_scanned,
                "events_read": events_read,
                "applied": inserted + updated,
                "inserted": inserted,
                "updated": updated,
                "skipped_duplicate": skipped_dup,
                "skipped_stale": skipped_stale,
                "last_hlc": last_hlc,
            }


@dataclass(slots=True)
class ParsedMessage:
    role: str
    text: str
    ts: str


@dataclass(slots=True)
class ParsedDocument:
    title: str
    source: str
    messages: list[ParsedMessage]
    raw_content: str
    started: str
    updated: str
    canvas_type: str | None = None


class FileParser(ABC):
    extensions: ClassVar[tuple[str, ...]] = ()
    source_name: ClassVar[str] = "inbox"

    @abstractmethod
    def parse(self, path: Path) -> ParsedDocument: ...

    @staticmethod
    def _timestamps(path: Path) -> tuple[str, str]:
        st = path.stat()
        return _ts_to_iso(min(st.st_ctime, st.st_mtime)), _ts_to_iso(st.st_mtime)


class MarkdownParser(FileParser):
    extensions = (".md",)
    source_name = "inbox_markdown"

    def parse(self, path: Path) -> ParsedDocument:
        raw = path.read_text(encoding="utf-8", errors="replace")
        started, updated = self._timestamps(path)
        m = re.search(r"^#\s+(.+?)\s*$", raw, re.MULTILINE)
        title = m.group(1).strip() if m else path.stem
        return ParsedDocument(
            title=title, source=self.source_name,
            messages=[ParsedMessage("user", raw.strip(), updated)],
            raw_content=raw, started=started, updated=updated, canvas_type="markdown",
        )


class TextParser(FileParser):
    extensions = (".txt",)
    source_name = "inbox_text"

    def parse(self, path: Path) -> ParsedDocument:
        raw = path.read_text(encoding="utf-8", errors="replace")
        started, updated = self._timestamps(path)
        return ParsedDocument(
            title=path.stem, source=self.source_name,
            messages=[ParsedMessage("user", raw.strip(), updated)],
            raw_content=raw, started=started, updated=updated,
        )


class JsonChatParser(FileParser):
    extensions = (".json",)
    source_name = "inbox_json"

    def parse(self, path: Path) -> ParsedDocument:
        raw = path.read_text(encoding="utf-8", errors="replace")
        started, updated = self._timestamps(path)
        data = json.loads(raw)
        title = str(data.get("title") or path.stem) if isinstance(data, dict) else path.stem
        raw_msgs = data.get("messages", []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
        if not isinstance(raw_msgs, list):
            raw_msgs = []
        msgs = []
        for item in raw_msgs:
            if isinstance(item, dict):
                txt_val = item.get("text") if item.get("text") is not None else item.get("content")
                if txt_val is not None and str(txt_val).strip():
                    msgs.append(ParsedMessage(str(item.get("role") or "user"), str(txt_val).strip(), str(item.get("ts") or item.get("timestamp") or updated)))
        if not msgs and raw.strip():
            msgs = [ParsedMessage("user", raw.strip()[:8000], updated)]
        return ParsedDocument(title=title, source=self.source_name, messages=msgs, raw_content=raw, started=started, updated=updated)


class _TextHTMLParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._skip = False
        self.title = ""
        self._in_title = False
        self.chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("script", "style"):
            self._skip = True
        elif tag == "title":
            self._in_title = True

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style"):
            self._skip = False
        elif tag == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._skip:
            return
        txt = data.strip()
        if not txt:
            return
        if self._in_title and not self.title:
            self.title = txt
        else:
            self.chunks.append(txt)


class HtmlStripParser(FileParser):
    extensions = (".html", ".htm")
    source_name = "inbox_html"

    def parse(self, path: Path) -> ParsedDocument:
        raw = path.read_text(encoding="utf-8", errors="replace")
        started, updated = self._timestamps(path)
        hp = _TextHTMLParser()
        hp.feed(raw)
        hp.close()
        body = "\n".join(hp.chunks)
        return ParsedDocument(
            title=hp.title or path.stem, source=self.source_name,
            messages=[ParsedMessage("user", body, updated)],
            raw_content=body, started=started, updated=updated,
        )


class InboxIngestor:
    """Drop-box folder scanner ingesting .md/.txt/.json/.html into SQLite."""

    def __init__(self, conn: sqlite3.Connection, inbox_dir: Path | str) -> None:
        self.conn = conn
        self.inbox_dir = Path(inbox_dir)
        self._parsers: dict[str, FileParser] = {}
        for parser in (MarkdownParser(), TextParser(), JsonChatParser(), HtmlStripParser()):
            for ext in parser.extensions:
                self._parsers[ext] = parser

    def scan_and_ingest(self, move_processed: bool = True, workspace: str = "default") -> dict[str, Any]:
        self.inbox_dir.mkdir(parents=True, exist_ok=True)
        processed_dir = self.inbox_dir / "processed"
        ingested_ids: list[str] = []
        canvas_ids: list[str] = []
        errors: list[dict[str, str]] = []

        inbox_root = self.inbox_dir.resolve()
        has_chunks = bool(
            self.conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='chunks'"
            ).fetchone()
        )
        has_chunks_fts = bool(
            self.conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='chunks_fts'"
            ).fetchone()
        )

        for path in sorted(self.inbox_dir.iterdir()):
            if not path.is_file() or path.name.startswith("."):
                continue
            try:
                if not path.resolve().is_relative_to(inbox_root):
                    continue
            except OSError:
                continue
            parser = self._parsers.get(path.suffix.lower())
            if parser is None:
                continue
            try:
                doc = parser.parse(path)
                non_empty_msgs = [m for m in doc.messages if m.text and m.text.strip()]
                if not non_empty_msgs and not doc.raw_content.strip():
                    continue
                doc.messages = non_empty_msgs
                digest = hashlib.sha1(f"{path.name}:{doc.raw_content}".encode("utf-8", errors="replace")).hexdigest()[:12]
                chat_id = f"inbox_{digest}"
                with self.conn:
                    self.conn.execute(
                        "INSERT INTO chats (id, source, title, started, updated, n_msgs, workspace) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?) "
                        "ON CONFLICT(id) DO UPDATE SET source=excluded.source, title=excluded.title, "
                        "updated=excluded.updated, n_msgs=excluded.n_msgs, workspace=excluded.workspace, emb=NULL",
                        (chat_id, doc.source, doc.title, doc.started, doc.updated, len(doc.messages), workspace),
                    )
                    if has_chunks:
                        from .embed import delete_chat_chunks
                        delete_chat_chunks(self.conn, chat_id)
                    self.conn.execute("DELETE FROM messages WHERE chat_id = ?", (chat_id,))
                    for idx, m in enumerate(doc.messages):
                        self.conn.execute(
                            "INSERT INTO messages (chat_id, idx, role, ts, text) VALUES (?, ?, ?, ?, ?)",
                            (chat_id, idx, m.role, m.ts, m.text),
                        )
                    if doc.canvas_type == "markdown":
                        cv_id = f"canvas_{digest}"
                        self.conn.execute(
                            "INSERT INTO canvases (id, chat_id, title, content, type, file_path, workspace, updated) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                            "ON CONFLICT(id) DO UPDATE SET chat_id=excluded.chat_id, title=excluded.title, "
                            "content=excluded.content, type=excluded.type, file_path=excluded.file_path, "
                            "workspace=excluded.workspace, updated=excluded.updated",
                            (cv_id, chat_id, doc.title, doc.raw_content, "markdown", str(path.name), workspace, doc.updated),
                        )
                        canvas_ids.append(cv_id)
                ingested_ids.append(chat_id)
                if move_processed:
                    processed_dir.mkdir(parents=True, exist_ok=True)
                    dest = processed_dir / path.name
                    if dest.exists():
                        dest = processed_dir / f"{path.stem}_{digest}{path.suffix}"
                        n_dup = 2
                        while dest.exists():
                            dest = processed_dir / f"{path.stem}_{digest}_{n_dup}{path.suffix}"
                            n_dup += 1
                    shutil.move(str(path), str(dest))
            except Exception as exc:
                errors.append({"file": path.name, "error": str(exc)})

        return {
            "inbox_dir": str(self.inbox_dir),
            "ingested_count": len(ingested_ids),
            "ingested_chat_ids": ingested_ids,
            "ingested_canvas_ids": canvas_ids,
            "errors": errors,
        }
