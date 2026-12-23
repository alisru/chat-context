"""Fast passive recall engine for Chat Context v2.0.0 (Feature E1: Inline Whisper Bar).

Designed for sub-15ms local SQLite recall while the user types in a web chat composer.
Uses Python 3.10+ standard library only (zero external dependencies).
"""

from __future__ import annotations

from collections import Counter, OrderedDict
from dataclasses import asdict, dataclass
import math
import re
import sqlite3
import threading
import time
from .db import resolve_canvas_content
from .storage_codec import decompress_text, reconstruct_chunks
from .text_hygiene import (
    clean_display_snippet,
    noise_score,
    sanitize_title,
    strip_chunk_framing,
    strip_ui_chrome,
)
from typing import Any

_CODING_HINT_TOKENS: frozenset[str] = frozenset(
    {
        "code", "python", "javascript", "typescript", "bug", "error", "server",
        "api", "sql", "sqlite", "css", "html", "extension", "function", "class",
        "script", "refactor", "pytest", "fastapi",
    }
)
_CODING_SOURCES: frozenset[str] = frozenset(
    {"antigravity", "claude-code", "codex-cli", "cursor", "gemini-cli"}
)


def _extract_assistant_focus(full_text: str, keywords: list[str], max_chars: int = 190) -> tuple[str, bool]:
    """Prefer the substantive [assistant] portion of a chunk; return (snippet, is_question_only)."""
    raw = full_text or ""
    parts = re.split(r"\[assistant\]", raw, flags=re.IGNORECASE)
    if len(parts) > 1:
        best_seg = ""
        best_hits = -1
        for seg in parts[1:]:
            cleaned = clean_display_snippet(seg)
            if len(cleaned) < 25:
                continue
            low = cleaned.lower()
            hits = sum(1 for kw in keywords if kw in low)
            if hits > best_hits:
                best_hits = hits
                best_seg = cleaned
        if best_seg:
            return _extract_window(best_seg, keywords, max_chars=max_chars), False

    cleaned_all = clean_display_snippet(raw)
    is_q_only = bool(re.search(r"\[user\]", raw, re.IGNORECASE) and not re.search(r"\[assistant\]", raw, re.IGNORECASE))
    return _extract_window(cleaned_all, keywords, max_chars=max_chars), is_q_only


def _draft_phrase(raw_text: str, keywords: list[str]) -> str:
    tokens = [w for w in _TOKEN_RE.findall((raw_text or "").lower()) if w not in _STOPWORDS]
    if len(tokens) >= 2:
        phrase = " ".join(tokens)
        if len(phrase) >= 6:
            return phrase
    if len(keywords) >= 2:
        phrase = " ".join(keywords[:2])
        if len(phrase) >= 6:
            return phrase
    return ""

_TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_'-]{1,}")
_WS_RE = re.compile(r"\s+")
_URL_SCHEME_HOST_RE = re.compile(r"^(https?://)([^/?#]+)(.*)$", re.IGNORECASE)
_TRACKING_PARAM_RE = re.compile(r"(?:^|&)(?:utm_[^=&]+|fbclid|gclid|ref|source)=[^&]*", re.IGNORECASE)
_MARKUP_STRIP_RE = re.compile(r"[`*_#>]+")

_STOPWORDS: frozenset[str] = frozenset(
    {
        "a", "about", "above", "after", "again", "against", "all", "am", "an",
        "and", "any", "are", "aren", "as", "at", "be", "because", "been",
        "before", "being", "below", "between", "both", "but", "by", "can",
        "cannot", "could", "did", "didn", "do", "does", "doesn", "doing",
        "don", "down", "during", "each", "few", "for", "from", "further",
        "get", "got", "had", "has", "have", "having", "he", "her", "here",
        "hers", "herself", "him", "himself", "his", "how", "however", "i",
        "if", "in", "into", "is", "isn", "it", "its", "itself", "just",
        "let", "like", "make", "may", "me", "might", "more", "most", "much",
        "must", "my", "myself", "need", "no", "nor", "not", "now", "of",
        "off", "on", "once", "only", "or", "other", "our", "ours", "out",
        "over", "own", "please", "really", "same", "see", "she", "should",
        "so", "some", "still", "such", "take", "than", "that", "the", "their",
        "theirs", "them", "themselves", "then", "there", "these", "they",
        "thing", "think", "this", "those", "through", "to", "too", "under",
        "until", "up", "use", "using", "very", "want", "was", "way", "we",
        "well", "were", "what", "when", "where", "which", "while", "who",
        "whom", "why", "will", "with", "would", "you", "your", "yours",
        # Conversational & meta-chat filler words (prevent noisy single-word recall)
        "lets", "talk", "talking", "chat", "chats", "app", "apps", "test", "testing",
        "actually", "basically", "literally", "honestly", "maybe", "probably",
        "guess", "gosh", "know", "yknow", "stuff", "things", "awful", "mess",
        "comes", "come", "going", "trying", "working", "looks", "seems", "mean",
        "means", "something", "anything", "everything", "nothing", "someone",
        "anyone", "everyone", "good", "bad", "better", "best", "worst", "nice",
        "cool", "sure", "okay", "yeah", "yes", "hey", "hello", "thanks", "thank",
        "help", "question", "tell", "explain", "show", "give", "build", "create",
        "update", "check", "find", "still", "also", "even", "ever", "never",
        "always", "already", "though", "around", "maybe", "pretty", "quite",
        "fucking", "fuck", "shit", "damn", "hell", "lol", "lmao", "pls",
        "want", "wanted", "need", "needed", "realized", "realize", "blocks",
        "block", "media", "braindead",
    }
)


@dataclass(slots=True)
class ChatHit:
    chat_id: str
    title: str
    source: str
    url: str
    updated: str
    n_msgs: int
    workspace: str
    snippet: str
    canvas_count: int
    score: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class CanvasHit:
    canvas_id: str
    chat_id: str
    title: str
    canvas_type: str
    updated: str
    workspace: str
    snippet: str
    score: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class NoteHit:
    note_id: int
    title: str
    tags: str
    updated: str
    workspace: str
    snippet: str
    score: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def normalize_url(url: str) -> str:
    """Normalize a URL for reliable self-exclusion comparisons."""
    raw = (url or "").strip()
    if not raw:
        return ""
    hash_idx = raw.find("#")
    if hash_idx != -1:
        raw = raw[:hash_idx]

    m = _URL_SCHEME_HOST_RE.match(raw)
    if m:
        scheme = m.group(1).lower()
        host = m.group(2).lower()
        rest = m.group(3)
        if "?" in rest:
            path, query = rest.split("?", 1)
            cleaned_q = _TRACKING_PARAM_RE.sub("", query).strip("&")
            path = path.rstrip("/") or "/"
            return f"{scheme}{host}{path}" + (f"?{cleaned_q}" if cleaned_q else "")
        path = rest.rstrip("/") or "/"
        return f"{scheme}{host}{path}"

    return raw.rstrip("/").lower()


def extract_keywords(text: str, max_keywords: int = 7) -> list[str]:
    """Extract high-signal lowercase keywords from a live composer draft."""
    raw_tokens = _TOKEN_RE.findall(text.lower())
    if not raw_tokens:
        return []

    filtered: list[str] = []
    for tok in raw_tokens:
        clean = tok.strip("'-_")
        if len(clean) < 2 or clean in _STOPWORDS:
            continue
        if clean.isdigit() and len(clean) < 4:
            continue
        filtered.append(clean)

    if not filtered:
        return []

    counts = Counter(filtered)
    last_pos: dict[str, int] = {}
    for idx, tok in enumerate(filtered):
        last_pos[tok] = idx

    total_len = max(1, len(filtered))

    def _kw_rank(term: str) -> tuple[float, int]:
        tf = counts[term]
        length_bonus = min(len(term), 14) / 14.0
        recency_bonus = 0.25 * (last_pos[term] / total_len)
        score = math.log1p(tf) + 0.65 * length_bonus + recency_bonus
        return (score, last_pos[term])

    ranked = sorted(counts.keys(), key=_kw_rank, reverse=True)
    return ranked[:max_keywords]


_FTS5_RESERVED = frozenset({"AND", "OR", "NOT", "NEAR"})


def _build_fts_query(keywords: list[str]) -> str:
    clauses: list[str] = []
    seen: set[str] = set()
    for kw in keywords:
        safe = re.sub(r'[^A-Za-z0-9_]+', '', (kw or '')).strip()
        if not safe or safe.upper() in _FTS5_RESERVED:
            continue
        low = safe.lower()
        if low in seen:
            continue
        seen.add(low)
        if len(safe) >= 3:
            clauses.append(f'"{safe}"*')
        else:
            clauses.append(f'"{safe}"')
    return " OR ".join(clauses)


def _build_fts_and_query(keywords: list[str], max_terms: int = 3) -> str:
    clauses: list[str] = []
    seen: set[str] = set()
    for kw in keywords:
        safe = re.sub(r'[^A-Za-z0-9_]+', '', (kw or '')).strip()
        if not safe or safe.upper() in _FTS5_RESERVED:
            continue
        low = safe.lower()
        if low in seen:
            continue
        seen.add(low)
        clauses.append(f'"{safe}"*' if len(safe) >= 3 else f'"{safe}"')
        if len(clauses) >= max_terms:
            break
    return " AND ".join(clauses)


_META_INDEX_TITLE_RE = re.compile(
    r"\b(?:chat\s+list|chats?\s+index|master\s+index|table\s+of\s+contents|directory\s+of\s+chats)\b",
    re.IGNORECASE,
)


def _norm_dedup_key(title: str) -> str:
    s = re.sub(r"\.(?:md|txt|json|py|js|ts|html|css)$", "", (title or "").strip(), flags=re.IGNORECASE)
    s = re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()
    return s[:64]


def _char_trigrams(text: str) -> set[str]:
    clean = re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()
    if len(clean) < 3:
        return {clean} if clean else set()
    return {clean[i : i + 3] for i in range(len(clean) - 2)}


def _trigram_dice(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    if inter == 0:
        return 0.0
    return (2.0 * inter) / (len(a) + len(b))


def _clean_snippet(text: str, max_chars: int = 180) -> str:
    compact = _WS_RE.sub(" ", (text or "")).strip()
    if len(compact) <= max_chars:
        return compact
    cut = compact[:max_chars].rsplit(" ", 1)[0].rstrip(" ,;:-")
    return f"{cut}…" if cut else f"{compact[:max_chars]}…"


def _extract_window(text: str, keywords: list[str], max_chars: int = 180) -> str:
    compact = _WS_RE.sub(" ", (text or "")).strip()
    if len(compact) <= max_chars:
        return compact

    lower = compact.lower()
    hit_idx = -1
    for kw in keywords:
        pos = lower.find(kw)
        if pos != -1 and (hit_idx == -1 or pos < hit_idx):
            hit_idx = pos

    if hit_idx == -1:
        return _clean_snippet(compact, max_chars=max_chars)

    half = max_chars // 2
    start = max(0, hit_idx - half // 2)
    end = min(len(compact), start + max_chars)
    if start > 0:
        space = compact.find(" ", start)
        if space != -1 and space < hit_idx:
            start = space + 1
    window = compact[start:end].strip()
    if start > 0:
        window = f"…{window}"
    if end < len(compact):
        window = f"{window.rstrip(' ,;:-')}…"
    return window


def _keyword_overlap_score(text: str, keywords: list[str], weight: float = 1.0) -> float:
    if not text or not keywords:
        return 0.0
    lower = text.lower()
    hits = sum(1 for kw in keywords if kw in lower)
    if hits == 0:
        return 0.0
    coverage = hits / len(keywords)
    return round(weight * (hits + coverage), 4)


def _format_summary_pill(n_chats: int, n_canvases: int, n_notes: int) -> str:
    parts: list[str] = []
    if n_chats > 0:
        parts.append(f"{n_chats} past {'chat' if n_chats == 1 else 'chats'}")
    if n_canvases > 0:
        parts.append(f"{n_canvases} {'Canvas' if n_canvases == 1 else 'Canvases'}")
    if n_notes > 0:
        parts.append(f"{n_notes} {'note' if n_notes == 1 else 'notes'}")

    if not parts:
        return ""

    if len(parts) == 1:
        body = parts[0]
    elif len(parts) == 2:
        body = f"{parts[0]} & {parts[1]}"
    else:
        body = f"{', '.join(parts[:-1])} & {parts[-1]}"

    if n_chats > 0:
        return f"Explored in {body}"
    if n_canvases > 0:
        return f"Found in {body}"
    return f"Matched {body}"


class FastRecallService:
    """Sub-15ms passive recall service for the Inline Whisper Bar."""

    def __init__(self, con: sqlite3.Connection | None = None, cache_size: int = 128) -> None:
        self._con = con
        self._cache_size = max(0, int(cache_size))
        self._cache: OrderedDict[tuple[str, str, str, int], dict[str, Any]] = OrderedDict()
        self._lock = threading.Lock()
        self._cache_hits = 0
        self._cache_misses = 0

    def clear_cache(self) -> None:
        with self._lock:
            self._cache.clear()

    def cache_stats(self) -> dict[str, int]:
        with self._lock:
            return {
                "size": len(self._cache),
                "capacity": self._cache_size,
                "hits": self._cache_hits,
                "misses": self._cache_misses,
            }

    def _cache_get(self, key: tuple[str, str, str, int]) -> dict[str, Any] | None:
        if self._cache_size <= 0:
            return None
        with self._lock:
            entry = self._cache.get(key)
            if entry is None:
                self._cache_misses += 1
                return None
            self._cache.move_to_end(key)
            self._cache_hits += 1
            return entry

    def _cache_put(self, key: tuple[str, str, str, int], value: dict[str, Any]) -> None:
        if self._cache_size <= 0:
            return
        with self._lock:
            self._cache[key] = value
            self._cache.move_to_end(key)
            while len(self._cache) > self._cache_size:
                self._cache.popitem(last=False)

    def match_draft(
        self,
        text: str,
        exclude_url: str = "",
        top_k: int = 3,
        workspace: str | None = None,
        min_chars: int = 10,
        con: sqlite3.Connection | None = None,
    ) -> dict[str, Any]:
        """Match an in-progress draft against past chats, canvases, and active notes."""
        stripped = (text or "").strip()
        if len(stripped) < min_chars:
            return {
                "hits": [],
                "canvas_hits": [],
                "note_hits": [],
                "summary_pill": "",
                "dt_ms": 0.0,
                "cached": False,
                "skipped": True,
            }

        t0 = time.perf_counter()
        k = max(1, int(top_k))
        norm_exclude = normalize_url(exclude_url)
        ws_filter = (workspace or "").strip()

        keywords = extract_keywords(stripped)
        if not keywords:
            dt_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return {
                "hits": [],
                "canvas_hits": [],
                "note_hits": [],
                "summary_pill": "",
                "dt_ms": dt_ms,
                "cached": False,
                "skipped": False,
            }

        norm_query = " ".join(sorted(keywords))
        raw_phrase = _draft_phrase(stripped, keywords)
        has_coding_hint = any(kw in _CODING_HINT_TOKENS for kw in keywords)
        cache_key = (norm_query, norm_exclude, ws_filter, k)
        cached_val = self._cache_get(cache_key)
        if cached_val is not None:
            dt_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return {
                "hits": [dict(item) for item in cached_val["hits"]],
                "canvas_hits": [dict(item) for item in cached_val["canvas_hits"]],
                "note_hits": [dict(item) for item in cached_val["note_hits"]],
                "summary_pill": cached_val["summary_pill"],
                "dt_ms": dt_ms,
                "cached": True,
                "skipped": False,
            }

        active_con = con if con is not None else self._con
        chat_hits = self._search_chats(
            keywords=keywords,
            norm_exclude_url=norm_exclude,
            workspace=ws_filter,
            top_k=k,
            phrase=raw_phrase,
            has_coding_hint=has_coding_hint,
            con=active_con,
        )
        canvas_hits = self._search_canvases(
            keywords=keywords,
            norm_exclude_url=norm_exclude,
            workspace=ws_filter,
            top_k=k,
            phrase=raw_phrase,
            con=active_con,
        )
        note_hits = self._search_notes(
            keywords=keywords,
            workspace=ws_filter,
            top_k=k,
            con=active_con,
        )

        hit_dicts = [h.to_dict() for h in chat_hits]
        canvas_dicts = [c.to_dict() for c in canvas_hits]
        note_dicts = [n.to_dict() for n in note_hits]
        summary_pill = _format_summary_pill(
            len(hit_dicts), len(canvas_dicts), len(note_dicts)
        )

        payload_to_cache = {
            "hits": hit_dicts,
            "canvas_hits": canvas_dicts,
            "note_hits": note_dicts,
            "summary_pill": summary_pill,
        }
        self._cache_put(cache_key, payload_to_cache)

        dt_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return {
            "hits": [dict(item) for item in hit_dicts],
            "canvas_hits": [dict(item) for item in canvas_dicts],
            "note_hits": [dict(item) for item in note_dicts],
            "summary_pill": summary_pill,
            "dt_ms": dt_ms,
            "cached": False,
            "skipped": False,
        }

    def render_whisper_snippet(
        self,
        draft_text: str,
        exclude_url: str = "",
        top_k: int = 3,
        workspace: str | None = None,
        con: sqlite3.Connection | None = None,
    ) -> dict[str, Any]:
        """Build a compact, ready-to-inject context block for the Whisper Bar button."""
        t0 = time.perf_counter()
        result = self.match_draft(
            text=draft_text,
            exclude_url=exclude_url,
            top_k=top_k,
            workspace=workspace,
            con=con,
        )

        hits: list[dict[str, Any]] = result["hits"]
        canvas_hits: list[dict[str, Any]] = result["canvas_hits"]
        note_hits: list[dict[str, Any]] = result["note_hits"]

        if result.get("skipped") or (not hits and not canvas_hits and not note_hits):
            dt_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return {
                "snippet": "",
                "summary_pill": result.get("summary_pill", ""),
                "has_context": False,
                "has_conflict": False,
                "cards": [],
                "counts": {"chats": 0, "canvases": 0, "notes": 0},
                "hits": hits,
                "canvas_hits": canvas_hits,
                "note_hits": note_hits,
                "dt_ms": dt_ms,
                "cached": bool(result.get("cached", False)),
                "skipped": bool(result.get("skipped", False)),
            }

        # Drop low-signal noise hits before building snippet text and cards
        strong_notes = [n for n in note_hits if float(n.get("score") or 0.0) >= 1.5]
        strong_canvases = [c for c in canvas_hits if float(c.get("score") or 0.0) >= 2.2]
        strong_chats = [h for h in hits if float(h.get("score") or 0.0) >= 2.2]

        lines: list[str] = ["[Prior Context — Chat Context]"]

        note_lines: list[str] = []
        for note in strong_notes:
            title = (note.get("title") or "Untitled Note").strip()
            tags = (note.get("tags") or "").strip()
            tag_suffix = f" [{tags}]" if tags else ""
            excerpt = _clean_snippet(
                _MARKUP_STRIP_RE.sub("", note.get("snippet") or ""), max_chars=140
            )
            if len(excerpt) < 10:
                continue
            note_lines.append(f"- {title}{tag_suffix}: {excerpt}")
        if note_lines:
            lines.append("Pinned Notes:")
            lines.extend(note_lines)

        canvas_lines: list[str] = []
        for canvas in strong_canvases[:top_k]:
            title = (canvas.get("title") or "Untitled Canvas").strip()
            ctype = (canvas.get("canvas_type") or "").strip()
            type_suffix = f" ({ctype})" if ctype else ""
            raw_cv = clean_display_snippet(canvas.get("snippet") or "")
            excerpt = _clean_snippet(_MARKUP_STRIP_RE.sub("", raw_cv), max_chars=200)
            if len(excerpt) < 25:
                continue
            canvas_lines.append(f"- {title}{type_suffix}: {excerpt}")
        if canvas_lines:
            lines.append("Canvases:")
            lines.extend(canvas_lines)

        max_chat_lines = 2 if len(canvas_lines) >= 2 else top_k
        chat_lines: list[str] = []
        for hit in strong_chats:
            if len(chat_lines) >= max_chat_lines:
                break
            title = sanitize_title((hit.get("title") or "Untitled Chat").strip())
            meta_parts: list[str] = []
            if hit.get("source"):
                meta_parts.append(str(hit["source"]))
            if hit.get("updated"):
                meta_parts.append(str(hit["updated"])[:10])
            c_cnt = int(hit.get("canvas_count") or 0)
            if c_cnt > 0:
                meta_parts.append(
                    f"{c_cnt} {'Canvas' if c_cnt == 1 else 'Canvases'}"
                )
            meta = f" ({', '.join(meta_parts)})" if meta_parts else ""
            raw_snip = clean_display_snippet(hit.get("snippet") or "")
            excerpt = _clean_snippet(_MARKUP_STRIP_RE.sub("", raw_snip), max_chars=180)
            if len(excerpt) < 25:
                continue
            title_low = re.sub(r"[^a-z0-9]+", "", title.lower())
            ex_low = re.sub(r"[^a-z0-9]+", "", excerpt.lower())
            if title_low and ex_low and (ex_low == title_low or (len(ex_low) < len(title_low) + 15 and title_low in ex_low)):
                continue
            chat_lines.append(f"- {title}{meta}: {excerpt}")
        if chat_lines:
            lines.append("Past Chats:")
            lines.extend(chat_lines)

        if len(lines) <= 1:
            dt_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return {
                "snippet": "",
                "summary_pill": "",
                "has_context": False,
                "has_conflict": False,
                "cards": [],
                "counts": {"chats": 0, "canvases": 0, "notes": 0},
                "hits": [],
                "canvas_hits": [],
                "note_hits": [],
                "dt_ms": dt_ms,
                "cached": bool(result.get("cached", False)),
                "skipped": False,
            }

        lines.append("[/Prior Context]")
        snippet_text = "\n".join(lines)

        cards, has_conflict = self._build_whisper_cards(
            draft_text=draft_text,
            note_hits=strong_notes,
            canvas_hits=strong_canvases,
            chat_hits=strong_chats,
            max_cards=max(1, min(3, int(top_k or 3))),
        )
        if not cards:
            dt_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return {
                "snippet": "",
                "summary_pill": "",
                "has_context": False,
                "has_conflict": False,
                "cards": [],
                "counts": {"chats": 0, "canvases": 0, "notes": 0},
                "hits": [],
                "canvas_hits": [],
                "note_hits": [],
                "dt_ms": dt_ms,
                "cached": bool(result.get("cached", False)),
                "skipped": False,
            }
        dt_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return {
            "snippet": snippet_text,
            "summary_pill": result["summary_pill"],
            "has_context": True,
            "has_conflict": has_conflict,
            "cards": cards,
            "counts": {
                "chats": len(hits),
                "canvases": len(canvas_hits),
                "notes": len(note_hits),
            },
            "hits": hits,
            "canvas_hits": canvas_hits,
            "note_hits": note_hits,
            "dt_ms": dt_ms,
            "cached": bool(result.get("cached", False)),
            "skipped": False,
        }

    def _search_chats(
        self,
        keywords: list[str],
        norm_exclude_url: str,
        workspace: str,
        top_k: int,
        phrase: str = "",
        has_coding_hint: bool = False,
        con: sqlite3.Connection | None = None,
    ) -> list[ChatHit]:
        active_con = con if con is not None else self._con
        if active_con is None:
            return []
        raw_hits = self._search_chats_fts(
            keywords, norm_exclude_url, workspace, top_k,
            phrase=phrase, has_coding_hint=has_coding_hint,
            con=active_con,
        )
        if not raw_hits:
            raw_hits = self._search_chats_like(
                keywords, norm_exclude_url, workspace, top_k,
                phrase=phrase, has_coding_hint=has_coding_hint,
                con=active_con,
            )

        if not raw_hits:
            return []

        canvas_counts = self._count_canvases_for_chats([h.chat_id for h in raw_hits], con=active_con)
        for hit in raw_hits:
            hit.canvas_count = canvas_counts.get(hit.chat_id, 0)
        return raw_hits

    def _search_chats_fts(
        self,
        keywords: list[str],
        norm_exclude_url: str,
        workspace: str,
        top_k: int,
        phrase: str = "",
        has_coding_hint: bool = False,
        con: sqlite3.Connection | None = None,
    ) -> list[ChatHit] | None:
        active_con = con if con is not None else self._con
        if active_con is None:
            return []
        fts_and = _build_fts_and_query(keywords, max_terms=2) if len(keywords) >= 2 else ""
        fts_or = _build_fts_query(keywords)
        if not fts_or:
            return []

        fetch_limit = max(top_k * 15, 45)
        ws_clause = " AND COALESCE(c.workspace, 'default') = ?" if workspace else ""
        sql = f"""
            SELECT
                chunks_fts.chat_id,
                c.title,
                c.source,
                c.url,
                c.updated,
                c.n_msgs,
                c.workspace,
                ch.text,
                bm25(chunks_fts) AS rank,
                ch.id AS chunk_id
            FROM chunks_fts
            JOIN chunks ch ON ch.rowid = chunks_fts.rowid
            JOIN chats c ON c.id = chunks_fts.chat_id
            WHERE chunks_fts MATCH ?{ws_clause}
            ORDER BY rank ASC
            LIMIT ?
        """

        rows = []
        if fts_and:
            p_and: list[Any] = [fts_and]
            if workspace:
                p_and.append(workspace)
            p_and.append(fetch_limit)
            try:
                rows = active_con.execute(sql, p_and).fetchall()
            except sqlite3.OperationalError:
                return None

        if len(rows) < top_k * 2:
            p_or: list[Any] = [fts_or]
            if workspace:
                p_or.append(workspace)
            p_or.append(fetch_limit)
            try:
                or_rows = active_con.execute(sql, p_or).fetchall()
                if rows:
                    seen_r = {(str(r[0]), int(r[9])) for r in rows}
                    for r in or_rows:
                        rk = (str(r[0]), int(r[9]))
                        if rk not in seen_r:
                            rows.append(r)
                            seen_r.add(rk)
                else:
                    rows = or_rows
            except sqlite3.OperationalError:
                return None

        empty_cids = [int(row[9]) for row in rows if not decompress_text(row[7])]
        recon_map: dict[int, str] = {}
        if empty_cids:
            try:
                recon_map = reconstruct_chunks(active_con, empty_cids)
            except Exception:
                recon_map = {}

        best_by_chat: dict[str, ChatHit] = {}
        for row in rows:
            chat_id = str(row[0] or "")
            if not chat_id:
                continue
            url = str(row[3] or "")
            if norm_exclude_url and normalize_url(url) == norm_exclude_url:
                continue

            dec_txt = decompress_text(row[7])
            full_text = dec_txt if dec_txt else recon_map.get(int(row[9]), "")
            if noise_score(full_text) >= 0.45:
                continue

            title = sanitize_title(str(row[1] or ""))
            genuine_low = (title + " " + strip_chunk_framing(full_text)).lower()
            matched_kws = [kw for kw in keywords if kw in genuine_low]
            if not matched_kws:
                continue
            title_low = title.lower()
            title_hits = sum(1 for kw in keywords if kw in title_low)
            # Multi-keyword coverage gate: avoid single-word noise matches on longer drafts
            if len(keywords) >= 2 and len(matched_kws) < 2 and title_hits == 0:
                continue
            src = str(row[2] or "")
            bm25_raw = float(row[8]) if row[8] is not None else 0.0
            base_score = max(0.0, -bm25_raw)
            title_boost = _keyword_overlap_score(title, keywords, weight=1.5)
            phrase_boost = 0.0
            if phrase:
                if phrase in title.lower():
                    phrase_boost += 3.0
                elif phrase in full_text.lower():
                    phrase_boost += 2.0

            snip, is_q_only = _extract_assistant_focus(full_text, keywords, max_chars=190)
            score = base_score + title_boost + phrase_boost
            if is_q_only and len(snip) < len(title) + 35:
                score *= 0.35
            if not has_coding_hint and src in _CODING_SOURCES:
                score *= 0.55
            score = round(score, 4)

            existing = best_by_chat.get(chat_id)
            if existing is None or score > existing.score:
                best_by_chat[chat_id] = ChatHit(
                    chat_id=chat_id,
                    title=title,
                    source=src,
                    url=url,
                    updated=str(row[4] or ""),
                    n_msgs=int(row[5] or 0),
                    workspace=str(row[6] or ""),
                    snippet=snip,
                    canvas_count=0,
                    score=score,
                )

        ranked = sorted(
            best_by_chat.values(),
            key=lambda h: (h.score, h.updated),
            reverse=True,
        )
        return ranked[:top_k]

    def _search_chats_like(
        self,
        keywords: list[str],
        norm_exclude_url: str,
        workspace: str,
        top_k: int,
        phrase: str = "",
        has_coding_hint: bool = False,
        con: sqlite3.Connection | None = None,
    ) -> list[ChatHit]:
        """Bounded title + trigram fallback (never full-table scans chunks.text)."""
        active_con = con if con is not None else self._con
        if active_con is None or not keywords:
            return []

        ws_clause = ""
        ws_params: list[Any] = []
        if workspace:
            ws_clause = " AND COALESCE(c.workspace, 'default') = ?"
            ws_params.append(workspace)

        # 1. Try trigram FTS5 table if present (fast indexed typo rescue)
        trigram_terms = [kw for kw in keywords[:4] if len(kw) >= 3]
        if trigram_terms:
            tri_q = " OR ".join(f'"{t}"' for t in trigram_terms)
            try:
                tri_rows = active_con.execute(
                    f"""
                    SELECT c.id, c.title, c.source, c.url, c.updated, c.n_msgs, c.workspace
                    FROM chunks_trigram t
                    JOIN chats c ON c.id = t.chat_id
                    WHERE chunks_trigram MATCH ?{ws_clause}
                    LIMIT ?
                    """,
                    [tri_q, *ws_params, max(top_k * 6, 18)],
                ).fetchall()
            except sqlite3.OperationalError:
                tri_rows = []
        else:
            tri_rows = []

        # 2. Bounded recent chat titles scan (max 200 titles, <1ms, zero chunk table scan)
        try:
            title_rows = active_con.execute(
                f"""
                SELECT c.id, c.title, c.source, c.url, c.updated, c.n_msgs, c.workspace
                FROM chats c
                WHERE c.title IS NOT NULL AND c.title != ''{ws_clause}
                ORDER BY c.updated DESC
                LIMIT 200
                """,
                ws_params,
            ).fetchall()
        except sqlite3.OperationalError:
            title_rows = []

        # Deduplicate candidate chats while preserving order
        seen_cids: set[str] = set()
        cand_chats: list[Any] = []
        for r in (*tri_rows, *title_rows):
            cid = str(r[0] or "")
            if cid and cid not in seen_cids:
                seen_cids.add(cid)
                cand_chats.append(r)

        kw_trigrams = [_char_trigrams(kw) for kw in keywords[:5] if len(kw) >= 3]
        scored: list[tuple[float, Any, str]] = []
        for row in cand_chats:
            chat_id = str(row[0] or "")
            url = str(row[3] or "")
            if norm_exclude_url and normalize_url(url) == norm_exclude_url:
                continue
            title = sanitize_title(str(row[1] or ""))
            if not title:
                continue
            title_low = title.lower()
            ov = _keyword_overlap_score(title, keywords, weight=2.0)
            tri_score = 0.0
            if ov == 0.0 and kw_trigrams:
                t_words = re.findall(r"[a-z0-9]{3,}", title_low)
                for q_tri in kw_trigrams:
                    best_d = 0.0
                    for tw in t_words:
                        d = _trigram_dice(q_tri, _char_trigrams(tw))
                        if d > best_d:
                            best_d = d
                    if best_d >= 0.45:
                        tri_score += best_d * 1.5
            score = ov + tri_score
            if phrase and phrase in title_low:
                score += 3.0
            if score <= 0.0:
                continue
            src = str(row[2] or "")
            if not has_coding_hint and src in _CODING_SOURCES:
                score *= 0.55
            scored.append((round(score, 4), row, title))

        if not scored:
            return []

        scored.sort(key=lambda item: (item[0], str(item[1][4] or "")), reverse=True)
        top_scored = scored[:top_k]

        # Fetch first chunk snippet only for the matched top_k chats
        hits: list[ChatHit] = []
        for score, row, title in top_scored:
            chat_id = str(row[0] or "")
            snip = title
            try:
                c_row = active_con.execute(
                    "SELECT id, text FROM chunks WHERE chat_id = ? ORDER BY idx ASC LIMIT 1",
                    (chat_id,),
                ).fetchone()
                if c_row:
                    raw_ct = decompress_text(c_row[1])
                    if not raw_ct and c_row[0] is not None:
                        try:
                            raw_ct = reconstruct_chunks(active_con, [int(c_row[0])]).get(int(c_row[0]), "")
                        except Exception:
                            raw_ct = ""
                    if raw_ct:
                        snip, _ = _extract_assistant_focus(raw_ct, keywords, max_chars=190)
            except sqlite3.OperationalError:
                pass
            hits.append(
                ChatHit(
                    chat_id=chat_id,
                    title=title,
                    source=str(row[2] or ""),
                    url=str(row[3] or ""),
                    updated=str(row[4] or ""),
                    n_msgs=int(row[5] or 0),
                    workspace=str(row[6] or ""),
                    snippet=snip,
                    canvas_count=0,
                    score=score,
                )
            )
        return hits

    def _count_canvases_for_chats(
        self, chat_ids: list[str], con: sqlite3.Connection | None = None
    ) -> dict[str, int]:
        active_con = con if con is not None else self._con
        if not chat_ids or active_con is None:
            return {}
        placeholders = ",".join("?" for _ in chat_ids)
        sql = f"""
            SELECT chat_id, COUNT(*)
            FROM canvases
            WHERE chat_id IN ({placeholders})
            GROUP BY chat_id
        """
        try:
            rows = active_con.execute(sql, chat_ids).fetchall()
        except sqlite3.OperationalError:
            return {}
        return {str(row[0]): int(row[1] or 0) for row in rows}

    def _search_canvases(
        self,
        keywords: list[str],
        norm_exclude_url: str,
        workspace: str,
        top_k: int,
        phrase: str = "",
        con: sqlite3.Connection | None = None,
    ) -> list[CanvasHit]:
        active_con = con if con is not None else self._con
        if active_con is None or not keywords:
            return []

        fts_and = _build_fts_and_query(keywords, max_terms=2) if len(keywords) >= 2 else ""
        fts_or = _build_fts_query(keywords)
        if not fts_or:
            return []

        ws_clause = " AND COALESCE(cv.workspace, 'default') = ?" if workspace else ""
        fetch_limit = max(top_k * 12, 36)

        sql = f"""
            SELECT
                cv.id,
                cv.chat_id,
                cv.title,
                substr(cv.content, 1, 2400) AS content,
                cv.type,
                cv.updated,
                cv.workspace,
                c.url,
                bm25(canvases_fts) AS rank
            FROM canvases_fts
            JOIN canvases cv ON cv.rowid = canvases_fts.rowid
            LEFT JOIN chats c ON c.id = cv.chat_id
            WHERE canvases_fts MATCH ?
              AND length(TRIM(COALESCE(cv.content, ''))) >= 60{ws_clause}
            ORDER BY rank ASC, cv.updated DESC
            LIMIT ?
        """

        rows = []
        try:
            if fts_and:
                p_and: list[Any] = [fts_and]
                if workspace:
                    p_and.append(workspace)
                p_and.append(fetch_limit)
                rows = active_con.execute(sql, p_and).fetchall()
            if len(rows) < top_k * 2:
                p_or: list[Any] = [fts_or]
                if workspace:
                    p_or.append(workspace)
                p_or.append(fetch_limit)
                or_rows = active_con.execute(sql, p_or).fetchall()
                if rows:
                    seen_cv = {r[0] for r in rows}
                    for r in or_rows:
                        if r[0] not in seen_cv:
                            rows.append(r)
                            seen_cv.add(r[0])
                else:
                    rows = or_rows
        except sqlite3.OperationalError:
            # Safe bounded title-only fallback if canvases_fts table is unavailable
            top_terms = keywords[:4]
            title_clauses = ["LOWER(COALESCE(cv.title, '')) LIKE ?" for _ in top_terms]
            fb_params: list[Any] = [f"%{kw}%" for kw in top_terms]
            fb_ws = ""
            if workspace:
                fb_ws = " AND COALESCE(cv.workspace, 'default') = ?"
                fb_params.append(workspace)
            fb_params.append(fetch_limit)
            try:
                rows = active_con.execute(
                    f"""
                    SELECT
                        cv.id, cv.chat_id, cv.title, cv.content, cv.type,
                        cv.updated, cv.workspace, c.url, 0.0 AS rank
                    FROM canvases cv
                    LEFT JOIN chats c ON c.id = cv.chat_id
                    WHERE length(TRIM(COALESCE(cv.content, ''))) >= 60
                      AND ({' OR '.join(title_clauses)}){fb_ws}
                    ORDER BY cv.updated DESC
                    LIMIT ?
                    """,
                    fb_params,
                ).fetchall()
            except sqlite3.OperationalError:
                return []

        hits: list[CanvasHit] = []
        for row in rows:
            chat_url = str(row[7] or "")
            if norm_exclude_url and chat_url and normalize_url(chat_url) == norm_exclude_url:
                continue

            title = sanitize_title(str(row[2] or ""))
            raw_content = str(row[3] or "").strip()
            lines = [ln for ln in raw_content.splitlines()]
            if lines and lines[0].lstrip("# ").strip().lower() == title.lower():
                raw_content = "\n".join(lines[1:]).strip()
            content = clean_display_snippet(raw_content)
            if len(content) < 30:
                continue
            bm25_raw = float(row[8]) if len(row) > 8 and row[8] is not None else 0.0
            base_score = max(0.0, -bm25_raw)
            phrase_boost = 0.0
            if phrase:
                if phrase in title.lower():
                    phrase_boost += 3.5
                elif phrase in content.lower():
                    phrase_boost += 1.5
            combined_low = (title + " " + content).lower()
            matched_kws = [kw for kw in keywords if kw in combined_low]
            title_hits = sum(1 for kw in keywords if kw in title.lower())
            if len(keywords) >= 2 and len(matched_kws) < 2 and title_hits == 0:
                continue
            raw_sc = (
                base_score
                + _keyword_overlap_score(title, keywords, weight=3.0)
                + _keyword_overlap_score(content, keywords, weight=1.0)
                + phrase_boost
            )
            if _META_INDEX_TITLE_RE.search(title) and not any(k in {"index", "list", "directory"} for k in keywords):
                raw_sc *= 0.25
            score = round(raw_sc, 4)
            if score <= 0.0:
                continue

            hits.append(
                CanvasHit(
                    canvas_id=str(row[0] or ""),
                    chat_id=str(row[1] or ""),
                    title=title,
                    canvas_type=str(row[4] or ""),
                    updated=str(row[5] or ""),
                    workspace=str(row[6] or ""),
                    snippet=_extract_window(content, keywords, max_chars=210),
                    score=score,
                )
            )

        hits.sort(key=lambda h: (h.score, h.updated), reverse=True)
        return hits[:top_k]

    @staticmethod
    def _has_memory_tier_column(con: sqlite3.Connection) -> bool:
        try:
            cols = {str(r[1]).lower() for r in con.execute("PRAGMA table_info(memory_notes)").fetchall()}
            return "memory_tier" in cols
        except sqlite3.Error:
            return False

    def _query_notes_for_tier(
        self,
        active_con: sqlite3.Connection,
        keywords: list[str],
        fts_query: str,
        workspace: str,
        fetch_limit: int,
        tier_filter: str | None = None,
    ) -> list[NoteHit]:
        ws_clause = ""
        tier_clause_m = ""
        tier_clause_plain = ""
        params: list[Any] = [fts_query]
        if tier_filter is not None:
            tier_clause_m = " AND COALESCE(m.memory_tier, 'active') = ?"
            tier_clause_plain = " AND COALESCE(memory_tier, 'active') = ?"
            params.append(tier_filter)
        if workspace:
            ws_clause = " AND COALESCE(m.workspace, 'default') = ?"
            params.append(workspace)
        params.append(fetch_limit)

        sql = f"""
            SELECT m.id, m.title, m.content, m.tags, m.updated, m.workspace,
                   bm25(memory_notes_fts) AS rank
            FROM memory_notes_fts
            JOIN memory_notes m ON m.id = memory_notes_fts.rowid
            WHERE memory_notes_fts MATCH ?
              AND COALESCE(m.status, 'active') = 'active'{tier_clause_m}{ws_clause}
            ORDER BY rank ASC, m.updated DESC
            LIMIT ?
        """

        try:
            rows = active_con.execute(sql, params).fetchall()
        except sqlite3.OperationalError:
            # Safe bounded title/tags fallback if memory_notes_fts is unavailable
            top_terms = keywords[:4]
            fb_clauses = [
                "(LOWER(COALESCE(title, '')) LIKE ? OR LOWER(COALESCE(tags, '')) LIKE ?)"
                for _ in top_terms
            ]
            fb_params: list[Any] = []
            if tier_filter is not None:
                fb_params.append(tier_filter)
            for kw in top_terms:
                pat = f"%{kw}%"
                fb_params.extend([pat, pat])
            fb_ws = ""
            if workspace:
                fb_ws = " AND COALESCE(workspace, 'default') = ?"
                fb_params.append(workspace)
            fb_params.append(fetch_limit)
            try:
                rows = active_con.execute(
                    f"""
                    SELECT id, title, content, tags, updated, workspace, 0.0 AS rank
                    FROM memory_notes
                    WHERE COALESCE(status, 'active') = 'active'{tier_clause_plain}
                      AND ({' OR '.join(fb_clauses)}){fb_ws}
                    ORDER BY updated DESC
                    LIMIT ?
                    """,
                    fb_params,
                ).fetchall()
            except sqlite3.OperationalError:
                return []

        hits: list[NoteHit] = []
        for row in rows:
            title = str(row[1] or "")
            content = str(row[2] or "")
            tags = str(row[3] or "")
            bm25_raw = float(row[6]) if len(row) > 6 and row[6] is not None else 0.0
            base_score = max(0.0, -bm25_raw)
            score = round(
                base_score
                + _keyword_overlap_score(title, keywords, weight=2.5)
                + _keyword_overlap_score(tags, keywords, weight=1.5)
                + _keyword_overlap_score(content, keywords, weight=1.0),
                4,
            )
            if score <= 0.0:
                continue

            hits.append(
                NoteHit(
                    note_id=int(row[0]),
                    title=title,
                    tags=tags,
                    updated=str(row[4] or ""),
                    workspace=str(row[5] or ""),
                    snippet=_extract_window(content, keywords, max_chars=180),
                    score=score,
                )
            )

        hits.sort(key=lambda h: (h.score, h.updated), reverse=True)
        return hits

    def _search_notes(
        self,
        keywords: list[str],
        workspace: str,
        top_k: int,
        con: sqlite3.Connection | None = None,
    ) -> list[NoteHit]:
        active_con = con if con is not None else self._con
        if active_con is None or not keywords:
            return []

        fts_query = _build_fts_query(keywords)
        if not fts_query:
            return []

        fetch_limit = max(top_k * 8, 24)
        if not self._has_memory_tier_column(active_con):
            return self._query_notes_for_tier(
                active_con, keywords, fts_query, workspace, fetch_limit, tier_filter=None
            )[:top_k]

        active_hits = self._query_notes_for_tier(
            active_con, keywords, fts_query, workspace, fetch_limit, tier_filter="active"
        )[:top_k]
        if len(active_hits) >= top_k:
            return active_hits

        seen_ids = {h.note_id for h in active_hits}
        archived_hits = [
            h
            for h in self._query_notes_for_tier(
                active_con, keywords, fts_query, workspace, fetch_limit, tier_filter="l3_archived"
            )
            if h.note_id not in seen_ids
        ]
        return (active_hits + archived_hits)[:top_k]

    def _detect_note_conflict(self, draft_text: str, note_title: str, note_snippet: str) -> bool:
        """Check whether the user's draft contradicts an active/locked memory note."""
        if not draft_text or len(draft_text.strip()) < 12:
            return False
        try:
            from .memory_guard import PolarityAnalyzer
            existing = f"{note_title or ''}. {note_snippet or ''}".strip()
            res = PolarityAnalyzer().analyze(existing, draft_text)
            return bool(res and (getattr(res, "is_supersession", False) or float(getattr(res, "score", 0.0)) >= 0.65))
        except Exception:
            return False

    def _build_whisper_cards(
        self,
        draft_text: str,
        note_hits: list[dict[str, Any]],
        canvas_hits: list[dict[str, Any]],
        chat_hits: list[dict[str, Any]],
        max_cards: int = 3,
    ) -> tuple[list[dict[str, Any]], bool]:
        """Build up to 3 high-signal cards (Memory Note / Canvas / Chat) for the composer-docked tray."""
        cards: list[dict[str, Any]] = []
        has_conflict = False

        for n in note_hits[:2]:
            title = (n.get("title") or "Memory Note").strip()
            snip = _clean_snippet(_MARKUP_STRIP_RE.sub("", n.get("snippet") or ""), max_chars=150)
            tags = (n.get("tags") or "").strip()
            conflict = self._detect_note_conflict(draft_text, title, snip)
            if conflict:
                has_conflict = True
            cards.append({
                "kind": "rule",
                "badge": "Conflict" if conflict else "Memory Note",
                "meta": "Contradicts Rule" if conflict else (tags[:24] if tags else "Active Decision"),
                "title": title,
                "snippet": snip,
                "insert_inline": f"{title} ({snip})" if snip else title,
                "insert_block": f"[Decision — {title}]: {snip}",
                "conflict": conflict,
                "locked": bool(n.get("locked")),
            })
            if len(cards) >= max_cards:
                return cards, has_conflict

        for cv in canvas_hits[:2]:
            if len(cards) >= max_cards:
                break
            title = (cv.get("title") or "Untitled Canvas").strip()
            ctype = (cv.get("canvas_type") or "Canvas").strip()
            snip = _clean_snippet(_MARKUP_STRIP_RE.sub("", clean_display_snippet(cv.get("snippet") or "")), max_chars=150)
            cards.append({
                "kind": "canvas",
                "badge": "Canvas",
                "meta": ctype[:24],
                "title": title,
                "snippet": snip,
                "insert_inline": f"{title}: {snip[:110]}" if snip else title,
                "insert_block": f"[Canvas — {title} ({ctype})]: {snip}",
                "conflict": False,
                "locked": False,
            })

        for ch in chat_hits:
            if len(cards) >= max_cards:
                break
            title = sanitize_title((ch.get("title") or "Past Chat").strip())
            src = str(ch.get("source") or "chat").capitalize()
            upd = str(ch.get("updated") or "")[:10]
            meta = f"{src} · {upd}" if upd else src
            raw_snip = _MARKUP_STRIP_RE.sub("", clean_display_snippet(ch.get("snippet") or ""))
            snip = _clean_snippet(raw_snip, max_chars=180)
            # Skip braindead cards whose snippet is just the title echoed back
            if _norm_dedup_key(snip) == _norm_dedup_key(title) or len(snip) < 20:
                continue
            cards.append({
                "kind": "chat",
                "badge": "Chat",
                "meta": meta,
                "title": title,
                "snippet": snip,
                "insert_inline": f"{title}: {snip[:140]}",
                "insert_block": f"[Prior Context — {title} ({meta})]\n{ _clean_snippet(raw_snip, max_chars=380) }",
                "conflict": False,
                "locked": False,
            })

        return cards[:max_cards], has_conflict

    def _resolve_concept_excerpt(self, active_con: sqlite3.Connection, label: str, max_chars: int = 240) -> str:
        """Pull a real 1-2 sentence definition/excerpt for a concept from canvases or chunks."""
        clean_lbl = re.sub(r"\.(?:md|txt|json|py|js|ts)$", "", (label or "").strip(), flags=re.IGNORECASE)
        tokens = [t for t in re.findall(r"[A-Za-z0-9_]{2,}", clean_lbl) if t.lower() not in _STOPWORDS][:3]
        if not tokens:
            return ""
        fts_q = " AND ".join(f'"{t}"*' if len(t) >= 3 else f'"{t}"' for t in tokens)
        # 1. Try canvases_fts first (cleanest definitions/specs)
        try:
            row = active_con.execute(
                """
                SELECT substr(cv.content, 1, 1600)
                FROM canvases_fts
                JOIN canvases cv ON cv.rowid = canvases_fts.rowid
                WHERE canvases_fts MATCH ? AND length(TRIM(COALESCE(cv.content, ''))) >= 50
                ORDER BY bm25(canvases_fts) ASC
                LIMIT 1
                """,
                (fts_q,),
            ).fetchone()
            if row and row[0]:
                cleaned = clean_display_snippet(str(row[0]))
                if len(cleaned) >= 25:
                    return _extract_window(_MARKUP_STRIP_RE.sub("", cleaned), [t.lower() for t in tokens], max_chars=max_chars)
        except sqlite3.OperationalError:
            pass
        # 2. Try chunks_fts (prefer substantive [assistant] prose)
        try:
            row = active_con.execute(
                """
                SELECT ch.id, ch.text
                FROM chunks_fts
                JOIN chunks ch ON ch.rowid = chunks_fts.rowid
                WHERE chunks_fts MATCH ?
                ORDER BY bm25(chunks_fts) ASC
                LIMIT 1
                """,
                (fts_q,),
            ).fetchone()
            if row:
                raw_t = decompress_text(row[1])
                if not raw_t:
                    raw_t = reconstruct_chunks(active_con, [int(row[0])]).get(int(row[0]), "")
                if raw_t:
                    snip, _ = _extract_assistant_focus(raw_t, [t.lower() for t in tokens], max_chars=max_chars)
                    if len(snip) >= 25:
                        return _MARKUP_STRIP_RE.sub("", snip)
        except sqlite3.OperationalError:
            pass
        return ""

    def autocomplete_concepts(
        self,
        prefix: str,
        *,
        top_k: int = 6,
        exclude_url: str = "",
        workspace: str | None = None,
        con: sqlite3.Connection | None = None,
    ) -> dict[str, Any]:
        """IDE-style fast symbol & concept autocomplete with real definitions, topic clusters, and global dedup."""
        t0 = time.perf_counter()
        active_con = con if con is not None else self._con
        q_raw = (prefix or "").strip()
        if active_con is None or len(q_raw) < 1:
            return {"query": q_raw, "items": [], "has_items": False, "dt_ms": 0.0}

        q_low = q_raw.lower()
        like_prefix = f"{q_low}%"
        like_sub = f"%{q_low}%"
        ws = (workspace or "").strip()
        norm_excl = normalize_url(exclude_url)
        items: list[dict[str, Any]] = []
        seen_titles: set[str] = set()

        def _claim_title(title: str) -> bool:
            key = _norm_dedup_key(title)
            if not key or key in seen_titles:
                return False
            seen_titles.add(key)
            return True

        # 1. Active / Locked Memory Notes (highest priority: user decisions & rules)
        try:
            ws_sql = " AND COALESCE(workspace, 'default') = ?" if ws else ""
            params_n: list[Any] = [like_sub, like_sub, like_sub, like_sub]
            if ws:
                params_n.append(ws)
            rows_n = active_con.execute(
                f"""
                SELECT id, title, content, tags, COALESCE(entity_key, ''), COALESCE(omega_tier, 3),
                       COALESCE(memory_tier, 'active')
                FROM memory_notes
                WHERE COALESCE(status, 'active') = 'active'
                  AND (LOWER(title) LIKE ? OR LOWER(COALESCE(entity_key, '')) LIKE ?
                       OR LOWER(COALESCE(tags, '')) LIKE ? OR LOWER(content) LIKE ?){ws_sql}
                ORDER BY CASE WHEN COALESCE(memory_tier, 'active') = 'active' THEN 0 ELSE 1 END,
                         COALESCE(omega_tier, 3) ASC, updated DESC
                LIMIT 8
                """,
                params_n,
            ).fetchall()
        except sqlite3.OperationalError:
            try:
                rows_n = active_con.execute(
                    """
                    SELECT id, title, content, tags, '', 3, 'active'
                    FROM memory_notes
                    WHERE COALESCE(status, 'active') = 'active'
                      AND (LOWER(title) LIKE ? OR LOWER(COALESCE(tags, '')) LIKE ? OR LOWER(content) LIKE ?)
                    ORDER BY updated DESC LIMIT 8
                    """,
                    (like_sub, like_sub, like_sub),
                ).fetchall()
            except sqlite3.OperationalError:
                rows_n = []

        for r in rows_n:
            title = str(r[1] or "").strip()
            raw_content = _MARKUP_STRIP_RE.sub("", str(r[2] or "")).strip()
            snip = _clean_snippet(raw_content, max_chars=165)
            full_block = _clean_snippet(raw_content, max_chars=440)
            tags = str(r[3] or "").strip()
            omega = int(r[5]) if r[5] is not None else 3
            if not title or not _claim_title(title):
                continue
            sc = 13.0 if title.lower().startswith(q_low) else (10.5 if q_low in title.lower() else 7.2)
            if omega <= 1:
                sc += 2.0
            items.append({
                "kind": "rule",
                "badge": "Locked Rule" if omega == 0 else "Memory Note",
                "meta": tags[:24] if tags else ("Core Invariant" if omega == 0 else "Active Decision"),
                "title": title,
                "snippet": snip,
                "insert_inline": f"{title}: {snip[:120]}" if snip else title,
                "insert_block": f"[Decision — {title}]\n{full_block}",
                "score": round(sc, 3),
                "locked": omega == 0,
                "conflict": False,
            })

        # 2. Acronyms & Term Aliases (term_aliases)
        try:
            rows_a = active_con.execute(
                """
                SELECT acronym, expansion FROM term_aliases
                WHERE LOWER(acronym) LIKE ? OR LOWER(expansion) LIKE ?
                ORDER BY CASE WHEN LOWER(acronym) LIKE ? THEN 0 ELSE 1 END, length(acronym) ASC
                LIMIT 6
                """,
                (like_sub, like_sub, like_prefix),
            ).fetchall()
        except sqlite3.OperationalError:
            rows_a = []
        for r in rows_a:
            acr = str(r[0] or "").strip()
            exp = str(r[1] or "").strip()
            if not acr or not _claim_title(acr):
                continue
            sc = 12.0 if acr.lower().startswith(q_low) else 8.2
            items.append({
                "kind": "concept",
                "badge": "Concept",
                "meta": "Definition / Acronym",
                "title": acr,
                "snippet": exp,
                "insert_inline": f"{acr} ({exp})" if exp else acr,
                "insert_block": f"[Concept — {acr}]: {exp}",
                "score": round(sc, 3),
                "locked": False,
                "conflict": False,
            })

        # 3. Indexed Topics (from topics table + real chat titles/count)
        try:
            rows_t = active_con.execute(
                """
                SELECT t.id, t.name, COUNT(c.id) AS n_chats, MAX(c.updated) AS latest
                FROM topics t
                LEFT JOIN chats c ON c.topic_id = t.id
                WHERE LOWER(t.name) LIKE ?
                GROUP BY t.id
                ORDER BY CASE WHEN LOWER(t.name) LIKE ? THEN 0 ELSE 1 END, n_chats DESC
                LIMIT 5
                """,
                (like_sub, like_prefix),
            ).fetchall()
        except sqlite3.OperationalError:
            rows_t = []
        for r in rows_t:
            tid, tname, n_chats, latest = r[0], str(r[1] or "").strip(), int(r[2] or 0), str(r[3] or "")[:10]
            if not tname or not _claim_title(tname):
                continue
            recent_titles: list[str] = []
            try:
                sub_rows = active_con.execute(
                    "SELECT title FROM chats WHERE topic_id = ? AND title IS NOT NULL ORDER BY updated DESC LIMIT 3",
                    (tid,),
                ).fetchall()
                recent_titles = [sanitize_title(str(sr[0] or "")) for sr in sub_rows if sr[0]]
            except sqlite3.OperationalError:
                pass
            summary = " · ".join(t for t in recent_titles if t)[:165] or f"Topic cluster with {n_chats} chats."
            sc = (11.2 if tname.lower().startswith(q_low) else 8.8) + min(1.5, math.log1p(n_chats) * 0.35)
            items.append({
                "kind": "concept",
                "badge": "Topic",
                "meta": f"{n_chats} chats" + (f" · {latest}" if latest else ""),
                "title": tname,
                "snippet": summary,
                "insert_inline": f"{tname} ({summary[:110]})",
                "insert_block": f"[Topic Cluster — {tname} ({n_chats} chats)]\nKey threads: {summary}",
                "score": round(sc, 3),
                "locked": False,
                "conflict": False,
            })

        # 4. Canvases & Specs (BEFORE kg_nodes so real canvas content wins over bare KG canvas pointers!)
        try:
            ws_cv = " AND COALESCE(workspace, 'default') = ?" if ws else ""
            params_cv: list[Any] = [like_sub, like_prefix]
            if ws:
                params_cv.insert(1, ws)
            rows_cv = active_con.execute(
                f"""
                SELECT id, title, type, substr(content, 1, 1800), updated
                FROM canvases
                WHERE LOWER(COALESCE(title, '')) LIKE ?
                  AND length(TRIM(COALESCE(content, ''))) >= 40{ws_cv}
                ORDER BY CASE WHEN LOWER(title) LIKE ? THEN 0 ELSE 1 END, updated DESC
                LIMIT 8
                """,
                params_cv,
            ).fetchall()
        except sqlite3.OperationalError:
            rows_cv = []
        for r in rows_cv:
            title = sanitize_title(str(r[1] or "").strip())
            ctype = str(r[2] or "canvas").strip()
            raw_cv = str(r[3] or "").strip()
            lines = raw_cv.splitlines()
            if lines and lines[0].lstrip("# ").strip().lower() == title.lower():
                raw_cv = "\n".join(lines[1:]).strip()
            cleaned_cv = _MARKUP_STRIP_RE.sub("", clean_display_snippet(raw_cv))
            snip = _clean_snippet(cleaned_cv, max_chars=165)
            full_block = _clean_snippet(cleaned_cv, max_chars=440)
            if not title or len(snip) < 20 or not _claim_title(title):
                continue
            sc = 10.6 if title.lower().startswith(q_low) else 8.4
            if _META_INDEX_TITLE_RE.search(title) and q_low not in ("index", "list"):
                sc *= 0.4
            items.append({
                "kind": "canvas",
                "badge": "Canvas",
                "meta": ctype[:24],
                "title": title,
                "snippet": snip,
                "insert_inline": f"{title}: {snip[:120]}",
                "insert_block": f"[Canvas — {title} ({ctype})]\n{full_block}",
                "score": round(sc, 3),
                "locked": False,
                "conflict": False,
            })

        # 5. Knowledge Graph Named Entities (ONLY if we can resolve a real definition/excerpt — ZERO boilerplate!)
        try:
            rows_kg = active_con.execute(
                """
                SELECT n.id, n.label, n.node_type,
                       (SELECT COUNT(*) FROM kg_edges e1 WHERE e1.src_id = n.id)
                     + (SELECT COUNT(*) FROM kg_edges e2 WHERE e2.dst_id = n.id) AS deg
                FROM kg_nodes n
                WHERE n.node_type NOT IN ('chat', 'canvas')
                  AND (LOWER(n.label) LIKE ? OR LOWER(COALESCE(n.ref_id, '')) LIKE ?)
                ORDER BY CASE WHEN LOWER(n.label) LIKE ? THEN 0 ELSE 1 END, deg DESC
                LIMIT 6
                """,
                (like_sub, like_sub, like_prefix),
            ).fetchall()
        except sqlite3.OperationalError:
            rows_kg = []
        for r in rows_kg:
            lbl = str(r[1] or r[0] or "").strip()
            ntype = str(r[2] or "entity").strip()
            deg = int(r[3] or 0)
            if not lbl or len(lbl) < 2 or not _claim_title(lbl):
                continue
            is_file_symbol = (
                ntype == "symbol"
                or bool(re.search(r"\.(?:md|txt|py|js|ts|tsx|jsx|json|yaml|yml|html|css)$", lbl, re.IGNORECASE))
            )
            excerpt = self._resolve_concept_excerpt(active_con, lbl, max_chars=260)
            if not excerpt:
                # Skip hollow filename/symbol nodes with zero extractable context
                if is_file_symbol:
                    continue
                sc = (5.4 if lbl.lower().startswith(q_low) else 4.2) + min(1.0, math.log1p(deg) * 0.25)
                items.append({
                    "kind": "concept",
                    "badge": "Concept",
                    "meta": f"{ntype} · {deg} links" if deg > 0 else ntype,
                    "title": lbl,
                    "snippet": f"Referenced in {deg} graph links." if deg > 0 else "Named concept in your archive.",
                    "insert_inline": lbl,
                    "insert_block": f"[Concept — {lbl}]",
                    "score": round(sc, 3),
                    "locked": False,
                    "conflict": False,
                })
                continue
            sc = (9.4 if lbl.lower().startswith(q_low) else 7.2) + min(1.5, math.log1p(deg) * 0.3)
            items.append({
                "kind": "concept",
                "badge": "Concept",
                "meta": f"{ntype} · {deg} links" if deg > 0 else ntype,
                "title": lbl,
                "snippet": _clean_snippet(excerpt, max_chars=165),
                "insert_inline": f"{lbl}: {_clean_snippet(excerpt, max_chars=120)}",
                "insert_block": f"[Concept — {lbl}]\n{excerpt}",
                "score": round(sc, 3),
                "locked": False,
                "conflict": False,
            })

        # 6. Past Chats (Title match with REAL substantive excerpt from first/matching chunk)
        try:
            ws_ch = " AND COALESCE(workspace, 'default') = ?" if ws else ""
            params_ch: list[Any] = [like_sub, like_prefix]
            if ws:
                params_ch.insert(1, ws)
            rows_ch = active_con.execute(
                f"""
                SELECT id, title, source, updated, url, n_msgs
                FROM chats
                WHERE LOWER(COALESCE(title, '')) LIKE ?{ws_ch}
                ORDER BY CASE WHEN LOWER(title) LIKE ? THEN 0 ELSE 1 END, updated DESC
                LIMIT 5
                """,
                params_ch,
            ).fetchall()
        except sqlite3.OperationalError:
            rows_ch = []
        for r in rows_ch:
            cid = str(r[0] or "")
            url = str(r[4] or "")
            if norm_excl and url and normalize_url(url) == norm_excl:
                continue
            title = sanitize_title(str(r[1] or "").strip())
            src = str(r[2] or "chat").capitalize()
            upd = str(r[3] or "")[:10]
            n_msgs = int(r[5] or 0)
            if not title or not _claim_title(title):
                continue
            excerpt = ""
            try:
                c_row = active_con.execute(
                    "SELECT id, text FROM chunks WHERE chat_id = ? ORDER BY idx ASC LIMIT 1",
                    (cid,),
                ).fetchone()
                if c_row:
                    raw_ct = decompress_text(c_row[1])
                    if not raw_ct:
                        raw_ct = reconstruct_chunks(active_con, [int(c_row[0])]).get(int(c_row[0]), "")
                    if raw_ct:
                        excerpt, _ = _extract_assistant_focus(raw_ct, [q_low], max_chars=260)
                        excerpt = _MARKUP_STRIP_RE.sub("", excerpt)
            except sqlite3.OperationalError:
                pass
            snip = _clean_snippet(excerpt, max_chars=165) if len(excerpt) >= 20 else f"{n_msgs} messages in {src}"
            sc = 8.4 if title.lower().startswith(q_low) else 6.2
            meta = f"{src} · {upd}" if upd else src
            items.append({
                "kind": "chat",
                "badge": "Chat",
                "meta": meta,
                "title": title,
                "snippet": snip,
                "insert_inline": f"{title}: {snip[:120]}" if len(excerpt) >= 20 else title,
                "insert_block": f"[Prior Chat — {title} ({meta})]\n{excerpt or snip}",
                "score": round(sc, 3),
                "locked": False,
                "conflict": False,
            })

        items.sort(key=lambda x: x["score"], reverse=True)
        top_items = items[: max(1, min(12, int(top_k or 6)))]
        dt_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return {
            "query": q_raw,
            "items": top_items,
            "has_items": bool(top_items),
            "dt_ms": dt_ms,
        }

    def build_concept_dossier(
        self,
        query: str,
        *,
        exclude_url: str = "",
        max_chats: int = 6,
        max_canvases: int = 3,
        max_chars: int = 5200,
        workspace: str | None = None,
        con: sqlite3.Connection | None = None,
    ) -> dict[str, Any]:
        """Build a full, chronological Concept Dossier (notes, canvases, origin & evolution across chats).

        Designed for `[[concept` pulls: instead of pasting a 1-sentence fragment, gives the AI
        all related decisions, canvases/specs, and how the concept originated and evolved across chats.
        """
        t0 = time.perf_counter()
        active_con = con if con is not None else self._con
        q_raw = (query or "").strip()
        if active_con is None or len(q_raw) < 2:
            return {
                "query": q_raw,
                "dossier": "",
                "has_content": False,
                "counts": {"notes": 0, "canvases": 0, "chats": 0, "topics": 0},
                "dt_ms": 0.0,
            }

        ws = (workspace or "").strip()
        norm_excl = normalize_url(exclude_url)
        q_low = q_raw.lower()
        like_sub = f"%{q_low}%"
        # Keep ALL meaningful words from the explicit concept query (even words like "chat" if the user typed "[[chat context")
        raw_terms = [t.strip("'-_") for t in _TOKEN_RE.findall(q_low) if len(t.strip("'-_")) >= 2]
        # Only strip ultra-basic English function words for explicit [[ queries
        basic_sw = {"a", "an", "the", "of", "in", "on", "to", "for", "and", "or", "is", "are", "was", "with", "by", "at", "from"}
        terms = [t for t in raw_terms if t not in basic_sw] or raw_terms
        fts_and = _build_fts_and_query(terms, max_terms=4)
        fts_or = _build_fts_query(terms)

        # 1. Pinned / Active Memory Notes
        notes_out: list[dict[str, Any]] = []
        try:
            ws_n = " AND COALESCE(workspace, 'default') = ?" if ws else ""
            pn: list[Any] = [like_sub, like_sub, like_sub]
            if ws:
                pn.append(ws)
            rows_n = active_con.execute(
                f"""
                SELECT id, title, content, tags, updated
                FROM memory_notes
                WHERE COALESCE(status, 'active') = 'active'
                  AND (LOWER(title) LIKE ? OR LOWER(COALESCE(tags, '')) LIKE ? OR LOWER(content) LIKE ?){ws_n}
                ORDER BY updated DESC
                LIMIT 4
                """,
                pn,
            ).fetchall()
            for r in rows_n:
                title = str(r[1] or "").strip()
                body = _clean_snippet(_MARKUP_STRIP_RE.sub("", str(r[2] or "")), max_chars=480)
                if title and body:
                    notes_out.append({"id": r[0], "title": title, "tags": str(r[3] or ""), "body": body})
        except sqlite3.OperationalError:
            pass

        # 2. Related Topic Clusters
        topics_out: list[dict[str, Any]] = []
        try:
            rows_t = active_con.execute(
                """
                SELECT t.id, t.name, COUNT(c.id) AS n_chats
                FROM topics t
                LEFT JOIN chats c ON c.topic_id = t.id
                WHERE LOWER(t.name) LIKE ?
                GROUP BY t.id
                ORDER BY n_chats DESC
                LIMIT 3
                """,
                (like_sub,),
            ).fetchall()
            for r in rows_t:
                topics_out.append({"id": r[0], "name": str(r[1] or ""), "n_chats": int(r[2] or 0)})
        except sqlite3.OperationalError:
            pass

        # 3. Related Canvases & Specs (FTS AND first, then title LIKE, then FTS OR)
        canvases_out: list[dict[str, Any]] = []
        seen_cv_ids: set[str] = set()
        ws_cv = " AND COALESCE(cv.workspace, 'default') = ?" if ws else ""

        def _add_canvas_rows(rows: list[Any]) -> None:
            for r in rows:
                if len(canvases_out) >= max_canvases:
                    break
                cv_id = str(r[0] or "")
                if not cv_id or cv_id in seen_cv_ids:
                    continue
                chat_url = str(r[5] or "")
                if norm_excl and chat_url and normalize_url(chat_url) == norm_excl:
                    continue
                title = sanitize_title(str(r[1] or "").strip())
                if _META_INDEX_TITLE_RE.search(title) and q_low not in ("index", "list"):
                    continue
                raw_c = str(r[2] or "").strip()
                lines = raw_c.splitlines()
                if lines and lines[0].lstrip("# ").strip().lower() == title.lower():
                    raw_c = "\n".join(lines[1:]).strip()
                cleaned = _MARKUP_STRIP_RE.sub("", clean_display_snippet(raw_c))
                excerpt = _extract_window(cleaned, terms, max_chars=750) if len(cleaned) > 750 else _clean_snippet(cleaned, max_chars=750)
                if len(excerpt) < 30:
                    continue
                seen_cv_ids.add(cv_id)
                canvases_out.append({
                    "id": cv_id,
                    "title": title,
                    "type": str(r[3] or "canvas"),
                    "updated": str(r[4] or "")[:10],
                    "excerpt": excerpt,
                })

        for fq in ([fts_and] if fts_and else []) + ([fts_or] if fts_or and fts_or != fts_and else []):
            if len(canvases_out) >= max_canvases:
                break
            try:
                pc: list[Any] = [fq]
                if ws:
                    pc.append(ws)
                pc.append(max_canvases * 4)
                c_rows = active_con.execute(
                    f"""
                    SELECT cv.id, cv.title, substr(cv.content, 1, 4500), cv.type, cv.updated, c.url
                    FROM canvases_fts
                    JOIN canvases cv ON cv.rowid = canvases_fts.rowid
                    LEFT JOIN chats c ON c.id = cv.chat_id
                    WHERE canvases_fts MATCH ? AND length(TRIM(COALESCE(cv.content, ''))) >= 60{ws_cv}
                    ORDER BY bm25(canvases_fts) ASC
                    LIMIT ?
                    """,
                    pc,
                ).fetchall()
                _add_canvas_rows(c_rows)
            except sqlite3.OperationalError:
                pass

        if len(canvases_out) < max_canvases:
            try:
                pc2: list[Any] = [like_sub]
                if ws:
                    pc2.append(ws)
                pc2.append(max_canvases * 3)
                c_rows2 = active_con.execute(
                    f"""
                    SELECT cv.id, cv.title, substr(cv.content, 1, 4500), cv.type, cv.updated, c.url
                    FROM canvases cv
                    LEFT JOIN chats c ON c.id = cv.chat_id
                    WHERE LOWER(COALESCE(cv.title, '')) LIKE ? AND length(TRIM(COALESCE(cv.content, ''))) >= 60{ws_cv}
                    ORDER BY cv.updated DESC
                    LIMIT ?
                    """,
                    pc2,
                ).fetchall()
                _add_canvas_rows(c_rows2)
            except sqlite3.OperationalError:
                pass

        # 4. Chronological Chats & Evolution ("how it was made" — earliest origin + top substantive threads)
        chat_candidates: dict[str, dict[str, Any]] = {}
        ws_ch = " AND COALESCE(c.workspace, 'default') = ?" if ws else ""

        def _ingest_chat_rows(rows: list[Any], score_bonus: float = 0.0) -> None:
            empty_cids = []
            for r in rows:
                if len(r) > 9 and r[9] is not None and not decompress_text(r[7]):
                    empty_cids.append(int(r[9]))
            recon_m: dict[int, str] = {}
            if empty_cids:
                try:
                    recon_m = reconstruct_chunks(active_con, empty_cids)
                except Exception:
                    recon_m = {}
            for r in rows:
                cid = str(r[0] or "")
                if not cid:
                    continue
                url = str(r[3] or "")
                if norm_excl and url and normalize_url(url) == norm_excl:
                    continue
                title = sanitize_title(str(r[1] or "").strip())
                src = str(r[2] or "chat").capitalize()
                started = str(r[4] or "")[:10]
                updated = str(r[5] or "")[:10]
                n_msgs = int(r[6] or 0)
                dec_ct = decompress_text(r[7])
                if not dec_ct and len(r) > 9 and r[9] is not None:
                    dec_ct = recon_m.get(int(r[9]), "")
                chunk_text = dec_ct[:3200]
                bm25_val = float(r[8]) if len(r) > 8 and r[8] is not None else 0.0
                excerpt, _ = _extract_assistant_focus(chunk_text, terms, max_chars=520)
                excerpt = _MARKUP_STRIP_RE.sub("", excerpt).strip()
                sc = max(0.0, -bm25_val) + score_bonus + _keyword_overlap_score(title, terms, weight=2.5)
                if q_low in title.lower():
                    sc += 5.0
                prev = chat_candidates.get(cid)
                if prev is None or sc > prev["score"]:
                    chat_candidates[cid] = {
                        "id": cid,
                        "title": title or "Untitled Chat",
                        "source": src,
                        "started": started or updated,
                        "updated": updated or started,
                        "n_msgs": n_msgs,
                        "excerpt": excerpt,
                        "score": sc,
                    }

        # 4a. Title exact/substring match chats (highest signal — e.g. "Base hegemony construction...")
        try:
            pt: list[Any] = [like_sub]
            if ws:
                pt.append(ws)
            pt.append(max_chats * 3)
            t_rows = active_con.execute(
                f"""
                SELECT c.id, c.title, c.source, c.url, c.started, c.updated, c.n_msgs,
                       COALESCE((SELECT ch.text FROM chunks ch WHERE ch.chat_id = c.id ORDER BY ch.idx ASC LIMIT 1), '') AS txt,
                       0.0 AS rank,
                       (SELECT ch.id FROM chunks ch WHERE ch.chat_id = c.id ORDER BY ch.idx ASC LIMIT 1) AS chunk_id
                FROM chats c
                WHERE LOWER(COALESCE(c.title, '')) LIKE ?{ws_ch}
                ORDER BY c.updated DESC
                LIMIT ?
                """,
                pt,
            ).fetchall()
            _ingest_chat_rows(t_rows, score_bonus=4.0)
        except sqlite3.OperationalError:
            pass

        # 4b. Chunks FTS AND-query (pulls all chats where the full concept is substantively discussed)
        for fq, bonus in ([(fts_and, 2.0)] if fts_and else []) + ([(fts_or, 0.0)] if fts_or and fts_or != fts_and else []):
            if len(chat_candidates) >= max_chats * 2 and bonus == 0.0:
                break
            try:
                pf: list[Any] = [fq]
                if ws:
                    pf.append(ws)
                pf.append(max_chats * 8)
                f_rows = active_con.execute(
                    f"""
                    SELECT chunks_fts.chat_id, c.title, c.source, c.url, c.started, c.updated, c.n_msgs,
                           ch.text, bm25(chunks_fts) AS rank, ch.id AS chunk_id
                    FROM chunks_fts
                    JOIN chunks ch ON ch.rowid = chunks_fts.rowid
                    JOIN chats c ON c.id = chunks_fts.chat_id
                    WHERE chunks_fts MATCH ?{ws_ch}
                    ORDER BY rank ASC
                    LIMIT ?
                    """,
                    pf,
                ).fetchall()
                _ingest_chat_rows(f_rows, score_bonus=bonus)
            except sqlite3.OperationalError:
                pass

        # Select top `max_chats` by relevance, then sort CHRONOLOGICALLY (oldest -> newest) so the AI sees how it was made!
        ranked_chats = sorted(chat_candidates.values(), key=lambda x: x["score"], reverse=True)[:max_chats]
        chronological_chats = sorted(ranked_chats, key=lambda x: (x["started"] or x["updated"] or "9999"))

        if not notes_out and not canvases_out and not chronological_chats:
            dt_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return {
                "query": q_raw,
                "dossier": "",
                "has_content": False,
                "counts": {"notes": 0, "canvases": 0, "chats": 0, "topics": len(topics_out)},
                "dt_ms": dt_ms,
            }

        # Assemble structured, token-budgeted Concept Dossier
        parts: list[str] = [
            f"[Concept Dossier: {q_raw} — {len(chronological_chats)} chats, {len(canvases_out)} canvases, {len(notes_out)} pinned notes]"
        ]
        if topics_out:
            t_str = ", ".join(f"{t['name']} ({t['n_chats']} chats)" for t in topics_out)
            parts.append(f"Related Topics: {t_str}")

        if notes_out:
            parts.append("\n## Pinned Decisions & Notes")
            for n in notes_out:
                tag_s = f" [{n['tags']}]" if n["tags"] else ""
                parts.append(f"- **{n['title']}**{tag_s}: {n['body']}")

        if canvases_out:
            parts.append("\n## Key Canvases & Specs")
            for cv in canvases_out:
                parts.append(f"### {cv['title']} ({cv['type']}, {cv['updated']}, canvas_id={cv['id']})\n{cv['excerpt']}")

        if chronological_chats:
            parts.append("\n## Origin & Evolution Across Chats (Chronological)")
            for idx, ch in enumerate(chronological_chats, start=1):
                date_lbl = ch["started"] or ch["updated"] or "undated"
                header = f"{idx}. [{date_lbl}] {ch['title']} ({ch['source']}, {ch['n_msgs']} msgs, chat_id={ch['id']})"
                if ch["excerpt"]:
                    parts.append(f"{header}\n   {ch['excerpt']}")
                else:
                    parts.append(header)

        parts.append("[/Concept Dossier]")
        dossier_text = "\n".join(parts)
        if len(dossier_text) > max_chars:
            dossier_text = dossier_text[: max_chars - 24].rsplit("\n", 1)[0] + "\n[/Concept Dossier]"

        dt_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return {
            "query": q_raw,
            "dossier": dossier_text,
            "has_content": True,
            "counts": {
                "notes": len(notes_out),
                "canvases": len(canvases_out),
                "chats": len(chronological_chats),
                "topics": len(topics_out),
            },
            "chats": chronological_chats,
            "canvases": canvases_out,
            "notes": notes_out,
            "dt_ms": dt_ms,
        }
