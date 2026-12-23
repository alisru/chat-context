"""Chat Context v1.8.0 — Feature 3: One-Click Cross-AI Baton Pass & Past-Self Critic.

Pure Python 3.10+ stdlib implementation (zero external deps, zero LLM calls).
Provides:
- BatonHandoffBuilder: builds token-budgeted cross-AI handoff packets with pluggable
  HandoffFormatter strategies (Markdown, Claude Code, Cursor, Web Chat).
- PastSelfCritic: searches past memory_notes & messages for counter-evidence and
  cautionary post-mortem signals before repeating an old mistake.
"""

from __future__ import annotations

import abc
from collections import Counter
from dataclasses import dataclass, field
import math
import re
import sqlite3
from typing import Any, Sequence

try:
    from ctx.storage_codec import decompress_text, reconstruct_chunks
except ImportError:  # pragma: no cover
    from storage_codec import decompress_text, reconstruct_chunks  # type: ignore

_STOPWORDS: frozenset[str] = frozenset(
    {
        "a", "about", "above", "after", "again", "against", "all", "am", "an", "and",
        "any", "are", "as", "at", "be", "because", "been", "before", "being", "below",
        "between", "both", "but", "by", "can", "could", "did", "do", "does", "doing",
        "down", "during", "each", "few", "for", "from", "further", "had", "has", "have",
        "having", "he", "her", "here", "hers", "him", "his", "how", "i", "if", "in",
        "into", "is", "it", "its", "just", "me", "more", "most", "my", "no", "nor",
        "not", "now", "of", "off", "on", "once", "only", "or", "other", "our", "out",
        "over", "own", "same", "she", "should", "so", "some", "such", "than", "that",
        "the", "their", "them", "then", "there", "these", "they", "this", "those",
        "through", "to", "too", "under", "until", "up", "very", "was", "we", "were",
        "what", "when", "where", "which", "while", "who", "will", "with", "would", "you", "your",
    }
)

_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9_\-']{1,}")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")
_WHITESPACE_RE = re.compile(r"\s+")

_DECISION_CUES: tuple[tuple[str, re.Pattern[str], float], ...] = (
    ("locked", re.compile(r"\blocked\b", re.IGNORECASE), 2.5),
    ("decided", re.compile(r"\bdecided\b", re.IGNORECASE), 2.4),
    ("never", re.compile(r"\bnever\b", re.IGNORECASE), 2.2),
    ("must", re.compile(r"\bmust\b", re.IGNORECASE), 2.0),
    ("requirement", re.compile(r"\b(?:requirement|constraint|rule)\b", re.IGNORECASE), 1.9),
    ("do not", re.compile(r"\b(?:do not|don't)\b", re.IGNORECASE), 1.6),
    ("keep", re.compile(r"\bkeep\b", re.IGNORECASE), 1.4),
    ("use", re.compile(r"\buse\b", re.IGNORECASE), 1.1),
    ("always", re.compile(r"\balways\b", re.IGNORECASE), 1.5),
    ("avoid", re.compile(r"\bavoid\b", re.IGNORECASE), 1.6),
)

_CAUTION_CUES: tuple[tuple[str, re.Pattern[str], float], ...] = (
    ("never again", re.compile(r"\bnever\s+again\b", re.IGNORECASE), 2.8),
    ("bad idea", re.compile(r"\bbad\s+idea\b", re.IGNORECASE), 2.5),
    ("too complex", re.compile(r"\btoo\s+complex\b", re.IGNORECASE), 2.4),
    ("regret", re.compile(r"\bregret(?:ted|s|ting)?\b", re.IGNORECASE), 2.3),
    ("broke", re.compile(r"\b(?:broke|broken|breaks)\b", re.IGNORECASE), 2.1),
    ("failed", re.compile(r"\b(?:failed|failing|failure|fails)\b", re.IGNORECASE), 2.0),
    ("avoid", re.compile(r"\bavoid(?:ed|ing|s)?\b", re.IGNORECASE), 1.9),
    ("bloat", re.compile(r"\bbloat(?:ed|ing)?\b", re.IGNORECASE), 1.9),
    ("bug", re.compile(r"\bbug(?:s|gy)?\b", re.IGNORECASE), 1.7),
    ("slow", re.compile(r"\bslow(?:ed|er|ness)?\b", re.IGNORECASE), 1.6),
    ("don't", re.compile(r"\b(?:don't|do\s+not)\b", re.IGNORECASE), 1.3),
    ("reverted", re.compile(r"\b(?:reverted|rollback|rolled\s+back|abandoned)\b", re.IGNORECASE), 2.2),
    ("mistake", re.compile(r"\b(?:mistake|pitfall|over-?engineered)\b", re.IGNORECASE), 2.1),
)


def estimate_tokens(text: str) -> int:
    return max(1, math.ceil(len(text) / 4)) if text else 0


def normalize_whitespace(text: str) -> str:
    return _WHITESPACE_RE.sub(" ", (text or "")).strip()


def truncate_text(text: str, max_chars: int, suffix: str = "...") -> str:
    cleaned = (text or "").strip()
    if max_chars <= 0:
        return ""
    if len(cleaned) <= max_chars:
        return cleaned
    if max_chars <= len(suffix):
        return cleaned[:max_chars]
    cutoff = max_chars - len(suffix)
    cand = cleaned[:cutoff].rstrip()
    last_sp = cand.rfind(" ")
    if last_sp > cutoff // 2:
        cand = cand[:last_sp].rstrip()
    return f"{cand}{suffix}"


def extract_keywords(text: str, max_terms: int = 24) -> list[str]:
    raw = _TOKEN_RE.findall((text or "").lower())
    filtered = [
        t.strip("'-_")
        for t in raw
        if t.strip("'-_") and t.strip("'-_") not in _STOPWORDS and len(t.strip("'-_")) >= 2
    ]
    return [term for term, _ in Counter(filtered).most_common(max_terms)] if filtered else []


def extract_token_set(text: str) -> set[str]:
    return set(extract_keywords(text, max_terms=200))


def split_sentences(text: str) -> list[str]:
    if not text:
        return []
    return [normalize_whitespace(p) for p in _SENTENCE_SPLIT_RE.split(text.strip()) if normalize_whitespace(p)]


_XML_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ufffe\uffff]")


def _xml_attr(value: str) -> str:
    return _XML_CTRL_RE.sub("", value or "").replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;").replace(">", "&gt;")


def _xml_text(value: str) -> str:
    return _XML_CTRL_RE.sub("", value or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _rows_to_dicts(cursor: sqlite3.Cursor, rows: Sequence[Any]) -> list[dict[str, Any]]:
    if not cursor.description:
        return []
    cols = [c[0] for c in cursor.description]
    return [dict(r) if isinstance(r, dict) else {c: r[i] for i, c in enumerate(cols)} for r in rows]


@dataclass
class HandoffPacket:
    chat_id: str
    source: str
    title: str
    original_goal: str
    locked_decisions: list[str] = field(default_factory=list)
    linked_canvases: list[dict[str, Any]] = field(default_factory=list)
    last_turns: list[dict[str, Any]] = field(default_factory=list)
    estimated_tokens: int = 0
    formatted_text: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "chat_id": self.chat_id,
            "source": self.source,
            "title": self.title,
            "original_goal": self.original_goal,
            "locked_decisions": list(self.locked_decisions),
            "linked_canvases": [dict(c) for c in self.linked_canvases],
            "last_turns": [dict(t) for t in self.last_turns],
            "estimated_tokens": self.estimated_tokens,
            "formatted_text": self.formatted_text,
        }


@dataclass
class CautionaryEcho:
    source_type: str
    ref_id: str
    title: str
    excerpt: str
    caution_signals: list[str]
    score: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_type": self.source_type,
            "ref_id": self.ref_id,
            "title": self.title,
            "excerpt": self.excerpt,
            "caution_signals": list(self.caution_signals),
            "score": round(self.score, 4),
        }


class HandoffFormatter(abc.ABC):
    target_name: str = "base"

    @abc.abstractmethod
    def format(self, packet: HandoffPacket) -> str:
        """Render HandoffPacket for target AI."""

    @staticmethod
    def _role_label(role: str) -> str:
        low = (role or "unknown").strip().lower()
        if low in {"user", "human"}:
            return "User"
        if low in {"assistant", "model", "ai"}:
            return "Assistant"
        return low.capitalize()


class MarkdownFormatter(HandoffFormatter):
    target_name = "markdown"

    def format(self, packet: HandoffPacket) -> str:
        lines = [
            f"# Handoff: {packet.title or packet.chat_id}",
            f"- **Chat ID:** `{packet.chat_id}`",
            f"- **Origin Source:** `{packet.source or 'unknown'}`",
            "", "## Original Goal",
            packet.original_goal or "(No opening user goal captured.)",
        ]
        if packet.locked_decisions:
            lines.extend(["", "## Locked Decisions & Constraints"])
            lines.extend(f"- {d}" for d in packet.locked_decisions)
        if packet.linked_canvases:
            lines.extend(["", "## Linked Canvases"])
            for cv in packet.linked_canvases:
                fp = f" (`{cv['file_path']}`)" if cv.get("file_path") else ""
                lines.append(f"- **{cv.get('title', 'Untitled')}** [{cv.get('type', 'artifact')}]{fp}: {cv.get('excerpt', '')}")
        if packet.last_turns:
            lines.extend(["", "## Recent Turns"])
            for t in packet.last_turns:
                lines.append(f"### Turn {t.get('idx', '')} ({self._role_label(str(t.get('role', '')))})")
                lines.append(str(t.get("text", "")))
                lines.append("")
        return "\n".join(lines).strip()


class ClaudeCodeFormatter(HandoffFormatter):
    target_name = "claude_code"

    def format(self, packet: HandoffPacket) -> str:
        parts = [
            f'<handoff_context chat_id="{_xml_attr(packet.chat_id)}" source="{_xml_attr(packet.source or "unknown")}" title="{_xml_attr(packet.title or packet.chat_id)}">',
            f"  <original_goal>{_xml_text(packet.original_goal or 'No opening goal captured.')}</original_goal>",
        ]
        if packet.locked_decisions:
            parts.append("  <locked_decisions>")
            parts.extend(f"    <decision>{_xml_text(str(d))}</decision>" for d in packet.locked_decisions)
            parts.append("  </locked_decisions>")
        if packet.linked_canvases:
            parts.append("  <linked_canvases>")
            for cv in packet.linked_canvases:
                parts.append(f'    <canvas id="{_xml_attr(str(cv.get("id", "")))}" title="{_xml_attr(str(cv.get("title", "")))}">{_xml_text(str(cv.get("excerpt", "")))}</canvas>')
            parts.append("  </linked_canvases>")
        if packet.last_turns:
            parts.append("  <recent_turns>")
            for t in packet.last_turns:
                parts.append(f'    <turn idx="{_xml_attr(str(t.get("idx", "")))}" role="{_xml_attr(str(t.get("role", "")))}">{_xml_text(str(t.get("text", "")))}</turn>')
            parts.append("  </recent_turns>")
        parts.append("</handoff_context>")
        return "\n".join(parts)


class CursorFormatter(HandoffFormatter):
    target_name = "cursor"

    def format(self, packet: HandoffPacket) -> str:
        lines = [
            f"### Cursor Handoff: {packet.title or packet.chat_id}",
            f"Origin: {packet.source or 'unknown'} | Chat ID: {packet.chat_id}",
            "", "**Objective**", packet.original_goal or "Continue the active task.",
        ]
        if packet.locked_decisions:
            lines.extend(["", "**Constraints (Do Not Violate)**"])
            lines.extend(f"- {d}" for d in packet.locked_decisions)
        if packet.linked_canvases:
            lines.extend(["", "**Referenced Files & Canvases**"])
            for cv in packet.linked_canvases:
                ref = f"@{cv['file_path']}" if cv.get("file_path") else cv.get("title", "Untitled")
                lines.append(f"- {ref}: {cv.get('excerpt', '')}")
        if packet.last_turns:
            lines.extend(["", "**Recent Thread State**"])
            lines.extend(f"[{self._role_label(str(t.get('role', '')))}]: {t.get('text', '')}" for t in packet.last_turns)
        return "\n".join(lines).strip()


class WebChatFormatter(HandoffFormatter):
    target_name = "web_chat"

    def format(self, packet: HandoffPacket) -> str:
        lines = [
            f'Continuing an earlier {packet.source or "AI"} session titled "{packet.title or packet.chat_id}":',
            "", f"Original goal: {packet.original_goal or 'Not specified.'}",
        ]
        if packet.locked_decisions:
            lines.extend(["", "Locked decisions:"])
            lines.extend(f"{i}. {d}" for i, d in enumerate(packet.locked_decisions, 1))
        if packet.linked_canvases:
            lines.extend(["", "Related artifacts:"])
            lines.extend(f"- {cv.get('title', 'Untitled')}: {cv.get('excerpt', '')}" for cv in packet.linked_canvases)
        if packet.last_turns:
            lines.extend(["", "Most recent exchange:"])
            lines.extend(f"{self._role_label(str(t.get('role', '')))}: {t.get('text', '')}" for t in packet.last_turns)
        return "\n".join(lines).strip()


FORMATTER_REGISTRY: dict[str, type[HandoffFormatter]] = {
    "markdown": MarkdownFormatter, "md": MarkdownFormatter,
    "claude_code": ClaudeCodeFormatter, "claude-code": ClaudeCodeFormatter, "claude": ClaudeCodeFormatter,
    "cursor": CursorFormatter,
    "web_chat": WebChatFormatter, "web-chat": WebChatFormatter, "web": WebChatFormatter,
}


def get_formatter(target: str) -> HandoffFormatter:
    cls = FORMATTER_REGISTRY.get((target or "markdown").strip().lower())
    if cls is None:
        raise ValueError(f"Unsupported handoff target '{target}'.")
    return cls()


class BatonHandoffBuilder:
    """Deterministically builds token-budgeted cross-AI handoff packets from SQLite."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def build_handoff(
        self,
        chat_id: str,
        target: str = "markdown",
        token_budget: int = 1800,
        last_n_turns: int = 4,
    ) -> dict[str, Any]:
        if token_budget <= 0:
            raise ValueError("token_budget must be positive.")
        formatter = get_formatter(target)
        cur = self._conn.execute(
            "SELECT id, source, title, started, updated, n_msgs, topic_id, workspace FROM chats WHERE id = ?",
            (chat_id,),
        )
        chats = _rows_to_dicts(cur, cur.fetchall())
        if not chats:
            raise ValueError(f"Chat not found: {chat_id}")
        chat = chats[0]

        m_cur = self._conn.execute(
            "SELECT chat_id, idx, role, ts, text FROM messages WHERE chat_id = ? ORDER BY idx ASC",
            (chat_id,),
        )
        messages = _rows_to_dicts(m_cur, m_cur.fetchall())
        for m in messages:
            m["text"] = decompress_text(m.get("text"))
        original_goal = self._extract_original_goal(messages)
        keywords = set(
            extract_keywords(
                f"{chat.get('title', '')} {original_goal} " + " ".join(str(m.get("text", ""))[:300] for m in messages[-4:])
            )
        )
        msg_decisions = self._extract_message_decisions(messages)
        note_decisions = self._fetch_matching_notes(keywords, chat.get("workspace"))
        locked_decisions = self._dedup_decisions(note_decisions + msg_decisions)[:10]
        linked_canvases = self._fetch_linked_canvases(chat_id)
        last_turns = [
            {"idx": m["idx"], "role": m["role"], "ts": m.get("ts"), "text": truncate_text(str(m.get("text", "")), 500)}
            for m in (messages[-last_n_turns:] if last_n_turns > 0 else [])
        ]

        packet = HandoffPacket(
            chat_id=str(chat["id"]),
            source=str(chat.get("source") or ""),
            title=str(chat.get("title") or ""),
            original_goal=original_goal,
            locked_decisions=locked_decisions,
            linked_canvases=linked_canvases,
            last_turns=last_turns,
        )
        self._fit_to_budget(packet, formatter, token_budget)
        return packet.to_dict()

    @staticmethod
    def _extract_original_goal(messages: list[dict[str, Any]]) -> str:
        user_msgs = [
            m for m in messages
            if str(m.get("role", "")).lower() in {"user", "human"} and normalize_whitespace(str(m.get("text", "")))
        ]
        target = user_msgs[0] if user_msgs else (messages[0] if messages else None)
        if not target:
            return ""
        return truncate_text(normalize_whitespace(str(target.get("text", "")).split("\n\n")[0]), 400)

    @staticmethod
    def _extract_message_decisions(messages: list[dict[str, Any]], max_items: int = 8) -> list[str]:
        scored: list[tuple[float, str]] = []
        seen: set[str] = set()
        for m in messages:
            boost = 1.25 if str(m.get("role", "")).lower() in {"user", "human"} else 1.0
            for sent in split_sentences(str(m.get("text", ""))):
                if len(sent) < 12 or sent.endswith("?"):
                    continue
                score = sum(w for _, pat, w in _DECISION_CUES if pat.search(sent)) * boost
                if score > 0:
                    norm = sent.lower()
                    if norm not in seen:
                        seen.add(norm)
                        scored.append((score, truncate_text(sent, 220)))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [s for _, s in scored[:max_items]]

    def _has_memory_tier_column(self) -> bool:
        try:
            cols = {str(r[1]).lower() for r in self._conn.execute("PRAGMA table_info(memory_notes)").fetchall()}
            return "memory_tier" in cols
        except sqlite3.Error:
            return False

    def _query_matching_notes_tier(
        self,
        keywords: set[str],
        workspace: str | None,
        tier_filter: str | None = None,
    ) -> list[str]:
        try:
            sql = "SELECT title, content, tags, category, entity_key, status FROM memory_notes WHERE (status IS NULL OR LOWER(status) IN ('active', 'pinned'))"
            params: list[Any] = []
            if tier_filter is not None:
                sql += " AND COALESCE(memory_tier, 'active') = ?"
                params.append(tier_filter)
            if workspace:
                sql += " AND (workspace = ? OR workspace IS NULL OR workspace = '')"
                params.append(workspace)
            cur = self._conn.execute(sql, params)
            rows = _rows_to_dicts(cur, cur.fetchall())
        except sqlite3.OperationalError:
            return []
        scored: list[tuple[float, str]] = []
        for r in rows:
            r_content = decompress_text(r.get("content", ""))
            ntoks = extract_token_set(f"{r.get('title', '')} {r_content} {r.get('tags', '')} {r.get('entity_key', '')}")
            ov = keywords & ntoks
            if not ov:
                continue
            sc = len(ov) / max(1, min(len(keywords), 12))
            if str(r.get("status", "")).lower() == "pinned":
                sc += 0.5
            if str(r.get("category", "")).lower() in {"decision", "rule", "constraint"}:
                sc += 0.3
            scored.append((sc, f"[Memory: {r.get('title', '')}] {truncate_text(normalize_whitespace(r_content), 180)}"))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [t for _, t in scored]

    def _fetch_matching_notes(self, keywords: set[str], workspace: str | None, max_notes: int = 5) -> list[str]:
        if not keywords or max_notes <= 0:
            return []
        if not self._has_memory_tier_column():
            return self._query_matching_notes_tier(keywords, workspace, tier_filter=None)[:max_notes]

        active_hits = self._query_matching_notes_tier(keywords, workspace, tier_filter="active")[:max_notes]
        if len(active_hits) >= max_notes:
            return active_hits

        seen = set(active_hits)
        archived_hits = [
            t
            for t in self._query_matching_notes_tier(keywords, workspace, tier_filter="l3_archived")
            if t not in seen
        ]
        return (active_hits + archived_hits)[:max_notes]

    def _fetch_linked_canvases(self, chat_id: str) -> list[dict[str, Any]]:
        try:
            cur = self._conn.execute(
                "SELECT id, title, content, type, file_path FROM canvases WHERE chat_id = ? ORDER BY updated DESC",
                (chat_id,),
            )
            rows = _rows_to_dicts(cur, cur.fetchall())
        except sqlite3.OperationalError:
            return []
        return [
            {
                "id": str(r.get("id", "")),
                "title": str(r.get("title", "Untitled")),
                "type": str(r.get("type", "artifact")),
                "file_path": str(r.get("file_path", "")),
                "excerpt": truncate_text(normalize_whitespace(decompress_text(r.get("content", ""))), 220),
            }
            for r in rows[:6]
        ]

    @staticmethod
    def _dedup_decisions(items: list[str]) -> list[str]:
        seen, out = set(), []
        for it in items:
            k = it.lower().strip()
            if k and k not in seen:
                seen.add(k)
                out.append(it)
        return out

    @staticmethod
    def _fit_to_budget(packet: HandoffPacket, formatter: HandoffFormatter, token_budget: int) -> None:
        text = formatter.format(packet)
        while estimate_tokens(text) > token_budget:
            if len(packet.last_turns) > 1:
                packet.last_turns.pop(0)
            elif len(packet.linked_canvases) > 1:
                packet.linked_canvases.pop()
            elif len(packet.locked_decisions) > 2:
                packet.locked_decisions.pop()
            else:
                char_limit = max(0, token_budget * 4)
                if char_limit <= 0:
                    text = ""
                elif text.lstrip().startswith("<") and "</" in text:
                    # Preserve valid XML by dropping inner lines/elements before hard slicing
                    lines = text.splitlines()
                    while len(lines) > 2 and estimate_tokens("\n".join(lines)) > token_budget:
                        lines.pop(len(lines) // 2)
                    text = "\n".join(lines)
                    if estimate_tokens(text) > token_budget:
                        m_root = re.match(r"\s*<([a-zA-Z_][a-zA-Z0-9_-]*)\b", text)
                        if m_root:
                            root_tag = m_root.group(1)
                            root_close = f"</{root_tag}>"
                            if char_limit < len(root_close):
                                text = ""
                            else:
                                def _closing_suffix(xml_frag: str) -> str:
                                    stack: list[str] = []
                                    for m in re.finditer(r"<(/?)([a-zA-Z_][a-zA-Z0-9_-]*)(?:\s[^>]*)?(/?)>", xml_frag):
                                        is_close, tag, is_self = m.group(1), m.group(2), m.group(3)
                                        if is_self:
                                            continue
                                        if is_close:
                                            if stack and stack[-1] == tag:
                                                stack.pop()
                                            elif tag in stack:
                                                while stack and stack[-1] != tag:
                                                    stack.pop()
                                                if stack:
                                                    stack.pop()
                                        else:
                                            stack.append(tag)
                                    return "".join(f"</{t}>" for t in reversed(stack))

                                keep = max(0, char_limit - len(root_close))
                                cut = text[:keep]
                                keep_start = max(0, len(cut) - 16)
                                if "<" in cut[keep_start:]:
                                    last_lt = cut.rfind("<")
                                    if ">" not in cut[last_lt:]:
                                        cut = cut[:last_lt]
                                suffix = _closing_suffix(cut)
                                while cut and len(cut) + len(suffix) > char_limit:
                                    excess = len(cut) + len(suffix) - char_limit
                                    cut = cut[:max(0, len(cut) - excess)]
                                    last_lt = cut.rfind("<")
                                    if last_lt >= 0 and ">" not in cut[last_lt:]:
                                        cut = cut[:last_lt]
                                    suffix = _closing_suffix(cut)
                                if cut and len(cut) + len(suffix) <= char_limit:
                                    text = cut + suffix
                                else:
                                    text = ""
                        else:
                            text = truncate_text(text, char_limit)
                else:
                    text = truncate_text(text, char_limit)
                break
            text = formatter.format(packet)
        packet.formatted_text = text
        packet.estimated_tokens = estimate_tokens(text)


class PastSelfCritic:
    """'What Would Past-Me Say?' — surfaces past post-mortems, lessons, and superseded decisions."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def find_counter_evidence(
        self, proposal_text: str, top_k: int = 5, workspace: str | None = None
    ) -> dict[str, Any]:
        prop_toks = extract_token_set(proposal_text)
        if not prop_toks or top_k <= 0:
            return {"proposal": proposal_text, "cautionary_echoes": [], "count": 0}

        echoes: list[CautionaryEcho] = []

        # 1. Scan memory_notes (prioritizing superseded / decision / lesson notes)
        try:
            sql = "SELECT id, title, content, category, status FROM memory_notes"
            params: list[Any] = []
            if workspace:
                sql += " WHERE (workspace = ? OR workspace IS NULL OR workspace = '')"
                params.append(workspace)
            cur = self._conn.execute(sql, params)
            for r in _rows_to_dicts(cur, cur.fetchall()):
                r_content = decompress_text(r.get("content", ""))
                full = f"{r.get('title', '')} {r_content}"
                ov = prop_toks & extract_token_set(full)
                if not ov:
                    continue
                signals: list[str] = []
                caution_w = 0.0
                for lbl, pat, w in _CAUTION_CUES:
                    if pat.search(full):
                        signals.append(lbl)
                        caution_w += w
                status_l = str(r.get("status", "")).lower()
                cat_l = str(r.get("category", "")).lower()
                if status_l == "superseded":
                    signals.append("superseded_decision")
                    caution_w += 2.2
                if cat_l in {"decision", "lesson", "postmortem", "warning"}:
                    signals.append(f"category:{cat_l}")
                    caution_w += 1.0
                if not signals:
                    continue
                overlap_score = len(ov) / max(1, len(prop_toks))
                score = overlap_score * 3.0 + caution_w
                echoes.append(
                    CautionaryEcho(
                        source_type="memory_note",
                        ref_id=str(r["id"]),
                        title=str(r.get("title", "")),
                        excerpt=truncate_text(normalize_whitespace(r_content), 260),
                        caution_signals=sorted(set(signals)),
                        score=score,
                    )
                )
        except sqlite3.OperationalError:
            pass

        # 2. Search chunks_fts first for historical post-mortems, falling back to recent messages
        seen_cids: set[str] = set()
        fts_rows: list[dict[str, Any]] = []
        fts_terms = [f'"{t}"*' if len(t) >= 3 else f'"{t}"' for t in sorted(prop_toks)[:8]]
        if fts_terms:
            try:
                fts_q = " OR ".join(fts_terms)
                fsql = (
                    "SELECT cf.chat_id, cf.rowid AS idx, cf.text, COALESCE(c.title, cf.chat_id) AS chat_title "
                    "FROM chunks_fts cf LEFT JOIN chats c ON c.id = cf.chat_id "
                    "WHERE chunks_fts MATCH ?"
                )
                fparams: list[Any] = [fts_q]
                if workspace:
                    fsql += " AND c.workspace = ?"
                    fparams.append(workspace)
                fsql += " ORDER BY bm25(chunks_fts) ASC LIMIT 120"
                fcur = self._conn.execute(fsql, fparams)
                fts_rows = _rows_to_dicts(fcur, fcur.fetchall())
                missing_cids = [int(r["idx"]) for r in fts_rows if not decompress_text(r.get("text")) and r.get("idx") is not None]
                if missing_cids:
                    recon = reconstruct_chunks(self._conn, missing_cids)
                    for r in fts_rows:
                        if not decompress_text(r.get("text")) and r.get("idx") is not None:
                            r["text"] = recon.get(int(r["idx"]), "")
            except sqlite3.OperationalError:
                fts_rows = []

        if not fts_rows:
            try:
                sql = (
                    "SELECT m.chat_id, m.idx, m.text, COALESCE(c.title, m.chat_id) AS chat_title "
                    "FROM messages m LEFT JOIN chats c ON c.id = m.chat_id"
                )
                params: list[Any] = []
                if workspace:
                    sql += " WHERE c.workspace = ?"
                    params.append(workspace)
                sql += " ORDER BY m.rowid DESC LIMIT 500"
                cur = self._conn.execute(sql, params)
                fts_rows = _rows_to_dicts(cur, cur.fetchall())
            except sqlite3.OperationalError:
                fts_rows = []

        for r in fts_rows:
            txt = decompress_text(r.get("text"))
            ov = prop_toks & extract_token_set(txt)
            if not ov:
                continue
            signals: list[str] = []
            caution_w = 0.0
            for lbl, pat, w in _CAUTION_CUES:
                if pat.search(txt):
                    signals.append(lbl)
                    caution_w += w
            if not signals:
                continue
            cid = str(r.get("chat_id", ""))
            if cid in seen_cids:
                continue
            seen_cids.add(cid)
            score = (len(ov) / max(1, len(prop_toks))) * 2.5 + caution_w
            echoes.append(
                CautionaryEcho(
                    source_type="message",
                    ref_id=f"{cid}#{r.get('idx', 0)}",
                    title=str(r.get("chat_title", "")),
                    excerpt=truncate_text(normalize_whitespace(txt), 260),
                    caution_signals=sorted(set(signals)),
                    score=score,
                )
            )

        echoes.sort(key=lambda e: (-e.score, e.ref_id))
        top = []
        for e in echoes[:top_k]:
            d = e.to_dict()
            if e.source_type == "message" and "#" in e.ref_id:
                d["chat_id"] = e.ref_id.split("#", 1)[0]
            d["summary"] = ", ".join(s.replace("_", " ").title() for s in e.caution_signals) or "Caution"
            top.append(d)
        return {"proposal": proposal_text, "cautionary_echoes": top, "count": len(top)}
