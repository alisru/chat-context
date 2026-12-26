"""Chat Context v2.3.0 — Memory Lifecycle Guard & SBL-WY-777 Isolated Working Memory.

Implements:
- Pinned / Locked Verbatim Rules (write-protection against silent agent overwrites)
- Contradiction & Drift Radar (lexical overlap + entity_key + deterministic PolarityAnalyzer)
- Cascading Provenance Delete (recursive traversal of memory_notes.parent_id and kg_edges)
- SBL-WY-777 49-Room Topic Routing & 7-Slot Active Cap (L3 archiving)
- Clamped 7-Tier Hybrid Symplectic Clock (strictly monotonic, zero zombie wrap-around)
- 4-Way Write Gate (save / update / flip_opposite / ignore / blocked_locked)

Pure Python 3.10+ stdlib only.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
import math
import re
import sqlite3
from typing import Any, Callable, Sequence
import zlib

try:
    from .db import decompress_text
except ImportError:  # pragma: no cover
    def decompress_text(val: Any) -> str:
        if isinstance(val, (bytes, bytearray, memoryview)):
            raw = bytes(val)
            try:
                return zlib.decompress(raw).decode("utf-8", errors="replace")
            except Exception:
                return raw.decode("utf-8", errors="replace")
        return "" if val is None else str(val)

_ITEM_ID_TITLE_RE = re.compile(r"^\s*\[([A-Za-z][A-Za-z0-9_]*-\d+[A-Za-z0-9_-]*)\]")
_ITEM_ID_BODY_RE = re.compile(r"(?im)^\s*(?:bug_id|task_id|issue_id)\s*:\s*([A-Za-z][A-Za-z0-9_]*-\d+[A-Za-z0-9_-]*)")


def _extract_explicit_item_id(title: str, content: str) -> str:
    m = _ITEM_ID_TITLE_RE.match(title or "")
    if m:
        return m.group(1).lower()
    m = _ITEM_ID_BODY_RE.search(content or "")
    if m:
        return m.group(1).lower()
    return ""


def _decode_content(val: Any) -> str:
    if isinstance(val, (bytes, bytearray, memoryview)):
        return decompress_text(val)
    return "" if val is None else str(val)

_STOPWORDS: frozenset[str] = frozenset(
    {
        "a", "an", "and", "are", "as", "at", "be", "been", "being", "by", "for",
        "from", "has", "have", "had", "i", "if", "in", "into", "is", "it", "its",
        "me", "my", "of", "on", "or", "our", "should", "so", "that", "the", "their",
        "them", "then", "there", "these", "they", "this", "to", "us", "was", "we",
        "were", "what", "when", "where", "which", "while", "who", "will", "with",
        "would", "you", "your",
    }
)
_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9_.\-/]*")
_MEMORY_NODE_TYPES = frozenset({"memory", "memory_note", "memory_notes", "note"})

# Clamped 7-Tier Hybrid Symplectic Clock (Q0..Q6)
OMEGA_TIERS: tuple[float, ...] = (0.0, 0.02, 0.06, 0.15, 0.35, 0.70, 1.15)
TIER_HALF_LIVES_DAYS: tuple[float | None, ...] = (None, 365.0, 90.0, 30.0, 7.0, 2.0, 0.25)

_CATEGORY_OMEGA_TIER: dict[str, int] = {
    "invariant": 0,
    "verbatim": 0,
    "rule": 1,
    "constraint": 1,
    "decision": 2,
    "architecture": 2,
    "general": 3,
    "preference": 3,
    "lesson": 2,
    "postmortem": 2,
    "task": 4,
    "todo": 4,
    "wip": 4,
    "session": 5,
    "debug": 5,
    "ephemeral": 6,
    "scratch": 6,
}

_STACK_TRACE_RE = re.compile(
    r"(?:Traceback \(most recent call last\):|"
    r"^\s*File \"[^\"]+\", line \d+|"
    r"^\s+at\s+\S+\s+\([^)]+:\d+:\d+\)|"
    r"^\s*Caused by:\s+\S+Exception)",
    re.MULTILINE,
)

_POLARITY_REVERSAL_SIGNALS = frozenset(
    {
        "directive_polarity_flip",
        "preference_inversion",
        "preference_shift",
        "explicit_migration",
        "antonym_flip",
        "negation_flip",
    }
)

_DEFAULT_ANTONYM_PAIRS: tuple[tuple[str, str], ...] = (
    ("enable", "disable"), ("enabled", "disabled"),
    ("sqlite", "postgres"), ("sqlite", "postgresql"), ("sqlite", "mysql"),
    ("sql", "nosql"), ("local", "cloud"), ("offline", "online"),
    ("sync", "async"), ("synchronous", "asynchronous"),
    ("allow", "deny"), ("allow", "block"), ("include", "exclude"),
    ("true", "false"), ("on", "off"), ("strict", "lenient"),
    ("manual", "automatic"), ("manual", "auto"), ("rest", "graphql"),
    ("monolith", "microservices"), ("mutable", "immutable"),
    ("public", "private"), ("push", "pull"), ("keep", "delete"),
)


def hybrid_recency(omega_tier: int, age_days: float) -> float:
    """Clamped 7-tier hybrid symplectic recency weight (monotonic, zero zombie wrap-around)."""
    tier = max(0, min(len(OMEGA_TIERS) - 1, int(omega_tier)))
    if tier == 0:
        return 1.0
    age = max(0.0, float(age_days))
    omega = OMEGA_TIERS[tier]
    half_life = TIER_HALF_LIVES_DAYS[tier]
    assert half_life is not None
    symplectic = math.cos(min(math.pi / 2.0, 0.25 * omega * age))
    exp_decay = 2.0 ** (-age / half_life)
    return 0.5 * symplectic + 0.5 * exp_decay


def route_room(
    title: str,
    content: str = "",
    tags: str = "",
    entity_key: str = "",
    topic_id: int | None = None,
) -> int:
    """Deterministically route a memory note into one of 49 isolated topic rooms (0..48)."""
    if topic_id is not None:
        return int(topic_id) % 49
    primary_tag = ""
    if tags:
        parts = [t.strip().lower() for t in re.split(r"[,;\s]+", tags) if t.strip()]
        if parts:
            primary_tag = parts[0]
    key = (
        primary_tag
        or (entity_key or "").strip().lower()
        or (title or "").strip().lower()
        or (content or "").strip().lower()
    )
    if not key:
        return 0
    return (zlib.crc32(key.encode("utf-8")) & 0xFFFFFFFF) % 49


def _is_stack_trace(text: str) -> bool:
    if not text:
        return False
    return bool(_STACK_TRACE_RE.search(text))


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _tokenize(text: str, *, remove_stopwords: bool = True) -> list[str]:
    tokens = [t.rstrip(".-/") for t in _TOKEN_RE.findall((text or "").lower())]
    tokens = [t for t in tokens if t]
    if not remove_stopwords:
        return tokens
    return [t for t in tokens if t not in _STOPWORDS and len(t) > 1]


def _normalize_phrase(phrase: str) -> str:
    return " ".join(_tokenize(phrase, remove_stopwords=True)[:4])


def _fetch_dicts(cur: sqlite3.Cursor) -> list[dict[str, Any]]:
    if cur.description is None:
        return []
    cols = [c[0] for c in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def _fetchone_dict(cur: sqlite3.Cursor) -> dict[str, Any] | None:
    if cur.description is None:
        return None
    row = cur.fetchone()
    if row is None:
        return None
    cols = [c[0] for c in cur.description]
    return dict(zip(cols, row))


@dataclass(slots=True)
class PolarityResult:
    has_conflict: bool = False
    is_supersession: bool = False
    score: float = 0.0
    signals: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "has_conflict": self.has_conflict,
            "is_supersession": self.is_supersession,
            "score": round(self.score, 4),
            "signals": list(self.signals),
            "reasons": list(self.reasons),
        }


@dataclass(slots=True)
class ConflictProposal:
    existing_id: int
    existing_title: str
    similarity: float
    reason: str
    recommended_action: str
    signals: list[str] = field(default_factory=list)
    is_locked: bool = False
    is_pinned: bool = False
    jaccard: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "existing_id": self.existing_id,
            "existing_title": self.existing_title,
            "similarity": round(float(self.similarity), 4),
            "jaccard": round(float(self.jaccard), 4),
            "reason": self.reason,
            "recommended_action": self.recommended_action,
            "signals": list(self.signals),
            "is_locked": self.is_locked,
            "is_pinned": self.is_pinned,
        }


class PolarityAnalyzer:
    """Deterministic detector for contradiction and preference-drift cues."""

    _POS_DIRECTIVE_RE = re.compile(
        r"\b(?:always\s+use|must\s+use|default\s+to|stick\s+with|use|prefer|adopt|enable|keep|require)\s+"
        r"([a-z0-9](?:[a-z0-9_\-/]|\.(?=[a-z0-9]))*(?:[ \t]+[a-z0-9](?:[a-z0-9_\-/]|\.(?=[a-z0-9]))*){0,2})",
        re.IGNORECASE,
    )
    _NEG_DIRECTIVE_RE = re.compile(
        r"\b(?:never\s+use|don['’]t\s+use|do\s+not\s+use|must\s+not\s+use|stop\s+using|no\s+longer\s+use|"
        r"avoid|disable|ban|forbid|drop|remove|deprecate)\s+"
        r"([a-z0-9](?:[a-z0-9_\-/]|\.(?=[a-z0-9]))*(?:[ \t]+[a-z0-9](?:[a-z0-9_\-/]|\.(?=[a-z0-9]))*){0,2})",
        re.IGNORECASE,
    )
    _SWITCH_RE = re.compile(
        r"\b(?:switch(?:ed|ing)?|migrat(?:e|ed|ing)|mov(?:e|ed|ing)|transition(?:ed|ing)?)\s+"
        r"from\s+([a-z0-9][a-z0-9_.\-/]*(?:\s+[a-z0-9][a-z0-9_.\-/]*)?)\s+"
        r"to\s+([a-z0-9][a-z0-9_.\-/]*(?:\s+[a-z0-9][a-z0-9_.\-/]*)?)",
        re.IGNORECASE,
    )
    _PREFER_OVER_RE = re.compile(
        r"\bprefer\s+([a-z0-9][a-z0-9_.\-/]*(?:\s+[a-z0-9][a-z0-9_.\-/]*)?)\s+"
        r"over\s+([a-z0-9][a-z0-9_.\-/]*(?:\s+[a-z0-9][a-z0-9_.\-/]*)?)",
        re.IGNORECASE,
    )
    _NEGATION_TOKENS = frozenset(
        {"not", "never", "no", "none", "don't", "dont", "doesn't", "cannot", "can't", "without", "avoid", "disabled"}
    )
    _CLAUSE_SPLIT_RE = re.compile(r"[.!?\n;]+")
    _PARAM_KV_RE = re.compile(
        r"\b([a-z][a-z0-9_\-]{1,30})\s*(?:=|:)\s*"
        r"(\d+(?:\.\d+)?)\s*(%|ms|s|sec|seconds|m|min|minutes|h|hours|d|days|kb|mb|gb)?\b",
        re.IGNORECASE,
    )

    def __init__(self, antonym_pairs: Sequence[tuple[str, str]] | None = None) -> None:
        pairs = _DEFAULT_ANTONYM_PAIRS if antonym_pairs is None else tuple(antonym_pairs)
        self._antonym_pairs = tuple((a.lower(), b.lower()) for a, b in pairs)

    def analyze(self, existing_text: str | None, candidate_text: str | None) -> PolarityResult:
        res = PolarityResult()
        ex = existing_text if isinstance(existing_text, str) else ("" if existing_text is None else str(existing_text))
        ca = candidate_text if isinstance(candidate_text, str) else ("" if candidate_text is None else str(candidate_text))
        if not ex.strip() or not ca.strip():
            return res
        self._check_directives(ex, ca, res)
        self._check_transitions(ex, ca, res)
        self._check_antonyms(ex, ca, res)
        self._check_negation_flips(ex, ca, res)
        self._check_numeric_drift(ex, ca, res)
        res.signals = list(dict.fromkeys(res.signals))
        res.score = min(1.0, res.score)
        res.has_conflict = bool(res.signals)
        return res

    _PRE_NEG_RE = re.compile(
        r"(?:never|not|don['’]t|dont|doesn['’]t|cannot|can['’]t|no\s+longer)\s+$",
        re.IGNORECASE,
    )

    def _extract_directives(self, text: str) -> tuple[set[str], set[str]]:
        neg, neg_spans = set(), []
        for m in self._NEG_DIRECTIVE_RE.finditer(text):
            norm = _normalize_phrase(m.group(1))
            if norm:
                neg.add(norm)
                neg_spans.append(m.span())
        pos = set()
        for m in self._POS_DIRECTIVE_RE.finditer(text):
            s, e = m.span()
            if any(ns <= s and e <= ne for ns, ne in neg_spans):
                continue
            norm = _normalize_phrase(m.group(1))
            if not norm:
                continue
            prefix = text[max(0, s - 16) : s]
            if self._PRE_NEG_RE.search(prefix):
                neg.add(norm)
            else:
                pos.add(norm)
        return pos, neg

    @staticmethod
    def _overlap(a_set: set[str], b_set: set[str]) -> list[str]:
        hits: list[str] = []
        for a in a_set:
            at = set(a.split())
            for b in b_set:
                if a == b:
                    hits.append(a)
                else:
                    bt = set(b.split())
                    sh = at & bt
                    if sh and len(sh) >= min(len(at), len(bt)):
                        hits.append(" ".join(sorted(sh)))
        return sorted(set(hits))

    def _check_directives(self, ex: str, ca: str, res: PolarityResult) -> None:
        ep, en = self._extract_directives(ex)
        cp, cn = self._extract_directives(ca)
        p2n = self._overlap(ep, cn)
        n2p = self._overlap(en, cp)
        if p2n:
            res.signals.append("directive_polarity_flip")
            res.reasons.append(f"Directive flip (use -> avoid): {', '.join(p2n[:3])}")
            res.score += 0.65
            res.is_supersession = True
        if n2p:
            res.signals.append("directive_polarity_flip")
            res.reasons.append(f"Directive flip (avoid -> use): {', '.join(n2p[:3])}")
            res.score += 0.65
            res.is_supersession = True

    def _check_transitions(self, ex: str, ca: str, res: PolarityResult) -> None:
        ex_toks = set(_tokenize(ex))
        for m in self._SWITCH_RE.finditer(ca):
            old_t, new_t = _normalize_phrase(m.group(1)), _normalize_phrase(m.group(2))
            if old_t and new_t and old_t != new_t and (set(old_t.split()) & ex_toks):
                res.signals.append("explicit_migration")
                res.reasons.append(f"Explicit switch from '{old_t}' to '{new_t}'")
                res.score += 0.70
                res.is_supersession = True

        ex_prefs = [
            (_normalize_phrase(m.group(1)), _normalize_phrase(m.group(2)))
            for m in self._PREFER_OVER_RE.finditer(ex)
        ]
        ex_prefs = [(p, r) for p, r in ex_prefs if p and r]

        for m in self._PREFER_OVER_RE.finditer(ca):
            pref, rej = _normalize_phrase(m.group(1)), _normalize_phrase(m.group(2))
            if not pref or not rej:
                continue
            pref_toks, rej_toks = set(pref.split()), set(rej.split())
            inverted = False
            for ex_p, ex_r in ex_prefs:
                if (pref_toks & set(ex_r.split())) and (rej_toks & set(ex_p.split())):
                    res.signals.append("preference_inversion")
                    res.reasons.append(f"Preference inversion: '{ex_p} over {ex_r}' -> '{pref} over {rej}'")
                    res.score += 0.70
                    res.is_supersession = True
                    inverted = True
                    break
            if not inverted and (rej_toks & ex_toks) and not (pref_toks & ex_toks):
                res.signals.append("preference_shift")
                res.reasons.append(f"Preference shift toward '{pref}' over '{rej}'")
                res.score += 0.55
                res.is_supersession = True

    def _check_antonyms(self, ex: str, ca: str, res: PolarityResult) -> None:
        et = set(_tokenize(ex, remove_stopwords=False))
        ct = set(_tokenize(ca, remove_stopwords=False))
        flips: list[str] = []
        for l, r in self._antonym_pairs:
            if l in et and r not in et and r in ct and l not in ct:
                flips.append(f"{l} -> {r}")
            elif r in et and l not in et and l in ct and r not in ct:
                flips.append(f"{r} -> {l}")
        if flips:
            res.signals.append("antonym_flip")
            res.reasons.append(f"Antonym flip: {', '.join(flips[:4])}")
            res.score += min(0.60, 0.35 * len(flips))
            res.is_supersession = True

    def _check_negation_flips(self, ex: str, ca: str, res: PolarityResult) -> None:
        def parse(txt: str) -> list[tuple[bool, set[str]]]:
            out = []
            for cl in self._CLAUSE_SPLIT_RE.split(txt):
                raw = re.findall(r"[a-z0-9']+", cl.lower().replace("\u2019", "'"))
                if not raw:
                    continue
                neg = any(t in self._NEGATION_TOKENS for t in raw)
                toks = {t for t in _tokenize(cl) if t not in self._NEGATION_TOKENS}
                if toks:
                    out.append((neg, toks))
            return out

        ex_clauses = parse(ex)
        ca_clauses = parse(ca)
        for en, et in ex_clauses:
            if len(et) < 2:
                continue
            for cn, ct in ca_clauses:
                if len(ct) < 2 or en == cn:
                    continue
                sh = et & ct
                union = et | ct
                if len(sh) >= 2 and union and (len(sh) / len(union)) >= 0.45:
                    res.signals.append("negation_flip")
                    res.reasons.append(f"Negation flip on shared subject ({', '.join(sorted(sh)[:4])})")
                    res.score += 0.55
                    return

    def _check_numeric_drift(self, ex: str, ca: str, res: PolarityResult) -> None:
        def extract(txt: str) -> dict[str, tuple[float, str]]:
            out = {}
            for m in self._PARAM_KV_RE.finditer(txt):
                k = m.group(1).lower()
                if k not in _STOPWORDS:
                    out[k] = (float(m.group(2)), (m.group(3) or "").lower())
            return out

        ek, ck = extract(ex), extract(ca)
        changes = [
            f"{k}: {ek[k][0]:g}{ek[k][1]} -> {ck[k][0]:g}{ck[k][1]}"
            for k in sorted(set(ek) & set(ck))
            if ek[k] != ck[k]
        ]
        if changes:
            res.signals.append("numeric_parameter_change")
            res.reasons.append(f"Numeric parameter change: {', '.join(changes[:3])}")
            res.score += 0.45
            res.is_supersession = True


class MemoryLifecycleGuard:
    """Lifecycle guard for verbatim rule protection, drift scanning, 49-room routing, and 4-way write gating."""

    _REQUIRED_COLUMNS = (
        ("pinned", "INTEGER DEFAULT 0"),
        ("locked", "INTEGER DEFAULT 0"),
        ("parent_id", "INTEGER DEFAULT NULL"),
        ("room_id", "INTEGER DEFAULT 0"),
        ("omega_tier", "INTEGER DEFAULT 3"),
        ("memory_tier", "TEXT DEFAULT 'active'"),
    )

    def ensure_schema(self, conn: sqlite3.Connection | None = None) -> list[str]:
        target = self if isinstance(self, sqlite3.Connection) else (conn if conn is not None else self.conn)
        return MemoryLifecycleGuard._ensure_schema_on_connection(target)

    def __init__(
        self,
        conn: sqlite3.Connection,
        polarity_analyzer: PolarityAnalyzer | None = None,
        *,
        similarity_threshold: float = 0.25,
        duplicate_threshold: float = 0.65,
        entity_match_boost: float = 0.35,
    ) -> None:
        self.conn = conn
        self.polarity = polarity_analyzer or PolarityAnalyzer()
        self.similarity_threshold = similarity_threshold
        self.duplicate_threshold = duplicate_threshold
        self.entity_match_boost = entity_match_boost

    @staticmethod
    def route_room(
        title: str,
        content: str = "",
        tags: str = "",
        entity_key: str = "",
        topic_id: int | None = None,
    ) -> int:
        return route_room(title, content=content, tags=tags, entity_key=entity_key, topic_id=topic_id)

    @classmethod
    def _ensure_schema_on_connection(cls, conn: sqlite3.Connection) -> list[str]:
        cur = conn.cursor()
        if cur.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='memory_notes'").fetchone() is None:
            return []
        existing = {row[1] for row in cur.execute("PRAGMA table_info(memory_notes)").fetchall()}
        added: list[str] = []
        for col, cdef in cls._REQUIRED_COLUMNS:
            if col not in existing:
                cur.execute(f"ALTER TABLE memory_notes ADD COLUMN {col} {cdef}")
                added.append(col)
        if added:
            conn.commit()
        return added

    def _table_exists(self, name: str) -> bool:
        return (
            self.conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name = ?", (name,)
            ).fetchone()
            is not None
        )

    def _memory_notes_columns(self) -> set[str]:
        return {row[1] for row in self.conn.execute("PRAGMA table_info(memory_notes)").fetchall()}

    def _active_validity_clauses(self, cols: set[str], now_iso: str) -> tuple[str, list[Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if "expires_at" in cols:
            clauses.append(" AND (expires_at IS NULL OR expires_at = '' OR expires_at > ?)")
            params.append(now_iso)
        if "valid_to" in cols:
            clauses.append(" AND (valid_to IS NULL OR valid_to = '' OR valid_to > ?)")
            params.append(now_iso)
        return "".join(clauses), params

    def enforce_room_cap(
        self,
        room_id: int,
        workspace: str = "default",
        max_slots: int = 7,
    ) -> list[int]:
        """Demote oldest unpinned, unlocked active notes beyond max_slots in a room to l3_archived."""
        if not self._table_exists("memory_notes"):
            return []
        self.ensure_schema()
        cap = max(0, int(max_slots))
        cur = self.conn.cursor()
        cols = self._memory_notes_columns()
        validity_sql, validity_params = self._active_validity_clauses(cols, _utc_now_iso())
        ws_sql = "AND (workspace = ? OR workspace IS NULL OR workspace = '')" if "workspace" in cols else ""
        params: list[Any] = [int(room_id) % 49]
        if "workspace" in cols:
            params.append(workspace)
        params.extend(validity_params)
        rows = _fetch_dicts(
            cur.execute(
                f"""
                SELECT id, COALESCE(pinned, 0) AS pinned, COALESCE(locked, 0) AS locked,
                       COALESCE(updated, created, '') AS ts
                FROM memory_notes
                WHERE LOWER(COALESCE(status, 'active')) = 'active'
                  AND COALESCE(memory_tier, 'active') = 'active'
                  AND COALESCE(room_id, 0) = ?
                  {ws_sql}
                  {validity_sql}
                ORDER BY ts DESC, id DESC
                """,
                params,
            )
        )
        if len(rows) <= cap:
            return []

        protected = [r for r in rows if r["pinned"] or r["locked"]]
        evictable = [r for r in rows if not r["pinned"] and not r["locked"]]
        remaining_slots = max(0, cap - len(protected))
        to_demote = [int(r["id"]) for r in evictable[remaining_slots:]]
        if to_demote:
            for i in range(0, len(to_demote), 400):
                batch = to_demote[i : i + 400]
                ph = ",".join("?" for _ in batch)
                cur.execute(
                    f"UPDATE memory_notes SET memory_tier = 'l3_archived' WHERE id IN ({ph})",
                    batch,
                )
            self.conn.commit()
        return to_demote

    def evaluate_write_gate(
        self,
        title: str,
        content: str,
        entity_key: str = "",
        tags: str = "",
        workspace: str = "default",
        category: str = "general",
        topic_id: int | None = None,
    ) -> dict[str, Any]:
        """4-Way Write Gate returning save | update | flip_opposite | ignore | blocked_locked."""
        self.ensure_schema()
        cat_low = (category or "general").strip().lower()
        omega_tier = _CATEGORY_OMEGA_TIER.get(cat_low, 3)
        rid = route_room(title, content=content, tags=tags, entity_key=entity_key, topic_id=topic_id)

        stripped_content = (content or "").strip()
        if len(stripped_content) < 24 and cat_low not in ("decision", "rule"):
            return {
                "action": "ignore",
                "target_id": None,
                "room_id": rid,
                "omega_tier": omega_tier,
                "reason": "Ignored short chatter (< 24 chars)",
                "conflicts": [],
            }
        if _is_stack_trace(stripped_content):
            return {
                "action": "ignore",
                "target_id": None,
                "room_id": rid,
                "omega_tier": omega_tier,
                "reason": "Ignored stack trace noise",
                "conflicts": [],
            }

        conflicts = self.scan_conflicts(
            title=title,
            content=content,
            entity_key=entity_key,
            workspace=workspace,
            room_id=rid,
        )

        if conflicts:
            top = conflicts[0]
            top_id = int(top["existing_id"])
            top_signals = set(top.get("signals") or ())
            is_locked = bool(top.get("is_locked", False))

            # 1. Polarity reversal / preference inversion
            if top_signals & _POLARITY_REVERSAL_SIGNALS:
                if is_locked:
                    return {
                        "action": "blocked_locked",
                        "target_id": top_id,
                        "room_id": rid,
                        "omega_tier": omega_tier,
                        "reason": f"Locked rule #{top_id} blocks polarity reversal: {top.get('reason', '')}",
                        "conflicts": conflicts,
                    }
                return {
                    "action": "flip_opposite",
                    "target_id": top_id,
                    "room_id": rid,
                    "omega_tier": omega_tier,
                    "reason": top.get("reason", "Polarity reversal detected"),
                    "conflicts": conflicts,
                }

            # 2. Numeric parameter drift -> update (or blocked_locked)
            if "numeric_parameter_change" in top_signals:
                if is_locked:
                    return {
                        "action": "blocked_locked",
                        "target_id": top_id,
                        "room_id": rid,
                        "omega_tier": omega_tier,
                        "reason": f"Locked rule #{top_id} blocks numeric update: {top.get('reason', '')}",
                        "conflicts": conflicts,
                    }
                return {
                    "action": "update",
                    "target_id": top_id,
                    "room_id": rid,
                    "omega_tier": omega_tier,
                    "reason": top.get("reason", "Numeric parameter change detected"),
                    "conflicts": conflicts,
                }

            # 3. Near-identical active note (jaccard >= 0.85 with no polarity conflict) -> ignore
            jaccard = float(top.get("jaccard", 0.0))
            if jaccard >= 0.85:
                return {
                    "action": "ignore",
                    "target_id": top_id,
                    "room_id": rid,
                    "omega_tier": omega_tier,
                    "reason": f"Near-identical active note #{top_id} (jaccard={jaccard:.2f})",
                    "conflicts": conflicts,
                }

            # 4. High similarity without reversal -> update (or blocked_locked)
            if "near_duplicate" in top_signals or float(top.get("similarity", 0.0)) >= self.duplicate_threshold:
                if is_locked:
                    return {
                        "action": "blocked_locked",
                        "target_id": top_id,
                        "room_id": rid,
                        "omega_tier": omega_tier,
                        "reason": f"Locked rule #{top_id} blocks update: {top.get('reason', '')}",
                        "conflicts": conflicts,
                    }
                return {
                    "action": "update",
                    "target_id": top_id,
                    "room_id": rid,
                    "omega_tier": omega_tier,
                    "reason": top.get("reason", "High similarity match"),
                    "conflicts": conflicts,
                }

        return {
            "action": "save",
            "target_id": None,
            "room_id": rid,
            "omega_tier": omega_tier,
            "reason": "Novel memory fact",
            "conflicts": conflicts,
        }

    def set_pin_lock(
        self, note_id: int, pinned: bool | None = None, locked: bool | None = None
    ) -> dict[str, Any]:
        """Pin and/or lock a verbatim rule so automated agents cannot silently overwrite it."""
        if not self._table_exists("memory_notes"):
            return {"ok": False, "note_id": note_id, "error": f"Memory note {note_id} not found."}
        self.ensure_schema()
        cur = self.conn.cursor()
        cur.execute(
            "SELECT id, title, status, COALESCE(pinned, 0) AS pinned, COALESCE(locked, 0) AS locked "
            "FROM memory_notes WHERE id = ?",
            (note_id,),
        )
        row = _fetchone_dict(cur)
        if row is None:
            return {"ok": False, "note_id": note_id, "error": f"Memory note {note_id} not found."}

        updates, params, changed = [], [], {}
        new_pinned = bool(row["pinned"])
        new_locked = bool(row["locked"])
        if pinned is not None:
            new_pinned = bool(pinned)
            updates.append("pinned = ?")
            params.append(1 if new_pinned else 0)
            changed["pinned"] = new_pinned
        if locked is not None:
            new_locked = bool(locked)
            updates.append("locked = ?")
            params.append(1 if new_locked else 0)
            changed["locked"] = new_locked
        if updates:
            params.append(note_id)
            cur.execute(f"UPDATE memory_notes SET {', '.join(updates)} WHERE id = ?", params)
            self.conn.commit()
        return {
            "ok": True,
            "note_id": note_id,
            "title": row["title"],
            "status": row["status"],
            "pinned": new_pinned,
            "locked": new_locked,
            "changed": changed,
        }

    def can_modify(self, note_id: int, force: bool = False) -> tuple[bool, str]:
        """Block non-forced overwrites of locked verbatim rules."""
        if not self._table_exists("memory_notes"):
            return False, f"Memory note {note_id} not found."
        self.ensure_schema()
        cur = self.conn.cursor()
        cur.execute(
            "SELECT id, title, COALESCE(pinned, 0) AS pinned, COALESCE(locked, 0) AS locked "
            "FROM memory_notes WHERE id = ?",
            (note_id,),
        )
        row = _fetchone_dict(cur)
        if row is None:
            return False, f"Memory note {note_id} not found."
        if bool(row["locked"]) and not force:
            return (
                False,
                f"Blocked: memory note {note_id} ('{row['title']}') is locked as a verbatim rule. "
                "Unlock it or pass force=True to modify.",
            )
        return True, "Modification allowed."

    def scan_conflicts(
        self,
        title: str,
        content: str,
        entity_key: str = "",
        workspace: str = "default",
        exclude_id: int | None = None,
        room_id: int | None = None,
    ) -> list[dict[str, Any]]:
        """Scan active notes for contradictions, preference drift, or duplicates."""
        if not self._table_exists("memory_notes"):
            return []
        self.ensure_schema()
        cur = self.conn.cursor()
        cols = self._memory_notes_columns()
        validity_sql, validity_params = self._active_validity_clauses(cols, _utc_now_iso())
        ws_clause = "AND (workspace = ? OR workspace IS NULL OR workspace = '') " if "workspace" in cols else ""
        sql = (
            "SELECT id, title, content, entity_key, COALESCE(pinned, 0) AS pinned, "
            "COALESCE(locked, 0) AS locked FROM memory_notes "
            "WHERE LOWER(COALESCE(status, 'active')) = 'active' "
            + ws_clause
            + validity_sql
        )
        params: list[Any] = ([workspace] if "workspace" in cols else []) + list(validity_params)
        norm_ekey = (entity_key or "").strip().lower()
        if room_id is not None and "room_id" in cols:
            if norm_ekey:
                sql += " AND (room_id = ? OR room_id = 0 OR room_id IS NULL OR LOWER(COALESCE(entity_key, '')) = ?)"
                params.extend([int(room_id), norm_ekey])
            else:
                sql += " AND (room_id = ? OR room_id = 0 OR room_id IS NULL)"
                params.append(int(room_id))
        if exclude_id is not None:
            sql += " AND id != ?"
            params.append(exclude_id)
        rows = _fetch_dicts(cur.execute(sql, params))

        cand_text = f"{title or ''}\n{_decode_content(content)}".strip()
        cand_toks = set(_tokenize(cand_text))
        cand_title_toks = set(_tokenize(title or ""))
        cand_item_id = _extract_explicit_item_id(title or "", _decode_content(content))
        proposals: list[ConflictProposal] = []

        for row in rows:
            ex_title = str(row["title"] or "")
            ex_body = _decode_content(row["content"])
            ex_item_id = _extract_explicit_item_id(ex_title, ex_body)
            ekey_match = bool(norm_ekey and norm_ekey == (row.get("entity_key") or "").strip().lower())
            # Distinct explicit bug/task IDs (e.g. [B08-10] vs [B08-22]) are never duplicates/flips of each other
            if not ekey_match and cand_item_id and ex_item_id and cand_item_id != ex_item_id:
                continue
            ex_text = f"{ex_title}\n{ex_body}".strip()
            ex_toks = set(_tokenize(ex_text))
            ex_title_toks = set(_tokenize(ex_title))
            union = cand_toks | ex_toks
            jaccard = (len(cand_toks & ex_toks) / len(union)) if union else 0.0
            overlap_ratio = (
                len(cand_toks & ex_toks) / max(1, min(len(cand_toks), len(ex_toks)))
                if cand_toks and ex_toks
                else 0.0
            )
            sim = min(1.0, max(jaccard, overlap_ratio * 0.85) + (self.entity_match_boost if ekey_match else 0.0))

            pol = self.polarity.analyze(ex_text, cand_text)
            if not pol.has_conflict and sim < self.similarity_threshold:
                continue
            # Avoid false antonym collisions (e.g. 'on'/'off', 'include'/'exclude') between topically unrelated notes
            if not ekey_match and set(pol.signals) == {"antonym_flip"}:
                if sim < self.similarity_threshold or (
                    cand_title_toks and ex_title_toks and not (cand_title_toks & ex_title_toks) and sim < self.duplicate_threshold
                ):
                    continue

            reasons: list[str] = []
            signals: list[str] = list(pol.signals)
            if ekey_match:
                reasons.append(f"Same entity_key '{entity_key}'")
                signals.append("entity_key_match")
            reasons.extend(pol.reasons)

            is_locked = bool(row["locked"])
            if pol.has_conflict:
                action = "require_user_confirmation_locked" if is_locked else "supersede_existing"
            elif sim >= self.duplicate_threshold:
                reasons.append(f"High lexical overlap ({sim:.2f})")
                signals.append("near_duplicate")
                action = "skip_or_merge_locked" if is_locked else "merge_or_update"
            else:
                reasons.append(f"Related active note (similarity={sim:.2f})")
                action = "review_overlap"

            proposals.append(
                ConflictProposal(
                    existing_id=int(row["id"]),
                    existing_title=str(row["title"]),
                    similarity=sim,
                    jaccard=jaccard,
                    reason="; ".join(reasons) or "Overlap detected",
                    recommended_action=action,
                    signals=sorted(set(signals)),
                    is_locked=is_locked,
                    is_pinned=bool(row["pinned"]),
                )
            )

        proposals.sort(key=lambda p: (-len(p.signals), -p.similarity, p.existing_id))
        return [p.to_dict() for p in proposals]

    def cascade_delete(
        self, note_id: int, reason: str = "", dry_run: bool = False, force: bool = False
    ) -> dict[str, Any]:
        """Recursively archive a bad source memory and all derived children/KG descendants."""
        if not self._table_exists("memory_notes"):
            return {"ok": False, "note_id": note_id, "error": f"Memory note {note_id} not found."}
        self.ensure_schema()
        cur = self.conn.cursor()
        root = _fetchone_dict(
            cur.execute(
                "SELECT id, title, status, COALESCE(locked, 0) AS locked FROM memory_notes WHERE id = ?",
                (note_id,),
            )
        )
        if root is None:
            return {"ok": False, "note_id": note_id, "error": f"Memory note {note_id} not found."}
        if bool(root["locked"]) and not force and not dry_run:
            return {
                "ok": False,
                "note_id": note_id,
                "blocked_locked": True,
                "error": (
                    f"Blocked: memory note {note_id} ('{root['title']}') is locked as a verbatim rule. "
                    "Unlock it or pass force=True to cascade delete."
                ),
            }

        # BFS over memory_notes.parent_id and kg_edges (derived_from / supersedes)
        visited_notes: set[int] = {note_id}
        lineage: list[dict[str, Any]] = [
            {"note_id": note_id, "title": root["title"], "depth": 0, "via": "root"}
        ]
        queue: deque[tuple[int, int]] = deque([(note_id, 0)])
        has_kg = self._table_exists("kg_nodes") and self._table_exists("kg_edges")
        affected_kg_nodes: set[int] = set()

        while queue:
            curr_id, depth = queue.popleft()
            # 1. Direct parent_id children
            children = _fetch_dicts(
                cur.execute(
                    "SELECT id, title FROM memory_notes WHERE parent_id = ? "
                    "AND LOWER(COALESCE(status, 'active')) = 'active'",
                    (curr_id,),
                )
            )
            for ch in children:
                cid = int(ch["id"])
                if cid not in visited_notes:
                    visited_notes.add(cid)
                    lineage.append({"note_id": cid, "title": ch["title"], "depth": depth + 1, "via": "parent_id"})
                    queue.append((cid, depth + 1))

            # 2. KG edges (derived_from / supersedes) pointing to/from this note
            if has_kg:
                node_rows = cur.execute(
                    "SELECT id FROM kg_nodes WHERE LOWER(node_type) IN ('memory', 'memory_note', 'memory_notes', 'note') "
                    "AND ref_id = ?",
                    (str(curr_id),),
                ).fetchall()
                for (kg_nid,) in node_rows:
                    affected_kg_nodes.add(int(kg_nid))
                    edge_rows = cur.execute(
                        "SELECT src_id, dst_id, rel_type FROM kg_edges "
                        "WHERE dst_id = ? AND rel_type IN ('derived_from', 'supersedes')",
                        (kg_nid,),
                    ).fetchall()
                    for src_id, dst_id, rel_type in edge_rows:
                        target_nid = src_id
                        affected_kg_nodes.add(int(target_nid))
                        t_row = _fetchone_dict(
                            cur.execute("SELECT node_type, ref_id, label FROM kg_nodes WHERE id = ?", (target_nid,))
                        )
                        if t_row and str(t_row["node_type"]).lower() in _MEMORY_NODE_TYPES:
                            try:
                                derived_nid = int(t_row["ref_id"])
                            except (TypeError, ValueError):
                                continue
                            if derived_nid not in visited_notes:
                                m_active = _fetchone_dict(
                                    cur.execute(
                                        "SELECT id FROM memory_notes WHERE id = ? "
                                        "AND LOWER(COALESCE(status, 'active')) = 'active'",
                                        (derived_nid,),
                                    )
                                )
                                if not m_active:
                                    continue
                                visited_notes.add(derived_nid)
                                lineage.append(
                                    {
                                        "note_id": derived_nid,
                                        "title": t_row["label"],
                                        "depth": depth + 1,
                                        "via": f"kg_edge:{rel_type}",
                                    }
                                )
                                queue.append((derived_nid, depth + 1))

        all_ids = sorted(visited_notes)
        locked_ids: set[int] = set()
        for i in range(0, len(all_ids), 400):
            batch = all_ids[i : i + 400]
            ph = ",".join("?" for _ in batch)
            for (lid,) in cur.execute(
                f"SELECT id FROM memory_notes WHERE id IN ({ph}) AND COALESCE(locked, 0) = 1",
                batch,
            ).fetchall():
                locked_ids.add(int(lid))

        skipped_locked_ids: list[int] = []
        if not force and not dry_run and locked_ids:
            skipped_locked_ids = sorted(locked_ids)
            archived_ids = [nid for nid in all_ids if nid not in locked_ids]
        else:
            archived_ids = all_ids

        if not dry_run and archived_ids:
            now_iso = _utc_now_iso()
            cols = self._memory_notes_columns()
            has_valid_to = "valid_to" in cols
            for i in range(0, len(archived_ids), 400):
                batch = archived_ids[i : i + 400]
                ph = ",".join("?" for _ in batch)
                if has_valid_to:
                    cur.execute(
                        f"UPDATE memory_notes SET status = 'archived', valid_to = COALESCE(NULLIF(valid_to, ''), ?) "
                        f"WHERE id IN ({ph})",
                        [now_iso, *batch],
                    )
                else:
                    cur.execute(
                        f"UPDATE memory_notes SET status = 'archived' WHERE id IN ({ph})",
                        batch,
                    )
            self.conn.commit()

        return {
            "ok": True,
            "dry_run": dry_run,
            "root_note_id": note_id,
            "reason": reason,
            "archived_note_ids": archived_ids,
            "locked_note_ids": sorted(locked_ids),
            "skipped_locked_ids": skipped_locked_ids,
            "descendants_count": sum(1 for nid in archived_ids if nid != note_id),
            "affected_kg_node_ids": sorted(affected_kg_nodes),
            "lineage": lineage,
        }
