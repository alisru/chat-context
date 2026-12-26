"""Zero-LLM chronological chat continuation engine (v5.7).

Combines:
- Normalized turn dedup + runtime subagent / Log check cycle chrome stripping
- Dot-safe clause-scoped polarity flip-flop detection (e.g. drive.file, cache_mode)
- Spelling-agnostic anti-goal catching (e.g. 'DO NOTHIGN ELSE')
- Chronological [RULES & FLIPS] + whole-sentence IDF/MMR [TIMELINE]
- [OPEN?] false-positive suppression & numeric-audit sentence protection
- Near-duplicate short assistant status line collapsing
- Compact 1-line [STATE] strip from ctx.semantic_ledger with strict identifier gate

Zero LLM calls, zero external APIs, deterministic pure Python.
"""
from __future__ import annotations

import math
import re
import time
from collections import Counter, defaultdict
from typing import Any, Sequence

from . import semantic_ledger as sl

PASS_THROUGH_TOKEN_LIMIT = 600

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
    "want", "know", "mean", "say", "said", "tell", "back", "same", "well",
    "good", "really", "actually", "literally", "thing", "things", "stuff",
})

SUBAGENT_CHROME_RE = re.compile(
    r"^\s*(?:WAITING_FOR_SUBAGENTS\s*$|<Automated\s+subagent\s+execution\s+update>|connecting\s+to\s+[A-Za-z0-9 _.-]{1,60}\s*$)",
    re.I,
)
LOG_ANCHOR_NOISE_RE = re.compile(
    r"^\s*(?:log\s+check\s+cycle|check\s+log\s+line|log\s+line\s+\d+)\b",
    re.I,
)
USER_CHURN_RE = re.compile(r"^(?:ok|okay|k|cool|nice|thanks|thx|got it|go ahead|continue|proceed|pls|please|next)\W*$", re.I)

PROHIB_RE = re.compile(
    r"\b(?:do\s+not|don'?t|never|stop\s+everything|no\s+more|avoid|ensure\s+(?:no|nothing|never|not)\b)\b",
    re.I,
)
PROHIB_START_RE = re.compile(
    r"^(?:do\s+not|don'?t|never|no\s+|ensure\s+(?:no|nothing|never|not)\b)",
    re.I,
)
CORRECTION_RE = re.compile(
    r"\b(?:no[,.]?\s+(?:i\s+mean|not|that'?s\s+wrong)|actually\s+no|you\s+missed|wrong|revert|rollback|undo|stop\s+doing)\b",
    re.I,
)
ACCEPT_OR_ANSWER_RE = re.compile(
    r"^\s*(?:you'?re\s+right|yes[,.!—]|no\s*[—–-]|because\b|not\s+difficult\b|fair\s+point|got\s+it|understood|agreed)",
    re.I,
)
PLAN_FOLLOW_RE = re.compile(
    r"\b(?:i'?ll\s+(?:use|keep|move|remove|update|fix|add|check|read|run|ask)|from\s+now\s+on|going\s+forward)\b",
    re.I,
)
ASSISTANT_PLAN_ONLY_RE = re.compile(
    r"^\s*(?:i'?ll\s+|let\s+me\s+|next\s+i'?ll\s+|i\s+will\s+|i\s+can\s+)",
    re.I,
)
POS_POL_RE = re.compile(
    r"\b(?:enabl(?:e|ed|ing)|add(?:ed|ing)?|keep(?:ing|t)?|switch(?:ed)?\s+to|use(?:d|s)?|wir(?:e|ed)|fix(?:ed)?|restor(?:e|ed)|approv(?:e|ed)|pass(?:ed|ing)?|verified|active|on\b)\b",
    re.I,
)
NEG_POL_RE = re.compile(
    r"\b(?:disabl(?:e|ed|ing)|remov(?:e|ed)|revert(?:ed)?|delet(?:e|ed)|drop(?:ped)?|reject(?:ed)?|never|do\s+not|don'?t|stop(?:ped)?|crash(?:es|ed|ing)?|brok(?:e|en)|retir(?:e|ed)|off\b)\b",
    re.I,
)
SYM_RE = re.compile(r"[A-Za-z][A-Za-z0-9_./-]*(?:\.[A-Za-z0-9]+)*[A-Za-z0-9]")
DOT_PAIR_RE = re.compile(r"(\w)\.(\w)")
CLAUSE_SPLIT_RE = re.compile(r"\s+(?:and|but|while|whereas|after|without)\s+|[.;!\n]+|,\s+")
PROFANITY_RE = re.compile(r"\b(?:f+u+c+k\w*|s+h+i+t+\w*|b+u+l+l+s+h+i+t+|d+a+m+n+|c+r+a+p+|r+e+t+a+r+d\w*)\b", re.I)

STATE_GENERIC_BLOCK: frozenset[str] = frozenset({
    "one", "two", "three", "waste", "tokens", "token", "process", "unit", "tests",
    "test", "town", "value", "agent", "agents", "thing", "things", "stuff", "mode",
    "work", "working", "solid", "shape", "good", "bad", "old", "new", "real", "full",
    "next", "last", "first", "still", "just", "very", "also", "that", "this", "done",
    "file", "files", "line", "lines",
})


def _osa_le1(a: str, b: str) -> bool:
    if a == b:
        return True
    la, lb = len(a), len(b)
    if abs(la - lb) > 1:
        return False
    if la == lb:
        diffs = [i for i in range(la) if a[i] != b[i]]
        if len(diffs) == 1:
            return True
        if len(diffs) == 2 and diffs[1] == diffs[0] + 1:
            return a[diffs[0]] == b[diffs[1]] and a[diffs[1]] == b[diffs[0]]
        return False
    if la > lb:
        a, b = b, a
    i = j = 0
    skipped = False
    while i < len(a) and j < len(b):
        if a[i] == b[j]:
            i += 1
            j += 1
        elif not skipped:
            skipped = True
            j += 1
        else:
            return False
    return True


def _matches_fuzzy_anti_phrase(text: str) -> bool:
    if re.search(r"\bdo\s+nothing\s+else\b|\bdon'?t\s+touch\b|\bdo\s+not\s+touch\b", text, re.I):
        return True
    words = re.findall(r"[a-z]+", text.lower())
    for i in range(len(words) - 2):
        if words[i] == "do" and _osa_le1(words[i + 1], "nothing") and _osa_le1(words[i + 2], "else"):
            return True
    return False


def _clean_display_text(text: str) -> str:
    txt = PROFANITY_RE.sub("", text or "")
    txt = re.sub(r"(?:\s*>\s*){2,}", " ", txt)
    txt = re.sub(r"[ \t]+", " ", txt)
    txt = re.sub(r"\s+([,.;:!?])", r"\1", txt)
    return txt.strip()


def _content_tokens(text: str) -> set[str]:
    return {
        t for t in re.findall(r"[a-z0-9_./-]{3,}", (text or "").lower())
        if t not in STOP and not re.match(r"^\d+$", t)
    }


def _clean_mid_clip(text: str, max_chars: int) -> str:
    s = re.sub(r"\s+", " ", (text or "")).strip()
    if len(s) <= max_chars:
        return s
    cut = s[:max_chars]
    sp = cut.rfind(" ")
    if sp >= max_chars // 2:
        cut = cut[:sp]
    return cut.rstrip(" ,;:-") + "..."


def _smart_tail_slice(text: str, max_chars: int = 520, prev_txt: str = "") -> str:
    s = re.sub(r"\s+", " ", (text or "")).strip()
    if len(s) <= max_chars:
        return s
    return _clean_mid_clip(s, max_chars)


def _norm_dedup_sig(role: str, text: str) -> str:
    return f"{role}:" + re.sub(r"\W+", "", (text or "").lower())[:220]


def _dedupe_turns(raw_turns: Sequence[tuple[int, str, str]]) -> tuple[list[tuple[int, str, str]], dict[str, int]]:
    kept: list[tuple[int, str, str]] = []
    seen: set[str] = set()
    exact_merged = 0
    chrome_dropped = 0
    for idx, role, txt in raw_turns:
        t = (txt or "").strip()
        if not t:
            chrome_dropped += 1
            continue
        if SUBAGENT_CHROME_RE.search(t):
            chrome_dropped += 1
            continue
        sig = _norm_dedup_sig(role, t)
        if sig in seen:
            exact_merged += 1
            continue
        seen.add(sig)
        kept.append((idx, role, t))
    return kept, {"exact_merged": exact_merged, "chrome_dropped": chrome_dropped}


def _strip_log_anchor_noise(turns: Sequence[tuple[int, str, str]]) -> tuple[list[tuple[int, str, str]], int]:
    kept: list[tuple[int, str, str]] = []
    dropped = 0
    for item in turns:
        if item[1] == "user" and LOG_ANCHOR_NOISE_RE.search(item[2]):
            dropped += 1
            continue
        kept.append(item)
    return (kept if kept else list(turns)), dropped


def _pick_anchor_turn(turns: Sequence[tuple[int, str, str]]) -> tuple[int, str, str]:
    for t in turns:
        if t[1] == "user" and len(t[2].strip()) >= 12 and not USER_CHURN_RE.match(t[2].strip()):
            return t
    return turns[0]


_INNER_DOT_RE = re.compile(r"(?<=\w)\.(?=\w)")


def _protect_dots(text: str) -> tuple[str, str]:
    sentinel = "\x00DOT\x00"
    while sentinel in text:
        sentinel += "_"
    return _INNER_DOT_RE.sub(sentinel, text), sentinel


def _split_clauses_dot_safe(text: str) -> list[str]:
    prot, sentinel = _protect_dots(text)
    parts = CLAUSE_SPLIT_RE.split(prot)
    return [p.replace(sentinel, ".").strip() for p in parts if p.strip()]


def _split_sentences(text: str) -> list[str]:
    prot, sentinel = _protect_dots(text)
    sents = re.split(r"(?<=[.!?])\s+|\n+", prot)
    return [s.replace(sentinel, ".").strip() for s in sents if len(s.strip()) >= 8]


def _detect_flips_dot_safe(turns: Sequence[tuple[int, str, str]]) -> list[tuple[str, int, str, int, str]]:
    """Detects dot-safe clause-scoped polarity flips on identifier symbols."""
    history: dict[str, list[tuple[int, str, str]]] = defaultdict(list)
    for idx, _, txt in turns:
        for cl in _split_clauses_dot_safe(txt):
            pos = bool(POS_POL_RE.search(cl))
            neg = bool(NEG_POL_RE.search(cl))
            if pos == neg:
                continue
            pol = "POS" if pos else "NEG"
            for m in SYM_RE.findall(cl):
                sym = m.strip(".,:;()[]\"'`")
                low = sym.lower()
                if len(low) < 3 or low in STOP:
                    continue
                if not re.search(r"[_./]|[a-z][A-Z]|\d", sym):
                    continue
                prev = history[low]
                if not prev or prev[-1][1] != pol or prev[-1][0] != idx:
                    prev.append((idx, pol, sym))

    flips: list[tuple[str, int, str, int, str]] = []
    for _, seq in history.items():
        if len(seq) < 2:
            continue
        first_idx, first_pol, disp = seq[0]
        last_idx, last_pol, _ = seq[-1]
        if first_pol != last_pol and first_idx < last_idx:
            flips.append((disp, first_idx, first_pol, last_idx, last_pol))
    flips.sort(key=lambda x: x[3], reverse=True)
    return flips


def _pick_best_sentences(
    text: str,
    max_chars: int,
    idf_map: dict[str, float],
    covered_toks: set[str],
    max_sents: int = 2,
) -> str:
    clean = _clean_display_text(text)
    sents = _split_sentences(clean)
    if not sents:
        return _clean_mid_clip(clean, max_chars)
    scored: list[tuple[float, int, str]] = []
    for pos, s in enumerate(sents):
        toks = _content_tokens(s)
        novel = sum(idf_map.get(t, 1.0) for t in (toks - covered_toks))
        num_boost = 1.25 if re.search(r"\b\d+(?:\.\d+)?%?\b", s) else 0.0
        scored.append((novel + num_boost, pos, s))
    scored.sort(key=lambda x: (-x[0], x[1]))
    chosen: list[tuple[int, str]] = []
    used = 0
    for _, pos, s in scored:
        if len(chosen) >= max_sents:
            break
        need = len(s) + (1 if chosen else 0)
        if used + need <= max_chars or not chosen:
            chosen.append((pos, s))
            used += need
    chosen.sort(key=lambda x: x[0])
    joined = " ".join(s for _, s in chosen)
    return _clean_mid_clip(joined, max_chars)


def _is_numeric_audit_turn(txt: str) -> bool:
    nums = re.findall(r"\b\d+(?:\.\d+)?\b", txt)
    return len(nums) >= 2 and bool(re.search(
        r"\b(?:audit|complete|grade|traps?|inversions?|average|peaking|tests?|bundle|items?|core|prompts?)\b",
        txt,
        re.I,
    ))


def _infer_commitment_status(u_idx: int, u_txt: str, ai_turns: Sequence[tuple[int, str]]) -> str:
    if not ("?" in u_txt or re.search(r"\b(?:can we|should we|could we|please|pls|need to)\b", u_txt, re.I)):
        return "RULE"
    u_toks = _content_tokens(u_txt)
    later = [(a_idx, a_txt) for a_idx, a_txt in ai_turns if a_idx > u_idx][:2]
    for a_idx, a_txt in later:
        if a_idx - u_idx > 3:
            break
        if ACCEPT_OR_ANSWER_RE.search(a_txt):
            return "PLAN" if PLAN_FOLLOW_RE.search(a_txt) else "ANSWERED"
        a_toks = _content_tokens(a_txt)
        if u_toks and len(u_toks & a_toks) >= 2 and re.search(r"\b(?:because|reason|due\s+to)\b", a_txt, re.I):
            return "ANSWERED"
    return "OPEN?"


def _is_state_worthy(row: dict[str, Any]) -> bool:
    t = str(row["term"])
    low = str(row["low"])
    if low in STATE_GENERIC_BLOCK or len(low) < 3:
        return False
    if re.match(r"^(?:re|non|un|pre|post|co|self)-[a-z]+$", low):
        return False
    return bool(re.search(r"[_./]|[a-z][A-Z]|\d", t) or ("-" in t and len(t) >= 10))


def _build_state_strip(packet_text: str, max_per_bucket: int = 2) -> tuple[str, float]:
    res = sl.analyze_text(packet_text, top_k=32, summary_k=1)
    flipped: list[str] = []
    blocked: list[str] = []
    active: list[str] = []
    seen: set[str] = set()
    for r in res["rows"]:
        key = r["low"]
        if key in seen or not _is_state_worthy(r):
            continue
        if r["state"] == "FLIPPED" and len(flipped) < max_per_bucket:
            flipped.append(f"{r['term']}({r['last']})")
            seen.add(key)
        elif r["state"] == "NEG/BLOCKED" and len(blocked) < max_per_bucket:
            blocked.append(r["term"])
            seen.add(key)
        elif r["state"] == "POS/ACTIVE" and len(active) < max_per_bucket:
            active.append(r["term"])
            seen.add(key)
    parts: list[str] = []
    if flipped:
        parts.append("FLIPPED: " + ", ".join(flipped))
    if blocked:
        parts.append("BLOCKED: " + ", ".join(blocked))
    if active:
        parts.append("ACTIVE: " + ", ".join(active))
    if not parts:
        return "", 0.0
    return "[STATE] " + " | ".join(parts), float(res["latency_ms"])


def _collapse_near_dup_timeline_lines(lines: list[str]) -> list[str]:
    out: list[str] = []
    in_tl = False
    kept_short_ai: list[set[str]] = []
    stop_short = {"the", "and", "for", "still", "this", "that", "your", "you", "with", "not", "just", "from", "are", "but", "can"}
    # Identify the last two timeline turn lines so untagged tail turns are protected
    tl_turn_indices: list[int] = []
    scan_in_tl = False
    for i, ln in enumerate(lines):
        if ln == "[TIMELINE]":
            scan_in_tl = True
            continue
        if scan_in_tl:
            if ln.startswith("[") and not ln.startswith("[#"):
                scan_in_tl = False
                continue
            if re.match(r"^#\d+[UA]:\s+", ln):
                tl_turn_indices.append(i)
    protected_tail = set(tl_turn_indices[-2:])
    for i, ln in enumerate(lines):
        if ln == "[TIMELINE]":
            in_tl = True
            out.append(ln)
            continue
        if in_tl and ln.startswith("[") and not ln.startswith("[#"):
            in_tl = False
            out.append(ln)
            continue
        if (
            in_tl
            and i not in protected_tail
            and re.match(r"^#\d+A:\s+", ln)
            and "[LATEST]" not in ln
            and "[STOPPED/DISABLED]" not in ln
        ):
            body = re.sub(r"^#\d+A:\s+", "", ln)
            if len(body) <= 150 and not re.search(r"\b[0-9a-f]{7}\b", body):
                toks = {t for t in re.findall(r"[a-z0-9_]{3,}", body.lower()) if t not in stop_short}
                dup_of = False
                for prev_toks in kept_short_ai:
                    if toks and prev_toks:
                        inter = len(toks & prev_toks)
                        min_sz = min(len(toks), len(prev_toks))
                        if min_sz >= 3 and inter / min_sz >= 0.38:
                            dup_of = True
                            break
                if dup_of:
                    continue
                kept_short_ai.append(toks)
        out.append(ln)
    return out


def extract_semantic_state(packet_text: str, max_per_bucket: int = 2) -> str:
    """Returns the compact [STATE] line for a cleaned transcript or packet."""
    line, _ = _build_state_strip(packet_text, max_per_bucket=max_per_bucket)
    return line


def build_v57_packet(
    name: str,
    raw_turns: Sequence[tuple[int, str, str]],
    token_budget: int | None = None,
) -> tuple[str, str, dict[str, Any]]:
    """Builds a deterministic zero-LLM v5.7 continuation packet."""
    t0 = time.perf_counter()
    if not raw_turns:
        return "", "PASS_THROUGH", {
            "raw_full_tok": 0, "full_tok": 0, "v57_tok": 0, "ratio": 1.0,
            "latency_ms": 0.0, "state_ms": 0.0, "exact_merged": 0,
            "chrome_dropped": 0, "turns_raw": 0, "turns_clean": 0, "flips": 0,
        }

    raw_full_len = sum(1 + len(str(i)) + 1 + len(r) + 2 + len(t) for i, r, t in raw_turns) + max(0, len(raw_turns) - 1)
    raw_full_tok = raw_full_len // 4

    cleaned_turns, log_dropped = _strip_log_anchor_noise(raw_turns)
    turns, dedup_stats = _dedupe_turns(cleaned_turns)
    dedup_stats["chrome_dropped"] += log_dropped

    clean_full_len = sum(1 + len(str(i)) + 1 + len(r) + 2 + len(t) for i, r, t in turns) + max(0, len(turns) - 1)
    clean_full_tok = clean_full_len // 4

    budget_tok = int(token_budget) if (token_budget is not None and token_budget > 0) else None
    effective_pt_limit = min(PASS_THROUGH_TOKEN_LIMIT, budget_tok) if budget_tok is not None else PASS_THROUGH_TOKEN_LIMIT
    if clean_full_tok <= effective_pt_limit:
        clean_full_txt = "\n".join(f"#{i} {r}: {t}" for i, r, t in turns)
        ms = (time.perf_counter() - t0) * 1000.0
        return clean_full_txt, "PASS_THROUGH", {
            "raw_full_tok": raw_full_tok, "full_tok": clean_full_tok,
            "v57_tok": clean_full_tok,
            "ratio": round(clean_full_tok / max(1, raw_full_tok), 3),
            "latency_ms": round(ms, 2), "state_ms": 0.0,
            "exact_merged": dedup_stats["exact_merged"],
            "chrome_dropped": dedup_stats["chrome_dropped"],
            "turns_raw": len(raw_turns), "turns_clean": len(turns), "flips": 0,
        }

    n_turns = len(turns)
    df: Counter[str] = Counter()
    for _, _, txt in turns:
        for t in _content_tokens(txt):
            df[t] += 1
    idf_map = {t: math.log((n_turns + 1) / (c + 1)) + 1.0 for t, c in df.items()}

    anchor_t = _pick_anchor_turn(turns)
    anc_disp = _clean_mid_clip(_clean_display_text(anchor_t[2]), 320)
    anc_norm = re.sub(r"\W+", "", anc_disp.lower())

    tail_ts = turns[-2:]
    tail_ids = {t[0] for t in tail_ts}
    ai_turns = [(i, t) for i, r, t in turns if r == "assistant"]

    flips = _detect_flips_dot_safe(turns)
    flip_lines = [f"FLIP {s}: #{f1}({p1})->#{f2}({p2})" for s, f1, p1, f2, p2 in flips[:5]]

    rule_entries: list[tuple[int, str]] = []
    rule_turn_ids: set[int] = set()
    emitted_sigs: set[str] = set()
    max_rules = max(0, 10 - len(flip_lines))

    for idx, role, txt in turns:
        if role != "user":
            continue
        if not (PROHIB_RE.search(txt) or _matches_fuzzy_anti_phrase(txt)):
            continue
        for cl in _split_clauses_dot_safe(txt):
            if not (PROHIB_RE.search(cl) or _matches_fuzzy_anti_phrase(cl)):
                continue
            clean_c = _clean_display_text(cl)
            if len(clean_c) < 12:
                continue
            sig = re.sub(r"\W+", "", clean_c.lower())[:45]
            if sig in emitted_sigs:
                continue
            if idx == anchor_t[0]:
                norm_c = re.sub(r"\W+", "", clean_c.lower())
                if norm_c and norm_c in anc_norm:
                    continue
            emitted_sigs.add(sig)
            status = _infer_commitment_status(idx, clean_c, ai_turns)
            is_prohib = bool(PROHIB_START_RE.match(clean_c))
            tag = f" [{status}]" if (status in ("OPEN?", "PLAN") and not is_prohib) else ""
            rule_entries.append((idx, f"#{idx}{tag} {_clean_mid_clip(clean_c, 165)}"))
            rule_turn_ids.add(idx)
            if len(rule_entries) >= max_rules:
                break
        if len(rule_entries) >= max_rules:
            break

    rule_entries.sort(key=lambda x: x[0])
    rules = flip_lines + [line for _, line in rule_entries]

    corr_u_ids = {i for i, r, t in turns if r == "user" and CORRECTION_RE.search(t)}
    flip_ai_ids = {f1 for _, f1, _, _, _ in flips} | {f2 for _, _, _, f2, _ in flips}

    scored_turns: list[dict[str, Any]] = []
    for pos, (idx, role, txt) in enumerate(turns):
        if idx == anchor_t[0] or idx in tail_ids:
            continue
        ts = txt.strip()
        if USER_CHURN_RE.match(ts) or (role == "user" and idx in rule_turn_ids and len(ts) < 180):
            continue
        toks = _content_tokens(txt)
        if not toks:
            continue
        score = sum(idf_map.get(t, 1.0) for t in toks) / max(1.0, math.sqrt(len(txt) / 90.0))
        if idx in flip_ai_ids:
            score += 9.0
        if idx in corr_u_ids:
            score += 6.0
        if role == "assistant" and _is_numeric_audit_turn(ts):
            score += 4.5
        if role == "user" and re.search(r"\b(?:goal|replace|add|need|must|prefer|only|parity|build|design|audit|agents?)\b", ts, re.I):
            score += 3.5
        scored_turns.append({
            "idx": idx, "role": role, "txt": txt, "score": score,
            "rel_pos": pos / max(1, n_turns - 1), "toks": toks,
        })

    if clean_full_tok >= 2500:
        max_tl_turns, max_tl_chars = 10, 1450
    elif clean_full_tok >= 1400:
        max_tl_turns, max_tl_chars = 19, 3900
    else:
        max_tl_turns, max_tl_chars = 17, 3050

    max_total_chars = budget_tok * 4 if budget_tok is not None else None
    if max_total_chars is not None:
        est_fixed = len(anc_disp) + sum(len(r) + 3 for r in rules) + 220 + min(len(tail_ts) * 520, 1080)
        budget_tl_chars = max(0, max_total_chars - est_fixed)
        if budget_tl_chars < max_tl_chars:
            max_tl_chars = budget_tl_chars

    selected: list[dict[str, Any]] = []
    used_ids: set[int] = set()
    for c in sorted(scored_turns, key=lambda x: -x["score"]):
        if c["idx"] in flip_ai_ids or (c["role"] == "assistant" and re.search(r"\b(?:status:\s*disabled|you stopped this task)\b", c["txt"], re.I)) or (c["idx"] in corr_u_ids and c["idx"] not in rule_turn_ids):
            if len(selected) < max_tl_turns:
                selected.append(c)
                used_ids.add(c["idx"])

    mid_cands = sorted(
        [c for c in scored_turns if 0.20 <= c["rel_pos"] <= 0.80 and c["idx"] not in used_ids],
        key=lambda x: -x["score"],
    )
    for c in mid_cands[:min(3, max(0, max_tl_turns - len(selected)))]:
        selected.append(c)
        used_ids.add(c["idx"])

    remaining = [c for c in scored_turns if c["idx"] not in used_ids]
    max_raw = max((c["score"] for c in scored_turns), default=1.0) or 1.0
    while len(selected) < max_tl_turns and remaining:
        best_pos = -1
        best_mmr = -1e9
        for pos, c in enumerate(remaining):
            norm_rel = c["score"] / max_raw
            max_sim = 0.0
            for s in selected:
                union = len(c["toks"] | s["toks"])
                if union:
                    sim = len(c["toks"] & s["toks"]) / union
                    if sim > max_sim:
                        max_sim = sim
            mmr = 0.72 * norm_rel - 0.28 * max_sim
            if mmr > best_mmr:
                best_mmr = mmr
                best_pos = pos
        if best_pos < 0:
            break
        best_c = remaining[best_pos]
        last_item = remaining.pop()
        if best_pos < len(remaining):
            remaining[best_pos] = last_item
        selected.append(best_c)
        used_ids.add(best_c["idx"])

    selected.sort(key=lambda x: x["idx"])

    lines = [f"# v5.7:{name} ({len(turns)}t/{len(raw_turns)}raw)"]
    lines.append(f"[START #{anchor_t[0]}U] {anc_disp}")
    if rules:
        lines.append("[RULES & FLIPS]")
        lines.extend(f"- {r}" for r in rules)
    lines.append("[TIMELINE]")

    tl_chars = 0
    covered = _content_tokens(anc_disp + " " + " ".join(rules))
    for c in selected:
        rem = max_tl_chars - tl_chars
        if rem < 110:
            break
        base_cap = 285 if clean_full_tok >= 1400 else 245
        is_audit = c["role"] == "assistant" and _is_numeric_audit_turn(c["txt"])
        sent = _pick_best_sentences(
            c["txt"],
            max_chars=min(base_cap + (110 if is_audit else 0), rem),
            idf_map=idf_map,
            covered_toks=covered,
            max_sents=3 if is_audit else 2,
        )
        if not sent:
            continue
        badge = ""
        if c["role"] == "assistant":
            if re.search(r"\b(?:status:\s*disabled|you stopped this task)\b", c["txt"], re.I):
                badge = "[STOPPED/DISABLED] "
            elif ASSISTANT_PLAN_ONLY_RE.search(sent):
                badge = "[PLAN] "
        elif c["idx"] in corr_u_ids:
            badge = "[CORR] "
        lines.append(f"#{c['idx']}{c['role'][0].upper()}: {badge}{sent}")
        tl_chars += len(sent) + 8
        covered |= _content_tokens(sent)

    for k, (idx, role, txt) in enumerate(tail_ts):
        prev_txt = turns[-3][2] if k == 0 and len(turns) >= 3 else (tail_ts[k - 1][2] if k > 0 else "")
        sl_txt = _smart_tail_slice(_clean_display_text(txt), max_chars=520, prev_txt=prev_txt)
        tag = "[LATEST] " if k == len(tail_ts) - 1 else ""
        lines.append(f"#{idx}{role[0].upper()}: {tag}{sl_txt}")

    pkt_base = "\n".join(lines)
    state_line, state_ms = _build_state_strip(pkt_base, max_per_bucket=2)
    if state_line:
        insert_at = 2
        if insert_at < len(lines) and lines[insert_at] == "[RULES & FLIPS]":
            insert_at += 1
            while insert_at < len(lines) and lines[insert_at].startswith("- "):
                insert_at += 1
        lines.insert(insert_at, state_line)

    lines = _collapse_near_dup_timeline_lines(lines)
    if max_total_chars is not None:
        while len("\n".join(lines)) > max_total_chars:
            # Drop the earliest non-tail timeline line first to preserve anchor/rules/state/latest.
            drop_at = -1
            in_tl = False
            tl_indices: list[int] = []
            for i, ln in enumerate(lines):
                if ln == "[TIMELINE]":
                    in_tl = True
                    continue
                if in_tl and ln.startswith("[") and not ln.startswith("[#"):
                    in_tl = False
                    continue
                if in_tl and re.match(r"^#\d+[UA]:\s+", ln):
                    tl_indices.append(i)
            # Keep the last timeline turn ([LATEST]) intact while shedding earlier entries.
            if len(tl_indices) > 1:
                drop_at = tl_indices[0]
                del lines[drop_at]
            else:
                break
    pkt7 = "\n".join(lines)
    if max_total_chars is not None and len(pkt7) > max_total_chars:
        pkt7 = pkt7[: max(0, max_total_chars - 3)].rstrip() + ("..." if max_total_chars > 3 else "")
    ms = (time.perf_counter() - t0) * 1000.0
    v57_tok = len(pkt7) // 4
    return pkt7, "COMPRESSED_V5_7", {
        "raw_full_tok": raw_full_tok,
        "full_tok": clean_full_tok,
        "v57_tok": v57_tok,
        "ratio": round(v57_tok / max(1, raw_full_tok), 3),
        "dedup_ratio": round(v57_tok / max(1, clean_full_tok), 3),
        "latency_ms": round(ms, 2),
        "state_ms": round(state_ms, 2),
        "exact_merged": dedup_stats["exact_merged"],
        "chrome_dropped": dedup_stats["chrome_dropped"],
        "turns_raw": len(raw_turns),
        "turns_clean": len(turns),
        "flips": len(flips),
        "semantic_state": state_line,
    }
