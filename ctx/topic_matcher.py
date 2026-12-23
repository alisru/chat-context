"""Carbon-Resonance Topic Matcher (v2.2) for Chat Context.

Production local CPU/SQLite topic matching engine hardened for v2.2.0:
  - Big-project clipping fixes:
      * Score-ranked Stage-1 shortlist of 180 candidates (replacing arbitrary set[:65])
      * Global corpus DF for BM25F (replacing shortlist max_df_ratio=0.42 deletion)
      * Mean-Only ABTT (pc_weight=0.0) so 20-40 chat projects never erase their own axis
      * Guard-Band OS-CFAR (G=45, background outside guard band) preserving Solo FP = 0
  - Hygiene & tokenization fixes:
      * Runs clean_hygiene_text / strip_chunk_framing / strip_ui_chrome before tokenization
      * Expands contractions before splitting (zero 've'/'ll'/'re'/'folderi ve' leaks)
      * Extracts bigrams BEFORE stopword stripping
      * Soft-damps workflow/version tokens ('2.1', 'research', 'agents', 'ten') and openers
"""
from __future__ import annotations

import math
from functools import lru_cache
import re
import threading
from collections import Counter, defaultdict
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

import numpy as np

from .search_engine import clean_hygiene_text, token_damp_weight
from .text_hygiene import strip_chunk_framing, strip_ui_chrome

try:
    from .storage_codec import decompress_text as _decompress_text, reconstruct_chunks as _reconstruct_chunks
except Exception:  # pragma: no cover
    def _decompress_text(val: Any) -> str:
        if val is None:
            return ""
        if isinstance(val, (bytes, bytearray, memoryview)):
            return bytes(val).decode("utf-8", errors="replace")
        return str(val)

    def _reconstruct_chunks(con: Any, chunk_ids: Sequence[int]) -> Dict[int, str]:
        return {}

_URL_RE = re.compile(r"https?://\S+", flags=re.IGNORECASE)
_TOKEN_RE = re.compile(r"[a-z0-9]+(?:[._-][a-z0-9]+)*")
_CLAUSE_SPLIT_RE = re.compile(r"[,.;:!?()\[\]{}\n]+")
_WORD_RE = re.compile(r"[a-z0-9]+")

STOPWORDS: frozenset[str] = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "been", "being", "but", "by",
    "can", "cant", "could", "did", "do", "does", "dont", "for", "from", "get",
    "got", "had", "has", "have", "here", "how", "i", "if", "in", "into", "is",
    "isnt", "it", "its", "just", "let", "lets", "like", "make", "may", "me",
    "more", "my", "no", "not", "of", "oh", "ok", "okay", "on", "or", "our",
    "out", "please", "re", "right", "say", "see", "should", "so", "some",
    "such", "talk", "than", "that", "the", "their", "them", "then", "there",
    "these", "they", "this", "to", "too", "up", "us", "use", "used", "using",
    "ve", "ll", "very", "was", "we", "were", "what", "when", "where", "which",
    "while", "who", "why", "will", "with", "would", "you", "your", "about",
    "after", "all", "also", "any", "because", "before", "between", "both",
    "each", "even", "first", "keep", "need", "new", "now", "only", "other",
    "over", "same", "still", "through", "two", "under", "way", "well",
    "without", "work", "wonder", "mean", "means", "really", "actually",
    "instead", "another", "around", "back", "much", "many", "most", "good",
    "best", "fix", "fixing", "add", "change", "give", "giving", "asked",
    "sounds", "stupid", "reference", "briefly", "everyday", "wait", "check",
    "ensure", "want", "going", "getting", "across", "against",
})

# Domain-agnostic meta-buzzwords & AI platform chrome (softly downweighted)
META_BUZZWORDS: frozenset[str] = frozenset({
    "spec", "architecture", "plan", "planning", "guide", "notes", "summary",
    "overview", "comparison", "comparing", "analysis", "strategy", "development",
    "optimization", "audit", "auditing", "review", "update", "report", "draft",
    "bugs", "panel", "system", "model", "view", "framework", "approach", "issue",
    "issues", "setup", "config", "plain", "english", "pipeline", "command",
    "matrix", "canvas", "invariant", "renderer", "layout", "flow", "app",
    "tool", "tools", "project", "projects", "data", "page", "pages",
    "gemini", "claude", "chatgpt",
})

_BM25F_FIELD_WEIGHTS = {"title": 2.4, "meta": 3.5, "messages": 1.0}
_BM25F_FIELD_B = {"title": 0.5, "meta": 0.4, "messages": 0.75}
_BM25F_QUERY_WEIGHTS = {"title": 2.2, "meta": 3.4, "messages": 1.0}

from concurrent.futures import ThreadPoolExecutor as _TmEmbedPool
_TM_EMBED_POOL = _TmEmbedPool(max_workers=1)
_ABTT_CACHE_LOCK = threading.Lock()
_VALID_EMB_LENGTHS = (388, 386, 1536, 768, 384)


def _decode_emb_blob(blob: Optional[bytes]) -> Optional[np.ndarray]:
    """Decode float32/float16/int8/scaled-int8 embedding blobs safely."""
    if not blob:
        return None
    nbytes = len(blob)
    if nbytes not in _VALID_EMB_LENGTHS:
        return None
    try:
        from .storage_codec import decode_emb_blob as _codec_decode  # type: ignore
        vec = _codec_decode(blob)
        if vec is not None:
            return np.asarray(vec, dtype=np.float32)
    except Exception:
        pass
    if nbytes == 1536:
        return np.frombuffer(blob, dtype=np.float32).copy()
    if nbytes == 768:
        return np.frombuffer(blob, dtype=np.float16).astype(np.float32)
    if nbytes == 384:
        return np.frombuffer(blob, dtype=np.int8).astype(np.float32) / 127.0
    if nbytes == 386:
        scale = float(np.frombuffer(blob, dtype="<f2", count=1, offset=0)[0])
        q = np.frombuffer(blob, dtype=np.int8, count=384, offset=2)
        return q.astype(np.float32) * np.float32(scale)
    if nbytes == 388:
        scale = float(np.frombuffer(blob, dtype="<f4", count=1, offset=0)[0])
        q = np.frombuffer(blob, dtype=np.int8, count=384, offset=4)
        return q.astype(np.float32) * np.float32(scale)
    return None


_ABTT_CACHE: Dict[str, Any] = {
    "db_key": None,
    "rev": None,
    "ids": [],
    "abtt": None,
    "mu": None,
    "pc1": None,
    "global_df": None,
    "global_n": 0,
}


def _db_cache_key(con: Any) -> Optional[str]:
    try:
        row = con.execute("PRAGMA database_list").fetchone()
        if row and len(row) >= 3 and row[2]:
            return str(row[2])
    except Exception:
        pass
    return None


def _get(chat: Any, key: str, default: Any = None) -> Any:
    if isinstance(chat, dict):
        return chat.get(key, default)
    return getattr(chat, key, default)


def _clean_text(text: str) -> str:
    if not text:
        return ""
    s = _URL_RE.sub(" ", str(text))
    # clean_hygiene_text already strips chunk framing & UI chrome once
    s = clean_hygiene_text(s, strip_openers=True)
    return s.lower()


def _tokenize_unigrams_clean(cleaned: str) -> List[str]:
    raw = _TOKEN_RE.findall(cleaned)
    tokens: List[str] = []
    for tok in raw:
        tok = tok.strip("._-")
        if len(tok) < 2 or tok.isdigit():
            continue
        if "." in tok or "_" in tok or "-" in tok:
            if tok not in STOPWORDS:
                tokens.append(tok)
            for p in re.split(r"[._-]+", tok):
                if len(p) >= 2 and not p.isdigit() and p not in STOPWORDS:
                    tokens.append(p)
        elif tok not in STOPWORDS:
            tokens.append(tok)
    return tokens


def _tokenize_unigrams(text: str) -> List[str]:
    return _tokenize_unigrams_clean(_clean_text(text))


def _extract_bigrams_clean(cleaned: str) -> List[str]:
    """Extract adjacent 2-word bigrams BEFORE stopword stripping (with contractions already expanded)."""
    bigrams: List[str] = []
    for seg in _CLAUSE_SPLIT_RE.split(cleaned):
        raw_words = _WORD_RE.findall(seg)
        for a, b in zip(raw_words, raw_words[1:]):
            if len(a) < 2 or len(b) < 2 or a.isdigit() or b.isdigit():
                continue
            if a in STOPWORDS or b in STOPWORDS:
                continue
            if a != b and not (a in META_BUZZWORDS and b in META_BUZZWORDS):
                bigrams.append(f"{a} {b}")
    return bigrams


def _extract_bigrams(text: str) -> List[str]:
    return _extract_bigrams_clean(_clean_text(text))


@lru_cache(maxsize=16384)
def _term_specificity_weight(term: str) -> float:
    if term.startswith("__bi__"):
        parts = term[6:].split(" ")
        if any(p in META_BUZZWORDS for p in parts):
            return 0.40
        min_d = min((token_damp_weight(p) for p in parts), default=1.0)
        return 0.40 if min_d < 1.0 else 1.0
    base = 0.15 if term in META_BUZZWORDS else 1.0
    return min(base, token_damp_weight(term))


def _parse_chat_once(chat: Any, msg_decay: float = 0.65) -> Dict[str, Any]:
    title = _get(chat, "title", "") or ""
    canvases = _get(chat, "canvases", []) or []
    entities = _get(chat, "entities", []) or []
    messages = _get(chat, "messages", []) or []

    t_clean = _clean_text(title)
    t_unis = _tokenize_unigrams_clean(t_clean)
    t_bis = _extract_bigrams_clean(t_clean)

    cv_unis_all: List[str] = []
    cv_bis_all: List[str] = []
    for cv in canvases:
        cv_clean = _clean_text(cv)
        cv_unis_all.extend(_tokenize_unigrams_clean(cv_clean))
        cv_bis_all.extend(_extract_bigrams_clean(cv_clean))

    ent_parsed: List[Tuple[str, List[str], List[str]]] = []
    for ent in entities:
        norm_ent = " ".join(_clean_text(ent).split())
        if not norm_ent or norm_ent in STOPWORDS:
            continue
        e_unis = _tokenize_unigrams_clean(norm_ent)
        if not e_unis:
            continue
        e_bis = _extract_bigrams_clean(norm_ent)
        ent_parsed.append((norm_ent, e_unis, e_bis))

    msg_unis_list: List[List[str]] = []
    msg_bis_list: List[List[str]] = []
    for msg in messages:
        m_clean = _clean_text(msg)
        msg_unis_list.append(_tokenize_unigrams_clean(m_clean))
        msg_bis_list.append(_extract_bigrams_clean(m_clean))

    f_title: Counter = Counter()
    for t in t_unis:
        f_title[t] += 1.0
    for bg in t_bis:
        f_title[f"__bi__{bg}"] += 1.0

    f_meta: Counter = Counter()
    for t in cv_unis_all:
        f_meta[t] += 1.0
    for bg in cv_bis_all:
        f_meta[f"__bi__{bg}"] += 1.0
    for _, e_unis, e_bis in ent_parsed:
        for t in e_unis:
            f_meta[t] += 1.0
        for bg in e_bis:
            f_meta[f"__bi__{bg}"] += 1.25

    f_msg: Counter = Counter()
    for idx, (u_list, b_list) in enumerate(zip(msg_unis_list, msg_bis_list)):
        pos_w = max(0.10, math.exp(-msg_decay * idx))
        for t in u_list:
            f_msg[t] += pos_w
        for bg in b_list:
            f_msg[f"__bi__{bg}"] += pos_w

    return {
        "id": str(_get(chat, "id", "")),
        "fields": {"title": f_title, "meta": f_meta, "messages": f_msg},
        "anchor_toks": set(t_unis) | set(cv_unis_all),
        "t_unis": t_unis,
        "t_bis": t_bis,
        "cv_unis": cv_unis_all,
        "cv_bis": cv_bis_all,
        "ent_parsed": ent_parsed,
        "msg_unis": msg_unis_list,
        "msg_bis": msg_bis_list,
    }


def _compute_clonal_anergy(
    parsed_chats: Sequence[Dict[str, Any]],
    centroids: Optional[np.ndarray],
) -> Dict[str, float]:
    """Adaptive Immune Clonal Anergy for df >= 3 terms."""
    n = len(parsed_chats)
    term_docs: Dict[str, List[int]] = defaultdict(list)
    doc_terms: List[Set[str]] = []
    for i, p in enumerate(parsed_chats):
        s: Set[str] = set()
        for fname in ("title", "meta", "messages"):
            s.update(p["fields"][fname].keys())
        doc_terms.append(s)
        for t in s:
            term_docs[t].append(i)

    emb_sim = (centroids @ centroids.T) if (centroids is not None and len(centroids) == n) else None
    doc_lens = [len(s) for s in doc_terms]
    pair_inter_cache: Dict[Tuple[int, int], int] = {}
    anergy: Dict[str, float] = {}
    max_df_anergy = max(14, int(0.55 * n))

    for term, docs in term_docs.items():
        df = len(docs)
        if df < 3 or df > max_df_anergy:
            continue
        sample = docs[:8]
        m = len(sample)
        coh_sum = 0.0
        n_pairs = 0
        for a_i in range(m):
            i = sample[a_i]
            li = doc_lens[i]
            di = doc_terms[i]
            for b_i in range(a_i + 1, m):
                j = sample[b_i]
                pk = (i, j) if i < j else (j, i)
                inter = pair_inter_cache.get(pk)
                if inter is None:
                    dj = doc_terms[j]
                    inter = len(di & dj) if li <= doc_lens[j] else len(dj & di)
                    pair_inter_cache[pk] = inter
                # Exact Jaccard of (doc_terms[i] - {term}) and (doc_terms[j] - {term}) without copying sets!
                inter_ex = inter - 1 if inter > 0 else 0
                union_ex = (li + doc_lens[j] - inter) - 1
                jacc = (inter_ex / union_ex) if union_ex > 0 else 0.0
                e_s = max(0.0, float(emb_sim[i, j])) if emb_sim is not None else 0.0
                coh_sum += 0.65 * (1.0 if jacc >= 0.2 else jacc * 5.0) + 0.35 * e_s
                n_pairs += 1
        mean_coh = (coh_sum / n_pairs) if n_pairs else 0.5
        val = 0.45 + 0.85 * (1.0 if mean_coh * 1.8 >= 1.0 else mean_coh * 1.8)
        anergy[term] = 1.10 if val > 1.10 else (0.45 if val < 0.45 else val)
    return anergy


class BM25FIndex:
    """Fast 3-field BM25F index using global corpus DF stats (zero shortlist big-project deletion)."""

    def __init__(
        self,
        parsed_chats: Sequence[Dict[str, Any]],
        anergy: Optional[Dict[str, float]] = None,
        k1: float = 1.2,
        bigram_boost: float = 2.4,
        max_df_ratio: float = 0.65,
        global_df: Optional[Dict[str, int]] = None,
        global_n: Optional[int] = None,
    ) -> None:
        self.n = len(parsed_chats)
        self.ids = [p["id"] for p in parsed_chats]
        self.id_to_idx = {cid: i for i, cid in enumerate(self.ids)}
        doc_fields = [p["fields"] for p in parsed_chats]
        anergy = anergy or {}

        avgdl: Dict[str, float] = {}
        for fname in ("title", "meta", "messages"):
            lens = [sum(df_c[fname].values()) for df_c in doc_fields if df_c[fname]]
            avgdl[fname] = float(np.mean(lens)) if lens else 1.0

        local_df: Counter = Counter()
        for df_c in doc_fields:
            seen: Set[str] = set()
            for fname in ("title", "meta", "messages"):
                seen.update(df_c[fname].keys())
            for term in seen:
                local_df[term] += 1

        use_global = bool(global_df) and (global_n is not None and global_n >= self.n)
        eff_n = int(global_n) if use_global and global_n is not None else self.n

        term_weight: Dict[str, float] = {}
        for term, local_freq in local_df.items():
            if use_global and global_df is not None:
                freq = min(eff_n, max(local_freq, int(global_df.get(term, local_freq))))
            else:
                freq = min(eff_n, local_freq)
            # Only drop truly corpus-wide ubiquitous noise (> max_df_ratio of global corpus)
            if not term.startswith("__bi__") and (freq / max(1, eff_n)) > max_df_ratio:
                continue
            idf = math.log(1.0 + max(0.0, eff_n - freq + 0.5) / (freq + 0.5))
            spec = _term_specificity_weight(term) * anergy.get(term, 1.0)
            boost = bigram_boost if term.startswith("__bi__") else 1.0
            term_weight[term] = idf * spec * boost

        self.doc_sat: List[Dict[str, float]] = []
        self.q_weights: List[Dict[str, float]] = []

        for df_c in doc_fields:
            field_norms = {
                f: (1.0 - _BM25F_FIELD_B[f])
                + _BM25F_FIELD_B[f] * (sum(df_c[f].values()) / max(1.0, avgdl[f]))
                for f in ("title", "meta", "messages")
            }
            all_terms = set(df_c["title"]) | set(df_c["meta"]) | set(df_c["messages"])
            sat: Dict[str, float] = {}
            qw: Dict[str, float] = {}
            for term in all_terms:
                tw = term_weight.get(term)
                if tw is None:
                    continue
                pseudo_tf = 0.0
                q_contrib = 0.0
                for f in ("title", "meta", "messages"):
                    tf = df_c[f].get(term, 0.0)
                    if tf > 0.0:
                        pseudo_tf += _BM25F_FIELD_WEIGHTS[f] * (tf / field_norms[f])
                        q_contrib += _BM25F_QUERY_WEIGHTS[f] * (1.0 + math.log1p(tf))
                if pseudo_tf > 0.0:
                    sat[term] = tw * (pseudo_tf / (k1 + pseudo_tf))
                    qw[term] = q_contrib
            self.doc_sat.append(sat)
            self.q_weights.append(qw)

    def score_pair(self, i: int, j: int) -> float:
        if i == j:
            return 0.0
        qwi = self.q_weights[i]
        sat_j = self.doc_sat[j]
        if not qwi or not sat_j:
            return 0.0
        if len(qwi) <= len(sat_j):
            return sum(w * sat_j[t] for t, w in qwi.items() if t in sat_j)
        return sum(qwi[t] * w for t, w in sat_j.items() if t in qwi)

    def top_shared_terms(self, i: int, j: int, limit: int = 6) -> List[str]:
        qwi = self.q_weights[i]
        sat_j = self.doc_sat[j]
        if not qwi or not sat_j:
            return []
        ov = set(qwi) & set(sat_j)
        if not ov:
            return []
        ranked = sorted(((qwi[t] * sat_j[t], t) for t in ov), reverse=True)
        out: List[str] = []
        seen_clean: Set[str] = set()
        for _, t in ranked:
            clean = t[6:] if t.startswith("__bi__") else t
            if clean in seen_clean:
                continue
            seen_clean.add(clean)
            out.append(clean)
            if len(out) >= limit:
                break
        return out

    def score_row(self, i: int) -> np.ndarray:
        out = np.zeros(self.n, dtype=np.float64)
        for j in range(self.n):
            if j != i:
                out[j] = self.score_pair(i, j)
        return out

    def sym_pair(self, i: int, j: int) -> float:
        return 0.5 * (self.score_pair(i, j) + self.score_pair(j, i))

    def sym_matrix(self) -> np.ndarray:
        """Vectorized BLAS computation of the full (n, n) symmetric BM25F matrix."""
        if self.n <= 1:
            return np.zeros((self.n, self.n), dtype=np.float64)
        # Only terms appearing in >= 2 chats can contribute to off-diagonal (i != j) scores
        df_cnt: Counter = Counter()
        for sat in self.doc_sat:
            for t in sat:
                df_cnt[t] += 1
        shared_terms = [t for t, c in df_cnt.items() if c >= 2]
        if not shared_terms:
            return np.zeros((self.n, self.n), dtype=np.float64)
        t_idx = {t: k for k, t in enumerate(shared_terms)}
        v = len(shared_terms)
        Q = np.zeros((self.n, v), dtype=np.float32)
        S = np.zeros((self.n, v), dtype=np.float32)
        for i in range(self.n):
            qwi = self.q_weights[i]
            sati = self.doc_sat[i]
            for t, val in sati.items():
                k = t_idx.get(t)
                if k is not None:
                    S[i, k] = val
                    Q[i, k] = qwi.get(t, 0.0)
        M = (Q @ S.T).astype(np.float64)
        sym = 0.5 * (M + M.T)
        np.fill_diagonal(sym, 0.0)
        return sym


def _l2_normalize_rows(mat: np.ndarray, eps: float = 1e-12) -> np.ndarray:
    if mat.size and not np.all(np.isfinite(mat)):
        mat = np.where(np.isfinite(mat), mat, 0.0)
    norms = np.linalg.norm(mat, axis=1, keepdims=True)
    safe_norms = np.where(np.isfinite(norms) & (norms > eps), norms, 1.0)
    return np.where(np.isfinite(norms) & (norms > eps), mat / safe_norms, 0.0)


def _anchor_medoid_weights(
    parsed: Dict[str, Any],
    mat: np.ndarray,
    pos_decay: float = 0.75,
    anchor_boost: float = 1.6,
    trim_threshold: float = 0.12,
    trim_floor: float = 0.05,
    medoid_gamma: float = 1.4,
) -> np.ndarray:
    m = mat.shape[0]
    if m <= 1:
        return np.ones(m, dtype=np.float64)

    idx = np.arange(m, dtype=np.float64)
    w_pos = np.exp(-pos_decay * idx)

    anchor_toks = parsed["anchor_toks"]
    msg_unis = parsed["msg_unis"]
    w_anc = np.ones(m, dtype=np.float64)
    if anchor_toks and msg_unis:
        for i in range(min(m, len(msg_unis))):
            mt = set(msg_unis[i])
            if mt:
                overlap = len(mt & anchor_toks) / math.sqrt(len(mt) * len(anchor_toks))
                w_anc[i] = 1.0 + anchor_boost * overlap

    w = w_pos * w_anc
    w /= max(float(np.sum(w)), 1e-12)

    sim_int = mat @ mat.T
    medoid_idx = int(np.argmax(w))
    s_med = sim_int[:, medoid_idx]
    w_med = np.where(
        s_med >= trim_threshold,
        np.power(np.clip(s_med, 0.0, 1.0), medoid_gamma),
        trim_floor,
    )
    w = w * w_med
    total = float(np.sum(w))
    return (w / total) if total > 1e-12 else (w_pos / float(np.sum(w_pos)))


def score_dense_abtt_chamfer_csls(
    parsed_chats: Sequence[Dict[str, Any]],
    embs: Optional[Dict[str, Sequence[np.ndarray]]],
    abtt_d: int = 0,
    pc_weight: float = 0.0,
    global_mean: Optional[np.ndarray] = None,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Message-Level Mean-Only ABTT (pc_weight=0.0) + Anchor-Weighted Medoid Chamfer + Large-k CSLS.

    Explicitly avoids subtracting shortlist PC1 so 20-40 chat projects never erase their own semantic axis.
    """
    n = len(parsed_chats)
    if not embs:
        return np.zeros((n, n)), np.zeros((n, n)), np.zeros((n, 1))

    all_rows: List[np.ndarray] = []
    slices: List[Optional[Tuple[int, int]]] = []
    cursor = 0
    dim = 0
    for p in parsed_chats:
        raw_e = embs.get(p["id"])
        if raw_e is not None and len(raw_e) > 0:
            m = np.asarray(raw_e, dtype=np.float64)
            if m.ndim == 1:
                m = m[None, :]
            if m.ndim == 2 and m.shape[0] > 0 and m.shape[1] > 0:
                if dim == 0:
                    dim = m.shape[1]
                if m.shape[1] == dim:
                    finite_mask = np.all(np.isfinite(m), axis=1)
                    if np.any(finite_mask):
                        m = m[finite_mask]
                        all_rows.append(m)
                        slices.append((cursor, cursor + m.shape[0]))
                        cursor += m.shape[0]
                        continue
        slices.append(None)

    if not all_rows or dim == 0:
        return np.zeros((n, n)), np.zeros((n, n)), np.zeros((n, 1))

    X = np.vstack(all_rows)
    if global_mean is not None and global_mean.shape[0] == dim and np.all(np.isfinite(global_mean)):
        mu = global_mean.astype(np.float64)[None, :]
    else:
        mu = np.mean(X, axis=0, keepdims=True)
    Xc = X - mu
    if abtt_d > 0 and pc_weight > 0.0 and Xc.shape[0] > abtt_d + 1:
        _, _, vt = np.linalg.svd(Xc, full_matrices=False)
        top_pcs = vt[:abtt_d]
        Xc = Xc - float(pc_weight) * ((Xc @ top_pcs.T) @ top_pcs)
    X_norm = _l2_normalize_rows(Xc)

    chunk_weights: List[Optional[np.ndarray]] = []
    centroids = np.zeros((n, dim), dtype=np.float64)
    for i, sl in enumerate(slices):
        if sl is None:
            chunk_weights.append(None)
            continue
        s, e = sl
        cm = X_norm[s:e]
        w = _anchor_medoid_weights(parsed_chats[i], cm)
        chunk_weights.append(w)
        cent = w @ cm
        cn = float(np.linalg.norm(cent))
        centroids[i] = cent / cn if cn > 1e-12 else cent

    # Fast path: use BLAS centroid similarity for background CSLS + exact Chamfer for query row (q_idx=0)
    # For small n <= 32, compute full exact pairwise Chamfer; for larger n, exact row 0 + centroid background (~100x faster)
    chamfer = centroids @ centroids.T
    np.fill_diagonal(chamfer, 1.0)
    if slices[0] is not None:
        core_masks = [
            (w >= (0.25 * float(np.max(w)))) if (w is not None and len(w) > 0) else None
            for w in chunk_weights
        ]
        if n <= 32:
            full_sim = X_norm @ X_norm.T
            for i in range(n):
                if slices[i] is None:
                    continue
                si, ei = slices[i]
                wi = chunk_weights[i]
                ci_mask = core_masks[i]
                for j in range(i + 1, n):
                    if slices[j] is None:
                        continue
                    sj, ej = slices[j]
                    wj = chunk_weights[j]
                    cj_mask = core_masks[j]
                    sub = full_sim[si:ei, sj:ej]
                    s_ij = float(np.dot(wi, np.max(sub[:, cj_mask], axis=1)))
                    s_ji = float(np.dot(wj, np.max(sub[ci_mask, :], axis=0)))
                    val = 0.5 * (s_ij + s_ji)
                    chamfer[i, j] = val
                    chamfer[j, i] = val
        else:
            s0, e0 = slices[0]
            w0 = chunk_weights[0]
            c0_mask = core_masks[0]
            q_sim = X_norm[s0:e0] @ X_norm.T
            for j in range(1, n):
                if slices[j] is None:
                    continue
                sj, ej = slices[j]
                wj = chunk_weights[j]
                cj_mask = core_masks[j]
                sub = q_sim[:, sj:ej]
                s_ij = float(np.dot(w0, np.max(sub[:, cj_mask], axis=1)))
                s_ji = float(np.dot(wj, np.max(sub[c0_mask, :], axis=0)))
                val = 0.5 * (s_ij + s_ji)
                chamfer[0, j] = val
                chamfer[j, 0] = val

    if n <= 1:
        return np.zeros((n, n)), chamfer, centroids
    k_eff = min(n - 1, max(5, min(10, max(1, (n - 1) // 2))))
    c_no_self = chamfer.copy()
    np.fill_diagonal(c_no_self, -np.inf)
    r_k = np.mean(np.partition(c_no_self, -k_eff, axis=1)[:, -k_eff:], axis=1)
    csls = 2.0 * chamfer - r_k[:, None] - r_k[None, :]
    np.fill_diagonal(csls, 0.0)

    dense_blend = 0.55 * chamfer + 0.45 * csls
    np.fill_diagonal(dense_blend, 0.0)
    return dense_blend, chamfer, centroids


class ThresholdedBipartiteGraph:
    """Fast Chat-Entity bipartite graph with project-scale hub damping."""

    def __init__(
        self,
        parsed_chats: Sequence[Dict[str, Any]],
        anergy: Optional[Dict[str, float]] = None,
        hub_threshold: Optional[float] = None,
        hub_gamma: float = 0.75,
    ) -> None:
        self.n_chats = len(parsed_chats)
        anergy = anergy or {}
        if hub_threshold is None:
            hub_threshold = max(5.0, 0.30 * self.n_chats)

        raw_terms: List[Dict[str, float]] = []
        all_explicit: Set[str] = set()

        for p in parsed_chats:
            tw: Dict[str, float] = defaultdict(float)
            for norm_ent, parts, _ in p["ent_parsed"]:
                if all(tok in META_BUZZWORDS for tok in parts):
                    continue
                spec = 0.30 if any(tok in META_BUZZWORDS for tok in parts) else 1.0
                all_explicit.add(norm_ent)
                if len(parts) >= 2:
                    tw[norm_ent] += 4.5 * spec
                    for tok in parts:
                        tw[tok] += 0.9 * _term_specificity_weight(tok)
                else:
                    tw[parts[0]] += 3.0 * _term_specificity_weight(parts[0])

            for u in p["cv_unis"]:
                tw[u] += 2.2 * _term_specificity_weight(u) * anergy.get(u, 1.0)
            for b in p["cv_bis"]:
                tw[b] += 3.2 * _term_specificity_weight(f"__bi__{b}") * anergy.get(f"__bi__{b}", 1.0)
            for u in p["t_unis"]:
                tw[u] += 1.6 * _term_specificity_weight(u) * anergy.get(u, 1.0)
            for b in p["t_bis"]:
                tw[b] += 2.4 * _term_specificity_weight(f"__bi__{b}") * anergy.get(f"__bi__{b}", 1.0)

            for idx, (unis, bis) in enumerate(zip(p["msg_unis"], p["msg_bis"])):
                pos_w = max(0.12, math.exp(-0.60 * idx))
                u_cnt = Counter(unis)
                b_cnt = Counter(bis)
                for u, cnt in u_cnt.items():
                    tw[u] += 0.85 * pos_w * _term_specificity_weight(u) * anergy.get(u, 1.0) * (1.0 + math.log(cnt))
                for b, cnt in b_cnt.items():
                    tw[b] += 1.45 * pos_w * _term_specificity_weight(f"__bi__{b}") * anergy.get(f"__bi__{b}", 1.0) * (1.0 + math.log(cnt))

            raw_terms.append(dict(tw))

        df: Counter = Counter()
        for tw in raw_terms:
            for term in tw:
                df[term] += 1

        max_df = max(2, int(0.65 * self.n_chats))
        cand_ents = [t for t, freq in df.items() if 2 <= freq <= max_df]
        if len(cand_ents) > 2500:
            q_terms = set(raw_terms[0].keys()) if raw_terms else set()
            tot_w: Dict[str, float] = defaultdict(float)
            for tw in raw_terms:
                for t, val in tw.items():
                    if 2 <= df[t] <= max_df:
                        tot_w[t] += val
            cand_ents.sort(key=lambda t: (1 if t in q_terms else 0, 1 if t in all_explicit else 0, tot_w.get(t, 0.0)), reverse=True)
            cand_ents = cand_ents[:2500]
        self.entities = sorted(cand_ents)
        self.n_entities = len(self.entities)
        ent_to_j = {ent: j for j, ent in enumerate(self.entities)}

        self.W = np.zeros((self.n_chats, self.n_entities), dtype=np.float32)
        ent_df = np.zeros(self.n_entities, dtype=np.float32)
        ent_idf = np.zeros(self.n_entities, dtype=np.float32)

        for j, ent in enumerate(self.entities):
            freq = df[ent]
            ent_df[j] = float(freq)
            base_idf = math.log((self.n_chats + 1.0) / (freq + 1.0)) + 0.5
            if ent in all_explicit and " " in ent:
                base_idf *= 1.45
            elif ent in all_explicit:
                base_idf *= 1.25
            elif " " in ent:
                base_idf *= 1.20
            ent_idf[j] = base_idf

        # Inverted sparse fill: O(nnz) instead of O(n_chats * n_entities)
        for i, tw in enumerate(raw_terms):
            row_w = self.W[i]
            for ent, w in tw.items():
                j = ent_to_j.get(ent)
                if j is not None:
                    row_w[j] = w * ent_idf[j]

        if self.n_entities > 0:
            excess_deg = np.maximum(np.float32(0.0), ent_df - np.float32(hub_threshold))
            hub_damp = np.power(np.float32(1.0) + excess_deg, np.float32(-hub_gamma)).astype(np.float32)
            W_damped = self.W * hub_damp[np.newaxis, :]
            row_sums = W_damped.sum(axis=1, keepdims=True)
            self.P_ce = np.divide(W_damped, row_sums, out=np.zeros_like(W_damped), where=row_sums > 0)
            W_T = W_damped.T
            ent_sums = W_T.sum(axis=1, keepdims=True)
            self.P_ec = np.divide(W_T, ent_sums, out=np.zeros_like(W_T), where=ent_sums > 0)
        else:
            self.P_ce = np.zeros((self.n_chats, 0), dtype=np.float32)
            self.P_ec = np.zeros((0, self.n_chats), dtype=np.float32)

    def run_ppr(self, seed_weights: Dict[int, float], alpha: float = 0.20, n_iter: int = 15) -> np.ndarray:
        s = np.zeros(self.n_chats, dtype=np.float64)
        for idx, w in seed_weights.items():
            if 0 <= idx < self.n_chats and w > 0:
                s[idx] = float(w)
        s_sum = float(s.sum())
        if s_sum <= 0 or self.n_entities == 0:
            return np.zeros(self.n_chats, dtype=np.float64)
        s /= s_sum

        p_c = s.copy()
        for _ in range(n_iter):
            p_e = p_c @ self.P_ce
            p_c_next = p_e @ self.P_ec
            dangling = max(0.0, 1.0 - float(p_c_next.sum()))
            p_c = (alpha + (1.0 - alpha) * dangling) * s + (1.0 - alpha) * p_c_next
        return p_c


def _dbsf_norm_array(vals: np.ndarray, min_sigma: float = 1e-6, n_sigma: float = 3.0) -> np.ndarray:
    if len(vals) == 0:
        return vals
    mu = float(np.mean(vals))
    sigma = max(float(np.std(vals)), min_sigma)
    lo = mu - n_sigma * sigma
    span = 2.0 * n_sigma * sigma
    return np.clip((vals - lo) / span, 0.0, 1.0)


def _compute_noise_floor_z(
    vals: np.ndarray,
    min_sigma: float = 0.028,
    guard_band: int = 45,
) -> Tuple[np.ndarray, float, float]:
    """Guard-Band OS-CFAR noise-floor estimation (background strictly outside guard_band G=45)."""
    if len(vals) == 0:
        return np.array([]), 0.0, min_sigma
    desc = np.sort(vals)[::-1]
    if len(desc) > guard_band + 10:
        floor = desc[guard_band:]
    else:
        floor = desc[len(desc) // 2 :]
    mu_floor = float(np.median(floor))
    q25, q75 = np.percentile(floor, [25, 75])
    mad_floor = float(np.median(np.abs(floor - mu_floor)))
    sigma_floor = max(1.4826 * mad_floor, (q75 - q25) / 1.349, float(np.std(floor)), min_sigma)
    return (vals - mu_floor) / sigma_floor, mu_floor, sigma_floor


def _ego_clique_and_hub_adjustment(
    q_idx: int,
    anchor_cands: List[int],
    cand_indices: List[int],
    bm25_idx: BM25FIndex,
    chamfer_mat: np.ndarray,
) -> Tuple[np.ndarray, np.ndarray]:
    """Ego-Clique Support + Thymic Home-Cluster False-Friend Damping."""
    m = len(cand_indices)
    ego_support = np.zeros(m, dtype=np.float64)
    hub_damping = np.ones(m, dtype=np.float64)

    if not anchor_cands:
        return ego_support, hub_damping

    sym_mat = bm25_idx.sym_matrix()
    for pos, ci in enumerate(cand_indices):
        others = [a for a in anchor_cands if a != ci]
        if not others:
            continue
        sims = [math.log1p(float(sym_mat[ci, a])) for a in others]
        ego_support[pos] = float(np.mean(sims))

    ego_norm = np.clip(ego_support / 3.8, 0.0, 1.0)

    for pos, ci in enumerate(cand_indices):
        sim_qc = math.log1p(float(sym_mat[q_idx, ci]))
        row = sym_mat[ci].copy()
        row[ci] = -1.0
        row[q_idx] = -1.0
        best_nbr = int(np.argmax(row))
        best_lex = float(row[best_nbr])
        if best_lex <= 0.0:
            continue
        sim_cb = math.log1p(best_lex)
        sim_qb = math.log1p(float(sym_mat[q_idx, best_nbr]))
        dense_qb = float(chamfer_mat[q_idx, best_nbr])
        if sim_cb > max(2.2, 1.10 * sim_qc) and sim_qb < 0.8 and dense_qb < 0.24 and ego_norm[pos] < 0.35:
            hub_damping[pos] = 0.42

    return ego_norm, hub_damping


def _dynamic_cutoff_and_abstain(
    scored: List[Tuple[str, float]],
    raw_lex_max: float,
    raw_chamfer_max: float,
    z_floor_keep: float = 2.4,
    min_abs_above_floor: float = 0.135,
    min_abs_score: float = 0.56,
    cliff_drop_ratio: float = 0.55,
    guard_band: int = 45,
) -> Tuple[List[Tuple[str, float]], List[Tuple[str, float]]]:
    """Guard-Band OS-CFAR dynamic cutoff + singleton abstention (preserves Solo FP = 0)."""
    if not scored:
        return [], []

    vals = np.array([s for _, s in scored], dtype=np.float64)
    z_scores, mu_floor, _ = _compute_noise_floor_z(vals, min_sigma=0.032, guard_band=guard_band)

    top_z = float(z_scores[0])
    top_above = float(vals[0] - mu_floor)
    has_lex_signal = raw_lex_max >= 5.0
    has_dense_signal = raw_chamfer_max >= 0.28
    if (
        (not has_lex_signal and not has_dense_signal)
        or top_z < (z_floor_keep + 0.4)
        or top_above < min_abs_above_floor
        or float(vals[0]) < min_abs_score
    ):
        return [], list(scored)

    k_z = 0
    for i in range(len(scored)):
        if (
            z_scores[i] >= z_floor_keep
            and (vals[i] - mu_floor) >= min_abs_above_floor
            and vals[i] >= min_abs_score
        ):
            k_z = i + 1
        else:
            break

    if k_z == 0:
        return [], list(scored)

    best_cut = k_z
    for i in range(k_z - 1):
        curr_above = max(float(vals[i] - mu_floor), 1e-6)
        next_above = max(float(vals[i + 1] - mu_floor), 0.0)
        drop_frac = (curr_above - next_above) / curr_above
        if drop_frac >= cliff_drop_ratio and z_scores[i + 1] < (z_floor_keep + 1.0):
            best_cut = i + 1
            break

    return scored[:best_cut], scored[best_cut:]


def _intra_set_mmr(
    selected: List[Tuple[str, float]],
    id_to_idx: Dict[str, int],
    centroids: np.ndarray,
    bm25_idx: BM25FIndex,
    lam: float = 0.75,
) -> List[Tuple[str, float]]:
    if len(selected) <= 2:
        return list(selected)

    vals = [s for _, s in selected]
    lo, hi = min(vals), max(vals)
    span = hi - lo if (hi - lo) > 1e-9 else 1.0
    rel_map = {cid: (s - lo) / span for cid, s in selected}
    orig_map = dict(selected)

    def _pair_sim(a: str, b: str) -> float:
        ia, ib = id_to_idx[a], id_to_idx[b]
        d_sim = max(0.0, float(centroids[ia] @ centroids[ib])) if centroids.shape[1] > 1 else 0.0
        l_sim = min(1.0, math.log1p(bm25_idx.sym_pair(ia, ib)) / 4.5)
        return 0.45 * d_sim + 0.55 * l_sim

    remaining = [cid for cid, _ in selected]
    ordered = [remaining.pop(0)]
    while remaining:
        best_cid = remaining[0]
        best_val = -1e9
        for cid in remaining:
            max_sim = max(_pair_sim(cid, sid) for sid in ordered)
            mmr = lam * rel_map[cid] - (1.0 - lam) * max_sim
            if mmr > best_val:
                best_val = mmr
                best_cid = cid
        remaining.remove(best_cid)
        ordered.append(best_cid)

    return [(cid, orig_map[cid]) for cid in ordered]


def rank_chats_detailed(
    qchat: Any,
    cands: Sequence[Any],
    embs: Optional[Dict[str, Sequence[np.ndarray]]] = None,
    include_weak: bool = False,
    global_df: Optional[Dict[str, int]] = None,
    global_n: Optional[int] = None,
    global_mean: Optional[np.ndarray] = None,
    guard_band: int = 45,
) -> List[dict]:
    """Full Carbon-Resonance v2.2 matching with tier classification and explainability."""
    if not cands:
        return []

    all_chats = [qchat] + list(cands)
    parsed = [_parse_chat_once(c) for c in all_chats]
    q_idx = 0
    cand_indices = list(range(1, len(all_chats)))
    cand_ids = [p["id"] for p in parsed[1:]]

    # Arm 2 first with Mean-Only ABTT (pc_weight=0.0) so large projects never lose their axis
    dense_mat, chamfer_mat, centroids = score_dense_abtt_chamfer_csls(
        parsed, embs, abtt_d=0, pc_weight=0.0, global_mean=global_mean
    )
    anergy = _compute_clonal_anergy(parsed, centroids if centroids.shape[1] > 1 else None)

    # Arm 1: 3-Field BM25F with global corpus DF stats + Clonal Anergy + Bigrams
    bm25_idx = BM25FIndex(parsed, anergy=anergy, global_df=global_df, global_n=global_n)
    lex_raw = bm25_idx.score_row(q_idx)[cand_indices]
    lex_log = np.log1p(lex_raw)

    den_raw = dense_mat[q_idx, cand_indices]
    chamfer_raw = chamfer_mat[q_idx, cand_indices]

    raw_lex_max = float(np.max(lex_raw)) if len(lex_raw) else 0.0
    raw_chamfer_max = float(np.max(chamfer_raw)) if len(chamfer_raw) else 0.0

    n_lex = _dbsf_norm_array(lex_log, min_sigma=0.75, n_sigma=3.0)
    n_den = _dbsf_norm_array(den_raw, min_sigma=0.10, n_sigma=3.0)

    lex_strength = min(1.0, max(0.0, (raw_lex_max - 5.0) / 55.0))
    w_lex_s1 = 0.45 + 0.30 * lex_strength
    stage1 = w_lex_s1 * n_lex + (1.0 - w_lex_s1) * n_den

    # Arm 3: Gated Land-and-Expand Thresholded Bipartite PPR
    graph = ThresholdedBipartiteGraph(parsed, anergy=anergy, hub_gamma=0.75)
    s1_z, _, _ = _compute_noise_floor_z(stage1, min_sigma=0.03, guard_band=guard_band)

    seed_weights: Dict[int, float] = {q_idx: 0.40}
    top_order = np.argsort(stage1)[::-1]
    gated_seeds: List[Tuple[int, float]] = []
    for k_pos in top_order[:3]:
        has_seed_ev = (lex_raw[k_pos] >= 5.0) or (chamfer_raw[k_pos] >= 0.28 and lex_strength < 0.65)
        if has_seed_ev and s1_z[k_pos] >= 1.6 and stage1[k_pos] >= 0.56:
            gated_seeds.append((cand_indices[k_pos], float(stage1[k_pos])))

    if gated_seeds:
        tot_seed = sum(w for _, w in gated_seeds)
        for c_i, w in gated_seeds:
            seed_weights[c_i] = 0.60 * (w / max(tot_seed, 1e-9))

    ppr_all = graph.run_ppr(seed_weights, alpha=0.20, n_iter=15)
    ppr_raw = np.log1p(ppr_all[cand_indices] * 100.0)
    n_ppr = _dbsf_norm_array(ppr_raw, min_sigma=0.35, n_sigma=3.0)

    anchor_cands = [c_i for c_i, _ in gated_seeds]
    ego_norm, hub_damp = _ego_clique_and_hub_adjustment(
        q_idx, anchor_cands, cand_indices, bm25_idx, chamfer_mat
    )

    w_lex = 0.18 + 0.26 * lex_strength
    w_ppr = 0.38 - 0.04 * lex_strength
    w_ego = 0.22 - 0.16 * lex_strength
    w_den = 1.0 - w_lex - w_ppr - w_ego

    n_ego = 0.45 + 0.50 * ego_norm
    fused = w_lex * n_lex + w_ppr * n_ppr + w_den * n_den + w_ego * n_ego
    para_mask = (chamfer_raw >= 0.48) & (n_den >= 0.78) & (hub_damp >= 0.99)
    if np.any(para_mask):
        fused = np.where(para_mask, np.maximum(fused, 0.78 * n_den), fused)
    fused_damped = 0.50 + (fused - 0.50) * hub_damp

    pos_by_id = {cand_ids[i]: i for i in range(len(cand_ids))}
    scored = [(cand_ids[i], float(fused_damped[i])) for i in range(len(cand_ids))]
    scored.sort(key=lambda x: (-x[1], x[0]))

    selected, weak = _dynamic_cutoff_and_abstain(
        scored,
        raw_lex_max=raw_lex_max,
        raw_chamfer_max=raw_chamfer_max,
        guard_band=guard_band,
    )
    selected = _intra_set_mmr(selected, bm25_idx.id_to_idx, centroids, bm25_idx, lam=0.75)

    ordered: List[Tuple[str, float, str]] = [(cid, sc, "project") for cid, sc in selected]
    if include_weak:
        ordered.extend((cid, sc, "weak") for cid, sc in weak)

    out: List[dict] = []
    for cid, sc, tier in ordered:
        pos = pos_by_id[cid]
        c_idx = cand_indices[pos]
        out.append({
            "id": cid,
            "score": round(float(sc), 4),
            "tier": tier,
            "shared": bm25_idx.top_shared_terms(q_idx, c_idx, limit=6),
            "signals": {
                "lex": round(float(n_lex[pos]), 3),
                "dense": round(float(n_den[pos]), 3),
                "ppr": round(float(n_ppr[pos]), 3),
                "ego": round(float(ego_norm[pos]), 3),
                "damped": bool(hub_damp[pos] < 0.99),
            },
        })
    return out


def rank_chats_in_memory(
    qchat: Any,
    cands: Sequence[Any],
    embs: Optional[Dict[str, Sequence[np.ndarray]]] = None,
    include_weak: bool = False,
) -> List[Tuple[str, float]]:
    """Benchmark-compatible entrypoint (matches benchmark_corpus & stress_benchmark)."""
    return [(r["id"], r["score"]) for r in rank_chats_detailed(qchat, cands, embs=embs, include_weak=include_weak)]


import time


def _compute_global_df(con) -> Tuple[Dict[str, int], int]:
    """Compute global corpus document frequencies across chats (titles + canvases)."""
    chat_terms: Dict[str, Set[str]] = defaultdict(set)
    try:
        for r in con.execute("SELECT id, title FROM chats").fetchall():
            cid = str(r[0])
            chat_terms[cid]  # register chat
            if r[1]:
                cleaned = _clean_text(str(r[1]))
                chat_terms[cid].update(_tokenize_unigrams_clean(cleaned))
                for bg in _extract_bigrams_clean(cleaned):
                    chat_terms[cid].add(f"__bi__{bg}")
    except Exception:
        return {}, 0

    try:
        for r in con.execute("SELECT chat_id, title FROM canvases WHERE title IS NOT NULL").fetchall():
            cid = str(r[0])
            if cid in chat_terms and r[1]:
                cleaned_cv = _clean_text(str(r[1]))
                chat_terms[cid].update(_tokenize_unigrams_clean(cleaned_cv))
                for bg in _extract_bigrams_clean(cleaned_cv):
                    chat_terms[cid].add(f"__bi__{bg}")
    except Exception:
        pass

    df: Counter = Counter()
    for terms in chat_terms.values():
        for t in terms:
            df[t] += 1
    return dict(df), len(chat_terms)


def _get_cached_abtt_chat_vectors(con, rev: int) -> Tuple[List[str], Optional[np.ndarray]]:
    """Mean-Only ABTT (pc_weight=0.0) chat vectors + global corpus DF stats, cached by `(db_key, rev)`."""
    from .embed import load_chat_vectors
    db_key = _db_cache_key(con)
    with _ABTT_CACHE_LOCK:
        if (
            db_key is not None
            and _ABTT_CACHE["db_key"] == db_key
            and _ABTT_CACHE["rev"] == rev
            and _ABTT_CACHE["abtt"] is not None
        ):
            return _ABTT_CACHE["ids"], _ABTT_CACHE["abtt"]

        try:
            ids, mat = load_chat_vectors(con, rev=rev)
        except Exception:
            ids, mat = [], None
        now_m = time.monotonic()
        prev_df = _ABTT_CACHE.get("global_df")
        prev_n = int(_ABTT_CACHE.get("global_n") or 0)
        prev_df_ts = float(_ABTT_CACHE.get("df_ts") or 0.0)
        if (
            db_key is not None
            and _ABTT_CACHE["db_key"] == db_key
            and _ABTT_CACHE["rev"] == rev
            and prev_df
            and prev_n > 0
            and (now_m - prev_df_ts) < 300.0
        ):
            global_df, global_n = prev_df, prev_n
            df_ts = prev_df_ts
        else:
            global_df, global_n = _compute_global_df(con)
            df_ts = now_m
        if len(ids) == 0 or mat is None or len(mat) == 0:
            _ABTT_CACHE.update({
                "db_key": db_key,
                "rev": rev,
                "ids": [],
                "abtt": None,
                "mu": None,
                "pc1": None,
                "global_df": global_df,
                "global_n": global_n,
                "df_ts": df_ts,
            })
            return [], None

        X = np.asarray(mat, dtype=np.float64)
        finite_rows = np.all(np.isfinite(X), axis=1)
        if not np.any(finite_rows):
            _ABTT_CACHE.update({
                "db_key": db_key,
                "rev": rev,
                "ids": [],
                "abtt": None,
                "mu": None,
                "pc1": None,
                "global_df": global_df,
                "global_n": global_n,
                "df_ts": df_ts,
            })
            return [], None
        # Mean-Only ABTT (pc_weight=0.0): never subtract PC1!
        mu = np.mean(X[finite_rows], axis=0)
        safe_X = X if np.all(finite_rows) else np.where(finite_rows[:, None], X, mu)
        Xc = safe_X - mu
        pc1 = np.zeros_like(mu)
        abtt = _l2_normalize_rows(Xc).astype(np.float32)
        _ABTT_CACHE.update({
            "db_key": db_key,
            "rev": rev,
            "ids": list(ids),
            "abtt": abtt,
            "mu": mu.astype(np.float32),
            "pc1": pc1.astype(np.float32),
            "global_df": global_df,
            "global_n": global_n,
            "df_ts": df_ts,
        })
        return list(ids), abtt


def find_related_chats_sqlite(
    con,
    cid: Optional[str],
    query_text: str,
    k: int = 40,
    is_web_context: bool = False,
    rev: int = 1,
    include_weak: bool = False,
    coding_sources: Sequence[str] = ("cursor", "antigravity", "vscode", "windsurf", "claude_code"),
    web_sources: Sequence[str] = ("gemini", "claude", "chatgpt", "notebooklm"),
) -> List[dict]:
    """Production 2-stage SQLite entrypoint for `/api/related` and `/api/related_live`."""
    from .embed import embed_texts
    from .text_hygiene import (
        clean_bridge_tokens,
        clean_display_snippet,
        extract_clean_bigrams,
        noise_score,
        sanitize_title,
    )

    q_title = ""
    q_canvases: List[str] = []
    q_entities: List[str] = []
    q_messages: List[str] = []
    q_topic_id = None

    if cid:
        try:
            row_c = con.execute("SELECT title, source, topic_id FROM chats WHERE id=?", (cid,)).fetchone()
        except Exception:
            row_c = None
        if row_c:
            q_title = str(row_c[0] or "")
            if (row_c[1] or "").lower() in web_sources:
                is_web_context = True
            q_topic_id = row_c[2]
        try:
            for cv in con.execute("SELECT title FROM canvases WHERE chat_id=? LIMIT 8", (cid,)).fetchall():
                if cv[0]:
                    q_canvases.append(str(cv[0]))
        except Exception:
            pass
        try:
            m_rows = con.execute(
                "SELECT text FROM messages WHERE chat_id=? ORDER BY idx ASC LIMIT 8", (cid,)
            ).fetchall()
            q_messages = [txt[:1000] for r in m_rows if (txt := _decompress_text(r[0]))]
        except Exception:
            q_messages = []
        if not q_messages:
            try:
                c_rows = con.execute(
                    "SELECT id, text FROM chunks WHERE chat_id=? ORDER BY idx ASC LIMIT 6", (cid,)
                ).fetchall()
                empty_q_cids = []
                dec_q = []
                for r in c_rows:
                    txt = _decompress_text(r[1])
                    if not txt:
                        empty_q_cids.append(int(r[0]))
                    dec_q.append((int(r[0]), txt))
                recon_q = _reconstruct_chunks(con, empty_q_cids) if empty_q_cids else {}
                q_messages = [
                    (txt or recon_q.get(rid, ""))[:1000]
                    for rid, txt in dec_q
                    if (txt or recon_q.get(rid, ""))
                ]
            except Exception:
                q_messages = []
        try:
            ent_rows = con.execute(
                """
                SELECT DISTINCT n2.label
                FROM kg_nodes n1
                JOIN kg_edges e ON (e.src_id = n1.id OR e.dst_id = n1.id)
                JOIN kg_nodes n2 ON n2.id = CASE WHEN e.src_id = n1.id THEN e.dst_id ELSE e.src_id END
                WHERE n1.ref_id = ? AND n2.node_type != 'chat'
                LIMIT 12
                """,
                (cid,),
            ).fetchall()
            q_entities = [str(r[0]) for r in ent_rows if r[0]]
        except Exception:
            q_entities = []

    if query_text:
        if not q_title:
            q_title = query_text[:160]
        if not q_messages:
            q_messages = [query_text[:1500]]
        elif query_text[:200] not in q_messages[0]:
            q_messages.insert(0, query_text[:1000])

    seed_parts = (
        q_canvases + q_entities + q_messages[:2]
        if (query_text and q_title and q_messages and q_title == query_text[:160])
        else [q_title] + q_canvases + q_entities + q_messages[:2]
    )
    seed_blob = clean_hygiene_text(
        " ".join(seed_parts).strip(),
        strip_openers=True,
    )
    kw_tokens = [t for t in clean_bridge_tokens(seed_blob) if t not in STOPWORDS][:12]
    phrases = extract_clean_bigrams(seed_blob)[:6]

    # --- Stage 1: Score-Ranked Candidate Shortlist (up to 180 chats) ---
    shortlist_scores: Dict[str, float] = defaultdict(float)

    vec_ids, abtt_mat = _get_cached_abtt_chat_vectors(con, rev=rev)
    with _ABTT_CACHE_LOCK:
        cached_mu = _ABTT_CACHE.get("mu")
        cached_global_df = _ABTT_CACHE.get("global_df")
        cached_global_n = int(_ABTT_CACHE.get("global_n") or 0)

    q_abtt_vec: Optional[np.ndarray] = None
    live_raw_qv: Optional[np.ndarray] = None
    live_embed_attempted = False
    if abtt_mat is not None and len(vec_ids) > 0:
        if cid and cid in vec_ids:
            q_abtt_vec = abtt_mat[vec_ids.index(cid)]
        elif seed_blob:
            live_embed_attempted = True
            try:
                live_raw_qv = _TM_EMBED_POOL.submit(embed_texts, [seed_blob[:1000]]).result(timeout=1.5)[0].astype(np.float32)
                if cached_mu is not None:
                    v = live_raw_qv.astype(np.float64) - cached_mu.astype(np.float64)
                    q_abtt_vec = (v / max(float(np.linalg.norm(v)), 1e-12)).astype(np.float32)
            except Exception:
                q_abtt_vec = None
        if q_abtt_vec is not None:
            sims = abtt_mat @ q_abtt_vec
            for idx in np.argsort(-sims)[:120]:
                ocid = vec_ids[int(idx)]
                if ocid and ocid != cid:
                    shortlist_scores[ocid] += max(0.05, float(sims[idx])) * 2.5

    if q_topic_id is not None:
        try:
            for row in con.execute(
                "SELECT id FROM chats WHERE topic_id=? ORDER BY updated DESC LIMIT 60", (q_topic_id,)
            ).fetchall():
                if row[0] and row[0] != cid:
                    shortlist_scores[str(row[0])] += 1.2
        except Exception:
            pass

    if cid:
        try:
            for row in con.execute(
                "SELECT dst_chat_id FROM chat_geo_edges WHERE src_chat_id=? AND edge_type='shortcut' ORDER BY weight DESC LIMIT 24",
                (cid,),
            ).fetchall():
                if row[0] and str(row[0]) != cid:
                    shortlist_scores[str(row[0])] += 1.6
        except Exception:
            pass

    for ph_str in phrases:
        pat = f"%{ph_str}%"
        try:
            for row in con.execute(
                "SELECT id FROM chats WHERE LOWER(COALESCE(title,'')) LIKE ? ORDER BY updated DESC LIMIT 35", (pat,)
            ).fetchall():
                if row[0] and row[0] != cid:
                    shortlist_scores[str(row[0])] += 1.5
        except Exception:
            pass
        try:
            for row in con.execute(
                "SELECT chat_id FROM canvases WHERE chat_id IS NOT NULL AND LOWER(COALESCE(title,'')) LIKE ? ORDER BY updated DESC LIMIT 35",
                (pat,),
            ).fetchall():
                if row[0] and row[0] != cid:
                    shortlist_scores[str(row[0])] += 1.5
        except Exception:
            pass

    if kw_tokens:
        safe_kw = [re.sub(r"[^a-z0-9]", "", t.lower()) for t in kw_tokens[:8]]
        fts_q = " OR ".join(f'"{t}"*' for t in safe_kw if len(t) >= 3)
        if fts_q:
            try:
                for rank_i, row in enumerate(
                    con.execute(
                        "SELECT chat_id FROM chunks_fts WHERE chunks_fts MATCH ? ORDER BY bm25(chunks_fts) ASC LIMIT 90",
                        (fts_q,),
                    ).fetchall()
                ):
                    if row[0] and row[0] != cid:
                        shortlist_scores[str(row[0])] += 1.4 / (1.0 + 0.04 * rank_i)
            except Exception:
                pass
            try:
                for rank_i, row in enumerate(
                    con.execute(
                        "SELECT c.chat_id FROM canvases_fts JOIN canvases c ON c.rowid = canvases_fts.rowid WHERE canvases_fts MATCH ? ORDER BY bm25(canvases_fts) ASC LIMIT 40",
                        (fts_q,),
                    ).fetchall()
                ):
                    if row[0] and row[0] != cid:
                        shortlist_scores[str(row[0])] += 1.6 / (1.0 + 0.05 * rank_i)
            except Exception:
                pass

    # If corpus is tiny and shortlist is small, pad with recent chats so OS-CFAR has background calibration
    if len(shortlist_scores) < 25:
        try:
            for row in con.execute("SELECT id FROM chats ORDER BY updated DESC LIMIT 40").fetchall():
                if row[0] and row[0] != cid:
                    shortlist_scores.setdefault(str(row[0]), 0.01)
        except Exception:
            pass

    cand_id_list = [
        ocid
        for ocid, _ in sorted(shortlist_scores.items(), key=lambda x: (-x[1], x[0]))[:120]
    ]
    if not cand_id_list:
        return []

    ph = ",".join("?" for _ in cand_id_list)
    try:
        meta_rows = con.execute(
            f"SELECT id, title, updated, source, emb FROM chats WHERE id IN ({ph}) AND LOWER(COALESCE(source, '')) != 'local-canvas' AND LOWER(id) NOT LIKE 'local-canvases-%'",
            tuple(cand_id_list),
        ).fetchall()
    except Exception:
        return []
    meta_map = {
        str(r[0]): {"id": r[0], "title": r[1], "updated": r[2], "source": r[3], "emb": r[4]}
        for r in meta_rows
    }
    if not meta_map:
        return []

    cv_map: Dict[str, List[str]] = defaultdict(list)
    try:
        for r in con.execute(f"SELECT chat_id, title FROM canvases WHERE chat_id IN ({ph})", tuple(cand_id_list)).fetchall():
            if r[1]:
                cv_map[str(r[0])].append(str(r[1]))
    except Exception:
        pass

    msg_map: Dict[str, List[str]] = defaultdict(list)
    chunk_emb_map: Dict[str, List[np.ndarray]] = defaultdict(list)
    has_ce = False
    try:
        has_ce = con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chunk_embeddings'").fetchone() is not None
    except Exception:
        has_ce = False
    try:
        if has_ce:
            cand_chunk_rows = con.execute(
                f"SELECT c.id, c.chat_id, c.idx, c.text, COALESCE(ce.emb, c.emb) FROM chunks c LEFT JOIN chunk_embeddings ce ON ce.chunk_id = c.id WHERE c.chat_id IN ({ph}) AND c.idx < 4 ORDER BY c.chat_id, c.idx ASC",
                tuple(cand_id_list),
            ).fetchall()
        else:
            cand_chunk_rows = con.execute(
                f"SELECT id, chat_id, idx, text, emb FROM chunks WHERE chat_id IN ({ph}) AND idx < 4 ORDER BY chat_id, idx ASC",
                tuple(cand_id_list),
            ).fetchall()
    except Exception:
        cand_chunk_rows = []
    empty_cand_cids: List[int] = []
    decoded_cand_chunks: List[Tuple[int, str, str, Any]] = []
    for r in cand_chunk_rows:
        rid_c, ocid, txt_raw, emb_raw = int(r[0]), str(r[1]), r[3], r[4]
        txt_dec = _decompress_text(txt_raw)
        if not txt_dec:
            empty_cand_cids.append(rid_c)
        decoded_cand_chunks.append((rid_c, ocid, txt_dec, emb_raw))
    recon_cand = _reconstruct_chunks(con, empty_cand_cids) if empty_cand_cids else {}
    for rid_c, ocid, txt_dec, emb_raw in decoded_cand_chunks:
        final_txt = txt_dec or recon_cand.get(rid_c, "")
        if final_txt:
            msg_map[ocid].append(final_txt[:600])
        if emb_raw and len(emb_raw) in _VALID_EMB_LENGTHS:
            dec = _decode_emb_blob(emb_raw)
            if dec is not None:
                chunk_emb_map[ocid].append(dec)

    q_embs: List[np.ndarray] = []
    if cid:
        try:
            q_sql = (
                "SELECT COALESCE(ce.emb, c.emb) AS e FROM chunks c LEFT JOIN chunk_embeddings ce ON ce.chunk_id = c.id "
                "WHERE c.chat_id=? AND COALESCE(ce.emb, c.emb) IS NOT NULL AND length(COALESCE(ce.emb, c.emb)) IN (388, 386, 1536, 768, 384) ORDER BY c.idx ASC LIMIT 6"
                if has_ce
                else "SELECT emb FROM chunks WHERE chat_id=? AND emb IS NOT NULL AND length(emb) IN (388, 386, 1536, 768, 384) ORDER BY idx ASC LIMIT 6"
            )
            for r in con.execute(q_sql, (cid,)).fetchall():
                dec = _decode_emb_blob(r[0])
                if dec is not None:
                    q_embs.append(dec)
        except Exception:
            pass
    if not q_embs and cid:
        try:
            r_ce = con.execute("SELECT emb FROM chats WHERE id=? AND emb IS NOT NULL AND length(emb) IN (388, 386, 1536, 768, 384)", (cid,)).fetchone()
            if r_ce:
                dec = _decode_emb_blob(r_ce[0])
                if dec is not None:
                    q_embs.append(dec)
        except Exception:
            pass
    if not q_embs and seed_blob:
        if live_raw_qv is not None:
            q_embs.append(live_raw_qv)
        elif not live_embed_attempted:
            try:
                q_embs.append(_TM_EMBED_POOL.submit(embed_texts, [seed_blob[:1000]]).result(timeout=1.5)[0].astype(np.float32))
            except Exception:
                pass

    q_obj = {
        "id": cid or "__live_query__",
        "title": q_title,
        "canvases": q_canvases,
        "entities": q_entities,
        "messages": q_messages,
    }
    embs_dict: Dict[str, List[np.ndarray]] = {}
    if q_embs:
        embs_dict[q_obj["id"]] = q_embs

    cand_objs: List[dict] = []
    for ocid, meta in meta_map.items():
        cand_objs.append({
            "id": ocid,
            "title": sanitize_title(meta.get("title") or ocid),
            "canvases": cv_map.get(ocid, []),
            "entities": [],
            "messages": msg_map.get(ocid, []),
        })
        if chunk_emb_map.get(ocid):
            embs_dict[ocid] = chunk_emb_map[ocid]
        elif meta.get("emb") and len(meta["emb"]) in _VALID_EMB_LENGTHS:
            dec = _decode_emb_blob(meta["emb"])
            if dec is not None:
                embs_dict[ocid] = [dec]

    ranked = rank_chats_detailed(
        q_obj,
        cand_objs,
        embs=embs_dict,
        include_weak=include_weak,
        global_df=cached_global_df,
        global_n=cached_global_n,
        global_mean=cached_mu,
        guard_band=45,
    )

    out: List[dict] = []
    for item in ranked[:k]:
        ocid = item["id"]
        meta = meta_map.get(ocid)
        if not meta:
            continue
        score = item["score"]
        src_low = (meta.get("source") or "").lower()
        shared = item["shared"]
        if is_web_context and src_low in coding_sources and len(shared) < 2:
            score = round(score * 0.72, 3)
        else:
            score = round(score, 3)

        best_snip = ""
        for txt in msg_map.get(ocid, []):
            if noise_score(txt) >= 0.50:
                continue
            clean = clean_display_snippet(txt)
            if len(clean) >= 25:
                best_snip = clean[:240]
                break
        if not best_snip and msg_map.get(ocid):
            best_snip = clean_display_snippet(msg_map[ocid][0])[:240]

        out.append({
            "id": ocid,
            "title": sanitize_title(meta.get("title") or ocid),
            "updated": meta.get("updated"),
            "source": meta.get("source") or "gemini",
            "score": score,
            "tier": item["tier"],
            "why": {
                "shared": shared,
                "match": score,
                "tier": item["tier"],
                "signals": item["signals"],
                "this": seed_blob[:160],
                "other": best_snip,
            },
        })
    return out
