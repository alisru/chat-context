"""Chat Context v1.8.0 — Feature 4: Zero-Effort Morning Radar & Idea Half-Life Resurrector.

Pure Python 3.10+ stdlib module operating directly on SQLite with zero LLM calls.
Provides:
- MorningRadarCompiler (OpenLoopExtractor, TopicBurstExtractor, OrphanCanvasExtractor)
- IdeaLifecycleAnalyzer (Idea Half-Life scoring for stalled high-energy threads)
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import math
import re
import sqlite3

try:
    from ctx.text_hygiene import (
        is_chrome_only,
        is_stack_trace_or_log,
        sanitize_title,
        strip_noise_lines,
        strip_ui_chrome,
    )
except ImportError:  # pragma: no cover
    from text_hygiene import (  # type: ignore
        is_chrome_only,
        is_stack_trace_or_log,
        sanitize_title,
        strip_noise_lines,
        strip_ui_chrome,
    )
import time
from typing import Any, Iterator, Sequence

try:
    from ctx.storage_codec import decompress_text
except ImportError:  # pragma: no cover
    from storage_codec import decompress_text  # type: ignore

_OPEN_LOOP_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("todo", re.compile(r"\btodo\b", re.IGNORECASE)),
    ("next_step", re.compile(r"\bnext\s+steps?\b", re.IGNORECASE)),
    ("still_need", re.compile(r"\bstill\s+need(?:s|ed)?\b", re.IGNORECASE)),
    ("pending", re.compile(r"\bpending\b", re.IGNORECASE)),
)
_USER_ROLES = frozenset({"user", "human"})
_CODE_FENCE_RE = re.compile(r"```[\s\S]*?```")
_CODE_SYNTAX_RE = re.compile(r"\b(?:def|class|import|SELECT|CREATE\s+TABLE|function|const|interface|struct)\b", re.IGNORECASE)
_PLANNING_MARKER_RE = re.compile(
    r"\b(?:plan|roadmap|architecture|spec|design|milestone|phase\s*\d+|step\s*\d+|mvp|prototype|schema|pipeline|checklist|backlog|implement)\b",
    re.IGNORECASE,
)
_WORD_RE = re.compile(r"[a-zA-Z][a-zA-Z0-9_-]{2,}")
_TITLE_STOPWORDS = frozenset(
    {"the", "and", "for", "with", "from", "that", "this", "into", "about", "using", "how", "what", "why", "when", "can", "help", "chat", "untitled", "new", "fix", "update"}
)
_NOISE_PHRASES = frozenset(
    {
        "gave feedback",
        "response unspecified",
        "gave feedback / response unspecified",
        "unspecified",
        "no response",
        "empty response",
        "untitled chat",
        "new chat",
    }
)
_NOISE_SUBSTRINGS = (
    "wasm",
    "bardchatui",
    "googleusercontent",
    "gstatic",
    "chrome-extension",
    "chunkhash",
    "sourcemap",
)
_HEX_HASH_RE = re.compile(r"^[0-9a-f]{8,}$")
_MIN_OPEN_LOOP_CHARS = 12
_MIN_BURST_CHATS = 2
_BURST_OVERLAP_THRESHOLD = 0.75

# Gemini / web UI chrome inline tokens & standalone lines
_OPEN_LOOP_CHROME_INLINE_RE = re.compile(
    r"(?:"
    r"\bhungh0\s+pro\b"
    r"|\b(?:you|gemini|chatgpt|claude|model|assistant)\s+said\s*:?"
    r"|\bthoughts\s+expand_more\b"
    r"|\b(?:show|hide)\s+thinking\b"
    r"|\bthinking\s+it\s+through\.{0,3}"
    r")",
    re.IGNORECASE,
)

_OPEN_LOOP_CHROME_LINE_RE = re.compile(
    r"^(?:"
    r"hungh0(?:\s+pro)?"
    r"|(?:gemini|chatgpt|claude|copilot|perplexity)\s*(?:pro|plus|ultra|advanced|flash|thinking|free|team|enterprise|\d+(?:\.\d+)?)?"
    r"|(?:2\.\d+|1\.\d+)\s+(?:pro|flash|thinking|experimental|exp)(?:\s+thinking)?"
    r"|(?:pro|plus|ultra|flash|thinking|fast|advanced|upgrade|try\s+gemini\s+advanced)"
    r"|(?:you|gemini|chatgpt|claude|model|assistant)\s+said\s*:?"
    r"|(?:ask\s+gemini|enter\s+a\s+prompt\s+here|message\s+chatgpt|reply\s+to\s+claude\.{0,3})"
    r"|(?:thoughts|show\s+thinking|hide\s+thinking|expand_more|expand_less|content_copy|thumb_up|thumb_down|more_vert|volume_up|refresh|share|edit|retry|copy|copy\s+code|copied!?|listen|sources|tools|canvas|deep\s+research)"
    r"|(?:modify\s+response|double-check\s+response|view\s+other\s+drafts|export\s+to\s+(?:docs|sheets|colab|replit)|share\s*&\s*export|stop\s+generating)"
    r"|(?:activity|settings|help|new\s+chat|my\s+stuff|gems|chats|library|images|scheduled|students|more)"
    r"|google\s+account(?::.*)?"
    r"|[a-zA-Z0-9_.-]{2,32}\s+(?:pro|plus|ultra)"
    r")$",
    re.IGNORECASE,
)

# Browser DevTools, JS/Node, Python, and HTTP/server raw console log lines
_CONSOLE_LOG_LINE_RE = re.compile(
    r"^(?:"
    r"uncaught\s+(?:\(in\s+promise\)\s+)?(?:[\w.$]*error|domexception)\b"
    r"|console\.(?:log|error|warn|info|debug|trace)\s*\("
    r"|failed\s+to\s+load\s+resource\b"
    r"|devtools\s+failed\s+to\s+load\s+source\s+map\b"
    r"|access\s+to\s+(?:fetch|xmlhttprequest)\s+at\b"
    r"|refused\s+to\s+(?:load|execute|connect|apply)\b"
    r"|mixed\s+content:"
    r"|third-party\s+cookie\b"
    r"|\[(?:vite|hmr|webpack|next|fast\s+refresh|deprecation|violation|intervention|warn|warning|error|info|debug|trace|log)\b[^\]]*\]"
    r"|(?:\[?\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?Z?\]?|\[\d{2}:\d{2}:\d{2}(?:\.\d+)?\]|\d{2}:\d{2}:\d{2}(?:\.\d+)?)\s*(?:\[?(?:INFO|WARN|WARNING|ERROR|DEBUG|TRACE|CRITICAL|FATAL|LOG)\]?[:\s-]|[-|]\s)"
    r"|(?:INFO|WARN|WARNING|ERROR|DEBUG|TRACE|CRITICAL|FATAL)\s*[:|]\s+"
    r"|(?:npm\s+(?:ERR!|WARN|notice)|yarn\s+(?:error|warning)|pnpm\s+ERR_)"
    r"|(?:VM\d+:\d+|[\w./-]+\.(?:js|mjs|cjs|ts|tsx|jsx|wasm):\d+(?::\d+)?\b)"
    r"|(?:at\s+\S+.*:\d+|[\w.$<>]+@https?://\S+:\d+|\(anonymous\)\s*@\s*\S+:\d+)"
    r"|(?:GET|POST|PUT|DELETE|PATCH|HEAD|OPTIONS)\s+(?:https?://\S+|/\S+)\s+(?:HTTP/\d\.\d|\d{3}\b)"
    r"|(?:net::ERR_[A-Z0-9_]+|ERR_[A-Z0-9_]+:|ECONNREFUSED|EADDRINUSE|ENOENT:|EACCES:)"
    r")",
    re.IGNORECASE,
)


def _is_raw_console_log(text: str | None) -> bool:
    if not text:
        return False
    if is_stack_trace_or_log(text):
        return True
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return False
    log_hits = sum(1 for ln in lines if _CONSOLE_LOG_LINE_RE.match(ln))
    if log_hits >= 2 and (log_hits / len(lines)) >= 0.4:
        return True
    if len(lines) <= 4 and log_hits >= 1 and (log_hits / len(lines)) >= 0.5:
        return True
    return False


def _clean_open_loop_text(text: str | None) -> str:
    """Strip Gemini/web UI chrome, speaker labels, and raw console log lines."""
    if not text:
        return ""
    if _is_raw_console_log(text):
        return ""
    base = strip_noise_lines(strip_ui_chrome(text))
    if not base:
        return ""
    kept: list[str] = []
    for raw_line in base.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if _OPEN_LOOP_CHROME_LINE_RE.match(line) or _CONSOLE_LOG_LINE_RE.match(line):
            continue
        cleaned_line = _OPEN_LOOP_CHROME_INLINE_RE.sub(" ", line)
        cleaned_line = " ".join(cleaned_line.split()).strip(" \t-:|")
        if not cleaned_line:
            continue
        if _OPEN_LOOP_CHROME_LINE_RE.match(cleaned_line) or _CONSOLE_LOG_LINE_RE.match(cleaned_line):
            continue
        kept.append(cleaned_line)
    return "\n".join(kept).strip()


def _chats_has_col(conn: sqlite3.Connection, col_name: str) -> bool:
    try:
        cols = {str(r[1]).lower() for r in conn.execute("PRAGMA table_info(chats)").fetchall()}
        return col_name.lower() in cols
    except sqlite3.Error:
        return False


def _chats_has_url(conn: sqlite3.Connection) -> bool:
    return _chats_has_col(conn, "url")


def _is_noise_token(token: str) -> bool:
    tok = token.strip().lower()
    if not tok:
        return True
    if any(sub in tok for sub in _NOISE_SUBSTRINGS):
        return True
    if _HEX_HASH_RE.fullmatch(tok) and any(c.isdigit() for c in tok):
        return True
    if len(tok) >= 20 and tok.isalnum():
        return True
    digits = sum(c.isdigit() for c in tok)
    letters = sum(c.isalpha() for c in tok)
    if len(tok) >= 8 and digits >= 2 and letters >= 2:
        transitions = sum(
            (tok[i].isdigit() != tok[i - 1].isdigit())
            for i in range(1, len(tok))
            if tok[i].isalnum() and tok[i - 1].isalnum()
        )
        if transitions >= 3:
            return True
    if len(tok) >= 10 and letters >= 6 and not any(v in tok for v in "aeiou"):
        return True
    return False


def _clean_topic_label(label: str | None) -> str:
    if not label:
        return ""
    raw = " ".join(str(label).split()).strip()
    if not raw or raw.lower() in _NOISE_PHRASES:
        return ""
    clean_parts: list[str] = []
    for part in raw.split("/"):
        seg = " ".join(part.split()).strip()
        if not seg or seg.lower() in _NOISE_PHRASES:
            continue
        words = [w for w in seg.split() if not _is_noise_token(w.strip(".,:;()[]{}'\"`"))]
        if not words:
            continue
        cleaned_seg = " ".join(words)
        if cleaned_seg.lower() in _NOISE_PHRASES:
            continue
        if cleaned_seg not in clean_parts:
            clean_parts.append(cleaned_seg)
    return " / ".join(clean_parts)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _format_iso_utc(dt: datetime) -> str:
    dt = dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
    return dt.isoformat(timespec="seconds").replace("+00:00", "Z")


def _parse_timestamp(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        try:
            ts = value / 1000.0 if value > 1e12 else float(value)
            return datetime.fromtimestamp(ts, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    raw = str(value).strip()
    if not raw:
        return None
    if raw.isdigit():
        return _parse_timestamp(int(raw))
    norm = raw[:-1] + "+00:00" if raw.endswith("Z") else raw.replace(" ", "T", 1)
    try:
        dt = datetime.fromisoformat(norm)
    except ValueError:
        for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y-%m-%d %H:%M:%S"):
            try:
                dt = datetime.strptime(raw[:19], fmt)
                break
            except ValueError:
                continue
        else:
            return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _truncate_preview(text: str | None, max_chars: int = 160) -> str:
    if not text:
        return ""
    compact = " ".join(text.split())
    return compact if len(compact) <= max_chars else compact[: max_chars - 1].rstrip() + "…"


def _chunked(items: Sequence[Any], size: int = 400) -> Iterator[Sequence[Any]]:
    for i in range(0, len(items), size):
        yield items[i : i + size]


def _extract_title_keywords(title: str | None, max_kw: int = 3) -> list[str]:
    if not title:
        return []
    seen, out = set(), []
    for tok in _WORD_RE.findall(title.lower()):
        if tok not in _TITLE_STOPWORDS and tok not in seen and not _is_noise_token(tok):
            seen.add(tok)
            out.append(tok)
            if len(out) >= max_kw:
                break
    return out


def _ends_with_question(text: str | None) -> bool:
    return bool(text and text.rstrip().rstrip("\"'”’)*_`]").endswith("?"))



_REASON_LABELS = {
    "unanswered_user_turn": "Waiting on reply",
    "trailing_question": "Open question",
    "missing_file_path": "Not saved to disk",
    "unreferenced_in_memory": "Not in memory bank",
}


def _humanize_reasons(reasons: Sequence[str]) -> list[str]:
    out: list[str] = []
    for r in reasons:
        if r in _REASON_LABELS:
            out.append(_REASON_LABELS[r])
        elif r.startswith("marker:"):
            lbl = r.split(":", 1)[1].replace("_", " ").strip().title()
            out.append(lbl)
        else:
            out.append(r.replace("_", " ").strip().title())
    return out


def _get_hidden_triage_keys(conn: sqlite3.Connection) -> set[str]:
    try:
        now_iso = _format_iso_utc(_utc_now())
        rows = conn.execute(
            "SELECT item_key, state, snooze_until FROM triage_state WHERE state IN ('done', 'dismissed', 'snoozed')"
        ).fetchall()
        hidden: set[str] = set()
        for key, st, snz in rows:
            if st in ("done", "dismissed"):
                hidden.add(str(key))
            elif st == "snoozed" and snz and str(snz) > now_iso:
                hidden.add(str(key))
        return hidden
    except sqlite3.OperationalError:
        return set()

class SignalExtractor(ABC):
    signal_name: str = "signal"

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    @abstractmethod
    def extract(self, since_iso: str, workspace: str | None = None, limit: int = 10) -> list[dict[str, Any]]:
        """Extract ranked signal dictionaries."""

    @staticmethod
    def _ws_clause(workspace: str | None, col: str = "workspace") -> tuple[str, list[Any]]:
        return (f" AND {col} = ?", [workspace]) if workspace is not None else ("", [])


class OpenLoopExtractor(SignalExtractor):
    signal_name = "open_loops"

    def extract(
        self,
        since_iso: str,
        workspace: str | None = None,
        limit: int = 10,
        max_per_room: int = 2,
    ) -> list[dict[str, Any]]:
        if limit <= 0:
            return []
        has_ws = _chats_has_col(self.conn, "workspace")
        ws_sql, ws_params = self._ws_clause(workspace, "c.workspace") if has_ws else ("", [])
        ws_col = "c.workspace" if has_ws else "NULL"
        url_col = "c.url" if _chats_has_url(self.conn) else "''"
        topic_col = "c.topic_id" if _chats_has_col(self.conn, "topic_id") else "NULL"
        try:
            rows = self.conn.execute(
                f"SELECT c.id, c.source, c.title, c.updated, c.n_msgs, {ws_col}, {url_col}, {topic_col} "
                f"FROM chats c WHERE c.updated >= ?{ws_sql} ORDER BY c.updated DESC LIMIT ?",
                [since_iso, *ws_params, max(limit * 4, 60)],
            ).fetchall()
        except sqlite3.OperationalError:
            return []
        if not rows:
            return []
        hidden = _get_hidden_triage_keys(self.conn)
        chats_map = {r[0]: tuple(r) for r in rows if f"chat:{r[0]}" not in hidden}
        if not chats_map:
            return []
        last_msgs = self._fetch_last_messages(list(chats_map.keys()))
        scored_results: list[tuple[float, dict[str, Any]]] = []
        for cid in chats_map:
            lm = last_msgs.get(cid)
            if not lm:
                continue
            role, ts, text = lm
            clean_text = _clean_open_loop_text(text)
            if not clean_text or len(clean_text) <= _MIN_OPEN_LOOP_CHARS or is_chrome_only(clean_text):
                continue
            reasons: list[str] = []
            prio = 0.0
            if role.strip().lower() in _USER_ROLES:
                reasons.append("unanswered_user_turn")
                prio += 2.5
            if _ends_with_question(clean_text):
                reasons.append("trailing_question")
                prio += 1.5
            for lbl, pat in _OPEN_LOOP_PATTERNS:
                if pat.search(clean_text):
                    reasons.append(f"marker:{lbl}")
                    prio += 1.8
            if not reasons:
                continue
            _, src, title, upd, n_msgs, ws, row_url, topic_id = chats_map[cid]
            mc = int(n_msgs or 0)
            prio += min(2.0, mc * 0.15)
            stripped_title = _clean_open_loop_text(title) if title else ""
            clean_title = sanitize_title(stripped_title) if stripped_title else "(Untitled Chat)"
            room_id = (int(topic_id) % 49) if topic_id is not None else None
            loop_item: dict[str, Any] = {
                "chat_id": cid, "title": clean_title,
                "n_msgs": mc,
                "last_role": role, "reasons": reasons,
                "priority_score": round(prio, 2),
            }
            if src:
                loop_item["source"] = src
            if row_url:
                loop_item["url"] = row_url
            if upd:
                loop_item["updated"] = upd
            if room_id is not None:
                loop_item["room_id"] = room_id
            preview = _truncate_preview(clean_text)
            if preview:
                loop_item["last_turn_preview"] = preview
            if ws and ws != "default":
                loop_item["workspace"] = ws
            if ts is not None:
                loop_item["last_message_ts"] = ts
            scored_results.append((prio, loop_item))
        scored_results.sort(key=lambda x: (x[0], x[1]["updated"] or ""), reverse=True)
        room_cap = max(1, int(max_per_room))
        room_counts: dict[int, int] = {}
        diverse_results: list[dict[str, Any]] = []
        for _, item in scored_results:
            rid = item.get("room_id")
            if rid is not None:
                if room_counts.get(rid, 0) >= room_cap:
                    continue
                room_counts[rid] = room_counts.get(rid, 0) + 1
            diverse_results.append(item)
            if len(diverse_results) >= limit:
                break
        return diverse_results

    def _fetch_last_messages(self, chat_ids: Sequence[str]) -> dict[str, tuple[str, str | None, str]]:
        out: dict[str, tuple[str, str | None, str]] = {}
        for chunk in _chunked(chat_ids):
            ph = ",".join("?" for _ in chunk)
            try:
                rows = self.conn.execute(
                    f"SELECT m.chat_id, m.idx, m.role, m.ts, m.text FROM messages m "
                    f"INNER JOIN (SELECT chat_id, MAX(idx) AS max_idx FROM messages WHERE chat_id IN ({ph}) GROUP BY chat_id) l "
                    f"ON m.chat_id = l.chat_id AND m.idx >= l.max_idx - 5 "
                    f"ORDER BY m.chat_id, m.idx DESC",
                    list(chunk),
                ).fetchall()
            except sqlite3.OperationalError:
                return out
            for cid, _idx, role, ts, text in rows:
                if cid in out:
                    continue
                txt = decompress_text(text)
                if is_chrome_only(txt) or _is_raw_console_log(txt):
                    continue
                cleaned = _clean_open_loop_text(txt)
                if not cleaned or is_chrome_only(cleaned):
                    continue
                out[cid] = (role or "", ts, cleaned)
        return out


class TopicBurstExtractor(SignalExtractor):
    signal_name = "topic_bursts"

    def extract(self, since_iso: str, workspace: str | None = None, limit: int = 10) -> list[dict[str, Any]]:
        if limit <= 0:
            return []
        has_ws = _chats_has_col(self.conn, "workspace")
        ws_sql, ws_params = self._ws_clause(workspace, "c.workspace") if has_ws else ("", [])
        try:
            rows = self.conn.execute(
                f"SELECT c.id, c.title, c.updated, c.n_msgs, c.topic_id, t.name, t.user_named "
                f"FROM chats c LEFT JOIN topics t ON c.topic_id = t.id "
                f"WHERE c.updated >= ?{ws_sql} ORDER BY c.updated DESC",
                [since_iso, *ws_params],
            ).fetchall()
        except sqlite3.OperationalError:
            return []
        buckets: dict[tuple[str, Any], dict[str, Any]] = {}
        kw_order: dict[str, int] = {}
        for cid, title, upd, n_msgs, tid, tname, unamed in rows:
            mc = int(n_msgs or 0)
            stripped_title = _clean_open_loop_text(title) if title else ""
            ctitle = sanitize_title(stripped_title) if stripped_title else "(Untitled Chat)"
            clean_tname = _clean_topic_label(tname) if (tid is not None and tname) else ""
            if tid is not None and clean_tname:
                keys = [("topic", int(tid), clean_tname, bool(unamed))]
            else:
                kws = _extract_title_keywords(ctitle)
                for kw in kws:
                    kw_order.setdefault(kw, len(kw_order))
                keys = [("title_keyword", kw, kw, False) for kw in kws]
            for kind, k, lbl, un in keys:
                b = buckets.setdefault(
                    (kind, k),
                    {
                        "topic_id": int(tid) if kind == "topic" else None,
                        "label": lbl, "source_kind": kind, "user_named": un,
                        "chat_count": 0, "message_count": 0, "latest_updated": upd,
                        "sample_titles": [], "_cids": set(),
                    },
                )
                if cid not in b["_cids"]:
                    b["_cids"].add(cid)
                    b["chat_count"] += 1
                    b["message_count"] += mc
                    if upd and (not b["latest_updated"] or upd > b["latest_updated"]):
                        b["latest_updated"] = upd
                    if len(b["sample_titles"]) < 3 and ctitle not in b["sample_titles"]:
                        b["sample_titles"].append(ctitle)

        # Require >= 2 distinct chats for any topic burst
        qualified_topics: list[dict[str, Any]] = []
        kw_by_cids: dict[frozenset[Any], list[dict[str, Any]]] = {}
        for b in buckets.values():
            if len(b["_cids"]) < _MIN_BURST_CHATS:
                continue
            if b["source_kind"] == "topic":
                qualified_topics.append(b)
            else:
                kw_by_cids.setdefault(frozenset(b["_cids"]), []).append(b)

        # Merge single-word title_keyword splits that point to the exact same chat set
        merged_kws: list[dict[str, Any]] = []
        for group in kw_by_cids.values():
            group.sort(key=lambda item: kw_order.get(item["label"], 0))
            primary = group[0]
            if len(group) > 1:
                combined_words = [g["label"] for g in group[:3]]
                primary["label"] = " ".join(combined_words)
            merged_kws.append(primary)

        candidates = qualified_topics + merged_kws
        for b in candidates:
            bonus = 1.15 if b["source_kind"] == "topic" else 1.0
            b["burst_score"] = round((b["chat_count"] * 3.0 + b["message_count"] * 0.5) * bonus, 2)
        candidates.sort(key=lambda x: (x["burst_score"], x["message_count"]), reverse=True)

        # Deduplicate overlapping single-word title_keyword bursts against higher-ranked bursts
        deduped: list[dict[str, Any]] = []
        kept_cids: list[set[Any]] = []
        for b in candidates:
            cids = b["_cids"]
            if b["source_kind"] == "title_keyword":
                if any(
                    (len(cids & prev) / len(cids)) >= _BURST_OVERLAP_THRESHOLD
                    for prev in kept_cids
                ):
                    continue
            kept_cids.append(set(cids))
            b.pop("_cids", None)
            if b.get("topic_id") is None:
                b.pop("topic_id", None)
            if not b.get("latest_updated"):
                b.pop("latest_updated", None)
            if not b.get("sample_titles"):
                b.pop("sample_titles", None)
            if b.get("source_kind") == "topic":
                b.pop("source_kind", None)
            if not b.get("user_named"):
                b.pop("user_named", None)
            deduped.append(b)
            if len(deduped) >= limit:
                break
        return deduped


class OrphanCanvasExtractor(SignalExtractor):
    signal_name = "orphan_canvases"

    def extract(
        self,
        since_iso: str,
        workspace: str | None = None,
        limit: int = 10,
        max_gdrive_per_chat: int = 1,
        include_file_path: bool = False,
        include_stubs: bool = False,
    ) -> list[dict[str, Any]]:
        if limit <= 0:
            return []
        from .db import gdrive_stub_sql, is_gdrive_stub
        ws_sql, ws_params = self._ws_clause(workspace, "cv.workspace")
        stub_sql = "" if include_stubs else f" AND {gdrive_stub_sql('cv', exclude=True)}"
        try:
            rows = self.conn.execute(
                f"SELECT cv.id, cv.chat_id, cv.title, cv.content, cv.type, cv.file_path, cv.workspace, cv.updated, c.title "
                f"FROM canvases cv LEFT JOIN chats c ON cv.chat_id = c.id "
                f"WHERE cv.updated >= ?{ws_sql}{stub_sql} ORDER BY cv.updated DESC LIMIT ?",
                [since_iso, *ws_params, max(limit * 6, 80)],
            ).fetchall()
        except sqlite3.OperationalError:
            return []
        if not rows:
            return []
        m_ws_sql, m_ws_params = self._ws_clause(workspace, "workspace")
        try:
            mn_cols = {r[1] for r in self.conn.execute("PRAGMA table_info(memory_notes)").fetchall()}
            tier_clause = " AND COALESCE(LOWER(memory_tier), '') != 'l3_archived'" if "memory_tier" in mn_cols else ""
            m_rows = self.conn.execute(
                f"SELECT title, content, tags FROM memory_notes WHERE (status IS NULL OR LOWER(status) NOT IN ('archived', 'superseded')){tier_clause}{m_ws_sql}",
                m_ws_params,
            ).fetchall()
        except sqlite3.OperationalError:
            m_rows = []
        corpus = "\n".join(f"{decompress_text(r[0])} {decompress_text(r[1])} {decompress_text(r[2])}" for r in m_rows).lower()
        results: list[dict[str, Any]] = []
        hidden = _get_hidden_triage_keys(self.conn)
        gdrive_counts: dict[str, int] = {}
        gdrive_cap = max(1, int(max_gdrive_per_chat))
        for cvid, cid, title, content, ctype, fp, ws, upd, ctitle in rows:
            if f"canvas:{cvid}" in hidden:
                continue
            dec_content = decompress_text(content)
            is_stub = is_gdrive_stub(ctype, dec_content, cvid)
            if is_stub and not include_stubs:
                continue
            if not include_stubs and "Let Gemini use **save skill to library**?" in dec_content[:400]:
                continue
            reasons: list[str] = []
            if not (fp and str(fp).strip()):
                reasons.append("missing_file_path")
            cands = [str(s).strip().lower() for s in (cvid, title, fp) if s and len(str(s).strip()) >= 4]
            if not any((c in corpus) and (re.search(rf"(?<!\w){re.escape(c)}(?!\w)", corpus) is not None) for c in cands):
                reasons.append("unreferenced_in_memory")
            if reasons:
                is_gdrive = is_stub or str(cvid or "").startswith("gdrive-")
                if is_gdrive:
                    cid_key = str(cid or "")
                    if gdrive_counts.get(cid_key, 0) >= gdrive_cap:
                        continue
                    gdrive_counts[cid_key] = gdrive_counts.get(cid_key, 0) + 1
                item: dict[str, Any] = {
                    "canvas_id": cvid, "chat_id": cid,
                    "title": title or "(Untitled Canvas)",
                    "reasons": reasons,
                }
                if ctitle:
                    item["chat_title"] = ctitle
                if ctype:
                    item["type"] = ctype
                if upd:
                    item["updated"] = upd
                preview = _truncate_preview(dec_content, 140)
                if preview:
                    item["preview"] = preview
                if ws and ws != "default":
                    item["workspace"] = ws
                if include_file_path and fp:
                    item["file_path"] = fp
                results.append(item)
                if len(results) >= limit:
                    break
        return results


class MorningRadarCompiler:
    """Compiles a sub-50ms daily local briefing across open loops, topic bursts, and orphan canvases."""

    def __init__(self, conn: sqlite3.Connection, extractors: Sequence[SignalExtractor] | None = None) -> None:
        self.conn = conn
        self.extractors = tuple(extractors) if extractors is not None else (
            OpenLoopExtractor(conn),
            TopicBurstExtractor(conn),
            OrphanCanvasExtractor(conn),
        )

    def compile_window(
        self,
        hours: int = 72,
        workspace: str | None = None,
        limit: int = 10,
        now: datetime | None = None,
        include_file_path: bool = False,
        include_stubs: bool = False,
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        end_dt = now or _utc_now()
        if end_dt.tzinfo is None:
            end_dt = end_dt.replace(tzinfo=timezone.utc)
        since_iso = _format_iso_utc(end_dt - timedelta(hours=hours))
        generated_at = _format_iso_utc(end_dt)

        safe_limit = max(0, int(limit))
        probe_limit = min(50, max(safe_limit * 3, 15))
        raw_signals = {
            ext.signal_name: (
                ext.extract(
                    since_iso=since_iso,
                    workspace=workspace,
                    limit=probe_limit,
                    include_file_path=include_file_path,
                    include_stubs=include_stubs,
                )
                if isinstance(ext, OrphanCanvasExtractor)
                else ext.extract(since_iso=since_iso, workspace=workspace, limit=probe_limit)
            )
            for ext in self.extractors
        }
        raw_ol = raw_signals.get("open_loops", [])
        raw_tb = raw_signals.get("topic_bursts", [])
        raw_oc = raw_signals.get("orphan_canvases", [])
        open_loops = raw_ol[:safe_limit]
        topic_bursts = raw_tb[:safe_limit]
        orphan_canvases = raw_oc[:safe_limit]
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)

        lines = [f"# Morning Radar ({hours}h Briefing)", f"_Generated {generated_at}_", "", "## Active Focus Areas"]
        lines.extend(
            [f"- **{b['label']}**: {b['chat_count']} chat(s), {b['message_count']} msgs" for b in topic_bursts]
            or ["- None in this window."]
        )
        lines.extend(["", "## Open Loops"])
        lines.extend(
            [f"- **{l['title']}** (`{l['chat_id']}`) [{', '.join(l['reasons'])}]" for l in open_loops]
            or ["- All recent threads look closed."]
        )
        lines.extend(["", "## Orphan Canvases"])
        lines.extend(
            [f"- **{c['title']}** (`{c['canvas_id']}`) [{', '.join(c['reasons'])}]" for c in orphan_canvases]
            or ["- None in this window."]
        )

        return {
            "generated_at": generated_at,
            "window_hours": hours,
            "since": since_iso,
            "workspace": workspace,
            "elapsed_ms": elapsed_ms,
            "counts": {
                "open_loops": len(open_loops),
                "topic_bursts": len(topic_bursts),
                "orphan_canvases": len(orphan_canvases),
            },
            "totals": {
                "open_loops": len(raw_ol),
                "topic_bursts": len(raw_tb),
                "orphan_canvases": len(raw_oc),
            },
            "open_loops": open_loops,
            "topic_bursts": topic_bursts,
            "orphan_canvases": orphan_canvases,
            "markdown_summary": "\n".join(lines),
        }


@dataclass(slots=True)
class IdeaCandidate:
    chat_id: str
    title: str
    source: str
    workspace: str | None
    topic_name: str | None
    updated: str | None
    n_msgs: int
    age_days: float
    planning_density: float
    code_density: float
    depth: float
    half_life_score: float
    energy_score: float
    last_turn_preview: str
    url: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "chat_id": self.chat_id, "title": self.title, "source": self.source,
            "url": self.url or "",
            "workspace": self.workspace, "topic_name": self.topic_name, "updated": self.updated,
            "n_msgs": self.n_msgs, "age_days": round(self.age_days, 2),
            "planning_density": round(self.planning_density, 4),
            "code_density": round(self.code_density, 4),
            "depth": round(self.depth, 3),
            "half_life_score": round(self.half_life_score, 4),
            "energy_score": round(self.energy_score, 4),
            "last_turn_preview": self.last_turn_preview,
        }


class IdeaLifecycleAnalyzer:
    """Identifies high-investment stalled threads that never materialized into a Canvas."""

    def __init__(self, conn: sqlite3.Connection, half_life_days: float = 30.0) -> None:
        self.conn = conn
        self.decay_lambda = math.log(2.0) / max(1.0, float(half_life_days))

    def find_stalled_ideas(
        self,
        min_turns: int = 6,
        days_quiet: int = 14,
        limit: int = 10,
        workspace: str | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        if limit <= 0:
            return {
                "min_turns": min_turns,
                "days_quiet": days_quiet,
                "workspace": workspace,
                "count": 0,
                "stalled_ideas": [],
            }
        ref_now = now or _utc_now()
        if ref_now.tzinfo is None:
            ref_now = ref_now.replace(tzinfo=timezone.utc)
        cutoff_iso = _format_iso_utc(ref_now - timedelta(days=days_quiet))

        has_ws = _chats_has_col(self.conn, "workspace")
        ws_col = "c.workspace" if has_ws else "NULL"
        url_col = "c.url" if _chats_has_url(self.conn) else "''"
        sql = (
            f"SELECT c.id, c.source, c.title, c.updated, c.n_msgs, {ws_col}, t.name, {url_col} "
            "FROM chats c LEFT JOIN topics t ON c.topic_id = t.id "
            "LEFT JOIN canvases cv ON cv.chat_id = c.id "
            "WHERE cv.id IS NULL AND c.n_msgs >= ? AND c.updated IS NOT NULL AND c.updated != '' AND c.updated <= ? "
        )
        params: list[Any] = [min_turns, cutoff_iso]
        if workspace is not None and has_ws:
            sql += "AND c.workspace = ? "
            params.append(workspace)
        sql += "ORDER BY c.n_msgs DESC, c.updated DESC LIMIT ?"
        params.append(max(limit * 4, 40))

        try:
            rows = self.conn.execute(sql, params).fetchall()
        except sqlite3.OperationalError:
            rows = []
        candidates: list[IdeaCandidate] = []
        msgs_by_chat: dict[str, list[str]] = {}
        cand_cids = [str(r[0]) for r in rows]
        for i in range(0, len(cand_cids), 400):
            batch = cand_cids[i : i + 400]
            ph = ",".join("?" for _ in batch)
            try:
                for m_cid, m_text in self.conn.execute(
                    f"SELECT chat_id, text FROM messages WHERE chat_id IN ({ph}) ORDER BY chat_id ASC, idx ASC",
                    batch,
                ).fetchall():
                    msgs_by_chat.setdefault(str(m_cid), []).append(decompress_text(m_text))
            except sqlite3.OperationalError:
                pass

        for cid, src, title, upd, n_msgs, ws, tname, row_url in rows:
            dt = _parse_timestamp(upd)
            age_days = max(0.0, (ref_now - dt).total_seconds() / 86400.0) if dt else float(days_quiet)
            texts = msgs_by_chat.get(str(cid), [])
            total_turns = max(int(n_msgs or 0), len(texts))
            combined = "\n".join(texts)
            words = max(1, len(combined.split()))
            plan_hits = len(_PLANNING_MARKER_RE.findall(combined))
            code_hits = len(_CODE_FENCE_RE.findall(combined)) * 3 + len(_CODE_SYNTAX_RE.findall(combined))
            plan_density = min(1.0, plan_hits / max(1.0, total_turns * 1.5))
            code_density = min(1.0, code_hits / max(1.0, total_turns * 2.0))
            depth = math.log1p(total_turns) * (1.0 + 0.6 * plan_density + 0.5 * code_density) * min(2.0, math.log1p(words) / 5.0)
            half_life_score = depth * math.exp(-self.decay_lambda * age_days)
            energy_score = depth * (1.0 + plan_density + code_density)
            last_clean = ""
            for t in reversed(texts):
                c_txt = _clean_open_loop_text(t)
                if c_txt:
                    last_clean = c_txt
                    break
            last_preview = _truncate_preview(last_clean or (texts[-1] if texts else ""), 160)
            candidates.append(
                IdeaCandidate(
                    chat_id=str(cid), title=str(title or "(Untitled)"), source=str(src or ""),
                    workspace=ws, topic_name=tname, updated=upd, n_msgs=total_turns,
                    age_days=age_days, planning_density=plan_density, code_density=code_density,
                    depth=depth, half_life_score=half_life_score, energy_score=energy_score,
                    last_turn_preview=last_preview, url=str(row_url or ""),
                )
            )

        candidates.sort(key=lambda c: (-c.energy_score, -c.half_life_score))
        top = [c.to_dict() for c in candidates[:limit]]
        return {
            "min_turns": min_turns,
            "days_quiet": days_quiet,
            "workspace": workspace,
            "count": len(top),
            "stalled_ideas": top,
        }
