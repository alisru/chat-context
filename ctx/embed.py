"""Chunking + local embeddings + optional cross-encoder reranking (fastembed / ONNX)."""
import gc
import threading
import numpy as np

from .storage_codec import (
    decode_emb_batch,
    decode_emb_blob,
    decompress_text,
    encode_emb_i8,
    reconstruct_chunks,
)

MODEL_NAME = "BAAI/bge-small-en-v1.5"
RERANKER_MODEL_NAME = "BAAI/bge-reranker-base"
CHUNK_CHARS = 1500
MODEL_IDLE_SECONDS = 30.0

_model = None
_reranker = None
_reranker_unavailable = False
_model_lock = threading.RLock()
_unload_timer = None


def unload_model():
    """Release the ONNX embedding & reranker models from RAM when idle."""
    global _model, _reranker, _unload_timer
    with _model_lock:
        if _unload_timer is not None:
            _unload_timer.cancel()
            _unload_timer = None
        freed = False
        if _model is not None:
            _model = None
            freed = True
        if _reranker is not None:
            _reranker = None
            freed = True
        if freed:
            gc.collect()


def _schedule_unload():
    global _unload_timer
    with _model_lock:
        if _unload_timer is not None:
            _unload_timer.cancel()
        _unload_timer = threading.Timer(MODEL_IDLE_SECONDS, unload_model)
        _unload_timer.daemon = True
        _unload_timer.start()


def model():
    global _model
    with _model_lock:
        if _model is None:
            from fastembed import TextEmbedding
            # Limit worker threads to 2 to prevent ONNX Runtime from allocating
            # unbounded thread arenas across all CPU cores
            _model = TextEmbedding(model_name=MODEL_NAME, threads=2)
        _schedule_unload()
        return _model


def reranker():
    """Lazy-load optional cross-encoder reranker (returns None if unavailable)."""
    global _reranker, _reranker_unavailable
    with _model_lock:
        if _reranker_unavailable:
            return None
        if _reranker is None:
            try:
                from fastembed.rerank.cross_encoder import TextCrossEncoder
                _reranker = TextCrossEncoder(model_name=RERANKER_MODEL_NAME, threads=2)
            except Exception as e:
                print(f"[embed] Cross-encoder reranker unavailable ({e}); using RRF scores.")
                _reranker_unavailable = True
                return None
        _schedule_unload()
        return _reranker


def rerank_texts(query: str, documents: list[str]) -> list[float] | None:
    """Return cross-encoder relevance scores aligned to `documents`, or None on fallback."""
    if not query or not documents:
        return None
    rr = reranker()
    if rr is None:
        return None
    try:
        scores = list(rr.rerank(query, documents))
        return [float(s) for s in scores]
    except Exception as e:
        print(f"[embed] Rerank failed ({e}); falling back to RRF.")
        return None
    finally:
        _schedule_unload()


def embed_texts(texts):
    texts_list = list(texts) if texts is not None else []
    if not texts_list:
        return np.zeros((0, 384), dtype=np.float32)
    try:
        # Constrain batch_size to 32 to cap ONNX intermediate tensor buffer allocations
        vecs = np.array(list(model().embed(texts_list, batch_size=32)), dtype=np.float32)
        if vecs.size == 0:
            return np.zeros((0, 384), dtype=np.float32)
        if vecs.ndim == 1:
            vecs = vecs.reshape(1, -1)
        if not np.all(np.isfinite(vecs)):
            vecs = np.where(np.isfinite(vecs), vecs, np.float32(0.0))
        norms = np.linalg.norm(vecs, axis=1, keepdims=True)
        return vecs / np.clip(norms, 1e-9, None)
    finally:
        _schedule_unload()


QUERY_PREFIX = "Represent this sentence for searching relevant passages: "


def embed_query(query: str):
    """Embed search query with asymmetric retrieval instruction for BGE model family."""
    q = (query or "").strip()
    if not q:
        return np.zeros((384,), dtype=np.float32)
    return embed_texts([f"{QUERY_PREFIX}{q}"])[0]


CHUNK_OVERLAP = 150


def chunk_messages_with_spans(msgs, chat_title: str = "") -> list[tuple[str, int, int, int, int]]:
    """msgs: list of (role, text).

    Returns list of (chunk_text, m_start, c_start, m_end, c_end) matching
    `chunk_messages()` output 100%, where character offsets refer to
    `f"[{role}] {text}"` for each message index.
    """
    chunks: list[tuple[str, int, int, int, int]] = []
    cur = ""
    cur_start: tuple[int, int] | None = None
    cur_end: tuple[int, int] | None = None
    title_prefix = f"[Chat: {chat_title}]\n" if chat_title and len(chat_title) < 120 else ""
    step = max(200, CHUNK_CHARS - CHUNK_OVERLAP)
    head_len = max(200, CHUNK_CHARS - len(title_prefix))

    for m_idx, (role, raw_text) in enumerate(msgs):
        text = raw_text if isinstance(raw_text, str) else decompress_text(raw_text)
        block = f"[{role}] {text}"
        paras = block.split("\n\n")
        p_off = 0
        for p in paras:
            orig_p_len = len(p)
            sub_off = p_off
            while len(p) > CHUNK_CHARS:
                if cur:
                    assert cur_start is not None and cur_end is not None
                    chunks.append((cur, cur_start[0], cur_start[1], cur_end[0], cur_end[1]))
                    cur = ""
                    cur_start = None
                    cur_end = None
                take = min(len(p), head_len)
                head = title_prefix + p[:take]
                chunks.append((head, m_idx, sub_off, m_idx, sub_off + take))
                p = p[step:]
                sub_off += step
            next_len = (len(cur) + 2 + len(p)) if cur else (len(title_prefix) + len(p))
            if next_len > CHUNK_CHARS and cur:
                assert cur_start is not None and cur_end is not None
                chunks.append((cur, cur_start[0], cur_start[1], cur_end[0], cur_end[1]))
                cur = ""
                cur_start = None
                cur_end = None
            if cur:
                cur = cur + "\n\n" + p
                cur_end = (m_idx, sub_off + len(p))
            else:
                cur = title_prefix + p
                if cur:
                    cur_start = (m_idx, sub_off)
                    cur_end = (m_idx, sub_off + len(p))
            p_off += orig_p_len + 2
    if cur:
        assert cur_start is not None and cur_end is not None
        chunks.append((cur, cur_start[0], cur_start[1], cur_end[0], cur_end[1]))
    return chunks


def chunk_messages(msgs, chat_title: str = ""):
    """msgs: list of (role, text). Returns list of chunk strings (<= ~CHUNK_CHARS) with title framing & overlap."""
    return [c[0] for c in chunk_messages_with_spans(msgs, chat_title=chat_title)]


def delete_chat_chunks(con, chat_id: str) -> None:
    """Incrementally remove a chat's chunks across chunks_fts, chunk_embeddings, chunk_hashes, and chunks."""
    old_rows = con.execute("SELECT id, text, chat_id FROM chunks WHERE chat_id=?", (chat_id,)).fetchall()
    if old_rows:
        has_fts = (
            con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chunks_fts'").fetchone()
            is not None
        )
        if has_fts:
            texts: dict[int, str] = {}
            empty_ids: list[int] = []
            for r in old_rows:
                cid = int(r[0])
                t = decompress_text(r[1])
                texts[cid] = t
                if not t:
                    empty_ids.append(cid)
            if empty_ids:
                texts.update(reconstruct_chunks(con, empty_ids))
            con.executemany(
                "INSERT INTO chunks_fts(chunks_fts, rowid, text, chat_id) VALUES('delete', ?, ?, ?)",
                [(int(r[0]), texts.get(int(r[0]), ""), r[2]) for r in old_rows],
            )
        id_params = [(int(r[0]),) for r in old_rows]
        if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chunk_embeddings'").fetchone():
            con.executemany("DELETE FROM chunk_embeddings WHERE chunk_id=?", id_params)
        if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chunk_hashes'").fetchone():
            con.executemany("DELETE FROM chunk_hashes WHERE chunk_id=?", id_params)
        con.execute("DELETE FROM chunks WHERE chat_id=?", (chat_id,))


def insert_chat_chunks(
    con,
    chat_id: str,
    chs: list[str],
    cvecs: np.ndarray,
    spans: list[tuple[int, int, int, int]] | None = None,
) -> None:
    """Incrementally insert a chat's chunks into chunks (388B int8_sym_v1 emb or chunk_embeddings) and chunks_fts."""
    delete_chat_chunks(con, chat_id)
    cols = {r[1] for r in con.execute("PRAGMA table_info(chunks)").fetchall()}
    has_span_cols = {"m_start", "c_start", "m_end", "c_end"}.issubset(cols)
    has_ce = (
        con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chunk_embeddings'").fetchone()
        is not None
    )
    use_spans = False
    if has_span_cols and spans is not None and len(spans) == len(chs) and len(chs) > 0:
        row_chk = con.execute(
            "SELECT count(*), MIN(idx), MAX(idx) FROM messages WHERE chat_id=?",
            (chat_id,),
        ).fetchone()
        if row_chk and int(row_chk[0]) > 0 and row_chk[1] == 0 and row_chk[2] == int(row_chk[0]) - 1:
            use_spans = True

    for i, c in enumerate(chs):
        emb_blob = encode_emb_i8(cvecs[i])
        chunk_emb = None if has_ce else emb_blob
        if use_spans:
            m_s, c_s, m_e, c_e = spans[i]  # type: ignore[index]
            cur = con.execute(
                "INSERT INTO chunks(chat_id, idx, text, emb, m_start, c_start, m_end, c_end) VALUES(?,?,?,?,?,?,?,?)",
                (chat_id, i, "", chunk_emb, m_s, c_s, m_e, c_e),
            )
        else:
            cur = con.execute(
                "INSERT INTO chunks(chat_id, idx, text, emb) VALUES(?,?,?,?)",
                (chat_id, i, c, chunk_emb),
            )
        new_id = cur.lastrowid
        if has_ce:
            con.execute(
                "INSERT INTO chunk_embeddings(chunk_id, emb) VALUES(?, ?)",
                (new_id, emb_blob),
            )
        con.execute(
            "INSERT INTO chunks_fts(rowid, text, chat_id) VALUES(?, ?, ?)",
            (new_id, c, chat_id),
        )


def embed_pending(con, progress=None, on_batch=None):
    """Chunk + embed every chat that has no embedding yet, smallest-first, incremental FTS5."""
    rows = con.execute("SELECT id, title FROM chats WHERE emb IS NULL ORDER BY COALESCE(n_msgs, 0) ASC").fetchall()
    if progress is not None:
        progress.update(done=0, total=len(rows))
    embedded_count = 0
    since_notify = 0
    pending_items = []  # list of (cid, chunks, spans_or_none)
    pending_chunks_total = 0

    def _flush_pending():
        nonlocal embedded_count, since_notify, pending_items, pending_chunks_total
        if not pending_items:
            return
        flat_chunks = []
        slices = []
        offset = 0
        for cid, chs, sp in pending_items:
            flat_chunks.extend(chs)
            slices.append((cid, offset, offset + len(chs), chs, sp))
            offset += len(chs)

        vecs = embed_texts(flat_chunks)
        for cid, s_idx, e_idx, chs, sp in slices:
            cvecs = vecs[s_idx:e_idx]
            insert_chat_chunks(con, cid, chs, cvecs, spans=sp)
            mean = cvecs.mean(axis=0)
            mean_norm = float(np.linalg.norm(mean))
            if np.isfinite(mean_norm) and mean_norm > 1e-9:
                mean = mean / mean_norm
            else:
                mean = np.zeros_like(mean, dtype=np.float32)
            con.execute("UPDATE chats SET emb=? WHERE id=?", (mean.astype(np.float32).tobytes(), cid))
            embedded_count += 1
            since_notify += 1
            if progress is not None:
                progress["done"] = embedded_count

        con.commit()
        pending_items = []
        pending_chunks_total = 0

        if since_notify >= 50:
            since_notify = 0
            if on_batch is not None:
                on_batch()

    for n, r in enumerate(rows):
        if progress is not None:
            progress["done"] = n
        cid = r["id"]
        title = r["title"] or ""
        msgs = con.execute(
            "SELECT idx, role, text FROM messages WHERE chat_id=? ORDER BY idx", (cid,)
        ).fetchall()
        msg_pairs = [(m["role"], decompress_text(m["text"])) for m in msgs]
        is_contig = bool(msgs) and all(int(m["idx"]) == i for i, m in enumerate(msgs))
        spanned = chunk_messages_with_spans(msg_pairs, chat_title=title)
        chunks = [c[0] for c in spanned]
        spans = [(c[1], c[2], c[3], c[4]) for c in spanned] if is_contig else None
        if not chunks:
            delete_chat_chunks(con, cid)
            con.execute("UPDATE chats SET emb=? WHERE id=?", (b"", cid))
            con.commit()
            continue
        pending_items.append((cid, chunks, spans))
        pending_chunks_total += len(chunks)
        if pending_chunks_total >= 64:
            _flush_pending()

    _flush_pending()
    if progress is not None:
        progress["done"] = len(rows)
    if since_notify > 0 and on_batch is not None:
        on_batch()
    if embedded_count > 0:
        gc.collect()
    return embedded_count


_vectors_cache = {"rev": None, "ids": [], "mat": None}
_vectors_lock = threading.Lock()


def invalidate_vectors_cache():
    global _vectors_cache
    with _vectors_lock:
        _vectors_cache = {"rev": None, "ids": [], "mat": None}


def load_chat_vectors(con, rev=None):
    """Load all valid chat embeddings (388, 386, 1536, 768, or 384 bytes) as float32 (N, 384)."""
    global _vectors_cache
    with _vectors_lock:
        if rev is not None and _vectors_cache["rev"] == rev and _vectors_cache["mat"] is not None:
            return _vectors_cache["ids"], _vectors_cache["mat"]

        rows = con.execute(
            "SELECT id, emb FROM chats WHERE emb IS NOT NULL AND length(emb) IN (388, 386, 1536, 768, 384)"
        ).fetchall()
        if not rows:
            ids: list[str] = []
            mat = np.zeros((0, 384), dtype=np.float32)
        else:
            raw_ids = [r[0] for r in rows]
            blobs = [r[1] for r in rows]
            mat, valid = decode_emb_batch(blobs)
            if not np.all(valid):
                ids = [cid for cid, ok in zip(raw_ids, valid) if ok]
                mat = mat[valid]
            else:
                ids = raw_ids

        if rev is not None:
            _vectors_cache = {"rev": rev, "ids": ids, "mat": mat}
        return ids, mat


def quantize_int8(vecs: np.ndarray) -> np.ndarray:
    """Quantize unit-normalized float vectors to int8 (backward-compatible global scaling)."""
    arr = np.asarray(vecs, dtype=np.float32)
    if not np.all(np.isfinite(arr)):
        arr = np.where(np.isfinite(arr), arr, np.float32(0.0))
    return np.clip(np.rint(arr * 127.0), -127.0, 127.0).astype(np.int8)


def dequantize_int8(qvecs: np.ndarray) -> np.ndarray:
    """Dequantize globally-scaled int8 vectors back to float32 in [-1, 1]."""
    return qvecs.astype(np.float32) / 127.0


def quantize_int8_symmetric(mat: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Per-vector symmetric int8 quantization: returns (q_int8, scales_f32).

    For a 2D array (N, D), `scales_f32` has shape (N,) with `scale_i = max(|v_i|) / 127.0`.
    For a 1D array (D,), `scales_f32` is a 0-d/scalar float32 array. Zero vectors get scale 0.0.
    """
    arr = np.asarray(mat, dtype=np.float32)
    if arr.ndim == 1:
        max_abs = float(np.max(np.abs(arr))) if arr.size else 0.0
        if not np.isfinite(max_abs) or max_abs <= 0.0:
            return np.zeros_like(arr, dtype=np.int8), np.float32(0.0)
        scale = np.float32(max_abs / 127.0)
        q = np.clip(np.rint(arr / scale), -127.0, 127.0).astype(np.int8)
        return q, scale

    if arr.shape[0] == 0 or arr.shape[1] == 0:
        return np.zeros_like(arr, dtype=np.int8), np.zeros((arr.shape[0],), dtype=np.float32)

    max_abs = np.max(np.abs(arr), axis=1)
    scales = np.where(np.isfinite(max_abs) & (max_abs > 0.0), max_abs / 127.0, 0.0).astype(np.float32)
    safe_scales = np.where(scales > 0.0, scales, 1.0)[:, None]
    q = np.where(
        scales[:, None] > 0.0,
        np.clip(np.rint(arr / safe_scales), -127.0, 127.0),
        0.0,
    ).astype(np.int8)
    return q, scales


def dequantize_int8_symmetric(qvecs: np.ndarray, scales: np.ndarray) -> np.ndarray:
    """Dequantize per-vector symmetric int8 vectors back to float32."""
    q = np.asarray(qvecs, dtype=np.float32)
    s = np.asarray(scales, dtype=np.float32)
    if q.ndim == 2 and s.ndim == 1:
        return q * s[:, None]
    return q * s
