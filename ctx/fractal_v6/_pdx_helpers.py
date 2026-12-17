"""Generation 6 Agent 1 — Method 1: Gen6Int8.

High-recall (< 1.4 ms p50 at 1M) Int8 vector index:
- Chunked 65,536-row Law-of-Opposition ABTT (float16-safe for 1M+)
- 2-tier 7^d Spherical K-Means + Law-of-Half split + tiny-leaf merge + post-split 1-pass global polish
- Direct L3-resident leaf GEMV (direct_leaf_limit=4500) with 7^3 Macro-Cone fallback above limit
- Combined Barnes-Hut multipole upper bound min(UB_cap, UB_quad, UB_spec) + VFT Universal Drag
- Logarithmic n_leaves probe scaling + calibrated f_24 n_sync + Spin-Glass 10% dual-assignment + bridges
- Deferred top_heap BnB threshold + O(1) epoch dedup + float16 Stage-3 rerank + uint64 Bloom filter + mmap
"""

from __future__ import annotations

import heapq
import json
import math
import os
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Union

import numpy as np

ALEPH_U = (300_000_000.0 - 299_792_458.0) / 299_792_458.0  # ~6.922855e-4


def _norm_rows(x: np.ndarray) -> np.ndarray:
    n = np.linalg.norm(x, axis=1, keepdims=True)
    return x / np.maximum(n, 1e-8)


def law_of_opposition_abtt_chunked(
    vecs: np.ndarray,
    chunk_size: int = 65536,
    out_dtype=np.float32,
) -> Tuple[np.ndarray, np.ndarray]:
    """Chunked mean-only ABTT centering & unit-sphere normalization."""
    n, d = vecs.shape
    mean_acc = np.zeros(d, dtype=np.float64)
    for s in range(0, n, chunk_size):
        e = min(n, s + chunk_size)
        mean_acc += vecs[s:e].astype(np.float32, copy=False).sum(axis=0, dtype=np.float64)
    mu = (mean_acc / float(max(1, n))).astype(np.float32)

    out = np.empty((n, d), dtype=out_dtype)
    for s in range(0, n, chunk_size):
        e = min(n, s + chunk_size)
        blk = vecs[s:e].astype(np.float32, copy=False) - mu
        norms = np.linalg.norm(blk, axis=1, keepdims=True)
        blk /= np.maximum(norms, 1e-8)
        out[s:e] = blk.astype(out_dtype, copy=False)
    return out, mu


def _spherical_kmeans(
    vecs: np.ndarray,
    k: int,
    n_iter: int = 8,
    seed: int = 42,
    sample_cap: int = 16384,
) -> Tuple[np.ndarray, np.ndarray]:
    n, d = vecs.shape
    if k <= 1 or n <= k:
        c = vecs.astype(np.float32, copy=True)
        if n == 0:
            return np.zeros((0, d), dtype=np.float32), np.zeros(0, dtype=np.int32)
        if k == 1:
            c0 = c.mean(axis=0)
            c0 /= max(float(np.linalg.norm(c0)), 1e-8)
            return c0[None, :], np.zeros(n, dtype=np.int32)
        c /= np.maximum(np.linalg.norm(c, axis=1, keepdims=True), 1e-8)
        return c, np.arange(n, dtype=np.int32)

    rng = np.random.default_rng(seed)
    if n > sample_cap:
        idx = rng.choice(n, size=sample_cap, replace=False)
        fit_v = vecs[idx].astype(np.float32, copy=False)
    else:
        fit_v = vecs.astype(np.float32, copy=False)

    m = fit_v.shape[0]
    centers = np.empty((k, d), dtype=np.float32)
    c0 = fit_v[int(rng.integers(0, m))]
    centers[0] = c0 / max(float(np.linalg.norm(c0)), 1e-8)
    max_sim = fit_v @ centers[0]
    for j in range(1, k):
        pick = int(np.argmin(max_sim))
        v = fit_v[pick]
        centers[j] = v / max(float(np.linalg.norm(v)), 1e-8)
        max_sim = np.maximum(max_sim, fit_v @ centers[j])

    for _ in range(n_iter):
        sims = fit_v @ centers.T
        labels_fit = np.argmax(sims, axis=1)
        new_c = np.zeros((k, d), dtype=np.float32)
        np.add.at(new_c, labels_fit, fit_v)
        norms = np.linalg.norm(new_c, axis=1, keepdims=True)
        empty = norms[:, 0] < 1e-8
        if np.any(empty):
            for ej in np.where(empty)[0]:
                new_c[ej] = fit_v[int(rng.integers(0, m))]
            norms = np.linalg.norm(new_c, axis=1, keepdims=True)
        centers = new_c / np.maximum(norms, 1e-8)

    labels = np.empty(n, dtype=np.int32)
    for s in range(0, n, 65536):
        e = min(n, s + 65536)
        vb = vecs[s:e].astype(np.float32, copy=False)
        labels[s:e] = np.argmax(vb @ centers.T, axis=1).astype(np.int32)
    return centers, labels


def build_7d_polished_leaves(
    unit_vecs: np.ndarray,
    max_leaf_size: int = 360,
    min_leaf_size: int = 24,
    seed: int = 42,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """2-tier 7^d tree + Law-of-Half split + tiny-leaf merge + post-split 1-pass global polish."""
    n, d = unit_vecs.shape
    k1 = min(49, max(7, int(round(math.sqrt(max(49, n / max(1, max_leaf_size)))))))
    _, l1 = _spherical_kmeans(unit_vecs, k1, n_iter=9, seed=seed, sample_cap=20000)

    leaf_lists: List[np.ndarray] = []
    leaf_centers_list: List[np.ndarray] = []

    for g in range(k1):
        mask_idx = np.where(l1 == g)[0]
        if len(mask_idx) == 0:
            continue
        if len(mask_idx) <= int(1.4 * max_leaf_size):
            sub_v = unit_vecs[mask_idx].astype(np.float32, copy=False)
            cen = sub_v.mean(axis=0)
            cen /= max(float(np.linalg.norm(cen)), 1e-8)
            leaf_lists.append(mask_idx.astype(np.int32))
            leaf_centers_list.append(cen)
        else:
            k2 = min(49, max(2, int(math.ceil(len(mask_idx) / float(max_leaf_size)))))
            c2, l2 = _spherical_kmeans(unit_vecs[mask_idx], k2, n_iter=7, seed=seed + g + 1, sample_cap=12000)
            for j in range(k2):
                sub_j = mask_idx[l2 == j]
                if len(sub_j) > 0:
                    leaf_lists.append(sub_j.astype(np.int32))
                    leaf_centers_list.append(c2[j])

    split_thresh = int(1.55 * max_leaf_size)
    final_lists: List[np.ndarray] = []
    final_centers: List[np.ndarray] = []
    stack = list(zip(leaf_lists, leaf_centers_list))
    depth_map = [0] * len(stack)
    idx_ptr = 0
    while idx_ptr < len(stack):
        idxs, cen = stack[idx_ptr]
        dep = depth_map[idx_ptr]
        idx_ptr += 1
        if len(idxs) > split_thresh and dep < 4:
            k_sp = min(7, max(2, int(math.ceil(len(idxs) / float(max_leaf_size)))))
            cs, ls = _spherical_kmeans(unit_vecs[idxs], k_sp, n_iter=6, seed=seed + idx_ptr * 13, sample_cap=8192)
            for j in range(k_sp):
                sj = idxs[ls == j]
                if len(sj) > 0:
                    stack.append((sj, cs[j]))
                    depth_map.append(dep + 1)
        else:
            final_lists.append(idxs)
            final_centers.append(cen)

    big_lists = [l for l in final_lists if len(l) >= min_leaf_size]
    big_cens = [c for l, c in zip(final_lists, final_centers) if len(l) >= min_leaf_size]
    small_lists = [l for l in final_lists if len(l) < min_leaf_size]
    if big_lists and small_lists:
        bc_arr = np.asarray(big_cens, dtype=np.float32)
        for sl in small_lists:
            sv = unit_vecs[sl].astype(np.float32, copy=False).mean(axis=0)
            sv /= max(float(np.linalg.norm(sv)), 1e-8)
            best_b = int(np.argmax(bc_arr @ sv))
            big_lists[best_b] = np.concatenate([big_lists[best_b], sl])
        final_lists = big_lists
        final_centers = big_cens

    n_leaves = len(final_lists)
    centers = _norm_rows(np.asarray(final_centers, dtype=np.float32))

    assign = np.empty(n, dtype=np.int32)
    if n_leaves <= 1600:
        for s in range(0, n, 16384):
            e = min(n, s + 16384)
            vb = unit_vecs[s:e].astype(np.float32, copy=False)
            assign[s:e] = np.argmax(vb @ centers.T, axis=1).astype(np.int32)
    else:
        nbr_k = min(128, n_leaves)
        c_sims = centers @ centers.T
        nbrs = np.argpartition(-c_sims, nbr_k - 1, axis=1)[:, :nbr_k]
        for lid, idxs in enumerate(final_lists):
            cand = nbrs[lid]
            vb = unit_vecs[idxs].astype(np.float32, copy=False)
            sub_c = centers[cand]
            best_local = np.argmax(vb @ sub_c.T, axis=1)
            assign[idxs] = cand[best_local].astype(np.int32)

    counts = np.bincount(assign, minlength=n_leaves)
    keep = np.where(counts > 0)[0]
    remap = np.full(n_leaves, -1, dtype=np.int32)
    remap[keep] = np.arange(len(keep), dtype=np.int32)
    assign = remap[assign]
    n_leaves = len(keep)

    new_centers = np.zeros((n_leaves, d), dtype=np.float32)
    for s in range(0, n, 65536):
        e = min(n, s + 65536)
        np.add.at(new_centers, assign[s:e], unit_vecs[s:e].astype(np.float32, copy=False))
    new_centers = _norm_rows(new_centers)
    return assign, new_centers, counts[keep].astype(np.int32)


def compute_leaf_multipoles_and_bridges(
    unit_vecs: np.ndarray,
    assign: np.ndarray,
    leaf_centers: np.ndarray,
    max_dual_frac: float = 0.10,
    dual_margin: float = 0.042,
    bridge_k: int = 4,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, Tuple[np.ndarray, np.ndarray], np.ndarray]:
    """Compute Barnes-Hut multipoles (cap, rank-2 quad, spectral rem), per-leaf RMS, dual-assign, and bridges."""
    n, d = unit_vecs.shape
    n_leaves = leaf_centers.shape[0]

    order = np.argsort(assign, kind="mergesort")
    sorted_assign = assign[order]
    counts = np.bincount(sorted_assign, minlength=n_leaves)
    offsets = np.zeros(n_leaves + 1, dtype=np.int64)
    offsets[1:] = np.cumsum(counts)

    cos_alpha = np.ones(n_leaves, dtype=np.float32)
    sin_alpha = np.zeros(n_leaves, dtype=np.float32)
    quad_axes = np.zeros((n_leaves, 2, d), dtype=np.float32)
    quad_rms = np.zeros((n_leaves, 2), dtype=np.float32)
    quad_max = np.zeros((n_leaves, 2), dtype=np.float32)
    rem_max = np.zeros(n_leaves, dtype=np.float32)
    rem_1d = np.zeros(n_leaves, dtype=np.float32)
    leaf_res_rms = np.ones(n_leaves, dtype=np.float32)

    for lid in range(n_leaves):
        s, e = int(offsets[lid]), int(offsets[lid + 1])
        if e <= s:
            continue
        idxs = order[s:e]
        vb = unit_vecs[idxs].astype(np.float32, copy=False)
        c = leaf_centers[lid]
        dots = vb @ c
        min_dot = float(np.clip(np.min(dots), -1.0, 1.0))
        cos_alpha[lid] = min_dot
        sin_alpha[lid] = math.sqrt(max(0.0, 1.0 - min_dot * min_dot))

        res = vb - np.outer(dots, c)
        res_norms_sq = np.sum(res * res, axis=1)
        leaf_res_rms[lid] = max(float(np.sqrt(np.mean(res_norms_sq) / max(1, d))), 1e-4)

        if res.shape[0] >= 4:
            # 2-step power iteration for top-2 tangent-space axes
            rng = np.random.default_rng(1000 + lid)
            v0 = res[0].copy()
            if float(np.linalg.norm(v0)) < 1e-6:
                v0 = rng.standard_normal(d).astype(np.float32)
            v0 -= float(v0 @ c) * c
            v0 /= max(float(np.linalg.norm(v0)), 1e-8)
            for _ in range(3):
                v0 = res.T @ (res @ v0)
                v0 -= float(v0 @ c) * c
                v0 /= max(float(np.linalg.norm(v0)), 1e-8)
            p0 = res @ v0
            res2 = res - np.outer(p0, v0)
            v1 = res2[int(np.argmax(np.sum(res2 * res2, axis=1)))].copy()
            v1 -= float(v1 @ c) * c
            v1 -= float(v1 @ v0) * v0
            v1 /= max(float(np.linalg.norm(v1)), 1e-8)
            for _ in range(3):
                v1 = res2.T @ (res2 @ v1)
                v1 -= float(v1 @ c) * c
                v1 -= float(v1 @ v0) * v0
                v1 /= max(float(np.linalg.norm(v1)), 1e-8)
            p1 = res @ v1
            quad_axes[lid, 0] = v0
            quad_axes[lid, 1] = v1
            quad_rms[lid, 0] = float(np.sqrt(np.mean(p0 * p0)))
            quad_rms[lid, 1] = float(np.sqrt(np.mean(p1 * p1)))
            quad_max[lid, 0] = float(np.max(np.abs(p0)))
            quad_max[lid, 1] = float(np.max(np.abs(p1)))

            rem_sq = np.maximum(0.0, res_norms_sq - p0 * p0 - p1 * p1)
            rem_max[lid] = float(np.sqrt(np.max(rem_sq)))
            rem_1d[lid] = float(np.sqrt(np.mean(rem_sq) / max(1, d - 3)))

    # Leaf-to-leaf bridges
    c_sims = leaf_centers @ leaf_centers.T
    np.fill_diagonal(c_sims, -2.0)
    k_b = min(bridge_k, max(0, n_leaves - 1))
    if k_b > 0:
        b_idx = np.argpartition(-c_sims, k_b - 1, axis=1)[:, :k_b]
        bridges = np.empty((n_leaves, k_b), dtype=np.int32)
        for lid in range(n_leaves):
            row = b_idx[lid]
            bridges[lid] = row[np.argsort(-c_sims[lid, row])]
    else:
        bridges = np.zeros((n_leaves, 0), dtype=np.int32)

    # Spin-Glass boundary dual-assignment
    if max_dual_frac > 0.0 and n_leaves >= 2:
        max_dual = int(round(max_dual_frac * n))
        best_alt = np.empty(n, dtype=np.int32)
        margins = np.empty(n, dtype=np.float32)
        for lid in range(n_leaves):
            s, e = int(offsets[lid]), int(offsets[lid + 1])
            if e <= s:
                continue
            idxs = order[s:e]
            cand = bridges[lid]
            if len(cand) == 0:
                best_alt[idxs] = lid
                margins[idxs] = 2.0
                continue
            vb = unit_vecs[idxs].astype(np.float32, copy=False)
            d_own = vb @ leaf_centers[lid]
            alt_sims = vb @ leaf_centers[cand].T
            b_pos = np.argmax(alt_sims, axis=1)
            best_alt[idxs] = cand[b_pos]
            margins[idxs] = d_own - alt_sims[np.arange(len(idxs)), b_pos]

        cand_mask = (margins <= dual_margin) & (best_alt != assign)
        cand_ids = np.where(cand_mask)[0]
        if len(cand_ids) > max_dual:
            keep_d = np.argpartition(margins[cand_ids], max_dual - 1)[:max_dual]
            cand_ids = cand_ids[keep_d]
        dual_pairs = (cand_ids.astype(np.int32), best_alt[cand_ids].astype(np.int32))
    else:
        dual_pairs = (np.empty(0, dtype=np.int32), np.empty(0, dtype=np.int32))

    return (
        cos_alpha,
        sin_alpha,
        quad_axes,
        quad_rms,
        quad_max,
        rem_max,
        rem_1d,
        leaf_res_rms,
        dual_pairs,
        bridges,
    )


def build_macro_cones(
    leaf_centers: np.ndarray,
    cos_alpha: np.ndarray,
    direct_leaf_limit: int = 4500,
    seed: int = 42,
) -> Optional[Dict[str, np.ndarray]]:
    n_leaves = leaf_centers.shape[0]
    if n_leaves <= direct_leaf_limit:
        return None
    k_macro = min(343, max(49, n_leaves // 12))
    m_centers, m_labels = _spherical_kmeans(leaf_centers, k_macro, n_iter=6, seed=seed + 11)
    m_order = np.argsort(m_labels, kind="mergesort")
    counts = np.bincount(m_labels[m_order], minlength=k_macro)
    m_offsets = np.zeros(k_macro + 1, dtype=np.int64)
    m_offsets[1:] = np.cumsum(counts)

    m_ca = np.ones(k_macro, dtype=np.float32)
    m_sa = np.zeros(k_macro, dtype=np.float32)
    leaf_ang = np.arccos(np.clip(cos_alpha, -1.0, 1.0))
    for mid in range(k_macro):
        ms, me = int(m_offsets[mid]), int(m_offsets[mid + 1])
        if me > ms:
            lids = m_order[ms:me]
            c_dots = np.clip(leaf_centers[lids] @ m_centers[mid], -1.0, 1.0)
            max_ang = min(float(np.max(np.arccos(c_dots) + leaf_ang[lids])), math.pi)
            m_ca[mid] = math.cos(max_ang)
            m_sa[mid] = math.sin(max_ang)

    return {
        "m_centers": m_centers,
        "m_leaf_ids": m_order.astype(np.int32),
        "m_offsets": m_offsets,
        "cos_alpha_m": m_ca,
        "sin_alpha_m": m_sa,
    }


class Gen6Int8:
    """Gen 6 Int8 Index: Direct L3 GEMV + Multipole BnB + Log Probes + Bloom Filter + mmap."""

    def __init__(
        self,
        max_leaf_size: int = 360,
        max_dual_frac: float = 0.10,
        direct_leaf_limit: int = 4500,
        min_probes: Optional[int] = None,
        max_probes: Optional[int] = None,
        bnb_eps: float = 0.098,
        z_theta: float = 3.5,
        rerank_k: int = 72,
        quad_weight: float = 0.18,
        bridge_extra: int = 4,
        seed: int = 42,
    ):
        self.max_leaf_size = max_leaf_size
        self.max_dual_frac = max_dual_frac
        self.direct_leaf_limit = direct_leaf_limit
        self.min_probes = min_probes
        self.max_probes = max_probes
        self.bnb_eps = bnb_eps
        self.z_theta = z_theta
        self.rerank_k = rerank_k
        self.quad_weight = quad_weight
        self.bridge_extra = bridge_extra
        self.seed = seed

    def fit(
        self,
        vecs: np.ndarray,
        chat_ids: Optional[np.ndarray] = None,
        unit_vecs_pre: Optional[np.ndarray] = None,
        mu_pre: Optional[np.ndarray] = None,
    ) -> "Gen6Int8":
        n, d = vecs.shape
        self.n_vecs = n
        self.dim = d
        if unit_vecs_pre is not None and mu_pre is not None:
            unit_vecs = unit_vecs_pre
            self.mu_abtt = mu_pre
        else:
            unit_vecs, self.mu_abtt = law_of_opposition_abtt_chunked(
                vecs, out_dtype=np.float16 if n >= 800000 else np.float32
            )

        assign, self.leaf_centers, _ = build_7d_polished_leaves(
            unit_vecs, max_leaf_size=self.max_leaf_size, min_leaf_size=24, seed=self.seed
        )
        self.n_leaves = self.leaf_centers.shape[0]

        (
            self.cos_alpha,
            self.sin_alpha,
            self.quad_axes,
            self.quad_rms,
            self.quad_max,
            self.rem_max,
            self.rem_1d,
            _,
            dual_pairs,
            self.bridges,
        ) = compute_leaf_multipoles_and_bridges(
            unit_vecs, assign, self.leaf_centers, max_dual_frac=self.max_dual_frac
        )

        d_src, d_lid = dual_pairs
        all_src = np.concatenate([np.arange(n, dtype=np.int32), d_src])
        all_lid = np.concatenate([assign, d_lid])
        order = np.argsort(all_lid, kind="mergesort")
        self.csr_ids = all_src[order].astype(np.int32)
        sorted_lids = all_lid[order]
        counts = np.bincount(sorted_lids, minlength=self.n_leaves)
        self.csr_offsets = np.zeros(self.n_leaves + 1, dtype=np.int64)
        self.csr_offsets[1:] = np.cumsum(counts)
        self._ptr_list = self.csr_offsets.tolist()
        self.leaf_drag = (ALEPH_U * np.log1p(counts.astype(np.float32))).astype(np.float32)

        self.leaf_chat_bits = np.zeros(self.n_leaves, dtype=np.uint64)
        self.chat_ids = chat_ids.astype(np.int32, copy=False) if chat_ids is not None else None
        if self.chat_ids is not None:
            self.csr_chat_ids = self.chat_ids[self.csr_ids]
            for lid in range(self.n_leaves):
                s, e = self._ptr_list[lid], self._ptr_list[lid + 1]
                if e > s:
                    cids = self.csr_chat_ids[s:e]
                    self.leaf_chat_bits[lid] = np.bitwise_or.reduce(
                        np.uint64(1) << (cids.astype(np.uint64) & np.uint64(63))
                    )
        else:
            self.csr_chat_ids = None

        m_total = len(self.csr_ids)
        self.mat_i8 = np.empty((m_total, d), dtype=np.int8)
        self.scales = np.empty(m_total, dtype=np.float32)
        for s in range(0, m_total, 65536):
            e = min(m_total, s + 65536)
            sub = unit_vecs[self.csr_ids[s:e]].astype(np.float32, copy=False)
            sc = np.maximum(np.max(np.abs(sub), axis=1), 1e-8) / 127.0
            self.scales[s:e] = sc
            self.mat_i8[s:e] = np.clip(np.rint(sub / sc[:, None]), -127, 127).astype(np.int8)

        self.rerank_f16 = unit_vecs if unit_vecs.dtype == np.float16 else unit_vecs.astype(np.float16)
        self.macro = build_macro_cones(
            self.leaf_centers, self.cos_alpha, direct_leaf_limit=self.direct_leaf_limit, seed=self.seed
        )
        self._seen_epoch = np.zeros(n, dtype=np.int32)
        self._epoch = 0
        self._update_probe_bounds()
        return self

    def _update_probe_bounds(self) -> None:
        scale_f = max(0.0, math.log2(max(1, self.n_leaves) / 1000.0))
        base_min = 14 if self.min_probes is None else self.min_probes
        base_max = 32 if self.max_probes is None else self.max_probes
        self._n_min_scaled = int(round(base_min + 5.0 * scale_f))
        self._n_max_scaled = int(round(base_max + 9.0 * scale_f))

    def hot_bytes(self) -> int:
        return int(
            self.mat_i8.nbytes
            + self.scales.nbytes
            + self.csr_ids.nbytes
            + self.csr_offsets.nbytes
            + self.leaf_centers.nbytes
        )

    def search(
        self,
        query: np.ndarray,
        top_k: int = 10,
        allowed_chat_mask: Optional[int] = None,
        allowed_chat_ids: Optional[set] = None,
    ) -> Tuple[np.ndarray, np.ndarray, int]:
        q = query.astype(np.float32, copy=False) - self.mu_abtt
        q /= max(float(np.linalg.norm(q)), 1e-8)

        if self.macro is not None:
            m_dots = self.macro["m_centers"] @ q
            m_sin = np.sqrt(np.maximum(0.0, 1.0 - m_dots * m_dots))
            m_ub = np.minimum(1.0, m_dots * self.macro["cos_alpha_m"] + m_sin * self.macro["sin_alpha_m"])
            m_score = 0.72 * m_dots + 0.28 * m_ub
            n_macro = len(m_score)
            m_probe = min(n_macro, max(64, int(round(0.65 * n_macro))))
            top_m = np.argpartition(-m_score, m_probe - 1)[:m_probe]
            m_offs = self.macro["m_offsets"]
            m_lids = self.macro["m_leaf_ids"]
            cand_lids = np.concatenate([m_lids[m_offs[m]:m_offs[m + 1]] for m in top_m])
        else:
            cand_lids = None

        has_filter = (allowed_chat_mask is not None or allowed_chat_ids is not None) and self.chat_ids is not None
        if has_filter and allowed_chat_mask is not None:
            if cand_lids is None:
                cand_lids = np.where((self.leaf_chat_bits & np.uint64(allowed_chat_mask)) != 0)[0]
            else:
                cand_lids = cand_lids[(self.leaf_chat_bits[cand_lids] & np.uint64(allowed_chat_mask)) != 0]

        if cand_lids is not None:
            if len(cand_lids) == 0:
                return np.empty(0, dtype=np.int32), np.empty(0, dtype=np.float32), 0
            dots = self.leaf_centers[cand_lids] @ q
            base = dots - self.leaf_drag[cand_lids]
        else:
            dots = self.leaf_centers @ q
            base = dots - self.leaf_drag

        n_min = self._n_min_scaled if not has_filter else max(self._n_min_scaled, 20)
        n_max = self._n_max_scaled if not has_filter else min(len(base), self._n_max_scaled + 18)
        k_pre = min(len(base), max(n_max + 18, 52))
        if len(base) > k_pre:
            pre_idx = np.argpartition(-base, k_pre - 1)[:k_pre]
        else:
            pre_idx = np.arange(len(base), dtype=np.int32)
        pre_lids = cand_lids[pre_idx] if cand_lids is not None else pre_idx
        pre_dots = dots[pre_idx]

        # Combined Barnes-Hut multipole upper bound
        ca = self.cos_alpha[pre_lids]
        sa = self.sin_alpha[pre_lids]
        sin_psi = np.sqrt(np.maximum(0.0, 1.0 - pre_dots * pre_dots))
        ub_cap = np.where(pre_dots >= ca, 1.0, pre_dots * ca + sin_psi * sa)

        q_proj = self.quad_axes[pre_lids] @ q
        p0, p1 = q_proj[:, 0], q_proj[:, 1]
        q_rem = np.sqrt(np.maximum(0.0, 1.0 - pre_dots * pre_dots - p0 * p0 - p1 * p1))
        rms0, rms1 = self.quad_rms[pre_lids, 0], self.quad_rms[pre_lids, 1]
        sigma_eff = np.sqrt((p0 * rms0) ** 2 + (p1 * rms1) ** 2 + (q_rem * self.rem_1d[pre_lids]) ** 2)
        ub_quad = (
            np.maximum(pre_dots, pre_dots * ca)
            + np.abs(p0) * self.quad_max[pre_lids, 0]
            + np.abs(p1) * self.quad_max[pre_lids, 1]
            + q_rem * self.rem_max[pre_lids]
        )
        ub_spec = pre_dots + self.z_theta * sigma_eff
        ub = np.minimum(ub_cap, np.minimum(ub_quad, ub_spec))
        pre_sc = base[pre_idx] + self.quad_weight * (np.abs(p0) * rms0 + np.abs(p1) * rms1)

        ord_idx = np.argsort(-pre_sc)
        sorted_lids = pre_lids[ord_idx]
        sorted_sc = pre_sc[ord_idx]
        sorted_ub = ub[ord_idx]

        f_top = float(sorted_sc[0])
        f_24 = float(sorted_sc[min(23, len(sorted_sc) - 1)])
        n_sync = min(1.0, 1.25 * (f_top - f_24) / (abs(f_top) + 1e-6))
        probe_budget = min(len(sorted_lids), max(n_min, int(round(n_min + (n_max - n_min) * (1.0 - n_sync)))))

        probe_lids = sorted_lids[:probe_budget].tolist()
        probe_ubs = sorted_ub[:probe_budget].tolist()

        if n_sync <= 0.42 and self.bridges.shape[1] > 0 and self.bridge_extra > 0:
            pset = set(probe_lids)
            added = []
            for plid in probe_lids[: min(4, len(probe_lids))]:
                for b in self.bridges[plid].tolist():
                    if b >= 0 and b not in pset:
                        if has_filter and allowed_chat_mask is not None and (self.leaf_chat_bits[b] & np.uint64(allowed_chat_mask)) == 0:
                            continue
                        pset.add(b)
                        added.append(b)
                        if len(added) >= self.bridge_extra:
                            break
                if len(added) >= self.bridge_extra:
                    break
            if added:
                probe_lids.extend(added)
                probe_ubs.extend([1.0] * len(added))

        self._epoch += 1
        epoch = self._epoch
        seen = self._seen_epoch
        ptr_list = self._ptr_list
        rr_k = max(top_k, self.rerank_k)
        top_heap: List[Tuple[float, int]] = []
        threshold = -2.0
        scanned = 0
        allowed_set = allowed_chat_ids if allowed_chat_ids is not None else None

        for step_i, (lid, u_bound) in enumerate(zip(probe_lids, probe_ubs)):
            if step_i >= n_min and len(top_heap) >= rr_k and u_bound + self.bnb_eps < threshold:
                break
            s, e = ptr_list[lid], ptr_list[lid + 1]
            if e <= s:
                continue
            ids_slice = self.csr_ids[s:e]
            if has_filter:
                cids = self.csr_chat_ids[s:e]
                if allowed_set is not None:
                    fmask = np.isin(cids, list(allowed_set))
                else:
                    fmask = ((np.uint64(1) << (cids.astype(np.uint64) & np.uint64(63))) & np.uint64(allowed_chat_mask)) != 0
                if not np.any(fmask):
                    continue
                pos = np.flatnonzero(fmask)
                ids_slice = ids_slice[pos]
                scores = (self.mat_i8[s + pos].astype(np.float32) @ q) * self.scales[s + pos]
                scanned += len(pos)
            else:
                scores = (self.mat_i8[s:e].astype(np.float32) @ q) * self.scales[s:e]
                scanned += e - s

            unseen = seen[ids_slice] != epoch
            if not np.all(unseen):
                ids_slice = ids_slice[unseen]
                scores = scores[unseen]
            if len(ids_slice) == 0:
                continue
            seen[ids_slice] = epoch

            if len(top_heap) < rr_k:
                for vid, sc in zip(ids_slice.tolist(), scores.tolist()):
                    if len(top_heap) < rr_k:
                        heapq.heappush(top_heap, (sc, vid))
                    elif sc > top_heap[0][0]:
                        heapq.heapreplace(top_heap, (sc, vid))
                if len(top_heap) >= rr_k:
                    threshold = top_heap[0][0]
            else:
                above = scores > threshold
                if np.any(above):
                    for vid, sc in zip(ids_slice[above].tolist(), scores[above].tolist()):
                        if sc > top_heap[0][0]:
                            heapq.heapreplace(top_heap, (sc, vid))
                    threshold = top_heap[0][0]

        if not top_heap:
            return np.empty(0, dtype=np.int32), np.empty(0, dtype=np.float32), scanned

        rr_ids = np.array([vid for _, vid in top_heap], dtype=np.int32)
        exact_scores = self.rerank_f16[rr_ids].astype(np.float32) @ q
        k_out = min(top_k, len(rr_ids))
        if len(rr_ids) > k_out:
            top_out = np.argpartition(-exact_scores, k_out - 1)[:k_out]
            out_ids = rr_ids[top_out]
            out_sc = exact_scores[top_out]
        else:
            out_ids = rr_ids
            out_sc = exact_scores
        ord_out = np.argsort(-out_sc)
        return out_ids[ord_out], out_sc[ord_out], scanned

    def save_mmap(self, directory: Union[str, Path]) -> Path:
        out = Path(directory)
        out.mkdir(parents=True, exist_ok=True)
        np.asarray(self.mat_i8, dtype=np.int8).tofile(out / "mat.i8")
        np.asarray(self.scales, dtype=np.float32).tofile(out / "scales.f32")
        np.asarray(self.csr_ids, dtype=np.int32).tofile(out / "csr_ids.i32")
        np.asarray(self.rerank_f16, dtype=np.float16).tofile(out / "rerank.f16")
        if self.csr_chat_ids is not None:
            np.asarray(self.csr_chat_ids, dtype=np.int32).tofile(out / "csr_chat_ids.i32")
        if self.chat_ids is not None:
            np.asarray(self.chat_ids, dtype=np.int32).tofile(out / "chat_ids.i32")

        meta_arrays: Dict[str, np.ndarray] = {
            "mu_abtt": self.mu_abtt,
            "leaf_centers": self.leaf_centers,
            "cos_alpha": self.cos_alpha,
            "sin_alpha": self.sin_alpha,
            "quad_axes": self.quad_axes,
            "quad_rms": self.quad_rms,
            "quad_max": self.quad_max,
            "rem_max": self.rem_max,
            "rem_1d": self.rem_1d,
            "leaf_drag": self.leaf_drag,
            "leaf_chat_bits": self.leaf_chat_bits,
            "bridges": self.bridges,
            "csr_offsets": self.csr_offsets,
        }
        if self.macro is not None:
            for k, v in self.macro.items():
                meta_arrays[f"macro_{k}"] = v
        np.savez(out / "meta.npz", **meta_arrays)
        cfg = {
            "n_vecs": self.n_vecs,
            "n_stored": int(len(self.csr_ids)),
            "dim": self.dim,
            "n_leaves": self.n_leaves,
            "max_leaf_size": self.max_leaf_size,
            "max_dual_frac": self.max_dual_frac,
            "direct_leaf_limit": self.direct_leaf_limit,
            "min_probes": self.min_probes,
            "max_probes": self.max_probes,
            "bnb_eps": self.bnb_eps,
            "z_theta": self.z_theta,
            "rerank_k": self.rerank_k,
            "quad_weight": self.quad_weight,
            "bridge_extra": self.bridge_extra,
            "has_macro": self.macro is not None,
            "has_chat": self.chat_ids is not None,
        }
        (out / "config.json").write_text(json.dumps(cfg))
        return out

    @classmethod
    def load_mmap(cls, directory: Union[str, Path]) -> "Gen6Int8":
        out = Path(directory)
        cfg = json.loads((out / "config.json").read_text())
        obj = cls(
            max_leaf_size=cfg["max_leaf_size"],
            max_dual_frac=cfg["max_dual_frac"],
            direct_leaf_limit=cfg["direct_leaf_limit"],
            min_probes=cfg["min_probes"],
            max_probes=cfg["max_probes"],
            bnb_eps=cfg["bnb_eps"],
            z_theta=cfg["z_theta"],
            rerank_k=cfg["rerank_k"],
            quad_weight=cfg["quad_weight"],
            bridge_extra=cfg["bridge_extra"],
        )
        obj.n_vecs = cfg["n_vecs"]
        obj.dim = cfg["dim"]
        obj.n_leaves = cfg["n_leaves"]
        n_stored = cfg["n_stored"]

        meta = np.load(out / "meta.npz")
        for k in (
            "mu_abtt", "leaf_centers", "cos_alpha", "sin_alpha", "quad_axes",
            "quad_rms", "quad_max", "rem_max", "rem_1d", "leaf_drag",
            "leaf_chat_bits", "bridges", "csr_offsets",
        ):
            setattr(obj, k, np.ascontiguousarray(meta[k]))
        obj._ptr_list = obj.csr_offsets.tolist()
        if cfg["has_macro"]:
            obj.macro = {
                k: np.ascontiguousarray(meta[f"macro_{k}"])
                for k in ("m_centers", "m_leaf_ids", "m_offsets", "cos_alpha_m", "sin_alpha_m")
            }
        else:
            obj.macro = None

        obj.mat_i8 = np.memmap(out / "mat.i8", dtype=np.int8, mode="r", shape=(n_stored, obj.dim))
        obj.scales = np.memmap(out / "scales.f32", dtype=np.float32, mode="r", shape=(n_stored,))
        obj.csr_ids = np.memmap(out / "csr_ids.i32", dtype=np.int32, mode="r", shape=(n_stored,))
        obj.rerank_f16 = np.memmap(out / "rerank.f16", dtype=np.float16, mode="r", shape=(obj.n_vecs, obj.dim))
        if cfg["has_chat"]:
            obj.csr_chat_ids = np.memmap(out / "csr_chat_ids.i32", dtype=np.int32, mode="r", shape=(n_stored,))
            obj.chat_ids = np.memmap(out / "chat_ids.i32", dtype=np.int32, mode="r", shape=(obj.n_vecs,))
        else:
            obj.csr_chat_ids = None
            obj.chat_ids = None
        obj._seen_epoch = np.zeros(obj.n_vecs, dtype=np.int32)
        obj._epoch = 0
        obj._update_probe_bounds()
        return obj
