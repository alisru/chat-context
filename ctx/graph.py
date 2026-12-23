from __future__ import annotations

from collections import Counter, deque
from datetime import datetime, timezone
import re
import sqlite3
import threading
from typing import Any, Iterable, Sequence

import numpy as np

# Deterministic entity extraction patterns (zero LLM calls)
_FENCED_CODE_RE = re.compile(r"```[\s\S]*?```")
_WIKILINK_RE = re.compile(r"\[\[([^\]\n|]+?)(?:\|[^\]\n]+)?\]\]")
_BACKTICK_RE = re.compile(r"(?<!`)`([^`\n]{2,100})`(?!`)")
_QQC_COORD_RE = re.compile(r"(?<![A-Za-z0-9_.])Q?[1-7]\.[1-7]\.[1-7](?![0-9.])")
_ENTITY_KEY_RE = re.compile(
    r"(?<![A-Za-z0-9_./:-])"
    r"(?:"
    r"[a-z][a-z0-9]*(?::[a-z0-9_.-]+)+"
    r"|[a-z][a-z0-9]*(?:_[a-z0-9]+){1,5}"
    r"|[a-zA-Z0-9_.-]+/[a-zA-Z0-9_./-]+"
    r")"
    r"(?![A-Za-z0-9_/:-]|\.[A-Za-z0-9_])"
)
_NUMERIC_RATIO_RE = re.compile(r"^\d+/\d+")

_STOP_ENTITY_KEYS = frozenset(
    {
        "e_g",
        "i_e",
        "http://",
        "https://",
        "and/or",
        "yes/no",
        "true/false",
        "read/write",
        "input/output",
        "on/off",
        "up/down",
        "in/out",
        "n/a",
        "w/o",
        "either/or",
        "he/she",
        "his/her",
    }
)

# Rolling directional buffer for coherence-gated co-retrieval persistence (window=12)
_CO_RETRIEVAL_WINDOW = 12
_CO_RETRIEVAL_MIN_COUNT = 3
_CO_RETRIEVAL_MIN_COHERENCE = 0.35
_CO_RETRIEVAL_BUFFER: dict[tuple[str, int], deque[tuple[int, float]]] = {}
_CO_RETRIEVAL_LOCK = threading.Lock()


def _co_retrieval_db_key(con: sqlite3.Connection) -> str:
    try:
        for r in con.execute("PRAGMA database_list").fetchall():
            if len(r) >= 3 and r[1] == "main":
                p = str(r[2] or "")
                return p if p else f"mem:{id(con)}"
    except Exception:
        pass
    return f"con:{id(con)}"


def reset_co_retrieval_buffer() -> None:
    """Clear the in-memory rolling co-retrieval buffer (useful for tests)."""
    with _CO_RETRIEVAL_LOCK:
        _CO_RETRIEVAL_BUFFER.clear()


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _table_exists(con: sqlite3.Connection, table_name: str) -> bool:
    try:
        row = con.execute(
            "SELECT 1 FROM sqlite_master WHERE type IN ('table', 'view') AND name = ?",
            (table_name,),
        ).fetchone()
        return row is not None
    except sqlite3.Error:
        return False


def _parse_iso(ts: str) -> datetime | None:
    s = ts.strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def extract_entities_from_text(text: str | None) -> list[dict[str, str]]:
    """Deterministically extract wikilinks, backticked symbols, Q.q.c coords, and entity_key terms."""
    if not text:
        return []

    seen: set[tuple[str, str]] = set()
    entities: list[dict[str, str]] = []

    def _add(node_type: str, ref_id: str, label: str) -> None:
        ref = ref_id.strip()
        lbl = label.strip()
        if not ref or not lbl:
            return
        key = (node_type, ref)
        if key not in seen:
            seen.add(key)
            entities.append({"node_type": node_type, "ref_id": ref, "label": lbl})

    for m in _WIKILINK_RE.finditer(text):
        raw = " ".join(m.group(1).split())
        if raw and not raw.lower().startswith("canvas:"):
            _add("wikilink", raw.lower(), raw)

    prose = _FENCED_CODE_RE.sub(" ", text)

    for m in _BACKTICK_RE.finditer(prose):
        sym = m.group(1).strip()
        if not sym or len(sym) > 48 or any(ch.isspace() for ch in sym):
            continue
        if any(ch.isalnum() for ch in sym):
            _add("symbol", sym, sym)

    for m in _QQC_COORD_RE.finditer(text):
        coord = m.group(0)
        norm = coord if coord.startswith("Q") else f"Q{coord}"
        _add("coord", norm, norm)

    for m in _ENTITY_KEY_RE.finditer(prose):
        term = m.group(0)
        low = term.lower()
        if (
            low in _STOP_ENTITY_KEYS
            or low.startswith(("http://", "https://"))
            or _NUMERIC_RATIO_RE.match(term)
            or not any(ch.isalnum() for ch in term)
        ):
            continue
        _add("entity_key", low, term)

    return entities


def _upsert_node(
    con: sqlite3.Connection,
    node_type: str,
    ref_id: str,
    label: str,
    now_iso: str,
) -> int:
    con.execute(
        """
        INSERT INTO kg_nodes (node_type, ref_id, label, created_at)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(node_type, ref_id) DO UPDATE SET
            label = CASE
                WHEN length(excluded.label) > length(kg_nodes.label) THEN excluded.label
                ELSE kg_nodes.label
            END
        """,
        (node_type, ref_id, label, now_iso),
    )
    row = con.execute(
        "SELECT id FROM kg_nodes WHERE node_type = ? AND ref_id = ?",
        (node_type, ref_id),
    ).fetchone()
    return int(row[0])


def _upsert_edge(
    con: sqlite3.Connection,
    src_id: int,
    dst_id: int,
    rel_type: str,
    valid_from: str,
    now_iso: str,
    provenance_chat_id: str | None = None,
    provenance_msg_idx: int | None = None,
    base_weight: float = 1.0,
) -> None:
    clamped_w = min(5.0, float(base_weight))
    con.execute(
        """
        INSERT INTO kg_edges (
            src_id, dst_id, rel_type, base_weight, valid_from,
            created_at, provenance_chat_id, provenance_msg_idx
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(src_id, dst_id, rel_type, valid_from) DO UPDATE SET
            base_weight = MIN(5.0, MAX(kg_edges.base_weight, excluded.base_weight)),
            provenance_msg_idx = COALESCE(excluded.provenance_msg_idx, kg_edges.provenance_msg_idx)
        """,
        (
            src_id,
            dst_id,
            rel_type,
            clamped_w,
            valid_from,
            now_iso,
            provenance_chat_id,
            provenance_msg_idx,
        ),
    )


def _resolve_chat_started_iso(
    con: sqlite3.Connection,
    chat_ref: str,
    chunk_list: list[dict[str, Any]],
    fallback_iso: str,
) -> str:
    """Resolve a stable valid_from timestamp for a chat (never per-message ts)."""
    try:
        row = con.execute(
            "SELECT started, updated FROM chats WHERE id = ?",
            (chat_ref,),
        ).fetchone()
        if row:
            if row[0] and str(row[0]).strip():
                return str(row[0]).strip()
            if row[1] and str(row[1]).strip():
                return str(row[1]).strip()
    except sqlite3.OperationalError:
        pass

    chunk_ts = [
        str(ch.get("created_at")).strip()
        for ch in chunk_list
        if ch.get("created_at") and str(ch.get("created_at")).strip()
    ]
    if chunk_ts:
        return min(chunk_ts)
    return fallback_iso


def index_chat_graph(
    con: sqlite3.Connection,
    chat_id: str,
    chunks: Iterable[dict[str, Any]],
    canvases: Iterable[dict[str, Any]],
    *,
    max_deg_chat: int = 16,
) -> dict[str, int]:
    """Populate kg_nodes and kg_edges (mentions, part_of) using aggregate-before-upsert."""
    now_iso = _utc_now_iso()
    chat_ref = str(chat_id)
    chunk_list = list(chunks or ())
    chat_started_iso = _resolve_chat_started_iso(con, chat_ref, chunk_list, now_iso)
    chat_node_id = _upsert_node(con, "chat", chat_ref, f"chat:{chat_ref}", now_iso)

    nodes_touched = 1
    edges_touched = 0

    # Aggregate entity frequencies across all chunks of chat_id before upserting
    ent_counts: Counter[tuple[str, str]] = Counter()
    ent_labels: dict[tuple[str, str], str] = {}
    ent_first_msg: dict[tuple[str, str], int | None] = {}

    for idx, chunk in enumerate(chunk_list):
        text = chunk.get("text") or chunk.get("content") or ""
        msg_idx = chunk.get("msg_idx", chunk.get("idx", idx))
        msg_idx_int = int(msg_idx) if msg_idx is not None else None
        for ent in extract_entities_from_text(text):
            key = (ent["node_type"], ent["ref_id"])
            ent_counts[key] += 1
            prev_lbl = ent_labels.get(key, "")
            if len(ent["label"]) > len(prev_lbl):
                ent_labels[key] = ent["label"]
            if key not in ent_first_msg:
                ent_first_msg[key] = msg_idx_int

    for (node_type, ref_id), count in ent_counts.most_common(max(0, int(max_deg_chat))):
        ent_id = _upsert_node(con, node_type, ref_id, ent_labels[(node_type, ref_id)], now_iso)
        nodes_touched += 1
        weight = min(5.0, 1.0 + 0.1 * count)
        _upsert_edge(
            con,
            src_id=chat_node_id,
            dst_id=ent_id,
            rel_type="mentions",
            valid_from=chat_started_iso,
            now_iso=now_iso,
            provenance_chat_id=chat_ref,
            provenance_msg_idx=ent_first_msg.get((node_type, ref_id)),
            base_weight=weight,
        )
        edges_touched += 1

    for canvas in canvases or ():
        c_ref = str(canvas.get("id") or canvas.get("canvas_id") or canvas.get("title") or "")
        if not c_ref:
            continue
        c_label = str(canvas.get("title") or c_ref)
        c_valid_from = str(canvas.get("created_at") or chat_started_iso)
        canvas_node_id = _upsert_node(con, "canvas", c_ref, c_label, now_iso)
        nodes_touched += 1

        _upsert_edge(
            con,
            src_id=canvas_node_id,
            dst_id=chat_node_id,
            rel_type="part_of",
            valid_from=c_valid_from,
            now_iso=now_iso,
            provenance_chat_id=chat_ref,
            provenance_msg_idx=None,
        )
        edges_touched += 1

        c_text = f"{canvas.get('title', '')}\n{canvas.get('content', '')}"
        c_counts: Counter[tuple[str, str]] = Counter()
        c_labels: dict[tuple[str, str], str] = {}
        for ent in extract_entities_from_text(c_text):
            key = (ent["node_type"], ent["ref_id"])
            c_counts[key] += 1
            if len(ent["label"]) > len(c_labels.get(key, "")):
                c_labels[key] = ent["label"]

        for (node_type, ref_id), count in c_counts.most_common(max(0, int(max_deg_chat))):
            ent_id = _upsert_node(con, node_type, ref_id, c_labels[(node_type, ref_id)], now_iso)
            nodes_touched += 1
            _upsert_edge(
                con,
                src_id=canvas_node_id,
                dst_id=ent_id,
                rel_type="mentions",
                valid_from=c_valid_from,
                now_iso=now_iso,
                provenance_chat_id=chat_ref,
                provenance_msg_idx=None,
                base_weight=min(5.0, 1.0 + 0.1 * count),
            )
            edges_touched += 1

    con.commit()
    return {"nodes_touched": nodes_touched, "edges_touched": edges_touched}


def graph_context(
    con: sqlite3.Connection,
    seed_ref: str | int,
    max_hops: int = 2,
    at_time: str | None = None,
    limit: int = 25,
) -> list[dict[str, Any]]:
    """Retrieve bi-temporal k-hop neighborhood around seed_ref using a recursive CTE."""
    if max_hops < 1 or limit < 1 or seed_ref is None:
        return []
    if isinstance(seed_ref, str) and not seed_ref.strip():
        return []
    if not (_table_exists(con, "kg_nodes") and _table_exists(con, "kg_edges")):
        return []

    check_time = at_time or _utc_now_iso()

    if isinstance(seed_ref, int):
        seed_row = con.execute(
            "SELECT id, node_type, ref_id, label FROM kg_nodes WHERE id = ?",
            (seed_ref,),
        ).fetchone()
    else:
        seed_str = str(seed_ref)
        seed_row = con.execute(
            """
            SELECT id, node_type, ref_id, label
            FROM kg_nodes
            WHERE ref_id = ? OR (node_type || ':' || ref_id) = ?
            ORDER BY access_count DESC, id ASC
            LIMIT 1
            """,
            (seed_str, seed_str),
        ).fetchone()

    if seed_row is None:
        return []

    seed_id = int(seed_row[0])

    rows = con.execute(
        """
        WITH RECURSIVE traverse(
            node_id, hop, edge_id, via_node_id, rel_type,
            direction, eff_weight, valid_from, valid_to, path
        ) AS (
            SELECT
                ?, 0, NULL, NULL, NULL,
                'seed', 1.0, NULL, NULL, ',' || ? || ','
            UNION ALL
            SELECT
                CASE WHEN e.src_id = t.node_id THEN e.dst_id ELSE e.src_id END AS next_id,
                t.hop + 1,
                e.id,
                t.node_id,
                e.rel_type,
                CASE WHEN e.src_id = t.node_id THEN 'out' ELSE 'in' END,
                (COALESCE(e.base_weight, 1.0) + COALESCE(e.hebbian_weight, 0.0)),
                e.valid_from,
                e.valid_to,
                t.path || (CASE WHEN e.src_id = t.node_id THEN e.dst_id ELSE e.src_id END) || ','
            FROM traverse t
            JOIN kg_edges e
              ON (e.src_id = t.node_id OR e.dst_id = t.node_id)
            WHERE t.hop < ?
              AND (e.valid_from = '' OR e.valid_from <= ?)
              AND (e.valid_to IS NULL OR e.valid_to > ?)
              AND (e.expired_at IS NULL OR e.expired_at > ?)
              AND instr(
                    t.path,
                    ',' || (CASE WHEN e.src_id = t.node_id THEN e.dst_id ELSE e.src_id END) || ','
                  ) = 0
        )
        , ranked AS (
            SELECT
                t.*,
                ROW_NUMBER() OVER (
                    PARTITION BY t.node_id
                    ORDER BY t.hop ASC, t.eff_weight DESC, t.edge_id ASC
                ) AS rn
            FROM traverse t
            WHERE t.hop > 0
        )
        SELECT
            n.id, n.node_type, n.ref_id, n.label,
            r.hop AS hop,
            r.rel_type,
            r.direction,
            r.eff_weight AS weight,
            r.via_node_id,
            r.edge_id,
            r.valid_from,
            r.valid_to
        FROM ranked r
        JOIN kg_nodes n ON n.id = r.node_id
        WHERE r.rn = 1
        ORDER BY hop ASC, weight DESC, n.access_count DESC
        LIMIT ?
        """,
        (seed_id, seed_id, max_hops, check_time, check_time, check_time, limit),
    ).fetchall()

    return [
        {
            "node_id": int(r[0]),
            "node_type": r[1],
            "ref_id": r[2],
            "label": r[3],
            "hop": int(r[4]),
            "rel_type": r[5],
            "direction": r[6],
            "weight": float(r[7]),
            "via_node_id": int(r[8]) if r[8] is not None else None,
            "edge_id": int(r[9]) if r[9] is not None else None,
            "valid_from": r[10],
            "valid_to": r[11],
        }
        for r in rows
    ]


def ppr_rank(
    con: sqlite3.Connection,
    seed_node_ids: Sequence[int],
    d: float = 0.85,
    iters: int = 15,
) -> dict[int, float]:
    """Pure-NumPy Personalized PageRank over active (non-expired, currently valid) kg_edges."""
    seeds = [int(nid) for nid in seed_node_ids]
    if not seeds:
        return {}

    now_iso = _utc_now_iso()
    if _table_exists(con, "kg_edges"):
        edges = con.execute(
            """
            SELECT src_id, dst_id, MAX(0.0, COALESCE(base_weight, 1.0) + COALESCE(hebbian_weight, 0.0)) AS w
            FROM kg_edges
            WHERE (valid_from = '' OR valid_from <= ?)
              AND (valid_to IS NULL OR valid_to > ?)
              AND (expired_at IS NULL OR expired_at > ?)
            """,
            (now_iso, now_iso, now_iso),
        ).fetchall()
    else:
        edges = []

    node_set: set[int] = set(seeds)
    for src, dst, _ in edges:
        node_set.add(int(src))
        node_set.add(int(dst))

    node_ids = sorted(node_set)
    n = len(node_ids)
    if n == 0:
        return {}

    id_to_idx = {nid: i for i, nid in enumerate(node_ids)}

    p = np.zeros(n, dtype=np.float64)
    for sid in seeds:
        p[id_to_idx[sid]] += 1.0
    p_sum = float(p.sum())
    if p_sum <= 0.0:
        return {}
    p /= p_sum

    if not edges:
        return {node_ids[i]: float(p[i]) for i in np.argsort(-p) if p[i] > 0.0}

    e_count = len(edges)
    u_idx = np.empty(e_count * 2, dtype=np.int64)
    v_idx = np.empty(e_count * 2, dtype=np.int64)
    w_arr = np.empty(e_count * 2, dtype=np.float64)

    for i, (src, dst, w) in enumerate(edges):
        su = id_to_idx[int(src)]
        dv = id_to_idx[int(dst)]
        wt = float(w)
        u_idx[2 * i] = su
        v_idx[2 * i] = dv
        w_arr[2 * i] = wt
        u_idx[2 * i + 1] = dv
        v_idx[2 * i + 1] = su
        w_arr[2 * i + 1] = wt

    out_sum = np.zeros(n, dtype=np.float64)
    np.add.at(out_sum, u_idx, w_arr)
    dangling = out_sum <= 0.0

    denom = out_sum[u_idx]
    norm_w = np.divide(w_arr, denom, out=np.zeros_like(w_arr), where=denom > 0.0)

    r = p.copy()
    for _ in range(max(1, iters)):
        r_next = (1.0 - d) * p
        if np.any(dangling):
            r_next += d * float(r[dangling].sum()) * p
        np.add.at(r_next, v_idx, d * r[u_idx] * norm_w)
        r = r_next

    order = np.argsort(-r)
    return {node_ids[int(i)]: float(r[int(i)]) for i in order}


def record_co_retrieval(
    con: sqlite3.Connection,
    src_node_id: int,
    dst_node_ids: Sequence[int],
    score: float = 1.0,
) -> int:
    """Apply coherence-gated Hebbian LTP (w += 0.15 * (1 - w) * score) and fold co_retrieved edges."""
    if not (_table_exists(con, "kg_nodes") and _table_exists(con, "kg_edges")):
        return 0
    now_iso = _utc_now_iso()
    s = float(np.clip(score, 0.0, 1.0))
    src = int(src_node_id)
    updated = 0

    db_k = _co_retrieval_db_key(con)
    dst_list = [int(raw_dst) for raw_dst in dst_node_ids if int(raw_dst) != src]
    with _CO_RETRIEVAL_LOCK:
        buf_key = (db_k, src)
        buf = _CO_RETRIEVAL_BUFFER.get(buf_key)
        if buf is None:
            if len(_CO_RETRIEVAL_BUFFER) >= 2048:
                _CO_RETRIEVAL_BUFFER.pop(next(iter(_CO_RETRIEVAL_BUFFER)))
            buf = deque(maxlen=_CO_RETRIEVAL_WINDOW)
            _CO_RETRIEVAL_BUFFER[buf_key] = buf
        for dst in dst_list:
            buf.append((dst, s))

    for dst in dst_list:

        rows = con.execute(
            """
            SELECT id, hebbian_weight
            FROM kg_edges
            WHERE ((src_id = ? AND dst_id = ?) OR (src_id = ? AND dst_id = ?))
              AND (valid_to IS NULL OR valid_to > ?)
              AND (expired_at IS NULL OR expired_at > ?)
            """,
            (src, dst, dst, src, now_iso, now_iso),
        ).fetchall()

        if rows:
            for edge_id, old_w in rows:
                w = float(old_w or 0.0)
                new_w = min(1.0, max(0.0, w + 0.15 * (1.0 - w) * s))
                con.execute(
                    """
                    UPDATE kg_edges
                    SET hebbian_weight = ?,
                        co_retrieval_count = co_retrieval_count + 1,
                        last_fired_at = ?
                    WHERE id = ?
                    """,
                    (new_w, now_iso, int(edge_id)),
                )
                updated += 1
        else:
            # Coherence gate: persist 'co_retrieved' only when count >= 3 or directional coherence >= 0.35
            pair_count = sum(1 for d, _ in buf if d == dst)
            pair_score_sum = sum(sc for d, sc in buf if d == dst)
            directional_coherence = pair_score_sum / max(3, len(buf))
            if pair_count < _CO_RETRIEVAL_MIN_COUNT and directional_coherence < _CO_RETRIEVAL_MIN_COHERENCE:
                continue

            # Fold into a single (src_id, dst_id, 'co_retrieved') edge instead of inserting timestamp duplicates
            existing_co = con.execute(
                """
                SELECT id, hebbian_weight
                FROM kg_edges
                WHERE src_id = ? AND dst_id = ? AND rel_type = 'co_retrieved'
                ORDER BY id ASC
                LIMIT 1
                """,
                (src, dst),
            ).fetchone()
            if existing_co is not None:
                edge_id, old_w = int(existing_co[0]), float(existing_co[1] or 0.0)
                new_w = min(1.0, max(0.0, old_w + 0.15 * (1.0 - old_w) * s))
                con.execute(
                    """
                    UPDATE kg_edges
                    SET hebbian_weight = ?,
                        co_retrieval_count = co_retrieval_count + 1,
                        last_fired_at = ?
                    WHERE id = ?
                    """,
                    (new_w, now_iso, edge_id),
                )
            else:
                init_w = min(1.0, max(0.0, 0.15 * s))
                con.execute(
                    """
                    INSERT INTO kg_edges (
                        src_id, dst_id, rel_type, base_weight, hebbian_weight,
                        co_retrieval_count, last_fired_at, valid_from, created_at
                    )
                    VALUES (?, ?, 'co_retrieved', 0.0, ?, ?, ?, '', ?)
                    ON CONFLICT(src_id, dst_id, rel_type, valid_from) DO UPDATE SET
                        hebbian_weight = MIN(1.0, kg_edges.hebbian_weight + 0.15 * (1.0 - kg_edges.hebbian_weight) * ?),
                        co_retrieval_count = kg_edges.co_retrieval_count + 1,
                        last_fired_at = excluded.last_fired_at
                    """,
                    (src, dst, init_w, pair_count, now_iso, now_iso, s),
                )
            updated += 1

    touched_nodes = [src] + [int(d) for d in dst_node_ids if int(d) != src]
    con.executemany(
        "UPDATE kg_nodes SET access_count = access_count + 1, last_accessed = ? WHERE id = ?",
        [(now_iso, nid) for nid in touched_nodes],
    )
    con.commit()
    return updated


def prune_kg_edges(
    con: sqlite3.Connection,
    *,
    max_deg_chat: int = 16,
    max_deg_ent: int = 48,
    max_df_ratio: float = 0.15,
    dry_run: bool = False,
) -> dict[str, Any]:
    """4-stage Knowledge Graph edge pruner with duplicate folding, stop-hub removal, and quiet-room preservation."""
    if not (_table_exists(con, "kg_edges") and _table_exists(con, "kg_nodes")):
        return {
            "before_edges": 0,
            "after_edges": 0,
            "folded": 0,
            "stop_hubs_removed": 0,
            "degree_pruned": 0,
            "reduction_pct": 0.0,
        }
    before_edges = int(con.execute("SELECT COUNT(*) FROM kg_edges").fetchone()[0])
    if before_edges == 0:
        return {
            "before_edges": 0,
            "after_edges": 0,
            "folded": 0,
            "stop_hubs_removed": 0,
            "degree_pruned": 0,
            "reduction_pct": 0.0,
        }

    sp_name = "sp_prune_kg_edges"
    if dry_run:
        con.execute(f"SAVEPOINT {sp_name}")

    folded = 0
    stop_hubs_removed = 0
    degree_pruned = 0

    try:
        # Stage 1: Fold duplicate (src_id, dst_id, rel_type) rows
        dup_groups = con.execute(
            """
            SELECT
                src_id,
                dst_id,
                rel_type,
                MIN(id) AS keep_id,
                MIN(valid_from) AS min_valid_from,
                MAX(last_fired_at) AS max_last_fired,
                MIN(5.0, SUM(COALESCE(base_weight, 1.0))) AS sum_base_weight,
                MIN(1.0, MAX(COALESCE(hebbian_weight, 0.0))) AS max_hebbian,
                SUM(COALESCE(co_retrieval_count, 0)) AS sum_co_ret,
                COUNT(*) AS cnt
            FROM kg_edges
            GROUP BY src_id, dst_id, rel_type
            HAVING COUNT(*) > 1
            """
        ).fetchall()

        for (
            src_id,
            dst_id,
            rel_type,
            keep_id,
            min_vf,
            max_lf,
            sum_bw,
            max_hw,
            sum_cr,
            cnt,
        ) in dup_groups:
            con.execute(
                """
                DELETE FROM kg_edges
                WHERE src_id = ? AND dst_id = ? AND rel_type = ? AND id != ?
                """,
                (src_id, dst_id, rel_type, keep_id),
            )
            con.execute(
                """
                UPDATE kg_edges
                SET valid_from = ?,
                    last_fired_at = ?,
                    base_weight = ?,
                    hebbian_weight = ?,
                    co_retrieval_count = ?
                WHERE id = ?
                """,
                (min_vf or "", max_lf, float(sum_bw), float(max_hw), int(sum_cr), keep_id),
            )
            folded += int(cnt) - 1

        # Stage 2: Delete stop-hub entities (df > max_df_ratio * n_chats when n_chats >= 20)
        # and single-mention noise entities (df == 1 and base_weight <= 1.0)
        n_chats = int(
            con.execute("SELECT COUNT(*) FROM kg_nodes WHERE node_type = 'chat'").fetchone()[0]
        )
        entity_rows = con.execute(
            "SELECT id, node_type, ref_id FROM kg_nodes WHERE node_type NOT IN ('chat', 'canvas')"
        ).fetchall()

        # Stage 2: Load active edges once in Python to eliminate N+1 per-entity SQL queries
        all_stage2_edges = con.execute(
            "SELECT src_id, dst_id, COALESCE(base_weight, 1.0) FROM kg_edges"
        ).fetchall()
        ent_neighbors: dict[int, set[int]] = {}
        ent_max_bw: dict[int, float] = {}
        for s_id, d_id, bw in all_stage2_edges:
            s_i, d_i, bw_f = int(s_id), int(d_id), float(bw or 0.0)
            ent_neighbors.setdefault(s_i, set()).add(d_i)
            ent_neighbors.setdefault(d_i, set()).add(s_i)
            if bw_f > ent_max_bw.get(s_i, float("-inf")):
                ent_max_bw[s_i] = bw_f
            if bw_f > ent_max_bw.get(d_i, float("-inf")):
                ent_max_bw[d_i] = bw_f

        bad_entity_ids: set[int] = set()
        for ent_id, ntype, ref_id in entity_rows:
            eid = int(ent_id)
            ref_str = str(ref_id or "")
            if ntype == "entity_key" and (
                ref_str.lower() in _STOP_ENTITY_KEYS or _NUMERIC_RATIO_RE.match(ref_str)
            ):
                bad_entity_ids.add(eid)
                continue
            if ntype == "symbol" and (len(ref_str) > 48 or any(ch.isspace() for ch in ref_str)):
                bad_entity_ids.add(eid)
                continue

            nbrs = ent_neighbors.get(eid)
            if not nbrs:
                continue
            df = len(nbrs)
            max_bw = ent_max_bw.get(eid, 0.0)
            if n_chats >= 20 and df > max_df_ratio * n_chats:
                bad_entity_ids.add(eid)
            elif df == 1 and max_bw <= 1.0:
                bad_entity_ids.add(eid)

        if bad_entity_ids:
            bad_list = sorted(bad_entity_ids)
            for i in range(0, len(bad_list), 400):
                chunk = bad_list[i : i + 400]
                ph = ",".join("?" for _ in chunk)
                cur = con.execute(
                    f"DELETE FROM kg_edges WHERE src_id IN ({ph}) OR dst_id IN ({ph})",
                    chunk + chunk,
                )
                stop_hubs_removed += int(cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0)

        # Stage 3a: Enforce bounded degree per chat node (top max_deg_chat) in bulk
        chat_nodes = con.execute("SELECT id, ref_id FROM kg_nodes WHERE node_type = 'chat'").fetchall()
        chat_ref_by_nid = {int(r[0]): str(r[1]) for r in chat_nodes}

        if max_deg_chat >= 0:
            s3_edges = con.execute(
                "SELECT id, src_id, dst_id, (COALESCE(base_weight, 1.0) + COALESCE(hebbian_weight, 0.0)) AS w "
                "FROM kg_edges"
            ).fetchall()
            chat_inc: dict[int, list[tuple[float, int]]] = {}
            for edge_id, s_id, d_id, w in s3_edges:
                eid_i, s_i, d_i, w_f = int(edge_id), int(s_id), int(d_id), float(w or 0.0)
                if s_i in chat_ref_by_nid:
                    chat_inc.setdefault(s_i, []).append((w_f, eid_i))
                if d_i != s_i and d_i in chat_ref_by_nid:
                    chat_inc.setdefault(d_i, []).append((w_f, eid_i))
            drop_chat_ids: set[int] = set()
            for inc_list in chat_inc.values():
                if len(inc_list) > max_deg_chat:
                    inc_list.sort(key=lambda x: (-x[0], x[1]))
                    for _w, eid_i in inc_list[max_deg_chat:]:
                        drop_chat_ids.add(eid_i)
            if drop_chat_ids:
                drop_list = sorted(drop_chat_ids)
                for i in range(0, len(drop_list), 400):
                    chunk = drop_list[i : i + 400]
                    ph = ",".join("?" for _ in chunk)
                    cur = con.execute(f"DELETE FROM kg_edges WHERE id IN ({ph})", chunk)
                    degree_pruned += int(cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0)

        # Build chat_node_id -> room_id (topic_id % 49) mapping for quiet-room preservation
        chat_room_map: dict[int, int] = {}
        try:
            topic_rows = con.execute(
                "SELECT id, topic_id FROM chats WHERE topic_id IS NOT NULL"
            ).fetchall()
            ref_to_room = {str(r[0]): int(r[1]) % 49 for r in topic_rows}
            for nid, cref in chat_ref_by_nid.items():
                if cref in ref_to_room:
                    chat_room_map[nid] = ref_to_room[cref]
        except sqlite3.OperationalError:
            pass

        # Stage 3b: Enforce bounded degree per entity node (top max_deg_ent) in bulk
        # while reserving up to 2 top-weight edges per topic room (topic_id % 49), capped at max_deg_ent
        if max_deg_ent >= 0:
            rem_ent_set = {
                int(r[0])
                for r in con.execute(
                    "SELECT id FROM kg_nodes WHERE node_type NOT IN ('chat', 'canvas')"
                ).fetchall()
            }
            s3b_edges = con.execute(
                "SELECT id, src_id, dst_id, (COALESCE(base_weight, 1.0) + COALESCE(hebbian_weight, 0.0)) AS w "
                "FROM kg_edges"
            ).fetchall()
            ent_inc: dict[int, list[tuple[float, int, int]]] = {}
            for edge_id, s_id, d_id, w in s3b_edges:
                eid_i, s_i, d_i, w_f = int(edge_id), int(s_id), int(d_id), float(w or 0.0)
                if s_i in rem_ent_set:
                    ent_inc.setdefault(s_i, []).append((w_f, eid_i, d_i))
                if d_i != s_i and d_i in rem_ent_set:
                    ent_inc.setdefault(d_i, []).append((w_f, eid_i, s_i))

            drop_ent_ids: set[int] = set()
            for inc_edges in ent_inc.values():
                if len(inc_edges) <= max_deg_ent:
                    continue
                inc_edges.sort(key=lambda x: (-x[0], x[1]))
                keep_ids: set[int] = set()
                if max_deg_ent > 0:
                    # Reserve up to 2 top-weight edges per topic room, sorted by weight and capped at max_deg_ent
                    room_edges: dict[int, list[tuple[float, int]]] = {}
                    for w_f, eid_i, other_id in inc_edges:
                        room = chat_room_map.get(other_id)
                        if room is not None:
                            bucket = room_edges.setdefault(room, [])
                            if len(bucket) < 2:
                                bucket.append((w_f, eid_i))
                    reserved: list[tuple[float, int]] = []
                    for bucket in room_edges.values():
                        reserved.extend(bucket)
                    reserved.sort(key=lambda x: (-x[0], x[1]))
                    for _w_f, eid_i in reserved[:max_deg_ent]:
                        keep_ids.add(eid_i)

                # Fill remaining slots up to max_deg_ent by global edge weight
                if len(keep_ids) < max_deg_ent:
                    for _w_f, eid_i, _other_id in inc_edges:
                        if len(keep_ids) >= max_deg_ent:
                            break
                        keep_ids.add(eid_i)

                for _w_f, eid_i, _other_id in inc_edges:
                    if eid_i not in keep_ids:
                        drop_ent_ids.add(eid_i)

            if drop_ent_ids:
                drop_list = sorted(drop_ent_ids)
                for i in range(0, len(drop_list), 400):
                    chunk = drop_list[i : i + 400]
                    ph = ",".join("?" for _ in chunk)
                    cur = con.execute(f"DELETE FROM kg_edges WHERE id IN ({ph})", chunk)
                    degree_pruned += int(cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0)

        after_edges = int(con.execute("SELECT COUNT(*) FROM kg_edges").fetchone()[0])
        reduction_pct = round(((before_edges - after_edges) / before_edges) * 100.0, 2) if before_edges > 0 else 0.0

        if dry_run:
            con.execute(f"ROLLBACK TO SAVEPOINT {sp_name}")
            con.execute(f"RELEASE SAVEPOINT {sp_name}")
        else:
            con.commit()

        return {
            "before_edges": before_edges,
            "after_edges": after_edges,
            "folded": folded,
            "stop_hubs_removed": stop_hubs_removed,
            "degree_pruned": degree_pruned,
            "reduction_pct": reduction_pct,
        }
    except Exception:
        if dry_run:
            con.execute(f"ROLLBACK TO SAVEPOINT {sp_name}")
            con.execute(f"RELEASE SAVEPOINT {sp_name}")
        raise


def memoria_recency_weights(
    timestamps_iso: Sequence[str | None],
    alpha: float = 0.05,
) -> list[float]:
    """Compute min-max normalized Memoria recency weights: exp(-alpha * x_norm), newest=1.0."""
    if not timestamps_iso:
        return []

    epochs: list[float | None] = []
    valid_epochs: list[float] = []
    for ts in timestamps_iso:
        dt = _parse_iso(ts) if isinstance(ts, str) else None
        if dt is None:
            epochs.append(None)
        else:
            ep = dt.timestamp()
            epochs.append(ep)
            valid_epochs.append(ep)

    if not valid_epochs:
        return [float(np.exp(-alpha))] * len(timestamps_iso)

    t_max = max(valid_epochs)
    t_min = min(valid_epochs)
    span = t_max - t_min

    if span <= 0.0:
        x_norm = np.array([0.0 if ep is not None else 1.0 for ep in epochs], dtype=np.float64)
    else:
        x_norm = np.array(
            [((t_max - ep) / span) if ep is not None else 1.0 for ep in epochs],
            dtype=np.float64,
        )

    weights = np.exp(-float(alpha) * x_norm)
    return [float(w) for w in weights]
