"""Generation 7 Agent 7 — KadanoffBakerSIMDPDX74 (Strict 74.0 B/vec, 0% Duplication).

Breeds Gen 6's Kadanoff-Baker 74.0 B/v PDX (32B 4-bit Baker-folded head + 40B 1-bit tail
+ 2B float16 scale) with:
  1. Compiled C/ctypes SIMD Kernels (`pdx_tail_simd.c`, auto-compiled via
     `gcc -O3 -march=native -shared -fPIC` with seamless pure-NumPy fallback):
     - Zero-copy CSR 4-bit head scorer via L1-resident 32x256 float32 LUT (unfiltered &
       64-bit chat bitmask filtered).
     - 40-byte 1-bit tail scorer via L1-resident 40x256 Byte-LUT + F16C scale + prefetch.
     - Stage-3 exact float16 rerank dot product via AVX-512 / AVX2+F16C+FMA.
  2. Anisotropy Ionization Knot Gating:
     - Detects low centroid margin `delta_24 = f_top - f_24` (ionized anisotropic cones)
       vs crystallized clusters (`delta_24 >= 0.28`).
     - Smoothly gates probe budget, knotted leaf bridge walking (1-hop & 2-hop Voronoi
       boundary bridges), head-prune retention, and Stage-3 rerank budget.
  3. Exact `save_mmap` / `load_mmap` parity and strict 74.0 B/v hot payload.
"""
from __future__ import annotations

import ctypes
import json
import math
import os
import subprocess
import threading
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np

ALEPH_U = (300_000_000.0 - 299_792_458.0) / 299_792_458.0  # ~6.922855e-4

_BITS_U8 = np.unpackbits(np.arange(256, dtype=np.uint8)[:, None], axis=1, bitorder="little")
_BYTE_SIGNS_LE = (2.0 * _BITS_U8.astype(np.float32) - 1.0)  # (256, 8)

_SIMD_LIB: Optional[ctypes.CDLL] = None
_SIMD_LOAD_ATTEMPTED: bool = False
_SIMD_LOAD_LOCK = threading.Lock()


def _load_simd_lib() -> Optional[ctypes.CDLL]:
    """Auto-compile (if needed) and load libpdx_tail_simd.so; return None if unavailable."""
    global _SIMD_LIB, _SIMD_LOAD_ATTEMPTED
    if _SIMD_LOAD_ATTEMPTED:
        return _SIMD_LIB
    with _SIMD_LOAD_LOCK:
        if _SIMD_LOAD_ATTEMPTED:
            return _SIMD_LIB
        _SIMD_LOAD_ATTEMPTED = True

        here = Path(__file__).resolve().parent
        c_src = here / "pdx_tail_simd.c"
        so_path = here / "libpdx_tail_simd.so"

        need_compile = not so_path.exists()
        if not need_compile and c_src.exists():
            if c_src.stat().st_mtime > so_path.stat().st_mtime:
                need_compile = True

        if need_compile and c_src.exists():
            tmp_so = here / f"libpdx_tail_simd.{os.getpid()}.tmp.so"
            try:
                subprocess.run(
                    [
                        "gcc",
                        "-O3",
                        "-march=native",
                        "-Wall",
                        "-Wextra",
                        "-shared",
                        "-fPIC",
                        str(c_src),
                        "-o",
                        str(tmp_so),
                    ],
                    check=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                os.replace(tmp_so, so_path)
            except (FileNotFoundError, subprocess.SubprocessError, OSError):
                try:
                    if tmp_so.exists():
                        tmp_so.unlink()
                except OSError:
                    pass
                _SIMD_LIB = None
                return None

        if not so_path.exists():
            _SIMD_LIB = None
            return None

        try:
            lib = ctypes.CDLL(str(so_path))
            c_u8_p = ctypes.POINTER(ctypes.c_uint8)
            c_u16_p = ctypes.POINTER(ctypes.c_uint16)
            c_i32_p = ctypes.POINTER(ctypes.c_int32)
            c_i64_p = ctypes.POINTER(ctypes.c_int64)
            c_f32_p = ctypes.POINTER(ctypes.c_float)

            lib.pdx_score_head_csr_unfiltered.argtypes = [
                c_u8_p, c_i64_p, c_i32_p, ctypes.c_int32,
                c_i32_p, c_f32_p, ctypes.c_int32,
                c_f32_p, c_f32_p, ctypes.c_float,
                c_i32_p, c_f32_p,
                ctypes.c_int32, ctypes.c_int32, ctypes.c_int32,
            ]
            lib.pdx_score_head_csr_unfiltered.restype = ctypes.c_int32

            lib.pdx_score_head_csr_filtered.argtypes = [
                c_u8_p, c_i64_p, c_i32_p, ctypes.c_int32,
                c_i32_p, ctypes.c_uint64,
                c_i32_p, c_f32_p, ctypes.c_int32,
                c_f32_p, c_f32_p, ctypes.c_float,
                c_i32_p, c_f32_p,
                ctypes.c_int32, ctypes.c_int32, ctypes.c_int32,
            ]
            lib.pdx_score_head_csr_filtered.restype = ctypes.c_int32

            lib.pdx_score_tail_lut.argtypes = [
                c_u8_p, c_u16_p, c_f32_p,
                c_i32_p, c_f32_p, ctypes.c_int32,
                c_f32_p,
            ]
            lib.pdx_score_tail_lut.restype = None

            lib.pdx_rerank_f16_dot.argtypes = [
                c_u16_p, c_f32_p, c_i32_p,
                ctypes.c_int32, ctypes.c_int32, c_f32_p,
            ]
            lib.pdx_rerank_f16_dot.restype = None

            _SIMD_LIB = lib
        except (OSError, AttributeError):
            _SIMD_LIB = None
        return _SIMD_LIB


def _norm_rows(x: np.ndarray) -> np.ndarray:
    n = np.linalg.norm(x, axis=1, keepdims=True)
    return x / np.maximum(n, 1e-8)


def _norm_vec(v: np.ndarray) -> np.ndarray:
    n = float(np.linalg.norm(v))
    return v / n if n > 1e-8 else v


def law_of_opposition_abtt_chunked(
    vecs: np.ndarray,
    chunk_size: int = 65536,
    out_dtype=np.float32,
    out_mmap_path: Optional[str] = None,
) -> Tuple[np.ndarray, np.ndarray]:
    n, d = vecs.shape
    mean_acc = np.zeros(d, dtype=np.float64)
    for s in range(0, n, chunk_size):
        e = min(n, s + chunk_size)
        mean_acc += vecs[s:e].astype(np.float32, copy=False).sum(axis=0, dtype=np.float64)
    mu = (mean_acc / float(max(1, n))).astype(np.float32)

    if out_mmap_path is not None:
        os.makedirs(os.path.dirname(out_mmap_path) or ".", exist_ok=True)
        out = np.memmap(out_mmap_path, dtype=out_dtype, mode="w+", shape=(n, d))
    else:
        out = np.empty((n, d), dtype=out_dtype)
    for s in range(0, n, chunk_size):
        e = min(n, s + chunk_size)
        blk = vecs[s:e].astype(np.float32, copy=False) - mu
        norms = np.linalg.norm(blk, axis=1, keepdims=True)
        blk /= np.maximum(norms, 1e-8)
        out[s:e] = blk.astype(out_dtype, copy=False)
    if out_mmap_path is not None:
        out.flush()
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
            c0 = _norm_vec(c.mean(axis=0))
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
        sim = fit_v @ centers[j]
        max_sim = np.maximum(max_sim, sim)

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
    max_leaf_size: int = 330,
    min_leaf_size: int = 24,
    seed: int = 42,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """2-tier 7^d spherical k-means + Law-of-Half split + tiny-leaf merge + post-split 1-pass global polish."""
    n, d = unit_vecs.shape
    k1 = min(49, max(7, int(round(math.sqrt(max(49, n / max(1, max_leaf_size)))))))
    k1 = min(49, max(7, k1))

    _, l1 = _spherical_kmeans(unit_vecs, k1, n_iter=10, seed=seed, sample_cap=20000)

    leaf_lists: List[np.ndarray] = []
    leaf_centers_list: List[np.ndarray] = []

    for g in range(k1):
        mask_idx = np.where(l1 == g)[0]
        if len(mask_idx) == 0:
            continue
        if len(mask_idx) <= int(1.4 * max_leaf_size):
            sub_v = unit_vecs[mask_idx].astype(np.float32, copy=False)
            cen = _norm_vec(sub_v.mean(axis=0))
            leaf_lists.append(mask_idx.astype(np.int32))
            leaf_centers_list.append(cen)
        else:
            k2 = min(49, max(2, int(math.ceil(len(mask_idx) / float(max_leaf_size)))))
            sub_v = unit_vecs[mask_idx]
            c2, l2 = _spherical_kmeans(sub_v, k2, n_iter=8, seed=seed + g + 1, sample_cap=12000)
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
            sub_v = unit_vecs[idxs]
            cs, ls = _spherical_kmeans(sub_v, k_sp, n_iter=7, seed=seed + idx_ptr * 13, sample_cap=8192)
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
            sv = _norm_vec(unit_vecs[sl].astype(np.float32, copy=False).mean(axis=0))
            best_b = int(np.argmax(bc_arr @ sv))
            big_lists[best_b] = np.concatenate([big_lists[best_b], sl])
        final_lists = big_lists
        final_centers = big_cens

    n_leaves = len(final_lists)
    centers = _norm_rows(np.asarray(final_centers, dtype=np.float32))

    assign = np.empty(n, dtype=np.int32)
    chunk_p = 16384 if n_leaves <= 1600 else 8192
    for s in range(0, n, chunk_p):
        e = min(n, s + chunk_p)
        vb = unit_vecs[s:e].astype(np.float32, copy=False)
        assign[s:e] = np.argmax(vb @ centers.T, axis=1).astype(np.int32)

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


def aggregate_rg_level(
    child_spins: np.ndarray,
    child_weights: np.ndarray,
    child_vars: np.ndarray,
    child_asym: Optional[np.ndarray],
    groups: List[np.ndarray],
    local_rank: int = 2,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Bottom-up Kadanoff-Baker RG coarse-graining with folded Baker asymmetry."""
    m = len(groups)
    d = child_spins.shape[1]
    spins = np.zeros((m, d), dtype=np.float32)
    subs = np.zeros((m, local_rank, d), dtype=np.float32)
    stds = np.zeros((m, local_rank), dtype=np.float32)
    res = np.zeros(m, dtype=np.float32)
    cos_r = np.zeros(m, dtype=np.float32)
    sin_r = np.zeros(m, dtype=np.float32)
    asym_vec = np.zeros((m, d), dtype=np.float32)

    for bi, cids in enumerate(groups):
        cs = child_spins[cids]
        cw = child_weights[cids]
        tw = float(np.sum(cw))
        w_norm = cw / max(tw, 1.0)
        ps = _norm_vec(np.sum(cs * cw[:, None], axis=0))
        delta = (cs - (cs @ ps)[:, None] * ps[None, :]) * np.sqrt(w_norm)[:, None]
        r = min(local_rank, cids.size - 1, d)
        if r > 0:
            _, sv, vt = np.linalg.svd(delta, full_matrices=False)
            subs[bi, :r] = vt[:r].astype(np.float32)
            stds[bi, :r] = sv[:r].astype(np.float32)
        inter_v = float(np.sum(delta * delta))
        exp_v = float(np.sum(stds[bi].astype(np.float64) ** 2))
        intra_v = float(np.sum(w_norm * child_vars[cids]))
        res[bi] = float(np.sqrt(max(0.0, inter_v - exp_v + intra_v)))
        spins[bi] = ps
        ms = float(np.clip(np.min(cs @ ps), -1.0, 1.0))
        cos_r[bi] = ms
        sin_r[bi] = float(np.sqrt(max(0.0, 1.0 - ms * ms)))
        if child_asym is not None:
            asym_vec[bi] = np.sum(child_asym[cids] * w_norm[:, None], axis=0)
    return spins, subs, stds, res, cos_r, sin_r, asym_vec


def build_kadanoff_rg_hierarchy(
    centers: np.ndarray,
    leaf_sizes: np.ndarray,
    leaf_vars: np.ndarray,
    leaf_asym: np.ndarray,
    n_l1_blocks: int = 49,
    local_rank: int = 2,
    seed: int = 42,
) -> dict:
    """Builds 2-level Kadanoff-Baker RG hierarchy (49 L1 -> 343 L2 -> leaves)."""
    n_leaves = centers.shape[0]
    n_l1 = min(n_l1_blocks, max(7, n_leaves // 12))
    _, l_to_l1 = _spherical_kmeans(centers, n_l1, n_iter=8, seed=seed + 101, sample_cap=n_leaves)

    l1_children_lists: List[np.ndarray] = []
    l2_leaves_lists: List[np.ndarray] = []
    for b1 in range(n_l1):
        lids1 = np.flatnonzero(l_to_l1 == b1).astype(np.int32)
        if lids1.size == 0:
            continue
        k_sub = min(7, max(1, lids1.size // 3))
        cids: List[int] = []
        if k_sub > 1:
            _, l_to_l2 = _spherical_kmeans(centers[lids1], k_sub, n_iter=6, seed=seed + 200 + b1, sample_cap=len(lids1))
            for j in range(k_sub):
                sub_lids = lids1[l_to_l2 == j]
                if sub_lids.size > 0:
                    cids.append(len(l2_leaves_lists))
                    l2_leaves_lists.append(sub_lids)
        else:
            cids.append(len(l2_leaves_lists))
            l2_leaves_lists.append(lids1)
        if cids:
            l1_children_lists.append(np.array(cids, dtype=np.int32))

    n_l1_eff = len(l1_children_lists)
    n_l2_eff = len(l2_leaves_lists)
    leaf_weights = leaf_sizes.astype(np.float32)

    l2_spins, l2_subs, l2_stds, l2_res, l2_cos, l2_sin, l2_asym = aggregate_rg_level(
        centers, leaf_weights, leaf_vars, leaf_asym, l2_leaves_lists, local_rank
    )
    l2_weights = np.array([float(np.sum(leaf_weights[lids])) for lids in l2_leaves_lists], dtype=np.float32)
    l2_vars = l2_res * l2_res
    l1_spins, l1_subs, l1_stds, l1_res, l1_cos, l1_sin, l1_asym = aggregate_rg_level(
        l2_spins, l2_weights, l2_vars, l2_asym, l1_children_lists, local_rank
    )

    l1_indptr = np.zeros(n_l1_eff + 1, dtype=np.int64)
    np.cumsum([len(c) for c in l1_children_lists], out=l1_indptr[1:])
    l1_children = np.concatenate(l1_children_lists).astype(np.int32)

    l2_indptr = np.zeros(n_l2_eff + 1, dtype=np.int64)
    np.cumsum([len(c) for c in l2_leaves_lists], out=l2_indptr[1:])
    l2_leaves = np.concatenate(l2_leaves_lists).astype(np.int32)

    return {
        "n_l1": n_l1_eff,
        "n_l2": n_l2_eff,
        "l1_spins": l1_spins,
        "l1_subs": l1_subs,
        "l1_stds": l1_stds,
        "l1_res": l1_res,
        "l1_cos": l1_cos,
        "l1_sin": l1_sin,
        "l1_asym": l1_asym,
        "l1_indptr": l1_indptr,
        "l1_children": l1_children,
        "l2_spins": l2_spins,
        "l2_subs": l2_subs,
        "l2_stds": l2_stds,
        "l2_res": l2_res,
        "l2_cos": l2_cos,
        "l2_sin": l2_sin,
        "l2_asym": l2_asym,
        "l2_indptr": l2_indptr,
        "l2_leaves": l2_leaves,
    }


def compute_leaf_stats_and_bridges(
    unit_vecs: np.ndarray,
    csr_ids: np.ndarray,
    csr_offsets: np.ndarray,
    centers: np.ndarray,
    dual_margin: float = 0.055,
    bridge_k: int = 8,
    unit_is_csr: bool = False,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    d = unit_vecs.shape[1]
    n_leaves = centers.shape[0]

    cos_alpha = np.ones(n_leaves, dtype=np.float32)
    sin_alpha = np.zeros(n_leaves, dtype=np.float32)
    leaf_vars = np.zeros(n_leaves, dtype=np.float32)
    q_axes = np.zeros((n_leaves, 2, d), dtype=np.float32)
    q_rms = np.zeros((n_leaves, 2), dtype=np.float32)
    leaf_asym = np.zeros((n_leaves, d), dtype=np.float32)

    c_sims = centers @ centers.T
    np.fill_diagonal(c_sims, -2.0)
    top_nbr_k = min(32, max(1, n_leaves - 1))
    top_nbrs = np.argpartition(-c_sims, top_nbr_k - 1, axis=1)[:, :top_nbr_k]

    bcounts: List[Dict[int, float]] = [{} for _ in range(n_leaves)]
    rng = np.random.default_rng(7)

    for lid in range(n_leaves):
        s, e = int(csr_offsets[lid]), int(csr_offsets[lid + 1])
        if e <= s:
            continue
        if unit_is_csr:
            sub = unit_vecs[s:e].astype(np.float32, copy=False)
        else:
            sub = unit_vecs[csr_ids[s:e]].astype(np.float32, copy=False)
        c = centers[lid]
        dots = sub @ c
        ca = float(np.clip(dots.min(), -1.0, 1.0))
        cos_alpha[lid] = ca
        sin_alpha[lid] = math.sqrt(max(0.0, 1.0 - ca * ca))

        res = sub - np.outer(dots, c)
        leaf_vars[lid] = float(np.mean(np.sum(res * res, axis=1)))

        n_sub = e - s
        if n_sub >= 4:
            v0 = rng.normal(size=d).astype(np.float32)
            v0 -= float(v0 @ c) * c
            v0 /= max(float(np.linalg.norm(v0)), 1e-8)
            for _ in range(2):
                p = res @ v0
                v0 = res.T @ p
                v0 -= float(v0 @ c) * c
                n0 = float(np.linalg.norm(v0))
                if n0 > 1e-8:
                    v0 /= n0
            p0 = res @ v0
            q_axes[lid, 0] = v0
            q_rms[lid, 0] = float(np.sqrt(np.mean(p0 * p0)))
            skew0 = float(np.mean(np.where(p0 >= 0.0, 1.0, -1.0) * np.abs(p0)))
            leaf_asym[lid] = skew0 * v0

            res2 = res - np.outer(p0, v0)
            v1 = rng.normal(size=d).astype(np.float32)
            v1 -= float(v1 @ c) * c + float(v1 @ v0) * v0
            v1 /= max(float(np.linalg.norm(v1)), 1e-8)
            for _ in range(2):
                p = res2 @ v1
                v1 = res2.T @ p
                v1 -= float(v1 @ c) * c + float(v1 @ v0) * v0
                n1 = float(np.linalg.norm(v1))
                if n1 > 1e-8:
                    v1 /= n1
            p1 = res2 @ v1
            q_axes[lid, 1] = v1
            q_rms[lid, 1] = float(np.sqrt(np.mean(p1 * p1)))

        nbrs = top_nbrs[lid]
        nsims = sub @ centers[nbrs].T
        best_j = np.argmax(nsims, axis=1)
        best_nsim = nsims[np.arange(n_sub), best_j]
        margins = dots - best_nsim
        mask = margins < dual_margin
        if np.any(mask):
            hit_pos = np.where(mask)[0]
            for hp in hit_pos:
                nb = int(nbrs[best_j[hp]])
                w = float(np.exp(-max(0.0, float(margins[hp])) / 0.035))
                bcounts[lid][nb] = bcounts[lid].get(nb, 0.0) + w
                bcounts[nb][lid] = bcounts[nb].get(lid, 0.0) + w

    bridge_nbrs = np.full((n_leaves, bridge_k), -1, dtype=np.int32)
    for lid in range(n_leaves):
        if bcounts[lid]:
            top_b = sorted(bcounts[lid].items(), key=lambda kv: -kv[1])[:bridge_k]
            for j, (nb, _) in enumerate(top_b):
                bridge_nbrs[lid, j] = nb
    return cos_alpha, sin_alpha, leaf_vars, q_axes, q_rms, bridge_nbrs, leaf_asym


class KadanoffBakerSIMDPDX74:
    """Gen 7 Agent 7: Kadanoff-Baker 74.0 B/v PDX + Compiled C/ctypes SIMD Tail + Ionization Knot Gating."""

    def __init__(
        self,
        max_leaf_size: int = 330,
        direct_leaf_limit: int = 1200,
        n_l1_blocks: int = 49,
        l1_probes: Optional[int] = None,
        l2_probes: Optional[int] = None,
        min_probes: Optional[int] = None,
        max_probes: Optional[int] = None,
        ion_max_probes: int = 56,
        ion_bridge_extra: int = 10,
        ion_margin_hi: float = 0.28,
        ion_margin_lo: float = 0.14,
        bridge_k: int = 8,
        bridge_extra: int = 3,
        head_keep_frac: float = 0.65,
        ion_head_keep_frac: float = 0.40,
        rerank_k: Optional[int] = None,
        ion_rerank_k: int = 560,
        quad_weight: float = 0.18,
        local_rank: int = 2,
        baker_bits: int = 2,
        use_c_simd: bool = True,
        seed: int = 42,
    ):
        self.max_leaf_size = max_leaf_size
        self.direct_leaf_limit = direct_leaf_limit
        self.n_l1_blocks = n_l1_blocks
        self.l1_probes = l1_probes
        self.l2_probes = l2_probes
        self.min_probes = min_probes
        self.max_probes = max_probes
        self.ion_max_probes = ion_max_probes
        self.ion_bridge_extra = ion_bridge_extra
        self.ion_margin_hi = ion_margin_hi
        self.ion_margin_lo = ion_margin_lo
        self.bridge_k = bridge_k
        self.bridge_extra = bridge_extra
        self.head_keep_frac = head_keep_frac
        self.ion_head_keep_frac = ion_head_keep_frac
        self.rerank_k = rerank_k
        self._rr_k = rerank_k if rerank_k is not None else 440
        self.ion_rerank_k = ion_rerank_k
        self.quad_weight = quad_weight
        self.local_rank = local_rank
        self.baker_bits = baker_bits
        self.n_baker = 1 << baker_bits
        self.use_c_simd = use_c_simd
        self.seed = seed

        self.use_rg = False
        self.rg: Optional[dict] = None
        self.chat_ids: Optional[np.ndarray] = None
        self._pos_buf: Optional[np.ndarray] = None
        self._step_vec: Optional[np.ndarray] = None
        self._simd: Optional[ctypes.CDLL] = _load_simd_lib() if use_c_simd else None

        # Thread-local C-SIMD scratch buffers (prevents concurrent search() races)
        self._tls = threading.local()
        self._buf_cap: int = 0
        self._c_pos_buf: Optional[np.ndarray] = None
        self._c_head_buf: Optional[np.ndarray] = None
        self._c_tail_buf: Optional[np.ndarray] = None
        self._c_rr_buf: Optional[np.ndarray] = None

    @property
    def c_simd_active(self) -> bool:
        return self.use_c_simd and (self._simd is not None)

    def set_c_simd(self, enabled: bool) -> bool:
        """Toggle C/SIMD backend on an already-fitted or loaded index."""
        self.use_c_simd = bool(enabled)
        self._simd = _load_simd_lib() if self.use_c_simd else None
        return self.c_simd_active

    def _resolve_probe_params(self) -> Tuple[int, int, int, int]:
        scale = max(0.0, math.log2(max(256, self.n_leaves) / 512.0))
        min_p = self.min_probes if self.min_probes is not None else int(round(16 + 4.0 * scale))
        max_p = self.max_probes if self.max_probes is not None else int(round(28 + 8.0 * scale))
        l1_p = self.l1_probes if self.l1_probes is not None else min(49, int(round(36 + 1.5 * scale)))
        l2_p = self.l2_probes if self.l2_probes is not None else int(round(150 + 12.0 * scale))
        if self.rerank_k is None:
            self._rr_k = int(round(380 + 80.0 * scale))
        return min_p, max_p, l1_p, l2_p

    def _init_search_caches(self) -> None:
        self._pos_buf = np.arange(self.n_vecs, dtype=np.int32)
        sv = np.empty(64, dtype=np.float32)
        sv[: self.baker_bits] = self.head_clip[: self.baker_bits] / 15.0
        sv[self.baker_bits :] = (2.0 * self.head_clip[self.baker_bits :]) / 15.0
        self._step_vec = sv
        self._ensure_c_buffers(min(self.n_vecs, 65536))

    def _ensure_c_buffers(self, needed: int):
        tls = getattr(self, "_tls", None)
        if tls is None:
            tls = threading.local()
            self._tls = tls
        cur_cap = getattr(tls, "buf_cap", 0)
        pos_buf = getattr(tls, "c_pos_buf", None)
        if needed <= cur_cap and pos_buf is not None:
            return tls.c_pos_buf, tls.c_head_buf, tls.c_tail_buf, tls.c_rr_buf
        cap = max(needed, max(65536, cur_cap * 2))
        tls.buf_cap = cap
        tls.c_pos_buf = np.empty(cap, dtype=np.int32)
        tls.c_head_buf = np.empty(cap, dtype=np.float32)
        tls.c_tail_buf = np.empty(cap, dtype=np.float32)
        tls.c_rr_buf = np.empty(max(2048, self.ion_rerank_k + 256), dtype=np.float32)
        return tls.c_pos_buf, tls.c_head_buf, tls.c_tail_buf, tls.c_rr_buf

    def fit(
        self,
        vecs: np.ndarray,
        chat_ids: Optional[np.ndarray] = None,
        unit_vecs_pre: Optional[np.ndarray] = None,
        mu_pre: Optional[np.ndarray] = None,
        mmap_rerank_path: Optional[str] = None,
    ) -> "KadanoffBakerSIMDPDX74":
        n, d = vecs.shape
        assert d == 384, "KadanoffBakerSIMDPDX74 requires 384-d vectors"
        self.n_vecs = n
        self.dim = d
        if unit_vecs_pre is not None and mu_pre is not None:
            unit_vecs = unit_vecs_pre
            self.mu_abtt = mu_pre
        else:
            unit_vecs, self.mu_abtt = law_of_opposition_abtt_chunked(
                vecs, out_dtype=np.float16 if n >= 800000 else np.float32
            )

        assign, self.leaf_centers, leaf_sizes = build_7d_polished_leaves(
            unit_vecs, max_leaf_size=self.max_leaf_size, min_leaf_size=24, seed=self.seed
        )
        self.n_leaves = self.leaf_centers.shape[0]

        # Residual PCA (64-d) + QR-Orthogonal Tail Rotation (320-d)
        rng = np.random.default_rng(self.seed + 99)
        samp_n = min(16384, n)
        samp_ids = rng.choice(n, size=samp_n, replace=False)
        samp_lids = assign[samp_ids]
        samp_res = unit_vecs[samp_ids].astype(np.float32, copy=False) - self.leaf_centers[samp_lids]
        cov = (samp_res.T @ samp_res) / float(samp_n)
        _, eigvecs = np.linalg.eigh(cov.astype(np.float64))
        pca_basis = eigvecs[:, ::-1].astype(np.float32)
        q_rand, _ = np.linalg.qr(rng.standard_normal((d - 64, d - 64)).astype(np.float32))
        rot = np.empty((d, d), dtype=np.float32)
        rot[:, :64] = pca_basis[:, :64]
        rot[:, 64:] = pca_basis[:, 64:] @ q_rand
        self.rot = rot

        # Compute Baker coarse bits b_0..b_{M-1} on top M PCA residual coordinates
        rot_m = rot[:, : self.baker_bits].copy()
        baker_code = np.empty(n, dtype=np.uint8)
        for s in range(0, n, 65536):
            e = min(n, s + 65536)
            vb = unit_vecs[s:e].astype(np.float32, copy=False)
            lids_b = assign[s:e]
            proj_m = (vb - self.leaf_centers[lids_b]) @ rot_m
            code = np.zeros(e - s, dtype=np.uint8)
            for j in range(self.baker_bits):
                code |= ((proj_m[:, j] >= 0.0).astype(np.uint8) << j)
            baker_code[s:e] = code

        # Sort CSR by (leaf_id, baker_code) so each Baker sub-cell is CSR-contiguous
        sort_key = assign.astype(np.int64) * self.n_baker + baker_code.astype(np.int64)
        order = np.argsort(sort_key, kind="mergesort")
        self.csr_ids = order.astype(np.int32)
        sorted_lids = assign[order]
        sorted_subkeys = sort_key[order]

        counts = np.bincount(sorted_lids, minlength=self.n_leaves)
        self.csr_offsets = np.zeros(self.n_leaves + 1, dtype=np.int64)
        self.csr_offsets[1:] = np.cumsum(counts)
        self.leaf_drag = (ALEPH_U * np.log1p(counts.astype(np.float32))).astype(np.float32)

        sub_counts = np.bincount(sorted_subkeys, minlength=self.n_leaves * self.n_baker)
        self.baker_sub_counts = np.ascontiguousarray(
            sub_counts.reshape(self.n_leaves, self.n_baker).astype(np.int32)
        )

        # Build CSR-contiguous rerank_f16 first
        if mmap_rerank_path is not None:
            os.makedirs(os.path.dirname(mmap_rerank_path) or ".", exist_ok=True)
            self.rerank_f16 = np.memmap(mmap_rerank_path, dtype=np.float16, mode="w+", shape=(n, d))
        else:
            self.rerank_f16 = np.empty((n, d), dtype=np.float16)
        for s in range(0, n, 65536):
            e = min(n, s + 65536)
            self.rerank_f16[s:e] = unit_vecs[self.csr_ids[s:e]].astype(np.float16, copy=False)
        if mmap_rerank_path is not None:
            self.rerank_f16.flush()

        (
            self.cos_alpha,
            self.sin_alpha,
            leaf_vars,
            self.quad_axes,
            self.quad_sigmas,
            self.bridges,
            leaf_asym,
        ) = compute_leaf_stats_and_bridges(
            self.rerank_f16, self.csr_ids, self.csr_offsets, self.leaf_centers,
            dual_margin=0.055, bridge_k=self.bridge_k, unit_is_csr=True
        )

        self.leaf_chat_bits = np.zeros(self.n_leaves, dtype=np.uint64)
        if chat_ids is not None:
            self.chat_ids = np.asarray(chat_ids, dtype=np.int32)
            self.csr_chat_ids = np.ascontiguousarray(self.chat_ids[self.csr_ids])
            for lid in range(self.n_leaves):
                s, e = int(self.csr_offsets[lid]), int(self.csr_offsets[lid + 1])
                if e > s:
                    cids = self.csr_chat_ids[s:e]
                    self.leaf_chat_bits[lid] = np.bitwise_or.reduce(
                        np.uint64(1) << (cids.astype(np.uint64) & np.uint64(63))
                    )
        else:
            self.chat_ids = None
            self.csr_chat_ids = None

        if self.n_leaves > self.direct_leaf_limit:
            self.use_rg = True
            self.rg = build_kadanoff_rg_hierarchy(
                self.leaf_centers, counts, leaf_vars, leaf_asym,
                n_l1_blocks=self.n_l1_blocks, local_rank=self.local_rank, seed=self.seed
            )
        else:
            self.use_rg = False
            self.rg = None

        samp_rot_head = samp_res @ rot[:, :64]
        head_std = np.std(samp_rot_head, axis=0)
        self.head_clip = np.maximum(3.2 * head_std, 1e-6).astype(np.float32)

        # Quantize in CSR order (strict 74.0 B/vec: 32 + 40 + 2)
        self.packed_head = np.empty((n, 32), dtype=np.uint8)
        self.packed_tail = np.empty((n, 40), dtype=np.uint8)
        self.tail_scale = np.empty(n, dtype=np.float16)

        inv_step = (15.0 / (2.0 * self.head_clip)).astype(np.float32)
        inv_step_baker = (15.0 / self.head_clip[: self.baker_bits]).astype(np.float32)
        for s in range(0, n, 65536):
            e = min(n, s + 65536)
            vb = self.rerank_f16[s:e].astype(np.float32, copy=False)
            res = vb - self.leaf_centers[sorted_lids[s:e]]
            r_rot = res @ rot
            rh = r_rot[:, :64]
            h = np.empty((e - s, 64), dtype=np.uint8)
            for j in range(self.baker_bits):
                uj = rh[:, j]
                xj = np.where(uj >= 0.0, uj, uj + self.head_clip[j])
                h[:, j] = np.clip(np.rint(xj * inv_step_baker[j]), 0, 15).astype(np.uint8)
            h[:, self.baker_bits :] = np.clip(
                np.rint((rh[:, self.baker_bits :] + self.head_clip[self.baker_bits :]) * inv_step[self.baker_bits :]),
                0,
                15,
            ).astype(np.uint8)
            self.packed_head[s:e] = (h[:, 0::2] << 4) | h[:, 1::2]
            t = r_rot[:, 64:]
            self.tail_scale[s:e] = np.mean(np.abs(t), axis=1).astype(np.float16)
            self.packed_tail[s:e] = np.packbits((t >= 0.0).astype(np.uint8), axis=1, bitorder="little")

        if mmap_rerank_path is not None:
            self.rerank_f16.flush()
            self.rerank_f16 = np.memmap(mmap_rerank_path, dtype=np.float16, mode="r", shape=(n, d))
        self._min_p, self._max_p, self._l1_p, self._l2_p = self._resolve_probe_params()
        self._init_search_caches()
        return self

    def hot_payload_bytes(self) -> int:
        return int(self.packed_head.nbytes + self.packed_tail.nbytes + self.tail_scale.nbytes)

    def hot_bytes(self) -> int:
        return self.hot_payload_bytes()

    def bytes_per_vec(self) -> float:
        return self.hot_payload_bytes() / max(self.n_vecs, 1)

    def _score_rg_level(
        self,
        q: np.ndarray,
        spins: np.ndarray,
        subs: np.ndarray,
        stds: np.ndarray,
        res: np.ndarray,
        cos_r: np.ndarray,
        sin_r: np.ndarray,
        asym: Optional[np.ndarray] = None,
        alpha_sub: float = 0.22,
        beta_res: float = 0.06,
        gamma_ub: float = 0.20,
        delta_asym: float = 0.12,
    ) -> np.ndarray:
        coarse = spins @ q
        sin_t = np.sqrt(np.maximum(0.0, 1.0 - coarse * coarse))
        ub = np.where(coarse >= cos_r, 1.0, np.minimum(1.0, coarse * cos_r + sin_t * sin_r))
        proj = (subs.reshape(-1, self.dim) @ q).reshape(spins.shape[0], self.local_rank)
        aniso = np.sqrt(np.sum((stds * proj) ** 2, axis=1))
        sc = (1.0 - gamma_ub) * coarse + gamma_ub * ub + alpha_sub * aniso + beta_res * res * sin_t
        if asym is not None:
            sc = sc + delta_asym * (asym @ q)
        return sc

    def search(
        self,
        query: np.ndarray,
        top_k: int = 10,
        allowed_chat_mask: Optional[int] = None,
        allowed_chat_ids: Optional[set] = None,
    ) -> Tuple[np.ndarray, np.ndarray, int]:
        q = np.ascontiguousarray(query.astype(np.float32, copy=False) - self.mu_abtt, dtype=np.float32)
        q /= max(float(np.linalg.norm(q)), 1e-8)

        # Stage 1: Direct leaf scoring (for n_leaves <= direct_leaf_limit) or 3-scale RG flow
        if self.use_rg and self.rg is not None:
            rg = self.rg
            rg1_sc = self._score_rg_level(
                q, rg["l1_spins"], rg["l1_subs"], rg["l1_stds"], rg["l1_res"],
                rg["l1_cos"], rg["l1_sin"], rg.get("l1_asym")
            )
            k1 = min(rg["n_l1"], self._l1_p)
            if k1 < rg["n_l1"]:
                top_b1 = np.argpartition(-rg1_sc, k1 - 1)[:k1]
                c2 = np.concatenate([rg["l1_children"][rg["l1_indptr"][b]:rg["l1_indptr"][b + 1]] for b in top_b1])
            else:
                c2 = np.arange(rg["n_l2"], dtype=np.int32)

            rg2_all = self._score_rg_level(
                q, rg["l2_spins"], rg["l2_subs"], rg["l2_stds"], rg["l2_res"],
                rg["l2_cos"], rg["l2_sin"], rg.get("l2_asym")
            )
            rg2_sc = rg2_all[c2]
            k2 = min(len(c2), self._l2_p)
            if k2 < len(c2):
                top_b2 = c2[np.argpartition(-rg2_sc, k2 - 1)[:k2]]
            else:
                top_b2 = c2
            cand_lids = np.concatenate([rg["l2_leaves"][rg["l2_indptr"][b]:rg["l2_indptr"][b + 1]] for b in top_b2])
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
            if len(cand_lids) > 0.45 * self.n_leaves:
                dots = (self.leaf_centers @ q)[cand_lids]
            else:
                dots = self.leaf_centers[cand_lids] @ q
            base_scores = dots - self.leaf_drag[cand_lids]
        else:
            dots = self.leaf_centers @ q
            base_scores = dots - self.leaf_drag

        k_pre = min(len(base_scores), max(self.ion_max_probes + 32, 96))
        if len(base_scores) > k_pre:
            pre_pos = np.argpartition(-base_scores, k_pre - 1)[:k_pre]
            pre_lids = cand_lids[pre_pos] if cand_lids is not None else pre_pos
            pre_dots = dots[pre_pos]
            pre_base = base_scores[pre_pos]
        else:
            pre_lids = cand_lids if cand_lids is not None else np.arange(self.n_leaves, dtype=np.int32)
            pre_dots = dots
            pre_base = base_scores

        q0 = np.abs(self.quad_axes[pre_lids, 0] @ q) * self.quad_sigmas[pre_lids, 0]
        q1 = np.abs(self.quad_axes[pre_lids, 1] @ q) * self.quad_sigmas[pre_lids, 1]
        rank_scores = pre_base + self.quad_weight * (q0 + q1)

        ord_idx = np.argsort(-rank_scores)
        sorted_lids = pre_lids[ord_idx]
        sorted_dots = pre_dots[ord_idx]
        sorted_scores = rank_scores[ord_idx]

        # Anisotropy Ionization Knot Gating
        f_top = float(sorted_scores[0])
        f_24 = float(sorted_scores[min(23, len(sorted_scores) - 1)])
        delta_24 = f_top - f_24
        n_sync = min(1.0, 2.0 * delta_24 / (abs(f_top) + 1e-6))

        # Continuous ionization factor ion in [0.0, 1.0]:
        # 0.0 for crystallized clusters (delta_24 >= 0.28), 1.0 for ionized anisotropic cones (delta_24 <= 0.14)
        ion = min(1.0, max(0.0, (self.ion_margin_hi - delta_24) / max(self.ion_margin_hi - self.ion_margin_lo, 1e-6)))

        n_min = self._min_p if not has_filter else max(self._min_p, 24)
        base_max = self._max_p + int(round(ion * max(0, self.ion_max_probes - self._max_p)))
        if has_filter:
            base_max = min(len(sorted_lids), int(round(base_max * 1.35)) + 10)
        probe_budget = min(
            len(sorted_lids),
            max(n_min, int(round(n_min + (base_max - n_min) * max(1.0 - n_sync, ion)))),
        )

        probed_lids = sorted_lids[:probe_budget].tolist()
        probed_dots = sorted_dots[:probe_budget].tolist()

        # Knotted Leaf Bridge Walking (1-hop + 2-hop when ionized)
        if (ion > 0.15 or n_sync <= 0.42) and self.bridge_k > 0:
            max_bridge_add = self.bridge_extra + int(round(ion * max(0, self.ion_bridge_extra - self.bridge_extra)))
            if max_bridge_add > 0:
                probed_set = set(probed_lids)
                seed_count = 4 + int(round(ion * 10))
                added: List[int] = []
                # 1-hop knotted bridges from top probed leaves
                for plid in probed_lids[: min(seed_count, len(probed_lids))]:
                    for b in self.bridges[plid]:
                        bi = int(b)
                        if bi >= 0 and bi not in probed_set:
                            if has_filter and allowed_chat_mask is not None and (self.leaf_chat_bits[bi] & np.uint64(allowed_chat_mask)) == 0:
                                continue
                            probed_set.add(bi)
                            added.append(bi)
                            if len(added) >= max_bridge_add:
                                break
                    if len(added) >= max_bridge_add:
                        break
                # 2-hop knot extension under strong ionization if budget remains
                if ion > 0.5 and len(added) < max_bridge_add and added:
                    hop1_snapshot = list(added[: min(6, len(added))])
                    for h1 in hop1_snapshot:
                        for b in self.bridges[h1][:4]:
                            bi = int(b)
                            if bi >= 0 and bi not in probed_set:
                                if has_filter and allowed_chat_mask is not None and (self.leaf_chat_bits[bi] & np.uint64(allowed_chat_mask)) == 0:
                                    continue
                                probed_set.add(bi)
                                added.append(bi)
                                if len(added) >= max_bridge_add:
                                    break
                        if len(added) >= max_bridge_add:
                            break
                if added:
                    probed_lids.extend(added)
                    probed_dots.extend((self.leaf_centers[added] @ q).tolist())

        # Ionization-adaptive Stage-2/Stage-3 budgets
        eff_rr_k = self._rr_k + int(round(ion * max(0, self.ion_rerank_k - self._rr_k)))
        eff_keep_frac = self.head_keep_frac + ion * (self.ion_head_keep_frac - self.head_keep_frac)

        q_rot = np.ascontiguousarray(q @ self.rot, dtype=np.float32)
        delta_b = np.zeros(self.n_baker, dtype=np.float32)
        for code in range(self.n_baker):
            off = 0.0
            for j in range(self.baker_bits):
                bj = (code >> j) & 1
                off += float(q_rot[j] * self.head_clip[j]) * (bj - 1.0)
            delta_b[code] = off

        qh = np.ascontiguousarray(q_rot[:64] * self._step_vec, dtype=np.float32)
        qh_bias = float(q_rot[self.baker_bits : 64] @ self.head_clip[self.baker_bits : 64])

        # Stage 2 & 3: C-SIMD fast path vs Pure-NumPy fallback
        use_c_path = (
            self.c_simd_active
            and (not has_filter or (allowed_chat_mask is not None and allowed_chat_ids is None))
        )

        if use_c_path:
            lib = self._simd
            assert lib is not None
            n_probed = len(probed_lids)
            p_lids_arr = np.asarray(probed_lids, dtype=np.int32)
            p_dots_arr = np.asarray(probed_dots, dtype=np.float32)

            # Upper bound on scanned vectors across probed leaves
            max_scan = int(np.sum(self.csr_offsets[p_lids_arr + 1] - self.csr_offsets[p_lids_arr]))
            if max_scan <= 0:
                return np.empty(0, dtype=np.int32), np.empty(0, dtype=np.float32), 0
            c_pos_buf, c_head_buf, c_tail_buf, c_rr_buf = self._ensure_c_buffers(max_scan)
            out_cap = int(len(c_pos_buf))

            c_u8_p = ctypes.POINTER(ctypes.c_uint8)
            c_u16_p = ctypes.POINTER(ctypes.c_uint16)
            c_i32_p = ctypes.POINTER(ctypes.c_int32)
            c_i64_p = ctypes.POINTER(ctypes.c_int64)
            c_f32_p = ctypes.POINTER(ctypes.c_float)

            if not has_filter:
                scanned = int(lib.pdx_score_head_csr_unfiltered(
                    self.packed_head.ctypes.data_as(c_u8_p),
                    self.csr_offsets.ctypes.data_as(c_i64_p),
                    self.baker_sub_counts.ctypes.data_as(c_i32_p),
                    ctypes.c_int32(self.n_baker),
                    p_lids_arr.ctypes.data_as(c_i32_p),
                    p_dots_arr.ctypes.data_as(c_f32_p),
                    ctypes.c_int32(n_probed),
                    qh.ctypes.data_as(c_f32_p),
                    delta_b.ctypes.data_as(c_f32_p),
                    ctypes.c_float(qh_bias),
                    c_pos_buf.ctypes.data_as(c_i32_p),
                    c_head_buf.ctypes.data_as(c_f32_p),
                    ctypes.c_int32(self.n_leaves),
                    ctypes.c_int32(self.n_vecs),
                    ctypes.c_int32(out_cap),
                ))
            else:
                scanned = int(lib.pdx_score_head_csr_filtered(
                    self.packed_head.ctypes.data_as(c_u8_p),
                    self.csr_offsets.ctypes.data_as(c_i64_p),
                    self.baker_sub_counts.ctypes.data_as(c_i32_p),
                    ctypes.c_int32(self.n_baker),
                    self.csr_chat_ids.ctypes.data_as(c_i32_p),
                    ctypes.c_uint64(int(allowed_chat_mask)),
                    p_lids_arr.ctypes.data_as(c_i32_p),
                    p_dots_arr.ctypes.data_as(c_f32_p),
                    ctypes.c_int32(n_probed),
                    qh.ctypes.data_as(c_f32_p),
                    delta_b.ctypes.data_as(c_f32_p),
                    ctypes.c_float(qh_bias),
                    c_pos_buf.ctypes.data_as(c_i32_p),
                    c_head_buf.ctypes.data_as(c_f32_p),
                    ctypes.c_int32(self.n_leaves),
                    ctypes.c_int32(self.n_vecs),
                    ctypes.c_int32(out_cap),
                ))

            if scanned <= 0:
                return np.empty(0, dtype=np.int32), np.empty(0, dtype=np.float32), 0

            all_pos = c_pos_buf[:scanned]
            head_sc = c_head_buf[:scanned]

            # Stage 2b: Head-prune + C-SIMD 40-byte 1-bit Tail Byte-LUT + F16C
            keep_n = max(min(scanned, eff_rr_k), int(round(scanned * eff_keep_frac)))
            if scanned > keep_n:
                k_idx = np.argpartition(-head_sc, keep_n - 1)[:keep_n]
                pos2 = np.ascontiguousarray(all_pos[k_idx], dtype=np.int32)
                sc2 = np.ascontiguousarray(head_sc[k_idx], dtype=np.float32)
            else:
                pos2 = all_pos
                sc2 = head_sc

            n_tail = len(pos2)
            q_tail = np.ascontiguousarray(q_rot[64:], dtype=np.float32)
            tail_out = c_tail_buf[:n_tail]
            lib.pdx_score_tail_lut(
                self.packed_tail.ctypes.data_as(c_u8_p),
                self.tail_scale.ctypes.data_as(c_u16_p),
                q_tail.ctypes.data_as(c_f32_p),
                pos2.ctypes.data_as(c_i32_p),
                sc2.ctypes.data_as(c_f32_p),
                ctypes.c_int32(n_tail),
                tail_out.ctypes.data_as(c_f32_p),
            )

            # Stage 3: C-SIMD AVX-512/AVX2+F16C exact float16 rerank
            rr_k = min(n_tail, eff_rr_k)
            if n_tail > rr_k:
                top_rr = np.argpartition(-tail_out, rr_k - 1)[:rr_k]
                rr_pos = np.ascontiguousarray(pos2[top_rr], dtype=np.int32)
            else:
                rr_pos = np.ascontiguousarray(pos2, dtype=np.int32)

            if len(c_rr_buf) < rr_k:
                c_rr_buf = np.empty(rr_k + 256, dtype=np.float32)
                self._tls.c_rr_buf = c_rr_buf
            exact_scores = c_rr_buf[:rr_k]
            lib.pdx_rerank_f16_dot(
                self.rerank_f16.ctypes.data_as(c_u16_p),
                q.ctypes.data_as(c_f32_p),
                rr_pos.ctypes.data_as(c_i32_p),
                ctypes.c_int32(rr_k),
                ctypes.c_int32(self.dim),
                exact_scores.ctypes.data_as(c_f32_p),
            )
            rr_ids = self.csr_ids[rr_pos]
        else:
            # Automatic Pure-NumPy Fallback (identical math, zero C dependency)
            ph_list: List[np.ndarray] = []
            pos_list: List[np.ndarray] = []
            if not has_filter:
                for lid in probed_lids:
                    s = int(self.csr_offsets[lid])
                    e = int(self.csr_offsets[lid + 1])
                    if e > s:
                        ph_list.append(self.packed_head[s:e])
                        pos_list.append(self._pos_buf[s:e])
                if not ph_list:
                    return np.empty(0, dtype=np.int32), np.empty(0, dtype=np.float32), 0
                ph = np.concatenate(ph_list, axis=0)
                all_pos = np.concatenate(pos_list, axis=0)
                sub_cnts = self.baker_sub_counts[probed_lids].ravel()
                sub_bases = (np.asarray(probed_dots, dtype=np.float32)[:, None] + delta_b[None, :]).ravel()
                leaf_base = np.repeat(sub_bases, sub_cnts)
            else:
                base_vals: List[np.ndarray] = []
                for lid, c_dot in zip(probed_lids, probed_dots):
                    s = int(self.csr_offsets[lid])
                    e = int(self.csr_offsets[lid + 1])
                    if e <= s:
                        continue
                    cids = self.csr_chat_ids[s:e]
                    if allowed_chat_ids is not None:
                        fmask = np.isin(cids, list(allowed_chat_ids))
                    else:
                        fmask = ((np.uint64(1) << (cids.astype(np.uint64) & np.uint64(63))) & np.uint64(allowed_chat_mask)) != 0
                    if not np.any(fmask):
                        continue
                    pos = self._pos_buf[s:e][fmask]
                    ph_list.append(self.packed_head[pos])
                    pos_list.append(pos)
                    sub_c = self.baker_sub_counts[lid]
                    local_idx = pos - s
                    c_bounds = np.cumsum(sub_c)
                    b_codes = np.searchsorted(c_bounds, local_idx, side="right")
                    base_vals.append(float(c_dot) + delta_b[b_codes])
                if not ph_list:
                    return np.empty(0, dtype=np.int32), np.empty(0, dtype=np.float32), 0
                ph = np.concatenate(ph_list, axis=0)
                all_pos = np.concatenate(pos_list, axis=0)
                leaf_base = np.concatenate(base_vals, axis=0)

            scanned = len(all_pos)
            head_sc = (
                leaf_base
                + (ph >> 4).astype(np.float32) @ qh[0::2]
                + (ph & 0x0F).astype(np.float32) @ qh[1::2]
                - qh_bias
            )

            keep_n = max(min(scanned, eff_rr_k), int(round(scanned * eff_keep_frac)))
            if scanned > keep_n:
                k_idx = np.argpartition(-head_sc, keep_n - 1)[:keep_n]
                pos2 = all_pos[k_idx]
                sc2 = head_sc[k_idx]
            else:
                pos2 = all_pos
                sc2 = head_sc

            qt = q_rot[64:].reshape(40, 8)
            tail_lut = (qt @ _BYTE_SIGNS_LE.T).astype(np.float32)
            pt = self.packed_tail[pos2]
            t_acc = np.zeros(len(pos2), dtype=np.float32)
            for j in range(0, 40, 4):
                t_acc += (
                    tail_lut[j, pt[:, j]]
                    + tail_lut[j + 1, pt[:, j + 1]]
                    + tail_lut[j + 2, pt[:, j + 2]]
                    + tail_lut[j + 3, pt[:, j + 3]]
                )
            total_sc = sc2 + t_acc * self.tail_scale[pos2].astype(np.float32)

            rr_k = min(len(pos2), eff_rr_k)
            if len(pos2) > rr_k:
                top_rr = np.argpartition(-total_sc, rr_k - 1)[:rr_k]
                rr_pos = pos2[top_rr]
            else:
                rr_pos = pos2

            exact_scores = self.rerank_f16[rr_pos].astype(np.float32) @ q
            rr_ids = self.csr_ids[rr_pos]

        k_out = min(top_k, len(rr_ids))
        if len(rr_ids) > k_out:
            top_out = np.argpartition(-exact_scores, k_out - 1)[:k_out]
            out_ids = rr_ids[top_out]
            out_sc = exact_scores[top_out].copy()
        else:
            out_ids = rr_ids
            out_sc = exact_scores.copy()
        ord_out = np.argsort(-out_sc)
        return out_ids[ord_out], out_sc[ord_out], scanned

    def save_mmap(self, directory: str) -> None:
        os.makedirs(directory, exist_ok=True)
        meta = {
            "n_vecs": self.n_vecs,
            "dim": self.dim,
            "n_leaves": self.n_leaves,
            "max_leaf_size": self.max_leaf_size,
            "direct_leaf_limit": self.direct_leaf_limit,
            "n_l1_blocks": self.n_l1_blocks,
            "min_p": self._min_p,
            "max_p": self._max_p,
            "l1_p": self._l1_p,
            "l2_p": self._l2_p,
            "ion_max_probes": self.ion_max_probes,
            "ion_bridge_extra": self.ion_bridge_extra,
            "ion_margin_hi": self.ion_margin_hi,
            "ion_margin_lo": self.ion_margin_lo,
            "bridge_k": self.bridge_k,
            "bridge_extra": self.bridge_extra,
            "head_keep_frac": self.head_keep_frac,
            "ion_head_keep_frac": self.ion_head_keep_frac,
            "rerank_k": self._rr_k,
            "ion_rerank_k": self.ion_rerank_k,
            "quad_weight": self.quad_weight,
            "local_rank": self.local_rank,
            "baker_bits": self.baker_bits,
            "use_rg": self.use_rg,
            "has_chat": self.chat_ids is not None,
        }
        for name, arr in [
            ("mu_abtt.npy", self.mu_abtt),
            ("leaf_centers.npy", self.leaf_centers),
            ("cos_alpha.npy", self.cos_alpha),
            ("sin_alpha.npy", self.sin_alpha),
            ("quad_axes.npy", self.quad_axes),
            ("quad_sigmas.npy", self.quad_sigmas),
            ("bridges.npy", self.bridges),
            ("csr_ids.npy", self.csr_ids),
            ("csr_offsets.npy", self.csr_offsets),
            ("baker_sub_counts.npy", self.baker_sub_counts),
            ("leaf_drag.npy", self.leaf_drag),
            ("leaf_chat_bits.npy", self.leaf_chat_bits),
            ("rot.npy", self.rot),
            ("head_clip.npy", self.head_clip),
            ("packed_head.npy", self.packed_head),
            ("packed_tail.npy", self.packed_tail),
            ("tail_scale.npy", self.tail_scale),
            ("rerank_f16.npy", self.rerank_f16),
        ]:
            np.save(os.path.join(directory, name), arr)
        if self.chat_ids is not None:
            np.save(os.path.join(directory, "chat_ids.npy"), self.chat_ids)
            np.save(os.path.join(directory, "csr_chat_ids.npy"), self.csr_chat_ids)
        if self.use_rg and self.rg is not None:
            meta["n_l1"] = self.rg["n_l1"]
            meta["n_l2"] = self.rg["n_l2"]
            for k, v in self.rg.items():
                if isinstance(v, np.ndarray):
                    np.save(os.path.join(directory, f"rg_{k}.npy"), v)
        with open(os.path.join(directory, "meta.json"), "w") as f:
            json.dump(meta, f)

    @classmethod
    def load_mmap(cls, directory: str, use_c_simd: bool = True) -> "KadanoffBakerSIMDPDX74":
        with open(os.path.join(directory, "meta.json")) as f:
            meta = json.load(f)
        obj = cls(
            max_leaf_size=meta["max_leaf_size"],
            direct_leaf_limit=meta["direct_leaf_limit"],
            n_l1_blocks=meta["n_l1_blocks"],
            l1_probes=meta["l1_p"],
            l2_probes=meta["l2_p"],
            min_probes=meta["min_p"],
            max_probes=meta["max_p"],
            ion_max_probes=meta["ion_max_probes"],
            ion_bridge_extra=meta["ion_bridge_extra"],
            ion_margin_hi=meta["ion_margin_hi"],
            ion_margin_lo=meta["ion_margin_lo"],
            bridge_k=meta["bridge_k"],
            bridge_extra=meta["bridge_extra"],
            head_keep_frac=meta["head_keep_frac"],
            ion_head_keep_frac=meta["ion_head_keep_frac"],
            rerank_k=meta["rerank_k"],
            ion_rerank_k=meta["ion_rerank_k"],
            quad_weight=meta["quad_weight"],
            local_rank=meta["local_rank"],
            baker_bits=meta["baker_bits"],
            use_c_simd=use_c_simd,
        )
        obj.n_vecs = meta["n_vecs"]
        obj.dim = meta["dim"]
        obj.n_leaves = meta["n_leaves"]
        obj.use_rg = meta["use_rg"]
        obj._min_p = meta["min_p"]
        obj._max_p = meta["max_p"]
        obj._l1_p = meta["l1_p"]
        obj._l2_p = meta["l2_p"]

        for attr in [
            "mu_abtt", "leaf_centers", "cos_alpha", "sin_alpha",
            "quad_axes", "quad_sigmas", "bridges", "csr_ids",
            "csr_offsets", "baker_sub_counts", "leaf_drag", "leaf_chat_bits",
            "rot", "head_clip", "packed_head", "packed_tail",
            "tail_scale", "rerank_f16",
        ]:
            setattr(obj, attr, np.load(os.path.join(directory, f"{attr}.npy"), mmap_mode="r"))
        if meta["has_chat"]:
            obj.chat_ids = np.load(os.path.join(directory, "chat_ids.npy"), mmap_mode="r")
            obj.csr_chat_ids = np.load(os.path.join(directory, "csr_chat_ids.npy"), mmap_mode="r")
        else:
            obj.chat_ids = None
            obj.csr_chat_ids = None
        if obj.use_rg:
            rg = {"n_l1": meta["n_l1"], "n_l2": meta["n_l2"]}
            for k in [
                "l1_spins", "l1_subs", "l1_stds", "l1_res", "l1_cos", "l1_sin", "l1_asym", "l1_indptr", "l1_children",
                "l2_spins", "l2_subs", "l2_stds", "l2_res", "l2_cos", "l2_sin", "l2_asym", "l2_indptr", "l2_leaves",
            ]:
                rg[k] = np.load(os.path.join(directory, f"rg_{k}.npy"), mmap_mode="r")
            obj.rg = rg
        else:
            obj.rg = None
        obj._init_search_caches()
        return obj
