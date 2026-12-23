"""Improved Gap-Jumping Geometric Graph — PCEC-Givens (v2.3.0).

Pure stdlib + numpy semantic graph providing:
- Exact chunked BLAS matmul (vecs[s:e] @ vecs.T) extracting top-k local `knn`
  AND top-b cross-island `bridge` neighbors (mid-band 0.32..0.72) in the same pass
- Weakest-knn-edge eviction enforcing max_degree <= 24 while preserving bridge & shortcut budgets
- Multi-Bucket Spectral Coherence Gate buffering jumps per (src_landmark, dst_landmark)
  so interleaved workflows fire cleanly while random noise yields 0 false triggers
- Self-bootstrapping SQLite persistence (chat_geo_edges WITHOUT ROWID & chat_geo_landmarks)
"""
from __future__ import annotations

from collections import OrderedDict, deque
from datetime import datetime, timezone
import sqlite3
from typing import Any, Optional, Sequence

import numpy as np


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _normalize_rows(mat: np.ndarray) -> np.ndarray:
    arr = np.asarray(mat, dtype=np.float32)
    if arr.ndim == 1:
        arr = arr.reshape(1, -1)
    norms = np.linalg.norm(arr, axis=1, keepdims=True)
    return arr / np.clip(norms, 1e-9, None)


def _normalize_vec(vec: np.ndarray) -> np.ndarray:
    v = np.asarray(vec, dtype=np.float32).reshape(-1)
    n = float(np.linalg.norm(v))
    if n <= 1e-9:
        return np.zeros_like(v, dtype=np.float32)
    return (v / n).astype(np.float32)


class ImprovedGapJumpingGraph:
    """PCEC-Givens geometric kNN + cross-island bridge + coherent shortcut graph."""

    def __init__(
        self,
        max_degree: int = 24,
        knn_budget: int = 16,
        bridge_budget: int = 4,
        shortcut_budget: int = 4,
        n_landmarks: int = 64,
    ) -> None:
        self.max_degree = max(0, int(max_degree))
        self.knn_budget = max(0, int(knn_budget))
        self.bridge_budget = max(0, int(bridge_budget))
        self.shortcut_budget = max(0, int(shortcut_budget))
        self.n_landmarks = max(0, int(n_landmarks))

        # edges[src_chat_id][edge_type][dst_chat_id] = weight
        self.edges: dict[str, dict[str, dict[str, float]]] = {}
        self.landmarks: list[str] = []
        # Multi-bucket jump history keyed by (src_landmark, dst_landmark)
        self._max_jump_buckets = 512
        self._jump_buckets: OrderedDict[tuple[Any, Any], deque[tuple[str, str, np.ndarray]]] = OrderedDict()

    def _ensure_node(self, chat_id: str) -> dict[str, dict[str, float]]:
        cid = str(chat_id)
        if cid not in self.edges:
            self.edges[cid] = {"knn": {}, "bridge": {}, "shortcut": {}}
        return self.edges[cid]

    def degree(self, chat_id: str) -> int:
        node = self.edges.get(str(chat_id))
        if not node:
            return 0
        return len(node["knn"]) + len(node["bridge"]) + len(node["shortcut"])

    def _enforce_max_degree(self, src_chat_id: str) -> None:
        """Evict the lowest-weight knn edge first so bridge and shortcut budgets stay intact."""
        node = self.edges.get(str(src_chat_id))
        if not node:
            return

        # Enforce per-type soft budgets for bridge and shortcut if they exceed their own caps
        while len(node["bridge"]) > self.bridge_budget:
            weakest = min(node["bridge"].items(), key=lambda kv: (kv[1], kv[0]))[0]
            del node["bridge"][weakest]
        while len(node["shortcut"]) > self.shortcut_budget:
            weakest = min(node["shortcut"].items(), key=lambda kv: (kv[1], kv[0]))[0]
            del node["shortcut"][weakest]

        # Enforce total max_degree by evicting lowest-weight knn edges first (fixing pop(0) bug)
        while self.degree(src_chat_id) > self.max_degree:
            if node["knn"]:
                weakest = min(node["knn"].items(), key=lambda kv: (kv[1], kv[0]))[0]
                del node["knn"][weakest]
            elif node["bridge"]:
                weakest = min(node["bridge"].items(), key=lambda kv: (kv[1], kv[0]))[0]
                del node["bridge"][weakest]
            elif node["shortcut"]:
                weakest = min(node["shortcut"].items(), key=lambda kv: (kv[1], kv[0]))[0]
                del node["shortcut"][weakest]
            else:
                break

    def add_edge(
        self,
        src_chat_id: str,
        dst_chat_id: str,
        weight: float,
        edge_type: str = "knn",
    ) -> None:
        src = str(src_chat_id)
        dst = str(dst_chat_id)
        if not src or not dst or src == dst:
            return
        if edge_type not in ("knn", "bridge", "shortcut"):
            raise ValueError(f"Unsupported edge_type: {edge_type}")
        node = self._ensure_node(src)
        prev = node[edge_type].get(dst)
        w = float(weight)
        if prev is None or w > prev:
            node[edge_type][dst] = w
        self._enforce_max_degree(src)

    def _select_landmarks(self, vecs: np.ndarray, chat_ids: list[str], n_landmarks: int) -> list[str]:
        """Deterministic farthest-first landmark selection covering the semantic manifold."""
        n = len(chat_ids)
        target = min(int(n_landmarks), n)
        if target <= 0:
            return []
        if target == n:
            return list(chat_ids)

        selected_idx: list[int] = [0]
        max_sims = vecs @ vecs[0]
        max_sims[0] = np.inf
        for _ in range(1, target):
            nxt = int(np.argmin(max_sims))
            selected_idx.append(nxt)
            new_sims = vecs @ vecs[nxt]
            max_sims = np.maximum(max_sims, new_sims)
            max_sims[nxt] = np.inf
        return [chat_ids[i] for i in selected_idx]

    def build(
        self,
        vecs: np.ndarray,
        chat_ids: Sequence[str],
        island_ids: Optional[Sequence[Any]] = None,
        max_degree: int = 24,
        knn_budget: int = 16,
        bridge_budget: int = 4,
        shortcut_budget: int = 4,
        n_landmarks: int = 64,
        chunk_size: int = 512,
        bridge_min_sim: float = 0.32,
        bridge_max_sim: float = 0.72,
    ) -> "ImprovedGapJumpingGraph":
        """Exact chunked BLAS build extracting local kNN and cross-island bridges in one pass."""
        self.max_degree = max(0, int(max_degree))
        self.knn_budget = max(0, int(knn_budget))
        self.bridge_budget = max(0, int(bridge_budget))
        self.shortcut_budget = max(0, int(shortcut_budget))
        self.n_landmarks = max(0, int(n_landmarks))
        self.edges.clear()
        self.landmarks = []

        ids = [str(c) for c in chat_ids]
        n = len(ids)
        if n == 0:
            return self

        norm_vecs = _normalize_rows(vecs)
        if norm_vecs.shape[0] != n:
            raise ValueError(f"vecs rows ({norm_vecs.shape[0]}) != len(chat_ids) ({n})")

        has_islands = island_ids is not None and len(island_ids) == n
        island_arr = np.array([str(x) if x is not None else "" for x in island_ids], dtype=object) if has_islands else None

        self.landmarks = self._select_landmarks(norm_vecs, ids, self.n_landmarks)

        eff_knn = min(self.knn_budget, max(0, n - 1))
        eff_bridge = min(self.bridge_budget, max(0, n - 1)) if has_islands else 0
        csize = max(1, int(chunk_size))

        for s in range(0, n, csize):
            e = min(n, s + csize)
            # Exact chunked BLAS similarity matrix against the ENTIRE corpus
            sims = norm_vecs[s:e] @ norm_vecs.T

            for local_i in range(e - s):
                g_i = s + local_i
                src_id = ids[g_i]
                node = self._ensure_node(src_id)
                row = sims[local_i]
                row[g_i] = -np.inf

                # 1) Top-k local kNN neighbors
                if eff_knn > 0:
                    if n - 1 > eff_knn:
                        top_idx = np.argpartition(row, -eff_knn)[-eff_knn:]
                        top_idx = top_idx[np.argsort(-row[top_idx])]
                    else:
                        top_idx = np.argsort(-row)[:eff_knn]
                    for dst_i in top_idx:
                        w = float(row[int(dst_i)])
                        if np.isfinite(w):
                            node["knn"][ids[int(dst_i)]] = w

                # 2) Top-b cross-island bridge neighbors in mid-band [0.32, 0.72] from SAME matmul
                if eff_bridge > 0 and island_arr is not None:
                    my_island = island_arr[g_i]
                    if my_island != "":
                        mask = (
                            (island_arr != my_island)
                            & (island_arr != "")
                            & (row >= bridge_min_sim)
                            & (row <= bridge_max_sim)
                        )
                        cand_idx = np.flatnonzero(mask)
                        if cand_idx.size > 0:
                            cand_w = row[cand_idx]
                            if cand_idx.size > eff_bridge:
                                pick = np.argpartition(cand_w, -eff_bridge)[-eff_bridge:]
                                top_b = cand_idx[pick[np.argsort(-cand_w[pick])]]
                            else:
                                top_b = cand_idx[np.argsort(-cand_w)]
                            for dst_i in top_b:
                                node["bridge"][ids[int(dst_i)]] = float(row[int(dst_i)])

                self._enforce_max_degree(src_id)

        return self

    def record_jump(
        self,
        src_chat_id: str,
        dst_chat_id: str,
        query_vec: np.ndarray,
        src_landmark: Any,
        dst_landmark: Any,
        window: int = 12,
        coherence_thresh: float = 0.35,
    ) -> bool:
        """Multi-Bucket Spectral Coherence Gate for wiring permanent shortcut edges.

        Buffers jumps per (src_landmark, dst_landmark) bucket so interleaved workflows
        never cancel out while random noise yields 0 false triggers.
        Returns True if a permanent shortcut edge was wired.
        """
        src = str(src_chat_id)
        dst = str(dst_chat_id)
        if not src or not dst or src == dst:
            return False

        q = _normalize_vec(query_vec)
        if float(np.linalg.norm(q)) <= 1e-9:
            return False

        win = max(4, int(window))
        bucket_key = (src_landmark, dst_landmark)
        bucket = self._jump_buckets.get(bucket_key)
        if bucket is None or bucket.maxlen != win:
            old = list(bucket) if bucket is not None else []
            bucket = deque(old[-win:], maxlen=win)
            self._jump_buckets[bucket_key] = bucket
        self._jump_buckets.move_to_end(bucket_key)
        while len(self._jump_buckets) > self._max_jump_buckets:
            self._jump_buckets.popitem(last=False)

        bucket.append((src, dst, q))

        m = len(bucket)
        min_samples = min(4, win)
        if m < min_samples:
            return False

        mat = np.vstack([entry[2] for entry in bucket]).astype(np.float32)
        # Normalized top-eigenvalue spectral coherence:
        # 0.0 for orthogonal/isotropic noise, 1.0 for perfectly aligned workflow jumps.
        sv = np.linalg.svd(mat, compute_uv=False)
        lambda_max = float(sv[0] ** 2)
        coherence = (lambda_max - 1.0) / max(1.0, float(m - 1))

        if coherence >= float(coherence_thresh):
            weight = float(min(1.0, max(0.0, coherence)))
            self.add_edge(src, dst, weight=weight, edge_type="shortcut")
            bucket.clear()
            return True
        return False

    @staticmethod
    def ensure_tables(con: sqlite3.Connection) -> None:
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS chat_geo_edges (
                src_chat_id TEXT,
                dst_chat_id TEXT,
                weight REAL,
                edge_type TEXT,
                updated_at TEXT,
                PRIMARY KEY (src_chat_id, dst_chat_id, edge_type)
            ) WITHOUT ROWID
            """
        )
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS chat_geo_landmarks (
                slot INTEGER PRIMARY KEY,
                chat_id TEXT
            )
            """
        )
        con.execute(
            "CREATE INDEX IF NOT EXISTS idx_chat_geo_edges_type_weight ON chat_geo_edges(edge_type, weight DESC)"
        )

    def save_to_sqlite(self, con: sqlite3.Connection, preserve_shortcuts: bool = True) -> None:
        """Self-bootstrapping persistence of graph edges and landmarks to SQLite."""
        self.ensure_tables(con)
        if preserve_shortcuts:
            con.execute("DELETE FROM chat_geo_edges WHERE edge_type IN ('knn', 'bridge')")
        else:
            con.execute("DELETE FROM chat_geo_edges")
        con.execute("DELETE FROM chat_geo_landmarks")

        now = _utc_now_iso()
        edge_rows: list[tuple[str, str, float, str, str]] = []
        for src_id, by_type in self.edges.items():
            for etype, dst_map in by_type.items():
                for dst_id, w in dst_map.items():
                    edge_rows.append((src_id, dst_id, float(w), etype, now))

        if edge_rows:
            con.executemany(
                """
                INSERT INTO chat_geo_edges(src_chat_id, dst_chat_id, weight, edge_type, updated_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                edge_rows,
            )

        if self.landmarks:
            con.executemany(
                "INSERT INTO chat_geo_landmarks(slot, chat_id) VALUES (?, ?)",
                [(slot, str(cid)) for slot, cid in enumerate(self.landmarks)],
            )

        con.commit()

    @classmethod
    def load_from_sqlite(cls, con: sqlite3.Connection) -> "ImprovedGapJumpingGraph":
        """Reconstruct ImprovedGapJumpingGraph from SQLite tables."""
        graph = cls()
        has_edges = con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='chat_geo_edges'"
        ).fetchone()
        if has_edges:
            for r in con.execute(
                "SELECT src_chat_id, dst_chat_id, weight, edge_type FROM chat_geo_edges"
            ).fetchall():
                src, dst, w, etype = str(r[0]), str(r[1]), float(r[2]), str(r[3])
                if etype in ("knn", "bridge", "shortcut"):
                    node = graph._ensure_node(src)
                    node[etype][dst] = w

        has_lm = con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='chat_geo_landmarks'"
        ).fetchone()
        if has_lm:
            rows = con.execute("SELECT chat_id FROM chat_geo_landmarks ORDER BY slot ASC").fetchall()
            graph.landmarks = [str(r[0]) for r in rows]

        return graph

    @staticmethod
    def get_shortcuts_for_chat(
        con: sqlite3.Connection, chat_id: str, limit: int = 12
    ) -> list[tuple[str, float]]:
        return get_shortcuts_for_chat(con, chat_id, limit=limit)

    @staticmethod
    def get_bridges(con: sqlite3.Connection, limit: int = 30) -> list[dict[str, Any]]:
        return get_bridges(con, limit=limit)


def get_shortcuts_for_chat(
    con: sqlite3.Connection, chat_id: str, limit: int = 12
) -> list[tuple[str, float]]:
    """Return top permanent shortcut neighbors for chat_id as [(dst_chat_id, weight), ...]."""
    lim = int(limit)
    if lim <= 0:
        return []
    try:
        rows = con.execute(
            """
            SELECT dst_chat_id, weight
            FROM chat_geo_edges
            WHERE src_chat_id = ? AND edge_type = 'shortcut'
            ORDER BY weight DESC
            LIMIT ?
            """,
            (str(chat_id), lim),
        ).fetchall()
        return [(str(r[0]), float(r[1])) for r in rows]
    except Exception:
        return []


def get_bridges(con: sqlite3.Connection, limit: int = 30) -> list[dict[str, Any]]:
    """Return top deduplicated cross-island semantic bridges from chat_geo_edges."""
    lim = int(limit)
    if lim <= 0:
        return []
    try:
        rows = con.execute(
            """
            SELECT src_chat_id, dst_chat_id, weight, updated_at
            FROM chat_geo_edges
            WHERE edge_type = 'bridge'
            ORDER BY weight DESC
            LIMIT ?
            """,
            (max(lim * 3, 60),),
        ).fetchall()
    except Exception:
        return []

    out: list[dict[str, Any]] = []
    seen_pairs: set[tuple[str, str]] = set()
    for r in rows:
        a, b = str(r[0]), str(r[1])
        pair = (a, b) if a < b else (b, a)
        if pair in seen_pairs:
            continue
        seen_pairs.add(pair)
        out.append(
            {
                "src_chat_id": a,
                "dst_chat_id": b,
                "weight": float(r[2]),
                "updated_at": str(r[3] or ""),
            }
        )
        if len(out) >= lim:
            break
    return out
