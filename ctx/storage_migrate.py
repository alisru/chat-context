"""Database storage migration & optimization engine for Chat Context v2.3.0.

Migrates float32 chunk embeddings to 388-byte per-vector symmetric int8 (`int8_sym_v1`),
optionally splits embeddings into `chunk_embeddings`, optionally zlib-compresses
`messages.text`, optionally deduplicates `chunks.text` via span pointers, prunes KG
edges when supported, optimizes FTS5 indexes, and compacts SQLite to 16KB pages with
incremental auto-vacuum.
"""
from __future__ import annotations

import argparse
import gc
import inspect
import json
import shutil
import sqlite3
import sys
from pathlib import Path

import numpy as np

from .db import CHATS_WRITE_LOCK, DB_PATH
from .embed import chunk_messages_with_spans
from .storage_codec import (
    EMB_BYTES_F32,
    compress_text,
    decode_emb_batch,
    decode_emb_blob,
    decompress_text,
    encode_emb_i8,
)

BATCH_SIZE = 5000

CHUNK_EMBEDDINGS_SCHEMA = """
CREATE TABLE IF NOT EXISTS chunk_embeddings (
    chunk_id INTEGER PRIMARY KEY REFERENCES chunks(id) ON DELETE CASCADE,
    emb BLOB NOT NULL
);
"""


def _db_disk_bytes(db_path: Path) -> int:
    total = db_path.stat().st_size if db_path.exists() else 0
    wal_path = Path(f"{db_path}-wal")
    if wal_path.exists():
        total += wal_path.stat().st_size
    return total


def _table_exists(con: sqlite3.Connection, name: str) -> bool:
    row = con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (name,),
    ).fetchone()
    return row is not None


def _migrate_chunks_embeddings_quantize(con: sqlite3.Connection, dry_run: bool) -> int:
    """Quantize 1536-byte float32 embeddings in `chunks` (and `chunk_embeddings`) to 388-byte int8_sym_v1."""
    migrated = 0

    if _table_exists(con, "chunks"):
        if dry_run:
            migrated += int(
                con.execute(
                    "SELECT count(*) FROM chunks WHERE emb IS NOT NULL AND length(emb) = ?",
                    (EMB_BYTES_F32,),
                ).fetchone()[0]
            )
        else:
            last_id = -1
            while True:
                rows = con.execute(
                    "SELECT id, emb FROM chunks "
                    "WHERE id > ? AND emb IS NOT NULL AND length(emb) = ? "
                    "ORDER BY id LIMIT ?",
                    (last_id, EMB_BYTES_F32, BATCH_SIZE),
                ).fetchall()
                if not rows:
                    break
                updates: list[tuple[bytes, int]] = []
                for cid, blob in rows:
                    vec = decode_emb_blob(blob)
                    updates.append((encode_emb_i8(vec), cid))
                    last_id = cid
                con.executemany("UPDATE chunks SET emb = ? WHERE id = ?", updates)
                con.commit()
                migrated += len(updates)

    if _table_exists(con, "chunk_embeddings"):
        if dry_run:
            migrated += int(
                con.execute(
                    "SELECT count(*) FROM chunk_embeddings WHERE emb IS NOT NULL AND length(emb) = ?",
                    (EMB_BYTES_F32,),
                ).fetchone()[0]
            )
        else:
            last_id = -1
            while True:
                rows = con.execute(
                    "SELECT chunk_id, emb FROM chunk_embeddings "
                    "WHERE chunk_id > ? AND emb IS NOT NULL AND length(emb) = ? "
                    "ORDER BY chunk_id LIMIT ?",
                    (last_id, EMB_BYTES_F32, BATCH_SIZE),
                ).fetchall()
                if not rows:
                    break
                updates_ce: list[tuple[bytes, int]] = []
                for cid, blob in rows:
                    vec = decode_emb_blob(blob)
                    updates_ce.append((encode_emb_i8(vec), cid))
                    last_id = cid
                con.executemany(
                    "UPDATE chunk_embeddings SET emb = ? WHERE chunk_id = ?",
                    updates_ce,
                )
                con.commit()
                migrated += len(updates_ce)

    return migrated


def _split_chunk_embeddings(
    con: sqlite3.Connection,
    dry_run: bool,
    *,
    quantize_inline: bool = False,
) -> tuple[int, int]:
    """Move non-null `chunks.emb` blobs into `chunk_embeddings(chunk_id, emb)` in batches of 5,000.

    When ``quantize_inline=True``, 1536-byte float32 embeddings are quantized to 388-byte
    int8_sym_v1 in the same pass before inserting into ``chunk_embeddings`` (avoiding 3x write
    amplification on ``chunks``). Returns ``(moved_count, quantized_count)``.
    """
    if not _table_exists(con, "chunks"):
        return 0, 0
    if dry_run:
        moved_est = int(
            con.execute(
                "SELECT count(*) FROM chunks WHERE emb IS NOT NULL AND length(emb) > 0"
            ).fetchone()[0]
        )
        quant_est = 0
        if quantize_inline:
            quant_est += int(
                con.execute(
                    "SELECT count(*) FROM chunks WHERE emb IS NOT NULL AND length(emb) = ?",
                    (EMB_BYTES_F32,),
                ).fetchone()[0]
            )
            if _table_exists(con, "chunk_embeddings"):
                quant_est += int(
                    con.execute(
                        "SELECT count(*) FROM chunk_embeddings WHERE emb IS NOT NULL AND length(emb) = ?",
                        (EMB_BYTES_F32,),
                    ).fetchone()[0]
                )
        return moved_est, quant_est

    con.execute(CHUNK_EMBEDDINGS_SCHEMA)
    con.commit()
    moved = 0
    quantized = 0
    last_id = -1
    while True:
        rows = con.execute(
            "SELECT id, emb FROM chunks "
            "WHERE id > ? AND emb IS NOT NULL AND length(emb) > 0 "
            "ORDER BY id LIMIT ?",
            (last_id, BATCH_SIZE),
        ).fetchall()
        if not rows:
            break
        inserts = []
        clears = []
        for cid, blob in rows:
            out_blob = blob
            if quantize_inline and len(blob) == EMB_BYTES_F32:
                out_blob = encode_emb_i8(decode_emb_blob(blob))
                quantized += 1
            inserts.append((cid, out_blob))
            clears.append((cid,))
            last_id = cid
        con.executemany(
            "INSERT OR REPLACE INTO chunk_embeddings(chunk_id, emb) VALUES(?, ?)",
            inserts,
        )
        con.executemany("UPDATE chunks SET emb = NULL WHERE id = ?", clears)
        con.commit()
        moved += len(inserts)

    if quantize_inline and _table_exists(con, "chunk_embeddings"):
        last_ce_id = -1
        while True:
            ce_rows = con.execute(
                "SELECT chunk_id, emb FROM chunk_embeddings "
                "WHERE chunk_id > ? AND emb IS NOT NULL AND length(emb) = ? "
                "ORDER BY chunk_id LIMIT ?",
                (last_ce_id, EMB_BYTES_F32, BATCH_SIZE),
            ).fetchall()
            if not ce_rows:
                break
            updates_ce: list[tuple[bytes, int]] = []
            for cid, blob in ce_rows:
                updates_ce.append((encode_emb_i8(decode_emb_blob(blob)), cid))
                last_ce_id = cid
            con.executemany(
                "UPDATE chunk_embeddings SET emb = ? WHERE chunk_id = ?",
                updates_ce,
            )
            con.commit()
            quantized += len(updates_ce)

    return moved, quantized


def _compress_messages(con: sqlite3.Connection, dry_run: bool) -> int:
    """Losslessly zlib-compress `messages.text` rows >= 128 bytes when smaller than UTF-8."""
    if not _table_exists(con, "messages"):
        return 0
    compressed = 0
    last_rowid = -1
    while True:
        rows = con.execute(
            "SELECT rowid, text FROM messages "
            "WHERE rowid > ? AND typeof(text) = 'text' AND length(CAST(text AS BLOB)) >= 128 "
            "ORDER BY rowid LIMIT ?",
            (last_rowid, BATCH_SIZE),
        ).fetchall()
        if not rows:
            break
        updates: list[tuple[bytes, int]] = []
        for rid, txt in rows:
            last_rowid = rid
            comp = compress_text(txt)
            if isinstance(comp, bytes):
                if dry_run:
                    compressed += 1
                else:
                    updates.append((comp, rid))
        if not dry_run and updates:
            con.executemany("UPDATE messages SET text = ? WHERE rowid = ?", updates)
            con.commit()
            compressed += len(updates)
    return compressed


def _dedup_chunks(con: sqlite3.Connection, dry_run: bool) -> int:
    """Populate span pointers on `chunks` and clear redundant `chunks.text` when exact match verified."""
    if not _table_exists(con, "chunks") or not _table_exists(con, "messages"):
        return 0

    cols = {r[1] for r in con.execute("PRAGMA table_info(chunks)")}
    if not dry_run:
        # Drop any legacy FTS triggers on chunks so clearing chunks.text never wipes chunks_fts
        con.execute("DROP TRIGGER IF EXISTS chunks_ai")
        con.execute("DROP TRIGGER IF EXISTS chunks_ad")
        con.execute("DROP TRIGGER IF EXISTS chunks_au")
        for col in ("m_start", "c_start", "m_end", "c_end"):
            if col not in cols:
                con.execute(f"ALTER TABLE chunks ADD COLUMN {col} INTEGER")
        con.commit()

    chat_rows = con.execute(
        "SELECT DISTINCT c.chat_id, COALESCE(ch.title, '') "
        "FROM chunks c LEFT JOIN chats ch ON ch.id = c.chat_id "
        "WHERE c.text IS NOT NULL AND c.text != ''"
    ).fetchall()

    deduped = 0
    pending_updates: list[tuple[int, int, int, int, int]] = []
    for chat_id, title in chat_rows:
        chunk_rows = con.execute(
            "SELECT id, idx, text FROM chunks WHERE chat_id = ? ORDER BY idx",
            (chat_id,),
        ).fetchall()
        if not chunk_rows:
            continue
        msg_rows = con.execute(
            "SELECT idx, role, text FROM messages WHERE chat_id = ? ORDER BY idx",
            (chat_id,),
        ).fetchall()
        if not msg_rows:
            continue
        # Only dedup when message idx is contiguous 0..N-1 so span pointers match messages.idx
        if any(int(r[0]) != i for i, r in enumerate(msg_rows)):
            continue
        msgs = [(r[1], decompress_text(r[2])) for r in msg_rows]
        spanned = chunk_messages_with_spans(msgs, chat_title=title or "")
        if len(spanned) != len(chunk_rows):
            continue
        matched = True
        chat_updates = []
        for (cid, _cidx, ctext), (stext, m_s, c_s, m_e, c_e) in zip(chunk_rows, spanned):
            if decompress_text(ctext) != stext:
                matched = False
                break
            chat_updates.append((m_s, c_s, m_e, c_e, cid))
        if not matched:
            continue
        if dry_run:
            deduped += len(chat_updates)
        else:
            pending_updates.extend(chat_updates)
            if len(pending_updates) >= BATCH_SIZE:
                con.executemany(
                    "UPDATE chunks SET text = '', m_start = ?, c_start = ?, m_end = ?, c_end = ? WHERE id = ?",
                    pending_updates,
                )
                con.commit()
                deduped += len(pending_updates)
                pending_updates.clear()

    if not dry_run and pending_updates:
        con.executemany(
            "UPDATE chunks SET text = '', m_start = ?, c_start = ?, m_end = ?, c_end = ? WHERE id = ?",
            pending_updates,
        )
        con.commit()
        deduped += len(pending_updates)

    return deduped


def _compress_remaining_chunks(con: sqlite3.Connection, dry_run: bool = False) -> dict:
    """Losslessly zlib-compress remaining non-empty `chunks.text` rows >= 64 bytes."""
    if not _table_exists(con, "chunks"):
        return {"chunks_compressed": 0, "bytes_saved_est": 0}
    if not dry_run:
        # Drop any legacy FTS triggers on chunks so compressing chunks.text never corrupts chunks_fts
        con.execute("DROP TRIGGER IF EXISTS chunks_ai")
        con.execute("DROP TRIGGER IF EXISTS chunks_ad")
        con.execute("DROP TRIGGER IF EXISTS chunks_au")
        con.commit()
    compressed = 0
    bytes_saved = 0
    last_id = -1
    batch = 4000
    while True:
        rows = con.execute(
            "SELECT id, text FROM chunks "
            "WHERE id > ? AND text IS NOT NULL AND typeof(text) = 'text' AND length(text) >= 64 "
            "ORDER BY id LIMIT ?",
            (last_id, batch),
        ).fetchall()
        if not rows:
            break
        updates: list[tuple[bytes, int]] = []
        for cid, txt in rows:
            last_id = int(cid)
            if not txt:
                continue
            raw_len = len(txt.encode("utf-8"))
            comp = compress_text(txt)
            if isinstance(comp, (bytes, bytearray, memoryview)) and len(comp) < raw_len:
                comp_b = bytes(comp)
                bytes_saved += raw_len - len(comp_b)
                if dry_run:
                    compressed += 1
                else:
                    updates.append((comp_b, int(cid)))
        if not dry_run and updates:
            con.executemany("UPDATE chunks SET text = ? WHERE id = ?", updates)
            con.commit()
            compressed += len(updates)
    return {"chunks_compressed": compressed, "bytes_saved_est": bytes_saved}


def _prune_kg(con: sqlite3.Connection, dry_run: bool) -> int:
    """Invoke `ctx.graph.prune_kg_edges(con)` if available."""
    if not _table_exists(con, "kg_edges") or not _table_exists(con, "kg_nodes"):
        return 0
    try:
        from . import graph as graph_mod
    except Exception:
        return 0
    prune_fn = getattr(graph_mod, "prune_kg_edges", None)
    if not callable(prune_fn):
        return 0
    if dry_run:
        try:
            sig = inspect.signature(prune_fn)
            if "dry_run" not in sig.parameters:
                return 0
        except (TypeError, ValueError):
            return 0
        res = prune_fn(con, dry_run=True)
    else:
        res = prune_fn(con)
    if isinstance(res, int):
        return res
    if isinstance(res, dict):
        if "before_edges" in res and "after_edges" in res:
            return max(0, int(res["before_edges"]) - int(res["after_edges"]))
        for k in ("pruned", "edges_pruned", "deleted", "total_pruned"):
            if k in res and isinstance(res[k], int):
                return res[k]
    return 0


def _optimize_fts(con: sqlite3.Connection, dry_run: bool) -> list[str]:
    optimized: list[str] = []
    for tbl in ("chunks_fts", "canvases_fts", "memory_notes_fts"):
        if _table_exists(con, tbl):
            if not dry_run:
                con.execute(f"INSERT INTO {tbl}({tbl}) VALUES('optimize')")
                con.commit()
            optimized.append(tbl)
    try:
        from .db import connect_canvases, is_separate_canvases_db
        if is_separate_canvases_db():
            ccon = connect_canvases()
            try:
                if _table_exists(ccon, "canvases_fts"):
                    if not dry_run:
                        ccon.execute("INSERT INTO canvases_fts(canvases_fts) VALUES('optimize')")
                        ccon.commit()
                    if "canvases_fts" not in optimized:
                        optimized.append("canvases_fts(standalone)")
            finally:
                ccon.close()
    except Exception:
        pass
    return optimized


_STAGED_SIDECAR_DIRS: set[str] = set()


def build_fractal_v7_sidecar(db_path: str | Path = DB_PATH, out_dir: str | Path | None = None) -> dict:
    """Build or rebuild the Gen-7 FractalV7PDXAdapter mmap sidecar via 20k-row streaming."""
    target = Path(db_path)
    if not target.exists():
        return {"built": False, "vectors": 0, "error": f"Database not found: {target}"}

    try:
        from .ram_telemetry import log_ram_event
        log_ram_event("v7_sidecar_build_start", extra={"db": target.name})
    except Exception:
        pass

    dest_dir = Path(out_dir) if out_dir else (target.parent / "chunks.fractal_v7")
    tmp_dir_check = dest_dir.parent / f"{dest_dir.name}.tmp"
    norm_dest = str(dest_dir.resolve()).lower()
    if norm_dest in _STAGED_SIDECAR_DIRS and tmp_dir_check.exists() and dest_dir.exists():
        return {
            "built": False,
            "staged": True,
            "restart_required": True,
            "skipped": "already_staged",
            "dir": str(tmp_dir_check),
        }
    con = sqlite3.connect(target, timeout=60)
    try:
        con.execute("PRAGMA busy_timeout = 60000")
        con.execute("PRAGMA cache_size = -16384")
        if not _table_exists(con, "chunks"):
            return {"built": False, "vectors": 0}
        has_ce = _table_exists(con, "chunk_embeddings")
        if has_ce:
            count_sql = (
                "SELECT count(*) FROM chunks c "
                "LEFT JOIN chunk_embeddings ce ON ce.chunk_id = c.id "
                "WHERE length(COALESCE(ce.emb, c.emb)) IN (388, 386, 1536, 768, 384)"
            )
            batch_sql = (
                "SELECT c.id, c.chat_id, COALESCE(ch.workspace, 'default'), COALESCE(ce.emb, c.emb) "
                "FROM chunks c "
                "LEFT JOIN chunk_embeddings ce ON ce.chunk_id = c.id "
                "LEFT JOIN chats ch ON ch.id = c.chat_id "
                "WHERE c.id > ? AND length(COALESCE(ce.emb, c.emb)) IN (388, 386, 1536, 768, 384) "
                "ORDER BY c.id ASC LIMIT 20000"
            )
        else:
            count_sql = (
                "SELECT count(*) FROM chunks c "
                "WHERE length(c.emb) IN (388, 386, 1536, 768, 384)"
            )
            batch_sql = (
                "SELECT c.id, c.chat_id, COALESCE(ch.workspace, 'default'), c.emb "
                "FROM chunks c "
                "LEFT JOIN chats ch ON ch.id = c.chat_id "
                "WHERE c.id > ? AND length(c.emb) IN (388, 386, 1536, 768, 384) "
                "ORDER BY c.id ASC LIMIT 20000"
            )

        total_n = int(con.execute(count_sql).fetchone()[0])
        if total_n <= 0:
            return {"built": False, "vectors": 0}

        vecs = np.empty((total_n, 384), dtype=np.float32)
        chunk_ids = np.empty(total_n, dtype=np.int64)
        chat_ids: list[str] = []
        workspaces: list[str] = []
        _intern = sys.intern
        write_pos = 0
        last_id = -1

        while write_pos < total_n:
            rows = con.execute(batch_sql, (last_id,)).fetchall()
            if not rows:
                break
            last_id = int(rows[-1][0])
            blobs = [r[3] for r in rows]
            f32_batch, valid_mask = decode_emb_batch(blobs)
            valid_idx = np.flatnonzero(valid_mask)
            if len(valid_idx) > 0:
                rem = total_n - write_pos
                if len(valid_idx) > rem:
                    valid_idx = valid_idx[:rem]
                k = len(valid_idx)
                vecs[write_pos : write_pos + k] = f32_batch[valid_idx]
                for offset_i, src_i in enumerate(valid_idx.tolist()):
                    row = rows[src_i]
                    chunk_ids[write_pos + offset_i] = int(row[0])
                    chat_ids.append(_intern(str(row[1] or "")))
                    workspaces.append(_intern(str(row[2] or "default")))
                write_pos += k
            del rows, blobs, f32_batch, valid_mask, valid_idx
    finally:
        con.close()

    if write_pos <= 0:
        return {"built": False, "vectors": 0}

    vecs = vecs[:write_pos]
    chunk_ids = chunk_ids[:write_pos]

    from .fractal_v7 import FractalV7PDXAdapter

    adapter = FractalV7PDXAdapter(tier="pdx74_simd", dim=384, use_c_simd=True)
    adapter.fit(vecs, chunk_ids, chat_ids, workspaces)
    tmp_dir = dest_dir.parent / f"{dest_dir.name}.tmp"
    old_dir = dest_dir.parent / f"{dest_dir.name}.old"
    if tmp_dir.exists():
        shutil.rmtree(tmp_dir, ignore_errors=True)
    adapter.save_mmap(tmp_dir)
    if dest_dir.exists():
        try:
            if old_dir.exists():
                shutil.rmtree(old_dir, ignore_errors=True)
            dest_dir.rename(old_dir)
            try:
                tmp_dir.rename(dest_dir)
            except OSError:
                try:
                    old_dir.rename(dest_dir)
                except OSError:
                    pass
                raise
            shutil.rmtree(old_dir, ignore_errors=True)
            _STAGED_SIDECAR_DIRS.discard(norm_dest)
        except OSError:
            # On Windows, live read-only mmap handles can prevent replacing the directory in place.
            # Leave tmp_dir ready and clean up on next restart/rebuild instead of throwing Errno 22.
            if norm_dest not in _STAGED_SIDECAR_DIRS:
                _STAGED_SIDECAR_DIRS.add(norm_dest)
                print(f"[storage_migrate] Active mmap holds {dest_dir} open; staged rebuild in {tmp_dir} (restart required).", flush=True)
            del vecs, chunk_ids, chat_ids, workspaces, adapter
            gc.collect()
            return {
                "built": False,
                "staged": True,
                "restart_required": True,
                "vectors": int(write_pos),
                "dir": str(tmp_dir),
                "error": "Active mmap holds existing sidecar open; staged update in .tmp (restart required)",
            }
    else:
        tmp_dir.rename(dest_dir)
        _STAGED_SIDECAR_DIRS.discard(norm_dest)
    max_cid = int(chunk_ids.max()) if write_pos > 0 else 0
    del vecs, chunk_ids, chat_ids, workspaces, adapter
    gc.collect()

    sidecar_bytes = sum(p.stat().st_size for p in dest_dir.rglob("*") if p.is_file())
    return {
        "built": True,
        "vectors": int(write_pos),
        "max_chunk_id": max_cid,
        "sidecar_bytes": int(sidecar_bytes),
        "sidecar_mb": round(sidecar_bytes / (1024 * 1024), 2),
        "dir": str(dest_dir),
    }


def optimize_database(
    db_path: str | Path,
    *,
    quantize_embeddings: bool = True,
    split_embeddings: bool = True,
    compress_messages: bool = False,
    dedup_chunks: bool = False,
    compress_chunks: bool = False,
    prune_kg: bool = True,
    fts_optimize: bool = True,
    page_size_16k: bool = True,
    build_v7_sidecar: bool = True,
    dry_run: bool = False,
) -> dict:
    """Run v2.3.0 storage optimization & migration on a Chat Context SQLite database.

    Returns a structured stats dictionary with size savings and per-stage counts.
    """
    target = Path(db_path)
    if not target.exists():
        raise FileNotFoundError(f"Database not found: {target}")

    before_bytes = _db_disk_bytes(target)

    con = sqlite3.connect(target, timeout=60)
    try:
        con.execute("PRAGMA busy_timeout = 60000")
        page_size_before = int(con.execute("PRAGMA page_size").fetchone()[0])

        embeddings_migrated = 0
        embeddings_split = 0
        if split_embeddings:
            embeddings_split, embeddings_migrated = _split_chunk_embeddings(
                con, dry_run=dry_run, quantize_inline=quantize_embeddings
            )
        elif quantize_embeddings:
            embeddings_migrated = _migrate_chunks_embeddings_quantize(con, dry_run=dry_run)

        messages_compressed = 0
        if compress_messages:
            messages_compressed = _compress_messages(con, dry_run=dry_run)

        chunks_deduped = 0
        if dedup_chunks:
            chunks_deduped = _dedup_chunks(con, dry_run=dry_run)

        chunks_compressed = 0
        chunks_compressed_bytes_saved = 0
        if compress_chunks:
            c_res = _compress_remaining_chunks(con, dry_run=dry_run)
            chunks_compressed = int(c_res.get("chunks_compressed", 0))
            chunks_compressed_bytes_saved = int(c_res.get("bytes_saved_est", 0))

        kg_pruned = 0
        if prune_kg:
            kg_pruned = _prune_kg(con, dry_run=dry_run)

        fts_optimized: list[str] = []
        if fts_optimize:
            fts_optimized = _optimize_fts(con, dry_run=dry_run)

        if not dry_run:
            con.commit()
            con.isolation_level = None  # autocommit required for PRAGMA journal_mode / VACUUM
            orig_jm = str(con.execute("PRAGMA journal_mode").fetchone()[0]).lower()
            current_ps = int(con.execute("PRAGMA page_size").fetchone()[0])
            did_change_ps = False
            if not CHATS_WRITE_LOCK.acquire(blocking=False):
                print("[storage_migrate] Warning: CHATS_WRITE_LOCK busy; skipping journal_mode/VACUUM.", file=sys.stderr, flush=True)
            else:
                try:
                    if page_size_16k and current_ps != 16384:
                        try:
                            if orig_jm == "wal":
                                con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                            jm_row = con.execute("PRAGMA journal_mode=DELETE").fetchone()
                            if jm_row and str(jm_row[0]).lower() == "delete":
                                con.execute("PRAGMA page_size=16384")
                                con.execute("PRAGMA auto_vacuum=INCREMENTAL")
                                con.execute("VACUUM")
                                did_change_ps = True
                        except sqlite3.OperationalError:
                            pass
                        finally:
                            if orig_jm == "wal":
                                try:
                                    con.execute("PRAGMA journal_mode=WAL")
                                except Exception as jm_err:
                                    print(f"[storage_migrate] Warning: failed to restore journal_mode=WAL: {jm_err}", file=sys.stderr, flush=True)
                    if not did_change_ps and (
                        embeddings_migrated > 0
                        or embeddings_split > 0
                        or messages_compressed > 0
                        or chunks_deduped > 0
                        or chunks_compressed > 0
                        or kg_pruned > 0
                    ):
                        try:
                            free_bytes = shutil.disk_usage(target.parent).free
                        except OSError:
                            free_bytes = -1
                        if free_bytes >= 0 and free_bytes < int(before_bytes * 2.1):
                            print(f"[storage_migrate] Warning: skipping VACUUM due to low free disk space ({free_bytes} < {int(before_bytes * 2.1)} bytes).", file=sys.stderr, flush=True)
                        else:
                            try:
                                con.execute("VACUUM")
                                if orig_jm == "wal":
                                    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                            except sqlite3.OperationalError as vac_err:
                                print(f"[storage_migrate] Warning: VACUUM deferred ({vac_err}).", file=sys.stderr, flush=True)
                finally:
                    CHATS_WRITE_LOCK.release()

        page_size_after = int(con.execute("PRAGMA page_size").fetchone()[0])
    except Exception:
        if con.in_transaction:
            try:
                con.rollback()
            except Exception:
                pass
        raise
    finally:
        con.close()

    v7_stats: dict = {"built": False}
    if not dry_run and build_v7_sidecar:
        v7_stats = build_fractal_v7_sidecar(target)

    after_bytes = _db_disk_bytes(target)
    before_mb = round(before_bytes / (1024 * 1024), 4)
    after_mb = round(after_bytes / (1024 * 1024), 4)
    saved_bytes = before_bytes - after_bytes
    saved_mb = round(saved_bytes / (1024 * 1024), 4)
    saved_pct = round((saved_bytes / before_bytes) * 100.0, 2) if before_bytes > 0 else 0.0

    return {
        "db_path": str(target),
        "dry_run": dry_run,
        "before_mb": before_mb,
        "after_mb": after_mb,
        "saved_mb": saved_mb,
        "saved_pct": saved_pct,
        "embeddings_migrated": embeddings_migrated,
        "embeddings_split": embeddings_split,
        "messages_compressed": messages_compressed,
        "chunks_deduped": chunks_deduped,
        "chunks_compressed": chunks_compressed,
        "chunks_compressed_bytes_saved_est": chunks_compressed_bytes_saved,
        "kg_pruned": kg_pruned,
        "fts_optimized": fts_optimized,
        "page_size_before": page_size_before,
        "page_size_after": page_size_after,
        "fractal_v7_sidecar": v7_stats,
    }


def _build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m ctx.storage_migrate",
        description="Optimize & migrate a Chat Context SQLite database to v2.3.0 storage format.",
    )
    p.add_argument("--db", type=Path, default=DB_PATH, help="Path to SQLite database (default: data/chats.sqlite)")
    p.add_argument("--no-quantize", action="store_true", help="Skip float32 -> int8_sym_v1 embedding quantization")
    p.add_argument("--no-split", action="store_true", help="Keep embeddings in chunks.emb instead of chunk_embeddings")
    p.add_argument("--compress-messages", action="store_true", help="Losslessly zlib-compress messages.text rows")
    p.add_argument("--dedup-chunks", action="store_true", help="Replace redundant chunks.text with message span pointers")
    p.add_argument("--compress-chunks", action="store_true", help="Losslessly zlib-compress remaining non-empty chunks.text rows >= 64 bytes")
    p.add_argument("--no-prune-kg", action="store_true", help="Skip KG edge pruning")
    p.add_argument("--no-fts-optimize", action="store_true", help="Skip FTS5 optimize")
    p.add_argument("--no-page-size-16k", action="store_true", help="Skip 16KB page_size + incremental auto_vacuum VACUUM")
    p.add_argument("--dry-run", action="store_true", help="Estimate counts without modifying the database")
    return p


def main(argv: list[str] | None = None) -> int:
    args = _build_arg_parser().parse_args(argv)
    stats = optimize_database(
        args.db,
        quantize_embeddings=not args.no_quantize,
        split_embeddings=not args.no_split,
        compress_messages=args.compress_messages,
        dedup_chunks=args.dedup_chunks,
        compress_chunks=args.compress_chunks,
        prune_kg=not args.no_prune_kg,
        fts_optimize=not args.no_fts_optimize,
        page_size_16k=not args.no_page_size_16k,
        dry_run=args.dry_run,
    )
    print(json.dumps(stats, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
