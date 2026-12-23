"""Incremental PDX-LM4 Vector Index & 7x7 Coarse Chunk Tree (Chat Context v2.3.0).

Pure Python stdlib + NumPy implementation (zero external dependencies):
- `IncrementalPDXIndex`:
    Upgraded PDX-LM4 quantized layout:
      * head_dim = 64  -> 4-bit Lloyd-Max quantized, 2 dims/byte = 32 bytes/vec
      * tail_dim = 320 -> 1-bit sign packed, 8 dims/byte         = 40 bytes/vec
      * tail_scale     -> float16                                =  2 bytes/vec
      Total = 74 bytes/vec (~1.54 bits/dim; ~18.2 MB payload / ~21.9 MB total RAM at 246k chunks).
    Mean-Only ABTT unit centering -> PCA rotation -> Byte-LUT Stage-1 (head) + Stage-2 (tail)
    in 8,192-row cache blocks -> Stage-3 on-disk exact rerank.
    Supports O(1) incremental `add_batch`, O(1) tombstone `delete_ids`, `needs_refit()`,
    workspace filtering, 256-vector strided QPP background sampling, and fast `PDX2` binary
    sidecar `save()` / `load()`.

- `CoarseChunkTree49`:
    2-level 7x7 (49-cell) spherical k-means coarse router over symmetric int8 chunk vectors
    with incremental `add_batch`, multi-probe `search`, and `.npz` persistence.
"""

from __future__ import annotations

import json
import os
import struct
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple, Union

import numpy as np

# Import canonical decoder from ctx.storage_codec if available; always keep standalone fallback.
try:
    from .storage_codec import decode_emb_blob as _external_decode_emb_blob
except Exception:
    _external_decode_emb_blob = None


# Optimal 16-level Lloyd-Max centroids for standard normal N(0, 1) (Max 1960)
_GAUSS_LM4_16 = np.array(
    [
        -2.7326, -2.0690, -1.6180, -1.2562,
        -0.9424, -0.6568, -0.3881, -0.1284,
         0.1284,  0.3881,  0.6568,  0.9424,
         1.2562,  1.6180,  2.0690,  2.7326,
    ],
    dtype=np.float32,
)

# Precomputed (256, 8) sign matrix for 1-bit packed tail Byte-LUT (little-endian bit order)
_BYTE_SIGNS = np.empty((256, 8), dtype=np.float32)
for _bv in range(256):
    for _bit in range(8):
        _BYTE_SIGNS[_bv, _bit] = 1.0 if ((_bv >> _bit) & 1) else -1.0

_PDX2_MAGIC = b"PDX2"
_BLOCK_ROWS = 8192


def decode_emb_blob(blob: Union[bytes, bytearray, memoryview, np.ndarray, None], dim: int = 384) -> Optional[np.ndarray]:
    """Decode any Chat Context embedding blob to a float32 vector of shape `(dim,)`.

    Supported byte lengths (for dim=384):
      - 388 bytes (`dim + 4`): i8s     — `<f4` scale + `dim` int8
      - 386 bytes (`dim + 2`): i8s-f16 — `<f2` scale + `dim` int8
      - 1536 bytes (`dim * 4`): f32    — `<f4` float32
      - 768 bytes (`dim * 2`): f16     — `<f2` float16
      - 384 bytes (`dim`):     i8      — `int8` scaled by `1/127`
    """
    if blob is None:
        return None
    if isinstance(blob, np.ndarray):
        arr = np.asarray(blob, dtype=np.float32).reshape(-1)
        return arr if arr.size == dim else None

    if _external_decode_emb_blob is not None:
        try:
            out = _external_decode_emb_blob(blob)
            if out is not None:
                arr = np.asarray(out, dtype=np.float32).reshape(-1)
                if arr.size == dim:
                    return arr
        except Exception:
            pass

    raw = bytes(blob) if not isinstance(blob, (bytes, bytearray, memoryview)) else blob
    nbytes = len(raw)
    if nbytes == dim + 4:
        scale = struct.unpack_from("<f", raw, 0)[0]
        q = np.frombuffer(raw, dtype=np.int8, count=dim, offset=4)
        return q.astype(np.float32) * np.float32(scale)
    if nbytes == dim + 2:
        scale = float(np.frombuffer(raw, dtype="<f2", count=1, offset=0)[0])
        q = np.frombuffer(raw, dtype=np.int8, count=dim, offset=2)
        return q.astype(np.float32) * np.float32(scale)
    if nbytes == dim * 4:
        return np.frombuffer(raw, dtype="<f4", count=dim).astype(np.float32, copy=True)
    if nbytes == dim * 2:
        return np.frombuffer(raw, dtype="<f2", count=dim).astype(np.float32)
    if nbytes == dim:
        return np.frombuffer(raw, dtype=np.int8, count=dim).astype(np.float32) * np.float32(1.0 / 127.0)
    if nbytes == dim * 8:
        return np.frombuffer(raw, dtype="<f8", count=dim).astype(np.float32)
    return None


def encode_i8s_blob(vec: np.ndarray, use_f16_scale: bool = False) -> bytes:
    """Encode a float32 vector into a symmetric int8 blob (`388` bytes or `386` bytes)."""
    arr = np.asarray(vec, dtype=np.float32).reshape(-1)
    if arr.size and not np.all(np.isfinite(arr)):
        arr = np.where(np.isfinite(arr), arr, np.float32(0.0))
    max_abs = float(np.max(np.abs(arr))) if arr.size else 0.0
    scale = (max_abs / 127.0) if (np.isfinite(max_abs) and max_abs > 1e-12) else (1.0 / 127.0)
    if use_f16_scale:
        scale_f16 = np.float16(min(scale, 65504.0))
        eff_scale = float(scale_f16)
        if not np.isfinite(eff_scale) or eff_scale <= 0.0:
            q = np.zeros(arr.size, dtype=np.int8)
            scale_f16 = np.float16(0.0)
        else:
            q = np.clip(np.rint(arr / np.float32(eff_scale)), -127, 127).astype(np.int8)
        return np.asarray(scale_f16, dtype="<f2").tobytes() + q.tobytes()
    q = np.clip(np.rint(arr / np.float32(scale)), -127, 127).astype(np.int8)
    return struct.pack("<f", float(scale)) + q.tobytes()


def _l2_normalize_rows(mat: np.ndarray) -> np.ndarray:
    if mat.size and not np.all(np.isfinite(mat)):
        mat = np.where(np.isfinite(mat), mat, np.float32(0.0))
    norms = np.linalg.norm(mat, axis=1, keepdims=True)
    safe_norms = np.where(np.isfinite(norms) & (norms > 1e-12), norms, 1.0)
    return np.where(np.isfinite(norms) & (norms > 1e-12), mat / safe_norms, 0.0)


def _l2_normalize_vec(v: np.ndarray) -> np.ndarray:
    n = float(np.linalg.norm(v))
    if not np.isfinite(n) or n < 1e-12:
        return np.zeros_like(v, dtype=np.float32)
    return (v / n).astype(np.float32, copy=False)


def _fit_lm4_centroids(head_sample: np.ndarray, n_iters: int = 3) -> np.ndarray:
    """Fit per-dimension 16-level Lloyd-Max centroids for `head_sample` `(M, head_dim)`."""
    m, head_dim = head_sample.shape
    stds = np.std(head_sample, axis=0).astype(np.float32)
    stds = np.where(stds > 1e-6, stds, np.float32(0.05))
    centroids = stds[:, None] * _GAUSS_LM4_16[None, :]  # (head_dim, 16)

    if m < 64 or n_iters <= 0:
        return centroids.astype(np.float32, copy=False)

    # Fast 1D Lloyd-Max refinement per head dimension
    for d in range(head_dim):
        x = head_sample[:, d]
        c = centroids[d].copy()
        for _ in range(n_iters):
            thresh = 0.5 * (c[:-1] + c[1:])
            idx = np.searchsorted(thresh, x)
            counts = np.bincount(idx, minlength=16)
            sums = np.bincount(idx, weights=x, minlength=16)
            non_empty = counts > 0
            c[non_empty] = (sums[non_empty] / counts[non_empty]).astype(np.float32)
            # Keep strictly ordered
            c.sort()
        centroids[d] = c
    return centroids.astype(np.float32, copy=False)


def _quantize_head_lm4(head_vals: np.ndarray, centroids: np.ndarray) -> np.ndarray:
    """Quantize `(N, head_dim)` float32 head coordinates into `(N, head_dim // 2)` packed uint8."""
    n, head_dim = head_vals.shape
    half = head_dim // 2
    packed = np.empty((n, half), dtype=np.uint8)
    thresholds = 0.5 * (centroids[:, :-1] + centroids[:, 1:])  # (head_dim, 15)
    for j in range(half):
        d0 = 2 * j
        d1 = d0 + 1
        lo = np.searchsorted(thresholds[d0], head_vals[:, d0]).astype(np.uint8)
        hi = np.searchsorted(thresholds[d1], head_vals[:, d1]).astype(np.uint8)
        packed[:, j] = lo | (hi << 4)
    return packed


def _quantize_tail_1bit(tail_vals: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """Quantize `(N, tail_dim)` float32 tail into `(N, tail_dim // 8)` packed uint8 + `(N,)` float16 scale."""
    scales = np.mean(np.abs(tail_vals), axis=1).astype(np.float16)
    bits = (tail_vals >= 0.0).astype(np.uint8)
    packed = np.packbits(bits, axis=1, bitorder="little")
    return packed, scales


def _eval_lut_block(lut: np.ndarray, codes: np.ndarray) -> np.ndarray:
    """Evaluate a `(B_bytes, 256)` Byte-LUT over `(N_rows, B_bytes)` uint8 codes -> `(N_rows,)` float32."""
    n_rows, n_bytes = codes.shape
    out = np.zeros(n_rows, dtype=np.float32)
    # Unrolled 4-at-a-time loop avoids allocating a temporary (N_rows, n_bytes) float32 matrix
    j = 0
    limit = n_bytes - (n_bytes % 4)
    while j < limit:
        out += lut[j, codes[:, j]]
        out += lut[j + 1, codes[:, j + 1]]
        out += lut[j + 2, codes[:, j + 2]]
        out += lut[j + 3, codes[:, j + 3]]
        j += 4
    while j < n_bytes:
        out += lut[j, codes[:, j]]
        j += 1
    return out


class IncrementalPDXIndex:
    """Incremental PDX-LM4 vector index with Mean-Only ABTT, PCA rotation, Byte-LUT scoring & Stage-3 rerank."""

    def __init__(
        self,
        dim: int = 384,
        head_dim: int = 64,
        block_size: int = _BLOCK_ROWS,
    ) -> None:
        if head_dim <= 0 or head_dim >= dim or (head_dim % 2) != 0:
            raise ValueError("head_dim must be an even integer in (0, dim).")
        tail_dim = dim - head_dim
        if (tail_dim % 8) != 0:
            raise ValueError("dim - head_dim must be divisible by 8.")

        self.dim = int(dim)
        self.head_dim = int(head_dim)
        self.tail_dim = int(tail_dim)
        self.head_bytes = self.head_dim // 2
        self.tail_bytes = self.tail_dim // 8
        self.block_size = int(max(256, block_size))

        # Fitted transform parameters
        self.abtt_mean: Optional[np.ndarray] = None  # (dim,) float32
        self.rot: Optional[np.ndarray] = None        # (dim, dim) float32
        self.lm4_centroids: Optional[np.ndarray] = None  # (head_dim, 16) float32

        # Quantized storage (dynamically grown)
        self._cap: int = 0
        self._n: int = 0
        self._head_codes = np.zeros((0, self.head_bytes), dtype=np.uint8)
        self._tail_codes = np.zeros((0, self.tail_bytes), dtype=np.uint8)
        self._tail_scales = np.zeros(0, dtype=np.float16)
        self._chunk_ids = np.zeros(0, dtype=np.int64)
        self._chat_idx = np.zeros(0, dtype=np.int32)
        self._ws_idx = np.zeros(0, dtype=np.uint16)
        self._active_mask = np.zeros(0, dtype=np.bool_)

        # String interning tables
        self._chat_id_table: List[str] = []
        self._chat_id_to_idx: Dict[str, int] = {}
        self._ws_table: List[str] = ["default"]
        self._ws_to_idx: Dict[str, int] = {"default": 0}

        # O(1) chunk_id -> row index
        self._id_to_row: Dict[int, int] = {}

        # Lifecycle & sidecar tracking metadata
        self.n_fitted: int = 0
        self.n_inserted_since_fit: int = 0
        self.n_deleted: int = 0
        self.db_rev: int = 0
        self.max_chunk_id: int = 0

    @property
    def is_fitted(self) -> bool:
        return self.abtt_mean is not None and self.rot is not None and self.lm4_centroids is not None

    @property
    def size(self) -> int:
        return self._n

    @property
    def active_count(self) -> int:
        return max(0, self._n - self.n_deleted)

    @property
    def bytes_per_vector(self) -> int:
        return self.head_bytes + self.tail_bytes + 2  # 32 + 40 + 2 = 74 bytes

    @property
    def memory_bytes(self) -> int:
        n = self._n
        return int(
            self._head_codes[:n].nbytes
            + self._tail_codes[:n].nbytes
            + self._tail_scales[:n].nbytes
            + self._chunk_ids[:n].nbytes
            + self._chat_idx[:n].nbytes
            + self._ws_idx[:n].nbytes
            + self._active_mask[:n].nbytes
        )

    def _intern_chat_id(self, cid: str) -> int:
        s = str(cid)
        idx = self._chat_id_to_idx.get(s)
        if idx is None:
            idx = len(self._chat_id_table)
            self._chat_id_table.append(s)
            self._chat_id_to_idx[s] = idx
        return idx

    def _intern_workspace(self, ws: Optional[str]) -> int:
        s = str(ws) if ws else "default"
        idx = self._ws_to_idx.get(s)
        if idx is None:
            idx = len(self._ws_table)
            self._ws_table.append(s)
            self._ws_to_idx[s] = idx
        return idx

    def _ensure_capacity(self, needed: int) -> None:
        if needed <= self._cap:
            return
        new_cap = max(needed, self._cap * 2 if self._cap > 0 else 1024)
        new_head = np.empty((new_cap, self.head_bytes), dtype=np.uint8)
        new_tail = np.empty((new_cap, self.tail_bytes), dtype=np.uint8)
        new_scales = np.empty(new_cap, dtype=np.float16)
        new_cids = np.empty(new_cap, dtype=np.int64)
        new_chats = np.empty(new_cap, dtype=np.int32)
        new_ws = np.empty(new_cap, dtype=np.uint16)
        new_active = np.zeros(new_cap, dtype=np.bool_)

        if self._n > 0:
            n = self._n
            new_head[:n] = self._head_codes[:n]
            new_tail[:n] = self._tail_codes[:n]
            new_scales[:n] = self._tail_scales[:n]
            new_cids[:n] = self._chunk_ids[:n]
            new_chats[:n] = self._chat_idx[:n]
            new_ws[:n] = self._ws_idx[:n]
            new_active[:n] = self._active_mask[:n]

        self._head_codes = new_head
        self._tail_codes = new_tail
        self._tail_scales = new_scales
        self._chunk_ids = new_cids
        self._chat_idx = new_chats
        self._ws_idx = new_ws
        self._active_mask = new_active
        self._cap = new_cap

    def fit(
        self,
        vecs_f32: np.ndarray,
        chunk_ids: Sequence[int],
        chat_ids: Sequence[str],
        workspaces: Optional[Sequence[Optional[str]]] = None,
        *,
        db_rev: int = 0,
        pca_sample_size: int = 20000,
        lm4_sample_size: int = 50000,
        seed: int = 20261211,
    ) -> "IncrementalPDXIndex":
        """Fit Mean-Only ABTT + PCA rotation + 4-bit Lloyd-Max centroids and index all vectors."""
        vecs = np.asarray(vecs_f32, dtype=np.float32)
        if vecs.ndim != 2 or vecs.shape[1] != self.dim:
            raise ValueError(f"Expected vecs_f32 of shape (N, {self.dim}), got {vecs.shape}")
        n = vecs.shape[0]
        if len(chunk_ids) != n or len(chat_ids) != n:
            raise ValueError("chunk_ids and chat_ids must match vecs_f32 row count.")
        if workspaces is not None and len(workspaces) != n:
            raise ValueError("workspaces length must match vecs_f32 row count.")

        # Reset storage
        self._n = 0
        self._cap = 0
        self._chat_id_table = []
        self._chat_id_to_idx = {}
        self._ws_table = ["default"]
        self._ws_to_idx = {"default": 0}
        self._id_to_row = {}
        self.n_deleted = 0
        self.n_inserted_since_fit = 0
        self.db_rev = int(db_rev)
        self.max_chunk_id = 0

        if n == 0:
            self._head_codes = np.zeros((0, self.head_bytes), dtype=np.uint8)
            self._tail_codes = np.zeros((0, self.tail_bytes), dtype=np.uint8)
            self._tail_scales = np.zeros(0, dtype=np.float16)
            self._chunk_ids = np.zeros(0, dtype=np.int64)
            self._chat_idx = np.zeros(0, dtype=np.int32)
            self._ws_idx = np.zeros(0, dtype=np.uint16)
            self._active_mask = np.zeros(0, dtype=np.bool_)
            self.abtt_mean = np.zeros(self.dim, dtype=np.float32)
            self.rot = np.eye(self.dim, dtype=np.float32)
            self.lm4_centroids = np.tile(_GAUSS_LM4_16[None, :] * np.float32(0.05), (self.head_dim, 1))
            self.n_fitted = 0
            return self

        # 1. Mean-Only ABTT unit centering (ignore any non-finite rows)
        finite_rows = np.all(np.isfinite(vecs), axis=1)
        n_finite = int(np.count_nonzero(finite_rows))
        if n_finite >= 4:
            self.abtt_mean = np.mean(vecs[finite_rows], axis=0).astype(np.float32)
        else:
            self.abtt_mean = np.zeros(self.dim, dtype=np.float32)

        safe_vecs = vecs if n_finite == n else np.where(finite_rows[:, None], vecs, self.abtt_mean)
        centered = safe_vecs - self.abtt_mean
        v_abtt = _l2_normalize_rows(centered).astype(np.float32, copy=False)

        # 2. Orthogonal PCA rotation (columns ordered by descending variance)
        rng = np.random.default_rng(seed)
        if n >= 2:
            if n > pca_sample_size:
                s_idx = rng.choice(n, size=pca_sample_size, replace=False)
                sample = v_abtt[s_idx]
            else:
                sample = v_abtt
            cov = (sample.T @ sample) / float(max(1, len(sample)))
            eigvals, eigvecs = np.linalg.eigh(cov.astype(np.float64))
            order = np.argsort(eigvals)[::-1]
            self.rot = eigvecs[:, order].astype(np.float32)
        else:
            self.rot = np.eye(self.dim, dtype=np.float32)

        # 3. Rotate and fit 4-bit Lloyd-Max centroids on head dimensions
        v_rot = v_abtt @ self.rot
        if n > lm4_sample_size:
            lm_idx = rng.choice(n, size=lm4_sample_size, replace=False)
            head_sample = v_rot[lm_idx, : self.head_dim]
        else:
            head_sample = v_rot[:, : self.head_dim]
        self.lm4_centroids = _fit_lm4_centroids(head_sample, n_iters=3)

        # 4. Quantize & populate storage
        self._ensure_capacity(n)
        self._store_rotated_batch(v_rot, chunk_ids, chat_ids, workspaces)
        self.n_fitted = n
        self.n_inserted_since_fit = 0
        return self

    def _store_rotated_batch(
        self,
        v_rot: np.ndarray,
        chunk_ids: Sequence[int],
        chat_ids: Sequence[str],
        workspaces: Optional[Sequence[Optional[str]]],
    ) -> None:
        m = v_rot.shape[0]
        if m == 0:
            return
        head_packed = _quantize_head_lm4(v_rot[:, : self.head_dim], self.lm4_centroids)
        tail_packed, tail_scales = _quantize_tail_1bit(v_rot[:, self.head_dim :])

        start = self._n
        end = start + m
        self._ensure_capacity(end)

        self._head_codes[start:end] = head_packed
        self._tail_codes[start:end] = tail_packed
        self._tail_scales[start:end] = tail_scales

        cids_arr = np.asarray(chunk_ids, dtype=np.int64).reshape(-1)
        self._chunk_ids[start:end] = cids_arr
        self._active_mask[start:end] = True

        for i in range(m):
            row = start + i
            cid_int = int(cids_arr[i])
            prev_row = self._id_to_row.get(cid_int)
            if prev_row is not None and self._active_mask[prev_row]:
                self._active_mask[prev_row] = False
                self.n_deleted += 1
            self._id_to_row[cid_int] = row
            if cid_int > self.max_chunk_id:
                self.max_chunk_id = cid_int
            self._chat_idx[row] = self._intern_chat_id(chat_ids[i])
            self._ws_idx[row] = self._intern_workspace(workspaces[i] if workspaces is not None else None)

        self._n = end

    def add_batch(
        self,
        vecs_f32: np.ndarray,
        chunk_ids: Sequence[int],
        chat_ids: Sequence[str],
        workspaces: Optional[Sequence[Optional[str]]] = None,
        *,
        db_rev: Optional[int] = None,
    ) -> int:
        """Incrementally project and append a batch of vectors through frozen ABTT + PCA."""
        vecs = np.asarray(vecs_f32, dtype=np.float32)
        if vecs.ndim == 1:
            vecs = vecs.reshape(1, -1)
        m = vecs.shape[0]
        if m == 0:
            return 0
        if vecs.shape[1] != self.dim:
            raise ValueError(f"Expected vecs_f32 of shape (M, {self.dim}), got {vecs.shape}")
        if len(chunk_ids) != m or len(chat_ids) != m:
            raise ValueError("chunk_ids and chat_ids must match vecs_f32 row count.")
        if workspaces is not None and len(workspaces) != m:
            raise ValueError("workspaces length must match vecs_f32 row count.")

        if not self.is_fitted or self.n_fitted == 0:
            self.fit(
                vecs,
                chunk_ids,
                chat_ids,
                workspaces=workspaces,
                db_rev=self.db_rev if db_rev is None else int(db_rev),
            )
            return m

        if not np.all(np.isfinite(vecs)):
            finite_rows = np.all(np.isfinite(vecs), axis=1)
            vecs = np.where(finite_rows[:, None], vecs, self.abtt_mean)
        centered = vecs - self.abtt_mean
        v_abtt = _l2_normalize_rows(centered).astype(np.float32, copy=False)
        v_rot = v_abtt @ self.rot
        self._store_rotated_batch(v_rot, chunk_ids, chat_ids, workspaces)
        self.n_inserted_since_fit += m
        if db_rev is not None:
            self.db_rev = int(db_rev)
        return m

    def delete_ids(self, chunk_ids: Iterable[int]) -> int:
        """O(1) tombstone deletion for chunk IDs."""
        removed = 0
        for cid in chunk_ids:
            row = self._id_to_row.pop(int(cid), None)
            if row is not None and self._active_mask[row]:
                self._active_mask[row] = False
                self.n_deleted += 1
                removed += 1
        return removed

    def needs_refit(self) -> bool:
        """Return True when drift or tombstones exceed refit thresholds."""
        if not self.is_fitted:
            return True
        if self.n_inserted_since_fit > max(15000, int(0.25 * self.n_fitted)):
            return True
        if self._n > 0 and (self.n_deleted / float(self._n)) > 0.15:
            return True
        return False

    def _build_luts(self, q_rot: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
        q_head = q_rot[: self.head_dim]
        q_tail = q_rot[self.head_dim :]

        # Head LUT: (32, 256) where byte v = (hi << 4) | lo
        lo_vals = q_head[0::2, None] * self.lm4_centroids[0::2, :]  # (32, 16)
        hi_vals = q_head[1::2, None] * self.lm4_centroids[1::2, :]  # (32, 16)
        head_lut = (hi_vals[:, :, None] + lo_vals[:, None, :]).reshape(self.head_bytes, 256).astype(np.float32)

        # Tail LUT: (40, 256) where bit k of byte v is sign of tail dim 8*j + k
        tail_lut = (q_tail.reshape(self.tail_bytes, 8) @ _BYTE_SIGNS.T).astype(np.float32)
        return head_lut, tail_lut

    def _fetch_rerank_blobs(
        self,
        cand_ids: Sequence[int],
        con: Any = None,
        rerank_loader: Optional[Callable[[Sequence[int]], Any]] = None,
    ) -> Dict[int, Any]:
        if not cand_ids:
            return {}
        if rerank_loader is not None:
            loaded = rerank_loader(cand_ids)
            if isinstance(loaded, dict):
                return {int(k): v for k, v in loaded.items()}
            return {int(k): v for k, v in loaded}
        if con is None:
            return {}
        out: Dict[int, Any] = {}
        ids_list = [int(x) for x in cand_ids]
        batch = 900
        has_ce = False
        try:
            has_ce = con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chunk_embeddings'").fetchone() is not None
        except Exception:
            has_ce = False
        for i in range(0, len(ids_list), batch):
            sl = ids_list[i : i + batch]
            ph = ",".join("?" for _ in sl)
            try:
                if has_ce:
                    rows = con.execute(
                        f"SELECT c.id, COALESCE(ce.emb, c.emb) FROM chunks c LEFT JOIN chunk_embeddings ce ON ce.chunk_id = c.id WHERE c.id IN ({ph})",
                        tuple(sl),
                    ).fetchall()
                else:
                    rows = con.execute(f"SELECT id, emb FROM chunks WHERE id IN ({ph})", tuple(sl)).fetchall()
                for rid, emb in rows:
                    if emb is not None:
                        out[int(rid)] = emb
            except Exception:
                break
        return out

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
        """Execute Stage-1 (head LUT) + Stage-2 (tail LUT) + optional Stage-3 exact rerank.

        Returns `(chunk_ids, chat_ids, scores, bg_sample_scores)`.
        """
        empty_i64 = np.zeros(0, dtype=np.int64)
        empty_f32 = np.zeros(0, dtype=np.float32)
        empty_bg = np.zeros(0, dtype=np.float64)

        if not self.is_fitted or self._n == 0 or top_k <= 0:
            return empty_i64, [], empty_f32, empty_bg

        q_arr = np.asarray(q_raw_vec, dtype=np.float32).reshape(-1)
        if q_arr.size != self.dim or not np.all(np.isfinite(q_arr)) or float(np.linalg.norm(q_arr)) < 1e-8:
            return empty_i64, [], empty_f32, empty_bg

        q_abtt = _l2_normalize_vec(q_arr - self.abtt_mean)
        if float(np.linalg.norm(q_abtt)) < 1e-8:
            return empty_i64, [], empty_f32, empty_bg

        q_rot = (q_abtt @ self.rot).astype(np.float32, copy=False)
        head_lut, tail_lut = self._build_luts(q_rot)

        target_ws_id: Optional[int] = None
        if workspace is not None:
            target_ws_id = self._ws_to_idx.get(str(workspace))
            if target_ws_id is None:
                return empty_i64, [], empty_f32, empty_bg

        n = self._n
        do_rerank = (con is not None or rerank_loader is not None) and rerank_k > 0
        stage2_k = max(int(top_k), int(rerank_k) if do_rerank else int(top_k))
        kf = float(np.clip(keep_frac, 0.01, 1.0))

        cand_rows_parts: List[np.ndarray] = []
        cand_scores_parts: List[np.ndarray] = []

        # Track strided background sample rows (256-vector uniform stride over active corpus)
        bg_scores = empty_bg
        if return_bg_sample:
            if target_ws_id is None and self.n_deleted == 0:
                if n > 0:
                    if n <= 256:
                        bg_rows = np.arange(n, dtype=np.int64)
                    else:
                        stride = max(1, n // 256)
                        bg_rows = np.arange(0, n, stride, dtype=np.int64)[:256]
                else:
                    return empty_i64, [], empty_f32, empty_bg
                bg_h = _eval_lut_block(head_lut, self._head_codes[bg_rows])
                bg_t = _eval_lut_block(tail_lut, self._tail_codes[bg_rows]) * self._tail_scales[bg_rows].astype(np.float32)
                bg_scores = (bg_h + bg_t).astype(np.float64)
            else:
                if target_ws_id is not None:
                    valid_all = np.flatnonzero(self._active_mask[:n] & (self._ws_idx[:n] == target_ws_id))
                else:
                    valid_all = np.flatnonzero(self._active_mask[:n])
                if valid_all.size > 0:
                    if valid_all.size <= 256:
                        bg_rows = valid_all
                    else:
                        stride = max(1, valid_all.size // 256)
                        bg_rows = valid_all[::stride][:256]
                    bg_h = _eval_lut_block(head_lut, self._head_codes[bg_rows])
                    bg_t = _eval_lut_block(tail_lut, self._tail_codes[bg_rows]) * self._tail_scales[bg_rows].astype(np.float32)
                    bg_scores = (bg_h + bg_t).astype(np.float64)
                else:
                    return empty_i64, [], empty_f32, empty_bg

        # Stage-1 + Stage-2 in 8,192-row cache blocks
        block = self.block_size
        n_blocks = (n + block - 1) // block
        per_block_min_keep = max(stage2_k // max(1, n_blocks) + 32, min(stage2_k, 256))

        for s in range(0, n, block):
            e = min(n, s + block)
            if target_ws_id is not None:
                mask = self._active_mask[s:e] & (self._ws_idx[s:e] == target_ws_id)
            else:
                mask = self._active_mask[s:e]

            if not np.any(mask):
                continue

            if np.all(mask):
                rel_idx = np.arange(e - s, dtype=np.int32)
                h_scores = _eval_lut_block(head_lut, self._head_codes[s:e])
            else:
                rel_idx = np.flatnonzero(mask).astype(np.int32)
                h_scores = _eval_lut_block(head_lut, self._head_codes[s + rel_idx])

            m_blk = rel_idx.size
            keep_n = m_blk if (kf >= 0.999 or m_blk <= per_block_min_keep) else max(per_block_min_keep, int(m_blk * kf))
            if keep_n < m_blk:
                top_local = np.argpartition(h_scores, -keep_n)[-keep_n:]
                kept_rows = s + rel_idx[top_local]
                kept_h = h_scores[top_local]
            else:
                kept_rows = s + rel_idx
                kept_h = h_scores

            t_scores = _eval_lut_block(tail_lut, self._tail_codes[kept_rows]) * self._tail_scales[kept_rows].astype(np.float32)
            tot_scores = kept_h + t_scores

            # Keep at most stage2_k per block to bound memory across large corpora
            if tot_scores.size > stage2_k:
                top_b = np.argpartition(tot_scores, -stage2_k)[-stage2_k:]
                cand_rows_parts.append(kept_rows[top_b])
                cand_scores_parts.append(tot_scores[top_b])
            else:
                cand_rows_parts.append(kept_rows)
                cand_scores_parts.append(tot_scores)

        if not cand_rows_parts:
            return empty_i64, [], empty_f32, bg_scores

        cand_rows = np.concatenate(cand_rows_parts)
        cand_scores = np.concatenate(cand_scores_parts)

        if cand_scores.size > stage2_k:
            top_idx = np.argpartition(cand_scores, -stage2_k)[-stage2_k:]
            cand_rows = cand_rows[top_idx]
            cand_scores = cand_scores[top_idx]

        # Sort descending before optional Stage-3 rerank
        order = np.argsort(-cand_scores)
        cand_rows = cand_rows[order]
        cand_scores = cand_scores[order]

        # Stage-3 exact on-disk rerank
        if do_rerank and cand_rows.size > 0:
            rr_n = min(cand_rows.size, max(int(rerank_k), int(top_k)))
            rr_rows = cand_rows[:rr_n]
            rr_cids = self._chunk_ids[rr_rows]
            blob_map = self._fetch_rerank_blobs(rr_cids.tolist(), con=con, rerank_loader=rerank_loader)
            if blob_map:
                dec_vecs: List[np.ndarray] = []
                dec_pos: List[int] = []
                for pos_i, cid_val in enumerate(rr_cids.tolist()):
                    raw_blob = blob_map.get(int(cid_val))
                    if raw_blob is None:
                        continue
                    v = decode_emb_blob(raw_blob, dim=self.dim)
                    if v is not None and np.all(np.isfinite(v)):
                        dec_vecs.append(v)
                        dec_pos.append(pos_i)
                if dec_vecs:
                    dec_pos_arr = np.asarray(dec_pos, dtype=np.int32)
                    mat = np.vstack(dec_vecs).astype(np.float32, copy=False)
                    mat_c = mat - self.abtt_mean
                    mat_u = _l2_normalize_rows(mat_c)
                    dots = mat_u @ q_abtt
                    exact_order = np.argsort(-dots)
                    verified_rows = rr_rows[dec_pos_arr[exact_order]]
                    verified_scores = dots[exact_order]
                    dec_set = set(dec_pos)
                    fallback_pos = np.asarray([i for i in range(rr_n) if i not in dec_set], dtype=np.int32)
                    if fallback_pos.size > 0:
                        cand_rows = np.concatenate([verified_rows, rr_rows[fallback_pos]])
                        cand_scores = np.concatenate([verified_scores, cand_scores[:rr_n][fallback_pos]])
                    else:
                        cand_rows = verified_rows
                        cand_scores = verified_scores

        final_k = min(int(top_k), cand_rows.size)
        final_rows = cand_rows[:final_k]
        final_cids = self._chunk_ids[final_rows].copy()
        final_chats = [self._chat_id_table[int(self._chat_idx[r])] for r in final_rows]
        final_scores = cand_scores[:final_k].astype(np.float32, copy=True)
        return final_cids, final_chats, final_scores, bg_scores

    def save(self, path: Union[str, os.PathLike]) -> Path:
        """Persist index to a fast versioned `PDX2` binary sidecar file."""
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        n = self._n
        meta = {
            "version": 2,
            "dim": self.dim,
            "head_dim": self.head_dim,
            "tail_dim": self.tail_dim,
            "block_size": self.block_size,
            "n": n,
            "n_fitted": self.n_fitted,
            "n_inserted_since_fit": self.n_inserted_since_fit,
            "n_deleted": self.n_deleted,
            "db_rev": self.db_rev,
            "max_chunk_id": self.max_chunk_id,
            "chunk_count": self.active_count,
            "is_fitted": self.is_fitted,
            "chat_id_table": self._chat_id_table,
            "ws_table": self._ws_table,
        }
        meta_bytes = json.dumps(meta, separators=(",", ":")).encode("utf-8")

        tmp_path = target.parent / f".{target.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
        try:
            with open(tmp_path, "wb") as f:
                f.write(_PDX2_MAGIC)
                f.write(struct.pack("<I", len(meta_bytes)))
                f.write(meta_bytes)
                if self.is_fitted:
                    f.write(np.ascontiguousarray(self.abtt_mean, dtype="<f4").tobytes())
                    f.write(np.ascontiguousarray(self.rot, dtype="<f4").tobytes())
                    f.write(np.ascontiguousarray(self.lm4_centroids, dtype="<f4").tobytes())
                if n > 0:
                    f.write(np.ascontiguousarray(self._head_codes[:n], dtype=np.uint8).tobytes())
                    f.write(np.ascontiguousarray(self._tail_codes[:n], dtype=np.uint8).tobytes())
                    f.write(np.ascontiguousarray(self._tail_scales[:n], dtype="<f2").tobytes())
                    f.write(np.ascontiguousarray(self._chunk_ids[:n], dtype="<i8").tobytes())
                    f.write(np.ascontiguousarray(self._chat_idx[:n], dtype="<i4").tobytes())
                    f.write(np.ascontiguousarray(self._ws_idx[:n], dtype="<u2").tobytes())
                    f.write(np.ascontiguousarray(self._active_mask[:n], dtype=np.bool_).tobytes())
                f.flush()
            last_err: Optional[Exception] = None
            for attempt in range(5):
                try:
                    os.replace(tmp_path, target)
                    last_err = None
                    break
                except PermissionError as exc:
                    last_err = exc
                    time.sleep(0.05 * (attempt + 1))
            if last_err is not None:
                raise last_err
        except Exception:
            try:
                if tmp_path.exists():
                    tmp_path.unlink()
            except OSError:
                pass
            raise
        return target

    @classmethod
    def load(cls, path: Union[str, os.PathLike]) -> "IncrementalPDXIndex":
        """Load a `PDX2` binary sidecar file in milliseconds."""
        p = Path(path)
        data = p.read_bytes()
        if len(data) < 8 or data[:4] != _PDX2_MAGIC:
            raise ValueError(f"Invalid PDX2 sidecar file: {p}")
        meta_len = struct.unpack_from("<I", data, 4)[0]
        off = 8
        if off + meta_len > len(data):
            raise ValueError(f"Truncated PDX2 metadata header: {p}")
        try:
            meta = json.loads(data[off : off + meta_len].decode("utf-8"))
        except Exception as exc:
            raise ValueError(f"Corrupted PDX2 metadata JSON in {p}: {exc}") from exc
        if not isinstance(meta, dict):
            raise ValueError(f"Invalid PDX2 metadata object in {p}")
        if meta.get("version") != 2:
            raise ValueError(f"Unsupported PDX2 version {meta.get('version')!r} in {p}")
        if "dim" not in meta or "head_dim" not in meta:
            raise ValueError(f"Missing required PDX2 dimension metadata in {p}")
        off += meta_len

        try:
            idx = cls(
                dim=int(meta["dim"]),
                head_dim=int(meta["head_dim"]),
                block_size=int(meta.get("block_size", _BLOCK_ROWS)),
            )
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Invalid PDX2 dimensions in {p}: {exc}") from exc
        idx.n_fitted = int(meta.get("n_fitted", 0))
        idx.n_inserted_since_fit = int(meta.get("n_inserted_since_fit", 0))
        idx.n_deleted = int(meta.get("n_deleted", 0))
        idx.db_rev = int(meta.get("db_rev", 0))
        idx.max_chunk_id = int(meta.get("max_chunk_id", 0))

        idx._chat_id_table = list(meta.get("chat_id_table", []))
        idx._chat_id_to_idx = {s: i for i, s in enumerate(idx._chat_id_table)}
        idx._ws_table = list(meta.get("ws_table", ["default"]))
        idx._ws_to_idx = {s: i for i, s in enumerate(idx._ws_table)}

        n_check = int(meta.get("n", 0))
        if n_check < 0:
            raise ValueError(f"Invalid negative row count in PDX2 sidecar: {p}")
        if n_check > 0 and not meta.get("is_fitted", False):
            raise ValueError(f"Corrupted PDX2 sidecar (rows present without fitted params): {p}")
        expected_bytes = off
        if meta.get("is_fitted", False):
            expected_bytes += (idx.dim + idx.dim * idx.dim + idx.head_dim * 16) * 4
        if n_check > 0:
            expected_bytes += n_check * (idx.head_bytes + idx.tail_bytes + 2 + 8 + 4 + 2 + 1)
        if expected_bytes > len(data):
            raise ValueError(f"Truncated PDX2 sidecar payload: expected {expected_bytes} bytes, got {len(data)}")

        if meta.get("is_fitted", False):
            sz_mean = idx.dim * 4
            idx.abtt_mean = np.frombuffer(data, dtype="<f4", count=idx.dim, offset=off).copy()
            off += sz_mean

            sz_rot = idx.dim * idx.dim * 4
            idx.rot = np.frombuffer(data, dtype="<f4", count=idx.dim * idx.dim, offset=off).reshape(idx.dim, idx.dim).copy()
            off += sz_rot

            sz_lm4 = idx.head_dim * 16 * 4
            idx.lm4_centroids = np.frombuffer(data, dtype="<f4", count=idx.head_dim * 16, offset=off).reshape(idx.head_dim, 16).copy()
            off += sz_lm4
            if not (
                np.all(np.isfinite(idx.abtt_mean))
                and np.all(np.isfinite(idx.rot))
                and np.all(np.isfinite(idx.lm4_centroids))
            ):
                raise ValueError(f"Non-finite transform parameters in PDX2 sidecar: {p}")

        n = int(meta.get("n", 0))
        if n > 0:
            idx._cap = n
            idx._n = n

            sz = n * idx.head_bytes
            idx._head_codes = np.frombuffer(data, dtype=np.uint8, count=sz, offset=off).reshape(n, idx.head_bytes).copy()
            off += sz

            sz = n * idx.tail_bytes
            idx._tail_codes = np.frombuffer(data, dtype=np.uint8, count=sz, offset=off).reshape(n, idx.tail_bytes).copy()
            off += sz

            idx._tail_scales = np.frombuffer(data, dtype="<f2", count=n, offset=off).copy()
            off += n * 2

            idx._chunk_ids = np.frombuffer(data, dtype="<i8", count=n, offset=off).copy()
            off += n * 8

            idx._chat_idx = np.frombuffer(data, dtype="<i4", count=n, offset=off).copy()
            off += n * 4

            idx._ws_idx = np.frombuffer(data, dtype="<u2", count=n, offset=off).copy()
            off += n * 2

            idx._active_mask = np.frombuffer(data, dtype=np.bool_, count=n, offset=off).copy()
            off += n

            if idx._chat_idx.size and (
                int(np.min(idx._chat_idx)) < 0 or int(np.max(idx._chat_idx)) >= len(idx._chat_id_table)
            ):
                raise ValueError(f"Out-of-bounds chat_idx in PDX2 sidecar: {p}")
            if idx._ws_idx.size and int(np.max(idx._ws_idx)) >= len(idx._ws_table):
                raise ValueError(f"Out-of-bounds ws_idx in PDX2 sidecar: {p}")
            active_rows = np.flatnonzero(idx._active_mask)
            active_cids = idx._chunk_ids[active_rows]
            idx._id_to_row = {int(c): int(r) for c, r in zip(active_cids.tolist(), active_rows.tolist())}

        return idx


def _spherical_kmeans(vecs_u: np.ndarray, k: int, n_iters: int = 8, rng: Optional[np.random.Generator] = None) -> np.ndarray:
    """Fast spherical k-means returning `(k, dim)` unit float32 centroids."""
    n, dim = vecs_u.shape
    if rng is None:
        rng = np.random.default_rng(42)
    if n == 0:
        return np.zeros((k, dim), dtype=np.float32)
    if n <= k:
        centroids = np.zeros((k, dim), dtype=np.float32)
        centroids[:n] = vecs_u
        if n < k:
            for j in range(n, k):
                centroids[j] = vecs_u[j % n]
        return _l2_normalize_rows(centroids).astype(np.float32)

    # K-means++ style deterministic seeding (cosine distance)
    init_idx = np.empty(k, dtype=np.int64)
    init_idx[0] = int(rng.integers(0, n))
    max_sim = vecs_u @ vecs_u[init_idx[0]]
    for c in range(1, k):
        # Pick farthest point (lowest max similarity)
        next_i = int(np.argmin(max_sim))
        init_idx[c] = next_i
        sim_c = vecs_u @ vecs_u[next_i]
        max_sim = np.maximum(max_sim, sim_c)

    centroids = vecs_u[init_idx].copy()
    for _ in range(n_iters):
        sims = vecs_u @ centroids.T  # (n, k)
        labels = np.argmax(sims, axis=1)
        new_c = np.zeros_like(centroids)
        for c in range(k):
            mask = labels == c
            if np.any(mask):
                s = vecs_u[mask].sum(axis=0)
                norm = float(np.linalg.norm(s))
                new_c[c] = (s / norm) if norm > 1e-12 else centroids[c]
            else:
                new_c[c] = centroids[c]
        centroids = new_c
    return centroids.astype(np.float32, copy=False)


class CoarseChunkTree49:
    """2-level 7x7 (49-cell) spherical k-means coarse router over int8 chunk vectors."""

    L1_K = 7
    L2_K = 7
    N_CELLS = 49

    def __init__(self, dim: int = 384) -> None:
        self.dim = int(dim)
        self.l1_centroids: Optional[np.ndarray] = None  # (7, dim) float32
        self.l2_centroids: Optional[np.ndarray] = None  # (7, 7, dim) float32
        self.abtt_mean: Optional[np.ndarray] = None

        # Per-cell storage for O(1) incremental appends and cache-local probing
        self._cell_mat_i8: List[np.ndarray] = [np.zeros((0, self.dim), dtype=np.int8) for _ in range(self.N_CELLS)]
        self._cell_scales: List[np.ndarray] = [np.zeros(0, dtype=np.float32) for _ in range(self.N_CELLS)]
        self._cell_cids: List[np.ndarray] = [np.zeros(0, dtype=np.int64) for _ in range(self.N_CELLS)]
        self._cell_chat_idx: List[np.ndarray] = [np.zeros(0, dtype=np.int32) for _ in range(self.N_CELLS)]

        self._chat_id_table: List[str] = []
        self._chat_id_to_idx: Dict[str, int] = {}
        self._n: int = 0

    @property
    def is_fitted(self) -> bool:
        return self.l1_centroids is not None and self.l2_centroids is not None

    @property
    def size(self) -> int:
        return self._n

    def _intern_chat_id(self, cid: str) -> int:
        s = str(cid)
        idx = self._chat_id_to_idx.get(s)
        if idx is None:
            idx = len(self._chat_id_table)
            self._chat_id_table.append(s)
            self._chat_id_to_idx[s] = idx
        return idx

    def _normalize_scales(self, scales: Optional[Union[np.ndarray, float]], n: int) -> np.ndarray:
        if scales is None:
            return np.full(n, np.float32(1.0 / 127.0), dtype=np.float32)
        if np.ndim(scales) == 0:
            return np.full(n, np.float32(scales), dtype=np.float32)
        arr = np.asarray(scales, dtype=np.float32).reshape(-1)
        if arr.size != n:
            raise ValueError(f"Expected scales of length {n}, got {arr.size}")
        if arr.size and not np.all(np.isfinite(arr)):
            arr = np.where(np.isfinite(arr), arr, np.float32(0.0))
        return arr

    def _route_unit_vecs(self, vecs_u: np.ndarray) -> np.ndarray:
        """Assign unit vectors `(M, dim)` to leaf cell IDs in `0..48` via 2-level 7x7 tree."""
        l1_sims = vecs_u @ self.l1_centroids.T  # (M, 7)
        l1_ids = np.argmax(l1_sims, axis=1)
        cell_ids = np.empty(vecs_u.shape[0], dtype=np.int32)
        for c1 in range(self.L1_K):
            mask = l1_ids == c1
            if not np.any(mask):
                continue
            l2_sims = vecs_u[mask] @ self.l2_centroids[c1].T  # (m_c1, 7)
            l2_ids = np.argmax(l2_sims, axis=1)
            cell_ids[mask] = c1 * self.L2_K + l2_ids
        return cell_ids

    def fit(
        self,
        mat_i8: np.ndarray,
        scales: Optional[Union[np.ndarray, float]],
        chunk_ids: Sequence[int],
        chat_ids: Sequence[str],
        *,
        abtt_mean: Optional[np.ndarray] = None,
        n_iters: int = 8,
        sample_size: int = 25000,
        seed: int = 20261211,
    ) -> "CoarseChunkTree49":
        """Fit 2-level 7x7 spherical k-means router over int8 chunk vectors."""
        mat = np.asarray(mat_i8, dtype=np.int8)
        if mat.ndim != 2 or mat.shape[1] != self.dim:
            raise ValueError(f"Expected mat_i8 of shape (N, {self.dim}), got {mat.shape}")
        n = mat.shape[0]
        if len(chunk_ids) != n or len(chat_ids) != n:
            raise ValueError("chunk_ids and chat_ids must match mat_i8 row count.")

        sc = self._normalize_scales(scales, n)
        self.abtt_mean = np.asarray(abtt_mean, dtype=np.float32).reshape(-1) if abtt_mean is not None else None
        self._chat_id_table = []
        self._chat_id_to_idx = {}
        self._cell_mat_i8 = [np.zeros((0, self.dim), dtype=np.int8) for _ in range(self.N_CELLS)]
        self._cell_scales = [np.zeros(0, dtype=np.float32) for _ in range(self.N_CELLS)]
        self._cell_cids = [np.zeros(0, dtype=np.int64) for _ in range(self.N_CELLS)]
        self._cell_chat_idx = [np.zeros(0, dtype=np.int32) for _ in range(self.N_CELLS)]
        self._n = 0

        if n == 0:
            self.l1_centroids = np.zeros((self.L1_K, self.dim), dtype=np.float32)
            self.l2_centroids = np.zeros((self.L1_K, self.L2_K, self.dim), dtype=np.float32)
            return self

        rng = np.random.default_rng(seed)
        if n > sample_size:
            s_idx = rng.choice(n, size=sample_size, replace=False)
            vecs_sample = _l2_normalize_rows(mat[s_idx].astype(np.float32) * sc[s_idx, None])
        else:
            vecs_sample = _l2_normalize_rows(mat.astype(np.float32) * sc[:, None])

        # Level 1: 7 centroids
        self.l1_centroids = _spherical_kmeans(vecs_sample, self.L1_K, n_iters=n_iters, rng=rng)
        l1_labels = np.argmax(vecs_sample @ self.l1_centroids.T, axis=1)

        # Level 2: 7 sub-centroids per Level-1 cluster
        self.l2_centroids = np.zeros((self.L1_K, self.L2_K, self.dim), dtype=np.float32)
        for c1 in range(self.L1_K):
            sub = vecs_sample[l1_labels == c1]
            if sub.shape[0] > 0:
                self.l2_centroids[c1] = _spherical_kmeans(sub, self.L2_K, n_iters=n_iters, rng=rng)
            else:
                self.l2_centroids[c1] = np.tile(self.l1_centroids[c1][None, :], (self.L2_K, 1))

        # Populate cells via add_batch
        self.add_batch(mat, sc, chunk_ids, chat_ids)
        return self

    def add_batch(
        self,
        mat_i8: np.ndarray,
        scales: Optional[Union[np.ndarray, float]],
        chunk_ids: Sequence[int],
        chat_ids: Sequence[str],
    ) -> int:
        """Route and append a batch of int8 chunk vectors into the 49 leaf cells."""
        mat = np.asarray(mat_i8, dtype=np.int8)
        if mat.ndim == 1:
            mat = mat.reshape(1, -1)
        m = mat.shape[0]
        if m == 0:
            return 0
        if mat.shape[1] != self.dim:
            raise ValueError(f"Expected mat_i8 of shape (M, {self.dim}), got {mat.shape}")
        if len(chunk_ids) != m or len(chat_ids) != m:
            raise ValueError("chunk_ids and chat_ids must match mat_i8 row count.")
        if not self.is_fitted or (self._n == 0 and not np.any(self.l1_centroids)):
            self.fit(mat, scales, chunk_ids, chat_ids)
            return m

        sc = self._normalize_scales(scales, m)
        cids_arr = np.asarray(chunk_ids, dtype=np.int64).reshape(-1)
        chat_idx_arr = np.fromiter((self._intern_chat_id(c) for c in chat_ids), dtype=np.int32, count=m)

        vecs_u = _l2_normalize_rows(mat.astype(np.float32) * sc[:, None])
        cell_ids = self._route_unit_vecs(vecs_u)

        for cell in range(self.N_CELLS):
            pos = np.flatnonzero(cell_ids == cell)
            if pos.size == 0:
                continue
            if self._cell_cids[cell].size == 0:
                self._cell_mat_i8[cell] = mat[pos].copy()
                self._cell_scales[cell] = sc[pos].copy()
                self._cell_cids[cell] = cids_arr[pos].copy()
                self._cell_chat_idx[cell] = chat_idx_arr[pos].copy()
            else:
                self._cell_mat_i8[cell] = np.vstack([self._cell_mat_i8[cell], mat[pos]])
                self._cell_scales[cell] = np.concatenate([self._cell_scales[cell], sc[pos]])
                self._cell_cids[cell] = np.concatenate([self._cell_cids[cell], cids_arr[pos]])
                self._cell_chat_idx[cell] = np.concatenate([self._cell_chat_idx[cell], chat_idx_arr[pos]])
        self._n += m
        return m

    def search(
        self,
        q_abtt: np.ndarray,
        top_k: int = 100,
        probe_cells: int = 6,
    ) -> Tuple[np.ndarray, List[str], np.ndarray, np.ndarray]:
        """Probe top `probe_cells` leaf cells of the 7x7 tree and score exact int8 dot products."""
        empty_i64 = np.zeros(0, dtype=np.int64)
        empty_f32 = np.zeros(0, dtype=np.float32)
        empty_bg = np.zeros(0, dtype=np.float64)

        if not self.is_fitted or self._n == 0 or top_k <= 0:
            return empty_i64, [], empty_f32, empty_bg

        q_u = _l2_normalize_vec(np.asarray(q_abtt, dtype=np.float32).reshape(-1))
        if q_u.size != self.dim or float(np.linalg.norm(q_u)) < 1e-8:
            return empty_i64, [], empty_f32, empty_bg

        # Rank all 49 leaf centroids (tiny 49x384 matvec)
        flat_c = self.l2_centroids.reshape(self.N_CELLS, self.dim)
        cell_sims = flat_c @ q_u
        non_empty = [c for c in range(self.N_CELLS) if self._cell_cids[c].size > 0]
        if not non_empty:
            return empty_i64, [], empty_f32, empty_bg

        non_empty.sort(key=lambda c: float(cell_sims[c]), reverse=True)
        n_probe = max(1, min(int(probe_cells), len(non_empty)))
        probed = non_empty[:n_probe]

        cand_cids_parts: List[np.ndarray] = []
        cand_chats_parts: List[np.ndarray] = []
        cand_scores_parts: List[np.ndarray] = []

        for c in probed:
            mat_c = self._cell_mat_i8[c]
            sc_c = self._cell_scales[c]
            m_c = mat_c.shape[0]
            if m_c <= 4096:
                dots = (mat_c.astype(np.float32) @ q_u) * sc_c
            else:
                dots = np.empty(m_c, dtype=np.float32)
                for s_blk in range(0, m_c, 4096):
                    e_blk = min(m_c, s_blk + 4096)
                    dots[s_blk:e_blk] = (mat_c[s_blk:e_blk].astype(np.float32) @ q_u) * sc_c[s_blk:e_blk]
            cand_cids_parts.append(self._cell_cids[c])
            cand_chats_parts.append(self._cell_chat_idx[c])
            cand_scores_parts.append(dots)

        # Build 256-vector strided background sample across all non-empty cells
        bg_parts: List[np.ndarray] = []
        per_cell_bg = max(1, (256 + len(non_empty) - 1) // len(non_empty))
        for c in non_empty:
            m_c = self._cell_cids[c].size
            stride = max(1, m_c // per_cell_bg)
            idx_c = np.arange(0, m_c, stride, dtype=np.int32)[:per_cell_bg]
            bg_parts.append((self._cell_mat_i8[c][idx_c].astype(np.float32) @ q_u) * self._cell_scales[c][idx_c])
        bg_scores = np.concatenate(bg_parts)[:256].astype(np.float64) if bg_parts else empty_bg

        all_cids = np.concatenate(cand_cids_parts)
        all_chats = np.concatenate(cand_chats_parts)
        all_scores = np.concatenate(cand_scores_parts)

        k = min(int(top_k), all_scores.size)
        if all_scores.size > k:
            top_idx = np.argpartition(all_scores, -k)[-k:]
            all_cids = all_cids[top_idx]
            all_chats = all_chats[top_idx]
            all_scores = all_scores[top_idx]

        order = np.argsort(-all_scores)
        final_cids = all_cids[order].copy()
        final_chats = [self._chat_id_table[int(i)] for i in all_chats[order].tolist()]
        final_scores = all_scores[order].astype(np.float32, copy=True)
        return final_cids, final_chats, final_scores, bg_scores

    def save(self, path: Union[str, os.PathLike]) -> Path:
        """Persist 7x7 tree to a `.npz` archive."""
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        offsets = np.zeros(self.N_CELLS + 1, dtype=np.int64)
        for c in range(self.N_CELLS):
            offsets[c + 1] = offsets[c] + self._cell_cids[c].size

        mat_all = np.vstack(self._cell_mat_i8) if self._n > 0 else np.zeros((0, self.dim), dtype=np.int8)
        sc_all = np.concatenate(self._cell_scales) if self._n > 0 else np.zeros(0, dtype=np.float32)
        cids_all = np.concatenate(self._cell_cids) if self._n > 0 else np.zeros(0, dtype=np.int64)
        chats_all = np.concatenate(self._cell_chat_idx) if self._n > 0 else np.zeros(0, dtype=np.int32)
        meta_json = json.dumps({"dim": self.dim, "chat_id_table": self._chat_id_table}).encode("utf-8")

        tmp_path = target.parent / f".{target.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
        try:
            with open(tmp_path, "wb") as f:
                np.savez(
                    f,
                    meta=np.frombuffer(meta_json, dtype=np.uint8),
                    l1_centroids=self.l1_centroids if self.l1_centroids is not None else np.zeros((self.L1_K, self.dim), dtype=np.float32),
                    l2_centroids=self.l2_centroids if self.l2_centroids is not None else np.zeros((self.L1_K, self.L2_K, self.dim), dtype=np.float32),
                    abtt_mean=self.abtt_mean if self.abtt_mean is not None else np.zeros(0, dtype=np.float32),
                    cell_offsets=offsets,
                    mat_i8=mat_all,
                    scales=sc_all,
                    chunk_ids=cids_all,
                    chat_idx=chats_all,
                )
                f.flush()
            last_err: Optional[Exception] = None
            for attempt in range(5):
                try:
                    os.replace(tmp_path, target)
                    last_err = None
                    break
                except PermissionError as exc:
                    last_err = exc
                    time.sleep(0.05 * (attempt + 1))
            if last_err is not None:
                raise last_err
        except Exception:
            try:
                if tmp_path.exists():
                    tmp_path.unlink()
            except OSError:
                pass
            raise
        return target

    @classmethod
    def load(cls, path: Union[str, os.PathLike]) -> "CoarseChunkTree49":
        """Load 7x7 tree from a `.npz` archive."""
        with np.load(path, allow_pickle=False) as z:
            meta = json.loads(z["meta"].tobytes().decode("utf-8"))
            tree = cls(dim=int(meta["dim"]))
            tree._chat_id_table = list(meta.get("chat_id_table", []))
            tree._chat_id_to_idx = {s: i for i, s in enumerate(tree._chat_id_table)}
            tree.l1_centroids = z["l1_centroids"].astype(np.float32, copy=True)
            tree.l2_centroids = z["l2_centroids"].astype(np.float32, copy=True)
            abtt_arr = z["abtt_mean"]
            tree.abtt_mean = abtt_arr.astype(np.float32, copy=True) if abtt_arr.size == tree.dim else None

            if tree.l1_centroids.shape != (cls.L1_K, tree.dim) or tree.l2_centroids.shape != (cls.L1_K, cls.L2_K, tree.dim):
                raise ValueError(f"Invalid centroid shapes in CoarseChunkTree49 archive: {path}")
            offsets = z["cell_offsets"]
            mat_all = z["mat_i8"]
            sc_all = z["scales"]
            cids_all = z["chunk_ids"]
            chats_all = z["chat_idx"]
            if offsets.shape != (cls.N_CELLS + 1,) or int(offsets[0]) != 0 or int(offsets[-1]) != int(cids_all.size):
                raise ValueError(f"Corrupted cell_offsets in CoarseChunkTree49 archive: {path}")
            if chats_all.size and (
                int(np.min(chats_all)) < 0 or int(np.max(chats_all)) >= len(tree._chat_id_table)
            ):
                raise ValueError(f"Out-of-bounds chat_idx in CoarseChunkTree49 archive: {path}")
            tree._n = int(cids_all.size)
            for c in range(cls.N_CELLS):
                s = int(offsets[c])
                e = int(offsets[c + 1])
                tree._cell_mat_i8[c] = mat_all[s:e].copy()
                tree._cell_scales[c] = sc_all[s:e].copy()
                tree._cell_cids[c] = cids_all[s:e].copy()
                tree._cell_chat_idx[c] = chats_all[s:e].copy()
            return tree
