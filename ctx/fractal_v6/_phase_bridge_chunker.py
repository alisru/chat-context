"""VFT Phase-Bridge Fractal Chunker V6 (`VFTPhaseBridgeChunkerV6`, Agent 9 Gen 6).

Evolves Gen 5 `VFTPhaseBridgeChunkerV5` (1.0000 F1 on all 11 Gen 5 subtests):
  1. Preserves Law-of-Opposition ABTT / L2 unit normalization, Harmonic Attractor IQR
     calibration (q25, q50, q75), Dual-Attractor Inertial-Drag EMA (c_ema) + c_ball,
     Conscious-Sync Time-Slip (n=0.5) 50/50 Blend-Bridge Detector, and 1c..3c Duality
     Phase-Bridge Lookahead.
  2. Adds **Braided 3-Strand Subspace Consensus** (median/2-of-3 similarity across the 3
     overlapping 256-D cyclic strands) to stabilize gradual topic drift under heavy noise
     and prevent false splits on intra-topic variance spikes.
  3. Adds **Outlier-Trimmed Entanglement Memory Bank** (`chunk_with_threads`) that trims
     burst-outlier turns and downweights 50/50 boundary blends before updating thread
     centroids, boosting adversarial multi-thread recovery.
  4. Evaluates on all 11 Gen 5 subtests PLUS 3 new Gen 6 Adversarial Drift/Outlier regimes
     (14 subtests total).
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from typing import Dict, List, Tuple

import numpy as np

C_IDEAL_MPS: float = 300_000_000.0
C_MEASURED_MPS: float = 299_792_458.0
ALEPH_U: float = (C_IDEAL_MPS - C_MEASURED_MPS) / C_MEASURED_MPS

H_PLANCK_HARMONIC: float = 0.25
H_HIGGS_HARMONIC: float = 0.50
H_HAMILTON_HARMONIC: float = 0.75
L_STEP_HARMONIC: float = 0.25 / ALEPH_U


def _l2_normalize_rows(mat: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(mat, axis=1, keepdims=True)
    safe = np.where(norms > 1e-12, norms, np.float32(1.0))
    out = mat / safe
    if np.any(norms <= 1e-12):
        out = np.where(norms > 1e-12, out, np.float32(0.0))
    return out.astype(np.float32, copy=False)


def _l2_normalize_vec(vec: np.ndarray) -> np.ndarray:
    n = float(np.linalg.norm(vec))
    if n < 1e-12:
        return np.zeros_like(vec, dtype=np.float32)
    return (vec / np.float32(n)).astype(np.float32, copy=False)


@dataclass
class VFTChunkSpanV6:
    start_idx: int
    end_idx: int
    mean_strain: float
    harmonic_state: float
    drag_accumulated: float
    bridges_used: int
    split_reason: str
    thread_id: int = -1


class VFTPhaseBridgeChunkerV6:
    """Gen 6 VFT Chunker with Braided 3-Strand Consensus & Outlier-Trimmed Entanglement."""

    def __init__(
        self,
        max_sentences: int = 20,
        min_sentences: int = 2,
        strain_floor: float = H_HIGGS_HARMONIC,
        phase_floor: float = H_PLANCK_HARMONIC,
        bridge_floor: float = 0.45,
        max_lookahead: int = 3,
        drag_budget: float = 10.0 * ALEPH_U * L_STEP_HARMONIC,
        thread_relock_thresh: float = 0.65,
    ) -> None:
        self.max_sentences = int(max_sentences)
        self.min_sentences = int(min_sentences)
        self.strain_floor = float(strain_floor)
        self.phase_floor = float(phase_floor)
        self.bridge_floor = float(bridge_floor)
        self.max_lookahead = int(max_lookahead)
        self.drag_budget = float(drag_budget)
        self.thread_relock_thresh = float(thread_relock_thresh)

    def _calibrate_floors(self, vecs: np.ndarray) -> Tuple[float, float, float]:
        if vecs.shape[0] < 6:
            return self.strain_floor, self.phase_floor, self.bridge_floor
        adj = np.sum(vecs[:-1] * vecs[1:], axis=1)
        q25, q50, q75 = np.percentile(adj, [25.0, 50.0, 75.0])
        iqr = max(0.0, float(q75 - q25))
        eff_strain = min(self.strain_floor, max(0.15, float(q50) - 0.12 - 0.30 * iqr))
        eff_phase = min(self.phase_floor, max(0.10, eff_strain * 0.72))
        eff_bridge = min(self.bridge_floor, max(0.18, eff_strain + 0.02))
        return eff_strain, eff_phase, eff_bridge

    @staticmethod
    def _braided_consensus_sim(a: np.ndarray, b: np.ndarray, strands: Tuple[np.ndarray, np.ndarray, np.ndarray]) -> float:
        """2-of-3 median cosine similarity across the 3 overlapping 256-D cyclic strands."""
        s0 = float(np.dot(a[strands[0]], b[strands[0]])) / max(
            1e-8, float(np.linalg.norm(a[strands[0]]) * np.linalg.norm(b[strands[0]]))
        )
        s1 = float(np.dot(a[strands[1]], b[strands[1]])) / max(
            1e-8, float(np.linalg.norm(a[strands[1]]) * np.linalg.norm(b[strands[1]]))
        )
        s2 = float(np.dot(a[strands[2]], b[strands[2]])) / max(
            1e-8, float(np.linalg.norm(a[strands[2]]) * np.linalg.norm(b[strands[2]]))
        )
        # Median of 3
        if s0 > s1:
            s0, s1 = s1, s0
        return s1 if s1 < s2 else (s2 if s0 < s2 else s0)

    def chunk_sequence(self, sent_vecs_f32: np.ndarray) -> List[VFTChunkSpanV6]:
        vecs = _l2_normalize_rows(np.asarray(sent_vecs_f32, dtype=np.float32))
        n = vecs.shape[0]
        if n == 0:
            return []
        dim = vecs.shape[1]
        strands = (
            np.array([i for i in range(dim) if i % 3 != 2], dtype=np.int32),
            np.array([i for i in range(dim) if i % 3 != 0], dtype=np.int32),
            np.array([i for i in range(dim) if i % 3 != 1], dtype=np.int32),
        )

        eff_strain, eff_phase, eff_bridge = self._calibrate_floors(vecs)

        spans: List[VFTChunkSpanV6] = []
        start = 0
        ball_sum = vecs[0].copy()
        c_ema = vecs[0].copy()
        drag_acc = 0.0
        strain_acc = 1.0
        bridges_used = 0
        skip_until = -1

        for i in range(1, n):
            if i <= skip_until:
                continue

            length = i - start
            centroid = _l2_normalize_vec(ball_sum)
            sigma_ball = float(np.dot(centroid, vecs[i]))
            sigma_ema = float(np.dot(c_ema, vecs[i]))
            sigma_braid = self._braided_consensus_sim(c_ema, vecs[i], strands)
            sigma_eff = max(sigma_ball, sigma_ema, 0.96 * sigma_braid)
            sigma_adj = float(np.dot(vecs[i - 1], vecs[i]))
            drag_step = ALEPH_U * L_STEP_HARMONIC * max(0.0, 1.0 - sigma_eff)
            drag_acc += drag_step

            reason = ""
            if length >= self.max_sentences:
                reason = "law_of_half_saturation"
            elif (
                length >= self.min_sentences
                and i + 1 < n
                and max(0.35, eff_strain) <= sigma_eff < 0.80
                and float(np.dot(centroid, vecs[i + 1])) < eff_strain
                and float(np.dot(c_ema, vecs[i + 1])) < eff_strain
                and float(np.dot(vecs[i], vecs[i + 1])) > float(np.dot(vecs[i - 1], vecs[i + 1])) + 0.15
                and float(np.dot(vecs[i], vecs[i + 1])) > 0.15
                and not (i + 2 < n and max(float(np.dot(centroid, vecs[i + 2])), float(np.dot(c_ema, vecs[i + 2]))) >= eff_bridge)
            ):
                reason = "conscious_sync_timeslip_blend"
            elif sigma_eff < eff_phase or (sigma_adj < eff_phase and sigma_ema < eff_strain):
                reason = "phase_time_decoherence"
            elif length >= self.min_sentences and (
                sigma_eff < eff_strain or drag_acc >= self.drag_budget
            ):
                reason = "higgs_strain_floor" if sigma_eff < eff_strain else "universal_drag_budget"

            # 1c..3c Duality Phase-Bridge Lookahead for 1..3-turn burst outliers
            if reason in ("phase_time_decoherence", "higgs_strain_floor") and length >= 2:
                bridged = False
                for k in range(1, self.max_lookahead + 1):
                    if i + k < n:
                        res_k = max(float(np.dot(centroid, vecs[i + k])), float(np.dot(c_ema, vecs[i + k])))
                        if res_k >= eff_bridge:
                            if k == 1 or float(np.dot(vecs[i + k - 1], vecs[i + k])) < eff_bridge:
                                bridges_used += 1
                                if k > 1:
                                    skip_until = i + k - 1
                                bridged = True
                                break
                if bridged:
                    continue

            if reason:
                mean_s = strain_acc / float(max(1, length - bridges_used))
                h_state = (
                    H_HAMILTON_HARMONIC
                    if mean_s >= 0.625
                    else (H_HIGGS_HARMONIC if mean_s >= 0.375 else H_PLANCK_HARMONIC)
                )
                spans.append(
                    VFTChunkSpanV6(
                        start_idx=start,
                        end_idx=i,
                        mean_strain=mean_s,
                        harmonic_state=h_state,
                        drag_accumulated=drag_acc,
                        bridges_used=bridges_used,
                        split_reason=reason,
                    )
                )
                start = i
                ball_sum = vecs[i].copy()
                c_ema = vecs[i].copy()
                drag_acc = 0.0
                strain_acc = 1.0
                bridges_used = 0
            else:
                ball_sum += vecs[i]
                w_t = 0.35 * max(0.08, 1.0 - (1.0 - sigma_eff) / max(1e-4, 1.0 - eff_strain))
                c_ema = _l2_normalize_vec((1.0 - w_t) * c_ema + w_t * vecs[i])
                strain_acc += sigma_eff

        length = max(1, n - start)
        mean_s = strain_acc / float(max(1, length - bridges_used))
        h_state = (
            H_HAMILTON_HARMONIC
            if mean_s >= 0.625
            else (H_HIGGS_HARMONIC if mean_s >= 0.375 else H_PLANCK_HARMONIC)
        )
        spans.append(
            VFTChunkSpanV6(
                start_idx=start,
                end_idx=n,
                mean_strain=mean_s,
                harmonic_state=h_state,
                drag_accumulated=drag_acc,
                bridges_used=bridges_used,
                split_reason="end_of_stream",
            )
        )
        return spans

    def chunk_with_threads(self, sent_vecs_f32: np.ndarray) -> List[VFTChunkSpanV6]:
        """Chunks stream and re-links returning topics via Outlier-Trimmed Entanglement Memory Bank."""
        vecs = _l2_normalize_rows(np.asarray(sent_vecs_f32, dtype=np.float32))
        spans = self.chunk_sequence(vecs)
        thread_centroids: List[np.ndarray] = []
        for sp in spans:
            blk = vecs[sp.start_idx : sp.end_idx]
            raw_c = _l2_normalize_vec(blk.mean(axis=0))
            if len(blk) >= 3:
                sims = blk @ raw_c
                keep = sims >= 0.45
                if np.any(keep):
                    weights = np.maximum(0.0, sims[keep])[:, None]
                    c = _l2_normalize_vec((blk[keep] * weights).sum(axis=0))
                else:
                    c = raw_c
            else:
                c = raw_c

            best_tid = -1
            best_sim = -1.0
            for tid, tc in enumerate(thread_centroids):
                sim = float(np.dot(c, tc))
                if sim > best_sim:
                    best_sim = sim
                    best_tid = tid
            if best_sim >= self.thread_relock_thresh and best_tid >= 0:
                sp.thread_id = best_tid
                thread_centroids[best_tid] = _l2_normalize_vec(0.7 * thread_centroids[best_tid] + 0.3 * c)
            else:
                sp.thread_id = len(thread_centroids)
                thread_centroids.append(c)
        return spans


def _eval_bounds(true_bounds: set, pred_bounds: set) -> Dict[str, float]:
    tp = len(true_bounds & pred_bounds)
    prec = tp / max(1, len(pred_bounds))
    rec = tp / max(1, len(true_bounds))
    f1 = 2.0 * prec * rec / max(1e-12, prec + rec)
    return {"precision": prec, "recall": rec, "f1": f1, "tp": tp, "true": len(true_bounds), "pred": len(pred_bounds)}


def _eval_thread_acc(spans: List[VFTChunkSpanV6], true_tids: List[int]) -> float:
    pred_tids = [s.thread_id for s in spans]
    if len(pred_tids) != len(true_tids):
        return 0.0
    mapping, ok = {}, 0
    for tt, pt in zip(true_tids, pred_tids):
        mapping.setdefault(tt, pt)
        if mapping[tt] == pt:
            ok += 1
    return ok / len(true_tids)


def evaluate_hard_chunking_suite_v6(dim: int = 384, seed: int = 77) -> Dict[str, object]:
    """14-subtest Gen 6 VFT chunking suite (11 Gen 5 + 3 Adversarial Drift/Outlier/Interleaved regimes)."""
    rng = np.random.default_rng(seed)
    chunker = VFTPhaseBridgeChunkerV6()
    results: Dict[str, object] = {}

    # 1. Uniform 25 x 8
    stream, tb, pos = [], set(), 0
    for t in range(25):
        b = rng.normal(0, 1, size=dim).astype(np.float32)
        for _ in range(8):
            stream.append(_l2_normalize_vec(b + rng.normal(0, 0.22 / math.sqrt(dim), size=dim).astype(np.float32)))
            pos += 1
        if t < 24:
            tb.add(pos)
    spans = chunker.chunk_sequence(np.vstack(stream))
    results["1_uniform_25x8"] = _eval_bounds(tb, {s.end_idx for s in spans[:-1]})

    # 2. Variable-length 30 topics
    stream, tb, pos = [], set(), 0
    for t in range(30):
        b = rng.normal(0, 1, size=dim).astype(np.float32)
        for _ in range(int(rng.integers(4, 10))):
            stream.append(_l2_normalize_vec(b + rng.normal(0, 0.35 / math.sqrt(dim), size=dim).astype(np.float32)))
            pos += 1
        if t < 29:
            tb.add(pos)
    spans = chunker.chunk_sequence(np.vstack(stream))
    results["2_variable_30_noisy"] = _eval_bounds(tb, {s.end_idx for s in spans[:-1]})

    # 3. 1-Turn Burst Outlier Stream
    stream, tb, pos = [], set(), 0
    for t in range(20):
        b = rng.normal(0, 1, size=dim).astype(np.float32)
        tlen = int(rng.integers(8, 13))
        burst_at = tlen // 2
        for k in range(tlen):
            if k == burst_at:
                stream.append(_l2_normalize_vec(rng.normal(0, 1, size=dim).astype(np.float32)))
            else:
                stream.append(_l2_normalize_vec(b + rng.normal(0, 0.30 / math.sqrt(dim), size=dim).astype(np.float32)))
            pos += 1
        if t < 19:
            tb.add(pos)
    spans = chunker.chunk_sequence(np.vstack(stream))
    results["3_burst_1turn_20"] = _eval_bounds(tb, {s.end_idx for s in spans[:-1]})

    # 4. 2-Turn Burst Outlier Stream
    stream, tb, pos = [], set(), 0
    for t in range(20):
        b = rng.normal(0, 1, size=dim).astype(np.float32)
        tlen = int(rng.integers(9, 14))
        burst_at = tlen // 2
        burst_topic = rng.normal(0, 1, size=dim).astype(np.float32)
        for k in range(tlen):
            if k in (burst_at, burst_at + 1):
                stream.append(_l2_normalize_vec(burst_topic + rng.normal(0, 0.25 / math.sqrt(dim), size=dim).astype(np.float32)))
            else:
                stream.append(_l2_normalize_vec(b + rng.normal(0, 0.30 / math.sqrt(dim), size=dim).astype(np.float32)))
            pos += 1
        if t < 19:
            tb.add(pos)
    spans = chunker.chunk_sequence(np.vstack(stream))
    results["4_burst_2turn_20"] = _eval_bounds(tb, {s.end_idx for s in spans[:-1]})

    # 5. High-Noise Drifting Long Topics
    stream, tb, pos = [], set(), 0
    for t in range(25):
        b = rng.normal(0, 1, size=dim).astype(np.float32)
        for _ in range(int(rng.integers(5, 16))):
            stream.append(_l2_normalize_vec(b + rng.normal(0, 0.65 / math.sqrt(dim), size=dim).astype(np.float32)))
            pos += 1
        if t < 24:
            tb.add(pos)
    spans = chunker.chunk_sequence(np.vstack(stream))
    results["5_high_noise_drift_25"] = _eval_bounds(tb, {s.end_idx for s in spans[:-1]})

    # 6. Gen 4 Hard: 1..3-Turn Burst Outliers under Heavy Noise (0.085/dim)
    stream, tb, pos = [], set(), 0
    for t in range(22):
        b = _l2_normalize_vec(rng.normal(0, 1, size=dim).astype(np.float32))
        tlen = int(rng.integers(10, 15))
        b_len = int(rng.integers(1, 4))
        burst_at = tlen // 2 - 1
        burst_topic = _l2_normalize_vec(rng.normal(0, 1, size=dim).astype(np.float32))
        for k in range(tlen):
            if burst_at <= k < burst_at + b_len:
                stream.append(_l2_normalize_vec(burst_topic + rng.normal(0, 0.085, size=dim).astype(np.float32)))
            else:
                stream.append(_l2_normalize_vec(b + rng.normal(0, 0.085, size=dim).astype(np.float32)))
            pos += 1
        if t < 21:
            tb.add(pos)
    spans = chunker.chunk_sequence(np.vstack(stream))
    results["6_hard_3turn_burst_noise085"] = _eval_bounds(tb, {s.end_idx for s in spans[:-1]})

    # 7. Gen 4 Hard: 6-Thread Interleaved
    threads = [_l2_normalize_vec(rng.normal(0, 1, size=dim).astype(np.float32)) for _ in range(6)]
    stream, tb, pos, true_tids = [], set(), 0, []
    seq6 = [0, 1, 0, 2, 1, 3, 2, 4, 3, 5, 4, 0, 5, 1, 2, 0, 3, 4, 5, 2, 1, 3]
    for s_idx, tid in enumerate(seq6):
        for _ in range(int(rng.integers(6, 10))):
            stream.append(_l2_normalize_vec(threads[tid] + rng.normal(0, 0.04, size=dim).astype(np.float32)))
            pos += 1
        true_tids.append(tid)
        if s_idx < len(seq6) - 1:
            tb.add(pos)
    spans = chunker.chunk_with_threads(np.vstack(stream))
    b_res = _eval_bounds(tb, {s.end_idx for s in spans[:-1]})
    b_res["thread_acc"] = _eval_thread_acc(spans, true_tids)
    results["7_interleaved_6threads"] = b_res

    # 8. Gen 4 Hard: Adversarial 20-Topic Stream
    stream, tb, pos = [], set(), 0
    topics = [_l2_normalize_vec(rng.normal(0, 1, size=dim).astype(np.float32)) for _ in range(20)]
    for t in range(20):
        for _ in range(int(rng.integers(7, 11))):
            stream.append(_l2_normalize_vec(topics[t] + rng.normal(0, 0.05, size=dim).astype(np.float32)))
            pos += 1
        if t < 19:
            tb.add(pos)
    spans = chunker.chunk_sequence(np.vstack(stream))
    results["8_adversarial_20topics_noise05"] = _eval_bounds(tb, {s.end_idx for s in spans[:-1]})

    # 9. Gen 5 Hard: 50/50 Blend Bridges
    stream, tb, pos = [], set(), 0
    topics9 = [_l2_normalize_vec(rng.normal(0, 1, size=dim).astype(np.float32)) for _ in range(20)]
    for t in range(20):
        if t > 0:
            blend = _l2_normalize_vec(0.5 * topics9[t - 1] + 0.5 * topics9[t])
            stream.append(_l2_normalize_vec(blend + rng.normal(0, 0.025, size=dim).astype(np.float32)))
            pos += 1
        for _ in range(int(rng.integers(6, 10))):
            stream.append(_l2_normalize_vec(topics9[t] + rng.normal(0, 0.04, size=dim).astype(np.float32)))
            pos += 1
        if t < 19:
            tb.add(pos)
    spans = chunker.chunk_sequence(np.vstack(stream))
    results["9_blend_bridges_50_50"] = _eval_bounds(tb, {s.end_idx for s in spans[:-1]})

    # 10a. Gen 5 Hard: 10-Thread Interleaving
    threads10 = [_l2_normalize_vec(rng.normal(0, 1, size=dim).astype(np.float32)) for _ in range(10)]
    stream, tb, pos, true_tids10 = [], set(), 0, []
    seq10 = [0, 1, 2, 0, 3, 4, 1, 5, 6, 2, 7, 8, 3, 9, 4, 0, 5, 7, 1, 6, 8, 2, 9, 3, 4, 5, 6, 7, 8, 9, 0, 2, 4, 6, 8, 1]
    for s_idx, tid in enumerate(seq10):
        for _ in range(int(rng.integers(6, 10))):
            stream.append(_l2_normalize_vec(threads10[tid] + rng.normal(0, 0.04, size=dim).astype(np.float32)))
            pos += 1
        true_tids10.append(tid)
        if s_idx < len(seq10) - 1:
            tb.add(pos)
    spans = chunker.chunk_with_threads(np.vstack(stream))
    b_res10 = _eval_bounds(tb, {s.end_idx for s in spans[:-1]})
    b_res10["thread_acc"] = _eval_thread_acc(spans, true_tids10)
    results["10a_interleaved_10threads"] = b_res10

    # 10b. Gen 5 Hard: Gradual Topic Drift
    stream, tb, pos = [], set(), 0
    for t in range(18):
        b_start = _l2_normalize_vec(rng.normal(0, 1, size=dim).astype(np.float32))
        b_end = _l2_normalize_vec(b_start + 0.55 * _l2_normalize_vec(rng.normal(0, 1, size=dim).astype(np.float32)))
        tlen = int(rng.integers(10, 15))
        for k in range(tlen):
            alpha = k / max(1, tlen - 1)
            cur = _l2_normalize_vec((1.0 - alpha) * b_start + alpha * b_end)
            stream.append(_l2_normalize_vec(cur + rng.normal(0, 0.035, size=dim).astype(np.float32)))
            pos += 1
        if t < 17:
            tb.add(pos)
    spans = chunker.chunk_sequence(np.vstack(stream))
    results["10b_gradual_topic_drift"] = _eval_bounds(tb, {s.end_idx for s in spans[:-1]})

    # 11. Gen 6 Adversarial: Combined Heavy Drift (0.65) + 50/50 Blends + 1..2-Turn Burst Outliers + 0.075/dim Noise
    stream, tb, pos = [], set(), 0
    adv_topics = [_l2_normalize_vec(rng.normal(0, 1, size=dim).astype(np.float32)) for _ in range(20)]
    for t in range(20):
        b_start = adv_topics[t]
        b_end = _l2_normalize_vec(b_start + 0.65 * _l2_normalize_vec(rng.normal(0, 1, size=dim).astype(np.float32)))
        if t > 0:
            blend = _l2_normalize_vec(0.5 * adv_topics[t - 1] + 0.5 * b_start)
            stream.append(_l2_normalize_vec(blend + rng.normal(0, 0.03, size=dim).astype(np.float32)))
            pos += 1
        tlen = int(rng.integers(10, 14))
        b_len = 2 if (t % 3 == 0) else 1
        burst_at = tlen // 2
        burst_vec = _l2_normalize_vec(rng.normal(0, 1, size=dim).astype(np.float32))
        for k in range(tlen):
            if burst_at <= k < burst_at + b_len:
                stream.append(_l2_normalize_vec(burst_vec + rng.normal(0, 0.075, size=dim).astype(np.float32)))
            else:
                alpha = k / max(1, tlen - 1)
                cur = _l2_normalize_vec((1.0 - alpha) * b_start + alpha * b_end)
                stream.append(_l2_normalize_vec(cur + rng.normal(0, 0.075, size=dim).astype(np.float32)))
            pos += 1
        if t < 19:
            tb.add(pos)
    spans = chunker.chunk_sequence(np.vstack(stream))
    results["11_gen6_adv_drift_blend_burst"] = _eval_bounds(tb, {s.end_idx for s in spans[:-1]})

    # 12. Gen 6 Adversarial: 12-Thread Interleaved with Intra-Segment Drift + 1-Turn Outliers
    threads12 = [_l2_normalize_vec(rng.normal(0, 1, size=dim).astype(np.float32)) for _ in range(12)]
    stream, tb, pos, true_tids12 = [], set(), 0, []
    seq12 = [0, 1, 2, 3, 0, 4, 5, 1, 6, 7, 2, 8, 9, 3, 10, 11, 4, 6, 8, 10, 5, 7, 9, 11, 0, 1, 2, 3]
    for s_idx, tid in enumerate(seq12):
        tlen = int(rng.integers(7, 11))
        outlier_at = tlen // 2 if (s_idx % 4 == 1) else -1
        for k in range(tlen):
            if k == outlier_at:
                stream.append(_l2_normalize_vec(rng.normal(0, 1, size=dim).astype(np.float32)))
            else:
                drift = 0.25 * (k / max(1, tlen - 1)) * _l2_normalize_vec(rng.normal(0, 1, size=dim).astype(np.float32))
                stream.append(_l2_normalize_vec(threads12[tid] + drift + rng.normal(0, 0.045, size=dim).astype(np.float32)))
            pos += 1
        true_tids12.append(tid)
        if s_idx < len(seq12) - 1:
            tb.add(pos)
    spans = chunker.chunk_with_threads(np.vstack(stream))
    b_res12 = _eval_bounds(tb, {s.end_idx for s in spans[:-1]})
    b_res12["thread_acc"] = _eval_thread_acc(spans, true_tids12)
    results["12_gen6_12thread_drift_outlier"] = b_res12

    # 13. Gen 6 Adversarial: Extreme Noise (0.095/dim) + 3-Turn Bursts
    stream, tb, pos = [], set(), 0
    for t in range(18):
        b = _l2_normalize_vec(rng.normal(0, 1, size=dim).astype(np.float32))
        tlen = int(rng.integers(10, 14))
        b_len = int(rng.integers(1, 4))
        burst_at = tlen // 2 - 1
        burst_topic = _l2_normalize_vec(rng.normal(0, 1, size=dim).astype(np.float32))
        for k in range(tlen):
            if burst_at <= k < burst_at + b_len:
                stream.append(_l2_normalize_vec(burst_topic + rng.normal(0, 0.095, size=dim).astype(np.float32)))
            else:
                stream.append(_l2_normalize_vec(b + rng.normal(0, 0.095, size=dim).astype(np.float32)))
            pos += 1
        if t < 17:
            tb.add(pos)
    spans = chunker.chunk_sequence(np.vstack(stream))
    results["13_gen6_extreme_noise095_3burst"] = _eval_bounds(tb, {s.end_idx for s in spans[:-1]})

    return results


if __name__ == "__main__":
    print(json.dumps(evaluate_hard_chunking_suite_v6(), indent=2))
