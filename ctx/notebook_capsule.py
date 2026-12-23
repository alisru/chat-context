"""Chat Context v1.8.0 — Feature 7: NotebookLM Bridge, Self-Scrubbing Memory Capsules & Serendipity Engine.

Pure Python 3.10+ stdlib module providing:
- PrivacyScrubber: deterministic regex + Shannon-entropy redactor with exact counts.
- NotebookBridge: reverse-grounding attribution & 50-source-safe Markdown topic bundler.
- MemoryCapsuleExporter: self-contained, zero-dependency .capsule.html exporter with live JS search.
- SerendipityEngine: cross-topic, unlinked mid-band cosine similarity collision finder.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
import html
import json
import math
from pathlib import Path
import re

try:
    from ctx.text_hygiene import clean_bridge_tokens, is_uuid_like, sanitize_title, strip_ui_chrome
except ImportError:  # pragma: no cover
    from text_hygiene import clean_bridge_tokens, is_uuid_like, sanitize_title, strip_ui_chrome  # type: ignore
try:
    from ctx.storage_codec import decompress_text
except ImportError:  # pragma: no cover
    def decompress_text(val: Any) -> str:  # type: ignore
        return val.decode("utf-8", errors="replace") if isinstance(val, (bytes, bytearray)) else str(val or "")
import sqlite3
from typing import Any, Sequence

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
_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9_\-]{1,}")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


_URL_RE = re.compile(r"https?://\S+|www\.\S+", re.IGNORECASE)
_NOISE_STOPWORDS = frozenset({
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

def _tokenize(text: str) -> list[str]:
    if not text:
        return []
    cleaned = _URL_RE.sub(" ", text).lower()
    out = []
    for raw in _TOKEN_RE.findall(cleaned):
        tok = raw.strip("_-")
        if len(tok) >= 3 and not tok.isdigit() and tok not in _STOPWORDS and tok not in _NOISE_STOPWORDS:
            out.append(tok)
    return out


def _shannon_entropy(val: str) -> float:
    if not val:
        return 0.0
    n = len(val)
    return -sum((c / n) * math.log2(c / n) for c in Counter(val).values())


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=? LIMIT 1", (name,)).fetchone() is not None


def _fetch_dicts(conn: sqlite3.Connection, sql: str, params: Sequence[Any] = ()) -> list[dict[str, Any]]:
    cur = conn.execute(sql, params)
    cols = [d[0] for d in (cur.description or ())]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


@dataclass
class ScrubResult:
    text: str
    counts: dict[str, int] = field(default_factory=dict)

    @property
    def total_redactions(self) -> int:
        return sum(self.counts.values())

    def to_dict(self) -> dict[str, Any]:
        return {"text": self.text, "total_redactions": self.total_redactions, "counts": dict(self.counts)}


class PrivacyScrubber:
    """Redacts API keys, Bearer tokens, emails, local paths, and high-entropy secrets."""

    _BEARER_RE = re.compile(r"(?i)\b(Bearer\s+)([A-Za-z0-9\-._~+/]{16,}=*)")
    _API_KEY_RE = re.compile(
        r"(?:\bsk-(?:proj-|live-|test-|ant-api\d+-)?[A-Za-z0-9_\-]{16,}"
        r"|\bAIza[0-9A-Za-z\-_]{30,45}"
        r"|\bgh[pousr]_[A-Za-z0-9]{20,}"
        r"|\bxox[baprs]-[A-Za-z0-9\-]{10,}"
        r"|\bAKIA[0-9A-Z]{16}\b)"
    )
    _EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")
    _WIN_PATH_RE = re.compile(r"(?<![A-Za-z0-9])([A-Za-z]:\\Users\\[^\s\"'<>|;,)\]}]+)")
    _UNIX_PATH_RE = re.compile(r"(?<![A-Za-z0-9._\-:/])(/(?:Users|home)/[^\s\"'<>|;,)\]}]+)")
    _ENTROPY_RE = re.compile(r"(?<![A-Za-z0-9/+=_\-:])([A-Za-z0-9+/=_\-]{24,})(?![A-Za-z0-9/+=_\-])")

    def __init__(self, entropy_threshold: float = 4.2) -> None:
        self.entropy_threshold = entropy_threshold
        self._cumulative: Counter[str] = Counter()

    def get_report(self) -> dict[str, Any]:
        return {"total_redactions": sum(self._cumulative.values()), "by_category": dict(self._cumulative)}

    def scrub(self, text: str) -> ScrubResult:
        if not text:
            return ScrubResult(text="", counts={})
        counts: Counter[str] = Counter()

        def sub_count(pattern: re.Pattern[str], cat: str, repl: Any, s: str) -> str:
            def _fn(m: re.Match[str]) -> str:
                counts[cat] += 1
                return repl(m) if callable(repl) else repl
            return pattern.sub(_fn, s)

        out = sub_count(self._BEARER_RE, "bearer_token", lambda m: f"{m.group(1)}[REDACTED:BEARER_TOKEN]", text)
        out = sub_count(self._API_KEY_RE, "api_key", "[REDACTED:API_KEY]", out)
        out = sub_count(self._EMAIL_RE, "email", "[REDACTED:EMAIL]", out)
        out = sub_count(self._WIN_PATH_RE, "local_path", "[REDACTED:LOCAL_PATH]", out)
        out = sub_count(self._UNIX_PATH_RE, "local_path", "[REDACTED:LOCAL_PATH]", out)

        def _ent(m: re.Match[str]) -> str:
            tok = m.group(1)
            if tok.startswith("REDACTED"):
                return tok
            has_l = any("a" <= c <= "z" for c in tok)
            has_u = any("A" <= c <= "Z" for c in tok)
            has_d = any("0" <= c <= "9" for c in tok)
            if (int(has_l) + int(has_u) + int(has_d)) >= 3 and _shannon_entropy(tok) >= self.entropy_threshold:
                counts["high_entropy_token"] += 1
                return "[REDACTED:SECRET]"
            return tok

        out = self._ENTROPY_RE.sub(_ent, out)
        self._cumulative.update(counts)
        return ScrubResult(text=out, counts=dict(counts))


class NotebookBridge:
    """Reverse-grounding attribution and word-budgeted Markdown topic bundler for NotebookLM."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    def trace_grounding(self, claim_text: str, top_k: int = 5, max_scan: int = 2000) -> list[dict[str, Any]]:
        claim_toks = set(_tokenize(claim_text))
        if not claim_toks or top_k <= 0:
            return []
        hits: list[dict[str, Any]] = []
        scan_cap = max(1, int(max_scan or 2000))

        if _table_exists(self.conn, "notebook_sources"):
            cur = self.conn.execute(
                "SELECT id, notebook_id, title, source_type, url, matched_canvas_id, matched_chat_id, match_score "
                "FROM notebook_sources LIMIT ?",
                (scan_cap,),
            )
            cols = [d[0] for d in cur.description]
            for row in cur:
                r = dict(zip(cols, row))
                toks = set(_tokenize(f"{r.get('title', '')} {r.get('url', '')}"))
                ov = sorted(claim_toks & toks)
                if not ov:
                    continue
                hits.append(
                    {
                        "record_type": "notebook_source", "id": r["id"], "notebook_id": r["notebook_id"],
                        "title": r["title"], "url": r.get("url", ""),
                        "matched_canvas_id": r.get("matched_canvas_id", ""),
                        "matched_chat_id": r.get("matched_chat_id", ""),
                        "matched_terms": ov, "score": round(len(ov) / len(claim_toks), 4),
                    }
                )

        if _table_exists(self.conn, "notebook_studio_items"):
            cur = self.conn.execute(
                "SELECT id, notebook_id, title, media_type, duration, transcript "
                "FROM notebook_studio_items LIMIT ?",
                (scan_cap,),
            )
            cols = [d[0] for d in cur.description]
            for row in cur:
                r = dict(zip(cols, row))
                transcript = decompress_text(r.get("transcript"))
                txt = f"{r.get('title', '')} {transcript}"
                toks = set(_tokenize(txt))
                ov = sorted(claim_toks & toks)
                if not ov:
                    continue
                hits.append(
                    {
                        "record_type": "studio_item", "id": r["id"], "notebook_id": r["notebook_id"],
                        "title": r["title"], "media_type": r.get("media_type", ""),
                        "duration": r.get("duration", ""),
                        "matched_terms": ov, "score": round(len(ov) / len(claim_toks), 4),
                        "excerpt": " ".join(transcript.split())[:260],
                    }
                )

        hits.sort(key=lambda h: (-h["score"], h["title"]))
        return hits[:top_k]

    def bundle_topic_for_notebooklm(
        self, topic_query: str, max_words: int = 45000, out_path: Path | str | None = None
    ) -> dict[str, Any]:
        q = (topic_query or "").strip()
        topic_ids: list[int] = []
        if _table_exists(self.conn, "topics") and q:
            if q.isdigit():
                rows = _fetch_dicts(self.conn, "SELECT id, name FROM topics WHERE id = ?", (int(q),))
            else:
                rows = _fetch_dicts(self.conn, "SELECT id, name FROM topics WHERE LOWER(name) LIKE LOWER(?)", (f"%{q}%",))
            topic_ids = [r["id"] for r in rows]

        chats: list[dict[str, Any]] = []
        if _table_exists(self.conn, "chats"):
            if topic_ids:
                ph = ",".join("?" for _ in topic_ids)
                chats = _fetch_dicts(
                    self.conn, f"SELECT id, source, title, updated FROM chats WHERE topic_id IN ({ph}) ORDER BY updated DESC LIMIT 50", topic_ids
                )
            elif q:
                chats = _fetch_dicts(
                    self.conn, "SELECT id, source, title, updated FROM chats WHERE LOWER(title) LIKE LOWER(?) ORDER BY updated DESC LIMIT 50", (f"%{q}%",)
                )

        sections = [f"# NotebookLM Bundle: {q or 'All Topics'}", f"_Generated {_utc_now_iso()}_", ""]
        words_used = 0
        included_chats = 0
        for c in chats:
            m_rows = _fetch_dicts(self.conn, "SELECT role, text FROM messages WHERE chat_id = ? ORDER BY idx ASC", (c["id"],))
            body = "\n\n".join(f"**{m['role']}**: {decompress_text(m['text'])}" for m in m_rows)
            block = f"## {c.get('title') or c['id']}\n- Source: `{c.get('source', 'unknown')}` | Date: `{c.get('updated', '')}` | ID: `{c['id']}`\n\n{body}\n"
            bw = len(block.split())
            if words_used + bw > max_words and included_chats > 0:
                break
            sections.append(block)
            words_used += bw
            included_chats += 1

        markdown = "\n".join(sections)
        written_path = ""
        if out_path is not None:
            p = Path(out_path)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(markdown, encoding="utf-8")
            written_path = str(p)

        return {
            "topic_query": q,
            "included_chats": included_chats,
            "word_count": words_used,
            "out_path": written_path,
            "markdown_preview": markdown[:500],
        }


class MemoryCapsuleExporter:
    """Exports a self-contained, zero-dependency .capsule.html file with live JS search."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    def export_capsule(
        self, query_or_topic: str, out_path: Path | str, scrub: bool = True, limit: int = 25
    ) -> dict[str, Any]:
        scrubber = PrivacyScrubber() if scrub else None
        q = (query_or_topic or "").strip()
        like = f"%{q}%"

        def _clean(s: str) -> str:
            return scrubber.scrub(s).text if scrubber else s

        items: list[dict[str, str]] = []
        if _table_exists(self.conn, "memory_notes"):
            sql = "SELECT id, title, content, category FROM memory_notes WHERE LOWER(COALESCE(status,'active')) IN ('active','pinned')"
            params: list[Any] = []
            if q:
                sql += " AND (LOWER(title) LIKE LOWER(?) OR LOWER(content) LIKE LOWER(?) OR LOWER(tags) LIKE LOWER(?))"
                params.extend([like, like, like])
            sql += " LIMIT ?"
            params.append(limit)
            for r in _fetch_dicts(self.conn, sql, params):
                items.append({"kind": "memory_note", "title": _clean(decompress_text(r["title"])), "body": _clean(decompress_text(r["content"])), "meta": str(r.get("category", "general"))})

        if _table_exists(self.conn, "canvases"):
            sql = "SELECT id, title, content, updated FROM canvases"
            params = []
            if q:
                sql += " WHERE LOWER(title) LIKE LOWER(?) OR LOWER(content) LIKE LOWER(?)"
                params.extend([like, like])
            sql += " ORDER BY updated DESC LIMIT ?"
            params.append(limit)
            for r in _fetch_dicts(self.conn, sql, params):
                items.append({"kind": "canvas", "title": _clean(decompress_text(r["title"])), "body": _clean(decompress_text(r["content"])[:2500]), "meta": str(r.get("updated", ""))})

        if _table_exists(self.conn, "chats"):
            sql = "SELECT id, source, title, updated FROM chats"
            params = []
            if q:
                sql += " WHERE LOWER(title) LIKE LOWER(?)"
                params.append(like)
            sql += " ORDER BY updated DESC LIMIT ?"
            params.append(limit)
            for r in _fetch_dicts(self.conn, sql, params):
                items.append({"kind": "chat", "title": _clean(str(r.get("title") or r["id"])), "body": f"Source: {r.get('source','')} | Updated: {r.get('updated','')}", "meta": str(r["id"])})

        safe_json = json.dumps(items, ensure_ascii=False).replace("</", "<\\/")
        title_esc = html.escape(q or "Chat Context Memory Capsule")
        doc_html = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Memory Capsule: {title_esc}</title>
<style>
body{{font-family:system-ui,-apple-system,sans-serif;max-width:900px;margin:2rem auto;padding:0 1rem;background:#0f172a;color:#e2e8f0}}
input{{width:100%;padding:.75rem 1rem;border-radius:8px;border:1px solid #334155;background:#1e293b;color:#f8fafc;font-size:1rem;margin-bottom:1.25rem}}
.card{{background:#1e293b;border:1px solid #334155;border-radius:10px;padding:1rem;margin-bottom:.85rem}}
.badge{{display:inline-block;font-size:.75rem;padding:.15rem .5rem;border-radius:999px;background:#334155;color:#38bdf8;margin-right:.5rem}}
pre{{white-space:pre-wrap;font-family:inherit;color:#cbd5e1;margin:.5rem 0 0}}
</style></head><body>
<h1>Memory Capsule: {title_esc}</h1>
<input id="q" placeholder="Search capsule..." autocomplete="off">
<div id="list"></div>
<script>
const ITEMS = {safe_json};
const list = document.getElementById('list');
function escHtml(s){{
  return String(s ?? '').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;').replace(/'/g,'&#39;');
}}
function render(q){{
  const ql = (q||'').toLowerCase();
  const rows = ITEMS.filter(it => !ql || (it.title+' '+it.body).toLowerCase().includes(ql));
  list.innerHTML = rows.map(it => `<div class="card"><span class="badge">${{escHtml(it.kind)}}</span><strong>${{escHtml(it.title)}}</strong><pre>${{escHtml(it.body)}}</pre></div>`).join('') || '<p>No matches.</p>';
}}
document.getElementById('q').addEventListener('input', e => render(e.target.value));
render('');
</script></body></html>"""

        p = Path(out_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(doc_html, encoding="utf-8")
        return {
            "out_path": str(p),
            "query_or_topic": q,
            "item_count": len(items),
            "scrubbed": scrub,
            "redactions": scrubber.get_report() if scrubber else {"total_redactions": 0, "by_category": {}},
        }


class SerendipityEngine:
    """Finds unconnected cross-topic pairs in the mid-band cosine similarity zone."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    def _linked_pairs(self) -> set[tuple[str, str]]:
        if not (_table_exists(self.conn, "kg_nodes") and _table_exists(self.conn, "kg_edges")):
            return set()
        rows = self.conn.execute(
            "SELECT n1.ref_id, n2.ref_id FROM kg_edges e "
            "JOIN kg_nodes n1 ON n1.id = e.src_id JOIN kg_nodes n2 ON n2.id = e.dst_id"
        ).fetchall()
        pairs: set[tuple[str, str]] = set()
        for a, b in rows:
            pairs.add((str(a), str(b)))
            pairs.add((str(b), str(a)))
        return pairs

    def _linked_pairs_for_chats(self, chat_ids: Sequence[str]) -> set[tuple[str, str]]:
        """Scoped KG edge check ONLY for candidate chat IDs (avoids full 661k-edge load)."""
        if not chat_ids or not (_table_exists(self.conn, "kg_nodes") and _table_exists(self.conn, "kg_edges")):
            return set()
        cids = list(dict.fromkeys(str(c) for c in chat_ids if c))[:50]
        if not cids:
            return set()
        ph = ",".join("?" for _ in cids)
        rows = self.conn.execute(
            f"SELECT n1.ref_id, n2.ref_id FROM kg_edges e "
            f"JOIN kg_nodes n1 ON n1.id = e.src_id "
            f"JOIN kg_nodes n2 ON n2.id = e.dst_id "
            f"WHERE n1.ref_id IN ({ph}) AND n2.ref_id IN ({ph})",
            tuple(cids) + tuple(cids),
        ).fetchall()
        pairs: set[tuple[str, str]] = set()
        for a, b in rows:
            pairs.add((str(a), str(b)))
            pairs.add((str(b), str(a)))
        return pairs

    def _find_collisions_from_geo_bridges(
        self, n: int, min_sim: float, max_sim: float
    ) -> list[dict[str, Any]]:
        """Fast <5ms cross-island semantic bridge lookup using precomputed chat_geo_edges."""
        if not _table_exists(self.conn, "chat_geo_edges"):
            return []
        has_bridge = self.conn.execute(
            "SELECT 1 FROM chat_geo_edges WHERE edge_type = 'bridge' LIMIT 1"
        ).fetchone()
        if not has_bridge:
            return []

        target_mid = (min_sim + max_sim) / 2.0
        bridge_rows = self.conn.execute(
            """
            SELECT src_chat_id, dst_chat_id, weight
            FROM chat_geo_edges
            WHERE edge_type = 'bridge' AND weight >= ? AND weight <= ?
            ORDER BY ABS(weight - ?) ASC, weight DESC
            LIMIT 120
            """,
            (min_sim, max_sim, target_mid),
        ).fetchall()
        if not bridge_rows:
            bridge_rows = self.conn.execute(
                """
                SELECT src_chat_id, dst_chat_id, weight
                FROM chat_geo_edges
                WHERE edge_type = 'bridge'
                ORDER BY weight DESC
                LIMIT 120
                """
            ).fetchall()
        if not bridge_rows:
            return []

        dedup_pairs: list[tuple[str, str, float]] = []
        seen_pair_keys: set[tuple[str, str]] = set()
        cand_cids: list[str] = []
        seen_cids: set[str] = set()
        for r in bridge_rows:
            a, b, w = str(r[0]), str(r[1]), float(r[2])
            if not a or not b or a == b:
                continue
            pkey = (a, b) if a < b else (b, a)
            if pkey in seen_pair_keys:
                continue
            seen_pair_keys.add(pkey)
            # Cap unique candidate chat IDs to top 50 so KG & metadata lookups stay O(1)
            new_ids = [cid for cid in (a, b) if cid not in seen_cids]
            if len(cand_cids) + len(new_ids) > 50:
                if len(cand_cids) >= 50:
                    break
                continue
            for cid in new_ids:
                seen_cids.add(cid)
                cand_cids.append(cid)
            dedup_pairs.append((a, b, w))

        if not dedup_pairs or not cand_cids:
            return []

        linked = self._linked_pairs_for_chats(cand_cids)

        cols = {str(r[1]).lower() for r in self.conn.execute("PRAGMA table_info(chats)").fetchall()}
        url_col = "c.url" if "url" in cols else "''"
        source_col = "c.source" if "source" in cols else "''"
        nmsgs_col = "COALESCE(c.n_msgs, 0)" if "n_msgs" in cols else "0"
        ph = ",".join("?" for _ in cand_cids)
        chat_rows = _fetch_dicts(
            self.conn,
            f"SELECT c.id, {source_col} AS source, c.title, {url_col} AS url, c.topic_id, "
            f"       COALESCE(t.name, 'uncategorized') AS topic_name, {nmsgs_col} AS n_msgs "
            f"FROM chats c LEFT JOIN topics t ON t.id = c.topic_id "
            f"WHERE c.id IN ({ph})",
            tuple(cand_cids),
        )
        chat_meta: dict[str, dict[str, Any]] = {}
        for c in chat_rows:
            cid = str(c["id"])
            raw_title = str(c.get("title") or "").strip()
            c = dict(c)
            c["title"] = sanitize_title(raw_title) if raw_title else cid
            chat_meta[cid] = c

        # Lazy text/token extraction only for the <=50 candidate chats
        msg_cache: dict[str, tuple[set[str], set[str], str]] = {}

        def _get_chat_lex(cid: str) -> tuple[set[str], set[str], str]:
            if cid in msg_cache:
                return msg_cache[cid]
            meta = chat_meta[cid]
            m_rows = self.conn.execute(
                "SELECT text FROM messages WHERE chat_id = ? ORDER BY idx ASC LIMIT 6",
                (cid,),
            ).fetchall() if _table_exists(self.conn, "messages") else []
            clean_msgs = [strip_ui_chrome(str(r[0] or ""))[:400] for r in m_rows if str(r[0] or "").strip()]
            txt = f"{meta['title']} " + " ".join(clean_msgs)
            toks = set(clean_bridge_tokens(txt) or _tokenize(txt))
            title_toks = set(clean_bridge_tokens(meta["title"]) or _tokenize(meta["title"]))
            excerpt = " ".join((clean_msgs[0] if clean_msgs else meta["title"]).split())[:130]
            msg_cache[cid] = (toks, title_toks, excerpt)
            return msg_cache[cid]

        candidates: list[dict[str, Any]] = []
        for a_id, b_id, w in dedup_pairs:
            c1 = chat_meta.get(a_id)
            c2 = chat_meta.get(b_id)
            if not c1 or not c2:
                continue
            if c1.get("topic_id") is not None and c1.get("topic_id") == c2.get("topic_id"):
                continue
            if c1.get("topic_name") == c2.get("topic_name") and c1.get("topic_name") != "uncategorized":
                continue
            if (a_id, b_id) in linked:
                continue

            toks1, tt1, ex1 = _get_chat_lex(a_id)
            toks2, tt2, ex2 = _get_chat_lex(b_id)
            if tt1 and tt2:
                t_jacc = len(tt1 & tt2) / len(tt1 | tt2)
                if t_jacc >= 0.85:
                    continue

            shared = sorted(toks1 & toks2)
            bridge_terms = shared[:5]
            if bridge_terms:
                prompt = (
                    f"Both threads converge on {', '.join(bridge_terms[:3])}: "
                    f"compare how '{c1['title']}' approaches them vs. '{c2['title']}'."
                )
            else:
                prompt = (
                    f"Semantic bridge ({round(w, 2)}) across '{c1['topic_name']}' and '{c2['topic_name']}': "
                    f"compare how '{c1['title']}' connects to '{c2['title']}'."
                )

            candidates.append(
                {
                    "chat_a": {
                        "id": c1["id"],
                        "title": c1["title"],
                        "topic": c1["topic_name"],
                        "url": c1.get("url") or "",
                        "source": c1.get("source") or "",
                        "excerpt": ex1,
                    },
                    "chat_b": {
                        "id": c2["id"],
                        "title": c2["title"],
                        "topic": c2["topic_name"],
                        "url": c2.get("url") or "",
                        "source": c2.get("source") or "",
                        "excerpt": ex2,
                    },
                    "similarity": round(w, 4),
                    "bridge_terms": bridge_terms,
                    "collision_prompt": prompt,
                    "_dist": abs(w - target_mid),
                }
            )

        candidates.sort(key=lambda x: (x["_dist"], -len(x["bridge_terms"]), -x["similarity"]))
        out: list[dict[str, Any]] = []
        used_cids: set[str] = set()
        for cand in candidates:
            a_id = str(cand["chat_a"]["id"])
            b_id = str(cand["chat_b"]["id"])
            if a_id in used_cids or b_id in used_cids:
                continue
            used_cids.add(a_id)
            used_cids.add(b_id)
            cand.pop("_dist", None)
            out.append(cand)
            if len(out) >= n:
                break
        if len(out) < n:
            for cand in candidates:
                if cand in out:
                    continue
                cand.pop("_dist", None)
                out.append(cand)
                if len(out) >= n:
                    break
        return out

    def find_creative_collisions(
        self, n: int = 3, min_sim: float = 0.25, max_sim: float = 0.65
    ) -> list[dict[str, Any]]:
        if n <= 0 or not _table_exists(self.conn, "chats"):
            return []
        geo_hits = self._find_collisions_from_geo_bridges(n=n, min_sim=min_sim, max_sim=max_sim)
        if geo_hits:
            return geo_hits
        cols = {str(r[1]).lower() for r in self.conn.execute("PRAGMA table_info(chats)").fetchall()}
        url_col = "c.url" if "url" in cols else "''"
        source_col = "c.source" if "source" in cols else "''"
        nmsgs_col = "COALESCE(c.n_msgs, 0)" if "n_msgs" in cols else "0"
        chats = _fetch_dicts(
            self.conn,
            f"SELECT id, source, title, url, topic_id, topic_name, n_msgs FROM ("
            f"  SELECT c.id, {source_col} AS source, c.title, {url_col} AS url, c.topic_id, "
            f"         COALESCE(t.name, 'uncategorized') AS topic_name, {nmsgs_col} AS n_msgs, c.updated, "
            f"         ROW_NUMBER() OVER (PARTITION BY COALESCE(c.topic_id, -1) ORDER BY c.updated DESC) AS rn "
            f"  FROM chats c LEFT JOIN topics t ON t.id = c.topic_id"
            f") ORDER BY rn ASC, updated DESC LIMIT 250",
        )
        if len(chats) < 2:
            return []

        raw_docs: list[tuple[dict[str, Any], Counter[str], set[str], set[str], str]] = []
        df: Counter[str] = Counter()
        large_corpus = len(chats) >= 50
        min_msgs = 4 if large_corpus else 2
        for c in chats:
            raw_title = str(c.get("title") or "").strip()
            if int(c.get("n_msgs") or 0) < min_msgs:
                continue
            if large_corpus and is_uuid_like(raw_title):
                continue
            c = dict(c)
            c["title"] = sanitize_title(raw_title) if raw_title else str(c["id"])
            m_rows = self.conn.execute(
                "SELECT text FROM messages WHERE chat_id = ? ORDER BY idx ASC LIMIT 6", (c["id"],)
            ).fetchall()
            clean_msgs = [strip_ui_chrome(str(r[0] or ""))[:400] for r in m_rows if str(r[0] or "").strip()]
            txt = f"{c['title']} " + " ".join(clean_msgs)
            toks = clean_bridge_tokens(txt) or _tokenize(txt)
            if not toks:
                continue
            tf = Counter(toks)
            df.update(tf.keys())
            title_toks = set(clean_bridge_tokens(c["title"]) or _tokenize(c["title"]))
            open_toks = set(clean_bridge_tokens(clean_msgs[0]) if clean_msgs else [])
            excerpt = " ".join((clean_msgs[0] if clean_msgs else c["title"]).split())[:130]
            raw_docs.append((c, tf, title_toks, open_toks, excerpt))

        if len(raw_docs) < 2:
            return []

        n_docs = len(raw_docs)
        idf: dict[str, float] = {
            k: math.log((1.0 + n_docs) / (1.0 + cnt)) + 1.0
            for k, cnt in df.items()
            if not (n_docs >= 12 and (cnt / n_docs) > 0.35)
        }

        docs: list[tuple[dict[str, Any], dict[str, float], float, set[str], set[str], set[str], str]] = []
        for c, tf, t_toks, o_toks, excerpt in raw_docs:
            vec = {k: v * idf[k] for k, v in tf.items() if k in idf}
            norm = math.sqrt(sum(w * w for w in vec.values()))
            if norm > 0:
                docs.append((c, vec, norm, set(vec.keys()), t_toks, o_toks, excerpt))

        linked = self._linked_pairs()
        target_mid = (min_sim + max_sim) / 2.0
        floor_sim = min(min_sim, 0.10)
        primary: list[dict[str, Any]] = []
        fallback: list[dict[str, Any]] = []

        for i in range(len(docs)):
            c1, v1, n1, keys1, tt1, ot1, ex1 = docs[i]
            for j in range(i + 1, len(docs)):
                c2, v2, n2, keys2, tt2, ot2, ex2 = docs[j]
                if c1.get("topic_id") is not None and c1.get("topic_id") == c2.get("topic_id"):
                    continue
                if c1.get("topic_name") == c2.get("topic_name") and c1.get("topic_name") != "uncategorized":
                    continue
                if (str(c1["id"]), str(c2["id"])) in linked:
                    continue
                if tt1 and tt2:
                    t_jacc = len(tt1 & tt2) / len(tt1 | tt2)
                    if t_jacc >= 0.85:
                        continue
                if ot1 and ot2:
                    o_jacc = len(ot1 & ot2) / len(ot1 | ot2)
                    if o_jacc >= 0.85:
                        continue
                shared = keys1 & keys2
                if not shared:
                    continue
                if len(docs) > 10 and len(shared) < 2:
                    continue
                sim = sum(v1[k] * v2[k] for k in shared) / (n1 * n2)
                if sim < floor_sim or sim > max_sim:
                    continue
                bridge = sorted(shared, key=lambda k: v1[k] + v2[k], reverse=True)[:5]
                entry = {
                    "chat_a": {
                        "id": c1["id"],
                        "title": c1["title"],
                        "topic": c1["topic_name"],
                        "url": c1.get("url") or "",
                        "source": c1.get("source") or "",
                        "excerpt": ex1,
                    },
                    "chat_b": {
                        "id": c2["id"],
                        "title": c2["title"],
                        "topic": c2["topic_name"],
                        "url": c2.get("url") or "",
                        "source": c2.get("source") or "",
                        "excerpt": ex2,
                    },
                    "similarity": round(sim, 4),
                    "bridge_terms": bridge,
                    "collision_prompt": (
                        f"Both threads converge on {', '.join(bridge[:3])}: "
                        f"compare how '{c1['title']}' approaches them vs. '{c2['title']}'."
                    ),
                    "_dist": abs(sim - target_mid),
                }
                if sim >= min_sim:
                    primary.append(entry)
                else:
                    fallback.append(entry)

        primary.sort(key=lambda x: x["_dist"])
        fallback.sort(key=lambda x: x["similarity"], reverse=True)
        out: list[dict[str, Any]] = []
        used_cids: set[str] = set()
        for cand in primary + fallback:
            a_id = str(cand["chat_a"]["id"])
            b_id = str(cand["chat_b"]["id"])
            if a_id in used_cids or b_id in used_cids:
                continue
            used_cids.add(a_id)
            used_cids.add(b_id)
            cand.pop("_dist", None)
            out.append(cand)
            if len(out) >= n:
                break
        if len(out) < n:
            for cand in primary + fallback:
                if cand in out:
                    continue
                cand.pop("_dist", None)
                out.append(cand)
                if len(out) >= n:
                    break
        return out
