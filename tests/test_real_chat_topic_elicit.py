"""Read-only real-chat test pairing FractalV7MotionChunker with ctx/topics.py phrase extraction."""
from __future__ import annotations

import sys
import unittest
import numpy as np

from ctx.db import connect
from ctx.embed import embed_texts
from ctx.fractal_v7 import FractalV7MotionChunker
from ctx.topics import _extract_candidates, _select_diverse_phrases, sanitize_topic_label

TEST_CHAT_ID = "gemini-e2105c94329e768a"


def _rank_layer_phrases(
    candidates: list[str],
    tf_map: dict[str, int],
    doc_freq: dict[str, int],
    target_vec: np.ndarray,
    *,
    favor_global: bool = False,
    k: int = 3,
) -> str:
    if not candidates:
        return "(none)"
    if favor_global:
        ranked = sorted(
            candidates,
            key=lambda w: (doc_freq.get(w, 0) * tf_map.get(w, 0) * (1.25 if " " in w else 1.0)),
            reverse=True,
        )[:max(24, k * 4)]
    else:
        ranked = sorted(
            candidates,
            key=lambda w: (tf_map.get(w, 0) / (1.0 + doc_freq.get(w, 0))) * (1.25 if " " in w else 1.0),
            reverse=True,
        )[:max(24, k * 4)]
    norm = float(np.linalg.norm(target_vec))
    c_vec = target_vec / norm if norm > 0 else target_vec
    p_embs = np.asarray(embed_texts(ranked), dtype=np.float32)
    sims = p_embs @ c_vec
    chosen = _select_diverse_phrases(ranked, sims, k=k)
    return sanitize_topic_label(" / ".join(chosen)) or "(none)"


def _split_phrases(label: str) -> list[str]:
    if not label or label == "(none)":
        return []
    return [p.strip().lower() for p in label.split("/") if p.strip()]


def _extract_anchor_leaves(
    turns_slice: list[tuple[int, str, str]],
    span_cands: dict[str, int],
    general_pool: list[str],
    mid_pool: list[str],
    doc_freq: dict[str, int],
    total_tf: dict[str, int],
    span_vec: np.ndarray,
    *,
    max_anchors: int = 2,
) -> tuple[str, list[str]]:
    """Build compact big -> med -> small -> micro paths anchored on high-occurrence terms."""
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

    # Pre-lowercase turns in this span for fast co-occurrence checks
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

        # Bucket co-occurring leaves by chat-wide frequency: med -> small -> micro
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
            embs = np.asarray(embed_texts(top_b), dtype=np.float32)
            sims = embs @ c_vec
            best_idx = int(np.argmax(sims))
            pick = top_b[best_idx]
            chain.append(pick)
            used_global.add(pick.lower())
            all_terms.append(pick.lower())

        paths.append(" -> ".join(chain))

    return " | ".join(paths), all_terms


def _measure_mode_stats(
    rendered_lines: list[str],
    term_lists: list[list[str]],
    user_texts: list[str],
    total_tf: dict[str, int],
) -> dict[str, float]:
    n_spans = max(len(rendered_lines), 1)
    est_tokens = sum(max(1, (len(ln) + 3) // 4) for ln in rendered_lines) / n_spans
    all_terms = [t for lst in term_lists for t in lst]
    if all_terms:
        singletons = sum(1 for t in all_terms if total_tf.get(t, 0) <= 1)
        noise_rate = singletons / len(all_terms)
    else:
        noise_rate = 0.0
    hits = 0
    for terms, utx in zip(term_lists, user_texts):
        utx_low = utx.lower()
        if any(t in utx_low for t in terms):
            hits += 1
    hit_rate = hits / n_spans
    return {
        "tok_per_span": round(est_tokens, 1),
        "noise_pct": round(noise_rate * 100.0, 1),
        "user_hit_pct": round(hit_rate * 100.0, 1),
    }


def run_mode_comparison(chat_id: str) -> dict:
    con = connect()
    try:
        rows = con.execute(
            "SELECT idx, role, text FROM messages WHERE chat_id = ? ORDER BY idx ASC",
            (chat_id,),
        ).fetchall()
    finally:
        con.close()
    turns = [(int(r["idx"]), str(r["role"]), str(r["text"] or "").strip()) for r in rows if str(r["text"] or "").strip()]
    texts = [t[2][:1000] for t in turns]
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
    modes: dict[str, dict] = {}

    for mode_name, k_val in (("k6_flat", 6), ("k7_flat", 7)):
        lines, tlists = [], []
        for (s, e), cands in zip(spans, span_cands):
            spec_pool = [w for w in cands if (doc_freq.get(w, 0) / n_spans) < 0.20 or doc_freq.get(w, 0) == 1]
            if not spec_pool:
                spec_pool = [w for w in cands if (doc_freq.get(w, 0) / n_spans) < 0.60]
            mid_span_pool = [w for w in cands if 0.20 <= (doc_freq.get(w, 0) / n_spans) < 0.60]
            span_vec = vecs[s:e].mean(axis=0)
            mid_lbl = _rank_layer_phrases(mid_span_pool, cands, doc_freq, span_vec, favor_global=False, k=k_val)
            spec_lbl = _rank_layer_phrases(spec_pool, cands, doc_freq, span_vec, favor_global=False, k=k_val)
            lines.append(f"mid={mid_lbl} | spec={spec_lbl}")
            tlists.append(_split_phrases(mid_lbl) + _split_phrases(spec_lbl))
        modes[mode_name] = {
            "stats": _measure_mode_stats(lines, tlists, user_texts, total_tf),
            "samples": list(zip([f"{turns[s][0]}-{turns[e - 1][0]}" for s, e in spans], lines)),
        }

    a_lines, a_tlists = [], []
    for (s, e), cands in zip(spans, span_cands):
        span_vec = vecs[s:e].mean(axis=0)
        path_str, terms = _extract_anchor_leaves(
            turns[s:e], cands, general_pool, mid_pool, doc_freq, total_tf, span_vec, max_anchors=2
        )
        a_lines.append(path_str)
        a_tlists.append(terms)
    modes["anchor_leaf"] = {
        "stats": _measure_mode_stats(a_lines, a_tlists, user_texts, total_tf),
        "samples": list(zip([f"{turns[s][0]}-{turns[e - 1][0]}" for s, e in spans], a_lines)),
    }

    return {"n_turns": len(turns), "n_spans": len(spans), "modes": modes}


def run_layered_topic_elicitation(chat_id: str = TEST_CHAT_ID) -> dict:
    con = connect()
    try:
        rows = con.execute(
            "SELECT idx, role, text FROM messages WHERE chat_id = ? ORDER BY idx ASC",
            (chat_id,),
        ).fetchall()
    finally:
        con.close()
    turns = [(int(r["idx"]), str(r["role"]), str(r["text"] or "").strip()) for r in rows if str(r["text"] or "").strip()]
    texts = [t[2][:1000] for t in turns]
    vecs = np.asarray(embed_texts(texts), dtype=np.float32)

    chunker = FractalV7MotionChunker()
    spans, transitions = chunker.chunk_with_transitions(vecs)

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
    # Frequency bands based strictly on span ratio (doc_freq / n_spans)
    general_pool = [k for k, df in doc_freq.items() if (df / n_spans) >= 0.60]
    mid_pool = [k for k, df in doc_freq.items() if 0.20 <= (df / n_spans) < 0.60]

    chat_centroid = vecs.mean(axis=0)
    general_label = _rank_layer_phrases(general_pool, total_tf, doc_freq, chat_centroid, favor_global=True, k=6)
    mid_chat_label = _rank_layer_phrases(mid_pool, total_tf, doc_freq, chat_centroid, favor_global=True, k=6)

    span_results = []
    for i, ((s, e), cands) in enumerate(zip(spans, span_cands)):
        specific_pool = [k for k in cands if (doc_freq.get(k, 0) / n_spans) < 0.20 or doc_freq.get(k, 0) == 1]
        if not specific_pool:
            specific_pool = [k for k in cands if (doc_freq.get(k, 0) / n_spans) < 0.60]
        span_vec = vecs[s:e].mean(axis=0)
        mid_span_pool = [k for k in cands if 0.20 <= (doc_freq.get(k, 0) / n_spans) < 0.60]
        mid_label = _rank_layer_phrases(mid_span_pool, cands, doc_freq, span_vec, favor_global=False, k=6)
        specific_label = _rank_layer_phrases(specific_pool, cands, doc_freq, span_vec, favor_global=False, k=6)
        t_info = transitions[i - 1] if i > 0 and (i - 1) < len(transitions) else {}
        span_results.append({
            "span": (s, e),
            "msg_idx_range": (turns[s][0], turns[e - 1][0]),
            "n_turns": e - s,
            "transition_in": t_info.get("kind", "start"),
            "mid_label": mid_label,
            "specific_label": specific_label,
            "sample_user": next((t[2][:70] for t in turns[s:e] if t[1] == "user"), ""),
        })

    return {
        "n_turns": len(turns),
        "n_spans": len(spans),
        "general_pool_size": len(general_pool),
        "mid_pool_size": len(mid_pool),
        "general_label": general_label,
        "mid_label": mid_chat_label,
        "spans": span_results,
    }


def run_topic_elicitation(chat_id: str = TEST_CHAT_ID) -> list[dict]:
    out = run_layered_topic_elicitation(chat_id)
    for sp in out["spans"]:
        sp["label"] = sp["specific_label"]
    return out["spans"]


TEST_CHATS = [
    ("gemini-e2105c94329e768a", "Apples vs Oranges"),
    ("gemini-cb2f2898c62b82d0", "Taiwan Invasion Preparation"),
    ("gemini-ec0d80ad7b9a6cff", "Costs of Money Loss"),
    ("gemini-2e4e980c7bba9b7d", "Hebrew and Hegemony Mapping"),
    ("gemini-757a5538e6a9a62b", "Defending AI Art [RANDOM]"),
]


def _safe_ascii(s: str) -> str:
    return s.encode("ascii", "replace").decode("ascii").replace("\n", " ")


class TestRealChatTopicElicitation(unittest.TestCase):
    def test_compare_k6_k7_and_anchor_leaves(self) -> None:
        compare_chats = [
            ("gemini-cb2f2898c62b82d0", "Taiwan Invasion Preparation"),
            ("gemini-ec0d80ad7b9a6cff", "Costs of Money Loss"),
            ("gemini-2e4e980c7bba9b7d", "Hebrew and Hegemony Mapping"),
            ("gemini-757a5538e6a9a62b", "Defending AI Art"),
        ]
        con = connect()
        try:
            has_messages = con.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='messages'"
            ).fetchone()
            if not has_messages:
                self.skipTest("messages table missing in active DB")
            ph = ",".join("?" for _ in compare_chats)
            present = {
                r[0]
                for r in con.execute(
                    f"SELECT DISTINCT chat_id FROM messages WHERE chat_id IN ({ph})",
                    tuple(cid for cid, _ in compare_chats),
                ).fetchall()
            }
        finally:
            con.close()
        missing = [cid for cid, _ in compare_chats if cid not in present]
        if missing:
            self.skipTest(f"missing chat fixtures: {', '.join(missing)}")

        for cid, title in compare_chats:
            cmp = run_mode_comparison(cid)
            print(f"\n=== COMPARE: {title} ({cmp['n_turns']} msgs -> {cmp['n_spans']} spans) ===")
            for mname in ("k6_flat", "k7_flat", "anchor_leaf"):
                st = cmp["modes"][mname]["stats"]
                print(
                    f"  {mname:12s} | tok/span={st['tok_per_span']:5.1f} "
                    f"| noise={st['noise_pct']:5.1f}% | user_hit={st['user_hit_pct']:5.1f}%"
                )
            print("  -- anchor_leaf sample paths --")
            for rng, line in cmp["modes"]["anchor_leaf"]["samples"][:4]:
                print(f"    [{rng}] {_safe_ascii(line)}")
            sys.stdout.flush()
            self.assertGreaterEqual(cmp["n_spans"], 1)


if __name__ == "__main__":
    unittest.main()
