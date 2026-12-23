"""Chat Context v1.8.1 — Smart Chat Continuation & Cross-Session Reflection.

Pure Python 3.10+ stdlib implementation (zero external deps, zero LLM calls).
Lets any AI client run `continue_chat(chat_name)` to:
1. Fuzzy-resolve a chat by name, partial title, chat_id, or URL (with runner-ups).
2. Adaptively sample Beginning, Middle (stratified high-signal keyframes + arc summary),
   and End turns based on total chat length (short / medium / long / mega).
3. Extract the original goal, locked decisions, open loops / pending next steps,
   and linked canvases so the AI immediately gets on the ball.
4. Reflect across other related chat sessions (same topic, shared KG entities, or
   keyword overlap) and newer memory notes, flagging potential updates or conflicts.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from difflib import SequenceMatcher
import json
import math
from pathlib import Path
import re

try:
    from ctx.text_hygiene import (
        clean_bridge_tokens,
        clean_markdown_for_extraction,
        is_chrome_only,
        is_stack_trace_or_log,
        sanitize_title,
        strip_chunk_framing,
        strip_noise_lines,
        strip_ui_chrome,
    )
except ImportError:  # pragma: no cover
    from text_hygiene import (  # type: ignore
        clean_bridge_tokens,
        clean_markdown_for_extraction,
        is_chrome_only,
        is_stack_trace_or_log,
        sanitize_title,
        strip_chunk_framing,
        strip_noise_lines,
        strip_ui_chrome,
    )
import sqlite3
from typing import Any, Sequence

try:
    from ctx.storage_codec import decompress_text
except ImportError:  # pragma: no cover
    from storage_codec import decompress_text  # type: ignore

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
        "what", "when", "where", "which", "while", "who", "will", "with", "would",
        "you", "your", "chat", "continue", "resume", "session",
    }
)

_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9_\-']{1,}")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")
_WHITESPACE_RE = re.compile(r"\s+")

_DECISION_CUES: tuple[tuple[str, re.Pattern[str], float], ...] = (
    ("decision", re.compile(r"\b(?:decided|locked|agreed|confirmed|finalized)\b", re.IGNORECASE), 2.6),
    ("rule", re.compile(r"\b(?:must|never|always|requirement|constraint)\b", re.IGNORECASE), 2.0),
    ("rule_label", re.compile(r"\brule\b", re.IGNORECASE), 1.3),
    ("choice", re.compile(r"\b(?:let's go with|we'll use|keep|avoid|skip)\b", re.IGNORECASE), 1.8),
)

_PIVOT_CUES: tuple[tuple[str, re.Pattern[str], float], ...] = (
    ("pivot", re.compile(r"\b(?:actually|instead|switch(?:ed|ing)? to|pivot|scratch that|wait|changed? my mind|replace|migrated?)\b", re.IGNORECASE), 2.5),
    ("blocker", re.compile(r"\b(?:broken|error|failed|bug|hang(?:s|ing)?|stuck|slow|issue)\b", re.IGNORECASE), 1.7),
)

_MILESTONE_CUES: tuple[tuple[str, re.Pattern[str], float], ...] = (
    ("milestone", re.compile(r"\b(?:shipped|fixed|solved|completed|passed|verified|deployed|built|created)\b", re.IGNORECASE), 2.0),
    ("artifact", re.compile(r"(?:```|\bcanvas\b|\bzip\b|\bpatch\b|\bfile\b|\.[a-z]{2,4}\b)", re.IGNORECASE), 1.4),
)

_OPEN_LOOP_CUES: tuple[re.Pattern[str], ...] = (
    re.compile(r"\?\s*$"),
    re.compile(
        r"\b(?:todo|tbe|tbd|to be evaluated|to be verified|to be tested|to be confirmed|"
        r"to be determined|next step|next steps|still need|remaining|pending|up next|"
        r"follow[- ]?up|blocked on|waiting for|open question|left to do|not yet|"
        r"haven't\b[^.!?]{0,40}\byet|unfinished|want me to|should we)\b",
        re.IGNORECASE,
    ),
)

_PENDING_NEXT_STEP_RE: re.Pattern[str] = re.compile(
    r"\b(?:todo|tbe|tbd|to be evaluated|to be verified|to be tested|to be confirmed|"
    r"to be determined|next step|next steps|still need|remaining|pending|up next|"
    r"follow[- ]?up|blocked on|waiting for|open question|left to do|not yet|"
    r"haven't\b[^.!?]{0,40}\byet|unfinished|want me to|should we|"
    r"need(?:s)? to (?:check|verify|test|fix|investigate|implement|wire|add|update|resolve|finish|prove))\b",
    re.IGNORECASE,
)

_WORKING_OUT_CUES_RE: re.Pattern[str] = re.compile(
    r"\b(?:bug|broken|failing|fails|crash(?:es|ing)?|regression|unproven|unverified|"
    r"unresolved|unfixed|still\s+(?:broken|failing|stuck|hanging)|doesn't work|"
    r"not working|stuck on|need(?:s)?\s+(?:a\s+)?proof|proof\s+(?:is\s+)?(?:incomplete|missing|pending)|"
    r"conjecture|investigate|diagnose|reproduce)\b",
    re.IGNORECASE,
)

_STALE_ASSISTANT_OFFER_RE: re.Pattern[str] = re.compile(
    r"\b(?:want me to|would you like me to|shall i|should i|let me know if you(?:'d| would)? like)\b",
    re.IGNORECASE,
)

_NEGATED_RESOLUTION_RE: re.Pattern[str] = re.compile(
    r"\b(?:not|never|n't|haven't|hasn't|didn't|won't|can't|cannot|still\s+not|yet\s+to\s+be)\s+"
    r"(?:fixed|passed|passing|done|shipped|resolved|solved|verified|completed|merged|closed|proven|proved|confirmed|working)\b"
    r"|\b(?:unfixed|unresolved|unsolved|unverified|unproven|incomplete|"
    r"not\s+yet\s+(?:fixed|done|resolved|verified|shipped|passed|completed))\b",
    re.IGNORECASE,
)

_RESOLUTION_SIGNAL_RE: re.Pattern[str] = re.compile(
    r"\b(?:fixed|passed|passing|done|shipped|resolved|solved|verified|completed|"
    r"merged|closed|proven|proved|works?\s+now|working\s+now|all\s+green)\b",
    re.IGNORECASE,
)

_BLANKET_RESOLUTION_RE: re.Pattern[str] = re.compile(
    r"\b(?:all\s+(?:tests?\s+)?(?:passed|passing|fixed|done|resolved|verified|green|good)|"
    r"everything\s+(?:is\s+)?(?:fixed|done|resolved|working|passed|shipped)|"
    r"that\s+(?:fixed|solved|resolved)\s+it)\b",
    re.IGNORECASE,
)

_STRONG_USER_DIRECTIVE_RE: re.Pattern[str] = re.compile(
    r"\b(?:do not|don't|must not|never|always|must|only edit|only touch|strictly|"
    r"hard rule|invariant|requirement|constraint|settled on|we will use|stick with|"
    r"non-negotiable|locked|decided)\b",
    re.IGNORECASE,
)

_FENCED_CODE_BLOCK_RE: re.Pattern[str] = re.compile(r"```[\s\S]*?(?:```|$)")
_HTML_BLOCK_RE: re.Pattern[str] = re.compile(
    r"<(?:head|style|script|svg)\b[^>]*>[\s\S]*?</(?:head|style|script|svg)>|"
    r"<!--[\s\S]*?-->|<!doctype[^>]*>",
    re.IGNORECASE,
)
_HTML_TAG_INLINE_RE: re.Pattern[str] = re.compile(
    r"</?[a-zA-Z][a-zA-Z0-9:-]*(?:\s+[^<>]{0,300})?>|"
    r"""(?:^|\s)(?:xmlns|charset|viewport|initial-scale|class|style|href|src|onclick|data-[a-z-]+)=["'][^"']*["']""",
    re.IGNORECASE,
)
_TRACEBACK_BLOCK_RE: re.Pattern[str] = re.compile(
    r"Traceback \(most recent call last\):(?:\n(?:\s+.*|\w*(?:Error|Exception):.*))+",
    re.IGNORECASE,
)
_CONSOLE_TRACE_RE: re.Pattern[str] = re.compile(
    r"Traceback \(most recent call last\):|"
    r'File "[^"]+", line \d+|'
    r"\bUncaught\s+\w*(?:Error|Exception)\b|"
    r"(?:^|\s)at\s+[\w.$<>\[\]]+\s*\([^)]+:\d+(?::\d+)?\)|"
    r"\bVM\d+:\d+|chrome-extension://|webpack://|"
    r"Failed to load resource:\s*the server responded|"
    r"(?:TypeError|ReferenceError|SyntaxError|ValueError|KeyError|AttributeError|RuntimeError|ImportError|ModuleNotFoundError|OSError):\s+",
    re.IGNORECASE,
)
_UI_CHROME_STUB_RE: re.Pattern[str] = re.compile(
    r"^(?:"
    r"[A-Za-z0-9_.-]{2,28}\s+(?:Pro|Plus|Ultra|Free|Team|Enterprise|Max|Advanced)|"
    r"(?:you|gemini|chatgpt|claude|assistant|user|model)\s+said:?|"
    r"(?:show|hide)\s+thinking|"
    r"thought\s+for\s+\d+\s*(?:s|sec|secs|seconds|m|min|mins|minutes)?|"
    r"(?:copy|copied!?|copy code|edit|retry|regenerate|share|share & export|listen|"
    r"export to docs|open in canvas|new chat|canvas|drafts|good response|bad response|"
    r"my stuff|gems|library|scheduled|upgrade to .*)"
    r")$",
    re.IGNORECASE,
)
_INLINE_UI_CHROME_RE: re.Pattern[str] = re.compile(
    r"\b[a-z][a-z0-9_.-]*\d[a-z0-9_.-]*\s+(?:pro|plus|ultra|free|team|enterprise)\b|"
    r"\b(?:you|gemini|chatgpt|claude)\s+said\b:?|"
    r"\b(?:show|hide)\s+thinking\b|"
    r"\b(?:export\s+to\s+docs|share\s*&\s*export|copy\s+code|open\s+in\s+canvas)\b|"
    r"\bgoogle\s+account\s*:",
    re.IGNORECASE,
)
_CODE_LINE_START_RE: re.Pattern[str] = re.compile(
    r"^(?:def\s+\w+|async\s+def\s+\w+|class\s+\w+|import\s+\w+|from\s+[\w.]+\s+import\s+|"
    r"function\s+\w*|const\s+\w+\s*=|let\s+\w+\s*=|var\s+\w+\s*=|"
    r"export\s+(?:default\s+)?(?:function|const|class|interface|type)\b|"
    r"return\s+[^\n]{0,120}[;\]})]|throw\s+new\s+|raise\s+\w+|assert\s+|print\s*\(|except\s+\w+|elif\s+|"
    r"(?:if|for|while|switch|catch)\s*\([^)]*\)\s*\{?|"
    r"(?:SELECT|INSERT\s+INTO|UPDATE|DELETE\s+FROM|CREATE\s+TABLE|ALTER\s+TABLE)\b|"
    r"@(?:media|keyframes|import|charset)\b|"
    r"(?:display|position|background(?:-color)?|margin|padding|font-(?:size|family|weight)|border(?:-radius)?|flex(?:-direction)?|grid-template|z-index|opacity|color)\s*:|"
    r"#!/|//\s|/\*|\*/)",
    re.IGNORECASE,
)
_CODE_SYNTAX_RE: re.Pattern[str] = re.compile(
    r"(?:=>\s*\{|===|!==|document\.(?:getElementById|querySelector|createElement|body)|"
    r"window\.(?:addEventListener|location|localStorage)|console\.(?:log|error|warn)\(|"
    r'\{\s*"[\w-]+"\s*:\s*|;\s*\}\s*$|[\w.]+\([^)]*\)\s*\{\s*$)'
)
_DEDUP_NORM_RE: re.Pattern[str] = re.compile(r"[^a-z0-9\s]+")
_TBE_TOKEN_RE: re.Pattern[str] = re.compile(r"[a-z0-9][a-z0-9_\-]{1,}")
_TBE_GENERIC_WORDS: frozenset[str] = frozenset(
    {
        "todo", "tbe", "tbd", "next", "step", "steps", "still", "need", "needs",
        "remaining", "pending", "later", "want", "should", "fixed", "fix", "done",
        "passed", "passing", "shipped", "resolved", "resolve", "solved", "solve",
        "verified", "verify", "completed", "complete", "bug", "bugs", "issue",
        "issues", "error", "errors", "problem", "broken", "failing", "fails",
        "test", "tests", "check", "checking", "working", "works", "work", "now",
        "yet", "please", "thanks", "thank", "good", "great", "looks", "make",
        "sure", "just", "also", "really", "actually", "maybe", "going", "need",
        "want", "know", "think", "look", "see", "get", "got", "run", "running", "keep", "keeping", "will", "let",
    }
)

_UPDATE_CUES: re.Pattern[str] = re.compile(
    r"\b(?:updated|replaced|switched|superseded|deprecated|fixed|dropped|moved from|instead of|no longer|v\d+\.\d+)\b",
    re.IGNORECASE,
)


def _estimate_tokens(text: str) -> int:
    return max(1, math.ceil(len(text) / 4)) if text else 0


def _norm_ws(text: str) -> str:
    return _WHITESPACE_RE.sub(" ", (text or "")).strip()


def _truncate(text: str, max_chars: int, suffix: str = "...") -> str:
    cleaned = (text or "").strip()
    if max_chars <= 0:
        return ""
    if len(cleaned) <= max_chars:
        return cleaned
    if max_chars <= len(suffix):
        return cleaned[:max_chars]
    cut = max_chars - len(suffix)
    cand = cleaned[:cut].rstrip()
    sp = cand.rfind(" ")
    if sp > cut // 2:
        cand = cand[:sp].rstrip()
    return f"{cand}{suffix}"


def _keywords(text: str, max_terms: int = 20) -> list[str]:
    cleaned = [t for t in clean_bridge_tokens(text or "") if t not in _STOPWORDS]
    return [term for term, _ in Counter(cleaned).most_common(max_terms)] if cleaned else []


def _sentences(text: str) -> list[str]:
    if not text:
        return []
    return [_norm_ws(p) for p in _SENTENCE_SPLIT_RE.split(text.strip()) if _norm_ws(p)]


def _strip_code_and_html_blocks(text: str) -> str:
    """Remove UI chrome, chunk framing, fenced code blocks, HTML blocks, and stack-trace lines."""
    if not text:
        return ""
    s = strip_chunk_framing(text)
    s = _FENCED_CODE_BLOCK_RE.sub(" ", s)
    s = _HTML_BLOCK_RE.sub(" ", s)
    s = _TRACEBACK_BLOCK_RE.sub(" ", s)
    s = strip_noise_lines(s)
    return s.strip()


def _is_ui_chrome_or_garbage(text: str) -> bool:
    """Return True if text is UI chrome, a handle+plan badge, a short/single-word stub, or a stack trace."""
    s = _norm_ws(text)
    if not s or len(s) <= 12:
        return True
    if is_chrome_only(s) or is_stack_trace_or_log(s):
        return True
    if _UI_CHROME_STUB_RE.match(s) or _INLINE_UI_CHROME_RE.search(s) or _CONSOLE_TRACE_RE.search(s):
        return True
    words = [w for w in re.findall(r"[A-Za-z][A-Za-z0-9'_-]*", s) if len(w) >= 2]
    if len(words) < 2:
        return True
    return False


def _is_chrome_only_turn(text: str) -> bool:
    """Return True if an entire turn consists solely of UI chrome or handle/thinking stubs."""
    if is_chrome_only(text):
        return True
    cleaned = strip_ui_chrome(strip_chunk_framing(text))
    lines = [_norm_ws(ln) for ln in cleaned.splitlines() if _norm_ws(ln)]
    if not lines:
        return True
    for ln in lines:
        if _UI_CHROME_STUB_RE.match(ln):
            continue
        rem = _INLINE_UI_CHROME_RE.sub(" ", ln)
        rem = _norm_ws(rem)
        if rem and not is_chrome_only(rem) and not _UI_CHROME_STUB_RE.match(rem):
            return False
    return True


def _is_code_or_html_line(raw_text: str, cleaned_text: str = "") -> bool:
    """Return True if a candidate sentence looks like raw code, CSS, JSON, or HTML boilerplate."""
    raw = (raw_text or "").strip()
    s = (cleaned_text or raw).strip()
    if not s:
        return True
    if "```" in raw:
        return True
    if _HTML_TAG_INLINE_RE.search(raw):
        return True
    if _CONSOLE_TRACE_RE.search(raw):
        return True
    if _CODE_LINE_START_RE.match(raw) or _CODE_LINE_START_RE.match(s):
        return True
    if _CODE_SYNTAX_RE.search(raw):
        return True
    if raw.endswith(("{", "}", ");", "};", "&&", "||")):
        return True
    # High structural code symbol density (JSON/code dumps)
    code_syms = sum(raw.count(ch) for ch in r"{}[]();=<>$\|")
    if len(raw) >= 20 and code_syms >= 5 and (code_syms / len(raw)) >= 0.14:
        return True
    alpha = sum(1 for ch in s if ch.isalpha())
    if len(s) >= 24 and (alpha / len(s)) < 0.48:
        return True
    return False


def _has_unnegated_resolution(text: str) -> bool:
    """Return True if text contains a positive (non-negated) resolution signal."""
    if not text:
        return False
    scrubbed = _NEGATED_RESOLUTION_RE.sub(" ", text)
    return bool(_RESOLUTION_SIGNAL_RE.search(scrubbed))


def _tbe_keywords(text: str) -> set[str]:
    """Extract topic-bearing keywords for TBE open-loop resolution matching."""
    out: set[str] = set()
    for tok in _TBE_TOKEN_RE.findall((text or "").lower()):
        tok = tok.strip("-_")
        if not tok or tok in _STOPWORDS or tok in _TBE_GENERIC_WORDS:
            continue
        if len(tok) >= 3 or (len(tok) == 2 and any(ch.isdigit() for ch in tok)):
            out.add(tok)
    return out


def _normalize_for_dedup(text: str) -> str:
    return _WHITESPACE_RE.sub(" ", _DEDUP_NORM_RE.sub(" ", (text or "").lower())).strip()


def _is_near_duplicate(candidate: str, existing: Sequence[str]) -> bool:
    """Return True if candidate is identical or near-identical to any already-selected item."""
    norm_c = _normalize_for_dedup(candidate)
    if not norm_c:
        return True
    toks_c = {t for t in norm_c.split() if t not in _STOPWORDS and len(t) >= 2}
    for prev in existing:
        norm_p = _normalize_for_dedup(prev)
        if not norm_p:
            continue
        if norm_c == norm_p or norm_c[:65] == norm_p[:65]:
            return True
        shorter, longer = (norm_c, norm_p) if len(norm_c) <= len(norm_p) else (norm_p, norm_c)
        if len(shorter) >= 24 and shorter in longer:
            return True
        if toks_c:
            toks_p = {t for t in norm_p.split() if t not in _STOPWORDS and len(t) >= 2}
            if toks_p:
                inter = len(toks_c & toks_p)
                union = len(toks_c | toks_p)
                min_len = min(len(toks_c), len(toks_p))
                if min_len >= 3 and (inter / union >= 0.65 or inter / min_len >= 0.80):
                    return True
        if SequenceMatcher(None, norm_c, norm_p).ratio() >= 0.78:
            return True
    return False


def _rows_to_dicts(cursor: sqlite3.Cursor, rows: Sequence[Any]) -> list[dict[str, Any]]:
    if not cursor.description:
        return []
    cols = [c[0] for c in cursor.description]
    return [dict(r) if isinstance(r, dict) else {c: r[i] for i, c in enumerate(cols)} for r in rows]


def _table_exists(con: sqlite3.Connection, table_name: str) -> bool:
    try:
        from .db import table_exists_any
        return table_exists_any(con, table_name)
    except Exception:
        row = con.execute(
            "SELECT 1 FROM sqlite_master WHERE type IN ('table', 'view') AND name = ?",
            (table_name,),
        ).fetchone()
        return row is not None


def _table_columns(con: sqlite3.Connection, table_name: str) -> set[str]:
    try:
        rows = con.execute(f"PRAGMA table_info({table_name})").fetchall()
        return {r[1] if not isinstance(r, dict) else r["name"] for r in rows}
    except sqlite3.Error:
        return set()


@dataclass
class ChatMatch:
    chat_id: str
    title: str
    source: str
    updated: str
    n_msgs: int
    topic_id: int | None
    url: str
    score: float
    match_reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "chat_id": self.chat_id,
            "title": self.title,
            "source": self.source,
            "updated": self.updated,
            "n_msgs": self.n_msgs,
            "topic_id": self.topic_id,
            "url": self.url,
            "score": round(self.score, 4),
            "match_reason": self.match_reason,
        }


@dataclass
class SampledTurn:
    idx: int
    role: str
    section: str  # "beginning" | "middle_keyframe" | "end"
    text: str
    signal_reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "idx": self.idx,
            "role": self.role,
            "section": self.section,
            "text": self.text,
        }
        if self.signal_reason:
            d["signal_reason"] = self.signal_reason
        return d


@dataclass
class SamplingPlan:
    tier: str  # "short" | "medium" | "long" | "mega"
    total_turns: int
    beginning_count: int
    middle_count: int
    end_count: int
    omitted_middle_turns: int
    turns: list[SampledTurn] = field(default_factory=list)
    middle_arc_summary: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "tier": self.tier,
            "total_turns": self.total_turns,
            "beginning_count": self.beginning_count,
            "middle_count": self.middle_count,
            "end_count": self.end_count,
            "omitted_middle_turns": self.omitted_middle_turns,
            "middle_arc_summary": list(self.middle_arc_summary),
            "turns": [t.to_dict() for t in self.turns],
        }


class ChatResolver:
    """Fuzzy-resolves a user's chat reference (name, partial title, ID, or URL)."""

    def __init__(self, con: sqlite3.Connection) -> None:
        self.con = con
        self._chat_cols = _table_columns(con, "chats")

    def resolve(
        self,
        chat_ref: str,
        workspace: str | None = None,
        max_alternates: int = 3,
    ) -> tuple[ChatMatch | None, list[ChatMatch]]:
        ref = (chat_ref or "").strip()
        if not ref or not _table_exists(self.con, "chats"):
            return None, []

        has_url = "url" in self._chat_cols
        has_ws = "workspace" in self._chat_cols
        url_col = "COALESCE(url, '') AS url" if has_url else "'' AS url"
        where_parts: list[str] = []
        params: list[Any] = []
        if workspace and has_ws:
            where_parts.append("workspace = ?")
            params.append(workspace)
        where_sql = f"WHERE {' AND '.join(where_parts)}" if where_parts else ""

        cur = self.con.execute(
            f"""SELECT id, COALESCE(title, '') AS title, COALESCE(source, '') AS source,
                       COALESCE(updated, started, '') AS updated,
                       COALESCE(n_msgs, 0) AS n_msgs, topic_id, {url_col}
                FROM chats {where_sql}
                ORDER BY COALESCE(updated, started, '') DESC""",
            params,
        )
        rows = _rows_to_dicts(cur, cur.fetchall())
        if not rows:
            return None, []

        ref_low = ref.lower()
        ref_tokens = set(_keywords(ref, max_terms=16))
        total_rows = max(1, len(rows))
        scored: list[ChatMatch] = []

        for rank_idx, row in enumerate(rows):
            cid = str(row["id"])
            title = str(row["title"] or "")
            title_low = title.lower()
            url = str(row["url"] or "")
            recency_bonus = 0.04 * (1.0 - (rank_idx / total_rows))

            score = 0.0
            reason = ""

            if cid.lower() == ref_low or (url and url.lower() == ref_low):
                score = 1.0
                reason = "exact_id_or_url"
            elif title_low and title_low == ref_low:
                score = 0.98 + recency_bonus * 0.25
                reason = "exact_title"
            elif title_low and (ref_low in title_low or title_low in ref_low):
                coverage = min(len(ref_low), len(title_low)) / max(1, max(len(ref_low), len(title_low)))
                score = 0.84 + 0.10 * coverage + recency_bonus
                reason = "title_substring"
            else:
                t_tokens = set(_keywords(title, max_terms=20))
                jaccard = len(ref_tokens & t_tokens) / max(1, len(ref_tokens | t_tokens)) if ref_tokens and t_tokens else 0.0
                overlap = len(ref_tokens & t_tokens) / max(1, len(ref_tokens)) if ref_tokens else 0.0
                seq = SequenceMatcher(None, ref_low, title_low).ratio() if title_low else 0.0
                blended = 0.50 * overlap + 0.20 * jaccard + 0.30 * seq
                if blended >= 0.32:
                    score = min(0.83, blended) + recency_bonus
                    reason = "fuzzy_title"

            if score > 0:
                scored.append(
                    ChatMatch(
                        chat_id=cid,
                        title=title or cid,
                        source=str(row["source"]),
                        updated=str(row["updated"]),
                        n_msgs=int(row["n_msgs"] or 0),
                        topic_id=row["topic_id"],
                        url=url,
                        score=min(1.0, score),
                        match_reason=reason,
                    )
                )

        # Fallback to FTS5 / message content search if title matching found nothing strong
        if not scored or max(m.score for m in scored) < 0.45:
            fts_hits = self._fallback_message_search(ref, rows, workspace=workspace)
            seen_ids = {m.chat_id for m in scored}
            for hit in fts_hits:
                if hit.chat_id not in seen_ids:
                    scored.append(hit)
                    seen_ids.add(hit.chat_id)

        scored.sort(key=lambda m: (m.score, m.updated), reverse=True)
        if not scored:
            return None, []
        return scored[0], scored[1 : 1 + max_alternates]

    def _fallback_message_search(
        self,
        ref: str,
        all_rows: list[dict[str, Any]],
        workspace: str | None = None,
    ) -> list[ChatMatch]:
        tokens = _keywords(ref, max_terms=6)
        if not tokens:
            return []
        by_id = {str(r["id"]): r for r in all_rows}
        matches: list[ChatMatch] = []

        if _table_exists(self.con, "chunks_fts"):
            fts_q = " OR ".join(f'"{t}"' for t in tokens)
            try:
                if workspace:
                    cur = self.con.execute(
                        """SELECT f.chat_id, COUNT(*) AS hit_cnt
                           FROM chunks_fts f
                           JOIN chats c ON c.id = f.chat_id
                           WHERE f.chunks_fts MATCH ? AND c.workspace = ?
                           GROUP BY f.chat_id
                           ORDER BY hit_cnt DESC
                           LIMIT 5""",
                        (fts_q, workspace),
                    )
                else:
                    cur = self.con.execute(
                        """SELECT chat_id, COUNT(*) AS hit_cnt
                           FROM chunks_fts
                           WHERE chunks_fts MATCH ?
                           GROUP BY chat_id
                           ORDER BY hit_cnt DESC
                           LIMIT 5""",
                        (fts_q,),
                    )
                for cid, hit_cnt in cur.fetchall():
                    row = by_id.get(str(cid))
                    if not row:
                        continue
                    sc = min(0.62, 0.38 + 0.04 * min(6, int(hit_cnt)))
                    matches.append(
                        ChatMatch(
                            chat_id=str(cid),
                            title=str(row["title"] or cid),
                            source=str(row["source"]),
                            updated=str(row["updated"]),
                            n_msgs=int(row["n_msgs"] or 0),
                            topic_id=row["topic_id"],
                            url=str(row["url"] or ""),
                            score=sc,
                            match_reason="content_fts_fallback",
                        )
                    )
            except sqlite3.Error:
                pass

        if not matches:
            like_pat = f"%{tokens[0]}%"
            try:
                if workspace:
                    cur = self.con.execute(
                        """SELECT m.chat_id, COUNT(*) AS hit_cnt
                           FROM messages m
                           JOIN chats c ON c.id = m.chat_id
                           WHERE lower(m.text) LIKE ? AND c.workspace = ?
                           GROUP BY m.chat_id
                           ORDER BY hit_cnt DESC
                           LIMIT 5""",
                        (like_pat, workspace),
                    )
                else:
                    cur = self.con.execute(
                        """SELECT chat_id, COUNT(*) AS hit_cnt
                           FROM messages
                           WHERE lower(text) LIKE ?
                           GROUP BY chat_id
                           ORDER BY hit_cnt DESC
                           LIMIT 5""",
                        (like_pat,),
                    )
                for cid, hit_cnt in cur.fetchall():
                    row = by_id.get(str(cid))
                    if not row:
                        continue
                    sc = min(0.55, 0.34 + 0.03 * min(6, int(hit_cnt)))
                    matches.append(
                        ChatMatch(
                            chat_id=str(cid),
                            title=str(row["title"] or cid),
                            source=str(row["source"]),
                            updated=str(row["updated"]),
                            n_msgs=int(row["n_msgs"] or 0),
                            topic_id=row["topic_id"],
                            url=str(row["url"] or ""),
                            score=sc,
                            match_reason="message_like_fallback",
                        )
                    )
            except sqlite3.Error:
                pass

        if not matches and _table_exists(self.con, "messages"):
            try:
                blob_cur = self.con.execute(
                    """SELECT chat_id, text
                       FROM messages
                       WHERE typeof(text) = 'blob'
                       ORDER BY rowid DESC
                       LIMIT 2000"""
                )
                tok_lows = [t.lower() for t in tokens]
                hit_counts: Counter[str] = Counter()
                for cid, raw_blob in blob_cur.fetchall():
                    cid_s = str(cid)
                    if cid_s not in by_id:
                        continue
                    decoded = decompress_text(raw_blob).lower()
                    if decoded and any(tok in decoded for tok in tok_lows):
                        hit_counts[cid_s] += 1
                for cid_s, hit_cnt in hit_counts.most_common(5):
                    row = by_id[cid_s]
                    sc = min(0.55, 0.34 + 0.03 * min(6, int(hit_cnt)))
                    matches.append(
                        ChatMatch(
                            chat_id=cid_s,
                            title=str(row["title"] or cid_s),
                            source=str(row["source"]),
                            updated=str(row["updated"]),
                            n_msgs=int(row["n_msgs"] or 0),
                            topic_id=row["topic_id"],
                            url=str(row["url"] or ""),
                            score=sc,
                            match_reason="message_compressed_fallback",
                        )
                    )
            except sqlite3.Error:
                pass
        return matches


class AdaptiveTurnSampler:
    """Adaptively selects Beginning, Middle (stratified keyframes), and End turns by chat length."""

    def determine_tier(self, total_turns: int) -> tuple[str, int, int, int, int]:
        """Return (tier_name, begin_n, mid_n, end_n, mid_bands)."""
        if total_turns <= 12:
            return ("short", total_turns, 0, 0, 0)
        if total_turns <= 36:
            return ("medium", 3, 4, 6, 2)
        if total_turns <= 100:
            return ("long", 4, 6, 8, 3)
        return ("mega", 4, 8, 10, 4)

    def sample(self, messages: list[dict[str, Any]], token_budget: int = 3500) -> SamplingPlan:
        total = len(messages)
        if total == 0:
            return SamplingPlan(
                tier="short",
                total_turns=0,
                beginning_count=0,
                middle_count=0,
                end_count=0,
                omitted_middle_turns=0,
            )

        tier, beg_n, mid_n, end_n, mid_bands = self.determine_tier(total)
        # Reserve ~75% of token budget for sampled turns (rest for summary, canvases, related sessions)
        turn_char_budget = max(1600, int(token_budget * 4 * 0.72))

        if tier == "short":
            per_turn = max(280, turn_char_budget // max(1, total))
            sampled = [
                SampledTurn(
                    idx=int(m["idx"]) if m.get("idx") is not None else i,
                    role=str(m.get("role") or "unknown"),
                    section="beginning" if i < 2 else ("end" if i >= total - 3 else "middle_keyframe"),
                    text=_truncate(str(m.get("text") or ""), per_turn),
                )
                for i, m in enumerate(messages)
            ]
            return SamplingPlan(
                tier="short",
                total_turns=total,
                beginning_count=min(2, total),
                middle_count=max(0, total - min(2, total) - min(3, max(0, total - 2))),
                end_count=min(3, max(0, total - 2)),
                omitted_middle_turns=0,
                turns=sampled,
                middle_arc_summary=[],
            )

        begin_slice = messages[:beg_n]
        end_start = max(beg_n, total - end_n)
        end_slice = messages[end_start:]
        mid_pool = messages[beg_n:end_start]

        chosen_mid, omitted_mid = self._select_stratified_middle(mid_pool, mid_n, mid_bands)
        arc_summary = self._summarize_middle_arc(mid_pool)

        # Allocate character budgets: End gets 55%, Beginning 25%, Middle 20%
        end_per_turn = max(320, int(turn_char_budget * 0.55) // max(1, len(end_slice)))
        beg_per_turn = max(240, int(turn_char_budget * 0.25) // max(1, len(begin_slice)))
        mid_per_turn = max(200, int(turn_char_budget * 0.20) // max(1, len(chosen_mid)))

        sampled_turns: list[SampledTurn] = []
        for i, m in enumerate(begin_slice):
            sampled_turns.append(
                SampledTurn(
                    idx=int(m["idx"]) if m.get("idx") is not None else i,
                    role=str(m.get("role") or "unknown"),
                    section="beginning",
                    text=_truncate(str(m.get("text") or ""), beg_per_turn),
                )
            )
        for i, (m, reason) in enumerate(chosen_mid):
            sampled_turns.append(
                SampledTurn(
                    idx=int(m["idx"]) if m.get("idx") is not None else i,
                    role=str(m.get("role") or "unknown"),
                    section="middle_keyframe",
                    text=_truncate(str(m.get("text") or ""), mid_per_turn),
                    signal_reason=reason,
                )
            )
        for i, m in enumerate(end_slice):
            sampled_turns.append(
                SampledTurn(
                    idx=int(m["idx"]) if m.get("idx") is not None else i,
                    role=str(m.get("role") or "unknown"),
                    section="end",
                    text=_truncate(str(m.get("text") or ""), end_per_turn),
                )
            )

        return SamplingPlan(
            tier=tier,
            total_turns=total,
            beginning_count=len(begin_slice),
            middle_count=len(chosen_mid),
            end_count=len(end_slice),
            omitted_middle_turns=omitted_mid,
            turns=sampled_turns,
            middle_arc_summary=arc_summary,
        )

    def _score_middle_turn(self, msg: dict[str, Any]) -> tuple[float, str]:
        text = str(msg.get("text") or "")
        role = str(msg.get("role") or "").lower()
        score = 0.4 if role in {"user", "human"} else 0.2
        reasons: list[str] = []

        for label, pat, weight in _DECISION_CUES:
            if pat.search(text):
                score += weight
                reasons.append(label)
        for label, pat, weight in _PIVOT_CUES:
            if pat.search(text):
                score += weight
                reasons.append(label)
        for label, pat, weight in _MILESTONE_CUES:
            if pat.search(text):
                score += weight
                reasons.append(label)

        # Mild bonus for substantive turns (not tiny "ok" / "thanks")
        n_chars = len(text.strip())
        if n_chars >= 120:
            score += min(1.2, math.log10(n_chars) * 0.4)
        elif n_chars < 25:
            score -= 0.8

        dedup_reasons = list(dict.fromkeys(reasons))[:3]
        return score, " + ".join(dedup_reasons) if dedup_reasons else "chronological_anchor"

    def _select_stratified_middle(
        self,
        mid_pool: list[dict[str, Any]],
        target_k: int,
        bands: int,
    ) -> tuple[list[tuple[dict[str, Any], str]], int]:
        if not mid_pool or target_k <= 0:
            return [], len(mid_pool)
        if len(mid_pool) <= target_k:
            return [(m, self._score_middle_turn(m)[1]) for m in mid_pool], 0

        bands = max(1, min(bands, target_k, len(mid_pool)))
        per_band = max(1, target_k // bands)
        remainder = target_k - per_band * bands
        band_size = len(mid_pool) / bands

        selected: list[tuple[int, dict[str, Any], str]] = []
        used_pos: set[int] = set()

        for b in range(bands):
            start = int(round(b * band_size))
            end = int(round((b + 1) * band_size)) if b < bands - 1 else len(mid_pool)
            if start >= end:
                continue
            quota = per_band + (1 if b < remainder else 0)
            scored_band = []
            for pos in range(start, end):
                sc, reason = self._score_middle_turn(mid_pool[pos])
                scored_band.append((sc, pos, mid_pool[pos], reason))
            scored_band.sort(key=lambda x: (x[0], -x[1]), reverse=True)
            for sc, pos, msg, reason in scored_band[:quota]:
                selected.append((pos, msg, reason))
                used_pos.add(pos)

        selected.sort(key=lambda x: x[0])
        chosen = [(m, r) for _, m, r in selected]
        return chosen, max(0, len(mid_pool) - len(chosen))

    def _summarize_middle_arc(self, mid_pool: list[dict[str, Any]], max_bullets: int = 6) -> list[str]:
        if not mid_pool:
            return []
        candidates: list[tuple[float, int, str]] = []
        for pos, m in enumerate(mid_pool):
            text = str(m.get("text") or "")
            for sent in _sentences(text):
                if len(sent) < 25 or len(sent) > 260:
                    continue
                sc = 0.0
                for _, pat, w in _DECISION_CUES:
                    if pat.search(sent):
                        sc += w
                for _, pat, w in _PIVOT_CUES:
                    if pat.search(sent):
                        sc += w
                for _, pat, w in _MILESTONE_CUES:
                    if pat.search(sent):
                        sc += w * 0.8
                if sc >= 2.0:
                    candidates.append((sc, int(m["idx"]) if m.get("idx") is not None else pos, _truncate(sent, 200)))

        candidates.sort(key=lambda x: (x[0], x[1]), reverse=True)
        seen: set[str] = set()
        bullets: list[str] = []
        for _, idx, sent in candidates:
            key = sent.lower()[:70]
            if key in seen:
                continue
            seen.add(key)
            bullets.append(f"[Turn {idx}] {sent}")
            if len(bullets) >= max_bullets:
                break
        return bullets


class CrossSessionReflector:
    """Reflects on other related chat sessions and newer memory notes."""

    def __init__(self, con: sqlite3.Connection) -> None:
        self.con = con
        self._chat_cols = _table_columns(con, "chats")

    def reflect(
        self,
        target: ChatMatch,
        target_keywords: list[str],
        related_limit: int = 4,
        workspace: str | None = None,
    ) -> dict[str, Any]:
        related_chats = self._find_related_chats(target, target_keywords, related_limit, workspace)
        memory_updates = self._find_related_memories(target, target_keywords, workspace)
        return {
            "related_sessions": related_chats,
            "memory_notes": memory_updates,
        }

    def _find_related_chats(
        self,
        target: ChatMatch,
        target_keywords: list[str],
        limit: int,
        workspace: str | None,
    ) -> list[dict[str, Any]]:
        if limit <= 0:
            return []

        has_ws = "workspace" in self._chat_cols
        has_url = "url" in self._chat_cols
        url_col = "COALESCE(url, '') AS url" if has_url else "'' AS url"
        where = ["id != ?"]
        params: list[Any] = [target.chat_id]
        if workspace and has_ws:
            where.append("workspace = ?")
            params.append(workspace)

        cur = self.con.execute(
            f"""SELECT id, COALESCE(title, '') AS title, COALESCE(source, '') AS source,
                       COALESCE(updated, started, '') AS updated,
                       COALESCE(n_msgs, 0) AS n_msgs, topic_id, {url_col}
                FROM chats
                WHERE {' AND '.join(where)}
                ORDER BY COALESCE(updated, started, '') DESC
                LIMIT 200""",
            params,
        )
        candidates = _rows_to_dicts(cur, cur.fetchall())
        if not candidates:
            return []

        # Optional KG shared-entity lookup
        kg_shared: dict[str, list[str]] = {}
        if _table_exists(self.con, "kg_edges") and _table_exists(self.con, "kg_nodes"):
            kg_cols = _table_columns(self.con, "kg_edges")
            chat_col = "provenance_chat_id" if "provenance_chat_id" in kg_cols else ("chat_id" if "chat_id" in kg_cols else None)
            if chat_col:
                try:
                    cur_kg = self.con.execute(
                        f"""SELECT e2.{chat_col}, n.label
                           FROM kg_edges e1
                           JOIN kg_edges e2 ON e1.dst_id = e2.dst_id
                           JOIN kg_nodes n ON n.id = e1.dst_id
                           WHERE e1.{chat_col} = ?
                             AND e2.{chat_col} IS NOT NULL
                             AND e2.{chat_col} != ?
                             AND n.node_type NOT IN ('chat', 'canvas')
                           LIMIT 100""",
                        (target.chat_id, target.chat_id),
                    )
                    for other_cid, label in cur_kg.fetchall():
                        if other_cid and label:
                            kg_shared.setdefault(str(other_cid), [])
                            if str(label) not in kg_shared[str(other_cid)]:
                                kg_shared[str(other_cid)].append(str(label))
                except sqlite3.Error:
                    pass

        # Optional FTS5 content overlap lookup
        fts_hits: dict[str, int] = {}
        if target_keywords and _table_exists(self.con, "chunks_fts"):
            fts_q = " OR ".join(f'"{k}"' for k in target_keywords[:8])
            try:
                cur_fts = self.con.execute(
                    """SELECT chat_id, COUNT(*) AS cnt
                       FROM chunks_fts
                       WHERE chunks_fts MATCH ? AND chat_id != ?
                       GROUP BY chat_id
                       ORDER BY cnt DESC
                       LIMIT 20""",
                    (fts_q, target.chat_id),
                )
                for cid, cnt in cur_fts.fetchall():
                    fts_hits[str(cid)] = int(cnt)
            except sqlite3.Error:
                pass

        kw_set = set(target_keywords[:16])
        scored: list[tuple[float, dict[str, Any], list[str]]] = []

        for row in candidates:
            cid = str(row["id"])
            score = 0.0
            reasons: list[str] = []

            if target.topic_id is not None and row["topic_id"] == target.topic_id:
                score += 3.0
                reasons.append("same topic")

            shared_ents = kg_shared.get(cid) or []
            if shared_ents:
                score += min(3.0, 1.0 + 0.6 * len(shared_ents))
                reasons.append(f"shared entities: {', '.join(shared_ents[:3])}")

            title_kws = set(_keywords(str(row["title"] or ""), max_terms=12))
            title_overlap = kw_set & title_kws
            if title_overlap:
                score += min(2.5, 0.9 * len(title_overlap))
                reasons.append(f"title overlap: {', '.join(sorted(title_overlap)[:3])}")

            if cid in fts_hits:
                score += min(2.0, 0.4 * fts_hits[cid])
                reasons.append("content overlap")

            if score >= 1.2:
                scored.append((score, row, reasons))

        scored.sort(key=lambda x: (x[0], str(x[1]["updated"])), reverse=True)
        results: list[dict[str, Any]] = []

        for score, row, reasons in scored[:limit]:
            cid = str(row["id"])
            is_newer = bool(target.updated and str(row["updated"]) > target.updated)
            takeaways, updates = self._extract_session_reflection(cid, kw_set, is_newer)
            results.append(
                {
                    "chat_id": cid,
                    "title": str(row["title"] or cid),
                    "source": str(row["source"]),
                    "updated": str(row["updated"]),
                    "n_msgs": int(row["n_msgs"] or 0),
                    "url": str(row["url"] or ""),
                    "relation_reason": "; ".join(reasons),
                    "is_newer_than_target": is_newer,
                    "key_takeaways": takeaways,
                    "potential_updates_or_conflicts": updates,
                }
            )
        return results

    def _extract_session_reflection(
        self,
        chat_id: str,
        target_kws: set[str],
        is_newer: bool,
    ) -> tuple[list[str], list[str]]:
        cur = self.con.execute(
            """SELECT idx, role, text FROM messages
               WHERE chat_id = ?
               ORDER BY idx DESC
               LIMIT 14""",
            (chat_id,),
        )
        msgs = list(reversed(_rows_to_dicts(cur, cur.fetchall())))
        for m in msgs:
            m["text"] = decompress_text(m.get("text"))
        takeaways: list[str] = []
        updates: list[str] = []

        for m in msgs:
            text = str(m.get("text") or "")
            for sent in _sentences(text):
                if len(sent) < 25 or len(sent) > 240:
                    continue
                sent_kws = set(_keywords(sent, max_terms=12))
                has_topic_overlap = bool(sent_kws & target_kws)
                has_decision = any(pat.search(sent) for _, pat, _ in _DECISION_CUES)
                has_milestone = any(pat.search(sent) for _, pat, _ in _MILESTONE_CUES)
                has_update = bool(_UPDATE_CUES.search(sent))

                if is_newer and has_update and has_topic_overlap and len(updates) < 2:
                    updates.append(_truncate(sent, 180))
                elif (has_decision or has_milestone) and len(takeaways) < 3:
                    takeaways.append(_truncate(sent, 180))

        if not takeaways and msgs:
            last_txt = _truncate(_norm_ws(str(msgs[-1].get("text") or "")), 180)
            if last_txt:
                takeaways.append(f"Last turn ({msgs[-1]['role']}): {last_txt}")

        return takeaways, updates

    def _find_related_memories(
        self,
        target: ChatMatch,
        target_keywords: list[str],
        workspace: str | None,
        limit: int = 6,
    ) -> list[dict[str, Any]]:
        if not _table_exists(self.con, "memory_notes"):
            return []
        cols = _table_columns(self.con, "memory_notes")
        has_ws = "workspace" in cols
        has_pinned = "pinned" in cols
        pinned_col = "COALESCE(pinned, 0) AS pinned" if has_pinned else "0 AS pinned"
        where = ["status IN ('active', 'superseded')"]
        params: list[Any] = []
        if workspace and has_ws:
            where.append("workspace = ?")
            params.append(workspace)

        cur = self.con.execute(
            f"""SELECT id, title, content, tags, status, updated, {pinned_col}
                FROM memory_notes
                WHERE {' AND '.join(where)}
                ORDER BY updated DESC
                LIMIT 120""",
            params,
        )
        rows = _rows_to_dicts(cur, cur.fetchall())
        kw_set = set(target_keywords[:16])
        scored: list[tuple[float, dict[str, Any]]] = []

        for r in rows:
            r_content = decompress_text(r["content"])
            blob = f"{r['title']} {r_content} {r['tags']}"
            overlap = kw_set & set(_keywords(blob, max_terms=24))
            if not overlap:
                continue
            sc = 1.2 * len(overlap) + (1.5 if r["pinned"] else 0.0)
            if target.updated and str(r["updated"] or "") > target.updated:
                sc += 0.8
            if sc >= 1.2:
                scored.append((sc, r, r_content))

        scored.sort(key=lambda x: (x[0], str(x[1]["updated"] or "")), reverse=True)
        out: list[dict[str, Any]] = []
        for _, r, r_content in scored[:limit]:
            out.append(
                {
                    "id": r["id"],
                    "title": str(r["title"]),
                    "status": str(r["status"]),
                    "pinned": bool(r["pinned"]),
                    "updated": str(r["updated"] or ""),
                    "newer_than_chat": bool(target.updated and str(r["updated"] or "") > target.updated),
                    "content": _truncate(r_content, 240),
                }
            )
        return out


class LegacyChatContinuationEngine:
    """Orchestrates chat lookup, adaptive sampling, synthesis, and cross-session reflection."""

    def __init__(self, con: sqlite3.Connection) -> None:
        self.con = con
        self.resolver = ChatResolver(con)
        self.sampler = AdaptiveTurnSampler()
        self.reflector = CrossSessionReflector(con)

    def continue_chat(
        self,
        chat_name: str,
        include_related_sessions: bool = True,
        related_limit: int = 4,
        token_budget: int = 3500,
        workspace: str | None = None,
    ) -> dict[str, Any]:
        active_tab_info = None
        if (chat_name or "").strip().lower() in _CURRENT_ALIASES:
            active_tab_info = ActiveTabStore().load(self.con)
            if not active_tab_info:
                # Graceful fallback: use most recently updated chat so Continue Current Tab always hits
                if not _table_exists(self.con, "chats"):
                    return {
                        "found": False,
                        "query": chat_name,
                        "error": "No active browser tab tracked and no chats in database yet.",
                        "alternate_matches": [],
                    }
                chat_cols = _table_columns(self.con, "chats")
                url_expr = "COALESCE(url, '')" if "url" in chat_cols else "''"
                fb_where = "WHERE workspace = ?" if (workspace and "workspace" in chat_cols) else ""
                fb_params = [workspace] if (workspace and "workspace" in chat_cols) else []
                row = self.con.execute(
                    f"SELECT id, title, {url_expr}, source FROM chats {fb_where} ORDER BY COALESCE(updated, started, '') DESC LIMIT 1",
                    fb_params,
                ).fetchone()
                if not row:
                    return {
                        "found": False,
                        "query": chat_name,
                        "error": "No active browser tab tracked and no chats in database yet.",
                        "alternate_matches": [],
                    }
                active_tab_info = {
                    "chat_id": row[0],
                    "title": row[1] or "",
                    "url": row[2] or "",
                    "source": row[3] or "",
                    "fallback": "most_recent_chat",
                }
            lookup_ref = str(active_tab_info.get("chat_id") or active_tab_info.get("canonical_id") or active_tab_info.get("url") or "")
            target, alternates = self.resolver.resolve(lookup_ref, workspace=workspace)
            if not target and active_tab_info.get("title"):
                target, alternates = self.resolver.resolve(str(active_tab_info["title"]), workspace=workspace)
            if not target:
                return {
                    "found": False,
                    "query": chat_name,
                    "active_tab": active_tab_info,
                    "error": "Active browser tab detected, but this chat is not in the local SQLite database yet (wait a moment for the extension to ingest it).",
                    "alternate_matches": [],
                }
        else:
            target, alternates = self.resolver.resolve(chat_name, workspace=workspace)
        if not target:
            return {
                "found": False,
                "query": chat_name,
                "error": f"No chat matched '{chat_name}'. Try list_recent or search_chats.",
                "alternate_matches": [],
            }

        messages: list[dict[str, Any]] = []
        if _table_exists(self.con, "messages"):
            cur = self.con.execute(
                """SELECT idx, role, COALESCE(ts, '') AS ts, text
                   FROM messages
                   WHERE chat_id = ?
                   ORDER BY idx ASC""",
                (target.chat_id,),
            )
            messages = _rows_to_dicts(cur, cur.fetchall())
            for m in messages:
                m["text"] = decompress_text(m.get("text"))
        sampling = self.sampler.sample(messages, token_budget=token_budget)

        # Extract opening goal, locked decisions, and open loops
        original_goal = self._extract_original_goal(messages)
        locked_decisions = self._extract_locked_decisions(messages)
        open_loops = self._extract_open_loops(messages)
        canvases = self._fetch_canvases(target.chat_id)

        # Keywords for cross-session reflection
        kw_seed = f"{target.title} {original_goal} " + " ".join(m["text"][:300] for m in messages[-4:])
        target_keywords = _keywords(kw_seed, max_terms=18)

        reflection = (
            self.reflector.reflect(
                target=target,
                target_keywords=target_keywords,
                related_limit=related_limit,
                workspace=workspace,
            )
            if include_related_sessions
            else {"related_sessions": [], "memory_notes": []}
        )

        brief = self._render_brief(
            target=target,
            alternates=alternates,
            sampling=sampling,
            original_goal=original_goal,
            locked_decisions=locked_decisions,
            open_loops=open_loops,
            canvases=canvases,
            reflection=reflection,
        )

        return {
            "found": True,
            "active_tab": active_tab_info,
            "chat": target.to_dict(),
            "alternate_matches": [a.to_dict() for a in alternates],
            "sampling": sampling.to_dict(),
            "original_goal": original_goal,
            "locked_decisions": locked_decisions,
            "open_loops": open_loops,
            "linked_canvases": canvases,
            "cross_session_reflection": reflection,
            "estimated_tokens": _estimate_tokens(brief),
            "continuation_brief": brief,
        }

    def _extract_original_goal(self, messages: list[dict[str, Any]]) -> str:
        for m in messages[:6]:
            raw = str(m.get("text") or "")
            if str(m.get("role") or "").lower() in {"user", "human"} and not _is_chrome_only_turn(raw):
                txt = strip_ui_chrome(strip_chunk_framing(raw))
                return _truncate(_norm_ws(txt), 420)
        for m in messages:
            raw = str(m.get("text") or "")
            if not _is_chrome_only_turn(raw):
                txt = strip_ui_chrome(strip_chunk_framing(raw))
                return _truncate(_norm_ws(txt), 420)
        return ""

    def _extract_locked_decisions(self, messages: list[dict[str, Any]], max_items: int = 8) -> list[str]:
        scored: list[tuple[float, int, str]] = []
        for m in messages:
            raw_txt = _strip_code_and_html_blocks(str(m.get("text") or ""))
            if not raw_txt or is_chrome_only(raw_txt) or is_stack_trace_or_log(raw_txt):
                continue
            role = str(m.get("role") or "").lower()
            is_user = role in {"user", "human"}
            for raw_sent in _sentences(raw_txt):
                stripped = raw_sent.strip()
                if not stripped or stripped.startswith("#") or stripped.endswith(":") or stripped.endswith("?"):
                    continue
                if _is_code_or_html_line(stripped):
                    continue
                sent = clean_markdown_for_extraction(stripped)
                if len(sent) < 18 or len(sent) > 240 or sent.endswith(":") or sent.endswith("?"):
                    continue
                if _is_ui_chrome_or_garbage(sent) or _is_code_or_html_line(stripped, sent):
                    continue
                words = re.findall(r"[A-Za-z][A-Za-z0-9'_-]*", sent)
                if len(words) < 3:
                    continue
                sc = sum(w for _, pat, w in _DECISION_CUES if pat.search(sent))
                if is_user and _STRONG_USER_DIRECTIVE_RE.search(sent):
                    sc = max(sc + 0.6, 2.2)
                if sc >= 2.0:
                    scored.append((sc, int(m.get("idx", 0)), _truncate(sent, 190)))
        scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
        out: list[str] = []
        for _, _, sent in scored:
            if not _is_near_duplicate(sent, out):
                out.append(sent)
                if len(out) >= max_items:
                    break
        return out

    def _extract_decisions(self, messages: list[dict[str, Any]], max_items: int = 8) -> list[str]:
        """Backwards-compatible alias for `_extract_locked_decisions`."""
        return self._extract_locked_decisions(messages, max_items=max_items)

    def _extract_open_loops(self, messages: list[dict[str, Any]], max_items: int = 5) -> list[str]:
        """Extract genuine unresolved TBE (To-Be-Evaluated) states, pending steps, and unanswered questions."""
        clean_msgs = [m for m in messages if not _is_chrome_only_turn(str(m.get("text") or ""))]
        window = clean_msgs[-16:] if len(clean_msgs) > 16 else clean_msgs
        if not window:
            return []

        last_asst_idx = max(
            (i for i, m in enumerate(window) if str(m.get("role") or "").lower() in {"assistant", "model"}),
            default=-1,
        )

        # Pre-compute sanitized sentences and resolution metadata per turn for TBE tracking.
        turn_sents: list[list[tuple[str, str]]] = []
        turn_res_meta: list[tuple[bool, bool, bool, set[str]]] = []
        for m in window:
            cleaned_turn = _strip_code_and_html_blocks(str(m.get("text") or ""))
            pairs: list[tuple[str, str]] = []
            res_sents: list[str] = []
            if cleaned_turn and not is_stack_trace_or_log(cleaned_turn):
                for raw_sent in _sentences(cleaned_turn):
                    stripped = raw_sent.strip()
                    if not stripped or _is_code_or_html_line(stripped):
                        continue
                    sent = clean_markdown_for_extraction(stripped)
                    if not sent:
                        continue
                    pairs.append((stripped, sent))
                    if _has_unnegated_resolution(sent):
                        res_sents.append(sent)
            turn_sents.append(pairs)
            has_res = bool(res_sents)
            joined_res = " ".join(res_sents)
            is_explicit_blanket = bool(_BLANKET_RESOLUTION_RE.search(joined_res))
            is_short_blanket = has_res and len(_norm_ws(cleaned_turn)) <= 120 and len(_tbe_keywords(joined_res)) <= 2
            res_kws = _tbe_keywords(joined_res) if has_res else set()
            turn_res_meta.append((has_res, is_explicit_blanket, is_short_blanket, res_kws))

        def _is_resolved_later(turn_idx: int, sent_idx: int, cand_sent: str) -> bool:
            cand_kws = _tbe_keywords(cand_sent)
            # 1. Check later sentences in the same turn
            for later_idx in range(sent_idx + 1, len(turn_sents[turn_idx])):
                later_sent = turn_sents[turn_idx][later_idx][1]
                if _has_unnegated_resolution(later_sent):
                    later_kws = _tbe_keywords(later_sent)
                    if (cand_kws and (cand_kws & later_kws)) or _BLANKET_RESOLUTION_RE.search(later_sent):
                        return True
            # 2. Check subsequent turns
            for j in range(turn_idx + 1, len(window)):
                has_res, is_explicit_blanket, is_short_blanket, res_kws = turn_res_meta[j]
                if not has_res:
                    continue
                if is_explicit_blanket:
                    return True
                if is_short_blanket and (j - turn_idx) <= 2:
                    return True
                if cand_kws and res_kws:
                    overlap = len(cand_kws & res_kws)
                    if overlap >= 2 or (overlap >= 1 and (len(cand_kws) <= 4 or overlap / len(cand_kws) >= 0.25)):
                        return True
            return False

        loops: list[str] = []
        last_turn_idx = len(window) - 1
        for i in range(last_turn_idx, -1, -1):
            m = window[i]
            role = str(m.get("role") or "").lower()
            is_user = role in {"user", "human"}
            is_assistant = role in {"assistant", "model"}
            user_already_answered = is_user and i < last_asst_idx
            sents = turn_sents[i]

            for s_idx in range(len(sents) - 1, -1, -1):
                raw_sent, sent = sents[s_idx]
                if len(sent) <= 12 or len(sent) > 240:
                    continue
                if _is_ui_chrome_or_garbage(sent) or _is_code_or_html_line(raw_sent, sent):
                    continue

                is_q = sent.endswith("?")
                has_pending_cue = bool(_PENDING_NEXT_STEP_RE.search(sent))
                has_working_out = bool(_WORKING_OUT_CUES_RE.search(sent))
                has_open_cue = has_pending_cue or any(pat.search(sent) for pat in _OPEN_LOOP_CUES)

                if not (has_open_cue or has_working_out):
                    continue

                # Skip empty filler acknowledgements with no topical nouns (e.g. "Got it, we will keep that pending.")
                if not is_q and not _tbe_keywords(sent):
                    continue

                # Skip answered earlier user questions unless they also state an explicit pending TBE/working-out item
                if user_already_answered and is_q and not (has_pending_cue or has_working_out):
                    continue

                # Skip stale assistant offers/questions from earlier turns once the conversation moved on
                if is_assistant and i < last_turn_idx:
                    if is_q and not has_working_out and (
                        _STALE_ASSISTANT_OFFER_RE.search(sent) or not has_pending_cue
                    ):
                        continue

                # If a working-out/bug sentence already reports its own resolution without a new pending cue, skip it
                if has_working_out and not has_pending_cue and not is_q and _has_unnegated_resolution(sent):
                    continue

                # TBE resolution check: skip items resolved in later sentences or later turns
                if _is_resolved_later(i, s_idx, sent):
                    continue

                concise = _truncate(sent, 190)
                if not _is_near_duplicate(concise, loops):
                    loops.append(concise)
                    if len(loops) >= max_items:
                        return loops
        return loops

    def _fetch_canvases(self, chat_id: str) -> list[dict[str, Any]]:
        if not _table_exists(self.con, "canvases"):
            return []
        cur = self.con.execute(
            """SELECT id, title, COALESCE(type, 'artifact') AS type,
                      COALESCE(file_path, '') AS file_path, updated, content
               FROM canvases
               WHERE chat_id = ?
               ORDER BY updated DESC
               LIMIT 6""",
            (chat_id,),
        )
        rows = _rows_to_dicts(cur, cur.fetchall())
        return [
            {
                "id": str(r["id"]),
                "title": str(r["title"]) if r.get("title") is not None else "(Untitled Canvas)",
                "type": str(r.get("type") or "artifact"),
                "file_path": str(r.get("file_path") or ""),
                "updated": str(r.get("updated") or ""),
                "excerpt": _truncate(_norm_ws(decompress_text(r.get("content"))), 240),
            }
            for r in rows
        ]

    def _render_brief(
        self,
        target: ChatMatch,
        alternates: list[ChatMatch],
        sampling: SamplingPlan,
        original_goal: str,
        locked_decisions: list[str],
        open_loops: list[str],
        canvases: list[dict[str, Any]],
        reflection: dict[str, Any],
    ) -> str:
        lines: list[str] = [
            f"# Continue Chat: {target.title}",
            f"- Chat ID: `{target.chat_id}` | Source: `{target.source}` | Updated: `{target.updated}` | Total Turns: {sampling.total_turns}",
            f"- Sampling Strategy: `{sampling.tier}` (Beginning: {sampling.beginning_count}, Middle Keyframes: {sampling.middle_count}, End: {sampling.end_count}, Omitted Middle: {sampling.omitted_middle_turns})",
            "",
            "## Original Goal",
            original_goal or "(No opening user turn found.)",
        ]

        if locked_decisions:
            lines.extend(["", "## Locked Decisions & Constraints"])
            lines.extend(f"- {d}" for d in locked_decisions)

        if open_loops:
            lines.extend(["", "## Current State & Open Loops"])
            lines.extend(f"- {o}" for o in open_loops)

        if canvases:
            lines.extend(["", "## Linked Canvases"])
            for cv in canvases:
                fp = f" (`{cv['file_path']}`)" if cv.get("file_path") else ""
                lines.append(f"- **{cv['title']}** [{cv['type']}]{fp}: {cv['excerpt']}")

        if sampling.middle_arc_summary:
            lines.extend(["", "## Middle Arc Summary (Key Turns Across Omitted Span)"])
            lines.extend(f"- {b}" for b in sampling.middle_arc_summary)

        if sampling.turns:
            lines.extend(["", "## Sampled Conversation (Beginning -> Middle -> End)"])
            current_sec = ""
            for t in sampling.turns:
                if t.section != current_sec:
                    current_sec = t.section
                    label = {
                        "beginning": "### Beginning",
                        "middle_keyframe": "### Middle Keyframes",
                        "end": "### End (Most Recent State)",
                    }.get(current_sec, f"### {current_sec}")
                    lines.append(label)
                reason_tag = f" [{t.signal_reason}]" if t.signal_reason else ""
                lines.append(f"**Turn {t.idx} ({t.role}){reason_tag}:** {t.text}")

        rel_sessions = reflection.get("related_sessions") or []
        mem_notes = reflection.get("memory_notes") or []
        if rel_sessions or mem_notes:
            lines.extend(["", "## Cross-Session Reflection"])
            for rs in rel_sessions:
                newer = " [NEWER]" if rs.get("is_newer_than_target") else ""
                lines.append(
                    f"- **{rs['title']}** (`{rs['source']}`, {rs['updated']}){newer} — {rs['relation_reason']}"
                )
                for tk in rs.get("key_takeaways") or []:
                    lines.append(f"  - Takeaway: {tk}")
                for up in rs.get("potential_updates_or_conflicts") or []:
                    lines.append(f"  - Potential Update/Conflict: {up}")
            if mem_notes:
                lines.append("- **Relevant Memory Notes:**")
                for mn in mem_notes:
                    tag = " [NEWER]" if mn.get("newer_than_chat") else ""
                    pin = " [PINNED]" if mn.get("pinned") else ""
                    lines.append(f"  - `{mn['title']}` ({mn['status']}){pin}{tag}: {mn['content']}")

        if alternates and target.score < 0.92:
            lines.extend(["", "## Other Close Chat Matches"])
            for a in alternates:
                lines.append(f"- `{a.title}` (`{a.chat_id}`, {a.source}, {a.updated}, score={a.score:.2f})")

        return "\n".join(lines).strip()


_CURRENT_ALIASES: frozenset[str] = frozenset(
    {"", "current", "this", "this chat", "active", "active tab", "here", "current chat"}
)



# Promote Attempt 10 Unified Harvest Paragon (v2.7.0, CNC-04/07/14) as default ChatContinuationEngine
from ctx.chat_continuation_paragon import (
    ActiveTabStore,
    ParagonChatContinuationEngine as ChatContinuationEngine,
    continue_chat,
)
