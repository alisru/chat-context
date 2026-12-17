"""Chat Context v2.9.9 — Modular OOP Fractal SearchBody & Drop-In Engine Adapter.

Production-integrated Generation 6 Cherry-Picked Search & Chunking architecture:
- `FractalInt8Index`: Barnes-Hut Multipole + deferred dedup + 14% Spin-Glass
  dual-assignment + uint64 leaf Bloom + float16 rerank + mmap.
- `FractalPDX74Index`: 74.0 B/vec ultra-compact PDX with Kadanoff-Baker per-leaf
  RMS equalization + BLAS sgemv head/tail + uint64 Bloom + mmap.
- `FractalDualityChunker`: DriftGate-routed dual-mode semantic chunker combining
  VFTDualityChunkerGen6 (Regimes A-G) and VFTPhaseBridgeChunkerV6 (12-thread/drift).
- `SearchBody`: Modular OOP organism with MembraneState + IonGate cascade
  (LigandBloomGate, VoltageTierGate, InactivationGate).
- `FractalPDXAdapter`: Duck-typed drop-in adapter matching `IncrementalPDXIndex`
  for `ctx.search_engine.ProductionSearchEngine`.
"""

from __future__ import annotations

import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Union

import numpy as np

from ._duality_chunker import VFTDualityChunkerGen6
from ._int8_index import BHFMMInt8Gen6
from ._pdx74_index import Gen6PDX
from ._pdx_helpers import _norm_rows
from ._phase_bridge_chunker import VFTPhaseBridgeChunkerV6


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
        allowed_chat_mask: Optional[int] = None,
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


class FractalInt8Index(StorageCodec):
    """Default low-latency Int8 tier (Barnes-Hut Multipole + deferred dedup + mmap)."""

    tier_name = "int8"

    def __init__(self, **kwargs: Any) -> None:
        self._impl = BHFMMInt8Gen6(**kwargs)
        self.n_vecs: int = 0

    def fit(
        self,
        vecs: np.ndarray,
        chat_ids: Optional[np.ndarray] = None,
        *,
        unit_vecs_pre: Optional[np.ndarray] = None,
        mu_pre: Optional[np.ndarray] = None,
    ) -> "FractalInt8Index":
        self.n_vecs = int(vecs.shape[0])
        self._impl.fit(
            vecs,
            chat_ids=chat_ids,
            unit_vecs_pre=unit_vecs_pre,
            mu_pre=mu_pre,
        )
        return self

    def search(
        self,
        query: np.ndarray,
        top_k: int = 10,
        allowed_chat_mask: Optional[int] = None,
    ) -> Tuple[np.ndarray, np.ndarray, int]:
        return self._impl.search(
            query, top_k=top_k, allowed_chat_mask=allowed_chat_mask
        )

    def hot_bytes(self) -> int:
        return int(self._impl.payload_bytes())

    def total_ram_bytes(self) -> int:
        return int(self._impl.total_ram_bytes())

    def bytes_per_vec(self) -> float:
        n = max(1, int(getattr(self._impl, "n", self.n_vecs)))
        return float(self.hot_bytes()) / float(n)

    def save_mmap(self, directory: Union[str, Path]) -> Path:
        self._impl.save_mmap(str(directory))
        return Path(directory)

    @classmethod
    def load_mmap(cls, directory: Union[str, Path]) -> "FractalInt8Index":
        obj = cls.__new__(cls)
        obj._impl = BHFMMInt8Gen6.load_mmap(str(directory))
        obj.n_vecs = int(getattr(obj._impl, "n", 0))
        return obj


class FractalPDX74Index(StorageCodec):
    """Ultra-compact 74.0 B/vec PDX tier (Kadanoff-Baker RMS equalization + mmap)."""

    tier_name = "pdx74"

    def __init__(self, **kwargs: Any) -> None:
        self._impl = Gen6PDX(**kwargs)
        self.n_vecs: int = 0

    def fit(
        self,
        vecs: np.ndarray,
        chat_ids: Optional[np.ndarray] = None,
        *,
        unit_vecs_pre: Optional[np.ndarray] = None,
        mu_pre: Optional[np.ndarray] = None,
    ) -> "FractalPDX74Index":
        self.n_vecs = int(vecs.shape[0])
        self._impl.fit(
            vecs,
            chat_ids=chat_ids,
            unit_vecs_pre=unit_vecs_pre,
            mu_pre=mu_pre,
        )
        return self

    def search(
        self,
        query: np.ndarray,
        top_k: int = 10,
        allowed_chat_mask: Optional[int] = None,
    ) -> Tuple[np.ndarray, np.ndarray, int]:
        return self._impl.search(
            query, top_k=top_k, allowed_chat_mask=allowed_chat_mask
        )

    def hot_bytes(self) -> int:
        return int(self._impl.hot_payload_bytes())

    def bytes_per_vec(self) -> float:
        return float(self._impl.bytes_per_vec())

    def save_mmap(self, directory: Union[str, Path]) -> Path:
        self._impl.save_mmap(str(directory))
        return Path(directory)

    @classmethod
    def load_mmap(cls, directory: Union[str, Path]) -> "FractalPDX74Index":
        obj = cls.__new__(cls)
        obj._impl = Gen6PDX.load_mmap(str(directory))
        obj.n_vecs = int(getattr(obj._impl, "n", 0))
        return obj


class FractalDualityChunker:
    """Dual-mode VFT semantic chunker with automatic DriftGate routing."""

    def __init__(
        self,
        *,
        drift_ratio_threshold: float = 0.35,
        long_seq_threshold: int = 120,
    ) -> None:
        self.duality = VFTDualityChunkerGen6()
        self.phase_bridge = VFTPhaseBridgeChunkerV6()
        self.drift_ratio_threshold = float(drift_ratio_threshold)
        self.long_seq_threshold = int(long_seq_threshold)
        self.last_route: str = "duality_v6"

    def _detect_high_drift(self, seq_vecs_f32: np.ndarray) -> bool:
        n = len(seq_vecs_f32)
        if n < self.long_seq_threshold:
            return False
        u = _norm_rows(seq_vecs_f32.astype(np.float32, copy=False))
        step_sims = np.sum(u[:-1] * u[1:], axis=1)
        mid_frac = float(np.mean((step_sims > 0.45) & (step_sims < 0.85)))
        return mid_frac >= self.drift_ratio_threshold

    def chunk(self, seq_vecs_f32: np.ndarray) -> List[Tuple[int, int]]:
        if self._detect_high_drift(seq_vecs_f32):
            self.last_route = "phase_bridge_v6"
            spans = self.phase_bridge.chunk_sequence(seq_vecs_f32)
            return [(int(s.start_idx), int(s.end_idx)) for s in spans]
        self.last_route = "duality_v6"
        return [(int(s), int(e)) for s, e in self.duality.chunk(seq_vecs_f32)]

    def chunk_with_threads(
        self, seq_vecs_f32: np.ndarray
    ) -> Tuple[List[Tuple[int, int]], List[int]]:
        if self._detect_high_drift(seq_vecs_f32):
            self.last_route = "phase_bridge_v6"
            spans = self.phase_bridge.chunk_with_threads(seq_vecs_f32)
            return (
                [(int(s.start_idx), int(s.end_idx)) for s in spans],
                [int(s.thread_id) for s in spans],
            )
        self.last_route = "duality_v6"
        triples = self.duality.chunk_with_threads(seq_vecs_f32)
        return (
            [(int(s), int(e)) for s, e, _ in triples],
            [int(tid) for _, _, tid in triples],
        )


@dataclass
class MembraneState:
    """Per-query state flowing through the SearchBody IonGate cascade."""

    top_k: int = 10
    allowed_chat_mask: Optional[int] = None
    requested_tier: Optional[str] = None
    active_tier: str = "int8"
    filter_active: bool = False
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
    name = "ligand_bloom"

    def should_open(self, state: MembraneState, body: "SearchBody") -> bool:
        return state.allowed_chat_mask is not None

    def fire(self, state: MembraneState, body: "SearchBody") -> None:
        state.filter_active = True
        state.gates_fired.append(self.name)


class VoltageTierGate(IonGate):
    name = "voltage_tier"

    def should_open(self, state: MembraneState, body: "SearchBody") -> bool:
        return True

    def fire(self, state: MembraneState, body: "SearchBody") -> None:
        if state.requested_tier and state.requested_tier in body.codecs:
            state.active_tier = state.requested_tier
        else:
            state.active_tier = body.default_tier
        state.gates_fired.append(f"{self.name}:{state.active_tier}")


class InactivationGate(IonGate):
    name = "inactivation_telemetry"

    def should_open(self, state: MembraneState, body: "SearchBody") -> bool:
        return True

    def fire(self, state: MembraneState, body: "SearchBody") -> None:
        body._stats["queries"] += 1
        if state.filter_active:
            body._stats["filtered_queries"] += 1
        body._stats["tier_counts"][state.active_tier] = (
            body._stats["tier_counts"].get(state.active_tier, 0) + 1
        )
        body._stats["total_scanned"] += int(state.scanned)
        body._stats["total_latency_ms"] += float(state.latency_ms)
        state.gates_fired.append(self.name)


class SearchBody:
    """Modular OOP search organism orchestrating StorageCodecs, IonGates, and Chunker."""

    def __init__(
        self,
        codecs: Optional[Dict[str, StorageCodec]] = None,
        *,
        default_tier: str = "int8",
        chunker: Optional[FractalDualityChunker] = None,
    ) -> None:
        self.codecs: Dict[str, StorageCodec] = codecs or {}
        self.default_tier: str = default_tier
        self.chunker: FractalDualityChunker = chunker or FractalDualityChunker()
        self.pre_gates: List[IonGate] = [LigandBloomGate(), VoltageTierGate()]
        self.post_gates: List[IonGate] = [InactivationGate()]
        self._stats: Dict[str, Any] = {
            "queries": 0,
            "filtered_queries": 0,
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
        return self

    def search(
        self,
        query: np.ndarray,
        top_k: int = 10,
        allowed_chat_mask: Optional[int] = None,
        *,
        tier: Optional[str] = None,
    ) -> Tuple[np.ndarray, np.ndarray, int]:
        t0 = time.perf_counter()
        state = MembraneState(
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
        )
        state.scanned = int(scanned)
        state.latency_ms = (time.perf_counter() - t0) * 1000.0

        for gate in self.post_gates:
            if gate.should_open(state, self):
                gate.fire(state, self)

        self.last_state = state
        return ids, scores, int(scanned)

    def chunk(self, seq_vecs_f32: np.ndarray) -> List[Tuple[int, int]]:
        return self.chunker.chunk(seq_vecs_f32)

    def chunk_with_threads(
        self, seq_vecs_f32: np.ndarray
    ) -> Tuple[List[Tuple[int, int]], List[int]]:
        return self.chunker.chunk_with_threads(seq_vecs_f32)

    def telemetry(self) -> Dict[str, Any]:
        q = max(1, int(self._stats["queries"]))
        return {
            "queries": int(self._stats["queries"]),
            "filtered_queries": int(self._stats["filtered_queries"]),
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


class FractalPDXAdapter:
    """Drop-in adapter exposing SearchBody (FractalInt8Index or FractalPDX74Index)
    with the IncrementalPDXIndex contract expected by ProductionSearchEngine."""

    def __init__(
        self,
        tier: str = "int8",
        *,
        dim: int = 384,
        codec: Optional[StorageCodec] = None,
    ) -> None:
        self.tier = tier
        self.dim = int(dim)
        if codec is None:
            codec = FractalPDX74Index() if tier == "pdx74" else FractalInt8Index()
        self.body = SearchBody().mount_codec(tier, codec, set_default=True)
        self._chunk_ids = np.zeros(0, dtype=np.int64)
        self._chat_ids_str: List[str] = []
        self._chat_id_int = np.zeros(0, dtype=np.int32)
        self._ws_list: List[str] = []
        self._ws_to_mask: Dict[str, int] = {}
        self._bg_vecs = np.zeros((0, self.dim), dtype=np.float32)
        self._is_fitted = False

    @property
    def is_fitted(self) -> bool:
        return self._is_fitted

    @property
    def active_count(self) -> int:
        return int(len(self._chunk_ids))

    def fit(
        self,
        vecs: np.ndarray,
        chunk_ids: Sequence[int],
        chat_ids: Sequence[str],
        workspaces: Optional[Sequence[str]] = None,
    ) -> "FractalPDXAdapter":
        n = int(vecs.shape[0])
        self._chunk_ids = np.asarray(chunk_ids, dtype=np.int64)
        self._chat_ids_str = [str(c) for c in chat_ids]
        uniq_chats = sorted(set(self._chat_ids_str))
        c_map = {c: i for i, c in enumerate(uniq_chats)}
        self._chat_id_int = np.array(
            [c_map[c] for c in self._chat_ids_str], dtype=np.int32
        )
        bloom_cids = (self._chat_id_int % 64).astype(np.int32)

        if workspaces is not None:
            self._ws_list = [str(w) for w in workspaces]
            ws_buckets: Dict[str, int] = {}
            for i, w in enumerate(self._ws_list):
                ws_buckets[w] = ws_buckets.get(w, 0) | (1 << int(bloom_cids[i]))
            self._ws_to_mask = ws_buckets
        else:
            self._ws_list = ["default"] * n
            self._ws_to_mask = {}

        self.body.codecs[self.tier].fit(
            vecs.astype(np.float32, copy=False), chat_ids=bloom_cids
        )
        stride = max(1, n // 256)
        self._bg_vecs = _norm_rows(
            vecs[::stride][:256].astype(np.float32, copy=False)
        )
        self._is_fitted = True
        return self

    def search(
        self,
        q_raw_vec: np.ndarray,
        *,
        con: Any = None,
        rerank_loader: Optional[Callable[[Sequence[int]], Any]] = None,
        top_k: int = 100,
        keep_frac: float = 0.25,
        rerank_k: int = 400,
        workspace: Optional[str] = None,
        return_bg_sample: bool = True,
    ) -> Tuple[np.ndarray, List[str], np.ndarray, np.ndarray]:
        if not self._is_fitted or self.active_count == 0 or top_k <= 0:
            return (
                np.zeros(0, dtype=np.int64),
                [],
                np.zeros(0, dtype=np.float32),
                np.zeros(0, dtype=np.float64),
            )

        q = np.asarray(q_raw_vec, dtype=np.float32).reshape(-1)
        allowed_mask: Optional[int] = None
        if workspace is not None:
            if workspace not in self._ws_to_mask:
                return (
                    np.zeros(0, dtype=np.int64),
                    [],
                    np.zeros(0, dtype=np.float32),
                    np.zeros(0, dtype=np.float64),
                )
            allowed_mask = self._ws_to_mask[workspace]

        ids, scores, _scanned = self.body.search(
            q, top_k=int(top_k), allowed_chat_mask=allowed_mask, tier=self.tier
        )
        if workspace is not None and len(ids) > 0:
            keep_ws = [
                i for i, idx_val in enumerate(ids.tolist())
                if self._ws_list[idx_val] == workspace
            ]
            ids = ids[keep_ws]
            scores = scores[keep_ws]

        cids = self._chunk_ids[ids] if len(ids) > 0 else np.zeros(0, dtype=np.int64)
        chats = [self._chat_ids_str[int(i)] for i in ids.tolist()]
        bg = np.zeros(0, dtype=np.float64)
        if return_bg_sample and len(self._bg_vecs) > 0:
            qn = q / max(float(np.linalg.norm(q)), 1e-8)
            bg = (self._bg_vecs @ qn).astype(np.float64)
        return cids, chats, scores.astype(np.float32, copy=False), bg
