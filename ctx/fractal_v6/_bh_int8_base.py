"""Generation 5 Agent 4 (Female — Physics Paragon: Barnes-Hut Multipole + mmap)
Method 1: `BHFMMInt8Gen5` — Direct / UB_macro_cap Router (direct_leaf_limit=4096) ->
Full-Exact Post-Split Global Leaf Polish + Evolved Rank-2 Tangent-Space Quadrupole &
Spherical-Cap & Spectral Opening-Angle Bounds (UB_cap, UB_quad, UB_spectral) +
Logarithmic Probe Scaling + uint64 leaf_chat_bits Bloom Filter + Spin-Glass Bridges +
O(1) Epoch Dedup + float16 Stage-3 Rerank + mmap Persistence.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Union

import numpy as np

ALEPH_U = (300_000_000.0 - 299_792_458.0) / 299_792_458.0  # ~6.922855e-4


def _norm_rows(x: np.ndarray) -> np.ndarray:
    n = np.linalg.norm(x, axis=1, keepdims=True)
    return x / np.maximum(n, 1e-8)


def law_of_opposition_abtt_chunked(
    vecs: np.ndarray,
    mean_vec: Optional[np.ndarray] = None,
    out_unit: Optional[np.ndarray] = None,
    chunk_size: int = 65536,
) -> Tuple[np.ndarray, np.ndarray]:
    """VFT Law of Opposition (-inf + 1): chunked mean subtraction + L2-normalization."""
    n, d = vecs.shape
    if mean_vec is None:
        mean_acc = np.zeros(d, dtype=np.float64)
        for s in range(0, n, chunk_size):
            e = min(n, s + chunk_size)
            mean_acc += np.asarray(vecs[s:e], dtype=np.float32).sum(axis=0, dtype=np.float64)
        mean_vec = (mean_acc / max(n, 1)).astype(np.float32)

    if out_unit is None:
        out_unit = np.empty((n, d), dtype=np.float32)

    for s in range(0, n, chunk_size):
        e = min(n, s + chunk_size)
        blk = np.asarray(vecs[s:e], dtype=np.float32) - mean_vec
        norms = np.linalg.norm(blk, axis=1, keepdims=True)
        blk /= np.maximum(norms, 1e-8)
        out_unit[s:e] = blk
    return out_unit, mean_vec


def spherical_kmeans(
    x: np.ndarray,
    k: int,
    n_iter: int = 6,
    rng: Optional[np.random.Generator] = None,
    sample_cap: int = 4096,
) -> Tuple[np.ndarray, np.ndarray]:
    """Opposing-pole farthest-first spherical k-means with chunked assignment."""
    n = x.shape[0]
    if k <= 1 or n <= k:
        c = _norm_rows(np.asarray(x, dtype=np.float32).mean(axis=0, keepdims=True))
        return np.zeros(n, dtype=np.int32), c
    if rng is None:
        rng = np.random.default_rng(42)

    if n > sample_cap:
        sample_idx = rng.choice(n, size=sample_cap, replace=False)
        xs = np.asarray(x[sample_idx], dtype=np.float32)
    else:
        xs = np.asarray(x, dtype=np.float32)

    centers = np.empty((k, x.shape[1]), dtype=np.float32)
    centers[0] = xs[rng.integers(xs.shape[0])]
    best_sim = xs @ centers[0]
    for j in range(1, k):
        idx = int(np.argmin(best_sim))
        centers[j] = xs[idx]
        best_sim = np.maximum(best_sim, xs @ centers[j])

    for _ in range(n_iter):
        sims = xs @ centers.T
        labels_s = np.argmax(sims, axis=1)
        new_centers = np.zeros_like(centers)
        for c_id in range(k):
            mask = labels_s == c_id
            if np.any(mask):
                new_centers[c_id] = xs[mask].mean(axis=0)
            else:
                new_centers[c_id] = xs[rng.integers(xs.shape[0])]
        centers = _norm_rows(new_centers)

    labels = np.empty(n, dtype=np.int32)
    for s in range(0, n, 32768):
        e = min(n, s + 32768)
        labels[s:e] = np.argmax(np.asarray(x[s:e], dtype=np.float32) @ centers.T, axis=1)
    return labels, centers


def _group_by_labels(labels: np.ndarray) -> List[np.ndarray]:
    order = np.argsort(labels, kind="mergesort")
    sorted_l = labels[order]
    split_pts = np.where(np.diff(sorted_l) != 0)[0] + 1
    return [g.astype(np.int32) for g in np.split(order, split_pts)] if len(order) > 0 else []


def build_polished_7d_leaves(
    unit_vecs: np.ndarray,
    max_leaf_size: int = 340,
    seed: int = 42,
) -> Tuple[List[np.ndarray], np.ndarray]:
    """2/3-tier 7^d spherical k-means + Zipf-monster Law-of-Half split + tiny-leaf merge
    + Full-Exact Post-Split 1-Pass Global Leaf Polish (zero stranded boundary vectors)."""
    n, d = unit_vecs.shape
    rng = np.random.default_rng(seed)

    k1 = min(49, max(7, n // max(4 * max_leaf_size, 512)))
    l1_labels, _ = spherical_kmeans(unit_vecs, k1, n_iter=6, rng=rng)

    raw_leaves: List[np.ndarray] = []
    for c1 in range(k1):
        idx1 = np.where(l1_labels == c1)[0].astype(np.int32)
        if len(idx1) == 0:
            continue
        if len(idx1) <= max_leaf_size:
            raw_leaves.append(idx1)
            continue
        k2 = min(49, max(2, int(np.ceil(len(idx1) / max_leaf_size))))
        l2_labels, _ = spherical_kmeans(unit_vecs[idx1], k2, n_iter=5, rng=rng)
        for c2 in range(k2):
            idx2 = idx1[l2_labels == c2]
            if len(idx2) == 0:
                continue
            if len(idx2) <= int(1.6 * max_leaf_size):
                raw_leaves.append(idx2)
            else:
                k3 = min(14, max(2, int(np.ceil(len(idx2) / max_leaf_size))))
                l3_labels, _ = spherical_kmeans(unit_vecs[idx2], k3, n_iter=4, rng=rng)
                for c3 in range(k3):
                    idx3 = idx2[l3_labels == c3]
                    if len(idx3) > 0:
                        raw_leaves.append(idx3)

    n_init = len(raw_leaves)
    init_centers = np.zeros((n_init, d), dtype=np.float32)
    for lid, idxs in enumerate(raw_leaves):
        init_centers[lid] = np.asarray(unit_vecs[idxs], dtype=np.float32).mean(axis=0)
    init_centers = _norm_rows(init_centers)

    c_sims = init_centers @ init_centers.T
    top_k = min(96, n_init)
    top_cands = np.argpartition(-c_sims, top_k - 1, axis=1)[:, :top_k]

    new_primary = np.empty(n, dtype=np.int32)
    for lid, idxs in enumerate(raw_leaves):
        cands = top_cands[lid]
        sims = np.asarray(unit_vecs[idxs], dtype=np.float32) @ init_centers[cands].T
        new_primary[idxs] = cands[np.argmax(sims, axis=1)]

    groups = _group_by_labels(new_primary)

    # Recursive Zipf-monster split (> 1.55 * max_leaf_size)
    balanced: List[np.ndarray] = []
    cap = int(1.55 * max_leaf_size)
    for g in groups:
        if len(g) == 0:
            continue
        if len(g) <= cap:
            balanced.append(g)
        else:
            stack = [(g, 0)]
            while stack:
                sub, depth = stack.pop()
                if len(sub) <= cap or depth >= 3:
                    balanced.append(sub)
                    continue
                ks = min(14, max(2, int(np.ceil(len(sub) / max_leaf_size))))
                sub_l, _ = spherical_kmeans(unit_vecs[sub], ks, n_iter=4, rng=rng)
                for cs in range(ks):
                    part = sub[sub_l == cs]
                    if len(part) > 0:
                        if len(part) <= cap or depth + 1 >= 3:
                            balanced.append(part)
                        else:
                            stack.append((part, depth + 1))

    regular = [g for g in balanced if len(g) >= 24]
    tiny = [g for g in balanced if len(g) < 24]
    if regular and tiny:
        reg_centers = np.zeros((len(regular), d), dtype=np.float32)
        for i, g in enumerate(regular):
            reg_centers[i] = np.asarray(unit_vecs[g], dtype=np.float32).mean(axis=0)
        reg_centers = _norm_rows(reg_centers)
        buckets: List[List[np.ndarray]] = [[g] for g in regular]
        for g in tiny:
            tc = _norm_rows(np.asarray(unit_vecs[g], dtype=np.float32).mean(axis=0, keepdims=True))[0]
            best_r = int(np.argmax(reg_centers @ tc))
            buckets[best_r].append(g)
        mid_leaves = [np.concatenate(b).astype(np.int32) for b in buckets]
    else:
        mid_leaves = balanced

    # Full-exact post-split 1-pass global polish (chunked BLAS up to 4500 leaves)
    n_mid = len(mid_leaves)
    mid_centers = np.zeros((n_mid, d), dtype=np.float32)
    for lid, idxs in enumerate(mid_leaves):
        mid_centers[lid] = np.asarray(unit_vecs[idxs], dtype=np.float32).mean(axis=0)
    mid_centers = _norm_rows(mid_centers)

    final_lbl = np.empty(n, dtype=np.int32)
    if n_mid <= 4500:
        mc_T = np.ascontiguousarray(mid_centers.T)
        for s in range(0, n, 8192):
            e = min(n, s + 8192)
            final_lbl[s:e] = np.argmax(np.asarray(unit_vecs[s:e], dtype=np.float32) @ mc_T, axis=1)
    else:
        c_sims2 = mid_centers @ mid_centers.T
        top_k2 = min(384, n_mid)
        top_cands2 = np.argpartition(-c_sims2, top_k2 - 1, axis=1)[:, :top_k2]
        for lid, idxs in enumerate(mid_leaves):
            cands = top_cands2[lid]
            sims = np.asarray(unit_vecs[idxs], dtype=np.float32) @ mid_centers[cands].T
            final_lbl[idxs] = cands[np.argmax(sims, axis=1)]

    final_leaves = [g for g in _group_by_labels(final_lbl) if len(g) > 0]
    centers = np.zeros((len(final_leaves), d), dtype=np.float32)
    for lid, idxs in enumerate(final_leaves):
        centers[lid] = np.asarray(unit_vecs[idxs], dtype=np.float32).mean(axis=0)
    centers = _norm_rows(centers)
    return final_leaves, centers


def compute_leaf_multipoles_and_bridges(
    unit_vecs: np.ndarray,
    leaves: List[np.ndarray],
    centers: np.ndarray,
    dual_margin: float = 0.048,
    max_dual_frac: float = 0.12,
    bridge_k: int = 4,
) -> Tuple[
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    List[np.ndarray],
]:
    """Compute spherical-cap (cos_alpha, sin_alpha), Rank-2 tangent-space quadrupole
    (q_axes, q_rms, q_max, rem_max, rem_1d), Spin-Glass boundary dual-assignment,
    and bridge_k coupling graph."""
    n, d = unit_vecs.shape
    n_leaves = len(leaves)

    cos_alpha = np.zeros(n_leaves, dtype=np.float32)
    sin_alpha = np.zeros(n_leaves, dtype=np.float32)
    q_axes = np.zeros((n_leaves, 2, d), dtype=np.float32)
    q_rms = np.zeros((n_leaves, 2), dtype=np.float32)
    q_max = np.zeros((n_leaves, 2), dtype=np.float32)
    rem_max = np.zeros(n_leaves, dtype=np.float32)
    rem_1d = np.zeros(n_leaves, dtype=np.float32)

    c_sims = centers @ centers.T
    top_nbr_k = min(24, n_leaves)
    top_nbrs = np.argpartition(-c_sims, top_nbr_k - 1, axis=1)[:, :top_nbr_k]

    frust_rows: List[Tuple[float, int, int, int]] = []
    rng = np.random.default_rng(7)
    inv_sqrt_rem = 1.0 / max(1.0, float(np.sqrt(max(1, d - 3))))

    for lid, idxs in enumerate(leaves):
        c = centers[lid]
        sub = np.asarray(unit_vecs[idxs], dtype=np.float32)
        dots = sub @ c
        ca = float(np.clip(dots.min(), -1.0, 1.0))
        cos_alpha[lid] = ca
        sin_alpha[lid] = float(np.sqrt(max(0.0, 1.0 - ca * ca)))

        if len(idxs) >= 4:
            res = sub - np.outer(dots, c)
            v0 = rng.normal(size=d).astype(np.float32)
            v0 -= float(v0 @ c) * c
            v0 /= max(float(np.linalg.norm(v0)), 1e-8)
            for _ in range(3):
                p = res @ v0
                v0 = res.T @ p
                v0 -= float(v0 @ c) * c
                n0 = float(np.linalg.norm(v0))
                if n0 > 1e-8:
                    v0 /= n0
            p0 = res @ v0
            q_axes[lid, 0] = v0
            q_rms[lid, 0] = float(np.sqrt(np.mean(p0 * p0)))
            q_max[lid, 0] = float(np.max(np.abs(p0)))

            res2 = res - np.outer(p0, v0)
            v1 = rng.normal(size=d).astype(np.float32)
            v1 -= float(v1 @ c) * c + float(v1 @ v0) * v0
            v1 /= max(float(np.linalg.norm(v1)), 1e-8)
            for _ in range(3):
                p = res2 @ v1
                v1 = res2.T @ p
                v1 -= float(v1 @ c) * c + float(v1 @ v0) * v0
                n1 = float(np.linalg.norm(v1))
                if n1 > 1e-8:
                    v1 /= n1
            p1 = res2 @ v1
            q_axes[lid, 1] = v1
            q_rms[lid, 1] = float(np.sqrt(np.mean(p1 * p1)))
            q_max[lid, 1] = float(np.max(np.abs(p1)))

            rem = res2 - np.outer(p1, v1)
            rn = np.linalg.norm(rem, axis=1)
            rem_max[lid] = float(np.max(rn))
            rem_1d[lid] = float(np.sqrt(np.mean(rn * rn))) * inv_sqrt_rem

        if bridge_k > 0 or max_dual_frac > 0.0:
            nbrs = top_nbrs[lid]
            nbrs_other = nbrs[nbrs != lid]
            if len(nbrs_other) > 0:
                nsims = sub @ centers[nbrs_other].T
                best_j = np.argmax(nsims, axis=1)
                best_nsim = nsims[np.arange(len(idxs)), best_j]
                margins = dots - best_nsim
                mask = margins < dual_margin
                if np.any(mask):
                    hit_pos = np.where(mask)[0]
                    for hp in hit_pos:
                        frust_rows.append(
                            (float(margins[hp]), int(idxs[hp]), lid, int(nbrs_other[best_j[hp]]))
                        )

    bridge_nbrs = np.full((n_leaves, max(bridge_k, 1)), -1, dtype=np.int32)
    if bridge_k > 0 and frust_rows:
        frust_rows.sort(key=lambda t: t[0])
        bridge_weights: Dict[Tuple[int, int], float] = {}
        for m, _vid, l1, l2 in frust_rows:
            w = float(np.exp(-max(0.0, m) / 0.03))
            bridge_weights[(l1, l2)] = bridge_weights.get((l1, l2), 0.0) + w
            bridge_weights[(l2, l1)] = bridge_weights.get((l2, l1), 0.0) + w

        per_leaf_pairs: List[List[Tuple[float, int]]] = [[] for _ in range(n_leaves)]
        for (a, b), w in bridge_weights.items():
            per_leaf_pairs[a].append((w, b))
        for lid in range(n_leaves):
            if per_leaf_pairs[lid]:
                per_leaf_pairs[lid].sort(reverse=True)
                for j, (_, nb) in enumerate(per_leaf_pairs[lid][:bridge_k]):
                    bridge_nbrs[lid, j] = nb
    elif frust_rows:
        frust_rows.sort(key=lambda t: t[0])

    stored_leaves: List[List[int]] = [idxs.tolist() for idxs in leaves]
    if max_dual_frac > 0.0 and frust_rows:
        cap = int(n * max_dual_frac)
        for _m, vid, _l1, l2 in frust_rows[:cap]:
            stored_leaves[l2].append(vid)

    final_stored = [np.array(lst, dtype=np.int32) for lst in stored_leaves]
    return (
        cos_alpha,
        sin_alpha,
        q_axes,
        q_rms,
        q_max,
        rem_max,
        rem_1d,
        bridge_nbrs,
        final_stored,
    )


def _log_probe_schedule(n_leaves: int) -> Tuple[int, int]:
    """Logarithmic probe scaling with n_leaves."""
    scale = max(0.0, math.log2(max(n_leaves, 256) / 1024.0))
    min_p = int(round(12.2 + 1.1 * scale))
    max_p = int(round(26 + 2.8 * scale))
    return max(12, min_p), max(26, max_p)


class BHFMMInt8Gen5:
    """Gen 5 Method 1: Barnes-Hut FMM + Direct/UB_macro_cap Router + Full Global Polish +
    Logarithmic Probe Scaling + uint64 leaf_chat_bits + Deferred Rank-2 Quadrupole &
    Spectral Opening-Angle BnB + Spin-Glass Bridges + float16 Rerank + mmap."""

    def __init__(
        self,
        max_leaf_size: int = 340,
        dual_margin: float = 0.048,
        max_dual_frac: float = 0.12,
        bridge_k: int = 4,
        min_probes: Optional[int] = None,
        max_probes: Optional[int] = None,
        bnb_eps: float = 0.098,
        z_theta: float = 6.5,
        rerank_k: int = 88,
        quad_weight: float = 0.18,
        direct_leaf_limit: int = 4096,
        macro_cov: float = 0.62,
        seed: int = 42,
    ) -> None:
        self.max_leaf_size = max_leaf_size
        self.dual_margin = dual_margin
        self.max_dual_frac = max_dual_frac
        self.bridge_k = bridge_k
        self.min_probes = min_probes
        self.max_probes = max_probes
        self.bnb_eps = bnb_eps
        self.z_theta = z_theta
        self.rerank_k = rerank_k
        self.quad_weight = quad_weight
        self.direct_leaf_limit = direct_leaf_limit
        self.macro_cov = macro_cov
        self.seed = seed

        self.abtt_mean: Optional[np.ndarray] = None
        self.n_docs = 0
        self.n_stored = 0
        self.dim = 0
        self.n_leaves = 0

        self.leaf_centers: Optional[np.ndarray] = None
        self.leaf_cos_alpha: Optional[np.ndarray] = None
        self.leaf_sin_alpha: Optional[np.ndarray] = None
        self.leaf_q_axes: Optional[np.ndarray] = None
        self.leaf_q_rms: Optional[np.ndarray] = None
        self.leaf_q_max: Optional[np.ndarray] = None
        self.leaf_rem_max: Optional[np.ndarray] = None
        self.leaf_rem_1d: Optional[np.ndarray] = None
        self.leaf_drag: Optional[np.ndarray] = None
        self.leaf_chat_bits: Optional[np.ndarray] = None
        self.bridge_nbrs: Optional[np.ndarray] = None

        self.use_macro = False
        self.macro_centers: Optional[np.ndarray] = None
        self.macro_cos_alpha: Optional[np.ndarray] = None
        self.macro_sin_alpha: Optional[np.ndarray] = None
        self.macro_indptr: Optional[np.ndarray] = None
        self.macro_leaf_ids: Optional[np.ndarray] = None

        self.leaf_ptr: Optional[np.ndarray] = None
        self.mat_i8: Optional[np.ndarray] = None
        self.scales: Optional[np.ndarray] = None
        self.vec_ids: Optional[np.ndarray] = None
        self.chat_ids: Optional[np.ndarray] = None
        self.rerank_f16: Optional[np.ndarray] = None

        self._seen_epoch: Optional[np.ndarray] = None
        self._epoch = 0

    def fit(
        self,
        vecs: np.ndarray,
        chat_ids: Optional[np.ndarray] = None,
        tmp_dir: Optional[Union[str, Path]] = None,
        unit_vecs_pre: Optional[np.ndarray] = None,
        mu_pre: Optional[np.ndarray] = None,
    ) -> "BHFMMInt8Gen5":
        n, d = vecs.shape
        self.n_docs = n
        self.dim = d
        if chat_ids is None:
            chat_ids = np.zeros(n, dtype=np.int32)
        else:
            chat_ids = np.asarray(chat_ids, dtype=np.int32)

        if unit_vecs_pre is not None and mu_pre is not None:
            unit_vecs = unit_vecs_pre
            self.abtt_mean = mu_pre
        else:
            unit_vecs = np.empty((n, d), dtype=np.float16) if n >= 800_000 else None
            unit_vecs, mean = law_of_opposition_abtt_chunked(vecs, out_unit=unit_vecs)
            self.abtt_mean = mean

        leaves, centers = build_polished_7d_leaves(
            unit_vecs, max_leaf_size=self.max_leaf_size, seed=self.seed
        )
        self.n_leaves = len(leaves)
        self.leaf_centers = centers

        if self.min_probes is None or self.max_probes is None:
            auto_min, auto_max = _log_probe_schedule(self.n_leaves)
            if self.min_probes is None:
                self.min_probes = auto_min
            if self.max_probes is None:
                self.max_probes = auto_max

        (
            self.leaf_cos_alpha,
            self.leaf_sin_alpha,
            self.leaf_q_axes,
            self.leaf_q_rms,
            self.leaf_q_max,
            self.leaf_rem_max,
            self.leaf_rem_1d,
            self.bridge_nbrs,
            stored_leaves,
        ) = compute_leaf_multipoles_and_bridges(
            unit_vecs,
            leaves,
            centers,
            dual_margin=self.dual_margin,
            max_dual_frac=self.max_dual_frac,
            bridge_k=self.bridge_k,
        )

        leaf_sizes = np.array([len(g) for g in stored_leaves], dtype=np.int32)
        self.leaf_drag = (ALEPH_U * np.log1p(leaf_sizes.astype(np.float32))).astype(np.float32)

        self.leaf_ptr = np.zeros(self.n_leaves + 1, dtype=np.int64)
        np.cumsum(leaf_sizes, out=self.leaf_ptr[1:])
        total_stored = int(self.leaf_ptr[-1])
        self.n_stored = total_stored

        self.scales = np.empty(total_stored, dtype=np.float32)
        self.vec_ids = np.empty(total_stored, dtype=np.int32)
        self.chat_ids = np.empty(total_stored, dtype=np.int32)
        self.leaf_chat_bits = np.zeros(self.n_leaves, dtype=np.uint64)

        use_disk_offload = (n >= 800_000 and tmp_dir is not None)
        if use_disk_offload:
            td = Path(tmp_dir)
            td.mkdir(parents=True, exist_ok=True)
            mat_path = td / f"_build_mat_{id(self)}.i8"
            rr_path = td / f"_build_rerank_{id(self)}.f16"
            with open(mat_path, "wb") as f_mat:
                for lid, g in enumerate(stored_leaves):
                    s = int(self.leaf_ptr[lid])
                    e = int(self.leaf_ptr[lid + 1])
                    sub = np.asarray(unit_vecs[g], dtype=np.float32)
                    sc = np.maximum(np.max(np.abs(sub), axis=1), 1e-8) / 127.0
                    self.scales[s:e] = sc
                    np.clip(np.rint(sub / sc[:, None]), -127, 127).astype(np.int8).tofile(f_mat)
                    self.vec_ids[s:e] = g
                    cids = chat_ids[g]
                    self.chat_ids[s:e] = cids
                    if len(cids) > 0:
                        self.leaf_chat_bits[lid] = np.bitwise_or.reduce(
                            np.uint64(1) << (cids.astype(np.uint64) & np.uint64(63))
                        )
            self.mat_i8 = np.memmap(mat_path, dtype=np.int8, mode="r", shape=(total_stored, d))
            if unit_vecs.dtype == np.float16:
                self.rerank_f16 = unit_vecs
            else:
                self.rerank_f16 = np.empty((n, d), dtype=np.float16)
                for s in range(0, n, 65536):
                    e = min(n, s + 65536)
                    self.rerank_f16[s:e] = np.asarray(unit_vecs[s:e], dtype=np.float16)
        else:
            self.mat_i8 = np.empty((total_stored, d), dtype=np.int8)
            for lid, g in enumerate(stored_leaves):
                s = int(self.leaf_ptr[lid])
                e = int(self.leaf_ptr[lid + 1])
                sub = np.asarray(unit_vecs[g], dtype=np.float32)
                sc = np.maximum(np.max(np.abs(sub), axis=1), 1e-8) / 127.0
                self.scales[s:e] = sc
                self.mat_i8[s:e] = np.clip(np.rint(sub / sc[:, None]), -127, 127).astype(np.int8)
                self.vec_ids[s:e] = g
                cids = chat_ids[g]
                self.chat_ids[s:e] = cids
                if len(cids) > 0:
                    self.leaf_chat_bits[lid] = np.bitwise_or.reduce(
                        np.uint64(1) << (cids.astype(np.uint64) & np.uint64(63))
                    )
            if unit_vecs.dtype == np.float16:
                self.rerank_f16 = unit_vecs
            else:
                self.rerank_f16 = np.empty((n, d), dtype=np.float16)
                for s in range(0, n, 65536):
                    e = min(n, s + 65536)
                    self.rerank_f16[s:e] = np.asarray(unit_vecs[s:e], dtype=np.float16)

        self._seen_epoch = np.zeros(n, dtype=np.int32)
        self._epoch = 0

        if self.n_leaves > self.direct_leaf_limit:
            self.use_macro = True
            k_macro = min(343, max(49, self.n_leaves // 12))
            m_labels, m_centers = spherical_kmeans(
                centers, k_macro, n_iter=6, rng=np.random.default_rng(self.seed + 11)
            )
            self.macro_centers = m_centers
            m_order = np.argsort(m_labels, kind="mergesort")
            m_sorted = m_labels[m_order]
            counts = np.bincount(m_sorted, minlength=k_macro)
            self.macro_indptr = np.zeros(k_macro + 1, dtype=np.int64)
            np.cumsum(counts, out=self.macro_indptr[1:])
            self.macro_leaf_ids = m_order.astype(np.int32)

            m_ca = np.ones(k_macro, dtype=np.float32)
            m_sa = np.zeros(k_macro, dtype=np.float32)
            leaf_angles = np.arccos(np.clip(self.leaf_cos_alpha, -1.0, 1.0))
            for mid in range(k_macro):
                ms = int(self.macro_indptr[mid])
                me = int(self.macro_indptr[mid + 1])
                if me > ms:
                    lids = self.macro_leaf_ids[ms:me]
                    c_dots = np.clip(centers[lids] @ m_centers[mid], -1.0, 1.0)
                    max_ang = min(float(np.max(np.arccos(c_dots) + leaf_angles[lids])), np.pi)
                    m_ca[mid] = float(np.cos(max_ang))
                    m_sa[mid] = float(np.sin(max_ang))
            self.macro_cos_alpha = m_ca
            self.macro_sin_alpha = m_sa
        else:
            self.use_macro = False

        return self

    def payload_bytes(self) -> int:
        return int(
            self.mat_i8.nbytes
            + self.scales.nbytes
            + self.vec_ids.nbytes
            + self.chat_ids.nbytes
            + self.leaf_centers.nbytes
        )

    def total_ram_bytes(self) -> int:
        total = self.payload_bytes() + self.rerank_f16.nbytes
        if self.leaf_q_axes is not None:
            total += (
                self.leaf_q_axes.nbytes
                + self.leaf_q_rms.nbytes
                + self.leaf_q_max.nbytes
                + self.leaf_rem_max.nbytes
                + self.leaf_rem_1d.nbytes
            )
        if self.bridge_nbrs is not None:
            total += self.bridge_nbrs.nbytes
        return int(total)

    def save_mmap(self, directory: Union[str, Path]) -> Path:
        out = Path(directory)
        out.mkdir(parents=True, exist_ok=True)
        np.asarray(self.mat_i8, dtype=np.int8).tofile(out / "mat.i8")
        np.asarray(self.scales, dtype=np.float32).tofile(out / "scales.f32")
        np.asarray(self.vec_ids, dtype=np.int32).tofile(out / "vec_ids.i32")
        np.asarray(self.chat_ids, dtype=np.int32).tofile(out / "chat_ids.i32")
        np.asarray(self.rerank_f16, dtype=np.float16).tofile(out / "rerank.f16")

        meta_arrays: Dict[str, np.ndarray] = {
            "abtt_mean": self.abtt_mean,
            "leaf_centers": self.leaf_centers,
            "leaf_cos_alpha": self.leaf_cos_alpha,
            "leaf_sin_alpha": self.leaf_sin_alpha,
            "leaf_q_axes": self.leaf_q_axes,
            "leaf_q_rms": self.leaf_q_rms,
            "leaf_q_max": self.leaf_q_max,
            "leaf_rem_max": self.leaf_rem_max,
            "leaf_rem_1d": self.leaf_rem_1d,
            "leaf_drag": self.leaf_drag,
            "leaf_chat_bits": self.leaf_chat_bits,
            "bridge_nbrs": self.bridge_nbrs,
            "leaf_ptr": self.leaf_ptr,
        }
        if self.use_macro:
            meta_arrays["macro_centers"] = self.macro_centers
            meta_arrays["macro_cos_alpha"] = self.macro_cos_alpha
            meta_arrays["macro_sin_alpha"] = self.macro_sin_alpha
            meta_arrays["macro_indptr"] = self.macro_indptr
            meta_arrays["macro_leaf_ids"] = self.macro_leaf_ids
        np.savez(out / "meta.npz", **meta_arrays)

        cfg = {
            "n_docs": self.n_docs,
            "n_stored": self.n_stored,
            "dim": self.dim,
            "n_leaves": self.n_leaves,
            "min_probes": self.min_probes,
            "max_probes": self.max_probes,
            "bnb_eps": self.bnb_eps,
            "z_theta": self.z_theta,
            "rerank_k": self.rerank_k,
            "quad_weight": self.quad_weight,
            "direct_leaf_limit": self.direct_leaf_limit,
            "macro_cov": self.macro_cov,
            "use_macro": self.use_macro,
        }
        (out / "config.json").write_text(json.dumps(cfg, indent=2))
        return out

    @classmethod
    def load_mmap(cls, directory: Union[str, Path]) -> "BHFMMInt8Gen5":
        out = Path(directory)
        cfg = json.loads((out / "config.json").read_text())
        obj = cls(
            min_probes=cfg["min_probes"],
            max_probes=cfg["max_probes"],
            bnb_eps=cfg["bnb_eps"],
            z_theta=cfg["z_theta"],
            rerank_k=cfg["rerank_k"],
            quad_weight=cfg["quad_weight"],
            direct_leaf_limit=cfg["direct_leaf_limit"],
            macro_cov=cfg["macro_cov"],
        )
        obj.n_docs = cfg["n_docs"]
        obj.n_stored = cfg["n_stored"]
        obj.dim = cfg["dim"]
        obj.n_leaves = cfg["n_leaves"]
        obj.use_macro = cfg["use_macro"]

        meta = np.load(out / "meta.npz")
        for k in (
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
        ):
            setattr(obj, k, np.ascontiguousarray(meta[k]))
        if obj.use_macro:
            for k in (
                "macro_centers",
                "macro_cos_alpha",
                "macro_sin_alpha",
                "macro_indptr",
                "macro_leaf_ids",
            ):
                setattr(obj, k, np.ascontiguousarray(meta[k]))

        obj.mat_i8 = np.memmap(out / "mat.i8", dtype=np.int8, mode="r", shape=(obj.n_stored, obj.dim))
        obj.scales = np.memmap(out / "scales.f32", dtype=np.float32, mode="r", shape=(obj.n_stored,))
        obj.vec_ids = np.memmap(out / "vec_ids.i32", dtype=np.int32, mode="r", shape=(obj.n_stored,))
        obj.chat_ids = np.memmap(out / "chat_ids.i32", dtype=np.int32, mode="r", shape=(obj.n_stored,))
        obj.rerank_f16 = np.memmap(out / "rerank.f16", dtype=np.float16, mode="r", shape=(obj.n_docs, obj.dim))
        obj._seen_epoch = np.zeros(obj.n_docs, dtype=np.int32)
        obj._epoch = 0
        return obj

    def _compute_multipole_bounds(
        self, pre_lids: np.ndarray, pre_sims: np.ndarray, pre_scores: np.ndarray, q: np.ndarray
    ) -> Tuple[np.ndarray, np.ndarray]:
        ca = self.leaf_cos_alpha[pre_lids]
        sa = self.leaf_sin_alpha[pre_lids]
        sin_psi = np.sqrt(np.maximum(0.0, 1.0 - pre_sims * pre_sims))
        ub_cap = np.where(pre_sims >= ca, 1.0, pre_sims * ca + sin_psi * sa)

        q_proj = self.leaf_q_axes[pre_lids] @ q
        p0 = q_proj[:, 0]
        p1 = q_proj[:, 1]
        q_rem = np.sqrt(np.maximum(0.0, 1.0 - pre_sims * pre_sims - p0 * p0 - p1 * p1))

        rms0 = self.leaf_q_rms[pre_lids, 0]
        rms1 = self.leaf_q_rms[pre_lids, 1]
        sigma_eff = np.sqrt(
            (p0 * rms0) ** 2 + (p1 * rms1) ** 2 + (q_rem * self.leaf_rem_1d[pre_lids]) ** 2
        )

        ub_quad = (
            np.maximum(pre_sims, pre_sims * ca)
            + np.abs(p0) * self.leaf_q_max[pre_lids, 0]
            + np.abs(p1) * self.leaf_q_max[pre_lids, 1]
            + q_rem * self.leaf_rem_max[pre_lids]
        )
        ub_spec = pre_sims + self.z_theta * sigma_eff
        ub = np.minimum(ub_cap, np.minimum(ub_quad, ub_spec))

        rank_scores = pre_scores + self.quad_weight * (np.abs(p0) * rms0 + np.abs(p1) * rms1)
        return rank_scores, ub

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
            probe_budget = max(self.min_probes, min(len(sorted_lids), probe_budget))
            min_p = min(self.min_probes, probe_budget)

        suf_ub = np.maximum.accumulate(sorted_ub[::-1])[::-1]

        self._epoch += 1
        if self._epoch >= 2_000_000_000:
            self._seen_epoch.fill(0)
            self._epoch = 1
        ep = self._epoch
        seen = self._seen_epoch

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
        for idx in range(probe_budget):
            if idx >= min_p and not selective:
                if float(suf_ub[idx]) + bnb_eps < running_tau:
                    break
            lid = int(sorted_lids[idx])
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
            fresh = seen[vids] != ep
            if not np.any(fresh):
                continue
            if not np.all(fresh):
                vids = vids[fresh]
                sc_vec = sc_vec[fresh]
            seen[vids] = ep
            cand_ids_list.append(vids)
            cand_scores_list.append(sc_vec)

            if idx >= min_p - 1 and not selective:
                if idx == min_p - 1 and cand_scores_list:
                    init_sc = np.concatenate(cand_scores_list)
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

        if n_sync <= 0.48 and self.bridge_k > 0:
            probed_set = set(sorted_lids[:probed_count].tolist())
            br_cands: List[int] = []
            for p_idx in range(min(3, len(sorted_lids))):
                plid = int(sorted_lids[p_idx])
                for b in self.bridge_nbrs[plid]:
                    bi = int(b)
                    if bi >= 0 and bi not in probed_set:
                        if bloom_mask is not None and (self.leaf_chat_bits[bi] & bloom_mask) == 0:
                            continue
                        probed_set.add(bi)
                        br_cands.append(bi)
                        if len(br_cands) >= 2:
                            break
                if len(br_cands) >= 2:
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
                fresh = seen[vids] != ep
                if not np.any(fresh):
                    continue
                if not np.all(fresh):
                    vids = vids[fresh]
                    sc_vec = sc_vec[fresh]
                seen[vids] = ep
                cand_ids_list.append(vids)
                cand_scores_list.append(sc_vec)

        if not cand_ids_list:
            return np.empty(0, dtype=np.int32), np.empty(0, dtype=np.float32), scanned

        all_ids = np.concatenate(cand_ids_list)
        all_scores = np.concatenate(cand_scores_list)

        rr_k = min(max(self.rerank_k, top_k), len(all_ids))
        if len(all_ids) > rr_k:
            top_pos = np.argpartition(-all_scores, rr_k - 1)[:rr_k]
            rr_ids = all_ids[top_pos]
        else:
            rr_ids = all_ids

        exact_scores = self.rerank_f16[rr_ids].astype(np.float32) @ q
        k_out = min(top_k, len(rr_ids))
        if len(rr_ids) > k_out:
            out_pos = np.argpartition(-exact_scores, k_out - 1)[:k_out]
            out_pos = out_pos[np.argsort(-exact_scores[out_pos])]
        else:
            out_pos = np.argsort(-exact_scores)
        return rr_ids[out_pos], exact_scores[out_pos], scanned
