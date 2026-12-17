"""
v2.5.0 Feature & Regression Test Suite for Chat Context.

Self-contained `unittest` suite using isolated temporary SQLite databases and
FastAPI `TestClient` covering:
  1. POST /api/clipboard/pack on both uncompressed and zlib-compressed SQLite DBs.
  2. POST /api/pack/file & GET /api/pack/file/{filename} (.md creation in
     data/tmp_packs/, download, path traversal blocking, and >24h auto-cleanup).
  3. GET /api/chat/{id}/details (locked_decisions, open_loops with "hungh0 Pro"
     UI chrome and resolved-loop filtering, linked_canvases, and
     cross_session_reflection).
  4. VisualDashboardRenderer().render_command_center_html() v2.5.0 layout
     inclusions and removed legacy widgets.
  5. MultiAICouncil / CouncilComparator same-platform exclusion guard.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import html as html_lib
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
from typing import Any, Iterator
import unittest

import numpy as np

# Ensure the release root is importable regardless of working directory
RELEASE_ROOT = Path(__file__).resolve().parent.parent
if str(RELEASE_ROOT) not in sys.path:
    sys.path.insert(0, str(RELEASE_ROOT))

from fastapi.testclient import TestClient

from ctx import council_and_lineage as ctx_council
from ctx import db as ctx_db
from ctx import server as ctx_server
from ctx.embed import chunk_messages
from ctx.storage_codec import TEXT_ZLIB_MAGIC, compress_text
from ctx.storage_migrate import optimize_database
from ctx.visual_drawer import VisualDashboardRenderer


def _iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@contextmanager
def _patched_server_env(db_path: Path, tmp_root: Path) -> Iterator[Path]:
    """Point ctx.db and ctx.server at an isolated temp workspace and restore on exit."""
    tmp_packs = tmp_root / "data" / "tmp_packs"
    tmp_packs.mkdir(parents=True, exist_ok=True)

    orig_db_path = ctx_db.DB_PATH
    orig_db_root = ctx_db.ROOT
    orig_srv_db = getattr(ctx_server, "DB_PATH", None)
    had_srv_db = hasattr(ctx_server, "DB_PATH")
    orig_srv_root = getattr(ctx_server, "ROOT", None)
    had_srv_root = hasattr(ctx_server, "ROOT")

    # Also patch any module-level Path constant on ctx.server for tmp_packs
    patched_pack_attrs: list[tuple[str, Any]] = []
    for attr in dir(ctx_server):
        if "PACK" in attr.upper() and "DIR" in attr.upper():
            val = getattr(ctx_server, attr, None)
            if isinstance(val, Path):
                patched_pack_attrs.append((attr, val))
                setattr(ctx_server, attr, tmp_packs)

    try:
        ctx_db.DB_PATH = db_path
        ctx_db.ROOT = tmp_root
        if had_srv_db:
            ctx_server.DB_PATH = db_path
        if had_srv_root:
            ctx_server.ROOT = tmp_root
        yield tmp_packs
    finally:
        ctx_db.DB_PATH = orig_db_path
        ctx_db.ROOT = orig_db_root
        if had_srv_db:
            ctx_server.DB_PATH = orig_srv_db
        if had_srv_root:
            ctx_server.ROOT = orig_srv_root
        for attr, orig_val in patched_pack_attrs:
            setattr(ctx_server, attr, orig_val)


def _seed_v250_db(db_path: Path, compress: bool = False) -> dict[str, Any]:
    """Initialize a fresh temp SQLite DB with realistic chats, canvases, and notes."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    ctx_db.init_db(db_path=db_path)
    now = datetime.now(timezone.utc).replace(microsecond=0)

    con = ctx_db.connect(db_path=db_path)
    try:
        con.execute("PRAGMA foreign_keys = ON")

        cur = con.execute(
            "INSERT INTO topics (name, user_named) VALUES (?, ?)",
            ("sqlite sync architecture", 1),
        )
        topic_id = int(cur.lastrowid)

        long_detail = (
            "SQLite WAL sync architecture with zlib level-6 message compression, "
            "FTS5 hybrid ranking, and deterministic baton handoff packs. "
        ) * 12

        primary_chat_id = "gemini-v250-primary"
        related_chat_id = "claude-v250-related"

        primary_messages = [
            (
                "user",
                "We want to design the v2.5.0 SQLite WAL sync pipeline and clipboard pack exporter. "
                + long_detail,
                now - timedelta(hours=3, minutes=30),
            ),
            (
                "assistant",
                "We decided and confirmed that we must always use SQLite WAL mode with zlib level 6 compression for message storage. "
                "Let's also keep FTS5 hybrid ranking synchronized after every batch import.",
                now - timedelta(hours=3, minutes=20),
            ),
            (
                "user",
                "Should we add a WAL checkpoint interval for bulk imports?",
                now - timedelta(hours=3, minutes=10),
            ),
            (
                "assistant",
                "Done — I implemented, verified, and shipped the WAL checkpoint interval and all unit tests passed.",
                now - timedelta(hours=3, minutes=5),
            ),
            (
                "user",
                "hungh0 Pro\nShould we check hungh0 Pro?",
                now - timedelta(hours=2, minutes=50),
            ),
            (
                "user",
                "Next step: should we wire up the /api/pack/file cleanup job to also run on a periodic background timer?",
                now - timedelta(hours=2, minutes=40),
            ),
        ]

        related_messages = [
            (
                "user",
                "Let's review the SQLite WAL sync pipeline and FTS5 hybrid ranking tradeoffs across devices.",
                now - timedelta(hours=5),
            ),
            (
                "assistant",
                "We confirmed WAL mode paired with zlib message compression reduces database size without breaking FTS5 search.",
                now - timedelta(hours=4, minutes=50),
            ),
        ]

        def _insert_chat(
            cid: str,
            source: str,
            title: str,
            url: str,
            msgs: list[tuple[str, str, datetime]],
        ) -> None:
            started_s = _iso_utc(msgs[0][2])
            updated_s = _iso_utc(msgs[-1][2])
            con.execute(
                """
                INSERT INTO chats (id, source, title, url, started, updated, n_msgs, src_mtime, topic_id, workspace)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'default')
                """,
                (cid, source, title, url, started_s, updated_s, len(msgs), msgs[-1][2].timestamp(), topic_id),
            )
            for idx, (role, text, ts_dt) in enumerate(msgs):
                con.execute(
                    "INSERT INTO messages (chat_id, idx, role, ts, text) VALUES (?, ?, ?, ?, ?)",
                    (cid, idx, role, _iso_utc(ts_dt), text),
                )
            msg_pairs = [(role, text) for role, text, _ in msgs]
            for c_idx, c_text in enumerate(chunk_messages(msg_pairs, chat_title=title)):
                con.execute(
                    "INSERT INTO chunks (chat_id, idx, text, emb) VALUES (?, ?, ?, ?)",
                    (cid, c_idx, c_text, np.zeros(384, dtype=np.float32).tobytes()),
                )

        _insert_chat(
            primary_chat_id,
            "gemini",
            "SQLite WAL Sync Architecture v2.5.0",
            "https://gemini.google.com/app/v250-primary",
            primary_messages,
        )
        _insert_chat(
            related_chat_id,
            "claude",
            "SQLite WAL Sync and FTS5 Tradeoffs",
            "https://claude.ai/chat/v250-related",
            related_messages,
        )

        # Linked canvas on primary chat
        con.execute(
            """
            INSERT INTO canvases (id, chat_id, title, content, type, file_path, workspace, updated)
            VALUES (?, ?, ?, ?, ?, ?, 'default', ?)
            """,
            (
                "canvas-v250-wal-spec",
                primary_chat_id,
                "SQLite WAL Sync Spec",
                "# SQLite WAL Sync Spec\n\n" + long_detail,
                "markdown",
                "",
                _iso_utc(now - timedelta(hours=2)),
            ),
        )

        # Active memory note related to the primary chat
        con.execute(
            """
            INSERT INTO memory_notes (title, content, tags, category, entity_key, status, workspace, created, updated)
            VALUES (?, ?, ?, ?, ?, 'active', 'default', ?, ?)
            """,
            (
                "SQLite WAL Compression Standard",
                "Always enable WAL mode and zlib level-6 compression for SQLite message storage.",
                "sqlite,wal,zlib,fts5",
                "decision",
                "sqlite-wal-compression",
                _iso_utc(now - timedelta(days=1)),
                _iso_utc(now - timedelta(hours=1)),
            ),
        )

        con.execute("INSERT INTO chunks_fts(chunks_fts) VALUES('rebuild')")
        con.commit()
    finally:
        con.close()

    if compress:
        opt = optimize_database(
            db_path,
            compress_messages=True,
            dedup_chunks=True,
            prune_kg=False,
        )
        # Also verify at least one compressed BLOB is stored in messages
        con = sqlite3.connect(db_path)
        try:
            blob_count = con.execute(
                "SELECT COUNT(*) FROM messages WHERE typeof(text) = 'blob'"
            ).fetchone()[0]
            if blob_count == 0:
                # Fallback: explicitly zlib-compress the long message row
                row = con.execute(
                    "SELECT chat_id, idx, text FROM messages WHERE chat_id = ? AND idx = 0",
                    (primary_chat_id,),
                ).fetchone()
                if row:
                    con.execute(
                        "UPDATE messages SET text = ? WHERE chat_id = ? AND idx = ?",
                        (compress_text(str(row[2]), min_bytes=32), row[0], row[1]),
                    )
                    con.commit()
        finally:
            con.close()
        return {
            "primary_chat_id": primary_chat_id,
            "related_chat_id": related_chat_id,
            "canvas_id": "canvas-v250-wal-spec",
            "optimize_result": opt,
        }

    return {
        "primary_chat_id": primary_chat_id,
        "related_chat_id": related_chat_id,
        "canvas_id": "canvas-v250-wal-spec",
    }


class TestClipboardPackEndpoint(unittest.TestCase):
    """Tests for POST /api/clipboard/pack on uncompressed and zlib-compressed DBs."""

    def test_post_clipboard_pack_uncompressed_db(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ctx_v250_clip_plain_") as td:
            tmp_root = Path(td)
            db_path = tmp_root / "data" / "chats.sqlite"
            _seed_v250_db(db_path, compress=False)

            with _patched_server_env(db_path, tmp_root):
                client = TestClient(ctx_server.app, raise_server_exceptions=False)
                resp = client.post(
                    "/api/clipboard/pack",
                    json={
                        "q": "SQLite WAL",
                        "query": "SQLite WAL",
                        "token_budget": 1200,
                        "fmt": "markdown",
                    },
                )
                self.assertEqual(resp.status_code, 200, f"Unexpected status {resp.status_code}: {resp.text}")
                data = resp.json()
                self.assertIsInstance(data, dict)
                text = data.get("clipboard_text") or data.get("text") or ""
                self.assertIsInstance(text, str)
                self.assertTrue(len(text) > 0, "Expected non-empty clipboard pack text")
                self.assertIn("SQLite", text)

    def test_post_clipboard_pack_zlib_compressed_db(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ctx_v250_clip_zlib_") as td:
            tmp_root = Path(td)
            db_path = tmp_root / "data" / "chats.sqlite"
            _seed_v250_db(db_path, compress=True)

            # Confirm DB actually contains zlib-compressed BLOBs
            con = sqlite3.connect(db_path)
            try:
                raw_blobs = con.execute(
                    "SELECT text FROM messages WHERE typeof(text) = 'blob'"
                ).fetchall()
                self.assertGreater(len(raw_blobs), 0, "Expected zlib BLOB rows in compressed DB")
                self.assertTrue(
                    any(bytes(r[0]).startswith(TEXT_ZLIB_MAGIC) for r in raw_blobs),
                    "Expected TEXT_ZLIB_MAGIC header in compressed messages",
                )
            finally:
                con.close()

            with _patched_server_env(db_path, tmp_root):
                client = TestClient(ctx_server.app, raise_server_exceptions=False)
                for fmt in ("markdown", "xml", "plain"):
                    resp = client.post(
                        "/api/clipboard/pack",
                        json={
                            "q": "SQLite WAL compression",
                            "query": "SQLite WAL compression",
                            "token_budget": 1500,
                            "fmt": fmt,
                        },
                    )
                    self.assertEqual(
                        resp.status_code,
                        200,
                        f"POST /api/clipboard/pack (fmt={fmt}) failed on compressed DB: {resp.text}",
                    )
                    data = resp.json()
                    self.assertIsInstance(data, dict)
                    text = data.get("clipboard_text") or data.get("text") or ""
                    self.assertIsInstance(text, str)
                    self.assertNotIn("Z6\x00\x01", text, "Raw zlib magic bytes leaked into output")

                # Empty query should also succeed with HTTP 200 (never 500)
                empty_resp = client.post(
                    "/api/clipboard/pack",
                    json={"q": "", "query": "", "token_budget": 800, "fmt": "markdown"},
                )
                self.assertEqual(
                    empty_resp.status_code,
                    200,
                    f"Empty query POST /api/clipboard/pack failed on compressed DB: {empty_resp.text}",
                )


class TestPackFileEndpoint(unittest.TestCase):
    """Tests for POST /api/pack/file, GET /api/pack/file/{filename}, traversal guard, and >24h cleanup."""

    def _resolve_created_pack(self, filename: str, tmp_packs: Path) -> tuple[Path, Path]:
        """Locate the created pack file in temp tmp_packs or repo data/tmp_packs."""
        candidate_tmp = tmp_packs / filename
        if candidate_tmp.is_file():
            return tmp_packs, candidate_tmp
        fallback_dir = RELEASE_ROOT / "data" / "tmp_packs"
        candidate_repo = fallback_dir / filename
        if candidate_repo.is_file():
            return fallback_dir, candidate_repo
        self.fail(
            f"Expected pack file {filename!r} in {tmp_packs} or {fallback_dir}, but it was not found."
        )

    @staticmethod
    def _extract_filename(payload: dict[str, Any]) -> str:
        if payload.get("filename"):
            return str(payload["filename"])
        for key in ("download_url", "url", "file_path", "path"):
            val = payload.get(key)
            if val:
                return Path(str(val).split("?", 1)[0]).name
        return ""

    def test_post_pack_file_creates_md_and_downloads(self) -> None:
        created_repo_files: list[Path] = []
        with tempfile.TemporaryDirectory(prefix="ctx_v250_packfile_") as td:
            tmp_root = Path(td)
            db_path = tmp_root / "data" / "chats.sqlite"
            meta = _seed_v250_db(db_path, compress=False)

            with _patched_server_env(db_path, tmp_root) as tmp_packs:
                client = TestClient(ctx_server.app, raise_server_exceptions=False)
                try:
                    resp = client.post(
                        "/api/pack/file",
                        json={
                            "query": "SQLite WAL",
                            "q": "SQLite WAL",
                            "chat_ids": [meta["primary_chat_id"]],
                            "max_chars": 8000,
                            "token_budget": 1500,
                        },
                    )
                    self.assertEqual(resp.status_code, 200, f"POST /api/pack/file failed: {resp.text}")
                    data = resp.json()
                    self.assertIsInstance(data, dict)

                    filename = self._extract_filename(data)
                    self.assertTrue(filename, f"No filename returned by POST /api/pack/file: {data}")
                    self.assertTrue(filename.endswith(".md"), f"Expected .md pack file, got {filename!r}")

                    pack_dir, pack_path = self._resolve_created_pack(filename, tmp_packs)
                    if pack_dir == RELEASE_ROOT / "data" / "tmp_packs":
                        created_repo_files.append(pack_path)

                    disk_text = pack_path.read_text(encoding="utf-8")
                    self.assertGreater(len(disk_text), 0, "Created .md pack file is empty")

                    dl = client.get(f"/api/pack/file/{filename}")
                    self.assertEqual(dl.status_code, 200, f"GET /api/pack/file/{filename} failed: {dl.text}")
                    self.assertIn("SQLite", dl.text)
                finally:
                    for p in created_repo_files:
                        p.unlink(missing_ok=True)

    def test_get_pack_file_blocks_path_traversal(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ctx_v250_traversal_") as td:
            tmp_root = Path(td)
            db_path = tmp_root / "data" / "chats.sqlite"
            _seed_v250_db(db_path, compress=False)

            # Place a sentinel secret file one level above tmp_packs
            secret_file = tmp_root / "data" / "secret_sentinel.md"
            secret_file.write_text("TOP_SECRET_SENTINEL_DO_NOT_LEAK", encoding="utf-8")

            with _patched_server_env(db_path, tmp_root):
                client = TestClient(ctx_server.app, raise_server_exceptions=False)
                traversal_paths = [
                    "/api/pack/file/../secret_sentinel.md",
                    "/api/pack/file/..%2Fsecret_sentinel.md",
                    "/api/pack/file/..%2F..%2Fetc%2Fpasswd",
                    "/api/pack/file/..%5Csecret_sentinel.md",
                    "/api/pack/file/subdir%2F..%2F..%2Fsecret_sentinel.md",
                ]
                for url in traversal_paths:
                    resp = client.get(url)
                    self.assertIn(
                        resp.status_code,
                        (400, 403, 404, 422),
                        f"Path traversal URL {url!r} was not blocked (got {resp.status_code})",
                    )
                    self.assertNotIn(
                        "TOP_SECRET_SENTINEL_DO_NOT_LEAK",
                        resp.text,
                        f"Path traversal URL {url!r} leaked file contents!",
                    )

    def test_post_pack_file_auto_cleans_stale_files_older_than_24h(self) -> None:
        cleanup_paths: list[Path] = []
        with tempfile.TemporaryDirectory(prefix="ctx_v250_cleanup_") as td:
            tmp_root = Path(td)
            db_path = tmp_root / "data" / "chats.sqlite"
            meta = _seed_v250_db(db_path, compress=False)

            with _patched_server_env(db_path, tmp_root) as tmp_packs:
                client = TestClient(ctx_server.app, raise_server_exceptions=False)
                try:
                    # First probe where POST /api/pack/file writes files
                    probe = client.post(
                        "/api/pack/file",
                        json={
                            "query": "SQLite WAL",
                            "q": "SQLite WAL",
                            "chat_ids": [meta["primary_chat_id"]],
                        },
                    )
                    self.assertEqual(probe.status_code, 200, f"Initial POST /api/pack/file failed: {probe.text}")
                    probe_name = self._extract_filename(probe.json())
                    pack_dir, probe_path = self._resolve_created_pack(probe_name, tmp_packs)
                    if pack_dir == RELEASE_ROOT / "data" / "tmp_packs":
                        cleanup_paths.append(probe_path)

                    # Seed a stale file (26 hours old) and a fresh file (1 hour old)
                    stale_file = pack_dir / "stale_v250_test_pack.md"
                    fresh_file = pack_dir / "fresh_v250_test_pack.md"
                    stale_file.write_text("# stale pack", encoding="utf-8")
                    fresh_file.write_text("# fresh pack", encoding="utf-8")
                    cleanup_paths.extend([stale_file, fresh_file])

                    now_ts = time.time()
                    old_ts = now_ts - (26 * 3600)
                    recent_ts = now_ts - (1 * 3600)
                    os.utime(stale_file, (old_ts, old_ts))
                    os.utime(fresh_file, (recent_ts, recent_ts))

                    # Trigger another POST /api/pack/file to invoke auto-cleanup
                    resp = client.post(
                        "/api/pack/file",
                        json={
                            "query": "SQLite WAL",
                            "q": "SQLite WAL",
                            "chat_ids": [meta["primary_chat_id"]],
                        },
                    )
                    self.assertEqual(resp.status_code, 200, f"Second POST /api/pack/file failed: {resp.text}")
                    new_name = self._extract_filename(resp.json())
                    if new_name and pack_dir == RELEASE_ROOT / "data" / "tmp_packs":
                        cleanup_paths.append(pack_dir / new_name)

                    self.assertFalse(
                        stale_file.exists(),
                        "Expected stale .md file older than 24h to be auto-cleaned",
                    )
                    self.assertTrue(
                        fresh_file.exists(),
                        "Expected fresh .md file newer than 24h to be retained",
                    )
                finally:
                    for p in cleanup_paths:
                        p.unlink(missing_ok=True)


class TestChatDetailsEndpoint(unittest.TestCase):
    """Tests for GET /api/chat/{id}/details."""

    def test_get_chat_details_fields_and_loop_filtering(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ctx_v250_details_") as td:
            tmp_root = Path(td)
            db_path = tmp_root / "data" / "chats.sqlite"
            meta = _seed_v250_db(db_path, compress=False)

            with _patched_server_env(db_path, tmp_root):
                client = TestClient(ctx_server.app, raise_server_exceptions=False)
                resp = client.get(f"/api/chat/{meta['primary_chat_id']}/details")
                self.assertEqual(resp.status_code, 200, f"GET /api/chat/{{id}}/details failed: {resp.text}")
                data = resp.json()
                self.assertIsInstance(data, dict)

                # Required top-level sections
                for key in (
                    "locked_decisions",
                    "open_loops",
                    "linked_canvases",
                    "cross_session_reflection",
                ):
                    self.assertIn(key, data, f"Missing required key {key!r} in /api/chat/{{id}}/details")

                # 1. locked_decisions
                decisions = data["locked_decisions"]
                self.assertIsInstance(decisions, list)
                self.assertGreater(len(decisions), 0, "Expected at least one extracted locked decision")
                self.assertTrue(
                    any("WAL" in str(d) or "zlib" in str(d) for d in decisions),
                    f"Expected WAL/zlib decision in locked_decisions, got: {decisions}",
                )

                # 2. open_loops: filter out "hungh0 Pro" chrome and resolved WAL checkpoint question
                loops = data["open_loops"]
                self.assertIsInstance(loops, list)
                joined_loops = "\n".join(str(x) for x in loops)
                self.assertNotIn(
                    "hungh0 pro",
                    joined_loops.lower(),
                    f"UI chrome 'hungh0 Pro' leaked into open_loops: {loops}",
                )
                self.assertNotIn(
                    "checkpoint interval",
                    joined_loops.lower(),
                    f"Already-resolved question leaked into open_loops: {loops}",
                )
                self.assertTrue(
                    any("cleanup" in str(x).lower() or "/api/pack/file" in str(x).lower() for x in loops),
                    f"Expected unresolved trailing open loop to remain, got: {loops}",
                )

                # 3. linked_canvases
                canvases = data["linked_canvases"]
                self.assertIsInstance(canvases, list)
                self.assertGreater(len(canvases), 0, "Expected linked canvas to be returned")
                self.assertTrue(
                    any(
                        (isinstance(c, dict) and c.get("title") == "SQLite WAL Sync Spec")
                        or "SQLite WAL Sync Spec" in str(c)
                        for c in canvases
                    ),
                    f"Expected 'SQLite WAL Sync Spec' in linked_canvases, got: {canvases}",
                )

                # 4. cross_session_reflection
                reflection = data["cross_session_reflection"]
                self.assertIsInstance(reflection, dict)
                self.assertIn("related_sessions", reflection)
                self.assertIn("memory_notes", reflection)
                self.assertIsInstance(reflection["related_sessions"], list)
                self.assertIsInstance(reflection["memory_notes"], list)

    def test_get_chat_details_not_found(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ctx_v250_details_404_") as td:
            tmp_root = Path(td)
            db_path = tmp_root / "data" / "chats.sqlite"
            _seed_v250_db(db_path, compress=False)

            with _patched_server_env(db_path, tmp_root):
                client = TestClient(ctx_server.app, raise_server_exceptions=False)
                resp = client.get("/api/chat/nonexistent-chat-v250-id/details")
                self.assertEqual(
                    resp.status_code,
                    404,
                    f"Expected 404 for unknown chat_id, got {resp.status_code}: {resp.text}",
                )


class TestCommandCenterDashboardV250(unittest.TestCase):
    """Tests for VisualDashboardRenderer().render_command_center_html() v2.5.0 surface."""

    def test_command_center_html_v250_sections(self) -> None:
        rendered = VisualDashboardRenderer().render_command_center_html()
        self.assertIsInstance(rendered, str)
        self.assertGreater(len(rendered), 200)

        unescaped = html_lib.unescape(rendered)

        # Required v2.5.0 sections
        self.assertIn("Continue", unescaped)
        self.assertIn(
            "System Health & Doctor",
            unescaped,
            "Expected 'System Health & Doctor' (raw or &amp;-escaped) in Command Center HTML",
        )

        # Removed legacy sections must not appear
        for removed in ("Cross-Topic Idea Bridges", "Topic Bursts", "Search X-Ray"):
            self.assertNotIn(
                removed,
                rendered,
                f"Removed legacy section {removed!r} should not appear in Command Center HTML",
            )
            self.assertNotIn(
                removed,
                unescaped,
                f"Removed legacy section {removed!r} should not appear in unescaped Command Center HTML",
            )


class TestMultiAICouncilSamePlatformGuard(unittest.TestCase):
    """Tests that MultiAICouncil / CouncilComparator never groups same-platform chats as a multi-AI comparison."""

    @staticmethod
    def _council_cls() -> Any:
        cls = getattr(ctx_council, "MultiAICouncil", None) or getattr(ctx_council, "CouncilComparator", None)
        if cls is None:
            raise AssertionError("Neither MultiAICouncil nor CouncilComparator found in ctx.council_and_lineage")
        return cls

    def _create_council_db(self, db_path: Path, chats: list[tuple[str, str, str, datetime, str]]) -> sqlite3.Connection:
        ctx_db.init_db(db_path=db_path)
        con = ctx_db.connect(db_path=db_path)
        for cid, source, title, dt, prompt in chats:
            ts = _iso_utc(dt)
            con.execute(
                """
                INSERT INTO chats (id, source, title, url, started, updated, n_msgs, src_mtime, workspace)
                VALUES (?, ?, ?, ?, ?, ?, 2, ?, 'default')
                """,
                (cid, source, title, f"https://example.com/{source}/{cid}", ts, ts, dt.timestamp()),
            )
            con.execute(
                "INSERT INTO messages (chat_id, idx, role, ts, text) VALUES (?, 0, 'user', ?, ?)",
                (cid, ts, prompt),
            )
            con.execute(
                "INSERT INTO messages (chat_id, idx, role, ts, text) VALUES (?, 1, 'assistant', ?, ?)",
                (cid, ts, f"Detailed recommendation regarding {title}."),
            )
        con.commit()
        return con

    def test_same_platform_chats_not_grouped(self) -> None:
        now = datetime.now(timezone.utc).replace(microsecond=0)
        with tempfile.TemporaryDirectory(prefix="ctx_v250_council_same_") as td:
            db_path = Path(td) / "chats.sqlite"
            con = self._create_council_db(
                db_path,
                [
                    (
                        "gemini-dup-1",
                        "gemini",
                        "PostgreSQL Partitioning vs SQLite WAL Performance Benchmarks",
                        now - timedelta(hours=2),
                        "Compare PostgreSQL partitioning versus SQLite WAL performance benchmarks for local-first telemetry.",
                    ),
                    (
                        "gemini-dup-2",
                        "gemini",
                        "PostgreSQL Partitioning vs SQLite WAL Performance Benchmarks Followup",
                        now - timedelta(hours=1),
                        "Compare PostgreSQL partitioning versus SQLite WAL performance benchmarks for local-first telemetry.",
                    ),
                    (
                        "claude-dup-1",
                        "claude",
                        "Rust Async Tokio Runtime Tuning for High Throughput",
                        now - timedelta(hours=3),
                        "How should we tune Rust async Tokio runtime worker threads for high throughput IO?",
                    ),
                    (
                        "claude-dup-2",
                        "claude",
                        "Rust Async Tokio Runtime Tuning for High Throughput Part 2",
                        now - timedelta(hours=2),
                        "How should we tune Rust async Tokio runtime worker threads for high throughput IO?",
                    ),
                ],
            )
            try:
                council = self._council_cls()(con)
                sessions = council.find_parallel_sessions(window_hours=48, min_sim=0.1, limit=10)
                self.assertEqual(
                    sessions,
                    [],
                    f"Same-platform chats were erroneously grouped as a multi-AI comparison: {sessions}",
                )
            finally:
                con.close()

    def test_cross_platform_chats_are_grouped_without_same_platform_only_groups(self) -> None:
        now = datetime.now(timezone.utc).replace(microsecond=0)
        with tempfile.TemporaryDirectory(prefix="ctx_v250_council_cross_") as td:
            db_path = Path(td) / "chats.sqlite"
            con = self._create_council_db(
                db_path,
                [
                    (
                        "gemini-cross-1",
                        "gemini",
                        "Hybrid FTS5 Vector RRF Fusion Architecture",
                        now - timedelta(hours=4),
                        "Design a hybrid FTS5 and dense vector RRF fusion search engine for local chat archives.",
                    ),
                    (
                        "claude-cross-1",
                        "claude",
                        "Hybrid FTS5 Vector RRF Fusion Architecture Review",
                        now - timedelta(hours=2),
                        "Design a hybrid FTS5 and dense vector RRF fusion search engine for local chat archives.",
                    ),
                    (
                        "chatgpt-alone-1",
                        "chatgpt",
                        "Unrelated Sourdough Fermentation Schedule",
                        now - timedelta(hours=1),
                        "Give me a 24-hour cold-proof sourdough bread fermentation schedule.",
                    ),
                ],
            )
            try:
                council = self._council_cls()(con)
                sessions = council.find_parallel_sessions(window_hours=48, min_sim=0.2, limit=10)
                self.assertGreaterEqual(len(sessions), 1, "Expected cross-platform gemini+claude pair to be grouped")
                for grp in sessions:
                    sources = set(grp.get("sources") or [])
                    self.assertGreaterEqual(
                        len(sources),
                        2,
                        f"Every council comparison group must span >=2 distinct platforms: {grp}",
                    )
                first_ids = set(sessions[0].get("chat_ids") or [])
                self.assertIn("gemini-cross-1", first_ids)
                self.assertIn("claude-cross-1", first_ids)
            finally:
                con.close()


if __name__ == "__main__":
    unittest.main()
