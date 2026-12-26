"""Chunking + local embeddings + optional cross-encoder reranking (fastembed / ONNX)."""
import base64
import contextlib
import gc
import hashlib
import inspect
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import numpy as np

from .storage_codec import (
    compress_text,
    decode_emb_batch,
    decode_emb_blob,
    decompress_text,
    encode_emb_i8,
    reconstruct_chunks,
)

MODEL_NAME = "BAAI/bge-small-en-v1.5"
RERANKER_MODEL_NAME = "BAAI/bge-reranker-base"
MODELS_CACHE_DIR = Path(__file__).resolve().parent.parent / "data" / "models"
CHUNK_CHARS = 1500
MODEL_IDLE_SECONDS = 30.0

_model = None
_reranker = None
_reranker_unavailable = False
_model_lock = threading.RLock()
_unload_timer = None
_active_inferences = 0
_worker_proc: subprocess.Popen | None = None
_worker_lock = threading.Lock()
_worker_failed = False


def _stop_embed_worker() -> bool:
    """Stop the isolated ONNX embed subprocess so the OS reclaims 100% of its C++ heap."""
    global _worker_proc
    with _worker_lock:
        proc = _worker_proc
        _worker_proc = None
    if proc is None:
        return False
    try:
        if proc.poll() is None:
            try:
                if proc.stdin is not None:
                    proc.stdin.write('{"op":"quit"}\n')
                    proc.stdin.flush()
            except Exception:
                pass
            try:
                proc.wait(timeout=1.5)
            except Exception:
                proc.terminate()
                try:
                    proc.wait(timeout=1.5)
                except Exception:
                    proc.kill()
        return True
    except Exception:
        return False


def _embed_via_worker(texts_list: list[str]) -> np.ndarray | None:
    """Embed texts in an isolated subprocess that exits when idle; returns None on fallback."""
    global _worker_proc, _worker_failed
    if _worker_failed or not texts_list:
        return None
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
    with _worker_lock:
        try:
            proc = _worker_proc
            if proc is None or proc.poll() is not None:
                env = os.environ.copy()
                env["OPENBLAS_NUM_THREADS"] = "1"
                env["OMP_NUM_THREADS"] = "1"
                env["CHAT_CONTEXT_IN_PROCESS_EMBED"] = "1"
                env["CHAT_CONTEXT_EMBED_IDLE_SECONDS"] = str(int(max(30.0, MODEL_IDLE_SECONDS * 2.0)))
                proc = subprocess.Popen(
                    [sys.executable, "-u", "-m", "ctx.embed_worker"],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    encoding="utf-8",
                    cwd=str(Path(__file__).resolve().parent.parent),
                    env=env,
                    creationflags=flags,
                )
                _worker_proc = proc
                try:
                    from .ram_telemetry import log_ram_event
                    log_ram_event("embed_worker_spawn", extra={"worker_pid": proc.pid})
                except Exception:
                    pass

            assert proc.stdin is not None and proc.stdout is not None
            proc.stdin.write(json.dumps({"op": "embed", "texts": texts_list}) + "\n")
            proc.stdin.flush()
            timeout_s = max(
                5.0,
                float(os.environ.get("CHAT_CONTEXT_EMBED_TIMEOUT_SECONDS", "60") or 60.0),
            )
            read_done = threading.Event()
            read_box: list[str] = []
            read_err: list[BaseException] = []

            def _read_resp(stdout_obj=proc.stdout) -> None:
                try:
                    read_box.append(stdout_obj.readline())
                except BaseException as exc:
                    read_err.append(exc)
                finally:
                    read_done.set()

            threading.Thread(
                target=_read_resp,
                name="embed-worker-read",
                daemon=True,
            ).start()
            if not read_done.wait(timeout=timeout_s):
                raise TimeoutError(f"embed_worker readline timed out after {timeout_s:.1f}s")
            if read_err:
                raise read_err[0]
            raw = read_box[0] if read_box else ""
            if not raw:
                raise RuntimeError("embed_worker closed stdout unexpectedly")
            resp = json.loads(raw)
            if not resp.get("ok"):
                raise RuntimeError(str(resp.get("error") or "embed_worker error"))
            n = int(resp["n"])
            dim = int(resp.get("dim") or 384)
            buf = base64.b64decode(resp["b64"])
            arr = np.frombuffer(buf, dtype=np.float32).reshape(n, dim).copy()
            return arr
        except Exception as exc:
            # Drop broken worker cleanly and fall back to in-process once
            old = _worker_proc
            _worker_proc = None
            if old is not None:
                try:
                    old.kill()
                except Exception:
                    pass
            try:
                from .ram_telemetry import log_ram_event
                log_ram_event("embed_worker_fallback", extra={"err": f"{type(exc).__name__}: {exc}"[:160]})
            except Exception:
                pass
            print(f"[embed] Isolated worker fallback ({exc})", flush=True)
            return None


def _trim_working_set() -> None:
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.kernel32.SetProcessWorkingSetSize(
                ctypes.windll.kernel32.GetCurrentProcess(),
                ctypes.c_size_t(-1),
                ctypes.c_size_t(-1),
            )
        except Exception:
            pass


def unload_model():
    """Release the ONNX embedding & reranker models from RAM when idle."""
    global _model, _reranker, _unload_timer
    with _model_lock:
        if _active_inferences > 0:
            _schedule_unload()
            return
        if _unload_timer is not None:
            _unload_timer.cancel()
            _unload_timer = None
        freed = _stop_embed_worker()
        if _model is not None:
            _model = None
            freed = True
        if _reranker is not None:
            _reranker = None
            freed = True
        if freed:
            gc.collect()
            _trim_working_set()
            try:
                from .ram_telemetry import log_ram_event
                log_ram_event("onnx_unload")
            except Exception:
                pass


def _schedule_unload():
    global _unload_timer
    with _model_lock:
        if _unload_timer is not None:
            _unload_timer.cancel()
        _unload_timer = threading.Timer(MODEL_IDLE_SECONDS, unload_model)
        _unload_timer.daemon = True
        _unload_timer.start()


@contextlib.contextmanager
def _hf_offline_guard(enabled: bool):
    """Temporarily set or clear HF_HUB_OFFLINE (caller holds _model_lock)."""
    prev = os.environ.get("HF_HUB_OFFLINE")
    if enabled:
        os.environ["HF_HUB_OFFLINE"] = "1"
    else:
        os.environ.pop("HF_HUB_OFFLINE", None)
    try:
        yield
    finally:
        if prev is None:
            os.environ.pop("HF_HUB_OFFLINE", None)
        else:
            os.environ["HF_HUB_OFFLINE"] = prev


def _is_cache_miss_error(exc: Exception) -> bool:
    name = type(exc).__name__.lower()
    if "localentrynotfound" in name or isinstance(exc, FileNotFoundError):
        return True
    msg = str(exc).lower()
    return any(
        tok in msg
        for tok in (
            "local_files_only",
            "offline mode",
            "cannot find the requested files",
            "could not find",
            "could not find model",
            "could not load model",
            "from any source",
            "cache_dir",
            "no cached",
            "snapshot",
        )
    )


def _init_fastembed_local_first(cls, model_name: str, **kwargs):
    """Load a fastembed model from persistent local cache first; only hit HF Hub on cache miss."""
    MODELS_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    kwargs.setdefault("cache_dir", str(MODELS_CACHE_DIR))
    accepts_local_only = False
    try:
        sig = inspect.signature(cls.__init__)
        accepts_local_only = "local_files_only" in sig.parameters or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        )
    except (TypeError, ValueError):
        accepts_local_only = False

    def _attempt(local_only: bool):
        call_kwargs = dict(kwargs)
        if local_only and accepts_local_only:
            call_kwargs["local_files_only"] = True
        with _hf_offline_guard(local_only):
            return cls(model_name=model_name, **call_kwargs)

    try:
        return _attempt(local_only=True)
    except Exception as exc:
        if not _is_cache_miss_error(exc):
            raise
        return _attempt(local_only=False)


def model():
    global _model
    with _model_lock:
        if _model is None:
            from fastembed import TextEmbedding
            # Limit worker threads to 2 and cap ONNX CPU arena growth so
            # long batch embeds stay well within bounded RAM.
            try:
                _model = _init_fastembed_local_first(
                    TextEmbedding,
                    MODEL_NAME,
                    threads=2,
                    providers=[
                        (
                            "CPUExecutionProvider",
                            {
                                "arena_extend_strategy": "kSameAsRequested",
                                "enable_cpu_mem_arena": False,
                            },
                        )
                    ],
                )
            except Exception:
                _model = _init_fastembed_local_first(TextEmbedding, MODEL_NAME, threads=2)
            try:
                from .ram_telemetry import log_ram_event
                log_ram_event("onnx_load", extra={"model": MODEL_NAME})
            except Exception:
                pass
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
                try:
                    _reranker = _init_fastembed_local_first(
                        TextCrossEncoder,
                        RERANKER_MODEL_NAME,
                        threads=2,
                        providers=[
                            (
                                "CPUExecutionProvider",
                                {
                                    "arena_extend_strategy": "kSameAsRequested",
                                    "enable_cpu_mem_arena": False,
                                },
                            )
                        ],
                    )
                except Exception:
                    _reranker = _init_fastembed_local_first(TextCrossEncoder, RERANKER_MODEL_NAME, threads=2)
            except Exception as e:
                print(f"[embed] Cross-encoder reranker unavailable ({e}); using RRF scores.")
                _reranker_unavailable = True
                return None
        _schedule_unload()
        return _reranker


def rerank_texts(query: str, documents: list[str]) -> list[float] | None:
    """Return cross-encoder relevance scores aligned to `documents`, or None on fallback."""
    global _active_inferences
    if not query or not documents:
        return None
    with _model_lock:
        rr = reranker()
        if rr is None:
            return None
        _active_inferences += 1
    try:
        scores = list(rr.rerank(query, documents))
        return [float(s) for s in scores]
    except Exception as e:
        print(f"[embed] Rerank failed ({e}); falling back to RRF.")
        return None
    finally:
        with _model_lock:
            _active_inferences = max(0, _active_inferences - 1)
        _schedule_unload()


def embed_texts(texts):
    global _active_inferences
    texts_list = list(texts) if texts is not None else []
    if not texts_list:
        return np.zeros((0, 384), dtype=np.float32)

    use_subprocess = (
        os.environ.get("CHAT_CONTEXT_IN_PROCESS_EMBED") != "1"
        and _model is None
        and "PYTEST_CURRENT_TEST" not in os.environ
    )
    if use_subprocess:
        with _model_lock:
            _active_inferences += 1
        try:
            w_out = _embed_via_worker(texts_list)
        finally:
            with _model_lock:
                _active_inferences = max(0, _active_inferences - 1)
        if w_out is not None:
            _schedule_unload()
            return w_out

    with _model_lock:
        emb_model = model()
        _active_inferences += 1
    try:
        # Bucket by string length so short chunks are not padded to 512 tokens,
        # and run bounded ONNX micro-batches (batch_size=8) in slices of 32.
        n = len(texts_list)
        order = sorted(range(n), key=lambda i: len(texts_list[i]))
        out = np.empty((n, 384), dtype=np.float32)
        for s in range(0, n, 32):
            _schedule_unload()
            sub_idx = order[s : s + 32]
            sub_texts = [texts_list[i] for i in sub_idx]
            vecs = np.array(list(emb_model.embed(sub_texts, batch_size=8)), dtype=np.float32)
            if vecs.size == 0:
                out[sub_idx] = 0.0
                continue
            if vecs.ndim == 1:
                vecs = vecs.reshape(1, -1)
            if not np.all(np.isfinite(vecs)):
                vecs = np.where(np.isfinite(vecs), vecs, np.float32(0.0))
            norms = np.linalg.norm(vecs, axis=1, keepdims=True)
            out[sub_idx] = vecs / np.clip(norms, 1e-9, None)
        return out
    finally:
        with _model_lock:
            _active_inferences = max(0, _active_inferences - 1)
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


_CHUNK_CACHE_MAX = 35000
_CHUNK_CACHE_PRUNE = 5000


def _ensure_chunk_emb_cache(con) -> None:
    con.execute(
        "CREATE TABLE IF NOT EXISTS chunk_emb_cache ("
        "sha256 BLOB PRIMARY KEY, "
        "emb BLOB NOT NULL, "
        "ts REAL NOT NULL"
        ")"
    )


def stash_chunk_embeddings_cache(con, pairs: list[tuple[str, bytes | memoryview | None]]) -> None:
    """Persist chunk text SHA-256 -> compact 388B int8_sym_v1 embeddings before deletion."""
    if not pairs:
        return
    _ensure_chunk_emb_cache(con)
    now_ts = time.time()
    rows: list[tuple[bytes, bytes, float]] = []
    for txt, emb in pairs:
        if not txt or emb is None:
            continue
        raw = bytes(emb)
        ln = len(raw)
        if ln == 388:
            compact = raw
        elif ln in (386, 1536, 768, 384):
            try:
                compact = encode_emb_i8(decode_emb_blob(raw))
            except Exception:
                continue
        else:
            continue
        sha = hashlib.sha256(txt.encode("utf-8", "replace")).digest()
        rows.append((sha, compact, now_ts))
    for off in range(0, len(rows), 500):
        con.executemany(
            "INSERT OR REPLACE INTO chunk_emb_cache(sha256, emb, ts) VALUES(?, ?, ?)",
            rows[off : off + 500],
        )


def lookup_chunk_embeddings_cache(con, shas: list[bytes]) -> dict[bytes, bytes]:
    """Look up previously computed chunk embeddings by SHA-256 text digest."""
    if not shas:
        return {}
    _ensure_chunk_emb_cache(con)
    uniq = list(dict.fromkeys(shas))
    found: dict[bytes, bytes] = {}
    for off in range(0, len(uniq), 500):
        batch = uniq[off : off + 500]
        ph = ",".join("?" for _ in batch)
        for r in con.execute(
            f"SELECT sha256, emb FROM chunk_emb_cache WHERE sha256 IN ({ph})",
            batch,
        ).fetchall():
            found[bytes(r[0])] = bytes(r[1])
    return found


def delete_chat_chunks(
    con,
    chat_id: str,
    *,
    has_ce: bool | None = None,
    has_fts: bool | None = None,
    has_chunk_hashes: bool | None = None,
) -> None:
    """Incrementally remove a chat's chunks across chunks_fts, chunk_embeddings, chunk_hashes, and chunks."""
    if has_ce is None:
        has_ce = (
            con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chunk_embeddings'").fetchone()
            is not None
        )
    if has_ce:
        old_rows = con.execute(
            "SELECT c.id, c.text, c.chat_id, COALESCE(ce.emb, c.emb) "
            "FROM chunks c LEFT JOIN chunk_embeddings ce ON ce.chunk_id = c.id "
            "WHERE c.chat_id=?",
            (chat_id,),
        ).fetchall()
    else:
        old_rows = con.execute(
            "SELECT id, text, chat_id, emb FROM chunks WHERE chat_id=?",
            (chat_id,),
        ).fetchall()
    if old_rows:
        if has_fts is None:
            has_fts = (
                con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chunks_fts'").fetchone()
                is not None
            )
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
        try:
            stash_chunk_embeddings_cache(
                con,
                [(texts.get(int(r[0]), ""), r[3]) for r in old_rows if r[3] is not None],
            )
        except Exception:
            pass
        if has_fts:
            con.executemany(
                "INSERT INTO chunks_fts(chunks_fts, rowid, text, chat_id) VALUES('delete', ?, ?, ?)",
                [(int(r[0]), texts.get(int(r[0]), ""), r[2]) for r in old_rows],
            )
        id_params = [(int(r[0]),) for r in old_rows]
        if has_ce:
            con.executemany("DELETE FROM chunk_embeddings WHERE chunk_id=?", id_params)
        if has_chunk_hashes is None:
            has_chunk_hashes = (
                con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chunk_hashes'").fetchone()
                is not None
            )
        if has_chunk_hashes:
            con.executemany("DELETE FROM chunk_hashes WHERE chunk_id=?", id_params)
        con.execute("DELETE FROM chunks WHERE chat_id=?", (chat_id,))


def insert_chat_chunks(
    con,
    chat_id: str,
    chs: list[str],
    cvecs: np.ndarray,
    spans: list[tuple[int, int, int, int]] | None = None,
    *,
    has_ce: bool | None = None,
    has_fts: bool | None = None,
    has_chunk_hashes: bool | None = None,
    has_span_cols: bool | None = None,
) -> None:
    """Incrementally insert a chat's chunks into chunks (388B int8_sym_v1 emb or chunk_embeddings) and chunks_fts."""
    if has_ce is None:
        has_ce = (
            con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chunk_embeddings'").fetchone()
            is not None
        )
    if has_span_cols is None:
        cols = {r[1] for r in con.execute("PRAGMA table_info(chunks)").fetchall()}
        has_span_cols = {"m_start", "c_start", "m_end", "c_end"}.issubset(cols)
    delete_chat_chunks(con, chat_id, has_ce=has_ce, has_fts=has_fts, has_chunk_hashes=has_chunk_hashes)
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
                (chat_id, i, compress_text(c), chunk_emb),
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
        slices = []
        sha_to_text: dict[bytes, str] = {}
        for cid, chs, sp in pending_items:
            c_shas = [hashlib.sha256(c.encode("utf-8", "replace")).digest() for c in chs]
            for c, sh in zip(chs, c_shas):
                if sh not in sha_to_text:
                    sha_to_text[sh] = c
            slices.append((cid, chs, sp, c_shas))

        has_cache_tbl = (
            con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chunk_emb_cache'").fetchone()
            is not None
        )
        cached_blobs = lookup_chunk_embeddings_cache(con, list(sha_to_text.keys())) if has_cache_tbl else {}
        missing_shas = [sh for sh in sha_to_text if sh not in cached_blobs]
        if missing_shas:
            for b in range(0, len(missing_shas), 64):
                b_shas = missing_shas[b : b + 64]
                b_vecs = embed_texts([sha_to_text[sh] for sh in b_shas])
                _ensure_chunk_emb_cache(con)
                now_ts = time.time()
                cache_rows: list[tuple[bytes, bytes, float]] = []
                for k_i, sh in enumerate(b_shas):
                    blob = encode_emb_i8(b_vecs[k_i])
                    cached_blobs[sh] = blob
                    cache_rows.append((sh, blob, now_ts))
                from .db import CHATS_WRITE_LOCK
                with CHATS_WRITE_LOCK:
                    _ensure_chunk_emb_cache(con)
                    con.executemany(
                        "INSERT OR REPLACE INTO chunk_emb_cache(sha256, emb, ts) VALUES(?, ?, ?)",
                        cache_rows,
                    )
                    con.commit()

        from .db import CHATS_WRITE_LOCK
        with CHATS_WRITE_LOCK:
            _tbls = {str(x[0]) for x in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            _h_ce = "chunk_embeddings" in _tbls
            _h_fts = "chunks_fts" in _tbls
            _h_ch = "chunk_hashes" in _tbls
            _c_cols = {x[1] for x in con.execute("PRAGMA table_info(chunks)").fetchall()}
            _h_span = {"m_start", "c_start", "m_end", "c_end"}.issubset(_c_cols)
            for cid, chs, sp, c_shas in slices:
                cvecs, _valid = decode_emb_batch([cached_blobs[sh] for sh in c_shas])
                insert_chat_chunks(
                    con, cid, chs, cvecs, spans=sp,
                    has_ce=_h_ce, has_fts=_h_fts, has_chunk_hashes=_h_ch, has_span_cols=_h_span,
                )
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
            from .db import CHATS_WRITE_LOCK
            with CHATS_WRITE_LOCK:
                delete_chat_chunks(con, cid)
                con.execute("UPDATE chats SET emb=? WHERE id=?", (b"", cid))
                con.commit()
            embedded_count += 1
            if progress is not None:
                progress["done"] = embedded_count
            continue
        pending_items.append((cid, chunks, spans))
        pending_chunks_total += len(chunks)
        if pending_chunks_total >= 64:
            _flush_pending()

    _flush_pending()
    try:
        has_cache_tbl = (
            con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chunk_emb_cache'").fetchone()
            is not None
        )
        if has_cache_tbl:
            cache_cnt = int(con.execute("SELECT count(*) FROM chunk_emb_cache").fetchone()[0])
            if cache_cnt > _CHUNK_CACHE_MAX:
                from .db import CHATS_WRITE_LOCK
                with CHATS_WRITE_LOCK:
                    con.execute(
                        "DELETE FROM chunk_emb_cache WHERE rowid IN "
                        "(SELECT rowid FROM chunk_emb_cache ORDER BY ts ASC LIMIT ?)",
                        (_CHUNK_CACHE_PRUNE,),
                    )
                    con.commit()
    except Exception:
        pass
    if progress is not None:
        progress["done"] = len(rows)
    if since_notify > 0 and on_batch is not None:
        on_batch()
    if embedded_count > 0:
        try:
            con.execute("PRAGMA wal_checkpoint(PASSIVE)")
        except Exception:
            pass
        gc.collect()
    return embedded_count


def _vectors_db_key(con) -> str:
    try:
        rows = con.execute("PRAGMA database_list").fetchall()
        for r in rows:
            if len(r) >= 3 and r[1] == "main":
                p = str(r[2] or "")
                return p if p else f"mem:{id(con)}"
    except Exception:
        pass
    return f"con:{id(con)}"


_vectors_cache = {"db_key": None, "rev": None, "ids": [], "mat": None}
_vectors_lock = threading.Lock()


def invalidate_vectors_cache():
    global _vectors_cache
    with _vectors_lock:
        _vectors_cache = {"db_key": None, "rev": None, "ids": [], "mat": None}


def load_chat_vectors(con, rev=None):
    """Load all valid chat embeddings (388, 386, 1536, 768, or 384 bytes) as float32 (N, 384)."""
    global _vectors_cache
    db_key = _vectors_db_key(con)
    with _vectors_lock:
        if (
            rev is not None
            and _vectors_cache.get("db_key") == db_key
            and _vectors_cache["rev"] == rev
            and _vectors_cache["mat"] is not None
        ):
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
            _vectors_cache = {"db_key": db_key, "rev": rev, "ids": ids, "mat": mat}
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
