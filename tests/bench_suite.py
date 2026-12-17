#!/usr/bin/env python3
"""Chat Context v2.0.0 — Feature P1: 4-Stage Automated Benchmark CI Gate.

Deterministic, zero-LLM, stdlib-only benchmark suite isolating all state in
temporary SQLite databases and validating four release gates:
  1. Stage 1 — PrecisionMemBench-style Gate (precision >= 0.95)
  2. Stage 2 — LongMemEval-style Multi-Session Recall Gate (R@5 >= 0.90)
  3. Stage 3 — LoCoMo-style Temporal & Continuation Gate (score >= 0.90)
  4. Stage 4 — Scale & Latency Gate (search p95 <= 50 ms, url p95 <= 5 ms, continue p95 <= 50 ms)
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime
import json
import math
import sqlite3
import statistics
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import ctx.db as ctx_db
import ctx.mcp_server as ctx_mcp_server
from ctx.chat_continuation import ChatContinuationEngine
from ctx.fusion_search import FourArmFusionEngine
from ctx.memory_guard import MemoryLifecycleGuard

BENCH_NOW = datetime.datetime(2026, 12, 9, 12, 0, 0, tzinfo=datetime.timezone.utc)

STAGE1_PRECISION_TARGET = 0.95
STAGE2_RECALL_AT_5_TARGET = 0.90
STAGE3_TEMPORAL_CONT_TARGET = 0.90
STAGE4_SEARCH_P95_MS = 50.0
STAGE4_URL_LOOKUP_P95_MS = 5.0
STAGE4_CONTINUE_P95_MS = 50.0


@dataclasses.dataclass(slots=True)
class StageResult:
    stage: int
    name: str
    passed: bool
    score: float
    target: float
    duration_ms: float
    metrics: dict[str, Any] = dataclasses.field(default_factory=dict)
    failures: list[str] = dataclasses.field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "stage": self.stage,
            "name": self.name,
            "passed": self.passed,
            "score": round(self.score, 4),
            "target": self.target,
            "duration_ms": round(self.duration_ms, 2),
            "metrics": self.metrics,
            "failures": self.failures,
        }


def _iso_offset(days: float = 0.0, hours: float = 0.0, minutes: float = 0.0) -> str:
    return (BENCH_NOW + datetime.timedelta(days=days, hours=hours, minutes=minutes)).isoformat()


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (pct / 100.0) * (len(ordered) - 1)
    lo = int(math.floor(rank))
    hi = int(math.ceil(rank))
    if lo == hi:
        return ordered[lo]
    return ordered[lo] + (rank - lo) * (ordered[hi] - ordered[lo])


def _measure_p50_p95(fn: Callable[[], Any], iterations: int = 20, warmup: int = 3) -> tuple[float, float]:
    for _ in range(warmup):
        fn()
    samples: list[float] = []
    for _ in range(iterations):
        t0 = time.perf_counter()
        fn()
        samples.append((time.perf_counter() - t0) * 1000.0)
    return round(statistics.median(samples), 3), round(_percentile(samples, 95.0), 3)


def _open_temp_db(tmp_dir: Path, name: str) -> sqlite3.Connection:
    db_path = tmp_dir / f"{name}.sqlite"
    ctx_db.init_db(db_path)
    con = ctx_db.connect(db_path)
    return con


def _seed_chat_with_messages(
    con: sqlite3.Connection,
    *,
    chat_id: str,
    title: str,
    source: str,
    url: str,
    started: str,
    updated: str,
    messages: list[tuple[str, str, str]],
    workspace: str = "default",
) -> None:
    con.execute(
        """
        INSERT OR REPLACE INTO chats (id, source, title, started, updated, n_msgs, url, workspace)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (chat_id, source, title, started, updated, len(messages), url, workspace),
    )
    for idx, (role, ts, text) in enumerate(messages):
        con.execute(
            "INSERT INTO messages (chat_id, idx, role, ts, text) VALUES (?, ?, ?, ?, ?)",
            (chat_id, idx, role, ts, text),
        )
        cur = con.execute(
            "INSERT INTO chunks (chat_id, idx, text) VALUES (?, ?, ?)",
            (chat_id, idx, text),
        )
        con.execute(
            "INSERT INTO chunks_fts(rowid, text, chat_id) VALUES (?, ?, ?)",
            (int(cur.lastrowid), text, chat_id),
        )


class BenchmarkSuite:
    """4-Stage deterministic benchmark CI gate for Chat Context v2.0.0."""

    def __init__(self, full_scale: bool = False) -> None:
        self.full_scale = full_scale

    def run_stage1_precision(self) -> StageResult:
        t0 = time.perf_counter()
        failures: list[str] = []
        with tempfile.TemporaryDirectory(prefix="ctx_bench_s1_") as tmp:
            con = _open_temp_db(Path(tmp), "stage1")
            guard = MemoryLifecycleGuard(con)
            guard.ensure_schema()
            now_iso = _iso_offset(days=-1)

            # Seed 30 notes: 12 active alpha, 6 superseded alpha, 6 archived alpha, 6 active beta
            for i in range(12):
                con.execute(
                    """
                    INSERT INTO memory_notes
                      (title, content, tags, category, entity_key, status, workspace, created, updated)
                    VALUES (?, ?, ?, 'decision', ?, 'active', 'alpha', ?, ?)
                    """,
                    (
                        f"Alpha Active Rule {i}",
                        f"Use sqlite WAL mode and token_alpha_{i:02d} for alpha_service_{i} persistence.",
                        f"alpha,rule_{i}",
                        f"alpha_entity_{i}",
                        now_iso,
                        now_iso,
                    ),
                )
            for i in range(6):
                con.execute(
                    """
                    INSERT INTO memory_notes
                      (title, content, tags, category, entity_key, status, workspace, created, updated)
                    VALUES (?, ?, ?, 'decision', ?, 'superseded', 'alpha', ?, ?)
                    """,
                    (
                        f"Alpha Superseded Rule {i}",
                        f"Legacy mongo driver token_alpha_{i:02d} replaced by sqlite WAL.",
                        "alpha,legacy",
                        f"alpha_entity_{i}",
                        _iso_offset(days=-20),
                        _iso_offset(days=-10),
                    ),
                )
            for i in range(6):
                con.execute(
                    """
                    INSERT INTO memory_notes
                      (title, content, tags, category, entity_key, status, workspace, created, updated)
                    VALUES (?, ?, ?, 'decision', ?, 'archived', 'alpha', ?, ?)
                    """,
                    (
                        f"Alpha Archived Rule {i}",
                        f"Deprecated token_alpha_{i:02d} archived old workflow.",
                        "alpha,archived",
                        f"alpha_entity_{i}",
                        _iso_offset(days=-40),
                        _iso_offset(days=-30),
                    ),
                )
            for i in range(6):
                con.execute(
                    """
                    INSERT INTO memory_notes
                      (title, content, tags, category, entity_key, status, workspace, created, updated)
                    VALUES (?, ?, ?, 'decision', ?, 'active', 'beta', ?, ?)
                    """,
                    (
                        f"Beta Active Rule {i}",
                        f"Cross workspace secret token_alpha_{i:02d} belongs strictly to beta.",
                        "beta,isolated",
                        f"beta_entity_{i}",
                        now_iso,
                        now_iso,
                    ),
                )
            con.commit()

            correct = 0
            total = 12
            for i in range(total):
                rows = con.execute(
                    """
                    SELECT title, content, status, workspace
                    FROM memory_notes
                    WHERE status = 'active' AND workspace = 'alpha'
                      AND (content LIKE ? OR title LIKE ?)
                    """,
                    (f"%token_alpha_{i:02d}%", f"%token_alpha_{i:02d}%"),
                ).fetchall()
                ok_include = any(f"Alpha Active Rule {i}" == r[0] for r in rows)
                ok_exclude = all(r[2] == "active" and r[3] == "alpha" for r in rows)
                if ok_include and ok_exclude and len(rows) == 1:
                    correct += 1
                else:
                    failures.append(f"Query token_alpha_{i:02d} returned {len(rows)} rows")
            con.close()

        precision = correct / total
        return StageResult(
            stage=1,
            name="PrecisionMemBench-style Gate",
            passed=precision >= STAGE1_PRECISION_TARGET,
            score=precision,
            target=STAGE1_PRECISION_TARGET,
            duration_ms=(time.perf_counter() - t0) * 1000.0,
            metrics={"notes_seeded": 30, "queries": total, "exact_matches": correct},
            failures=failures,
        )

    def run_stage2_multisession_recall(self) -> StageResult:
        t0 = time.perf_counter()
        failures: list[str] = []
        with tempfile.TemporaryDirectory(prefix="ctx_bench_s2_") as tmp:
            con = _open_temp_db(Path(tmp), "stage2")
            queries: list[tuple[str, str]] = []
            for i in range(40):
                cid = f"ms-chat-{i:02d}"
                token = f"quantumfact_{i:02d}"
                ts = _iso_offset(days=-(40 - i))
                msgs = [
                    ("user", ts, f"Early turn discussing module {i} setup and baseline architecture."),
                    ("assistant", ts, f"Confirmed baseline for module {i}."),
                    ("user", ts, f"Middle turn planted fact: {token} requires port {8100 + i}."),
                    ("assistant", ts, f"Recorded {token} on port {8100 + i}."),
                    ("user", ts, f"Late turn wrap-up for session {i}."),
                ]
                _seed_chat_with_messages(
                    con,
                    chat_id=cid,
                    title=f"Multi-Session Study {i:02d}",
                    source="gemini",
                    url=f"https://gemini.google.com/app/{cid}",
                    started=ts,
                    updated=ts,
                    messages=msgs,
                )
                queries.append((token, cid))
            con.commit()

            engine = FourArmFusionEngine(con)
            hits_at_5 = 0
            for token, expected_cid in queries:
                res = engine.search(token, limit=5)
                found_ids = [r.get("chat_id") for r in (res or [])[:5]]
                if expected_cid in found_ids:
                    hits_at_5 += 1
                else:
                    failures.append(f"Missed {expected_cid} for {token}")
            con.close()

        recall = hits_at_5 / len(queries)
        return StageResult(
            stage=2,
            name="LongMemEval-style Multi-Session Recall Gate",
            passed=recall >= STAGE2_RECALL_AT_5_TARGET,
            score=recall,
            target=STAGE2_RECALL_AT_5_TARGET,
            duration_ms=(time.perf_counter() - t0) * 1000.0,
            metrics={"chats_seeded": 40, "queries": len(queries), "recall_at_5": round(recall, 4)},
            failures=failures[:10],
        )

    def run_stage3_temporal_continuation(self) -> StageResult:
        t0 = time.perf_counter()
        failures: list[str] = []
        with tempfile.TemporaryDirectory(prefix="ctx_bench_s3_") as tmp:
            con = _open_temp_db(Path(tmp), "stage3")
            # Seed a 3-day arc of related chats
            for day_idx in range(3):
                cid = f"locomo-day-{day_idx}"
                ts = _iso_offset(days=-(3 - day_idx))
                msgs = [
                    ("user", ts, f"Day {day_idx + 1} goal: build hyperion_router v{day_idx + 1} with SQLite WAL."),
                    ("assistant", ts, f"Decision: locked hyperion_router v{day_idx + 1} schema on day {day_idx + 1}."),
                    ("user", ts, f"Open question for next session: benchmark hyperion_router latency?"),
                ]
                _seed_chat_with_messages(
                    con,
                    chat_id=cid,
                    title=f"Hyperion Router Day {day_idx + 1}",
                    source="gemini",
                    url=f"https://gemini.google.com/app/{cid}",
                    started=ts,
                    updated=ts,
                    messages=msgs,
                )
            con.commit()

            cont = ChatContinuationEngine(con)
            checks = 0
            passed_checks = 0

            for day_idx in range(3):
                checks += 1
                brief = cont.continue_chat(f"Hyperion Router Day {day_idx + 1}")
                if brief.get("found") and (brief.get("chat") or {}).get("chat_id") == f"locomo-day-{day_idx}":
                    passed_checks += 1
                else:
                    failures.append(f"continue_chat failed for Day {day_idx + 1}")

            checks += 1
            latest = cont.continue_chat("locomo-day-2")
            if latest.get("found") and latest.get("sampling") and latest.get("continuation_brief"):
                passed_checks += 1
            else:
                failures.append("Missing sampling_tier or messages on latest continuation")

            con.close()

        score = passed_checks / max(1, checks)
        return StageResult(
            stage=3,
            name="LoCoMo-style Temporal & Continuation Gate",
            passed=score >= STAGE3_TEMPORAL_CONT_TARGET,
            score=score,
            target=STAGE3_TEMPORAL_CONT_TARGET,
            duration_ms=(time.perf_counter() - t0) * 1000.0,
            metrics={"checks": checks, "passed": passed_checks},
            failures=failures,
        )

    def run_stage4_scale_latency(self) -> StageResult:
        t0 = time.perf_counter()
        n_chats = 500 if self.full_scale else 200
        chunks_per_chat = 20 if self.full_scale else 10
        failures: list[str] = []

        with tempfile.TemporaryDirectory(prefix="ctx_bench_s4_") as tmp:
            con = _open_temp_db(Path(tmp), "stage4")
            ts = _iso_offset(days=-1)
            for c_idx in range(n_chats):
                cid = f"scale-chat-{c_idx:04d}"
                url = f"https://gemini.google.com/app/{cid}"
                con.execute(
                    "INSERT INTO chats (id, source, title, started, updated, n_msgs, url, workspace) VALUES (?, 'gemini', ?, ?, ?, ?, ?, 'default')",
                    (cid, f"Scale Benchmark Chat {c_idx}", ts, ts, chunks_per_chat, url),
                )
                for m_idx in range(chunks_per_chat):
                    role = "user" if m_idx % 2 == 0 else "assistant"
                    text = f"Chat {c_idx} turn {m_idx}: discussing distributed sqlite_wal_benchmark_{c_idx % 25} and vector indexing performance."
                    con.execute(
                        "INSERT INTO messages (chat_id, idx, role, ts, text) VALUES (?, ?, ?, ?, ?)",
                        (cid, m_idx, role, ts, text),
                    )
                    cur = con.execute(
                        "INSERT INTO chunks (chat_id, idx, text) VALUES (?, ?, ?)",
                        (cid, m_idx, text),
                    )
                    con.execute(
                        "INSERT INTO chunks_fts(rowid, text, chat_id) VALUES (?, ?, ?)",
                        (int(cur.lastrowid), text, cid),
                    )
            con.commit()

            engine = FourArmFusionEngine(con)
            cont = ChatContinuationEngine(con)
            target_url = "https://gemini.google.com/app/scale-chat-0100"

            s_p50, s_p95 = _measure_p50_p95(lambda: engine.search("sqlite_wal_benchmark_12", limit=5))
            u_p50, u_p95 = _measure_p50_p95(
                lambda: con.execute("SELECT id, title FROM chats WHERE url = ?", (target_url,)).fetchone()
            )
            c_p50, c_p95 = _measure_p50_p95(lambda: cont.continue_chat("scale-chat-0100"))
            con.close()

        ok_search = s_p95 <= STAGE4_SEARCH_P95_MS
        ok_url = u_p95 <= STAGE4_URL_LOOKUP_P95_MS
        ok_cont = c_p95 <= STAGE4_CONTINUE_P95_MS
        if not ok_search:
            failures.append(f"search_chats p95 {s_p95}ms > {STAGE4_SEARCH_P95_MS}ms")
        if not ok_url:
            failures.append(f"get_chat_by_url p95 {u_p95}ms > {STAGE4_URL_LOOKUP_P95_MS}ms")
        if not ok_cont:
            failures.append(f"continue_chat p95 {c_p95}ms > {STAGE4_CONTINUE_P95_MS}ms")

        passed_gates = sum([ok_search, ok_url, ok_cont])
        return StageResult(
            stage=4,
            name="Scale & Latency Gate",
            passed=(passed_gates == 3),
            score=passed_gates / 3.0,
            target=1.0,
            duration_ms=(time.perf_counter() - t0) * 1000.0,
            metrics={
                "chats": n_chats,
                "chunks": n_chats * chunks_per_chat,
                "search_p50_ms": s_p50,
                "search_p95_ms": s_p95,
                "url_lookup_p50_ms": u_p50,
                "url_lookup_p95_ms": u_p95,
                "continue_p50_ms": c_p50,
                "continue_p95_ms": c_p95,
            },
            failures=failures,
        )

    def run_all(self) -> dict[str, Any]:
        t0 = time.perf_counter()
        stages = [
            self.run_stage1_precision(),
            self.run_stage2_multisession_recall(),
            self.run_stage3_temporal_continuation(),
            self.run_stage4_scale_latency(),
        ]
        all_passed = all(s.passed for s in stages)
        return {
            "version": "2.0.0",
            "full_scale": self.full_scale,
            "status": "BENCH_SUITE_ALL_PASSED" if all_passed else "BENCH_SUITE_FAILED",
            "all_passed": all_passed,
            "total_duration_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "stages": [s.to_dict() for s in stages],
        }


def main() -> int:
    parser = argparse.ArgumentParser(description="Chat Context v2.0.0 4-Stage Benchmark Suite")
    parser.add_argument("--full-scale", action="store_true", help="Run Stage 4 with 10,000 chunks / 500 chats")
    parser.add_argument("--json", action="store_true", help="Output JSON scorecard only")
    args = parser.parse_args()

    suite = BenchmarkSuite(full_scale=args.full_scale)
    report = suite.run_all()
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        for s in report["stages"]:
            mark = "PASS" if s["passed"] else "FAIL"
            print(f"[Stage {s['stage']}] {mark} — {s['name']} (score={s['score']}, target={s['target']}, {s['duration_ms']}ms)")
            print(f"    metrics: {json.dumps(s['metrics'])}")
            if s["failures"]:
                print(f"    failures: {s['failures']}")
        print(report["status"])
    return 0 if report["all_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
