"""
QA & Contract Verification Suite for Chat Context Command Center (v2.0.0).

Tests all Wave-2 regression fixes against an isolated temporary SQLite database
seeded with realistic multi-platform data and real-world edge cases:
  1. Multi-platform chats (gemini, claude, chatgpt) with URLs, timestamps, messages, chunks, canvases.
  2. Noisy auto-clustered topic names alongside clean real topics.
  3. Bulk-backfill outlier day (80 msgs on 1 day vs 4-8 msgs/day across 20 normal days) + multi-canvas chat.
  4. Open loops, stalled high-turn planning ideas, cross-topic bridge chats, and parallel multi-AI sessions.

Supports both `fastapi.testclient.TestClient` (when `httpx` is installed) and
a direct route/engine fallback client so the contract suite runs in any Python 3 environment.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import os
import re
import sqlite3
import sys
import tempfile
import unittest
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

# Ensure the release root is importable regardless of working directory
RELEASE_ROOT = Path(__file__).resolve().parent.parent
if str(RELEASE_ROOT) not in sys.path:
    sys.path.insert(0, str(RELEASE_ROOT))

from ctx import db as ctx_db
from ctx import server as ctx_server


NOISY_TOPIC_HASH = "t6zy63jb7qm / t6zy63jb7qm libheifwasm / bardchatui t6zy63jb7qm"
NOISY_TOPIC_FEEDBACK = "gave feedback / response unspecified / bad response"
NOISY_MARKERS = ("t6zy63jb7qm", "libheifwasm", "bardchatui", "gave feedback", "response unspecified")


@dataclass
class _SimpleResponse:
    status_code: int
    body: Any
    headers: dict[str, str]

    @property
    def text(self) -> str:
        if isinstance(self.body, (bytes, bytearray)):
            return self.body.decode("utf-8", errors="replace")
        if isinstance(self.body, str):
            return self.body
        return json.dumps(self.body, ensure_ascii=False)

    def json(self) -> Any:
        if isinstance(self.body, (dict, list)):
            return self.body
        return json.loads(self.text)


class _DirectRouteClient:
    """Fallback client invoking FastAPI route callables directly when httpx is unavailable."""

    def __init__(self, app: Any) -> None:
        self.app = app
        self._routes: dict[tuple[str, str], Any] = {}
        for route in getattr(app, "routes", []):
            path = getattr(route, "path", None)
            endpoint = getattr(route, "endpoint", None)
            methods = getattr(route, "methods", None) or set()
            if path and endpoint:
                for method in methods:
                    self._routes[(method.upper(), path)] = endpoint

    @staticmethod
    def _coerce(value: str, annotation: Any, default: Any) -> Any:
        if annotation is bool or isinstance(default, bool):
            return value.lower() in ("1", "true", "yes", "on")
        if annotation is int or (isinstance(default, int) and not isinstance(default, bool)):
            return int(value)
        if annotation is float or isinstance(default, float):
            return float(value)
        return value

    def get(self, url: str) -> _SimpleResponse:
        parts = urlsplit(url)
        endpoint = self._routes.get(("GET", parts.path))
        if endpoint is None:
            return _SimpleResponse(status_code=404, body={"detail": f"Route not found: {parts.path}"}, headers={})
        raw_qs = parse_qs(parts.query, keep_blank_values=True)
        sig = inspect.signature(endpoint)
        kwargs: dict[str, Any] = {}
        for name, param in sig.parameters.items():
            if name in raw_qs:
                kwargs[name] = self._coerce(raw_qs[name][0], param.annotation, param.default)
        try:
            res = endpoint(**kwargs)
            if inspect.isawaitable(res):
                res = asyncio.run(res)
        except Exception as exc:
            return _SimpleResponse(status_code=500, body={"error": f"{type(exc).__name__}: {exc}"}, headers={})

        if hasattr(res, "body") and hasattr(res, "status_code"):
            raw_body = res.body
            headers = dict(getattr(res, "headers", {}) or {})
            return _SimpleResponse(status_code=int(res.status_code), body=raw_body, headers=headers)
        return _SimpleResponse(status_code=200, body=res, headers={"content-type": "application/json"})


def _build_client(app: Any) -> tuple[Any, str]:
    """Return (client, mode) using fastapi.testclient.TestClient when httpx is available."""
    try:
        import httpx  # noqa: F401
        from fastapi.testclient import TestClient

        return TestClient(app, raise_server_exceptions=False), "TestClient"
    except ImportError:
        return _DirectRouteClient(app), "DirectRouteClient"


def _iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def seed_realistic_db(db_path: Path) -> dict[str, Any]:
    """Initialize schema and populate realistic multi-platform data and edge cases."""
    ctx_db.init_db(db_path)
    now = datetime.now(timezone.utc).replace(microsecond=0)
    meta: dict[str, Any] = {}

    con = sqlite3.connect(db_path)
    try:
        con.execute("PRAGMA foreign_keys = ON")

        # 1. Seed topics: 2 noisy auto-clustered topics + 3 clean real topics
        topic_ids: dict[str, int] = {}
        for tname, user_named in (
            (NOISY_TOPIC_HASH, 0),
            (NOISY_TOPIC_FEEDBACK, 0),
            ("ai architecture", 1),
            ("field geometry", 1),
            ("sqlite sync", 1),
        ):
            cur = con.execute("INSERT INTO topics (name, user_named) VALUES (?, ?)", (tname, user_named))
            topic_ids[tname] = int(cur.lastrowid)

        def insert_chat(
            chat_id: str,
            source: str,
            title: str,
            url: str,
            topic_name: str,
            started_dt: datetime,
            updated_dt: datetime,
            messages: list[tuple[str, str, datetime]],
            workspace: str = "default",
        ) -> None:
            con.execute(
                """
                INSERT INTO chats (id, source, title, url, started, updated, n_msgs, src_mtime, topic_id, workspace)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    chat_id,
                    source,
                    title,
                    url,
                    _iso_utc(started_dt),
                    _iso_utc(updated_dt),
                    len(messages),
                    updated_dt.timestamp(),
                    topic_ids[topic_name],
                    workspace,
                ),
            )
            for idx, (role, text, msg_dt) in enumerate(messages):
                con.execute(
                    "INSERT INTO messages (chat_id, idx, role, ts, text) VALUES (?, ?, ?, ?, ?)",
                    (chat_id, idx, role, _iso_utc(msg_dt), text),
                )
                con.execute(
                    "INSERT INTO chunks (chat_id, idx, text) VALUES (?, ?, ?)",
                    (chat_id, idx, f"{title}\n{text}"),
                )

        # 2. Latest chat (also an Open Loop + part of Council parallel sessions)
        latest_dt = now - timedelta(hours=2)
        meta["latest_chat_id"] = "gemini-latest-sqlite-sync"
        insert_chat(
            chat_id="gemini-latest-sqlite-sync",
            source="gemini",
            title="SQLite WAL Sync Architecture and Hybrid FTS5 Ranking",
            url="https://gemini.google.com/app/sqlite-wal-sync-001",
            topic_name="sqlite sync",
            started_dt=latest_dt - timedelta(minutes=30),
            updated_dt=latest_dt,
            messages=[
                (
                    "user",
                    "Let's design a WAL-safe SQLite sync pipeline with FTS5 hybrid ranking and conflict-free delta oplogs.",
                    latest_dt - timedelta(minutes=30),
                ),
                (
                    "assistant",
                    "Decision: use SQLite WAL mode with busy_timeout=30000 and deterministic FTS5 rebuild checks.",
                    latest_dt - timedelta(minutes=20),
                ),
                (
                    "user",
                    "Next step: should we run the FTS5 integrity check on startup or defer it to /api/doctor?",
                    latest_dt,
                ),
            ],
        )

        # 3. Parallel Council sessions across claude and chatgpt within 12h of the gemini session
        claude_dt = now - timedelta(hours=6)
        insert_chat(
            chat_id="claude-parallel-sqlite-sync",
            source="claude",
            title="SQLite WAL Sync Architecture and FTS5 Hybrid Ranking Comparison",
            url="https://claude.ai/chat/sqlite-wal-sync-002",
            topic_name="sqlite sync",
            started_dt=claude_dt - timedelta(minutes=25),
            updated_dt=claude_dt,
            messages=[
                (
                    "user",
                    "Design a WAL-safe SQLite sync pipeline with FTS5 hybrid ranking and conflict-free delta oplogs across devices.",
                    claude_dt - timedelta(minutes=25),
                ),
                (
                    "assistant",
                    "We recommend append-only JSONL delta oplogs paired with WAL checkpoints and RRF fusion across FTS5 and vectors.",
                    claude_dt,
                ),
            ],
        )

        chatgpt_dt = now - timedelta(hours=10)
        insert_chat(
            chat_id="chatgpt-parallel-sqlite-sync",
            source="chatgpt",
            title="SQLite WAL Sync Pipeline and FTS5 Hybrid Ranking Tradeoffs",
            url="https://chatgpt.com/c/sqlite-wal-sync-003",
            topic_name="sqlite sync",
            started_dt=chatgpt_dt - timedelta(minutes=20),
            updated_dt=chatgpt_dt,
            messages=[
                (
                    "user",
                    "Compare WAL-safe SQLite sync pipelines with FTS5 hybrid ranking and conflict-free delta oplogs.",
                    chatgpt_dt - timedelta(minutes=20),
                ),
                (
                    "assistant",
                    "WAL mode enables concurrent readers while FTS5 unicode61 tokenchars preserves code identifiers.",
                    chatgpt_dt,
                ),
            ],
        )

        # 4. Recent chats tagged with NOISY topics (within 72h radar window AND seismograph window)
        noisy1_dt = now - timedelta(hours=14)
        insert_chat(
            chat_id="gemini-noisy-hash-topic",
            source="gemini",
            title="Quick wasm image decode check",
            url="https://gemini.google.com/app/noisy-hash-004",
            topic_name=NOISY_TOPIC_HASH,
            started_dt=noisy1_dt - timedelta(minutes=10),
            updated_dt=noisy1_dt,
            messages=[
                ("user", "Testing libheifwasm decoding in browser.", noisy1_dt - timedelta(minutes=10)),
                ("assistant", "Image decoded successfully.", noisy1_dt),
            ],
        )

        noisy2_dt = now - timedelta(hours=18)
        insert_chat(
            chat_id="claude-noisy-feedback-topic",
            source="claude",
            title="Brief formatting retry",
            url="https://claude.ai/chat/noisy-feedback-005",
            topic_name=NOISY_TOPIC_FEEDBACK,
            started_dt=noisy2_dt - timedelta(minutes=10),
            updated_dt=noisy2_dt,
            messages=[
                ("user", "Retry that markdown table cleanly.", noisy2_dt - timedelta(minutes=10)),
                ("assistant", "Updated table formatting.", noisy2_dt),
            ],
        )

        # 5. Cross-topic chats sharing bridge terms for Serendipity (similarity targeted ~0.40-0.55)
        bridge_a_dt = now - timedelta(days=3, hours=4)
        insert_chat(
            chat_id="gemini-field-geometry-bridge",
            source="gemini",
            title="Harmonic Manifold Topology and Gradient Projection Geometry",
            url="https://gemini.google.com/app/field-geometry-006",
            topic_name="field geometry",
            started_dt=bridge_a_dt - timedelta(minutes=15),
            updated_dt=bridge_a_dt,
            messages=[
                (
                    "user",
                    "Explore harmonic manifold topology, curvature gradient projection, geodesic symmetry, and tensor resonance in field geometry.",
                    bridge_a_dt - timedelta(minutes=15),
                ),
                (
                    "assistant",
                    "Mapping Riemannian curvature with harmonic manifold topology reveals stable attractor basins.",
                    bridge_a_dt,
                ),
            ],
        )

        bridge_b_dt = now - timedelta(days=4, hours=2)
        insert_chat(
            chat_id="claude-ai-arch-bridge",
            source="claude",
            title="Harmonic Manifold Topology in Transformer Gradient Projection",
            url="https://claude.ai/chat/ai-architecture-007",
            topic_name="ai architecture",
            started_dt=bridge_b_dt - timedelta(minutes=15),
            updated_dt=bridge_b_dt,
            messages=[
                (
                    "user",
                    "Analyze harmonic manifold topology, attention gradient projection, routing bottleneck latency, and embedding resonance in AI architecture.",
                    bridge_b_dt - timedelta(minutes=15),
                ),
                (
                    "assistant",
                    "Transformer latent spaces exhibit harmonic manifold topology where gradient projection stabilizes retrieval.",
                    bridge_b_dt,
                ),
            ],
        )

        # 6. Stalled high-turn planning idea (22 days quiet, 10 turns, NO canvas)
        stalled_dt = now - timedelta(days=22)
        insert_chat(
            chat_id="chatgpt-stalled-orchestrator",
            source="chatgpt",
            title="Autonomous Multi-Agent Memory Orchestrator Roadmap",
            url="https://chatgpt.com/c/stalled-orchestrator-008",
            topic_name="ai architecture",
            started_dt=stalled_dt - timedelta(hours=1),
            updated_dt=stalled_dt,
            messages=[
                (
                    "user",
                    "Let's plan the architecture roadmap for an autonomous memory orchestrator with TODO milestones.",
                    stalled_dt - timedelta(minutes=55),
                ),
                (
                    "assistant",
                    "Phase 1 plan: define event bus schema:\n```python\nclass Orchestrator:\n    def plan(self): pass\n```",
                    stalled_dt - timedelta(minutes=50),
                ),
                ("user", "Next step: design the persistence layer and retry policy for the roadmap.", stalled_dt - timedelta(minutes=45)),
                ("assistant", "We can use SQLite queues with exponential backoff and idempotency keys.", stalled_dt - timedelta(minutes=40)),
                ("user", "How should we structure the plugin specification and milestones?", stalled_dt - timedelta(minutes=35)),
                ("assistant", "Create a manifest.json spec with capability scopes and health checks.", stalled_dt - timedelta(minutes=30)),
                ("user", "What about observability metrics and tracing hooks in the plan?", stalled_dt - timedelta(minutes=25)),
                ("assistant", "Emit structured JSON traces per agent turn with latency histograms.", stalled_dt - timedelta(minutes=20)),
                ("user", "TODO: write the integration test harness and deployment checklist.", stalled_dt - timedelta(minutes=10)),
                ("assistant", "Pending: finalize the deployment checklist and wire CI verification.", stalled_dt),
            ],
        )

        # 7. Normal daily activity across 20 distinct days (4-8 messages/day)
        sources_cycle = ("gemini", "claude", "chatgpt")
        topics_cycle = ("ai architecture", "field geometry", "sqlite sync")
        for day_offset in range(2, 22):
            day_dt = now - timedelta(days=day_offset)
            src = sources_cycle[day_offset % len(sources_cycle)]
            tname = topics_cycle[day_offset % len(topics_cycle)]
            n_day_msgs = 4 + (day_offset % 5)  # 4 to 8 messages
            msgs = []
            for m_i in range(n_day_msgs):
                role = "user" if m_i % 2 == 0 else "assistant"
                msgs.append(
                    (
                        role,
                        f"Day {day_offset} discussion turn {m_i} on {tname} and modular sync pipelines.",
                        day_dt - timedelta(minutes=(n_day_msgs - m_i) * 3),
                    )
                )
            insert_chat(
                chat_id=f"{src}-normal-day-{day_offset:02d}",
                source=src,
                title=f"Daily Notes {day_offset}: {tname.title()}",
                url=f"https://example.ai/{src}/day-{day_offset:02d}",
                topic_name=tname,
                started_dt=day_dt - timedelta(minutes=n_day_msgs * 3),
                updated_dt=day_dt,
                messages=msgs,
            )

        # 8. Bulk-backfill outlier day: 80 messages on a single day (25 days ago)
        outlier_dt = now - timedelta(days=25)
        outlier_msgs = [
            (
                "user" if i % 2 == 0 else "assistant",
                f"Bulk backfill archive message #{i} importing historical notes on sqlite sync.",
                outlier_dt - timedelta(seconds=(80 - i) * 15),
            )
            for i in range(80)
        ]
        insert_chat(
            chat_id="chatgpt-bulk-backfill-outlier",
            source="chatgpt",
            title="Historical Archive Bulk Backfill Import",
            url="https://chatgpt.com/c/bulk-backfill-outlier-099",
            topic_name="sqlite sync",
            started_dt=outlier_dt - timedelta(minutes=25),
            updated_dt=outlier_dt,
            messages=outlier_msgs,
        )

        # 9. Canvases:
        #    - Recent orphan canvas (no file_path, unreferenced in memory_notes)
        #    - Multiple canvases on the same chat (to verify shipping_ratio stays <= 1.0)
        for idx in range(3):
            con.execute(
                """
                INSERT INTO canvases (id, chat_id, title, content, type, file_path, workspace, updated)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    f"canvas-orphan-{idx}",
                    "gemini-latest-sqlite-sync",
                    f"SQLite Sync Blueprint Draft v{idx + 1}",
                    "Detailed blueprint for WAL-safe SQLite sync, FTS5 hybrid ranking, and checkpoint verification.",
                    "markdown",
                    "",
                    "default",
                    _iso_utc(now - timedelta(hours=3 + idx)),
                ),
            )

        # 10. Active memory note (for clipboard pack + xray filtered/active notes)
        con.execute(
            """
            INSERT INTO memory_notes (title, content, tags, category, entity_key, status, workspace, created, updated)
            VALUES (?, ?, ?, ?, ?, 'active', 'default', ?, ?)
            """,
            (
                "SQLite WAL Sync Convention",
                "Always enable WAL mode and rebuild FTS5 after bulk chunk imports.",
                "sqlite,fts5,sync",
                "decision",
                "sqlite-wal-convention",
                _iso_utc(now - timedelta(days=1)),
                _iso_utc(now - timedelta(hours=5)),
            ),
        )

        # Rebuild FTS5 indexes explicitly (chunks triggers are intentionally absent)
        con.execute("INSERT INTO chunks_fts(chunks_fts) VALUES('rebuild')")
        con.commit()
    finally:
        con.close()

    return meta


class TestCommandCenterContracts(unittest.TestCase):
    """Contract and regression verification suite for Command Center v2.0.0."""

    @classmethod
    def setUpClass(cls) -> None:
        cls._tmpdir = tempfile.TemporaryDirectory(prefix="ctx_cmd_center_qa_")
        cls.tmp_root = Path(cls._tmpdir.name)
        cls.db_path = cls.tmp_root / "chats.sqlite"
        cls.meta = seed_realistic_db(cls.db_path)

        # Save original module-level paths so we restore cleanly in tearDownClass
        cls._orig_db_path = ctx_db.DB_PATH
        cls._orig_server_db_path = getattr(ctx_server, "DB_PATH", None)
        cls._had_server_db_path = hasattr(ctx_server, "DB_PATH")

        # Point both ctx.db and ctx.server at the isolated temporary DB
        ctx_db.DB_PATH = cls.db_path
        if cls._had_server_db_path:
            ctx_server.DB_PATH = cls.db_path

        cls.client, cls.client_mode = _build_client(ctx_server.app)

    @classmethod
    def tearDownClass(cls) -> None:
        ctx_db.DB_PATH = cls._orig_db_path
        if cls._had_server_db_path:
            ctx_server.DB_PATH = cls._orig_server_db_path
        cls._tmpdir.cleanup()

    def _assert_clean_topic_label(self, label: str, context: str) -> None:
        low = (label or "").lower()
        for bad in NOISY_MARKERS:
            self.assertNotIn(
                bad,
                low,
                f"Noisy topic marker '{bad}' leaked into {context}: {label!r}",
            )

    def test_01_doctor_contract(self) -> None:
        resp = self.client.get("/api/doctor")
        self.assertEqual(resp.status_code, 200, f"/api/doctor failed: {resp.text}")
        data = resp.json()
        self.assertIsInstance(data, dict)
        self.assertTrue(data, "/api/doctor returned empty dict {}")
        self.assertIn("healthy", data)
        self.assertIsInstance(data["healthy"], bool)
        self.assertIn("probes", data)
        self.assertIsInstance(data["probes"], dict)
        self.assertGreater(len(data["probes"]), 0, "/api/doctor probes should be non-empty")

    def test_02_radar_contract_and_clean_topics(self) -> None:
        resp = self.client.get("/api/radar?hours=72")
        self.assertEqual(resp.status_code, 200, f"/api/radar failed: {resp.text}")
        data = resp.json()
        self.assertIn("open_loops", data)
        self.assertIn("topic_bursts", data)
        self.assertIn("orphan_canvases", data)

        open_loops = data["open_loops"]
        self.assertIsInstance(open_loops, list)
        self.assertGreater(len(open_loops), 0, "Expected at least one open loop from seeded DB")
        for loop in open_loops:
            self.assertIn("url", loop, f"open_loop missing 'url': {loop}")
            self.assertTrue(str(loop["url"]).startswith("http"), f"Invalid open_loop url: {loop}")

        topic_bursts = data["topic_bursts"]
        self.assertIsInstance(topic_bursts, list)
        self.assertGreater(len(topic_bursts), 0, "Expected at least one clean topic burst")
        for burst in topic_bursts:
            self.assertIn("label", burst)
            self._assert_clean_topic_label(str(burst["label"]), "radar.topic_bursts")

        orphan_canvases = data["orphan_canvases"]
        self.assertIsInstance(orphan_canvases, list)
        self.assertGreater(len(orphan_canvases), 0, "Expected at least one orphan canvas")

    def test_03_stalled_ideas_contract(self) -> None:
        resp = self.client.get("/api/ideas/stalled?min_turns=6&days_quiet=14")
        self.assertEqual(resp.status_code, 200, f"/api/ideas/stalled failed: {resp.text}")
        data = resp.json()
        self.assertIn("stalled_ideas", data)
        stalled = data["stalled_ideas"]
        self.assertIsInstance(stalled, list)
        self.assertGreater(len(stalled), 0, "Expected seeded stalled planning chat to appear")
        for item in stalled:
            self.assertIn("url", item, f"stalled_idea missing 'url': {item}")
            self.assertTrue(str(item["url"]).startswith("http"), f"Invalid stalled_idea url: {item}")

    def test_04_search_xray_contract(self) -> None:
        resp = self.client.get("/api/search/xray?q=SQLite+WAL+FTS5")
        self.assertEqual(resp.status_code, 200, f"/api/search/xray failed: {resp.text}")
        data = resp.json()
        self.assertIn("arm_hits", data)
        self.assertIsInstance(data["arm_hits"], dict)
        self.assertIn("fts5", data["arm_hits"])
        self.assertIsInstance(data["arm_hits"]["fts5"], list)
        self.assertGreater(len(data["arm_hits"]["fts5"]), 0, "Expected non-empty FTS5 hits in X-Ray")
        self.assertIn("fused_results", data)
        self.assertIsInstance(data["fused_results"], list)
        self.assertIn("token_budget", data)
        self.assertIn("tokens_used", data)

    def test_05_clipboard_pack_contract(self) -> None:
        resp = self.client.get("/api/clipboard/pack?q=SQLite+WAL+sync&token_budget=1200")
        self.assertEqual(resp.status_code, 200, f"/api/clipboard/pack failed: {resp.text}")
        data = resp.json()
        self.assertIn("clipboard_text", data)
        self.assertIsInstance(data["clipboard_text"], str)
        self.assertGreater(len(data["clipboard_text"].strip()), 0, "clipboard_text should be non-empty")
        self.assertIn("estimated_tokens", data)
        self.assertGreater(int(data["estimated_tokens"]), 0, "estimated_tokens should be > 0")

    def test_06_council_contract_and_query_filter(self) -> None:
        resp = self.client.get("/api/council?window_hours=48")
        self.assertEqual(resp.status_code, 200, f"/api/council failed: {resp.text}")
        data = resp.json()
        self.assertIn("parallel_sessions", data)
        sessions = data["parallel_sessions"]
        self.assertIsInstance(sessions, list)
        self.assertGreater(len(sessions), 0, "Expected parallel multi-AI sessions across gemini/claude/chatgpt")
        for sess in sessions:
            chats = sess.get("chats") or []
            self.assertGreaterEqual(len(chats), 2)
            for ch in chats:
                self.assertIn("url", ch, f"Council chat entry missing 'url': {ch}")
                self.assertTrue(str(ch["url"]).startswith("http"), f"Invalid council chat url: {ch}")

        # Verify ?q=... query support
        resp_q = self.client.get("/api/council?window_hours=48&q=SQLite")
        self.assertEqual(resp_q.status_code, 200, f"/api/council?q=... failed: {resp_q.text}")
        data_q = resp_q.json()
        self.assertIn("parallel_sessions", data_q)
        self.assertIsInstance(data_q["parallel_sessions"], list)
        self.assertGreater(len(data_q["parallel_sessions"]), 0, "Expected matching parallel sessions for ?q=SQLite")

    def test_07_serendipity_contract(self) -> None:
        resp = self.client.get("/api/serendipity?n=5&min_sim=0.20&max_sim=0.75")
        self.assertEqual(resp.status_code, 200, f"/api/serendipity failed: {resp.text}")
        data = resp.json()
        self.assertIn("collisions", data)
        collisions = data["collisions"]
        self.assertIsInstance(collisions, list)
        self.assertGreater(len(collisions), 0, "Expected cross-topic serendipity collisions")
        for col in collisions:
            for side in ("chat_a", "chat_b"):
                self.assertIn(side, col)
                entry = col[side]
                self.assertIn("url", entry, f"Serendipity {side} missing 'url': {entry}")
                self.assertTrue(str(entry["url"]).startswith("http"), f"Invalid serendipity {side} url: {entry}")
                self.assertIn("source", entry, f"Serendipity {side} missing 'source': {entry}")
                self.assertTrue(bool(str(entry["source"]).strip()), f"Empty serendipity {side} source: {entry}")

    def test_08_seismograph_json_and_html_contracts(self) -> None:
        resp_json = self.client.get("/api/seismograph?days=60")
        self.assertEqual(resp_json.status_code, 200, f"/api/seismograph failed: {resp_json.text}")
        data = resp_json.json()
        self.assertIn("shipping_ratio", data)
        self.assertLessEqual(float(data["shipping_ratio"]), 1.0, f"shipping_ratio exceeded 1.0: {data['shipping_ratio']}")
        self.assertGreaterEqual(float(data["shipping_ratio"]), 0.0)

        # Ensure noisy topics are stripped from all seismograph topic lists
        for bucket_name in ("daily_series", "curiosity_spikes", "cross_pollination_bridges"):
            for item in data.get(bucket_name) or []:
                for topic in item.get("topics") or []:
                    self._assert_clean_topic_label(str(topic), f"seismograph.{bucket_name}")

        # Verify outlier day signal is captured in daily_series
        max_signal = max((int(d.get("signal") or 0) for d in data.get("daily_series") or []), default=0)
        self.assertGreaterEqual(max_signal, 80, "Expected bulk-backfill outlier day (>= 80 messages) in daily_series")

        resp_html = self.client.get("/api/seismograph/html?days=60")
        self.assertEqual(resp_html.status_code, 200, f"/api/seismograph/html failed: {resp_html.text}")
        html = resp_html.text
        self.assertIn("<svg", html.lower(), "/api/seismograph/html must render an <svg chart")
        self.assertNotIn("/api/command-center?xray=", html, "Seismograph topics must open inline Topic Inspector, not Command Center")
        self.assertIn("/api/seismograph/topic", html, "Seismograph HTML must query /api/seismograph/topic")
        self.assertIn('credentials: "same-origin"', html)
        self._assert_clean_topic_label(html, "/api/seismograph/html")

        top_topics = data.get("top_topics") or []
        if top_topics:
            sample_topic = str(top_topics[0]["topic"])
            resp_topic = self.client.get("/api/seismograph/topic", params={"topic": sample_topic, "days": 60})
            self.assertEqual(resp_topic.status_code, 200, f"/api/seismograph/topic failed: {resp_topic.text}")
            t_data = resp_topic.json()
            self.assertGreaterEqual(int(t_data.get("total_count", 0)), int(top_topics[0]["chats"]))
            self.assertEqual(len(t_data.get("chats") or []), int(t_data.get("count", -1)))
            resp_topic_win = self.client.get(
                "/api/seismograph/topic",
                params={"topic": sample_topic, "days": 60, "window_only": "true"},
            )
            self.assertEqual(resp_topic_win.status_code, 200)
            self.assertTrue(resp_topic_win.json().get("window_only"))

        resp_missing = self.client.get("/api/seismograph/topic", params={"topic": ""})
        self.assertEqual(resp_missing.status_code, 200)
        self.assertEqual(resp_missing.json().get("chats"), [])

    def test_09_continue_current_fallback_without_active_tab(self) -> None:
        active_tab_file = self.tmp_root / "active_tab.json"
        if active_tab_file.exists():
            active_tab_file.unlink()
        self.assertFalse(active_tab_file.exists())

        resp = self.client.get("/api/continue?chat_name=current")
        self.assertEqual(resp.status_code, 200, f"/api/continue?chat_name=current failed: {resp.text}")
        data = resp.json()
        self.assertTrue(data.get("found"), f"Expected fallback to latest chat when active_tab.json absent: {data}")
        self.assertIn("continuation_brief", data)
        self.assertIn("original_goal", data)
        chat_obj = data.get("chat") or {}
        resolved_id = chat_obj.get("id") or data.get("chat_id") or (data.get("active_tab") or {}).get("chat_id")
        self.assertEqual(
            resolved_id,
            self.meta["latest_chat_id"],
            f"Expected fallback to latest chat {self.meta['latest_chat_id']}, got {resolved_id}",
        )

    def test_10_command_center_html_contract(self) -> None:
        resp = self.client.get("/api/command-center")
        self.assertEqual(resp.status_code, 200, f"/api/command-center failed: {resp.text}")
        html = resp.text

        # Zero generic "Item" fallback patterns
        generic_item_patterns = [
            r"""(?:\|\||\?\?)\s*['"]Item['"]""",
            r"""\?\s*[^:]+:\s*['"]Item['"]""",
            r""">\s*Item\s*<""",
        ]
        for pat in generic_item_patterns:
            self.assertIsNone(
                re.search(pat, html),
                f"Found generic 'Item' fallback pattern ({pat}) in /api/command-center HTML",
            )

        required_tokens = (
            "continuation_brief",
            "original_goal",
            "locked_decisions",
            "open_loops",
            "parallel_sessions",
            "/api/seismograph/html",
            'href="/" target="_top"',
        )
        for token in required_tokens:
            self.assertIn(
                token,
                html,
                f"Expected /api/command-center HTML to reference '{token}'",
            )


if __name__ == "__main__":
    unittest.main(verbosity=2)
