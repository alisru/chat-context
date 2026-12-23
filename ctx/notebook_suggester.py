"""NotebookLM Topic Tag Extractor & Missing-Source Suggester (Chat Context v2.2.2).

Extracts a clean, weighted list of topic tags describing what a NotebookLM notebook
is about (from its title, existing sources, and studio items), then finds relevant
local Canvases and Chats that are NOT yet included in that notebook.
"""
from __future__ import annotations

import math
import re
import sqlite3
from collections import Counter
from typing import Any, Dict, List, Optional, Set, Tuple

from .search_engine import clean_hygiene_text, token_damp_weight
from .storage_codec import decompress_text
from .text_hygiene import clean_display_snippet, sanitize_title
from .topic_matcher import (
    META_BUZZWORDS,
    STOPWORDS,
    _extract_bigrams_clean,
    _tokenize_unigrams_clean,
    find_related_chats_sqlite,
)

_EXT_RE = re.compile(r"\.(?:md|txt|pdf|docx?|pptx?|xlsx?|csv|html?|json|py|js|ts|mp3|wav|m4a)\b", re.IGNORECASE)
_NLM_NOISE: frozenset[str] = frozenset({
    "source", "sources", "notebook", "notebooklm", "untitled", "document", "doc",
    "file", "files", "copy", "part", "draft", "final", "version", "v1", "v2", "v3",
    "google", "docs", "drive", "pdf", "markdown", "audio", "overview", "briefing",
    "study", "podcast", "video", "slides", "mindmap", "report", "chat", "chats",
})


def _norm_title_tokens(title: str) -> Set[str]:
    clean = _EXT_RE.sub(" ", str(title or ""))
    clean = clean_hygiene_text(clean, strip_openers=True).lower()
    toks = _tokenize_unigrams_clean(clean)
    return {t for t in toks if t not in STOPWORDS and t not in _NLM_NOISE and len(t) >= 2}


def _norm_title_key(title: str) -> str:
    clean = _EXT_RE.sub("", str(title or ""))
    clean = re.sub(r"[^a-z0-9]+", " ", clean.lower()).strip()
    return clean


def _is_already_in_notebook(
    cand_title: str,
    existing_norm_keys: Set[str],
    existing_token_sets: List[Set[str]],
) -> bool:
    nk = _norm_title_key(cand_title)
    if not nk:
        return False
    if nk in existing_norm_keys:
        return True
    ctoks = _norm_title_tokens(cand_title)
    if len(ctoks) < 2:
        return False
    for etoks in existing_token_sets:
        if not etoks:
            continue
        inter = len(ctoks & etoks)
        if inter == 0:
            continue
        union = len(ctoks | etoks)
        if (inter / union) >= 0.72:
            return True
        if len(ctoks) >= 3 and (inter / len(ctoks)) >= 0.85 and (inter / len(etoks)) >= 0.65:
            return True
    return False


def extract_notebook_tags(
    notebook_title: str,
    source_titles: List[str],
    studio_titles: List[str],
    opening_texts: Optional[List[str]] = None,
    max_tags: int = 16,
) -> List[Dict[str, Any]]:
    """Extract ranked topic tags (phrases + distinctive unigrams) describing a notebook."""
    phrase_w: Counter = Counter()
    uni_w: Counter = Counter()
    phrase_df: Counter = Counter()
    uni_df: Counter = Counter()

    def _add_text(txt: str, weight: float) -> None:
        if not txt:
            return
        cleaned = _EXT_RE.sub(" ", str(txt))
        cleaned = clean_hygiene_text(cleaned, strip_openers=True).lower()
        unis = [
            u for u in _tokenize_unigrams_clean(cleaned)
            if u not in STOPWORDS and u not in _NLM_NOISE and len(u) >= 3
        ]
        bis = [
            b for b in _extract_bigrams_clean(cleaned)
            if not any(p in _NLM_NOISE for p in b.split())
        ]
        seen_u: Set[str] = set()
        for u in unis:
            spec = (0.25 if u in META_BUZZWORDS else 1.0) * token_damp_weight(u)
            if spec <= 0.15:
                continue
            uni_w[u] += weight * spec
            if u not in seen_u:
                seen_u.add(u)
                uni_df[u] += 1
        seen_b: Set[str] = set()
        for b in bis:
            parts = b.split()
            spec = 0.45 if any(p in META_BUZZWORDS for p in parts) else 1.0
            phrase_w[b] += weight * 1.65 * spec
            if b not in seen_b:
                seen_b.add(b)
                phrase_df[b] += 1

    _add_text(notebook_title, 3.2)
    for st in source_titles:
        _add_text(st, 1.4)
    for st in studio_titles:
        _add_text(st, 1.0)
    for txt in (opening_texts or [])[:4]:
        _add_text(str(txt)[:600], 0.5)

    # Combine phrases and unigrams; deduplicate unigrams already covered by top phrases
    candidates: List[Tuple[float, str, str, int]] = []
    for p, w in phrase_w.items():
        # Boost phrases that appear across multiple sources/titles
        boost = 1.0 + 0.35 * math.log1p(phrase_df[p])
        candidates.append((w * boost, p, "phrase", int(phrase_df[p])))
    for u, w in uni_w.items():
        boost = 1.0 + 0.25 * math.log1p(uni_df[u])
        candidates.append((w * boost, u, "term", int(uni_df[u])))

    candidates.sort(key=lambda x: (-x[0], x[1]))

    selected: List[Dict[str, Any]] = []
    covered_unis: Set[str] = set()
    seen_tags: Set[str] = set()
    for score, tag, kind, freq in candidates:
        if tag in seen_tags:
            continue
        if kind == "term" and tag in covered_unis and len(selected) >= 4:
            continue
        selected.append({
            "tag": tag,
            "kind": kind,
            "weight": round(float(score), 2),
            "mentions": freq,
        })
        seen_tags.add(tag)
        if kind == "phrase":
            covered_unis.update(tag.split())
        else:
            covered_unis.add(tag)
        if len(selected) >= max_tags:
            break

    return selected


def suggest_notebook_sources(
    con: sqlite3.Connection,
    notebook_id: str,
    limit: int = 15,
    include_canvases: bool = True,
    include_chats: bool = True,
    rev: int = 1,
) -> Dict[str, Any]:
    """Compute topic tags for a NotebookLM notebook and suggest missing local Canvases & Chats."""
    nb = con.execute(
        "SELECT id, title, source, url, updated FROM chats WHERE id=?",
        (notebook_id,),
    ).fetchone()
    if not nb:
        return {"ok": False, "error": f"Notebook not found: {notebook_id}"}

    nb_title = sanitize_title(str(nb["title"] or notebook_id))
    src_rows = con.execute(
        """SELECT id, title, source_type, matched_canvas_id, matched_chat_id
           FROM notebook_sources WHERE notebook_id=?""",
        (notebook_id,),
    ).fetchall()
    studio_rows = con.execute(
        "SELECT title FROM notebook_studio_items WHERE notebook_id=?",
        (notebook_id,),
    ).fetchall()
    msg_rows = con.execute(
        "SELECT text FROM messages WHERE chat_id=? ORDER BY idx ASC LIMIT 4",
        (notebook_id,),
    ).fetchall()

    source_titles = [str(r["title"] or "") for r in src_rows if r["title"]]
    studio_titles = [str(r["title"] or "") for r in studio_rows if r["title"]]
    opening_texts = [decompress_text(r["text"]) for r in msg_rows if r["text"]]

    existing_chat_ids: Set[str] = {notebook_id}
    existing_canvas_ids: Set[str] = set()
    existing_norm_keys: Set[str] = set()
    existing_token_sets: List[Set[str]] = []

    for r in src_rows:
        if r["matched_chat_id"]:
            existing_chat_ids.add(str(r["matched_chat_id"]))
        if r["matched_canvas_id"]:
            existing_canvas_ids.add(str(r["matched_canvas_id"]))
        if r["title"]:
            nk = _norm_title_key(str(r["title"]))
            if nk:
                existing_norm_keys.add(nk)
            ts = _norm_title_tokens(str(r["title"]))
            if ts:
                existing_token_sets.append(ts)

    tags = extract_notebook_tags(
        notebook_title=nb_title,
        source_titles=source_titles,
        studio_titles=studio_titles,
        opening_texts=opening_texts,
        max_tags=16,
    )
    tag_weights: Dict[str, float] = {t["tag"]: float(t["weight"]) for t in tags}
    tag_phrases = [t["tag"] for t in tags if t["kind"] == "phrase"]
    tag_terms = [t["tag"] for t in tags if t["kind"] == "term"]
    all_tag_strs = [t["tag"] for t in tags]
    max_possible_w = max(sum(sorted(tag_weights.values(), reverse=True)[:5]), 1.0)

    # 1. Suggest Missing Canvases
    suggested_canvases: List[Dict[str, Any]] = []
    if include_canvases and all_tag_strs:
        cv_rows = con.execute(
            """SELECT cv.id, cv.chat_id, cv.title, cv.type, cv.updated,
                      cv.content AS preview_raw,
                      length(cv.content) AS char_len,
                      c.title AS chat_title, c.source AS chat_source
               FROM canvases cv
               LEFT JOIN chats c ON cv.chat_id = c.id
               WHERE COALESCE(c.source, '') != 'notebooklm'"""
        ).fetchall()

        scored_cvs: List[Tuple[float, Dict[str, Any]]] = []
        for r in cv_rows:
            cv_id = str(r["id"])
            cv_cid = str(r["chat_id"] or "")
            cv_title = sanitize_title(str(r["title"] or "Untitled Canvas"))
            if cv_id in existing_canvas_ids:
                continue
            if _is_already_in_notebook(cv_title, existing_norm_keys, existing_token_sets):
                continue

            title_low = cv_title.lower()
            raw_content = decompress_text(r["preview_raw"])
            body_preview = raw_content[:1200]
            body_low = body_preview.lower()
            matched_tags: List[str] = []
            raw_score = 0.0

            for tg in tag_phrases:
                w = tag_weights[tg]
                if tg in title_low:
                    raw_score += w * 1.45
                    matched_tags.append(tg)
                elif tg in body_low:
                    raw_score += w * 0.75
                    matched_tags.append(tg)

            for tg in tag_terms:
                w = tag_weights[tg]
                if re.search(rf"\b{re.escape(tg)}\b", title_low):
                    raw_score += w * 1.15
                    if tg not in matched_tags:
                        matched_tags.append(tg)
                elif re.search(rf"\b{re.escape(tg)}\b", body_low):
                    raw_score += w * 0.50
                    if tg not in matched_tags:
                        matched_tags.append(tg)

            if raw_score <= 0.0 or not matched_tags:
                continue

            norm_sc = min(0.99, raw_score / max_possible_w)
            if norm_sc < 0.14:
                continue

            scored_cvs.append((
                norm_sc,
                {
                    "id": cv_id,
                    "chat_id": cv_cid,
                    "title": cv_title,
                    "chat_title": sanitize_title(str(r["chat_title"] or "")) if r["chat_title"] else "",
                    "type": r["type"] or "markdown",
                    "char_len": int(r["char_len"] or 0),
                    "updated": r["updated"] or "",
                    "score": round(float(norm_sc), 3),
                    "matched_tags": matched_tags[:6],
                    "preview": clean_display_snippet(body_preview)[:220],
                    "already_has_parent_chat": cv_cid in existing_chat_ids,
                },
            ))

        scored_cvs.sort(key=lambda x: (-x[0], -(x[1]["char_len"]), x[1]["title"]))
        suggested_canvases = [item for _, item in scored_cvs[:limit]]

    # 2. Suggest Missing Chats (combining fast topic_matcher + tag overlap)
    suggested_chats: List[Dict[str, Any]] = []
    if include_chats:
        seed_query = " ".join([nb_title] + source_titles[:10] + all_tag_strs[:8]).strip()
        rel_hits: List[dict] = []
        try:
            rel_hits = find_related_chats_sqlite(
                con,
                cid=notebook_id,
                query_text=seed_query[:1200],
                k=max(limit * 3, 40),
                rev=rev,
                include_weak=False,
            )
        except Exception:
            rel_hits = []

        chat_candidates: Dict[str, Dict[str, Any]] = {}
        for h in rel_hits:
            ocid = str(h.get("id") or "")
            if not ocid or ocid in existing_chat_ids:
                continue
            if (h.get("source") or "").lower() == "notebooklm":
                continue
            ctitle = sanitize_title(str(h.get("title") or ocid))
            if _is_already_in_notebook(ctitle, existing_norm_keys, existing_token_sets):
                continue
            hay = f"{ctitle} {(h.get('why') or {}).get('other', '')}".lower()
            m_tags = [tg for tg in all_tag_strs if tg in hay][:6]
            rel_sc = float(h.get("score") or 0.0)
            tag_boost = min(0.25, 0.06 * len(m_tags))
            comb = min(0.99, rel_sc + tag_boost)
            if comb < 0.32 and not m_tags:
                continue
            chat_candidates[ocid] = {
                "id": ocid,
                "title": ctitle,
                "source": h.get("source") or "gemini",
                "updated": h.get("updated") or "",
                "score": round(comb, 3),
                "matched_tags": m_tags or list((h.get("why") or {}).get("shared") or [])[:5],
                "snippet": str((h.get("why") or {}).get("other") or "")[:220],
            }

        # Supplement with direct tag-matched chats in case embeddings aren't present yet
        if len(chat_candidates) < limit and all_tag_strs:
            rows_c = con.execute(
                "SELECT id, title, source, updated FROM chats WHERE COALESCE(source, '') != 'notebooklm'"
            ).fetchall()
            for r in rows_c:
                ocid = str(r["id"])
                if ocid in existing_chat_ids or ocid in chat_candidates:
                    continue
                ctitle = sanitize_title(str(r["title"] or ocid))
                if _is_already_in_notebook(ctitle, existing_norm_keys, existing_token_sets):
                    continue
                tlow = ctitle.lower()
                raw_w = 0.0
                m_tags = []
                for tg in tag_phrases:
                    if tg in tlow:
                        raw_w += tag_weights[tg] * 1.4
                        m_tags.append(tg)
                for tg in tag_terms:
                    if re.search(rf"\b{re.escape(tg)}\b", tlow):
                        raw_w += tag_weights[tg] * 1.0
                        if tg not in m_tags:
                            m_tags.append(tg)
                if raw_w <= 0.0 or not m_tags:
                    continue
                sc = min(0.95, raw_w / max_possible_w)
                if sc < 0.18:
                    continue
                chat_candidates[ocid] = {
                    "id": ocid,
                    "title": ctitle,
                    "source": r["source"] or "gemini",
                    "updated": r["updated"] or "",
                    "score": round(float(sc), 3),
                    "matched_tags": m_tags[:6],
                    "snippet": "",
                }

        suggested_chats = sorted(
            chat_candidates.values(),
            key=lambda x: (-x["score"], -len(x["matched_tags"]), x["title"]),
        )[:limit]

    return {
        "ok": True,
        "notebook_id": notebook_id,
        "notebook_title": nb_title,
        "existing_source_count": len(src_rows),
        "tags": tags,
        "suggested_canvases": suggested_canvases,
        "suggested_chats": suggested_chats,
    }
