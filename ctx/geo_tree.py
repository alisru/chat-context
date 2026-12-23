"""Persistent Expanding 7x7x7 Topic Tree (v2.3.0).

Pure stdlib + numpy hierarchical spherical k-means topic tree with:
- Adaptive branching k = min(7, max(2, n // min_split_size)) (no forced 7-way fragmentation)
- Early stop when intra-node mean cosine > stop_intra_cos
- O(depth) incremental insertion with running centroid updates, leaf splitting,
  and drift-triggered local rebalancing (cos(old, new) < 0.92)
- Self-bootstrapping SQLite persistence (topic_tree_nodes & topic_tree_membership)
- Nested Topic -> Subtopic -> Micro-cluster hierarchy JSON export
"""
from __future__ import annotations

from dataclasses import dataclass, field
import sqlite3
from typing import Any, Optional, Sequence

import numpy as np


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


def _node_sort_key(node_id: str) -> tuple[int, ...]:
    if node_id == "root":
        return (-1,)
    parts: list[int] = []
    for p in node_id.split("."):
        try:
            parts.append(int(p))
        except ValueError:
            parts.append(0)
    return tuple(parts)


@dataclass
class TreeNode:
    node_id: str
    parent_id: Optional[str]
    depth: int
    label: str = ""
    item_count: int = 0
    is_leaf: bool = True
    center: Optional[np.ndarray] = None
    sum_vec: Optional[np.ndarray] = None
    anchor_center: Optional[np.ndarray] = None
    child_ids: list[str] = field(default_factory=list)
    child_protos: Optional[np.ndarray] = None
    item_ids: list[str] = field(default_factory=list)


class Expanding777Tree:
    """Adaptive 7x7x7 spherical k-means topic tree with incremental updates and SQLite persistence."""

    def __init__(
        self,
        max_leaf_size: int = 28,
        min_split_size: int = 8,
        max_depth: int = 3,
        stop_intra_cos: float = 0.88,
        drift_rebalance_cos: float = 0.92,
    ) -> None:
        self.max_leaf_size = int(max_leaf_size)
        self.min_split_size = int(min_split_size)
        self.max_depth = int(max_depth)
        self.stop_intra_cos = float(stop_intra_cos)
        self.drift_rebalance_cos = float(drift_rebalance_cos)

        self.dim: int = 0
        self.nodes: dict[str, TreeNode] = {}
        self.membership: dict[str, str] = {}
        self._item_vecs: dict[str, np.ndarray] = {}

    @staticmethod
    def _spherical_kmeans(
        vecs: np.ndarray,
        k: int,
        max_iter: int = 20,
        seed: int = 42,
    ) -> tuple[np.ndarray, np.ndarray]:
        """Spherical k-means with cosine k-means++ initialization."""
        n, d = vecs.shape
        k = max(1, min(int(k), n))
        if k == 1 or n <= 1:
            center = _normalize_vec(vecs.sum(axis=0))
            return np.zeros(n, dtype=np.int32), center.reshape(1, d)

        rng = np.random.default_rng(seed)
        chosen: list[int] = [int(rng.integers(0, n))]
        centers = np.empty((k, d), dtype=np.float32)
        centers[0] = vecs[chosen[0]]
        actual_k = 1

        # Cosine k-means++ seeding (float64 probabilities avoid float32 sum-to-1 drift)
        for c_idx in range(1, k):
            sims = vecs @ centers[:actual_k].T
            max_sim = sims.max(axis=1).astype(np.float64)
            dist_sq = np.clip(1.0 - max_sim, 0.0, 2.0) ** 2
            dist_sq[chosen] = 0.0
            total = float(dist_sq.sum())
            if total <= 1e-12:
                break
            probs = dist_sq / total
            nxt = int(rng.choice(n, p=probs))
            chosen.append(nxt)
            centers[actual_k] = vecs[nxt]
            actual_k += 1

        centers = centers[:actual_k]
        labels = np.full(n, -1, dtype=np.int32)
        for _ in range(max_iter):
            sims = vecs @ centers.T
            new_labels = np.argmax(sims, axis=1).astype(np.int32)
            if np.array_equal(new_labels, labels):
                break
            labels = new_labels
            for c_idx in range(actual_k):
                mask = labels == c_idx
                if np.any(mask):
                    centers[c_idx] = _normalize_vec(vecs[mask].sum(axis=0))

        # Compact out any empty clusters
        unique_c = [c for c in range(actual_k) if np.any(labels == c)]
        if len(unique_c) < actual_k:
            remap = {old: new for new, old in enumerate(unique_c)}
            labels = np.array([remap[int(x)] for x in labels], dtype=np.int32)
            centers = centers[unique_c]

        return labels, centers

    def _next_child_id(self, parent_id: str, idx: int) -> str:
        if parent_id == "root":
            return str(idx)
        return f"{parent_id}.{idx}"

    def _build_node(
        self,
        node_id: str,
        parent_id: Optional[str],
        depth: int,
        vecs: np.ndarray,
        item_ids: list[str],
    ) -> TreeNode:
        n = len(item_ids)
        sum_v = vecs.sum(axis=0).astype(np.float32) if n > 0 else np.zeros(self.dim, dtype=np.float32)
        center = _normalize_vec(sum_v)
        mean_cos = float(np.mean(vecs @ center)) if n > 0 else 1.0

        node = TreeNode(
            node_id=node_id,
            parent_id=parent_id,
            depth=depth,
            label="",
            item_count=n,
            is_leaf=True,
            center=center,
            sum_vec=sum_v,
            anchor_center=center.copy(),
            child_ids=[],
            child_protos=None,
            item_ids=[],
        )
        self.nodes[node_id] = node

        should_stop = (
            depth >= self.max_depth
            or n < 2
            or mean_cos > self.stop_intra_cos
            or (depth > 0 and n <= self.max_leaf_size)
            or (depth == 0 and n <= self.max_leaf_size and n < 2 * self.min_split_size)
        )
        if should_stop:
            node.is_leaf = True
            node.item_ids = list(item_ids)
            for iid in item_ids:
                self.membership[iid] = node_id
            return node

        k = min(7, max(2, n // max(1, self.min_split_size)))
        k = min(k, n)
        seed = 42 + depth * 97 + (sum(ord(ch) for ch in node_id) % 997)
        labels, _ = self._spherical_kmeans(vecs, k=k, max_iter=20, seed=seed)
        unique_labels = sorted(set(int(x) for x in labels))
        if len(unique_labels) <= 1:
            node.is_leaf = True
            node.item_ids = list(item_ids)
            for iid in item_ids:
                self.membership[iid] = node_id
            return node

        # Order children by descending cluster size for stable deterministic IDs
        groups: list[tuple[int, list[int]]] = []
        for lbl in unique_labels:
            idxs = [i for i, x in enumerate(labels) if int(x) == lbl]
            if idxs:
                groups.append((len(idxs), idxs))
        groups.sort(key=lambda g: (-g[0], g[1][0]))

        node.is_leaf = False
        child_ids: list[str] = []
        protos: list[np.ndarray] = []
        for child_slot, (_, idxs) in enumerate(groups):
            cid = self._next_child_id(node_id, child_slot)
            c_vecs = vecs[idxs]
            c_items = [item_ids[i] for i in idxs]
            child_node = self._build_node(cid, node_id, depth + 1, c_vecs, c_items)
            child_ids.append(cid)
            protos.append(child_node.center)

        node.child_ids = child_ids
        node.child_protos = np.vstack(protos).astype(np.float32) if protos else None
        return node

    def fit_bulk(
        self,
        vecs: np.ndarray,
        item_ids: Sequence[str],
        max_leaf_size: Optional[int] = None,
        min_split_size: Optional[int] = None,
        max_depth: Optional[int] = None,
        stop_intra_cos: Optional[float] = None,
    ) -> "Expanding777Tree":
        """Top-down recursive spherical k-means bulk fit."""
        if max_leaf_size is not None:
            self.max_leaf_size = int(max_leaf_size)
        if min_split_size is not None:
            self.min_split_size = int(min_split_size)
        if max_depth is not None:
            self.max_depth = int(max_depth)
        if stop_intra_cos is not None:
            self.stop_intra_cos = float(stop_intra_cos)

        self.nodes.clear()
        self.membership.clear()
        self._item_vecs.clear()

        ids_list = [str(x) for x in item_ids]
        if len(ids_list) == 0:
            self.dim = 0
            return self

        norm_vecs = _normalize_rows(vecs)
        if norm_vecs.shape[0] != len(ids_list):
            raise ValueError(f"vecs rows ({norm_vecs.shape[0]}) != len(item_ids) ({len(ids_list)})")
        self.dim = int(norm_vecs.shape[1])

        for idx, iid in enumerate(ids_list):
            self._item_vecs[iid] = norm_vecs[idx].copy()

        self._build_node("root", None, 0, norm_vecs, ids_list)
        return self

    def _refresh_parent_protos(self, node_id: str) -> None:
        node = self.nodes.get(node_id)
        if not node or not node.child_ids:
            return
        protos = [
            self.nodes[cid].center
            for cid in node.child_ids
            if cid in self.nodes and self.nodes[cid].center is not None
        ]
        if protos:
            node.child_protos = np.vstack(protos).astype(np.float32)

    def _collect_subtree_items(self, node_id: str) -> list[str]:
        node = self.nodes.get(node_id)
        if not node:
            return []
        if node.is_leaf:
            return list(node.item_ids)
        out: list[str] = []
        for cid in node.child_ids:
            out.extend(self._collect_subtree_items(cid))
        return out

    def _delete_descendants(self, node_id: str) -> None:
        node = self.nodes.get(node_id)
        if not node:
            return
        for cid in list(node.child_ids):
            self._delete_descendants(cid)
            self.nodes.pop(cid, None)
        node.child_ids = []
        node.child_protos = None

    def _local_rebalance(self, parent_id: str) -> bool:
        """Re-cluster a parent subtree locally when a child centroid drifts past threshold."""
        parent = self.nodes.get(parent_id)
        if not parent:
            return False
        sub_items = self._collect_subtree_items(parent_id)
        avail_items = [iid for iid in sub_items if iid in self._item_vecs]
        if len(avail_items) < 2 or len(avail_items) < len(sub_items):
            # If loaded from SQLite without raw vectors, re-anchor centroids cleanly
            for cid in parent.child_ids:
                ch = self.nodes.get(cid)
                if ch and ch.center is not None:
                    ch.anchor_center = ch.center.copy()
            self._refresh_parent_protos(parent_id)
            return False

        sub_vecs = np.vstack([self._item_vecs[iid] for iid in avail_items]).astype(np.float32)
        old_label = parent.label
        p_parent = parent.parent_id
        p_depth = parent.depth
        self._delete_descendants(parent_id)
        rebuilt = self._build_node(parent_id, p_parent, p_depth, sub_vecs, avail_items)
        rebuilt.label = old_label
        if p_parent is not None:
            self._refresh_parent_protos(p_parent)
        return True

    def _split_leaf(self, leaf_id: str) -> bool:
        """Split an over-capacity leaf node into adaptive children."""
        leaf = self.nodes.get(leaf_id)
        if not leaf or not leaf.is_leaf or leaf.depth >= self.max_depth:
            return False
        avail_items = [iid for iid in leaf.item_ids if iid in self._item_vecs]
        if len(avail_items) < 2 or len(avail_items) < len(leaf.item_ids):
            return False

        sub_vecs = np.vstack([self._item_vecs[iid] for iid in avail_items]).astype(np.float32)
        k = min(7, max(2, len(avail_items) // max(1, self.min_split_size)))
        k = min(k, len(avail_items))
        seed = 42 + leaf.depth * 97 + len(avail_items)
        labels, _ = self._spherical_kmeans(sub_vecs, k=k, max_iter=20, seed=seed)
        unique_labels = sorted(set(int(x) for x in labels))
        if len(unique_labels) <= 1:
            return False

        groups: list[tuple[int, list[int]]] = []
        for lbl in unique_labels:
            idxs = [i for i, x in enumerate(labels) if int(x) == lbl]
            if idxs:
                groups.append((len(idxs), idxs))
        groups.sort(key=lambda g: (-g[0], g[1][0]))

        leaf.is_leaf = False
        leaf.item_ids = []
        child_ids: list[str] = []
        protos: list[np.ndarray] = []
        for slot, (_, idxs) in enumerate(groups):
            cid = self._next_child_id(leaf_id, slot)
            c_vecs = sub_vecs[idxs]
            c_items = [avail_items[i] for i in idxs]
            child_node = self._build_node(cid, leaf_id, leaf.depth + 1, c_vecs, c_items)
            child_ids.append(cid)
            protos.append(child_node.center)

        leaf.child_ids = child_ids
        leaf.child_protos = np.vstack(protos).astype(np.float32)
        leaf.anchor_center = leaf.center.copy() if leaf.center is not None else None
        return True

    def add_incremental(self, vec: np.ndarray, item_id: str) -> str:
        """Route a single vector down the tree in O(depth), update centroids, split/rebalance if needed."""
        iid = str(item_id)
        v = _normalize_vec(vec)
        if self.dim == 0:
            self.dim = int(v.shape[0])

        # If tree is empty, bootstrap root leaf
        if "root" not in self.nodes:
            root = TreeNode(
                node_id="root",
                parent_id=None,
                depth=0,
                label="",
                item_count=1,
                is_leaf=True,
                center=v.copy(),
                sum_vec=v.copy(),
                anchor_center=v.copy(),
                child_ids=[],
                child_protos=None,
                item_ids=[iid],
            )
            self.nodes["root"] = root
            self.membership[iid] = "root"
            self._item_vecs[iid] = v.copy()
            return "root"

        # If re-inserting an existing item_id, update vector and adjust ancestor centroids
        if iid in self.membership:
            leaf_id = self.membership[iid]
            old_v = self._item_vecs.get(iid)
            self._item_vecs[iid] = v.copy()
            if old_v is not None:
                delta = v - old_v
                cur_id: Optional[str] = leaf_id
                parents_to_refresh: list[str] = []
                seen: set[str] = set()
                while cur_id and cur_id not in seen:
                    seen.add(cur_id)
                    node = self.nodes.get(cur_id)
                    if node is None:
                        break
                    if node.sum_vec is None:
                        base = node.center if node.center is not None else np.zeros(self.dim, dtype=np.float32)
                        node.sum_vec = (base * max(1, node.item_count)).astype(np.float32)
                    node.sum_vec = node.sum_vec + delta
                    node.center = _normalize_vec(node.sum_vec)
                    if node.parent_id is not None:
                        parents_to_refresh.append(node.parent_id)
                    cur_id = node.parent_id
                for pid in parents_to_refresh:
                    self._refresh_parent_protos(pid)
            return leaf_id

        # O(depth) routing down the tree
        cur = self.nodes["root"]
        path: list[TreeNode] = [cur]
        while (not cur.is_leaf) and cur.child_ids and cur.child_protos is not None:
            sims = cur.child_protos @ v
            best_slot = int(np.argmax(sims))
            next_id = cur.child_ids[best_slot]
            cur = self.nodes[next_id]
            path.append(cur)

        # Update running centroids along path
        for node in path:
            if node.sum_vec is None:
                base = node.center if node.center is not None else np.zeros(self.dim, dtype=np.float32)
                node.sum_vec = (base * max(1, node.item_count)).astype(np.float32)
            node.sum_vec = node.sum_vec + v
            node.item_count += 1
            node.center = _normalize_vec(node.sum_vec)

        for idx in range(len(path) - 1):
            self._refresh_parent_protos(path[idx].node_id)

        leaf = path[-1]
        leaf.item_ids.append(iid)
        self.membership[iid] = leaf.node_id
        self._item_vecs[iid] = v.copy()

        # Check drift-triggered local rebalance: cos(old, new) < 0.92
        rebalanced = False
        if leaf.anchor_center is not None and leaf.center is not None and leaf.parent_id is not None:
            drift_cos = float(np.dot(leaf.anchor_center, leaf.center))
            if drift_cos < self.drift_rebalance_cos:
                rebalanced = self._local_rebalance(leaf.parent_id)

        # Check leaf split if leaf exceeds max_leaf_size
        if not rebalanced:
            cur_leaf_id = self.membership.get(iid, leaf.node_id)
            cur_leaf = self.nodes.get(cur_leaf_id)
            if (
                cur_leaf is not None
                and cur_leaf.is_leaf
                and cur_leaf.item_count > self.max_leaf_size
                and cur_leaf.depth < self.max_depth
            ):
                self._split_leaf(cur_leaf_id)

        return self.membership[iid]

    def get_ancestors(self, leaf_node_id: str) -> tuple[Optional[str], Optional[str]]:
        """Return (depth1_id, depth2_id) for a given node_id."""
        d1: Optional[str] = None
        d2: Optional[str] = None
        cur_id: Optional[str] = leaf_node_id
        seen: set[str] = set()
        while cur_id and cur_id not in seen:
            seen.add(cur_id)
            node = self.nodes.get(cur_id)
            if not node:
                break
            if node.depth == 1:
                d1 = node.node_id
            elif node.depth == 2:
                d2 = node.node_id
            cur_id = node.parent_id
        return d1, d2

    @staticmethod
    def ensure_tables(con: sqlite3.Connection) -> None:
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS topic_tree_nodes (
                node_id TEXT PRIMARY KEY,
                parent_id TEXT,
                depth INTEGER,
                label TEXT,
                item_count INTEGER,
                is_leaf INTEGER,
                center_blob BLOB,
                child_protos_blob BLOB
            )
            """
        )
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS topic_tree_membership (
                chat_id TEXT PRIMARY KEY,
                leaf_node_id TEXT,
                depth1_id TEXT,
                depth2_id TEXT
            )
            """
        )
        con.execute(
            "CREATE INDEX IF NOT EXISTS idx_topic_tree_mem_leaf ON topic_tree_membership(leaf_node_id)"
        )
        con.execute(
            "CREATE INDEX IF NOT EXISTS idx_topic_tree_mem_d1 ON topic_tree_membership(depth1_id)"
        )

    def save_to_sqlite(self, con: sqlite3.Connection) -> None:
        """Self-bootstrapping persistence of topic tree nodes and memberships to SQLite."""
        self.ensure_tables(con)
        con.execute("DELETE FROM topic_tree_nodes")
        con.execute("DELETE FROM topic_tree_membership")

        node_rows: list[tuple[Any, ...]] = []
        for nid in sorted(self.nodes.keys(), key=_node_sort_key):
            node = self.nodes[nid]
            c_blob = node.center.astype(np.float32).tobytes() if node.center is not None else b""
            if node.child_ids and node.child_protos is not None and node.child_protos.size > 0:
                cp_blob = node.child_protos.astype(np.float32).tobytes()
            else:
                cp_blob = b""
            node_rows.append(
                (
                    node.node_id,
                    node.parent_id,
                    int(node.depth),
                    str(node.label or ""),
                    int(node.item_count),
                    1 if node.is_leaf else 0,
                    c_blob,
                    cp_blob,
                )
            )
        if node_rows:
            con.executemany(
                """
                INSERT INTO topic_tree_nodes(
                    node_id, parent_id, depth, label, item_count, is_leaf, center_blob, child_protos_blob
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                node_rows,
            )

        mem_rows: list[tuple[Any, ...]] = []
        for chat_id, leaf_id in self.membership.items():
            d1, d2 = self.get_ancestors(leaf_id)
            mem_rows.append((str(chat_id), str(leaf_id), d1, d2))
        if mem_rows:
            con.executemany(
                """
                INSERT INTO topic_tree_membership(chat_id, leaf_node_id, depth1_id, depth2_id)
                VALUES (?, ?, ?, ?)
                """,
                mem_rows,
            )

        con.commit()

    @classmethod
    def load_from_sqlite(cls, con: sqlite3.Connection) -> "Expanding777Tree":
        """Reconstruct Expanding777Tree from SQLite tables."""
        tree = cls()
        has_table = con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='topic_tree_nodes'"
        ).fetchone()
        if not has_table:
            return tree

        rows = con.execute(
            """
            SELECT node_id, parent_id, depth, label, item_count, is_leaf, center_blob, child_protos_blob
            FROM topic_tree_nodes
            """
        ).fetchall()
        if not rows:
            return tree

        child_map: dict[str, list[str]] = {}
        raw_protos: dict[str, bytes] = {}
        for r in rows:
            nid = str(r[0])
            pid = str(r[1]) if r[1] is not None else None
            depth = int(r[2] or 0)
            label = str(r[3] or "")
            item_count = int(r[4] or 0)
            is_leaf = bool(r[5])
            c_blob = r[6] or b""
            cp_blob = r[7] or b""

            center = np.frombuffer(c_blob, dtype=np.float32).copy() if c_blob else None
            if center is not None and tree.dim == 0:
                tree.dim = int(center.shape[0])
            sum_vec = (center * max(1, item_count)).astype(np.float32) if center is not None else None

            tree.nodes[nid] = TreeNode(
                node_id=nid,
                parent_id=pid,
                depth=depth,
                label=label,
                item_count=item_count,
                is_leaf=is_leaf,
                center=center,
                sum_vec=sum_vec,
                anchor_center=center.copy() if center is not None else None,
                child_ids=[],
                child_protos=None,
                item_ids=[],
            )
            if pid is not None:
                child_map.setdefault(pid, []).append(nid)
            if cp_blob:
                raw_protos[nid] = cp_blob

        for nid, node in tree.nodes.items():
            cids = sorted(child_map.get(nid, []), key=_node_sort_key)
            node.child_ids = cids
            if cids:
                cp_blob = raw_protos.get(nid, b"")
                if cp_blob and tree.dim > 0 and len(cp_blob) == len(cids) * tree.dim * 4:
                    node.child_protos = np.frombuffer(cp_blob, dtype=np.float32).reshape(len(cids), tree.dim).copy()
                else:
                    protos = [tree.nodes[c].center for c in cids if tree.nodes[c].center is not None]
                    if protos:
                        node.child_protos = np.vstack(protos).astype(np.float32)

        has_mem = con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='topic_tree_membership'"
        ).fetchone()
        if has_mem:
            for r in con.execute("SELECT chat_id, leaf_node_id FROM topic_tree_membership").fetchall():
                cid = str(r[0])
                lid = str(r[1])
                tree.membership[cid] = lid
                if lid in tree.nodes:
                    tree.nodes[lid].item_ids.append(cid)

        return tree

    @staticmethod
    def get_hierarchy_json(con: sqlite3.Connection) -> dict[str, Any]:
        """Return a clean nested Topic -> Subtopic -> Micro-cluster JSON tree."""
        return get_hierarchy_json(con)


def get_hierarchy_json(con: sqlite3.Connection) -> dict[str, Any]:
    """Return a clean nested Topic -> Subtopic -> Micro-cluster JSON tree for UI/API/MCP."""
    has_table = con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='topic_tree_nodes'"
    ).fetchone()
    if not has_table:
        return {}

    rows = con.execute(
        "SELECT node_id, parent_id, depth, label, item_count, is_leaf FROM topic_tree_nodes"
    ).fetchall()
    if not rows:
        return {}

    nodes_by_id: dict[str, dict[str, Any]] = {}
    children_by_parent: dict[Optional[str], list[str]] = {}
    for r in rows:
        nid = str(r[0])
        pid = str(r[1]) if r[1] is not None else None
        depth = int(r[2] or 0)
        label = str(r[3] or "") or ("All Topics" if nid == "root" else f"Cluster {nid}")
        nodes_by_id[nid] = {
            "node_id": nid,
            "depth": depth,
            "label": label,
            "item_count": int(r[4] or 0),
            "is_leaf": bool(r[5]),
            "children": [],
        }
        children_by_parent.setdefault(pid, []).append(nid)

    def _assemble(nid: str, visiting: set[str] | None = None) -> dict[str, Any]:
        seen = set() if visiting is None else visiting
        entry = dict(nodes_by_id[nid])
        if nid in seen:
            entry["children"] = []
            return entry
        seen.add(nid)
        cids = [c for c in children_by_parent.get(nid, []) if c not in seen]
        kids = [_assemble(c, seen) for c in cids]
        seen.discard(nid)
        kids.sort(key=lambda x: (-x["item_count"], _node_sort_key(x["node_id"])))
        entry["children"] = kids
        return entry

    if "root" in nodes_by_id:
        return _assemble("root")

    roots = children_by_parent.get(None, [])
    if not roots:
        return {}
    return _assemble(roots[0])
