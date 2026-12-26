"""Chat Context v2.0.0 — Multi-AI Council Diff (E3) & Concept Lineage Engine (E4).

Pure Python 3.10+ stdlib implementation providing:
  - CouncilComparator: discovers parallel cross-platform AI sessions and diffs
    consensus, unique insights, and conflicting recommendations.
  - ConceptLineageEngine: tracks chronological semantic drift of a concept across
    messages and canvases, auto-detects inflection points, and extracts c-TF-IDF
    era keywords and linked canvases.
"""

from __future__ import annotations

import math
import re

try:
    from ctx.text_hygiene import is_artifact_token, strip_ui_chrome
except ImportError:  # pragma: no cover
    from text_hygiene import is_artifact_token, strip_ui_chrome  # type: ignore
import sqlite3
from collections import Counter, defaultdict

try:
    from ctx.storage_codec import decompress_text
except ImportError:  # pragma: no cover
    from storage_codec import decompress_text  # type: ignore
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

_STOPWORDS: frozenset[str] = frozenset(
    {
        "a", "about", "above", "after", "again", "against", "all", "also", "am",
        "an", "and", "any", "are", "aren", "as", "at", "be", "because", "been",
        "before", "being", "below", "between", "both", "but", "by", "can",
        "cannot", "could", "couldn", "did", "didn", "do", "does", "doesn",
        "doing", "don", "down", "during", "each", "either", "else", "even",
        "ever", "every", "few", "for", "from", "further", "get", "got", "had",
        "hadn", "has", "hasn", "have", "haven", "having", "he", "her", "here",
        "hers", "herself", "him", "himself", "his", "how", "however", "i", "if",
        "in", "into", "is", "isn", "it", "its", "itself", "just", "keep",
        "know", "like", "likely", "make", "many", "may", "me", "might", "more",
        "most", "much", "must", "my", "myself", "need", "neither", "new", "no",
        "nor", "not", "now", "of", "off", "often", "on", "once", "one", "only",
        "or", "other", "our", "ours", "ourselves", "out", "over", "own", "part",
        "per", "please", "put", "rather", "really", "same", "see", "seem",
        "should", "shouldn", "since", "so", "some", "still", "such", "take",
        "than", "that", "the", "their", "theirs", "them", "themselves", "then",
        "there", "these", "they", "thing", "think", "this", "those", "through",
        "to", "too", "two", "under", "until", "up", "us", "use", "used",
        "using", "very", "want", "was", "wasn", "way", "we", "well", "were",
        "weren", "what", "when", "where", "whether", "which", "while", "who",
        "whom", "why", "will", "with", "within", "without", "won", "would",
        "wouldn", "yes", "yet", "you", "your", "yours", "yourself", "yourselves",
    }
)

_NON_ENTITY_CAPITALIZED: frozenset[str] = frozenset(
    {
        "The", "This", "That", "These", "Those", "Here", "There", "When",
        "Where", "While", "Which", "What", "Who", "Why", "How", "If", "In",
        "On", "At", "To", "For", "From", "With", "Without", "By", "As", "An",
        "And", "Or", "But", "Not", "No", "Yes", "Note", "Warning", "Tip",
        "Example", "Summary", "Conclusion", "Step", "Option", "Approach",
        "Method", "Solution", "Answer", "Question", "First", "Second", "Third",
        "Finally", "However", "Instead", "Alternatively", "Overall", "Next",
        "Also", "Make", "Ensure", "Check", "Run", "Use", "Avoid", "Prefer",
        "Consider", "Keep", "Start", "Add", "Create", "Update", "Delete",
        "Install", "Import", "Return", "True", "False", "None", "Null",
    }
)

_ASSISTANT_ROLES: frozenset[str] = frozenset(
    {"assistant", "model", "ai", "bot", "gemini", "claude", "gpt", "chatgpt", "cursor"}
)
_USER_ROLES: frozenset[str] = frozenset({"user", "human"})

_TOKEN_RE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_\-\.\+#]{1,}")
_INLINE_CODE_RE = re.compile(r"`([^`\n]{2,64})`")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")

_PKG_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:pip|pip3|uv\s+pip|poetry|conda)\s+(?:install|add)\s+([a-zA-Z0-9][a-zA-Z0-9._-]{1,40})"),
    re.compile(r"\b(?:npm|pnpm|yarn|bun)\s+(?:install|add|i)\s+(?:-D\s+|--save-dev\s+)?(@?[a-zA-Z0-9][a-zA-Z0-9._/-]{1,50})"),
    re.compile(r"\bcargo\s+add\s+([a-zA-Z0-9][a-zA-Z0-9_-]{1,40})"),
    re.compile(r"(?:^|\n)\s*from\s+([a-zA-Z_][a-zA-Z0-9_]{1,35})(?:\.[a-zA-Z0-9_]+)*\s+import\b"),
    re.compile(r"(?:^|\n)\s*import\s+([a-zA-Z_][a-zA-Z0-9_]{1,35})\b"),
)

_PROPER_NOUN_RE = re.compile(
    r"\b("
    r"[A-Z][a-z0-9]+[A-Z][a-zA-Z0-9]*"
    r"|[A-Z]{2,}[a-z0-9]*[A-Z0-9]*"
    r"|[A-Z][a-z]{2,}(?:\s+[A-Z][a-z]{2,}){0,2}"
    r")\b"
)

_POSITIVE_CUE_RE = re.compile(
    r"\b(recommend(?:s|ed|ing)?|should\s+use|better\s+to\s+use|best\s+(?:choice|option|approach|tool|library)"
    r"|prefer(?:s|red|ring)?|opt\s+for|go\s+with|stick\s+with|switch\s+to|adopt|ideal\s+for"
    r"|consider\s+using|strongly\s+suggest|use\s+[`a-zA-Z0-9_.-]+)\b",
    re.IGNORECASE,
)

_NEGATIVE_CUE_RE = re.compile(
    r"\b(avoid(?:s|ed|ing)?|don['’]t\s+use|do\s+not\s+use|never\s+use|not\s+recommend(?:ed)?"
    r"|steer\s+clear\s+of|skip\s+[`a-zA-Z0-9_.-]+|drop\s+[`a-zA-Z0-9_.-]+|deprecated|against\s+using|overkill)\b",
    re.IGNORECASE,
)

_INSTEAD_OF_RE = re.compile(
    r"\b(?:use|prefer|choose|switch\s+to|opt\s+for)\s+`?([A-Za-z][A-Za-z0-9._+-]{1,35})`?"
    r"\s+(?:instead\s+of|rather\s+than|over)\s+`?([A-Za-z][A-Za-z0-9._+-]{1,35})`?",
    re.IGNORECASE,
)

_GENERIC_CODE_TOKENS: frozenset[str] = frozenset(
    {
        "true", "false", "none", "null", "self", "cls", "return", "def", "class",
        "import", "from", "pass", "break", "continue", "args", "kwargs", "data",
        "item", "items", "value", "values", "key", "keys", "result", "results",
        "str", "int", "float", "bool", "dict", "list", "set", "tuple", "any",
        "var", "let", "const", "function", "async", "await", "http", "https",
    }
)


@dataclass(slots=True)
class _ChatMeta:
    chat_id: str
    source: str
    title: str
    started: str | None
    updated: str | None
    n_msgs: int
    topic_id: int | None
    workspace: str | None
    anchor_dt: datetime | None
    url: str = ""


@dataclass(slots=True)
class _Recommendation:
    source: str
    chat_id: str
    polarity: str
    sentence: str
    entities: list[str] = field(default_factory=list)


@dataclass(slots=True)
class _MentionRecord:
    mention_id: str
    kind: str
    chat_id: str
    source: str
    chat_title: str
    canvas_id: str | None
    canvas_title: str | None
    ts_raw: str | None
    dt: datetime
    snippet: str
    context_text: str
    idx: int = 0


def _parse_ts(raw: str | None) -> datetime | None:
    if not raw:
        return None
    text = str(raw).strip()
    if not text:
        return None
    try:
        num = float(text)
        if num > 1e12:
            num /= 1000.0
        if math.isfinite(num) and 0 < num < 4.1e9:
            return datetime.fromtimestamp(num, tz=timezone.utc)
    except (ValueError, OverflowError, OSError):
        pass

    normalized = text.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(normalized)
        return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
    except ValueError:
        pass

    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(text[:19], fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def _iso_utc(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


_URL_RE = re.compile(r"https?://\S+|www\.\S+", re.IGNORECASE)
_NOISE_STOPWORDS: frozenset[str] = frozenset({
    "https", "http", "www", "wikipedia", "wiki", "org", "com", "net", "edu", "gov",
    "html", "htm", "php", "asp", "aspx", "jsp", "pdf", "jpg", "jpeg", "png", "gif",
    "youtube", "youtu", "reddit", "github", "gitlab", "google", "gemini", "chatgpt",
    "claude", "gpt", "openai", "anthropic", "perplexity", "notebooklm", "antigravity",
    "like", "something", "already", "really", "actually", "hows", "crazy", "just",
    "thing", "things", "want", "need", "know", "think", "make", "kind", "sort",
    "maybe", "pretty", "much", "also", "even", "still", "well", "here", "there",
    "yeah", "okay", "sure", "please", "thanks", "thank", "hello", "hey", "dont",
    "cant", "wont", "doesnt", "didnt", "thats", "whats", "youre", "ive", "ill",
    "could", "would", "should", "might", "about", "around", "through", "because",
    "before", "after", "between", "using", "used", "uses", "have", "been", "being",
    "were", "this", "that", "these", "those", "what", "which", "when", "where",
    "your", "their", "some", "most", "more", "less", "many", "other", "another",
    "each", "every", "both", "either", "only", "very", "quite", "rather", "almost",
    "enough", "ever", "never", "always", "often", "sometimes", "usually", "again",
    "back", "down", "over", "away", "then", "than", "today", "tomorrow", "yesterday",
    "question", "answer", "chat", "chats", "message", "messages", "prompt", "prompts",
    "ahve", "does", "doing", "done", "going", "good", "great", "help", "idea", "ideas",
    "look", "looking", "looks", "right", "said", "same", "saying", "says", "seem",
    "seems", "take", "taking", "tell", "telling", "time", "times", "trying", "work",
    "working", "works", "write", "writing", "based", "check", "checked", "checking", "link", "page", "site", "url",
})

_UNKNOWN_PLATFORMS: frozenset[str] = frozenset({
    "", "unknown", "file", "import", "imported", "web", "chat", "none", "null", "other",
})

_PLATFORM_ALIASES: dict[str, str] = {
    "gemini": "gemini",
    "google-gemini": "gemini",
    "google_gemini": "gemini",
    "google gemini": "gemini",
    "gemini-web": "gemini",
    "gemini_web": "gemini",
    "gemini-app": "gemini",
    "gemini_app": "gemini",
    "gemini-export": "gemini",
    "gemini_export": "gemini",
    "bard": "gemini",
    "aistudio": "gemini",
    "ai-studio": "gemini",
    "ai_studio": "gemini",
    "claude": "claude",
    "anthropic": "claude",
    "claude-web": "claude",
    "claude_web": "claude",
    "claude-app": "claude",
    "claude_app": "claude",
    "claude-code": "claude",
    "claude_code": "claude",
    "claude-desktop": "claude",
    "claude_desktop": "claude",
    "claude-export": "claude",
    "claude_export": "claude",
    "chatgpt": "chatgpt",
    "openai": "chatgpt",
    "gpt": "chatgpt",
    "gpt4": "chatgpt",
    "gpt-4": "chatgpt",
    "gpt-4o": "chatgpt",
    "chatgpt-web": "chatgpt",
    "chatgpt_web": "chatgpt",
    "chatgpt-export": "chatgpt",
    "chatgpt_export": "chatgpt",
    "cursor": "cursor",
    "cursor-ide": "cursor",
    "cursor_ide": "cursor",
    "perplexity": "perplexity",
    "perplexity-ai": "perplexity",
    "perplexity_ai": "perplexity",
    "notebooklm": "notebooklm",
    "notebook-lm": "notebooklm",
    "notebook_lm": "notebooklm",
    "antigravity": "antigravity",
    "anti-gravity": "antigravity",
    "anti_gravity": "antigravity",
    "copilot": "copilot",
    "github-copilot": "copilot",
    "github_copilot": "copilot",
    "grok": "grok",
    "xai": "grok",
    "deepseek": "deepseek",
    "deep-seek": "deepseek",
    "deep_seek": "deepseek",
    "mistral": "mistral",
    "le-chat": "mistral",
    "le_chat": "mistral",
}

_URL_PLATFORM_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"^https?://(?:[^/]*\.)?(?:gemini\.google\.com|aistudio\.google\.com)(?:/|$)", re.IGNORECASE), "gemini"),
    (re.compile(r"^https?://(?:[^/]*\.)?claude\.ai(?:/|$)", re.IGNORECASE), "claude"),
    (re.compile(r"^https?://(?:[^/]*\.)?(?:chatgpt\.com|chat\.openai\.com)(?:/|$)", re.IGNORECASE), "chatgpt"),
    (re.compile(r"^https?://(?:[^/]*\.)?perplexity\.ai(?:/|$)", re.IGNORECASE), "perplexity"),
    (re.compile(r"^https?://(?:[^/]*\.)?notebooklm\.google\.com(?:/|$)", re.IGNORECASE), "notebooklm"),
    (re.compile(r"^https?://(?:[^/]*\.)?grok\.com(?:/|$)", re.IGNORECASE), "grok"),
    (re.compile(r"^https?://(?:[^/]*\.)?chat\.deepseek\.com(?:/|$)", re.IGNORECASE), "deepseek"),
)

_AGENT_LOG_NOISE_RE = re.compile(
    r"\b(?:"
    r"logged\s+successfully|"
    r"parent\s+agent|"
    r"drafts\s+again|"
    r"subagent\s+completed|"
    r"task\s+completed\s+successfully|"
    r"heartbeat\s+check"
    r")\b",
    re.IGNORECASE,
)


def _canonical_platform(source: str | None, url: str | None = None) -> str:
    """Normalize a chat source/URL to a canonical lowercase platform identifier.

    Returns an empty string if the platform is missing or generic/unknown.
    If the chat URL unambiguously identifies a hosted AI platform domain, that
    host takes precedence so mis-tagged imports cannot masquerade as a different
    platform.
    """
    raw_url = str(url or "").strip()
    if raw_url:
        for pat, plat in _URL_PLATFORM_PATTERNS:
            if pat.search(raw_url):
                return plat

    raw = re.sub(r"\s+", " ", str(source or "").strip().lower())
    if not raw or raw in _UNKNOWN_PLATFORMS:
        return ""
    if raw in _PLATFORM_ALIASES:
        return _PLATFORM_ALIASES[raw]
    for prefix, canonical in (
        ("gemini", "gemini"),
        ("claude", "claude"),
        ("chatgpt", "chatgpt"),
        ("openai", "chatgpt"),
        ("perplexity", "perplexity"),
        ("notebooklm", "notebooklm"),
        ("antigravity", "antigravity"),
        ("cursor", "cursor"),
        ("deepseek", "deepseek"),
        ("copilot", "copilot"),
    ):
        if raw.startswith((f"{prefix}-", f"{prefix}_", f"{prefix} ")):
            return canonical
    return raw


def _is_agent_log_noise(text: str | None) -> bool:
    """Return True if text matches obvious Antigravity/agent log-noise patterns."""
    if not text:
        return False
    return bool(_AGENT_LOG_NOISE_RE.search(str(text)))


def _tokenize(text: str, exclude: frozenset[str] | set[str] | None = None) -> list[str]:
    if not text:
        return []
    cleaned = _URL_RE.sub(" ", strip_ui_chrome(text)).lower()
    cleaned = re.sub(r"\b[\w.-]+\.(?:py|js|ts|html|css|json|md|txt|csv|log|db)\b", " ", cleaned)
    tokens: list[str] = []
    for raw in _TOKEN_RE.findall(cleaned):
        tok = raw.strip(".-_+#")
        if len(tok) < 3 or tok.isdigit() or tok in _STOPWORDS or tok in _NOISE_STOPWORDS:
            continue
        if is_artifact_token(tok):
            continue
        if exclude and tok in exclude:
            continue
        tokens.append(tok)
    return tokens


def _build_tfidf_vectors(
    docs_tokens: list[list[str]],
) -> tuple[list[dict[str, float]], dict[str, float]]:
    n_docs = len(docs_tokens)
    if n_docs == 0:
        return [], {}

    df: Counter[str] = Counter()
    for toks in docs_tokens:
        df.update(set(toks))

    idf: dict[str, float] = {
        term: math.log((1.0 + n_docs) / (1.0 + freq)) + 1.0
        for term, freq in df.items()
    }

    vectors: list[dict[str, float]] = []
    for toks in docs_tokens:
        if not toks:
            vectors.append({})
            continue
        tf = Counter(toks)
        total = float(len(toks))
        vec: dict[str, float] = {}
        norm_sq = 0.0
        for term, count in tf.items():
            weight = (1.0 + math.log(count)) / total * idf[term]
            vec[term] = weight
            norm_sq += weight * weight
        norm = math.sqrt(norm_sq)
        if norm > 0.0:
            inv = 1.0 / norm
            vec = {t: w * inv for t, w in vec.items()}
        vectors.append(vec)

    return vectors, idf


def _cosine_sim(vec_a: dict[str, float], vec_b: dict[str, float]) -> float:
    if not vec_a or not vec_b:
        return 0.0
    if len(vec_a) > len(vec_b):
        vec_a, vec_b = vec_b, vec_a
    dot = 0.0
    for term, weight in vec_a.items():
        other = vec_b.get(term)
        if other is not None:
            dot += weight * other
    return max(0.0, min(1.0, dot))


def _average_vectors(vectors: list[dict[str, float]]) -> dict[str, float]:
    if not vectors:
        return {}
    acc: defaultdict[str, float] = defaultdict(float)
    for vec in vectors:
        for term, weight in vec.items():
            acc[term] += weight
    norm_sq = sum(w * w for w in acc.values())
    if norm_sq <= 0.0:
        return {}
    inv = 1.0 / math.sqrt(norm_sq)
    return {t: w * inv for t, w in acc.items()}


def _normalize_entity_key(name: str) -> str:
    return re.sub(r"\s+", " ", name.strip()).lower()


def _clean_code_token(raw: str) -> str | None:
    tok = raw.strip().strip("()[]{}.,;:'\"")
    if not tok or len(tok) < 2 or len(tok) > 50 or " " in tok:
        return None
    low = tok.lower()
    if low in _GENERIC_CODE_TOKENS or low in _STOPWORDS or tok.isdigit():
        return None
    if not re.search(r"[a-zA-Z]", tok):
        return None
    return tok


class CouncilComparator:
    """Discover parallel multi-AI sessions and diff consensus vs. divergence."""

    def __init__(self, con: sqlite3.Connection) -> None:
        self.con = con

    def _chats_url_col(self) -> str:
        try:
            cols = {str(r[1]).lower() for r in self.con.execute("PRAGMA table_info(chats)").fetchall()}
            return "url" if "url" in cols else "''"
        except sqlite3.Error:
            return "''"

    def _chats_cols(self) -> set[str]:
        try:
            return {str(r[1]).lower() for r in self.con.execute("PRAGMA table_info(chats)").fetchall()}
        except sqlite3.Error:
            return set()

    def _load_chats(self, workspace: str | None = None) -> list[_ChatMeta]:
        cols = self._chats_cols()
        if not cols or "id" not in cols:
            return []
        params: list[Any] = []
        where = ""
        if workspace and "workspace" in cols:
            where = "WHERE workspace = ?"
            params.append(workspace)
        src_col = "source" if "source" in cols else "''"
        title_col = "title" if "title" in cols else "''"
        started_col = "started" if "started" in cols else "NULL"
        updated_col = "updated" if "updated" in cols else "NULL"
        n_msgs_col = "n_msgs" if "n_msgs" in cols else "0"
        topic_col = "topic_id" if "topic_id" in cols else "NULL"
        ws_col = "workspace" if "workspace" in cols else "NULL"
        url_col = "url" if "url" in cols else "''"
        try:
            rows = self.con.execute(
                f"SELECT id, {src_col}, {title_col}, {started_col}, {updated_col}, {n_msgs_col}, {topic_col}, {ws_col}, {url_col} FROM chats {where}",
                params,
            ).fetchall()
        except sqlite3.OperationalError:
            return []
        out: list[_ChatMeta] = []
        for r in rows:
            dt = _parse_ts(r[3]) or _parse_ts(r[4])
            out.append(
                _ChatMeta(
                    chat_id=str(r[0]),
                    source=str(r[1] or ""),
                    title=str(r[2] or ""),
                    started=r[3],
                    updated=r[4],
                    n_msgs=int(r[5] or 0),
                    topic_id=r[6],
                    workspace=r[7],
                    anchor_dt=dt,
                    url=str(r[8] or ""),
                )
            )
        return out

    def _load_chats_by_ids(self, chat_ids: list[str]) -> dict[str, _ChatMeta]:
        if not chat_ids:
            return {}
        cols = self._chats_cols()
        if not cols or "id" not in cols:
            return {}
        src_col = "source" if "source" in cols else "''"
        title_col = "title" if "title" in cols else "''"
        started_col = "started" if "started" in cols else "NULL"
        updated_col = "updated" if "updated" in cols else "NULL"
        n_msgs_col = "n_msgs" if "n_msgs" in cols else "0"
        topic_col = "topic_id" if "topic_id" in cols else "NULL"
        ws_col = "workspace" if "workspace" in cols else "NULL"
        url_col = "url" if "url" in cols else "''"
        rows: list[Any] = []
        try:
            for off in range(0, len(chat_ids), 500):
                batch = chat_ids[off : off + 500]
                placeholders = ",".join("?" for _ in batch)
                rows.extend(
                    self.con.execute(
                        f"SELECT id, {src_col}, {title_col}, {started_col}, {updated_col}, {n_msgs_col}, {topic_col}, {ws_col}, {url_col} FROM chats WHERE id IN ({placeholders})",
                        batch,
                    ).fetchall()
                )
        except sqlite3.OperationalError:
            return {}
        out: dict[str, _ChatMeta] = {}
        for r in rows:
            cid = str(r[0])
            out[cid] = _ChatMeta(
                chat_id=cid,
                source=str(r[1] or ""),
                title=str(r[2] or ""),
                started=r[3],
                updated=r[4],
                n_msgs=int(r[5] or 0),
                topic_id=r[6],
                workspace=r[7],
                anchor_dt=_parse_ts(r[3]) or _parse_ts(r[4]),
                url=str(r[8] or ""),
            )
        return out

    def _load_opening_prompts(self, chat_ids: list[str]) -> dict[str, str]:
        if not chat_ids:
            return {}
        prompts: dict[str, str] = {}
        try:
            for off in range(0, len(chat_ids), 500):
                batch = chat_ids[off : off + 500]
                placeholders = ",".join("?" for _ in batch)
                rows = self.con.execute(
                    f"""SELECT m.chat_id, m.role, m.text
                        FROM messages m
                        JOIN (
                            SELECT chat_id, MIN(idx) AS min_idx
                            FROM messages
                            WHERE chat_id IN ({placeholders}) AND LOWER(role) IN ('user', 'human')
                            GROUP BY chat_id
                        ) fm ON m.chat_id = fm.chat_id AND m.idx = fm.min_idx""",
                    batch,
                ).fetchall()
                for cid, role, text in rows:
                    cid_s = str(cid)
                    if cid_s in prompts:
                        continue
                    txt = decompress_text(text).strip()
                    if txt:
                        prompts[cid_s] = txt[:600]
        except sqlite3.OperationalError:
            return prompts
        return prompts

    def _load_assistant_turns(self, chat_ids: list[str]) -> dict[str, list[str]]:
        if not chat_ids:
            return {}
        turns: dict[str, list[str]] = defaultdict(list)
        try:
            for off in range(0, len(chat_ids), 500):
                batch = chat_ids[off : off + 500]
                placeholders = ",".join("?" for _ in batch)
                rows = self.con.execute(
                    f"SELECT chat_id, role, text FROM messages WHERE chat_id IN ({placeholders}) ORDER BY idx ASC",
                    batch,
                ).fetchall()
                for cid, role, text in rows:
                    txt = decompress_text(text)
                    if str(role or "").lower() in _ASSISTANT_ROLES and txt.strip():
                        turns[str(cid)].append(txt)
        except sqlite3.OperationalError:
            return turns
        return turns

    def _extract_entities_from_text(self, text: str) -> dict[str, dict[str, Any]]:
        entities: dict[str, dict[str, Any]] = {}

        def _add(display: str, kind: str) -> None:
            key = _normalize_entity_key(display)
            if not key or len(key) < 2 or key in _STOPWORDS:
                return
            if key not in entities:
                entities[key] = {"display": display, "kind": kind, "count": 1}
            else:
                entities[key]["count"] += 1

        for pat in _PKG_PATTERNS:
            for m in pat.finditer(text):
                tok = _clean_code_token(m.group(1))
                if tok:
                    _add(tok, "package")

        for m in _INLINE_CODE_RE.finditer(text):
            tok = _clean_code_token(m.group(1))
            if tok:
                _add(tok, "code")

        for m in _PROPER_NOUN_RE.finditer(text):
            val = m.group(1).strip()
            if val in _NON_ENTITY_CAPITALIZED or len(val) < 2:
                continue
            _add(val, "entity")

        return entities

    def _extract_recommendations(
        self,
        turns: list[str],
        source: str,
        chat_id: str,
        known_entities: set[str],
    ) -> tuple[list[_Recommendation], list[tuple[str, str, str, str, str]]]:
        recs: list[_Recommendation] = []
        replacements: list[tuple[str, str, str, str, str]] = []
        for turn in turns:
            for sent in _SENTENCE_SPLIT_RE.split(turn):
                s = sent.strip()
                if len(s) < 12 or len(s) > 400:
                    continue
                for m in _INSTEAD_OF_RE.finditer(s):
                    pref = _normalize_entity_key(m.group(1))
                    rej = _normalize_entity_key(m.group(2))
                    if pref and rej and pref != rej:
                        replacements.append((source, chat_id, pref, rej, s))
                has_pos = bool(_POSITIVE_CUE_RE.search(s))
                has_neg = bool(_NEGATIVE_CUE_RE.search(s))
                if not has_pos and not has_neg:
                    continue
                s_low = s.lower()
                matched_ents = [e for e in known_entities if len(e) >= 3 and e in s_low][:6]
                if has_neg:
                    recs.append(_Recommendation(source=source, chat_id=chat_id, polarity="negative", sentence=s, entities=matched_ents))
                if has_pos and not has_neg:
                    recs.append(_Recommendation(source=source, chat_id=chat_id, polarity="positive", sentence=s, entities=matched_ents))
        return recs, replacements

    @staticmethod
    def _select_primary_kind(kinds: Counter[str]) -> str:
        for preferred in ("package", "code", "entity"):
            if kinds.get(preferred, 0) > 0:
                return preferred
        return kinds.most_common(1)[0][0] if kinds else "entity"

    @staticmethod
    def _detect_divergences(
        all_recs: list[_Recommendation],
        explicit_replacements: list[tuple[str, str, str, str, str]],
        entity_display: dict[str, Counter[str]],
        entity_kinds: dict[str, Counter[str]],
    ) -> list[dict[str, Any]]:
        pos_by_ent: dict[str, list[_Recommendation]] = defaultdict(list)
        neg_by_ent: dict[str, list[_Recommendation]] = defaultdict(list)
        for rec in all_recs:
            for ent in rec.entities:
                if rec.polarity == "positive":
                    pos_by_ent[ent].append(rec)
                else:
                    neg_by_ent[ent].append(rec)

        divergences: list[dict[str, Any]] = []
        seen_keys: set[str] = set()

        for ent in sorted(set(pos_by_ent.keys()) & set(neg_by_ent.keys())):
            pos_srcs = {r.source for r in pos_by_ent[ent]}
            neg_srcs = {r.source for r in neg_by_ent[ent]}
            if pos_srcs == neg_srcs and len(pos_srcs) == 1:
                continue
            disp = entity_display[ent].most_common(1)[0][0] if entity_display.get(ent) else ent
            divergences.append(
                {
                    "type": "polarity_conflict",
                    "entity": disp,
                    "positive_sources": sorted(pos_srcs),
                    "negative_sources": sorted(neg_srcs),
                    "positive_evidence": [r.sentence for r in pos_by_ent[ent][:2]],
                    "negative_evidence": [r.sentence for r in neg_by_ent[ent][:2]],
                }
            )
            seen_keys.add(ent)

        for src, cid, pref, rej, sent in explicit_replacements:
            key = f"{pref}->{rej}"
            if key in seen_keys:
                continue
            seen_keys.add(key)
            divergences.append(
                {
                    "type": "alternative_preference",
                    "source": src,
                    "chat_id": cid,
                    "preferred": pref,
                    "rejected": rej,
                    "evidence": sent,
                }
            )
        return divergences

    def find_parallel_sessions(
        self,
        window_hours: int = 48,
        min_sim: float = 0.25,
        limit: int = 8,
        workspace: str | None = None,
    ) -> list[dict[str, Any]]:
        if window_hours <= 0 or limit <= 0:
            return []

        chats = self._load_chats(workspace=workspace)
        eligible: list[_ChatMeta] = []
        platforms: list[str] = []
        for c in chats:
            if c.anchor_dt is None:
                continue
            plat = _canonical_platform(c.source, c.url)
            if not plat or plat in _UNKNOWN_PLATFORMS:
                continue
            if _is_agent_log_noise(c.title):
                continue
            eligible.append(c)
            platforms.append(plat)

        if len(eligible) < 2 or len(set(platforms)) < 2:
            return []

        opening_prompts = self._load_opening_prompts([c.chat_id for c in eligible])
        docs_tokens = [
            _tokenize(f"{c.title} {c.title} {opening_prompts.get(c.chat_id, '')}")
            for c in eligible
        ]
        vectors, _ = _build_tfidf_vectors(docs_tokens)

        order = sorted(range(len(eligible)), key=lambda i: eligible[i].anchor_dt)  # type: ignore[arg-type]
        max_delta_sec = float(window_hours) * 3600.0

        edges: list[tuple[float, int, int]] = []
        adj: defaultdict[int, list[tuple[int, float]]] = defaultdict(list)

        for pos_a, idx_a in enumerate(order):
            vec_a = vectors[idx_a]
            if not vec_a:
                continue
            dt_a = eligible[idx_a].anchor_dt
            plat_a = platforms[idx_a]
            assert dt_a is not None
            for pos_b in range(pos_a + 1, len(order)):
                idx_b = order[pos_b]
                dt_b = eligible[idx_b].anchor_dt
                assert dt_b is not None
                if (dt_b - dt_a).total_seconds() > max_delta_sec:
                    break
                if platforms[idx_b] == plat_a:
                    continue
                sim = _cosine_sim(vec_a, vectors[idx_b])
                if sim >= min_sim:
                    edges.append((sim, idx_a, idx_b))
                    adj[idx_a].append((idx_b, sim))
                    adj[idx_b].append((idx_a, sim))

        if not edges:
            return []

        edges.sort(key=lambda item: item[0], reverse=True)
        assigned: set[int] = set()
        groups: list[dict[str, Any]] = []

        for sim_seed, u, v in edges:
            if u in assigned or v in assigned:
                continue
            if platforms[u] == platforms[v]:
                continue
            cluster = [u, v]
            cluster_set = {u, v}
            cluster_dts = [eligible[u].anchor_dt, eligible[v].anchor_dt]
            assert cluster_dts[0] is not None and cluster_dts[1] is not None

            candidates: dict[int, float] = {}
            for member in (u, v):
                for nbr, edge_sim in adj[member]:
                    if nbr not in assigned and nbr not in cluster_set:
                        if nbr not in candidates or edge_sim > candidates[nbr]:
                            candidates[nbr] = edge_sim

            for cand, _ in sorted(candidates.items(), key=lambda kv: kv[1], reverse=True):
                cand_dt = eligible[cand].anchor_dt
                assert cand_dt is not None
                if (max(*cluster_dts, cand_dt) - min(*cluster_dts, cand_dt)).total_seconds() > max_delta_sec:
                    continue
                centroid = _average_vectors([vectors[m] for m in cluster])
                if _cosine_sim(centroid, vectors[cand]) >= min_sim:
                    cluster.append(cand)
                    cluster_set.add(cand)
                    cluster_dts.append(cand_dt)

            distinct_platforms = sorted(
                {platforms[m] for m in cluster if platforms[m] and platforms[m] not in _UNKNOWN_PLATFORMS}
            )
            if len(distinct_platforms) < 2:
                continue

            pair_sims = [
                _cosine_sim(vectors[cluster[i]], vectors[cluster[j]])
                for i in range(len(cluster))
                for j in range(i + 1, len(cluster))
                if platforms[cluster[i]] != platforms[cluster[j]]
            ]
            if not pair_sims:
                continue

            assigned.update(cluster_set)
            avg_sim = sum(pair_sims) / len(pair_sims)
            centroid = _average_vectors([vectors[m] for m in cluster])
            term_df: Counter[str] = Counter()
            for m in cluster:
                term_df.update(vectors[m].keys())
            shared_candidates = [t for t, df in term_df.items() if df >= 2]
            if not shared_candidates:
                shared_candidates = list(centroid.keys())
            shared_terms = sorted(
                shared_candidates,
                key=lambda t: (term_df[t], centroid.get(t, 0.0)),
                reverse=True,
            )[:6]
            cluster_members = sorted(
                ((eligible[m], platforms[m]) for m in cluster),
                key=lambda pair: pair[0].anchor_dt or datetime.min.replace(tzinfo=timezone.utc),
            )
            actual_platforms = sorted({plat for _, plat in cluster_members if plat and plat not in _UNKNOWN_PLATFORMS})
            if len(actual_platforms) < 2:
                continue
            groups.append(
                {
                    "sources": actual_platforms,
                    "source_count": len(actual_platforms),
                    "platform_badge": " + ".join(actual_platforms),
                    "chat_ids": [c.chat_id for c, _ in cluster_members],
                    "avg_similarity": round(avg_sim, 4),
                    "shared_keywords": shared_terms,
                    "chats": [
                        {
                            "id": c.chat_id,
                            "source": plat,
                            "title": c.title,
                            "url": c.url or "",
                            "started": c.started,
                            "opening_prompt": opening_prompts.get(c.chat_id, "")[:240],
                        }
                        for c, plat in cluster_members
                    ],
                }
            )

        groups.sort(key=lambda g: (g["source_count"], g["avg_similarity"]), reverse=True)
        return groups[:limit]

    def compare(self, chat_ids: list[str]) -> dict[str, Any]:
        ordered_ids = list(dict.fromkeys(cid for cid in chat_ids if cid))
        meta_map = self._load_chats_by_ids(ordered_ids)
        present_ids = [cid for cid in ordered_ids if cid in meta_map]
        if not present_ids:
            return {
                "chat_ids": ordered_ids,
                "sources": [],
                "distinct_platforms": [],
                "platform_count": 0,
                "is_multi_platform": False,
                "platform_badge": "",
                "consensus": [],
                "unique_by_source": {},
                "divergences": [],
                "answer_similarity": 0.0,
                "stance_summaries": [],
                "summary": {
                    "consensus_count": 0,
                    "unique_count": 0,
                    "divergence_count": 0,
                    "answer_similarity": 0.0,
                },
            }

        assistant_texts = self._load_assistant_turns(present_ids)
        chat_platforms = {
            cid: (_canonical_platform(meta_map[cid].source, meta_map[cid].url) or "unknown")
            for cid in present_ids
        }
        distinct_platforms = sorted(
            {p for p in chat_platforms.values() if p and p not in _UNKNOWN_PLATFORMS}
        )
        use_chat_bucket = len(distinct_platforms) < 2 and len(present_ids) >= 2
        short_prefixes = {f"{chat_platforms[cid]}:{cid[:8]}" for cid in present_ids}
        use_full_cid_bucket = use_chat_bucket and len(short_prefixes) < len(present_ids)

        def _bucket_for(cid: str) -> str:
            plat = chat_platforms[cid]
            if not use_chat_bucket:
                return plat
            return f"{plat}:{cid}" if use_full_cid_bucket else f"{plat}:{cid[:8]}"

        entity_display: dict[str, Counter[str]] = defaultdict(Counter)
        entity_kinds: dict[str, Counter[str]] = defaultdict(Counter)
        entity_sources: dict[str, set[str]] = defaultdict(set)
        entity_mentions: dict[str, Counter[str]] = defaultdict(Counter)
        all_recs: list[_Recommendation] = []
        explicit_replacements: list[tuple[str, str, str, str, str]] = []

        for cid in present_ids:
            meta = meta_map[cid]
            bucket = _bucket_for(cid)
            turns = assistant_texts.get(cid, [])
            joined = "\n\n".join(turns)
            extracted = self._extract_entities_from_text(joined)
            for norm_key, info in extracted.items():
                entity_display[norm_key][info["display"]] += info["count"]
                entity_kinds[norm_key][info["kind"]] += info["count"]
                entity_sources[norm_key].add(bucket)
                entity_mentions[norm_key][bucket] += info["count"]
            recs, reps = self._extract_recommendations(turns, bucket, cid, set(extracted.keys()))
            all_recs.extend(recs)
            explicit_replacements.extend(reps)

        all_buckets = sorted({_bucket_for(cid) for cid in present_ids})

        consensus: list[dict[str, Any]] = []
        unique_by_source: dict[str, list[dict[str, Any]]] = {b: [] for b in all_buckets}

        for norm_key, srcs in entity_sources.items():
            display = entity_display[norm_key].most_common(1)[0][0]
            kind = self._select_primary_kind(entity_kinds[norm_key])
            total_mentions = sum(entity_mentions[norm_key].values())
            if len(srcs) >= 2:
                consensus.append(
                    {
                        "entity": display,
                        "kind": kind,
                        "sources": sorted(srcs),
                        "total_mentions": total_mentions,
                    }
                )
            elif len(srcs) == 1:
                only_src = next(iter(srcs))
                unique_by_source[only_src].append(
                    {"entity": display, "kind": kind, "mentions": total_mentions}
                )

        consensus.sort(key=lambda x: (len(x["sources"]), x["total_mentions"]), reverse=True)
        for src in unique_by_source:
            unique_by_source[src].sort(key=lambda x: x["mentions"], reverse=True)

        divergences = self._detect_divergences(all_recs, explicit_replacements, entity_display, entity_kinds)
        unique_total = sum(len(v) for v in unique_by_source.values())

        ans_docs = [_tokenize(" ".join(assistant_texts.get(cid, []))) for cid in present_ids]
        ans_vecs, _ = _build_tfidf_vectors(ans_docs)
        ans_sims = [
            _cosine_sim(ans_vecs[i], ans_vecs[j])
            for i in range(len(present_ids))
            for j in range(i + 1, len(present_ids))
        ]
        answer_similarity = round(sum(ans_sims) / len(ans_sims), 4) if ans_sims else 0.0
        stance_summaries: list[dict[str, str]] = []
        for cid in present_ids:
            meta = meta_map[cid]
            turns = assistant_texts.get(cid, [])
            joined = strip_ui_chrome(" ".join(turns)).strip()
            snippet = " ".join(joined.split())[:280]
            if len(joined) > 280:
                snippet = snippet.rstrip() + "..."
            stance_summaries.append({
                "chat_id": cid,
                "source": chat_platforms[cid],
                "title": meta.title or cid,
                "stance_summary": snippet,
            })

        return {
            "chat_ids": present_ids,
            "sources": all_buckets,
            "distinct_platforms": distinct_platforms,
            "platform_count": len(distinct_platforms),
            "is_multi_platform": len(distinct_platforms) >= 2,
            "platform_badge": " + ".join(distinct_platforms),
            "consensus": consensus[:30],
            "unique_by_source": {k: v[:20] for k, v in unique_by_source.items()},
            "divergences": divergences[:20],
            "answer_similarity": answer_similarity,
            "stance_summaries": stance_summaries,
            "summary": {
                "consensus_count": len(consensus),
                "unique_count": unique_total,
                "divergence_count": len(divergences),
                "answer_similarity": answer_similarity,
            },
        }


class ConceptLineageEngine:
    """E4 — Concept Time-Machine & Semantic Drift Scrubber."""

    def __init__(self, con: sqlite3.Connection) -> None:
        self.con = con

    def build_timeline(
        self,
        term: str,
        window_size: int = 3,
        workspace: str | None = None,
        drift_threshold: float = 0.45,
    ) -> dict[str, Any]:
        clean_term = (term or "").strip()
        if not clean_term:
            return {
                "term": "",
                "mention_count": 0,
                "window_count": 0,
                "window_drifts": [],
                "eras": [],
                "inflection_points": [],
                "linked_canvases": [],
            }

        w_size = max(1, int(window_size))
        term_low = clean_term.lower()
        escaped = term_low.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        like_pat = f"%{escaped}%"
        mentions: list[_MentionRecord] = []

        params: list[Any] = [like_pat]
        ws_clause = ""
        if workspace:
            ws_clause = " AND c.workspace = ?"
            params.append(workspace)

        try:
            rows = list(
                self.con.execute(
                    f"""
                    SELECT m.chat_id, m.idx, m.ts, m.text, c.source, c.title, c.started, c.updated
                    FROM messages m
                    JOIN chats c ON c.id = m.chat_id
                    WHERE typeof(m.text) = 'text' AND LOWER(m.text) LIKE ? ESCAPE '\\'{ws_clause}
                    ORDER BY COALESCE(m.ts, c.started, c.updated, '') ASC, m.idx ASC
                    """,
                    params,
                ).fetchall()
            )
            has_blobs = self.con.execute("SELECT 1 FROM messages WHERE typeof(text) = 'blob' LIMIT 1").fetchone()
            if has_blobs:
                blob_cids: list[str] | None = None
                try:
                    fts_term = '"' + clean_term.replace('"', '""') + '"'
                    fts_rows = self.con.execute(
                        "SELECT DISTINCT chat_id FROM chunks_fts WHERE chunks_fts MATCH ? LIMIT 200",
                        (fts_term,),
                    ).fetchall()
                    blob_cids = [str(fr[0]) for fr in fts_rows if fr[0]]
                except sqlite3.OperationalError:
                    blob_cids = None

                if blob_cids is None or blob_cids:
                    b_where = ["typeof(m.text) = 'blob'"]
                    b_params: list[Any] = []
                    if blob_cids:
                        ph = ",".join("?" for _ in blob_cids)
                        b_where.append(f"m.chat_id IN ({ph})")
                        b_params.extend(blob_cids)
                    if workspace:
                        b_where.append("c.workspace = ?")
                        b_params.append(workspace)
                    b_params.append(2000)
                    blob_cur = self.con.execute(
                        f"""
                        SELECT m.chat_id, m.idx, m.ts, m.text, c.source, c.title, c.started, c.updated
                        FROM messages m
                        JOIN chats c ON c.id = m.chat_id
                        WHERE {' AND '.join(b_where)}
                        ORDER BY COALESCE(m.ts, c.started, c.updated, '') DESC, m.idx ASC
                        LIMIT ?
                        """,
                        b_params,
                    )
                    for br in blob_cur:
                        dec = decompress_text(br[3])
                        if term_low in dec.lower():
                            rows.append((br[0], br[1], br[2], dec, br[4], br[5], br[6], br[7]))
        except sqlite3.OperationalError:
            rows = []

        for r in rows:
            dt = _parse_ts(r[2]) or _parse_ts(r[6]) or _parse_ts(r[7]) or datetime(1970, 1, 1, tzinfo=timezone.utc)
            txt = decompress_text(r[3])
            mentions.append(
                _MentionRecord(
                    mention_id=f"msg:{r[0]}:{r[1]}",
                    kind="message",
                    chat_id=str(r[0]),
                    source=str(r[4] or ""),
                    chat_title=str(r[5] or ""),
                    canvas_id=None,
                    canvas_title=None,
                    ts_raw=r[2] or r[6] or r[7],
                    dt=dt,
                    snippet=txt[:220],
                    context_text=txt,
                    idx=int(r[1] or 0),
                )
            )

        c_params: list[Any] = [like_pat, like_pat]
        c_ws = ""
        if workspace:
            c_ws = " AND c.workspace = ?"
            c_params.append(workspace)

        try:
            c_rows = list(
                self.con.execute(
                    f"""
                    SELECT cv.id, cv.chat_id, cv.title, cv.content, cv.updated, c.source, c.title
                    FROM canvases cv
                    LEFT JOIN chats c ON c.id = cv.chat_id
                    WHERE (
                        (typeof(cv.title) = 'text' AND LOWER(cv.title) LIKE ? ESCAPE '\\')
                        OR (typeof(cv.content) = 'text' AND LOWER(cv.content) LIKE ? ESCAPE '\\')
                    ){c_ws}
                    ORDER BY COALESCE(cv.updated, '') ASC
                    """,
                    c_params,
                ).fetchall()
            )
            has_cv_blobs = self.con.execute(
                "SELECT 1 FROM canvases WHERE typeof(content) = 'blob' OR typeof(title) = 'blob' LIMIT 1"
            ).fetchone()
            if has_cv_blobs:
                cb_params: list[Any] = [workspace] if workspace else []
                cb_params.append(500)
                seen_cv_ids = {str(r[0]) for r in c_rows}
                for br in self.con.execute(
                    f"""
                    SELECT cv.id, cv.chat_id, cv.title, cv.content, cv.updated, c.source, c.title
                    FROM canvases cv
                    LEFT JOIN chats c ON c.id = cv.chat_id
                    WHERE (typeof(cv.content) = 'blob' OR typeof(cv.title) = 'blob'){c_ws}
                    ORDER BY COALESCE(cv.updated, '') DESC
                    LIMIT ?
                    """,
                    cb_params,
                ):
                    if str(br[0]) in seen_cv_ids:
                        continue
                    t_dec = decompress_text(br[2])
                    c_dec = decompress_text(br[3])
                    if term_low in t_dec.lower() or term_low in c_dec.lower():
                        c_rows.append((br[0], br[1], t_dec, c_dec, br[4], br[5], br[6]))
        except sqlite3.OperationalError:
            c_rows = []

        for r in c_rows:
            dt = _parse_ts(r[4]) or datetime(1970, 1, 1, tzinfo=timezone.utc)
            cv_title = decompress_text(r[2])
            cv_content = decompress_text(r[3])
            txt = f"{cv_title} {cv_content}".strip()
            mentions.append(
                _MentionRecord(
                    mention_id=f"canvas:{r[0]}",
                    kind="canvas",
                    chat_id=str(r[1] or ""),
                    source=str(r[5] or "canvas"),
                    chat_title=str(r[6] or ""),
                    canvas_id=str(r[0]),
                    canvas_title=cv_title,
                    ts_raw=r[4],
                    dt=dt,
                    snippet=txt[:220],
                    context_text=txt,
                )
            )

        mentions.sort(key=lambda m: (m.dt, m.idx))
        if not mentions:
            return {
                "term": clean_term,
                "mention_count": 0,
                "window_count": 0,
                "window_drifts": [],
                "eras": [],
                "inflection_points": [],
                "linked_canvases": [],
            }

        exclude = set(_tokenize(clean_term))
        docs_tokens = [_tokenize(m.context_text, exclude=exclude) for m in mentions]
        vectors, _ = _build_tfidf_vectors(docs_tokens)

        windows: list[list[int]] = [
            list(range(i, min(i + w_size, len(mentions))))
            for i in range(0, len(mentions), w_size)
        ]
        centroids = [_average_vectors([vectors[idx] for idx in win]) for win in windows]

        inflection_points: list[dict[str, Any]] = []
        era_boundaries: list[int] = [0]
        drifts: list[float] = [0.0]

        for w_idx in range(1, len(windows)):
            if not centroids[w_idx - 1] or not centroids[w_idx]:
                drift = 0.0
            else:
                drift = round(1.0 - _cosine_sim(centroids[w_idx - 1], centroids[w_idx]), 4)
            drifts.append(drift)
            if drift >= drift_threshold:
                first_m = mentions[windows[w_idx][0]]
                inflection_points.append(
                    {
                        "window_index": w_idx,
                        "timestamp": _iso_utc(first_m.dt),
                        "drift_score": drift,
                        "chat_id": first_m.chat_id,
                        "chat_title": first_m.chat_title,
                    }
                )
                era_boundaries.append(w_idx)

        era_boundaries.append(len(windows))

        # Compute c-TF-IDF per era
        era_token_lists: list[list[str]] = []
        era_ranges: list[tuple[int, int]] = []
        for b_idx in range(len(era_boundaries) - 1):
            w_start = era_boundaries[b_idx]
            w_end = era_boundaries[b_idx + 1]
            m_indices = [idx for wi in range(w_start, w_end) for idx in windows[wi]]
            era_ranges.append((m_indices[0], m_indices[-1]))
            toks = [t for idx in m_indices for t in docs_tokens[idx]]
            era_token_lists.append(toks)

        era_vecs, _ = _build_tfidf_vectors(era_token_lists)
        eras: list[dict[str, Any]] = []
        all_canvases: list[dict[str, Any]] = []
        seen_cv: set[str] = set()

        for e_idx, (m_start, m_end) in enumerate(era_ranges):
            slice_m = mentions[m_start : m_end + 1]
            keywords = [k for k, _ in sorted(era_vecs[e_idx].items(), key=lambda kv: kv[1], reverse=True)[:8]]
            era_canvases: list[dict[str, Any]] = []
            for m in slice_m:
                if m.canvas_id and m.canvas_id not in seen_cv:
                    seen_cv.add(m.canvas_id)
                    cv_entry = {"canvas_id": m.canvas_id, "title": m.canvas_title, "updated": _iso_utc(m.dt)}
                    era_canvases.append(cv_entry)
                    all_canvases.append(cv_entry)
            eras.append(
                {
                    "era_index": e_idx + 1,
                    "start": _iso_utc(slice_m[0].dt),
                    "end": _iso_utc(slice_m[-1].dt),
                    "mention_count": len(slice_m),
                    "keywords": keywords,
                    "canvases": era_canvases,
                    "sample_snippet": slice_m[0].snippet,
                }
            )

        return {
            "term": clean_term,
            "mention_count": len(mentions),
            "window_count": len(windows),
            "window_drifts": drifts,
            "inflection_points": inflection_points,
            "eras": eras,
            "linked_canvases": all_canvases,
        }
