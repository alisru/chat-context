"""
Pure Semantic Topic Detection and KeyBERT Representation.
Zero folder heuristics, zero cloud calls, purely dense embeddings and contrastive c-TF-IDF.
"""
import gc
import math
import re

try:
    from ctx.text_hygiene import extract_clean_bigrams, is_artifact_token
except ImportError:  # pragma: no cover
    from text_hygiene import extract_clean_bigrams, is_artifact_token  # type: ignore
import urllib.parse
from collections import Counter
import numpy as np

from .embed import load_chat_vectors, embed_texts
from .storage_codec import decode_emb_blob

STOP = set(
    "the a an and or to of in on for with is are was be it this that i you we my your me do does can how what why "
    "when where from as at by not no yes so if but just use using make get got want need please file files chat "
    "user_request add new run set let lets will would should could also about into out up all see here there "
    "done check now one two each any every first then after before than them these those have has had been being "
    "which who whom whose their they its our us some more most other another way like well much even back "
    "str int bool true false none null self args kwargs return import def class const let var function type "
    "path dir error docs text user assistant code line lines test script scripts running step steps data value "
    "via analyzed analyzing relates related based asked asking looking jarrod model system document documents "
    "summary section version update updated prompt prompts response responses conversation conversations "
    "protocol reminder app notes antigravity gemini claude chatgpt notebooklm canvas canvases titled created "
    "subagent subagents".split()
)

_NOISE_STEMS = (
    "wasm",
    "bardchatui",
    "libheif",
    "gstatic",
    "googleusercontent",
    "webpack",
    "chunkhash",
    "datauri",
    "base64",
    "logouri",
    "workspaceuris",
    "conversationid",
    "toolsummary",
    "artifact",
)

_CONSONANT_RUN_RE = re.compile(r"[bcdfghjklmnpqrstvwxz]{6,}")
_VOWEL_RE = re.compile(r"[aeiouy]")

_BOILERPLATE_PHRASES = frozenset(
    {
        "gave feedback",
        "response unspecified",
        "bad response",
        "good response",
        "used gemini apps",
        "prompted",
    }
)

_MULTIWORD_BOILERPLATE_RE = re.compile(
    r"\b(?:"
    + "|".join(re.escape(p) for p in sorted(_BOILERPLATE_PHRASES, key=len, reverse=True) if " " in p)
    + r")\b",
    re.IGNORECASE,
)


def _is_noise_token(w: str) -> bool:
    """Reject asset hashes, internal UI/WASM/CDN stems, overly long tokens, and extreme consonant runs."""
    wl = (w or "").strip().lower()
    if not wl:
        return True
    if len(wl) > 28:
        return True
    if any(stem in wl for stem in _NOISE_STEMS):
        return True
    has_alpha = any(ch.isalpha() for ch in wl)
    digit_count = sum(ch.isdigit() for ch in wl)
    if has_alpha and digit_count >= 2:
        return True
    if _CONSONANT_RUN_RE.search(wl):
        return True
    if len(wl) >= 6 and has_alpha and not _VOWEL_RE.search(wl):
        return True
    return False


def _is_boilerplate_phrase(phrase: str) -> bool:
    """Return True if the phrase matches or contains Takeout/UI boilerplate."""
    norm = re.sub(r"\s+", " ", (phrase or "").strip().lower())
    if not norm:
        return True
    if norm in _BOILERPLATE_PHRASES:
        return True
    if _MULTIWORD_BOILERPLATE_RE.search(norm):
        return True
    return False


def _stem_token(w: str) -> str:
    """Lightweight suffix stemmer for greedy KeyBERT phrase deduplication."""
    wl = w.lower().strip("-")
    if len(wl) <= 3:
        return wl
    if wl.endswith("ies") and len(wl) > 4:
        return wl[:-3] + "y"
    if wl.endswith(("sses", "shes", "ches", "xes", "zes")) and len(wl) > 5:
        return wl[:-2]
    if wl.endswith("ing") and len(wl) > 5:
        return wl[:-3]
    if wl.endswith("ed") and len(wl) > 4:
        return wl[:-2]
    if wl.endswith("s") and not wl.endswith(("ss", "us", "is")) and len(wl) > 3:
        return wl[:-1]
    return wl


def _tokens_overlap(stems_a: set[str], stems_b: set[str]) -> bool:
    """Return True if two stem sets share a stem or a strong prefix root."""
    if stems_a & stems_b:
        return True
    for a in stems_a:
        if len(a) < 4:
            continue
        for b in stems_b:
            if len(b) < 4:
                continue
            if a.startswith(b) or b.startswith(a):
                return True
    return False


def _phrase_stems(phrase: str) -> set[str]:
    return {
        _stem_token(tok)
        for tok in re.findall(r"[a-z0-9]+", (phrase or "").lower())
        if tok and tok not in STOP
    }


def sanitize_topic_label(name: str) -> str:
    """Strip noisy or boilerplate slash-segments from a topic label; return '' if entirely noise."""
    if not name or not isinstance(name, str):
        return ""
    clean_segments: list[str] = []
    used_stems: set[str] = set()
    for raw_seg in name.split("/"):
        seg = re.sub(r"\s+", " ", raw_seg).strip()
        if not seg:
            continue
        if _is_boilerplate_phrase(seg):
            continue
        tokens = re.findall(r"[a-zA-Z0-9-]+", seg)
        if not tokens:
            continue
        if any(_is_noise_token(tok) for tok in tokens):
            continue
        seg_stems = _phrase_stems(seg)
        if seg_stems and _tokens_overlap(seg_stems, used_stems):
            continue
        clean_segments.append(seg)
        used_stems.update(seg_stems)
    return " / ".join(clean_segments)


def _clean_text(s: str) -> str:
    """Strip URLs, URL encodings (%20), markdown brackets, code delimiters, and Takeout boilerplate."""
    s = urllib.parse.unquote(s or "")
    s = re.sub(r"https?://\S+", " ", s)
    s = re.sub(r"@\[.*?\]", " ", s)
    s = re.sub(r"`+[^`]*`+", " ", s)
    s = s.replace("_", " ")
    s = re.sub(r"[^a-zA-Z0-9\s-]", " ", s)
    s = _MULTIWORD_BOILERPLATE_RE.sub(" ", s)
    return s.lower()


def _words(s: str):
    clean = _clean_text(s)
    return [
        w for w in re.findall(r"[a-z][a-z0-9-]{2,}", clean)
        if w not in STOP
        and w not in _BOILERPLATE_PHRASES
        and not w.isdigit()
        and not re.match(r"^\d+[a-z]+$", w)
        and not _is_noise_token(w)
    ]


def _extract_candidates(text_list, min_len=3):
    """Extract clean 1-grams and pre-stopword adjacent 2-grams without Frankenstein phrases."""
    counts = Counter()
    for text in text_list:
        clean = _clean_text(text)
        tokens = [
            w for w in re.findall(r"[a-z][a-z0-9-]{2,}", clean)
            if w not in STOP
            and w not in _BOILERPLATE_PHRASES
            and not is_artifact_token(w)
            and len(w) >= min_len
            and not _is_noise_token(w)
        ]
        for w in tokens:
            counts[w] += 1
        for phrase in extract_clean_bigrams(clean):
            w1, w2 = phrase.split(" ", 1)
            if w1 in STOP or w2 in STOP or w1 in _BOILERPLATE_PHRASES or w2 in _BOILERPLATE_PHRASES:
                continue
            if _is_noise_token(w1) or _is_noise_token(w2):
                continue
            if _stem_token(w1) != _stem_token(w2) and not _is_boilerplate_phrase(phrase):
                counts[phrase] += 1
    return counts


def agglomerative_cluster(dist_matrix, threshold=0.68, copy: bool = True):
    """Vectorized numpy agglomerative clustering with average linkage via Lance-Williams update."""
    n = len(dist_matrix)
    if n <= 1:
        return [[i] for i in range(n)]
    clusters = {i: [i] for i in range(n)}
    d = np.array(dist_matrix, dtype=np.float32, copy=copy)
    np.fill_diagonal(d, np.inf)
    sizes = np.ones(n, dtype=np.float32)
    alive = np.ones(n, dtype=bool)
    row_argmin = np.argmin(d, axis=1)
    row_min = d[np.arange(n), row_argmin]

    remaining = n
    while remaining > 1:
        c1 = int(np.argmin(row_min))
        best_val = row_min[c1]
        if best_val > threshold or not np.isfinite(best_val):
            break
        c2 = int(row_argmin[c1])
        if not alive[c2] or c2 == c1:
            row_argmin[c1] = int(np.argmin(d[c1]))
            row_min[c1] = d[c1, row_argmin[c1]]
            continue

        # Vectorized Lance-Williams average linkage update
        n1, n2 = sizes[c1], sizes[c2]
        new_row = (n1 * d[c1] + n2 * d[c2]) / (n1 + n2)
        new_row[~alive] = np.inf
        new_row[c1] = np.inf
        new_row[c2] = np.inf
        d[c1] = new_row
        d[:, c1] = new_row

        clusters[c1].extend(clusters[c2])
        del clusters[c2]
        sizes[c1] = n1 + n2
        alive[c2] = False
        remaining -= 1
        d[c2, :] = np.inf
        d[:, c2] = np.inf
        row_min[c2] = np.inf

        row_argmin[c1] = int(np.argmin(new_row))
        row_min[c1] = new_row[row_argmin[c1]]

        better = alive & (new_row < row_min)
        better[c1] = False
        row_min[better] = new_row[better]
        row_argmin[better] = c1

        stale = alive & ((row_argmin == c1) | (row_argmin == c2))
        stale[c1] = False
        if np.any(stale):
            s_idx = np.flatnonzero(stale)
            s_arg = np.argmin(d[s_idx], axis=1)
            row_argmin[s_idx] = s_arg
            row_min[s_idx] = d[s_idx, s_arg]

    return list(clusters.values())


def _select_diverse_phrases(candidates, sims, k=3):
    """Greedy token-overlap deduplication when picking top-k KeyBERT phrases."""
    ranked = np.argsort(-sims)
    chosen = []
    used_stems: set[str] = set()
    for idx in ranked:
        cand = candidates[int(idx)]
        if _is_boilerplate_phrase(cand):
            continue
        stems = _phrase_stems(cand)
        if stems and _tokens_overlap(stems, used_stems):
            continue
        chosen.append(cand)
        used_stems.update(stems)
        if len(chosen) >= k:
            break
    if not chosen and len(ranked) > 0:
        chosen.append(candidates[int(ranked[0])])
    return chosen


def assign_new_chats_to_topics(con, threshold: float = 0.68) -> tuple[int, int]:
    """Fast O(unassigned * topics) nearest-centroid assignment avoiding full 5k x 5k recluster.

    Returns ``(assigned_count, remaining_unassigned_count)``.
    """
    rows = con.execute(
        "SELECT id, topic_id, emb FROM chats WHERE emb IS NOT NULL"
    ).fetchall()
    if not rows:
        return 0, 0

    assigned_vecs: dict[int, list[np.ndarray]] = {}
    unassigned: list[tuple[str, np.ndarray]] = []
    all_vecs: list[np.ndarray] = []

    for cid, tid, blob in rows:
        if not blob:
            continue
        vec = decode_emb_blob(blob)
        if vec is None or vec.size != 384 or not np.all(np.isfinite(vec)):
            continue
        all_vecs.append(vec)
        if tid is not None:
            assigned_vecs.setdefault(int(tid), []).append(vec)
        else:
            unassigned.append((str(cid), vec))

    if not unassigned:
        return 0, 0
    if not assigned_vecs:
        return 0, len(unassigned)

    mu = np.mean(np.vstack(all_vecs), axis=0).astype(np.float32)
    topic_ids: list[int] = []
    centroids: list[np.ndarray] = []
    for tid, vlist in assigned_vecs.items():
        c_vec = np.mean(np.vstack(vlist), axis=0).astype(np.float32) - mu
        cn = float(np.linalg.norm(c_vec))
        if cn > 1e-9:
            topic_ids.append(tid)
            centroids.append(c_vec / cn)

    if not centroids:
        return 0, len(unassigned)

    c_mat = np.vstack(centroids)
    min_sim = max(0.25, 1.0 - float(threshold))
    updates: list[tuple[int, str]] = []
    remaining = 0
    for cid, vec in unassigned:
        vc = vec - mu
        vn = float(np.linalg.norm(vc))
        if vn <= 1e-9:
            remaining += 1
            continue
        sims = c_mat @ (vc / vn)
        best_i = int(np.argmax(sims))
        if float(sims[best_i]) >= min_sim:
            updates.append((topic_ids[best_i], cid))
        else:
            remaining += 1

    if updates:
        con.executemany("UPDATE chats SET topic_id = ? WHERE id = ?", updates)
        con.commit()
    return len(updates), remaining


def recluster(con, threshold=0.68):
    """
    Cluster chats semantically and assign human-readable KeyBERT topic names.
    - Mean-centers embeddings to eliminate general English/dialogue bias.
    - Runs agglomerative clustering on cosine distance.
    - Names each cluster using contrastive KeyBERT semantic scoring against the cluster centroid.
    - Respects user-named topics and locked topic assignments.
    """
    ids, mat = load_chat_vectors(con)
    if not ids:
        return 0

    locked = {
        r["id"]: r["topic_id"]
        for r in con.execute("SELECT id, topic_id FROM chats WHERE topic_locked=1 AND topic_id IS NOT NULL")
    }
    if con.in_transaction:
        con.commit()

    # Anisotropy correction + clustering BEFORE acquiring any SQLite write lock!
    # Holding an open UPDATE/DELETE transaction during agglomerative_cluster locks out
    # save_canvas and _writer_loop for tens of seconds.
    mean_vec = mat.mean(axis=0, keepdims=True)
    centered = mat - mean_vec
    centered_norms = np.linalg.norm(centered, axis=1, keepdims=True)
    norm_centered = centered / np.clip(centered_norms, 1e-9, None)

    try:
        from .ram_telemetry import log_ram_event
        log_ram_event("recluster_start", extra={"n_chats": len(ids)})
    except Exception:
        pass
    dist_matrix = (norm_centered @ norm_centered.T).astype(np.float32, copy=False)
    np.subtract(1.0, dist_matrix, out=dist_matrix)
    np.clip(dist_matrix, 0.0, 2.0, out=dist_matrix)
    np.fill_diagonal(dist_matrix, 0.0)

    clusters_raw = agglomerative_cluster(dist_matrix, threshold=threshold, copy=False)
    del dist_matrix
    gc.collect()
    try:
        from .ram_telemetry import log_ram_event
        log_ram_event("recluster_done", extra={"n_chats": len(ids), "n_clusters": len(clusters_raw)})
    except Exception:
        pass
    cluster_members = [[ids[idx] for idx in c] for c in clusters_raw]

    # Now perform the short topic reset inside a brief write phase
    con.execute("UPDATE chats SET topic_id=NULL WHERE topic_locked=0")
    con.execute(
        "DELETE FROM topics WHERE user_named=0 AND id NOT IN (SELECT DISTINCT topic_id FROM chats WHERE topic_id IS NOT NULL)"
    )

    from .text_hygiene import clean_display_snippet, noise_score, sanitize_title

    id_to_pos = {cid: idx for idx, cid in enumerate(ids)}

    # Batch-fetch titles, canvas titles, and leading chunks in 3 bulk queries
    title_by_id = {
        str(r["id"]): sanitize_title(str(r["title"] or ""))
        for r in con.execute("SELECT id, title FROM chats")
    }
    cv_by_chat: dict[str, list[str]] = {}
    for r in con.execute("SELECT chat_id, title FROM canvases WHERE chat_id IS NOT NULL AND title IS NOT NULL"):
        cid = str(r["chat_id"])
        lst = cv_by_chat.setdefault(cid, [])
        if len(lst) < 6:
            ct = sanitize_title(str(r["title"] or ""))
            if ct:
                lst.append(ct)
    from .storage_codec import decompress_text, reconstruct_chunks
    chunks_by_chat: dict[str, list[str]] = {}
    c_rows = con.execute("SELECT id, chat_id, text FROM chunks WHERE idx < 4 ORDER BY chat_id, idx").fetchall()
    decoded_texts: list[tuple[int, str, str]] = []
    empty_cids: list[int] = []
    for r in c_rows:
        cid_int = int(r["id"])
        chat_id_s = str(r["chat_id"])
        dec = decompress_text(r["text"])
        if dec:
            decoded_texts.append((cid_int, chat_id_s, dec[:600]))
        else:
            decoded_texts.append((cid_int, chat_id_s, ""))
            empty_cids.append(cid_int)
    del c_rows
    recon_map = reconstruct_chunks(con, empty_cids) if empty_cids else {}
    for cid_int, chat_id_s, t_raw in decoded_texts:
        if not t_raw:
            t_raw = (recon_map.get(cid_int) or "")[:600]
        if t_raw and noise_score(t_raw) < 0.55:
            lst = chunks_by_chat.setdefault(chat_id_s, [])
            if len(lst) < 4:
                lst.append(t_raw)
    del decoded_texts, recon_map, empty_cids

    # Extract candidate keyphrases for multi-member clusters (skip singletons when >=25 chats)
    skip_singletons = len(ids) >= 25
    cluster_cands: list[dict[str, int] | None] = []
    doc_freq = Counter()
    for mems in cluster_members:
        if skip_singletons and len(mems) == 1 and mems[0] not in locked:
            cluster_cands.append(None)
            continue
        txts = []
        for mid in mems:
            t_clean = title_by_id.get(mid, "")
            if t_clean:
                txts.extend([t_clean, t_clean, t_clean])
            for cv_t in cv_by_chat.get(mid, ()):
                txts.extend([cv_t, cv_t, cv_t])
            for raw_c in chunks_by_chat.get(mid, ()):
                cleaned = clean_display_snippet(raw_c)
                if len(cleaned) >= 20:
                    txts.append(cleaned)
        cands = _extract_candidates(txts)
        cands = {k: v for k, v in cands.items() if v >= 2}
        cluster_cands.append(cands)
        for k in cands:
            doc_freq[k] += 1

    num_clusters = sum(1 for c in cluster_cands if c is not None)

    # Rank candidate phrases per cluster & collect unique phrases for single batched ONNX embedding call
    cluster_plan: list[tuple[list[str], int | None, list[str], np.ndarray | None]] = []
    unique_phrases: set[str] = set()
    for mems, cands in zip(cluster_members, cluster_cands):
        if cands is None:
            continue
        locked_topics = [locked[m] for m in mems if m in locked]
        if locked_topics and len(locked_topics) == len(mems) and len(set(locked_topics)) == 1:
            cluster_plan.append((mems, locked_topics[0], [], None))
            continue
        c_vec = mat[[id_to_pos[m] for m in mems]].mean(axis=0)
        c_norm = float(np.linalg.norm(c_vec))
        if c_norm > 0:
            c_vec = c_vec / c_norm
        valid = [k for k in cands if doc_freq[k] <= max(num_clusters * 0.30, 2)]
        if not valid:
            valid = list(cands.keys())[:10]
        else:
            valid = sorted(
                valid,
                key=lambda k: (cands[k] / (1.0 + doc_freq[k])) * (1.25 if " " in k else 1.0),
                reverse=True,
            )[:10]
        unique_phrases.update(valid)
        cluster_plan.append((mems, None, valid, c_vec))

    phrase_vec_map: dict[str, np.ndarray] = {}
    if unique_phrases:
        try:
            phrase_list = sorted(unique_phrases)
            phrase_embs = embed_texts(phrase_list)
            if phrase_embs is not None and len(phrase_embs) == len(phrase_list):
                for phr, vec in zip(phrase_list, phrase_embs):
                    phrase_vec_map[phr] = vec
        except Exception:
            phrase_vec_map = {}

    created_topics = 0
    for mems, existing_tid, valid, c_vec in cluster_plan:
        if existing_tid is not None:
            target_topic_id = existing_tid
        else:
            if (
                valid
                and c_vec is not None
                and all(p in phrase_vec_map for p in valid)
                and phrase_vec_map[valid[0]].shape == c_vec.shape
            ):
                embs = np.vstack([phrase_vec_map[p] for p in valid])
                sims = embs @ c_vec
                chosen = _select_diverse_phrases(valid, sims, k=3)
                topic_name = sanitize_topic_label(" / ".join(chosen)) or "misc"
            elif valid:
                fallback_scores = np.arange(len(valid), 0, -1, dtype=np.float32)
                chosen = _select_diverse_phrases(valid, fallback_scores, k=3)
                topic_name = sanitize_topic_label(" / ".join(chosen)) or "misc"
            else:
                raw_title = (title_by_id.get(mems[0], "") or "misc")[:40]
                topic_name = sanitize_topic_label(raw_title) or "misc"

            cur = con.execute("INSERT INTO topics(name, user_named) VALUES(?,0)", (topic_name,))
            target_topic_id = cur.lastrowid
            created_topics += 1

        for m in mems:
            if m not in locked:
                con.execute("UPDATE chats SET topic_id=? WHERE id=?", (target_topic_id, m))

    con.commit()
    return created_topics or num_clusters


def _label_tree_nodes(con, tree, ids, mat):
    """Label depth-1/2/3 nodes in Expanding777Tree using contrastive phrases and optional KeyBERT."""
    from .text_hygiene import clean_display_snippet, noise_score, sanitize_title

    id_to_pos = {cid: idx for idx, cid in enumerate(ids)}

    title_by_id = {
        str(r["id"]): sanitize_title(str(r["title"] or ""))
        for r in con.execute("SELECT id, title FROM chats").fetchall()
    }
    cv_by_chat: dict[str, list[str]] = {}
    try:
        for r in con.execute("SELECT chat_id, title FROM canvases WHERE chat_id IS NOT NULL AND title IS NOT NULL").fetchall():
            cid = str(r["chat_id"])
            lst = cv_by_chat.setdefault(cid, [])
            if len(lst) < 6:
                ct = sanitize_title(str(r["title"] or ""))
                if ct:
                    lst.append(ct)
    except Exception:
        pass

    chunks_by_chat: dict[str, list[str]] = {}
    try:
        from .storage_codec import decompress_text, reconstruct_chunks
        t_c_rows = con.execute("SELECT id, chat_id, text FROM chunks WHERE idx < 4 ORDER BY chat_id, idx").fetchall()
        empty_t_cids = [int(r["id"]) for r in t_c_rows if not decompress_text(r["text"])]
        t_recon = reconstruct_chunks(con, empty_t_cids) if empty_t_cids else {}
        for r in t_c_rows:
            cid = str(r["chat_id"])
            t_raw = decompress_text(r["text"]) or t_recon.get(int(r["id"]), "")
            if t_raw and noise_score(t_raw) < 0.55:
                lst = chunks_by_chat.setdefault(cid, [])
                if len(lst) < 4:
                    lst.append(t_raw)
    except Exception:
        pass

    if "root" in tree.nodes:
        tree.nodes["root"].label = "All Topics"

    # Label each depth independently so contrastive doc_freq compares sibling-level clusters
    for depth in (1, 2, 3):
        level_nodes = [n for n in tree.nodes.values() if n.depth == depth]
        if not level_nodes:
            continue

        node_members: dict[str, list[str]] = {}
        node_cands: dict[str, dict[str, int]] = {}
        doc_freq = Counter()

        for node in level_nodes:
            mems = tree._collect_subtree_items(node.node_id)
            node_members[node.node_id] = mems
            txts: list[str] = []
            for mid in mems:
                t_clean = title_by_id.get(mid, "")
                if t_clean:
                    txts.extend([t_clean, t_clean, t_clean])
                for cv_t in cv_by_chat.get(mid, ()):
                    txts.extend([cv_t, cv_t, cv_t])
                for raw_c in chunks_by_chat.get(mid, ()):
                    cleaned = clean_display_snippet(raw_c)
                    if len(cleaned) >= 20:
                        txts.append(cleaned)
            cands = _extract_candidates(txts)
            min_cnt = 2 if len(mems) >= 2 else 1
            filtered = {k: v for k, v in cands.items() if v >= min_cnt} or dict(cands)
            node_cands[node.node_id] = filtered
            for k in filtered:
                doc_freq[k] += 1

        num_level = len(level_nodes)
        plan: list[tuple[str, list[str], list[float], np.ndarray | None]] = []
        unique_phrases: set[str] = set()
        for node in level_nodes:
            nid = node.node_id
            mems = node_members[nid]
            cands = node_cands[nid]
            valid = [k for k in cands if doc_freq[k] <= max(num_level * 0.45, 2)]
            if not valid:
                valid = list(cands.keys())[:10]
            scored = sorted(
                valid,
                key=lambda k: (cands[k] / (1.0 + doc_freq[k])) * (1.25 if " " in k else 1.0),
                reverse=True,
            )[:10]
            scores = [
                float((cands[k] / (1.0 + doc_freq[k])) * (1.25 if " " in k else 1.0))
                for k in scored
            ]
            pos = [id_to_pos[m] for m in mems if m in id_to_pos]
            c_vec = None
            if pos:
                cv = mat[pos].mean(axis=0)
                cn = float(np.linalg.norm(cv))
                if cn > 0:
                    c_vec = cv / cn
            unique_phrases.update(scored)
            plan.append((nid, scored, scores, c_vec))

        phrase_vec_map: dict[str, np.ndarray] = {}
        if unique_phrases:
            try:
                phrase_list = sorted(unique_phrases)
                phrase_embs = embed_texts(phrase_list)
                if phrase_embs is not None and len(phrase_embs) == len(phrase_list):
                    for phr, vec in zip(phrase_list, phrase_embs):
                        phrase_vec_map[phr] = vec
            except Exception:
                phrase_vec_map = {}

        max_k = 3 if depth == 1 else 2
        for nid, valid, scores, c_vec in plan:
            node = tree.nodes[nid]
            mems = node_members[nid]
            if valid and c_vec is not None and all(p in phrase_vec_map for p in valid) and phrase_vec_map[valid[0]].shape == c_vec.shape:
                embs = np.vstack([phrase_vec_map[p] for p in valid])
                sims = embs @ c_vec
                chosen = _select_diverse_phrases(valid, sims, k=max_k)
                label = sanitize_topic_label(" / ".join(chosen))
            elif valid:
                chosen = _select_diverse_phrases(valid, np.array(scores, dtype=np.float32), k=max_k)
                label = sanitize_topic_label(" / ".join(chosen))
            else:
                label = ""

            if not label and mems:
                raw_title = (title_by_id.get(mems[0], "") or "")[:40]
                label = sanitize_topic_label(raw_title)
            node.label = label or f"Cluster {nid}"


def build_topic_tree(
    con,
    max_leaf_size: int = 28,
    min_split_size: int = 8,
    max_depth: int = 3,
    stop_intra_cos: float = 0.88,
) -> dict:
    """Build and persist an Expanding777Tree on Mean-Only ABTT chat vectors."""
    from .geo_tree import Expanding777Tree

    ids, mat = load_chat_vectors(con)
    if not ids or mat is None or len(mat) == 0:
        return {"nodes": 0, "chats": 0, "hierarchy": {}}

    # Mean-Only ABTT anisotropy correction
    mean_vec = mat.mean(axis=0, keepdims=True)
    centered = mat - mean_vec
    centered_norms = np.linalg.norm(centered, axis=1, keepdims=True)
    norm_centered = (centered / np.clip(centered_norms, 1e-9, None)).astype(np.float32)

    tree = Expanding777Tree(
        max_leaf_size=max_leaf_size,
        min_split_size=min_split_size,
        max_depth=max_depth,
        stop_intra_cos=stop_intra_cos,
    )
    tree.fit_bulk(
        norm_centered,
        ids,
        max_leaf_size=max_leaf_size,
        min_split_size=min_split_size,
        max_depth=max_depth,
        stop_intra_cos=stop_intra_cos,
    )
    _label_tree_nodes(con, tree, ids, mat)
    tree.save_to_sqlite(con)

    return {
        "nodes": len(tree.nodes),
        "chats": len(ids),
        "hierarchy": tree.get_hierarchy_json(con),
    }


def assign_chat_to_tree(con, chat_id: str, vec: np.ndarray) -> str | None:
    """O(depth) incremental assignment of a single chat vector into the persisted topic tree."""
    from .geo_tree import Expanding777Tree

    tree = Expanding777Tree.load_from_sqlite(con)
    if "root" not in tree.nodes:
        return None

    prev_node_count = len(tree.nodes)
    leaf_id = tree.add_incremental(vec, str(chat_id))
    d1, d2 = tree.get_ancestors(leaf_id)

    if len(tree.nodes) != prev_node_count:
        tree.save_to_sqlite(con)
    else:
        tree.ensure_tables(con)
        cur_id = leaf_id
        seen: set[str] = set()
        while cur_id and cur_id not in seen:
            seen.add(cur_id)
            node = tree.nodes.get(cur_id)
            if not node:
                break
            c_blob = node.center.astype(np.float32).tobytes() if node.center is not None else b""
            cp_blob = (
                node.child_protos.astype(np.float32).tobytes()
                if (node.child_ids and node.child_protos is not None and node.child_protos.size > 0)
                else b""
            )
            con.execute(
                """
                UPDATE topic_tree_nodes
                SET item_count = ?, is_leaf = ?, center_blob = ?, child_protos_blob = ?
                WHERE node_id = ?
                """,
                (int(node.item_count), 1 if node.is_leaf else 0, c_blob, cp_blob, node.node_id),
            )
            cur_id = node.parent_id
        con.execute(
            """
            INSERT OR REPLACE INTO topic_tree_membership(chat_id, leaf_node_id, depth1_id, depth2_id)
            VALUES (?, ?, ?, ?)
            """,
            (str(chat_id), str(leaf_id), d1, d2),
        )
        con.commit()

    return leaf_id
