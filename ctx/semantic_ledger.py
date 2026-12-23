"""Zero-LLM signed semantic dictionary and file/chat state summarizer.

Builds a weighted term-state ledger over any text file or transcript:
  term -> (weight, occ, +pos_mods, -neg_mods, net, last_sign, flips, refs)
Uses dot-safe clause scoping so modifiers bind to local terms without
cross-clause bleed.
"""
from __future__ import annotations

import math
import re
import time
from collections import Counter, defaultdict
from typing import Any

STOP: frozenset[str] = frozenset({
    "the", "and", "for", "that", "this", "with", "from", "have", "has", "had",
    "was", "were", "are", "been", "being", "will", "would", "could", "should",
    "can", "may", "might", "into", "onto", "upon", "over", "under", "about",
    "after", "before", "between", "through", "during", "also", "just", "only",
    "very", "more", "most", "some", "any", "all", "each", "both", "than",
    "then", "when", "where", "what", "which", "who", "how", "why", "its",
    "their", "your", "our", "you", "they", "them", "she", "her", "him", "his",
    "but", "not", "yes", "too", "yet", "now", "out", "off", "like", "here",
    "there", "still", "even", "much", "such", "own", "use", "using", "used",
    "make", "made", "get", "got", "run", "running", "let", "give", "need",
    "want", "know", "mean", "meant", "say", "said", "tell", "back", "same",
    "well", "good", "really", "actually", "literally", "thing", "things",
    "stuff", "file", "files", "line", "lines", "status", "touch", "stopped",
    "latest", "open", "plan", "corr", "until", "unless", "thats", "dont",
    "whats",
})

POS_MODS: dict[str, float] = {
    "add": 1.0, "added": 1.0, "enable": 1.0, "enabled": 1.0, "fix": 1.2,
    "fixed": 1.2, "patch": 1.2, "patched": 1.2, "keep": 1.0, "kept": 1.0,
    "keeping": 1.0, "working": 0.9, "pass": 1.0, "passed": 1.0, "passing": 1.0,
    "verify": 1.0, "verified": 1.2, "confirmed": 1.0, "complete": 1.0,
    "completed": 1.0, "ready": 1.0, "restore": 1.0, "restored": 1.0,
    "update": 0.8, "updated": 0.8, "upgrade": 1.0, "upgraded": 1.0,
    "wire": 0.8, "wired": 0.8, "replace": 0.8, "replaced": 0.8, "build": 0.8,
    "built": 0.8, "create": 0.8, "created": 0.8, "clean": 0.8, "cleared": 1.0,
    "resolved": 1.2, "synced": 0.9, "must": 1.0, "always": 1.0, "active": 1.0,
    "approved": 1.0, "valid": 1.0,
}

NEG_MODS: dict[str, float] = {
    "revert": -1.5, "reverted": -1.5, "remove": -1.2, "removed": -1.2,
    "disable": -1.5, "disabled": -1.5, "delete": -1.5, "deleted": -1.5,
    "drop": -1.0, "dropped": -1.0, "strip": -1.0, "stripped": -1.0,
    "stop": -1.2, "stopped": -1.2, "fail": -1.3, "failed": -1.3, "fails": -1.3,
    "crash": -1.3, "crashing": -1.3, "broken": -1.3, "bug": -1.0, "race": -1.0,
    "blocker": -1.3, "stale": -0.9, "missing": -1.0, "clipped": -0.9,
    "reject": -1.5, "rejected": -1.5, "avoid": -1.0, "never": -1.5,
    "dont": -1.3, "no": -0.7,
    "without": -0.8, "retired": -1.2, "inverted": -1.2, "drifted": -1.0,
}

NEG_PHRASES: list[tuple[re.Pattern[str], str, float]] = [
    (re.compile(r"\bdo\s+not\b|\bdon'?t\b", re.I), "do not", -1.5),
    (re.compile(r"\bdon'?t\s+touch\b|\bdo\s+not\s+touch\b", re.I), "don't touch", -1.8),
    (re.compile(r"\brolled\s+back\b", re.I), "rolled back", -1.5),
    (re.compile(r"\bnot\s+working\b", re.I), "not working", -1.3),
    (re.compile(r"\bno\s+longer\b", re.I), "no longer", -1.2),
]

SYM_RE = re.compile(r"[A-Za-z][A-Za-z0-9_./-]*(?:\.[A-Za-z0-9]+)*[A-Za-z0-9]")
_LINE_REF_RE = re.compile(r"^(?:-\s+)?(?:\[[A-Z]+\s+)?#?(\d+[UA]?)[\]:]?\s*(.*)$")
_BADGE_RE = re.compile(r"\[(?:STOPPED/DISABLED|LATEST|CORR|PLAN|OPEN\?|START\s+#?\d+[UA]?)\]\s*")
_DOT_PAIR_RE = re.compile(r"(?<=\w)\.(?=\w)")
_CLAUSE_SPLIT_RE = re.compile(r"\s+(?:and|but|while|whereas|after|without|goal\s+is)\s+|[.;!\n]+|,\s+")


def _split_segments(text: str) -> list[tuple[str, str, str]]:
    out: list[tuple[str, str, str]] = []
    for raw_ln in (text or "").splitlines():
        ln = raw_ln.strip()
        if not ln or ln.startswith("[RULES") or ln.startswith("[TIMELINE]"):
            continue
        m = _LINE_REF_RE.match(ln)
        if m and m.group(2):
            ref, body = f"#{m.group(1)}", m.group(2)
        else:
            ref, body = f"L{len(out) + 1}", ln
        body_clean = _BADGE_RE.sub("", body)
        out.append((ref, body_clean, ln))
    return out


def _split_clauses_dot_safe(text: str) -> list[str]:
    sentinel = "\x00DOT\x00"
    while sentinel in text:
        sentinel += "_"
    prot = _DOT_PAIR_RE.sub(sentinel, text)
    clauses = _CLAUSE_SPLIT_RE.split(prot)
    return [c.replace(sentinel, ".").strip() for c in clauses if c.strip()]


def _extract_terms(clause: str) -> list[tuple[str, str]]:
    terms: list[tuple[str, str]] = []
    for m in SYM_RE.findall(clause):
        t = m.strip(".,:;()[]\"'`")
        low = t.lower()
        if len(low) < 3 or low in STOP or low in POS_MODS or low in NEG_MODS:
            continue
        if re.match(r"^\d+$", low):
            continue
        if re.match(r"^#?\d+[ua]$", low) or "stopped/disabled" in low:
            continue
        terms.append((low, t))
    return terms


def _term_shape_boost(display_term: str) -> float:
    if "_" in display_term or "/" in display_term or "." in display_term:
        return 1.65
    if re.search(r"[a-z][A-Z]", display_term):
        return 1.45
    if re.search(r"\d", display_term):
        return 1.30
    if len(display_term) >= 2 and display_term.isupper():
        return 1.25
    return 1.0


def analyze_text(text: str, top_k: int = 10, summary_k: int = 5) -> dict[str, Any]:
    """Scores terms with IDF + shape weight and dot-safe signed modifier counts."""
    t0 = time.perf_counter()
    segs = _split_segments(text)
    n_segs = max(1, len(segs))

    df: Counter[str] = Counter()
    display_map: dict[str, str] = {}
    for _, body, _ in segs:
        seen: set[str] = set()
        for low, disp in _extract_terms(body):
            display_map.setdefault(low, disp)
            seen.add(low)
        for t in seen:
            df[t] += 1

    ledger: dict[str, dict[str, Any]] = defaultdict(lambda: {
        "occ": 0, "pos": 0.0, "neg": 0.0, "pos_hits": [], "neg_hits": [],
        "last_sign": 0, "flips": 0, "refs": [],
    })

    seg_scores: list[tuple[int, str, str, set[str], float]] = []
    for idx, (ref, body, raw_ln) in enumerate(segs):
        clauses = _split_clauses_dot_safe(body)
        seg_terms: set[str] = set()
        seg_mod_energy = 0.0
        for cl in clauses:
            words = re.findall(r"[a-z0-9_']+", cl.lower())
            p_hits = [w for w in words if w in POS_MODS]
            n_hits = [w for w in words if w in NEG_MODS]
            p_val = sum(POS_MODS[w] for w in p_hits)
            n_val = sum(NEG_MODS[w] for w in n_hits)
            for rx, lbl, wt in NEG_PHRASES:
                if rx.search(cl):
                    n_hits.append(lbl)
                    n_val += wt

            cl_terms = _extract_terms(cl)
            cl_sign = 0
            if p_val > 0 and n_val == 0:
                cl_sign = 1
            elif n_val < 0 and p_val == 0:
                cl_sign = -1
            elif p_val + n_val > 0.3:
                cl_sign = 1
            elif p_val + n_val < -0.3:
                cl_sign = -1

            seg_mod_energy += p_val + abs(n_val)
            for low, _ in cl_terms:
                ent = ledger[low]
                ent["occ"] += 1
                if ref not in ent["refs"]:
                    ent["refs"].append(ref)
                seg_terms.add(low)
                if p_val > 0:
                    ent["pos"] += p_val
                    for w in p_hits[:2]:
                        if w not in ent["pos_hits"]:
                            ent["pos_hits"].append(w)
                if n_val < 0:
                    ent["neg"] += n_val
                    for w in n_hits[:2]:
                        if w not in ent["neg_hits"]:
                            ent["neg_hits"].append(w)
                if cl_sign != 0:
                    if ent["last_sign"] != 0 and ent["last_sign"] != cl_sign:
                        ent["flips"] += 1
                    ent["last_sign"] = cl_sign

        seg_scores.append((idx, ref, raw_ln, seg_terms, seg_mod_energy))

    rows: list[dict[str, Any]] = []
    weights: dict[str, float] = {}
    for low, ent in ledger.items():
        disp = display_map.get(low, low)
        idf = math.log((n_segs + 1) / (df.get(low, 1) + 1)) + 1.0
        wt = idf * _term_shape_boost(disp)
        weights[low] = wt
        net = ent["pos"] + ent["neg"]
        heat = wt * (ent["occ"] * 0.8 + ent["pos"] + abs(ent["neg"]) + ent["flips"] * 2.0)
        if ent["flips"] > 0:
            state = "FLIPPED"
        elif ent["neg"] <= -1.2 and ent["pos"] == 0:
            state = "NEG/BLOCKED"
        elif ent["pos"] >= 1.0 and ent["neg"] == 0:
            state = "POS/ACTIVE"
        elif ent["pos"] > 0 and ent["neg"] < 0:
            state = "MIXED"
        else:
            state = "NEUTRAL"
        rows.append({
            "term": disp,
            "low": low,
            "weight": round(wt, 2),
            "occ": ent["occ"],
            "pos": round(ent["pos"], 1),
            "neg": round(ent["neg"], 1),
            "net": round(net, 1),
            "last": "+" if ent["last_sign"] > 0 else ("-" if ent["last_sign"] < 0 else "."),
            "flips": ent["flips"],
            "state": state,
            "heat": round(heat, 2),
            "pos_hits": ent["pos_hits"][:2],
            "neg_hits": ent["neg_hits"][:2],
            "refs": ent["refs"][:4],
        })

    rows.sort(key=lambda r: -r["heat"])

    target_terms = {r["low"]: r["heat"] for r in rows[:max(12, top_k)]}
    covered: set[str] = set()
    picked: list[tuple[int, str, str, set[str], float]] = []
    picked_idxs: set[int] = set()
    for _ in range(min(summary_k, len(seg_scores))):
        best = None
        best_val = -1.0
        for item in seg_scores:
            idx, _, _, s_terms, mod_e = item
            if idx in picked_idxs:
                continue
            novel = sum(target_terms.get(t, weights.get(t, 0.5) * 0.25) for t in (s_terms - covered))
            val = novel + mod_e * 0.35
            if val > best_val:
                best_val = val
                best = item
        if not best or best_val <= 0:
            break
        picked.append(best)
        picked_idxs.add(best[0])
        covered |= best[3]
    picked.sort(key=lambda x: x[0])

    ms = (time.perf_counter() - t0) * 1000.0
    return {
        "rows": rows[:top_k],
        "summary": [p[2] for p in picked],
        "latency_ms": round(ms, 2),
        "unique_terms": len(rows),
        "segments": len(segs),
    }
