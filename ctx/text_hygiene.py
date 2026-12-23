"""Shared text hygiene, chrome stripping, noise scoring, and clean tokenization for Chat Context."""

from __future__ import annotations

import re
from typing import Iterable, List, Optional, Sequence
from urllib.parse import unquote

# --- Compiled Patterns ---

_CHAT_HEADER_RE = re.compile(r"^\s*\[Chat:\s*[^\]]+\]\s*\n?", re.MULTILINE)
_TURN_HEADER_RE = re.compile(r"^\s*\[Turn\s+\d+\s*-\s*[^\]]+\]\s*", re.IGNORECASE)
_UUID_RE = re.compile(
    r"^(?:session\s+)?[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.IGNORECASE,
)
_HEX_ID_RE = re.compile(r"^[0-9a-f]{16,}$", re.IGNORECASE)
_FILE_EXT_RE = re.compile(
    r"\.(?:py|js|ts|jsx|tsx|html|css|json|jsonl|md|txt|csv|sql|db|log|yaml|yml|toml|xml|sh|bat|ps1|zip|pdf|png|jpg|jpeg|svg)$",
    re.IGNORECASE,
)
_PERCENT_ENC_RE = re.compile(r"%[0-9a-fA-F]{2}")
_QUOTE_MENTION_RE = re.compile(r"@\[[^\]]*\]")

# Gemini / ChatGPT / Claude UI Chrome
_CHROME_LINE_RE = re.compile(
    r"^(?:"
    r"new chat|my stuff|gems|chats|library|images|scheduled|students|more|"
    r"google account(?::.*)?|you said|gemini said|chatgpt said|claude said|"
    r"show thinking|hide thinking|export to docs|share & export|drafts|"
    r"copy code|copied!|regenerate|bad response|good response|listen|"
    r"just now|today|yesterday|previous 7 days|previous 30 days|"
    r"upgrade to .*|gemini can make mistakes.*|chatgpt can make mistakes.*"
    r")$",
    re.IGNORECASE,
)
_GEMINI_SIDEBAR_BLOCK_RE = re.compile(
    r"(?:New chat\s+){1,}(?:Library\s+|My stuff\s+)?(?:Images\s+)?(?:Scheduled\s+)?(?:Students\s+)?(?:More\s+)?Google Account[^\n]*",
    re.IGNORECASE,
)
_EMAIL_MASK_RE = re.compile(r"\b[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+\b")

# Stack traces & server logs
_STACK_TRACE_LINE_RE = re.compile(
    r"^(?:"
    r"Traceback \(most recent call last\):|"
    r"\s*File \"[^\"]+\", line \d+(?:, in .*)?|"
    r"\s*at\s+\S+\s*\([^)]+:\d+:\d+\)|"
    r"\s*(?:INFO|DEBUG|WARNING|ERROR|CRITICAL):\s+\d+\.\d+\.\d+\.\d+:\d+\s+-|"
    r"\s*(?:GET|POST|PUT|DELETE|PATCH|OPTIONS)\s+/\S+\s+HTTP/\d\.\d|"
    r"\s*(?:TypeError|ValueError|KeyError|AttributeError|IndexError|RuntimeError|ImportError|ModuleNotFoundError|SyntaxError|NameError|ZeroDivisionError|OSError|FileNotFoundError|sqlite3\.\w+Error|ReferenceError):\s+"
    r")",
    re.IGNORECASE,
)
_STACK_TRACE_GLOBAL_RE = re.compile(
    r"Traceback \(most recent call last\):|"
    r"File \"[^\"]+\", line \d+, in |"
    r"(?:INFO|ERROR|WARNING):\s+127\.0\.0\.1:\d+\s+-\s+\"(?:GET|POST|PUT|DELETE)|"
    r"^\s*at\s+[\w.$<>]+\s*\([^)]+:\d+:\d+\)",
    re.MULTILINE,
)

# Markdown stripping
_MD_HEADING_RE = re.compile(r"^#{1,6}\s+", re.MULTILINE)
_MD_BOLD_ITALIC_RE = re.compile(r"(\*\*|__|\*|_)([^\n]+?)\1")
_MD_CODE_FENCE_RE = re.compile(r"```[\s\S]*?```")
_MD_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")

_STOPWORDS = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "been", "being", "but", "by",
    "can", "could", "did", "do", "does", "doing", "done", "for", "from", "get",
    "got", "had", "has", "have", "having", "he", "her", "here", "hers", "him",
    "his", "how", "i", "if", "in", "into", "is", "it", "its", "just", "like",
    "make", "many", "may", "me", "might", "more", "most", "much", "must", "my",
    "no", "not", "now", "of", "on", "one", "only", "or", "other", "our", "out",
    "over", "own", "s", "same", "see", "she", "should", "so", "some", "such",
    "t", "than", "that", "the", "their", "them", "then", "there", "these",
    "they", "this", "those", "through", "to", "too", "under", "up", "use",
    "used", "using", "very", "was", "we", "were", "what", "when", "where",
    "which", "while", "who", "will", "with", "would", "you", "your", "yours",
    "about", "after", "all", "also", "am", "any", "because", "before", "between",
    "both", "each", "even", "first", "good", "great", "here", "know", "need",
    "new", "please", "really", "right", "say", "still", "take", "tell", "thank",
    "thanks", "think", "time", "try", "want", "way", "well", "work", "yeah",
    "yes", "let", "lets", "sure", "okay", "ok", "hey", "hi", "hello",
})


_PRIOR_CTX_BLOCK_RE = re.compile(
    r"\[Prior Context\s*[—\-]+\s*Chat Context\][\s\S]*?(?:\[/Prior Context\]|$)",
    re.IGNORECASE,
)


def strip_chunk_framing(text: str) -> str:
    """Remove `[Chat: ...]`, `[<chat_title>]` framing before turns, `[Turn N - role]`, and `[Prior Context]` blocks."""
    if not text:
        return ""
    cleaned = _PRIOR_CTX_BLOCK_RE.sub(" ", text)
    cleaned = _CHAT_HEADER_RE.sub("", cleaned)
    cleaned = re.sub(
        r"^\s*\[[^\[\]\n]{3,180}\]\s*(?=\[(?:user|assistant)\]|You\s+said\b)",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = _TURN_HEADER_RE.sub("", cleaned)
    return cleaned.strip()


_INLINE_SPEAKER_RE = re.compile(r"(?:#{1,6}\s*)?\b(?:gemini|chatgpt|claude)\s+said:?\s*", re.IGNORECASE)
_YOU_SAID_RE = re.compile(r"\byou\s+said:?\s*", re.IGNORECASE)
_THOUGHTS_TRACE_RE = re.compile(r"\bThoughts\s*expand_more\b", re.IGNORECASE)
_DEEP_READ_TRACE_RE = re.compile(r"(?:\.\s*)?\bRead\s+['\"‘][^'\"’\n]{2,160}['\"’]\.?")
_AGENT_NARRATIVE_RE = re.compile(
    r"\b(?:Jarrod|The user)\s+is\s+(?:looking at|asking|requesting)[^.\n]{0,160}\.\s*",
    re.IGNORECASE,
)
_CANVAS_TAG_RE = re.compile(r"\[\[CANVAS:\s*[^\]]+\]\]")
_MD_FILE_LINK_RE = re.compile(r"\[([^\]]+)\]\(file:///[^)]+\)")
_BARE_FILE_URI_RE = re.compile(r"file:///\S+")
_ROLE_BRACKET_RE = re.compile(r"\[(?:user|assistant)\]\s*", re.IGNORECASE)
_DUP_PROMPT_RE = re.compile(r"\b([^\n]{10,90}?)\s+\1\b", re.IGNORECASE)


_HTML_HEAD_BLOCK_RE = re.compile(
    r"<(?:head|style|script|svg)\b[^>]*>[\s\S]*?</(?:head|style|script|svg)>",
    re.IGNORECASE,
)
_HTML_COMMENT_RE = re.compile(r"<!--[\s\S]*?-->")
_HTML_DOCTYPE_RE = re.compile(r"<!doctype[^>]*>", re.IGNORECASE)
_HTML_TAG_RE = re.compile(r"</?[a-zA-Z][a-zA-Z0-9:-]*(?:\s+[^<>]{0,400})?>")
_HTML_ATTR_FRAG_RE = re.compile(r"(?:^|\s)(?:rel|href|src|charset|name|content|initial-scale|viewport)=[\"'][^\"']*[\"']\s*>?", re.IGNORECASE)


def clean_display_snippet(text: str) -> str:
    """Strip chunk framing, speaker labels, HTML boilerplate, Deep Research traces, file URIs, and duplicated prompts."""
    if not text:
        return ""
    s = strip_ui_chrome(strip_chunk_framing(text))
    if "<" in s or "rel=" in s or "initial-scale=" in s:
        s = _HTML_HEAD_BLOCK_RE.sub(" ", s)
        s = _HTML_COMMENT_RE.sub(" ", s)
        s = _HTML_DOCTYPE_RE.sub(" ", s)
        s = _HTML_TAG_RE.sub(" ", s)
        s = _HTML_ATTR_FRAG_RE.sub(" ", s)
    s = _THOUGHTS_TRACE_RE.sub(" ", s)
    s = _DEEP_READ_TRACE_RE.sub(" ", s)
    s = _AGENT_NARRATIVE_RE.sub(" ", s)
    s = _CANVAS_TAG_RE.sub(" ", s)
    s = _MD_FILE_LINK_RE.sub(r"\1", s)
    s = _BARE_FILE_URI_RE.sub(" ", s)
    s = _ROLE_BRACKET_RE.sub(" ", s)
    s = _INLINE_SPEAKER_RE.sub(" ", s)
    s = _YOU_SAID_RE.sub(" ", s)
    s = re.sub(r"\s+", " ", s).strip()
    if len(s) <= 4000:
        s = _DUP_PROMPT_RE.sub(r"\1", s)
    return re.sub(r"\s+", " ", s).strip()


def strip_ui_chrome(text: str) -> str:
    """Remove Gemini/ChatGPT/Claude sidebar chrome, copy-code labels, and @[Quote] markers."""
    if not text:
        return ""
    s = _GEMINI_SIDEBAR_BLOCK_RE.sub(" ", text)
    s = _QUOTE_MENTION_RE.sub(" ", s)
    out_lines: List[str] = []
    for line in s.splitlines():
        stripped = line.strip()
        if not stripped:
            out_lines.append("")
            continue
        if _CHROME_LINE_RE.match(stripped):
            continue
        if stripped.lower().startswith("google account:") and _EMAIL_MASK_RE.search(stripped):
            continue
        out_lines.append(line)
    # Collapse excessive blank lines
    joined = "\n".join(out_lines)
    joined = re.sub(r"\n{3,}", "\n\n", joined)
    _res = joined.strip()
    _res = re.sub(r"^(?:Thinking it through\.{0,3}\s*)+", "", _res, flags=re.IGNORECASE).strip()
    return _res


def is_chrome_only(text: str) -> bool:
    """Return True if a message consists solely of UI chrome or empty whitespace."""
    if not text or not text.strip():
        return True
    cleaned = strip_ui_chrome(strip_chunk_framing(text))
    # Remove punctuation/whitespace to see if any real words remain
    alpha = re.sub(r"[^a-zA-Z0-9]+", "", cleaned)
    return len(alpha) < 3


def is_stack_trace_or_log(text: str) -> bool:
    """Return True if text is predominantly a stack trace, server log, or raw error dump."""
    if not text:
        return False
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        return False
    trace_hits = sum(1 for ln in lines if _STACK_TRACE_LINE_RE.match(ln))
    if trace_hits >= 2 and (trace_hits / len(lines)) >= 0.35:
        return True
    if _STACK_TRACE_GLOBAL_RE.search(text) and len(lines) <= 12 and trace_hits >= 1:
        return True
    return False


def noise_score(text: str) -> float:
    """Compute a [0.0, 1.0] noise penalty for stack traces, server logs, chrome, and minified blobs."""
    if not text or not text.strip():
        return 1.0
    s = strip_chunk_framing(text)
    if not s:
        return 1.0
    lines = [ln for ln in s.splitlines() if ln.strip()]
    if not lines:
        return 1.0

    score = 0.0
    trace_lines = sum(1 for ln in lines if _STACK_TRACE_LINE_RE.match(ln))
    chrome_lines = sum(1 for ln in lines if _CHROME_LINE_RE.match(ln.strip()))
    trace_ratio = trace_lines / len(lines)
    chrome_ratio = chrome_lines / len(lines)

    if trace_ratio > 0:
        score += min(0.75, trace_ratio * 1.1)
    if chrome_ratio > 0:
        score += min(0.65, chrome_ratio * 1.0)
    if _STACK_TRACE_GLOBAL_RE.search(s):
        score += 0.25

    # Very long single line with low whitespace ratio (minified JS/CSS/base64)
    max_line_len = max(len(ln) for ln in lines)
    if max_line_len > 600 and (s.count(" ") / max(1, len(s))) < 0.08:
        score += 0.5

    # High symbol-to-alpha ratio (JSON/code dump)
    alpha = sum(1 for ch in s if ch.isalpha())
    if len(s) > 80 and (alpha / len(s)) < 0.42:
        score += 0.2

    # Agent file-listing dumps (file:/// URIs)
    if s.count("file:///") >= 2:
        score += 0.45

    # Raw JSON layout / coordinate blobs ("x": 591, "y": -987)
    if re.search(r'"x"\s*:\s*-?\d+\s*,\s*"y"\s*:\s*-?\d+', s):
        score += 0.45

    # Agent transcript metadata keys
    if any(k in s for k in ("workspaceUris", "logAbsoluteUri", "toolSummary", "conversationId")):
        score += 0.35

    return min(1.0, round(score, 4))


def strip_noise_lines(text: str) -> str:
    """Strip stack-trace and UI-chrome lines while keeping surrounding prose if present."""
    if not text:
        return ""
    s = strip_ui_chrome(strip_chunk_framing(text))
    kept: List[str] = []
    for ln in s.splitlines():
        if _STACK_TRACE_LINE_RE.match(ln):
            continue
        kept.append(ln)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip()


def clean_markdown_for_extraction(text: str) -> str:
    """Clean Markdown formatting and chrome for decision/open-loop/summary extraction."""
    if not text:
        return ""
    s = strip_ui_chrome(strip_chunk_framing(text))
    s = _MD_CODE_FENCE_RE.sub(" ", s)
    s = _MD_LINK_RE.sub(r"\1", s)
    s = _MD_HEADING_RE.sub("", s)
    s = _MD_BOLD_ITALIC_RE.sub(r"\2", s)
    s = _MD_INLINE_CODE_RE.sub(r"\1", s)
    s = re.sub(r"^\s*[-*+]\s+", "", s, flags=re.MULTILINE)
    s = re.sub(r"^\s*>\s?", "", s, flags=re.MULTILINE)
    return re.sub(r"\s+", " ", s).strip()


def is_uuid_like(title: str) -> bool:
    """Return True if a title is a raw UUID, 'Session <uuid>', or hex hash."""
    if not title:
        return True
    t = title.strip()
    if _UUID_RE.match(t) or _HEX_ID_RE.match(t):
        return True
    if t.lower().startswith("session ") and len(t) > 20:
        rest = t[8:].strip()
        if _UUID_RE.match(rest) or _HEX_ID_RE.match(rest) or len(rest) >= 32:
            return True
    return False


def sanitize_title(title: str, messages: Optional[Sequence[dict]] = None, max_len: int = 80) -> str:
    """Replace UUID/empty/chrome titles with a clean excerpt from the first user message."""
    t = strip_ui_chrome(title or "").strip()
    # Strip trailing platform suffixes
    t = re.sub(r"\s*[-–|]\s*(?:Google\s+Gemini|Gemini|ChatGPT|Claude)\s*$", "", t, flags=re.IGNORECASE).strip()
    if t and not is_uuid_like(t) and not is_chrome_only(t):
        return t[:max_len]
    if messages:
        for m in messages:
            role = (m.get("role") or "").lower()
            content = strip_ui_chrome(m.get("content") or "")
            if role == "user" and not is_chrome_only(content) and not is_stack_trace_or_log(content):
                first_line = next((ln.strip() for ln in content.splitlines() if ln.strip()), "")
                if first_line:
                    clean = clean_markdown_for_extraction(first_line)
                    if len(clean) > max_len:
                        return clean[: max_len - 1].rstrip() + "…"
                    return clean
    return t[:max_len] if t else "Untitled Chat"


def is_artifact_token(tok: str) -> bool:
    """Return True if token is a filename, code identifier, hex hash, or URL-encoded artifact."""
    if not tok or len(tok) < 3:
        return True
    low = tok.lower()
    if low in _STOPWORDS:
        return True
    if _FILE_EXT_RE.search(low):
        return True
    if "_" in low or "/" in low or "\\" in low or "." in low:
        return True
    if low.isdigit() or _HEX_ID_RE.match(low):
        return True
    # Reject leading-digit URL-encoded leftovers like '20docs' or '3dview'
    if re.match(r"^\d+[a-z]", low):
        return True
    return False


def clean_bridge_tokens(text: str) -> List[str]:
    """Tokenize text for topic/bridge/serendipity scoring, stripping URLs, filenames, and chrome."""
    if not text:
        return []
    s = unquote(strip_ui_chrome(strip_chunk_framing(text)))
    s = _MD_CODE_FENCE_RE.sub(" ", s)
    # Remove URLs and file paths before tokenizing
    s = re.sub(r"https?://\S+", " ", s)
    s = re.sub(r"\b[\w.-]+\.(?:py|js|ts|html|css|json|md|txt|csv|log|db)\b", " ", s, flags=re.IGNORECASE)
    raw = re.findall(r"[A-Za-z][A-Za-z0-9-]{2,}", s)
    out: List[str] = []
    for tok in raw:
        low = tok.lower().strip("-")
        if is_artifact_token(low):
            continue
        out.append(low)
    return out


def extract_clean_bigrams(text: str) -> List[str]:
    """Extract adjacent 2-word phrases BEFORE stopword removal so stopwords block invalid bridges."""
    if not text:
        return []
    s = unquote(strip_ui_chrome(strip_chunk_framing(text)))
    s = _MD_CODE_FENCE_RE.sub(" ", s)
    s = re.sub(r"https?://\S+", " ", s)
    # Split into clauses on punctuation so bigrams never cross sentence/comma boundaries
    clauses = re.split(r"[.!?,;:\n()\[\]{}\"]+", s)
    bigrams: List[str] = []
    for clause in clauses:
        words = re.findall(r"[A-Za-z][A-Za-z0-9'-]{1,}", clause)
        for i in range(len(words) - 1):
            w1 = words[i].lower().strip("-'")
            w2 = words[i + 1].lower().strip("-'")
            if is_artifact_token(w1) or is_artifact_token(w2):
                continue
            bigrams.append(f"{w1} {w2}")
    return bigrams
