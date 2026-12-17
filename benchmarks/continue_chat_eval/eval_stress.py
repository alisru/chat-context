#!/usr/bin/env python3
"""
Phase 2 Hard Discriminating Stress Suite for `continue_chat` Cookoff.

Runs the frozen 100-pt base benchmark PLUS a 50-pt Hard Stress Bucket (150 pts total)
designed to break the 100/100 ceiling tie from Phase 1 on real-world edge cases:
  S1 (10 pts): Snake_case / code identifier preservation (no underscore mangling)
  S2 (10 pts): Long-horizon explicit TODO survival across 12-turn tangent
  S3 (10 pts): Dynamic corpus-DF hub-entity immunity (non-stoplisted `shared_helper_xyz.py`)
  S4 (10 pts): Reflection & clause prose polish (no `[Chat Context Reference:]` leak, no unmatched `)`, no profanity)
  S5 (10 pts): `"current"` alias path parity + steep `< 10 ms` latency curve
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import time

REPO_ROOT = "/tmp/cc_v263"
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from benchmarks.continue_chat_eval import eval_harness as base_eval


def _load_fn(spec: str):
    return base_eval._load_continue_fn(spec)


def _build_stress_db(tmp_dir: str) -> str:
    dst = os.path.join(tmp_dir, "stress_corpus.db")
    shutil.copy2(base_eval.DB_PATH, dst)
    con = sqlite3.connect(dst)
    con.row_factory = sqlite3.Row

    # S2: Add a 12-turn chat with an explicit Turn 3 TODO followed by an unrelated resolved CSS tangent
    chat_s2 = "gemini-stress-long-todo"
    con.execute(
        "INSERT OR REPLACE INTO chats (id, source, title, url, started, updated, topic_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (chat_s2, "gemini", "Dashboard Auth & Layout Sprint", "https://gemini.google.com/app/stress-todo",
         "2026-12-11T09:00:00Z", "2026-12-11T10:30:00Z", 1),
    )
    s2_msgs = [
        ("user", "New chat\nLibrary\nGoogle Account: hungh0 (test@example.com)\nhungh0\nPro\nLet's finish the auth migration and clean up the sidebar layout."),
        ("assistant", "Sounds good. Let's list the auth migration tasks first before touching the CSS."),
        ("user", "First, lock in our session token TTL at 24 hours with HttpOnly cookies. Also TODO: migrate OAuth callback URL to production domain before launch — don't let me forget that."),
        ("assistant", "Locked: 24-hour HttpOnly session tokens. Noted your pending TODO to migrate the OAuth callback URL to the production domain before launch."),
        ("user", "Now let's fix the sidebar padding on mobile screens."),
        ("assistant", "I updated `.sidebar-nav` to use `padding: 12px 16px` under `@media (max-width: 768px)`."),
        ("user", "The collapse button still overlaps the header title at 640px."),
        ("assistant", "Added `flex-shrink: 0` and `gap: 8px` to `.sidebar-header` so the collapse button never overlaps the title."),
        ("user", "Looks better, can we also make the dark mode border slightly subtler?"),
        ("assistant", "Changed `--border-subtle` to `rgba(255,255,255,0.08)` in dark mode."),
        ("user", "Nice, that fixed the sidebar layout completely."),
        ("assistant", "Confirmed — the sidebar padding, 640px collapse button overlap, and dark mode border are all resolved and tested."),
    ]
    for i, (role, txt) in enumerate(s2_msgs):
        con.execute(
            "INSERT INTO messages (chat_id, idx, role, text, ts) VALUES (?, ?, ?, ?, ?)",
            (chat_s2, i, role, txt, f"2026-12-11T09:{i*5:02d}:00Z"),
        )

    # S3: Inject a non-stoplisted ubiquitous hub KG entity `shared_helper_xyz.py` across 5 chats
    cur = con.execute("SELECT COALESCE(MAX(id), 0) FROM kg_nodes")
    next_node_id = cur.fetchone()[0] + 1
    con.execute(
        "INSERT INTO kg_nodes (id, node_type, ref_id, label, created_at) VALUES (?, ?, ?, ?, '2026-12-11T00:00:00Z')",
        (next_node_id, "file", "shared_helper_xyz.py", "shared_helper_xyz.py"),
    )
    hub_chats = [
        "gemini-23053f82cef7571c",  # Comparing Financial Crises
        "gemini-f8a37f25169ab3b1",  # Peek Explorer Bug Resolution
        "gemini-4180f71d8fc275e0",  # Warrumbungle Council Grants
        "chatgpt-6b13ff99-3b68-83ec-ae67-f451053045aa",  # Radical Reciprocity Debate
        "gemini-6708f77b424ca605",  # AI Context Window Architecture
    ]
    for j, cid in enumerate(hub_chats):
        con.execute(
            "INSERT INTO kg_edges (src_id, dst_id, rel_type, valid_from, provenance_chat_id, created_at) VALUES (?, ?, ?, ?, ?, '2026-12-11T00:00:00Z')",
            (next_node_id, next_node_id, "mentions", f"2026-12-11T00:0{j}:00Z", cid),
        )

    con.commit()
    con.close()
    return dst


def evaluate_stress(spec: str) -> dict:
    base_res = base_eval.evaluate_candidate(spec)
    fn = _load_fn(spec)

    tmp_dir = tempfile.mkdtemp(prefix="cc_stress_")
    try:
        db_path = _build_stress_db(tmp_dir)
        con = sqlite3.connect(db_path)
        con.row_factory = sqlite3.Row

        s_scores = {
            "S1_identifier_preservation_10": 0.0,
            "S2_long_horizon_todo_10": 0.0,
            "S3_dynamic_hub_immunity_10": 0.0,
            "S4_prose_and_takeaway_polish_10": 0.0,
            "S5_alias_parity_and_speed_10": 0.0,
        }
        notes = []

        # Run on AI Context Window Architecture (for S1 & S4)
        res_ai = fn(con, "AI Context Window Architecture")
        ai_blob = "\n".join(res_ai.get("open_loops", []) + res_ai.get("locked_decisions", [])) + "\n" + res_ai.get("continuation_brief", "")
        has_snake = ("unified_7x7x7_dna_transformer.py" in ai_blob) or ("micro_tree_ai.py" in ai_blob)
        mangled = ("unified7x7x7dnatransformer.py" in ai_blob) or ("microtreeai.py" in ai_blob)
        if has_snake and not mangled:
            s_scores["S1_identifier_preservation_10"] = 10.0
        elif has_snake:
            s_scores["S1_identifier_preservation_10"] = 5.0
            notes.append("S1: snake_case preserved in some fields but mangled in others")
        else:
            notes.append("S1: snake_case identifiers mangled or missing")

        # S2: Long-horizon explicit TODO survival
        res_s2 = fn(con, "Dashboard Auth & Layout Sprint")
        s2_loops = " ".join(res_s2.get("open_loops", [])).lower()
        s2_goal = (res_s2.get("original_goal") or "")
        s2_pts = 0.0
        if "oauth" in s2_loops or "callback" in s2_loops:
            s2_pts += 7.0
        else:
            notes.append("S2: missed unresolved Turn 3 TODO (OAuth callback URL)")
        if "New chat" not in s2_goal and "Google Account" not in s2_goal:
            s2_pts += 3.0
        else:
            notes.append("S2: UI chrome leaked into Dashboard Auth original_goal")
        s_scores["S2_long_horizon_todo_10"] = s2_pts

        # S3: Dynamic hub entity immunity (Comparing Financial Crises must NOT link Peek Explorer or Warrumbungle via shared_helper_xyz.py)
        res_fc = fn(con, "Comparing Financial Crises")
        rel_titles = [r.get("title", "") for r in (res_fc.get("cross_session_reflection", {}).get("related_sessions", []) or res_fc.get("related_sessions", []))]
        s3_pts = 10.0
        for bad in ("Peek Explorer Bug Resolution", "Warrumbungle Council Grants", "Radical Reciprocity Debate", "AI Context Window Architecture"):
            if bad in rel_titles:
                s3_pts -= 4.0
                notes.append(f"S3: dynamic hub entity `shared_helper_xyz.py` leaked `{bad}`")
        if "RBA Interest Rates" not in rel_titles:
            s3_pts -= 4.0
            notes.append("S3: lost true sequel `RBA Interest Rates`")
        s_scores["S3_dynamic_hub_immunity_10"] = max(0.0, s3_pts)

        # S4: Reflection & clause prose polish
        s4_pts = 10.0
        all_takeaways = []
        for r in (res_fc.get("cross_session_reflection", {}).get("related_sessions", []) or res_fc.get("related_sessions", [])):
            all_takeaways.extend(r.get("key_takeaways", []))
            all_takeaways.extend(r.get("potential_updates_or_conflicts", []))
        if any("[Chat Context Reference:" in t for t in all_takeaways):
            s4_pts -= 4.0
            notes.append("S4: `[Chat Context Reference:...]` leaked into reflection takeaways")
        # Check unmatched parentheses in open_loops across FC + AI
        for line in (res_ai.get("open_loops", []) + res_fc.get("open_loops", [])):
            if line.count("(") != line.count(")"):
                s4_pts -= 3.0
                notes.append(f"S4: unmatched parenthesis in open loop: {line[:80]}")
                break
        # Check clean complete sentences (no mid-word or tiny <18 char fragments in locked_decisions)
        for line in res_fc.get("locked_decisions", []):
            if len(line.strip()) < 18:
                s4_pts -= 3.0
                notes.append(f"S4: tiny fragment in locked_decisions: {line}")
                break
        s_scores["S4_prose_and_takeaway_polish_10"] = max(0.0, s4_pts)

        # S5: "current" alias path parity + sub-10ms speed
        res_cur = fn(con, "current")
        s5_pts = 0.0
        cur_goal = res_cur.get("original_goal", "") or ""
        if cur_goal and "New chat" not in cur_goal and "Google Account" not in cur_goal:
            s5_pts += 5.0
        else:
            notes.append("S5: `current` alias path leaked UI chrome or empty goal")
        avg_ms = base_res["avg_latency_ms"]
        if avg_ms <= 8.0:
            s5_pts += 5.0
        elif avg_ms <= 12.0:
            s5_pts += 3.5
        elif avg_ms <= 16.0:
            s5_pts += 2.0
        elif avg_ms <= 22.0:
            s5_pts += 1.0
        s_scores["S5_alias_parity_and_speed_10"] = round(s5_pts, 2)

        con.close()
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

    stress_total = round(sum(s_scores.values()), 2)
    combined = round(base_res["total_score"] + stress_total, 2)
    return {
        "candidate": os.path.basename(spec),
        "base_100": base_res["total_score"],
        "stress_50": stress_total,
        "combined_150": combined,
        "avg_latency_ms": base_res["avg_latency_ms"],
        "is_not_violations": base_res["is_not_violations_count"],
        "stress_breakdown": s_scores,
        "stress_notes": notes,
    }


if __name__ == "__main__":
    targets = sys.argv[1:]
    if not targets:
        print("Usage: eval_stress.py <baseline|candidate.py> [...]")
        sys.exit(1)
    for t in targets:
        print(json.dumps(evaluate_stress(t), indent=2))
