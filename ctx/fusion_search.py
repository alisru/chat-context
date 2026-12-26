"""Chat Context v1.8.0 — Feature 1: 4-Arm Hybrid Search + Retrieval X-Ray.

Standalone OOP module implementing Reciprocal Rank Fusion (RRF) across 4 arms:
  1. FTS5 BM25 lexical search over ``chunks_fts`` and ``canvases_fts``
  2. Dense vector cosine similarity over ``chunks.emb`` (float32 / int8 / float16)
  3. Temporal exponential recency decay over ``chats.updated``
  4. 1-hop knowledge-graph expansion over ``kg_nodes`` and ``kg_edges``

Includes ``explain_query()`` (AI Blind-Spot X-Ray) returning per-arm hits,
RRF score contributions, token-budget cutoffs, and filtered/superseded notes.
"""

from __future__ import annotations

import heapq
import math
import re

try:
    from ctx.text_hygiene import noise_score, sanitize_title, strip_chunk_framing, strip_noise_lines
except ImportError:  # pragma: no cover
    from text_hygiene import noise_score, sanitize_title, strip_chunk_framing, strip_noise_lines  # type: ignore

try:
    from ctx.storage_codec import decompress_text as _decompress_text, reconstruct_chunks as _reconstruct_chunks
except Exception:  # pragma: no cover
    try:
        from storage_codec import decompress_text as _decompress_text, reconstruct_chunks as _reconstruct_chunks  # type: ignore
    except Exception:
        def _decompress_text(val: Any) -> str:
            if val is None:
                return ""
            if isinstance(val, (bytes, bytearray, memoryview)):
                return bytes(val).decode("utf-8", errors="replace")
            return str(val)

        def _reconstruct_chunks(con: Any, chunk_ids: Any) -> dict[int, str]:
            return {}
import sqlite3
import struct
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Union

try:
    import numpy as np  # type: ignore[import-not-found]
except ImportError:
    np = None  # type: ignore[assignment]

VectorLike = Union[Sequence[float], bytes, bytearray, memoryview, Any]

_FTS5_OPERATORS = frozenset({"AND", "OR", "NOT", "NEAR"})
_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+")
_INACTIVE_NOTE_STATUSES = frozenset({"superseded", "archived", "expired", "deleted"})

DEFAULT_ARM_WEIGHTS: dict[str, float] = {
    "fts5": 1.0,
    "dense": 1.0,
    "temporal": 0.5,
    "graph": 0.8,
}


def estimate_tokens(text: str) -> int:
    """Fast ~4-chars-per-token estimator."""
    return max(1, (len(text) + 3) // 4) if text else 0


def sanitize_fts5_query(query: str, max_tokens: int = 32) -> str:
    """Convert raw user text into a safe SQLite FTS5 MATCH expression."""
    if not query:
        return ""
    seen: set[str] = set()
    tokens: list[str] = []
    for tok in _TOKEN_RE.findall(query):
        if tok.upper() in _FTS5_OPERATORS:
            continue
        if not any(ch.isalnum() for ch in tok):
            continue
        low = tok.lower()
        if low not in seen:
            seen.add(low)
            tokens.append(f'"{tok}"*' if len(tok) >= 3 else f'"{tok}"')
            if len(tokens) >= max_tokens:
                break
    return " OR ".join(tokens)


def extract_query_tokens(query: str, min_len: int = 2) -> list[str]:
    if not query:
        return []
    seen: set[str] = set()
    out: list[str] = []
    for tok in _TOKEN_RE.findall(query):
        low = tok.lower()
        if len(low) >= min_len and low not in seen:
            seen.add(low)
            out.append(low)
    return out


def parse_iso_timestamp(value: str | None) -> datetime | None:
    if not value:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    try:
        ts_val = float(raw)
        if math.isfinite(ts_val):
            return datetime.fromtimestamp(ts_val, tz=timezone.utc)
        return None
    except (ValueError, OverflowError, OSError):
        pass
    norm = raw.replace("Z", "+00:00").replace(" ", "T")
    try:
        dt = datetime.fromisoformat(norm)
    except ValueError:
        for fmt in ("%Y-%m-%d", "%Y-%m-%dT%H:%M:%S", "%Y/%m/%d"):
            try:
                dt = datetime.strptime(norm[: len(fmt)], fmt)
                break
            except ValueError:
                continue
        else:
            return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _decode_query_vector(query_vec: VectorLike) -> tuple[Any, int, float] | None:
    if query_vec is None:
        return None
    if isinstance(query_vec, (bytes, bytearray, memoryview)):
        raw = bytes(query_vec)
        if not raw or len(raw) % 4 != 0:
            return None
        dim = len(raw) // 4
        if np is not None:
            arr = np.frombuffer(raw, dtype="<f4").astype(np.float32, copy=False)
            norm = float(np.linalg.norm(arr))
            return (arr, dim, norm) if math.isfinite(norm) and norm > 0 else None
        vec = struct.unpack(f"<{dim}f", raw)
        norm = math.sqrt(sum(x * x for x in vec))
        return (vec, dim, norm) if math.isfinite(norm) and norm > 0 else None

    if np is not None:
        arr = np.asarray(query_vec, dtype=np.float32).ravel()
        if arr.size == 0:
            return None
        norm = float(np.linalg.norm(arr))
        return (arr, int(arr.size), norm) if math.isfinite(norm) and norm > 0 else None

    try:
        vec = tuple(float(x) for x in query_vec)
    except TypeError:
        return None
    if not vec:
        return None
    norm = math.sqrt(sum(x * x for x in vec))
    return (vec, len(vec), norm) if math.isfinite(norm) and norm > 0 else None


def _cosine_blob_similarity(
    q_vec: Any, q_dim: int, q_norm: float, blob: bytes | bytearray | memoryview | None
) -> float | None:
    if not blob:
        return None
    raw = blob if isinstance(blob, (bytes, bytearray, memoryview)) else bytes(blob)
    nbytes = len(raw)
    if np is not None:
        if nbytes == q_dim * 4:
            arr = np.frombuffer(raw, dtype="<f4")
        elif nbytes == q_dim + 4:
            scale = struct.unpack_from("<f", raw, 0)[0]
            arr = np.frombuffer(raw, dtype=np.int8, count=q_dim, offset=4).astype(np.float32) * np.float32(scale)
        elif nbytes == q_dim + 2:
            scale = float(np.frombuffer(raw, dtype="<f2", count=1, offset=0)[0])
            arr = np.frombuffer(raw, dtype=np.int8, count=q_dim, offset=2).astype(np.float32) * np.float32(scale)
        elif nbytes == q_dim:
            arr = np.frombuffer(raw, dtype=np.int8).astype(np.float32)
        elif nbytes == q_dim * 2:
            arr = np.frombuffer(raw, dtype="<f2").astype(np.float32)
        elif nbytes == q_dim * 8:
            arr = np.frombuffer(raw, dtype="<f8").astype(np.float32)
        else:
            return None
        v_norm = float(np.linalg.norm(arr))
        if not math.isfinite(v_norm) or v_norm == 0.0:
            return None
        sim = float(np.dot(q_vec, arr) / (q_norm * v_norm))
        return sim if math.isfinite(sim) else None

    if nbytes == q_dim * 4:
        vec = struct.unpack(f"<{q_dim}f", raw)
    elif nbytes == q_dim + 4:
        scale = struct.unpack_from("<f", raw, 0)[0]
        q_vals = struct.unpack_from(f"{q_dim}b", raw, 4)
        vec = tuple(float(x) * scale for x in q_vals)
    elif nbytes == q_dim + 2:
        scale = struct.unpack_from("<e", raw, 0)[0]
        q_vals = struct.unpack_from(f"{q_dim}b", raw, 2)
        vec = tuple(float(x) * scale for x in q_vals)
    elif nbytes == q_dim:
        vec = struct.unpack(f"{q_dim}b", raw)
    elif nbytes == q_dim * 2:
        vec = struct.unpack(f"<{q_dim}e", raw)
    elif nbytes == q_dim * 8:
        vec = struct.unpack(f"<{q_dim}d", raw)
    else:
        return None
    dot = sum(q_i * float(v_i) for q_i, v_i in zip(q_vec, vec))
    v_sq = sum(float(v_i) * float(v_i) for v_i in vec)
    if v_sq <= 0.0 or not math.isfinite(v_sq):
        return None
    sim = dot / (q_norm * math.sqrt(v_sq))
    return sim if math.isfinite(sim) else None


@dataclass(slots=True)
class ArmHit:
    arm: str
    item_type: str
    item_id: str
    chat_id: str | None
    rank: int
    raw_score: float
    title: str = ""
    snippet: str = ""
    workspace: str | None = None
    updated: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def fusion_key(self) -> str:
        if self.item_type in ("chat", "chunk") and self.chat_id:
            return f"chat:{self.chat_id}"
        return f"{self.item_type}:{self.item_id}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "arm": self.arm,
            "item_type": self.item_type,
            "item_id": self.item_id,
            "chat_id": self.chat_id,
            "fusion_key": self.fusion_key,
            "rank": self.rank,
            "raw_score": round(self.raw_score, 6),
            "title": self.title,
            "snippet": self.snippet,
            "workspace": self.workspace,
            "updated": self.updated,
            "metadata": dict(self.metadata),
        }


@dataclass(slots=True)
class FusedCandidate:
    fusion_key: str
    item_type: str
    item_id: str
    chat_id: str | None
    title: str
    snippet: str
    rrf_score: float
    rank: int = 0
    workspace: str | None = None
    updated: str | None = None
    arm_ranks: dict[str, int] = field(default_factory=dict)
    arm_raw_scores: dict[str, float] = field(default_factory=dict)
    arm_contributions: dict[str, float] = field(default_factory=dict)
    estimated_tokens: int = 0
    included_in_budget: bool = True
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "fusion_key": self.fusion_key,
            "item_type": self.item_type,
            "item_id": self.item_id,
            "chat_id": self.chat_id,
            "title": self.title,
            "snippet": self.snippet,
            "rrf_score": round(self.rrf_score, 8),
            "rank": self.rank,
            "workspace": self.workspace,
            "updated": self.updated,
            "arm_ranks": dict(self.arm_ranks),
            "arm_raw_scores": {k: round(v, 6) for k, v in self.arm_raw_scores.items()},
            "arm_contributions": {k: round(v, 8) for k, v in self.arm_contributions.items()},
            "estimated_tokens": self.estimated_tokens,
            "included_in_budget": self.included_in_budget,
            "metadata": dict(self.metadata),
        }


@dataclass(slots=True)
class XRayReport:
    query: str
    sanitized_fts_query: str
    workspace: str | None
    rrf_k: int
    weights: dict[str, float]
    token_budget: int
    budget_cut_index: int
    tokens_used: int
    tokens_dropped: int
    arm_hits: dict[str, list[ArmHit]] = field(default_factory=dict)
    fused_results: list[FusedCandidate] = field(default_factory=list)
    filtered_notes: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        included = [c.to_dict() for c in self.fused_results[: self.budget_cut_index]]
        dropped = [c.to_dict() for c in self.fused_results[self.budget_cut_index :]]
        return {
            "query": self.query,
            "sanitized_fts_query": self.sanitized_fts_query,
            "workspace": self.workspace,
            "rrf_k": self.rrf_k,
            "weights": dict(self.weights),
            "token_budget": self.token_budget,
            "budget_cut_index": self.budget_cut_index,
            "tokens_used": self.tokens_used,
            "tokens_dropped": self.tokens_dropped,
            "included_count": len(included),
            "dropped_count": len(dropped),
            "arm_hits": {arm: [h.to_dict() for h in hits] for arm, hits in self.arm_hits.items()},
            "fused_results": [c.to_dict() for c in self.fused_results],
            "included_results": included,
            "dropped_results": dropped,
            "filtered_notes": list(self.filtered_notes),
        }


class FourArmFusionEngine:
    """4-Arm Hybrid Search engine with Reciprocal Rank Fusion and Retrieval X-Ray."""

    def __init__(
        self,
        conn: sqlite3.Connection,
        rrf_k: int = 60,
        half_life_days: float = 30.0,
        default_weights: dict[str, float] | None = None,
        snippet_chars: int = 400,
        use_abtt: bool = True,
        abtt_mean: VectorLike | None = None,
        dense_min_sim: float = 0.20,
        pdx_index: Any = None,
    ) -> None:
        if rrf_k <= 0:
            raise ValueError("rrf_k must be positive.")
        if half_life_days <= 0:
            raise ValueError("half_life_days must be positive.")
        self.conn = conn
        self.rrf_k = int(rrf_k)
        self.half_life_days = float(half_life_days)
        self.snippet_chars = int(snippet_chars)
        self.use_abtt = bool(use_abtt)
        self.abtt_mean = abtt_mean
        self.dense_min_sim = float(dense_min_sim)
        self.pdx_index = pdx_index
        self.default_weights: dict[str, float] = dict(DEFAULT_ARM_WEIGHTS)
        if default_weights:
            self.default_weights.update(default_weights)
        self._custom_arms: dict[str, Callable[..., list[ArmHit]]] = {}
        self._has_omega_tier = False
        self._has_chunks_fts = False
        try:
            cols = {str(r[1]).lower() for r in self.conn.execute("PRAGMA table_info(chats)").fetchall()}
            self._has_omega_tier = "omega_tier" in cols
        except sqlite3.OperationalError:
            self._has_omega_tier = False
        try:
            row = self.conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type IN ('table', 'view') AND name = 'chunks_fts' LIMIT 1"
            ).fetchone()
            self._has_chunks_fts = row is not None
        except sqlite3.OperationalError:
            self._has_chunks_fts = False

    def _decode_chunk_texts_batch(self, items: Sequence[tuple[Any, Any]]) -> dict[int, str]:
        decoded: dict[int, str] = {}
        empty_ids: list[int] = []
        for cid, text in items:
            if cid is None:
                continue
            icid = int(cid)
            txt = _decompress_text(text)
            decoded[icid] = txt
            if not txt:
                empty_ids.append(icid)
        if empty_ids:
            try:
                recon = _reconstruct_chunks(self.conn, empty_ids)
                for icid, rtxt in recon.items():
                    if rtxt:
                        decoded[icid] = rtxt
            except Exception:
                pass
        return decoded

    def _decode_chunk_text(self, cid: Any, text: Any) -> str:
        if cid is None:
            return _decompress_text(text)
        return self._decode_chunk_texts_batch([(cid, text)]).get(int(cid), "")

    def _clip(self, text: str) -> str:
        cleaned = strip_noise_lines(strip_chunk_framing(text or ""))
        clean = " ".join((cleaned or text or "").split())
        if len(clean) <= self.snippet_chars:
            return clean
        if self.snippet_chars <= 3:
            return clean[: max(0, self.snippet_chars)]
        return clean[: self.snippet_chars - 3].rstrip() + "..."

    def register_arm(self, name: str, arm_fn: Callable[..., list[ArmHit]], weight: float = 1.0) -> None:
        self._custom_arms[name] = arm_fn
        self.default_weights.setdefault(name, float(weight))

    # --- Arm 1: FTS5 BM25 ---
    def _arm_fts5(self, query: str, limit: int, workspace: str | None = None) -> list[ArmHit]:
        if limit <= 0:
            return []
        fts_query = sanitize_fts5_query(query)
        if not fts_query:
            return []

        raw_hits: list[ArmHit] = []
        per_table = max(limit * 6, 60)

        chunk_sql = (
            "SELECT c.id, c.chat_id, c.idx, c.text, COALESCE(ch.title, ''), "
            "COALESCE(ch.source, ''), ch.updated, ch.workspace, bm25(chunks_fts) AS score "
            "FROM chunks_fts JOIN chunks c ON c.id = chunks_fts.rowid "
            "LEFT JOIN chats ch ON ch.id = c.chat_id "
            "WHERE chunks_fts MATCH ? "
        )
        c_params: list[Any] = [fts_query]
        if workspace is not None:
            chunk_sql += "AND COALESCE(ch.workspace, 'default') = ? "
            c_params.append(workspace)
        chunk_sql += "ORDER BY score ASC LIMIT ?"
        c_params.append(per_table)
        try:
            chunk_rows = self.conn.execute(chunk_sql, c_params).fetchall()
            dec_map = self._decode_chunk_texts_batch([(r[0], r[3]) for r in chunk_rows])
            for row in chunk_rows:
                cid, chat_id, idx, _text, title, src, upd, ws, bm25_v = row
                dec_text = dec_map.get(int(cid), "")
                n_pen = noise_score(dec_text)
                if n_pen >= 0.78:
                    continue
                raw_hits.append(
                    ArmHit(
                        arm="fts5", item_type="chunk", item_id=str(cid),
                        chat_id=str(chat_id) if chat_id is not None else None,
                        rank=0, raw_score=max(0.0, -float(bm25_v or 0.0) - n_pen * 2.0),
                        title=sanitize_title(str(title or "")) if title else "",
                        snippet=self._clip(dec_text), workspace=ws, updated=upd,
                        metadata={"chunk_idx": idx, "source": src, "chunk_id": cid},
                    )
                )
        except sqlite3.OperationalError:
            pass

        canvas_sql = (
            "SELECT cv.id, cv.chat_id, COALESCE(cv.title, ''), COALESCE(cv.content, ''), "
            "COALESCE(cv.type, ''), cv.file_path, cv.workspace, cv.updated, bm25(canvases_fts) AS score "
            "FROM canvases_fts JOIN canvases cv ON cv.rowid = canvases_fts.rowid "
            "WHERE canvases_fts MATCH ? "
        )
        cv_params: list[Any] = [fts_query]
        if workspace is not None:
            canvas_sql += "AND COALESCE(cv.workspace, 'default') = ? "
            cv_params.append(workspace)
        canvas_sql += "ORDER BY score ASC LIMIT ?"
        cv_params.append(per_table)
        try:
            for row in self.conn.execute(canvas_sql, cv_params).fetchall():
                cvid, chat_id, title, content, ctype, fpath, ws, upd, bm25_v = row
                raw_hits.append(
                    ArmHit(
                        arm="fts5", item_type="canvas", item_id=str(cvid),
                        chat_id=str(chat_id) if chat_id is not None else None,
                        rank=0, raw_score=-float(bm25_v or 0.0), title=str(title or ""),
                        snippet=self._clip(_decompress_text(content)), workspace=ws, updated=upd,
                        metadata={"canvas_type": ctype, "file_path": fpath},
                    )
                )
        except sqlite3.OperationalError:
            pass

        best: dict[str, ArmHit] = {}
        for h in raw_hits:
            prev = best.get(h.fusion_key)
            if prev is None or h.raw_score > prev.raw_score:
                best[h.fusion_key] = h
        ranked = sorted(best.values(), key=lambda h: h.raw_score, reverse=True)[:limit]
        for idx, h in enumerate(ranked, start=1):
            h.rank = idx
        return ranked

    # --- Arm 2: Dense Cosine (with Mean-Only ABTT centering + optional PDX-LM4 index) ---
    def _arm_dense(self, query_vec: VectorLike | None, limit: int, workspace: str | None = None) -> list[ArmHit]:
        if limit <= 0 or query_vec is None:
            return []
        decoded = _decode_query_vector(query_vec)
        if decoded is None:
            return []
        q_vec, q_dim, q_norm = decoded
        min_sim = self.dense_min_sim if self.use_abtt else max(self.dense_min_sim, 0.30)

        # Fast path: query IncrementalPDXIndex and fetch text/metadata ONLY for top candidate IDs
        if (
            self.pdx_index is not None
            and getattr(self.pdx_index, "is_fitted", False)
            and getattr(self.pdx_index, "active_count", 0) > 0
            and getattr(self.pdx_index, "dim", q_dim) == q_dim
        ):
            try:
                cand_k = max(limit * 8, 80)
                cand_ids, _cand_chats, cand_scores, _bg = self.pdx_index.search(
                    q_vec,
                    con=self.conn,
                    top_k=cand_k,
                    workspace=workspace,
                    return_bg_sample=False,
                )
                score_by_cid: dict[int, float] = {}
                surviving_ids: list[int] = []
                for cid_val, sc_val in zip(cand_ids.tolist(), cand_scores.tolist()):
                    sc_f = float(sc_val)
                    if not math.isfinite(sc_f) or sc_f < min_sim:
                        continue
                    cid_i = int(cid_val)
                    score_by_cid[cid_i] = sc_f
                    surviving_ids.append(cid_i)
                if not surviving_ids:
                    return []
                best_pdx: dict[str, ArmHit] = {}
                fetched_pdx: list[Any] = []
                batch = 900
                for b_i in range(0, len(surviving_ids), batch):
                    sl = surviving_ids[b_i : b_i + batch]
                    ph = ",".join("?" for _ in sl)
                    q_sql = (
                        "SELECT c.id, c.chat_id, c.idx, c.text, COALESCE(ch.title, ''), "
                        "COALESCE(ch.source, ''), ch.updated, ch.workspace "
                        f"FROM chunks c LEFT JOIN chats ch ON ch.id = c.chat_id WHERE c.id IN ({ph}) "
                    )
                    q_params: list[Any] = list(sl)
                    if workspace is not None:
                        q_sql += "AND COALESCE(ch.workspace, 'default') = ? "
                        q_params.append(workspace)
                    fetched_pdx.extend(self.conn.execute(q_sql, q_params).fetchall())
                dec_pdx = self._decode_chunk_texts_batch([(r[0], r[3]) for r in fetched_pdx])
                for cid, chat_id, idx, _text, title, src, upd, ws in fetched_pdx:
                    sim_val = score_by_cid.get(int(cid))
                    if sim_val is None:
                        continue
                    dec_text = dec_pdx.get(int(cid), "")
                    if noise_score(dec_text) >= 0.78:
                        continue
                    hit = ArmHit(
                        arm="dense", item_type="chunk", item_id=str(cid),
                        chat_id=str(chat_id) if chat_id is not None else None,
                        rank=0, raw_score=sim_val,
                        title=sanitize_title(str(title or "")) if title else "",
                        snippet=self._clip(dec_text), workspace=ws, updated=upd,
                        metadata={"chunk_idx": idx, "source": src, "chunk_id": cid, "abtt": True, "pdx": True},
                    )
                    prev = best_pdx.get(hit.fusion_key)
                    if prev is None or hit.raw_score > prev.raw_score:
                        best_pdx[hit.fusion_key] = hit
                ranked_pdx = sorted(best_pdx.values(), key=lambda h: h.raw_score, reverse=True)[:limit]
                for r_idx, h in enumerate(ranked_pdx, start=1):
                    h.rank = r_idx
                return ranked_pdx
            except Exception:
                pass

        # Streaming batched dense scan: fetch (c.id, emb) in 16,384-row batches with a bounded top-k heap
        # so large corpora never materialize all 271k+ float32 vectors in Python RAM at once.
        has_ce = False
        try:
            row_ce = self.conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='chunk_embeddings' LIMIT 1"
            ).fetchone()
            has_ce = row_ce is not None
        except Exception:
            has_ce = False

        if has_ce:
            sql = (
                "SELECT c.id, COALESCE(ce.emb, c.emb) FROM chunks c "
                "LEFT JOIN chunk_embeddings ce ON ce.chunk_id = c.id "
            )
            emb_expr = "COALESCE(ce.emb, c.emb)"
        else:
            sql = "SELECT c.id, c.emb FROM chunks c "
            emb_expr = "c.emb"
        params: list[Any] = []
        if workspace is not None:
            sql += f"LEFT JOIN chats ch ON ch.id = c.chat_id WHERE {emb_expr} IS NOT NULL AND COALESCE(ch.workspace, 'default') = ? "
            params.append(workspace)
        else:
            sql += f"WHERE {emb_expr} IS NOT NULL "
        try:
            cur = self.conn.execute(sql, params)
        except sqlite3.OperationalError:
            return []

        cand_k = max(limit * 8, 80)
        batch_size = 16384
        top_heap: list[tuple[float, int, bool]] = []
        mu_override = None
        if self.use_abtt and self.abtt_mean is not None and np is not None:
            dec_mu = _decode_query_vector(self.abtt_mean)
            if dec_mu is not None and dec_mu[1] == q_dim:
                mu_override = np.asarray(dec_mu[0], dtype=np.float32).ravel()
        q_arr = np.asarray(q_vec, dtype=np.float32).ravel() if np is not None else None
        target_f32 = q_dim * 4
        target_i8s388 = q_dim + 4
        target_i8s386 = q_dim + 2
        total_seen = 0

        def _push_cand(sim_val: float, cid_i: int, abtt_flag: bool) -> None:
            eff_min = min_sim if abtt_flag else max(min_sim, 0.30)
            if not math.isfinite(sim_val) or sim_val < eff_min:
                return
            item = (sim_val, cid_i, abtt_flag)
            if len(top_heap) < cand_k:
                heapq.heappush(top_heap, item)
            elif sim_val > top_heap[0][0]:
                heapq.heapreplace(top_heap, item)

        target_f16 = q_dim * 2
        target_i8 = q_dim

        while True:
            rows = cur.fetchmany(batch_size)
            if not rows:
                break
            is_single_batch = total_seen == 0 and len(rows) < batch_size
            total_seen += len(rows)

            if np is not None and q_arr is not None:
                f32_ids: list[int] = []
                f32_blobs: list[bytes] = []
                f16_ids: list[int] = []
                f16_blobs: list[bytes] = []
                i8_ids: list[int] = []
                i8_blobs: list[bytes] = []
                i8s388_ids: list[int] = []
                i8s388_blobs: list[bytes] = []
                i8s386_ids: list[int] = []
                i8s386_blobs: list[bytes] = []
                other_rows: list[tuple[int, Any]] = []
                for cid_raw, emb in rows:
                    if not emb:
                        continue
                    cid_i = int(cid_raw)
                    raw = bytes(emb) if not isinstance(emb, bytes) else emb
                    n_raw = len(raw)
                    if n_raw == target_f32:
                        f32_ids.append(cid_i)
                        f32_blobs.append(raw)
                    elif n_raw == target_i8s388:
                        i8s388_ids.append(cid_i)
                        i8s388_blobs.append(raw)
                    elif n_raw == target_i8s386:
                        i8s386_ids.append(cid_i)
                        i8s386_blobs.append(raw)
                    elif n_raw == target_f16:
                        f16_ids.append(cid_i)
                        f16_blobs.append(raw)
                    elif n_raw == target_i8:
                        i8_ids.append(cid_i)
                        i8_blobs.append(raw)
                    else:
                        other_rows.append((cid_i, emb))

                vec_parts: list[Any] = []
                vec_ids: list[int] = []
                if f32_blobs:
                    vec_parts.append(np.frombuffer(b"".join(f32_blobs), dtype="<f4").reshape(-1, q_dim).astype(np.float32, copy=False))
                    vec_ids.extend(f32_ids)
                if f16_blobs:
                    vec_parts.append(np.frombuffer(b"".join(f16_blobs), dtype="<f2").reshape(-1, q_dim).astype(np.float32))
                    vec_ids.extend(f16_ids)
                if i8_blobs:
                    vec_parts.append(np.frombuffer(b"".join(i8_blobs), dtype=np.int8).reshape(-1, q_dim).astype(np.float32) / np.float32(127.0))
                    vec_ids.extend(i8_ids)
                if i8s388_blobs:
                    buf388 = np.frombuffer(b"".join(i8s388_blobs), dtype=np.uint8).reshape(-1, target_i8s388)
                    sc388 = np.ascontiguousarray(buf388[:, :4]).view("<f4").reshape(-1, 1)
                    q388 = buf388[:, 4:].view(np.int8).astype(np.float32) * sc388
                    vec_parts.append(q388)
                    vec_ids.extend(i8s388_ids)
                if i8s386_blobs:
                    buf386 = np.frombuffer(b"".join(i8s386_blobs), dtype=np.uint8).reshape(-1, target_i8s386)
                    sc386 = np.ascontiguousarray(buf386[:, :2]).view("<f2").astype(np.float32).reshape(-1, 1)
                    q386 = buf386[:, 2:].view(np.int8).astype(np.float32) * sc386
                    vec_parts.append(q386)
                    vec_ids.extend(i8s386_ids)

                if vec_parts:
                    mat = vec_parts[0] if len(vec_parts) == 1 else np.vstack(vec_parts)
                    abtt_applied = False
                    if self.use_abtt:
                        mu = mu_override
                        if mu is None and len(mat) >= 4:
                            finite_rows = np.all(np.isfinite(mat), axis=1)
                            if int(np.count_nonzero(finite_rows)) >= 4:
                                mu = mat[finite_rows].mean(axis=0).astype(np.float32)
                                mu_override = mu
                        if mu is not None:
                            mat_c = mat - mu
                            q_c = q_arr - mu
                            q_c_norm = float(np.linalg.norm(q_c))
                            if math.isfinite(q_c_norm) and q_c_norm > 1e-9:
                                q_unit = q_c / q_c_norm
                                m_norms = np.linalg.norm(mat_c, axis=1)
                                valid = np.isfinite(m_norms) & (m_norms > 1e-9)
                                sims = np.full(len(mat_c), -2.0, dtype=np.float32)
                                if np.any(valid):
                                    sims[valid] = (mat_c[valid] / m_norms[valid, None]) @ q_unit
                                abtt_applied = True
                    if not abtt_applied:
                        q_unit = q_arr / max(q_norm, 1e-9)
                        m_norms = np.linalg.norm(mat, axis=1)
                        valid = np.isfinite(m_norms) & (m_norms > 1e-9)
                        sims = np.full(len(mat), -2.0, dtype=np.float32)
                        if np.any(valid):
                            sims[valid] = (mat[valid] / m_norms[valid, None]) @ q_unit

                    k_sel = min(len(sims), cand_k)
                    if len(sims) > k_sel:
                        top_idx = np.argpartition(-sims, k_sel - 1)[:k_sel]
                    else:
                        top_idx = np.arange(len(sims))
                    for i in top_idx:
                        _push_cand(float(sims[i]), vec_ids[int(i)], abtt_applied)
                    del vec_parts, mat, sims

                for cid_i, emb in other_rows:
                    sim = _cosine_blob_similarity(q_vec, q_dim, q_norm, emb)
                    if sim is not None:
                        _push_cand(sim, cid_i, False)
            else:
                for cid_raw, emb in rows:
                    sim = _cosine_blob_similarity(q_vec, q_dim, q_norm, emb)
                    if sim is not None:
                        _push_cand(sim, int(cid_raw), False)

        if not top_heap:
            return []

        cand_scores: dict[int, tuple[float, bool]] = {
            cid_i: (sim_val, abtt_flag) for sim_val, cid_i, abtt_flag in top_heap
        }
        top_cand_ids = [
            cid_i for _sim_val, cid_i, _abtt_flag in sorted(top_heap, key=lambda x: x[0], reverse=True)
        ]
        fetched_cand: list[Any] = []
        for b_i in range(0, len(top_cand_ids), 900):
            sl = top_cand_ids[b_i : b_i + 900]
            ph = ",".join("?" for _ in sl)
            c_sql = (
                "SELECT c.id, c.chat_id, c.idx, c.text, COALESCE(ch.title, ''), "
                "COALESCE(ch.source, ''), ch.updated, ch.workspace "
                f"FROM chunks c LEFT JOIN chats ch ON ch.id = c.chat_id WHERE c.id IN ({ph})"
            )
            fetched_cand.extend(self.conn.execute(c_sql, sl).fetchall())

        dec_cand = self._decode_chunk_texts_batch([(r[0], r[3]) for r in fetched_cand])
        best: dict[str, ArmHit] = {}
        for cid, chat_id, idx, _text, title, src, upd, ws in fetched_cand:
            sc_pair = cand_scores.get(int(cid))
            if sc_pair is None:
                continue
            sim_val, abtt_flag = sc_pair
            dec_text = dec_cand.get(int(cid), "")
            if noise_score(dec_text) >= 0.78:
                continue
            hit = ArmHit(
                arm="dense", item_type="chunk", item_id=str(cid),
                chat_id=str(chat_id) if chat_id is not None else None,
                rank=0, raw_score=sim_val,
                title=sanitize_title(str(title or "")) if title else "",
                snippet=self._clip(dec_text), workspace=ws, updated=upd,
                metadata={"chunk_idx": idx, "source": src, "chunk_id": cid, "abtt": abtt_flag},
            )
            prev = best.get(hit.fusion_key)
            if prev is None or hit.raw_score > prev.raw_score:
                best[hit.fusion_key] = hit

        ranked = sorted(best.values(), key=lambda h: h.raw_score, reverse=True)[:limit]
        for idx, h in enumerate(ranked, start=1):
            h.rank = idx
        return ranked

    # --- Arm 3: Temporal Decay ---
    def _arm_temporal(
        self,
        limit: int,
        half_life_days: float = 30.0,
        workspace: str | None = None,
        query: str = "",
        relevant_chat_ids: Sequence[str] = (),
    ) -> list[ArmHit]:
        if limit <= 0:
            return []
        now = datetime.now(timezone.utc)
        q_tokens = extract_query_tokens(query, min_len=2)[:6]
        rel_ids = list(dict.fromkeys(str(c) for c in relevant_chat_ids if c))[:500]
        tier_select = ", ch.omega_tier " if self._has_omega_tier else ", NULL "
        sql = (
            "SELECT ch.id, COALESCE(ch.title, ''), COALESCE(ch.source, ''), ch.updated, "
            "ch.n_msgs, ch.workspace, "
            "(SELECT c.id FROM chunks c WHERE c.chat_id = ch.id ORDER BY c.idx ASC LIMIT 1), "
            "(SELECT c.text FROM chunks c WHERE c.chat_id = ch.id ORDER BY c.idx ASC LIMIT 1)"
            f"{tier_select}"
            "FROM chats ch WHERE ch.updated IS NOT NULL AND ch.updated != '' "
        )
        params: list[Any] = []
        if workspace is not None:
            sql += "AND COALESCE(ch.workspace, 'default') = ? "
            params.append(workspace)
        if q_tokens:
            conds = ["LOWER(COALESCE(ch.title, '')) LIKE ?" for _ in q_tokens]
            params.extend(f"%{t}%" for t in q_tokens)
            fts_q = sanitize_fts5_query(query)
            if self._has_chunks_fts and fts_q:
                conds.append(
                    "ch.id IN (SELECT DISTINCT c2.chat_id FROM chunks_fts "
                    "JOIN chunks c2 ON c2.id = chunks_fts.rowid "
                    "WHERE chunks_fts MATCH ? LIMIT 200)"
                )
                params.append(fts_q)
            if rel_ids:
                ph = ",".join("?" for _ in rel_ids)
                conds.append(f"ch.id IN ({ph})")
                params.extend(rel_ids)
            sql += f"AND ({' OR '.join(conds)}) "
        sql += "ORDER BY ch.updated DESC LIMIT ?"
        params.append(max(limit * 3, 50))
        hits: list[ArmHit] = []
        try:
            rows = self.conn.execute(sql, params).fetchall()
        except sqlite3.OperationalError:
            return []
        dec_previews = self._decode_chunk_texts_batch(
            [(r[6], r[7]) for r in rows if r[6] is not None]
        )
        for chat_id, title, src, upd, n_msgs, ws, preview_cid, preview, omega_tier in rows:
            dt = parse_iso_timestamp(upd)
            if dt is None:
                continue
            age_days = max(0.0, (now - dt).total_seconds() / 86400.0)
            eff_half_life = half_life_days
            if omega_tier is not None:
                tier_key = str(omega_tier).strip().lower()
                if tier_key in ("1", "warm"):
                    eff_half_life = half_life_days * 2.0
                elif tier_key in ("2", "cold", "archive"):
                    eff_half_life = half_life_days * 4.0
                elif tier_key in ("3", "frozen", "core", "pinned", "eternal"):
                    eff_half_life = half_life_days * 12.0
            decay = math.pow(2.0, -age_days / eff_half_life)
            meta: dict[str, Any] = {"age_days": round(age_days, 3), "n_msgs": n_msgs, "source": src}
            if omega_tier is not None:
                meta["omega_tier"] = omega_tier
            prev_text = dec_previews.get(int(preview_cid), "") if preview_cid is not None else _decompress_text(preview)
            hits.append(
                ArmHit(
                    arm="temporal", item_type="chat", item_id=str(chat_id), chat_id=str(chat_id),
                    rank=0, raw_score=decay, title=str(title or ""),
                    snippet=self._clip(prev_text or str(title or "")), workspace=ws, updated=upd,
                    metadata=meta,
                )
            )
        ranked = sorted(hits, key=lambda h: h.raw_score, reverse=True)[:limit]
        for idx, h in enumerate(ranked, start=1):
            h.rank = idx
        return ranked

    # --- Arm 4: 1-Hop Graph Expansion ---
    def _arm_graph_1hop(
        self, query: str, seed_chat_ids: Sequence[str], limit: int, workspace: str | None = None
    ) -> list[ArmHit]:
        if limit <= 0:
            return []
        seed_node_ids: set[int] = set()
        tokens = extract_query_tokens(query, min_len=2)[:8]
        clean_cids = [str(c) for c in seed_chat_ids if c]
        try:
            from .db import table_exists_any
            has_cv_tbl = table_exists_any(self.conn, "canvases")
        except Exception:
            has_cv_tbl = False
        cv_join = "LEFT JOIN canvases cv ON n.node_type = 'canvas' AND cv.id = n.ref_id " if has_cv_tbl else ""
        cv_ws_expr = "cv.workspace" if has_cv_tbl else "NULL"
        cv_ws_check = (
            "(n.node_type = 'canvas' AND cv.id IS NOT NULL AND COALESCE(cv.workspace, 'default') = ?)"
            if has_cv_tbl
            else "(n.node_type = 'canvas' AND 1 = 0)"
        )
        try:
            if clean_cids:
                for off in range(0, len(clean_cids), 900):
                    sl = clean_cids[off : off + 900]
                    ph = ",".join("?" for _ in sl)
                    if workspace is not None:
                        q_seed_c = (
                            f"SELECT n.id FROM kg_nodes n "
                            f"LEFT JOIN chats ch ON n.node_type = 'chat' AND ch.id = n.ref_id "
                            f"WHERE n.ref_id IN ({ph}) "
                            f"AND (n.node_type != 'chat' OR (ch.id IS NOT NULL AND COALESCE(ch.workspace, 'default') = ?))"
                        )
                        seed_rows = self.conn.execute(q_seed_c, [*sl, workspace]).fetchall()
                    else:
                        seed_rows = self.conn.execute(f"SELECT id FROM kg_nodes WHERE ref_id IN ({ph})", sl).fetchall()
                    for (nid,) in seed_rows:
                        seed_node_ids.add(int(nid))
            if tokens:
                like_sql = " OR ".join("LOWER(n.label) LIKE ?" for _ in tokens)
                t_params: list[Any] = [f"%{t}%" for t in tokens]
                if workspace is not None:
                    q_seed_t = (
                        f"SELECT n.id FROM kg_nodes n "
                        f"LEFT JOIN chats ch ON n.node_type = 'chat' AND ch.id = n.ref_id "
                        f"{cv_join}"
                        f"LEFT JOIN memory_notes mn ON n.node_type IN ('note', 'memory_note', 'memory') AND CAST(mn.id AS TEXT) = n.ref_id "
                        f"WHERE ({like_sql}) "
                        f"AND ("
                        f"  (n.node_type = 'chat' AND ch.id IS NOT NULL AND COALESCE(ch.workspace, 'default') = ?) "
                        f"  OR {cv_ws_check} "
                        f"  OR (n.node_type IN ('note', 'memory_note', 'memory') AND mn.id IS NOT NULL AND COALESCE(mn.workspace, 'default') = ?) "
                        f"  OR n.node_type NOT IN ('chat', 'canvas', 'note', 'memory_note', 'memory')"
                        f") LIMIT 50"
                    )
                    t_params.extend([workspace, workspace, workspace] if has_cv_tbl else [workspace, workspace])
                    tok_rows = self.conn.execute(q_seed_t, t_params).fetchall()
                else:
                    tok_rows = self.conn.execute(
                        f"SELECT n.id FROM kg_nodes n WHERE {like_sql} LIMIT 50", t_params
                    ).fetchall()
                for (nid,) in tok_rows:
                    seed_node_ids.add(int(nid))
            if not seed_node_ids:
                return []
            s_list = list(seed_node_ids)[:900]
            now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            edge_rows = []
            for off in range(0, len(s_list), 250):
                sl = s_list[off : off + 250]
                ph = ",".join("?" for _ in sl)
                edge_sql = (
                    f"SELECT e.rel_type, COALESCE(e.base_weight, 1.0), COALESCE(e.hebbian_weight, 0.0), "
                    f"n.id, n.node_type, n.ref_id, n.label, COALESCE(n.access_count, 0), n.last_accessed, "
                    f"COALESCE(ch.workspace, {cv_ws_expr}, mn.workspace, pch.workspace) AS item_ws "
                    f"FROM kg_edges e "
                    f"JOIN kg_nodes n ON n.id = CASE WHEN e.src_id IN ({ph}) THEN e.dst_id ELSE e.src_id END "
                    f"LEFT JOIN chats ch ON n.node_type = 'chat' AND ch.id = n.ref_id "
                    f"{cv_join}"
                    f"LEFT JOIN memory_notes mn ON n.node_type IN ('note', 'memory_note', 'memory') AND CAST(mn.id AS TEXT) = n.ref_id "
                    f"LEFT JOIN chats pch ON pch.id = e.provenance_chat_id "
                    f"WHERE (e.src_id IN ({ph}) OR e.dst_id IN ({ph})) "
                    f"AND (e.valid_from IS NULL OR e.valid_from = '' OR e.valid_from <= ?) "
                    f"AND (e.valid_to IS NULL OR e.valid_to = '' OR e.valid_to > ?) "
                    f"AND (e.expired_at IS NULL OR e.expired_at = '' OR e.expired_at > ?) "
                )
                edge_params: list[Any] = sl + sl + sl + [now_iso, now_iso, now_iso]
                if workspace is not None:
                    edge_sql += (
                        "AND ("
                        "  (n.node_type = 'chat' AND ch.id IS NOT NULL AND COALESCE(ch.workspace, 'default') = ?) "
                        f"  OR {cv_ws_check} "
                        "  OR (n.node_type IN ('note', 'memory_note', 'memory') AND mn.id IS NOT NULL AND COALESCE(mn.workspace, 'default') = ?) "
                        "  OR (n.node_type NOT IN ('chat', 'canvas', 'note', 'memory_note', 'memory') "
                        "      AND pch.id IS NOT NULL AND COALESCE(pch.workspace, 'default') = ?)"
                        ") "
                    )
                    edge_params.extend([workspace, workspace, workspace, workspace] if has_cv_tbl else [workspace, workspace, workspace])
                edge_rows.extend(self.conn.execute(edge_sql, edge_params).fetchall())
        except sqlite3.OperationalError:
            return []

        if not edge_rows:
            return []

        has_note_nodes = any(
            str(r[4] or "").lower() in ("note", "memory_note", "memory")
            for r in edge_rows
        )
        superseded_note_ids = self._get_inactive_note_ids() if has_note_nodes else set()
        agg: dict[str, ArmHit] = {}
        for rel_type, bw, hw, nid, ntype, ref_id, label, acc, last_acc, item_ws in edge_rows:
            ntype_l = str(ntype or "entity").lower()
            ref_s = str(ref_id or nid)
            if ntype_l in ("note", "memory_note", "memory") and ref_s in superseded_note_ids:
                continue
            weight = float(bw) + float(hw) + min(0.5, math.log1p(max(0, int(acc))) * 0.1)
            if ntype_l == "chat":
                itype, cid = "chat", ref_s
            elif ntype_l == "canvas":
                itype, cid = "canvas", None
            elif ntype_l in ("note", "memory_note", "memory"):
                itype, cid = "memory_note", None
            else:
                itype, cid = "entity", None

            hit = ArmHit(
                arm="graph", item_type=itype, item_id=ref_s, chat_id=cid,
                rank=0, raw_score=weight, title=str(label or ref_s),
                snippet=self._clip(f"{label} (via {rel_type})"),
                workspace=item_ws if item_ws is not None else workspace,
                updated=last_acc,
                metadata={"node_id": nid, "node_type": ntype_l, "rel_type": rel_type},
            )
            prev = agg.get(hit.fusion_key)
            if prev is None:
                hit.metadata["_edge_weights"] = [weight]
                agg[hit.fusion_key] = hit
            else:
                wlist = prev.metadata.setdefault("_edge_weights", [prev.raw_score])
                wlist.append(weight)
                w_sorted = sorted(wlist, reverse=True)
                prev.raw_score = w_sorted[0] + sum(math.log1p(max(0.0, w)) * 0.25 for w in w_sorted[1:])

        ranked = sorted(agg.values(), key=lambda h: h.raw_score, reverse=True)[:limit]
        for idx, h in enumerate(ranked, start=1):
            h.rank = idx
        return ranked

    def _get_inactive_note_ids(self) -> set[str]:
        try:
            rows = self.conn.execute(
                "SELECT id FROM memory_notes WHERE LOWER(COALESCE(status, 'active')) IN "
                "('superseded', 'archived', 'expired', 'deleted') OR superseded_by IS NOT NULL"
            ).fetchall()
            return {str(r[0]) for r in rows}
        except sqlite3.OperationalError:
            return set()

    def _find_filtered_notes(self, query: str, workspace: str | None = None) -> list[dict[str, Any]]:
        tokens = extract_query_tokens(query, min_len=2)[:8]
        if not tokens:
            return []
        like_clauses = " OR ".join("(LOWER(title) LIKE ? OR LOWER(content) LIKE ?)" for _ in tokens)
        params: list[Any] = []
        for t in tokens:
            params.extend([f"%{t}%", f"%{t}%"])
        sql = (
            "SELECT id, title, status, superseded_by, valid_to, workspace "
            f"FROM memory_notes WHERE ({like_clauses}) "
            "AND (LOWER(COALESCE(status, 'active')) IN ('superseded', 'archived', 'expired', 'deleted') "
            "OR superseded_by IS NOT NULL) "
        )
        if workspace is not None:
            sql += "AND COALESCE(workspace, 'default') = ? "
            params.append(workspace)
        sql += "LIMIT 20"
        try:
            rows = self.conn.execute(sql, params).fetchall()
        except sqlite3.OperationalError:
            return []
        return [
            {
                "note_id": r[0],
                "title": r[1],
                "status": r[2],
                "superseded_by": r[3],
                "valid_to": r[4],
                "workspace": r[5],
                "reason": "superseded_or_inactive",
            }
            for r in rows
        ]

    def _fuse(
        self,
        arm_hits: dict[str, list[ArmHit]],
        weights: dict[str, float],
        limit: int,
    ) -> list[FusedCandidate]:
        eff_limit = max(0, int(limit))
        if eff_limit == 0:
            return []
        merged: dict[str, FusedCandidate] = {}
        for arm_name, hits in arm_hits.items():
            w = float(weights.get(arm_name, 1.0))
            if not math.isfinite(w) or w <= 0.0:
                continue
            for pos_idx, hit in enumerate(hits, start=1):
                eff_rank = hit.rank if hit.rank > 0 else pos_idx
                contrib = w / (self.rrf_k + eff_rank)
                key = hit.fusion_key
                cand = merged.get(key)
                if cand is None:
                    cand = FusedCandidate(
                        fusion_key=key,
                        item_type=hit.item_type,
                        item_id=hit.item_id,
                        chat_id=hit.chat_id,
                        title=hit.title,
                        snippet=hit.snippet,
                        rrf_score=contrib,
                        workspace=hit.workspace,
                        updated=hit.updated,
                        arm_ranks={arm_name: hit.rank},
                        arm_raw_scores={arm_name: hit.raw_score},
                        arm_contributions={arm_name: contrib},
                        estimated_tokens=estimate_tokens(f"{hit.title}\n{hit.snippet}"),
                        metadata=dict(hit.metadata),
                    )
                    merged[key] = cand
                else:
                    cand.rrf_score += contrib
                    cand.arm_ranks[arm_name] = hit.rank
                    cand.arm_raw_scores[arm_name] = hit.raw_score
                    cand.arm_contributions[arm_name] = cand.arm_contributions.get(arm_name, 0.0) + contrib
                    if len(hit.snippet) > len(cand.snippet) and arm_name in ("fts5", "dense"):
                        cand.snippet = hit.snippet
                    if not cand.title and hit.title:
                        cand.title = hit.title

        ranked = sorted(merged.values(), key=lambda c: (-c.rrf_score, c.fusion_key))[:eff_limit]
        for idx, cand in enumerate(ranked, start=1):
            cand.rank = idx
        return ranked

    def _run_arms(
        self,
        query: str,
        query_vec: VectorLike | None,
        limit: int,
        workspace: str | None,
        weights: dict[str, float] | None,
    ) -> tuple[dict[str, list[ArmHit]], dict[str, float]]:
        eff_weights = dict(self.default_weights)
        if weights:
            eff_weights.update(weights)
        arm_limit = max(limit * 2, 15)

        fts_hits = self._arm_fts5(query, arm_limit, workspace=workspace)
        dense_hits = self._arm_dense(query_vec, arm_limit, workspace=workspace)
        rel_cids = [h.chat_id for h in (fts_hits + dense_hits) if h.chat_id]
        temporal_hits = self._arm_temporal(
            arm_limit,
            half_life_days=self.half_life_days,
            workspace=workspace,
            query=query,
            relevant_chat_ids=rel_cids,
        )

        seed_chats: list[str] = []
        for h in fts_hits[:5] + dense_hits[:5]:
            if h.chat_id and h.chat_id not in seed_chats:
                seed_chats.append(h.chat_id)
        graph_hits = self._arm_graph_1hop(query, seed_chats, arm_limit, workspace=workspace)

        arm_hits: dict[str, list[ArmHit]] = {
            "fts5": fts_hits,
            "dense": dense_hits,
            "temporal": temporal_hits,
            "graph": graph_hits,
        }
        for cname, fn in self._custom_arms.items():
            arm_hits[cname] = fn(query=query, limit=arm_limit, workspace=workspace)
        return arm_hits, eff_weights

    def search(
        self,
        query: str,
        query_vec: VectorLike | None = None,
        limit: int = 10,
        workspace: str | None = None,
        weights: dict[str, float] | None = None,
    ) -> list[dict[str, Any]]:
        """Run 4-arm Reciprocal Rank Fusion and return top ranked candidate dicts."""
        eff_limit = max(0, int(limit))
        if eff_limit == 0:
            return []
        pool_limit = max(eff_limit * 3, 25)
        arm_hits, eff_weights = self._run_arms(query, query_vec, pool_limit, workspace, weights)
        fused = self._fuse(arm_hits, eff_weights, pool_limit)[:eff_limit]
        return [c.to_dict() for c in fused]

    def explain_query(
        self,
        query: str,
        token_budget: int = 2000,
        query_vec: VectorLike | None = None,
        limit: int = 10,
        workspace: str | None = None,
        weights: dict[str, float] | None = None,
    ) -> dict[str, Any]:
        """AI Blind-Spot X-Ray: inspect per-arm hits, RRF scores, budget cuts, and filtered notes."""
        eff_limit = max(0, int(limit))
        token_budget = max(0, int(token_budget))
        pool_limit = max(eff_limit * 3, 25) if eff_limit > 0 else 0
        arm_hits, eff_weights = self._run_arms(query, query_vec, pool_limit, workspace, weights)
        fused = self._fuse(arm_hits, eff_weights, pool_limit)[:eff_limit]

        tokens_used = 0
        tokens_dropped = 0
        cut_index = len(fused)
        cutting = False

        for idx, cand in enumerate(fused):
            if not cutting and tokens_used + cand.estimated_tokens <= token_budget:
                tokens_used += cand.estimated_tokens
                cand.included_in_budget = True
            else:
                if not cutting:
                    cut_index = idx
                    cutting = True
                cand.included_in_budget = False
                tokens_dropped += cand.estimated_tokens

        filtered_notes = self._find_filtered_notes(query, workspace=workspace)
        report = XRayReport(
            query=query,
            sanitized_fts_query=sanitize_fts5_query(query),
            workspace=workspace,
            rrf_k=self.rrf_k,
            weights=eff_weights,
            token_budget=token_budget,
            budget_cut_index=cut_index,
            tokens_used=tokens_used,
            tokens_dropped=tokens_dropped,
            arm_hits=arm_hits,
            fused_results=fused,
            filtered_notes=filtered_notes,
        )
        return report.to_dict()
