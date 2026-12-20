"""Chat Context v2.0.0 — Prompt DNA Extractor (E5) & Cognitive Telemetry Engine (E6).

Pure Python 3.10+ standard-library module operating directly on Chat Context's
SQLite database (`chats`, `topics`, `messages`, `canvases`).
"""

from __future__ import annotations

import difflib
import html
import json
import math
import re
import sqlite3
import urllib.parse
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

try:
    from .topics import sanitize_topic_label
except ImportError:  # pragma: no cover
    try:
        from topics import sanitize_topic_label  # type: ignore
    except ImportError:  # pragma: no cover
        def sanitize_topic_label(label: str) -> str:
            return str(label or "").strip()

try:
    from .storage_codec import decompress_text
except ImportError:  # pragma: no cover
    try:
        from storage_codec import decompress_text  # type: ignore
    except ImportError:  # pragma: no cover
        def decompress_text(val: Any) -> str:
            if val is None:
                return ""
            if isinstance(val, (bytes, bytearray)):
                return bytes(val).decode("utf-8", errors="replace")
            return str(val)

try:
    from .text_hygiene import noise_score
except ImportError:  # pragma: no cover
    try:
        from text_hygiene import noise_score  # type: ignore
    except ImportError:  # pragma: no cover
        def noise_score(_text: str) -> float:
            return 0.0

_WORD_RE = re.compile(r"[a-z0-9_]+")
_AGENT_LOG_NOISE_RE = re.compile(
    r"(?:"
    r"\b(?:logged\s+successfully|parent\s+agent|drafts\s+again|subagent\s+completed|"
    r"task\s+completed\s+successfully|heartbeat\s+check|tool_output|tool_response|"
    r"antigravity[/\\]brain|auto[-_ ]generated\s+checkpoint)\b"
    r"|Traceback\s+\(most\s+recent\s+call\s+last\):"
    r"|<\s*SYSTEM_MESSAGE\s*>"
    r"|\[\s*(?:DEBUG|TRACE|INFO|WARN|ERROR)\s*\]\s*\d{4}-\d{2}-\d{2}"
    r")",
    re.IGNORECASE,
)
_SPAN_RE = re.compile(r"\s+|[^\s\w]+|\w+")
_WS_COLLAPSE_RE = re.compile(r"\s+")

_STOPWORDS: frozenset[str] = frozenset(
    {
        "a", "an", "and", "are", "as", "at", "be", "by", "can", "do", "for",
        "from", "have", "i", "in", "is", "it", "me", "my", "of", "on", "or",
        "please", "so", "that", "the", "this", "to", "us", "we", "with", "you",
        "your",
    }
)


def _normalize_text(text: str) -> str:
    return _WS_COLLAPSE_RE.sub(" ", text).strip()


def _tokenize_words(text: str) -> set[str]:
    return set(_WORD_RE.findall(text.lower()))


def _jaccard_similarity(tokens_a: set[str], tokens_b: set[str]) -> float:
    if not tokens_a and not tokens_b:
        return 1.0
    if not tokens_a or not tokens_b:
        return 0.0
    inter = len(tokens_a & tokens_b)
    union = len(tokens_a | tokens_b)
    return inter / union if union else 0.0


def _parse_timestamp(raw: str | None) -> datetime | None:
    if raw is None:
        return None
    s = str(raw).strip()
    if not s:
        return None

    if re.fullmatch(r"\d+(?:\.\d+)?", s):
        try:
            val = float(s)
            if val > 1e12:
                val /= 1000.0
            return datetime.fromtimestamp(val, tz=timezone.utc)
        except (OSError, OverflowError, ValueError):
            return None

    iso = s[:-1] + "+00:00" if s.endswith(("Z", "z")) else s
    try:
        dt = datetime.fromisoformat(iso)
        return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
    except ValueError:
        pass

    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(s[:26], fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def _is_agent_log_noise(text: str | None) -> bool:
    """Return True if text looks like Antigravity/agent log noise or stack traces."""
    if not text:
        return False
    s = str(text)
    if _AGENT_LOG_NOISE_RE.search(s):
        return True
    try:
        if float(noise_score(s)) >= 0.65:
            return True
    except Exception:
        pass
    return False


def _finite(val: Any, default: float = 0.0) -> float:
    try:
        f = float(val)
    except (TypeError, ValueError, OverflowError):
        return default
    return f if math.isfinite(f) else default


def _table_exists(con: sqlite3.Connection, table_name: str) -> bool:
    try:
        row = con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name = ?",
            (table_name,),
        ).fetchone()
        return row is not None
    except sqlite3.Error:
        return False


def _table_columns(con: sqlite3.Connection, table_name: str) -> set[str]:
    if not _table_exists(con, table_name) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", table_name):
        return set()
    try:
        return {str(r[1]).lower() for r in con.execute(f"PRAGMA table_info({table_name})").fetchall()}
    except sqlite3.Error:
        return set()


def _median(values: list[int] | list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    n = len(ordered)
    mid = n // 2
    if n % 2 == 1:
        return float(ordered[mid])
    return (ordered[mid - 1] + ordered[mid]) / 2.0


@dataclass(slots=True)
class PromptTemplate:
    template_text: str
    variables: list[dict[str, Any]] = field(default_factory=list)
    occurrences: int = 0
    sample_chat_ids: list[str] = field(default_factory=list)
    avg_similarity: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "template_text": self.template_text,
            "variables": self.variables,
            "occurrences": self.occurrences,
            "sample_chat_ids": self.sample_chat_ids,
            "avg_similarity": round(self.avg_similarity, 4),
        }


@dataclass(slots=True)
class _PromptBucket:
    raw_text: str
    norm_text: str
    compare_text: str
    tokens: set[str]
    index_tokens: set[str]
    chat_ids: list[str]
    count: int


class PromptDNAExtractor:
    """E5 — Auto-templating engine for recurring user prompts across chats."""

    _MAX_COMPARE_CHARS: int = 1600
    _MAX_PROMPT_CHARS: int = 6000
    _MAX_SAMPLE_CHATS: int = 10
    _MAX_VAR_EXAMPLES: int = 5

    def __init__(self, con: sqlite3.Connection) -> None:
        self.con = con

    def find_recurring_prompts(
        self,
        min_occurrences: int = 2,
        min_sim: float = 0.65,
        min_chars: int = 30,
        limit: int = 10,
        workspace: str | None = None,
    ) -> list[dict[str, Any]]:
        min_occurrences = max(2, int(min_occurrences))
        min_sim = max(0.0, min(1.0, float(min_sim)))
        min_chars = max(1, int(min_chars))
        limit = max(1, int(limit))

        if not _table_exists(self.con, "messages") or not _table_exists(self.con, "chats"):
            return []

        rows = self._fetch_user_prompts(workspace=workspace, min_chars=min_chars)
        if not rows:
            return []

        buckets = self._build_exact_buckets(rows, min_chars=min_chars)
        if not buckets:
            return []

        clusters = self._cluster_buckets(buckets, min_sim=min_sim)
        templates: list[PromptTemplate] = []

        for cluster_buckets, member_sims in clusters:
            total_occurrences = sum(b.count for b in cluster_buckets)
            if total_occurrences < min_occurrences:
                continue

            raw_texts: list[str] = []
            unique_chat_ids: list[str] = []
            seen_chats: set[str] = set()
            for bucket in cluster_buckets:
                raw_texts.extend([bucket.raw_text] * bucket.count)
                for cid in bucket.chat_ids:
                    if cid not in seen_chats:
                        seen_chats.add(cid)
                        unique_chat_ids.append(cid)

            avg_sim = self._compute_cluster_avg_similarity(cluster_buckets, member_sims)
            template = self._extract_template(
                texts=raw_texts,
                occurrences=total_occurrences,
                sample_chat_ids=unique_chat_ids[: self._MAX_SAMPLE_CHATS],
                avg_similarity=avg_sim,
            )
            if template is not None:
                templates.append(template)

        templates.sort(
            key=lambda t: (t.occurrences, len(t.sample_chat_ids), t.avg_similarity),
            reverse=True,
        )
        return [t.to_dict() for t in templates[:limit]]

    def _fetch_user_prompts(self, workspace: str | None, min_chars: int) -> list[tuple[str, str]]:
        msg_cols = _table_columns(self.con, "messages")
        chat_cols = _table_columns(self.con, "chats")
        if not {"chat_id", "role", "text"}.issubset(msg_cols) or "id" not in chat_cols:
            return []

        params: list[Any] = [min_chars]
        where_clauses = [
            "LOWER(m.role) = 'user'",
            "m.text IS NOT NULL",
            "(typeof(m.text) = 'blob' OR LENGTH(TRIM(m.text)) >= ?)",
        ]
        if workspace is not None and "workspace" in chat_cols:
            where_clauses.append("c.workspace = ?")
            params.append(workspace)

        ts_parts = []
        if "ts" in msg_cols:
            ts_parts.append("m.ts")
        if "started" in chat_cols:
            ts_parts.append("c.started")
        if "updated" in chat_cols:
            ts_parts.append("c.updated")
        ts_parts.append("''")
        order_idx = "m.idx ASC" if "idx" in msg_cols else "m.rowid ASC"

        sql = f"""
            SELECT m.chat_id, m.text
            FROM messages AS m
            INNER JOIN chats AS c ON c.id = m.chat_id
            WHERE {' AND '.join(where_clauses)}
            ORDER BY COALESCE({', '.join(ts_parts)}) DESC, {order_idx}
        """
        try:
            raw_rows = self.con.execute(sql, params).fetchall()
        except sqlite3.OperationalError:
            return []

        out: list[tuple[str, str]] = []
        for cid, txt in raw_rows:
            decoded = decompress_text(txt)
            if len(decoded.strip()) >= min_chars:
                out.append((str(cid), decoded))
        return out

    def _build_exact_buckets(self, rows: list[tuple[str, str]], min_chars: int) -> list[_PromptBucket]:
        grouped: dict[str, dict[str, Any]] = {}
        for chat_id, raw in rows:
            stripped = raw.strip()
            if len(stripped) > self._MAX_PROMPT_CHARS:
                continue
            if _is_agent_log_noise(stripped):
                continue
            norm = _normalize_text(stripped)
            if len(norm) < min_chars:
                continue
            entry = grouped.get(norm)
            if entry is None:
                tokens = _tokenize_words(norm)
                if not tokens:
                    continue
                meaningful = tokens - _STOPWORDS
                grouped[norm] = {
                    "raw_text": stripped,
                    "norm_text": norm,
                    "compare_text": norm[: self._MAX_COMPARE_CHARS].lower(),
                    "tokens": tokens,
                    "index_tokens": meaningful if meaningful else tokens,
                    "chat_ids": [chat_id],
                    "count": 1,
                }
            else:
                entry["count"] += 1
                entry["chat_ids"].append(chat_id)

        buckets = [_PromptBucket(**e) for e in grouped.values()]
        buckets.sort(key=lambda b: (b.count, -len(b.norm_text)), reverse=True)
        return buckets

    def _cluster_buckets(
        self,
        buckets: list[_PromptBucket],
        min_sim: float,
    ) -> list[tuple[list[_PromptBucket], list[float]]]:
        inverted_index: dict[str, list[int]] = defaultdict(list)
        for idx, bucket in enumerate(buckets):
            for tok in bucket.index_tokens:
                inverted_index[tok].append(idx)

        assigned = [False] * len(buckets)
        clusters: list[tuple[list[_PromptBucket], list[float]]] = []
        jaccard_floor = max(0.20, min_sim * 0.45)
        len_ratio_floor = max(0.25, min_sim * 0.50)

        for anchor_idx, anchor in enumerate(buckets):
            if assigned[anchor_idx]:
                continue
            assigned[anchor_idx] = True
            overlap_counts: Counter[int] = Counter()
            for tok in anchor.index_tokens:
                postings = inverted_index.get(tok)
                if not postings or len(postings) > 500:
                    continue
                for cand_idx in postings:
                    if cand_idx != anchor_idx and not assigned[cand_idx]:
                        overlap_counts[cand_idx] += 1

            cluster_members = [anchor]
            member_sims = [1.0]
            min_shared = 1 if len(anchor.index_tokens) <= 3 else 2
            anchor_len = len(anchor.compare_text)

            for cand_idx, shared_cnt in overlap_counts.most_common():
                if shared_cnt < min_shared or assigned[cand_idx]:
                    continue
                cand = buckets[cand_idx]
                longer = max(anchor_len, len(cand.compare_text))
                shorter = min(anchor_len, len(cand.compare_text))
                if longer == 0 or (shorter / longer) < len_ratio_floor:
                    continue
                jacc = _jaccard_similarity(anchor.tokens, cand.tokens)
                if jacc < jaccard_floor:
                    continue
                seq_ratio = difflib.SequenceMatcher(None, anchor.compare_text, cand.compare_text, autojunk=False).ratio()
                blended = 0.35 * jacc + 0.65 * seq_ratio
                if blended >= min_sim:
                    assigned[cand_idx] = True
                    cluster_members.append(cand)
                    member_sims.append(blended)

            clusters.append((cluster_members, member_sims))
        return clusters

    @staticmethod
    def _compute_cluster_avg_similarity(
        cluster_buckets: list[_PromptBucket],
        member_sims: list[float],
    ) -> float:
        total_weight = sum(b.count for b in cluster_buckets)
        if total_weight == 0:
            return 0.0
        weighted_sum = sum(sim * b.count for b, sim in zip(cluster_buckets, member_sims))
        return min(1.0, max(0.0, weighted_sum / total_weight))

    def _extract_template(
        self,
        texts: list[str],
        occurrences: int,
        sample_chat_ids: list[str],
        avg_similarity: float,
    ) -> PromptTemplate | None:
        unique_texts = list(dict.fromkeys(texts))
        if not unique_texts:
            return None
        if len(unique_texts) == 1:
            return PromptTemplate(
                template_text=unique_texts[0],
                variables=[],
                occurrences=occurrences,
                sample_chat_ids=sample_chat_ids,
                avg_similarity=avg_similarity,
            )

        sorted_by_len = sorted(unique_texts, key=len)
        anchor = sorted_by_len[len(sorted_by_len) // 2]
        others = [t for t in unique_texts if t != anchor]
        anchor_spans = _SPAN_RE.findall(anchor)
        n_spans = len(anchor_spans)
        if n_spans == 0:
            return None

        match_counts = [0] * n_spans
        insert_before = [False] * (n_spans + 1)

        for other in others:
            other_spans = _SPAN_RE.findall(other)
            matcher = difflib.SequenceMatcher(None, anchor_spans, other_spans, autojunk=False)
            for tag, i1, i2, j1, j2 in matcher.get_opcodes():
                if tag == "equal":
                    for i in range(i1, i2):
                        match_counts[i] += 1
                elif tag == "insert" and "".join(other_spans[j1:j2]).strip():
                    insert_before[i1] = True

        threshold = max(1, math.ceil(len(others) * 0.75))
        raw_segments: list[tuple[str, str]] = []
        for i, span in enumerate(anchor_spans):
            if insert_before[i]:
                raw_segments.append(("var", ""))
            raw_segments.append(("const", span) if match_counts[i] >= threshold else ("var", span))
        if insert_before[n_spans]:
            raw_segments.append(("var", ""))

        merged: list[tuple[str, str]] = []
        for kind, val in raw_segments:
            if merged and merged[-1][0] == kind:
                merged[-1] = (kind, merged[-1][1] + val)
            else:
                merged.append((kind, val))

        collapsed: list[tuple[str, str]] = []
        idx = 0
        while idx < len(merged):
            if (
                collapsed
                and collapsed[-1][0] == "var"
                and merged[idx][0] == "const"
                and not merged[idx][1].strip()
                and idx + 1 < len(merged)
                and merged[idx + 1][0] == "var"
            ):
                collapsed[-1] = ("var", collapsed[-1][1] + merged[idx][1] + merged[idx + 1][1])
                idx += 2
            else:
                collapsed.append(merged[idx])
                idx += 1

        if sum(len(val.strip()) for kind, val in collapsed if kind == "const") < 12:
            return None

        template_parts: list[str] = []
        regex_parts: list[str] = ["^"]
        var_names: list[str] = []
        var_counter = 0

        for kind, val in collapsed:
            if kind == "const":
                template_parts.append(val)
                regex_parts.append(re.escape(val))
            else:
                var_counter += 1
                var_name = f"var_{var_counter}"
                var_names.append(var_name)
                template_parts.append(f"{{{{{var_name}}}}}")
                regex_parts.append(f"(?P<{var_name}>.*?)")

        regex_parts.append("$")
        template_text = "".join(template_parts).strip()

        var_examples: dict[str, list[str]] = {name: [] for name in var_names}
        var_seen: dict[str, set[str]] = {name: set() for name in var_names}
        if var_names:
            try:
                pattern = re.compile("".join(regex_parts), re.DOTALL)
            except re.error:
                pattern = None
            if pattern is not None:
                for sample_text in unique_texts:
                    m = pattern.match(sample_text)
                    if not m:
                        continue
                    for name in var_names:
                        val = m.group(name).strip()
                        if val and val not in var_seen[name] and len(var_examples[name]) < self._MAX_VAR_EXAMPLES:
                            var_seen[name].add(val)
                            var_examples[name].append(val[:160])

        variables = [
            {"name": name, "placeholder": f"{{{{{name}}}}}", "examples": var_examples[name]}
            for name in var_names
        ]
        return PromptTemplate(
            template_text=template_text,
            variables=variables,
            occurrences=occurrences,
            sample_chat_ids=sample_chat_ids,
            avg_similarity=avg_similarity,
        )


class CognitiveTelemetryEngine:
    """E6 — Thought Seismograph, Curiosity Heatmap & Shipping Telemetry Engine."""

    def __init__(self, con: sqlite3.Connection) -> None:
        self.con = con

    def compute_seismograph(
        self,
        days: int = 90,
        workspace: str | None = None,
    ) -> dict[str, Any]:
        days = max(1, int(days))
        end_day = datetime.now(timezone.utc).date()
        start_day = end_day - timedelta(days=days - 1)
        day_keys = [(start_day + timedelta(days=offset)).isoformat() for offset in range(days)]
        day_set = set(day_keys)

        daily_chats: Counter[str] = Counter()
        daily_messages: Counter[str] = Counter()
        daily_canvases: Counter[str] = Counter()
        daily_topics: dict[str, set[str]] = defaultdict(set)
        hourly_counts: Counter[int] = Counter()
        by_source: Counter[str] = Counter()

        has_chats = _table_exists(self.con, "chats")
        has_topics = _table_exists(self.con, "topics")
        has_messages = _table_exists(self.con, "messages")
        has_canvases = _table_exists(self.con, "canvases")
        chat_cols = _table_columns(self.con, "chats") if has_chats else set()
        msg_cols = _table_columns(self.con, "messages") if has_messages else set()
        cv_cols = _table_columns(self.con, "canvases") if has_canvases else set()
        use_ws = workspace is not None and "workspace" in chat_cols

        if has_chats and "id" in chat_cols:
            params: list[Any] = [workspace] if use_ws else []
            where = "WHERE c.workspace = ?" if use_ws else ""
            c_src = "c.source" if "source" in chat_cols else "'unknown'"
            c_st = "c.started" if "started" in chat_cols else "NULL"
            c_up = "c.updated" if "updated" in chat_cols else "NULL"
            join_topics = has_topics and "topic_id" in chat_cols
            sql = (
                f"SELECT c.id, {c_src}, {c_st}, {c_up}, t.name FROM chats c LEFT JOIN topics t ON t.id = c.topic_id {where}"
                if join_topics
                else f"SELECT c.id, {c_src}, {c_st}, {c_up}, NULL FROM chats c {where}"
            )
            try:
                chat_rows = self.con.execute(sql, params).fetchall()
            except sqlite3.OperationalError:
                chat_rows = []
            for _cid, source, started, updated, topic_name in chat_rows:
                dt = _parse_timestamp(started) or _parse_timestamp(updated)
                if dt is None:
                    continue
                d_key = dt.date().isoformat()
                if d_key not in day_set:
                    continue
                src = (str(source).strip() if source else "unknown") or "unknown"
                daily_chats[d_key] += 1
                by_source[src] += 1
                if topic_name:
                    clean_topic = sanitize_topic_label(str(topic_name))
                    if clean_topic:
                        daily_topics[d_key].add(clean_topic)

        if has_messages and has_chats and "chat_id" in msg_cols and "id" in chat_cols:
            params = [workspace] if use_ws else []
            where = "WHERE c.workspace = ?" if use_ws else ""
            m_role = "m.role" if "role" in msg_cols else "NULL"
            m_ts_col = "m.ts" if "ts" in msg_cols else "NULL"
            c_st = "c.started" if "started" in chat_cols else "NULL"
            c_up = "c.updated" if "updated" in chat_cols else "NULL"
            sql = f"SELECT {m_role}, {m_ts_col}, {c_st}, {c_up} FROM messages m JOIN chats c ON c.id = m.chat_id {where}"
            try:
                msg_rows = self.con.execute(sql, params).fetchall()
            except sqlite3.OperationalError:
                msg_rows = []
            for role, m_ts, c_started, c_updated in msg_rows:
                explicit_dt = _parse_timestamp(m_ts)
                dt = explicit_dt or _parse_timestamp(c_started) or _parse_timestamp(c_updated)
                if dt is None:
                    continue
                d_key = dt.date().isoformat()
                if d_key not in day_set:
                    continue
                daily_messages[d_key] += 1
                # Only count hourly flow when message has an explicit timestamp (prevents bulk-import hour spikes)
                if explicit_dt is not None and (not role or str(role).strip().lower() == "user"):
                    hourly_counts[explicit_dt.hour] += 1

        chats_with_canvases: set[str] = set()
        if has_canvases and has_chats and "chat_id" in cv_cols and "id" in chat_cols:
            params = [workspace] if use_ws else []
            where = "WHERE c.workspace = ?" if use_ws else ""
            cv_u_col = "cv.updated" if "updated" in cv_cols else "NULL"
            c_up = "c.updated" if "updated" in chat_cols else "NULL"
            c_st = "c.started" if "started" in chat_cols else "NULL"
            sql = f"SELECT cv.chat_id, {cv_u_col}, {c_up}, {c_st} FROM canvases cv JOIN chats c ON c.id = cv.chat_id {where}"
            try:
                cv_rows = self.con.execute(sql, params).fetchall()
            except sqlite3.OperationalError:
                cv_rows = []
            for cv_cid, cv_u, c_u, c_s in cv_rows:
                dt = _parse_timestamp(cv_u) or _parse_timestamp(c_u) or _parse_timestamp(c_s)
                if dt is None:
                    continue
                d_key = dt.date().isoformat()
                if d_key in day_set:
                    daily_canvases[d_key] += 1
                    chats_with_canvases.add(str(cv_cid))

        total_chats = sum(daily_chats.values())
        total_messages = sum(daily_messages.values())
        total_canvases = sum(daily_canvases.values())

        signal_metric = "messages" if total_messages > 0 else "chats"
        signal_values = [daily_messages[d] if signal_metric == "messages" else daily_chats[d] for d in day_keys]
        mean_val = sum(signal_values) / len(signal_values) if signal_values else 0.0
        variance = sum((v - mean_val) ** 2 for v in signal_values) / len(signal_values) if signal_values else 0.0
        std_val = math.sqrt(variance)
        spike_threshold = mean_val + 1.5 * std_val

        # Robust Modified Z-Score (MAD) alongside mean/std so a single bulk-backfill day doesn't blind normal-day spikes
        median_val = _median(signal_values)
        mad_val = _median([abs(v - median_val) for v in signal_values])
        active_vals = [v for v in signal_values if v > 0]
        if mad_val == 0.0 and len(active_vals) >= 3:
            median_val = _median(active_vals)
            mad_val = _median([abs(v - median_val) for v in active_vals])

        def _modified_z(v: int) -> float:
            if mad_val > 0.0:
                return 0.6745 * (v - median_val) / mad_val
            if median_val > 0.0 and v > median_val:
                return (v - median_val) / max(1.0, median_val * 0.5)
            return 0.0

        daily_series: list[dict[str, Any]] = []
        curiosity_spikes: list[dict[str, Any]] = []
        cross_pollination_bridges: list[dict[str, Any]] = []

        for d, val in zip(day_keys, signal_values):
            classic_z = _finite((val - mean_val) / std_val if std_val > 0 else 0.0, 0.0)
            mod_z = _finite(_modified_z(val), 0.0)
            is_spike = val > 0 and (
                (std_val > 0 and val > spike_threshold)
                or (mod_z >= 3.5)
            )
            topics_today = sorted(daily_topics.get(d, set()))
            entry = {
                "date": d,
                "chats": daily_chats[d],
                "messages": daily_messages[d],
                "canvases": daily_canvases[d],
                "signal": val,
                "is_spike": is_spike,
                "modified_z_score": round(mod_z, 2),
                "topics": topics_today,
            }
            daily_series.append(entry)
            if is_spike:
                curiosity_spikes.append(
                    {
                        "date": d,
                        "signal": val,
                        "metric": signal_metric,
                        "z_score": round(classic_z, 2),
                        "modified_z_score": round(mod_z, 2),
                        "topics": topics_today,
                    }
                )
            if len(topics_today) >= 2:
                cross_pollination_bridges.append(
                    {"date": d, "topics": topics_today, "topic_count": len(topics_today)}
                )

        peak_flow_hours = [
            {"hour_utc": hr, "count": cnt}
            for hr, cnt in hourly_counts.most_common(5)
        ]
        shipping_ratio = round(len(chats_with_canvases) / total_chats, 4) if total_chats > 0 else 0.0
        canvases_per_chat = round(total_canvases / total_chats, 2) if total_chats > 0 else 0.0
        hourly_distribution = [hourly_counts.get(h, 0) for h in range(24)]

        # Top sanitized topics & deepest chats in window for actionable Seismograph leaderboards
        top_topics: list[dict[str, Any]] = []
        top_chats: list[dict[str, Any]] = []
        if has_chats and "id" in chat_cols:
            t_stats: dict[str, dict[str, Any]] = {}
            params_l: list[Any] = [workspace] if use_ws else []
            where_l = "WHERE c.workspace = ?" if use_ws else ""
            c_title = "c.title" if "title" in chat_cols else "''"
            c_src = "c.source" if "source" in chat_cols else "'unknown'"
            c_st = "c.started" if "started" in chat_cols else "NULL"
            c_up = "c.updated" if "updated" in chat_cols else "NULL"
            c_nmsgs = "c.n_msgs" if "n_msgs" in chat_cols else "0"
            c_url = "c.url" if "url" in chat_cols else "''"
            join_topics_l = has_topics and "topic_id" in chat_cols
            cv_sub = "(SELECT COUNT(*) FROM canvases cv WHERE cv.chat_id = c.id)" if (has_canvases and "chat_id" in cv_cols) else "0"
            t_sel = "t.name" if join_topics_l else "NULL"
            t_join = "LEFT JOIN topics t ON t.id = c.topic_id" if join_topics_l else ""
            sql_l = f"SELECT c.id, {c_title}, {c_src}, {c_st}, {c_up}, {c_nmsgs}, {c_url}, {t_sel}, {cv_sub} AS cv_cnt FROM chats c {t_join} {where_l}"
            window_chats = []
            try:
                lb_rows = self.con.execute(sql_l, params_l).fetchall()
            except sqlite3.OperationalError:
                lb_rows = []
            for cid, title, src, st, up, n_m, url, tname, cv_cnt in lb_rows:
                dt = _parse_timestamp(st) or _parse_timestamp(up)
                if dt is None or dt.date().isoformat() not in day_set:
                    continue
                clean_t = sanitize_topic_label(str(tname or "")) if tname else ""
                window_chats.append({
                    "chat_id": str(cid),
                    "title": str(title or "Untitled Chat"),
                    "source": str(src or "unknown"),
                    "date": dt.date().isoformat(),
                    "n_msgs": int(n_m or 0),
                    "canvases": int(cv_cnt or 0),
                    "url": str(url or ""),
                    "topic": clean_t,
                })
                if clean_t:
                    st_rec = t_stats.setdefault(clean_t, {"topic": clean_t, "chats": 0, "messages": 0, "canvases": 0})
                    st_rec["chats"] += 1
                    st_rec["messages"] += int(n_m or 0)
                    st_rec["canvases"] += int(cv_cnt or 0)
            top_topics = sorted(t_stats.values(), key=lambda x: (x["chats"], x["messages"]), reverse=True)[:10]
            top_chats = sorted(window_chats, key=lambda x: (x["n_msgs"], x["canvases"]), reverse=True)[:10]

        return {
            "days": days,
            "top_topics": top_topics,
            "top_chats": top_chats,
            "workspace": workspace or "all",
            "chats_count": total_chats,
            "messages_count": total_messages,
            "canvases_count": total_canvases,
            "chats_with_canvases": len(chats_with_canvases),
            "canvases_per_chat": canvases_per_chat,
            "shipping_ratio": shipping_ratio,
            "hourly_distribution": hourly_distribution,
            "signal_metric": signal_metric,
            "mean_daily_signal": round(mean_val, 2),
            "median_daily_signal": round(median_val, 2),
            "mad_daily_signal": round(mad_val, 2),
            "spike_threshold": round(spike_threshold, 2),
            "daily_series": daily_series,
            "curiosity_spikes": curiosity_spikes,
            "peak_flow_hours": peak_flow_hours,
            "by_source": dict(by_source),
            "cross_pollination_bridges": cross_pollination_bridges[-20:],
        }

    def render_seismograph_html(self, telemetry: dict[str, Any]) -> str:
        """Render an interactive, outlier-safe dark-mode HTML/SVG Thought Seismograph dashboard."""
        series = telemetry.get("daily_series") or []
        days_n = int(telemetry.get("days") or len(series) or 90)
        vals = [int(d.get("signal") or 0) for d in series]
        max_sig = max(vals, default=1) or 1
        nz = sorted(v for v in vals if v > 0)
        p95 = nz[int(len(nz) * 0.95)] if nz else max_sig
        use_log = max_sig > 25 and (p95 * 3 < max_sig or max_sig > 200)

        def _scale(v: int) -> float:
            if v <= 0:
                return 0.0
            if use_log:
                return math.log1p(v) / math.log1p(max_sig)
            return v / max_sig

        width = 760
        height = 190
        pad_x, pad_top, pad_bot = 20, 18, 28
        plot_h = height - pad_top - pad_bot
        step = (width - 2 * pad_x) / max(1, len(series) - 1) if len(series) > 1 else 0

        points: list[str] = []
        area_pts: list[str] = [f"{pad_x:.1f},{height - pad_bot:.1f}"]
        dot_els: list[str] = []
        for idx, item in enumerate(series):
            val = int(item.get("signal") or 0)
            d_str = html.escape(str(item.get("date", "")))
            x = pad_x + idx * step
            y = height - pad_bot - _scale(val) * plot_h
            points.append(f"{x:.1f},{y:.1f}")
            area_pts.append(f"{x:.1f},{y:.1f}")
            topics_preview = ", ".join((item.get("topics") or [])[:4]) or "general"
            tip = html.escape(
                f"{item.get('date')}: {item.get('chats', 0)} chats, {item.get('messages', 0)} msgs, {item.get('canvases', 0)} canvases | {topics_preview} (click to inspect)"
            )
            if item.get("is_spike"):
                dot_els.append(f'<circle class="day-hit" data-date="{d_str}" cx="{x:.1f}" cy="{y:.1f}" r="5.5" fill="#f43f5e" stroke="#0b0f17" stroke-width="1.5" style="cursor:pointer"><title>{tip}</title></circle>')
            elif val > 0:
                dot_els.append(f'<circle class="day-hit" data-date="{d_str}" cx="{x:.1f}" cy="{y:.1f}" r="3.2" fill="#22d3ee" opacity="0.85" style="cursor:pointer"><title>{tip}</title></circle>')
        area_pts.append(f"{pad_x + max(0, len(series) - 1) * step:.1f},{height - pad_bot:.1f}")

        start_lbl = html.escape(str(series[0].get("date", ""))) if series else ""
        mid_lbl = html.escape(str(series[len(series) // 2].get("date", ""))) if series else ""
        end_lbl = html.escape(str(series[-1].get("date", ""))) if series else ""

        heatmap_cells: list[str] = []
        for idx, item in enumerate(series):
            val = int(item.get("signal") or 0)
            d_str = html.escape(str(item.get("date", "")))
            intensity = math.log1p(val) / math.log1p(max(1, p95)) if val > 0 else 0.0
            if val == 0:
                color = "#131c2e"
            elif intensity < 0.30:
                color = "#164e63"
            elif intensity < 0.55:
                color = "#0284c7"
            elif intensity < 0.85:
                color = "#06b6d4"
            else:
                color = "#34d399"
            is_outlier = val > p95 and p95 > 0
            stroke_attr = ' stroke="#fbbf24" stroke-width="1.6"' if is_outlier else ""
            col = idx // 7
            row = idx % 7
            tip = html.escape(f"{item.get('date')}: {item.get('chats', 0)} chats, {item.get('messages', 0)} msgs, {item.get('canvases', 0)} canvases (click to inspect)")
            heatmap_cells.append(
                f'<rect class="day-hit" data-date="{d_str}" x="{col * 16 + 4}" y="{row * 16 + 4}" width="12" height="12" rx="2.5" fill="{color}"{stroke_attr} style="cursor:pointer"><title>{tip}</title></rect>'
            )
        hm_width = max(240, (len(series) // 7 + 2) * 16 + 8)

        chats_n = int(telemetry.get("chats_count") or 0)
        msgs_n = int(telemetry.get("messages_count") or 0)
        canvases_n = int(telemetry.get("canvases_count") or 0)
        c_per_chat = _finite(telemetry.get("canvases_per_chat"), 0.0)
        ratio_pct = max(0, min(100, int(round(_finite(telemetry.get("shipping_ratio"), 0.0) * 100))))
        spikes = telemetry.get("curiosity_spikes") or []
        by_source = telemetry.get("by_source") or {}
        bridges = telemetry.get("cross_pollination_bridges") or []
        hourly = telemetry.get("hourly_distribution") or [0] * 24
        top_topics = telemetry.get("top_topics") or []
        top_chats = telemetry.get("top_chats") or []

        src_total = max(1, sum(int(v) for v in by_source.values()))
        source_rows = "".join(
            f'<div class="row"><span>{html.escape(str(k))}</span><div class="mini-bar"><div class="mini-fill" style="width:{int(round(int(v)/src_total*100))}%"></div></div><span class="mono">{int(v)} ({int(round(int(v)/src_total*100))}%)</span></div>'
            for k, v in sorted(by_source.items(), key=lambda kv: kv[1], reverse=True)
        ) or '<div class="muted">No source data in this window.</div>'

        def _fmt_spike(sp: dict[str, Any]) -> str:
            d_s = html.escape(str(sp.get("date", "")))
            topics = [str(t) for t in (sp.get("topics") or []) if str(t).strip()]
            shown = topics[:5]
            extra = len(topics) - len(shown)
            pills = "".join(
                f'<button type="button" class="badge cyan topic-hit" data-topic="{html.escape(t, quote=True)}" title="View all chats under this topic">{html.escape(t[:32])}</button>'
                for t in shown
            )
            if extra > 0:
                pills += f'<span class="badge muted-b">+{extra} more</span>'
            return (
                f'<div class="item">'
                f'<div class="item-top"><button type="button" class="day-link day-hit" data-date="{d_s}">{d_s}</button>'
                f'<span class="badge rose">z={sp.get("modified_z_score", sp.get("z_score", 0))}</span>'
                f'<span class="mono">{int(sp.get("signal", 0)):,} {html.escape(str(sp.get("metric", "msgs")))}</span></div>'
                f'<div class="pills">{pills or "<span class=muted>untagged</span>"}</div></div>'
            )

        spike_rows = "".join(_fmt_spike(sp) for sp in sorted(spikes, key=lambda x: x.get("signal", 0), reverse=True)[:6]) or '<div class="muted">Steady cadence — no extreme spikes in this window.</div>'

        topic_rows = "".join(
            f'<div class="item"><div class="item-top">'
            f'<button type="button" class="title-link topic-hit" data-topic="{html.escape(str(t["topic"]), quote=True)}" title="View all chats under this topic">{html.escape(str(t["topic"])[:52])}</button>'
            f'<span class="mono">{t["chats"]} chats &bull; {t["canvases"]} canvases</span></div></div>'
            for t in top_topics[:8]
        ) or '<div class="muted">No topic clusters in this window.</div>'

        deep_chat_rows = "".join(
            f'<div class="item"><div class="item-top">'
            f'<a class="title-link chat-hit" data-chat-id="{html.escape(str(c["chat_id"]), quote=True)}" href="/?chat={urllib.parse.quote(str(c["chat_id"]), safe="")}" target="_top">{html.escape(str(c["title"])[:54])}</a>'
            f'<span class="mono">{c["n_msgs"]} msgs &bull; {c["canvases"]} cv &bull; {html.escape(str(c["source"]))}</span></div></div>'
            for c in top_chats[:8]
        ) or '<div class="muted">No chats in this window.</div>'

        bridge_rows = "".join(
            f'<div class="item"><button type="button" class="day-link day-hit" data-date="{html.escape(str(b.get("date")))}">{html.escape(str(b.get("date")))}</button> &mdash; '
            + "".join(f'<button type="button" class="badge cyan topic-hit" data-topic="{html.escape(str(t), quote=True)}" title="View all chats under this topic">{html.escape(str(t)[:32])}</button>' for t in (b.get("topics") or [])[:5])
            + (f'<span class="badge muted-b">+{len(b.get("topics") or []) - 5} more</span>' if len(b.get("topics") or []) > 5 else "")
            + "</div>"
            for b in bridges[-8:][::-1]
        ) or '<div class="muted">No multi-topic days detected yet.</div>'

        scale_note = "Log-scaled (outlier-safe)" if use_log else "Linear scale"
        hourly_json = json.dumps(hourly)
        ws_val = str(telemetry.get("workspace") or "all")
        ws_json = json.dumps(ws_val)
        ws_qs = f"&workspace={urllib.parse.quote(ws_val, safe='')}" if (ws_val and ws_val != "all") else ""

        return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Chat Context — Thought Seismograph</title>
<style>
  body {{ margin:0; padding:24px; background:#0e0f12; color:#e6e8ee; font-family:ui-sans-serif,system-ui,sans-serif; }}
  .wrap {{ max-width:1040px; margin:0 auto; }}
  .top {{ display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:12px; margin-bottom:16px; }}
  .nav {{ display:flex; gap:8px; align-items:center; flex-wrap:wrap; }}
  .nav a, .btn-sm {{ text-decoration:none; color:#cbd5e1; background:#15171c; border:1px solid rgba(255,255,255,.1); padding:6px 12px; border-radius:8px; font-size:12px; font-weight:600; cursor:pointer; }}
  .nav a.active, .nav a:hover, .btn-sm:hover {{ border-color:#22d3ee; color:#22d3ee; }}
  .card {{ background:#15171c; border:1px solid rgba(255,255,255,.08); border-radius:12px; padding:18px; margin-bottom:16px; }}
  h1 {{ margin:0; font-size:22px; }}
  h2 {{ margin:0 0 12px; font-size:14px; display:flex; justify-content:space-between; align-items:center; gap:8px; }}
  .sub {{ font-size:12px; color:#949ba8; font-weight:400; }}
  .kpis {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(160px,1fr)); gap:12px; margin-bottom:16px; }}
  .kpi {{ background:#15171c; border:1px solid rgba(255,255,255,.08); border-radius:10px; padding:12px 14px; }}
  .lbl {{ font-size:11px; color:#949ba8; text-transform:uppercase; letter-spacing:.04em; }}
  .val {{ font-size:22px; font-weight:700; margin-top:4px; color:#f8fafc; font-variant-numeric:tabular-nums; }}
  .grid2 {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(340px,1fr)); gap:16px; }}
  .row {{ display:grid; grid-template-columns:100px 1fr 95px; align-items:center; gap:10px; margin-bottom:8px; font-size:13px; }}
  .mini-bar {{ height:8px; background:#0e0f12; border-radius:999px; overflow:hidden; }}
  .mini-fill {{ height:100%; background:linear-gradient(90deg,#6e7bf2,#22d3ee); }}
  .mono {{ font-family:ui-monospace,monospace; font-size:11.5px; color:#949ba8; text-align:right; font-variant-numeric:tabular-nums; }}
  .item {{ padding:9px 0; border-bottom:1px solid rgba(255,255,255,.06); font-size:13px; }}
  .item:last-child {{ border-bottom:none; }}
  .item-top {{ display:flex; justify-content:space-between; align-items:center; gap:8px; flex-wrap:wrap; }}
  .title-link {{ color:#e6e8ee; text-decoration:none; font-weight:500; background:none; border:none; padding:0; font-family:inherit; font-size:inherit; text-align:left; cursor:pointer; }}
  .title-link:hover {{ color:#22d3ee; text-decoration:underline; }}
  .day-link {{ background:none; border:none; padding:0; color:#67e8f9; font-weight:700; font-family:ui-monospace,monospace; font-size:12.5px; cursor:pointer; }}
  .day-link:hover {{ text-decoration:underline; }}
  .muted {{ color:#949ba8; font-size:12px; margin-top:2px; }}
  .pills {{ margin-top:5px; display:flex; flex-wrap:wrap; gap:4px; }}
  .badge {{ display:inline-block; padding:2px 7px; border-radius:999px; font-size:11px; font-weight:600; text-decoration:none; border:none; font-family:inherit; }}
  .badge.cyan, button.badge {{ cursor:pointer; }}
  .badge.rose {{ background:rgba(244,63,94,.18); color:#fda4af; }}
  .badge.cyan {{ background:rgba(34,211,238,.12); color:#67e8f9; }}
  .badge.cyan:hover {{ background:rgba(34,211,238,.25); }}
  .badge.active-pill {{ background:#22d3ee; color:#0b0f17; }}
  .badge.muted-b {{ background:rgba(255,255,255,.07); color:#949ba8; }}
  .insp-controls {{ display:flex; gap:6px; align-items:center; flex-wrap:wrap; margin-bottom:10px; }}
  .insp-filter {{ flex:1; min-width:160px; max-width:300px; background:#0e0f12; border:1px solid rgba(255,255,255,.12); color:#e6e8ee; border-radius:6px; padding:5px 9px; font-size:12px; }}
  .insp-filter:focus {{ outline:none; border-color:#22d3ee; }}
  .legend {{ display:flex; align-items:center; gap:6px; font-size:11px; color:#949ba8; }}
  .sw {{ width:11px; height:11px; border-radius:2px; display:inline-block; }}
  .hours {{ display:grid; grid-template-columns:repeat(24,1fr); gap:3px; align-items:end; height:92px; padding-top:8px; }}
  .hbar {{ background:#27344f; border-radius:3px 3px 0 0; min-height:3px; }}
  .hbar.peak {{ background:#22d3ee; }}
  .hlabels {{ display:flex; justify-content:space-between; font-size:10px; color:#949ba8; margin-top:6px; font-family:ui-monospace,monospace; }}
  #day-inspector {{ display:none; border-color:rgba(34,211,238,.4); background:#181c24; }}
  #day-inspector.open {{ display:block; }}
</style>
</head>
<body>
<div class="wrap">
  <div class="top">
    <div>
      <h1>Thought Seismograph &amp; Curiosity Heatmap</h1>
      <div class="muted">Last {days_n} days &bull; Click any dot, date, or topic to inspect its chats right here</div>
    </div>
    <div class="nav">
      <a href="/api/seismograph/html?days=30{ws_qs}" class="{'active' if days_n == 30 else ''}">30d</a>
      <a href="/api/seismograph/html?days=90{ws_qs}" class="{'active' if days_n == 90 else ''}">90d</a>
      <a href="/api/seismograph/html?days=365{ws_qs}" class="{'active' if days_n == 365 else ''}">365d</a>
      <a href="/api/command-center" target="_blank" rel="noopener noreferrer">Command Center &nearr;</a>
    </div>
  </div>

  <div class="kpis">
    <div class="kpi"><div class="lbl">Chats</div><div class="val">{chats_n:,}</div><div class="muted">{msgs_n:,} messages</div></div>
    <div class="kpi"><div class="lbl">Canvases Shipped</div><div class="val">{canvases_n:,}</div><div class="muted">{c_per_chat} per chat</div></div>
    <div class="kpi"><div class="lbl">Chats With Output</div><div class="val">{ratio_pct}%</div><div class="muted">Exploring vs Shipping</div></div>
    <div class="kpi"><div class="lbl">Curiosity Spikes</div><div class="val">{len(spikes)}</div><div class="muted">Days &gt; 1.5&sigma; or MAD &ge; 3.5</div></div>
  </div>

  <!-- Interactive Day Inspector -->
  <div class="card" id="day-inspector">
    <h2><span id="day-inspector-title">Day Inspector</span><button class="btn-sm" id="day-inspector-close">Close</button></h2>
    <div id="day-inspector-body" class="muted">Loading...</div>
  </div>

  <div class="card">
    <h2><span>Curiosity Seismograph</span><span class="sub">{scale_note} &bull; {html.escape(str(telemetry.get("signal_metric", "messages")))}/day</span></h2>
    <svg viewBox="0 0 {width} {height}" width="100%" height="190">
      <defs>
        <linearGradient id="sg" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="#22d3ee" stop-opacity="0.32"/>
          <stop offset="100%" stop-color="#22d3ee" stop-opacity="0.0"/>
        </linearGradient>
      </defs>
      <polygon fill="url(#sg)" points="{' '.join(area_pts)}" />
      <polyline fill="none" stroke="#22d3ee" stroke-width="2" points="{' '.join(points)}" />
      {''.join(dot_els)}
      <text x="{pad_x}" y="{height - 6}" fill="#949ba8" font-size="11" font-family="monospace">{start_lbl}</text>
      <text x="{width // 2}" y="{height - 6}" fill="#949ba8" font-size="11" font-family="monospace" text-anchor="middle">{mid_lbl}</text>
      <text x="{width - pad_x}" y="{height - 6}" fill="#949ba8" font-size="11" font-family="monospace" text-anchor="end">{end_lbl}</text>
    </svg>
  </div>

  <div class="grid2">
    <div class="card">
      <h2>
        <span>Daily Activity Heatmap</span>
        <span class="legend">Less <span class="sw" style="background:#131c2e"></span><span class="sw" style="background:#164e63"></span><span class="sw" style="background:#0284c7"></span><span class="sw" style="background:#06b6d4"></span><span class="sw" style="background:#34d399"></span> More <span class="sw" style="background:#34d399;border:1.5px solid #fbbf24"></span> &gt;P95</span>
      </h2>
      <div style="overflow-x:auto">
        <svg viewBox="0 0 {hm_width} 120" width="100%" height="120">
          {''.join(heatmap_cells)}
        </svg>
      </div>
    </div>

    <div class="card">
      <h2><span>Peak Flow Hours (Local Time)</span><span class="sub"><span id="peak-hour-lbl"></span> &nbsp;<button class="btn-sm" id="toggle-hour-scale">Log Scale</button></span></h2>
      <div class="hours" id="hours-chart"></div>
      <div class="hlabels"><span>12am</span><span>6am</span><span>12pm</span><span>6pm</span><span>11pm</span></div>
    </div>
  </div>

  <div class="grid2">
    <div class="card">
      <h2><span>Top Active Topics</span><span class="sub">Click any topic to list all its chats</span></h2>
      {topic_rows}
    </div>
    <div class="card">
      <h2><span>Deepest Sessions</span><span class="sub">Click any chat to open it</span></h2>
      {deep_chat_rows}
    </div>
  </div>

  <div class="grid2">
    <div class="card">
      <h2><span>Platform Breakdown</span><span class="sub">Chats by AI</span></h2>
      {source_rows}
    </div>
    <div class="card">
      <h2><span>Curiosity Spikes</span><span class="sub">Click date to inspect chats</span></h2>
      {spike_rows}
    </div>
  </div>

  <div class="card">
    <h2><span>Cross-Pollination Days</span><span class="sub">Days where 2+ topics collided</span></h2>
    {bridge_rows}
  </div>
</div>
<script>
(function() {{
  const utcHours = {hourly_json};
  const offsetHours = -Math.round(new Date().getTimezoneOffset() / 60);
  const localHours = new Array(24).fill(0);
  for (let h = 0; h < 24; h++) {{
    const lh = ((h + offsetHours) % 24 + 24) % 24;
    localHours[lh] += utcHours[h] || 0;
  }}
  let useLogHours = true;
  function renderHours() {{
    const maxH = Math.max(1, ...localHours);
    let peakIdx = 0;
    localHours.forEach((v, i) => {{ if (v > localHours[peakIdx]) peakIdx = i; }});
    const chart = document.getElementById("hours-chart");
    chart.innerHTML = localHours.map((v, i) => {{
      const norm = v <= 0 ? 0 : (useLogHours ? Math.log1p(v) / Math.log1p(maxH) : v / maxH);
      const pct = Math.max(4, Math.round(norm * 100));
      const isPeak = v > 0 && norm >= 0.78;
      const lbl = (i === 0 ? "12am" : i < 12 ? i + "am" : i === 12 ? "12pm" : (i - 12) + "pm");
      return `<div class="hbar ${{isPeak ? "peak" : ""}}" style="height:${{pct}}%" title="${{lbl}}: ${{v.toLocaleString()}} prompts"></div>`;
    }}).join("");
    const peakLbl = (peakIdx === 0 ? "12am" : peakIdx < 12 ? peakIdx + "am" : peakIdx === 12 ? "12pm" : (peakIdx - 12) + "pm");
    document.getElementById("peak-hour-lbl").textContent = localHours[peakIdx] > 0 ? ("Peak: " + peakLbl) : "No hourly timestamps";
    document.getElementById("toggle-hour-scale").textContent = useLogHours ? "Log Scale" : "Linear Scale";
  }}
  document.getElementById("toggle-hour-scale").addEventListener("click", () => {{
    useLogHours = !useLogHours;
    renderHours();
  }});
  renderHours();

  // Interactive Day & Topic Inspector
  const WINDOW_DAYS = {days_n};
  const ACTIVE_WS = {ws_json};
  const inspector = document.getElementById("day-inspector");
  const titleEl = document.getElementById("day-inspector-title");
  const bodyEl = document.getElementById("day-inspector-body");
  document.getElementById("day-inspector-close").addEventListener("click", () => inspector.classList.remove("open"));
  function esc(s) {{ return String(s == null ? "" : s).replace(/[&<>"']/g, c => ({{"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}}[c])); }}

  function openChatLink(e, chatId) {{
    if (!chatId) return;
    if (window.parent && window.parent !== window && typeof window.parent.__ccOpenChatFromIframe === "function") {{
      e.preventDefault();
      window.parent.__ccOpenChatFromIframe(chatId);
    }}
  }}

  function renderChatRows(chats, showInWinBadge) {{
    if (!chats.length) {{
      return '<div class="muted">No matching chats.</div>';
    }}
    return chats.map(c => {{
      const cid = String(c.chat_id || "");
      const href = "/?chat=" + encodeURIComponent(cid);
      const dt = c.date ? `<span class="muted">${{esc(c.date)}}</span>` : "";
      const winBadge = (showInWinBadge && c.in_window) ? ` <span class="badge cyan">in ${{WINDOW_DAYS}}d</span>` : "";
      const topicBtn = c.topic ? ` <button type="button" class="badge cyan topic-hit" data-topic="${{esc(c.topic)}}" title="View all chats under this topic">${{esc(c.topic.slice(0, 34))}}</button>` : "";
      return `<div class="item"><div class="item-top">` +
        `<div style="min-width:0;flex:1;"><a class="title-link chat-hit" data-chat-id="${{esc(cid)}}" href="${{esc(href)}}" target="_top">${{esc(c.title || "Untitled Chat")}}</a>${{topicBtn}}${{winBadge}}</div>` +
        `<span class="mono">${{dt ? esc(c.date) + " &bull; " : ""}}${{Number(c.n_msgs || 0)}} msgs &bull; ${{Number(c.canvases || 0)}} cv &bull; ${{esc(c.source || "")}} &nbsp;<a class="badge cyan chat-hit" data-chat-id="${{esc(cid)}}" href="${{esc(href)}}" target="_top">Open &rarr;</a></span>` +
        `</div></div>`;
    }}).join("");
  }}

  function getAuthToken() {{
    try {{
      const q = new URLSearchParams(location.search).get("token");
      if (q) {{ sessionStorage.setItem("ctx_api_token", q); return q; }}
      return sessionStorage.getItem("ctx_api_token") || "";
    }} catch (_) {{ return ""; }}
  }}
  function authHeaders() {{
    const tok = getAuthToken();
    return tok ? {{ Authorization: "Bearer " + tok }} : {{}};
  }}
  async function inspectDay(dateStr) {{
    if (!dateStr) return;
    inspector.classList.add("open");
    titleEl.textContent = "Activity on " + dateStr;
    bodyEl.innerHTML = '<div class="muted">Loading chats for ' + esc(dateStr) + '...</div>';
    inspector.scrollIntoView({{ behavior: "smooth", block: "nearest" }});
    try {{
      let url = "/api/seismograph/day?date=" + encodeURIComponent(dateStr);
      if (ACTIVE_WS && ACTIVE_WS !== "all") url += "&workspace=" + encodeURIComponent(ACTIVE_WS);
      const resp = await fetch(url, {{ credentials: "same-origin", headers: authHeaders() }});
      if (!resp.ok) throw new Error("HTTP " + resp.status);
      const data = await resp.json();
      const chats = data.chats || [];
      titleEl.textContent = dateStr + " — " + chats.length + " chat" + (chats.length === 1 ? "" : "s");
      bodyEl.innerHTML = chats.length ? renderChatRows(chats, false) : ('<div class="muted">No chats recorded on ' + esc(dateStr) + '.</div>');
    }} catch (err) {{
      bodyEl.innerHTML = '<div class="muted">Failed to load day details: ' + esc(err.message) + '</div>';
    }}
  }}

  async function inspectTopic(topicStr, windowOnly = false) {{
    if (!topicStr) return;
    inspector.classList.add("open");
    titleEl.textContent = "Topic: " + topicStr;
    bodyEl.innerHTML = '<div class="muted">Loading chats under ' + esc(topicStr) + '...</div>';
    inspector.scrollIntoView({{ behavior: "smooth", block: "nearest" }});
    try {{
      let url = "/api/seismograph/topic?topic=" + encodeURIComponent(topicStr) + "&days=" + WINDOW_DAYS + "&window_only=" + (windowOnly ? "true" : "false");
      if (ACTIVE_WS && ACTIVE_WS !== "all") url += "&workspace=" + encodeURIComponent(ACTIVE_WS);
      const resp = await fetch(url, {{ credentials: "same-origin", headers: authHeaders() }});
      if (!resp.ok) throw new Error("HTTP " + resp.status);
      const data = await resp.json();
      const chats = data.chats || [];
      const total = Number(data.total_count != null ? data.total_count : chats.length);
      const winCount = Number(data.window_count != null ? data.window_count : chats.length);
      const showingWin = Boolean(data.window_only);
      titleEl.textContent = "Topic: " + topicStr + " — " + total + " chat" + (total === 1 ? "" : "s") + (total !== winCount ? (" (" + winCount + " in last " + WINDOW_DAYS + "d)") : "");
      const truncNote = data.truncated ? `<span class="muted">Showing first ${{chats.length}} chats</span>` : "";
      bodyEl.innerHTML =
        `<div class="insp-controls">` +
        `<button type="button" class="badge ${{!showingWin ? "active-pill" : "cyan"}}" id="insp-scope-all">All Time (${{total}})</button>` +
        `<button type="button" class="badge ${{showingWin ? "active-pill" : "cyan"}}" id="insp-scope-win">Last ${{WINDOW_DAYS}}d (${{winCount}})</button>` +
        `<input type="search" class="insp-filter" id="insp-filter-q" placeholder="Filter chats in this topic...">` +
        truncNote +
        `</div><div id="insp-chat-list">${{chats.length ? renderChatRows(chats, !showingWin && total !== winCount) : '<div class="muted">No chats found under this topic.</div>'}}</div>`;
      document.getElementById("insp-scope-all")?.addEventListener("click", () => inspectTopic(topicStr, false));
      document.getElementById("insp-scope-win")?.addEventListener("click", () => inspectTopic(topicStr, true));
      const filterEl = document.getElementById("insp-filter-q");
      if (filterEl) {{
        filterEl.addEventListener("input", () => {{
          const q = (filterEl.value || "").trim().toLowerCase();
          const filtered = q ? chats.filter(c => (`${{c.title || ""}} ${{c.date || ""}} ${{c.source || ""}}`).toLowerCase().includes(q)) : chats;
          const listEl = document.getElementById("insp-chat-list");
          if (listEl) listEl.innerHTML = renderChatRows(filtered, !showingWin && total !== winCount);
        }});
      }}
    }} catch (err) {{
      bodyEl.innerHTML = '<div class="muted">Failed to load chats for topic: ' + esc(err.message) + '</div>';
    }}
  }}

  document.addEventListener("click", (e) => {{
    const tEl = e.target.closest(".topic-hit");
    if (tEl) {{
      e.preventDefault();
      inspectTopic(tEl.getAttribute("data-topic"), false);
      return;
    }}
    const dEl = e.target.closest(".day-hit");
    if (dEl) {{
      inspectDay(dEl.getAttribute("data-date"));
      return;
    }}
    const cEl = e.target.closest("a.chat-hit");
    if (cEl) {{
      openChatLink(e, cEl.getAttribute("data-chat-id"));
    }}
  }});
}})();
</script>
</body>
</html>"""
