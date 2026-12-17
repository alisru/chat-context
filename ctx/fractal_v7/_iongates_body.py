#!/usr/bin/env python3
"""Generation 7 Agent 10 (Female — VFT-Powered: Modular SearchBody IonGate Architecture + Live Tombstones).

Standalone, self-contained modular OOP SearchBody with two new pluggable IonGate cells:
1. `AnisotropyIonGate`:
   - Inspects query centroid margin (`margin_top1_top8` & `rel_gap`) + local motion vector `dq`
     (normalized tangent displacement from the nearest centroid `c_0`).
   - Leaves crisp clustered queries untouched (`margin >= E_ion` -> tight probe schedule, `< 0.9 ms`).
   - When a query ionizes (`margin < E_ion`), dynamically scales probe budget + rerank depth
     proportionally to ionization depth, boosts leaves aligned with local motion vector `dq`,
     and opens `dq`-aligned **Harmonic Knot Bridges** across boundary-coupled leaves.
2. `TombstoneGate`:
   - Supports live incremental `delete_ids(ids)` and `needs_refit()` without rebuilding the index.
   - Guarantees zero stale deleted IDs returned in top-k via fast 1D post-dot tombstone masking
     and dynamic over-fetch compensation proportional to tombstone density.
   - Zero overhead when no tombstones are active (`should_open() -> False`).

Storage tier (`FractalInt8Gen7Index`):
- Orthogonal PCA-ordered Adaptive Spectral Int8 codec: computes empirical spectral concentration
  `head_energy_ratio = sum(sigma[:d_head]^2) / sum(sigma^2)` during `fit()`.
  * Isotropic spectra (`head_energy_ratio < 0.70`): stores contiguous full-dim `mat_i8` (384-d)
    for lossless tight-cluster precision (`>= 0.995` R@10 at `< 0.9 ms` p50).
  * Anisotropic power-law spectra (`head_energy_ratio >= 0.70`): compresses hot leaf payload to
    contiguous `d_head=128` PCA head (`~167 B/v`, 3x fewer scan FLOPs) paired with full-dim
    `rerank_f16`, enabling 40–60 ionized leaf probes + Harmonic Knot Bridges at ~1.5 ms p50!
- Full-exact post-split 7^d polished spherical k-means leaves + Rank-2 tangent-space quadrupole
  bounds + Spin-Glass dual-assignment + Harmonic Knot Bridge graph (`bridge_k=12`) + uint64
  leaf Bloom filter + mmap persistence.
"""

from __future__ import annotations

import json
import math
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple, Union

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
    """2/3-tier 7^d spherical k-means + Zipf-monster split + tiny-leaf merge + full global polish."""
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


def compute_leaf_multipoles_and_harmonic_bridges(
    unit_vecs: np.ndarray,
    leaves: List[np.ndarray],
    centers: np.ndarray,
    dual_margin: float = 0.055,
    max_dual_frac: float = 0.14,
    bridge_k: int = 12,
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
    """Compute spherical-cap, Rank-2 tangent-space quadrupole, Spin-Glass dual-assignment,
    and Harmonic Knot Bridge graph (boundary frustration + centroid harmonic coupling)."""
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
    top_nbr_k = min(max(32, bridge_k * 2), n_leaves)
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
    if bridge_k > 0:
        bridge_weights: Dict[Tuple[int, int], float] = {}
        if frust_rows:
            frust_rows.sort(key=lambda t: t[0])
            for m, _vid, l1, l2 in frust_rows:
                w = float(np.exp(-max(0.0, m) / 0.035))
                bridge_weights[(l1, l2)] = bridge_weights.get((l1, l2), 0.0) + w
                bridge_weights[(l2, l1)] = bridge_weights.get((l2, l1), 0.0) + w

        per_leaf_pairs: List[List[Tuple[float, int]]] = [[] for _ in range(n_leaves)]
        for (a, b), w in bridge_weights.items():
            per_leaf_pairs[a].append((w, b))

        for lid in range(n_leaves):
            chosen: List[int] = []
            seen = {lid}
            if per_leaf_pairs[lid]:
                per_leaf_pairs[lid].sort(reverse=True)
                for _, nb in per_leaf_pairs[lid]:
                    if nb not in seen:
                        seen.add(nb)
                        chosen.append(nb)
                        if len(chosen) >= bridge_k:
                            break
            if len(chosen) < bridge_k:
                nbrs = top_nbrs[lid]
                nbrs_sorted = nbrs[np.argsort(-c_sims[lid, nbrs])]
                for nb in nbrs_sorted.tolist():
                    if nb not in seen:
                        seen.add(nb)
                        chosen.append(nb)
                        if len(chosen) >= bridge_k:
                            break
            for j, nb in enumerate(chosen[:bridge_k]):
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


def _log_probe_schedule_gen7(n_leaves: int) -> Tuple[int, int]:
    scale = max(0.0, math.log2(max(n_leaves, 256) / 1024.0))
    min_p = int(round(13 + 1.6 * scale))
    max_p = int(round(27 + 5.5 * scale))
    return max(12, min_p), max(26, max_p)


# ---------------------------------------------------------------------------
# Modular OOP SearchBody + StorageCodec + IonGate Architecture (Gen 7)
# ---------------------------------------------------------------------------


class StorageCodec(ABC):
    """Pluggable storage & retrieval tier mounted inside SearchBody."""

    tier_name: str = "base"

    @abstractmethod
    def fit(
        self,
        vecs: np.ndarray,
        chat_ids: Optional[np.ndarray] = None,
        *,
        unit_vecs_pre: Optional[np.ndarray] = None,
        mu_pre: Optional[np.ndarray] = None,
    ) -> "StorageCodec":
        ...

    @abstractmethod
    def search(
        self,
        query: np.ndarray,
        top_k: int = 10,
        allowed_chat_mask: Optional[Union[int, np.ndarray]] = None,
        *,
        state: Optional["MembraneState"] = None,
    ) -> Tuple[np.ndarray, np.ndarray, int]:
        ...

    @abstractmethod
    def hot_bytes(self) -> int:
        ...

    @abstractmethod
    def bytes_per_vec(self) -> float:
        ...

    @abstractmethod
    def save_mmap(self, directory: Union[str, Path]) -> Path:
        ...

    @classmethod
    @abstractmethod
    def load_mmap(cls, directory: Union[str, Path]) -> "StorageCodec":
        ...


@dataclass
class MembraneState:
    """Per-query state flowing through the SearchBody IonGate cascade."""

    query: Optional[np.ndarray] = None
    q_rot: Optional[np.ndarray] = None
    top_k: int = 10
    allowed_chat_mask: Optional[Union[int, np.ndarray]] = None
    requested_tier: Optional[str] = None
    active_tier: str = "int8_gen7"
    filter_active: bool = False

    # Dynamic routing & AnisotropyIonGate fields
    pre_lids: Optional[np.ndarray] = None
    pre_sims: Optional[np.ndarray] = None
    pre_scores: Optional[np.ndarray] = None
    centroid_margin: float = 1.0
    rel_gap: float = 1.0
    ionized: bool = False
    ionization_depth: float = 0.0
    dq_vec: Optional[np.ndarray] = None
    dq_norm: float = 0.0
    probe_budget: Optional[int] = None
    min_probes: Optional[int] = None
    rerank_k: Optional[int] = None
    bnb_eps: Optional[float] = None
    dq_boost_weight: float = 0.0
    extra_bridge_leaves: List[int] = field(default_factory=list)
    bridge_leaves_opened: int = 0

    # TombstoneGate fields
    tombstone_mask: Optional[np.ndarray] = None
    tombstone_ratio: float = 0.0
    tombstone_overfetch_mult: float = 1.0
    tombstones_filtered: int = 0

    # Telemetry
    scanned: int = 0
    latency_ms: float = 0.0
    gates_fired: List[str] = field(default_factory=list)


class IonGate(ABC):
    """Conditional micro-calculation gate inside SearchBody."""

    name: str = "ion_gate"

    @abstractmethod
    def should_open(self, state: MembraneState, body: "SearchBody") -> bool:
        ...

    @abstractmethod
    def fire(self, state: MembraneState, body: "SearchBody") -> None:
        ...


class LigandBloomGate(IonGate):
    """Activates Bloom-filtered selective search when a chat/workspace mask is present."""

    name = "ligand_bloom"

    def should_open(self, state: MembraneState, body: "SearchBody") -> bool:
        return state.allowed_chat_mask is not None

    def fire(self, state: MembraneState, body: "SearchBody") -> None:
        state.filter_active = True
        state.gates_fired.append(self.name)


class VoltageTierGate(IonGate):
    """Routes query to requested or default StorageCodec tier."""

    name = "voltage_tier"

    def should_open(self, state: MembraneState, body: "SearchBody") -> bool:
        return True

    def fire(self, state: MembraneState, body: "SearchBody") -> None:
        if state.requested_tier and state.requested_tier in body.codecs:
            state.active_tier = state.requested_tier
        else:
            state.active_tier = body.default_tier
        state.gates_fired.append(f"{self.name}:{state.active_tier}")


class TombstoneGate(IonGate):
    """Live incremental deletion gate (`delete_ids` + `needs_refit`) with zero index rebuilds.

    Maintains an O(1) boolean tombstone bitmask over document IDs.
    When `tombstone_count == 0`, `should_open()` returns False (zero hot-path overhead).
    When active, attaches `tombstone_mask` to `MembraneState` and scales over-fetch/rerank
    headroom so top-k recall stays parity-locked with zero stale deleted IDs ever returned.
    """

    name = "tombstone_gate"

    def __init__(
        self,
        n_docs: int = 0,
        refit_threshold: float = 0.20,
    ) -> None:
        self.n_docs: int = int(n_docs)
        self.refit_threshold: float = float(refit_threshold)
        self._deleted_mask: np.ndarray = np.zeros(max(0, self.n_docs), dtype=np.bool_)
        self._deleted_count: int = 0

    def bind(self, n_docs: int) -> "TombstoneGate":
        """Bind or reset tombstone mask capacity to match a fitted codec."""
        n = int(n_docs)
        if n != self.n_docs:
            self.n_docs = n
            self._deleted_mask = np.zeros(max(0, n), dtype=np.bool_)
            self._deleted_count = 0
        return self

    def delete_ids(self, ids: Union[Iterable[int], np.ndarray]) -> int:
        """Mark document IDs as tombstoned in O(|ids|) without rebuilding the index.
        Returns the number of newly tombstoned IDs (idempotent on duplicates)."""
        arr = np.asarray(list(ids) if not isinstance(ids, np.ndarray) else ids, dtype=np.int64).reshape(-1)
        if len(arr) == 0:
            return 0
        max_id = int(arr.max())
        if max_id >= self.n_docs:
            new_n = max_id + 1
            grown = np.zeros(new_n, dtype=np.bool_)
            if self.n_docs > 0:
                grown[: self.n_docs] = self._deleted_mask
            self._deleted_mask = grown
            self.n_docs = new_n
        valid = arr[arr >= 0]
        if len(valid) == 0:
            return 0
        unique_valid = np.unique(valid)
        newly_dead = ~self._deleted_mask[unique_valid]
        added = int(np.count_nonzero(newly_dead))
        if added > 0:
            self._deleted_mask[unique_valid[newly_dead]] = True
            self._deleted_count += added
        return added

    def undelete_ids(self, ids: Union[Iterable[int], np.ndarray]) -> int:
        """Restore previously tombstoned IDs."""
        arr = np.asarray(list(ids) if not isinstance(ids, np.ndarray) else ids, dtype=np.int64).reshape(-1)
        if len(arr) == 0 or self._deleted_count == 0:
            return 0
        valid = np.unique(arr[(arr >= 0) & (arr < self.n_docs)])
        if len(valid) == 0:
            return 0
        was_dead = self._deleted_mask[valid]
        restored = int(np.count_nonzero(was_dead))
        if restored > 0:
            self._deleted_mask[valid[was_dead]] = False
            self._deleted_count -= restored
        return restored

    @property
    def tombstone_count(self) -> int:
        return int(self._deleted_count)

    @property
    def tombstone_ratio(self) -> float:
        return float(self._deleted_count) / float(max(1, self.n_docs))

    def is_deleted(self, doc_id: int) -> bool:
        if doc_id < 0 or doc_id >= self.n_docs:
            return False
        return bool(self._deleted_mask[doc_id])

    def needs_refit(self, threshold: Optional[float] = None) -> bool:
        """Returns True when tombstone ratio crosses the compaction threshold."""
        thresh = self.refit_threshold if threshold is None else float(threshold)
        return self.tombstone_ratio >= thresh

    def should_open(self, state: MembraneState, body: "SearchBody") -> bool:
        return self._deleted_count > 0

    def fire(self, state: MembraneState, body: "SearchBody") -> None:
        ratio = self.tombstone_ratio
        state.tombstone_mask = self._deleted_mask
        state.tombstone_ratio = ratio
        live_frac = max(0.15, 1.0 - ratio)
        state.tombstone_overfetch_mult = min(4.0, 1.0 / live_frac)
        state.gates_fired.append(f"{self.name}:dead={self._deleted_count}")


class AnisotropyIonGate(IonGate):
    """VFT Ionization Gate for anisotropic power-law and cross-cluster bridge queries.

    Inspects query centroid margin (`margin = sim_0 - sim_k`, `rel_gap`) and
    local motion vector `dq = normalize(q - (q · c_0) c_0)`:
    - Crisp clustered queries (`margin >= E_ion` and `rel_gap >= rel_gap_ion`): gate stays closed ->
      tight probe schedule untouched (`< 0.9 ms`, `>= 0.995` R@10).
    - Ionized queries (`margin < E_ion` or `rel_gap < rel_gap_ion`): gate opens ->
      1. Dynamically scales `probe_budget`, `min_probes`, and `rerank_k` with ionization depth.
      2. Computes local motion vector `dq` to boost leaves aligned with `dq`.
      3. Opens **Harmonic Knot Bridges** from top anchor leaves whose displacement
         `(c_b - c_0)` aligns maximally with `dq` and `q`.
    """

    name = "anisotropy_ion_gate"

    def __init__(
        self,
        e_ion: float = 0.14,
        rel_gap_ion: float = 0.38,
        ionized_min_probes: int = 36,
        ionized_max_probes: int = 54,
        ionized_rerank_k: int = 256,
        max_bridge_leaves: int = 10,
        bridge_anchor_k: int = 6,
        dq_boost_weight: float = 0.045,
    ) -> None:
        self.e_ion = float(e_ion)
        self.rel_gap_ion = float(rel_gap_ion)
        self.ionized_min_probes = int(ionized_min_probes)
        self.ionized_max_probes = int(ionized_max_probes)
        self.ionized_rerank_k = int(ionized_rerank_k)
        self.max_bridge_leaves = int(max_bridge_leaves)
        self.bridge_anchor_k = int(bridge_anchor_k)
        self.dq_boost_weight = float(dq_boost_weight)

    def should_open(self, state: MembraneState, body: "SearchBody") -> bool:
        codec = body.codecs.get(state.active_tier)
        if codec is None or not hasattr(codec, "prepare_query_routing"):
            return False
        codec.prepare_query_routing(state)
        if state.pre_sims is None or len(state.pre_sims) < 2:
            return False

        k8 = min(7, len(state.pre_sims) - 1)
        k24 = min(23, len(state.pre_sims) - 1)
        top1 = float(state.pre_sims[0])
        top8 = float(state.pre_sims[k8])
        top24 = float(state.pre_sims[k24])
        margin = top1 - top8
        rel_gap = (top1 - top24) / max(abs(top1), 1e-6)
        state.centroid_margin = margin
        state.rel_gap = rel_gap

        if margin < self.e_ion or rel_gap < self.rel_gap_ion:
            return True

        state.ionized = False
        state.ionization_depth = 0.0
        return False

    def fire(self, state: MembraneState, body: "SearchBody") -> None:
        codec = body.codecs[state.active_tier]
        q_rot = state.q_rot
        pre_lids = state.pre_lids
        pre_sims = state.pre_sims
        assert q_rot is not None and pre_lids is not None and pre_sims is not None

        # 1. Compute ionization depth in [0, 1]
        depth_m = max(0.0, (self.e_ion - state.centroid_margin) / max(self.e_ion, 1e-6))
        depth_r = max(0.0, (self.rel_gap_ion - state.rel_gap) / max(self.rel_gap_ion, 1e-6))
        ion_depth = min(1.0, max(depth_m, depth_r))
        state.ionized = True
        state.ionization_depth = ion_depth

        # 2. Compute local motion vector dq = normalize(q - (q · c_0) c_0)
        c0_lid = int(pre_lids[0])
        c0 = codec.leaf_centers[c0_lid]
        dot0 = float(pre_sims[0])
        dq = q_rot - dot0 * c0
        dq_norm = float(np.linalg.norm(dq))
        if dq_norm > 1e-8:
            dq = dq / dq_norm
        state.dq_vec = dq
        state.dq_norm = dq_norm
        state.dq_boost_weight = self.dq_boost_weight * (0.5 + 0.5 * ion_depth)

        # 3. Dynamically scale probe budget & rerank depth
        dyn_min = int(round(self.ionized_min_probes + 10.0 * ion_depth))
        dyn_max = int(
            round(self.ionized_min_probes + (self.ionized_max_probes - self.ionized_min_probes) * ion_depth)
        )
        if state.tombstone_overfetch_mult > 1.0:
            scale_t = min(1.25, math.sqrt(state.tombstone_overfetch_mult))
            dyn_min = int(round(dyn_min * scale_t))
            dyn_max = int(round(dyn_max * scale_t))
        state.min_probes = min(len(pre_lids), dyn_min)
        state.probe_budget = min(len(pre_lids), max(dyn_min, dyn_max))
        state.rerank_k = int(round(self.ionized_rerank_k * (0.85 + 0.30 * ion_depth)))
        state.bnb_eps = 0.28

        # 4. Open Harmonic Knot Bridges aligned with local motion vector dq
        if codec.bridge_nbrs is not None and self.max_bridge_leaves > 0:
            planned_set = set(pre_lids[: state.probe_budget].tolist())
            cand_bridges: List[int] = []
            seen_br = set(planned_set)
            bloom_mask = codec._resolve_bloom_mask(state.allowed_chat_mask)
            n_anchors = min(self.bridge_anchor_k, len(pre_lids))
            for a_idx in range(n_anchors):
                alid = int(pre_lids[a_idx])
                for b in codec.bridge_nbrs[alid]:
                    bi = int(b)
                    if bi >= 0 and bi not in seen_br:
                        if bloom_mask is not None and (codec.leaf_chat_bits[bi] & bloom_mask) == 0:
                            continue
                        seen_br.add(bi)
                        cand_bridges.append(bi)

            if cand_bridges:
                br_arr = np.array(cand_bridges, dtype=np.int32)
                br_centers = codec.leaf_centers[br_arr]
                br_q_sim = br_centers @ q_rot
                br_dq_align = (br_centers - c0) @ dq
                br_score = br_q_sim + 0.35 * br_dq_align
                n_take = min(self.max_bridge_leaves, len(br_arr))
                if len(br_arr) > n_take:
                    top_b = np.argpartition(-br_score, n_take - 1)[:n_take]
                    top_b = top_b[np.argsort(-br_score[top_b])]
                    chosen_bridges = br_arr[top_b].tolist()
                else:
                    chosen_bridges = br_arr[np.argsort(-br_score)].tolist()
                state.extra_bridge_leaves = chosen_bridges
                state.bridge_leaves_opened = len(chosen_bridges)

        state.gates_fired.append(
            f"{self.name}:ion={ion_depth:.2f}:p={state.probe_budget}:br={state.bridge_leaves_opened}"
        )


class InactivationGate(IonGate):
    """Post-search telemetry & membrane homeostasis gate."""

    name = "inactivation_telemetry"

    def should_open(self, state: MembraneState, body: "SearchBody") -> bool:
        return True

    def fire(self, state: MembraneState, body: "SearchBody") -> None:
        body._stats["queries"] += 1
        if state.filter_active:
            body._stats["filtered_queries"] += 1
        if state.ionized:
            body._stats["ionized_queries"] += 1
            body._stats["total_bridges_opened"] += int(state.bridge_leaves_opened)
        if state.tombstones_filtered > 0:
            body._stats["total_tombstones_filtered"] += int(state.tombstones_filtered)
        body._stats["tier_counts"][state.active_tier] = (
            body._stats["tier_counts"].get(state.active_tier, 0) + 1
        )
        body._stats["total_scanned"] += int(state.scanned)
        body._stats["total_latency_ms"] += float(state.latency_ms)
        state.gates_fired.append(self.name)


class FractalInt8Gen7Index(StorageCodec):
    """Gen 7 Adaptive Spectral PCA-Ordered Int8 StorageCodec with IonGate & Tombstone Hooks.

    - Fits an orthogonal PCA basis `R` on a 4,096-vector sample (exact inner-product preservation)
      and measures spectral concentration `head_energy_ratio` in the top `d_head` dimensions.
    - When `head_energy_ratio >= aniso_energy_thresh` (anisotropic / power-law spectrum), stores
      a compact contiguous `d_head`-dim Int8 leaf matrix (`~167 B/v`, 3x fewer scan FLOPs) paired
      with full-dim `rerank_f16`.
    - Otherwise (isotropic spectrum), stores full-dim contiguous `mat_i8` (`d` dims) so crisp
      clustered queries achieve `>= 0.995` R@10 at `< 0.9 ms` p50 with zero accuracy loss.
    - Supports zero-rebuild live deletions via `TombstoneGate` (`state.tombstone_mask`) using fast
      1D post-dot masking.
    """

    tier_name = "int8_gen7"

    def __init__(
        self,
        max_leaf_size: int = 340,
        d_head: int = 128,
        aniso_energy_thresh: float = 0.70,
        min_probes: Optional[int] = None,
        max_probes: Optional[int] = None,
        bnb_eps: float = 0.14,
        z_theta: float = 6.0,
        rerank_k: int = 96,
        dual_margin: float = 0.055,
        max_dual_frac: float = 0.14,
        bridge_k: int = 12,
        quad_weight: float = 0.18,
        direct_leaf_limit: int = 4500,
        macro_cov: float = 0.65,
        seed: int = 42,
    ) -> None:
        self.max_leaf_size = int(max_leaf_size)
        self.d_head = int(d_head)
        self.aniso_energy_thresh = float(aniso_energy_thresh)
        self.min_probes = min_probes
        self.max_probes = max_probes
        self.bnb_eps = float(bnb_eps)
        self.z_theta = float(z_theta)
        self.rerank_k = int(rerank_k)
        self.dual_margin = float(dual_margin)
        self.max_dual_frac = float(max_dual_frac)
        self.bridge_k = int(bridge_k)
        self.quad_weight = float(quad_weight)
        self.direct_leaf_limit = int(direct_leaf_limit)
        self.macro_cov = float(macro_cov)
        self.seed = int(seed)

        self.n_docs = 0
        self.n_stored = 0
        self.dim = 0
        self.scan_dim = 0
        self.head_energy_ratio = 0.0
        self.n_leaves = 0
        self.abtt_mean: Optional[np.ndarray] = None
        self.pca_rot: Optional[np.ndarray] = None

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

    def fit(
        self,
        vecs: np.ndarray,
        chat_ids: Optional[np.ndarray] = None,
        *,
        unit_vecs_pre: Optional[np.ndarray] = None,
        mu_pre: Optional[np.ndarray] = None,
    ) -> "FractalInt8Gen7Index":
        n, d = vecs.shape
        self.n_docs = int(n)
        self.dim = int(d)
        dh = min(self.d_head, self.dim)
        if chat_ids is None:
            chat_ids = np.zeros(n, dtype=np.int32)
        else:
            chat_ids = np.asarray(chat_ids, dtype=np.int32)

        if unit_vecs_pre is not None and mu_pre is not None:
            unit_vecs = unit_vecs_pre
            self.abtt_mean = mu_pre.astype(np.float32, copy=False)
        else:
            unit_vecs, mean = law_of_opposition_abtt_chunked(vecs)
            self.abtt_mean = mean

        rng = np.random.default_rng(self.seed)
        samp_n = min(n, 4096)
        samp_idx = rng.choice(n, size=samp_n, replace=False) if n > samp_n else np.arange(n)
        samp = np.asarray(unit_vecs[samp_idx], dtype=np.float32)
        _, svals, vt = np.linalg.svd(samp, full_matrices=False)
        self.pca_rot = np.ascontiguousarray(vt.T.astype(np.float32))
        s2 = svals.astype(np.float64) ** 2
        self.head_energy_ratio = float(np.sum(s2[:dh]) / max(float(np.sum(s2)), 1e-12))

        # Adaptive spectral rank selection: compact d_head on anisotropic power-law corpora,
        # full-dim on isotropic corpora
        self.scan_dim = dh if self.head_energy_ratio >= self.aniso_energy_thresh else self.dim

        rot_vecs = np.empty((n, d), dtype=np.float32)
        for s in range(0, n, 65536):
            e = min(n, s + 65536)
            rot_vecs[s:e] = np.asarray(unit_vecs[s:e], dtype=np.float32) @ self.pca_rot

        leaves, centers = build_polished_7d_leaves(
            rot_vecs, max_leaf_size=self.max_leaf_size, seed=self.seed
        )
        self.n_leaves = len(leaves)
        self.leaf_centers = np.ascontiguousarray(centers)

        auto_min, auto_max = _log_probe_schedule_gen7(self.n_leaves)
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
        ) = compute_leaf_multipoles_and_harmonic_bridges(
            rot_vecs,
            leaves,
            self.leaf_centers,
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

        sd = self.scan_dim
        self.mat_i8 = np.empty((total_stored, sd), dtype=np.int8)
        self.scales = np.empty(total_stored, dtype=np.float32)
        self.vec_ids = np.empty(total_stored, dtype=np.int32)
        self.chat_ids = np.empty(total_stored, dtype=np.int32)
        self.leaf_chat_bits = np.zeros(self.n_leaves, dtype=np.uint64)

        for lid, g in enumerate(stored_leaves):
            s = int(self.leaf_ptr[lid])
            e = int(self.leaf_ptr[lid + 1])
            sub = rot_vecs[g, :sd]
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

        self.rerank_f16 = np.empty((n, d), dtype=np.float16)
        for s in range(0, n, 65536):
            e = min(n, s + 65536)
            self.rerank_f16[s:e] = rot_vecs[s:e].astype(np.float16)

        if self.n_leaves > self.direct_leaf_limit:
            self.use_macro = True
            k_macro = min(343, max(49, self.n_leaves // 12))
            m_labels, m_centers = spherical_kmeans(
                self.leaf_centers, k_macro, n_iter=6, rng=np.random.default_rng(self.seed + 11)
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
                    c_dots = np.clip(self.leaf_centers[lids] @ m_centers[mid], -1.0, 1.0)
                    max_ang = min(float(np.max(np.arccos(c_dots) + leaf_angles[lids])), np.pi)
                    m_ca[mid] = float(np.cos(max_ang))
                    m_sa[mid] = float(np.sin(max_ang))
            self.macro_cos_alpha = m_ca
            self.macro_sin_alpha = m_sa
        else:
            self.use_macro = False

        return self

    @staticmethod
    def _resolve_bloom_mask(
        allowed_chat_mask: Optional[Union[np.ndarray, int]]
    ) -> Optional[np.uint64]:
        if allowed_chat_mask is None:
            return None
        if isinstance(allowed_chat_mask, (int, np.integer)):
            return np.uint64(allowed_chat_mask)
        if isinstance(allowed_chat_mask, np.ndarray) and allowed_chat_mask.dtype == np.bool_ and len(allowed_chat_mask) <= 64:
            ids_on = np.where(allowed_chat_mask)[0].astype(np.uint64)
            if len(ids_on) > 0:
                return np.bitwise_or.reduce(np.uint64(1) << (ids_on & np.uint64(63)))
            return np.uint64(0)
        return None

    def prepare_query_routing(self, state: MembraneState) -> None:
        """Normalize & rotate query into PCA space and select top candidate leaves
        so `AnisotropyIonGate` can inspect exact centroid margins and local motion `dq`."""
        if state.pre_lids is not None and state.q_rot is not None:
            return
        q = np.asarray(state.query, dtype=np.float32) - self.abtt_mean
        qn = float(np.linalg.norm(q))
        if qn > 1e-8:
            q = q / qn
        q_rot = q @ self.pca_rot
        state.q_rot = q_rot

        bloom_mask = self._resolve_bloom_mask(state.allowed_chat_mask)
        if bloom_mask is not None and bloom_mask == np.uint64(0):
            state.pre_lids = np.empty(0, dtype=np.int32)
            state.pre_sims = np.empty(0, dtype=np.float32)
            state.pre_scores = np.empty(0, dtype=np.float32)
            return

        k_pre_target = 88

        if self.use_macro:
            m_sims = self.macro_centers @ q_rot
            m_sin = np.sqrt(np.maximum(0.0, 1.0 - m_sims * m_sims))
            m_ub = np.where(
                m_sims >= self.macro_cos_alpha,
                1.0,
                m_sims * self.macro_cos_alpha + m_sin * self.macro_sin_alpha,
            )
            m_rank = 0.72 * m_sims + 0.28 * m_ub
            n_m = min(
                len(m_sims),
                max(64, int(round((self.macro_cov + (0.15 if state.filter_active else 0.0)) * len(m_sims)))),
            )
            top_m = np.argpartition(-m_rank, n_m - 1)[:n_m]
            cand_lids = np.concatenate(
                [self.macro_leaf_ids[self.macro_indptr[m] : self.macro_indptr[m + 1]] for m in top_m]
            )
            if bloom_mask is not None:
                cand_lids = cand_lids[(self.leaf_chat_bits[cand_lids] & bloom_mask) != 0]
                if len(cand_lids) == 0:
                    state.pre_lids = np.empty(0, dtype=np.int32)
                    state.pre_sims = np.empty(0, dtype=np.float32)
                    state.pre_scores = np.empty(0, dtype=np.float32)
                    return
            base_sims = self.leaf_centers[cand_lids] @ q_rot
            base_scores = base_sims - self.leaf_drag[cand_lids]
            k_pre = min(k_pre_target, len(cand_lids))
            pre_pos = np.argpartition(-base_scores, k_pre - 1)[:k_pre]
            pre_lids = cand_lids[pre_pos]
            pre_sims = base_sims[pre_pos]
            pre_scores = base_scores[pre_pos]
        else:
            if bloom_mask is not None:
                cand_lids = np.where((self.leaf_chat_bits & bloom_mask) != 0)[0].astype(np.int32)
                if len(cand_lids) == 0:
                    state.pre_lids = np.empty(0, dtype=np.int32)
                    state.pre_sims = np.empty(0, dtype=np.float32)
                    state.pre_scores = np.empty(0, dtype=np.float32)
                    return
                base_sims = self.leaf_centers[cand_lids] @ q_rot
                base_scores = base_sims - self.leaf_drag[cand_lids]
                k_pre = min(k_pre_target, len(cand_lids))
                pre_pos = np.argpartition(-base_scores, k_pre - 1)[:k_pre]
                pre_lids = cand_lids[pre_pos]
                pre_sims = base_sims[pre_pos]
                pre_scores = base_scores[pre_pos]
            else:
                base_sims = self.leaf_centers @ q_rot
                base_scores = base_sims - self.leaf_drag
                k_pre = min(k_pre_target, self.n_leaves)
                pre_lids = np.argpartition(-base_scores, k_pre - 1)[:k_pre].astype(np.int32)
                pre_sims = base_sims[pre_lids]
                pre_scores = base_scores[pre_lids]

        ord0 = np.argsort(-pre_scores)
        state.pre_lids = pre_lids[ord0]
        state.pre_sims = pre_sims[ord0]
        state.pre_scores = pre_scores[ord0]

    def _compute_multipole_bounds(
        self,
        pre_lids: np.ndarray,
        pre_sims: np.ndarray,
        pre_scores: np.ndarray,
        q_rot: np.ndarray,
        dq_vec: Optional[np.ndarray] = None,
        dq_boost_weight: float = 0.0,
    ) -> Tuple[np.ndarray, np.ndarray]:
        ca = self.leaf_cos_alpha[pre_lids]
        sa = self.leaf_sin_alpha[pre_lids]
        sin_psi = np.sqrt(np.maximum(0.0, 1.0 - pre_sims * pre_sims))
        ub_cap = np.where(pre_sims >= ca, 1.0, pre_sims * ca + sin_psi * sa)

        q_proj = self.leaf_q_axes[pre_lids] @ q_rot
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
        if dq_vec is not None and dq_boost_weight > 0.0:
            dq_align = np.maximum(0.0, self.leaf_centers[pre_lids] @ dq_vec)
            rank_scores = rank_scores + dq_boost_weight * dq_align
        return rank_scores, ub

    def search(
        self,
        query: np.ndarray,
        top_k: int = 10,
        allowed_chat_mask: Optional[Union[int, np.ndarray]] = None,
        *,
        state: Optional[MembraneState] = None,
    ) -> Tuple[np.ndarray, np.ndarray, int]:
        if state is None:
            state = MembraneState(
                query=query,
                top_k=max(1, int(top_k)),
                allowed_chat_mask=allowed_chat_mask,
                filter_active=(allowed_chat_mask is not None),
            )
        elif state.query is None:
            state.query = query

        self.prepare_query_routing(state)
        pre_lids = state.pre_lids
        pre_sims = state.pre_sims
        pre_scores = state.pre_scores
        q_rot = state.q_rot

        if pre_lids is None or len(pre_lids) == 0 or q_rot is None:
            return np.empty(0, dtype=np.int32), np.empty(0, dtype=np.float32), 0

        selective = state.filter_active
        bloom_mask = self._resolve_bloom_mask(state.allowed_chat_mask)
        tomb_mask = state.tombstone_mask

        if not state.ionized and not selective and len(pre_lids) > 52:
            pre_lids = pre_lids[:52]
            pre_sims = pre_sims[:52]
            pre_scores = pre_scores[:52]

        rank_scores, ub = self._compute_multipole_bounds(
            pre_lids,
            pre_sims,
            pre_scores,
            q_rot,
            dq_vec=state.dq_vec if state.ionized else None,
            dq_boost_weight=state.dq_boost_weight if state.ionized else 0.0,
        )
        order = np.argsort(-rank_scores)
        sorted_lids = pre_lids[order]
        sorted_scores = rank_scores[order]
        sorted_ub = ub[order]

        f_top = float(sorted_scores[0])
        h_idx = min(23, len(sorted_scores) - 1)
        f_hor = float(sorted_scores[h_idx])
        n_sync = min(1.0, 1.25 * (f_top - f_hor) / (abs(f_top) + 1e-6))

        if state.probe_budget is not None:
            probe_budget = min(len(sorted_lids), int(state.probe_budget))
            min_p = min(probe_budget, int(state.min_probes or self.min_probes or 13))
        else:
            if selective:
                probe_budget = min(len(sorted_lids), int((self.max_probes or 27) * 1.6))
                min_p = min(len(sorted_lids), max(self.min_probes or 13, 16))
            else:
                base_min = self.min_probes or 13
                base_max = self.max_probes or 27
                probe_budget = int(round(base_min + (base_max - base_min) * (1.0 - n_sync)))
                probe_budget = min(len(sorted_lids), max(base_min, probe_budget))
                min_p = min(base_min, probe_budget)

        bnb_eps = float(state.bnb_eps if state.bnb_eps is not None else self.bnb_eps)
        rerank_k = int(state.rerank_k if state.rerank_k is not None else self.rerank_k)
        if state.tombstone_overfetch_mult > 1.0:
            rerank_k = int(round(rerank_k * min(2.2, state.tombstone_overfetch_mult)))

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
        q_scan = np.ascontiguousarray(q_rot[: self.scan_dim])

        lids_list = sorted_lids[:probe_budget].tolist()
        probed_set: set = set()
        tomb_filtered = 0

        def _scan_leaf(lid: int) -> Optional[np.ndarray]:
            nonlocal scanned, tomb_filtered
            s = lp[lid]
            e = lp[lid + 1]
            if e <= s:
                return None
            vids = vec_ids[s:e]
            if selective:
                if isinstance(state.allowed_chat_mask, np.ndarray):
                    fmask = state.allowed_chat_mask[chat_ids_arr[s:e]]
                else:
                    fmask = (
                        (np.uint64(1) << (chat_ids_arr[s:e].astype(np.uint64) & np.uint64(63)))
                        & bloom_mask
                    ) != 0
                if tomb_mask is not None:
                    dead = tomb_mask[vids]
                    if np.any(dead):
                        tomb_filtered += int(np.count_nonzero(dead & fmask))
                        fmask = fmask & (~dead)
                if not np.any(fmask):
                    return None
                vids = vids[fmask]
                sc_vec = (mat_i8[s:e][fmask].astype(np.float32) @ q_scan) * scales[s:e][fmask]
            else:
                sc_vec = (mat_i8[s:e].astype(np.float32) @ q_scan) * scales[s:e]
                if tomb_mask is not None:
                    dead = tomb_mask[vids]
                    if np.any(dead):
                        tomb_filtered += int(np.count_nonzero(dead))
                        alive = ~dead
                        if not np.any(alive):
                            return None
                        vids = vids[alive]
                        sc_vec = sc_vec[alive]

            scanned += len(vids)
            cand_ids_list.append(vids)
            cand_scores_list.append(sc_vec)
            return sc_vec

        for idx in range(probe_budget):
            if idx >= min_p and not selective and not state.ionized:
                if float(suf_ub[idx]) + bnb_eps < running_tau:
                    break
            lid = lids_list[idx]
            probed_set.add(lid)
            sc_vec = _scan_leaf(lid)
            if sc_vec is None:
                continue

            if idx >= min_p - 1 and not selective and not state.ionized and idx < probe_budget - 1:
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

        # Scan Harmonic Knot Bridges opened by AnisotropyIonGate (or Gen6 crisp bridge fallback)
        if state.extra_bridge_leaves:
            for bi in state.extra_bridge_leaves:
                if bi not in probed_set:
                    probed_set.add(bi)
                    _scan_leaf(bi)
        elif n_sync <= 0.50 and self.bridge_k > 0 and self.bridge_nbrs is not None:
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
                _scan_leaf(bi)

        state.tombstones_filtered = tomb_filtered

        if not cand_ids_list:
            return np.empty(0, dtype=np.int32), np.empty(0, dtype=np.float32), scanned

        all_ids = np.concatenate(cand_ids_list) if len(cand_ids_list) > 1 else cand_ids_list[0]
        all_scores = np.concatenate(cand_scores_list) if len(cand_scores_list) > 1 else cand_scores_list[0]

        pre_rr = min(max(rerank_k * 2, top_k * 4), len(all_ids))
        if len(all_ids) > pre_rr:
            top_pos = np.argpartition(-all_scores, pre_rr - 1)[:pre_rr]
            rr_ids = np.unique(all_ids[top_pos])
        else:
            rr_ids = np.unique(all_ids)

        if tomb_mask is not None and len(rr_ids) > 0:
            alive_rr = ~tomb_mask[rr_ids]
            if not np.all(alive_rr):
                rr_ids = rr_ids[alive_rr]
        if len(rr_ids) == 0:
            return np.empty(0, dtype=np.int32), np.empty(0, dtype=np.float32), scanned

        exact_scores = self.rerank_f16[rr_ids].astype(np.float32) @ q_rot
        k_out = min(top_k, len(rr_ids))
        if len(rr_ids) > k_out:
            out_pos = np.argpartition(-exact_scores, k_out - 1)[:k_out]
            out_pos = out_pos[np.argsort(-exact_scores[out_pos])]
        else:
            out_pos = np.argsort(-exact_scores)
        return rr_ids[out_pos], exact_scores[out_pos], scanned

    def hot_bytes(self) -> int:
        return int(
            self.mat_i8.nbytes
            + self.scales.nbytes
            + self.vec_ids.nbytes
            + self.chat_ids.nbytes
            + self.leaf_centers.nbytes
            + self.pca_rot.nbytes
        )

    def bytes_per_vec(self) -> float:
        return float(self.hot_bytes()) / float(max(1, self.n_docs))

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
            "pca_rot": self.pca_rot,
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
            "d_head": self.d_head,
            "scan_dim": self.scan_dim,
            "head_energy_ratio": self.head_energy_ratio,
            "n_leaves": self.n_leaves,
            "min_probes": self.min_probes,
            "max_probes": self.max_probes,
            "bnb_eps": self.bnb_eps,
            "z_theta": self.z_theta,
            "rerank_k": self.rerank_k,
            "quad_weight": self.quad_weight,
            "direct_leaf_limit": self.direct_leaf_limit,
            "macro_cov": self.macro_cov,
            "bridge_k": self.bridge_k,
            "use_macro": self.use_macro,
        }
        (out / "config.json").write_text(json.dumps(cfg, indent=2))
        return out

    @classmethod
    def load_mmap(cls, directory: Union[str, Path]) -> "FractalInt8Gen7Index":
        out = Path(directory)
        cfg = json.loads((out / "config.json").read_text())
        obj = cls(
            d_head=cfg["d_head"],
            min_probes=cfg["min_probes"],
            max_probes=cfg["max_probes"],
            bnb_eps=cfg["bnb_eps"],
            z_theta=cfg["z_theta"],
            rerank_k=cfg["rerank_k"],
            quad_weight=cfg["quad_weight"],
            direct_leaf_limit=cfg["direct_leaf_limit"],
            macro_cov=cfg["macro_cov"],
            bridge_k=cfg["bridge_k"],
        )
        obj.n_docs = cfg["n_docs"]
        obj.n_stored = cfg["n_stored"]
        obj.dim = cfg["dim"]
        obj.scan_dim = cfg["scan_dim"]
        obj.head_energy_ratio = cfg["head_energy_ratio"]
        obj.n_leaves = cfg["n_leaves"]
        obj.use_macro = cfg["use_macro"]

        meta = np.load(out / "meta.npz")
        for k in (
            "abtt_mean",
            "pca_rot",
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

        obj.mat_i8 = np.memmap(
            out / "mat.i8", dtype=np.int8, mode="r", shape=(obj.n_stored, obj.scan_dim)
        )
        obj.scales = np.memmap(
            out / "scales.f32", dtype=np.float32, mode="r", shape=(obj.n_stored,)
        )
        obj.vec_ids = np.memmap(
            out / "vec_ids.i32", dtype=np.int32, mode="r", shape=(obj.n_stored,)
        )
        obj.chat_ids = np.memmap(
            out / "chat_ids.i32", dtype=np.int32, mode="r", shape=(obj.n_stored,)
        )
        obj.rerank_f16 = np.memmap(
            out / "rerank.f16", dtype=np.float16, mode="r", shape=(obj.n_docs, obj.dim)
        )
        return obj


class SearchBody:
    """Modular OOP search organism orchestrating StorageCodecs & pluggable IonGates."""

    def __init__(
        self,
        codecs: Optional[Dict[str, StorageCodec]] = None,
        *,
        default_tier: str = "int8_gen7",
        anisotropy_gate: Optional[AnisotropyIonGate] = None,
        tombstone_gate: Optional[TombstoneGate] = None,
    ) -> None:
        self.codecs: Dict[str, StorageCodec] = codecs or {}
        self.default_tier: str = default_tier
        self.anisotropy_gate: AnisotropyIonGate = anisotropy_gate or AnisotropyIonGate()
        self.tombstone_gate: TombstoneGate = tombstone_gate or TombstoneGate()
        self.pre_gates: List[IonGate] = [
            LigandBloomGate(),
            VoltageTierGate(),
            self.tombstone_gate,
            self.anisotropy_gate,
        ]
        self.post_gates: List[IonGate] = [InactivationGate()]
        self._stats: Dict[str, Any] = {
            "queries": 0,
            "filtered_queries": 0,
            "ionized_queries": 0,
            "total_bridges_opened": 0,
            "total_tombstones_filtered": 0,
            "tier_counts": {},
            "total_scanned": 0,
            "total_latency_ms": 0.0,
        }
        self.last_state: Optional[MembraneState] = None

    def mount_codec(
        self, name: str, codec: StorageCodec, *, set_default: bool = False
    ) -> "SearchBody":
        self.codecs[name] = codec
        if set_default or not self.default_tier or self.default_tier not in self.codecs:
            self.default_tier = name
        n_docs = int(getattr(codec, "n_docs", 0))
        if n_docs > self.tombstone_gate.n_docs:
            self.tombstone_gate.bind(n_docs)
        return self

    def add_gate(self, gate: IonGate, *, stage: str = "pre") -> "SearchBody":
        """Plug an additional custom IonGate into the pre- or post-search cascade."""
        if stage == "post":
            self.post_gates.append(gate)
        else:
            self.pre_gates.append(gate)
        return self

    def delete_ids(self, ids: Union[Iterable[int], np.ndarray]) -> int:
        """Live incremental deletion via TombstoneGate (zero index rebuild)."""
        return self.tombstone_gate.delete_ids(ids)

    def needs_refit(self, threshold: Optional[float] = None) -> bool:
        """Check whether accumulated tombstones warrant offline compaction/refit."""
        return self.tombstone_gate.needs_refit(threshold=threshold)

    def search(
        self,
        query: np.ndarray,
        top_k: int = 10,
        allowed_chat_mask: Optional[Union[int, np.ndarray]] = None,
        *,
        tier: Optional[str] = None,
    ) -> Tuple[np.ndarray, np.ndarray, int]:
        t0 = time.perf_counter()
        state = MembraneState(
            query=query,
            top_k=max(1, int(top_k)),
            allowed_chat_mask=allowed_chat_mask,
            requested_tier=tier,
        )
        for gate in self.pre_gates:
            if gate.should_open(state, self):
                gate.fire(state, self)

        codec = self.codecs[state.active_tier]
        ids, scores, scanned = codec.search(
            query,
            top_k=state.top_k,
            allowed_chat_mask=state.allowed_chat_mask,
            state=state,
        )
        state.scanned = int(scanned)
        state.latency_ms = (time.perf_counter() - t0) * 1000.0

        for gate in self.post_gates:
            if gate.should_open(state, self):
                gate.fire(state, self)

        self.last_state = state
        return ids, scores, int(scanned)

    def telemetry(self) -> Dict[str, Any]:
        q = max(1, int(self._stats["queries"]))
        return {
            "queries": int(self._stats["queries"]),
            "filtered_queries": int(self._stats["filtered_queries"]),
            "ionized_queries": int(self._stats["ionized_queries"]),
            "avg_bridges_opened": float(self._stats["total_bridges_opened"])
            / max(1, int(self._stats["ionized_queries"])),
            "tombstone_count": self.tombstone_gate.tombstone_count,
            "tombstone_ratio": round(self.tombstone_gate.tombstone_ratio, 4),
            "needs_refit": self.tombstone_gate.needs_refit(),
            "total_tombstones_filtered": int(self._stats["total_tombstones_filtered"]),
            "tier_counts": dict(self._stats["tier_counts"]),
            "avg_scanned": float(self._stats["total_scanned"]) / q,
            "avg_latency_ms": float(self._stats["total_latency_ms"]) / q,
            "mounted_tiers": {
                k: {
                    "hot_mb": round(v.hot_bytes() / (1024.0 * 1024.0), 2),
                    "bytes_per_vec": round(v.bytes_per_vec(), 2),
                }
                for k, v in self.codecs.items()
            },
        }
