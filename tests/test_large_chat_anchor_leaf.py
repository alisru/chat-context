"""Benchmark anchor_leaf vs k6_flat on the 538-message Chat Application Competitive Analysis thread."""
from __future__ import annotations

import sys
import unittest
import numpy as np

from ctx.db import connect
from ctx.embed import embed_texts
from ctx.fractal_v7 import FractalV7MotionChunker
from ctx.topics import _extract_candidates, _select_diverse_phrases, sanitize_topic_label
from tests.test_real_chat_topic_elicit import _measure_mode_stats, _safe_ascii, _split_phrases

TARGET_CHAT_ID = "gemini-b83f433823c62653"
TARGET_TITLE = "Chat Application Competitive Analysis"


def _embed_cached(phrases: list[str], cache: dict[str, np.ndarray]) -> np.ndarray:
    missing = [p for p in phrases if p not in cache]
    if missing:
        unique_missing = list(dict.fromkeys(missing))
        vecs = np.asarray(embed_texts(unique_missing), dtype=np.float32)
        for p, v in zip(unique_missing, vecs):
            cache[p] = v
    return np.vstack([cache[p] for p in phrases]).astype(np.float32)


def _rank_cached(
    candidates: list[str],
    tf_map: dict[str, int],
    doc_freq: dict[str, int],
    target_vec: np.ndarray,
    cache: dict[str, np.ndarray],
    *,
    k: int = 6,
) -> str:
    if not candidates:
        return "(none)"
    ranked = sorted(
        candidates,
        key=lambda w: (tf_map.get(w, 0) / (1.0 + doc_freq.get(w, 0))) * (1.25 if " " in w else 1.0),
        reverse=True,
    )[: max(24, k * 4)]
    norm = float(np.linalg.norm(target_vec))
    c_vec = target_vec / norm if norm > 0 else target_vec
    p_embs = _embed_cached(ranked, cache)
    sims = p_embs @ c_vec
    chosen = _select_diverse_phrases(ranked, sims, k=k)
    return sanitize_topic_label(" / ".join(chosen)) or "(none)"


def _anchor_leaf_cached(
    turns_slice: list[tuple[int, str, str]],
    span_cands: dict[str, int],
    general_pool: list[str],
    mid_pool: list[str],
    doc_freq: dict[str, int],
    total_tf: dict[str, int],
    span_vec: np.ndarray,
    cache: dict[str, np.ndarray],
    *,
    max_anchors: int = 2,
) -> tuple[str, list[str]]:
    anchor_pool = [a for a in (general_pool + mid_pool) if a in span_cands]
    anchor_pool.sort(
        key=lambda w: (doc_freq.get(w, 0) * span_cands.get(w, 0), total_tf.get(w, 0)),
        reverse=True,
    )
    if not anchor_pool:
        anchor_pool = sorted(span_cands.keys(), key=lambda w: span_cands[w], reverse=True)
    anchors = anchor_pool[:max_anchors]
    if not anchors:
        return "(none)", []

    turn_texts = [t[2].lower() for t in turns_slice]
    cand_list = list(span_cands.keys())
    norm = float(np.linalg.norm(span_vec))
    c_vec = span_vec / norm if norm > 0 else span_vec

    paths: list[str] = []
    all_terms: list[str] = []
    used_global: set[str] = set()
    for anc in anchors:
        anc_low = anc.lower()
        cooc: dict[str, int] = {}
        for i, tx in enumerate(turn_texts):
            if anc_low not in tx:
                continue
            window = " ".join(turn_texts[max(0, i - 1) : min(len(turn_texts), i + 2)])
            for w in cand_list:
                wl = w.lower()
                if wl == anc_low or wl in used_global:
                    continue
                if wl in window:
                    cooc[w] = cooc.get(w, 0) + 1

        med_cands = [w for w in cooc if doc_freq.get(w, 0) >= 2 and total_tf.get(w, 0) >= 3]
        small_cands = [w for w in cooc if w not in med_cands and total_tf.get(w, 0) >= 2]
        micro_cands = [w for w in cooc if w not in med_cands and w not in small_cands]

        chain = [anc]
        used_global.add(anc_low)
        all_terms.append(anc_low)
        for bucket in (med_cands, small_cands, micro_cands):
            if not bucket:
                continue
            top_b = sorted(
                bucket,
                key=lambda w: (cooc[w], span_cands.get(w, 0), 1.2 if " " in w else 1.0),
                reverse=True,
            )[:8]
            embs = _embed_cached(top_b, cache)
            sims = embs @ c_vec
            pick = top_b[int(np.argmax(sims))]
            chain.append(pick)
            used_global.add(pick.lower())
            all_terms.append(pick.lower())
        paths.append(" -> ".join(chain))
    return " | ".join(paths), all_terms


class TestLargeChatAnchorLeaf(unittest.TestCase):
    def test_compare_on_large_chat(self) -> None:
        con = connect()
        try:
            has_messages = con.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='messages'"
            ).fetchone()
            if not has_messages:
                self.skipTest("messages table missing in active DB")
            rows = con.execute(
                "SELECT idx, role, text FROM messages WHERE chat_id = ? ORDER BY idx ASC",
                (TARGET_CHAT_ID,),
            ).fetchall()
        finally:
            con.close()
        if not rows:
            self.skipTest(f"chat fixture missing: {TARGET_CHAT_ID}")

        turns = [(int(r["idx"]), str(r["role"]), str(r["text"] or "").strip()) for r in rows if str(r["text"] or "").strip()]
        texts = [t[2][:300] for t in turns]
        # Embed in one batch (short slice keeps CPU ONNX fast on 538 msgs)
        vecs = np.asarray(embed_texts(texts), dtype=np.float32)

        chunker = FractalV7MotionChunker()
        spans, _ = chunker.chunk_with_transitions(vecs)

        span_cands: list[dict[str, int]] = []
        doc_freq: dict[str, int] = {}
        total_tf: dict[str, int] = {}
        for s, e in spans:
            cands = _extract_candidates([t[2] for t in turns[s:e]])
            span_cands.append(cands)
            for k, v in cands.items():
                doc_freq[k] = doc_freq.get(k, 0) + 1
                total_tf[k] = total_tf.get(k, 0) + v

        n_spans = max(len(spans), 1)
        general_pool = [k for k, df in doc_freq.items() if (df / n_spans) >= 0.60]
        mid_pool = [k for k, df in doc_freq.items() if 0.20 <= (df / n_spans) < 0.60]
        user_texts = [" ".join(t[2] for t in turns[s:e] if t[1] == "user") for s, e in spans]
        emb_cache: dict[str, np.ndarray] = {}

        # Pre-collect k6_flat AND anchor_leaf candidate phrases for a single batch embed call
        to_embed: set[str] = set()
        for (s, e), cands in zip(spans, span_cands):
            spec_pool = [w for w in cands if (doc_freq.get(w, 0) / n_spans) < 0.20 or doc_freq.get(w, 0) == 1]
            if not spec_pool:
                spec_pool = [w for w in cands if (doc_freq.get(w, 0) / n_spans) < 0.60]
            mid_span_pool = [w for w in cands if 0.20 <= (doc_freq.get(w, 0) / n_spans) < 0.60]
            for pool in (spec_pool, mid_span_pool):
                ranked = sorted(
                    pool,
                    key=lambda w: (cands.get(w, 0) / (1.0 + doc_freq.get(w, 0))) * (1.25 if " " in w else 1.0),
                    reverse=True,
                )[:24]
                to_embed.update(ranked)
            # Also collect top 8 per co-occurrence bucket for anchor_leaf
            anchor_pool = [a for a in (general_pool + mid_pool) if a in cands]
            anchor_pool.sort(key=lambda w: (doc_freq.get(w, 0) * cands.get(w, 0), total_tf.get(w, 0)), reverse=True)
            if not anchor_pool:
                anchor_pool = sorted(cands.keys(), key=lambda w: cands[w], reverse=True)
            turn_texts = [t[2].lower() for t in turns[s:e]]
            cand_list = list(cands.keys())
            for anc in anchor_pool[:2]:
                anc_low = anc.lower()
                cooc: dict[str, int] = {}
                for i, tx in enumerate(turn_texts):
                    if anc_low not in tx:
                        continue
                    window = " ".join(turn_texts[max(0, i - 1) : min(len(turn_texts), i + 2)])
                    for w in cand_list:
                        if w.lower() != anc_low and w.lower() in window:
                            cooc[w] = cooc.get(w, 0) + 1
                med_c = [w for w in cooc if doc_freq.get(w, 0) >= 2 and total_tf.get(w, 0) >= 3]
                small_c = [w for w in cooc if w not in med_c and total_tf.get(w, 0) >= 2]
                micro_c = [w for w in cooc if w not in med_c and w not in small_c]
                for bucket in (med_c, small_c, micro_c):
                    to_embed.update(
                        sorted(bucket, key=lambda w: (cooc[w], cands.get(w, 0), 1.2 if " " in w else 1.0), reverse=True)[:8]
                    )
        if to_embed:
            _embed_cached(sorted(to_embed), emb_cache)

        k6_lines, k6_tlists = [], []
        al_lines, al_tlists = [], []
        for (s, e), cands in zip(spans, span_cands):
            spec_pool = [w for w in cands if (doc_freq.get(w, 0) / n_spans) < 0.20 or doc_freq.get(w, 0) == 1]
            if not spec_pool:
                spec_pool = [w for w in cands if (doc_freq.get(w, 0) / n_spans) < 0.60]
            mid_span_pool = [w for w in cands if 0.20 <= (doc_freq.get(w, 0) / n_spans) < 0.60]
            span_vec = vecs[s:e].mean(axis=0)
            mid_lbl = _rank_cached(mid_span_pool, cands, doc_freq, span_vec, emb_cache, k=6)
            spec_lbl = _rank_cached(spec_pool, cands, doc_freq, span_vec, emb_cache, k=6)
            k6_lines.append(f"mid={mid_lbl} | spec={spec_lbl}")
            k6_tlists.append(_split_phrases(mid_lbl) + _split_phrases(spec_lbl))

            p_str, terms = _anchor_leaf_cached(
                turns[s:e], cands, general_pool, mid_pool, doc_freq, total_tf, span_vec, emb_cache, max_anchors=2
            )
            al_lines.append(p_str)
            al_tlists.append(terms)

        k6_stats = _measure_mode_stats(k6_lines, k6_tlists, user_texts, total_tf)
        al_stats = _measure_mode_stats(al_lines, al_tlists, user_texts, total_tf)
        idx_ranges = [f"{turns[s][0]}-{turns[e - 1][0]}" for s, e in spans]

        print(f"\n=== LARGE CHAT COMPARE: {TARGET_TITLE} ({len(turns)} msgs -> {n_spans} spans) ===")
        for name, st in (("k6_flat", k6_stats), ("anchor_leaf", al_stats)):
            tot_tok = round(st["tok_per_span"] * n_spans)
            print(
                f"  {name:12s} | tok/span={st['tok_per_span']:5.1f} | total_tok~{tot_tok:5d} "
                f"| noise={st['noise_pct']:5.1f}% | user_hit={st['user_hit_pct']:5.1f}%"
            )

        step = max(1, n_spans // 8)
        print("  -- sample anchor_leaf paths (evenly spaced) --")
        for i in range(0, n_spans, step):
            print(f"    [{idx_ranges[i]}] {_safe_ascii(al_lines[i])}")
        if n_spans > 1 and (n_spans - 1) % step != 0:
            print(f"    [{idx_ranges[-1]}] {_safe_ascii(al_lines[-1])}")

        print("  -- sample k6_flat labels (first 4) --")
        for i in range(min(4, n_spans)):
            print(f"    [{idx_ranges[i]}] {_safe_ascii(k6_lines[i])}")

        sys.stdout.flush()
        self.assertGreaterEqual(n_spans, 1)


if __name__ == "__main__":
    unittest.main()

