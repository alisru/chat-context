"""
v2.6.0 FastAPI Server & Endpoint Audit Test Suite (Agent 7).

Exercises critical Chat Context FastAPI endpoints via TestClient across:
  1. Empty initialized SQLite DB (zero HTTP 500s, clean 404s on missing IDs,
     resilient DELETE /api/triage when triage_state table is absent).
  2. Populated multi-platform DB (Search, SSE Stream, Canvases, Chats, Topics,
     Packs, Command Center, Workspaces, and `limit` query param support).
  3. Zlib-compressed + chunk-deduped DB (verifying transparent decompression
     and span-pointer chunk reconstruction across /api/search, /api/search/stream,
     /api/chat/{id}, /api/pack, /api/clipboard/pack, /api/pack/file,
     /api/chunk/{id}, /api/export/notebooklm, and fallback _search).
  4. Malformed & edge-case inputs (special-character/empty SSE queries,
     non-finite floats, out-of-range bounds, invalid ports, path traversal).
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import gc
import io
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
from typing import Any, Iterator
import unittest
import zipfile

import numpy as np

RELEASE_ROOT = Path(__file__).resolve().parent.parent
if str(RELEASE_ROOT) not in sys.path:
    sys.path.insert(0, str(RELEASE_ROOT))

from fastapi.testclient import TestClient

from ctx import db as ctx_db
from ctx import server as ctx_server
from ctx.embed import chunk_messages
from ctx.storage_codec import TEXT_ZLIB_MAGIC, compress_text
from ctx.storage_migrate import optimize_database


def _iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@contextmanager
def _isolated_server_env(db_path: Path, tmp_root: Path) -> Iterator[TestClient]:
    """Point ctx.db and ctx.server at an isolated temp DB/root and yield TestClient."""
    tmp_packs = tmp_root / "data" / "tmp_packs"
    tmp_packs.mkdir(parents=True, exist_ok=True)

    orig_db_path = ctx_db.DB_PATH
    orig_db_root = ctx_db.ROOT
    orig_srv_db = ctx_server.DB_PATH
    orig_srv_root = ctx_server.ROOT
    orig_tmp_packs = ctx_server._TMP_PACKS_DIR
    orig_pdx_cache = ctx_server._pdx_index_cache

    try:
        ctx_db.DB_PATH = db_path
        ctx_db.ROOT = tmp_root
        ctx_server.DB_PATH = db_path
        ctx_server.ROOT = tmp_root
        ctx_server._TMP_PACKS_DIR = tmp_packs
        ctx_server._pdx_index_cache = (None, None, None)
        ctx_server._bump_rev()
        yield TestClient(ctx_server.app, raise_server_exceptions=False)
    finally:
        ctx_server._pdx_index_cache = orig_pdx_cache
        gc.collect()
        ctx_db.DB_PATH = orig_db_path
        ctx_db.ROOT = orig_db_root
        ctx_server.DB_PATH = orig_srv_db
        ctx_server.ROOT = orig_srv_root
        ctx_server._TMP_PACKS_DIR = orig_tmp_packs
        ctx_server._bump_rev()


def _parse_sse_events(raw_text: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for line in raw_text.splitlines():
        if line.startswith("data: "):
            events.append(json.loads(line[6:]))
    return events


def _seed_audit_db(db_path: Path, *, compress: bool = False) -> dict[str, Any]:
    """Seed a temp SQLite DB with chats, messages, chunks, canvases, and memory notes."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    ctx_db.init_db(db_path=db_path)
    now = datetime.now(timezone.utc).replace(microsecond=0)

    con = ctx_db.connect(db_path=db_path)
    try:
        cur = con.execute(
            "INSERT INTO topics (name, user_named) VALUES (?, ?)",
            ("distributed sqlite sync", 1),
        )
        topic_id = int(cur.lastrowid)

        long_body = (
            "Distributed SQLite WAL synchronization with zlib level-6 compression, "
            "FTS5 hybrid retrieval, and deterministic span-pointer chunk reconstruction. "
        ) * 10

        chats_spec = [
            (
                "gemini-audit-1",
                "gemini",
                "Distributed SQLite WAL Sync Design",
                "https://gemini.google.com/app/audit-001",
                [
                    ("user", "Let's design the distributed SQLite WAL sync pipeline. " + long_body, now - timedelta(hours=4)),
                    ("assistant", "We decided to use WAL mode with zlib level-6 compression and FTS5 hybrid ranking.", now - timedelta(hours=3, minutes=50)),
                    ("user", "Next step: should we benchmark chunk reconstruction latency?", now - timedelta(hours=3, minutes=40)),
                ],
            ),
            (
                "claude-audit-2",
                "claude",
                "Distributed SQLite WAL Sync Tradeoffs",
                "https://claude.ai/chat/audit-002",
                [
                    ("user", "Compare distributed SQLite WAL sync tradeoffs and FTS5 indexing overhead.", now - timedelta(hours=5)),
                    ("assistant", "Span-pointer chunk deduplication saves disk space while preserving FTS5 search.", now - timedelta(hours=4, minutes=45)),
                ],
            ),
        ]

        for cid, source, title, url, msgs in chats_spec:
            con.execute(
                """
                INSERT INTO chats (id, source, title, url, started, updated, n_msgs, src_mtime, topic_id, workspace)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'default')
                """,
                (cid, source, title, url, _iso_utc(msgs[0][2]), _iso_utc(msgs[-1][2]), len(msgs), msgs[-1][2].timestamp(), topic_id),
            )
            for idx, (role, text, ts_dt) in enumerate(msgs):
                con.execute(
                    "INSERT INTO messages (chat_id, idx, role, ts, text) VALUES (?, ?, ?, ?, ?)",
                    (cid, idx, role, _iso_utc(ts_dt), text),
                )
            for c_idx, c_text in enumerate(chunk_messages([(r, t) for r, t, _ in msgs], chat_title=title)):
                con.execute(
                    "INSERT INTO chunks (chat_id, idx, text, emb) VALUES (?, ?, ?, ?)",
                    (cid, c_idx, c_text, np.zeros(384, dtype=np.float32).tobytes()),
                )

        con.executemany(
            """
            INSERT INTO canvases (id, chat_id, title, content, type, file_path, workspace, updated)
            VALUES (?, ?, ?, ?, ?, '', 'default', ?)
            """,
            [
                (
                    "canvas-audit-1",
                    "gemini-audit-1",
                    "SQLite WAL Sync Blueprint",
                    "# SQLite WAL Sync Blueprint\n\n" + long_body,
                    "markdown",
                    _iso_utc(now - timedelta(hours=2)),
                ),
                (
                    "canvas-audit-2",
                    "claude-audit-2",
                    "FTS5 Ranking Notes",
                    "# FTS5 Ranking Notes\n\nDetailed notes on BM25 weights and RRF fusion across chunks and canvases.",
                    "markdown",
                    _iso_utc(now - timedelta(hours=1)),
                ),
            ],
        )

        con.execute(
            """
            INSERT INTO memory_notes (title, content, tags, category, entity_key, status, workspace, created, updated)
            VALUES (?, ?, ?, ?, ?, 'active', 'default', ?, ?)
            """,
            (
                "WAL Mode Standard",
                "Always enable WAL mode and zlib compression for SQLite storage.",
                "sqlite,wal,fts5",
                "decision",
                "wal-mode-standard",
                _iso_utc(now - timedelta(days=1)),
                _iso_utc(now - timedelta(hours=1)),
            ),
        )
        con.execute("INSERT INTO chunks_fts(chunks_fts) VALUES('rebuild')")
        con.commit()
    finally:
        con.close()

    if compress:
        optimize_database(
            db_path,
            compress_messages=True,
            dedup_chunks=True,
            prune_kg=False,
        )
        # Ensure at least one compressed message BLOB is present
        con = sqlite3.connect(db_path)
        try:
            blob_cnt = con.execute("SELECT COUNT(*) FROM messages WHERE typeof(text) = 'blob'").fetchone()[0]
            if blob_cnt == 0:
                row = con.execute("SELECT chat_id, idx, text FROM messages WHERE chat_id='gemini-audit-1' AND idx=0").fetchone()
                if row:
                    con.execute(
                        "UPDATE messages SET text = ? WHERE chat_id = ? AND idx = ?",
                        (compress_text(str(row[2]), min_bytes=32), row[0], row[1]),
                    )
                    con.commit()
        finally:
            con.close()

    return {
        "primary_chat_id": "gemini-audit-1",
        "secondary_chat_id": "claude-audit-2",
        "canvas_id": "canvas-audit-1",
    }


class TestEmptyDatabaseEndpoints(unittest.TestCase):
    """Verify every critical endpoint behaves cleanly on an empty database (zero HTTP 500s)."""

    def test_all_critical_endpoints_on_empty_db(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ctx_audit_empty_") as td:
            tmp_root = Path(td)
            db_path = tmp_root / "data" / "empty.sqlite"
            db_path.parent.mkdir(parents=True, exist_ok=True)
            ctx_db.init_db(db_path)

            with _isolated_server_env(db_path, tmp_root) as client:
                get_200_paths = [
                    "/api/search",
                    "/api/search?q=",
                    "/api/search?q=sqlite",
                    "/api/search?q=sqlite&mode=exact",
                    "/api/search/xray?q=sqlite",
                    "/api/canvases/recent",
                    "/api/chats/browse",
                    "/api/tree",
                    "/api/topics",
                    "/api/topics/tree",
                    "/api/workspaces",
                    "/api/clipboard/pack?q=sqlite",
                    "/api/command-center",
                    "/api/doctor",
                    "/api/radar",
                    "/api/ideas/stalled",
                    "/api/council",
                    "/api/council?q=sqlite",
                    "/api/seismograph",
                    "/api/seismograph/html",
                    "/api/continue?chat_name=current",
                    "/api/continue?chat_name=missing",
                    "/api/storage/stats",
                    "/api/index/audit",
                ]
                for path in get_200_paths:
                    resp = client.get(path)
                    self.assertEqual(resp.status_code, 200, f"GET {path} failed on empty DB: {resp.status_code} {resp.text[:200]}")

                # Missing IDs return 404 (never 500)
                for path in ("/api/chat/does-not-exist", "/api/chat/does-not-exist/details", "/api/canvas/does-not-exist", "/api/chunk/999999"):
                    resp = client.get(path)
                    self.assertEqual(resp.status_code, 404, f"GET {path} expected 404, got {resp.status_code}")

                # POST endpoints on empty DB
                self.assertEqual(client.post("/api/canvases/query", json={"q": "sqlite"}).status_code, 200)
                self.assertEqual(client.post("/api/clipboard/pack", json={"q": "sqlite"}).status_code, 200)
                self.assertEqual(client.post("/api/pack/file", json={"query": "sqlite"}).status_code, 200)
                self.assertEqual(client.post("/api/pack", json={"query": "sqlite"}).status_code, 200)

                # SSE stream on empty DB
                sse_resp = client.get("/api/search/stream?q=sqlite")
                self.assertEqual(sse_resp.status_code, 200)
                events = _parse_sse_events(sse_resp.text)
                self.assertGreaterEqual(len(events), 1)
                self.assertTrue(events[-1].get("done"))

                # DELETE /api/triage even if triage_state table does not exist
                con = sqlite3.connect(db_path)
                try:
                    con.execute("DROP TABLE IF EXISTS triage_state")
                    con.commit()
                finally:
                    con.close()
                triage_resp = client.delete("/api/triage/nonexistent-key")
                self.assertEqual(triage_resp.status_code, 200)
                self.assertTrue(triage_resp.json().get("ok"))


class TestPopulatedDatabaseEndpoints(unittest.TestCase):
    """Verify populated DB responses, pagination/limit aliases, and Command Center contracts."""

    def test_populated_endpoints_and_limit_params(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ctx_audit_pop_") as td:
            tmp_root = Path(td)
            db_path = tmp_root / "data" / "populated.sqlite"
            meta = _seed_audit_db(db_path, compress=False)
            cid = meta["primary_chat_id"]
            cv_id = meta["canvas_id"]

            with _isolated_server_env(db_path, tmp_root) as client:
                # Search + limit param
                r_all = client.get("/api/search", params={"q": "SQLite WAL", "mode": "exact"})
                self.assertEqual(r_all.status_code, 200)
                self.assertGreaterEqual(len(r_all.json()["results"]), 2)

                r_lim = client.get("/api/search", params={"q": "SQLite WAL", "mode": "exact", "limit": 1})
                self.assertEqual(r_lim.status_code, 200)
                self.assertEqual(len(r_lim.json()["results"]), 1)

                # Canvases + limit param
                r_cv = client.get("/api/canvases/recent", params={"limit": 1})
                self.assertEqual(r_cv.status_code, 200)
                self.assertEqual(len(r_cv.json()), 1)

                r_cv_q = client.post("/api/canvases/query", json={"q": "Blueprint", "sort": "related", "k": 10})
                self.assertEqual(r_cv_q.status_code, 200)
                self.assertEqual(r_cv_q.json()[0]["id"], cv_id)

                r_cv_detail = client.get(f"/api/canvas/{cv_id}")
                self.assertEqual(r_cv_detail.status_code, 200)
                self.assertEqual(r_cv_detail.json()["title"], "SQLite WAL Sync Blueprint")

                # Chat + details + browse + topics + workspaces
                r_chat = client.get(f"/api/chat/{cid}")
                self.assertEqual(r_chat.status_code, 200)
                self.assertEqual(len(r_chat.json()["messages"]), 3)

                r_det = client.get(f"/api/chat/{cid}/details")
                self.assertEqual(r_det.status_code, 200)
                self.assertTrue(r_det.json()["ok"])

                r_browse = client.get("/api/chats/browse?q=SQLite")
                self.assertEqual(r_browse.status_code, 200)
                self.assertEqual(r_browse.json()["total"], 2)

                r_topics = client.get("/api/topics")
                self.assertEqual(r_topics.status_code, 200)
                self.assertGreaterEqual(len(r_topics.json()), 1)

                r_ws = client.get("/api/workspaces")
                self.assertEqual(r_ws.status_code, 200)
                self.assertIn("default", r_ws.json()["workspaces"])

                # Command Center & packs
                self.assertEqual(client.get("/api/command-center").status_code, 200)
                self.assertEqual(client.get("/api/doctor").status_code, 200)
                self.assertEqual(client.get("/api/radar").status_code, 200)
                self.assertEqual(client.get("/api/ideas/stalled").status_code, 200)
                self.assertEqual(client.get("/api/council?q=SQLite").status_code, 200)
                self.assertEqual(client.get("/api/seismograph").status_code, 200)
                self.assertEqual(client.get("/api/continue?chat_name=SQLite").status_code, 200)

                r_pf = client.post("/api/pack/file", json={"chat_ids": [cid], "format": "markdown"})
                self.assertEqual(r_pf.status_code, 200)
                dl_url = r_pf.json()["download_url"]
                r_dl = client.get(dl_url)
                self.assertEqual(r_dl.status_code, 200)
                self.assertIn("Distributed SQLite WAL", r_dl.text)


class TestCompressedDedupedDatabaseEndpoints(unittest.TestCase):
    """Verify zlib-compressed messages and span-deduped chunks decode cleanly across endpoints."""

    def test_compressed_and_deduped_db_endpoints(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ctx_audit_comp_", ignore_cleanup_errors=True) as td:
            tmp_root = Path(td)
            db_path = tmp_root / "data" / "compressed.sqlite"
            meta = _seed_audit_db(db_path, compress=True)
            cid = meta["primary_chat_id"]

            # Confirm DB actually has zlib BLOBs and deduped empty chunks.text
            con = sqlite3.connect(db_path)
            try:
                blobs = con.execute("SELECT text FROM messages WHERE typeof(text) = 'blob'").fetchall()
                self.assertGreater(len(blobs), 0)
                self.assertTrue(any(bytes(r[0]).startswith(TEXT_ZLIB_MAGIC) for r in blobs))
                deduped = con.execute("SELECT COUNT(*) FROM chunks WHERE length(text) = 0").fetchone()[0]
                self.assertGreater(deduped, 0)
            finally:
                con.close()

            with _isolated_server_env(db_path, tmp_root) as client:
                # 1. GET /api/chat/{cid} must decode messages cleanly
                r_chat = client.get(f"/api/chat/{cid}")
                self.assertEqual(r_chat.status_code, 200)
                msgs = r_chat.json()["messages"]
                self.assertTrue(any("Distributed SQLite WAL" in m["text"] for m in msgs))
                self.assertNotIn("Z6\x00\x01", r_chat.text)

                # 2. GET /api/search must reconstruct snippets & text for deduped chunks
                r_search = client.get("/api/search", params={"q": "SQLite WAL", "mode": "exact"})
                self.assertEqual(r_search.status_code, 200)
                results = r_search.json()["results"]
                self.assertGreaterEqual(len(results), 2)
                for item in results:
                    self.assertTrue(
                        len(str(item.get("snippet") or "").strip()) > 10,
                        f"Expected reconstructed non-empty snippet for {item.get('chat_id')}, got {item!r}",
                    )
                    self.assertNotIn("Z6\x00\x01", str(item.get("snippet") or ""))

                # 3. GET /api/search/stream must yield reconstructed snippets
                r_sse = client.get("/api/search/stream", params={"q": "SQLite WAL"})
                self.assertEqual(r_sse.status_code, 200)
                events = _parse_sse_events(r_sse.text)
                self.assertTrue(events[-1].get("done"))
                self.assertGreaterEqual(len(events[-1].get("results", [])), 2)
                self.assertTrue(all(len(str(it.get("snippet") or "").strip()) > 10 for it in events[-1]["results"]))

                # 4. POST /api/pack (both query and chat_ids modes) must reconstruct & decompress
                r_pack_q = client.post("/api/pack", json={"query": "SQLite WAL"})
                self.assertEqual(r_pack_q.status_code, 200)
                self.assertIn("Distributed SQLite WAL", r_pack_q.text)
                self.assertIn("Span-pointer chunk deduplication", r_pack_q.text)
                self.assertNotIn("Z6\x00\x01", r_pack_q.text)

                r_pack_ids = client.post("/api/pack", json={"chat_ids": [cid]})
                self.assertEqual(r_pack_ids.status_code, 200)
                self.assertIn("Distributed SQLite WAL", r_pack_ids.text)
                self.assertNotIn("b'Z6", r_pack_ids.text)

                # 5. GET /api/chunk/1 & /api/export/notebooklm & /api/clipboard/pack
                r_chunk = client.get("/api/chunk/1")
                self.assertEqual(r_chunk.status_code, 200)
                self.assertIn("Distributed SQLite WAL", r_chunk.json()["text"])

                r_nb = client.get("/api/export/notebooklm")
                self.assertEqual(r_nb.status_code, 200)
                with zipfile.ZipFile(io.BytesIO(r_nb.content)) as zf:
                    joined_nb = "\n".join(zf.read(n).decode("utf-8") for n in zf.namelist())
                    self.assertIn("Distributed SQLite WAL", joined_nb)
                    self.assertNotIn("b'Z6", joined_nb)

                r_clip = client.post("/api/clipboard/pack", json={"q": "SQLite WAL", "fmt": "markdown"})
                self.assertEqual(r_clip.status_code, 200)
                self.assertNotIn("Z6\x00\x01", r_clip.json().get("clipboard_text", ""))


class TestMalformedAndEdgeCaseInputs(unittest.TestCase):
    """Verify SSE special-character safety, parameter validation, and security guards."""

    def test_sse_stream_empty_and_special_character_queries(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ctx_audit_sse_") as td:
            tmp_root = Path(td)
            db_path = tmp_root / "data" / "sse.sqlite"
            _seed_audit_db(db_path, compress=False)

            with _isolated_server_env(db_path, tmp_root) as client:
                # Omitted q parameter
                r_missing = client.get("/api/search/stream")
                self.assertEqual(r_missing.status_code, 200)
                ev_missing = _parse_sse_events(r_missing.text)
                self.assertEqual(len(ev_missing), 1)
                self.assertTrue(ev_missing[0]["done"])
                self.assertEqual(ev_missing[0]["results"], [])

                # Empty, whitespace, FTS5 operators, unclosed quotes, punctuation, null/control chars
                tricky_queries = [
                    "",
                    "   ",
                    '""" ((( ))) *** : ^ -',
                    '"unclosed quote',
                    "AND OR NOT NEAR",
                    "C++ / [test] {foo:bar} @#$%",
                    "\x00\x01\x02",
                ]
                for q in tricky_queries:
                    resp = client.get("/api/search/stream", params={"q": q})
                    self.assertEqual(resp.status_code, 200, f"SSE failed for q={q!r}: {resp.text[:200]}")
                    self.assertIn("text/event-stream", resp.headers.get("content-type", ""))
                    events = _parse_sse_events(resp.text)
                    self.assertGreaterEqual(len(events), 1, f"No SSE events for q={q!r}")
                    self.assertTrue(events[-1].get("done"), f"Final SSE event missing done=True for q={q!r}")
                    self.assertIsNone(events[-1].get("error"), f"SSE returned error for q={q!r}: {events[-1]}")

    def test_malformed_parameters_and_security_guards(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ctx_audit_edge_") as td:
            tmp_root = Path(td)
            db_path = tmp_root / "data" / "edge.sqlite"
            _seed_audit_db(db_path, compress=False)

            with _isolated_server_env(db_path, tmp_root) as client:
                # Non-finite floats & out-of-range bounds never 500
                self.assertEqual(client.get("/api/search?q=sqlite&min_score=nan&k=-5&offset=-3").status_code, 200)
                self.assertEqual(client.get("/api/search/stream?q=sqlite&min_score=inf&k=0").status_code, 200)
                self.assertEqual(client.get("/api/radar?hours=-10&limit=0").status_code, 200)
                self.assertEqual(client.get("/api/ideas/stalled?min_turns=-2&days_quiet=-5&limit=0").status_code, 200)
                self.assertEqual(client.get("/api/council?window_hours=0&limit=-1").status_code, 200)
                self.assertEqual(client.get("/api/seismograph?days=0").status_code, 200)
                self.assertEqual(client.get("/api/seismograph/html?days=-5").status_code, 200)
                self.assertEqual(client.get("/api/continue?chat_name=SQLite&related_limit=-3&token_budget=0").status_code, 200)
                self.assertEqual(client.get("/api/lineage?term=sqlite&window_size=0").status_code, 200)
                self.assertEqual(client.get("/api/export/notebooklm?max_chars=-5").status_code, 200)

                # Explicit 400 rejections on invalid inputs
                self.assertEqual(client.get("/api/tunnels?port=-1").status_code, 400)
                self.assertEqual(client.get("/api/tunnels?port=70000").status_code, 400)
                self.assertEqual(client.get("/api/tunnels?provider=unknown_provider").status_code, 400)
                self.assertEqual(client.get("/api/serendipity?min_sim=nan").status_code, 400)
                self.assertEqual(client.get("/api/prompts/dna?min_sim=inf").status_code, 400)
                self.assertEqual(client.get("/api/clipboard/pack?fmt=invalid_fmt").status_code, 400)
                self.assertEqual(client.get("/api/clipboard/pack?token_budget=abc").status_code, 400)
                self.assertEqual(client.post("/api/pack/file", json={"chat_ids": 12345}).status_code, 400)
                self.assertEqual(client.post("/api/pack/file", json={"format": "exe"}).status_code, 400)
                self.assertIn(client.get("/api/pack/file/..%2F..%2Fetc%2Fpasswd").status_code, (400, 404))
                self.assertEqual(client.get("/api/pack/file/..secret.md").status_code, 400)
                self.assertEqual(client.get("/api/insights/orphaned-canvases?canvases_dir=../../etc").status_code, 400)


if __name__ == "__main__":
    unittest.main()
