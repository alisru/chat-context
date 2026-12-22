"""Production Generation 7 Fractal Vector Search & Motion Chunker Facade.

Integrates the three empirically verified Generation 7 winners:
- `FractalV7PDX74SIMDIndex` (Agent 7 — `KadanoffBakerSIMDPDX74`):
    Strict 74.0 B/v hot RAM with auto-compiled C-SIMD 40B binary tail kernel
    (`pdx_tail_simd.c`) + 1.0000-parity pure-NumPy fallback + mmap persistence.
- `FractalV7IonGatesIndex` & `SearchBodyV7` (Agent 10 — `SearchBody-Gen7-IonGates`):
    Modular ion-channel OOP body with `AnisotropyIonGate` (adaptive 128-d PCA
    head + Harmonic Knot Bridges) and `TombstoneGate` (live `delete_ids` with 0
    stale leaks).
- `FractalV7MotionChunker` (Agent 8 — `VFTDualityMotionChunkerGen7`):
    Trajectory + phase-velocity motion chunker (0.9697 F1 tol=0 / 1.0000 F1 tol=1
    on Regime H multi-topic ionized-knot conversations).
- `FractalV7PDXAdapter`:
    Drop-in adapter matching `ProductionSearchEngine`'s `pdx_index` contract,
    with live `delete_ids()` and `save_mmap()` / `load_mmap()`.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple, Union

import numpy as np

from ._iongates_body import (
    AnisotropyIonGate,
    FractalInt8Gen7Index,
    InactivationGate,
    IonGate,
    LigandBloomGate,
    MembraneState,
    SearchBody as _Gen7SearchBody,
    StorageCodec,
    TombstoneGate,
    VoltageTierGate,
)
from ._motion_chunker import VFTDualityMotionChunkerGen7
from ._pdx74_simd import KadanoffBakerSIMDPDX74


def _norm_rows(x: np.ndarray) -> np.ndarray:
    arr = np.asarray(x, dtype=np.float32)
    if arr.ndim == 1:
        n = float(np.linalg.norm(arr))
        return arr / max(n, 1e-8)
    norms = np.linalg.norm(arr, axis=1, keepdims=True)
    return arr / np.maximum(norms, 1e-8)


class FractalV7PDX74SIMDIndex(StorageCodec):
    """StorageCodec wrapper around Gen 7 Agent 7's `KadanoffBakerSIMDPDX74`."""

    def __init__(self, use_c_simd: bool = True, **kwargs: Any) -> None:
        self._use_c_simd = bool(use_c_simd)
        self._kwargs = dict(kwargs)
        self._impl = KadanoffBakerSIMDPDX74(use_c_simd=self._use_c_simd, **self._kwargs)

    @property
    def backend(self) -> str:
        return "c_simd" if getattr(self._impl, "c_simd_active", False) else "numpy_fallback"

    def fit(
        self,
        vecs_f32: np.ndarray,
        chat_ids: Optional[np.ndarray] = None,
    ) -> "FractalV7PDX74SIMDIndex":
        self._impl.fit(
            np.asarray(vecs_f32, dtype=np.float32),
            chat_ids=None if chat_ids is None else np.asarray(chat_ids, dtype=np.int32),
        )
        return self

    def search(
        self,
        q_f32: np.ndarray,
        top_k: int = 10,
        allowed_chat_mask: Optional[int] = None,
        tombstone_mask: Optional[np.ndarray] = None,
        **kwargs: Any,
    ) -> Tuple[np.ndarray, np.ndarray, int]:
        fetch_k = int(top_k)
        if tombstone_mask is not None and bool(np.any(tombstone_mask)):
            fetch_k = max(fetch_k * 3, fetch_k + 32)
        ids, scores, scanned = self._impl.search(
            np.asarray(q_f32, dtype=np.float32),
            top_k=fetch_k,
            allowed_chat_mask=allowed_chat_mask,
            **kwargs,
        )
        if tombstone_mask is not None and len(ids) > 0:
            alive = ~tombstone_mask[ids]
            ids = ids[alive][:top_k]
            scores = scores[alive][:top_k]
        return ids, scores, int(scanned)

    def hot_bytes(self) -> int:
        return int(self._impl.hot_bytes())

    def bytes_per_vec(self) -> float:
        return float(self._impl.bytes_per_vec())

    def save_mmap(self, directory: Union[str, Path]) -> Path:
        out = Path(directory)
        out.mkdir(parents=True, exist_ok=True)
        self._impl.save_mmap(str(out))
        return out

    @classmethod
    def load_mmap(
        cls,
        directory: Union[str, Path],
        use_c_simd: bool = True,
    ) -> "FractalV7PDX74SIMDIndex":
        inst = cls.__new__(cls)
        inst._use_c_simd = bool(use_c_simd)
        inst._kwargs = {}
        inst._impl = KadanoffBakerSIMDPDX74.load_mmap(str(directory), use_c_simd=use_c_simd)
        return inst


class FractalV7IonGatesIndex(FractalInt8Gen7Index):
    """Gen 7 Agent 10 Adaptive Spectral PCA-Ordered Int8 Codec with IonGate & Tombstone Hooks."""


class FractalV7MotionChunker(VFTDualityMotionChunkerGen7):
    """Gen 7 Agent 8 Trajectory + Phase-Velocity Motion Chunker."""


class SearchBodyV7(_Gen7SearchBody):
    """Gen 7 Modular OOP SearchBody with AnisotropyIonGate, TombstoneGate & Motion Chunker."""

    def __init__(
        self,
        codecs: Optional[Dict[str, StorageCodec]] = None,
        *,
        default_tier: str = "pdx74_simd",
        chunker: Optional[FractalV7MotionChunker] = None,
        anisotropy_gate: Optional[AnisotropyIonGate] = None,
        tombstone_gate: Optional[TombstoneGate] = None,
        tombstone_refit_ratio: float = 0.20,
    ) -> None:
        tg = tombstone_gate or TombstoneGate(refit_threshold=tombstone_refit_ratio)
        super().__init__(
            codecs=codecs,
            default_tier=default_tier,
            anisotropy_gate=anisotropy_gate,
            tombstone_gate=tg,
        )
        self.chunker = chunker or FractalV7MotionChunker()

    def chunk(self, seq_vecs_f32: np.ndarray) -> List[Tuple[int, int]]:
        return self.chunker.chunk(seq_vecs_f32)

    def chunk_with_threads(self, seq_vecs_f32: np.ndarray) -> List[Tuple[int, int, int]]:
        return self.chunker.chunk_with_threads(seq_vecs_f32)

    def chunk_with_transitions(
        self, seq_vecs_f32: np.ndarray
    ) -> Tuple[List[Tuple[int, int]], List[Dict[str, Any]]]:
        return self.chunker.chunk_with_transitions(seq_vecs_f32)


class FractalV7PDXAdapter:
    """Drop-in adapter exposing Gen 7 SearchBodyV7 (C-SIMD 74 B/v PDX or IonGates Int8)
    with the `IncrementalPDXIndex` contract expected by `ProductionSearchEngine`,
    plus live `delete_ids()` via `TombstoneGate` and `save_mmap()` / `load_mmap()`."""

    def __init__(
        self,
        tier: str = "pdx74_simd",
        *,
        dim: int = 384,
        use_c_simd: bool = True,
        codec: Optional[StorageCodec] = None,
    ) -> None:
        self.tier = str(tier or "pdx74_simd")
        self.dim = int(dim)
        self._use_c_simd = bool(use_c_simd)
        if codec is None:
            if self.tier in ("pdx74_simd", "pdx74", "fractal_v7_pdx74_simd"):
                self.tier = "pdx74_simd"
                codec = FractalV7PDX74SIMDIndex(use_c_simd=self._use_c_simd)
            else:
                self.tier = "iongates_int8"
                codec = FractalV7IonGatesIndex()
        self.body = SearchBodyV7().mount_codec(self.tier, codec, set_default=True)
        self._chunk_ids = np.zeros(0, dtype=np.int64)
        self._chunk_id_to_pos: Optional[Dict[int, int]] = {}
        self._unique_chats: List[str] = []
        self._chat_idx = np.zeros(0, dtype=np.int32)
        self._chat_ids_str: Optional[List[str]] = None
        self._chat_id_int = np.zeros(0, dtype=np.int32)
        self._unique_ws: List[str] = []
        self._ws_idx = np.zeros(0, dtype=np.uint16)
        self._ws_to_idx: Dict[str, int] = {}
        self._ws_list: Optional[List[str]] = None
        self._ws_to_mask: Dict[str, int] = {}
        self._bg_vecs = np.zeros((0, self.dim), dtype=np.float32)
        self._tombstone_mask = np.zeros(0, dtype=bool)
        self.max_chunk_id: int = 0
        self._is_fitted = False

    @property
    def is_fitted(self) -> bool:
        return self._is_fitted

    @property
    def active_count(self) -> int:
        if not self._is_fitted or len(self._chunk_ids) == 0:
            return 0
        return int(len(self._chunk_ids) - int(np.count_nonzero(self._tombstone_mask)))

    def __len__(self) -> int:
        return self.active_count

    @property
    def needs_refit(self) -> bool:
        if len(self._tombstone_mask) == 0:
            return False
        return bool(np.mean(self._tombstone_mask) >= 0.20)

    def fit(
        self,
        vecs: np.ndarray,
        chunk_ids: Sequence[int],
        chat_ids: Sequence[str],
        workspaces: Optional[Sequence[str]] = None,
    ) -> "FractalV7PDXAdapter":
        vecs_arr = np.asarray(vecs, dtype=np.float32)
        n = int(vecs_arr.shape[0])
        if n > 0:
            self.dim = int(vecs_arr.shape[1])
        self._chunk_ids = np.asarray(chunk_ids, dtype=np.int64)
        self._chunk_id_to_pos = None
        self.max_chunk_id = int(self._chunk_ids.max()) if len(self._chunk_ids) > 0 else 0
        chat_strs = [str(c) for c in chat_ids]
        uniq_chats = sorted(set(chat_strs))
        c_map = {c: i for i, c in enumerate(uniq_chats)}
        self._unique_chats = uniq_chats
        self._chat_idx = np.array([c_map[c] for c in chat_strs], dtype=np.int32)
        self._chat_ids_str = None
        self._chat_id_int = self._chat_idx
        bloom_cids = (self._chat_id_int % 64).astype(np.int32)

        if workspaces is not None:
            ws_strs = [str(w) for w in workspaces]
            uniq_ws = sorted(set(ws_strs))
            ws_map = {w: i for i, w in enumerate(uniq_ws)}
            ws_dtype = np.uint16 if len(uniq_ws) <= 65535 else np.int32
            self._unique_ws = uniq_ws
            self._ws_to_idx = ws_map
            self._ws_idx = np.array([ws_map[w] for w in ws_strs], dtype=ws_dtype)
            self._ws_list = None
            ws_buckets: Dict[str, int] = {}
            for i, w in enumerate(ws_strs):
                ws_buckets[w] = ws_buckets.get(w, 0) | (1 << int(bloom_cids[i]))
            self._ws_to_mask = ws_buckets
        else:
            self._unique_ws = ["default"]
            self._ws_to_idx = {"default": 0}
            self._ws_idx = np.zeros(n, dtype=np.uint16)
            self._ws_list = None
            self._ws_to_mask = {}

        self._tombstone_mask = np.zeros(n, dtype=bool)
        self.body.codecs[self.tier].fit(vecs_arr, chat_ids=bloom_cids)
        if hasattr(self.body.tombstone_gate, "bind"):
            self.body.tombstone_gate.bind(n)
        elif hasattr(self.body.tombstone_gate, "bind_corpus_size"):
            self.body.tombstone_gate.bind_corpus_size(n)
        else:
            self.body.tombstone_gate.n_corpus = n
        stride = max(1, n // 256)
        self._bg_vecs = _norm_rows(vecs_arr[::stride][:256]) if n > 0 else np.zeros((0, self.dim), dtype=np.float32)
        self._is_fitted = True
        return self

    def delete_ids(self, chunk_ids: Iterable[int]) -> int:
        """Live tombstone deletion by SQLite chunk_id with zero stale leaks."""
        if not self._is_fitted:
            return 0
        if self._chunk_id_to_pos is None:
            self._chunk_id_to_pos = {int(cid): i for i, cid in enumerate(self._chunk_ids.tolist())}
        positions: List[int] = []
        for cid in chunk_ids:
            pos = self._chunk_id_to_pos.get(int(cid))
            if pos is not None and not self._tombstone_mask[pos]:
                self._tombstone_mask[pos] = True
                positions.append(pos)
        if positions:
            self.body.delete_ids(positions)
        return len(positions)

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

        codec = self.body.codecs[self.tier]
        if isinstance(codec, FractalV7PDX74SIMDIndex):
            ids, scores, _scanned = codec.search(
                q,
                top_k=int(top_k),
                allowed_chat_mask=allowed_mask,
                tombstone_mask=self._tombstone_mask if bool(np.any(self._tombstone_mask)) else None,
            )
        else:
            ids, scores, _scanned = self.body.search(
                q, top_k=int(top_k), allowed_chat_mask=allowed_mask, tier=self.tier
            )
            if len(ids) > 0 and bool(np.any(self._tombstone_mask)):
                alive = ~self._tombstone_mask[ids]
                ids = ids[alive][:top_k]
                scores = scores[alive][:top_k]

        if workspace is not None and len(ids) > 0:
            if len(self._ws_idx) > 0:
                target_wi = self._ws_to_idx.get(workspace)
                if target_wi is None:
                    ids = np.zeros(0, dtype=ids.dtype)
                    scores = np.zeros(0, dtype=scores.dtype)
                else:
                    keep_ws = self._ws_idx[ids] == target_wi
                    ids = ids[keep_ws]
                    scores = scores[keep_ws]
            elif self._ws_list is not None:
                keep_ws = [
                    i for i, idx_val in enumerate(ids.tolist())
                    if self._ws_list[idx_val] == workspace
                ]
                ids = ids[keep_ws]
                scores = scores[keep_ws]

        cids = self._chunk_ids[ids] if len(ids) > 0 else np.zeros(0, dtype=np.int64)
        if len(ids) > 0 and len(self._chat_idx) > 0:
            chats = [self._unique_chats[int(self._chat_idx[int(i)])] for i in ids.tolist()]
        elif self._chat_ids_str is not None:
            chats = [self._chat_ids_str[int(i)] for i in ids.tolist()]
        else:
            chats = []

        if con is not None and self.max_chunk_id > 0:
            try:
                delta_rows = con.execute(
                    "SELECT c.id, c.chat_id, COALESCE(ch.workspace, 'default'), COALESCE(ce.emb, c.emb) "
                    "FROM chunks c "
                    "LEFT JOIN chunk_embeddings ce ON ce.chunk_id = c.id "
                    "LEFT JOIN chats ch ON ch.id = c.chat_id "
                    "WHERE c.id > ? AND COALESCE(ce.emb, c.emb) IS NOT NULL "
                    "LIMIT 4096",
                    (self.max_chunk_id,),
                ).fetchall()
                if workspace is not None and delta_rows:
                    delta_rows = [r for r in delta_rows if str(r[2]) == workspace]
                if delta_rows:
                    from ..storage_codec import decode_emb_batch

                    d_f32, d_valid = decode_emb_batch([r[3] for r in delta_rows])
                    valid_idx = np.flatnonzero(d_valid)
                    if len(valid_idx) > 0:
                        d_f32 = d_f32[valid_idx]
                        mu = getattr(codec, "mu_abtt", None)
                        q_eff = q
                        if mu is not None:
                            mu_f = np.asarray(mu, dtype=np.float32).reshape(-1)
                            d_f32 = d_f32 - mu_f
                            q_eff = q_eff - mu_f
                        d_f32 = _norm_rows(d_f32)
                        q_norm = float(np.linalg.norm(q_eff))
                        q_eff = (q_eff / q_norm) if q_norm > 1e-8 else q_eff
                        d_scores = (d_f32 @ q_eff.astype(np.float32, copy=False)).astype(np.float32, copy=False)
                        d_cids = np.array([int(delta_rows[int(i)][0]) for i in valid_idx], dtype=np.int64)
                        d_chats = [str(delta_rows[int(i)][1]) for i in valid_idx]

                        all_cids = np.concatenate([cids, d_cids]) if len(cids) > 0 else d_cids
                        all_chats = chats + d_chats
                        all_scores = np.concatenate([scores.astype(np.float32, copy=False), d_scores]) if len(scores) > 0 else d_scores
                        order = np.argsort(-all_scores, kind="mergesort")
                        seen_cid = set()
                        merged_idx = []
                        limit_k = int(top_k)
                        for pos in order.tolist():
                            cid_val = int(all_cids[pos])
                            if cid_val in seen_cid:
                                continue
                            seen_cid.add(cid_val)
                            merged_idx.append(pos)
                            if len(merged_idx) >= limit_k:
                                break
                        cids = all_cids[merged_idx]
                        chats = [all_chats[pos] for pos in merged_idx]
                        scores = all_scores[merged_idx]
            except Exception:
                pass

        bg = np.zeros(0, dtype=np.float64)
        if return_bg_sample and len(self._bg_vecs) > 0:
            qn = q / max(float(np.linalg.norm(q)), 1e-8)
            bg = (self._bg_vecs @ qn).astype(np.float64)
        return cids, chats, scores.astype(np.float32, copy=False), bg

    def save_mmap(self, directory: Union[str, Path]) -> Path:
        out = Path(directory)
        out.mkdir(parents=True, exist_ok=True)
        codec_dir = out / "codec"
        self.body.codecs[self.tier].save_mmap(codec_dir)
        np.save(out / "chunk_ids.npy", self._chunk_ids)
        np.save(out / "bg_vecs.npy", self._bg_vecs)
        np.save(out / "tombstones.npy", self._tombstone_mask)
        if len(self._chat_idx) > 0 or not self._chat_ids_str:
            unique_chats = self._unique_chats
            chat_idx = self._chat_idx
        else:
            unique_chats = sorted(set(self._chat_ids_str))
            c_map = {c: i for i, c in enumerate(unique_chats)}
            chat_idx = np.array([c_map[c] for c in self._chat_ids_str], dtype=np.int32)
        if len(self._ws_idx) > 0 or not self._ws_list:
            unique_ws = self._unique_ws
            ws_idx = self._ws_idx
        else:
            unique_ws = sorted(set(self._ws_list))
            w_map = {w: i for i, w in enumerate(unique_ws)}
            ws_dtype = np.uint16 if len(unique_ws) <= 65535 else np.int32
            ws_idx = np.array([w_map[w] for w in self._ws_list], dtype=ws_dtype)
        np.save(out / "chat_idx.npy", chat_idx)
        np.save(out / "ws_idx.npy", ws_idx)
        meta = {
            "version": 7,
            "format_version": 2,
            "n": int(len(self._chunk_ids)),
            "tier": self.tier,
            "dim": self.dim,
            "max_chunk_id": int(self.max_chunk_id),
            "unique_chats": unique_chats,
            "unique_ws": unique_ws,
            "ws_to_mask": self._ws_to_mask,
        }
        (out / "adapter_meta.json").write_text(json.dumps(meta), encoding="utf-8")
        return out

    @classmethod
    def load_mmap(
        cls,
        directory: Union[str, Path],
        use_c_simd: bool = True,
    ) -> "FractalV7PDXAdapter":
        root = Path(directory)
        meta = json.loads((root / "adapter_meta.json").read_text(encoding="utf-8"))
        tier = str(meta.get("tier") or "pdx74_simd")
        dim = int(meta.get("dim") or 384)
        codec_dir = root / "codec"
        if tier == "pdx74_simd":
            codec: StorageCodec = FractalV7PDX74SIMDIndex.load_mmap(codec_dir, use_c_simd=use_c_simd)
        else:
            codec = FractalV7IonGatesIndex.load_mmap(codec_dir)
        inst = cls(tier=tier, dim=dim, use_c_simd=use_c_simd, codec=codec)
        raw_cids = np.load(root / "chunk_ids.npy", mmap_mode="r")
        inst._chunk_ids = raw_cids if raw_cids.dtype == np.int64 else raw_cids.astype(np.int64)
        inst._chunk_id_to_pos = None
        raw_bg = np.load(root / "bg_vecs.npy", mmap_mode="r")
        inst._bg_vecs = raw_bg if raw_bg.dtype == np.float32 else raw_bg.astype(np.float32)
        tomb_path = root / "tombstones.npy"
        if tomb_path.exists():
            inst._tombstone_mask = np.load(tomb_path).astype(bool, copy=False)
        else:
            inst._tombstone_mask = np.zeros(len(inst._chunk_ids), dtype=bool)
        _intern = sys.intern
        chat_idx_path = root / "chat_idx.npy"
        ws_idx_path = root / "ws_idx.npy"
        if "unique_chats" in meta and chat_idx_path.exists():
            inst._unique_chats = [_intern(str(c)) for c in meta.get("unique_chats", [])]
            inst._chat_idx = np.load(chat_idx_path, mmap_mode="r")
            inst._chat_ids_str = None
        else:
            raw_chats = [_intern(str(c)) for c in meta.get("chat_ids_str", [])]
            uniq_chats = sorted(set(raw_chats))
            c_map = {c: i for i, c in enumerate(uniq_chats)}
            inst._unique_chats = uniq_chats
            inst._chat_idx = np.array([c_map[c] for c in raw_chats], dtype=np.int32)
            inst._chat_ids_str = None
        if "unique_ws" in meta and ws_idx_path.exists():
            inst._unique_ws = [_intern(str(w)) for w in meta.get("unique_ws", [])]
            inst._ws_to_idx = {w: i for i, w in enumerate(inst._unique_ws)}
            inst._ws_idx = np.load(ws_idx_path, mmap_mode="r")
            inst._ws_list = None
        else:
            raw_ws = [_intern(str(w)) for w in meta.get("ws_list", [])]
            uniq_ws = sorted(set(raw_ws))
            w_map = {w: i for i, w in enumerate(uniq_ws)}
            ws_dtype = np.uint16 if len(uniq_ws) <= 65535 else np.int32
            inst._unique_ws = uniq_ws
            inst._ws_to_idx = w_map
            inst._ws_idx = np.array([w_map[w] for w in raw_ws], dtype=ws_dtype)
            inst._ws_list = None
        inst._ws_to_mask = {str(k): int(v) for k, v in (meta.get("ws_to_mask") or {}).items()}
        inst.max_chunk_id = int(meta.get("max_chunk_id") or (int(inst._chunk_ids.max()) if len(inst._chunk_ids) > 0 else 0))
        if hasattr(inst.body.tombstone_gate, "bind"):
            inst.body.tombstone_gate.bind(len(inst._chunk_ids))
        elif hasattr(inst.body.tombstone_gate, "bind_corpus_size"):
            inst.body.tombstone_gate.bind_corpus_size(len(inst._chunk_ids))
        else:
            inst.body.tombstone_gate.n_corpus = len(inst._chunk_ids)
        dead_pos = np.flatnonzero(inst._tombstone_mask)
        if len(dead_pos) > 0:
            inst.body.delete_ids(dead_pos.tolist())
        inst._is_fitted = True
        return inst
