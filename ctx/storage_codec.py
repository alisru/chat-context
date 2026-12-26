"""Storage codec for Chat Context v2.3.0.

Provides:
- Per-vector symmetric int8 embedding quantization (388 bytes: <f scale + 384 int8)
- Multi-format embedding decoding (388, 386, 1536, 768, 384 bytes) & fast batch unpack
- Explorer Gem: 2-round 3x128 Block Fast Walsh-Hadamard Transform (strictly orthogonal,
  norm-preserving) + 196-byte packed int4 orthogonal residual codec
- Lossless transparent zlib text codec with magic header (TEXT_ZLIB_MAGIC)
- Zero-duplication chunk text reconstruction from span pointers on `messages`
"""
from __future__ import annotations

import struct
import threading
import zlib
from typing import Iterable

import numpy as np

EMB_DIM = 384
EMB_BYTES_I8_SYM = 388       # 4B little-endian <f scale + 384B int8 payload
EMB_BYTES_I8_F16 = 386       # 2B little-endian <e fp16 scale + 384B int8 payload
EMB_BYTES_F32 = 1536         # 384 * 4B float32
EMB_BYTES_F16 = 768          # 384 * 2B float16
EMB_BYTES_I8_LEGACY = 384    # 384B int8 scaled by 1/127
EMB_BYTES_RES_INT4 = 196     # 2B fp16 alpha + 2B fp16 scale + 192B packed int4 FWHT residual

VALID_EMB_LENGTHS = (
    EMB_BYTES_I8_SYM,
    EMB_BYTES_I8_F16,
    EMB_BYTES_F32,
    EMB_BYTES_F16,
    EMB_BYTES_I8_LEGACY,
)

TEXT_ZLIB_MAGIC = b"Z6\x00\x01"

# Cache deterministic FWHT sign-flip & permutation parameters by seed.
_FWHT_PARAMS_CACHE: dict[int, tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]] = {}


def _get_fwht_params(seed: int) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    params = _FWHT_PARAMS_CACHE.get(seed)
    if params is None:
        rng = np.random.default_rng(seed)
        s1 = rng.choice(np.array([-1.0, 1.0], dtype=np.float32), size=EMB_DIM)
        p1 = rng.permutation(EMB_DIM)
        inv_p1 = np.argsort(p1)
        s2 = rng.choice(np.array([-1.0, 1.0], dtype=np.float32), size=EMB_DIM)
        p2 = rng.permutation(EMB_DIM)
        inv_p2 = np.argsort(p2)
        params = (s1, p1, inv_p1, s2, p2, inv_p2)
        _FWHT_PARAMS_CACHE[seed] = params
    return params


def _fwht_128_blocks(x_3x128: np.ndarray) -> np.ndarray:
    """Apply normalized 128-point Walsh-Hadamard Transform along the last axis.

    Self-inverse and strictly orthogonal: H @ H.T = I_128.
    Works on shape (..., 128).
    """
    a = np.array(x_3x128, dtype=np.float32, copy=True)
    orig_shape = a.shape
    h = 1
    while h < 128:
        a = a.reshape(*orig_shape[:-1], 128 // (2 * h), 2, h)
        left = a[..., 0, :].copy()
        right = a[..., 1, :]
        a[..., 0, :] = left + right
        a[..., 1, :] = left - right
        h *= 2
    a = a.reshape(orig_shape)
    a *= np.float32(1.0 / np.sqrt(128.0))
    return a


# ---------------------------------------------------------------------------
# Per-Vector Symmetric int8 Embedding Codec
# ---------------------------------------------------------------------------

def encode_emb_i8(vec: np.ndarray) -> bytes:
    """Encode a 384-dim float vector into 388 bytes (<f max-abs scale + 384 int8)."""
    v = np.asarray(vec, dtype=np.float32).reshape(-1)
    if v.size != EMB_DIM:
        raise ValueError(f"Expected {EMB_DIM}-dim vector, got {v.size}")
    max_abs = float(np.max(np.abs(v)))
    if not np.isfinite(max_abs) or max_abs <= 0.0:
        return struct.pack("<f", 0.0) + bytes(EMB_DIM)
    scale_f32 = np.float32(max_abs / 127.0)
    if not np.isfinite(scale_f32) or scale_f32 <= 0.0:
        return struct.pack("<f", 0.0) + bytes(EMB_DIM)
    q = np.clip(np.rint(v / scale_f32), -127.0, 127.0).astype(np.int8)
    return struct.pack("<f", float(scale_f32)) + q.tobytes()


def decode_emb_blob(blob: bytes | memoryview) -> np.ndarray:
    """Decode a single embedding BLOB of length 388, 386, 1536, 768, or 384 into float32 (384,)."""
    if not isinstance(blob, (bytes, bytearray, memoryview)):
        raise ValueError(f"Expected bytes-like embedding blob, got {type(blob).__name__}")
    mv = memoryview(blob).cast("B")
    n = len(mv)
    if n == EMB_BYTES_I8_SYM:
        scale = struct.unpack_from("<f", mv, 0)[0]
        if not np.isfinite(scale) or scale <= 0.0:
            return np.zeros(EMB_DIM, dtype=np.float32)
        q = np.frombuffer(mv, dtype=np.int8, count=EMB_DIM, offset=4)
        return q.astype(np.float32) * np.float32(scale)
    if n == EMB_BYTES_F32:
        arr = np.frombuffer(mv, dtype="<f4", count=EMB_DIM).astype(np.float32, copy=True)
        if not np.all(np.isfinite(arr)):
            return np.zeros(EMB_DIM, dtype=np.float32)
        return arr
    if n == EMB_BYTES_I8_F16:
        scale = float(np.frombuffer(mv, dtype="<f2", count=1, offset=0)[0])
        if not np.isfinite(scale) or scale <= 0.0:
            return np.zeros(EMB_DIM, dtype=np.float32)
        q = np.frombuffer(mv, dtype=np.int8, count=EMB_DIM, offset=2)
        return q.astype(np.float32) * np.float32(scale)
    if n == EMB_BYTES_F16:
        arr = np.frombuffer(mv, dtype="<f2", count=EMB_DIM).astype(np.float32)
        if not np.all(np.isfinite(arr)):
            return np.zeros(EMB_DIM, dtype=np.float32)
        return arr
    if n == EMB_BYTES_I8_LEGACY:
        return np.frombuffer(mv, dtype=np.int8, count=EMB_DIM).astype(np.float32) / np.float32(127.0)
    raise ValueError(f"Unsupported embedding blob length: {n}")


def decode_emb_batch(blobs: list[bytes | memoryview | None]) -> tuple[np.ndarray, np.ndarray]:
    """Fast vectorized unpack of embedding BLOBs.

    Returns:
        (float32_matrix of shape (N, 384), valid_mask of shape (N,) bool)

    Uses zero-loop vectorized fast paths when all blobs are 388 bytes (int8_sym_v1)
    or all blobs are 1536 bytes (float32), and gracefully handles mixed formats or
    invalid/empty entries.
    """
    n = len(blobs)
    if n == 0:
        return np.zeros((0, EMB_DIM), dtype=np.float32), np.zeros((0,), dtype=bool)

    lengths = [
        (b.nbytes if isinstance(b, memoryview) else len(b))
        if isinstance(b, (bytes, bytearray, memoryview))
        else 0
        for b in blobs
    ]
    first_len = lengths[0]

    # Fast path 1: all 388-byte symmetric int8 (fill preallocated buffer to avoid b"".join copy)
    if first_len == EMB_BYTES_I8_SYM and all(ln == EMB_BYTES_I8_SYM for ln in lengths):
        buf = np.empty((n, EMB_BYTES_I8_SYM), dtype=np.uint8)
        for i, b in enumerate(blobs):
            buf[i] = np.frombuffer(b, dtype=np.uint8, count=EMB_BYTES_I8_SYM)  # type: ignore[arg-type]
        scales = buf[:, :4].view("<f4")
        valid_mask = np.isfinite(scales[:, 0]) & (scales[:, 0] > 0)
        safe_scales = np.where(np.isfinite(scales) & (scales > 0), scales, np.float32(0.0))
        q = buf[:, 4:].view(np.int8).astype(np.float32)
        return q * safe_scales, valid_mask

    # Fast path 2: all 1536-byte float32 (fill preallocated buffer to avoid b"".join copy)
    if first_len == EMB_BYTES_F32 and all(ln == EMB_BYTES_F32 for ln in lengths):
        mat = np.empty((n, EMB_DIM), dtype=np.float32)
        for i, b in enumerate(blobs):
            mat[i] = np.frombuffer(b, dtype="<f4", count=EMB_DIM)  # type: ignore[arg-type]
        valid_mask = np.all(np.isfinite(mat), axis=1)
        if not np.all(valid_mask):
            mat[~valid_mask] = 0.0
        return mat, valid_mask

    # Mixed / general path: group by length for vectorized decoding per format
    mat = np.zeros((n, EMB_DIM), dtype=np.float32)
    valid = np.zeros(n, dtype=bool)
    groups: dict[int, list[int]] = {}
    for i, ln in enumerate(lengths):
        if ln in VALID_EMB_LENGTHS:
            groups.setdefault(ln, []).append(i)

    for ln, idxs in groups.items():
        k = len(idxs)
        buf = np.empty((k, ln), dtype=np.uint8)
        for pos, idx in enumerate(idxs):
            buf[pos] = np.frombuffer(blobs[idx], dtype=np.uint8, count=ln)  # type: ignore[arg-type]
        if ln == EMB_BYTES_I8_SYM:
            scales = buf[:, :4].view("<f4")
            ok = np.isfinite(scales[:, 0]) & (scales[:, 0] > 0)
            safe_scales = np.where(np.isfinite(scales) & (scales > 0), scales, np.float32(0.0))
            decoded = buf[:, 4:].view(np.int8).astype(np.float32) * safe_scales
            mat[idxs] = decoded
            valid[idxs] = ok
        elif ln == EMB_BYTES_F32:
            decoded = buf.view("<f4").reshape(k, EMB_DIM).astype(np.float32, copy=True)
            ok = np.all(np.isfinite(decoded), axis=1)
            if not np.all(ok):
                decoded[~ok] = 0.0
            mat[idxs] = decoded
            valid[idxs] = ok
        elif ln == EMB_BYTES_I8_F16:
            scales = buf[:, :2].view("<f2").astype(np.float32)
            ok = np.isfinite(scales[:, 0]) & (scales[:, 0] > 0)
            safe_scales = np.where(np.isfinite(scales) & (scales > 0), scales, np.float32(0.0))
            decoded = buf[:, 2:].view(np.int8).astype(np.float32) * safe_scales
            mat[idxs] = decoded
            valid[idxs] = ok
        elif ln == EMB_BYTES_F16:
            decoded = buf.view("<f2").reshape(k, EMB_DIM).astype(np.float32)
            ok = np.all(np.isfinite(decoded), axis=1)
            if not np.all(ok):
                decoded[~ok] = 0.0
            mat[idxs] = decoded
            valid[idxs] = ok
        else:  # EMB_BYTES_I8_LEGACY (384)
            decoded = buf.view(np.int8).reshape(k, EMB_DIM).astype(np.float32) / np.float32(127.0)
            mat[idxs] = decoded
            valid[idxs] = True

    return mat, valid


# ---------------------------------------------------------------------------
# Explorer Gem Codec: Orthogonal 2-Round 3x128 Block FWHT + Packed int4 Residual
# ---------------------------------------------------------------------------

def fwht_block_384(vec: np.ndarray, seed: int = 777) -> np.ndarray:
    """2-round 3x128 Block Fast Walsh-Hadamard Transform with deterministic sign-flip & permutation.

    Strictly orthogonal and L2-norm-preserving with zero stored PCA matrix.
    Supports 1D (384,) or 2D (N, 384) float arrays.
    """
    arr = np.asarray(vec, dtype=np.float32)
    is_1d = arr.ndim == 1
    if is_1d:
        if arr.size != EMB_DIM:
            raise ValueError(f"Expected {EMB_DIM}-dim vector, got {arr.size}")
        x = arr.reshape(1, EMB_DIM)
    elif arr.ndim == 2 and arr.shape[1] == EMB_DIM:
        x = arr
    else:
        raise ValueError(f"Expected shape (384,) or (N, 384), got {arr.shape}")

    s1, p1, _, s2, p2, _ = _get_fwht_params(seed)

    # Round 1: sign-flip -> 3x128 normalized FWHT -> permutation
    y = x * s1
    y = _fwht_128_blocks(y.reshape(-1, 3, 128)).reshape(-1, EMB_DIM)
    y = y[:, p1]

    # Round 2: sign-flip -> 3x128 normalized FWHT -> permutation
    y = y * s2
    y = _fwht_128_blocks(y.reshape(-1, 3, 128)).reshape(-1, EMB_DIM)
    y = y[:, p2]

    return y[0] if is_1d else y


def ifwht_block_384(vec: np.ndarray, seed: int = 777) -> np.ndarray:
    """Exact inverse of `fwht_block_384` (transpose of the orthogonal transform)."""
    arr = np.asarray(vec, dtype=np.float32)
    is_1d = arr.ndim == 1
    if is_1d:
        if arr.size != EMB_DIM:
            raise ValueError(f"Expected {EMB_DIM}-dim vector, got {arr.size}")
        y = arr.reshape(1, EMB_DIM)
    elif arr.ndim == 2 and arr.shape[1] == EMB_DIM:
        y = arr
    else:
        raise ValueError(f"Expected shape (384,) or (N, 384), got {arr.shape}")

    s1, _, inv_p1, s2, _, inv_p2 = _get_fwht_params(seed)

    # Invert Round 2: inv_perm -> 3x128 normalized FWHT -> sign-flip
    x = y[:, inv_p2]
    x = _fwht_128_blocks(x.reshape(-1, 3, 128)).reshape(-1, EMB_DIM)
    x = x * s2

    # Invert Round 1: inv_perm -> 3x128 normalized FWHT -> sign-flip
    x = x[:, inv_p1]
    x = _fwht_128_blocks(x.reshape(-1, 3, 128)).reshape(-1, EMB_DIM)
    x = x * s1

    return x[0] if is_1d else x


_F16_MAX = float(np.finfo(np.float16).max)


def encode_chunk_residual_int4(chunk_vec: np.ndarray, chat_vec: np.ndarray, seed: int = 777) -> bytes:
    """Encode chunk vector as 196-byte orthogonal FWHT int4 residual relative to chat_vec.

    Layout (196 bytes):
    - bytes 0..1:  <f2 fp16 projection scalar alpha
    - bytes 2..3:  <f2 fp16 residual quantization scale (max_abs / 7.0)
    - bytes 4..195: 192 bytes of packed signed int4 values in [-7, +7] (offset +8, 2 per byte)
    """
    cv = np.asarray(chunk_vec, dtype=np.float32).reshape(-1)
    pv = np.asarray(chat_vec, dtype=np.float32).reshape(-1)
    if cv.size != EMB_DIM or pv.size != EMB_DIM:
        raise ValueError(f"Expected {EMB_DIM}-dim vectors, got {cv.size} and {pv.size}")

    denom = float(np.dot(pv, pv))
    alpha = float(np.dot(cv, pv)) / denom if (np.isfinite(denom) and denom > 1e-12) else 0.0
    if not np.isfinite(alpha):
        alpha = 0.0
    else:
        alpha = max(-_F16_MAX, min(_F16_MAX, alpha))
    alpha_f16 = np.float16(alpha)
    residual = cv if float(alpha_f16) == 0.0 else (cv - np.float32(alpha_f16) * pv)

    u = fwht_block_384(residual, seed=seed)
    max_abs = float(np.max(np.abs(u)))
    if not np.isfinite(max_abs) or max_abs <= 0.0:
        scale_f16 = np.float16(0.0)
        q = np.zeros(EMB_DIM, dtype=np.int8)
    else:
        raw_scale = min(max_abs / 7.0, _F16_MAX)
        scale_f16 = np.float16(raw_scale)
        s = float(scale_f16)
        if not np.isfinite(s) or s <= 0.0:
            scale_f16 = np.float16(0.0)
            q = np.zeros(EMB_DIM, dtype=np.int8)
        else:
            q = np.clip(np.rint(u / np.float32(s)), -7.0, 7.0).astype(np.int8)

    # Pack pairs of [-7..7] shifted by +8 -> [1..15] into uint8
    lo = (q[0::2].astype(np.int16) + 8).astype(np.uint8) & np.uint8(0x0F)
    hi = ((q[1::2].astype(np.int16) + 8).astype(np.uint8) & np.uint8(0x0F)) << np.uint8(4)
    packed = (lo | hi).tobytes()
    header = np.array([alpha_f16, scale_f16], dtype="<f2").tobytes()
    return header + packed


def decode_chunk_residual_int4(blob: bytes | memoryview, chat_vec: np.ndarray, seed: int = 777) -> np.ndarray:
    """Decode a 196-byte orthogonal FWHT int4 residual BLOB back into a float32 (384,) vector."""
    if not isinstance(blob, (bytes, bytearray, memoryview)):
        raise ValueError(f"Expected bytes-like residual blob, got {type(blob).__name__}")
    mv = memoryview(blob).cast("B")
    if len(mv) != EMB_BYTES_RES_INT4:
        raise ValueError(f"Expected {EMB_BYTES_RES_INT4}-byte residual blob, got {len(mv)}")
    pv = np.asarray(chat_vec, dtype=np.float32).reshape(-1)
    if pv.size != EMB_DIM:
        raise ValueError(f"Expected {EMB_DIM}-dim chat_vec, got {pv.size}")

    alpha, scale = np.frombuffer(mv, dtype="<f2", count=2, offset=0).astype(np.float32)
    if not np.isfinite(alpha):
        alpha = np.float32(0.0)
    if not np.isfinite(scale):
        scale = np.float32(0.0)
    packed = np.frombuffer(mv, dtype=np.uint8, count=EMB_DIM // 2, offset=4)

    q = np.empty(EMB_DIM, dtype=np.float32)
    q[0::2] = (packed & np.uint8(0x0F)).astype(np.float32) - np.float32(8.0)
    q[1::2] = ((packed >> np.uint8(4)) & np.uint8(0x0F)).astype(np.float32) - np.float32(8.0)

    res_hat = np.zeros(EMB_DIM, dtype=np.float32) if scale == 0.0 else ifwht_block_384(q * scale, seed=seed)
    if alpha == 0.0:
        return res_hat.astype(np.float32)
    return (alpha * pv + res_hat).astype(np.float32)


# ---------------------------------------------------------------------------
# Lossless Transparent Text Codec
# ---------------------------------------------------------------------------

def compress_text(text: str, min_bytes: int = 128) -> str | bytes:
    """Compress UTF-8 text with zlib level 6 prefixed by TEXT_ZLIB_MAGIC if smaller than raw.

    Returns the original `str` for tiny or incompressible strings so legacy and compressed
    rows coexist seamlessly in SQLite TEXT/BLOB columns.
    """
    if not isinstance(text, str):
        return text
    try:
        raw = text.encode("utf-8")
    except UnicodeEncodeError:
        return text
    if len(raw) < min_bytes:
        return text
    comp = TEXT_ZLIB_MAGIC + zlib.compress(raw, 6)
    return comp if len(comp) < len(raw) else text


def decompress_text(val: str | bytes | memoryview | None, *, raw_on_error: bool = False) -> str:
    """Transparently decode plain str OR TEXT_ZLIB_MAGIC-prefixed zlib BLOBs to str."""
    if val is None:
        return ""
    if isinstance(val, str):
        return val
    if isinstance(val, memoryview):
        val = val.tobytes()
    if isinstance(val, (bytes, bytearray)):
        b = bytes(val)
        if b.startswith(TEXT_ZLIB_MAGIC):
            try:
                return zlib.decompress(b[len(TEXT_ZLIB_MAGIC):]).decode("utf-8", errors="replace")
            except zlib.error:
                if raw_on_error:
                    return b  # type: ignore[return-value]
                return b.decode("utf-8", errors="replace")
        return b.decode("utf-8", errors="replace")
    return str(val)


# ---------------------------------------------------------------------------
# Chunk Text Reconstruction from Span Pointers
# ---------------------------------------------------------------------------

def _reconstruct_from_messages(
    msgs_by_idx: dict[int, tuple[str, str]],
    chat_title: str,
    m_start: int,
    c_start: int,
    m_end: int,
    c_end: int,
) -> str:
    title_prefix = f"[Chat: {chat_title}]\n" if chat_title and len(chat_title) < 120 else ""
    if m_start == m_end:
        role, text = msgs_by_idx[m_start]
        block = f"[{role}] {text}"
        return title_prefix + block[c_start:c_end]

    parts: list[str] = []
    for m_idx in range(m_start, m_end + 1):
        if m_idx not in msgs_by_idx:
            continue
        role, text = msgs_by_idx[m_idx]
        block = f"[{role}] {text}"
        if m_idx == m_start:
            parts.append(block[c_start:])
        elif m_idx == m_end:
            parts.append(block[:c_end])
        else:
            parts.append(block)
    return title_prefix + "\n\n".join(parts)


_CHUNKS_SPANS_CACHE: dict[tuple[str, int], bool] = {}
_CHUNKS_SPANS_CACHE_LOCK = threading.Lock()


def _chunks_has_spans(con) -> bool:
    try:
        db_row = con.execute("PRAGMA database_list").fetchone()
        db_file = str(db_row[2] or "") if db_row else ""
    except Exception:
        db_file = ""
    if not db_file:
        cols = {r[1] for r in con.execute("PRAGMA table_info(chunks)")}
        return {"m_start", "c_start", "m_end", "c_end"}.issubset(cols)
    try:
        schema_ver = int(con.execute("PRAGMA schema_version").fetchone()[0])
    except Exception:
        schema_ver = -1
    cache_key = (db_file, schema_ver)
    with _CHUNKS_SPANS_CACHE_LOCK:
        cached = _CHUNKS_SPANS_CACHE.get(cache_key)
    if cached is not None:
        return cached
    cols = {r[1] for r in con.execute("PRAGMA table_info(chunks)")}
    has_spans = {"m_start", "c_start", "m_end", "c_end"}.issubset(cols)
    with _CHUNKS_SPANS_CACHE_LOCK:
        if len(_CHUNKS_SPANS_CACHE) >= 256:
            _CHUNKS_SPANS_CACHE.clear()
        _CHUNKS_SPANS_CACHE[cache_key] = has_spans
    return has_spans


def reconstruct_chunks(con, chunk_ids: Iterable[int]) -> dict[int, str]:
    """Return `{chunk_id: text}` for requested chunk IDs.

    Reads `chunks.text`; if a chunk has empty/NULL text and non-null span pointers
    `(m_start, c_start, m_end, c_end)`, reconstructs the exact chunk text from
    `messages` (calling `decompress_text`) plus the `[Chat: title]\\n` prefix.
    """
    ids = [int(cid) for cid in chunk_ids]
    if not ids:
        return {}

    has_spans = _chunks_has_spans(con)

    result: dict[int, str] = {}
    need_recon: list[tuple[int, str, int, int, int, int]] = []

    for off in range(0, len(ids), 500):
        batch = ids[off : off + 500]
        ph = ",".join("?" for _ in batch)
        if has_spans:
            rows = con.execute(
                f"SELECT id, chat_id, text, m_start, c_start, m_end, c_end "
                f"FROM chunks WHERE id IN ({ph})",
                batch,
            ).fetchall()
            for r in rows:
                cid, chat_id, text_val, m_s, c_s, m_e, c_e = r[0], r[1], r[2], r[3], r[4], r[5], r[6]
                txt = decompress_text(text_val)
                if txt:
                    result[cid] = txt
                elif m_s is not None and c_s is not None and m_e is not None and c_e is not None:
                    need_recon.append((cid, chat_id, int(m_s), int(c_s), int(m_e), int(c_e)))
                else:
                    result[cid] = ""
        else:
            rows = con.execute(
                f"SELECT id, text FROM chunks WHERE id IN ({ph})",
                batch,
            ).fetchall()
            for r in rows:
                result[r[0]] = decompress_text(r[1])

    if not need_recon:
        return result

    # Group span reconstructions by chat_id to minimize SQLite round-trips
    by_chat: dict[str, list[tuple[int, int, int, int, int]]] = {}
    for cid, chat_id, m_s, c_s, m_e, c_e in need_recon:
        by_chat.setdefault(chat_id, []).append((cid, m_s, c_s, m_e, c_e))

    chat_ids = list(by_chat.keys())
    titles: dict[str, str] = {}
    for off in range(0, len(chat_ids), 500):
        cb = chat_ids[off : off + 500]
        ph = ",".join("?" for _ in cb)
        for r in con.execute(f"SELECT id, title FROM chats WHERE id IN ({ph})", cb).fetchall():
            titles[r[0]] = decompress_text(r[1])

    all_msgs_by_chat: dict[str, dict[int, tuple[str, str]]] = {}
    chat_items_list = list(by_chat.items())
    for off in range(0, len(chat_items_list), 200):
        batch_chats = chat_items_list[off : off + 200]
        conds: list[str] = []
        params: list[object] = []
        for chat_id, items in batch_chats:
            min_m = min(it[1] for it in items)
            max_m = max(it[3] for it in items)
            conds.append("(chat_id = ? AND idx >= ? AND idx <= ?)")
            params.extend((chat_id, min_m, max_m))
        sql = (
            "SELECT chat_id, idx, role, text FROM messages WHERE "
            + " OR ".join(conds)
            + " ORDER BY chat_id, idx"
        )
        for r in con.execute(sql, params).fetchall():
            all_msgs_by_chat.setdefault(r[0], {})[int(r[1])] = (r[2], decompress_text(r[3]))

    for chat_id, items in chat_items_list:
        msgs_by_idx = all_msgs_by_chat.get(chat_id, {})
        title = titles.get(chat_id, "")
        for cid, m_s, c_s, m_e, c_e in items:
            if m_s <= m_e and m_s in msgs_by_idx and m_e in msgs_by_idx:
                result[cid] = _reconstruct_from_messages(msgs_by_idx, title, m_s, c_s, m_e, c_e)
            else:
                result[cid] = ""

    return result
