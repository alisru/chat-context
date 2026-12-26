"""Production Ideal Local CPU/SQLite Search Engine (Chat Context v2.2.0).

Unified retrieval spine adapted to Chat Context's SQLite schema (`chats`, `chunks`,
`chunks_fts`, `canvases_fts`, `term_aliases`):
  1. Pre-index & query hygiene (`clean_hygiene_text`, `expand_fts_text`)
  2. Offline parenthetical acronym mining (`extract_acronyms_from_db`)
  3. Deterministic 4-lane intent router (`classify_intent_lane`)
  4. Punctuation-safe SQLite FTS5 + trigram typo rescue + bounded BM25+ / SDM
  5. Mean-only ABTT (`pc_weight=0.0`) + int8 oversampling funnel -> float32 rescore
  6. Pure-ABTT coverage-guarded GeneralQPP abstention (`check_qpp_abstention`)
  7. Guard-band OS-CFAR dynamic sizing (`os_cfar_cutoff`)
  8. Graceful lexical-only degradation when embeddings are unavailable or fail
"""
from __future__ import annotations

import logging
import math
import re
import sqlite3
import threading
import time

_logger = logging.getLogger(__name__)
_FTS_LOGGED_KEYS: Set[Tuple[str, str]] = set()


def _log_fts_error_once(con: sqlite3.Connection, table: str, exc: Exception) -> None:
    try:
        db_row = con.execute("PRAGMA database_list").fetchone()
        db_name = str(db_row[2] or db_row[1]) if db_row else "unknown"
    except Exception:
        db_name = "unknown"
    key = (table, f"{type(exc).__name__}:{exc}")
    if key not in _FTS_LOGGED_KEYS:
        _FTS_LOGGED_KEYS.add(key)
        _logger.warning("FTS5 MATCH degraded (%s :: %s): %s: %s", db_name, table, type(exc).__name__, exc)
from collections import Counter, defaultdict
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

import numpy as np

from .text_hygiene import clean_display_snippet, sanitize_title, strip_chunk_framing, strip_ui_chrome

try:
    from .storage_codec import decompress_text as _decompress_text, reconstruct_chunks as _reconstruct_chunks
except Exception:  # pragma: no cover
    def _decompress_text(val: Any) -> str:
        if val is None:
            return ""
        if isinstance(val, (bytes, bytearray, memoryview)):
            return bytes(val).decode("utf-8", errors="replace")
        return str(val)

    def _reconstruct_chunks(con: Any, chunk_ids: Iterable[int]) -> Dict[int, str]:
        return {}


def _resolve_chunk_rows(
    con: sqlite3.Connection, rows: Sequence[Tuple[Any, Any, Any, Any]]
) -> List[Tuple[int, str, int, str]]:
    """Decode zlib-compressed chunk texts and reconstruct span-pointer chunks when text is empty."""
    decoded: List[Tuple[int, str, int, str]] = []
    empty_ids: List[int] = []
    for r in rows:
        rid, cid, cidx_num = int(r[0]), str(r[1]), int(r[2])
        txt = _decompress_text(r[3])
        if not txt:
            empty_ids.append(rid)
        decoded.append((rid, cid, cidx_num, txt))
    if empty_ids:
        try:
            recon = _reconstruct_chunks(con, empty_ids)
        except Exception:
            recon = {}
        if recon:
            decoded = [
                (rid, cid, cidx_num, recon.get(rid, txt) if not txt else txt)
                for rid, cid, cidx_num, txt in decoded
            ]
    return decoded

# =============================================================================
# 1. HYGIENE, NORMALIZATION & TOKENIZATION
# =============================================================================

_PRIOR_CTX_RE = re.compile(
    r"\[Prior Context[^\]]*\][\s\S]*?(?:\[/Prior Context\]|$)",
    flags=re.IGNORECASE,
)

_UI_CHROME_INLINE_RE = re.compile(
    r"(?:Finished thinking|Thoughts\s+expand_more|Thinking it through\.{0,3}|"
    r"Show thinking|Hide thinking|You said:?|Gemini said:?|ChatGPT said:?|Claude said:?|"
    r"That's a great question!|Let's break this down systematically for|"
    r"This block is not supported on your current device yet\.?|"
    r"Using skill:\s*[\w\-]+|Listed files in the local workspace directory\.?|"
    r"Audit real world price fairness ran on [A-Za-z]+\s+\d+,\s*\d+:\d+\s*[AP]M)",
    flags=re.IGNORECASE,
)

_OPENER_PHRASES_RE = re.compile(
    r"\b(?:oh\s+right|okay\s+so|okay\s+ignore\s+that|yeah\s+sure|sounds\s+good)\b",
    flags=re.IGNORECASE,
)

# Split DOM-glued contractions like "folderI've" -> "folder I've" without splitting CamelCase like "FastMCP"
_DOM_CONTRACTION_GLUE_RE = re.compile(r"([a-z])(I['’](?:ve|m|ll|d))\b")

_CONTRACTIONS: List[Tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b([a-z]+)['’]ve\b", re.I), r"\1 have"),
    (re.compile(r"\b([a-z]+)['’]ll\b", re.I), r"\1 will"),
    (re.compile(r"\b([a-z]+)['’]re\b", re.I), r"\1 are"),
    (re.compile(r"\b([a-z]+)['’]d\b", re.I), r"\1 would"),
    (re.compile(r"\bcan['’]t\b", re.I), "can not"),
    (re.compile(r"\bwon['’]t\b", re.I), "will not"),
    (re.compile(r"\b([a-z]+)n['’]t\b", re.I), r"\1 not"),
    (re.compile(r"\b([a-z]+)['’]s\b", re.I), r"\1"),
    (re.compile(r"\bi['’]m\b", re.I), "I am"),
    (re.compile(r"\bdont\b", re.I), "do not"),
    (re.compile(r"\bcant\b", re.I), "can not"),
    (re.compile(r"\bwont\b", re.I), "will not"),
    (re.compile(r"\bdidnt\b", re.I), "did not"),
    (re.compile(r"\bisnt\b", re.I), "is not"),
    (re.compile(r"\barent\b", re.I), "are not"),
    (re.compile(r"\bdoesnt\b", re.I), "does not"),
    (re.compile(r"\bshouldnt\b", re.I), "should not"),
    (re.compile(r"\bwouldnt\b", re.I), "would not"),
    (re.compile(r"\bcouldnt\b", re.I), "could not"),
    (re.compile(r"\bhavent\b", re.I), "have not"),
    (re.compile(r"\bhasnt\b", re.I), "has not"),
    (re.compile(r"\bhadnt\b", re.I), "had not"),
    (re.compile(r"\bwasnt\b", re.I), "was not"),
    (re.compile(r"\bwerent\b", re.I), "were not"),
    (re.compile(r"\byoure\b", re.I), "you are"),
    (re.compile(r"\btheyre\b", re.I), "they are"),
    (re.compile(r"\bweve\b", re.I), "we have"),
    (re.compile(r"\bthats\b", re.I), "that is"),
    (re.compile(r"\btheres\b", re.I), "there is"),
    (re.compile(r"\bwhats\b", re.I), "what is"),
    (re.compile(r"\bive\b", re.I), "I have"),
    (re.compile(r"\bim\b", re.I), "I am"),
]

_STOPWORDS: Set[str] = {
    "a", "an", "and", "are", "as", "at", "be", "been", "being", "but", "by",
    "can", "could", "did", "do", "does", "doing", "done", "for", "from", "had",
    "has", "have", "he", "her", "here", "hers", "him", "his", "how", "i", "if",
    "in", "into", "is", "it", "its", "just", "let", "me", "more", "most", "my",
    "no", "not", "now", "of", "oh", "ok", "okay", "on", "or", "our", "out",
    "over", "re", "right", "s", "she", "should", "so", "some", "such", "t",
    "than", "that", "the", "their", "them", "then", "there", "these", "they",
    "this", "those", "to", "too", "up", "us", "ve", "ll", "m", "d", "very",
    "was", "we", "were", "what", "when", "where", "which", "while", "who",
    "why", "will", "with", "would", "you", "your", "yes", "yeah", "don",
    "doesn", "didn", "won", "couldn", "isn", "aren",
}

WORKFLOW_META_WORDS: Set[str] = {
    "research", "agent", "agents", "ten", "five", "three", "wave", "pass",
    "session", "note", "case", "batch", "phase", "slice", "review", "check",
    "compare", "outline", "summarize", "run", "using", "via", "new", "use",
}

_VERSION_RE = re.compile(r"^v?\d+(?:\.\d+)+$", re.I)
_CODE_CUE_RE = re.compile(
    r"(?:[A-Za-z0-9_]+/[A-Za-z0-9_./-]+|_[a-z0-9]+_[a-z0-9_]+|\.[a-z]{2,3}\b|::|\(\)|\b[A-Z]{2,4}\d{2,4}\b)"
)
_CODE_IDENT_RE = re.compile(r"[A-Za-z0-9_]+(?:[/.:-][A-Za-z0-9_]+)+")
_TEMPORAL_CUE_RE = re.compile(
    r"\b(latest|recent|newest|today|yesterday|last\s+week|this\s+month|"
    r"january|february|march|april|may|june|july|august|september|october|november|december|"
    r"202[4-9])\b",
    re.I,
)
_TEMPORAL_PURE_CUES: Set[str] = {
    "latest", "recent", "newest", "today", "yesterday", "last", "week", "month",
}
_ACRONYM_PARENS_1 = re.compile(r"\b([A-Z]{2,6})\s*\(([A-Za-z][A-Za-z0-9\-\s]{4,60})\)")
_ACRONYM_PARENS_2 = re.compile(
    r"\b([A-Z][A-Za-z0-9\-]+(?:\s+[A-Z][A-Za-z0-9\-]+){1,5})\s*\(([A-Z]{2,6})\)"
)
_ROLE_PREFIX_RE = re.compile(r"^\s*(?:\[Chat:[^\]]+\]\s*)?\[(user|assistant)\]", re.I)


def strip_prior_context(text: str) -> Tuple[str, float]:
    """Strip `[Prior Context]...[/Prior Context]` and return `(clean_text, contamination_ratio)`."""
    if not text:
        return "", 0.0
    if "[prior context" not in text.lower():
        return text, 0.0
    cleaned = _PRIOR_CTX_RE.sub(" ", text)
    raw_len = max(1, len(text.strip()))
    clean_len = len(cleaned.strip())
    contam = max(0.0, min(1.0, 1.0 - (clean_len / float(raw_len))))
    return cleaned, contam


def clean_hygiene_text(text: str, strip_openers: bool = True) -> str:
    """Strip `[Prior Context]`, UI chrome, expand contractions (preserving CamelCase), normalize whitespace."""
    if not text:
        return ""
    s, _ = strip_prior_context(str(text))
    s = strip_ui_chrome(strip_chunk_framing(s))
    s = _UI_CHROME_INLINE_RE.sub(" ", s)
    s = _DOM_CONTRACTION_GLUE_RE.sub(r"\1 \2", s)
    for pat, repl in _CONTRACTIONS:
        s = pat.sub(repl, s)
    if strip_openers:
        s = _OPENER_PHRASES_RE.sub(" ", s)
    return re.sub(r"\s+", " ", s).strip()


def expand_fts_text(text: str) -> str:
    """Prepare cleaned text for FTS5 `porter unicode61` indexing (preserving code sub-parts)."""
    cleaned = clean_hygiene_text(text, strip_openers=True)
    if not cleaned:
        return ""
    extras: List[str] = []
    for m in _CODE_IDENT_RE.finditer(cleaned):
        ident = m.group(0).lower()
        parts = [p for p in re.split(r"[/._:-]+", ident) if len(p) >= 2]
        if parts:
            extras.extend(parts)
    for m in re.finditer(r"_[a-z0-9]+(?:_[a-z0-9]+)+", cleaned, re.I):
        ident = m.group(0).lower()
        parts = [p for p in ident.split("_") if len(p) >= 2]
        extras.extend(parts)
    if extras:
        return cleaned + " " + " ".join(extras)
    return cleaned


def light_stem(word: str) -> str:
    """Fast deterministic English suffix stemmer (zero external dependencies)."""
    w = word.lower()
    if len(w) <= 3 or "/" in w or "_" in w or "." in w:
        return w
    for suffix, repl, min_stem in (
        ("ational", "ate", 3),
        ("ization", "ize", 3),
        ("fulness", "ful", 3),
        ("iveness", "ive", 3),
        ("icating", "ic", 3),
        ("ing", "", 4),
        ("ied", "y", 3),
        ("ies", "y", 3),
        ("ed", "", 4),
        ("ic", "y", 5),
        ("ical", "y", 4),
        ("tion", "t", 4),
        ("ment", "", 4),
        ("ness", "", 4),
        ("able", "", 4),
        ("ible", "", 4),
        ("ers", "", 4),
        ("es", "", 4),
        ("s", "", 4),
    ):
        if w.endswith(suffix) and len(w) - len(suffix) >= min_stem:
            base = w[: -len(suffix)] + repl
            if (
                suffix == "ing"
                and len(base) >= 4
                and base[-1] == base[-2]
                and base[-1] not in ("l", "s", "z", "d", "f")
            ):
                base = base[:-1]
            return base
    return w


def tokenize_clean(text: str, keep_code_ident: bool = True) -> List[str]:
    """Punctuation-safe, contraction-safe tokenizer preserving code identifiers and sub-parts."""
    cleaned = clean_hygiene_text(text, strip_openers=True)
    tokens: List[str] = []
    for raw in cleaned.split():
        tok = raw.strip(".,;:!?\"'()[]{}<>")
        if not tok:
            continue
        low = tok.lower()
        if keep_code_ident and ("/" in low or "_" in low or low.endswith(".py") or low.endswith(".js")):
            tokens.append(low)
            for part in re.split(r"[/._:-]+", low):
                if len(part) >= 2 and part not in _STOPWORDS:
                    tokens.append(part)
        else:
            if _VERSION_RE.match(low):
                tokens.append(low)
                continue
            for part in re.findall(r"[a-z0-9]+", low):
                if (part.isdigit() or len(part) >= 2) and part not in _STOPWORDS:
                    tokens.append(part)
    return tokens


def token_damp_weight(tok: str) -> float:
    """Soft-damp version numbers and cross-project workflow buzzwords instead of deleting."""
    low = (tok or "").lower()
    if _VERSION_RE.match(low):
        return 0.20
    if low in WORKFLOW_META_WORDS:
        return 0.25
    return 1.0


def phonetic_norm(w: str) -> str:
    """Acoustic-phonetic normalizer (PARAGON-HQI) for consonant-equivalent typos."""
    s = w.lower()
    s = s.replace("ph", "f").replace("ck", "k").replace("qu", "k").replace("ch", "k")
    s = s.replace("c", "k").replace("z", "s").replace("y", "i")
    out: List[str] = []
    for ch in s:
        if not out or out[-1] != ch:
            out.append(ch)
    return "".join(out)


def consonant_skeleton(w: str) -> str:
    """Vowel-stripped phonetic consonant skeleton for jargon typo rescue."""
    pn = phonetic_norm(w)
    if len(pn) <= 2:
        return pn
    skel = [ch for ch in pn if ch not in "aeiou"]
    return "".join(skel) if skel else pn


def damerau_levenshtein(a: str, b: str) -> int:
    """Optimal string alignment (Damerau-Levenshtein) distance with adjacent transpositions."""
    la, lb = len(a), len(b)
    if a == b:
        return 0
    if la == 0:
        return lb
    if lb == 0:
        return la
    prev2 = list(range(lb + 1))
    prev1 = [1] + [0] * lb
    for j in range(1, lb + 1):
        prev1[j] = min(prev2[j] + 1, prev1[j - 1] + 1, prev2[j - 1] + (0 if a[0] == b[j - 1] else 1))
    for i in range(2, la + 1):
        curr = [i] + [0] * lb
        ai, aim1 = a[i - 1], a[i - 2]
        for j in range(1, lb + 1):
            val = min(prev1[j] + 1, curr[j - 1] + 1, prev1[j - 1] + (0 if ai == b[j - 1] else 1))
            if j > 1 and ai == b[j - 2] and aim1 == b[j - 1]:
                tv = prev2[j - 2] + 1
                if tv < val:
                    val = tv
            curr[j] = val
        prev2, prev1 = prev1, curr
    return prev1[lb]


# =============================================================================
# 2. OFFLINE ACRONYM MINING, INTENT ROUTER, OS-CFAR & GENERALQPP ABSTENTION
# =============================================================================

def _initials_match(acr: str, phrase: str) -> bool:
    words = [w for w in re.split(r"[\s\-]+", phrase.strip()) if w]
    if len(words) < len(acr):
        return False
    initials = "".join(w[0].upper() for w in words[: len(acr)])
    return initials == acr.upper()


def extract_acronyms_from_db(
    con: sqlite3.Connection,
    persist: bool = True,
    max_chunks: int = 10000,
    scan_chunks: bool = True,
) -> Dict[str, str]:
    """Mine parenthetical acronyms (`IRM (Infinitesimal Reality Math)`) from SQLite into `term_aliases`."""
    acronyms: Dict[str, str] = {}
    discovered: Dict[str, Tuple[str, Optional[str]]] = {}

    # Load existing term_aliases if the table exists
    has_table = False
    try:
        rows = con.execute("SELECT acronym, expansion FROM term_aliases").fetchall()
        has_table = True
        for r in rows:
            if r[0] and r[1]:
                acronyms[str(r[0]).lower()] = str(r[1]).lower()
    except sqlite3.OperationalError:
        has_table = False

    def _scan_text(txt: str, chat_id: Optional[str]) -> None:
        if not txt or "(" not in txt:
            return
        clean_body, _ = strip_prior_context(txt)
        for m in _ACRONYM_PARENS_1.finditer(clean_body):
            acr, phrase = m.group(1).strip(), m.group(2).strip()
            if _initials_match(acr, phrase):
                low_a, low_p = acr.lower(), phrase.lower()
                acronyms[low_a] = low_p
                discovered[low_a] = (low_p, chat_id)
        for m in _ACRONYM_PARENS_2.finditer(clean_body):
            phrase, acr = m.group(1).strip(), m.group(2).strip()
            if _initials_match(acr, phrase):
                low_a, low_p = acr.lower(), phrase.lower()
                acronyms[low_a] = low_p
                discovered[low_a] = (low_p, chat_id)

    try:
        for r in con.execute("SELECT id, title FROM chats WHERE title IS NOT NULL").fetchall():
            _scan_text(str(r[1]), str(r[0]))
    except sqlite3.OperationalError:
        pass

    if scan_chunks:
        scanned_chunk_rows = 0
        try:
            for r in con.execute(
                "SELECT chat_id, text FROM chunks WHERE text LIKE '%(%' LIMIT ?",
                (int(max_chunks),),
            ).fetchall():
                _scan_text(_decompress_text(r[1]), str(r[0]))
                scanned_chunk_rows += 1
        except sqlite3.OperationalError:
            pass
        if scanned_chunk_rows < max(50, int(max_chunks) // 10):
            try:
                for r in con.execute(
                    "SELECT chat_id, text FROM messages LIMIT ?",
                    (int(max_chunks),),
                ).fetchall():
                    _scan_text(_decompress_text(r[1]), str(r[0]))
            except sqlite3.OperationalError:
                pass

    if persist and has_table and discovered:
        now_ts = time.time()
        try:
            con.executemany(
                """
                INSERT INTO term_aliases (acronym, expansion, source_chat_id, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(acronym) DO UPDATE SET
                    expansion = excluded.expansion,
                    source_chat_id = COALESCE(excluded.source_chat_id, term_aliases.source_chat_id),
                    updated_at = excluded.updated_at
                """,
                [(acr, exp, cid, now_ts) for acr, (exp, cid) in discovered.items()],
            )
            con.commit()
        except sqlite3.Error:
            pass

    return acronyms


def classify_intent_lane(
    query: str,
    mode: str = "hybrid",
    titles_lower: Optional[Iterable[str]] = None,
) -> str:
    """Deterministic 4-Lane Intent Router (< 0.05 ms).

    Returns one of: `EXACT_CODE`, `TEMPORAL`, `NAVIGATIONAL_TITLE`, `CONCEPTUAL`.
    """
    q_raw = (query or "").strip()
    if not q_raw:
        return "CONCEPTUAL"
    q_lower = clean_hygiene_text(q_raw, strip_openers=True).lower()
    q_toks = tokenize_clean(q_raw, keep_code_ident=True)
    if mode == "exact" or '"' in q_raw or _CODE_CUE_RE.search(q_raw):
        return "EXACT_CODE"
    if _TEMPORAL_CUE_RE.search(q_raw):
        return "TEMPORAL"
    if 1 <= len(q_toks) <= 4 and q_lower and titles_lower is not None:
        for tl in titles_lower:
            if not tl:
                continue
            if q_lower == tl or (len(q_toks) >= 2 and q_lower in tl and len(tl) <= len(q_lower) + 18):
                return "NAVIGATIONAL_TITLE"
    return "CONCEPTUAL"


def os_cfar_stats(sorted_desc: Sequence[float] | np.ndarray, guard_band: int = 45) -> Tuple[float, float, float]:
    """Compute Radar OS-CFAR background clutter `(median, q75, robust_sigma)` outside Guard Band."""
    arr = np.asarray(sorted_desc, dtype=np.float64)
    if arr.size:
        arr = arr[np.isfinite(arr)]
    n = len(arr)
    if n == 0:
        return 0.0, 0.0, 1e-4
    if n <= guard_band + 10:
        train = arr[n // 2 :]
    else:
        train = arr[guard_band:]
    q25, q50, q75 = np.percentile(train, [25, 50, 75])
    sigma = max((q75 - q25) / 1.349, float(np.std(train)) * 0.65, 1e-4)
    return float(q50), float(q75), float(sigma)


def os_cfar_cutoff(
    scores: Sequence[float] | np.ndarray,
    guard_band: int = 45,
    n_total: Optional[int] = None,
    k_sigma: float = 2.6,
    rel_floor: float = 0.20,
) -> float:
    """Compute Guard-Band OS-CFAR score threshold without clipping large 20-40 chat projects."""
    arr = np.asarray(scores, dtype=np.float64)
    if arr.size:
        arr = arr[np.isfinite(arr)]
    if len(arr) == 0:
        return 0.0
    desc = np.sort(arr)[::-1]
    top1 = float(desc[0])
    if n_total is not None and len(desc) < n_total:
        pad_n = min(int(n_total) - len(desc), 120)
        full = np.concatenate([desc, np.zeros(pad_n, dtype=np.float64)])
    else:
        full = desc
    _, q75, sig = os_cfar_stats(full, guard_band=guard_band)
    return float(max(q75 + k_sigma * sig, rel_floor * top1))


def evt_mdl_shannon_bits(z_score: float) -> float:
    """EVT-MDL Shannon information bits I_bits(z) = max(0, z)^2 / (2 ln 2)."""
    z_pos = max(0.0, float(z_score))
    return (z_pos * z_pos) / (2.0 * math.log(2.0))


def otsu_spectral_cutoff(scores_desc: Sequence[float] | np.ndarray, max_k: int = 50) -> int:
    """Parameter-free 1D Otsu spectral-cliff detector with flat-plateau protection."""
    arr = np.asarray(scores_desc, dtype=np.float64)
    if arr.size:
        arr = arr[np.isfinite(arr)]
    m = len(arr)
    if m <= 1:
        return m
    s_max, s_min = float(arr[0]), float(arr[-1])
    if s_max - s_min < 1e-6 * max(s_max, 1.0) or s_min >= 0.80 * s_max:
        return min(m, max_k)
    csum = np.cumsum(arr, dtype=np.float64)
    total = csum[-1]
    k = np.arange(1, m, dtype=np.float64)
    w1 = k / m
    w2 = 1.0 - w1
    mu1 = csum[:-1] / k
    mu2 = (total - csum[:-1]) / (m - k)
    between_var = w1 * w2 * ((mu1 - mu2) ** 2)
    return min(int(np.argmax(between_var)) + 1, max_k)


def check_qpp_abstention(
    dense_vals_desc: Sequence[float] | np.ndarray,
    d_med: float,
    d_sig: float,
    max_eff_cov: float,
    lex_top: float,
    lex_cov_min: float = 0.42,
    lex_top_min: float = 3.0,
    d_top1_min: float = 0.28,
    d_snr_min: float = 5.5,
    d_bimodal_min: float = 1.8,
    d_plateau_min: float = 4.8,
    phrase_matched: bool = False,
    n_corpus: int = 0,
) -> Tuple[bool, Dict[str, float]]:
    """Pure-ABTT distribution-shape GeneralQPP abstention + lexical coverage guard.

    Returns `(abstained, metrics_dict)`.
    """
    arr = np.asarray(dense_vals_desc, dtype=np.float64)
    if arr.size:
        arr = arr[np.isfinite(arr)]
    if len(arr) == 0:
        lex_strong = (max_eff_cov >= lex_cov_min and lex_top >= lex_top_min)
        return (not lex_strong), {
            "d_top1": 0.0,
            "d_peak_snr": 0.0,
            "d_bimodal_gap": 0.0,
            "d_plateau_gap": 0.0,
            "max_eff_cov": float(max_eff_cov),
        }

    d_top1 = float(arr[0])
    d_top3 = float(np.mean(arr[: min(3, len(arr))]))
    d_top5 = float(np.mean(arr[: min(5, len(arr))]))
    d_peak_snr = (d_top1 - d_med) / (d_sig + 1e-6)
    d_plateau_gap = (d_top5 - d_med) / (d_sig + 1e-6)
    d_mid = float(np.mean(arr[10 : min(30, len(arr))])) if len(arr) > 12 else d_med
    d_bimodal_gap = (d_top3 - d_mid) / (d_sig + 1e-6)

    lex_strong = (
        phrase_matched
        or (max_eff_cov >= lex_cov_min and lex_top >= lex_top_min)
        or (max_eff_cov >= 0.65 and lex_top >= 1.5)
    )
    d_info_bits = evt_mdl_shannon_bits(d_peak_snr)
    mdl_bits_floor = math.log2(max(int(n_corpus), 2)) if n_corpus > 0 else 0.0
    # Unified EVT-MDL Shannon-Bit Barrier: scales cleanly with corpus size N on zero-lexical queries
    evt_mdl_ok = True
    if n_corpus >= 256 and lex_top <= 0.0:
        evt_mdl_ok = d_info_bits >= (1.25 * mdl_bits_floor)

    dense_strong = (
        d_top1 >= d_top1_min
        and d_peak_snr >= d_snr_min
        and evt_mdl_ok
        and (d_bimodal_gap >= d_bimodal_min or d_plateau_gap >= d_plateau_min)
    )
    abstained = not (lex_strong or dense_strong)
    return abstained, {
        "d_top1": d_top1,
        "d_peak_snr": d_peak_snr,
        "d_bimodal_gap": d_bimodal_gap,
        "d_plateau_gap": d_plateau_gap,
        "d_info_bits": d_info_bits,
        "mdl_bits_floor": mdl_bits_floor,
        "max_eff_cov": float(max_eff_cov),
    }


def _parse_ts(val: Any) -> float:
    """Parse ISO date/timestamp string or numeric epoch into Unix timestamp."""
    if val is None or val == "":
        return 0.0
    if isinstance(val, (int, float)):
        fv = float(val)
        return fv if math.isfinite(fv) else 0.0
    s = str(val).strip()
    if not s:
        return 0.0
    try:
        fv = float(s)
        return fv if math.isfinite(fv) else 0.0
    except ValueError:
        pass
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:
        return 0.0


def _centered_snippet(raw_text: str, phrase_words: Sequence[str], terms: Sequence[str], max_chars: int = 280) -> str:
    """Return a clean display snippet centered on the matched phrase or highest-density term hit."""
    cleaned = clean_display_snippet(raw_text or "")
    if len(cleaned) <= max_chars:
        return cleaned
    low = cleaned.lower()
    hit_pos = -1
    if len(phrase_words) >= 2:
        for win in (len(phrase_words), min(4, len(phrase_words)), min(3, len(phrase_words)), 2):
            if win < 2:
                continue
            for i in range(0, len(phrase_words) - win + 1):
                sub = " ".join(phrase_words[i : i + win])
                p = low.find(sub)
                if p >= 0:
                    hit_pos = p
                    break
            if hit_pos >= 0:
                break
    if hit_pos < 0 and terms:
        for t in terms:
            if len(t) >= 2:
                p = low.find(t.lower())
                if p >= 0:
                    hit_pos = p
                    break
    if hit_pos < 0:
        return cleaned[:max_chars]
    start = max(0, hit_pos - max_chars // 3)
    if start > 0:
        sp = cleaned.find(" ", start)
        if sp != -1 and sp < hit_pos:
            start = sp + 1
    end = min(len(cleaned), start + max_chars)
    snippet = cleaned[start:end].strip()
    if start > 0:
        snippet = "…" + snippet
    if end < len(cleaned):
        snippet = snippet + "…"
    return snippet


def _infer_chunk_role(text: str) -> str:
    m = _ROLE_PREFIX_RE.match(text or "")
    if m:
        return m.group(1).lower()
    return "assistant"


def _smooth_arm_confidence(
    sorted_desc: np.ndarray, med: float, sig: float, has_code_prior: bool = False
) -> float:
    if len(sorted_desc) == 0 or sorted_desc[0] <= 0.0:
        return 0.0
    top1 = float(sorted_desc[0])
    top3 = float(np.mean(sorted_desc[: min(3, len(sorted_desc))]))
    sigma_max = max(0.0, (top1 - med) / (sig + 1e-6))
    wig = max(0.0, (top3 - med) / (sig + 1e-6))
    conf = 0.60 * math.log1p(sigma_max) + 0.40 * math.log1p(wig)
    if has_code_prior:
        conf += 0.45
    return conf


# =============================================================================
# 3. PRODUCTION SEARCH ENGINE (SQLite + NumPy)
# =============================================================================

class ProductionSearchEngine:
    """Production local CPU/SQLite search engine for Chat Context v2.2.6 (PARAGON-HQI upgrades)."""

    def __init__(
        self,
        guard_band: int = 45,
        int8_oversample: int = 250,
    ) -> None:
        self.guard_band = guard_band
        self.int8_oversample = int8_oversample
        self._cache_lock = threading.Lock()
        self._acronym_cache: Dict[str, Tuple[Tuple[int, int], float, Dict[str, str]]] = {}
        self._vocab_cache: Dict[str, Tuple[Tuple[int, int], Dict[str, Set[str]], Dict[str, Set[str]], Counter]] = {}
        self._phonetic_vocab_cache: Dict[str, Tuple[Tuple[int, int], Dict[str, List[str]], Dict[str, List[str]], Dict[str, str]]] = {}

    _MAX_CACHE_ENTRIES = 16

    @staticmethod
    def _db_cache_key(con: sqlite3.Connection) -> Optional[str]:
        try:
            row = con.execute("PRAGMA database_list").fetchone()
            if row and len(row) >= 3 and row[2]:
                return str(row[2])
        except sqlite3.Error:
            pass
        return None

    @staticmethod
    def _db_data_version(con: sqlite3.Connection) -> Tuple[int, int, int, int, int]:
        try:
            row = con.execute("PRAGMA data_version").fetchone()
            dv = int(row[0]) if row else 0
            mtime_ns = 0
            wal_mtime_ns = 0
            try:
                dl = con.execute("PRAGMA database_list").fetchone()
                db_file = str(dl[2] or "") if dl else ""
                if db_file:
                    import os as _os
                    mtime_ns = _os.stat(db_file).st_mtime_ns
                    try:
                        wal_mtime_ns = _os.stat(db_file + "-wal").st_mtime_ns
                    except OSError:
                        wal_mtime_ns = 0
            except OSError:
                mtime_ns = 0
            max_rid = 0
            cnt = 0
            try:
                cr = con.execute("SELECT MAX(rowid), COUNT(*) FROM chats").fetchone()
                if cr:
                    max_rid = int(cr[0] or 0)
                    cnt = int(cr[1] or 0)
            except sqlite3.Error:
                pass
            return (dv, wal_mtime_ns, mtime_ns, max_rid, cnt)
        except sqlite3.Error:
            return (0, 0, 0, 0, 0)

    @staticmethod
    def _build_phonetic_vocab(
        df_raw: Counter,
    ) -> Tuple[Dict[str, List[str]], Dict[str, List[str]], Dict[str, str]]:
        skel_to_words: Dict[str, List[str]] = defaultdict(list)
        pgram3_to_words: Dict[str, List[str]] = defaultdict(list)
        word_pnorm: Dict[str, str] = {}
        for w in df_raw:
            if len(w) < 4:
                continue
            pn = phonetic_norm(w)
            word_pnorm[w] = pn
            sk = consonant_skeleton(w)
            if len(sk) >= 3:
                skel_to_words[sk].append(w)
            if len(pn) >= 3:
                for j in range(len(pn) - 2):
                    pgram3_to_words[pn[j : j + 3]].append(w)
        return skel_to_words, pgram3_to_words, word_pnorm

    def _get_acronyms(self, con: sqlite3.Connection) -> Dict[str, str]:
        key = self._db_cache_key(con)
        ver = self._db_data_version(con)
        now = time.time()
        if key is not None:
            with self._cache_lock:
                cached = self._acronym_cache.get(key)
                if cached and cached[0] == ver and (now - cached[1]) < 300.0:
                    return cached[2]
        # Strictly read-only in live GET /api/search (zero chunk LIKE scan, zero write locks)
        acronyms = extract_acronyms_from_db(con, persist=False, scan_chunks=False)
        if key is not None:
            with self._cache_lock:
                if len(self._acronym_cache) >= self._MAX_CACHE_ENTRIES and key not in self._acronym_cache:
                    self._acronym_cache.pop(next(iter(self._acronym_cache)))
                self._acronym_cache[key] = (ver, now, acronyms)
        return acronyms

    def _get_trigram_vocab(
        self, con: sqlite3.Connection, n_chats: int = 0
    ) -> Tuple[Dict[str, Set[str]], Dict[str, Set[str]], Counter]:
        key = self._db_cache_key(con)
        ver = self._db_data_version(con)
        if key is not None:
            with self._cache_lock:
                cached = self._vocab_cache.get(key)
                if cached and cached[0] == ver:
                    return cached[1], cached[2], cached[3]

        trigram_to_words: Dict[str, Set[str]] = defaultdict(set)
        word_trigrams: Dict[str, Set[str]] = {}
        df_raw: Counter = Counter()

        try:
            for (title,) in con.execute("SELECT title FROM chats WHERE title IS NOT NULL").fetchall():
                seen: Set[str] = set()
                for t in tokenize_clean(str(title), keep_code_ident=False):
                    if t.isalpha() and len(t) >= 4:
                        seen.add(t)
                for w in seen:
                    df_raw[w] += 1
        except sqlite3.OperationalError:
            pass

        try:
            for (title,) in con.execute("SELECT title FROM canvases WHERE title IS NOT NULL LIMIT 2000").fetchall():
                seen = set()
                for t in tokenize_clean(str(title), keep_code_ident=False):
                    if t.isalpha() and len(t) >= 4:
                        seen.add(t)
                for w in seen:
                    df_raw[w] += 1
        except sqlite3.OperationalError:
            pass

        for w in df_raw:
            padded = f"^{w}$"
            tgs = {padded[j : j + 3] for j in range(len(padded) - 2)}
            word_trigrams[w] = tgs
            for tg in tgs:
                trigram_to_words[tg].add(w)

        skel_to_words, pgram3_to_words, word_pnorm = self._build_phonetic_vocab(df_raw)

        if key is not None:
            with self._cache_lock:
                if len(self._vocab_cache) >= self._MAX_CACHE_ENTRIES and key not in self._vocab_cache:
                    oldest = next(iter(self._vocab_cache))
                    self._vocab_cache.pop(oldest, None)
                    self._phonetic_vocab_cache.pop(oldest, None)
                self._vocab_cache[key] = (ver, trigram_to_words, word_trigrams, df_raw)
                self._phonetic_vocab_cache[key] = (ver, skel_to_words, pgram3_to_words, word_pnorm)
        return trigram_to_words, word_trigrams, df_raw

    def _get_phonetic_vocab(
        self, con: sqlite3.Connection, n_chats: int = 0
    ) -> Tuple[Dict[str, List[str]], Dict[str, List[str]], Dict[str, str]]:
        key = self._db_cache_key(con)
        ver = self._db_data_version(con)
        if key is not None:
            with self._cache_lock:
                cached = self._phonetic_vocab_cache.get(key)
                if cached and cached[0] == ver:
                    return cached[1], cached[2], cached[3]
            self._get_trigram_vocab(con, n_chats)
            with self._cache_lock:
                cached = self._phonetic_vocab_cache.get(key)
                if cached:
                    return cached[1], cached[2], cached[3]
            return {}, {}, {}
        _, _, df_raw = self._get_trigram_vocab(con, n_chats)
        return self._build_phonetic_vocab(df_raw)

    def _rescue_typo(
        self,
        token: str,
        trigram_to_words: Dict[str, Set[str]],
        word_trigrams: Dict[str, Set[str]],
        df_raw: Counter,
        skel_to_words: Optional[Dict[str, List[str]]] = None,
        pgram3_to_words: Optional[Dict[str, List[str]]] = None,
        word_pnorm: Optional[Dict[str, str]] = None,
    ) -> Optional[str]:
        if len(token) < 4 or not token.isalpha():
            return None
        padded = f"^{token}$"
        q_tgs = {padded[j : j + 3] for j in range(len(padded) - 2)}
        cand_counts: Counter = Counter()
        for tg in q_tgs:
            for w in trigram_to_words.get(tg, ()):
                cand_counts[w] += 1

        # Dual-tier acoustic-phonetic recall (PARAGON-HQI consonant skeleton + phonetic 3-grams)
        pn = phonetic_norm(token)
        sk = consonant_skeleton(token)
        if skel_to_words is not None and len(sk) >= 3:
            for w in skel_to_words.get(sk, ()):
                cand_counts[w] += 6
        if pgram3_to_words is not None and len(pn) >= 3:
            for j in range(len(pn) - 2):
                for w in pgram3_to_words.get(pn[j : j + 3], ()):
                    cand_counts[w] += 1

        if not cand_counts:
            return None

        best_word: Optional[str] = None
        best_score = 0.0
        lw, lpn = len(token), len(pn)
        for w, ov in cand_counts.most_common(30):
            lv = len(w)
            if abs(lv - lw) > max(2, int(0.32 * lv)):
                continue
            dl_raw = damerau_levenshtein(token, w)
            rsim = 1.0 - (dl_raw / max(lw, lv))
            vpn = word_pnorm.get(w) if word_pnorm is not None else phonetic_norm(w)
            dl_ph = damerau_levenshtein(pn, vpn)
            psim = 1.0 - (dl_ph / max(lpn, len(vpn), 1))
            eff_sim = rsim if rsim >= 0.78 else (0.60 * psim + 0.40 * rsim)

            w_tgs = word_trigrams.get(w)
            dice = (2.0 * len(q_tgs & w_tgs)) / (len(q_tgs) + len(w_tgs)) if w_tgs else 0.0

            passes_raw = (dl_raw <= 2 and dice >= 0.45)
            passes_phonetic = (rsim >= 0.55 and eff_sim >= 0.72 and (rsim >= 0.78 or psim >= 0.75))
            if passes_raw or passes_phonetic:
                sc = eff_sim * 5.0 + dice + 0.03 * math.log1p(df_raw.get(w, 1))
                if passes_raw and dl_raw <= 1:
                    sc += 0.6
                if sc > best_score:
                    best_score = sc
                    best_word = w
        return best_word

    def _fts_present_tokens(self, con: sqlite3.Connection, tokens: Sequence[str]) -> Set[str]:
        candidates: List[Tuple[str, str]] = []
        seen_safe: Set[str] = set()
        for tok in tokens:
            safe = re.sub(r"[^a-z0-9]", "", tok.lower())
            if len(safe) >= 2 and safe not in seen_safe:
                seen_safe.add(safe)
                candidates.append((tok, safe))
        if not candidates:
            return set()
        present: Set[str] = set()
        for off in range(0, len(candidates), 16):
            batch = candidates[off : off + 16]
            union_sql = " UNION ALL ".join(
                "SELECT ? WHERE EXISTS (SELECT 1 FROM chunks_fts WHERE chunks_fts MATCH ?)"
                for _ in batch
            )
            params: List[Any] = []
            for idx, (_tok, safe) in enumerate(batch):
                params.extend([idx, f'"{safe}"'])
            try:
                for (hit_idx,) in con.execute(union_sql, tuple(params)).fetchall():
                    present.add(batch[int(hit_idx)][1])
            except (sqlite3.OperationalError, sqlite3.DatabaseError) as _fts_exc:
                _log_fts_error_once(con, "chunks_fts", _fts_exc)
        return present

    def _fts_has_token(self, con: sqlite3.Connection, tok: str) -> bool:
        safe = re.sub(r"[^a-z0-9]", "", tok.lower())
        if len(safe) < 2:
            return False
        return safe in self._fts_present_tokens(con, [tok])

    def search(
        self,
        con: sqlite3.Connection,
        query: str,
        mode: str = "hybrid",
        limit: int = 20,
        offset: int = 0,
        group_by: str = "chat",
        source: Optional[str] = None,
        workspace: Optional[str] = None,
        topic_id: Optional[int] = None,
        must_contain: Optional[str] = None,
        min_score: float = 0.0,
        include_weak: bool = False,
        role: Optional[str] = None,
        since: Optional[str] = None,
        embed_fn: Optional[Callable[[str], np.ndarray]] = None,
        emb_ids: Optional[Sequence[Any]] = None,
        emb_mat: Optional[np.ndarray] = None,
        abtt_mean: Optional[np.ndarray] = None,
        emb_is_abtt_int8: bool = False,
        emb_scales: Optional[np.ndarray] = None,
        chunk_index: Optional[Tuple[Any, ...]] = None,
        pdx_index: Any = None,
    ) -> Dict[str, Any]:
        """Execute unified lexical + dense hybrid search against Chat Context SQLite."""
        q_raw = (query or "").strip()
        if len(q_raw) > 4000:
            q_raw = q_raw[:4000]
        empty_diag = {
            "lane": "CONCEPTUAL",
            "alpha_lex": 1.0 if mode == "exact" else 0.5,
            "rescued_typos": {},
            "expanded_acronyms": {},
            "qpp_abstained": False,
        }
        if not q_raw:
            return {"results": [], "total_count": 0, "degraded": None, "diagnostics": empty_diag}

        # Support chunk_index 3-tuple (ids, mat_i8, abtt_mean) or 4-tuple (ids, mat_i8, scales_f32, abtt_mean)
        if chunk_index is not None and emb_mat is None:
            if len(chunk_index) == 4:
                emb_ids, emb_mat, emb_scales, abtt_mean = chunk_index
            elif len(chunk_index) == 3:
                emb_ids, emb_mat, abtt_mean = chunk_index
            elif len(chunk_index) == 2:
                emb_ids, emb_mat = chunk_index

        # Load chat metadata matching filters
        where_clauses: List[str] = []
        where_params: List[Any] = []
        if source:
            where_clauses.append("LOWER(COALESCE(source, '')) = LOWER(?)")
            where_params.append(source)
        if workspace:
            where_clauses.append("COALESCE(workspace, 'default') = ?")
            where_params.append(workspace)
        if topic_id is not None:
            where_clauses.append("topic_id = ?")
            where_params.append(int(topic_id))
        where_sql = (" WHERE " + " AND ".join(where_clauses)) if where_clauses else ""

        try:
            chat_rows = con.execute(
                f"SELECT id, title, source, updated, topic_id, COALESCE(workspace, 'default'), "
                f"(emb IS NOT NULL AND length(emb) IN (388, 386, 1536, 768, 384)) FROM chats{where_sql}",
                tuple(where_params),
            ).fetchall()
        except sqlite3.OperationalError:
            return {"results": [], "total_count": 0, "degraded": None, "diagnostics": empty_diag}

        if not chat_rows:
            return {"results": [], "total_count": 0, "degraded": None, "diagnostics": empty_diag}

        since_ts = _parse_ts(since) if (since or "").strip() else 0.0
        role_filter = (role or "").strip().lower()
        if role_filter not in ("user", "assistant"):
            role_filter = ""

        chat_meta: Dict[str, Dict[str, Any]] = {}
        titles_lower: Dict[str, str] = {}
        max_ts = 0.0
        for r in chat_rows:
            cid = str(r[0])
            title = str(r[1] or "")
            ts = _parse_ts(r[3])
            if ts > max_ts:
                max_ts = ts
            if since_ts > 0.0 and ts < since_ts:
                continue
            chat_meta[cid] = {
                "id": cid,
                "title": title,
                "source": str(r[2] or ""),
                "updated": r[3],
                "ts": ts,
                "topic_id": r[4],
                "workspace": str(r[5] or "default"),
                "has_emb": bool(r[6]),
            }
            titles_lower[cid] = clean_hygiene_text(title, strip_openers=True).lower()

        if not chat_meta:
            return {"results": [], "total_count": 0, "degraded": None, "diagnostics": empty_diag}

        n_chats = len(chat_meta)
        allowed_cids = set(chat_meta.keys())
        if max_ts <= 0.0:
            max_ts = time.time()

        # 1. Intent Routing, Typo Rescue & Acronym Expansion
        raw_toks = tokenize_clean(q_raw, keep_code_ident=True)[:64]
        lane = classify_intent_lane(q_raw, mode=mode, titles_lower=titles_lower.values())
        acronyms = self._get_acronyms(con)

        rescued_typos: Dict[str, str] = {}
        expanded_acronyms: Dict[str, str] = {}
        concepts: List[Tuple[str, str, List[str], float]] = []
        seen_stems: Set[str] = set()
        rescued_toks: List[str] = []
        expanded_parts: List[str] = []

        vocab_loaded = False
        trigram_to_words: Dict[str, Set[str]] = {}
        word_trigrams: Dict[str, Set[str]] = {}
        df_raw_vocab: Counter = Counter()
        skel_to_words: Dict[str, List[str]] = {}
        pgram3_to_words: Dict[str, List[str]] = {}
        word_pnorm: Dict[str, str] = {}

        typo_candidates = [tok for tok in raw_toks if tok.isalpha() and len(tok) >= 4]
        fts_present = self._fts_present_tokens(con, typo_candidates) if typo_candidates else set()

        for tok in raw_toks:
            st = light_stem(tok)
            if st in seen_stems:
                continue

            eff_tok = tok
            if tok.isalpha() and len(tok) >= 4 and tok.lower() not in fts_present:
                if not vocab_loaded:
                    trigram_to_words, word_trigrams, df_raw_vocab = self._get_trigram_vocab(con, n_chats)
                    skel_to_words, pgram3_to_words, word_pnorm = self._get_phonetic_vocab(con, n_chats)
                    vocab_loaded = True
                if df_raw_vocab.get(tok, 0) == 0:
                    rescued = self._rescue_typo(
                        tok,
                        trigram_to_words,
                        word_trigrams,
                        df_raw_vocab,
                        skel_to_words=skel_to_words,
                        pgram3_to_words=pgram3_to_words,
                        word_pnorm=word_pnorm,
                    )
                    if rescued is not None and rescued != tok:
                        rescued_typos[tok] = rescued
                        eff_tok = rescued
                        st = light_stem(eff_tok)

            if st in seen_stems:
                continue
            seen_stems.add(st)

            alias_stems: List[str] = []
            if eff_tok in acronyms:
                exp_phrase = acronyms[eff_tok]
                expanded_acronyms[eff_tok] = exp_phrase
                expanded_parts.append(exp_phrase)
                for et in tokenize_clean(exp_phrase, keep_code_ident=False):
                    alias_stems.append(light_stem(et))

            w = token_damp_weight(eff_tok)
            if lane == "TEMPORAL" and eff_tok in _TEMPORAL_PURE_CUES:
                w = min(w, 0.15)
            concepts.append((eff_tok, st, alias_stems, w))
            rescued_toks.append(eff_tok)

        dom_terms = [c[0] for c in concepts if c[3] >= 0.5]
        emb_parts = (dom_terms if dom_terms else rescued_toks) + expanded_parts
        embed_text = " ".join(emb_parts) if emb_parts else clean_hygiene_text(q_raw, strip_openers=True)

        # 2. Lexical Arm (SQLite FTS5 tiered AND -> OR + canvases_fts + title hits; NEVER filters emb IS NOT NULL!)
        fts_terms: List[str] = []
        for eff_tok, _st, _al, _w in concepts:
            for p in re.findall(r"[a-z0-9]+", eff_tok):
                if len(p) >= 2:
                    fts_terms.append(p)
            if eff_tok in acronyms:
                for p in re.findall(r"[a-z0-9]+", acronyms[eff_tok]):
                    if len(p) >= 2:
                        fts_terms.append(p)
        fts_terms = list(dict.fromkeys(fts_terms))[:16]

        # Raw normalized phrase words (preserving stopwords & numbers like "3-4" or "0")
        raw_phrase_words: List[str] = [
            w for w in re.findall(r"[a-z0-9]+", clean_hygiene_text(q_raw, strip_openers=True).lower())
            if len(w) >= 2 or w.isdigit()
        ][:64]
        full_phrase_norm = " ".join(raw_phrase_words)
        sub_phrases_4 = [
            " ".join(raw_phrase_words[i : i + 4])
            for i in range(0, max(0, len(raw_phrase_words) - 3))
        ]
        sub_phrases_3 = [
            " ".join(raw_phrase_words[i : i + 3])
            for i in range(0, max(0, len(raw_phrase_words) - 2))
            if sum(1 for w in raw_phrase_words[i : i + 3] if w not in _STOPWORDS) >= 2
        ]

        cand_chunk_ids: List[int] = []
        seen_chunk_ids: Set[int] = set()
        phrase_hit_rids: Set[int] = set()

        # Tier 0: Exact contiguous phrase & NEAR rescue
        if len(raw_phrase_words) >= 2:
            phrase_queries: List[str] = []
            if len(raw_phrase_words) <= 8:
                phrase_queries.append('"' + " ".join(raw_phrase_words) + '"')
            for sp4 in sub_phrases_4[:3]:
                phrase_queries.append('"' + sp4 + '"')
            for sp3 in sub_phrases_3[:3]:
                phrase_queries.append('"' + sp3 + '"')
            near_terms = [t for t in fts_terms if t not in _STOPWORDS][:5]
            if len(near_terms) >= 2:
                phrase_queries.append("NEAR(" + " ".join(f'"{t}"' for t in near_terms) + ", 8)")
            for pq in dict.fromkeys(phrase_queries):
                try:
                    for (rid,) in con.execute(
                        "SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH ? ORDER BY bm25(chunks_fts) LIMIT 60",
                        (pq,),
                    ).fetchall():
                        irid = int(rid)
                        phrase_hit_rids.add(irid)
                        if irid not in seen_chunk_ids:
                            seen_chunk_ids.add(irid)
                            cand_chunk_ids.append(irid)
                except (sqlite3.OperationalError, sqlite3.DatabaseError) as _fts_exc:
                    _log_fts_error_once(con, "chunks_fts", _fts_exc)

        if fts_terms:
            # Tier 1: AND query for high precision
            if len(fts_terms) >= 2:
                and_terms = [t for t in fts_terms if token_damp_weight(t) >= 0.5][:5]
                if len(and_terms) >= 2:
                    and_q = " AND ".join(f'"{t}"' for t in and_terms)
                    try:
                        for (rid,) in con.execute(
                            "SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH ? ORDER BY bm25(chunks_fts) LIMIT 120",
                            (and_q,),
                        ).fetchall():
                            if rid not in seen_chunk_ids:
                                seen_chunk_ids.add(rid)
                                cand_chunk_ids.append(int(rid))
                    except (sqlite3.OperationalError, sqlite3.DatabaseError) as _fts_exc:
                        _log_fts_error_once(con, "chunks_fts", _fts_exc)

            # Tier 2: OR query for recall (skip expensive full-posting OR sort when Tier 0/1 already hit plenty)
            if len(cand_chunk_ids) < 40:
                or_terms = [t for t in fts_terms if len(t) >= 3] or fts_terms
                or_q = " OR ".join(f'"{t}"' for t in or_terms)
                try:
                    for (rid,) in con.execute(
                        "SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH ? ORDER BY bm25(chunks_fts) LIMIT 220",
                        (or_q,),
                    ).fetchall():
                        if rid not in seen_chunk_ids:
                            seen_chunk_ids.add(int(rid))
                            cand_chunk_ids.append(int(rid))
                except (sqlite3.OperationalError, sqlite3.DatabaseError) as _fts_exc:
                    _log_fts_error_once(con, "chunks_fts", _fts_exc)

        # Also check canvases_fts and chat titles for matches whose chunks might be sparse
        extra_title_cids: Set[str] = set()
        if fts_terms:
            or_q = " OR ".join(f'"{t}"' for t in fts_terms)
            try:
                for (cv_cid,) in con.execute(
                    "SELECT chat_id FROM canvases_fts WHERE canvases_fts MATCH ? ORDER BY bm25(canvases_fts) LIMIT 40",
                    (or_q,),
                ).fetchall():
                    if cv_cid and str(cv_cid) in allowed_cids:
                        extra_title_cids.add(str(cv_cid))
            except (sqlite3.OperationalError, sqlite3.DatabaseError) as _fts_exc:
                _log_fts_error_once(con, "canvases_fts", _fts_exc)

        sub_raw_set = {c[0] for c in concepts if c[3] >= 0.5} or {c[0] for c in concepts}
        short_title_res = [re.compile(rf"(?<![a-z0-9]){re.escape(t)}(?![a-z0-9])") for t in sub_raw_set if len(t) <= 3]
        long_title_toks = [t for t in sub_raw_set if len(t) > 3]
        for cid, tl in titles_lower.items():
            if any(t in tl for t in long_title_toks) or any(rx.search(tl) for rx in short_title_res):
                extra_title_cids.add(cid)

        # Fetch shortlisted chunks (including un-embedded chunks where emb IS NULL!)
        chunk_rows_by_id: Dict[int, Tuple[int, str, int, str]] = {}
        cand_chat_chunks: Dict[str, List[int]] = defaultdict(list)

        if cand_chunk_ids:
            try:
                for b_off in range(0, len(cand_chunk_ids), 500):
                    sl = cand_chunk_ids[b_off : b_off + 500]
                    ph = ",".join("?" for _ in sl)
                    fetched = con.execute(
                        f"SELECT id, chat_id, idx, text FROM chunks WHERE id IN ({ph})",
                        tuple(sl),
                    ).fetchall()
                    for rid, cid, cidx_num, txt in _resolve_chunk_rows(con, fetched):
                        if cid not in allowed_cids:
                            continue
                        chunk_rows_by_id[rid] = (rid, cid, cidx_num, txt)
            except sqlite3.OperationalError:
                pass

            for rid in cand_chunk_ids:
                row = chunk_rows_by_id.get(rid)
                if row is None:
                    continue
                cid = row[1]
                if role_filter:
                    c_role = _infer_chunk_role(row[3])
                    if c_role != role_filter and f"[{role_filter}]" not in row[3].lower():
                        continue
                if rid in phrase_hit_rids or len(cand_chat_chunks[cid]) < 8:
                    cand_chat_chunks[cid].append(rid)

        # Ensure extra_title_cids have at least their first chunk loaded if available
        missing_cids = [cid for cid in extra_title_cids if cid not in cand_chat_chunks]
        if missing_cids:
            missing_cids.sort(
                key=lambda cid: (
                    -sum(1 for t in sub_raw_set if t in titles_lower.get(cid, "")),
                    cid,
                )
            )
            ph = ",".join("?" for _ in missing_cids[:60])
            try:
                fetched_m = con.execute(
                    f"SELECT id, chat_id, idx, text FROM chunks WHERE chat_id IN ({ph}) AND idx < 2 ORDER BY chat_id, idx ASC",
                    tuple(missing_cids[:60]),
                ).fetchall()
            except sqlite3.OperationalError:
                fetched_m = []
            for rid, cid, cidx_num, txt in _resolve_chunk_rows(con, fetched_m):
                if role_filter:
                    c_role = _infer_chunk_role(txt)
                    if c_role != role_filter and f"[{role_filter}]" not in txt.lower():
                        continue
                chunk_rows_by_id[rid] = (rid, cid, cidx_num, txt)
                if len(cand_chat_chunks[cid]) < 2:
                    cand_chat_chunks[cid].append(rid)
            for cid in missing_cids[:60]:
                cand_chat_chunks.setdefault(cid, [])

        # Stage-2 bounded BM25+ + Discourse-Arc role weights + SDM proximity spans
        if lane == "NAVIGATIONAL_TITLE":
            w_title, w_body = 3.2, 1.4
        elif lane == "EXACT_CODE":
            w_title, w_body = 2.6, 1.8
        elif lane == "TEMPORAL":
            w_title, w_body = 3.4, 1.2
        else:
            w_title, w_body = 2.6, 1.4

        k1, b_bm25, delta = 1.2, 0.55, 0.65
        substantive_concepts = [c for c in concepts if c[3] >= 0.5]
        denom_sub = max(
            sum(c[3] for c in substantive_concepts) if substantive_concepts else sum(c[3] for c in concepts),
            1e-6,
        )
        n_total_c = max(1, len(concepts))
        sub_stems = [c[1] for c in concepts if c[3] >= 0.5]
        sdm_pairs = list(zip(sub_stems, sub_stems[1:]))
        phrase_str = " ".join(c[0] for c in concepts if c[3] >= 0.5) if len(sub_stems) >= 2 else ""
        q_clean_lower = clean_hygiene_text(q_raw, strip_openers=True).lower()

        # Estimate corpus DF for query stems from FTS5 with bounded LIMIT (avoids full posting scans)
        stem_df: Dict[str, int] = {}
        df_queries: List[Tuple[str, str]] = []
        seen_df_st: Set[str] = set()
        for eff_tok, st, alias_stems, _w in concepts:
            safe = re.sub(r"[^a-z0-9]", "", eff_tok.lower())
            if safe and st not in seen_df_st:
                seen_df_st.add(st)
                df_queries.append((st, safe))
            for a_st in alias_stems:
                if a_st not in stem_df:
                    stem_df[a_st] = 1
        if df_queries:
            df_cap = max(1, int(n_chats))
            for off in range(0, len(df_queries), 16):
                batch = df_queries[off : off + 16]
                union_sql = " UNION ALL ".join(
                    "SELECT ?, (SELECT COUNT(*) FROM (SELECT 1 FROM chunks_fts WHERE chunks_fts MATCH ? LIMIT ?))"
                    for _ in batch
                )
                params_df: List[Any] = []
                for idx_q, (_st, safe) in enumerate(batch):
                    params_df.extend([idx_q, f'"{safe}"', df_cap])
                try:
                    for idx_q, cnt in con.execute(union_sql, tuple(params_df)).fetchall():
                        st_q = batch[int(idx_q)][0]
                        stem_df[st_q] = min(int(cnt or 0), n_chats)
                except sqlite3.OperationalError:
                    for st_q, _safe in batch:
                        stem_df.setdefault(st_q, 1)

        def _idf(st: str) -> float:
            df_v = stem_df.get(st, 1)
            return math.log((n_chats - df_v + 0.5) / (df_v + 0.5) + 1.0)

        lex_scores: Dict[str, float] = {}
        chunk_lex_scores: Dict[int, float] = {}
        best_chunk_for_chat: Dict[str, int] = {}
        max_eff_cov = 0.0
        phrase_matched_any = False

        # Estimate avg chunk length on shortlisted chunks
        parsed_chunks: Dict[int, Tuple[List[str], Set[str], str, str]] = {}
        total_len = 0
        for rid, (_r, _cid, _idx, txt) in chunk_rows_by_id.items():
            raw_t = tokenize_clean(txt, keep_code_ident=True)
            st_t = [light_stem(t) for t in raw_t]
            clean_low = clean_hygiene_text(txt, strip_openers=True).lower()
            role = _infer_chunk_role(txt)
            parsed_chunks[rid] = (st_t, set(raw_t), clean_low, role)
            total_len += max(1, len(st_t))
        avg_chunk_len = max(20.0, total_len / max(1, len(parsed_chunks)))

        # Precompute normalized concept slot weights for Exact O(K) Chi^(2) intermodulation
        slot_weights = [c[3] for c in concepts[:32]]
        slot_w_sum = max(sum(slot_weights), 1e-6)
        slot_norm_w = [w / slot_w_sum for w in slot_weights]
        slot_sum_w2 = sum(nw * nw for nw in slot_norm_w)
        chi2_denom = max(0.5 * (1.0 - slot_sum_w2), 1e-6)

        def _score_chunk_terms(
            c_stems: List[str], c_raw_set: Set[str], role_str: str
        ) -> Tuple[float, float, int, Set[str]]:
            c_tf = Counter(c_stems)
            c_len = max(1, len(c_stems))
            c_norm = 1.0 - b_bm25 + b_bm25 * (c_len / avg_chunk_len)
            role_w = 1.22 if role_str == "user" else 0.88
            chunk_bm = 0.0
            sum_a = 0.0
            sum_a2 = 0.0
            bitmask = 0
            matched_st: Set[str] = set()
            for c_idx, (eff_tok, st, alias_stems, w) in enumerate(concepts):
                idf = _idf(st)
                tf_b = float(c_tf.get(st, 0))
                if eff_tok in c_raw_set:
                    tf_b += 0.45
                if tf_b == 0 and alias_stems:
                    ahits = sum(1 for a in alias_stems if c_tf.get(a, 0) > 0)
                    if ahits >= max(2, len(alias_stems) - 1):
                        tf_b = 1.4
                        idf = max(idf, float(np.mean([_idf(a) for a in alias_stems])))
                if tf_b > 0:
                    matched_st.add(st)
                    # Anti-burstiness sublinear damping (PARAGON-HQI): stops single-term spam chunks
                    burst_ratio = tf_b / float(c_len)
                    anti_burst = 0.72 if (c_len >= 5 and burst_ratio > 0.22) else 1.0
                    bm_b = ((tf_b * (k1 + 1.0)) / (tf_b + k1 * c_norm) + delta) * anti_burst
                    term_e = w * idf * bm_b
                    chunk_bm += term_e
                    if c_idx < 32:
                        bitmask |= (1 << c_idx)
                        if len(concepts) >= 2:
                            a_i = math.sqrt(max(term_e, 0.0)) * slot_norm_w[c_idx]
                            sum_a += a_i
                            sum_a2 += a_i * a_i
            chunk_bm *= role_w
            chi2_val = (
                0.5 * max(0.0, sum_a * sum_a - sum_a2) / chi2_denom
                if len(concepts) >= 2
                else 0.0
            )
            return chunk_bm, chi2_val, bitmask, matched_st

        # Track per-chunk bitmasks & energies for Complementary-Bitmask Adjacent-Turn Bridge
        chunk_bitmask: Dict[int, int] = {}
        chunk_energy: Dict[int, float] = {}
        chunk_by_chat_idx: Dict[Tuple[str, int], int] = {}
        for rid_k, (_r, cid_k, cidx_k, _txt) in chunk_rows_by_id.items():
            chunk_by_chat_idx[(cid_k, cidx_k)] = rid_k

        # First pass: score shortlisted chunks and identify partial-coverage chats for adjacent-turn bridge
        partial_neighbor_keys: List[Tuple[str, int]] = []
        scored_chunk_cache: Dict[int, Tuple[float, float, int, Set[str]]] = {}
        for rid in chunk_rows_by_id:
            c_stems, c_raw_set, _c_clean_low, role_s = parsed_chunks[rid]
            cbm, cchi2, cmask, cmst = _score_chunk_terms(c_stems, c_raw_set, role_s)
            scored_chunk_cache[rid] = (cbm, cchi2, cmask, cmst)
            chunk_bitmask[rid] = cmask
            chunk_energy[rid] = cbm

        if len(concepts) >= 2:
            full_mask = (1 << min(len(concepts), 32)) - 1
            seen_nb_keys: Set[Tuple[str, int]] = set()
            for cid, rids in list(cand_chat_chunks.items())[:80]:
                for rid in rids[:4]:
                    cmask = chunk_bitmask.get(rid, 0)
                    if cmask == 0 or cmask == full_mask:
                        continue
                    cidx_num = chunk_rows_by_id[rid][2]
                    for off in (-1, 1):
                        nb_idx = cidx_num + off
                        if nb_idx < 0:
                            continue
                        nb_key = (cid, nb_idx)
                        if nb_key not in chunk_by_chat_idx and nb_key not in seen_nb_keys:
                            seen_nb_keys.add(nb_key)
                            partial_neighbor_keys.append(nb_key)
                        if len(partial_neighbor_keys) >= 60:
                            break
                    if len(partial_neighbor_keys) >= 60:
                        break
                if len(partial_neighbor_keys) >= 60:
                    break

            if partial_neighbor_keys:
                conds = " OR ".join("(chat_id = ? AND idx = ?)" for _ in partial_neighbor_keys)
                params_nb: List[Any] = []
                for nb_cid, nb_idx in partial_neighbor_keys:
                    params_nb.extend([nb_cid, nb_idx])
                try:
                    fetched_nb = con.execute(
                        f"SELECT id, chat_id, idx, text FROM chunks WHERE {conds}",
                        tuple(params_nb),
                    ).fetchall()
                    for n_rid, n_cid, n_idx, n_txt in _resolve_chunk_rows(con, fetched_nb):
                        if n_rid not in chunk_rows_by_id:
                            chunk_rows_by_id[n_rid] = (n_rid, n_cid, n_idx, n_txt)
                            chunk_by_chat_idx[(n_cid, n_idx)] = n_rid
                            raw_t = tokenize_clean(n_txt, keep_code_ident=True)
                            st_t = [light_stem(t) for t in raw_t]
                            clean_low = clean_hygiene_text(n_txt, strip_openers=True).lower()
                            n_role = _infer_chunk_role(n_txt)
                            parsed_chunks[n_rid] = (st_t, set(raw_t), clean_low, n_role)
                            cbm, cchi2, cmask, cmst = _score_chunk_terms(st_t, set(raw_t), n_role)
                            scored_chunk_cache[n_rid] = (cbm, cchi2, cmask, cmst)
                            chunk_bitmask[n_rid] = cmask
                            chunk_energy[n_rid] = cbm
                except sqlite3.OperationalError:
                    pass

        for cid, rids in cand_chat_chunks.items():
            tl = titles_lower.get(cid, "")
            t_raw = tokenize_clean(chat_meta[cid]["title"], keep_code_ident=True)
            t_stems = [light_stem(t) for t in t_raw]
            t_raw_set = set(t_raw)
            t_tf = Counter(t_stems)
            t_norm = 1.0 - b_bm25 + b_bm25 * (max(1, len(t_stems)) / 6.0)

            chat_matched_stems: Set[str] = set()
            title_bm25 = 0.0
            title_sum_a = 0.0
            title_sum_a2 = 0.0
            for c_idx, (eff_tok, st, alias_stems, w) in enumerate(concepts):
                idf = _idf(st)
                tf_t = float(t_tf.get(st, 0))
                if eff_tok in t_raw_set:
                    tf_t += 0.5
                if tf_t == 0 and alias_stems:
                    ahits = sum(1 for a in alias_stems if t_tf.get(a, 0) > 0)
                    if ahits >= max(2, len(alias_stems) - 1):
                        tf_t = 1.2
                        idf = max(idf, float(np.mean([_idf(a) for a in alias_stems])))
                if tf_t > 0:
                    chat_matched_stems.add(st)
                    bm_t = (tf_t * (k1 + 1.0)) / (tf_t + k1 * t_norm) + delta
                    term_e = w * idf * bm_t
                    title_bm25 += term_e
                    if len(concepts) >= 2 and c_idx < 32:
                        a_i = math.sqrt(max(term_e, 0.0)) * slot_norm_w[c_idx]
                        title_sum_a += a_i
                        title_sum_a2 += a_i * a_i
            title_chi2 = (
                0.5 * max(0.0, title_sum_a * title_sum_a - title_sum_a2) / chi2_denom
                if len(concepts) >= 2
                else 0.0
            )

            best_chunk_bm25 = 0.0
            best_chunk_sdm = 0.0
            best_chunk_phrase = 0.0
            best_chunk_chi2 = 0.0
            best_bridge_boost = 0.0
            chat_phrase_hit = False
            best_rid: Optional[int] = rids[0] if rids else None

            for rid in rids:
                c_stems, c_raw_set, c_clean_low, role = parsed_chunks[rid]
                chunk_bm, chunk_chi2, c_mask, c_matched = scored_chunk_cache[rid]
                chat_matched_stems.update(c_matched)

                # Complementary-Bitmask Adjacent-Turn Bridge (PARAGON-HQI):
                # Boosts adjacent turn ONLY when neighbor unlocks a missing query concept bit.
                bridge_boost = 0.0
                if len(concepts) >= 2 and c_mask > 0:
                    cidx_num = chunk_rows_by_id[rid][2]
                    for off in (-1, 1):
                        nb_rid = chunk_by_chat_idx.get((cid, cidx_num + off))
                        if nb_rid is None:
                            continue
                        nb_mask = chunk_bitmask.get(nb_rid, 0)
                        if (nb_mask & (~c_mask)) != 0:
                            nb_e = chunk_energy.get(nb_rid, 0.0)
                            if nb_e > 0.0 and chunk_bm > 0.0:
                                union_mask = c_mask | nb_mask
                                union_w = sum(
                                    concepts[i][3]
                                    for i in range(min(len(concepts), 32))
                                    if (union_mask & (1 << i)) and concepts[i][3] >= 0.5
                                )
                                union_cov = min(1.0, union_w / denom_sub)
                                b_val = math.sqrt(chunk_bm * nb_e) * (union_cov ** 1.75) * 0.85
                                if b_val > bridge_boost:
                                    bridge_boost = b_val
                                chat_matched_stems.update(scored_chunk_cache[nb_rid][3])

                sdm_bonus = 0.0
                if sdm_pairs and len(c_stems) >= 2:
                    pos_map: Dict[str, List[int]] = defaultdict(list)
                    for idx_p, st_p in enumerate(c_stems):
                        if st_p in seen_stems:
                            pos_map[st_p].append(idx_p)
                    for a_st, b_st in sdm_pairs:
                        pa = pos_map.get(a_st)
                        pb = pos_map.get(b_st)
                        if not pa or not pb:
                            continue
                        ordered_hit = False
                        near_hit = False
                        for ia in pa:
                            for ib in pb:
                                dist = ib - ia
                                if dist == 1:
                                    ordered_hit = True
                                    break
                                if abs(dist) <= 8:
                                    near_hit = True
                            if ordered_hit:
                                break
                        if ordered_hit:
                            sdm_bonus += 0.35 * (_idf(a_st) + _idf(b_st))
                        elif near_hit:
                            sdm_bonus += 0.16 * (_idf(a_st) + _idf(b_st))

                phrase_bonus = 0.0
                if len(raw_phrase_words) >= 2:
                    c_words_norm = " ".join(re.findall(r"[a-z0-9]+", c_clean_low))
                    if len(raw_phrase_words) >= 3 and full_phrase_norm and full_phrase_norm in c_words_norm:
                        phrase_bonus = 8.0
                        chat_phrase_hit = True
                    elif any(sp4 in c_words_norm for sp4 in sub_phrases_4):
                        phrase_bonus = 4.0
                        chat_phrase_hit = True
                    elif any(sp3 in c_words_norm for sp3 in sub_phrases_3):
                        phrase_bonus = 2.0
                        chat_phrase_hit = True
                    elif len(raw_phrase_words) == 2 and full_phrase_norm in c_words_norm:
                        phrase_bonus = 2.5
                        chat_phrase_hit = True

                c_total = float(chunk_bm + 0.55 * chunk_chi2 + bridge_boost + sdm_bonus + phrase_bonus)
                chunk_lex_scores[rid] = c_total
                if c_total > (best_chunk_bm25 + 0.55 * best_chunk_chi2 + best_bridge_boost + best_chunk_sdm + best_chunk_phrase):
                    best_chunk_bm25 = chunk_bm
                    best_chunk_chi2 = chunk_chi2
                    best_bridge_boost = bridge_boost
                    best_chunk_sdm = sdm_bonus
                    best_chunk_phrase = phrase_bonus
                    best_rid = rid

            if title_bm25 <= 0.0 and best_chunk_bm25 <= 0.0:
                continue
            if role_filter and best_chunk_bm25 <= 0.0:
                continue

            chat_matched_weight = sum(w for _e, st, _a, w in concepts if st in chat_matched_stems and w >= 0.5)
            eff_cov = min(1.0, chat_matched_weight / denom_sub)
            raw_cov = len(chat_matched_stems) / float(n_total_c)
            if eff_cov > max_eff_cov:
                max_eff_cov = eff_cov

            if chat_phrase_hit:
                phrase_matched_any = True
            chi2_bonus = 0.55 * max(best_chunk_chi2, title_chi2)
            total_sc = (
                (w_title * title_bm25 + w_body * best_chunk_bm25) / (w_title + w_body)
                + chi2_bonus
                + best_bridge_boost
                + best_chunk_sdm
                + best_chunk_phrase
            )
            if len(concepts) >= 2:
                total_sc *= (0.25 + 1.10 * (eff_cov ** 1.75))
            if lane == "NAVIGATIONAL_TITLE":
                if q_clean_lower == tl:
                    total_sc *= 1.35
                elif q_clean_lower and q_clean_lower in tl:
                    total_sc *= 1.15
            if phrase_str and (
                phrase_str in tl
                or any(phrase_str in parsed_chunks[rid][2] for rid in rids)
            ):
                total_sc *= 1.32
            total_sc *= (0.95 + 0.05 * raw_cov)
            lex_scores[cid] = float(total_sc)
            if best_rid is not None:
                best_chunk_for_chat[cid] = best_rid

        lex_top = max(lex_scores.values()) if lex_scores else 0.0

        def _chunk_matches_role(txt: str) -> bool:
            if not role_filter:
                return True
            return _infer_chunk_role(txt) == role_filter

        # Helper to build final formatted results with must_contain / min_score / offset / limit
        def _finalize(
            ranked_pairs: List[Tuple[str, float, str]],
            dense_map: Dict[str, float],
            alpha_lex_val: float,
            degraded_flag: Optional[str],
            qpp_abstained_flag: bool,
        ) -> Dict[str, Any]:
            must_low = (must_contain or "").strip().lower()
            # Ensure we have a display snippet for any dense-only chat not yet in chunk_rows_by_id
            need_snip_cids = [
                cid for cid, _sc, _tier in ranked_pairs
                if cid not in best_chunk_for_chat and cid in chat_meta
            ]
            if need_snip_cids:
                for off in range(0, len(need_snip_cids), 500):
                    sl = need_snip_cids[off : off + 500]
                    ph = ",".join("?" for _ in sl)
                    sql_sn = (
                        f"SELECT id, chat_id, idx, text FROM chunks WHERE chat_id IN ({ph}) AND idx < 6 ORDER BY chat_id, idx ASC"
                        if role_filter
                        else f"SELECT id, chat_id, idx, text FROM chunks WHERE chat_id IN ({ph}) AND idx = 0"
                    )
                    try:
                        fetched_sn = con.execute(sql_sn, tuple(sl)).fetchall()
                    except sqlite3.OperationalError:
                        fetched_sn = []
                    for rid, cid, cidx_num, txt in _resolve_chunk_rows(con, fetched_sn):
                        if not _chunk_matches_role(txt):
                            continue
                        chunk_rows_by_id[rid] = (rid, cid, cidx_num, txt)
                        best_chunk_for_chat.setdefault(cid, rid)
                        if cid not in cand_chat_chunks:
                            cand_chat_chunks[cid] = [rid]

            if must_low:
                need_must_cids: List[str] = []
                for cid, sc, _tier in ranked_pairs:
                    if sc < min_score or cid not in chat_meta:
                        continue
                    meta = chat_meta[cid]
                    if must_low in meta["title"].lower():
                        continue
                    rid_best = best_chunk_for_chat.get(cid)
                    if rid_best is not None and rid_best in chunk_rows_by_id and must_low in chunk_rows_by_id[rid_best][3].lower():
                        continue
                    if any(
                        r_i in chunk_rows_by_id and must_low in chunk_rows_by_id[r_i][3].lower()
                        for r_i in cand_chat_chunks.get(cid, [])
                    ):
                        continue
                    need_must_cids.append(cid)
                if need_must_cids:
                    for off in range(0, len(need_must_cids), 500):
                        sl = need_must_cids[off : off + 500]
                        ph = ",".join("?" for _ in sl)
                        try:
                            fetched_mc = con.execute(
                                f"SELECT id, chat_id, idx, text FROM chunks WHERE chat_id IN ({ph}) ORDER BY chat_id, idx ASC",
                                tuple(sl),
                            ).fetchall()
                        except sqlite3.OperationalError:
                            fetched_mc = []
                        for rid, cid, cidx_num, txt in _resolve_chunk_rows(con, fetched_mc):
                            if not _chunk_matches_role(txt):
                                continue
                            if must_low in txt.lower():
                                chunk_rows_by_id[rid] = (rid, cid, cidx_num, txt)
                                if rid not in cand_chat_chunks[cid]:
                                    cand_chat_chunks[cid].append(rid)
                                if cid not in best_chunk_for_chat or must_low not in chunk_rows_by_id.get(best_chunk_for_chat[cid], (0, "", 0, ""))[3].lower():
                                    best_chunk_for_chat[cid] = rid

            filtered_items: List[Dict[str, Any]] = []
            if group_by == "chunk":
                # Expand to chunk-level rows for matched chats
                seen_rids: Set[int] = set()
                for cid, sc, tier in ranked_pairs:
                    if sc < min_score:
                        continue
                    meta = chat_meta.get(cid)
                    if not meta:
                        continue
                    rids = cand_chat_chunks.get(cid) or ([best_chunk_for_chat[cid]] if cid in best_chunk_for_chat else [])
                    for rid in rids:
                        if rid in seen_rids or rid not in chunk_rows_by_id:
                            continue
                        seen_rids.add(rid)
                        _, _, cidx_num, raw_txt = chunk_rows_by_id[rid]
                        if not _chunk_matches_role(raw_txt):
                            continue
                        if must_low and must_low not in raw_txt.lower() and must_low not in meta["title"].lower():
                            continue
                        snip = _centered_snippet(raw_txt, raw_phrase_words, [c[0] for c in concepts], max_chars=280)
                        filtered_items.append({
                            "id": rid,
                            "chat_id": cid,
                            "chunk_id": rid,
                            "chunk_idx": cidx_num,
                            "title": sanitize_title(meta["title"] or cid),
                            "source": meta["source"],
                            "updated": meta["updated"],
                            "topic_id": meta["topic_id"],
                            "workspace": meta["workspace"],
                            "score": round(float(sc), 4),
                            "lex_score": round(float(chunk_lex_scores.get(rid, lex_scores.get(cid, 0.0))), 4),
                            "dense_score": round(float(dense_map.get(cid, 0.0)), 4),
                            "snippet": snip,
                            "tier": tier,
                        })
            else:
                for cid, sc, tier in ranked_pairs:
                    if sc < min_score:
                        continue
                    meta = chat_meta.get(cid)
                    if not meta:
                        continue
                    rid = best_chunk_for_chat.get(cid)
                    raw_txt = chunk_rows_by_id[rid][3] if (rid is not None and rid in chunk_rows_by_id) else ""
                    cidx_num = chunk_rows_by_id[rid][2] if (rid is not None and rid in chunk_rows_by_id) else 0
                    if role_filter and (rid is None or not _chunk_matches_role(raw_txt)):
                        continue
                    if must_low:
                        hay = f"{meta['title']} {raw_txt}".lower()
                        if must_low not in hay:
                            # Also check any other shortlisted chunks for this chat
                            if not any(
                                must_low in chunk_rows_by_id[r_i][3].lower()
                                for r_i in cand_chat_chunks.get(cid, [])
                                if r_i in chunk_rows_by_id and _chunk_matches_role(chunk_rows_by_id[r_i][3])
                            ):
                                continue
                    snip = _centered_snippet(raw_txt, raw_phrase_words, [c[0] for c in concepts], max_chars=280) if raw_txt else ""
                    filtered_items.append({
                        "id": cid,
                        "chat_id": cid,
                        "chunk_id": rid,
                        "chunk_idx": cidx_num,
                        "title": sanitize_title(meta["title"] or cid),
                        "source": meta["source"],
                        "updated": meta["updated"],
                        "topic_id": meta["topic_id"],
                        "workspace": meta["workspace"],
                        "score": round(float(sc), 4),
                        "lex_score": round(float(lex_scores.get(cid, 0.0)), 4),
                        "dense_score": round(float(dense_map.get(cid, 0.0)), 4),
                        "snippet": snip,
                        "tier": tier,
                    })

            total_cnt = len(filtered_items)
            start = max(0, int(offset))
            end = start + max(1, int(limit)) if limit and limit > 0 else total_cnt
            return {
                "results": filtered_items[start:end],
                "total_count": total_cnt,
                "degraded": degraded_flag,
                "diagnostics": {
                    "lane": lane,
                    "alpha_lex": round(float(alpha_lex_val), 4),
                    "rescued_typos": rescued_typos,
                    "expanded_acronyms": expanded_acronyms,
                    "qpp_abstained": bool(qpp_abstained_flag),
                },
            }

        # Exact mode: pure lexical, NEVER drops un-embedded chunks, normalized [0, 1] score
        if mode == "exact":
            if not lex_scores or (not include_weak and not phrase_matched_any and max_eff_cov < 0.40):
                return _finalize([], {}, 1.0, None, not bool(lex_scores))
            ranked_lex = sorted(lex_scores.items(), key=lambda x: -x[1])
            top_raw = max(ranked_lex[0][1], 1e-6)
            thresh = 0.24 * top_raw if n_chats <= 5 else max(0.24 * top_raw, 0.35)
            out_pairs = []
            for cid, sc in ranked_lex:
                if not include_weak and sc < thresh:
                    continue
                norm_sc = min(1.0, 0.85 * (sc / top_raw) + 0.15 * (1.0 - math.exp(-sc / 2.2)))
                out_pairs.append((cid, norm_sc, "match" if sc >= thresh else "weak"))
            return _finalize(out_pairs, {}, 1.0, None, False)

        # 3. Dense Arm (Mean-Only ABTT + Int8 Funnel -> Float32 Rescore) with Graceful Degradation
        degraded: Optional[str] = None
        dense_by_cid: Dict[str, float] = {}
        bg_sample_scores = np.zeros(0, dtype=np.float64)

        use_pdx = (
            embed_fn is not None
            and pdx_index is not None
            and getattr(pdx_index, "is_fitted", False)
            and getattr(pdx_index, "active_count", 0) > 0
        )
        has_dense_inputs = use_pdx or (
            embed_fn is not None
            and emb_mat is not None
            and emb_ids is not None
            and len(emb_ids) > 0
            and len(emb_mat) > 0
        )

        if not has_dense_inputs:
            degraded = "lexical_only"
        else:
            try:
                q_raw_vec = np.asarray(embed_fn(embed_text), dtype=np.float32).reshape(-1)
                if q_raw_vec.size == 0 or not np.all(np.isfinite(q_raw_vec)) or float(np.linalg.norm(q_raw_vec)) < 1e-8:
                    raise ValueError("Zero-norm or invalid query embedding")

                chat_top1: Dict[str, float] = {}
                chat_top2: Dict[str, float] = {}

                if use_pdx:
                    if getattr(pdx_index, "dim", q_raw_vec.size) != q_raw_vec.size:
                        raise ValueError("PDX index dimension mismatch")
                    is_pdx_filtered = bool(where_clauses or since_ts > 0.0)
                    pdx_has_emb_fallback = emb_mat is not None and len(emb_ids) > 0 and len(emb_mat) > 0
                    if is_pdx_filtered and pdx_has_emb_fallback and 0 < len(allowed_cids) < 2000:
                        use_pdx = False
                    else:
                        pdx_top_k = max(self.int8_oversample, limit * 8, 200)
                        if is_pdx_filtered:
                            pdx_top_k = max(pdx_top_k, self.int8_oversample * 4, limit * 32, 1000)
                        _pdx_cids, cand_chat_ids, cand_dots, pdx_bg = pdx_index.search(
                            q_raw_vec,
                            con=con,
                            top_k=pdx_top_k,
                            workspace=workspace,
                            return_bg_sample=True,
                        )
                        bg_arr = np.asarray(pdx_bg, dtype=np.float64)
                        bg_sample_scores = bg_arr[np.isfinite(bg_arr)] if bg_arr.size else bg_arr
                        for local_i, raw_cid in enumerate(cand_chat_ids):
                            cid = str(raw_cid)
                            if not cid or cid not in allowed_cids:
                                continue
                            sc = float(cand_dots[local_i])
                            if not math.isfinite(sc):
                                continue
                            prev1 = chat_top1.get(cid)
                            if prev1 is None:
                                chat_top1[cid] = sc
                            elif sc > prev1:
                                chat_top2[cid] = prev1
                                chat_top1[cid] = sc
                            else:
                                prev2 = chat_top2.get(cid)
                                if prev2 is None or sc > prev2:
                                    chat_top2[cid] = sc
                if not use_pdx:
                    raw_arr = np.asarray(emb_mat)
                    if raw_arr.ndim != 2 or raw_arr.shape[1] != q_raw_vec.shape[0]:
                        raise ValueError("Embedding dimension mismatch")
                    n_vecs = raw_arr.shape[0]
                    if len(emb_ids) != n_vecs:
                        raise ValueError("emb_ids length does not match emb_mat rows")

                    # Pre-filter mask with allowed_cids BEFORE argpartition so filtered dense queries don't return 0 hits
                    sample_id = emb_ids[0]
                    cid_lookup: Dict[int, str] = {}
                    is_int_chunk_ids = isinstance(sample_id, (int, np.integer))
                    is_filtered = bool(where_clauses or since_ts > 0.0)
                    allowed_mask: Optional[np.ndarray] = None
                    if is_filtered:
                        if isinstance(sample_id, (tuple, list)) and len(sample_id) >= 2:
                            allowed_mask = np.fromiter(
                                (str(eid[1]) in allowed_cids for eid in emb_ids),
                                dtype=bool,
                                count=n_vecs,
                            )
                        elif is_int_chunk_ids:
                            allowed_cids_list = list(allowed_cids)
                            try:
                                for b_off in range(0, len(allowed_cids_list), 900):
                                    sl = allowed_cids_list[b_off : b_off + 900]
                                    ph = ",".join("?" for _ in sl)
                                    for r in con.execute(
                                        f"SELECT id, chat_id FROM chunks WHERE chat_id IN ({ph})",
                                        tuple(sl),
                                    ).fetchall():
                                        cid_lookup[int(r[0])] = str(r[1])
                            except sqlite3.OperationalError:
                                pass
                            allowed_mask = np.fromiter(
                                (int(eid) in cid_lookup for eid in emb_ids),
                                dtype=bool,
                                count=n_vecs,
                            )
                        else:
                            allowed_mask = np.fromiter(
                                (str(eid) in allowed_cids for eid in emb_ids),
                                dtype=bool,
                                count=n_vecs,
                            )

                    valid_pos = np.flatnonzero(allowed_mask) if allowed_mask is not None else np.arange(n_vecs, dtype=np.int32)
                    n_valid = len(valid_pos)

                    if n_valid == 0:
                        cand_pos = np.empty(0, dtype=np.int32)
                        cand_dots = np.empty(0, dtype=np.float32)
                    else:
                        is_pre_abtt_i8 = bool(emb_is_abtt_int8) or (raw_arr.dtype == np.int8)
                        if is_pre_abtt_i8:
                            if abtt_mean is not None:
                                mu = np.asarray(abtt_mean, dtype=np.float32).reshape(-1)
                                if mu.size != q_raw_vec.shape[0] or not np.all(np.isfinite(mu)):
                                    raise ValueError("Invalid abtt_mean vector")
                            else:
                                mu = np.zeros(q_raw_vec.shape[0], dtype=np.float32)
                            q_c = q_raw_vec - mu
                            q_c_norm = float(np.linalg.norm(q_c))
                            if not math.isfinite(q_c_norm) or q_c_norm < 1e-12:
                                raise ValueError("Zero-norm centered query embedding")
                            q_abtt = (q_c / q_c_norm).astype(np.float32)
                            # Chunked BLAS SGEMM over pre-normalized Mean-Only ABTT int8 matrix (< 3 ms for 40k chunks)
                            dots = np.empty(n_vecs, dtype=np.float32)
                            scales_arr = (
                                np.asarray(emb_scales, dtype=np.float32).reshape(-1)
                                if emb_scales is not None
                                else None
                            )
                            use_per_vec_scales = scales_arr is not None and scales_arr.size == n_vecs
                            if use_per_vec_scales and not np.all(np.isfinite(scales_arr)):
                                scales_arr = np.where(np.isfinite(scales_arr), scales_arr, np.float32(0.0))
                            inv_127 = np.float32(1.0 / 127.0)
                            block = 8192
                            for s_i in range(0, n_vecs, block):
                                e_i = min(n_vecs, s_i + block)
                                if use_per_vec_scales:
                                    dots[s_i:e_i] = (raw_arr[s_i:e_i].astype(np.float32) @ q_abtt) * scales_arr[s_i:e_i]
                                else:
                                    dots[s_i:e_i] = (raw_arr[s_i:e_i].astype(np.float32) @ q_abtt) * inv_127
                            if n_valid <= self.int8_oversample + 64:
                                cand_pos = valid_pos
                                cand_dots = dots[cand_pos] if allowed_mask is not None else dots
                                bg_sample_scores = cand_dots[np.isfinite(cand_dots)].astype(np.float64)
                            else:
                                if allowed_mask is not None:
                                    dots[~allowed_mask] = np.float32(-np.inf)
                                k_over = min(self.int8_oversample, n_valid - 1)
                                top_idx = np.argpartition(dots, -k_over)[-k_over:]
                                rng = np.random.default_rng(20261210)
                                bg_idx = np.sort(rng.choice(valid_pos, size=min(n_valid, 256), replace=False)).astype(np.int32)
                                cand_pos = np.unique(np.concatenate([top_idx, bg_idx]))
                                cand_dots = dots[cand_pos]
                                bg_raw = dots[bg_idx]
                                bg_sample_scores = bg_raw[np.isfinite(bg_raw)].astype(np.float64)
                        else:
                            mat_f32 = raw_arr.astype(np.float32, copy=False)
                            finite_rows = np.all(np.isfinite(mat_f32), axis=1)
                            n_finite = int(np.count_nonzero(finite_rows))
                            if n_finite == 0:
                                raise ValueError("No finite embeddings in emb_mat")
                            if abtt_mean is not None:
                                mu = np.asarray(abtt_mean, dtype=np.float32).reshape(-1)
                                if mu.size != q_raw_vec.shape[0] or not np.all(np.isfinite(mu)):
                                    raise ValueError("Invalid abtt_mean vector")
                            else:
                                mu = np.mean(mat_f32[finite_rows], axis=0).astype(np.float32)
                            # Mean-Only ABTT (pc_weight=0.0) in bounded 16k-row chunks (avoids full ~416 MB matrix copy)
                            q_c = q_raw_vec - mu
                            q_c_norm = float(np.linalg.norm(q_c))
                            if not math.isfinite(q_c_norm) or q_c_norm < 1e-12:
                                raise ValueError("Zero-norm centered query embedding")
                            q_abtt = (q_c / q_c_norm).astype(np.float32)

                            _abtt_bs = 16384
                            approx = np.zeros(n_vecs, dtype=np.float32)
                            for _s in range(0, n_vecs, _abtt_bs):
                                _e = min(_s + _abtt_bs, n_vecs)
                                _blk = np.array(mat_f32[_s:_e], dtype=np.float32, copy=True)
                                _bfin = finite_rows[_s:_e]
                                if not np.all(_bfin):
                                    _blk[~_bfin] = mu
                                _blk -= mu
                                _bnorms = np.linalg.norm(_blk, axis=1)
                                _bvalid = np.isfinite(_bnorms) & (_bnorms > 1e-12)
                                if np.any(_bvalid):
                                    approx[_s:_e][_bvalid] = (_blk[_bvalid] @ q_abtt) / _bnorms[_bvalid]

                            if n_valid <= self.int8_oversample + 64:
                                cand_pos = valid_pos
                                cand_dots = approx[cand_pos] if allowed_mask is not None else approx
                                fin_mask = finite_rows[cand_pos] if allowed_mask is not None else finite_rows
                                bg_sample_scores = cand_dots[fin_mask & np.isfinite(cand_dots)].astype(np.float64)
                            else:
                                if allowed_mask is not None:
                                    approx[~allowed_mask] = np.float32(-np.inf)
                                k_over = min(self.int8_oversample, n_valid - 1)
                                top_idx = np.argpartition(approx, -k_over)[-k_over:]
                                rng = np.random.default_rng(20261210)
                                bg_idx = np.sort(rng.choice(valid_pos, size=min(n_valid, 256), replace=False)).astype(np.int32)
                                cand_pos = np.unique(np.concatenate([top_idx, bg_idx]))
                                cand_dots = approx[cand_pos]
                                bg_mask = np.isin(cand_pos, bg_idx)
                                bg_raw = cand_dots[bg_mask]
                                bg_sample_scores = bg_raw[np.isfinite(bg_raw)].astype(np.float64)

                        if is_int_chunk_ids and not cid_lookup:
                            sel_chunk_ids = [int(emb_ids[int(p)]) for p in cand_pos]
                            if sel_chunk_ids:
                                try:
                                    for b_off in range(0, len(sel_chunk_ids), 500):
                                        sl = sel_chunk_ids[b_off : b_off + 500]
                                        ph = ",".join("?" for _ in sl)
                                        for r in con.execute(
                                            f"SELECT id, chat_id FROM chunks WHERE id IN ({ph})",
                                            tuple(sl),
                                        ).fetchall():
                                            cid_lookup[int(r[0])] = str(r[1])
                                except sqlite3.OperationalError:
                                    pass

                    for local_i, pos in enumerate(cand_pos):
                        raw_id = emb_ids[int(pos)]
                        if isinstance(raw_id, (tuple, list)) and len(raw_id) >= 2:
                            cid = str(raw_id[1])
                        elif is_int_chunk_ids:
                            cid = cid_lookup.get(int(raw_id), "")
                        else:
                            cid = str(raw_id)
                        if not cid or cid not in allowed_cids:
                            continue
                        sc = float(cand_dots[local_i])
                        if not math.isfinite(sc):
                            continue
                        prev1 = chat_top1.get(cid)
                        if prev1 is None:
                            chat_top1[cid] = sc
                        elif sc > prev1:
                            chat_top2[cid] = prev1
                            chat_top1[cid] = sc
                        else:
                            prev2 = chat_top2.get(cid)
                            if prev2 is None or sc > prev2:
                                chat_top2[cid] = sc

                for cid, s1 in chat_top1.items():
                    s2 = chat_top2.get(cid)
                    if s2 is not None and s2 > 0.0:
                        dense_by_cid[cid] = 0.85 * s1 + 0.15 * (0.5 * (s1 + s2))
                    else:
                        dense_by_cid[cid] = s1
            except Exception:
                degraded = "lexical_only"
                dense_by_cid = {}

        # Graceful lexical-only fallback when dense arm is unavailable, errored, or all-zero degenerate
        if degraded == "lexical_only" or not dense_by_cid or max((abs(v) for v in dense_by_cid.values()), default=0.0) <= 1e-8:
            if not lex_scores:
                return _finalize([], {}, 1.0, degraded or "lexical_only", True)
            ranked_lex = sorted(lex_scores.items(), key=lambda x: -x[1])
            thresh = max(0.28 * ranked_lex[0][1], 0.5)
            out_pairs = [
                (cid, sc, "match" if sc >= thresh else "weak")
                for cid, sc in ranked_lex
                if include_weak or sc >= thresh
            ]
            return _finalize(out_pairs, {}, 1.0, degraded or "lexical_only", False)

        # 4. Pure-ABTT Coverage-Guarded GeneralQPP Abstention Gate
        dense_vals_desc = np.sort(np.fromiter(dense_by_cid.values(), dtype=np.float64))[::-1]
        if len(dense_by_cid) < n_chats and len(bg_sample_scores) >= 20:
            bg_sorted = np.sort(bg_sample_scores)[::-1]
            q25, q50, q75 = np.percentile(bg_sorted, [25, 50, 75])
            d_med = float(q50)
            d_sig = max((q75 - q25) / 1.349, float(np.std(bg_sorted)) * 0.65, 1e-4)
        else:
            d_med, _, d_sig = os_cfar_stats(dense_vals_desc, guard_band=self.guard_band)

        qpp_abstained, _qpp_metrics = check_qpp_abstention(
            dense_vals_desc=dense_vals_desc,
            d_med=d_med,
            d_sig=d_sig,
            max_eff_cov=max_eff_cov,
            lex_top=lex_top,
            phrase_matched=phrase_matched_any,
            n_corpus=n_chats,
        )
        if mode == "semantic":
            d_top1_sem = float(dense_vals_desc[0]) if len(dense_vals_desc) else 0.0
            if d_top1_sem >= 0.30:
                qpp_abstained = False
            if qpp_abstained and not include_weak:
                return _finalize([], dense_by_cid, 0.0, None, True)
            d_span_sem = max(d_top1_sem - d_med, 0.15)
            sem_ranked = sorted(dense_by_cid.items(), key=lambda x: -x[1])
            sem_normed = [
                (cid, min(1.0, max(0.0, (sc - d_med) / d_span_sem) * 0.65 + max(0.0, sc) * 0.35))
                for cid, sc in sem_ranked
            ]
            s_vals = np.array([sc for _, sc in sem_normed], dtype=np.float64)
            sem_cfar = os_cfar_cutoff(s_vals, guard_band=self.guard_band, n_total=n_chats)
            sem_pairs = []
            for cid, sc in sem_normed:
                is_str = (not qpp_abstained) and (sc >= sem_cfar or dense_by_cid[cid] >= 0.36)
                if is_str:
                    sem_pairs.append((cid, sc, "match"))
                elif include_weak:
                    sem_pairs.append((cid, sc, "weak"))
            return _finalize(sem_pairs, dense_by_cid, 0.0, None, qpp_abstained)

        if qpp_abstained and not include_weak:
            return _finalize([], dense_by_cid, 0.5, None, True)

        # 5. Smooth QPP Dynamic Alpha
        lane_alpha_prior = {
            "EXACT_CODE": 0.78,
            "NAVIGATIONAL_TITLE": 0.56,
            "TEMPORAL": 0.48,
            "CONCEPTUAL": 0.50,
        }[lane]

        if not lex_scores:
            alpha_lex = 0.0
        else:
            lex_arr = np.zeros(n_chats, dtype=np.float64)
            for idx_l, sc in enumerate(lex_scores.values()):
                if idx_l < n_chats:
                    lex_arr[idx_l] = sc
            lex_desc = np.sort(lex_arr)[::-1]
            l_med, _, l_sig = os_cfar_stats(lex_desc, guard_band=self.guard_band)
            c_lex = _smooth_arm_confidence(lex_desc, l_med, l_sig, has_code_prior=(lane == "EXACT_CODE"))
            c_dense = _smooth_arm_confidence(dense_vals_desc, d_med, d_sig)
            alpha_lex = float(
                np.clip(lane_alpha_prior + 0.22 * math.tanh((c_lex - c_dense) / 1.5), 0.20, 0.78)
            )
            if max_eff_cov >= 0.80 and lex_top >= 3.0 and lane == "EXACT_CODE":
                alpha_lex = max(alpha_lex, 0.72)

        alpha_dense = 1.0 - alpha_lex

        # 6. Calibrated Fusion + Un-Embedded Passthrough + Intent-Gated ACT-R Recency
        lex_scale = max(lex_top, 1.0)
        d_top1 = float(dense_vals_desc[0]) if len(dense_vals_desc) else 0.0
        d_span = max(d_top1 - d_med, 0.15)
        is_temporal = (lane == "TEMPORAL")

        cand_cids = set(dense_by_cid.keys()) | set(lex_scores.keys())
        fused_scores: Dict[str, float] = {}
        for cid in cand_cids:
            ls_norm = lex_scores.get(cid, 0.0) / lex_scale
            if not chat_meta[cid]["has_emb"]:
                # True un-embedded passthrough (emb IS NULL): do not crush un-embedded chats to 0
                base_sc = ls_norm if ls_norm > 0.0 else 0.0
                ds_norm = 0.0
            elif cid not in dense_by_cid:
                # Embedded chat that missed dense candidates: scale by alpha_lex instead of granting passthrough
                ds_norm = 0.0
                base_sc = alpha_lex * ls_norm
            else:
                ds_norm = max(0.0, (dense_by_cid[cid] - d_med) / d_span)
                base_sc = alpha_lex * ls_norm + alpha_dense * ds_norm

            if is_temporal and (ds_norm > 0.35 or ls_norm > 0.25):
                age_d = max(0.0, (max_ts - chat_meta[cid]["ts"]) / 86400.0)
                actr_recency = 1.0 / (1.0 + (age_d / 7.0) ** 0.65)
                rel_gate = min(1.0, 0.45 * ls_norm + 0.55 * ds_norm)
                base_sc += 0.36 * actr_recency * rel_gate

            if base_sc > 0.0:
                fused_scores[cid] = float(base_sc)

        if not fused_scores:
            return _finalize([], dense_by_cid, alpha_lex, None, qpp_abstained)

        # 7. Guard-Band OS-CFAR + 1D Otsu Spectral-Cliff Dynamic Sizing
        fused_ranked = sorted(fused_scores.items(), key=lambda x: -x[1])
        f_vals = np.array([sc for _, sc in fused_ranked], dtype=np.float64)
        cfar_thresh = os_cfar_cutoff(f_vals, guard_band=self.guard_band, n_total=n_chats)
        otsu_k = otsu_spectral_cutoff(f_vals[:60], max_k=50) if len(f_vals) >= 4 else len(f_vals)
        otsu_thresh = float(f_vals[otsu_k - 1]) if 0 < otsu_k <= len(f_vals) else cfar_thresh
        # Only tighten via Otsu when there is a sharp spectral drop (cliff ratio <= 0.65)
        if 0 < otsu_k < len(f_vals) and f_vals[otsu_k] <= 0.65 * f_vals[otsu_k - 1]:
            dyn_thresh = max(cfar_thresh, otsu_thresh)
        else:
            dyn_thresh = cfar_thresh

        out_pairs: List[Tuple[str, float, str]] = []
        for cid, sc in fused_ranked:
            is_strong = (not qpp_abstained) and (sc >= dyn_thresh)
            if is_strong:
                out_pairs.append((cid, sc, "match"))
            elif include_weak:
                out_pairs.append((cid, sc, "weak"))

        return _finalize(out_pairs, dense_by_cid, alpha_lex, None, qpp_abstained)
