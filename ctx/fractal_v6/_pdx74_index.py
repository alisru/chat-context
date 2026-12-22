"""Generation 6 Agent 1 — Method 2: Gen6PDX (Strict 74.0 B/vec, 0% Duplication).

Refines Gen5KadanoffPDX / CherryPickedGen5PDX toward 0.995+ R@10 at <1.8 ms p50:
- Chunked 65,536-row Law-of-Opposition ABTT (float16-safe for 1M+)
- 2-tier 7^d Spherical K-Means + Law-of-Half split + tiny-leaf merge + post-split 1-pass global polish
- Kadanoff-Baker Per-Leaf RMS Residual Equalization (0 B/vec extra payload, sharper 4-bit head)
- Combined Barnes-Hut Multipole Upper Bound + Rank-2 Quadrupole + VFT Universal Drag + Bridges
- Logarithmic n_leaves probe scaling + calibrated f_24 n_sync adaptive probing
- Single-batch SIMD 4-bit BLAS sgemv head (32 B/vec)
- Vectorized np.unpackbits + BLAS sgemv 320-d QR-orthogonal 1-bit tail (40 B/vec + 2 B float16 scale)
- CSR-contiguous float16 Stage-3 exact rerank + uint64 leaf_chat_bits Bloom filter + mmap
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Union

import numpy as np

from ._pdx_helpers import (
    ALEPH_U,
    build_7d_polished_leaves,
    build_macro_cones,
    compute_leaf_multipoles_and_bridges,
    law_of_opposition_abtt_chunked,
)


class Gen6PDX:
    """Strict 74.0 B/vec (0% duplication) Gen 6 PDX-LM4 Index."""

    def __init__(
        self,
        max_leaf_size: int = 340,
        direct_leaf_limit: int = 4500,
        min_probes: Optional[int] = None,
        max_probes: Optional[int] = None,
        head_keep_frac: float = 0.65,
        rerank_k: int = 720,
        quad_weight: float = 0.18,
        z_theta: float = 3.5,
        bridge_extra: int = 4,
        seed: int = 42,
    ):
        self.max_leaf_size = max_leaf_size
        self.direct_leaf_limit = direct_leaf_limit
        self.min_probes = min_probes
        self.max_probes = max_probes
        self.head_keep_frac = head_keep_frac
        self.rerank_k = rerank_k
        self.quad_weight = quad_weight
        self.z_theta = z_theta
        self.bridge_extra = bridge_extra
        self.seed = seed

    def fit(
        self,
        vecs: np.ndarray,
        chat_ids: Optional[np.ndarray] = None,
        unit_vecs_pre: Optional[np.ndarray] = None,
        mu_pre: Optional[np.ndarray] = None,
    ) -> "Gen6PDX":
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

        order = np.argsort(assign, kind="mergesort")
        self.csr_ids = order.astype(np.int32)
        sorted_lids = assign[order]
        counts = np.bincount(sorted_lids, minlength=self.n_leaves)
        self.csr_offsets = np.zeros(self.n_leaves + 1, dtype=np.int64)
        self.csr_offsets[1:] = np.cumsum(counts)
        self._ptr_list = self.csr_offsets.tolist()
        self.leaf_drag = (ALEPH_U * np.log1p(counts.astype(np.float32))).astype(np.float32)

        (
            self.cos_alpha,
            self.sin_alpha,
            self.quad_axes,
            self.quad_rms,
            self.quad_max,
            self.rem_max,
            self.rem_1d,
            self.leaf_res_rms,
            _,
            self.bridges,
        ) = compute_leaf_multipoles_and_bridges(
            unit_vecs, assign, self.leaf_centers, max_dual_frac=0.0
        )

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

        # Kadanoff-Baker RMS-equalized Residual PCA (64-d) + QR-Orthogonal Tail Rotation (320-d)
        rng = np.random.default_rng(self.seed + 99)
        samp_n = min(16384, n)
        samp_pos = rng.choice(n, size=samp_n, replace=False)
        samp_ids = self.csr_ids[samp_pos]
        samp_lids = sorted_lids[samp_pos]
        samp_res = (unit_vecs[samp_ids].astype(np.float32, copy=False) - self.leaf_centers[samp_lids]) / self.leaf_res_rms[samp_lids, None]
        cov = (samp_res.T @ samp_res) / float(samp_n)
        _, eigvecs = np.linalg.eigh(cov.astype(np.float64))
        pca_basis = eigvecs[:, ::-1].astype(np.float32)
        q_rand, _ = np.linalg.qr(rng.standard_normal((d - 64, d - 64)).astype(np.float32))
        rot = np.empty((d, d), dtype=np.float32)
        rot[:, :64] = pca_basis[:, :64]
        rot[:, 64:] = pca_basis[:, 64:] @ q_rand
        self.rot = rot

        samp_rot_head = samp_res @ rot[:, :64]
        head_std = np.std(samp_rot_head, axis=0)
        self.head_clip = np.maximum(3.0 * head_std, 1e-6).astype(np.float32)

        # CSR-contiguous rerank_f16 & strict 74.0 B/vec PDX payload (32 + 40 + 2)
        self.rerank_f16 = np.empty((n, d), dtype=np.float16)
        self.packed_head = np.empty((n, 32), dtype=np.uint8)
        self.packed_tail = np.empty((n, 40), dtype=np.uint8)
        self.tail_scale = np.empty(n, dtype=np.float16)

        inv_step = (15.0 / (2.0 * self.head_clip)).astype(np.float32)
        for s in range(0, n, 65536):
            e = min(n, s + 65536)
            vb_f16 = unit_vecs[self.csr_ids[s:e]]
            self.rerank_f16[s:e] = vb_f16 if vb_f16.dtype == np.float16 else vb_f16.astype(np.float16)
            lids_b = sorted_lids[s:e]
            res_raw = vb_f16.astype(np.float32, copy=False) - self.leaf_centers[lids_b]
            res_eq = res_raw / self.leaf_res_rms[lids_b, None]
            r_rot_head = res_eq @ rot[:, :64]
            h = np.clip(np.rint((r_rot_head + self.head_clip) * inv_step), 0, 15).astype(np.uint8)
            self.packed_head[s:e] = (h[:, 0::2] << 4) | h[:, 1::2]

            t_raw = res_raw @ rot[:, 64:]
            self.tail_scale[s:e] = np.mean(np.abs(t_raw), axis=1).astype(np.float16)
            self.packed_tail[s:e] = np.packbits((t_raw >= 0.0).astype(np.uint8), axis=1, bitorder="little")

        self.macro = build_macro_cones(
            self.leaf_centers, self.cos_alpha, direct_leaf_limit=self.direct_leaf_limit, seed=self.seed
        )
        self._update_probe_bounds()
        return self

    def _update_probe_bounds(self) -> None:
        scale_f = max(0.0, math.log2(max(1, self.n_leaves) / 1000.0))
        base_min = 18 if self.min_probes is None else self.min_probes
        base_max = 40 if self.max_probes is None else self.max_probes
        self._n_min_scaled = int(round(base_min + 6.0 * scale_f))
        self._n_max_scaled = int(round(base_max + 10.0 * scale_f))

    def hot_payload_bytes(self) -> int:
        return int(self.packed_head.nbytes + self.packed_tail.nbytes + self.tail_scale.nbytes)

    def bytes_per_vec(self) -> float:
        return self.hot_payload_bytes() / max(self.n_vecs, 1)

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
            m_ub = np.where(
                m_dots >= self.macro["cos_alpha_m"],
                1.0,
                np.minimum(1.0, m_dots * self.macro["cos_alpha_m"] + m_sin * self.macro["sin_alpha_m"]),
            )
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

        n_min = self._n_min_scaled if not has_filter else max(self._n_min_scaled, 22)
        n_max = self._n_max_scaled if not has_filter else min(len(base), self._n_max_scaled + 18)
        k_pre = min(len(base), max(n_max + 18, 56))
        if len(base) > k_pre:
            pre_idx = np.argpartition(-base, k_pre - 1)[:k_pre]
        else:
            pre_idx = np.arange(len(base), dtype=np.int32)
        pre_lids = cand_lids[pre_idx] if cand_lids is not None else pre_idx
        pre_dots = dots[pre_idx]

        # Rank-2 Barnes-Hut Quadrupole + spherical cap blend
        ca = self.cos_alpha[pre_lids]
        sa = self.sin_alpha[pre_lids]
        sin_psi = np.sqrt(np.maximum(0.0, 1.0 - pre_dots * pre_dots))
        ub_cap = np.where(pre_dots >= ca, 1.0, pre_dots * ca + sin_psi * sa)
        q_proj = self.quad_axes[pre_lids] @ q
        p0, p1 = q_proj[:, 0], q_proj[:, 1]
        rms0, rms1 = self.quad_rms[pre_lids, 0], self.quad_rms[pre_lids, 1]
        pre_sc = base[pre_idx] + self.quad_weight * (np.abs(p0) * rms0 + np.abs(p1) * rms1) + 0.05 * ub_cap

        ord_idx = np.argsort(-pre_sc)
        sorted_lids = pre_lids[ord_idx]
        sorted_sc = pre_sc[ord_idx]
        sorted_dots = pre_dots[ord_idx]

        f_top = float(sorted_sc[0])
        f_24 = float(sorted_sc[min(23, len(sorted_sc) - 1)])
        n_sync = min(1.0, 1.5 * (f_top - f_24) / (abs(f_top) + 1e-6))
        probe_budget = min(len(sorted_lids), max(n_min, int(round(n_min + (n_max - n_min) * (1.0 - n_sync)))))

        probe_lids = sorted_lids[:probe_budget].tolist()
        probe_dots = sorted_dots[:probe_budget].tolist()

        if n_sync <= 0.45 and self.bridges.shape[1] > 0 and self.bridge_extra > 0:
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
                probe_dots.extend((self.leaf_centers[added] @ q).tolist())

        ptr_list = self._ptr_list
        pos_list: List[np.ndarray] = []
        base_vals: List[float] = []
        rms_vals: List[float] = []
        lengths: List[int] = []

        if has_filter:
            allowed_list = list(allowed_chat_ids) if allowed_chat_ids is not None else None
            for lid, c_dot in zip(probe_lids, probe_dots):
                s, e = ptr_list[lid], ptr_list[lid + 1]
                if e <= s:
                    continue
                cids = self.csr_chat_ids[s:e]
                if allowed_list is not None:
                    fmask = np.isin(cids, allowed_list)
                else:
                    fmask = ((np.uint64(1) << (cids.astype(np.uint64) & np.uint64(63))) & np.uint64(allowed_chat_mask)) != 0
                if not np.any(fmask):
                    continue
                pos = np.flatnonzero(fmask).astype(np.int32) + s
                pos_list.append(pos)
                base_vals.append(float(c_dot))
                rms_vals.append(float(self.leaf_res_rms[lid]))
                lengths.append(len(pos))
        else:
            for lid, c_dot in zip(probe_lids, probe_dots):
                s, e = ptr_list[lid], ptr_list[lid + 1]
                if e <= s:
                    continue
                pos_list.append(np.arange(s, e, dtype=np.int32))
                base_vals.append(float(c_dot))
                rms_vals.append(float(self.leaf_res_rms[lid]))
                lengths.append(e - s)

        if not pos_list:
            return np.empty(0, dtype=np.int32), np.empty(0, dtype=np.float32), 0

        all_pos = np.concatenate(pos_list, axis=0)
        leaf_base = np.repeat(np.array(base_vals, dtype=np.float32), lengths)
        leaf_rms_vec = np.repeat(np.array(rms_vals, dtype=np.float32), lengths)
        scanned = len(all_pos)

        q_rot = q @ self.rot
        # Stage 2a: Single-batch SIMD 4-bit BLAS sgemv head scaled by Kadanoff-Baker per-leaf RMS
        step_vec = (2.0 * self.head_clip / 15.0).astype(np.float32)
        qh = q_rot[:64] * step_vec
        qh_even = qh[0::2]
        qh_odd = qh[1::2]
        qh_bias = float(np.sum(q_rot[:64] * self.head_clip))
        ph = self.packed_head[all_pos]
        head_raw = (ph >> 4).astype(np.float32) @ qh_even + (ph & 0x0F).astype(np.float32) @ qh_odd - qh_bias
        head_sc = leaf_base + leaf_rms_vec * head_raw

        # Stage 2b: Head-prune before vectorized unpackbits + BLAS sgemv 320-d tail
        keep_n = max(min(scanned, self.rerank_k), int(round(scanned * self.head_keep_frac)))
        if scanned > keep_n:
            k_idx = np.argpartition(-head_sc, keep_n - 1)[:keep_n]
            pos2 = all_pos[k_idx]
            sc2 = head_sc[k_idx]
        else:
            pos2 = all_pos
            sc2 = head_sc

        q_tail = q_rot[64:]
        q_tail_sum = float(np.sum(q_tail))
        bits = np.unpackbits(self.packed_tail[pos2], axis=1, bitorder="little").astype(np.float32)
        t_acc = 2.0 * (bits @ q_tail) - q_tail_sum
        total_sc = sc2 + t_acc * self.tail_scale[pos2].astype(np.float32)

        rr_k = min(len(pos2), max(top_k, self.rerank_k))
        if len(pos2) > rr_k:
            top_rr = np.argpartition(-total_sc, rr_k - 1)[:rr_k]
            rr_pos = pos2[top_rr]
        else:
            rr_pos = pos2

        # Stage 3: CSR-contiguous float16 exact rerank
        exact_scores = self.rerank_f16[rr_pos].astype(np.float32) @ q
        k_out = min(top_k, len(rr_pos))
        if len(rr_pos) > k_out:
            top_out = np.argpartition(-exact_scores, k_out - 1)[:k_out]
            out_ids = self.csr_ids[rr_pos[top_out]]
            out_sc = exact_scores[top_out]
        else:
            out_ids = self.csr_ids[rr_pos]
            out_sc = exact_scores
        ord_out = np.argsort(-out_sc)
        return out_ids[ord_out], out_sc[ord_out], scanned

    def save_mmap(self, directory: Union[str, Path]) -> Path:
        out = Path(directory)
        out.mkdir(parents=True, exist_ok=True)
        np.asarray(self.packed_head, dtype=np.uint8).tofile(out / "packed_head.u8")
        np.asarray(self.packed_tail, dtype=np.uint8).tofile(out / "packed_tail.u8")
        np.asarray(self.tail_scale, dtype=np.float16).tofile(out / "tail_scale.f16")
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
            "leaf_res_rms": self.leaf_res_rms,
            "leaf_drag": self.leaf_drag,
            "leaf_chat_bits": self.leaf_chat_bits,
            "bridges": self.bridges,
            "csr_offsets": self.csr_offsets,
            "rot": self.rot,
            "head_clip": self.head_clip,
        }
        if self.macro is not None:
            for k, v in self.macro.items():
                meta_arrays[f"macro_{k}"] = v
        np.savez(out / "meta.npz", **meta_arrays)
        cfg = {
            "n_vecs": self.n_vecs,
            "dim": self.dim,
            "n_leaves": self.n_leaves,
            "max_leaf_size": self.max_leaf_size,
            "direct_leaf_limit": self.direct_leaf_limit,
            "min_probes": self.min_probes,
            "max_probes": self.max_probes,
            "head_keep_frac": self.head_keep_frac,
            "rerank_k": self.rerank_k,
            "quad_weight": self.quad_weight,
            "z_theta": self.z_theta,
            "bridge_extra": self.bridge_extra,
            "has_macro": self.macro is not None,
            "has_chat": self.chat_ids is not None,
        }
        (out / "config.json").write_text(json.dumps(cfg))
        return out

    @classmethod
    def load_mmap(cls, directory: Union[str, Path]) -> "Gen6PDX":
        out = Path(directory)
        cfg = json.loads((out / "config.json").read_text())
        obj = cls(
            max_leaf_size=cfg["max_leaf_size"],
            direct_leaf_limit=cfg["direct_leaf_limit"],
            min_probes=cfg["min_probes"],
            max_probes=cfg["max_probes"],
            head_keep_frac=cfg["head_keep_frac"],
            rerank_k=cfg["rerank_k"],
            quad_weight=cfg["quad_weight"],
            z_theta=cfg["z_theta"],
            bridge_extra=cfg["bridge_extra"],
        )
        obj.n_vecs = cfg["n_vecs"]
        obj.dim = cfg["dim"]
        obj.n_leaves = cfg["n_leaves"]

        meta = np.load(out / "meta.npz")
        for k in (
            "mu_abtt", "leaf_centers", "cos_alpha", "sin_alpha", "quad_axes",
            "quad_rms", "leaf_res_rms", "leaf_drag", "leaf_chat_bits",
            "bridges", "csr_offsets", "rot", "head_clip",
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

        obj.packed_head = np.memmap(out / "packed_head.u8", dtype=np.uint8, mode="r", shape=(obj.n_vecs, 32))
        obj.packed_tail = np.memmap(out / "packed_tail.u8", dtype=np.uint8, mode="r", shape=(obj.n_vecs, 40))
        obj.tail_scale = np.memmap(out / "tail_scale.f16", dtype=np.float16, mode="r", shape=(obj.n_vecs,))
        obj.csr_ids = np.memmap(out / "csr_ids.i32", dtype=np.int32, mode="r", shape=(obj.n_vecs,))
        obj.rerank_f16 = np.memmap(out / "rerank.f16", dtype=np.float16, mode="r", shape=(obj.n_vecs, obj.dim))
        if cfg["has_chat"]:
            obj.csr_chat_ids = np.memmap(out / "csr_chat_ids.i32", dtype=np.int32, mode="r", shape=(obj.n_vecs,))
            obj.chat_ids = np.memmap(out / "chat_ids.i32", dtype=np.int32, mode="r", shape=(obj.n_vecs,))
        else:
            obj.csr_chat_ids = None
            obj.chat_ids = None
        obj._update_probe_bounds()
        return obj
