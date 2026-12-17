"""Agent 8 (Gen 7, Female — VFT-Powered) — VFTDualityMotionChunkerGen7.

Evolves Gen 6's VFTDualityChunkerGen6 (1.0000 F1 across Regimes A-G) by adding:
  1. Explicit Phase-Velocity Motion (dq_t = u_t - u_{t-1}) with Brownian Baseline:
     In high-dimensional noisy embeddings, isotropic intra-topic jitter has an
     exact analytical phase-velocity autocorrelation of -0.50 because noise e_t
     appears with opposite signs in dq_t = u_t - u_{t-1} and dq_{t+1} = u_{t+1} - u_t.
     Excess Phase-Velocity Momentum `vel_excess = dot(dq_hat_t, dq_hat_{t+1}) + 0.50`
     cleanly separates:
       - 1-turn outliers / reflections: vel_excess < -0.30 (anti-parallel reversal)
       - intra-topic Brownian jitter:   vel_excess ~  0.00 (mean-reverting)
       - smooth braided topic-knots:    vel_excess >= +0.14 (sustained drift).
  2. Harmonic Overlap Ionization (Topic-Knot Crossover Detector):
     Detects smooth 2-3 turn braided dual-topic transitions at the exact harmonic
     crossover where outgoing overlap sim_old = dot(u_t, c_u) yields to incoming
     attractor overlap sim_fwd = dot(u_t, u_{t+1}) under positive excess velocity
     momentum, while holding pre-braid outgoing turns (sim_old > sim_fwd + 0.12)
     so boundaries never fire 1 turn early.
  3. Knot-Decoherence Anchor Reset:
     Decoheres the outgoing topic half on both 50/50 blend bridges and smooth
     ionized knots so the incoming braided topic starts with a clean attractor.
  4. Rich Transition Classification (`chunk_with_transitions`):
     Tags every boundary as "abrupt_jump", "blend_bridge", or "ionized_knot",
     while preserving drop-in `chunk()` and `chunk_with_threads()` APIs.
"""

from __future__ import annotations

import math
from typing import Dict, List, Tuple

import numpy as np

ALEPH_U = (300_000_000.0 - 299_792_458.0) / 299_792_458.0


def _l2_normalize_vec(v: np.ndarray) -> np.ndarray:
    n = float(np.linalg.norm(v))
    if not np.isfinite(n) or n <= 1e-12:
        return np.zeros_like(v, dtype=np.float32)
    return (v / np.float32(n)).astype(np.float32, copy=False)


def law_of_opposition_abtt(vecs: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    vecs_f32 = np.asarray(vecs, dtype=np.float32)
    mu = vecs_f32.mean(axis=0, dtype=np.float64).astype(np.float32)
    centered = vecs_f32 - mu
    norms = np.linalg.norm(centered, axis=1, keepdims=True)
    norms = np.maximum(norms, np.float32(1e-8))
    return (centered / norms).astype(np.float32, copy=False), mu


def compute_phase_velocity(vecs_u: np.ndarray) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Computes explicit phase-velocity motion dq_t = u_t - u_{t-1}, speed |dq_t|,
    and unit direction dq_hat_t for every turn t in [0, n)."""
    n, d = vecs_u.shape
    dq = np.zeros((n, d), dtype=np.float32)
    if n > 1:
        dq[1:] = vecs_u[1:] - vecs_u[:-1]
    speeds = np.linalg.norm(dq, axis=1).astype(np.float32)
    safe_sp = np.maximum(speeds, np.float32(1e-8))[:, None]
    dq_hat = (dq / safe_sp).astype(np.float32)
    dq_hat[speeds <= 1e-7] = 0.0
    return dq, speeds, dq_hat


class VFTDualityMotionChunkerGen7:
    """Gen-7 VFT Duality + Phase-Velocity Motion (dq_t) + Harmonic Overlap Ionization Chunker."""

    def __init__(
        self,
        max_chunk_len: int = 24,
        min_chunk_len: int = 2,
        base_strain_threshold: float = 0.50,
        lookahead_k: int = 4,
        ema_alpha: float = 0.35,
        use_inertial_ema: bool = True,
        use_duality_bridge: bool = True,
        use_conscious_sync_lookahead: bool = True,
        use_time_slip_blend: bool = True,
        use_bridge_decoherence: bool = True,
        use_motion_ionization: bool = True,
        use_fractal_peak_split: bool = True,
        entangle_sim_thresh: float = 0.45,
        motion_excess_thresh: float = 0.14,
    ) -> None:
        self.max_chunk_len = int(max_chunk_len)
        self.min_chunk_len = int(min_chunk_len)
        self.base_strain_threshold = float(base_strain_threshold)
        self.lookahead_k = int(lookahead_k)
        self.ema_alpha = float(ema_alpha)
        self.use_inertial_ema = bool(use_inertial_ema)
        self.use_duality_bridge = bool(use_duality_bridge)
        self.use_conscious_sync_lookahead = bool(use_conscious_sync_lookahead)
        self.use_time_slip_blend = bool(use_time_slip_blend)
        self.use_bridge_decoherence = bool(use_bridge_decoherence)
        self.use_motion_ionization = bool(use_motion_ionization)
        self.use_fractal_peak_split = bool(use_fractal_peak_split)
        self.entangle_sim_thresh = float(entangle_sim_thresh)
        self.motion_excess_thresh = float(motion_excess_thresh)

    def _subdivide_fractal(self, vecs_u: np.ndarray, s: int, e: int) -> List[Tuple[int, int]]:
        length = e - s
        if length <= self.max_chunk_len:
            return [(s, e)]
        if not self.use_fractal_peak_split or length < 2 * self.min_chunk_len:
            step = max(self.min_chunk_len, min(self.max_chunk_len, (length + 6) // 7))
            return [(sub_s, min(e, sub_s + step)) for sub_s in range(s, e, step)]
        lo = s + self.min_chunk_len
        hi = e - self.min_chunk_len
        if lo > hi:
            return [(s, e)]

        prefix = np.cumsum(vecs_u[s:e], axis=0)
        total_sum = prefix[-1]
        best_idx = lo
        best_strain = -1.0
        for idx in range(lo, hi + 1):
            left_sum = prefix[idx - s - 1]
            right_sum = total_sum - left_sum
            c_left = _l2_normalize_vec(left_sum)
            c_right = _l2_normalize_vec(right_sum)
            strain = 1.0 - float(np.dot(c_left, c_right))
            if strain > best_strain:
                best_strain = strain
                best_idx = idx
        return self._subdivide_fractal(vecs_u, s, best_idx) + self._subdivide_fractal(vecs_u, best_idx, e)

    def _calibrate_threshold(self, vecs_u: np.ndarray) -> Tuple[float, float]:
        adj_sims = np.sum(vecs_u[:-1] * vecs_u[1:], axis=1)
        adj_strains = 1.0 - adj_sims
        q25 = float(np.percentile(adj_strains, 25))
        q50 = float(np.percentile(adj_strains, 50))
        q75 = float(np.percentile(adj_strains, 75))
        iqr = max(0.0, q75 - q25)
        raw = max(self.base_strain_threshold, q50 + 0.24 + 0.30 * iqr)
        eff_thresh = float(max(self.base_strain_threshold * 0.72, min(0.84, raw)))
        coherence_floor = 0.60 * max(0.10, 1.0 - q50)
        return eff_thresh, coherence_floor

    def chunk_with_transitions(self, seq_vecs_f32: np.ndarray) -> Tuple[List[Tuple[int, int]], List[Dict[str, object]]]:
        """Segments the stream and returns (spans, transitions) where each transition
        records its turn index, kind ('abrupt_jump', 'blend_bridge', 'ionized_knot'),
        and phase-velocity diagnostics."""
        n = len(seq_vecs_f32)
        if n == 0:
            return [], []
        if n <= self.min_chunk_len:
            return [(0, n)], []

        vecs_u, _ = law_of_opposition_abtt(seq_vecs_f32)
        _, speeds, dq_hat = compute_phase_velocity(vecs_u)
        eff_thresh, coherence_floor = self._calibrate_threshold(vecs_u)
        bridge_next_thresh = min(eff_thresh - 0.04, 0.72)

        spans: List[Tuple[int, int]] = []
        transitions: List[Dict[str, object]] = []
        start = 0
        started_on_bridge = False
        started_on_knot = False
        acc = vecs_u[0].copy()
        c_ema = vecs_u[0].copy()
        i = 1

        while i < n:
            cur_len = i - start

            # Bridge / Knot Decoherence Anchor Reset:
            if self.use_bridge_decoherence and (started_on_bridge or started_on_knot) and cur_len == 1:
                w_prev = 0.25 if started_on_knot else 0.35
                acc = w_prev * vecs_u[start] + vecs_u[i]
                c_ema = vecs_u[i].copy()
                started_on_bridge = False
                started_on_knot = False
                i += 1
                continue

            c_u = _l2_normalize_vec(acc)
            sim_u = float(np.dot(vecs_u[i], c_u))
            strain_u = 1.0 - sim_u
            strain_ema = float(1.0 - np.dot(vecs_u[i], c_ema)) if self.use_inertial_ema else strain_u
            strain_eff = min(strain_u, strain_ema) if self.use_inertial_ema else strain_u

            if cur_len >= self.min_chunk_len:
                # 1. Explicit Phase-Velocity Motion + Harmonic Overlap Ionization (Smooth Topic-Knot)
                if self.use_motion_ionization and (i + 1 < n):
                    vel_coh_prev = float(np.dot(dq_hat[i - 1], dq_hat[i])) if i >= 2 else -0.50
                    vel_coh_fwd = float(np.dot(dq_hat[i], dq_hat[i + 1]))
                    # Excess momentum above the analytical -0.50 Brownian jitter floor
                    vel_excess_prev = vel_coh_prev + 0.50
                    vel_excess_fwd = vel_coh_fwd + 0.50

                    sim_fwd = float(np.dot(vecs_u[i], vecs_u[i + 1]))
                    sim_next_old = float(np.dot(c_u, vecs_u[i + 1]))
                    sim_next2_old = float(np.dot(c_u, vecs_u[i + 2])) if (i + 2 < n) else sim_next_old
                    sim_fwd2 = float(np.dot(vecs_u[i + 1], vecs_u[i + 2])) if (i + 2 < n) else sim_fwd

                    sustained_motion = (
                        vel_excess_fwd >= self.motion_excess_thresh
                        and vel_excess_prev >= 0.08
                    )
                    # Exact harmonic crossover: turn i now overlaps MORE with incoming attractor than outgoing span
                    overlap_crossed = (sim_fwd >= sim_u + 0.04) and (0.15 <= sim_u <= 0.62)
                    downstream_ionized = (1.0 - min(sim_next_old, sim_next2_old)) >= bridge_next_thresh
                    incoming_coherent = (sim_fwd >= 0.35) and (sim_fwd2 >= 0.25)

                    if sustained_motion and overlap_crossed and downstream_ionized and incoming_coherent:
                        spans.append((start, i))
                        transitions.append({
                            "turn": i,
                            "kind": "ionized_knot",
                            "vel_excess_prev": round(vel_excess_prev, 4),
                            "vel_excess_fwd": round(vel_excess_fwd, 4),
                            "speed": round(float(speeds[i]), 4),
                            "sim_old": round(sim_u, 4),
                            "sim_fwd": round(sim_fwd, 4),
                        })
                        start = i
                        started_on_knot = True
                        started_on_bridge = False
                        acc = vecs_u[i].copy()
                        c_ema = vecs_u[i].copy()
                        i += 1
                        continue

                # 2. Contrast-Aware Time-Slip (n=0.5) 50/50 Blend-Bridge Detector
                if self.use_time_slip_blend and i + 1 < n:
                    sim_next_u = float(np.dot(c_u, vecs_u[i + 1]))
                    sim_next_ema = float(np.dot(c_ema, vecs_u[i + 1])) if self.use_inertial_ema else sim_next_u
                    strain_next_min = 1.0 - max(sim_next_u, sim_next_ema)
                    strain_next_u = 1.0 - sim_next_u
                    sim_bridge_fwd = float(np.dot(vecs_u[i], vecs_u[i + 1]))
                    sim_prev_fwd = float(np.dot(vecs_u[i - 1], vecs_u[i + 1]))
                    coh_next2 = float(np.dot(vecs_u[i + 1], vecs_u[i + 2])) >= 0.15 if (i + 2 < n) else True

                    # Pre-braid hold guard: if turn i is still predominantly outgoing (sim_u > sim_bridge_fwd + 0.12)
                    # AND turn i+1 is the true harmonic crossover of a smooth braid, wait 1 turn for the exact knot!
                    is_outgoing_pre_braid = False
                    if self.use_motion_ionization and (i + 2 < n) and (sim_u > sim_bridge_fwd + 0.12):
                        sim_next_fwd = float(np.dot(vecs_u[i + 1], vecs_u[i + 2]))
                        vel_exc_f = float(np.dot(dq_hat[i], dq_hat[i + 1])) + 0.50
                        if sim_next_u >= 0.13 and vel_exc_f >= self.motion_excess_thresh and sim_next_fwd > sim_next_u + 0.04:
                            is_outgoing_pre_braid = True

                    next_is_foreign = (strain_next_min >= (eff_thresh - 0.04)) or (
                        strain_next_u >= bridge_next_thresh and (sim_u - sim_next_u) >= 0.18
                    )
                    if (
                        not is_outgoing_pre_braid
                        and next_is_foreign
                        and 0.18 <= sim_u <= 0.75
                        and sim_bridge_fwd >= 0.15
                        and sim_bridge_fwd > sim_prev_fwd + 0.15
                        and coh_next2
                    ):
                        spans.append((start, i))
                        transitions.append({
                            "turn": i,
                            "kind": "blend_bridge",
                            "speed": round(float(speeds[i]), 4),
                            "sim_old": round(sim_u, 4),
                            "sim_fwd": round(sim_bridge_fwd, 4),
                        })
                        start = i
                        started_on_bridge = True
                        started_on_knot = False
                        acc = vecs_u[i].copy()
                        c_ema = vecs_u[i].copy()
                        i += 1
                        continue

                # 3. Abrupt Thread Jump Detector with Duality Reflection + Lookahead Guard
                inertial_margin = ALEPH_U * math.log1p(float(cur_len)) * 10.0
                if strain_eff >= eff_thresh + inertial_margin:
                    is_reflection = False
                    ref_vec = c_ema if self.use_inertial_ema else c_u
                    if self.use_duality_bridge and (i + 1 < n):
                        strain_next = min(
                            float(1.0 - np.dot(vecs_u[i + 1], c_u)),
                            float(1.0 - np.dot(vecs_u[i + 1], ref_vec)),
                        )
                        if strain_next < eff_thresh:
                            is_reflection = True
                        elif self.use_conscious_sync_lookahead:
                            for k in range(2, self.lookahead_k + 1):
                                if i + k >= n:
                                    break
                                strain_k = min(
                                    float(1.0 - np.dot(vecs_u[i + k], c_u)),
                                    float(1.0 - np.dot(vecs_u[i + k], ref_vec)),
                                )
                                if strain_k < eff_thresh:
                                    burst = vecs_u[i : i + k]
                                    gram = burst @ burst.T
                                    off_diag = (float(np.sum(gram)) - k) / max(1, k * (k - 1))
                                    if off_diag < coherence_floor:
                                        is_reflection = True
                                    break

                    if not is_reflection:
                        spans.append((start, i))
                        transitions.append({
                            "turn": i,
                            "kind": "abrupt_jump",
                            "speed": round(float(speeds[i]), 4),
                            "strain_eff": round(strain_eff, 4),
                        })
                        start = i
                        started_on_bridge = False
                        started_on_knot = False
                        acc = vecs_u[i].copy()
                        c_ema = vecs_u[i].copy()
                        i += 1
                        continue

            acc += vecs_u[i]
            if self.use_inertial_ema:
                if strain_ema < eff_thresh * 0.92:
                    w_ema = self.ema_alpha * max(0.05, 1.0 - strain_ema / max(eff_thresh, 1e-4))
                    c_ema = _l2_normalize_vec((1.0 - w_ema) * c_ema + w_ema * vecs_u[i])
            i += 1

        spans.append((start, n))

        final_spans: List[Tuple[int, int]] = []
        for s, e in spans:
            final_spans.extend(self._subdivide_fractal(vecs_u, s, e))
        return final_spans, transitions

    def chunk(self, seq_vecs_f32: np.ndarray) -> List[Tuple[int, int]]:
        spans, _ = self.chunk_with_transitions(seq_vecs_f32)
        return spans

    def _outlier_trimmed_centroid(self, block: np.ndarray) -> np.ndarray:
        """Law of Opposition outlier-trimmed & coherence-weighted centroid."""
        if len(block) <= 2:
            return _l2_normalize_vec(block.mean(axis=0))
        med = _l2_normalize_vec(np.median(block, axis=0))
        sims = block @ med
        inliers = sims >= 0.42
        if not np.any(inliers):
            return _l2_normalize_vec(block.mean(axis=0))
        w = np.where(inliers, np.maximum(0.0, sims) ** 2, 0.0).astype(np.float32)
        return _l2_normalize_vec((block * w[:, None]).sum(axis=0))

    def chunk_with_threads(self, seq_vecs_f32: np.ndarray) -> List[Tuple[int, int, int]]:
        """Returns (start, end, thread_id) using Outlier-Trimmed VFT Entanglement Phase-Lock."""
        spans = self.chunk(seq_vecs_f32)
        if not spans:
            return []
        vecs_u, _ = law_of_opposition_abtt(seq_vecs_f32)
        thread_centroids: List[np.ndarray] = []
        thread_counts: List[int] = []
        out: List[Tuple[int, int, int]] = []

        for s, e in spans:
            c = self._outlier_trimmed_centroid(vecs_u[s:e])
            best_tid = -1
            best_sim = -1.0
            for tid, tc in enumerate(thread_centroids):
                sim = float(np.dot(c, tc))
                if sim > best_sim:
                    best_sim = sim
                    best_tid = tid
            if best_tid >= 0 and best_sim >= self.entangle_sim_thresh:
                cnt = thread_counts[best_tid]
                updated = _l2_normalize_vec(thread_centroids[best_tid] * 0.55 + c * 0.45)
                thread_centroids[best_tid] = updated
                thread_counts[best_tid] = cnt + (e - s)
                out.append((s, e, best_tid))
            else:
                tid = len(thread_centroids)
                thread_centroids.append(c)
                thread_counts.append(e - s)
                out.append((s, e, tid))
        return out


# ---------------------------------------------------------------------------
# Evaluation Metrics & Self-Contained Benchmark Regimes A-H
# ---------------------------------------------------------------------------


def eval_boundary_f1(
    pred_spans: List[Tuple[int, int]], true_bounds: List[int], tolerance: int = 0
) -> Dict[str, float]:
    pred_bounds = [s for s, _e in pred_spans[1:]]
    if tolerance == 0:
        hits = len(set(pred_bounds) & set(true_bounds))
    else:
        used = set()
        hits = 0
        for pb in pred_bounds:
            for tb in true_bounds:
                if tb not in used and abs(pb - tb) <= tolerance:
                    used.add(tb)
                    hits += 1
                    break
    prec = hits / max(1, len(pred_bounds))
    rec = hits / max(1, len(true_bounds))
    f1 = (2.0 * prec * rec / (prec + rec)) if (prec + rec) > 0 else 0.0
    return {
        "precision": round(prec, 4),
        "recall": round(rec, 4),
        "f1": round(f1, 4),
        "n_pred": len(pred_bounds),
        "n_true": len(true_bounds),
    }


def eval_thread_recovery(
    pred_threads: List[Tuple[int, int, int]], true_turn_topics: List[int]
) -> float:
    n = len(true_turn_topics)
    pred_turn = np.empty(n, dtype=np.int32)
    for s, e, tid in pred_threads:
        pred_turn[s:e] = tid
    uniq_p = np.unique(pred_turn)
    uniq_t = np.unique(true_turn_topics)
    true_arr = np.array(true_turn_topics, dtype=np.int32)
    correct = 0
    used_t = set()
    pairs = []
    for p in uniq_p:
        for t in uniq_t:
            pairs.append((int(np.sum((pred_turn == p) & (true_arr == t))), int(p), int(t)))
    pairs.sort(reverse=True)
    used_p = set()
    for cnt, p, t in pairs:
        if p not in used_p and t not in used_t:
            used_p.add(p)
            used_t.add(t)
            correct += cnt
    return round(correct / max(1, n), 4)


def make_stream_clean_outliers(n_turns: int = 80, dim: int = 384, seed: int = 77) -> Tuple[np.ndarray, List[int]]:
    rng = np.random.default_rng(seed)
    topic_len = 10
    n_topics = (n_turns + topic_len - 1) // topic_len
    centers = np.vstack([_l2_normalize_vec(rng.normal(0.0, 1.0, size=dim).astype(np.float32)) for _ in range(n_topics)])
    rows, true_bounds = [], []
    for i in range(n_turns):
        t = i // topic_len
        if i > 0 and i % topic_len == 0:
            true_bounds.append(i)
        if i in (15, 35, 55):
            v = _l2_normalize_vec(rng.normal(0.0, 1.0, size=dim).astype(np.float32))
        else:
            v = _l2_normalize_vec(centers[t] + rng.normal(0.0, 0.035, size=dim).astype(np.float32))
        rows.append(v)
    return np.vstack(rows), true_bounds


def make_stream_variable_with_bursts(n_turns: int = 240, dim: int = 384, seed: int = 108) -> Tuple[np.ndarray, List[int]]:
    rng = np.random.default_rng(seed)
    rows, true_bounds = [], []
    idx = 0
    while idx < n_turns:
        t_len = int(rng.integers(7, 17))
        end = min(n_turns, idx + t_len)
        if idx > 0:
            true_bounds.append(idx)
        center = _l2_normalize_vec(rng.normal(0.0, 1.0, size=dim).astype(np.float32))
        for _ in range(idx, end):
            v = _l2_normalize_vec(center + rng.normal(0.0, 0.045, size=dim).astype(np.float32))
            rows.append(v)
        if end - idx >= 8:
            mid = idx + (end - idx) // 2
            rows[mid] = _l2_normalize_vec(rng.normal(0.0, 1.0, size=dim).astype(np.float32))
        if end - idx >= 13:
            b1 = idx + 3
            rows[b1] = _l2_normalize_vec(rng.normal(0.0, 1.0, size=dim).astype(np.float32))
            rows[b1 + 1] = _l2_normalize_vec(rng.normal(0.0, 1.0, size=dim).astype(np.float32))
        idx = end
    return np.vstack(rows), true_bounds


def make_stream_hard_noisy_3turn_bursts(
    n_turns: int = 300, dim: int = 384, seed: int = 2026
) -> Tuple[np.ndarray, List[int]]:
    rng = np.random.default_rng(seed)
    rows, true_bounds = [], []
    idx = 0
    while idx < n_turns:
        t_len = int(rng.integers(9, 19))
        end = min(n_turns, idx + t_len)
        if idx > 0:
            true_bounds.append(idx)
        center = _l2_normalize_vec(rng.normal(0.0, 1.0, size=dim).astype(np.float32))
        for _ in range(idx, end):
            v = _l2_normalize_vec(center + rng.normal(0.0, 0.085, size=dim).astype(np.float32))
            rows.append(v)
        span_len = end - idx
        if span_len >= 10:
            mid = idx + span_len // 2
            rows[mid] = _l2_normalize_vec(rng.normal(0.0, 1.0, size=dim).astype(np.float32))
        if span_len >= 15:
            b = idx + 3
            for k in range(3):
                rows[b + k] = _l2_normalize_vec(rng.normal(0.0, 1.0, size=dim).astype(np.float32))
        idx = end
    return np.vstack(rows), true_bounds


def make_stream_interleaved_threads(
    n_turns: int = 180, n_threads: int = 6, dim: int = 384, seed: int = 314
) -> Tuple[np.ndarray, List[int], List[int]]:
    rng = np.random.default_rng(seed)
    centers = np.vstack([_l2_normalize_vec(rng.normal(0.0, 1.0, size=dim).astype(np.float32)) for _ in range(n_threads)])
    rows, true_bounds, turn_topics = [], [], []
    idx = 0
    prev_t = -1
    while idx < n_turns:
        t = int(rng.integers(0, n_threads))
        while t == prev_t:
            t = int(rng.integers(0, n_threads))
        prev_t = t
        b_len = min(n_turns - idx, int(rng.integers(5, 11)))
        if b_len < 3 and len(rows) > 0:
            t = turn_topics[-1]
        elif idx > 0:
            true_bounds.append(idx)
        for _ in range(b_len):
            v = _l2_normalize_vec(centers[t] + rng.normal(0.0, 0.055, size=dim).astype(np.float32))
            rows.append(v)
            turn_topics.append(t)
        idx += b_len
    return np.vstack(rows), true_bounds, turn_topics


def make_stream_gen4_drift_4turn_bursts(
    n_turns: int = 360, dim: int = 384, seed: int = 4096
) -> Tuple[np.ndarray, List[int]]:
    rng = np.random.default_rng(seed)
    rows, true_bounds = [], []
    idx = 0
    while idx < n_turns:
        t_len = int(rng.integers(11, 21))
        end = min(n_turns, idx + t_len)
        if idx > 0:
            true_bounds.append(idx)
        c_start = _l2_normalize_vec(rng.normal(0.0, 1.0, size=dim).astype(np.float32))
        c_drift = _l2_normalize_vec(rng.normal(0.0, 1.0, size=dim).astype(np.float32))
        span_len = end - idx
        for j in range(span_len):
            alpha = 0.55 * (j / max(1, span_len - 1))
            c_t = _l2_normalize_vec((1.0 - alpha) * c_start + alpha * c_drift)
            v = _l2_normalize_vec(c_t + rng.normal(0.0, 0.095, size=dim).astype(np.float32))
            rows.append(v)
        if span_len >= 12:
            mid = idx + span_len // 2
            rows[mid] = _l2_normalize_vec(rng.normal(0.0, 1.0, size=dim).astype(np.float32))
        if span_len >= 17:
            b = idx + 3
            for k in range(4):
                rows[b + k] = _l2_normalize_vec(rng.normal(0.0, 1.0, size=dim).astype(np.float32))
        idx = end
    return np.vstack(rows), true_bounds


def make_stream_gen4_10thread_drift_outliers(
    n_turns: int = 240, n_threads: int = 10, dim: int = 384, seed: int = 777
) -> Tuple[np.ndarray, List[int], List[int]]:
    rng = np.random.default_rng(seed)
    centers = [_l2_normalize_vec(rng.normal(0.0, 1.0, size=dim).astype(np.float32)) for _ in range(n_threads)]
    drifts = [_l2_normalize_vec(rng.normal(0.0, 1.0, size=dim).astype(np.float32)) for _ in range(n_threads)]
    rows, true_bounds, turn_topics = [], [], []
    idx = 0
    prev_t = -1
    while idx < n_turns:
        t = int(rng.integers(0, n_threads))
        while t == prev_t:
            t = int(rng.integers(0, n_threads))
        prev_t = t
        b_len = min(n_turns - idx, int(rng.integers(4, 10)))
        if b_len < 3 and len(rows) > 0:
            t = turn_topics[-1]
        elif idx > 0:
            true_bounds.append(idx)
        centers[t] = _l2_normalize_vec(0.92 * centers[t] + 0.08 * drifts[t])
        for j in range(b_len):
            if b_len >= 6 and j == b_len // 2:
                v = _l2_normalize_vec(rng.normal(0.0, 1.0, size=dim).astype(np.float32))
            else:
                v = _l2_normalize_vec(centers[t] + rng.normal(0.0, 0.065, size=dim).astype(np.float32))
            rows.append(v)
            turn_topics.append(t)
        idx += b_len
    return np.vstack(rows), true_bounds, turn_topics


def make_stream_gen5_10thread_heavy_drift_blend_bridges(
    n_turns: int = 300, n_threads: int = 10, dim: int = 384, seed: int = 5555
) -> Tuple[np.ndarray, List[int], List[int]]:
    """Regime G: 10-thread interleaved + heavy drift (0.12) + 50/50 blend bridges + 1-turn outliers."""
    rng = np.random.default_rng(seed)
    centers = [_l2_normalize_vec(rng.normal(0.0, 1.0, size=dim).astype(np.float32)) for _ in range(n_threads)]
    drifts = [_l2_normalize_vec(rng.normal(0.0, 1.0, size=dim).astype(np.float32)) for _ in range(n_threads)]
    rows, true_bounds, turn_topics = [], [], []
    idx = 0
    prev_t = -1
    while idx < n_turns:
        t = int(rng.integers(0, n_threads))
        while t == prev_t:
            t = int(rng.integers(0, n_threads))
        b_len = min(n_turns - idx, int(rng.integers(4, 10)))
        if b_len < 3 and len(rows) > 0:
            t = turn_topics[-1]
        elif idx > 0:
            true_bounds.append(idx)
        centers[t] = _l2_normalize_vec(0.88 * centers[t] + 0.12 * drifts[t])
        for j in range(b_len):
            if j == 0 and prev_t >= 0 and len(rows) > 0 and b_len >= 4:
                blend = _l2_normalize_vec(0.5 * centers[prev_t] + 0.5 * centers[t])
                v = _l2_normalize_vec(blend + rng.normal(0.0, 0.04, size=dim).astype(np.float32))
            elif b_len >= 6 and j == b_len // 2:
                v = _l2_normalize_vec(rng.normal(0.0, 1.0, size=dim).astype(np.float32))
            else:
                v = _l2_normalize_vec(centers[t] + rng.normal(0.0, 0.065, size=dim).astype(np.float32))
            rows.append(v)
            turn_topics.append(t)
        prev_t = t
        idx += b_len
    return np.vstack(rows), true_bounds, turn_topics


def make_stream_gen7_braided_dual_topic_drift(
    n_turns: int = 320, n_threads: int = 8, dim: int = 384, seed: int = 7077
) -> Tuple[np.ndarray, List[int], List[int]]:
    """Regime H (Gen-7 New): Smoothly braided dual-topic drift.
    Alternates between smooth 3-turn harmonic braid transitions (0.72A+0.28B ->
    0.38A+0.62B -> 0.15A+0.85B -> B) and abrupt thread jumps, with intra-topic
    drift and 1-turn reflection outliers."""
    rng = np.random.default_rng(seed)
    centers = [_l2_normalize_vec(rng.normal(0.0, 1.0, size=dim).astype(np.float32)) for _ in range(n_threads)]
    drifts = [_l2_normalize_vec(rng.normal(0.0, 1.0, size=dim).astype(np.float32)) for _ in range(n_threads)]
    rows: List[np.ndarray] = []
    true_bounds: List[int] = []
    turn_topics: List[int] = []

    idx = 0
    prev_t = -1
    seg_count = 0
    while idx < n_turns:
        t = int(rng.integers(0, n_threads))
        while t == prev_t:
            t = int(rng.integers(0, n_threads))
        b_len = min(n_turns - idx, int(rng.integers(7, 13)))
        if b_len < 4 and len(rows) > 0:
            t = turn_topics[-1]
        elif idx > 0:
            true_bounds.append(idx)

        centers[t] = _l2_normalize_vec(0.90 * centers[t] + 0.10 * drifts[t])
        use_braid = (prev_t >= 0 and len(rows) >= 3 and b_len >= 6 and (seg_count % 3 != 2))

        if use_braid:
            pre_blend = _l2_normalize_vec(0.72 * centers[prev_t] + 0.28 * centers[t])
            rows[-1] = _l2_normalize_vec(pre_blend + rng.normal(0.0, 0.035, size=dim).astype(np.float32))

        for j in range(b_len):
            if use_braid and j == 0:
                blend = _l2_normalize_vec(0.38 * centers[prev_t] + 0.62 * centers[t])
                v = _l2_normalize_vec(blend + rng.normal(0.0, 0.035, size=dim).astype(np.float32))
            elif use_braid and j == 1:
                blend = _l2_normalize_vec(0.15 * centers[prev_t] + 0.85 * centers[t])
                v = _l2_normalize_vec(blend + rng.normal(0.0, 0.04, size=dim).astype(np.float32))
            elif b_len >= 8 and j == b_len // 2 + 1:
                v = _l2_normalize_vec(rng.normal(0.0, 1.0, size=dim).astype(np.float32))
            else:
                v = _l2_normalize_vec(centers[t] + rng.normal(0.0, 0.06, size=dim).astype(np.float32))
            rows.append(v)
            turn_topics.append(t)
        prev_t = t
        idx += b_len
        seg_count += 1
    return np.vstack(rows), true_bounds, turn_topics


def run_chunker_benchmarks() -> Dict[str, Dict[str, object]]:
    naive = VFTDualityMotionChunkerGen7(
        max_chunk_len=10_000,
        use_inertial_ema=False,
        use_duality_bridge=False,
        use_conscious_sync_lookahead=False,
        use_time_slip_blend=False,
        use_bridge_decoherence=False,
        use_motion_ionization=False,
        use_fractal_peak_split=False,
    )
    gen6_equiv = VFTDualityMotionChunkerGen7(
        max_chunk_len=24,
        lookahead_k=4,
        use_time_slip_blend=True,
        use_bridge_decoherence=True,
        use_motion_ionization=False,
        entangle_sim_thresh=0.45,
    )
    gen7_full = VFTDualityMotionChunkerGen7(
        max_chunk_len=24,
        lookahead_k=4,
        use_time_slip_blend=True,
        use_bridge_decoherence=True,
        use_motion_ionization=True,
        entangle_sim_thresh=0.45,
    )

    summary: Dict[str, Dict[str, object]] = {}

    for key, name, (stream, true_b) in [
        ("regime_a", "Regime A: 80-turn + 1-turn outliers", make_stream_clean_outliers(80)),
        ("regime_b", "Regime B: 240-turn variable + 1&2-turn bursts", make_stream_variable_with_bursts(240)),
        ("regime_c", "Regime C: 300-turn noisy (0.085) + 1..3-turn bursts", make_stream_hard_noisy_3turn_bursts(300)),
        ("regime_e", "Regime E: 360-turn drift + noise (0.095) + 1..4-turn bursts", make_stream_gen4_drift_4turn_bursts(360)),
    ]:
        print(f"=== {name} (true_boundaries={len(true_b)}) ===")
        row = {}
        for label, ch in [("naive", naive), ("gen6", gen6_equiv), ("gen7", gen7_full)]:
            m = eval_boundary_f1(ch.chunk(stream), true_b, tolerance=0)
            row[label] = m
            print(f"  {label:10s} | P={m['precision']:.4f} | R={m['recall']:.4f} | F1={m['f1']:.4f} | pred={m['n_pred']}/{m['n_true']}")
        summary[key] = row

    for key, name, (stream_t, true_bt, turn_topics) in [
        ("regime_d", "Regime D: 180-turn 6-Thread Interleaved", make_stream_interleaved_threads(180)),
        ("regime_f", "Regime F: 240-turn 10-Thread Drift + Outliers", make_stream_gen4_10thread_drift_outliers(240)),
        ("regime_g", "Regime G: 300-turn 10-Thread Heavy Drift + 50/50 Blend Bridges", make_stream_gen5_10thread_heavy_drift_blend_bridges(300)),
        ("regime_h", "Regime H (Gen-7 New): 320-turn Smoothly Braided Dual-Topic Drift", make_stream_gen7_braided_dual_topic_drift(320)),
    ]:
        print(f"=== {name} (true_boundaries={len(true_bt)}) ===")
        row = {}
        for label, ch in [("naive", naive), ("gen6", gen6_equiv), ("gen7", gen7_full)]:
            spans, trans = ch.chunk_with_transitions(stream_t)
            m0 = eval_boundary_f1(spans, true_bt, tolerance=0)
            m1 = eval_boundary_f1(spans, true_bt, tolerance=1)
            threads = ch.chunk_with_threads(stream_t)
            t_acc = eval_thread_recovery(threads, turn_topics)
            kinds: Dict[str, int] = {}
            for tr in trans:
                k = str(tr["kind"])
                kinds[k] = kinds.get(k, 0) + 1
            row[label] = {"f1_tol0": m0["f1"], "f1_tol1": m1["f1"], "thread_acc": t_acc, "pred": m0["n_pred"], "true": m0["n_true"], "kinds": kinds}
            print(f"  {label:10s} | F1(±0)={m0['f1']:.4f} | F1(±1)={m1['f1']:.4f} ({m0['n_pred']}/{m0['n_true']}) | Thread Acc={t_acc:.4f} | kinds={kinds}")
        summary[key] = row

    return summary


if __name__ == "__main__":
    run_chunker_benchmarks()
