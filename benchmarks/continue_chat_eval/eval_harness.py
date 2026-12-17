#!/usr/bin/env python3
"""Frozen deterministic evaluator for the 10-agent continue_chat Parable Dialectical Cookoff.

Usage:
    python3 benchmarks/continue_chat_eval/eval_harness.py baseline
    python3 benchmarks/continue_chat_eval/eval_harness.py /path/to/candidate.py
"""
from __future__ import annotations

import importlib.util
import json
import re
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any, Callable

ROOT = Path("/tmp/cc_v263")
sys.path.insert(0, str(ROOT))

from ctx import db as ctx_db  # noqa: E402

EVAL_DIR = ROOT / "benchmarks" / "continue_chat_eval"
DB_PATH = EVAL_DIR / "eval_corpus.db"

_PROFANITY_RE = re.compile(r"\b(?:fuck(?:ing|ed|in)?|unfuck|shit|ffs)\b", re.IGNORECASE)
_CHROME_RE = re.compile(r"Google Account:|hungh0\s+Pro|^New chat$", re.IGNORECASE | re.MULTILINE)
_STALE_FIN_LOOP_PATTERNS = (
    "buying up houses",
    "1% of us housing",
    "450–500 billion",
    "450-500 billion",
    "was not caused by someone dumping",
    "can a foreign power",
    "impractical, concentrated dumping",
)


def _load_continue_fn(spec_arg: str) -> Callable[..., dict[str, Any]]:
    if spec_arg == "baseline":
        from ctx import chat_continuation
        return lambda con, cid, **kw: chat_continuation.ChatContinuationEngine(con).continue_chat(cid, **kw)
    mod_path = Path(spec_arg).resolve()
    spec = importlib.util.spec_from_file_location(mod_path.stem, mod_path)
    assert spec and spec.loader, f"Cannot load {mod_path}"
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_path.stem] = mod
    spec.loader.exec_module(mod)
    if hasattr(mod, "continue_chat"):
        return mod.continue_chat
    if hasattr(mod, "ChatContinuationEngine"):
        return lambda con, cid, **kw: mod.ChatContinuationEngine(con).continue_chat(cid, **kw)
    raise AssertionError(f"{mod_path} must export continue_chat(con, ...) or ChatContinuationEngine")


def _norm_line(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def evaluate_candidate(spec_arg: str, dump_fin_brief: bool = False) -> dict[str, Any]:
    fn = _load_continue_fn(spec_arg)
    con = ctx_db.connect(DB_PATH)
    try:
        targets = [
            "gemini-23053f82cef7571c",  # Comparing Financial Crises
            "gemini-1bf1ea2734f05265",  # RBA Interest Rates
            "gemini-f8a37f25169ab3b1",  # Peek Explorer Bug Resolution
            "gemini-6708f77b424ca605",  # AI Context Window Architecture
        ]
        results: dict[str, dict[str, Any]] = {}
        t0 = time.perf_counter()
        for cid in targets:
            results[cid] = fn(con, cid, include_related_sessions=True, related_limit=4, token_budget=3500)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0 / len(targets)
    finally:
        con.close()

    violations: list[str] = []

    fin = results["gemini-23053f82cef7571c"]
    rba = results["gemini-1bf1ea2734f05265"]
    peek = results["gemini-f8a37f25169ab3b1"]
    arch = results["gemini-6708f77b424ca605"]

    # 1. Cross-Session Reflection Precision & Hygiene (25 pts)
    refl_score = 0.0
    fin_rel = fin.get("cross_session_reflection", {}).get("related_sessions", [])
    fin_rel_ids = [r.get("chat_id") for r in fin_rel]
    if "gemini-1bf1ea2734f05265" in fin_rel_ids:
        refl_score += 7.0
    else:
        violations.append("MISSED_TRUE_RELATED: RBA Interest Rates missing from Comparing Financial Crises reflection")

    if "gemini-f8a37f25169ab3b1" not in fin_rel_ids:
        refl_score += 5.0
    else:
        violations.append("IS_NOT_GENERIC_ENTITY_LEAK: Peek Explorer linked to Financial Crises via index.html")

    if "gemini-4180f71d8fc275e0" not in fin_rel_ids:
        refl_score += 4.0
    else:
        violations.append("IS_NOT_COARSE_TOPIC_BLEED: Warrumbungle Council Grants linked to Financial Crises")

    if "chatgpt-6b13ff99-3b68-83ec-ae67-f451053045aa" not in fin_rel_ids:
        refl_score += 2.0

    # Check Peek Explorer doesn't pull Financial Crises or AI Context Window via index.html
    peek_rel_ids = [r.get("chat_id") for r in peek.get("cross_session_reflection", {}).get("related_sessions", [])]
    if "gemini-23053f82cef7571c" not in peek_rel_ids and "gemini-6708f77b424ca605" not in peek_rel_ids:
        refl_score += 4.0
    else:
        violations.append("IS_NOT_GENERIC_ENTITY_LEAK: Peek Explorer linked to unrelated chats via index.html")

    # Check zero duplicate takeaways / conflicts and zero profanity across all reflections
    dup_refl = False
    profane_refl = False
    for r_out in results.values():
        for rel in r_out.get("cross_session_reflection", {}).get("related_sessions", []):
            seen_t: set[str] = set()
            for item in list(rel.get("key_takeaways") or []) + list(rel.get("potential_updates_or_conflicts") or []):
                if _PROFANITY_RE.search(item or ""):
                    profane_refl = True
                nk = _norm_line(item)[:80]
                if nk and nk in seen_t:
                    dup_refl = True
                if nk:
                    seen_t.add(nk)
    if not dup_refl:
        refl_score += 1.5
    else:
        violations.append("IS_NOT_DUPLICATE_REFLECTION: Duplicate takeaway/conflict line in cross-session reflection")
    if not profane_refl:
        refl_score += 1.5
    else:
        violations.append("IS_NOT_PROFANITY_TAKEAWAY: Frustrated profanity rant leaked into reflection takeaways")

    # 2. Open Loops & Current State Quality (25 pts)
    loops_score = 0.0
    fin_loops = fin.get("open_loops") or []
    fin_loops_blob = " ".join(fin_loops).lower()
    stale_hits = [p for p in _STALE_FIN_LOOP_PATTERNS if p in fin_loops_blob]
    if not stale_hits:
        loops_score += 11.0
    else:
        violations.append(f"IS_NOT_STALE_OPEN_LOOPS: Financial Crises leaked Turn 2-3 facts into Open Loops ({len(stale_hits)} hits)")

    # Financial Crises ended with Turn 14 resolving SyntaxError — should have <= 2 loops and none from Turn 2-3
    if len(fin_loops) <= 2 and not stale_hits:
        loops_score += 4.0

    # Peek Explorer genuinely ended with pending hoverStartTimeSec reset / PeekIconEngine.js patch
    peek_loops_blob = " ".join(peek.get("open_loops") or []).lower()
    if any(k in peek_loops_blob for k in ("hoverstarttimesec", "peekiconengine", "hover", "unit test")):
        loops_score += 5.0
    else:
        violations.append("MISSED_LIVE_LOOP: Peek Explorer missed pending hoverStartTimeSec / PeekIconEngine open loop")

    # AI Context Window ended with torch / local GPU run not yet executed
    arch_loops_blob = " ".join(arch.get("open_loops") or []).lower()
    if any(k in arch_loops_blob for k in ("torch", "local", "gpu", "unified_7x7x7")):
        loops_score += 5.0
    else:
        violations.append("MISSED_LIVE_LOOP: AI Context Window missed local GPU / torch execution pending state")

    # 3. Locked Decisions & Requirements Fidelity (20 pts)
    dec_score = 0.0
    fin_dec = fin.get("locked_decisions") or []
    fin_dec_blob = " ".join(fin_dec).lower()
    fin_req_hits = sum(
        1
        for kw in ("4-stage", "one screen", "slider", "causer", "effector", "4.85%", "abs", "diplomatic", "causal flow")
        if kw in fin_dec_blob
    )
    if fin_req_hits >= 3:
        dec_score += 8.0
    elif fin_req_hits >= 2:
        dec_score += 5.0
    elif fin_req_hits >= 1:
        dec_score += 2.5
    else:
        violations.append("WEAK_DECISIONS: Financial Crises missed simulator design requirements")

    # Peek Explorer decisions: no competitor names / Function-Key Action Bar / single RAF loop
    peek_dec_blob = " ".join(peek.get("locked_decisions") or []).lower()
    if any(k in peek_dec_blob for k in ("competitor", "function-key", "raf", "memorybudget", "prompt")):
        dec_score += 6.0

    # AI Context Window decisions: frozen base weights / per-head isolation / DNA diffs
    arch_dec_blob = " ".join(arch.get("locked_decisions") or []).lower()
    if any(k in arch_dec_blob for k in ("frozen", "isolation", "orthogonal", "rigidity", "7x7x7", "dna")):
        dec_score += 6.0

    # 4. Canvas & Artifact Linkage (10 pts)
    canvas_score = 0.0
    fin_cvs = " ".join(str(c.get("title") or c) for c in (fin.get("linked_canvases") or [])).lower()
    peek_cvs = " ".join(str(c.get("title") or c) for c in (peek.get("linked_canvases") or [])).lower()
    arch_cvs = " ".join(str(c.get("title") or c) for c in (arch.get("linked_canvases") or [])).lower()
    if "australian housing causal flow" in fin_cvs:
        canvas_score += 4.0
    if "peek explorer" in peek_cvs:
        canvas_score += 3.0
    if "unified 7x7x7 dna transformer" in arch_cvs or "dna" in arch_cvs:
        canvas_score += 3.0

    # 5. Brief Readability, Hygiene & Deduplication (10 pts)
    hygiene_score = 10.0
    for cid, r_out in results.items():
        brief = r_out.get("continuation_brief") or ""
        if re.search(r"^\s*-\s*$", brief, re.MULTILINE):
            hygiene_score -= 3.0
            violations.append(f"IS_NOT_EMPTY_BULLET: Stray empty bullet in {cid}")
        if _CHROME_RE.search(brief):
            hygiene_score -= 3.0
            violations.append(f"IS_NOT_UI_CHROME: UI chrome leaked into brief for {cid}")
        if r_out.get("estimated_tokens", 0) > 3650:
            hygiene_score -= 2.0
            violations.append(f"TOKEN_BUDGET_OVERFLOW: {cid} exceeded budget ({r_out.get('estimated_tokens')})")
    # Check original_goal of AI Context Window isn't UI chrome
    if _CHROME_RE.search(arch.get("original_goal") or ""):
        hygiene_score -= 3.0
        violations.append("IS_NOT_CHROME_GOAL: AI Context Window original_goal is raw Gemini sidebar chrome")
    hygiene_score = max(0.0, hygiene_score)

    # 6. Speed (10 pts)
    if elapsed_ms <= 25.0:
        speed_score = 10.0
    elif elapsed_ms <= 50.0:
        speed_score = 8.0
    elif elapsed_ms <= 100.0:
        speed_score = 5.0
    else:
        speed_score = 2.0

    total = round(refl_score + loops_score + dec_score + canvas_score + hygiene_score + speed_score, 2)
    out = {
        "candidate": spec_arg,
        "total_score": total,
        "breakdown": {
            "reflection_precision_25": round(refl_score, 2),
            "open_loops_state_25": round(loops_score, 2),
            "locked_decisions_20": round(dec_score, 2),
            "canvas_linkage_10": round(canvas_score, 2),
            "hygiene_readability_10": round(hygiene_score, 2),
            "speed_10": round(speed_score, 2),
        },
        "avg_latency_ms": round(elapsed_ms, 2),
        "is_not_violations_count": len(violations),
        "is_not_violations": violations,
    }
    if dump_fin_brief:
        out["fin_brief"] = fin.get("continuation_brief", "")
        out["fin_summary"] = {
            "locked_decisions": fin.get("locked_decisions"),
            "open_loops": fin.get("open_loops"),
            "linked_canvases": fin.get("linked_canvases"),
            "related_sessions": [
                {
                    "title": r.get("title"),
                    "reason": r.get("relation_reason"),
                    "takeaways": r.get("key_takeaways"),
                    "conflicts": r.get("potential_updates_or_conflicts"),
                }
                for r in fin_rel
            ],
        }
    return out


if __name__ == "__main__":
    arg = sys.argv[1] if len(sys.argv) > 1 else "baseline"
    dump = "--dump" in sys.argv
    res = evaluate_candidate(arg, dump_fin_brief=dump)
    print(json.dumps(res, indent=2, ensure_ascii=False))
