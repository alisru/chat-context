"""Embedding-Model Provenance & Atomic Dual-Index Guard for Chat Context v2.0.0.

Provides:
- Model provenance tracking in ``index_meta`` to prevent silent mixed vector spaces.
- Content-addressed chunk tracking in ``chunk_hashes`` (SHA-256 + model_id).
- Atomic dual-index replacement across ``chunks``, external-content ``chunks_fts``,
  and ``chunk_hashes`` inside a single SQLite transaction (or savepoint).
- Dual-index integrity auditing and orphan repair.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import sqlite3
from typing import Any

from .storage_codec import compress_text, decompress_text

META_MODEL_ID = "embedding_model_id"
META_VECTOR_DIM = "embedding_vector_dim"
META_QUANT_SCHEME = "embedding_quant_scheme"
META_GUARD_VERSION = "index_guard_version"
GUARD_VERSION = "2.0.0"

_SAVEPOINT_NAME = "ctx_index_guard_sp"


def _utc_now_iso() -> str:
    """Return the current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _sha256_text(text: str) -> str:
    """Return the lowercase hex SHA-256 digest of UTF-8 encoded text."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class ModelProvenance:
    """Snapshot of the embedding model provenance stored in ``index_meta``."""

    model_id: str
    vector_dim: int | None
    quant_scheme: str
    updated_at: str | None = None

    @property
    def is_recorded(self) -> bool:
        return bool(self.model_id) and self.vector_dim is not None


class _TransactionScope:
    """Manage a ``BEGIN IMMEDIATE`` transaction or nested ``SAVEPOINT``."""

    def __init__(self, con: sqlite3.Connection) -> None:
        self._con = con
        self._use_savepoint = False
        self._sp_name = f"{_SAVEPOINT_NAME}_{id(self)}"

    def __enter__(self) -> _TransactionScope:
        if self._con.in_transaction:
            self._use_savepoint = True
            self._con.execute(f"SAVEPOINT {self._sp_name}")
        else:
            self._use_savepoint = False
            self._con.execute("BEGIN IMMEDIATE")
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if exc_type is not None:
            if self._use_savepoint:
                if self._con.in_transaction:
                    self._con.execute(f"ROLLBACK TO SAVEPOINT {self._sp_name}")
                    self._con.execute(f"RELEASE SAVEPOINT {self._sp_name}")
            else:
                if self._con.in_transaction:
                    self._con.execute("ROLLBACK")
        else:
            if self._use_savepoint:
                self._con.execute(f"RELEASE SAVEPOINT {self._sp_name}")
            else:
                if self._con.in_transaction:
                    self._con.execute("COMMIT")


class IndexProvenanceGuard:
    """Guards embedding-model provenance and keeps ``chunks`` + ``chunks_fts`` atomic."""

    def __init__(self, con: sqlite3.Connection) -> None:
        self.con = con

    def ensure_schema(self) -> None:
        """Idempotently create ``index_meta`` and ``chunk_hashes`` tables and indexes."""
        with _TransactionScope(self.con):
            self.con.execute(
                """
                CREATE TABLE IF NOT EXISTS index_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            self.con.execute(
                """
                CREATE TABLE IF NOT EXISTS chunk_hashes (
                    chunk_id INTEGER PRIMARY KEY,
                    chat_id TEXT NOT NULL,
                    sha256 TEXT NOT NULL,
                    model_id TEXT DEFAULT '',
                    updated_at TEXT NOT NULL
                )
                """
            )
            self.con.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_chunk_hashes_chat_id
                ON chunk_hashes(chat_id)
                """
            )
            self.con.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_chunk_hashes_model_id
                ON chunk_hashes(model_id)
                """
            )
            now = _utc_now_iso()
            self.con.execute(
                """
                INSERT INTO index_meta (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = excluded.updated_at
                """,
                (META_GUARD_VERSION, GUARD_VERSION, now),
            )

    def _read_provenance(self) -> ModelProvenance:
        if not self._table_exists("index_meta"):
            return ModelProvenance(model_id="", vector_dim=None, quant_scheme="", updated_at=None)
        rows = self.con.execute(
            """
            SELECT key, value, updated_at
            FROM index_meta
            WHERE key IN (?, ?, ?)
            """,
            (META_MODEL_ID, META_VECTOR_DIM, META_QUANT_SCHEME),
        ).fetchall()

        meta: dict[str, tuple[str, str]] = {
            str(r[0]): (str(r[1]), str(r[2])) for r in rows
        }

        model_id = meta[META_MODEL_ID][0] if META_MODEL_ID in meta else ""
        quant_scheme = meta[META_QUANT_SCHEME][0] if META_QUANT_SCHEME in meta else ""

        vector_dim: int | None = None
        if META_VECTOR_DIM in meta:
            try:
                vector_dim = int(meta[META_VECTOR_DIM][0])
            except ValueError:
                vector_dim = None

        updated_at = (
            meta[META_MODEL_ID][1]
            if META_MODEL_ID in meta
            else (meta[META_VECTOR_DIM][1] if META_VECTOR_DIM in meta else None)
        )
        return ModelProvenance(
            model_id=model_id,
            vector_dim=vector_dim,
            quant_scheme=quant_scheme,
            updated_at=updated_at,
        )

    def record_model_provenance(
        self,
        model_id: str,
        vector_dim: int,
        quant_scheme: str = "int8",
    ) -> dict[str, Any]:
        """Record embedding model provenance in ``index_meta``."""
        if not isinstance(model_id, str) or not model_id.strip():
            raise ValueError("model_id must be a non-empty string")
        if not isinstance(vector_dim, int) or isinstance(vector_dim, bool) or vector_dim <= 0:
            raise ValueError("vector_dim must be a positive integer")
        if not isinstance(quant_scheme, str) or not quant_scheme.strip():
            raise ValueError("quant_scheme must be a non-empty string")

        model_id = model_id.strip()
        quant_scheme = quant_scheme.strip()

        if not self._table_exists("index_meta"):
            self.ensure_schema()

        with _TransactionScope(self.con):
            prev = self._read_provenance()
            model_changed = bool(prev.model_id) and prev.model_id != model_id
            dim_changed = prev.vector_dim is not None and prev.vector_dim != vector_dim
            quant_changed = bool(prev.quant_scheme) and prev.quant_scheme != quant_scheme

            changed = model_changed or dim_changed
            rebuild_recommended = changed or quant_changed

            now = _utc_now_iso()
            entries = (
                (META_MODEL_ID, model_id, now),
                (META_VECTOR_DIM, str(vector_dim), now),
                (META_QUANT_SCHEME, quant_scheme, now),
            )
            self.con.executemany(
                """
                INSERT INTO index_meta (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = excluded.updated_at
                """,
                entries,
            )

        return {
            "changed": changed,
            "previous_model": prev.model_id,
            "current_model": model_id,
            "previous_dim": prev.vector_dim,
            "current_dim": vector_dim,
            "previous_quant": prev.quant_scheme,
            "current_quant": quant_scheme,
            "rebuild_recommended": rebuild_recommended,
        }

    def check_provenance(
        self,
        expected_model_id: str,
        expected_dim: int = 384,
    ) -> dict[str, Any]:
        """Verify stored provenance against expected model/dimension and detect stale embeddings."""
        if not isinstance(expected_model_id, str) or not expected_model_id.strip():
            raise ValueError("expected_model_id must be a non-empty string")
        if not isinstance(expected_dim, int) or isinstance(expected_dim, bool) or expected_dim <= 0:
            raise ValueError("expected_dim must be a positive integer")

        expected_model_id = expected_model_id.strip()
        stored = self._read_provenance()

        model_matches = stored.model_id == expected_model_id
        dim_matches = stored.vector_dim == expected_dim

        has_chunks = self._table_exists("chunks")
        has_hashes = self._table_exists("chunk_hashes")
        has_split_embs = self._table_exists("chunk_embeddings")

        if has_chunks and has_split_embs:
            embedded_chunks = int(
                self.con.execute(
                    """
                    SELECT COUNT(*)
                    FROM chunks c
                    LEFT JOIN chunk_embeddings ce ON ce.chunk_id = c.id
                    WHERE c.emb IS NOT NULL OR ce.chunk_id IS NOT NULL
                    """
                ).fetchone()[0]
            )
        elif has_chunks:
            embedded_chunks = int(
                self.con.execute(
                    "SELECT COUNT(*) FROM chunks WHERE emb IS NOT NULL"
                ).fetchone()[0]
            )
        else:
            embedded_chunks = 0

        if has_chunks and has_hashes:
            if has_split_embs:
                stale_embedded_chunks = int(
                    self.con.execute(
                        """
                        SELECT COUNT(*)
                        FROM chunks c
                        LEFT JOIN chunk_embeddings ce ON ce.chunk_id = c.id
                        LEFT JOIN chunk_hashes h ON h.chunk_id = c.id
                        WHERE (c.emb IS NOT NULL OR ce.chunk_id IS NOT NULL)
                          AND (h.chunk_id IS NULL OR h.model_id != ?)
                        """,
                        (expected_model_id,),
                    ).fetchone()[0]
                )
            else:
                stale_embedded_chunks = int(
                    self.con.execute(
                        """
                        SELECT COUNT(*)
                        FROM chunks c
                        LEFT JOIN chunk_hashes h ON h.chunk_id = c.id
                        WHERE c.emb IS NOT NULL
                          AND (h.chunk_id IS NULL OR h.model_id != ?)
                        """,
                        (expected_model_id,),
                    ).fetchone()[0]
                )
        else:
            stale_embedded_chunks = embedded_chunks

        mismatched_hash_models = (
            int(
                self.con.execute(
                    """
                    SELECT COUNT(*)
                    FROM chunk_hashes
                    WHERE model_id != '' AND model_id != ?
                    """,
                    (expected_model_id,),
                ).fetchone()[0]
            )
            if has_hashes
            else 0
        )

        stale_count = max(stale_embedded_chunks, mismatched_hash_models)
        if embedded_chunks > 0 and (not model_matches or not dim_matches):
            stale_count = max(stale_count, embedded_chunks)

        has_stale_embeddings = stale_count > 0
        ok = stored.is_recorded and model_matches and dim_matches and not has_stale_embeddings
        rebuild_recommended = has_stale_embeddings or (
            stored.is_recorded and (not model_matches or not dim_matches)
        )

        return {
            "ok": ok,
            "provenance_recorded": stored.is_recorded,
            "expected_model": expected_model_id,
            "stored_model": stored.model_id,
            "model_matches": model_matches,
            "expected_dim": expected_dim,
            "stored_dim": stored.vector_dim,
            "dim_matches": dim_matches,
            "stored_quant": stored.quant_scheme,
            "embedded_chunks": embedded_chunks,
            "stale_embeddings": has_stale_embeddings,
            "stale_embedding_count": stale_count,
            "rebuild_recommended": rebuild_recommended,
        }

    def _table_exists(self, table_name: str) -> bool:
        row = self.con.execute(
            """
            SELECT 1
            FROM sqlite_master
            WHERE type IN ('table', 'view') AND name = ?
            """,
            (table_name,),
        ).fetchone()
        return row is not None

    def _fts_indexed_rowids(self, rowids: list[int]) -> set[int] | None:
        if not rowids or not self._table_exists("chunks_fts_docsize"):
            return None

        present: set[int] = set()
        batch_size = 500
        for start in range(0, len(rowids), batch_size):
            batch = rowids[start : start + batch_size]
            placeholders = ",".join("?" for _ in batch)
            rows = self.con.execute(
                f"SELECT id FROM chunks_fts_docsize WHERE id IN ({placeholders})",
                batch,
            ).fetchall()
            present.update(int(r[0]) for r in rows)
        return present

    def atomic_replace_chat_chunks(
        self,
        chat_id: str,
        new_chunks: list[tuple[int, str, bytes | None]],
        model_id: str = "",
    ) -> dict[str, Any]:
        """Atomically replace a chat's chunks across ``chunks``, ``chunks_fts``, and ``chunk_hashes``."""
        if not isinstance(chat_id, str) or not chat_id:
            raise ValueError("chat_id must be a non-empty string")

        if not self._table_exists("chunk_hashes"):
            self.ensure_schema()

        has_fts = self._table_exists("chunks_fts")
        has_split_embs = self._table_exists("chunk_embeddings")
        deleted = 0
        inserted = 0
        skipped_unchanged = 0
        now = _utc_now_iso()

        with _TransactionScope(self.con):
            if has_split_embs:
                existing_rows = self.con.execute(
                    """
                    SELECT c.id, c.idx, c.text, COALESCE(ce.emb, c.emb), h.sha256, h.model_id
                    FROM chunks c
                    LEFT JOIN chunk_embeddings ce ON ce.chunk_id = c.id
                    LEFT JOIN chunk_hashes h ON h.chunk_id = c.id
                    WHERE c.chat_id = ?
                    ORDER BY c.idx ASC, c.id ASC
                    """,
                    (chat_id,),
                ).fetchall()
            else:
                existing_rows = self.con.execute(
                    """
                    SELECT c.id, c.idx, c.text, c.emb, h.sha256, h.model_id
                    FROM chunks c
                    LEFT JOIN chunk_hashes h ON h.chunk_id = c.id
                    WHERE c.chat_id = ?
                    ORDER BY c.idx ASC, c.id ASC
                    """,
                    (chat_id,),
                ).fetchall()

            existing_by_idx: dict[int, list[tuple[int, int, str, bytes | None, str | None, str | None]]] = {}
            for row in existing_rows:
                cid = int(row[0])
                cidx = int(row[1])
                ctext = decompress_text(row[2])
                cemb = bytes(row[3]) if row[3] is not None else None
                csha = str(row[4]) if row[4] is not None else None
                cmodel = str(row[5]) if row[5] is not None else None
                existing_by_idx.setdefault(cidx, []).append((cid, cidx, ctext, cemb, csha, cmodel))

            keep_ids: set[int] = set()
            to_insert: list[tuple[int, str, bytes | None, str]] = []

            for idx, text, emb in new_chunks:
                new_sha = _sha256_text(text)
                norm_emb = bytes(emb) if emb is not None else None
                candidates = existing_by_idx.get(idx, [])
                matched_id: int | None = None

                for cid, _cidx, _ctext, cemb, csha, cmodel in candidates:
                    if cid in keep_ids:
                        continue
                    if (
                        csha is not None
                        and csha == new_sha
                        and cemb == norm_emb
                        and cmodel == model_id
                    ):
                        matched_id = cid
                        break

                if matched_id is not None:
                    keep_ids.add(matched_id)
                    skipped_unchanged += 1
                else:
                    to_insert.append((idx, text, norm_emb, new_sha))

            to_delete = [
                (int(row[0]), decompress_text(row[2]), row[3])
                for row in existing_rows
                if int(row[0]) not in keep_ids
            ]

            if to_delete:
                delete_ids = [cid for cid, _, _ in to_delete]
                fts_present = self._fts_indexed_rowids(delete_ids) if has_fts else None
                empty_ids = [cid for cid, txt, _ in to_delete if not txt]
                recon_texts: dict[int, str] = {}
                if empty_ids:
                    from .storage_codec import reconstruct_chunks
                    recon_texts = reconstruct_chunks(self.con, empty_ids)

                fts_deletes: list[tuple[int, str, str]] = []
                stash_pairs: list[tuple[str, bytes | memoryview | None]] = []
                id_params: list[tuple[int]] = []
                for cid, old_text, old_emb in to_delete:
                    eff_text = old_text if old_text else recon_texts.get(cid, "")
                    if eff_text and old_emb is not None:
                        stash_pairs.append((eff_text, old_emb))
                    if has_fts and (fts_present is None or cid in fts_present):
                        fts_deletes.append((cid, eff_text, chat_id))
                    id_params.append((cid,))

                if stash_pairs:
                    try:
                        from .embed import stash_chunk_embeddings_cache
                        stash_chunk_embeddings_cache(self.con, stash_pairs)
                    except Exception:
                        pass

                if fts_deletes:
                    self.con.executemany(
                        """
                        INSERT INTO chunks_fts(chunks_fts, rowid, text, chat_id)
                        VALUES('delete', ?, ?, ?)
                        """,
                        fts_deletes,
                    )
                if has_split_embs:
                    self.con.executemany(
                        "DELETE FROM chunk_embeddings WHERE chunk_id = ?",
                        id_params,
                    )
                self.con.executemany(
                    "DELETE FROM chunk_hashes WHERE chunk_id = ?",
                    id_params,
                )
                self.con.executemany(
                    "DELETE FROM chunks WHERE id = ?",
                    id_params,
                )
                deleted = len(id_params)

            split_emb_inserts: list[tuple[int, bytes]] = []
            fts_inserts: list[tuple[int, str, str]] = []
            hash_inserts: list[tuple[int, str, str, str, str]] = []

            for idx, text, norm_emb, new_sha in to_insert:
                chunk_emb = None if (has_split_embs and norm_emb is not None) else norm_emb
                cur = self.con.execute(
                    """
                    INSERT INTO chunks (chat_id, idx, text, emb)
                    VALUES (?, ?, ?, ?)
                    """,
                    (chat_id, idx, compress_text(text), chunk_emb),
                )
                new_chunk_id = int(cur.lastrowid)

                if has_split_embs and norm_emb is not None:
                    split_emb_inserts.append((new_chunk_id, norm_emb))
                if has_fts:
                    fts_inserts.append((new_chunk_id, text, chat_id))
                hash_inserts.append((new_chunk_id, chat_id, new_sha, model_id, now))
                inserted += 1

            if split_emb_inserts:
                self.con.executemany(
                    "INSERT INTO chunk_embeddings (chunk_id, emb) VALUES (?, ?)",
                    split_emb_inserts,
                )
            if fts_inserts:
                self.con.executemany(
                    """
                    INSERT INTO chunks_fts(rowid, text, chat_id)
                    VALUES (?, ?, ?)
                    """,
                    fts_inserts,
                )
            if hash_inserts:
                self.con.executemany(
                    """
                    INSERT INTO chunk_hashes (chunk_id, chat_id, sha256, model_id, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    hash_inserts,
                )

        return {
            "chat_id": chat_id,
            "deleted": deleted,
            "inserted": inserted,
            "skipped_unchanged": skipped_unchanged,
        }

    def audit_dual_index(self) -> dict[str, Any]:
        """Audit consistency across ``chats``, ``chunks``, ``chunks_fts``, and ``chunk_hashes``."""
        started_read_tx = False
        if not self.con.in_transaction:
            self.con.execute("BEGIN")
            started_read_tx = True
        try:
            return self._audit_dual_index_impl()
        finally:
            if started_read_tx and self.con.in_transaction:
                self.con.execute("ROLLBACK")

    def _audit_dual_index_impl(self) -> dict[str, Any]:
        if not self._table_exists("chunks"):
            return {
                "healthy": True,
                "chunks_count": 0,
                "fts_count": 0,
                "fts_drift": 0,
                "fts_drifted": False,
                "fts_missing_rowids": 0,
                "fts_orphan_rowids": 0,
                "orphan_chunks_count": 0,
                "orphan_chat_ids": [],
                "missing_hashes_count": 0,
                "orphan_hashes_count": 0,
            }

        has_chats = self._table_exists("chats")
        has_hashes = self._table_exists("chunk_hashes")

        chunks_count = int(
            self.con.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        )

        if has_chats:
            orphan_chunks_count = int(
                self.con.execute(
                    """
                    SELECT COUNT(*)
                    FROM chunks c
                    LEFT JOIN chats ch ON ch.id = c.chat_id
                    WHERE ch.id IS NULL
                    """
                ).fetchone()[0]
            )
            orphan_chat_ids = [
                str(r[0])
                for r in self.con.execute(
                    """
                    SELECT DISTINCT c.chat_id
                    FROM chunks c
                    LEFT JOIN chats ch ON ch.id = c.chat_id
                    WHERE ch.id IS NULL
                    ORDER BY c.chat_id ASC
                    """
                ).fetchall()
            ]
        else:
            orphan_chunks_count = chunks_count
            orphan_chat_ids = [
                str(r[0])
                for r in self.con.execute(
                    "SELECT DISTINCT chat_id FROM chunks ORDER BY chat_id ASC"
                ).fetchall()
            ]

        if has_hashes:
            missing_hashes_count = int(
                self.con.execute(
                    """
                    SELECT COUNT(*)
                    FROM chunks c
                    LEFT JOIN chunk_hashes h ON h.chunk_id = c.id
                    WHERE h.chunk_id IS NULL
                    """
                ).fetchone()[0]
            )
            orphan_hashes_count = int(
                self.con.execute(
                    """
                    SELECT COUNT(*)
                    FROM chunk_hashes h
                    LEFT JOIN chunks c ON c.id = h.chunk_id
                    WHERE c.id IS NULL
                    """
                ).fetchone()[0]
            )
        else:
            missing_hashes_count = chunks_count
            orphan_hashes_count = 0

        fts_missing_rowids = 0
        fts_orphan_rowids = 0
        if self._table_exists("chunks_fts_docsize"):
            fts_count = int(
                self.con.execute("SELECT COUNT(*) FROM chunks_fts_docsize").fetchone()[0]
            )
            fts_missing_rowids = int(
                self.con.execute(
                    """
                    SELECT COUNT(*)
                    FROM chunks c
                    LEFT JOIN chunks_fts_docsize d ON d.id = c.id
                    WHERE d.id IS NULL
                    """
                ).fetchone()[0]
            )
            fts_orphan_rowids = int(
                self.con.execute(
                    """
                    SELECT COUNT(*)
                    FROM chunks_fts_docsize d
                    LEFT JOIN chunks c ON c.id = d.id
                    WHERE c.id IS NULL
                    """
                ).fetchone()[0]
            )
        elif self._table_exists("chunks_fts"):
            fts_sql_row = self.con.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='chunks_fts'"
            ).fetchone()
            fts_sql = str(fts_sql_row[0] or "").lower() if fts_sql_row else ""
            if "content=" in fts_sql:
                # External-content FTS5 without _docsize cannot be counted via SELECT COUNT(*) FROM chunks_fts
                fts_count = 0
                fts_missing_rowids = chunks_count
            else:
                fts_count = int(
                    self.con.execute("SELECT COUNT(*) FROM chunks_fts").fetchone()[0]
                )
        else:
            fts_count = 0

        fts_drift = fts_count - chunks_count
        fts_drifted = (
            fts_drift != 0 or fts_missing_rowids > 0 or fts_orphan_rowids > 0
        )

        healthy = (
            orphan_chunks_count == 0
            and orphan_hashes_count == 0
            and missing_hashes_count == 0
            and not fts_drifted
        )

        return {
            "healthy": healthy,
            "chunks_count": chunks_count,
            "fts_count": fts_count,
            "fts_drift": fts_drift,
            "fts_drifted": fts_drifted,
            "fts_missing_rowids": fts_missing_rowids,
            "fts_orphan_rowids": fts_orphan_rowids,
            "orphan_chunks_count": orphan_chunks_count,
            "orphan_chat_ids": orphan_chat_ids,
            "missing_hashes_count": missing_hashes_count,
            "orphan_hashes_count": orphan_hashes_count,
        }

    def repair_orphans(self) -> dict[str, Any]:
        """Atomically remove orphan ``chunks`` and dangling ``chunk_hashes`` rows."""
        if not self._table_exists("chunks"):
            return {
                "removed_orphan_chunks": 0,
                "removed_fts_entries": 0,
                "removed_orphan_hashes": 0,
                "affected_chat_ids": [],
            }

        has_chats = self._table_exists("chats")
        has_fts = self._table_exists("chunks_fts")
        has_hashes = self._table_exists("chunk_hashes")
        has_split_embs = self._table_exists("chunk_embeddings")
        removed_chunks = 0
        removed_fts = 0
        removed_orphan_hashes = 0
        affected_chat_ids: set[str] = set()

        with _TransactionScope(self.con):
            if has_chats:
                orphan_rows = self.con.execute(
                    """
                    SELECT c.id, c.chat_id, c.text
                    FROM chunks c
                    LEFT JOIN chats ch ON ch.id = c.chat_id
                    WHERE ch.id IS NULL
                    ORDER BY c.id ASC
                    """
                ).fetchall()
            else:
                orphan_rows = self.con.execute(
                    "SELECT id, chat_id, text FROM chunks ORDER BY id ASC"
                ).fetchall()

            orphan_ids = [int(r[0]) for r in orphan_rows]
            fts_present = self._fts_indexed_rowids(orphan_ids) if has_fts else None
            decoded_rows = [(int(r[0]), str(r[1]), decompress_text(r[2])) for r in orphan_rows]
            empty_ids = [cid for cid, _chat_id, txt in decoded_rows if not txt]
            recon_texts: dict[int, str] = {}
            if empty_ids:
                from .storage_codec import reconstruct_chunks
                recon_texts = reconstruct_chunks(self.con, empty_ids)

            fts_deletes: list[tuple[int, str, str]] = []
            fts_needs_rebuild = False
            id_params: list[tuple[int]] = []
            for cid, chat_id, raw_text in decoded_rows:
                text = raw_text if raw_text else recon_texts.get(cid, "")
                affected_chat_ids.add(chat_id)
                if has_fts and (fts_present is None or cid in fts_present):
                    if not text:
                        # Span-deduped orphan whose backing messages are gone; external-content
                        # FTS5 cannot remove postings with empty text, so rebuild once after delete.
                        fts_needs_rebuild = True
                    else:
                        fts_deletes.append((cid, text, chat_id))
                id_params.append((cid,))

            if fts_deletes and not fts_needs_rebuild:
                self.con.executemany(
                    """
                    INSERT INTO chunks_fts(chunks_fts, rowid, text, chat_id)
                    VALUES('delete', ?, ?, ?)
                    """,
                    fts_deletes,
                )
                removed_fts = len(fts_deletes)

            if id_params:
                if has_split_embs:
                    self.con.executemany(
                        "DELETE FROM chunk_embeddings WHERE chunk_id = ?",
                        id_params,
                    )
                if has_hashes:
                    self.con.executemany(
                        "DELETE FROM chunk_hashes WHERE chunk_id = ?",
                        id_params,
                    )
                self.con.executemany(
                    "DELETE FROM chunks WHERE id = ?",
                    id_params,
                )
                removed_chunks = len(id_params)

            if fts_needs_rebuild:
                from .db import _rebuild_chunks_fts
                _rebuild_chunks_fts(self.con)
                removed_fts = len(id_params)

            if has_hashes:
                cur = self.con.execute(
                    """
                    DELETE FROM chunk_hashes
                    WHERE chunk_id NOT IN (SELECT id FROM chunks)
                    """
                )
                removed_orphan_hashes = max(0, cur.rowcount)

        return {
            "removed_orphan_chunks": removed_chunks,
            "removed_fts_entries": removed_fts,
            "removed_orphan_hashes": removed_orphan_hashes,
            "affected_chat_ids": sorted(affected_chat_ids),
        }

    def rebuild_fts_index(self) -> dict[str, Any]:
        """Rebuild the external-content ``chunks_fts`` index from ``chunks`` (span-dedup safe)."""
        if not self._table_exists("chunks_fts") or not self._table_exists("chunks"):
            return {"rebuilt": False, "chunks_count": 0}

        from .db import _rebuild_chunks_fts

        with _TransactionScope(self.con):
            _rebuild_chunks_fts(self.con)
            chunks_count = int(
                self.con.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
            )

        return {"rebuilt": True, "chunks_count": chunks_count}

    def backfill_chunk_hashes(self, model_id: str = "") -> dict[str, Any]:
        """Populate missing ``chunk_hashes`` rows for existing ``chunks``."""
        if not self._table_exists("chunks"):
            return {"backfilled": 0, "model_id": model_id}
        if not self._table_exists("chunk_hashes"):
            self.ensure_schema()

        now = _utc_now_iso()
        inserted = 0

        with _TransactionScope(self.con):
            missing = self.con.execute(
                """
                SELECT c.id, c.chat_id, c.text
                FROM chunks c
                LEFT JOIN chunk_hashes h ON h.chunk_id = c.id
                WHERE h.chunk_id IS NULL
                """
            ).fetchall()

            if missing:
                decoded_missing = [(int(r[0]), str(r[1]), decompress_text(r[2])) for r in missing]
                empty_ids = [cid for cid, _chat_id, txt in decoded_missing if not txt]
                recon_texts: dict[int, str] = {}
                if empty_ids:
                    from .storage_codec import reconstruct_chunks
                    recon_texts = reconstruct_chunks(self.con, empty_ids)

                payload = []
                for cid, chat_id, raw_text in decoded_missing:
                    eff_text = raw_text if raw_text else recon_texts.get(cid, "")
                    payload.append((cid, chat_id, _sha256_text(eff_text), model_id, now))

                self.con.executemany(
                    """
                    INSERT OR IGNORE INTO chunk_hashes
                        (chunk_id, chat_id, sha256, model_id, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    payload,
                )
                inserted = len(payload)

        return {"backfilled": inserted, "model_id": model_id}
