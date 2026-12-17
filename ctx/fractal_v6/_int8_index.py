"""Generation 6 Agent 4 (Female — Physics Paragon: Barnes-Hut Multipole + mmap)
Method 3: `BHFMMInt8Gen6` — Refined Barnes-Hut FMM Int8:
- Direct / UB_macro_cap Router (direct_leaf_limit=4500) + Full-Exact Post-Split Global Polish
- Rank-2 Quadrupole + Spherical-Cap + Spectral Opening-Angle BnB
- Tuned Spin-Glass Dual-Assignment (dual_margin=0.055, max_dual_frac=0.14) + Bridge K=5
- Lock-Free Leaf Loop (defers dedup to top-2*rerank_k via np.unique before Stage-3 rerank)
- float16 Stage-3 Rerank (rerank_k=96) + uint64 leaf_chat_bits Bloom Filter + mmap.
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path
from typing import List, Optional, Tuple, Union

import numpy as np


from ._bh_int8_base import BHFMMInt8Gen5


def _log_int8_probe_schedule_gen6(n_leaves: int) -> Tuple[int, int]:
    scale = max(0.0, math.log2(max(n_leaves, 256) / 1024.0))
    min_p = int(round(13 + 1.6 * scale))
    max_p = int(round(27 + 5.5 * scale))
    return max(12, min_p), max(26, max_p)


class BHFMMInt8Gen6(BHFMMInt8Gen5):
    """Gen 6 Method 3: Refined BHFMMInt8 with Deferred Dedup, Tuned Bridges & Logarithmic Probes."""

    def __init__(
        self,
        max_leaf_size: int = 340,
        min_probes: Optional[int] = None,
        max_probes: Optional[int] = None,
        bnb_eps: float = 0.14,
        z_theta: float = 6.0,
        rerank_k: int = 96,
        dual_margin: float = 0.055,
        max_dual_frac: float = 0.14,
        bridge_k: int = 5,
        quad_weight: float = 0.18,
        direct_leaf_limit: int = 4500,
        macro_cov: float = 0.65,
        seed: int = 42,
    ) -> None:
        super().__init__(
            max_leaf_size=max_leaf_size,
            min_probes=min_probes,
            max_probes=max_probes,
            bnb_eps=bnb_eps,
            z_theta=z_theta,
            rerank_k=rerank_k,
            dual_margin=dual_margin,
            max_dual_frac=max_dual_frac,
            bridge_k=bridge_k,
            quad_weight=quad_weight,
            direct_leaf_limit=direct_leaf_limit,
            macro_cov=macro_cov,
            seed=seed,
        )

    def fit(
        self,
        vecs: np.ndarray,
        chat_ids: Optional[np.ndarray] = None,
        tmp_dir: Optional[Union[str, Path]] = None,
        unit_vecs_pre: Optional[np.ndarray] = None,
        mu_pre: Optional[np.ndarray] = None,
    ) -> "BHFMMInt8Gen6":
        had_min = self.min_probes is not None
        had_max = self.max_probes is not None
        super().fit(
            vecs,
            chat_ids=chat_ids,
            tmp_dir=tmp_dir,
            unit_vecs_pre=unit_vecs_pre,
            mu_pre=mu_pre,
        )
        auto_min, auto_max = _log_int8_probe_schedule_gen6(self.n_leaves)
        if not had_min:
            self.min_probes = auto_min
        if not had_max:
            self.max_probes = auto_max
        return self

    @classmethod
    def load_mmap(cls, directory: Union[str, Path]) -> "BHFMMInt8Gen6":
        base = BHFMMInt8Gen5.load_mmap(directory)
        obj = cls(
            min_probes=base.min_probes,
            max_probes=base.max_probes,
            bnb_eps=base.bnb_eps,
            z_theta=base.z_theta,
            rerank_k=base.rerank_k,
            quad_weight=base.quad_weight,
            direct_leaf_limit=base.direct_leaf_limit,
            macro_cov=base.macro_cov,
            bridge_k=base.bridge_k,
        )
        for attr in (
            "n_docs",
            "n_stored",
            "dim",
            "n_leaves",
            "use_macro",
            "abtt_mean",
            "leaf_centers",
            "leaf_cos_alpha",
            "leaf_sin_alpha",
            "leaf_q_axes",
            "leaf_q_rms",
            "leaf_q_max",
            "leaf_rem_max",
            "leaf_rem_1d",
            "leaf_drag",
            "leaf_chat_bits",
            "bridge_nbrs",
            "leaf_ptr",
            "macro_centers",
            "macro_cos_alpha",
            "macro_sin_alpha",
            "macro_indptr",
            "macro_leaf_ids",
            "mat_i8",
            "scales",
            "vec_ids",
            "chat_ids",
            "rerank_f16",
            "_seen_epoch",
            "_epoch",
        ):
            setattr(obj, attr, getattr(base, attr))
        return obj

    def search(
        self,
        query: np.ndarray,
        top_k: int = 10,
        allowed_chat_mask: Optional[Union[np.ndarray, int]] = None,
    ) -> Tuple[np.ndarray, np.ndarray, int]:
        q = np.asarray(query, dtype=np.float32) - self.abtt_mean
        qn = float(np.linalg.norm(q))
        if qn > 1e-8:
            q /= qn

        selective = allowed_chat_mask is not None
        bloom_mask: Optional[np.uint64] = None
        if selective:
            if isinstance(allowed_chat_mask, (int, np.integer)):
                bloom_mask = np.uint64(allowed_chat_mask)
            elif isinstance(allowed_chat_mask, np.ndarray) and allowed_chat_mask.dtype == np.bool_ and len(allowed_chat_mask) <= 64:
                ids_on = np.where(allowed_chat_mask)[0].astype(np.uint64)
                if len(ids_on) > 0:
                    bloom_mask = np.bitwise_or.reduce(np.uint64(1) << (ids_on & np.uint64(63)))
                else:
                    return np.empty(0, dtype=np.int32), np.empty(0, dtype=np.float32), 0

        if self.use_macro:
            m_sims = self.macro_centers @ q
            m_sin = np.sqrt(np.maximum(0.0, 1.0 - m_sims * m_sims))
            m_ub = np.where(
                m_sims >= self.macro_cos_alpha,
                1.0,
                m_sims * self.macro_cos_alpha + m_sin * self.macro_sin_alpha,
            )
            m_rank = 0.72 * m_sims + 0.28 * m_ub
            n_m = min(len(m_sims), max(64, int(round((self.macro_cov + (0.15 if selective else 0.0)) * len(m_sims)))))
            top_m = np.argpartition(-m_rank, n_m - 1)[:n_m]
            cand_lids = np.concatenate(
                [self.macro_leaf_ids[self.macro_indptr[m] : self.macro_indptr[m + 1]] for m in top_m]
            )
            if bloom_mask is not None:
                cand_lids = cand_lids[(self.leaf_chat_bits[cand_lids] & bloom_mask) != 0]
                if len(cand_lids) == 0:
                    return np.empty(0, dtype=np.int32), np.empty(0, dtype=np.float32), 0
            base_sims = self.leaf_centers[cand_lids] @ q
            base_scores = base_sims - self.leaf_drag[cand_lids]
            k_pre = min(max(self.max_probes + 24, 60), len(cand_lids))
            pre_pos = np.argpartition(-base_scores, k_pre - 1)[:k_pre]
            pre_lids = cand_lids[pre_pos]
            pre_sims = base_sims[pre_pos]
            pre_scores = base_scores[pre_pos]
        else:
            if bloom_mask is not None:
                cand_lids = np.where((self.leaf_chat_bits & bloom_mask) != 0)[0]
                if len(cand_lids) == 0:
                    return np.empty(0, dtype=np.int32), np.empty(0, dtype=np.float32), 0
                base_sims = self.leaf_centers[cand_lids] @ q
                base_scores = base_sims - self.leaf_drag[cand_lids]
                k_pre = min(max(self.max_probes + 24, 60), len(cand_lids))
                pre_pos = np.argpartition(-base_scores, k_pre - 1)[:k_pre]
                pre_lids = cand_lids[pre_pos]
                pre_sims = base_sims[pre_pos]
                pre_scores = base_scores[pre_pos]
            else:
                base_sims = self.leaf_centers @ q
                base_scores = base_sims - self.leaf_drag
                k_pre = min(max(self.max_probes + 24, 60), self.n_leaves)
                pre_lids = np.argpartition(-base_scores, k_pre - 1)[:k_pre]
                pre_sims = base_sims[pre_lids]
                pre_scores = base_scores[pre_lids]

        rank_scores, ub = self._compute_multipole_bounds(pre_lids, pre_sims, pre_scores, q)
        order = np.argsort(-rank_scores)
        sorted_lids = pre_lids[order]
        sorted_scores = rank_scores[order]
        sorted_ub = ub[order]

        f_top = float(sorted_scores[0])
        h_idx = min(23, len(sorted_scores) - 1)
        f_hor = float(sorted_scores[h_idx])
        n_sync = min(1.0, 1.25 * (f_top - f_hor) / (abs(f_top) + 1e-6))

        if selective:
            probe_budget = min(len(sorted_lids), int(self.max_probes * 1.6))
            min_p = min(len(sorted_lids), max(self.min_probes, 16))
        else:
            probe_budget = int(
                round(self.min_probes + (self.max_probes - self.min_probes) * (1.0 - n_sync))
            )
            probe_budget = min(len(sorted_lids), max(self.min_probes, probe_budget))
            min_p = min(self.min_probes, probe_budget)

        suf_ub = np.maximum.accumulate(sorted_ub[::-1])[::-1]

        cand_ids_list: List[np.ndarray] = []
        cand_scores_list: List[np.ndarray] = []
        scanned = 0
        running_tau = -1e9
        top_heap = np.full(top_k, -1e9, dtype=np.float32)

        lp = self.leaf_ptr.tolist()
        mat_i8 = self.mat_i8
        scales = self.scales
        vec_ids = self.vec_ids
        chat_ids_arr = self.chat_ids
        bnb_eps = self.bnb_eps

        probed_count = 0
        lids_list = sorted_lids[:probe_budget].tolist()
        for idx in range(probe_budget):
            if idx >= min_p and not selective:
                if float(suf_ub[idx]) + bnb_eps < running_tau:
                    break
            lid = lids_list[idx]
            probed_count = idx + 1
            s = lp[lid]
            e = lp[lid + 1]
            if e <= s:
                continue
            vids = vec_ids[s:e]
            if selective:
                if isinstance(allowed_chat_mask, np.ndarray):
                    fmask = allowed_chat_mask[chat_ids_arr[s:e]]
                else:
                    fmask = ((np.uint64(1) << (chat_ids_arr[s:e].astype(np.uint64) & np.uint64(63))) & bloom_mask) != 0
                if not np.any(fmask):
                    continue
                vids = vids[fmask]
                sc_vec = (mat_i8[s:e][fmask].astype(np.float32) @ q) * scales[s:e][fmask]
            else:
                sc_vec = (mat_i8[s:e].astype(np.float32) @ q) * scales[s:e]

            scanned += len(vids)
            cand_ids_list.append(vids)
            cand_scores_list.append(sc_vec)

            if idx >= min_p - 1 and not selective and idx < probe_budget - 1:
                if idx == min_p - 1:
                    init_sc = np.concatenate(cand_scores_list) if len(cand_scores_list) > 1 else cand_scores_list[0]
                    if len(init_sc) >= top_k:
                        top_heap = np.partition(init_sc, -top_k)[-top_k:]
                        running_tau = float(top_heap.min())
                elif float(sc_vec.max()) > running_tau:
                    if len(sc_vec) >= top_k:
                        top_local = np.partition(sc_vec, -top_k)[-top_k:]
                        merged = np.concatenate((top_heap, top_local))
                    else:
                        merged = np.concatenate((top_heap, sc_vec))
                    top_heap = np.partition(merged, -top_k)[-top_k:]
                    running_tau = float(top_heap.min())

        if n_sync <= 0.50 and self.bridge_k > 0:
            probed_set = set(lids_list[:probed_count])
            br_cands: List[int] = []
            for p_idx in range(min(3, len(lids_list))):
                plid = lids_list[p_idx]
                for b in self.bridge_nbrs[plid]:
                    bi = int(b)
                    if bi >= 0 and bi not in probed_set:
                        if bloom_mask is not None and (self.leaf_chat_bits[bi] & bloom_mask) == 0:
                            continue
                        probed_set.add(bi)
                        br_cands.append(bi)
                        if len(br_cands) >= 3:
                            break
                if len(br_cands) >= 3:
                    break
            for bi in br_cands:
                s = lp[bi]
                e = lp[bi + 1]
                if e <= s:
                    continue
                vids = vec_ids[s:e]
                if selective:
                    if isinstance(allowed_chat_mask, np.ndarray):
                        fmask = allowed_chat_mask[chat_ids_arr[s:e]]
                    else:
                        fmask = ((np.uint64(1) << (chat_ids_arr[s:e].astype(np.uint64) & np.uint64(63))) & bloom_mask) != 0
                    if not np.any(fmask):
                        continue
                    vids = vids[fmask]
                    sc_vec = (mat_i8[s:e][fmask].astype(np.float32) @ q) * scales[s:e][fmask]
                else:
                    sc_vec = (mat_i8[s:e].astype(np.float32) @ q) * scales[s:e]
                scanned += len(vids)
                cand_ids_list.append(vids)
                cand_scores_list.append(sc_vec)

        if not cand_ids_list:
            return np.empty(0, dtype=np.int32), np.empty(0, dtype=np.float32), scanned

        all_ids = np.concatenate(cand_ids_list) if len(cand_ids_list) > 1 else cand_ids_list[0]
        all_scores = np.concatenate(cand_scores_list) if len(cand_scores_list) > 1 else cand_scores_list[0]

        pre_rr = min(max(self.rerank_k * 2, top_k * 2), len(all_ids))
        if len(all_ids) > pre_rr:
            top_pos = np.argpartition(-all_scores, pre_rr - 1)[:pre_rr]
            rr_ids = np.unique(all_ids[top_pos])
        else:
            rr_ids = np.unique(all_ids)

        exact_scores = self.rerank_f16[rr_ids].astype(np.float32) @ q
        k_out = min(top_k, len(rr_ids))
        if len(rr_ids) > k_out:
            out_pos = np.argpartition(-exact_scores, k_out - 1)[:k_out]
            out_pos = out_pos[np.argsort(-exact_scores[out_pos])]
        else:
            out_pos = np.argsort(-exact_scores)
        return rr_ids[out_pos], exact_scores[out_pos], scanned
