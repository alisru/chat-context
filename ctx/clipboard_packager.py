"""Ambient Clipboard Teleporter (Feature E2) for Chat Context v2.5.0.

Searches active memory notes, canvases, and chat chunks in the Chat Context
SQLite database, deduplicates snippets, packs them strictly within a target
token budget, renders clipboard-ready context via pluggable format adapters,
and supports exporting packs to auto-expiring temp files.
"""

from __future__ import annotations

import abc
from dataclasses import dataclass, field
from datetime import datetime, timezone
import math
from pathlib import Path
import re
import secrets
import sqlite3
import time
from typing import Any, Sequence

try:
    from ctx.text_hygiene import (
        noise_score,
        sanitize_title,
        strip_chunk_framing,
        strip_noise_lines,
        strip_ui_chrome,
    )
except ImportError:  # pragma: no cover
    from text_hygiene import (  # type: ignore
        noise_score,
        sanitize_title,
        strip_chunk_framing,
        strip_noise_lines,
        strip_ui_chrome,
    )

try:
    from ctx.storage_codec import decompress_text, reconstruct_chunks
except ImportError:  # pragma: no cover
    from storage_codec import decompress_text, reconstruct_chunks  # type: ignore

try:
    from ctx.db import DATA_ROOT, ROOT
except ImportError:  # pragma: no cover
    try:
        from db import DATA_ROOT, ROOT  # type: ignore
    except ImportError:  # pragma: no cover
        ROOT = Path(__file__).resolve().parent.parent
        DATA_ROOT = ROOT

CHARS_PER_TOKEN: int = 4
DEFAULT_TOKEN_BUDGET: int = 1200
MAX_TOKEN_BUDGET: int = 2_000_000
MIN_SNIPPET_TOKENS: int = 24
DEDUP_PREFIX_LEN: int = 160
MAX_CANDIDATES_PER_SOURCE: int = 40
DEFAULT_TMP_PACKS_DIR: Path = DATA_ROOT / "data" / "tmp_packs"
TEMP_PACK_EXTENSIONS: frozenset[str] = frozenset({".md", ".txt", ".xml"})

_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_XML_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ufffe\uffff]")
_FTS_RESERVED = frozenset({"AND", "OR", "NOT", "NEAR"})
_WINDOWS_RESERVED_NAMES = frozenset(
    {
        "con",
        "prn",
        "aux",
        "nul",
        *(f"com{i}" for i in range(1, 10)),
        *(f"lpt{i}" for i in range(1, 10)),
    }
)
_FORMAT_ALIASES: dict[str, str] = {
    "md": "markdown",
    "markdown": "markdown",
    "xml": "xml",
    "plain": "plain",
    "txt": "plain",
    "text": "plain",
}
_FORMAT_EXTENSIONS: dict[str, str] = {
    "markdown": ".md",
    "xml": ".xml",
    "plain": ".txt",
}


def _safe_text(val: Any) -> str:
    """Safely decode any SQLite value (str, compressed BLOB, memoryview, None) to str."""
    if val is None:
        return ""
    try:
        out = decompress_text(val)
        return out if isinstance(out, str) else str(out)
    except Exception:
        if isinstance(val, memoryview):
            val = val.tobytes()
        if isinstance(val, (bytes, bytearray)):
            return bytes(val).decode("utf-8", errors="replace")
        return str(val)


def _coerce_budget(value: Any, default: int = DEFAULT_TOKEN_BUDGET) -> int:
    """Coerce a token budget value safely to a non-negative integer."""
    if value is None or isinstance(value, bool):
        return max(1, int(default))
    try:
        if isinstance(value, int):
            parsed = value
        elif isinstance(value, float):
            if not math.isfinite(value):
                return max(1, int(default))
            parsed = int(value)
        else:
            raw = str(value).strip()
            if not raw:
                return max(1, int(default))
            fval = float(raw)
            if not math.isfinite(fval):
                return max(1, int(default))
            parsed = int(fval)
    except (TypeError, ValueError, OverflowError):
        return max(1, int(default))
    return max(0, min(parsed, MAX_TOKEN_BUDGET))


def _coerce_finite_float(value: Any, default: float = 0.0) -> float:
    """Convert value to a finite float, returning default for None/NaN/Inf/invalid."""
    if value is None or isinstance(value, bool):
        return default
    try:
        fval = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return fval if math.isfinite(fval) else default


def _normalize_chat_ids(chat_ids: Sequence[str] | str | None) -> list[str]:
    """Normalize chat_ids from a sequence or comma-separated string into unique clean IDs."""
    if chat_ids is None:
        return []
    raw_items: Sequence[Any]
    if isinstance(chat_ids, str):
        raw_items = chat_ids.split(",")
    else:
        raw_items = chat_ids
    seen: set[str] = set()
    cleaned: list[str] = []
    for item in raw_items:
        cid = _safe_text(item).strip()
        if cid and cid not in seen:
            seen.add(cid)
            cleaned.append(cid)
    return cleaned


def _sanitize_filename_slug(raw: str, fallback: str = "context", max_len: int = 48) -> str:
    """Sanitize arbitrary text into a safe, portable, path-traversal-proof filename slug."""
    text = _safe_text(raw).strip().lower()
    # Strip any path components or traversal markers before alnum folding
    text = text.replace("..", " ").replace("/", " ").replace("\\", " ")
    slug = _NON_ALNUM_RE.sub("_", text).strip("_")
    if len(slug) > max_len:
        slug = slug[:max_len].rstrip("_")
    if not slug or slug in _WINDOWS_RESERVED_NAMES:
        slug = fallback
    return slug


def estimate_tokens(text: str) -> int:
    """Estimate token count using the ~4 characters per token heuristic."""
    if not text:
        return 0
    return math.ceil(len(text) / CHARS_PER_TOKEN)


def _normalize_for_dedup(text: str) -> str:
    return _NON_ALNUM_RE.sub(" ", _safe_text(text).lower()).strip()


def _fnv1a_64(text: str) -> str:
    h = 0xCBF29CE484222325
    for b in text.encode("utf-8"):
        h ^= b
        h = (h * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
    return f"{h:016x}"


def _tokenize_query(query: str) -> list[str]:
    seen: set[str] = set()
    terms: list[str] = []
    for match in _TOKEN_RE.findall(_safe_text(query)):
        lower = match.lower()
        if lower not in seen:
            seen.add(lower)
            terms.append(lower)
    return terms


def _build_fts_query(terms: Sequence[str]) -> str:
    clauses: list[str] = []
    for term in terms:
        cleaned = term.replace('"', "").strip()
        if not cleaned:
            continue
        if cleaned.upper() in _FTS_RESERVED or len(cleaned) < 2:
            clauses.append(f'"{cleaned}"')
        else:
            clauses.append(f'"{cleaned}"*')
    return " OR ".join(clauses)


def _escape_xml(value: Any) -> str:
    text = _XML_CTRL_RE.sub("", _safe_text(value))
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&apos;")
    )


def _single_line(value: Any) -> str:
    """Collapse newlines and excess whitespace so single-line Markdown/text headers stay intact."""
    return re.sub(r"\s+", " ", _safe_text(value)).strip()


def _clean_whitespace(text: str) -> str:
    lines = [line.rstrip() for line in _safe_text(text).replace("\r\n", "\n").split("\n")]
    compact = "\n".join(lines).strip()
    return re.sub(r"\n{3,}", "\n\n", compact)


def _truncate_text(text: str, max_chars: int) -> str:
    text = _safe_text(text)
    if max_chars <= 0:
        return ""
    if len(text) <= max_chars:
        return text
    if max_chars <= 3:
        return text[:max_chars]

    cutoff = max_chars - 3
    window = text[:cutoff]
    split_pos = max(window.rfind("\n"), window.rfind(" "))
    if split_pos >= int(cutoff * 0.6):
        window = window[:split_pos]
    return window.rstrip() + "..."


def _truncate_middle(text: str, max_chars: int) -> str:
    """Keep beginning and end of long transcripts when trimming to fit a budget."""
    text = _safe_text(text)
    if max_chars <= 0:
        return ""
    if len(text) <= max_chars:
        return text
    marker = "\n\n... [middle truncated] ...\n\n"
    if max_chars <= len(marker) + 40:
        return _truncate_text(text, max_chars)
    half = (max_chars - len(marker)) // 2
    head = text[:half].rstrip()
    tail = text[-half:].lstrip()
    return head + marker + tail


def _extract_best_excerpt(text: str, terms: Sequence[str], max_chars: int) -> str:
    if max_chars <= 0:
        return ""
    raw = _safe_text(text)
    cleaned = _clean_whitespace(strip_noise_lines(strip_chunk_framing(raw)))
    if not cleaned:
        cleaned = _clean_whitespace(strip_ui_chrome(strip_chunk_framing(raw)))
    if not cleaned:
        cleaned = _clean_whitespace(raw)
    if len(cleaned) <= max_chars:
        return cleaned
    if not terms:
        return _truncate_text(cleaned, max_chars)

    lower = cleaned.lower()
    positions: list[int] = []
    for term in terms:
        idx = lower.find(term)
        if idx != -1:
            positions.append(idx)

    if not positions:
        return _truncate_text(cleaned, max_chars)

    anchor = min(positions)
    half = max_chars // 3
    start = max(0, anchor - half)
    if start > 0:
        next_space = cleaned.find(" ", start)
        if next_space != -1 and next_space < anchor:
            start = next_space + 1

    end = start + max_chars
    if end >= len(cleaned):
        start = max(0, len(cleaned) - max_chars)
        snippet = cleaned[start:]
        if start > 0:
            snippet = "..." + snippet.lstrip()
        return _truncate_text(snippet, max_chars)

    snippet = cleaned[start:end]
    prefix = "..." if start > 0 else ""
    body_budget = max_chars - len(prefix)
    return prefix + _truncate_text(snippet, body_budget)


def _keyword_score(text: str, terms: Sequence[str]) -> float:
    if not text or not terms:
        return 0.0
    lower = _safe_text(text).lower()
    matched_terms = 0
    total_hits = 0
    for term in terms:
        count = lower.count(term)
        if count > 0:
            matched_terms += 1
            total_hits += min(count, 5)
    if matched_terms == 0:
        return 0.0
    coverage = matched_terms / len(terms)
    return coverage * 4.0 + math.log1p(total_hits)


@dataclass
class PackedItem:
    """Single context item selected for clipboard packaging."""

    kind: str  # "note" | "canvas" | "chat"
    item_id: str
    title: str
    content: str
    score: float
    source: str = ""
    updated: str = ""
    url: str = ""
    tags: str = ""
    pinned: bool = False
    estimated_tokens: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.kind = _safe_text(self.kind).strip() or "chat"
        self.item_id = _safe_text(self.item_id).strip()
        self.title = _safe_text(self.title).strip()
        self.content = _safe_text(self.content)
        self.score = _coerce_finite_float(self.score, 0.0)
        self.source = _safe_text(self.source).strip()
        self.updated = _safe_text(self.updated).strip()
        self.url = _safe_text(self.url).strip()
        self.tags = _safe_text(self.tags).strip()
        self.pinned = bool(self.pinned)
        if self.estimated_tokens <= 0:
            self.estimated_tokens = estimate_tokens(self.content)

    def with_content(self, new_content: str) -> PackedItem:
        safe_new = _safe_text(new_content)
        return PackedItem(
            kind=self.kind,
            item_id=self.item_id,
            title=self.title,
            content=safe_new,
            score=self.score,
            source=self.source,
            updated=self.updated,
            url=self.url,
            tags=self.tags,
            pinned=self.pinned,
            estimated_tokens=estimate_tokens(safe_new),
            metadata=dict(self.metadata),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "id": self.item_id,
            "title": self.title,
            "content": self.content,
            "score": round(_coerce_finite_float(self.score, 0.0), 4),
            "source": self.source,
            "updated": self.updated,
            "url": self.url,
            "tags": self.tags,
            "pinned": self.pinned,
            "estimated_tokens": self.estimated_tokens,
            "metadata": dict(self.metadata),
        }


class FormatAdapter(abc.ABC):
    """Abstract base class for clipboard context output formatters."""

    fmt: str = ""

    @abc.abstractmethod
    def render(
        self,
        query: str,
        items: Sequence[PackedItem],
        *,
        workspace: str | None = None,
    ) -> str:
        """Render packed items into a clipboard-ready string."""


class MarkdownAdapter(FormatAdapter):
    """Renders context packs as structured Markdown."""

    fmt: str = "markdown"

    def render(
        self,
        query: str,
        items: Sequence[PackedItem],
        *,
        workspace: str | None = None,
    ) -> str:
        clean_q = _single_line(query)
        lines: list[str] = [f"# Context Pack: {clean_q or 'All Context'}"]
        if workspace:
            clean_ws = _single_line(workspace)
            if clean_ws:
                lines.append(f"_Workspace: {clean_ws}_")

        sections = (
            ("note", "Memory Notes"),
            ("canvas", "Canvases"),
            ("chat", "Chat Excerpts"),
        )
        for kind, heading in sections:
            group = [item for item in items if item.kind == kind]
            if not group:
                continue
            lines.append("")
            lines.append(f"## {heading}")
            for item in group:
                meta_parts: list[str] = []
                if item.pinned:
                    meta_parts.append("pinned")
                if item.source:
                    meta_parts.append(_single_line(item.source))
                if item.tags:
                    meta_parts.append(f"tags: {_single_line(item.tags)}")
                if item.updated:
                    meta_parts.append(_single_line(item.updated))

                title = _single_line(item.title) or f"{kind.title()} {_single_line(item.item_id)}"
                header = f"### {title}"
                if meta_parts:
                    header += f" ({' | '.join(meta_parts)})"
                lines.append(header)
                if item.url:
                    lines.append(f"Source: {_single_line(item.url)}")
                lines.append(item.content)
                lines.append("")

        return "\n".join(lines).strip()


class XmlPromptAdapter(FormatAdapter):
    """Renders context packs as XML prompt blocks for LLM injection."""

    fmt: str = "xml"

    def render(
        self,
        query: str,
        items: Sequence[PackedItem],
        *,
        workspace: str | None = None,
    ) -> str:
        attrs = [f'query="{_escape_xml(_safe_text(query).strip())}"']
        if workspace:
            attrs.append(f'workspace="{_escape_xml(workspace)}"')
        lines: list[str] = [f"<context_pack {' '.join(attrs)}>"]

        sections = (
            ("note", "memory_notes", "note"),
            ("canvas", "canvases", "canvas"),
            ("chat", "chat_excerpts", "excerpt"),
        )
        for kind, container_tag, item_tag in sections:
            group = [item for item in items if item.kind == kind]
            if not group:
                continue
            lines.append(f"  <{container_tag}>")
            for item in group:
                item_attrs = [
                    f'id="{_escape_xml(item.item_id)}"',
                    f'title="{_escape_xml(item.title or kind)}"',
                ]
                if item.pinned:
                    item_attrs.append('pinned="true"')
                if item.source:
                    item_attrs.append(f'source="{_escape_xml(item.source)}"')
                if item.tags:
                    item_attrs.append(f'tags="{_escape_xml(item.tags)}"')
                if item.updated:
                    item_attrs.append(f'updated="{_escape_xml(item.updated)}"')
                if item.url:
                    item_attrs.append(f'url="{_escape_xml(item.url)}"')

                lines.append(f"    <{item_tag} {' '.join(item_attrs)}>")
                lines.append(_escape_xml(item.content))
                lines.append(f"    </{item_tag}>")
            lines.append(f"  </{container_tag}>")

        lines.append("</context_pack>")
        return "\n".join(lines)


class PlainTextAdapter(FormatAdapter):
    """Renders context packs as clean plain text without markup."""

    fmt: str = "plain"

    def render(
        self,
        query: str,
        items: Sequence[PackedItem],
        *,
        workspace: str | None = None,
    ) -> str:
        clean_q = _safe_text(query).strip()
        lines: list[str] = [f"CONTEXT PACK: {clean_q or 'All Context'}"]
        if workspace:
            lines.append(f"WORKSPACE: {_safe_text(workspace)}")

        sections = (
            ("note", "MEMORY NOTES"),
            ("canvas", "CANVASES"),
            ("chat", "CHAT EXCERPTS"),
        )
        for kind, heading in sections:
            group = [item for item in items if item.kind == kind]
            if not group:
                continue
            lines.append("")
            lines.append(f"=== {heading} ===")
            for idx, item in enumerate(group, start=1):
                meta_parts: list[str] = []
                if item.pinned:
                    meta_parts.append("PINNED")
                if item.source:
                    meta_parts.append(item.source)
                if item.tags:
                    meta_parts.append(f"tags: {item.tags}")
                if item.updated:
                    meta_parts.append(item.updated)

                title = item.title or f"{kind.title()} {item.item_id}"
                label = f"[{idx}] {title}"
                if meta_parts:
                    label += f" ({', '.join(meta_parts)})"
                lines.append(label)
                if item.url:
                    lines.append(f"URL: {item.url}")
                lines.append(item.content)
                lines.append("")

        return "\n".join(lines).strip()


DEFAULT_ADAPTERS: dict[str, FormatAdapter] = {
    MarkdownAdapter.fmt: MarkdownAdapter(),
    XmlPromptAdapter.fmt: XmlPromptAdapter(),
    PlainTextAdapter.fmt: PlainTextAdapter(),
}


class ClipboardPackager:
    """Packs relevant notes, canvases, and chat chunks into a token-budgeted clipboard payload."""

    def __init__(
        self,
        con: sqlite3.Connection,
        adapters: dict[str, FormatAdapter] | None = None,
    ) -> None:
        self.con = con
        self._adapters: dict[str, FormatAdapter] = dict(DEFAULT_ADAPTERS)
        if adapters:
            for key, adapter in adapters.items():
                self._adapters[str(key).lower()] = adapter

    def register_adapter(self, adapter: FormatAdapter) -> None:
        if not adapter.fmt:
            raise ValueError("FormatAdapter subclass must define a non-empty `fmt` attribute.")
        self._adapters[adapter.fmt.lower()] = adapter

    def get_adapter(self, fmt: str) -> FormatAdapter:
        raw_key = _safe_text(fmt).strip().lower() or "markdown"
        key = _FORMAT_ALIASES.get(raw_key, raw_key)
        adapter = self._adapters.get(key)
        if adapter is None:
            supported = ", ".join(sorted(self._adapters))
            raise ValueError(f"Unsupported format {fmt!r}. Supported formats: {supported}")
        return adapter

    def pack(
        self,
        query: str = "",
        token_budget: int | None = None,
        fmt: str = "markdown",
        workspace: str | None = None,
        include_notes: bool = True,
        include_canvases: bool = True,
        *,
        budget_tokens: int | None = None,
        chat_ids: Sequence[str] | str | None = None,
        mode: str = "brief",
    ) -> dict[str, Any]:
        """Unified entry point supporting both query packs and chat_ids exports."""
        raw_budget = budget_tokens if (token_budget is None and budget_tokens is not None) else token_budget
        budget = _coerce_budget(raw_budget, DEFAULT_TOKEN_BUDGET)
        ids = _normalize_chat_ids(chat_ids)
        if ids:
            return self.pack_chats(
                chat_ids=ids,
                query=query,
                token_budget=budget,
                fmt=fmt,
                workspace=workspace,
                include_canvases=include_canvases,
                mode=mode,
            )
        return self.pack_query(
            query=query,
            token_budget=budget,
            fmt=fmt,
            workspace=workspace,
            include_notes=include_notes,
            include_canvases=include_canvases,
        )

    def pack_query(
        self,
        query: str = "",
        token_budget: int = DEFAULT_TOKEN_BUDGET,
        fmt: str = "markdown",
        workspace: str | None = None,
        include_notes: bool = True,
        include_canvases: bool = True,
        *,
        budget_tokens: int | None = None,
    ) -> dict[str, Any]:
        """Search Chat Context tables, deduplicate, pack within token_budget, and render."""
        adapter = self.get_adapter(fmt)
        raw_budget = budget_tokens if budget_tokens is not None else token_budget
        budget = _coerce_budget(raw_budget, DEFAULT_TOKEN_BUDGET)
        clean_query = _safe_text(query).strip()
        terms = _tokenize_query(clean_query)
        ws_raw = _safe_text(workspace).strip() if workspace is not None else ""
        ws = ws_raw or None

        candidates: list[PackedItem] = []
        if include_notes:
            candidates.extend(self._search_notes(terms, ws, MAX_CANDIDATES_PER_SOURCE))
        if include_canvases:
            candidates.extend(self._search_canvases(terms, ws, MAX_CANDIDATES_PER_SOURCE))
        candidates.extend(self._search_chunks(terms, ws, MAX_CANDIDATES_PER_SOURCE))

        candidates.sort(
            key=lambda item: (
                1 if item.pinned else 0,
                _coerce_finite_float(item.score, 0.0),
                item.updated or "",
            ),
            reverse=True,
        )

        unique_candidates = self._deduplicate(candidates)
        packed_items, clipboard_text = self._pack_within_budget(
            query=clean_query,
            candidates=unique_candidates,
            adapter=adapter,
            token_budget=budget,
            workspace=ws,
        )

        counts = {"notes": 0, "canvases": 0, "chats": 0}
        for item in packed_items:
            if item.kind == "note":
                counts["notes"] += 1
            elif item.kind == "canvas":
                counts["canvases"] += 1
            elif item.kind == "chat":
                counts["chats"] += 1

        return {
            "query": clean_query,
            "format": adapter.fmt,
            "estimated_tokens": estimate_tokens(clipboard_text),
            "item_counts": counts,
            "items": [item.to_dict() for item in packed_items],
            "clipboard_text": clipboard_text,
        }

    def pack_chats(
        self,
        chat_ids: Sequence[str] | str,
        *,
        query: str = "",
        token_budget: int = DEFAULT_TOKEN_BUDGET,
        fmt: str = "markdown",
        workspace: str | None = None,
        include_canvases: bool = True,
        mode: str = "brief",
    ) -> dict[str, Any]:
        """Export one or more specific chats (full or token-budgeted brief) via FormatAdapter."""
        adapter = self.get_adapter(fmt)
        budget = _coerce_budget(token_budget, DEFAULT_TOKEN_BUDGET)
        ids = _normalize_chat_ids(chat_ids)
        clean_query = _safe_text(query).strip()
        ws_raw = _safe_text(workspace).strip() if workspace is not None else ""
        ws = ws_raw or None
        full_mode = _safe_text(mode).strip().lower() == "full"

        items: list[PackedItem] = []
        chat_cols = self._table_columns("chats")
        msg_cols = self._table_columns("messages")
        chunk_cols = self._table_columns("chunks")
        canvas_cols = self._table_columns("canvases") if include_canvases else set()

        has_chats = bool(chat_cols)
        has_messages = bool(msg_cols) and {"chat_id", "text"}.issubset(msg_cols)
        has_chunks = bool(chunk_cols) and {"id", "chat_id"}.issubset(chunk_cols)

        per_chat_chars = max(
            MIN_SNIPPET_TOKENS * CHARS_PER_TOKEN,
            (budget * CHARS_PER_TOKEN) // max(1, len(ids)),
        )

        for idx_pos, cid in enumerate(ids):
            title = f"Chat {cid}"
            source = ""
            updated = ""
            url = ""
            if has_chats:
                sel_title = "title" if "title" in chat_cols else "'' AS title"
                sel_source = "source" if "source" in chat_cols else "'' AS source"
                sel_updated = (
                    "updated"
                    if "updated" in chat_cols
                    else ("started AS updated" if "started" in chat_cols else "'' AS updated")
                )
                sel_url = "url" if "url" in chat_cols else "'' AS url"
                try:
                    crow = self._cursor().execute(
                        f"SELECT {sel_title}, {sel_source}, {sel_updated}, {sel_url} FROM chats WHERE id = ?",
                        (cid,),
                    ).fetchone()
                except sqlite3.Error:
                    crow = None
                if crow is not None:
                    raw_title = _safe_text(crow["title"]).strip()
                    title = sanitize_title(raw_title) if raw_title else title
                    source = _safe_text(crow["source"]).strip()
                    updated = _safe_text(crow["updated"]).strip()
                    url = _safe_text(crow["url"]).strip()

            transcript_parts: list[str] = []
            if has_messages:
                sel_role = "role" if "role" in msg_cols else "'message' AS role"
                order_col = "idx" if "idx" in msg_cols else "rowid"
                try:
                    mrows = self._cursor().execute(
                        f"SELECT {sel_role}, text FROM messages WHERE chat_id = ? ORDER BY {order_col} ASC",
                        (cid,),
                    ).fetchall()
                except sqlite3.Error:
                    mrows = []
                for mrow in mrows:
                    m_role = _safe_text(mrow["role"]).strip() or "message"
                    m_text = _clean_whitespace(_safe_text(mrow["text"]))
                    if m_text:
                        transcript_parts.append(f"[{m_role}] {m_text}")

            if not transcript_parts and has_chunks:
                sel_text = "text" if "text" in chunk_cols else "'' AS text"
                order_col = "idx" if "idx" in chunk_cols else "id"
                try:
                    crows = self._cursor().execute(
                        f"SELECT id, {sel_text} FROM chunks WHERE chat_id = ? ORDER BY {order_col} ASC",
                        (cid,),
                    ).fetchall()
                except sqlite3.Error:
                    crows = []
                missing_ids: list[int] = []
                for crow in crows:
                    if not _safe_text(crow["text"]).strip() and crow["id"] is not None:
                        try:
                            missing_ids.append(int(crow["id"]))
                        except (TypeError, ValueError):
                            pass
                recon_map = self._reconstruct_chunks_safe(missing_ids) if missing_ids else {}
                for crow in crows:
                    ctext = _safe_text(crow["text"]).strip()
                    if not ctext and crow["id"] is not None:
                        try:
                            ctext = (recon_map.get(int(crow["id"])) or "").strip()
                        except (TypeError, ValueError):
                            ctext = ""
                    ctext = _clean_whitespace(strip_chunk_framing(ctext))
                    if ctext:
                        transcript_parts.append(ctext)

            body = "\n\n".join(transcript_parts).strip()
            if not body:
                continue

            if not full_mode and len(body) > per_chat_chars:
                body = _truncate_middle(body, per_chat_chars)

            items.append(
                PackedItem(
                    kind="chat",
                    item_id=cid,
                    title=title,
                    content=body,
                    score=float(max(1, len(ids) - idx_pos)),
                    source=source,
                    updated=updated,
                    url=url,
                    metadata={"chat_id": cid, "mode": "full" if full_mode else "brief"},
                )
            )

            if include_canvases and canvas_cols and "chat_id" in canvas_cols:
                sel_id = "id" if "id" in canvas_cols else "rowid AS id"
                sel_title = "title" if "title" in canvas_cols else "'' AS title"
                sel_content = "content" if "content" in canvas_cols else "'' AS content"
                sel_type = "type" if "type" in canvas_cols else "'' AS type"
                sel_updated = "updated" if "updated" in canvas_cols else "'' AS updated"
                sel_fp = "file_path" if "file_path" in canvas_cols else "'' AS file_path"
                try:
                    cv_rows = self._cursor().execute(
                        f"SELECT {sel_id}, {sel_title}, {sel_content}, {sel_type}, {sel_updated}, {sel_fp} "
                        "FROM canvases WHERE chat_id = ?",
                        (cid,),
                    ).fetchall()
                except sqlite3.Error:
                    cv_rows = []
                for cv in cv_rows:
                    cv_title = _safe_text(cv["title"]).strip() or f"Canvas {cv['id']}"
                    cv_content = _safe_text(cv["content"]).strip()
                    if not cv_content:
                        fp = _safe_text(cv["file_path"]).strip()
                        if fp:
                            try:
                                fpath = Path(fp)
                                if fpath.is_file() and fpath.stat().st_size <= 512_000:
                                    cv_content = fpath.read_text(encoding="utf-8", errors="ignore").strip()
                            except Exception:
                                pass
                    if not cv_content:
                        continue
                    cv_content = _clean_whitespace(cv_content)
                    if not full_mode and len(cv_content) > per_chat_chars:
                        cv_content = _truncate_text(cv_content, per_chat_chars)
                    items.append(
                        PackedItem(
                            kind="canvas",
                            item_id=_safe_text(cv["id"]),
                            title=cv_title,
                            content=cv_content,
                            score=float(max(1, len(ids) - idx_pos)) - 0.1,
                            source=_safe_text(cv["type"]).strip() or "canvas",
                            updated=_safe_text(cv["updated"]).strip(),
                            metadata={"chat_id": cid, "type": _safe_text(cv["type"]).strip()},
                        )
                    )

        label = clean_query or (items[0].title if len(ids) == 1 and items else f"{len(ids)} Chats")
        if full_mode:
            packed_items = items
            clipboard_text = adapter.render(label, packed_items, workspace=ws)
        else:
            packed_items, clipboard_text = self._pack_within_budget(
                query=label,
                candidates=items,
                adapter=adapter,
                token_budget=budget,
                workspace=ws,
            )

        counts = {"notes": 0, "canvases": 0, "chats": 0}
        for item in packed_items:
            if item.kind == "note":
                counts["notes"] += 1
            elif item.kind == "canvas":
                counts["canvases"] += 1
            elif item.kind == "chat":
                counts["chats"] += 1

        return {
            "query": label,
            "chat_ids": ids,
            "mode": "full" if full_mode else "brief",
            "format": adapter.fmt,
            "estimated_tokens": estimate_tokens(clipboard_text),
            "item_counts": counts,
            "items": [item.to_dict() for item in packed_items],
            "clipboard_text": clipboard_text,
        }

    def pack_to_temp_file(
        self,
        query: str = "",
        chat_ids: Sequence[str] | str | None = None,
        budget_tokens: int = DEFAULT_TOKEN_BUDGET,
        fmt: str = "markdown",
        tmp_dir: str | Path | None = None,
        max_age_hours: float = 24,
        *,
        workspace: str | None = None,
        include_notes: bool = True,
        include_canvases: bool = True,
        mode: str = "brief",
    ) -> dict[str, Any]:
        """Delegate to module-level pack_to_temp_file using this packager's DB connection."""
        return pack_to_temp_file(
            self.con,
            query=query,
            chat_ids=chat_ids,
            budget_tokens=budget_tokens,
            fmt=fmt,
            tmp_dir=tmp_dir,
            max_age_hours=max_age_hours,
            workspace=workspace,
            include_notes=include_notes,
            include_canvases=include_canvases,
            mode=mode,
        )

    def _cursor(self) -> sqlite3.Cursor:
        cur = self.con.cursor()
        cur.row_factory = sqlite3.Row
        return cur

    def _table_exists(self, table_name: str) -> bool:
        try:
            from .db import table_exists_any
            return table_exists_any(self.con, table_name)
        except (ImportError, sqlite3.Error):
            try:
                cur = self._cursor()
                row = cur.execute(
                    "SELECT 1 FROM sqlite_master WHERE type IN ('table', 'view') AND name = ?",
                    (table_name,),
                ).fetchone()
                return row is not None
            except sqlite3.Error:
                return False

    def _table_columns(self, table_name: str) -> set[str]:
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", table_name):
            return set()
        try:
            from .db import find_table_schema
            schema = find_table_schema(self.con, table_name)
            if not schema:
                return set()
            cur = self._cursor()
            rows = cur.execute(f'PRAGMA "{schema}".table_info({table_name})').fetchall()
            return {str(row["name"]).lower() for row in rows}
        except sqlite3.Error:
            return set()

    def _reconstruct_chunks_safe(self, missing_ids: Sequence[int]) -> dict[int, str]:
        """Reconstruct span-deduplicated chunks, with a row_factory-safe fallback."""
        ids = [int(cid) for cid in missing_ids]
        if not ids:
            return {}
        try:
            recon = reconstruct_chunks(self.con, ids)
            if isinstance(recon, dict) and any(v for v in recon.values()):
                return recon
        except Exception:
            recon = {}

        # Fallback using self._cursor() (guaranteed sqlite3.Row) in case con.row_factory broke integer indexing
        chunk_cols = self._table_columns("chunks")
        if not {"id", "chat_id", "m_start", "c_start", "m_end", "c_end"}.issubset(chunk_cols):
            return recon if isinstance(recon, dict) else {}
        if not self._table_exists("messages"):
            return recon if isinstance(recon, dict) else {}

        result: dict[int, str] = dict(recon) if isinstance(recon, dict) else {}
        remaining = [cid for cid in ids if not result.get(cid)]
        if not remaining:
            return result

        cur = self._cursor()
        by_chat: dict[str, list[tuple[int, int, int, int, int]]] = {}
        try:
            for off in range(0, len(remaining), 500):
                batch = remaining[off : off + 500]
                ph = ",".join("?" for _ in batch)
                rows = cur.execute(
                    f"SELECT id, chat_id, m_start, c_start, m_end, c_end FROM chunks WHERE id IN ({ph})",
                    batch,
                ).fetchall()
                for row in rows:
                    m_s, c_s, m_e, c_e = row["m_start"], row["c_start"], row["m_end"], row["c_end"]
                    if None in (m_s, c_s, m_e, c_e):
                        continue
                    cid = int(row["id"])
                    chat_id = _safe_text(row["chat_id"])
                    by_chat.setdefault(chat_id, []).append((cid, int(m_s), int(c_s), int(m_e), int(c_e)))

            for chat_id, items in by_chat.items():
                min_m = min(it[1] for it in items)
                max_m = max(it[3] for it in items)
                mrows = cur.execute(
                    "SELECT idx, role, text FROM messages WHERE chat_id = ? AND idx >= ? AND idx <= ? ORDER BY idx",
                    (chat_id, min_m, max_m),
                ).fetchall()
                msgs_by_idx = {
                    int(r["idx"]): (_safe_text(r["role"]), _safe_text(r["text"]))
                    for r in mrows
                }
                for cid, m_s, c_s, m_e, c_e in items:
                    if m_s not in msgs_by_idx or m_e not in msgs_by_idx:
                        continue
                    if m_s == m_e:
                        role, txt = msgs_by_idx[m_s]
                        result[cid] = f"[{role}] {txt}"[c_s:c_e]
                    else:
                        parts: list[str] = []
                        for m_idx in range(m_s, m_e + 1):
                            if m_idx not in msgs_by_idx:
                                continue
                            role, txt = msgs_by_idx[m_idx]
                            block = f"[{role}] {txt}"
                            if m_idx == m_s:
                                parts.append(block[c_s:])
                            elif m_idx == m_e:
                                parts.append(block[:c_e])
                            else:
                                parts.append(block)
                        result[cid] = "\n\n".join(parts)
        except sqlite3.Error:
            pass
        return result

    def _search_notes(
        self,
        terms: Sequence[str],
        workspace: str | None,
        limit: int,
    ) -> list[PackedItem]:
        cols = self._table_columns("memory_notes")
        if not cols or "id" not in cols:
            return []

        has_pinned = "pinned" in cols
        has_workspace = "workspace" in cols
        has_status = "status" in cols
        has_title = "title" in cols
        has_content = "content" in cols
        has_tags = "tags" in cols
        has_updated = "updated" in cols

        pinned_expr = "COALESCE(pinned, 0) AS pinned" if has_pinned else "0 AS pinned"
        title_expr = "title" if has_title else "'' AS title"
        content_expr = "content" if has_content else "'' AS content"
        tags_expr = "tags" if has_tags else "'' AS tags"
        updated_expr = "updated" if has_updated else "'' AS updated"

        where_clauses: list[str] = []
        params: list[Any] = []

        if has_status:
            where_clauses.append("(status IS NULL OR LOWER(status) = 'active')")
        if workspace is not None and has_workspace:
            where_clauses.append("workspace = ?")
            params.append(workspace)

        if terms:
            term_checks: list[str] = []
            for term in terms:
                like = f"%{term}%"
                sub: list[str] = []
                if has_title:
                    sub.append("LOWER(COALESCE(title, '')) LIKE ?")
                    params.append(like)
                if has_content:
                    sub.append("LOWER(COALESCE(content, '')) LIKE ?")
                    params.append(like)
                if has_tags:
                    sub.append("LOWER(COALESCE(tags, '')) LIKE ?")
                    params.append(like)
                if sub:
                    term_checks.append(f"({' OR '.join(sub)})")
            blob_checks: list[str] = []
            if has_content:
                blob_checks.append("typeof(content) = 'blob'")
            if has_title:
                blob_checks.append("typeof(title) = 'blob'")
            or_parts = list(term_checks) + blob_checks
            if has_pinned:
                or_parts.insert(0, "COALESCE(pinned, 0) != 0")
            if or_parts:
                where_clauses.append(f"({' OR '.join(or_parts)})")

        where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""
        order_parts: list[str] = []
        if has_pinned:
            order_parts.append("COALESCE(pinned, 0) DESC")
        if has_updated:
            order_parts.append("COALESCE(updated, '') DESC")
        order_parts.append("id DESC")
        order_sql = f"ORDER BY {', '.join(order_parts)}"

        sql = (
            f"SELECT id, {title_expr}, {content_expr}, {tags_expr}, {updated_expr}, {pinned_expr} "
            f"FROM memory_notes {where_sql} {order_sql} LIMIT ?"
        )
        params.append(limit * 2 if terms else limit)

        try:
            rows = self._cursor().execute(sql, params).fetchall()
        except sqlite3.Error:
            return []

        results: list[PackedItem] = []
        for row in rows:
            title = _safe_text(row["title"]).strip()
            raw_content = _safe_text(row["content"]).strip()
            tags = _safe_text(row["tags"]).strip()
            updated = _safe_text(row["updated"]).strip()
            pinned = bool(row["pinned"])

            if not raw_content and not title:
                continue

            score = (
                _keyword_score(title, terms) * 1.6
                + _keyword_score(tags, terms) * 1.3
                + _keyword_score(raw_content, terms)
            )
            if pinned:
                score += 6.0
            elif not terms:
                score += 1.5
            if terms and score <= 0.0:
                continue

            excerpt = _extract_best_excerpt(raw_content, terms, max_chars=2400)
            results.append(
                PackedItem(
                    kind="note",
                    item_id=_safe_text(row["id"]),
                    title=title or f"Note #{row['id']}",
                    content=excerpt,
                    score=score,
                    source="memory_note",
                    updated=updated,
                    tags=tags,
                    pinned=pinned,
                )
            )
            if len(results) >= limit:
                break
        return results

    def _search_canvases(
        self,
        terms: Sequence[str],
        workspace: str | None,
        limit: int,
    ) -> list[PackedItem]:
        cols = self._table_columns("canvases")
        if not cols or "id" not in cols:
            return []

        has_workspace = "workspace" in cols
        has_file_path = "file_path" in cols
        has_chat_id = "chat_id" in cols
        has_title = "title" in cols
        has_content = "content" in cols
        has_type = "type" in cols
        has_updated = "updated" in cols

        where_clauses: list[str] = []
        params: list[Any] = []

        if workspace is not None and has_workspace:
            where_clauses.append("workspace = ?")
            params.append(workspace)

        if terms:
            term_checks: list[str] = []
            for term in terms:
                like = f"%{term}%"
                sub: list[str] = []
                if has_title:
                    sub.append("LOWER(COALESCE(title, '')) LIKE ?")
                    params.append(like)
                if has_content:
                    sub.append("LOWER(COALESCE(content, '')) LIKE ?")
                    params.append(like)
                if has_type:
                    sub.append("LOWER(COALESCE(type, '')) LIKE ?")
                    params.append(like)
                if sub:
                    term_checks.append(f"({' OR '.join(sub)})")
            blob_checks: list[str] = []
            if has_content:
                blob_checks.append("typeof(content) = 'blob'")
            if has_title:
                blob_checks.append("typeof(title) = 'blob'")
            or_parts = list(term_checks) + blob_checks
            if or_parts:
                where_clauses.append(f"({' OR '.join(or_parts)})")

        where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""
        chat_id_col = "chat_id" if has_chat_id else "'' AS chat_id"
        title_col = "title" if has_title else "'' AS title"
        content_col = "content" if has_content else "'' AS content"
        type_col = "type" if has_type else "'' AS type"
        updated_col = "updated" if has_updated else "'' AS updated"
        fp_col = "file_path" if has_file_path else "'' AS file_path"
        order_sql = "ORDER BY COALESCE(updated, '') DESC" if has_updated else "ORDER BY id DESC"

        sql = (
            f"SELECT id, {chat_id_col}, {title_col}, {content_col}, {type_col}, {updated_col}, {fp_col} "
            f"FROM canvases {where_sql} "
            f"{order_sql} LIMIT ?"
        )
        params.append(limit * 2 if terms else limit)

        try:
            rows = self._cursor().execute(sql, params).fetchall()
        except sqlite3.Error:
            return []

        results: list[PackedItem] = []
        for row in rows:
            title = _safe_text(row["title"]).strip()
            raw_content = _safe_text(row["content"]).strip()
            if not raw_content and has_file_path:
                fp = _safe_text(row["file_path"]).strip()
                if fp:
                    try:
                        fpath = Path(fp)
                        if fpath.is_file() and fpath.stat().st_size <= 512_000:
                            raw_content = fpath.read_text(encoding="utf-8", errors="ignore").strip()
                    except Exception:
                        pass
            canvas_type = _safe_text(row["type"]).strip()
            updated = _safe_text(row["updated"]).strip()

            if not raw_content:
                continue

            score = (
                _keyword_score(title, terms) * 1.3
                + _keyword_score(canvas_type, terms) * 0.6
                + _keyword_score(raw_content, terms)
            )
            if not terms:
                score += 1.2
            if terms and score <= 0.0:
                continue

            excerpt = _extract_best_excerpt(raw_content, terms, max_chars=1800)
            if not excerpt:
                continue
            results.append(
                PackedItem(
                    kind="canvas",
                    item_id=_safe_text(row["id"]),
                    title=title or f"Canvas {row['id']}",
                    content=excerpt,
                    score=score,
                    source=canvas_type or "canvas",
                    updated=updated,
                    metadata={"chat_id": _safe_text(row["chat_id"]), "type": canvas_type},
                )
            )
            if len(results) >= limit:
                break
        return results

    def _search_chunks(
        self,
        terms: Sequence[str],
        workspace: str | None,
        limit: int,
    ) -> list[PackedItem]:
        has_chats = self._table_exists("chats")
        chat_cols = self._table_columns("chats") if has_chats else set()
        has_workspace = "workspace" in chat_cols

        if terms and self._table_exists("chunks_fts"):
            fts_results = self._search_chunks_fts(
                terms, workspace, has_chats, has_workspace, chat_cols, limit
            )
            if fts_results:
                return fts_results

        if not self._table_exists("chunks"):
            return []
        return self._search_chunks_like(terms, workspace, has_chats, has_workspace, chat_cols, limit)

    def _search_chunks_fts(
        self,
        terms: Sequence[str],
        workspace: str | None,
        has_chats: bool,
        has_workspace: bool,
        chat_cols: set[str],
        limit: int,
    ) -> list[PackedItem]:
        fts_query = _build_fts_query(terms)
        if not fts_query:
            return []

        params: list[Any] = [fts_query]
        if has_chats:
            ws_clause = ""
            if workspace is not None and has_workspace:
                ws_clause = "AND ch.workspace = ?"
                params.append(workspace)
            src_col = "ch.source AS source" if "source" in chat_cols else "'' AS source"
            title_col = "ch.title AS title" if "title" in chat_cols else "'' AS title"
            upd_col = "ch.updated AS updated" if "updated" in chat_cols else "'' AS updated"
            url_col = "ch.url AS url" if "url" in chat_cols else "'' AS url"
            sql = (
                "SELECT chunks_fts.rowid AS chunk_id, chunks_fts.chat_id AS chat_id, "
                "chunks_fts.text AS text, bm25(chunks_fts) AS rank, "
                f"{src_col}, {title_col}, {upd_col}, {url_col} "
                "FROM chunks_fts "
                "LEFT JOIN chats ch ON ch.id = chunks_fts.chat_id "
                f"WHERE chunks_fts MATCH ? {ws_clause} "
                "ORDER BY rank ASC LIMIT ?"
            )
        else:
            sql = (
                "SELECT chunks_fts.rowid AS chunk_id, chunks_fts.chat_id AS chat_id, "
                "chunks_fts.text AS text, bm25(chunks_fts) AS rank, "
                "'' AS source, '' AS title, '' AS updated, '' AS url "
                "FROM chunks_fts "
                "WHERE chunks_fts MATCH ? "
                "ORDER BY rank ASC LIMIT ?"
            )
        params.append(limit)

        try:
            rows = self._cursor().execute(sql, params).fetchall()
        except sqlite3.Error:
            return []

        return self._rows_to_chunk_items(rows, terms, from_fts=True)

    def _search_chunks_like(
        self,
        terms: Sequence[str],
        workspace: str | None,
        has_chats: bool,
        has_workspace: bool,
        chat_cols: set[str],
        limit: int,
    ) -> list[PackedItem]:
        chunk_cols = self._table_columns("chunks")
        if not chunk_cols or "id" not in chunk_cols:
            return []

        has_chunk_text = "text" in chunk_cols
        has_chunk_chat_id = "chat_id" in chunk_cols
        has_chat_title = has_chats and "title" in chat_cols

        where_clauses: list[str] = []
        params: list[Any] = []

        if has_chats and has_chunk_chat_id and workspace is not None and has_workspace:
            where_clauses.append("ch.workspace = ?")
            params.append(workspace)

        if terms:
            term_checks: list[str] = []
            for term in terms:
                like = f"%{term}%"
                sub: list[str] = []
                if has_chunk_text:
                    sub.append("LOWER(COALESCE(c.text, '')) LIKE ?")
                    params.append(like)
                if has_chat_title and has_chunk_chat_id:
                    sub.append("LOWER(COALESCE(ch.title, '')) LIKE ?")
                    params.append(like)
                if sub:
                    term_checks.append(f"({' OR '.join(sub)})")
            blob_checks: list[str] = []
            if has_chunk_text:
                blob_checks.append("typeof(c.text) = 'blob'")
                blob_checks.append("COALESCE(c.text, '') = ''")
            or_parts = list(term_checks) + blob_checks
            if or_parts:
                where_clauses.append(f"({' OR '.join(or_parts)})")

        where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""
        text_col = "c.text AS text" if has_chunk_text else "'' AS text"
        cid_col = "c.chat_id AS chat_id" if has_chunk_chat_id else "'' AS chat_id"

        if has_chats and has_chunk_chat_id:
            src_col = "ch.source AS source" if "source" in chat_cols else "'' AS source"
            title_col = "ch.title AS title" if "title" in chat_cols else "'' AS title"
            upd_col = "ch.updated AS updated" if "updated" in chat_cols else "'' AS updated"
            url_col = "ch.url AS url" if "url" in chat_cols else "'' AS url"
            order_sql = (
                "ORDER BY COALESCE(ch.updated, '') DESC, c.id DESC"
                if "updated" in chat_cols
                else "ORDER BY c.id DESC"
            )
            sql = (
                f"SELECT c.id AS chunk_id, {cid_col}, {text_col}, "
                f"0.0 AS rank, {src_col}, {title_col}, {upd_col}, {url_col} "
                "FROM chunks c "
                "LEFT JOIN chats ch ON ch.id = c.chat_id "
                f"{where_sql} "
                f"{order_sql} LIMIT ?"
            )
        else:
            sql = (
                f"SELECT c.id AS chunk_id, {cid_col}, {text_col}, "
                "0.0 AS rank, '' AS source, '' AS title, '' AS updated, '' AS url "
                "FROM chunks c "
                f"{where_sql} "
                "ORDER BY c.id DESC LIMIT ?"
            )
        params.append(limit)

        try:
            rows = self._cursor().execute(sql, params).fetchall()
        except sqlite3.Error:
            return []

        return self._rows_to_chunk_items(rows, terms, from_fts=False)

    def _rows_to_chunk_items(
        self,
        rows: Sequence[sqlite3.Row],
        terms: Sequence[str],
        *,
        from_fts: bool,
    ) -> list[PackedItem]:
        missing_ids: list[int] = []
        for row in rows:
            if not _safe_text(row["text"]).strip() and row["chunk_id"] is not None:
                try:
                    missing_ids.append(int(row["chunk_id"]))
                except (TypeError, ValueError):
                    pass
        recon_map: dict[int, str] = self._reconstruct_chunks_safe(missing_ids) if missing_ids else {}

        results: list[PackedItem] = []
        for row in rows:
            raw_text = _safe_text(row["text"]).strip()
            if not raw_text and row["chunk_id"] is not None:
                try:
                    raw_text = (recon_map.get(int(row["chunk_id"])) or "").strip()
                except (TypeError, ValueError):
                    raw_text = ""
            if not raw_text:
                continue
            n_pen = _coerce_finite_float(noise_score(raw_text), 0.0)
            if n_pen >= 0.75:
                continue
            clean_text = strip_noise_lines(strip_chunk_framing(raw_text))
            if not clean_text or len(clean_text) < 20:
                continue

            raw_title = _safe_text(row["title"]).strip()
            chat_id = _safe_text(row["chat_id"]).strip()
            title = sanitize_title(raw_title) if raw_title else f"Chat {chat_id}"
            source = _safe_text(row["source"]).strip()
            updated = _safe_text(row["updated"]).strip()
            url = _safe_text(row["url"]).strip()

            kw_score = _keyword_score(title, terms) * 1.1 + _keyword_score(clean_text, terms)
            if from_fts:
                bm25_raw = _coerce_finite_float(row["rank"], 0.0)
                score = math.log1p(max(0.0, -bm25_raw)) + kw_score * 0.65 - (n_pen * 2.5)
            else:
                score = (kw_score if terms else 1.0) - (n_pen * 2.0)

            score = _coerce_finite_float(score, 0.0)
            if terms and score <= 0.0:
                continue

            excerpt = _extract_best_excerpt(clean_text, terms, max_chars=900)
            if not excerpt:
                continue
            results.append(
                PackedItem(
                    kind="chat",
                    item_id=_safe_text(row["chunk_id"]),
                    title=title,
                    content=excerpt,
                    score=score,
                    source=source,
                    updated=updated,
                    url=url,
                    metadata={"chat_id": chat_id},
                )
            )
        return results

    @staticmethod
    def _deduplicate(candidates: Sequence[PackedItem], max_chunks_per_chat: int = 1) -> list[PackedItem]:
        seen_hashes: set[str] = set()
        seen_prefixes: set[str] = set()
        chat_counts: dict[str, int] = {}
        unique: list[PackedItem] = []
        for item in candidates:
            if not (item.content or "").strip():
                continue
            if item.kind == "chat":
                cid = _safe_text(item.metadata.get("chat_id")).strip()
                if cid:
                    if chat_counts.get(cid, 0) >= max_chunks_per_chat:
                        continue
                    chat_counts[cid] = chat_counts.get(cid, 0) + 1
            norm = _normalize_for_dedup(item.content)
            if not norm:
                continue
            full_hash = _fnv1a_64(norm)
            prefix = norm[:DEDUP_PREFIX_LEN]
            if full_hash in seen_hashes or (len(prefix) >= 40 and prefix in seen_prefixes):
                continue
            seen_hashes.add(full_hash)
            if len(prefix) >= 40:
                seen_prefixes.add(prefix)
            unique.append(item)
        return unique

    @staticmethod
    def _pack_within_budget(
        query: str,
        candidates: Sequence[PackedItem],
        adapter: FormatAdapter,
        token_budget: int,
        workspace: str | None,
    ) -> tuple[list[PackedItem], str]:
        if token_budget <= 0:
            return [], ""
        selected: list[PackedItem] = []
        rendered = adapter.render(query, selected, workspace=workspace)
        if estimate_tokens(rendered) >= token_budget:
            return [], _truncate_text(rendered, token_budget * CHARS_PER_TOKEN)

        for cand in candidates:
            trial = selected + [cand]
            trial_text = adapter.render(query, trial, workspace=workspace)
            if estimate_tokens(trial_text) <= token_budget:
                selected = trial
                rendered = trial_text
                continue

            # Try trimming the candidate content to fit remaining token budget
            remaining_tokens = token_budget - estimate_tokens(rendered) - 24
            if remaining_tokens >= MIN_SNIPPET_TOKENS:
                trimmed = cand.with_content(
                    _truncate_text(cand.content, remaining_tokens * CHARS_PER_TOKEN)
                )
                trial = selected + [trimmed]
                trial_text = adapter.render(query, trial, workspace=workspace)
                if estimate_tokens(trial_text) <= token_budget:
                    selected = trial
                    rendered = trial_text
                    break

        return selected, rendered


def cleanup_old_temp_packs(
    tmp_dir: str | Path | None = None,
    max_age_hours: float = 24,
) -> int:
    """Delete expired .md/.txt/.xml pack files older than max_age_hours in tmp_dir."""
    target_dir = Path(tmp_dir) if tmp_dir is not None else DEFAULT_TMP_PACKS_DIR
    if not target_dir.exists() or not target_dir.is_dir():
        return 0

    hours = _coerce_finite_float(max_age_hours, 24.0)
    if hours < 0.0:
        hours = 0.0
    cutoff = time.time() - (hours * 3600.0)

    cleaned = 0
    try:
        entries = list(target_dir.iterdir())
    except OSError:
        return 0

    for entry in entries:
        try:
            if entry.is_symlink() or not entry.is_file():
                continue
            if entry.suffix.lower() not in TEMP_PACK_EXTENSIONS:
                continue
            mtime = entry.stat().st_mtime
            if (hours == 0.0 and mtime <= cutoff) or (hours > 0.0 and mtime < cutoff):
                entry.unlink(missing_ok=True)
                cleaned += 1
        except OSError:
            continue

    return cleaned


def pack_to_temp_file(
    con: sqlite3.Connection,
    query: str = "",
    chat_ids: Sequence[str] | str | None = None,
    budget_tokens: int = DEFAULT_TOKEN_BUDGET,
    fmt: str = "markdown",
    tmp_dir: str | Path | None = None,
    max_age_hours: float = 24,
    *,
    workspace: str | None = None,
    include_notes: bool = True,
    include_canvases: bool = True,
    mode: str = "brief",
) -> dict[str, Any]:
    """Pack a query or specific chat_ids into a sanitized temp file with automatic expiry cleanup."""
    target_dir = Path(tmp_dir) if tmp_dir is not None else DEFAULT_TMP_PACKS_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    cleaned_old = cleanup_old_temp_packs(target_dir, max_age_hours=max_age_hours)

    packager = ClipboardPackager(con)
    adapter = packager.get_adapter(fmt)
    budget = _coerce_budget(budget_tokens, DEFAULT_TOKEN_BUDGET)
    ids = _normalize_chat_ids(chat_ids)
    clean_query = _safe_text(query).strip()

    packed = packager.pack(
        query=clean_query,
        token_budget=budget,
        fmt=adapter.fmt,
        workspace=workspace,
        include_notes=include_notes,
        include_canvases=include_canvases,
        chat_ids=ids or None,
        mode=mode,
    )
    text = _safe_text(packed.get("clipboard_text"))

    ext = _FORMAT_EXTENSIONS.get(adapter.fmt, ".txt")
    if clean_query:
        slug = _sanitize_filename_slug(clean_query, fallback="query")
    elif ids:
        title_hint = ""
        packed_items = packed.get("items") or []
        if packed_items and isinstance(packed_items[0], dict):
            title_hint = _safe_text(packed_items[0].get("title"))
        slug = _sanitize_filename_slug(title_hint or ids[0], fallback="chat")
    else:
        slug = "context"

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    nonce = secrets.token_hex(3)
    filename = f"pack_{slug}_{stamp}_{nonce}{ext}"

    resolved_dir = target_dir.resolve()
    out_path = (resolved_dir / filename).resolve()
    if out_path.parent != resolved_dir:
        raise ValueError("Unsafe output path detected.")

    encoded = text.encode("utf-8")
    out_path.write_bytes(encoded)

    return {
        "ok": True,
        "path": str(out_path),
        "filename": out_path.name,
        "bytes": len(encoded),
        "cleaned_old": cleaned_old,
        "content": text,
        "format": adapter.fmt,
        "estimated_tokens": estimate_tokens(text),
    }
