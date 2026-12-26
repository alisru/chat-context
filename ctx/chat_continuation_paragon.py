#!/usr/bin/env python3
"""Attempt 10 — Unified Harvest Paragon (Gen 3).

Synthesizes the 6 verified winning mechanisms from Attempts 01-09 into a single,
zero-hardcoding, row_factory-agnostic `continue_chat` continuation engine:

  1. SQLite-Side Bounded Head+Tail Pushdown (from Attempt 01):
     Truncates mega-turns inside SQLite (`CASE WHEN typeof(text)='text' AND length(text) > 2200 ...`)
     while cleanly decoding compressed BLOBs via `decompress_text` + Python head/tail slicing.
  2. 5-Platform `PlatformNormalizerRegistry` (from Attempt 08):
     Dedicated fast-path scrubbers for Gemini, Claude, ChatGPT, NotebookLM, and Antigravity
     chrome, PUA glyphs, subagent polling logs, and garbage canvas titles, paired with an
     O(1) frozenset exact-line chrome filter.
  3. 3-Tier Raw-Bypass + Prefix-Shingle + 64-bit SimHash + Sub-Turn Echo Collapse (from Attempt 06):
     O(1) raw-clone bypass, 80-char/12-word prefix-shingle streaming-clone upgrades, 4-band 16-bit
     LSH over C-speed dual-CRC32 64-bit Charikar SimHash, and intra-turn `Selection N` echo collapse.
  4. Archetype Strictness Routing + 9-Act `PROPOSED -> CANCELLED / LOCKED` FSM (from Attempts 07 & 02):
     Auto-classifies ENGINEERING_BUILD, RESEARCH_ITERATIVE, GENERAL_QA, CREATIVE_SHORT; routes
     token budget slices and extractor strictness; runs the 9-act dialogue state machine with
     0 hallucinated control decisions, 0 profanity/table/Flawed leaks, and 0 closing-offer loops.
  5. 3-Field BM25F + Guard-Band OS-CFAR Cross-Session Linker (from Attempt 04):
     Snapshot-cached Title (3.0x) + Rare Entities (2.2x) + Body (1.0x) BM25F with URL stripping,
     Two-Tier Workflow-Hub Suppression, Guard-Band OS-CFAR abstention, Structural Specificity Gate,
     and Knowledge Graph shared-entity enrichment.
  6. User-Masked Psochic (upsilon, psi) Velocity + 7-Plane Optical-Thickness Heatmap (Attempts 09 & 03):
     User-only friction spikes & recovery breakthroughs, pure domain `topic_tags`, 7-plane
     interrogative classification (Q1:WHO..Q7:EFFECT), and luminescence + information-gain
     non-duplicate middle keyframes with intra-turn optical paragraph fallback.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
import threading
import time
import zlib
from collections import Counter, OrderedDict, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from dataclasses import dataclass, field
from typing import Any, Callable, Optional, Sequence

try:
    from ctx.storage_codec import decompress_text as _codec_decompress_text
except Exception:
    _codec_decompress_text = None  # type: ignore[assignment]


# ===========================================================================
# 0. Low-Level Decompression, Normalization & Row-Factory-Agnostic Helpers
# ===========================================================================

_ZLIB_MAGIC = b"Z6\x00\x01"
_NORM_RE = re.compile(r"[^a-z0-9]+")
_WS_RE = re.compile(r"\s+")
_ALNUM_RE = re.compile(r"[A-Za-z0-9]")
_MULTI_NL_RE = re.compile(r"\n{3,}")
_URL_RE = re.compile(r"https?://\S+|www\.\S+", re.IGNORECASE)
_PUA_RE = re.compile(r"[\ue000-\uf8ff]+")
_CANVAS_TAG_RE = re.compile(r"\[\[CANVAS:\s*([^\]]*?)\]\]")
_CODE_BLOCK_RE = re.compile(r"```[\s\S]*?```")
_MD_LINK_RE = re.compile(r"\[([^\]]{1,80})\]\([^)]+\)")
_MD_SYNTAX_RE = re.compile(r"[*`#>]+|(?<!\w)_+|_+(?!\w)")
_SELECTION_ECHO_RE = re.compile(r"^\s*Selection\s+\d+\s*[:.\-]?\s*", re.IGNORECASE)
_SENT_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")

_CURRENT_ALIASES: frozenset[str] = frozenset({
    "", "here", "current", "this", "this chat", "active", "active tab", "active chat", "current chat", "current tab",
})


def _decompress_text(val: Any) -> str:
    """Decode plain text, Z6\\x00\\x01 zlib blobs, or raw zlib blobs safely."""
    if val is None:
        return ""
    if isinstance(val, str):
        return val
    if isinstance(val, (bytes, bytearray, memoryview)):
        raw = bytes(val)
        if _codec_decompress_text is not None:
            try:
                return _codec_decompress_text(raw)
            except Exception:
                pass
        if raw.startswith(_ZLIB_MAGIC):
            try:
                return zlib.decompress(raw[4:]).decode("utf-8", errors="replace")
            except Exception:
                pass
        try:
            return zlib.decompress(raw).decode("utf-8", errors="replace")
        except Exception:
            return raw.decode("utf-8", errors="replace")
    return str(val)


def _bound_head_tail(text: str, max_chars: int = 2200, head: int = 1700, tail: int = 500) -> str:
    if len(text) <= max_chars:
        return text
    return text[:head] + "\n" + text[-tail:]


def _norm(text: str) -> str:
    return _NORM_RE.sub(" ", (text or "").lower()).strip()


def _near_dup_key(text: str, length: int = 90) -> str:
    return _norm(text[: length * 3])[:length]


def _est_tokens(text: str) -> int:
    return max(1, (len(text) + 3) // 4) if text else 0


def _truncate(text: str, max_chars: int = 220, suffix: str = "...") -> str:
    s = _WS_RE.sub(" ", (text or "").strip())
    if len(s) <= max_chars:
        return s
    cut = max(1, max_chars - len(suffix))
    clipped = s[:cut].rsplit(" ", 1)[0].rstrip(" ,;:-")
    if len(clipped) < cut // 2:
        clipped = s[:cut].rstrip()
    return clipped + suffix


def _table_exists(con: sqlite3.Connection, name: str) -> bool:
    try:
        from .db import table_exists_any
        return table_exists_any(con, name)
    except Exception:
        try:
            row = con.execute(
                "SELECT 1 FROM sqlite_master WHERE type IN ('table', 'view') AND name=?",
                (name,),
            ).fetchone()
            return row is not None
        except sqlite3.Error:
            return False


def _table_columns(con: sqlite3.Connection, name: str) -> set[str]:
    try:
        return {str(r[1]) for r in con.execute(f'PRAGMA table_info("{name}")').fetchall()}
    except sqlite3.Error:
        return set()


def _get_db_file(con: sqlite3.Connection) -> str:
    try:
        for row in con.execute("PRAGMA database_list").fetchall():
            if row[1] == "main":
                return str(row[2] or "")
    except sqlite3.Error:
        pass
    return ""


# ===========================================================================
# 1. Profanity Softener & Universal Hygiene Patterns
# ===========================================================================

_PROFANITY_REPLACEMENTS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b(?:i\s+)?don'?t\s+give\s+(?:2|two|a)\s+f+u*c*k+s?\s+about\b", re.I), "I don't care about"),
    (re.compile(r"\bwhere\s+it\s+f+u*c*k+e*d+\s+up\b", re.I), "where it broke"),
    (re.compile(r"\bgotten\s+f+u*c*k+e*d+\b", re.I), "gotten corrupted"),
    (re.compile(r"\bf+u*c*k+e*d+\s+up\b", re.I), "broken"),
    (re.compile(r"\bunfuck\b", re.I), "fix"),
    (re.compile(r"\bpiece\s+of\s+sh[i1]t\b", re.I), "broken output"),
    (re.compile(r"\bb+u*l+s*h+[i1]*t+\b", re.I), "nonsense"),
    (re.compile(r"\bholy\s+(?:f+u*c*k+|sh[i1]t+)\b", re.I), ""),
    (re.compile(r"\bm+o+t+h+e+r+f+u+c+k+e*r*s?\b", re.I), ""),
    (re.compile(r"\bf+u*c*k+w+i*t+\b", re.I), ""),
    (re.compile(r"\bu?f+u*c*k+(?:i*n*g+|i*g*n+|i*n+|e*d+|e*r*s?|s?)\b", re.I), "broken"),
    (re.compile(r"\bsh[i1]t+(?:t*y+|t*i*n*g+|s?)\b", re.I), "junk"),
    (re.compile(r"\bffs\b", re.I), ""),
    (re.compile(r"\bwtf\b", re.I), ""),
    (re.compile(r"\bbitch(?:es|ing)?\b", re.I), ""),
    (re.compile(r"\basshole(?:s)?\b", re.I), ""),
    (re.compile(r"\bbastard(?:s)?\b", re.I), ""),
)

_PROFANITY_CHECK_RE = re.compile(
    r"\b(?:fuck(?:ing|ed|in|er|s)?|unfuck|shit(?:ty|ting|s)?|bullshit|ffs|wtf|bitch(?:es)?|asshole|bastard)\b",
    re.IGNORECASE,
)

_CODE_DUMP_RE = re.compile(
    r"(?:Traceback \(most recent call last\):|File \"[^\"]+\", line \d+|"
    r"^\s*(?:def |class |import |from \w+ import |const |let |var |function |<div|<html|```))",
    re.MULTILINE,
)

_TABLE_OR_FLAWED_RE = re.compile(
    r"(?:\|[^|\n]{1,60}\|[^|\n]{1,60}\||\|\s*[-:]{3,}\s*\||—\s*Flawed\b|\bFlawed\.\s|\bNiche[- ]Mixed\b)",
    re.IGNORECASE,
)

_CLOSING_OFFER_RE = re.compile(
    r"\b(?:want me to|would you like(?:\s+me)?\s+to|want to (?:examine|know more|explore|see|check|try|dive)|"
    r"shall i|should i|let me know if you(?:'d| would)? like|"
    r"did one of those match|would you prefer|do you want me to)\b",
    re.IGNORECASE,
)


_PROTECTED_TOKEN_RE = re.compile(
    r"`[^`]{1,120}`"
    r"|\.{3,}"
    r"|\bv\d+\.\d+(?:\.\d+)*\b"
    r"|(?<!\w)\.[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*"
    r"|(?:[A-Za-z0-9_.-]+/)+[A-Za-z0-9_.-]+",
)


def _soften_profanity(text: str) -> str:
    if not text:
        return ""
    if not _PROFANITY_CHECK_RE.search(text):
        return text
    tokens: list[str] = []

    def _mask(m: re.Match[str]) -> str:
        idx = len(tokens)
        tokens.append(m.group(0))
        return f"__TOK{idx}__"

    s = _PROTECTED_TOKEN_RE.sub(_mask, text)
    for pat, repl in _PROFANITY_REPLACEMENTS:
        s = pat.sub(repl, s)
    s = _WS_RE.sub(" ", s).strip()
    for idx, tok in enumerate(tokens):
        s = s.replace(f"__TOK{idx}__", tok)
    return s


# ===========================================================================
# 2. 5-Platform PlatformNormalizerRegistry + O(1) Frozenset Line Filter
#    (from Attempts 08 & 01)
# ===========================================================================

_GARBAGE_CANVAS_RE = re.compile(
    r"^(?:\.{2,}|…+|untitled|canvas|new chat|show thinking|thinking|you said|gemini said|"
    r"export to docs|share & export|copy code|loading\.{0,3}|none|n/a|null|file|document|"
    r"https?://\S+)$",
    re.IGNORECASE,
)

# O(1) exact-line chrome set (replaces expensive MULTILINE regex)
_EXACT_CHROME_LINES: frozenset[str] = frozenset({
    "new chat", "you said", "you said:", "gemini said", "gemini said:",
    "chatgpt said", "chatgpt said:", "claude said", "claude said:",
    "###### you said", "###### gemini said", "###### chatgpt said", "###### claude said",
    "show thinking", "hide thinking", "thinking it through", "thinking it through...",
    "finished thinking", "copy code", "copied!", "good response", "bad response",
    "ask gemini", "my stuff", "gems", "library", "images", "scheduled", "customize",
    "more", "export to docs", "share & export", "open in canvas", "save to note",
    "unfold_more", "unfold_less", "expand_more", "expand_less", "regenerate", "listen",
    "just now", "today", "yesterday",
})
_GENERIC_PLAN_BADGE_LINE_RE = re.compile(
    r"^(?!gemini\b|chatgpt\b|claude\b)[a-z0-9_.-]{2,24}\s+(?:pro|plus|ultra|free|team|enterprise)$",
    re.IGNORECASE,
)

_CHROME_FAST_TRIGGER_RE = re.compile(
    r"(?:Account:|Pro\b|thinking|Thought for|not supported|Always allow|Export to Docs|"
    r"Share\s*&\s*export|Open in Canvas|keep_pin|thumb_|unfold_|expand_more|expand_less|"
    r"lockmore_horiz|more_horiz|more_vert|open_in_new|content_copy|copy_all|save_note|"
    r"volume_up|pinsave|copythumb_up)",
    re.IGNORECASE,
)

_UNIVERSAL_CHROME_INLINE_RE = re.compile(
    r"(?:"
    r"Google Account:[^\n]*|"
    r"\b(?!Gemini\b|ChatGPT\b|Claude\b)[a-z][a-z0-9_.-]*\d[a-z0-9_.-]*\s+(?:Pro|Plus|Ultra)\b|"
    r"\b(?:Show|Hide)\s+thinking\b|"
    r"\bThinking\s+it\s+through\.{0,3}|"
    r"\bFinished\s+thinking\b|"
    r"\bThought\s+for\s+\d+\s*(?:s|sec|secs|seconds|m|min|mins|minutes)\b|"
    r"This block is not supported on your current device yet\.?|"
    r"Don't allow\s+Allow once\s+Always allow|"
    r"\bExport\s+to\s+Docs\b|"
    r"\bShare\s*&\s*export\b|"
    r"\bOpen\s+in\s+Canvas\b|"
    r"keep_pin\s*Save\s+to\s+note\s*keep_pin\s*Copy\s*thumb_up\s*thumb_down|"
    r"\b(?:lockmore_horiz|more_horiz|keep_pin|save_note|thumb_up|thumb_down|"
    r"content_copy|copythumb_up|pinsave|unfold_more|unfold_less|expand_more|"
    r"expand_less|more_vert|open_in_new|copy_all|volume_up)\b"
    r")",
    re.IGNORECASE,
)

# Gemini patterns
_GEM_YOU_SAID_HDR_RE = re.compile(r"^\s*(?:#{1,6}\s*)?You\s+said\s+[^\n]*\n\s*\n", re.IGNORECASE)
_GEM_YOU_SAID_INLINE_RE = re.compile(r"^\s*(?:#{1,6}\s*)?You\s+said:?\s*", re.IGNORECASE)
_GEM_SAID_DIVIDER_RE = re.compile(r"(?:#{1,6}\s*)?\bGemini\s+said:?\s*", re.IGNORECASE)
_GEM_STATUS_START_RE = re.compile(
    r"^(?:"
    r"Thinking\s+it\s+through|Finished\s+thinking|Browsing\s+online|"
    r"Clarifying\s+your|Exploring\s+|Reviewing\s+your|Analyzing\s+|"
    r"Reading\s+|Scanning\s+|Listing\s+your|Tracking\s+your|"
    r"Assembling\s+your|Inspecting\s+|Examining\s+|Testing\s+your|"
    r"Brainstorming\s+|Implementing\s+|Addressing\s+|Initiated\s+|"
    r"Checking\s+(?:status|progress|your|whether)|Monitored\s+status|"
    r"Evaluated\s+(?:the\s+status|survey|all)|Integrating\s+|"
    r"Gathering\s+completed|Drafting\s+|Formulating\s+|Dispatching\s+|"
    r"Patching\s+|Searching\s+|Fetching\s+|Querying\s+|Compiling\s+|"
    r"Updating\s+|Creating\s+|Building\s+|Running\s+tasks|Parsing\s+your|"
    r"Locating\s+|Wiring\s+|Verifying\s+|Outlining\s+|Weighing\s+|"
    r"Spun\s+up\s+|Sending\s+your|Saving\s+your|Displaying\s+your|"
    r"Uncovering\s+|Mapping\s+|Auditing\s+|Checking\s+if"
    r")\b"
)
_GEM_GLUED_PILL_RE = re.compile(
    r"[a-z0-9)](?:"
    r"Inspected|Extracted|Using skill:|Checked|Evaluated|Assembling|"
    r"Replaced|Fixed|Correcting|Used|Displayed|Patching|Spelling|"
    r"Designing|Drafting|Running tasks|Spun up|Reviewing|Weighing|"
    r"Dispatching|Formulating|Building|Parsing|Created|Listing|"
    r"Tracking|Refocusing|Pivoting|Complete|Google Drive|Files|"
    r"Scanning |Locating |Wiring |Outlining |Gathering |Sending |"
    r"Saving |Displaying |Agent \d+"
    r")"
)
_GEM_SUBAGENT_POLL_RE = re.compile(
    r"(?:WAITING_FOR_SUBAGENTS|"
    r"checking (?:status|progress) (?:of|on) (?:ongoing|pending) background|"
    r"monitored status updates for ongoing|"
    r"evaluated the status of ongoing background|"
    r"listing your (?:active )?subagents|"
    r"tracking your active phase \d+ subagents)",
    re.IGNORECASE,
)
_GEM_OPEN_CANVAS_RE = re.compile(
    r",?\s*\bopen\s+in\s+Canvas\b(?:\s*\([^)]{1,80}\))?",
    re.IGNORECASE,
)

# Claude patterns
_CLAUDE_UNSUPPORTED_BLOCK_RE = re.compile(
    r"```[^\n]*\n\s*This block is not supported on your current device yet\.?\s*\n```|"
    r"^\s*This block is not supported on your current device yet\.?\s*$",
    re.IGNORECASE | re.MULTILINE,
)
_CLAUDE_PUA_THINKING_SPLIT_RE = re.compile(
    r"^([^\n]{8,140})\n[\ue000-\uf8ff]+\n\1\s*\n+",
)
_CLAUDE_PERM_BAR_RE = re.compile(r"Don't allow\s+Allow once\s+Always allow", re.IGNORECASE)
_CLAUDE_THOUGHT_FOR_RE = re.compile(
    r"^\s*Thought\s+for\s+\d+\s*(?:s|sec|secs|seconds|m|min|mins|minutes)\s*$",
    re.IGNORECASE | re.MULTILINE,
)

# ChatGPT patterns
_CHATGPT_WRAPPER_RE = re.compile(
    r"^\s*(?:(?:#{1,6}\s*)?You said:|(?:#{1,6}\s*)?ChatGPT said:|Edit in canvas|Open in canvas|"
    r"Skip to content|ChatGPT can make mistakes\.?[^\n]*|Searched \d+ sites?)\s*$",
    re.IGNORECASE | re.MULTILINE,
)

# NotebookLM patterns
_NBLM_ICON_RE = re.compile(
    r"\b(?:lockmore_horiz|more_horiz|expand_more|expand_less|keep_pin|"
    r"thumb_up|thumb_down|copy_all|save_note|volume_up|content_copy)\b",
    re.IGNORECASE,
)
_NBLM_STATUS_TURN_RE = re.compile(
    r"^\s*(?:"
    r"Examining the specifics\.{0,3}|"
    r"Parsing the data\.{0,3}|"
    r"Searched (?:Google Drive|your sources).*|"
    r"Organizing [^\n]{3,80}\.{3}\s*|"
    r"Exporting [^\n]{3,80}\.{3}\s*|"
    r"Reviewing [^\n]{3,80}\.{3}\s*|"
    r"Synthesizing [^\n]{3,80}\.{3}\s*|"
    r"Loading [^\n]{3,80}\.{3}\s*"
    r")\s*$",
    re.IGNORECASE,
)

# Antigravity patterns
_AG_TOOL_TRACE_LINE_RE = re.compile(
    r"^\s*(?:"
    r"(?:Ran command|Tool call|Exit code|Command output|Thought for \d+).*|"
    r"(?:Analyzed|Viewed|Edited|Searched|Listed)\s+`?[^\n]{1,120}`?\s*|"
    r"Checking whether the browser subagent can see .*"
    r")\s*$",
    re.IGNORECASE | re.MULTILINE,
)


def _is_valid_canvas_title(title: str) -> bool:
    t = _WS_RE.sub(" ", (title or "").strip())
    if len(t) < 3 or len(t) > 180:
        return False
    if _GARBAGE_CANVAS_RE.match(t):
        return False
    if _CHROME_FAST_TRIGGER_RE.search(t) or (not t.isascii() and _PUA_RE.search(t)):
        return False
    if t.endswith("...") and len(t) < 12:
        return False
    if len(_ALNUM_RE.findall(t)) < 3:
        return False
    return True


def _extract_and_strip_canvases(text: str) -> tuple[str, list[str]]:
    if "[[CANVAS:" not in text:
        return text, []
    found: list[str] = []
    seen: set[str] = set()
    for m in _CANVAS_TAG_RE.finditer(text):
        title = _WS_RE.sub(" ", m.group(1).strip())
        if _is_valid_canvas_title(title):
            k = title.lower()
            if k not in seen:
                seen.add(k)
                found.append(title)
    return _CANVAS_TAG_RE.sub("", text), found


_CHROME_SUBSTR_HINTS: tuple[str, ...] = (
    "account:", " pro", " plus", " ultra", "thinking", "thought for", "not supported",
    "always allow", "export to docs", "share & export", "open in canvas",
    "keep_pin", "thumb_", "unfold_", "expand_more", "expand_less",
    "lockmore_horiz", "more_horiz", "more_vert", "open_in_new", "content_copy",
    "copy_all", "save_note", "volume_up", "pinsave", "copythumb_up",
)


def _universal_cleanup(text: str) -> tuple[str, int]:
    """O(1) frozenset line filter + C-speed substring-guarded inline chrome scrub."""
    if not text:
        return "", 0
    hits = 0
    if not text.isascii():
        text, n_pua = _PUA_RE.subn("", text)
        hits += n_pua

    low_all = text.lower()
    if any(h in low_all for h in _CHROME_SUBSTR_HINTS):
        text, n_in = _UNIVERSAL_CHROME_INLINE_RE.subn("", text)
        hits += n_in

    if "\n" in text:
        kept_lines: list[str] = []
        exact = _EXACT_CHROME_LINES
        for ln in text.split("\n"):
            ls = ln.strip()
            if not ls:
                kept_lines.append("")
                continue
            low = ls.lower()
            if low in exact or _GENERIC_PLAN_BADGE_LINE_RE.match(low):
                hits += 1
                continue
            if low.startswith(("new chat ", "keep_pin", "upgrade to ", "gemini can make mistakes", "chatgpt can make mistakes", "claude can make mistakes")):
                hits += 1
                continue
            kept_lines.append(ln)
        text = "\n".join(kept_lines)
    else:
        low = text.strip().lower()
        if low in _EXACT_CHROME_LINES or _GENERIC_PLAN_BADGE_LINE_RE.match(low):
            return "", hits + 1

    if "\n\n\n" in text:
        text = _MULTI_NL_RE.sub("\n\n", text)
    return text.strip(), hits


_GEM_PERM_BUTTON_RE = re.compile(
    r"^(?:always allow|allow once|allow|deny|cancel|confirm|run|approve|reject)"
    r"(?:\s+(?:always allow|allow once|allow|deny|cancel|confirm|run|approve|reject))*$",
    re.IGNORECASE,
)
_GEM_APPROVAL_CARD_RE = re.compile(
    r"(?:###\s+[^\n]{2,60}\s+)?Let Gemini use\s+\*\*[^*]{1,80}\*\*\?.*?"
    r"(?:Choose to let Gemini take[^\n]*|Always allow|Allow once|$)",
    re.IGNORECASE | re.DOTALL,
)
_GEM_TOOL_TRACE_COMPLETE_RE = re.compile(
    r"^(?:"
    r"[^\n]{0,2600}?(?:Chat Context|Google Docs|Google Drive|Google Search|Web Browser|Workspace|Terminal|[a-z]{3,}[A-Z][a-z]{2,})[^\n]{0,2600}?(?:(?<=[a-zA-Z0-9])|\b)Complete"
    r"|[^\n]{0,600}?[a-z]{3,}Complete"
    r")(?:\s+|$|(?=[A-Z]))",
)
_TITLE_PLATFORM_SUFFIX_RE = re.compile(
    r"\s*[-–—|]\s*(?:Google\s+Gemini|Gemini|Claude|ChatGPT|NotebookLM|Antigravity)\s*$",
    re.IGNORECASE,
)


def normalize_gemini_turn(role: str, text: str) -> tuple[str, str, list[str], int]:
    text, canvases = _extract_and_strip_canvases(text)
    pen = 0
    if role == "user":
        if "you said" in text[:24].lower():
            text = _GEM_YOU_SAID_HDR_RE.sub("", text, count=1)
            text = _GEM_YOU_SAID_INLINE_RE.sub("", text, count=1)
            pen += 1
        cleaned, hits = _universal_cleanup(text)
        if not cleaned or _GEM_PERM_BUTTON_RE.match(cleaned.strip()):
            return role, "", canvases, pen + hits + 2
        return role, cleaned, canvases, pen + hits

    if "Gemini said" in text or "gemini said" in text:
        text, n = _GEM_SAID_DIVIDER_RE.subn("", text)
        pen += n
    if "Canvas" in text or "canvas" in text:
        text, n = _GEM_OPEN_CANVAS_RE.subn("", text)
        pen += n
    # Strip Gemini glued thinking/tool-activity trace ending in "Complete"
    if "Complete" in text[:2800]:
        m_tr = _GEM_TOOL_TRACE_COMPLETE_RE.match(text.lstrip())
        if m_tr:
            text = text.lstrip()[m_tr.end():].lstrip()
            pen += 2
    # Strip Gemini inline tool-approval confirmation cards ("Let Gemini use **...**?")
    if "Let Gemini use" in text:
        text, n_app = _GEM_APPROVAL_CARD_RE.subn("", text)
        pen += n_app * 2

    paras = text.split("\n\n")
    kept: list[str] = []
    for p in paras:
        s = p.strip()
        if not s:
            continue
        if len(s) < 1800 and _GEM_SUBAGENT_POLL_RE.search(s[:350]):
            pen += 2
            continue
        if len(s) < 260 and "\n" not in s and _GEM_STATUS_START_RE.match(s):
            pen += 1
            continue
        if _GEM_STATUS_START_RE.match(s) and _GEM_GLUED_PILL_RE.search(s[:500]):
            pen += 2
            continue
        kept.append(s)

    cleaned, hits = _universal_cleanup("\n\n".join(kept))
    return role, cleaned, canvases, pen + hits


def normalize_claude_turn(role: str, text: str) -> tuple[str, str, list[str], int]:
    text, canvases = _extract_and_strip_canvases(text)
    pen = 0
    if not text.isascii():
        text, n = _CLAUDE_PUA_THINKING_SPLIT_RE.subn("", text)
        pen += n
        if "\uf011" in text[:300]:
            parts = text.split("\uf011", 1)
            if len(parts[0]) < 240 and "\n\n" not in parts[0]:
                after = parts[1].lstrip()
                lines = after.splitlines()
                if len(lines) >= 2 and len(lines[0]) < 160 and not lines[0].startswith("#"):
                    after = "\n".join(lines[1:]).lstrip()
                text = after
                pen += 2
        text, n_pua = _PUA_RE.subn("", text)
        pen += n_pua

    if "not supported" in text:
        text, n = _CLAUDE_UNSUPPORTED_BLOCK_RE.subn("", text)
        pen += n * 2
    if "Allow once" in text:
        text, n = _CLAUDE_PERM_BAR_RE.subn("", text)
        pen += n
    if "Thought for" in text:
        text, n = _CLAUDE_THOUGHT_FOR_RE.subn("", text)
        pen += n
    cleaned, hits = _universal_cleanup(text)
    return role, cleaned, canvases, pen + hits


def normalize_chatgpt_turn(role: str, text: str) -> tuple[str, str, list[str], int]:
    text, canvases = _extract_and_strip_canvases(text)
    pen = 0
    if "said:" in text[:80] or "canvas" in text.lower() or "mistakes" in text.lower() or "Searched " in text:
        text, n_w = _CHATGPT_WRAPPER_RE.subn("", text)
        pen += n_w
    cleaned, hits = _universal_cleanup(text)
    return role, cleaned, canvases, pen + hits


def normalize_notebooklm_turn(role: str, text: str) -> tuple[str, str, list[str], int]:
    text, canvases = _extract_and_strip_canvases(text)
    pen = 0
    if "_" in text:
        text, n_ic = _NBLM_ICON_RE.subn("", text)
        pen += n_ic
    s = text.strip()
    if len(s) < 120 and _NBLM_STATUS_TURN_RE.match(s):
        return role, "", canvases, pen + 2
    lines = [ln for ln in s.splitlines() if not (len(ln) < 120 and _NBLM_STATUS_TURN_RE.match(ln.strip()))]
    cleaned, hits = _universal_cleanup("\n".join(lines).strip())
    if (
        role == "assistant"
        and 8 <= len(cleaned) <= 220
        and "\n" not in cleaned
        and not cleaned.startswith(("#", "-", "*", ">"))
        and (
            cleaned.endswith("?")
            or cleaned[0].islower()
            or re.match(r"^(?:find|list|show|give|tell|what|how|why|who|where|can you|pls|please)\b", cleaned, re.I)
        )
    ):
        role = "user"
    return role, cleaned, canvases, pen + hits


def normalize_antigravity_turn(role: str, text: str) -> tuple[str, str, list[str], int]:
    text, canvases = _extract_and_strip_canvases(text)
    pen = 0
    if role == "assistant" and ("Ran command" in text or "Tool call" in text or "Exit code" in text or "Thought for" in text or "browser subagent" in text):
        text, n_ag = _AG_TOOL_TRACE_LINE_RE.subn("", text)
        pen += n_ag
    cleaned, hits = _universal_cleanup(text)
    return role, cleaned, canvases, pen + hits


def normalize_generic_turn(role: str, text: str) -> tuple[str, str, list[str], int]:
    text, canvases = _extract_and_strip_canvases(text)
    cleaned, hits = _universal_cleanup(text)
    return role, cleaned, canvases, hits


class PlatformNormalizerRegistry:
    """5-Platform dispatchable normalizer registry."""

    _HANDLERS: dict[str, Callable[[str, str], tuple[str, str, list[str], int]]] = {
        "gemini": normalize_gemini_turn,
        "claude": normalize_claude_turn,
        "chatgpt": normalize_chatgpt_turn,
        "notebooklm": normalize_notebooklm_turn,
        "antigravity": normalize_antigravity_turn,
    }

    @classmethod
    def normalize(cls, source: str, role: str, text: str) -> tuple[str, str, list[str], int]:
        src = (source or "").strip().lower()
        fn = cls._HANDLERS.get(src, normalize_generic_turn)
        return fn(role, text)


# ===========================================================================
# 3. 3-Tier Raw-Bypass + Prefix-Shingle + 64-bit SimHash + Sub-Turn Dedup (Attempt 06)
# ===========================================================================

_BYTE_SIGNS: tuple[tuple[int, ...], ...] = tuple(
    tuple(1 if (b & (1 << i)) else -1 for i in range(8))
    for b in range(256)
)


def compute_simhash64(norm_text: str, shingle_k: int = 3, max_shingles: int = 20) -> int:
    """C-speed 64-bit Charikar SimHash via dual zlib.crc32 + 256-entry byte-sign LUT."""
    words = norm_text.split()
    n = len(words)
    if n == 0:
        return 0
    if n < shingle_k:
        shingles = words
    else:
        total_sh = n - shingle_k + 1
        step = max(1, total_sh // max_shingles)
        shingles = [
            f"{words[i]} {words[i + 1]} {words[i + 2]}"
            for i in range(0, total_sh, step)
        ][:max_shingles]

    v = [0] * 64
    crc = zlib.crc32
    lut = _BYTE_SIGNS
    for sh in shingles:
        b = sh.encode("utf-8")
        h1 = crc(b, 0x9E3779B9)
        h2 = crc(b, 0x85EBCA6B)
        s0 = lut[h1 & 0xFF]
        s1 = lut[(h1 >> 8) & 0xFF]
        s2 = lut[(h1 >> 16) & 0xFF]
        s3 = lut[(h1 >> 24) & 0xFF]
        s4 = lut[h2 & 0xFF]
        s5 = lut[(h2 >> 8) & 0xFF]
        s6 = lut[(h2 >> 16) & 0xFF]
        s7 = lut[(h2 >> 24) & 0xFF]
        v[0] += s0[0]; v[1] += s0[1]; v[2] += s0[2]; v[3] += s0[3]
        v[4] += s0[4]; v[5] += s0[5]; v[6] += s0[6]; v[7] += s0[7]
        v[8] += s1[0]; v[9] += s1[1]; v[10] += s1[2]; v[11] += s1[3]
        v[12] += s1[4]; v[13] += s1[5]; v[14] += s1[6]; v[15] += s1[7]
        v[16] += s2[0]; v[17] += s2[1]; v[18] += s2[2]; v[19] += s2[3]
        v[20] += s2[4]; v[21] += s2[5]; v[22] += s2[6]; v[23] += s2[7]
        v[24] += s3[0]; v[25] += s3[1]; v[26] += s3[2]; v[27] += s3[3]
        v[28] += s3[4]; v[29] += s3[5]; v[30] += s3[6]; v[31] += s3[7]
        v[32] += s4[0]; v[33] += s4[1]; v[34] += s4[2]; v[35] += s4[3]
        v[36] += s4[4]; v[37] += s4[5]; v[38] += s4[6]; v[39] += s4[7]
        v[40] += s5[0]; v[41] += s5[1]; v[42] += s5[2]; v[43] += s5[3]
        v[44] += s5[4]; v[45] += s5[5]; v[46] += s5[6]; v[47] += s5[7]
        v[48] += s6[0]; v[49] += s6[1]; v[50] += s6[2]; v[51] += s6[3]
        v[52] += s6[4]; v[53] += s6[5]; v[54] += s6[6]; v[55] += s6[7]
        v[56] += s7[0]; v[57] += s7[1]; v[58] += s7[2]; v[59] += s7[3]
        v[60] += s7[4]; v[61] += s7[5]; v[62] += s7[6]; v[63] += s7[7]

    fp = 0
    for bit, acc in enumerate(v):
        if acc > 0:
            fp |= 1 << bit
    return fp


def _hamming64(a: int, b: int) -> int:
    return (a ^ b).bit_count()


def _simhash_bands(fp: int) -> tuple[tuple[int, int], ...]:
    return (
        (0, fp & 0xFFFF),
        (1, (fp >> 16) & 0xFFFF),
        (2, (fp >> 32) & 0xFFFF),
        (3, (fp >> 48) & 0xFFFF),
    )


def _prefix_shingle_key(norm_text: str, char_len: int = 80) -> str:
    return norm_text[:char_len] if len(norm_text) >= 20 else ""


def _word_prefix_key(norm_text: str, n_words: int = 12) -> str:
    words = norm_text.split(None, n_words)
    return " ".join(words[:n_words]) if len(words) >= 5 else ""


class SimHashSubTurnDeduplicator:
    """3-Tier Raw-Bypass + Prefix-Shingle + 64-bit SimHash + Sub-Turn Echo Deduplicator."""

    def __init__(self, source: str, simhash_max_hamming: int = 5) -> None:
        self.source = source
        self.simhash_max_hamming = simhash_max_hamming
        self.slots: list[dict[str, Any]] = []
        self.inline_canvases: list[dict[str, Any]] = []
        self._seen_canvases: set[str] = set()
        self._exact_idx: dict[tuple[str, int], int] = {}
        self._prefix_char_idx: dict[tuple[str, str], int] = {}
        self._prefix_word_idx: dict[tuple[str, str], int] = {}
        self._lsh_bands: dict[tuple[str, int, int], list[int]] = defaultdict(list)

        self.stats: dict[str, int] = {
            "raw_turns": 0,
            "chrome_dropped": 0,
            "subturn_echoes_removed": 0,
            "exact_merges": 0,
            "prefix_merges": 0,
            "simhash_merges": 0,
            "canonical_upgrades": 0,
            "kept_turns": 0,
        }

    def _dedup_subturn_blocks(self, text: str) -> str:
        """O(P) prefix-keyed sub-turn echo & Selection N collapse."""
        if len(text) < 60:
            return _SELECTION_ECHO_RE.sub("", text, count=1).strip() if "Selection " in text[:40] else text

        if "\n\n" not in text:
            if "\n" not in text:
                return _SELECTION_ECHO_RE.sub("", text, count=1).strip() if "Selection " in text[:40] else text
            lines = text.splitlines()
            if 3 <= len(lines) <= 24:
                kept_lines: list[str] = []
                seen_ln: set[str] = set()
                for ln in lines:
                    clean_ln = _SELECTION_ECHO_RE.sub("", ln, count=1).strip() if "Selection " in ln[:20] else ln
                    nk = _norm(clean_ln[:160])
                    if len(nk) >= 24:
                        if nk in seen_ln:
                            self.stats["subturn_echoes_removed"] += 1
                            continue
                        seen_ln.add(nk)
                    kept_lines.append(clean_ln)
                return "\n".join(kept_lines).strip()
            return _SELECTION_ECHO_RE.sub("", text, count=1).strip() if "Selection " in text[:40] else text

        raw_blocks = text.split("\n\n")
        kept_blocks: list[str] = []
        seen_prefix: set[str] = set()
        for blk in raw_blocks:
            b = _SELECTION_ECHO_RE.sub("", blk, count=1).strip() if "Selection " in blk[:20] else blk.strip()
            if not b:
                continue
            pk = _norm(b[:180])[:80]
            if len(pk) >= 24:
                if pk in seen_prefix:
                    self.stats["subturn_echoes_removed"] += 1
                    continue
                seen_prefix.add(pk)
            kept_blocks.append(b)
        return "\n\n".join(kept_blocks).strip()

    def _index_slot(
        self,
        slot_id: int,
        role: str,
        exact_hash: int,
        pchar: str,
        pword: str,
        sh64: int,
    ) -> None:
        self._exact_idx[(role, exact_hash)] = slot_id
        if pchar:
            self._prefix_char_idx[(role, pchar)] = slot_id
        if pword:
            self._prefix_word_idx[(role, pword)] = slot_id
        if sh64:
            for band_id, chunk in _simhash_bands(sh64):
                bucket = self._lsh_bands[(role, band_id, chunk)]
                if slot_id not in bucket:
                    bucket.append(slot_id)

    def ingest(self, raw_rows: Sequence[tuple[Any, Any, Any, Any]]) -> list[dict[str, Any]]:
        """Ingest (idx, role, bounded_or_blob_text, sql_len) tuples and return deduplicated turns."""
        raw_exact_seen: dict[tuple[str, int, int], int] = {}

        for pos, row in enumerate(raw_rows):
            self.stats["raw_turns"] += 1
            idx = int(row[0]) if row[0] is not None else pos
            orig_role = str(row[1] or "assistant").lower()
            if orig_role == "model":
                orig_role = "assistant"
            raw_val = row[2]
            is_blob = isinstance(raw_val, (bytes, bytearray, memoryview))
            raw_text = _decompress_text(raw_val)
            if is_blob:
                orig_len = len(raw_text)
                if orig_len > 2200:
                    raw_text = _bound_head_tail(raw_text, 2200, 1700, 500)
            else:
                orig_len = int(row[3] or len(raw_text))

            # Tier 0: O(1) raw-clone bypass BEFORE platform normalization
            raw_sig = (
                orig_role,
                orig_len,
                hashlib.blake2b(raw_text.encode("utf-8", errors="ignore"), digest_size=16).digest(),
            )
            if raw_sig in raw_exact_seen:
                self.stats["exact_merges"] += 1
                self.slots[raw_exact_seen[raw_sig]]["dup_count"] += 1
                continue

            role, cleaned, found_canvases, chrome_pen = PlatformNormalizerRegistry.normalize(
                self.source, orig_role, raw_text
            )
            for title in found_canvases:
                ck = title.lower()
                if ck not in self._seen_canvases:
                    self._seen_canvases.add(ck)
                    self.inline_canvases.append({
                        "id": f"inline-{idx}-{len(self.inline_canvases)}",
                        "title": title,
                        "type": "inline_canvas",
                        "excerpt": "",
                        "source_idx": idx,
                    })

            if not cleaned or len(cleaned) < 2:
                self.stats["chrome_dropped"] += 1
                continue

            norm_sample = _norm(cleaned[:800] if len(cleaned) > 800 else cleaned)
            if not norm_sample:
                self.stats["chrome_dropped"] += 1
                continue

            exact_hash = zlib.crc32(f"{norm_sample[:500]}|{len(cleaned)}".encode("utf-8"))
            pchar = _prefix_shingle_key(norm_sample, 80)
            pword = _word_prefix_key(norm_sample, 12)
            quality = float(orig_len) - 180.0 * chrome_pen

            match_slot: int | None = None
            match_kind = ""
            sh64 = 0

            # Tier 1: Exact hash O(1)
            if (role, exact_hash) in self._exact_idx:
                match_slot = self._exact_idx[(role, exact_hash)]
                match_kind = "exact"
            # Tier 2: Prefix-shingle O(1) (streaming/partial DOM clones)
            elif pchar and (role, pchar) in self._prefix_char_idx:
                match_slot = self._prefix_char_idx[(role, pchar)]
                match_kind = "prefix"
            elif pword and (role, pword) in self._prefix_word_idx:
                match_slot = self._prefix_word_idx[(role, pword)]
                match_kind = "prefix"
            else:
                cleaned = self._dedup_subturn_blocks(cleaned)
                if not cleaned:
                    self.stats["chrome_dropped"] += 1
                    continue
                # Tier 3: 4-Band 16-bit LSH over 64-bit Charikar SimHash
                if len(norm_sample) >= 60:
                    sh64 = compute_simhash64(norm_sample, shingle_k=3, max_shingles=8)
                    checked: set[int] = set()
                    for band_id, chunk in _simhash_bands(sh64):
                        for cand_id in self._lsh_bands.get((role, band_id, chunk), ()):
                            if cand_id in checked:
                                continue
                            checked.add(cand_id)
                            cand = self.slots[cand_id]
                            dist = _hamming64(sh64, cand["simhash64"])
                            if dist <= self.simhash_max_hamming:
                                rlen = min(len(cleaned), len(cand["text"])) / max(1, max(len(cleaned), len(cand["text"])))
                                if rlen >= 0.45 or dist <= 2:
                                    match_slot = cand_id
                                    match_kind = "simhash"
                                    break
                        if match_slot is not None:
                            break

            if match_slot is not None:
                if match_kind == "exact":
                    self.stats["exact_merges"] += 1
                elif match_kind == "prefix":
                    self.stats["prefix_merges"] += 1
                else:
                    self.stats["simhash_merges"] += 1

                slot = self.slots[match_slot]
                slot["dup_count"] += 1
                if quality > slot["quality"]:
                    cleaned = self._dedup_subturn_blocks(cleaned)
                    # Remove superseded index entries owned by this slot before re-indexing
                    old_exact = slot.get("_exact_key")
                    if old_exact is not None and self._exact_idx.get(old_exact) == match_slot:
                        del self._exact_idx[old_exact]
                    old_pchar = slot.get("_pchar_key")
                    if old_pchar is not None and self._prefix_char_idx.get(old_pchar) == match_slot:
                        del self._prefix_char_idx[old_pchar]
                    old_pword = slot.get("_pword_key")
                    if old_pword is not None and self._prefix_word_idx.get(old_pword) == match_slot:
                        del self._prefix_word_idx[old_pword]
                    slot["text"] = cleaned
                    slot["orig_len"] = orig_len
                    slot["quality"] = quality
                    if sh64:
                        slot["simhash64"] = sh64
                    slot["norm_prefix"] = pchar or slot["norm_prefix"]
                    slot["_exact_key"] = (role, exact_hash)
                    slot["_pchar_key"] = (role, pchar) if pchar else None
                    slot["_pword_key"] = (role, pword) if pword else None
                    self.stats["canonical_upgrades"] += 1
                    self._index_slot(match_slot, role, exact_hash, pchar, pword, sh64)
            else:
                slot_id = len(self.slots)
                self.slots.append({
                    "idx": idx,
                    "role": role,
                    "text": cleaned,
                    "orig_len": orig_len,
                    "quality": quality,
                    "simhash64": sh64,
                    "norm_prefix": pchar,
                    "dup_count": 0,
                    "_exact_key": (role, exact_hash),
                    "_pchar_key": (role, pchar) if pchar else None,
                    "_pword_key": (role, pword) if pword else None,
                })
                self._index_slot(slot_id, role, exact_hash, pchar, pword, sh64)
                raw_exact_seen[raw_sig] = slot_id

        self.stats["kept_turns"] = len(self.slots)
        return self.slots


# ===========================================================================
# 4. Archetype Strictness Routing (Attempt 07) + 9-Act FSM (Attempt 02)
# ===========================================================================

@dataclass(frozen=True)
class ArchetypeProfile:
    name: str
    extract_decisions: bool
    extract_antigoals: bool
    extract_friction_spikes: bool
    w_header: float
    w_structured: float
    w_canvases_refl: float
    w_keyframes: float
    w_turns: float
    min_bm25f_score: float
    min_shared_terms: int
    cfar_k_sigma: float
    max_keyframes: int
    max_decisions: int
    max_antigoals: int
    max_open_loops: int


ARCHETYPE_PROFILES: dict[str, ArchetypeProfile] = {
    "ENGINEERING_BUILD": ArchetypeProfile(
        name="ENGINEERING_BUILD",
        extract_decisions=True,
        extract_antigoals=True,
        extract_friction_spikes=True,
        w_header=0.14,
        w_structured=0.24,
        w_canvases_refl=0.14,
        w_keyframes=0.18,
        w_turns=0.30,
        min_bm25f_score=0.016,
        min_shared_terms=3,
        cfar_k_sigma=2.5,
        max_keyframes=6,
        max_decisions=5,
        max_antigoals=6,
        max_open_loops=4,
    ),
    "RESEARCH_ITERATIVE": ArchetypeProfile(
        name="RESEARCH_ITERATIVE",
        extract_decisions=True,
        extract_antigoals=True,
        extract_friction_spikes=True,
        w_header=0.14,
        w_structured=0.20,
        w_canvases_refl=0.16,
        w_keyframes=0.22,
        w_turns=0.28,
        min_bm25f_score=0.016,
        min_shared_terms=3,
        cfar_k_sigma=2.5,
        max_keyframes=6,
        max_decisions=4,
        max_antigoals=6,
        max_open_loops=3,
    ),
    "GENERAL_QA": ArchetypeProfile(
        name="GENERAL_QA",
        extract_decisions=False,
        extract_antigoals=False,
        extract_friction_spikes=False,
        w_header=0.18,
        w_structured=0.08,
        w_canvases_refl=0.10,
        w_keyframes=0.16,
        w_turns=0.48,
        min_bm25f_score=0.140,
        min_shared_terms=8,
        cfar_k_sigma=3.5,
        max_keyframes=5,
        max_decisions=0,
        max_antigoals=0,
        max_open_loops=2,
    ),
    "CREATIVE_SHORT": ArchetypeProfile(
        name="CREATIVE_SHORT",
        extract_decisions=False,
        extract_antigoals=False,
        extract_friction_spikes=False,
        w_header=0.20,
        w_structured=0.04,
        w_canvases_refl=0.06,
        w_keyframes=0.00,
        w_turns=0.70,
        min_bm25f_score=0.180,
        min_shared_terms=9,
        cfar_k_sigma=4.0,
        max_keyframes=0,
        max_decisions=0,
        max_antigoals=0,
        max_open_loops=2,
    ),
}

_CODE_DENSITY_RE = re.compile(
    r"```|\b(?:def |class |import |const |function |SELECT |npm |pip |python3? |git |"
    r"sqlite|electron|react|webpack|tsconfig|docker|stdout|stderr|traceback|refactor|"
    r"endpoint|regex|schema|parser|vite|typescript|javascript|css|html|svg|mcp|"
    r"int8|int4|codec|checkpoint|wal\b|integrator)\b|"
    r"\b[a-z_][a-z0-9_]*\.(?:py|js|ts|tsx|jsx|html|css|json|md|sql|svg)\b",
    re.IGNORECASE,
)
_ENG_DENSITY_RE = re.compile(
    r"\b(?:implement|refactor|debug|patch|commit|deploy|build|architecture|pipeline|"
    r"algorithm|benchmark|database|index|query|vector|embedding|component|module|"
    r"script|repo|repository|codebase|button|modal|layout|icon|sprite|shader|"
    r"server|client|bug|fix|broken|crash|error|optimize|extract|segment|workspace|"
    r"canvas|quantization|residual|latency)\b",
    re.IGNORECASE,
)
_RESEARCH_DENSITY_RE = re.compile(
    r"\b(?:framework|matrix|tensor|equation|formula|hypothesis|theorem|proof|axiom|"
    r"ontology|taxonomy|epistem|rubric|survey|grading|scoring|parameter|parameters|"
    r"dialectical|parable|psochic|hegemony|plane|planes|vector\s+field|thermodynamic|"
    r"entropy|physics|value\s+physics|tarot|lenormand|spread|divination|survival\s+needs|"
    r"methodology|innovation|semantic\s+retrieval|goal[- ]seeking)\b",
    re.IGNORECASE,
)





def classify_chat_archetype(
    turns: list[dict[str, Any]],
    orig_n_msgs: int,
    stored_msgs: int,
    canvas_count: int,
) -> tuple[ArchetypeProfile, dict[str, Any]]:
    """O(1)-bounded archetype classifier (zero ID/title hardcoding)."""
    n_clean = len(turns)
    n_user = sum(1 for t in turns if t["role"] == "user")
    n_asst = n_clean - n_user

    sample_parts: list[str] = []
    sample_chars = 0
    step = max(1, n_clean // 10)
    for t in turns[::step]:
        chunk = t["text"][:450]
        sample_parts.append(chunk)
        sample_chars += len(chunk)
        if sample_chars >= 4800:
            break
    sample_text = "\n".join(sample_parts)
    words = max(1, len(sample_text.split()))

    code_hits = len(_CODE_DENSITY_RE.findall(sample_text))
    eng_hits = len(_ENG_DENSITY_RE.findall(sample_text))
    res_hits = len(_RESEARCH_DENSITY_RE.findall(sample_text))

    code_per_1k = round(code_hits * 1000.0 / words, 2)
    eng_per_1k = round(eng_hits * 1000.0 / words, 2)
    res_per_1k = round(res_hits * 1000.0 / words, 2)
    total_chars = sum(len(t["text"]) for t in turns)

    features = {
        "stored_msgs": stored_msgs,
        "clean_turns": n_clean,
        "orig_n_msgs": orig_n_msgs,
        "user_turns": n_user,
        "assistant_turns": n_asst,
        "total_chars": total_chars,
        "canvas_count": canvas_count,
        "code_per_1k": code_per_1k,
        "eng_per_1k": eng_per_1k,
        "res_per_1k": res_per_1k,
    }

    if stored_msgs <= 10 and orig_n_msgs <= 12 and total_chars < 9000 and code_per_1k < 4.0 and res_per_1k < 6.0:
        archetype = "CREATIVE_SHORT"
    elif (
        (code_per_1k >= 6.0 and eng_per_1k >= 10.0)
        or eng_per_1k >= 18.0
        or (canvas_count >= 3 and eng_per_1k >= 10.0)
    ):
        if res_per_1k >= 14.0 and res_per_1k > code_per_1k * 1.4 and eng_per_1k < 20.0:
            archetype = "RESEARCH_ITERATIVE"
        else:
            archetype = "ENGINEERING_BUILD"
    elif (
        res_per_1k >= 5.5
        or (orig_n_msgs >= 35 and (total_chars >= 20000 or eng_per_1k >= 4.0 or canvas_count >= 1 or stored_msgs >= 40))
        or (stored_msgs >= 35 and res_per_1k >= 3.0)
    ):
        archetype = "RESEARCH_ITERATIVE"
    else:
        archetype = "GENERAL_QA"

    return ARCHETYPE_PROFILES[archetype], features


# --- 9-Act Finite-State Machine (PROPOSED -> CANCELLED / LOCKED) ---

_STRONG_REJECTION_RE = re.compile(
    r"\b(?:"
    r"don'?t\s+(?:want|use|add|include|put|do|make|have|keep|break|change|overwrite|remove|delete|clutter|show|repeat)|"
    r"do\s+not\s+(?:want|use|add|include|put|do|make|have|keep|break|change|overwrite|touch)|"
    r"never\s+(?:use|add|do|make|change|remove|overwrite)|"
    r"stop\s+(?:doing|using|adding|making|putting|repeating|breaking|cluttering)|"
    r"not\s+what\s+i|you\s+(?:broke|missed|forgot|removed|deleted|ignored|misunderstood|hallucinated)|"
    r"still\s+(?:broken|not\s+working|failing|wrong|missing|buggy)|"
    r"doesn'?t\s+work|does\s+not\s+work|didn'?t\s+work|not\s+working|don'?t\s+do\s+anything|doesn'?t\s+do\s+anything|"
    r"it\s+broke|is\s+broken|broken\s+again|didn'?t\s+(?:integrate|inegrate|update|save|escape|fix)|"
    r"fuck(?:ing|ed|in)?|unfuck|shit(?:ty)?|bullshit|wtf|ffs|garbage|useless|terrible"
    r")\b",
    re.IGNORECASE,
)

_CORRECTION_RE = re.compile(
    r"\b(?:"
    r"instead\s+of|rather\s+than|avoid\s+\w+|please\s+not\s+have|shouldn'?t\s+be|should\s+not\s+be|"
    r"should\s+be\s+more\s+like|meant\s+to\s+be|need(?:s)?\s+(?:work|to\s+be\s+fixed)|"
    r"revert|undo|rollback|go\s+back\s+to|keep\s+the\s+original|leave\s+\w+\s+alone|"
    r"glaring\s+issues?|contextual\s+drift|named\s+poorly|too\s+many\s+bugs?|"
    r"why\s+did\s+you|what\s+actually\s+changed|is\s+not\s+reversed|not\s+reversed|"
    r"fix\s+(?:all\s+the\s+bugs|this|that|it|the\s+\w+)|pls\s+fix|please\s+fix|"
    r"no[,!.]\s+(?:that'?s|it'?s|not|don'?t|stop)"
    r")\b",
    re.IGNORECASE,
)

_CONFIRMATION_RE = re.compile(
    r"\b(?:"
    r"yes[,!.]?|yep|yeah[,!.]?|awesome|perfect|great|nice|love\s+it|works\s+great|"
    r"working\s+now|that\s+fixed\s+it|that\s+works|much\s+better|spot\s+on|exactly|"
    r"agreed|confirmed|approved|lock\s+(?:it|that)\s+in|let'?s\s+(?:go\s+with|do\s+that|ship\s+it|keep\s+this)|"
    r"sounds\s+good|go\s+ahead|ship\s+it|good\s+job|well\s+done|nailed\s+it"
    r")\b",
    re.IGNORECASE,
)

_USER_DECISION_COMMIT_RE = re.compile(
    r"\b(?:let'?s\s+(?:go\s+with|use|keep|build|lock|implement|switch\s+to|stick\s+with|make\s+it)|"
    r"we(?:'ll|\s+will|\s+should)\s+(?:use|keep|go\s+with|build|stick\s+with|lock)|"
    r"lock\s+in|locked\s+in|final(?:ized|ize)|switch\s+to\s+\w+|keep\s+it\s+as|"
    r"just\s+rename\s+the\s+files)\b",
    re.IGNORECASE,
)

_PROPOSAL_ACTION_RE = re.compile(
    r"\b(?:"
    r"decided\s*:|decided\s+to|we\s+decided\b|must\s+(?:always\s+)?(?:use|keep|store)|we(?:'ll|\s+will|\s+should)\s+(?:use|keep|build|switch\s+to|stick\s+with|lock|adopt|store|route)|"
    r"locked\s+in|adopted|standardized\s+on|switched\s+to|migrated\s+to|configured\s+(?:to|the)|"
    r"architecture\s+uses|now\s+uses|enforced|refactored\s+(?:to|into)|replaced\s+\w+\s+with|"
    r"finalized|established|retained|renamed\s+the|integrated\s+(?:the|into)|"
    r"recommended\s+(?:approach|architecture|strategy|design)|"
    r"will\s+(?:use|keep|store|route)\s+(?:a|an|the|\w+)"
    r")\b",
    re.IGNORECASE,
)

# High-confidence explicit decision signal required before auto-promoting an unconfirmed proposal
_STRONG_DECISION_RE = re.compile(
    r"\b(?:"
    r"decided\s*:|decided\s+to|we\s+decided\b|must\s+(?:always\s+)?(?:use|keep|store|preserve|avoid)|locked\s+in|standardized\s+on|adopted|"
    r"switched\s+to|migrated\s+to|architecture\s+uses|now\s+uses|"
    r"we(?:'ll|\s+will|\s+should)\s+(?:use|keep|switch\s+to|stick\s+with|lock|adopt)|"
    r"recommended\s+(?:approach|architecture|strategy|design)|"
    r"finalized\s+(?:the\s+)?(?:decision|rule|constraint|schema|architecture|design)"
    r")\b",
    re.IGNORECASE,
)

# Reject assistant status announcements, conversational transitions, or heading fragments as "decisions"
_NON_DECISION_NOISE_RE = re.compile(
    r"(?:^(?:"
    r"i(?:'ve|\s+have)\s+(?:fixed|completed|packaged|updated|built|created|verified|finished|run|sent|patched|added)|"
    r"(?:finalized|completed|updated|added|verified|generated|built|created|patched|fixed|implemented|drafted|reviewed|audited)\s+(?:the\s+)?(?:graded|welfare|master|dataset|scorecard|delivery|output|file|canvas|version|report|summary)\b|"
    r"\d+\.\d+\s*[\(\[:—-]|"
    r"q\d+\.q\d+\b|"
    r"all\s+\d+|done[!.]|here(?:'s|\s+is|\s+are)\b|"
    r"so\s+(?:taking|removing|moving|keeping|using)\s+those\b|"
    r"where\s+\w+.*\bstores\b|"
    r"#{1,6}\s+"
    r")|\?\s*$)",
    re.IGNORECASE,
)

_LEADING_BULLET_RE = re.compile(r"^\s*(?:[-*•]+|\d+[.)])\s+")
_LATEX_INLINE_RE = re.compile(r"\$\$?[^$]{1,80}\$\$?")
_EMPTY_PARENS_RE = re.compile(r"\(\s*[,;:.\s]*\)")
_DANGLING_TAIL_RE = re.compile(r"(?:\bvs\.|\be\.g\.|\bi\.e\.|\($|\[$|:\s*$)", re.IGNORECASE)

# Informational question vs actionable pending task/blocker
_ACTIONABLE_USER_LOOP_RE = re.compile(
    r"\b(?:"
    r"can\s+you\s+(?:fix|build|add|update|implement|extract|refactor|make|create|test|verify|patch|ship|wire)|"
    r"could\s+you\s+(?:fix|build|add|update|implement|extract|refactor|patch)|"
    r"pls\s+(?:fix|extract|add|update|build|patch|check)|please\s+(?:fix|extract|add|update|build|patch|check)|"
    r"still\s+need\s+to|next\s+step|todo\b|remaining\b|pending\b|blocked\s+by|haven'?t\s+yet|"
    r"needs?\s+to\s+be\s+(?:tested|verified|implemented|fixed|benchmarked|wired)"
    r")\b",
    re.IGNORECASE,
)

_BLOCKER_RE = re.compile(
    r"\b(?:"
    r"todo\s*:|to\s+do\s*:|still\s+need\s+to|remaining\s+(?:work|tasks?|issues?|items?)|"
    r"pending\s+(?:verification|implementation|fix|review|benchmark)|"
    r"next\s+step\s*:|blocked\s+by|unresolved|haven'?t\s+yet|"
    r"needs?\s+to\s+be\s+(?:tested|verified|implemented|fixed|benchmarked|wired)"
    r")\b",
    re.IGNORECASE,
)

_OPEN_LOOP_USER_REQ_RE = re.compile(
    r"(?:\?\s*$|\b(?:can\s+you\s+(?:fix|build|add|update|check|implement|extract|refactor|make|create|test|verify)|"
    r"could\s+you\s+(?:fix|build|add|update|check|implement|extract|refactor)|"
    r"pls\s+(?:fix|extract|add|update|build|check)|please\s+(?:fix|extract|add|update|build|check)|"
    r"still\s+need\s+to|next\s+step|todo\b|remaining\b|pending\b)\b)",
    re.IGNORECASE,
)

_USER_DIRECTIVE_RE = re.compile(
    r"\b(?:build|implement|add|create|refactor|optimize|extract|split|merge|wire|deploy|"
    r"test|run|benchmark|fix|design|update|make\s+sure|ensure|enforce)\b",
    re.IGNORECASE,
)


@dataclass
class ProposalRecord:
    prop_id: int
    turn_idx: int
    summary: str
    status: str = "PROPOSED"  # PROPOSED | LOCKED | CANCELLED
    cancelled_by_idx: Optional[int] = None
    locked_by_idx: Optional[int] = None


@dataclass
class StateTransition:
    turn_idx: int
    role: str
    act: str
    event: str
    detail: str


@dataclass
class FSMResult:
    original_goal: str
    session_mode: str
    locked_decisions: list[str] = field(default_factory=list)
    anti_goals: list[str] = field(default_factory=list)
    open_loops: list[str] = field(default_factory=list)
    turn_acts: list[dict[str, Any]] = field(default_factory=list)
    state_transitions: list[dict[str, Any]] = field(default_factory=list)
    act_counts: dict[str, int] = field(default_factory=dict)


_TOOL_OR_CODE_NOISE_RE = re.compile(
    r"(?:^\s*\d+[:\s]+\d+\s+\S|^\s*\d+:\s+(?:def |class |import |from |if |for |return |self\.|model_list:)"
    r"|^===\s+\S|^Found \d+ files\b|^Traceback \(most recent|^\[(?:tool_result|GEMINI)\]|^-rw-r--r--|\{\"error\":)",
    re.MULTILINE,
)


def _is_tool_or_code_noise(text: str) -> bool:
    """Detect claude-code tool stdout / line-numbered code dumps logged under role='user'."""
    t = (text or "").strip()
    if not t:
        return True
    if _TOOL_OR_CODE_NOISE_RE.search(t[:400]):
        return True
    lines = t.splitlines()[:12]
    num_pref = sum(1 for ln in lines if re.match(r"^\s*\d{1,5}(?::|\s{1,3}\S)", ln))
    if len(lines) >= 3 and num_pref >= 2:
        return True
    return False


def _clean_excerpt(text: str, max_chars: int = 200, soften: bool = True) -> str:
    """Fast excerpt cleaner for ALREADY chrome-scrubbed turn text."""
    s = text or ""
    if "```" in s:
        s = _CODE_BLOCK_RE.sub(" ", s)
    if "http" in s or "www." in s:
        s = _URL_RE.sub("", s)
    if "](" in s:
        s = _MD_LINK_RE.sub(r"\1", s)
    if "$" in s:
        s = _LATEX_INLINE_RE.sub("", s)
        s = _EMPTY_PARENS_RE.sub("", s)
    s = _MD_SYNTAX_RE.sub("", s)
    s = _LEADING_BULLET_RE.sub("", s.strip())
    if soften:
        s = _soften_profanity(s)
    return _truncate(s, max_chars)


def _split_sentences(text: str) -> list[str]:
    return [p.strip() for p in _SENT_SPLIT_RE.split(text or "") if p.strip()]


def _strip_closing_offers(text: str) -> str:
    if not text:
        return ""
    low = text.lower()
    if not ("want " in low or "would you" in low or "shall i" in low or "should i" in low or "let me know" in low or "did one of" in low):
        return text
    if not _CLOSING_OFFER_RE.search(text):
        return text
    sents = _split_sentences(text[:1800])
    return " ".join(s for s in sents if not _CLOSING_OFFER_RE.search(s)).strip()


_COMPLETION_RESOLUTION_RE = re.compile(
    r"\b(?:done\b|implemented|verified|shipped|resolved|fixed|completed|patched|packaged|updated|added|built|"
    r"all\s+(?:\d+\s+)?unit\s+tests\s+pass(?:ed)?|already\s+(?:fixed|done|implemented))\b",
    re.IGNORECASE,
)


def _is_fragment_or_heading(s: str) -> bool:
    raw = (s or "").strip()
    if not raw:
        return True
    if raw.startswith("#"):
        return True
    if raw.count("(") != raw.count(")") or raw.count("[") != raw.count("]"):
        return True
    if _DANGLING_TAIL_RE.search(raw):
        return True
    # Heading-like short title without terminal punctuation and mostly Title Case
    words = raw.split()
    if len(words) <= 8 and raw[-1] not in ".!?" and sum(1 for w in words if w[:1].isupper()) >= max(3, int(len(words) * 0.65)):
        return True
    return False


def _extract_proposal_sentence(text: str) -> str:
    window = text[:1200]
    if not _PROPOSAL_ACTION_RE.search(window):
        return ""
    for s in _split_sentences(window):
        s_strip = s.strip()
        if len(s_strip) < 26:
            continue
        if "|" in s_strip and (s_strip.startswith("|") or s_strip.count("|") >= 2):
            continue
        if _is_fragment_or_heading(s_strip):
            continue
        if _NON_DECISION_NOISE_RE.search(s_strip):
            continue
        if _TABLE_OR_FLAWED_RE.search(s_strip) or _CLOSING_OFFER_RE.search(s_strip) or _CODE_DUMP_RE.search(s_strip):
            continue
        if _PROPOSAL_ACTION_RE.search(s_strip):
            cleaned = _clean_excerpt(s_strip, 185, soften=True)
            if (
                len(cleaned) >= 24
                and not _is_fragment_or_heading(cleaned)
                and not _NON_DECISION_NOISE_RE.search(cleaned)
                and not _TABLE_OR_FLAWED_RE.search(cleaned)
                and not _PROFANITY_CHECK_RE.search(cleaned)
            ):
                return cleaned
    return ""


def _extract_blocker_sentence(text: str) -> str:
    window = text[:1050]
    if not _BLOCKER_RE.search(window):
        return ""
    for s in _split_sentences(window):
        if len(s) < 20 or len(s) > 260:
            continue
        if _CLOSING_OFFER_RE.search(s) or _TABLE_OR_FLAWED_RE.search(s) or _CODE_DUMP_RE.search(s):
            continue
        if _BLOCKER_RE.search(s):
            cleaned = _clean_excerpt(s, 180, soften=True)
            if len(cleaned) >= 18 and not _CLOSING_OFFER_RE.search(cleaned) and not _PROFANITY_CHECK_RE.search(cleaned):
                return cleaned
    return ""


def _near_dup_in_list(cand: str, existing: Sequence[str]) -> bool:
    nk = _near_dup_key(cand, 65)
    if not nk:
        return True
    c_toks = set(_TOKEN_RE.findall(cand.lower())) - ALL_STOPS
    for ex in existing:
        if _near_dup_key(ex, 65) == nk:
            return True
        e_toks = set(_TOKEN_RE.findall(ex.lower())) - ALL_STOPS
        if c_toks and e_toks:
            jacc = len(c_toks & e_toks) / max(1, len(c_toks | e_toks))
            if jacc >= 0.62:
                return True
    return False


# CNC-07: Phatic / conversational filler filter (never waste keyframes or spawn fake open loops)
_PHATIC_WORDS: frozenset[str] = frozenset({
    "haha", "hahaha", "hehe", "lol", "lmao", "rofl", "ok", "okay", "k", "kk",
    "cool", "nice", "great", "awesome", "sweet", "neat", "thanks", "thank", "thx",
    "ty", "cheers", "mate", "yeah", "yea", "yep", "yup", "nope", "nah", "wow",
    "whoa", "hmm", "hmmm", "uh", "uhh", "um", "umm", "brb", "afk", "lgtm",
    "gotcha", "understood", "roger", "ack", "hi", "hello", "hey", "yo", "sup",
    "bye", "goodbye", "cya", "sure", "alright", "right", "oh", "ah", "aha",
    "yay", "good", "fine", "sounds", "makes", "sense", "fair", "enough",
    "noice", "dope", "sick", "word", "bet", "np", "yw", "welcome", "please",
    "a", "to", "me", "it", "all", "no", "worries", "problem", "lot", "you", "i",
})
_PHATIC_EXACT_PHRASES: frozenset[str] = frozenset({
    "ok cool", "okay cool", "sounds good", "makes sense", "thank you", "thanks a lot",
    "got it", "all good", "no worries", "no problem", "fair enough", "looks good",
    "looks good to me", "see you", "talk soon", "good morning", "good afternoon",
    "good evening", "good night",
})


def is_phatic_utterance(text: str) -> bool:
    """CNC-07: Detect pure conversational filler/acknowledgments."""
    cleaned = re.sub(r"[^\w\s]", " ", (text or "").lower()).strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    if not cleaned:
        return True
    if cleaned in _PHATIC_EXACT_PHRASES:
        return True
    words = cleaned.split()
    return bool(words) and len(words) <= 6 and all(w in _PHATIC_WORDS for w in words)


# CNC-04: Modality & Commitment Guard (prevents hypotheticals / quoted speech from falsely cancelling rules)
_CNC04_INTERROGATIVE_PREFIX_RE = re.compile(
    r"^\s*(?:what if|should we|could we|would it|would we|why not|is it better|"
    r"might we|what about|how about|is it possible|should i)\b",
    re.IGNORECASE,
)
_CNC04_HYPOTHETICAL_RE = re.compile(
    r"\b(?:hypothetically|suppose|imagine|what if|in theory|let's say|"
    r"lets say|pretend|counterfactual|thought experiment|maybe we|"
    r"perhaps we|what would happen if)\b",
    re.IGNORECASE,
)
_CNC04_ATTRIBUTION_RE = re.compile(
    r"\b(?:said|claimed|argued|thinks|suggested|according to|wrote that|asked if|wonders if)\b",
    re.IGNORECASE,
)
_CNC04_QUOTED_TEXT_RE = re.compile(r'["\u201c\u201d].*?["\u201c\u201d]')


def check_flip_modality(statement: str) -> tuple[bool, list[str]]:
    """CNC-04 Modality Guard: Returns (allowed, veto_reasons) for rule cancellation."""
    text = (statement or "").strip()
    vetoes: list[str] = []
    if _CNC04_INTERROGATIVE_PREFIX_RE.search(text):
        vetoes.append("interrogative_prefix")
    if _CNC04_HYPOTHETICAL_RE.search(text):
        vetoes.append("hypothetical_or_conditional_irrealis")
    if _CNC04_ATTRIBUTION_RE.search(text):
        vetoes.append("reported_or_attributed_speech")
    elif _CNC04_QUOTED_TEXT_RE.search(text) and len(text.split()) <= 16:
        quoted = " ".join(_CNC04_QUOTED_TEXT_RE.findall(text)).lower()
        if any(neg in quoted for neg in ("not", "never", "don't", "dont", "avoid", "stop")):
            vetoes.append("quoted_negation")
    return (len(vetoes) == 0), vetoes


class DialogueActStateMachine:
    """Single-pass 9-Act Finite-State Transition Ledger gated by ArchetypeProfile."""

    def __init__(self, turns: Sequence[dict[str, Any]], profile: ArchetypeProfile) -> None:
        self.turns = list(turns)
        self.profile = profile

    def run(self) -> FSMResult:
        workstream_mode = self.profile.extract_decisions
        session_mode = "WORKSTREAM" if workstream_mode else "EXPLANATION_QA"

        original_goal = ""
        proposals: list[ProposalRecord] = []
        locked_decisions: list[str] = []
        anti_goals: list[str] = []
        # Track open loops with metadata: (text, is_info_question, turn_pos)
        open_loop_records: list[tuple[str, bool, int]] = []
        turn_acts: list[dict[str, Any]] = []
        transitions: list[StateTransition] = []
        act_counts: Counter[str] = Counter()

        def _loop_texts() -> list[str]:
            return [r[0] for r in open_loop_records]

        n_turns = len(self.turns)
        tail_start = max(0, n_turns - 10)

        for pos, turn in enumerate(self.turns):
            idx = turn["idx"]
            role = turn["role"]
            text = turn["text"]

            if not text or len(text) < 2:
                act_counts["CHROME"] += 1
                continue

            open_props = [p for p in proposals if p.status == "PROPOSED"]

            if role == "user":
                head = text[:1600]
                if is_phatic_utterance(head):
                    act_counts["PHATIC"] += 1
                    turn_acts.append({"idx": idx, "role": role, "act": "PHATIC", "severity": 0.0})
                    continue
                modality_ok, _modality_vetoes = check_flip_modality(head[:360])
                has_profanity = bool(_PROFANITY_CHECK_RE.search(head))
                if workstream_mode and _STRONG_REJECTION_RE.search(head) and (modality_ok or has_profanity):
                    act = "REJECTION"
                    sev = 0.92 if has_profanity else 0.78
                elif workstream_mode and _CORRECTION_RE.search(head) and (modality_ok or has_profanity):
                    act = "CORRECTION"
                    sev = 0.72
                elif not original_goal and len(head) >= 8:
                    act = "GOAL"
                    sev = 0.0
                elif workstream_mode and open_props and _CONFIRMATION_RE.search(head) and not _BLOCKER_RE.search(head):
                    act = "CONFIRMATION"
                    sev = 0.0
                elif workstream_mode and _BLOCKER_RE.search(head):
                    act = "BLOCKER"
                    sev = 0.62
                elif workstream_mode and _USER_DIRECTIVE_RE.search(head):
                    act = "GOAL"
                    sev = 0.0
                else:
                    act = "EXPLANATION"
                    sev = 0.0

                act_counts[act] += 1
                turn_acts.append({"idx": idx, "role": role, "act": act, "severity": round(sev, 2)})

                if act in ("GOAL", "EXPLANATION"):
                    if act == "GOAL" and not original_goal:
                        original_goal = _clean_excerpt(head, 240, soften=True)
                        transitions.append(StateTransition(idx, role, act, "GOAL_SET", original_goal[:120]))
                    # Direct user decision commitment (e.g. "let's use X", "switch to Y")
                    if workstream_mode and _USER_DECISION_COMMIT_RE.search(head) and not _TABLE_OR_FLAWED_RE.search(head):
                        u_dec = _clean_excerpt(head, 180, soften=True)
                        if u_dec and not _PROFANITY_CHECK_RE.search(u_dec) and not _near_dup_in_list(u_dec, locked_decisions):
                            locked_decisions.append(f"[U] {u_dec}")
                            transitions.append(StateTransition(idx, role, act, "USER_DECISION_LOCKED", u_dec[:100]))
                elif act in ("REJECTION", "CORRECTION"):
                    if open_props:
                        latest = open_props[-1]
                        latest.status = "CANCELLED"
                        latest.cancelled_by_idx = idx
                        transitions.append(
                            StateTransition(idx, role, act, f"PROPOSAL#{latest.prop_id}:PROPOSED->CANCELLED", latest.summary[:80])
                        )
                    if self.profile.extract_antigoals and len(anti_goals) < self.profile.max_antigoals:
                        clean_u = _clean_excerpt(head, 185, soften=True)
                        if (
                            clean_u
                            and not _is_tool_or_code_noise(head)
                            and not _is_tool_or_code_noise(clean_u)
                            and not _PROFANITY_CHECK_RE.search(clean_u)
                            and not _near_dup_in_list(clean_u, anti_goals)
                        ):
                            anti_goals.append(f"[U] Avoid / Fix: {clean_u}")
                elif act == "CONFIRMATION":
                    latest = open_props[-1]
                    latest.status = "LOCKED"
                    latest.locked_by_idx = idx
                    transitions.append(
                        StateTransition(idx, role, act, f"PROPOSAL#{latest.prop_id}:PROPOSED->LOCKED", latest.summary[:120])
                    )
                    if not _near_dup_in_list(latest.summary, locked_decisions):
                        locked_decisions.append(latest.summary)
                elif act == "BLOCKER":
                    blk = _clean_excerpt(head, 180, soften=True)
                    if blk and not _CLOSING_OFFER_RE.search(blk) and not _near_dup_in_list(blk, _loop_texts()):
                        open_loop_records.append((f"[U] {blk}", False, pos))
                        transitions.append(StateTransition(idx, role, act, "BLOCKER_OPENED", blk[:100]))

                # Capture genuine tail user open requests/questions in workstream chats
                if (
                    workstream_mode
                    and pos >= tail_start
                    and _OPEN_LOOP_USER_REQ_RE.search(head)
                    and not _CLOSING_OFFER_RE.search(head)
                ):
                    cand = _clean_excerpt(head, 175, soften=True)
                    is_actionable = bool(_ACTIONABLE_USER_LOOP_RE.search(head))
                    is_info_q = (not is_actionable) and ("?" in head)
                    if (
                        len(cand) >= 18
                        and not _PROFANITY_CHECK_RE.search(cand)
                        and not _CLOSING_OFFER_RE.search(cand)
                        and not _near_dup_in_list(cand, _loop_texts())
                    ):
                        open_loop_records.append((f"[U] {cand}", is_info_q, pos))

            else:
                # Assistant turn (single scan!)
                head = text[:1800]
                if len(text) < 420 and _CLOSING_OFFER_RE.search(text):
                    non_offer = _strip_closing_offers(text)
                    if len(non_offer) < 35:
                        act_counts["OFFER"] += 1
                        turn_acts.append({"idx": idx, "role": role, "act": "OFFER", "severity": 0.0})
                        transitions.append(StateTransition(idx, role, "OFFER", "OFFER_IGNORED", "assistant closing offer suppressed"))
                        continue

                if not workstream_mode:
                    act_counts["EXPLANATION"] += 1
                    turn_acts.append({"idx": idx, "role": role, "act": "EXPLANATION", "severity": 0.0})
                    continue

                non_offer = _strip_closing_offers(head)
                if open_loop_records:
                    substantive_reply = len(non_offer.strip()) >= 90
                    has_completion = bool(_COMPLETION_RESOLUTION_RE.search(non_offer[:1500]))
                    comp_toks = set(_TOKEN_RE.findall(non_offer[:1500].lower())) - ALL_STOPS
                    kept_records: list[tuple[str, bool, int]] = []
                    for lp, is_info_q, lp_pos in open_loop_records:
                        # 1. Informational user questions are resolved by a substantive assistant reply right after
                        if is_info_q and substantive_reply and pos > lp_pos:
                            transitions.append(StateTransition(idx, role, "RESOLUTION", "QUESTION_ANSWERED", lp[:80]))
                            continue
                        # 2. Actionable requests/blockers resolve when a completion signal overlaps their topic
                        if has_completion and comp_toks:
                            lp_toks = set(_TOKEN_RE.findall(lp.lower())) - ALL_STOPS
                            ov = len(lp_toks & comp_toks)
                            if ov >= 2 or (lp_toks and ov / len(lp_toks) >= 0.35):
                                transitions.append(StateTransition(idx, role, "RESOLUTION", "OPEN_LOOP_RESOLVED", lp[:80]))
                                continue
                        kept_records.append((lp, is_info_q, lp_pos))
                    open_loop_records = kept_records
                prop_text = _extract_proposal_sentence(non_offer)
                blk_text = _extract_blocker_sentence(non_offer)

                if prop_text:
                    act_counts["PROPOSAL"] += 1
                    turn_acts.append({"idx": idx, "role": role, "act": "PROPOSAL", "severity": 0.0})
                    rec = ProposalRecord(prop_id=len(proposals) + 1, turn_idx=idx, summary=prop_text)
                    proposals.append(rec)
                    transitions.append(StateTransition(idx, role, "PROPOSAL", "PROPOSAL_OPENED", prop_text[:120]))
                    if blk_text and not _CLOSING_OFFER_RE.search(blk_text) and not _near_dup_in_list(blk_text, _loop_texts()):
                        open_loop_records.append((blk_text, False, pos))
                        transitions.append(StateTransition(idx, role, "BLOCKER", "BLOCKER_OPENED", blk_text[:100]))
                elif blk_text:
                    act_counts["BLOCKER"] += 1
                    turn_acts.append({"idx": idx, "role": role, "act": "BLOCKER", "severity": 0.0})
                    if not _CLOSING_OFFER_RE.search(blk_text) and not _near_dup_in_list(blk_text, _loop_texts()):
                        open_loop_records.append((blk_text, False, pos))
                        transitions.append(StateTransition(idx, role, "BLOCKER", "BLOCKER_OPENED", blk_text[:100]))
                else:
                    act_counts["EXPLANATION"] += 1
                    turn_acts.append({"idx": idx, "role": role, "act": "EXPLANATION", "severity": 0.0})

        if not original_goal and self.turns:
            first_u = next((t for t in self.turns if t["role"] == "user"), None)
            seed = first_u["text"] if first_u else self.turns[0]["text"]
            original_goal = _clean_excerpt(seed, 240, soften=True)

        # Rank explicit/confirmed decisions most-recent-first so stale turn-3 choices never bury active ones
        final_decisions: list[str] = []
        for dec in reversed(locked_decisions):
            if len(final_decisions) >= self.profile.max_decisions:
                break
            if not _near_dup_in_list(dec, final_decisions):
                final_decisions.append(dec)

        # Backfill only with recent uncancelled HIGH-CONFIDENCE architectural decisions (never generic prose)
        if workstream_mode and len(final_decisions) < self.profile.max_decisions:
            uncancelled = [p for p in proposals if p.status == "PROPOSED"]
            for p in reversed(uncancelled):
                if len(final_decisions) >= self.profile.max_decisions:
                    break
                if (
                    _STRONG_DECISION_RE.search(p.summary)
                    and not _NON_DECISION_NOISE_RE.search(p.summary)
                    and not _TABLE_OR_FLAWED_RE.search(p.summary)
                    and not _near_dup_in_list(p.summary, final_decisions)
                ):
                    final_decisions.append(p.summary)

        # Unanswered trailing user question / request -> genuine open loop
        if self.turns and self.turns[-1]["role"] == "user":
            last_u = self.turns[-1]["text"]
            if "?" in last_u or _BLOCKER_RE.search(last_u) or _USER_DIRECTIVE_RE.search(last_u):
                cand = _clean_excerpt(last_u, 180, soften=True)
                if cand and not _CLOSING_OFFER_RE.search(cand) and not _near_dup_in_list(cand, _loop_texts()):
                    open_loop_records.append((f"[U] {cand}", False, len(self.turns) - 1))

        # Keep most-recent unresolved loops first
        open_loops: list[str] = []
        for lp, _is_q, _pos in reversed(open_loop_records):
            if len(open_loops) >= self.profile.max_open_loops:
                break
            if not _near_dup_in_list(lp, open_loops):
                open_loops.append(lp)

        return FSMResult(
            original_goal=original_goal,
            session_mode=session_mode,
            locked_decisions=final_decisions[: self.profile.max_decisions],
            anti_goals=anti_goals[: self.profile.max_antigoals],
            open_loops=open_loops[: self.profile.max_open_loops],
            turn_acts=turn_acts,
            state_transitions=[
                {
                    "idx": tr.turn_idx,
                    "role": tr.role,
                    "act": tr.act,
                    "event": tr.event,
                    "detail": tr.detail,
                }
                for tr in transitions[:20]
            ],
            act_counts=dict(act_counts),
        )


# ===========================================================================
# 5. 3-Field BM25F + Guard-Band OS-CFAR Cross-Session Linker (Attempt 04)
# ===========================================================================

WORKFLOW_HUB_STOPS: frozenset[str] = frozenset({
    "chat", "chats", "code", "file", "files", "update", "updated", "fix", "fixed",
    "bug", "bugs", "issue", "issues", "test", "tests", "testing", "project", "work",
    "working", "help", "question", "answer", "make", "build", "create", "created",
    "use", "using", "need", "needs", "want", "thing", "things", "stuff", "turn",
    "turns", "message", "messages", "response", "session", "continue", "summary",
    "assistant", "user", "gemini", "claude", "chatgpt", "antigravity", "notebooklm",
    "step", "steps", "next", "check", "look", "change", "changes", "new", "good",
    "great", "just", "also", "really", "actually", "please", "thanks", "model",
    "prompt", "prompts", "system", "systems", "data", "script", "error", "errors",
    "problem", "solution", "agent", "agents", "subagent", "subagents", "cookoff",
    "cook-off", "canvas", "canvases", "phase", "phases", "verify", "verified",
    "verification", "verificative", "generative", "alien-domain", "dossier", "dossiers",
    "workflow", "workflows", "iterate", "iteration", "iterations", "track", "tracks",
    "round", "rounds", "builder", "builders", "competitor", "competitors", "improver",
    "improvers", "visionary", "tournament", "synthesis", "synthesizer", "benchmark",
    "benchmarking", "audit", "audits", "deliverable", "deliverables", "artifact",
    "artifacts", "checklist", "playbook", "baseline", "baselines", "parable",
    "dialectical", "plain-english", "interesting-new", "new-interesting",
    "keep_pin", "save_note", "thumb_up", "thumb_down", "content_copy", "copythumb_up",
    "pinsave", "unfold_more", "unfold_less", "expand_more", "expand_less", "more_vert",
    "open_in_new", "lockmore_horiz", "more_horiz", "copy_all", "volume_up",
    "google", "account", "thinking", "thought", "waiting_for_subagents",
})

LATEX_CODE_STOPS: frozenset[str] = frozenset({
    "mathbf", "mathrm", "mathcal", "mathbb", "textbf", "textit", "text", "frac",
    "sqrt", "left", "right", "cdot", "times", "alpha", "beta", "gamma", "delta",
    "epsilon", "theta", "lambda", "sigma", "omega", "tau", "approx", "equiv", "infty",
    "partial", "nabla", "forall", "exists", "hline", "begin", "end", "aligned", "array",
    "nbsp", "quot", "href", "http", "https", "www", "com", "org", "net", "json",
    "html", "css", "div", "span", "python", "return", "import", "class", "self",
    "float", "dict", "list", "true", "false", "none", "null", "def", "str", "int",
})

COMMON_ENGLISH_STOPS: frozenset[str] = frozenset({
    "the", "and", "for", "that", "this", "with", "from", "are", "was", "were",
    "have", "has", "had", "not", "but", "you", "your", "can", "will", "all",
    "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
    "used", "into", "more", "when", "what", "how", "why", "where", "which", "who",
    "whom", "whose", "their", "there", "they", "them", "then", "than", "only",
    "like", "made", "wants", "should", "would", "could", "does", "did", "done",
    "been", "being", "each", "other", "others", "some", "such", "very", "much",
    "many", "most", "over", "under", "about", "above", "below", "between", "after",
    "before", "through", "during", "without", "within", "along", "across", "behind",
    "beyond", "out", "off", "down", "now", "first", "last", "same", "different",
    "both", "any", "every", "still", "even", "well", "way", "ways", "works", "time",
    "times", "part", "parts", "case", "cases", "point", "points", "said", "says",
    "say", "get", "gets", "got", "give", "given", "gives", "take", "takes", "took",
    "taken", "keep", "keeps", "kept", "see", "seen", "looks", "looking", "find",
    "found", "know", "known", "think", "come", "comes", "came", "going", "goes",
    "went", "gone", "let", "lets", "put", "set", "sets", "run", "runs", "running",
    "try", "tries", "tried", "show", "shows", "shown", "tell", "told", "ask",
    "asked", "helps", "helped", "best", "better", "bad", "worse", "worst", "high",
    "higher", "highest", "low", "lower", "lowest", "big", "bigger", "small",
    "smaller", "long", "longer", "short", "shorter", "old", "older", "full", "real",
    "literally", "basically", "simply", "clearly", "purely", "strictly", "directly",
    "already", "always", "never", "often", "sometimes", "usually", "here", "while",
    "against", "around", "back", "top", "bottom", "start", "open", "close", "closed",
    "name", "named", "wrote", "write", "writing", "read", "reading", "something",
    "anything", "everything", "nothing", "someone", "anyone", "everyone", "people",
    "person", "place", "places", "world", "life", "day", "days", "year", "years",
    "month", "months", "week", "weeks", "changed", "move", "moves", "moved",
    "turned", "call", "called", "calls", "line", "lines", "word", "words", "form",
    "forms", "kind", "sort", "type", "types", "level", "levels", "order", "state",
    "states", "value", "values", "number", "numbers", "result", "results", "checked",
    "checks", "tested", "built", "building", "creating", "add", "added", "adding",
    "remove", "removed", "fixing", "problems", "questions", "answers", "note",
    "notes", "example", "examples", "detail", "details", "info", "information",
    "current", "currently", "existing", "instead", "rather", "however", "therefore",
    "because", "since", "although", "though", "whether", "unless", "until", "yet",
    "again", "once", "twice", "else", "maybe", "perhaps", "likely", "unlikely",
    "possible", "possibly", "probably", "might", "must", "may", "shall", "able",
    "unable", "sure", "certain", "clear", "simple", "hard", "easy", "fast", "slow",
    "large", "little", "own", "single", "multiple", "several", "various", "specific",
    "general", "main", "major", "minor", "key", "core", "base", "basic", "standard",
    "common", "normal", "regular", "special", "final", "initial", "original",
    "actual", "exact", "total", "average", "mean", "median", "min", "max", "count",
    "size", "length", "rate", "ratio", "score", "scores", "version", "versions",
    "option", "options", "choice", "choices", "item", "items", "section", "sections",
    "stage", "stages", "plan", "plans", "goal", "goals", "task", "tasks", "idea",
    "ideas", "concept", "concepts", "approach", "method", "methods", "process",
    "processes", "models", "tool", "tools", "rule", "rules", "mode", "modes", "view",
    "views", "page", "pages", "table", "tables", "row", "rows", "column", "columns",
    "field", "fields", "group", "groups", "team", "teams", "users", "output",
    "outputs", "input", "inputs", "source", "sources", "target", "targets", "link",
    "links", "match", "matches", "matched", "our", "its", "his", "her", "she", "him",
    "dont", "cant", "wont", "thats", "theres", "whats", "youre", "theyre", "yeah",
    "yea", "yep", "nope", "yes", "okay", "ok", "idk", "pls", "right", "mean",
    "means", "meant", "seems", "seem", "seemed", "feel", "feels", "felt", "pretty",
    "quite", "almost", "enough", "whole", "entire", "towards", "toward", "bit",
    "man", "human", "research", "long-term", "short-term", "high-level", "low-level",
    "real-time", "well-known", "term",
    "fuck", "fucking", "fucked", "shit", "shitty", "bullshit", "crap", "wtf", "ffs",
    "damn", "bitch", "asshole", "bastard", "unfuck",
})

ALL_STOPS: frozenset[str] = WORKFLOW_HUB_STOPS | LATEX_CODE_STOPS | COMMON_ENGLISH_STOPS

_TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_\-]{2,}")
_PURE_NUM_RE = re.compile(r"^\d+([./\-]\d+)*$")
_LATEX_CMD_RE = re.compile(r"\\[a-zA-Z]+")
_CAMEL_SPLIT_RE = re.compile(r"(?<=[a-z])(?=[A-Z])")

BM25F_K1: float = 1.2
BM25F_W_TITLE: float = 3.0
BM25F_B_TITLE: float = 0.25
BM25F_W_ENTITY: float = 2.2
BM25F_B_ENTITY: float = 0.40
BM25F_W_BODY: float = 1.0
BM25F_B_BODY: float = 0.75

DF_HUB_RATIO: float = 0.48
TOP_K_UNI: int = 120
TOP_K_BI: int = 40

CFAR_K_SIGMA: float = 2.5
CFAR_ABS_FLOOR: float = 0.016
CFAR_REL_FLOOR: float = 0.22


def _tokenize_field(text: str) -> list[str]:
    if not text:
        return []
    if "http" in text or "www." in text:
        text = _URL_RE.sub(" ", text)
    if "\\" in text:
        text = _LATEX_CMD_RE.sub(" ", text)
    toks: list[str] = []
    for raw in _TOKEN_RE.findall(text):
        t = raw.lower().strip("._-")
        if len(t) < 3 or _PURE_NUM_RE.match(t) or t in ALL_STOPS:
            continue
        if "thumb_" in t or "keep_pin" in t or "pinsave" in t or "unfold_" in t:
            continue
        toks.append(t)
        if "-" in t or "_" in t:
            for sub in t.replace("_", "-").split("-"):
                if len(sub) >= 3 and sub not in ALL_STOPS and not _PURE_NUM_RE.match(sub):
                    toks.append(sub)
        elif any(c.isupper() for c in raw[1:]):
            for sub in _CAMEL_SPLIT_RE.split(raw):
                sl = sub.lower()
                if len(sl) >= 3 and sl not in ALL_STOPS and not _PURE_NUM_RE.match(sl):
                    toks.append(sl)
    return toks


def _tokenize_and_extract_entities(title_str: str, body_str: str) -> tuple[list[str], Counter[str]]:
    """Single-pass fused tokenizer + rare-entity extractor with URL stripping."""
    ents: Counter[str] = Counter()
    for raw in _TOKEN_RE.findall(title_str):
        k = raw.lower().strip("._-")
        if len(k) < 3 or k in ALL_STOPS or _PURE_NUM_RE.match(k):
            continue
        if (
            "-" in k
            or "_" in k
            or any(c.isdigit() for c in k)
            or (raw.isupper() and len(raw) <= 7)
            or any(c.isupper() for c in raw[1:])
        ):
            ents[k] += 1

    if "http" in body_str or "www." in body_str:
        body_str = _URL_RE.sub(" ", body_str)
    if "\\" in body_str:
        body_str = _LATEX_CMD_RE.sub(" ", body_str)

    toks: list[str] = []
    stops = ALL_STOPS
    for raw in _TOKEN_RE.findall(body_str):
        t = raw.lower().strip("._-")
        if len(t) < 3 or t in stops or t[0].isdigit() and _PURE_NUM_RE.match(t):
            continue
        if "_" in t and ("thumb_" in t or "keep_pin" in t or "unfold_" in t):
            continue
        toks.append(t)
        if "-" in t or "_" in t:
            ents[t] += 1
            for sub in t.replace("_", "-").split("-"):
                if len(sub) >= 3 and sub not in stops and not (sub[0].isdigit() and _PURE_NUM_RE.match(sub)):
                    toks.append(sub)
                    ents[sub] += 1
        elif raw.isupper() and len(raw) <= 7:
            ents[t] += 1
        elif not raw[1:].islower() and not raw.isdigit():
            if raw[1:] != raw[1:].lower():
                ents[t] += 1
                parts = [p.lower() for p in _CAMEL_SPLIT_RE.split(raw) if len(p) >= 3 and p.lower() not in stops]
                for p in parts:
                    toks.append(p)
                    ents[p] += 1
                if len(parts) >= 2:
                    ents[f"bi:{parts[0]}_{parts[1]}"] += 1
            elif not t.isalpha():
                ents[t] += 1
        elif not t.isalpha():
            ents[t] += 1
    return toks, ents


def _os_cfar_guard_band_threshold(
    scores: list[float],
    k_sigma: float = CFAR_K_SIGMA,
    abs_floor: float = CFAR_ABS_FLOOR,
) -> tuple[float, dict[str, float]]:
    """Guard-Band OS-CFAR abstention gate excluding top-G sibling guard band from clutter."""
    valid = sorted((float(s) for s in scores if math.isfinite(s)), reverse=True)
    if len(valid) <= 2:
        return abs_floor, {"guard": 0.0, "q50": 0.0, "q75": 0.0, "sigma": 0.0, "gate": abs_floor}

    n = len(valid)
    guard = 1 if n <= 8 else min(4, max(2, n // 5))
    clutter = valid[guard:]
    if not clutter:
        return abs_floor, {"guard": float(guard), "q50": 0.0, "q75": 0.0, "sigma": 0.0, "gate": abs_floor}

    asc = sorted(clutter)
    m = len(asc)

    def _pct(p: float) -> float:
        idx = (m - 1) * p
        lo = int(math.floor(idx))
        hi = min(m - 1, lo + 1)
        frac = idx - lo
        return asc[lo] * (1.0 - frac) + asc[hi] * frac

    q25 = _pct(0.25)
    q50 = _pct(0.50)
    q75 = _pct(0.75)
    mean_c = sum(asc) / m
    std_c = math.sqrt(sum((x - mean_c) ** 2 for x in asc) / m)
    robust_sigma = max((q75 - q25) / 1.349, std_c * 0.65, 1e-4)

    cfar_gate = q75 + k_sigma * robust_sigma
    rel_gate = CFAR_REL_FLOOR * valid[0]
    gate = max(abs_floor, cfar_gate, rel_gate)
    return float(gate), {
        "guard": float(guard),
        "q50": round(q50, 4),
        "q75": round(q75, 4),
        "sigma": round(robust_sigma, 4),
        "cfar_gate": round(cfar_gate, 4),
        "gate": round(gate, 4),
    }


def build_bm25f_corpus_index(con: sqlite3.Connection) -> dict[str, Any]:
    """Build snapshot-cached 3-field BM25F index across all chats in ~25-30 ms."""
    if not _table_exists(con, "chats"):
        return {
            "n_chats": 0, "max_df": 0, "chats": {}, "signatures": {},
            "df_all": Counter(), "idf_uni": {}, "default_idf": 1.0,
            "title_terms": {}, "topic_tags": {}, "snippets": {}, "body_texts": {},
        }

    chat_cols = _table_columns(con, "chats")
    url_sql = "COALESCE(url, '')" if "url" in chat_cols else "''"
    topic_sql = "topic_id" if "topic_id" in chat_cols else "NULL"
    ws_sql = "COALESCE(workspace, '')" if "workspace" in chat_cols else "''"

    rows = con.execute(
        f"SELECT id, COALESCE(title, ''), COALESCE(source, ''), "
        f"COALESCE(updated, started, ''), COALESCE(n_msgs, 0), {topic_sql}, {url_sql}, {ws_sql} "
        f"FROM chats ORDER BY id"
    ).fetchall()

    chats_meta: dict[str, dict[str, Any]] = {}
    for row in rows:
        cid = str(row[0])
        chats_meta[cid] = {
            "chat_id": cid,
            "title": str(row[1] or cid),
            "source": str(row[2] or ""),
            "updated": str(row[3] or ""),
            "n_msgs": int(row[4] or 0),
            "topic_id": row[5],
            "url": str(row[6] or ""),
            "workspace": str(row[7] or ""),
        }

    n_chats = len(chats_meta)
    if n_chats == 0:
        return {
            "n_chats": 0, "max_df": 0, "chats": {}, "signatures": {},
            "df_all": Counter(), "idf_uni": {}, "default_idf": 1.0,
            "title_terms": {}, "topic_tags": {}, "snippets": {}, "body_texts": {},
        }

    max_df = max(2, math.ceil(DF_HUB_RATIO * n_chats) - 1) if n_chats >= 4 else n_chats

    raw_by_chat: dict[str, list[str]] = {cid: [] for cid in chats_meta}
    canvas_titles_by_chat: dict[str, list[str]] = {cid: [] for cid in chats_meta}

    if _table_exists(con, "messages"):
        rowids_by_chat: dict[str, list[int]] = {cid: [] for cid in chats_meta}
        for r_id, scid_raw in con.execute("SELECT rowid, chat_id FROM messages ORDER BY chat_id, idx"):
            scid = str(scid_raw)
            if scid in rowids_by_chat:
                rowids_by_chat[scid].append(int(r_id))
        picked_rowids: list[int] = []
        for cid, rids in rowids_by_chat.items():
            m = len(rids)
            if m <= 12:
                picked_rowids.extend(rids)
            else:
                mid_step = max(1, (m - 8) // 4)
                picked_rowids.extend(rids[:4])
                picked_rowids.extend(rids[4 + i * mid_step] for i in range(4) if 4 + i * mid_step < m - 4)
                picked_rowids.extend(rids[-4:])
        if picked_rowids:
            for off in range(0, len(picked_rowids), 450):
                batch = picked_rowids[off : off + 450]
                ph = ",".join("?" * len(batch))
                for row in con.execute(
                    f"SELECT chat_id, "
                    f"CASE WHEN typeof(text) = 'text' AND length(text) > 850 "
                    f"     THEN substr(text, 1, 650) || char(10) || substr(text, -200) "
                    f"     ELSE text END "
                    f"FROM messages WHERE rowid IN ({ph}) ORDER BY chat_id, idx",
                    batch,
                ):
                    scid = str(row[0])
                    raw = _decompress_text(row[1])
                    if raw:
                        raw_by_chat[scid].append(raw)

    body_text_by_chat: dict[str, str] = {}
    snippets_by_chat: dict[str, list[str]] = {cid: [] for cid in chats_meta}

    for cid, msgs in raw_by_chat.items():
        chunks: list[str] = []
        seen_p: set[str] = set()
        budget = 0
        for raw in msgs:
            if "[[CANVAS:" in raw:
                _, cvs = _extract_and_strip_canvases(raw)
                canvas_titles_by_chat[cid].extend(cvs)
            if budget >= 5800:
                break
            sl = raw if len(raw) <= 850 else (raw[:650] + "\n" + raw[-200:])
            pk = sl[:50].lower()
            if pk in seen_p:
                continue
            seen_p.add(pk)
            chunks.append(sl)
            budget += len(sl)
            if len(snippets_by_chat[cid]) < 2 and len(sl) >= 40 and "```" not in sl[:160]:
                snippets_by_chat[cid].append(sl[:260])

        body_text_by_chat[cid] = "\n".join(chunks)

    tf_title: dict[str, Counter[str]] = {}
    tf_entity: dict[str, Counter[str]] = {}
    tf_body: dict[str, Counter[str]] = {}
    dl_title: dict[str, int] = {}
    dl_entity: dict[str, int] = {}
    dl_body: dict[str, int] = {}
    df_all: Counter[str] = Counter()
    active_terms_by_chat: dict[str, set[str]] = {}

    def _valid_bigram(a: str, b: str) -> bool:
        if a == b:
            return False
        pa = set(re.split(r"[_-]", a))
        pb = set(re.split(r"[_-]", b))
        return not (pa & pb)

    for cid, meta in chats_meta.items():
        clean_title = _TITLE_PLATFORM_SUFFIX_RE.sub("", meta["title"]).strip()
        title_str = " ".join([clean_title] + canvas_titles_by_chat[cid])
        t_toks = _tokenize_field(title_str)
        t_bis = [f"bi:{t_toks[i]}_{t_toks[i + 1]}" for i in range(len(t_toks) - 1) if _valid_bigram(t_toks[i], t_toks[i + 1])]
        c_title = Counter(t_toks) + Counter(t_bis)

        body_str = body_text_by_chat[cid]
        b_toks, c_ent = _tokenize_and_extract_entities(title_str, body_str)
        c_body = Counter(b_toks)
        bi_counts = Counter(
            f"bi:{b_toks[i]}_{b_toks[i + 1]}"
            for i in range(len(b_toks) - 1)
            if _valid_bigram(b_toks[i], b_toks[i + 1])
        )
        for bk, bc in bi_counts.items():
            if bc >= 2 or bk in c_title or n_chats < 4:
                c_body[bk] = bc

        tf_title[cid] = c_title
        tf_entity[cid] = c_ent
        tf_body[cid] = c_body
        dl_title[cid] = max(1, sum(c_title.values()))
        dl_entity[cid] = max(1, sum(c_ent.values()))
        dl_body[cid] = max(1, sum(c_body.values()))

        active_terms = set(c_title) | set(c_ent)
        if n_chats >= 4:
            for term, cnt in c_body.items():
                if cnt >= 2:
                    active_terms.add(term)
        else:
            active_terms.update(c_body)
        active_terms_by_chat[cid] = active_terms
        for term in active_terms:
            df_all[term] += 1

    avgdl_title = sum(dl_title.values()) / max(1, n_chats)
    avgdl_entity = sum(dl_entity.values()) / max(1, n_chats)
    avgdl_body = sum(dl_body.values()) / max(1, n_chats)

    idf_uni: dict[str, float] = {}
    for term, df in df_all.items():
        if not term.startswith("bi:"):
            idf_uni[term] = math.log(((n_chats - df + 0.5) / (df + 0.5)) + 1.0)
    default_idf = math.log(((n_chats - 1 + 0.5) / 1.5) + 1.0)

    signatures: dict[str, dict[str, float]] = {}
    topic_tags_by_chat: dict[str, list[str]] = {}

    for cid in chats_meta:
        c_t = tf_title[cid]
        c_e = tf_entity[cid]
        c_b = tf_body[cid]

        norm_t = (1.0 - BM25F_B_TITLE) + BM25F_B_TITLE * (dl_title[cid] / avgdl_title)
        norm_e = (1.0 - BM25F_B_ENTITY) + BM25F_B_ENTITY * (dl_entity[cid] / avgdl_entity)
        norm_b = (1.0 - BM25F_B_BODY) + BM25F_B_BODY * (dl_body[cid] / avgdl_body)

        uni_scored: list[tuple[float, str]] = []
        bi_scored: list[tuple[float, str]] = []

        for term in active_terms_by_chat[cid]:
            df = df_all[term]
            if df > max_df:
                continue
            is_bi = term.startswith("bi:")

            pseudo_tf = (
                BM25F_W_TITLE * (c_t.get(term, 0) / norm_t)
                + BM25F_W_ENTITY * (c_e.get(term, 0) / norm_e)
                + BM25F_W_BODY * (c_b.get(term, 0) / norm_b)
            )
            if pseudo_tf <= 0.0:
                continue

            idf = math.log(((n_chats - df + 0.5) / (df + 0.5)) + 1.0)
            bm25f_w = idf * ((pseudo_tf * (BM25F_K1 + 1.0)) / (pseudo_tf + BM25F_K1))

            if is_bi:
                bi_scored.append((bm25f_w * 1.15, term))
            else:
                uni_scored.append((bm25f_w, term))

        uni_scored.sort(reverse=True)
        bi_scored.sort(reverse=True)

        vec: dict[str, float] = {}
        for w, term in uni_scored[:TOP_K_UNI]:
            vec[term] = w
        for w, term in bi_scored[:TOP_K_BI]:
            vec[term] = w

        l2 = math.sqrt(sum(v * v for v in vec.values())) or 1.0
        signatures[cid] = {k: v / l2 for k, v in vec.items()}

        tags: list[str] = []
        seen_stems: set[str] = set()
        merged = sorted(
            [(w * 1.12, t) for w, t in bi_scored[:12]] + [(w, t) for w, t in uni_scored[:20]],
            reverse=True,
        )
        for _, term in merged:
            disp = term[3:].replace("_", " ") if term.startswith("bi:") else term
            disp = _soften_profanity(disp).strip()
            toks = [w for w in _norm(disp).split() if w]
            if not toks or all(w in ALL_STOPS for w in toks) or _PROFANITY_CHECK_RE.search(disp):
                continue
            stem_key = " ".join(w.rstrip("s") for w in toks)
            if stem_key in seen_stems:
                continue
            if len(toks) == 1 and any(toks[0] in _norm(ex).split() for ex in tags):
                continue
            seen_stems.add(stem_key)
            tags.append(disp)
            if len(tags) >= 5:
                break

        if not tags:
            for tok in _tokenize_field(chats_meta[cid]["title"]):
                if tok not in ALL_STOPS and not _PROFANITY_CHECK_RE.search(tok):
                    tags.append(tok)
                    if len(tags) >= 3:
                        break
        topic_tags_by_chat[cid] = tags or ["general-topic"]

    return {
        "n_chats": n_chats,
        "max_df": max_df,
        "chats": chats_meta,
        "signatures": signatures,
        "df_all": df_all,
        "idf_uni": idf_uni,
        "default_idf": default_idf,
        "title_terms": {cid: set(tf_title[cid].keys()) for cid in chats_meta},
        "topic_tags": topic_tags_by_chat,
        "snippets": snippets_by_chat,
        "body_texts": body_text_by_chat,
    }


_BM25F_CACHE_LOCK = threading.Lock()
_BM25F_INDEX_CACHE: OrderedDict[str, tuple[tuple[int, str, int], dict[str, Any]]] = OrderedDict()
_BM25F_CACHE_MAX = 2


def invalidate_bm25f_cache() -> None:
    """Clear the cached BM25F corpus index in a thread-safe manner."""
    with _BM25F_CACHE_LOCK:
        _BM25F_INDEX_CACHE.clear()


def _get_fast_local_idf_or_cached(
    con: sqlite3.Connection,
    cid: str,
    chat_title: str,
    clean_turns: list[dict[str, Any]],
) -> dict[str, Any]:
    db_file = _get_db_file(con)
    if db_file:
        with _BM25F_CACHE_LOCK:
            entry = _BM25F_INDEX_CACHE.get(db_file)
            if entry is not None:
                _BM25F_INDEX_CACHE.move_to_end(db_file)
                return entry[1]
    n_docs = max(1, len(clean_turns))
    df: Counter[str] = Counter()
    for t in clean_turns:
        txt = t.get("text", "") if isinstance(t, dict) else ""
        for tok in set(_tokenize_field(txt)):
            df[tok] += 1
    idf_uni = {tok: math.log((n_docs - c + 0.5) / (c + 0.5) + 1.0) + 1.0 for tok, c in df.items()}
    default_idf = math.log(n_docs + 1.5) + 1.0
    topic_tags = [t for t in _tokenize_field(chat_title) if t not in ALL_STOPS][:4] or ["general-topic"]
    return {"idf_uni": idf_uni, "default_idf": default_idf, "topic_tags": {cid: topic_tags}}


def _get_or_build_bm25f_index(con: sqlite3.Connection) -> dict[str, Any]:
    db_file = _get_db_file(con)
    if not db_file or not _table_exists(con, "chats"):
        return build_bm25f_corpus_index(con)
    chat_cols = _table_columns(con, "chats")
    upd_expr = "COALESCE(MAX(updated), '')" if "updated" in chat_cols else "''"
    row = con.execute(f"SELECT COUNT(*), {upd_expr} FROM chats").fetchone()
    msg_cnt = 0
    if _table_exists(con, "messages"):
        mr = con.execute("SELECT COUNT(*) FROM messages").fetchone()
        msg_cnt = int(mr[0] or 0) if mr else 0
    ver_key = (int(row[0] or 0) if row else 0, str(row[1] or "") if row else "", msg_cnt)
    with _BM25F_CACHE_LOCK:
        entry = _BM25F_INDEX_CACHE.get(db_file)
        if entry is not None and entry[0] == ver_key:
            _BM25F_INDEX_CACHE.move_to_end(db_file)
            return entry[1]
        idx = build_bm25f_corpus_index(con)
        _BM25F_INDEX_CACHE[db_file] = (ver_key, idx)
        _BM25F_INDEX_CACHE.move_to_end(db_file)
        while len(_BM25F_INDEX_CACHE) > _BM25F_CACHE_MAX:
            _BM25F_INDEX_CACHE.popitem(last=False)
        return idx


def _score_bm25f_pair(
    sig_a: dict[str, float],
    sig_b: dict[str, float],
) -> tuple[float, list[tuple[float, str]]]:
    if len(sig_a) > len(sig_b):
        sig_a, sig_b = sig_b, sig_a
    sim = 0.0
    contribs: list[tuple[float, str]] = []
    for k, wa in sig_a.items():
        wb = sig_b.get(k)
        if wb is not None:
            c = wa * wb
            sim += c
            contribs.append((c, k))
    contribs.sort(reverse=True)
    return sim, contribs


def _has_structural_specificity(
    contribs: list[tuple[float, str]],
    df_all: Counter[str],
    shared_title_terms: set[str] | None = None,
) -> bool:
    if shared_title_terms:
        for t in shared_title_terms:
            if df_all.get(t, 99) <= 5:
                return True
    for _, k in contribs:
        if k.startswith("bi:"):
            return True
        if ("-" in k or "_" in k or any(ch.isdigit() for ch in k)) and df_all.get(k, 99) <= 4:
            return True
    return False


def _query_kg_shared_entities(con: sqlite3.Connection, target_chat_id: str) -> dict[str, list[str]]:
    if not (_table_exists(con, "kg_edges") and _table_exists(con, "kg_nodes")):
        return {}
    try:
        if con.execute("SELECT 1 FROM kg_edges LIMIT 1").fetchone() is None:
            return {}
        edge_cols = _table_columns(con, "kg_edges")
        node_cols = _table_columns(con, "kg_nodes")
        chat_col = next((c for c in ("provenance_chat_id", "source_chat_id", "chat_id") if c in edge_cols), "")
        type_col = "node_type" if "node_type" in node_cols else ("kind" if "kind" in node_cols else "")
        if chat_col:
            type_clause = f"AND n.{type_col} NOT IN ('chat', 'canvas')" if type_col else ""
            rows = con.execute(
                f"""
                SELECT e2.{chat_col}, n.label
                FROM kg_edges e1
                JOIN kg_edges e2 ON e1.dst_id = e2.dst_id
                JOIN kg_nodes n ON n.id = e1.dst_id
                WHERE e1.{chat_col} = ?
                  AND e2.{chat_col} IS NOT NULL
                  AND e2.{chat_col} != ?
                  {type_clause}
                LIMIT 40
                """,
                (target_chat_id, target_chat_id),
            ).fetchall()
        else:
            type_clause = f"AND n.{type_col} NOT IN ('chat', 'canvas')" if type_col else ""
            rows = con.execute(
                f"""
                SELECT e2.src_id, n.label
                FROM kg_edges e1
                JOIN kg_edges e2 ON e1.dst_id = e2.dst_id
                JOIN kg_nodes n ON n.id = e1.dst_id
                WHERE e1.src_id = ?
                  AND e2.src_id != ?
                  AND e2.src_id LIKE 'chat:%'
                  {type_clause}
                LIMIT 40
                """,
                (f"chat:{target_chat_id}", f"chat:{target_chat_id}"),
            ).fetchall()
    except sqlite3.Error:
        return {}

    shared: dict[str, list[str]] = defaultdict(list)
    for row in rows:
        other_cid = str(row[0] or "").removeprefix("chat:")
        ent = str(row[1] or "").strip()
        if other_cid and ent and ent not in shared[other_cid]:
            shared[other_cid].append(ent)
    return dict(shared)


def _extract_newer_updates(body_text: str, shared_terms: list[str]) -> list[str]:
    if not body_text or not shared_terms:
        return []
    updates: list[str] = []
    term_lows = [t.lower() for t in shared_terms[:6] if len(t) >= 3]
    for s in _split_sentences(body_text[:1800]):
        sl = s.lower()
        if any(t in sl for t in term_lows) and len(s) >= 24:
            cleaned = _clean_excerpt(s, 180, soften=True)
            if cleaned and not _PROFANITY_CHECK_RE.search(cleaned):
                updates.append(cleaned)
                if len(updates) >= 2:
                    break
    return updates


def find_related_sessions_bm25f(
    con: sqlite3.Connection,
    index: dict[str, Any],
    target_chat_id: str,
    profile: ArchetypeProfile,
    limit: int = 3,
) -> list[dict[str, Any]]:
    """3-Field BM25F + Guard-Band OS-CFAR + Archetype Abstention + KG Entity Enrichment."""
    chats = index["chats"]
    sigs = index["signatures"]
    df_all = index["df_all"]
    title_terms = index.get("title_terms") or {}
    snippets = index["snippets"]
    body_texts = index.get("body_texts") or {}
    n_chats = index.get("n_chats", len(chats))

    if limit <= 0 or target_chat_id not in chats:
        return []

    target_sig = sigs[target_chat_id]
    target_meta = chats[target_chat_id]
    kg_shared = _query_kg_shared_entities(con, target_chat_id)

    scored: list[tuple[float, str, list[tuple[float, str]]]] = []
    for cid in chats:
        if cid == target_chat_id:
            continue
        sim, contribs = _score_bm25f_pair(target_sig, sigs[cid])
        scored.append((sim, cid, contribs))

    all_scores = [s for s, _, _ in scored]
    eff_abs_floor = CFAR_ABS_FLOOR if n_chats <= 4 else profile.min_bm25f_score
    eff_min_shared = 1 if n_chats <= 4 else profile.min_shared_terms
    cfar_thresh, cfar_stats = _os_cfar_guard_band_threshold(
        all_scores, k_sigma=profile.cfar_k_sigma, abs_floor=eff_abs_floor
    )

    scored.sort(key=lambda x: (x[0], chats[x[1]]["updated"]), reverse=True)

    related: list[dict[str, Any]] = []
    for sim, cid, contribs in scored:
        if len(related) >= limit:
            break
        kg_ents = kg_shared.get(cid, [])
        passes_bm25 = (sim >= cfar_thresh and sim >= eff_abs_floor)
        if not passes_bm25 and not (n_chats <= 6 and kg_ents):
            continue

        shared_unis = {k for _, k in contribs if not k.startswith("bi:")}
        distinct = set(shared_unis)
        for _, k in contribs:
            if k.startswith("bi:"):
                parts = k[3:].split("_", 1)
                if not (len(parts) == 2 and parts[0] in shared_unis and parts[1] in shared_unis):
                    distinct.add(k)
        n_shared = len(distinct)

        shared_titles = title_terms.get(target_chat_id, set()) & title_terms.get(cid, set())
        has_spec = _has_structural_specificity(contribs, df_all, shared_titles) or bool(kg_ents)
        if not (has_spec and (n_shared >= eff_min_shared or (n_chats <= 6 and kg_ents))):
            continue

        top_terms: list[str] = []
        seen_s: set[str] = set()
        for _, k in contribs:
            disp = k[3:].replace("_", " ") if k.startswith("bi:") else k
            stem = disp.rstrip("s")
            if stem in seen_s or _PROFANITY_CHECK_RE.search(disp):
                continue
            seen_s.add(stem)
            top_terms.append(disp)
            if len(top_terms) >= 8:
                break

        cmeta = chats[cid]
        def _to_utc_epoch(ts_val: Any) -> float | None:
            s = str(ts_val or "").strip()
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
            return dt.timestamp()

        t_ep = _to_utc_epoch(target_meta["updated"])
        c_ep = _to_utc_epoch(cmeta["updated"])
        if t_ep is not None and c_ep is not None:
            is_newer = c_ep > t_ep
        else:
            is_newer = bool(target_meta["updated"] and cmeta["updated"] > target_meta["updated"])
        if kg_ents:
            reason = f"shared entities: {', '.join(kg_ents[:5])}"
        else:
            reason = f"BM25F+OS-CFAR match ({n_shared} shared terms: {', '.join(top_terms[:5])})"

        updates = _extract_newer_updates(body_texts.get(cid, ""), kg_ents + top_terms) if is_newer else []
        related.append({
            "chat_id": cid,
            "title": cmeta["title"],
            "source": cmeta["source"],
            "updated": cmeta["updated"],
            "n_msgs": cmeta["n_msgs"],
            "url": cmeta["url"],
            "score": round(sim, 4),
            "cfar_threshold": round(cfar_thresh, 4),
            "cfar_stats": cfar_stats,
            "shared_term_count": n_shared,
            "shared_domain_terms": top_terms,
            "relation_reason": reason,
            "key_takeaways": [
                _truncate(_soften_profanity(_universal_cleanup(s)[0]), 150)
                for s in snippets.get(cid, [])[:2]
                if len(s) >= 20
            ],
            "potential_updates_or_conflicts": updates,
            "is_newer_than_target": is_newer,
        })

    return related


# ===========================================================================
# 6. User-Masked Psochic (upsilon, psi) Velocity + 7-Plane Optical Heatmap
#    (from Attempts 09 & 03)
# ===========================================================================

_USER_FRICTION_PATTERNS: list[tuple[re.Pattern[str], float, float]] = [
    (re.compile(r"\b(?:stop|don'?t|do not|never|avoid)\s+(?:be|doing|do|adding|using|making|putting|removing|changing|breaking|hallucinating|inventing|including|showing|repeating|touching|overwriting|rewriting)\b", re.I), -0.65, +0.75),
    (re.compile(r"\b(?:no[,!.]\s+(?:that's|thats|it's|its|you|not|don'?t|do not|stop)|that'?s not what i|not what i (?:asked|meant|wanted)|you misunderstood|you broke|you missed|you removed|you deleted|you forgot|you ignored|you didn'?t|you are not|you'?re not)\b", re.I), -0.70, +0.65),
    (re.compile(r"\b(?:still broken|still not working|still fails|still failing|still wrong|still missing|still buggy|doesn'?t work|does not work|didn'?t work|not working|doesn'?t seem|don'?t do anything|is broken|it broke|broken again|crashes|crashing|stuck|freeze|freezing|blank screen|empty screen|nothing happens)\b", re.I), -0.60, +0.55),
    (re.compile(r"\b(?:wrong|incorrect|garbage|nonsense|hallucinat(?:ing|ed|ion)|clutter(?:ing|ed)?|useless|terrible|horrible|awful|annoying|frustrat(?:ing|ed)|lazy)\b", re.I), -0.45, +0.45),
    (re.compile(r"\b(?:why did you|why are you|why is it|why does it|what happened to|what actually changed|where did .* go)\b", re.I), -0.45, +0.50),
    (re.compile(r"\b(?:instead of|rather than|revert|undo|rollback|go back to|keep the original|leave .* alone|do not touch|need(?:s)? work|meant to be)\b", re.I), -0.40, +0.65),
    (re.compile(r"\b(?:fuck(?:ing|ed|in)?|shit(?:ty)?|bullshit|ffs|wtf|unfuck|crap|damn)\b", re.I), -0.75, +0.70),
    (re.compile(r"\b(?:bug|error|exception|traceback|failed|failing|mismatch|overflow|overlap(?:ping)?|misaligned|cut off|truncated|clipping|flicker(?:ing)?|lag(?:ging)?|duplicate\s+\w+)\b", re.I), -0.40, +0.40),
    (re.compile(r"\b(?:fix|repair|resolve|debug|patch|correct)\s+(?:this|that|it|the)\b", re.I), -0.35, +0.60),
    (re.compile(r"\b(?:not good enough|must not|shouldn'?t|should not|can'?t have|is not reversed|not reversed)\b", re.I), -0.45, +0.55),
]

_USER_POSITIVE_PATTERNS: list[tuple[re.Pattern[str], float, float]] = [
    (re.compile(r"\b(?:awesome|perfect|great|nice|love it|works great|working now|that fixed it|that works|much better|spot on|exactly|brilliant|clean|solid|good job|well done|nailed it)\b", re.I), +0.65, +0.40),
    (re.compile(r"\b(?:yes[,!.]|yep|yeah[,!.]|correct|agreed|let's go with|let's do|sounds good|go ahead|ship it|lock that in|keep this|approved)\b", re.I), +0.45, +0.50),
    (re.compile(r"\b(?:thank(?:s| you)|appreciate it|helpful)\b", re.I), +0.35, +0.10),
]

_USER_DIRECTIVE_PATTERNS: list[tuple[re.Pattern[str], float]] = [
    (re.compile(r"\b(?:build|implement|add|create|refactor|optimize|extract|split|merge|wire|deploy|test|run|benchmark|make sure|ensure|enforce|require|always|must|finish)\b", re.I), +0.40),
    (re.compile(r"\b(?:what is|who is|why is|how does|can you explain|tell me about|summarize|what do you think|could you explain|what does .* mean)\b", re.I), -0.45),
]

_PLANES_ORDER: tuple[str, ...] = (
    "Q1:WHO", "Q2:WHAT", "Q3:WHERE", "Q4:WHY", "Q5:HOW", "Q6:CAUSE", "Q7:EFFECT"
)

_PLANE_LEXICON: dict[str, tuple[tuple[str, float], ...]] = {
    "Q1:WHO": (
        ("who", 2.0), ("person", 1.5), ("people", 1.3), ("role", 1.5), ("roles", 1.5),
        ("identity", 1.7), ("persona", 1.8), ("leader", 1.5), ("cohort", 1.5),
        ("community", 1.4), ("author", 1.5), ("speaker", 1.5), ("actor", 1.5), ("entity", 1.4),
    ),
    "Q2:WHAT": (
        ("what", 1.6), ("define", 1.8), ("definition", 1.8), ("taxonomy", 2.0),
        ("schema", 1.7), ("ontology", 1.9), ("category", 1.5), ("structure", 1.4),
        ("parameter", 1.7), ("parameters", 1.7), ("axis", 1.8), ("axes", 1.8),
        ("plane", 1.5), ("planes", 1.5), ("matrix", 1.6), ("semantics", 1.8),
        ("framework", 1.5), ("specification", 1.6),
    ),
    "Q3:WHERE": (
        ("where", 2.0), ("layout", 2.0), ("layouts", 2.0), ("folder", 1.7),
        ("directory", 1.6), ("path", 1.5), ("window", 1.5), ("workspace", 1.6),
        ("interface", 1.6), ("tile", 1.7), ("tiles", 1.7), ("dropdown", 1.7),
        ("button", 1.5), ("menu", 1.5), ("region", 1.6), ("location", 1.7), ("screen", 1.5),
    ),
    "Q4:WHY": (
        ("why", 2.4), ("purpose", 1.9), ("intent", 1.8), ("motivation", 1.8),
        ("rationale", 1.8), ("desire", 1.7), ("justify", 1.6), ("prefer", 1.5),
        ("critique", 1.6), ("meaningful", 1.5), ("wrong", 1.5), ("mistake", 1.6),
    ),
    "Q5:HOW": (
        ("how", 2.0), ("algorithm", 2.0), ("architecture", 1.8), ("implement", 1.8),
        ("mechanism", 1.9), ("pipeline", 1.8), ("formula", 1.8), ("vector", 1.6),
        ("retrieval", 1.7), ("routing", 1.6), ("compression", 1.6), ("optimization", 1.7),
        ("patch", 1.5), ("refactor", 1.6), ("query", 1.5), ("render", 1.5), ("compute", 1.6),
    ),
    "Q6:CAUSE": (
        ("because", 1.8), ("cause", 2.2), ("causal", 2.2), ("origin", 2.0),
        ("lineage", 2.0), ("root", 1.8), ("broken", 1.8), ("crash", 1.8),
        ("regression", 2.0), ("drift", 1.7), ("leak", 1.7), ("history", 1.5),
    ),
    "Q7:EFFECT": (
        ("effect", 2.2), ("impact", 2.0), ("outcome", 2.0), ("consequence", 2.0),
        ("latency", 1.8), ("throughput", 1.8), ("accuracy", 1.8), ("recall", 1.8),
        ("precision", 1.8), ("benchmark", 1.7), ("performance", 1.7), ("metric", 1.6),
    ),
}

_PLANE_WORD_MAP: dict[str, list[tuple[int, float]]] = defaultdict(list)
for _pi, _pname in enumerate(_PLANES_ORDER):
    for _kw, _w in _PLANE_LEXICON[_pname]:
        _PLANE_WORD_MAP[_kw].append((_pi, _w))


_USER_FRICTION_ANY_RE = re.compile("|".join(f"(?:{p.pattern})" for p, _, _ in _USER_FRICTION_PATTERNS), re.IGNORECASE)
_USER_POSITIVE_ANY_RE = re.compile("|".join(f"(?:{p.pattern})" for p, _, _ in _USER_POSITIVE_PATTERNS), re.IGNORECASE)
_USER_DIRECTIVE_ANY_RE = re.compile("|".join(f"(?:{p.pattern})" for p, _ in _USER_DIRECTIVE_PATTERNS), re.IGNORECASE)


def _score_user_turn_psochic(text: str) -> tuple[float, float, list[str]]:
    """Compute intra-chat relational (upsilon, psi) in [-1, +1] strictly for a USER turn."""
    sample = text[:550]
    u = 0.0
    p = 0.0
    hits: list[str] = []

    if _USER_FRICTION_ANY_RE.search(sample):
        for pat, du, dp in _USER_FRICTION_PATTERNS:
            m = pat.search(sample)
            if m:
                u += du
                p += dp
                hits.append(m.group(0).lower()[:32])

    if _USER_POSITIVE_ANY_RE.search(sample):
        for pat, du, dp in _USER_POSITIVE_PATTERNS:
            if pat.search(sample):
                u += du
                p += dp

    if _USER_DIRECTIVE_ANY_RE.search(sample):
        for pat, dp in _USER_DIRECTIVE_PATTERNS:
            if pat.search(sample):
                p += dp

    letters = [c for c in sample if c.isalpha()]
    if len(letters) >= 16 and sum(1 for c in letters if c.isupper()) / len(letters) >= 0.55:
        u -= 0.25
        p += 0.35

    u = round(max(-1.0, min(1.0, math.tanh(u))), 3)
    p = round(max(-1.0, min(1.0, math.tanh(p))), 3)
    return u, p, hits


def _analyze_psochic_and_optical_heatmap(
    dedup_turns: list[dict[str, Any]],
    profile: ArchetypeProfile,
    idf_uni: dict[str, float],
    default_idf: float,
) -> dict[str, Any]:
    """Fused single-pass User-Masked Psochic (upsilon, psi) Radar + 7-Plane Optical-Thickness Heatmap."""
    trajectory: list[dict[str, Any]] = []
    friction_spikes: list[dict[str, Any]] = []
    course_corrections: list[dict[str, Any]] = []
    breakthroughs: list[dict[str, Any]] = []
    plane_counts: Counter[str] = Counter()

    prev_u = 0.0
    prev_p = 0.0
    prev_plane = ""
    has_prev_user = False
    pmap = _PLANE_WORD_MAP
    stops = ALL_STOPS

    for t in dedup_turns:
        idx = int(t["idx"])
        role = t["role"]
        txt = t["text"]

        # Fused single tokenization pass for BOTH 7-plane classification & optical thickness tau
        low = txt[:260].lower()
        raw_toks = _TOKEN_RE.findall(low)
        scores = [0.05, 0.05, 0.05, 0.05, 0.05, 0.05, 0.05]
        idf_sum = 0.0
        idf_n = 0
        seen_t: set[str] = set()

        for w in raw_toks:
            hits = pmap.get(w)
            if hits:
                for pi, weight in hits:
                    scores[pi] += weight
            if w not in stops and w not in seen_t and len(w) >= 3:
                seen_t.add(w)
                idf_sum += idf_uni.get(w, default_idf)
                idf_n += 1

        if "why " in low:
            scores[3] += 1.4
        if "how " in low:
            scores[4] += 1.2
        if "because " in low or "root cause" in low:
            scores[5] += 1.5

        best_i = max(range(7), key=lambda i: scores[i])
        plane = _PLANES_ORDER[best_i]
        plane_counts[plane] += 1
        plane_shift = 1.0 if (prev_plane and plane != prev_plane) else 0.0
        prev_plane = plane

        if idf_n > 0:
            # Scale-invariant relative IDF so tau never saturates at 0.10 (L=0.905) on large DBs
            rel_idf = (idf_sum / idf_n) / max(default_idf, 1.0)
            tau = max(0.14, min(2.80, 2.15 - 1.55 * rel_idf))
        else:
            tau = 2.6
        lum = round(math.exp(-tau), 3)

        t["plane"] = plane
        t["tau"] = round(tau, 3)
        t["L"] = lum

        if role != "user":
            t["upsilon"] = 0.0
            t["psi"] = 0.0
            t["du_dt"] = 0.0
            t["info_gain"] = round(lum * (1.0 + 0.35 * plane_shift), 3)
            continue

        u, p, fhits = _score_user_turn_psochic(txt)
        du_dt = round(u - prev_u, 3) if has_prev_user else round(u, 3)
        dp_dt = round(p - prev_p, 3) if has_prev_user else round(p, 3)

        t["upsilon"] = u
        t["psi"] = p
        t["du_dt"] = du_dt
        t["info_gain"] = round(
            lum * (1.0 + 1.2 * abs(du_dt) + 0.5 * abs(dp_dt) + 0.4 * plane_shift + (0.35 if abs(u) >= 0.35 else 0.0)),
            3,
        )

        quad = (
            "Air/Maximizer" if u >= 0.15 and p >= 0.15
            else "Water/Receptive" if u >= 0.15 and p < 0.15
            else "Fire/Crucible" if u <= -0.15 and p >= 0.15
            else "Earth/Constraint" if u <= -0.15 and p < 0.15
            else "Compliant/Neutral"
        )

        trajectory.append({
            "idx": idx,
            "role": "user",
            "plane": plane,
            "upsilon": u,
            "psi": p,
            "du_dt": du_dt,
            "dp_dt": dp_dt,
            "L": lum,
            "quadrant": quad,
        })

        if profile.extract_friction_spikes:
            is_strong_friction = (
                (u <= -0.35 and (p >= 0.20 or len(fhits) >= 1))
                or (du_dt <= -0.45 and u <= -0.25)
            )
            if is_strong_friction:
                excerpt = _clean_excerpt(txt, 160, soften=True)
                spike = {
                    "idx": idx,
                    "role": "user",
                    "plane": plane,
                    "upsilon": u,
                    "psi": p,
                    "du_dt": du_dt,
                    "severity": round(min(1.0, abs(u) * 0.7 + max(0.0, -du_dt) * 0.3), 3),
                    "kind": "course_correction" if p >= 0.35 else "friction_spike",
                    "quadrant": quad,
                    "excerpt": excerpt,
                }
                friction_spikes.append(spike)
                if p >= 0.30:
                    course_corrections.append(spike)
            elif has_prev_user and prev_u <= -0.15 and u >= 0.20 and du_dt >= 0.45:
                breakthroughs.append({
                    "idx": idx,
                    "role": "user",
                    "plane": plane,
                    "upsilon": u,
                    "psi": p,
                    "du_dt": du_dt,
                    "quadrant": quad,
                    "excerpt": _clean_excerpt(txt, 140, soften=True),
                })

        prev_u = u
        prev_p = p
        has_prev_user = True

    if len(friction_spikes) > 8:
        top_idxs = {s["idx"] for s in sorted(friction_spikes, key=lambda x: (-x["severity"], x["idx"]))[:8]}
        friction_spikes = [s for s in friction_spikes if s["idx"] in top_idxs]

    mean_u = round(sum(x["upsilon"] for x in trajectory) / max(1, len(trajectory)), 3)
    mean_p = round(sum(x["psi"] for x in trajectory) / max(1, len(trajectory)), 3)
    quad_counts = Counter(x["quadrant"] for x in trajectory)

    return {
        "friction_spikes": friction_spikes,
        "course_corrections": course_corrections[:6],
        "recovery_breakthroughs": breakthroughs[:5],
        "plane_distribution": dict(plane_counts),
        "summary": {
            "user_turns_scored": len(trajectory),
            "mean_upsilon": mean_u,
            "mean_psi": mean_p,
            "min_du_dt": min((x["du_dt"] for x in trajectory), default=0.0),
            "max_du_dt": max((x["du_dt"] for x in trajectory), default=0.0),
            "quadrant_counts": dict(quad_counts),
        },
    }


def _extract_prose_snippet(text: str, max_chars: int = 185) -> str:
    """Fast clean prose snippet extractor for middle keyframes."""
    sample = text[:1200]
    if "```" in sample:
        sample = _CODE_BLOCK_RE.sub("\n\n", sample)
    for para in sample.split("\n\n"):
        p = para.strip()
        if len(p) < 26 or _CODE_DUMP_RE.search(p):
            continue
        if "|" in p and (p.startswith("|") or p.count("|") >= 2):
            continue
        cleaned = _clean_excerpt(p, max_chars, soften=True)
        if len(cleaned) >= 26 and not _CODE_DUMP_RE.search(cleaned) and not _PROFANITY_CHECK_RE.search(cleaned):
            return cleaned
    cleaned = _clean_excerpt(sample, max_chars, soften=True)
    if len(cleaned) >= 26 and not _CODE_DUMP_RE.search(cleaned) and not _PROFANITY_CHECK_RE.search(cleaned):
        return cleaned
    return ""


def _intra_turn_optical_keyframes(
    clean_turns: Sequence[dict[str, Any]],
    idf_uni: dict[str, float],
    default_idf: float,
    max_keyframes: int = 3,
) -> list[dict[str, Any]]:
    """Paragraph-level optical-luminescence fallback when dedup collapses a cloned scrape."""
    if not clean_turns:
        return []
    longest = max(clean_turns, key=lambda t: len(t["text"]))
    raw_paras = [p.strip() for p in _CODE_BLOCK_RE.sub("\n\n", longest["text"]).split("\n\n") if p.strip()]

    scored: list[tuple[float, int, str, float]] = []
    seen_k: set[str] = set()
    for p_i, para in enumerate(raw_paras):
        clean_p = _clean_excerpt(para, 170, soften=True)
        if len(clean_p) < 28 or _CODE_DUMP_RE.search(clean_p) or _PROFANITY_CHECK_RE.search(clean_p):
            continue
        k75 = _near_dup_key(clean_p, 75)
        if not k75 or k75 in seen_k:
            continue
        seen_k.add(k75)
        toks = set(_tokenize_field(clean_p[:300]))
        if not toks:
            continue
        avg_idf = sum(idf_uni.get(w, default_idf) for w in toks) / len(toks)
        tau = max(0.1, min(4.0, 2.3 - 0.55 * avg_idf))
        lum = math.exp(-tau)
        scored.append((lum, p_i, clean_p, round(lum, 3)))

    scored.sort(key=lambda x: x[0], reverse=True)
    picked = sorted(scored[:max_keyframes], key=lambda x: x[1])
    return [
        {
            "idx": longest["idx"],
            "role": longest["role"],
            "plane": longest.get("plane", "Q2:WHAT"),
            "L": lum,
            "upsilon": longest.get("upsilon", 0.0),
            "psi": longest.get("psi", 0.0),
            "state": "INTRA_TURN_PEAK",
            "text": txt,
        }
        for _sc, _pi, txt, lum in picked
    ]


def _select_middle_keyframes_and_turns(
    dedup_turns: list[dict[str, Any]],
    stored_msgs: int,
    profile: ArchetypeProfile,
    idf_uni: dict[str, float],
    default_idf: float,
    token_budget: int,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Select non-duplicate middle keyframes by Information-Gain segmentation + bookend turns."""
    n = len(dedup_turns)
    if n == 0:
        return [], []

    max_kf = max(3, profile.max_keyframes) if stored_msgs >= 20 else profile.max_keyframes
    middle_keyframes: list[dict[str, Any]] = []

    if max_kf > 0:
        head_cut = 2 if n > 6 else 1
        tail_cut = max(head_cut, n - (3 if n > 8 else 1))
        def _is_stray_one_word_pill(t: dict[str, Any]) -> bool:
            s = (t.get("text") or "").strip()
            return len(s.split()) <= 1 and len(s) < 18 and "_" not in s and "-" not in s

        raw_mid = dedup_turns[head_cut:tail_cut] if tail_cut > head_cut else dedup_turns
        mid_pool = [t for t in raw_mid if not _is_stray_one_word_pill(t)] or raw_mid

        # Partition mid_pool into k equal-IG bins FIRST, then only extract prose from top candidates!
        k = min(max_kf, len(mid_pool))
        igs = [max(0.05, float(t.get("info_gain", 0.2))) for t in mid_pool]
        cum_ig: list[float] = []
        running = 0.0
        for g in igs:
            running += g
            cum_ig.append(running)
        total_ig = cum_ig[-1]

        bins: list[list[dict[str, Any]]] = [[] for _ in range(k)]
        for i, t in enumerate(mid_pool):
            b = min(k - 1, int((cum_ig[i] / total_ig) * k))
            bins[b].append(t)

        seen_mid: set[str] = set()
        picked_kf: list[dict[str, Any]] = []
        for group in bins:
            if not group:
                continue
            group.sort(key=lambda t: (t.get("info_gain", 0.0), t.get("L", 0.0)), reverse=True)
            for t in group:
                snip = _extract_prose_snippet(t["text"], 180)
                if not snip:
                    continue
                dk = _near_dup_key(snip, 75)
                if not dk or dk in seen_mid:
                    continue
                seen_mid.add(dk)
                picked_kf.append({
                    "idx": t["idx"],
                    "role": t["role"],
                    "plane": t.get("plane", "Q2:WHAT"),
                    "L": t.get("L", 0.0),
                    "upsilon": t.get("upsilon", 0.0),
                    "psi": t.get("psi", 0.0),
                    "info_gain": t.get("info_gain", 0.0),
                    "text": snip,
                })
                break
        picked_kf.sort(key=lambda x: x["idx"])
        middle_keyframes = picked_kf

        if not middle_keyframes and stored_msgs >= 20:
            middle_keyframes = _intra_turn_optical_keyframes(dedup_turns, idf_uni, default_idf, max_keyframes=3)

    # Sampled turns (head bookends + top info-gain pivots + tail bookends)
    budget_chars = max(0, int(token_budget * 4))
    turn_budget_chars = min(budget_chars, max(1200, int(budget_chars * profile.w_turns)))
    if n <= 10:
        cand_indices = list(range(n))
    else:
        head_idxs = [0, 1]
        tail_idxs = list(range(max(2, n - 4), n))
        mid_candidates = [i for i in range(2, max(2, n - 4))]
        mid_candidates.sort(key=lambda i: dedup_turns[i].get("info_gain", 0.0), reverse=True)
        pivot_idxs = sorted(mid_candidates[:3])
        cand_indices = sorted(set(head_idxs + pivot_idxs + tail_idxs))

    per_turn_cap = max(240, min(700, turn_budget_chars // max(1, len(cand_indices))))
    sampled_turns: list[dict[str, Any]] = []
    seen_turn_keys: set[str] = set()
    used_chars = 0

    for i in cand_indices:
        t = dedup_turns[i]
        raw_snippet = _truncate(t["text"], per_turn_cap)
        dk = _near_dup_key(raw_snippet, 100)
        if len(dk) >= 20:
            if dk in seen_turn_keys:
                continue
            seen_turn_keys.add(dk)
        if used_chars + len(raw_snippet) > turn_budget_chars + 400 and sampled_turns:
            if i < n - 2:
                continue
        sampled_turns.append({
            "idx": t["idx"],
            "role": t["role"],
            "plane": t.get("plane", "Q2:WHAT"),
            "L": t.get("L", 0.0),
            "text": raw_snippet,
        })
        used_chars += len(raw_snippet)

    return sampled_turns, middle_keyframes


# ===========================================================================
# 7. Chat Resolution, DB Canvases & Brief Renderer
# ===========================================================================


def _infer_source_from_url(url: str) -> str:
    u = (url or "").lower()
    if "gemini.google.com" in u:
        return "gemini"
    if "claude.ai" in u:
        return "claude"
    if "chatgpt.com" in u or "chat.openai.com" in u:
        return "chatgpt"
    if "notebooklm.google.com" in u or "notebook.google.com" in u:
        return "notebooklm"
    return ""


class ActiveTabStore:
    """Persists the currently focused AI browser tab to data/active_tab.json (shared across HTTP + stdio MCP)."""

    def __init__(self, state_path: Path | None = None) -> None:
        from . import db as _db
        self.state_path = Path(state_path) if state_path else (_db.DB_PATH.parent / "active_tab.json")

    def record(self, url: str, title: str = "", source: str = "", chat_id: str = "") -> dict[str, Any]:
        from datetime import datetime, timezone
        from .ingest import canonicalize_chat_ref

        raw_url = (url or "").strip()
        canon_id, norm_url, convo_id = canonicalize_chat_ref(chat_id=chat_id, url=raw_url)
        src = (source or "").strip() or _infer_source_from_url(norm_url or raw_url)
        now_iso = datetime.now(timezone.utc).isoformat()
        payload = {
            "url": norm_url or raw_url,
            "raw_url": raw_url,
            "canonical_id": canon_id,
            "convo_id": convo_id,
            "title": (title or "").strip(),
            "source": src,
            "updated_at": now_iso,
        }
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self.state_path)
        except OSError:
            pass
        return payload

    def load(self, con: sqlite3.Connection | None = None) -> dict[str, Any] | None:
        from datetime import datetime, timezone

        if not self.state_path.exists():
            return None
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
        except Exception:
            return None
        if not isinstance(data, dict) or not (data.get("url") or data.get("canonical_id")):
            return None

        age_s: float | None = None
        if data.get("updated_at"):
            try:
                dt = datetime.fromisoformat(str(data["updated_at"]).replace("Z", "+00:00"))
                age_s = round(max(0.0, (datetime.now(timezone.utc) - dt).total_seconds()), 1)
            except Exception:
                age_s = None
        data["age_seconds"] = age_s

        if con is not None:
            canon_id = str(data.get("canonical_id") or "")
            norm_url = str(data.get("url") or "")
            convo_id = str(data.get("convo_id") or "")
            if not _table_exists(con, "chats"):
                data["in_db"] = False
                data["chat_id"] = canon_id
                return data
            cols = _table_columns(con, "chats")
            has_url = "url" in cols
            row = None
            if has_url and (canon_id or norm_url):
                clauses: list[str] = []
                q_params: list[str] = []
                if canon_id:
                    clauses.append("id = ?")
                    q_params.append(canon_id)
                if norm_url:
                    clauses.append("url = ?")
                    q_params.append(norm_url)
                row = con.execute(
                    f"SELECT id, title, source, updated, n_msgs, url FROM chats WHERE {' OR '.join(clauses)} LIMIT 1",
                    tuple(q_params),
                ).fetchone()
                if not row and convo_id:
                    row = con.execute(
                        "SELECT id, title, source, updated, n_msgs, url FROM chats WHERE id LIKE ? OR url LIKE ? LIMIT 1",
                        (f"%-{convo_id}", f"%/{convo_id}%"),
                    ).fetchone()
            elif has_url and convo_id:
                row = con.execute(
                    "SELECT id, title, source, updated, n_msgs, url FROM chats WHERE id LIKE ? OR url LIKE ? LIMIT 1",
                    (f"%-{convo_id}", f"%/{convo_id}%"),
                ).fetchone()
            elif canon_id:
                row = con.execute(
                    "SELECT id, title, source, updated, n_msgs FROM chats WHERE id = ? LIMIT 1",
                    (canon_id,),
                ).fetchone()
            if row is not None:
                data["in_db"] = True
                data["chat_id"] = row[0]
                if not data.get("title") and row[1]:
                    data["title"] = row[1]
            else:
                data["in_db"] = False
                data["chat_id"] = canon_id
        return data


def _resolve_chat_row(
    con: sqlite3.Connection,
    chat_name: str,
    workspace: str | None = None,
) -> tuple[Optional[dict[str, Any]], list[dict[str, Any]]]:
    """Row-factory-agnostic chat resolver (exact ID, URL, title LIKE, compressed fallback)."""
    if not _table_exists(con, "chats"):
        return None, []

    q = (chat_name or "").strip()
    chat_cols = _table_columns(con, "chats")
    has_url = "url" in chat_cols
    has_ws = "workspace" in chat_cols
    url_expr = "COALESCE(url, '')" if has_url else "''"
    ws_expr = "COALESCE(workspace, '')" if has_ws else "''"
    select_cols = (
        f"id, COALESCE(title, ''), COALESCE(source, ''), "
        f"COALESCE(started, ''), COALESCE(updated, ''), COALESCE(n_msgs, 0), {url_expr}, {ws_expr}"
    )

    def _to_meta(r: Any) -> dict[str, Any]:
        return {
            "chat_id": str(r[0]),
            "id": str(r[0]),
            "title": str(r[1] or r[0]),
            "source": str(r[2] or ""),
            "started": str(r[3] or ""),
            "updated": str(r[4] or ""),
            "n_msgs": int(r[5] or 0),
            "url": str(r[6] or ""),
            "workspace": str(r[7] or ""),
        }

    if q.lower() in _CURRENT_ALIASES:
        try:
            active = ActiveTabStore().load(con)
            if active and active.get("chat_id"):
                q = str(active["chat_id"])
            elif active and active.get("url"):
                q = str(active["url"])
        except Exception:
            pass
        if q.lower() in _CURRENT_ALIASES:
            ws_where = "WHERE workspace = ?" if (workspace and has_ws) else ""
            ws_params = (workspace,) if (workspace and has_ws) else ()
            row = con.execute(
                f"SELECT {select_cols} FROM chats {ws_where} ORDER BY COALESCE(updated, started, '') DESC LIMIT 1",
                ws_params,
            ).fetchone()
            return (_to_meta(row), []) if row else (None, [])

    if not q:
        return None, []

    # 1. Exact ID match
    row = con.execute(f"SELECT {select_cols} FROM chats WHERE id = ? LIMIT 1", (q,)).fetchone()
    if row:
        return _to_meta(row), []

    # 2. Exact URL match
    if has_url:
        row = con.execute(f"SELECT {select_cols} FROM chats WHERE url = ? LIMIT 1", (q,)).fetchone()
        if row:
            return _to_meta(row), []

    # 3. Title substring match
    ws_clause = " AND workspace = ?" if (workspace and has_ws) else ""
    params: tuple[Any, ...] = (f"%{q}%", workspace) if (workspace and has_ws) else (f"%{q}%",)
    rows = con.execute(
        f"SELECT {select_cols} FROM chats WHERE lower(title) LIKE lower(?){ws_clause} "
        f"ORDER BY COALESCE(updated, started, '') DESC LIMIT 5",
        params,
    ).fetchall()
    if rows:
        return _to_meta(rows[0]), [_to_meta(r) for r in rows[1:]]

    # 4. Token-based title match (workspace-scoped)
    q_toks = [t for t in _norm(q).split() if len(t) >= 2]
    if q_toks:
        ws_where_4 = "WHERE workspace = ?" if (workspace and has_ws) else ""
        ws_params_4: tuple[Any, ...] = (workspace,) if (workspace and has_ws) else ()
        all_rows = con.execute(
            f"SELECT {select_cols} FROM chats {ws_where_4} ORDER BY COALESCE(updated, started, '') DESC",
            ws_params_4,
        ).fetchall()
        scored_rows: list[tuple[int, Any]] = []
        for r in all_rows:
            tl = str(r[1] or "").lower()
            hits = sum(1 for tok in q_toks if tok in tl)
            if hits > 0:
                scored_rows.append((hits, r))
        if scored_rows:
            scored_rows.sort(key=lambda x: x[0], reverse=True)
            if scored_rows[0][0] >= max(1, len(q_toks) // 2):
                return _to_meta(scored_rows[0][1]), [_to_meta(r) for _, r in scored_rows[1:4]]

    # 5. Message fallback: chunks_fts first (with workspace join), then bounded messages scan
    c_url_expr = "COALESCE(c.url, '')" if has_url else "''"
    c_ws_expr = "COALESCE(c.workspace, '')" if has_ws else "''"
    c_select_cols = (
        f"c.id, COALESCE(c.title, ''), COALESCE(c.source, ''), "
        f"COALESCE(c.started, ''), COALESCE(c.updated, ''), COALESCE(c.n_msgs, 0), {c_url_expr}, {c_ws_expr}"
    )
    c_ws_clause = " AND c.workspace = ?" if (workspace and has_ws) else ""
    if q_toks and _table_exists(con, "chunks_fts"):
        fts_q = " OR ".join(f'"{t}"' for t in q_toks[:6])
        try:
            fts_params: tuple[Any, ...] = (fts_q, workspace) if (workspace and has_ws) else (fts_q,)
            fts_rows = con.execute(
                f"SELECT {c_select_cols} FROM chats c "
                f"JOIN (SELECT chat_id, COUNT(*) AS hit_cnt FROM chunks_fts WHERE chunks_fts MATCH ? "
                f"GROUP BY chat_id ORDER BY hit_cnt DESC LIMIT 5) f ON f.chat_id = c.id "
                f"WHERE 1=1{c_ws_clause} ORDER BY f.hit_cnt DESC LIMIT 5",
                fts_params,
            ).fetchall()
            if fts_rows:
                return _to_meta(fts_rows[0]), [_to_meta(r) for r in fts_rows[1:]]
        except sqlite3.Error:
            pass

    if _table_exists(con, "messages"):
        ql = q.lower()
        msg_params: tuple[Any, ...] = (workspace,) if (workspace and has_ws) else ()
        for r in con.execute(
            f"SELECT {c_select_cols}, m.text FROM messages m "
            f"JOIN chats c ON c.id = m.chat_id "
            f"WHERE 1=1{c_ws_clause} "
            f"ORDER BY COALESCE(c.updated, c.started, '') DESC, m.idx ASC LIMIT 2000",
            msg_params,
        ):
            txt = _decompress_text(r[8])
            if ql in txt.lower():
                return _to_meta(r[:8]), []

    return None, []


def _fetch_db_canvases(con: sqlite3.Connection, chat_id: str) -> list[dict[str, Any]]:
    if not _table_exists(con, "canvases"):
        return []
    cols = _table_columns(con, "canvases")
    type_sql = "COALESCE(type, '')" if "type" in cols else "''"
    fp_sql = "COALESCE(file_path, '')" if "file_path" in cols else "''"
    try:
        rows = con.execute(
            f"SELECT id, COALESCE(title, ''), content, {type_sql}, {fp_sql} "
            f"FROM canvases WHERE chat_id = ? ORDER BY rowid ASC",
            (chat_id,),
        ).fetchall()
    except sqlite3.Error:
        return []

    out: list[dict[str, Any]] = []
    for r in rows:
        cid = str(r[0])
        title = str(r[1] or "")
        content = _decompress_text(r[2])
        excerpt = _truncate(content, 240, suffix="...") if content else ""
        out.append({
            "id": cid,
            "title": title,
            "type": str(r[3] or ""),
            "file_path": str(r[4] or ""),
            "excerpt": excerpt,
        })
    return out


def _render_continuation_brief(
    chat_meta: dict[str, Any],
    archetype_name: str,
    original_goal: str,
    topic_tags: list[str],
    anti_goals: list[str],
    locked_decisions: list[str],
    open_loops: list[str],
    linked_canvases: list[dict[str, Any]],
    sampled_turns: list[dict[str, Any]],
    middle_keyframes: list[dict[str, Any]],
    related_sessions: list[dict[str, Any]],
    psochic_summary: dict[str, Any],
    token_budget: int,
) -> tuple[str, int]:
    max_chars = max(0, int(token_budget * 4))
    lines: list[str] = []

    title_clean = _soften_profanity(chat_meta["title"])
    lines.append(f"# Continuation Dossier: {title_clean}")
    lines.append(
        f"- **Source**: `{chat_meta['source']}` | **Stored Msgs**: {chat_meta.get('stored_msgs', 0)}"
    )
    _conn_pill_re = re.compile(r"^\s*connecting\s+to\s+[A-Za-z0-9 _.-]{1,60}\s*$", re.I)
    if original_goal and not _conn_pill_re.match(original_goal.strip()):
        lines.append(f"- **Original Goal**: {original_goal}")

    def _clean_brief_text(s: str) -> str:
        s = re.sub(r"(?:\s*>\s*){2,}", " ", s or "")
        s = re.sub(r"^\s*>\s*", "", s)
        return s.strip()

    def _append_section(header: str, items: list[str], max_section_chars: int) -> None:
        if not items:
            return
        cur_len = sum(len(x) + 1 for x in lines)
        if cur_len + len(header) + 40 > max_chars:
            return
        sec: list[str] = ["", header]
        used = len(header) + 2
        for it in items:
            entry = f"- {it}"
            if used + len(entry) + 1 > max_section_chars or cur_len + used + len(entry) + 1 > max_chars:
                break
            sec.append(entry)
            used += len(entry) + 1
        if len(sec) > 2:
            lines.extend(sec)

    _append_section("## [U] User Anti-Goals & Corrections", anti_goals, int(max_chars * 0.22))
    _append_section("## Locked Decisions", locked_decisions, int(max_chars * 0.18))
    _append_section("## Open Loops", open_loops, int(max_chars * 0.14))

    canvas_lines = [
        f"{cv['title']}" + (f": {cv['excerpt'][:100]}" if cv.get("excerpt") else "")
        for cv in linked_canvases
        if cv.get("title")
    ]
    _append_section("## Linked Canvases", canvas_lines, int(max_chars * 0.10))

    rel_lines = [
        f"{r['title']} (`{r['source']}`)"
        for r in related_sessions
    ]
    _append_section("## Related Sessions", rel_lines, int(max_chars * 0.12))

    kf_lines = [
        f"[#{k['idx']}] {_clean_brief_text(k['text'])}"
        for k in middle_keyframes
        if k.get("text") and not _conn_pill_re.match(str(k["text"]).strip())
    ]
    _append_section("## Middle Arc Keyframes", kf_lines, int(max_chars * 0.22))

    turn_lines = [
        f"[#{t['idx']} {t['role']}] {_clean_brief_text(t['text'])}"
        for t in sampled_turns
        if t.get("text") and not _conn_pill_re.match(str(t["text"]).strip())
    ]
    _append_section("## Sampled Turns", turn_lines, max(400, max_chars - sum(len(x) + 1 for x in lines)))

    brief = "\n".join(lines).strip()
    if len(brief) > max_chars:
        brief = brief[: max_chars - 3].rstrip() + "..."
    return brief, _est_tokens(brief)


# ===========================================================================
# 8. Unified Entrypoint (`continue_chat` & `ChatContinuationEngine`)
# ===========================================================================


def _find_related_memories_paragon(
    con: sqlite3.Connection,
    chat_meta: dict[str, Any],
    topic_tags: list[str],
    workspace: str | None = None,
    limit: int = 6,
) -> list[dict[str, Any]]:
    if limit <= 0 or not _table_exists(con, "memory_notes"):
        return []
    cols = _table_columns(con, "memory_notes")
    has_ws = "workspace" in cols
    has_pinned = "pinned" in cols
    has_tags = "tags" in cols
    has_status = "status" in cols
    has_updated = "updated" in cols
    pinned_expr = "COALESCE(pinned, 0)" if has_pinned else "0"
    tags_expr = "COALESCE(tags, '')" if has_tags else "''"
    status_expr = "COALESCE(status, 'active')" if has_status else "'active'"
    updated_expr = "COALESCE(updated, '')" if has_updated else "''"

    where: list[str] = []
    if has_status:
        where.append("LOWER(COALESCE(status, 'active')) IN ('active', 'superseded')")
    params: list[Any] = []
    if workspace and has_ws:
        where.append("(workspace = ? OR workspace IS NULL OR workspace = '')")
        params.append(workspace)

    where_sql = f"WHERE {' AND '.join(where)}" if where else ""
    order_sql = "ORDER BY updated DESC" if has_updated else "ORDER BY id DESC"
    try:
        rows = con.execute(
            f"SELECT id, COALESCE(title, ''), content, {tags_expr}, {status_expr}, {updated_expr}, {pinned_expr} "
            f"FROM memory_notes {where_sql} {order_sql} LIMIT 120",
            params,
        ).fetchall()
    except sqlite3.Error:
        return []

    kw_set = {t.lower() for t in topic_tags if t}
    kw_set.update(t for t in _tokenize_field(chat_meta.get("title", "")) if t not in ALL_STOPS)
    if not kw_set:
        return []

    chat_updated = str(chat_meta.get("updated") or "")
    scored: list[tuple[float, dict[str, Any]]] = []
    for r in rows:
        mid, mtitle, mcontent_raw, mtags, mstatus, mupdated, mpinned = r
        mcontent = _decompress_text(mcontent_raw)
        blob_toks = _tokenize_field(f"{mtitle} {mcontent[:600]} {mtags}")
        overlap = kw_set & set(blob_toks)
        if not overlap:
            continue
        sc = 1.2 * len(overlap) + (1.5 if mpinned else 0.0)
        if chat_updated and str(mupdated or "") > chat_updated:
            sc += 0.8
        if sc >= 1.2:
            scored.append((
                sc,
                {
                    "id": mid,
                    "title": str(mtitle),
                    "status": str(mstatus),
                    "pinned": bool(mpinned),
                    "updated": str(mupdated or ""),
                    "newer_than_chat": bool(chat_updated and str(mupdated or "") > chat_updated),
                    "content": _truncate(mcontent, 240),
                },
            ))

    scored.sort(key=lambda x: (x[0], x[1]["updated"]), reverse=True)
    return [item for _, item in scored[:limit]]


def continue_chat(
    con: sqlite3.Connection,
    chat_name: str,
    include_related_sessions: bool = True,
    related_limit: int = 3,
    token_budget: int = 3500,
    workspace: str | None = None,
    engine: str = "paragon",
    debug: bool = False,
) -> dict[str, Any]:
    """Attempt 10 — Unified Harvest Paragon continuation engine."""
    t0 = time.perf_counter()

    chat_meta, alternates = _resolve_chat_row(con, chat_name, workspace=workspace)
    if not chat_meta:
        return {
            "found": False,
            "query": chat_name,
            "error": f"No chat matched '{chat_name}'",
            "alternate_matches": [],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    cid = chat_meta["chat_id"]
    source = chat_meta["source"]

    # Mechanism 1: SQLite-Side Bounded Head+Tail Pushdown
    raw_rows: list[Any] = []
    if _table_exists(con, "messages"):
        raw_rows = con.execute(
            "SELECT idx, role, "
            "CASE WHEN typeof(text)='text' AND length(text) > 2200 "
            "     THEN substr(text, 1, 1700) || char(10) || substr(text, -500) "
            "     ELSE text END, "
            "length(text) "
            "FROM messages WHERE chat_id = ? ORDER BY idx ASC",
            (cid,),
        ).fetchall()

    stored_msgs = len(raw_rows)
    chat_meta["stored_msgs"] = stored_msgs

    # Mechanism 2 & 3: 5-Platform Normalizer + 3-Tier Raw-Bypass + Prefix-Shingle + 64-bit SimHash Dedup
    dedup = SimHashSubTurnDeduplicator(source=source)
    clean_turns = dedup.ingest(raw_rows)

    # Canvases: DB canvases (preserving unit-test rows) + validated inline canvases
    db_canvases = _fetch_db_canvases(con, cid)
    linked_canvases: list[dict[str, Any]] = list(db_canvases)
    seen_canvas_titles = {cv["title"].lower() for cv in db_canvases if cv.get("title")}
    for cv in dedup.inline_canvases:
        tk = cv["title"].lower()
        if tk not in seen_canvas_titles:
            seen_canvas_titles.add(tk)
            linked_canvases.append(cv)

    # Mechanism 4a: Archetype Strictness Routing
    profile, archetype_features = classify_chat_archetype(
        turns=clean_turns,
        orig_n_msgs=chat_meta["n_msgs"],
        stored_msgs=stored_msgs,
        canvas_count=len(linked_canvases),
    )

    # Mechanism 4b: 9-Act Finite-State Transition Ledger
    fsm = DialogueActStateMachine(clean_turns, profile=profile).run()

    # Mechanism 5: 3-Field BM25F + Guard-Band OS-CFAR Cross-Session Linker
    if include_related_sessions and related_limit > 0:
        corpus_idx = _get_or_build_bm25f_index(con)
    else:
        corpus_idx = _get_fast_local_idf_or_cached(con, cid, chat_meta["title"], clean_turns)
    topic_tags = list(corpus_idx["topic_tags"].get(cid, []))
    if not topic_tags:
        topic_tags = [t for t in _tokenize_field(chat_meta["title"]) if t not in ALL_STOPS][:4] or ["general-topic"]

    related_sessions: list[dict[str, Any]] = []
    related_memories: list[dict[str, Any]] = []
    if include_related_sessions and related_limit > 0:
        related_sessions = find_related_sessions_bm25f(
            con=con,
            index=corpus_idx,
            target_chat_id=cid,
            profile=profile,
            limit=related_limit,
        )
        related_memories = _find_related_memories_paragon(
            con=con,
            chat_meta=chat_meta,
            topic_tags=topic_tags,
            workspace=workspace,
            limit=max(6, related_limit),
        )

    # Mechanism 6: User-Masked Psochic (upsilon, psi) Velocity + 7-Plane Optical-Thickness Heatmap
    psochic_radar = _analyze_psochic_and_optical_heatmap(
        dedup_turns=clean_turns,
        profile=profile,
        idf_uni=corpus_idx["idf_uni"],
        default_idf=corpus_idx["default_idf"],
    )

    sampled_turns, middle_keyframes = _select_middle_keyframes_and_turns(
        dedup_turns=clean_turns,
        stored_msgs=stored_msgs,
        profile=profile,
        idf_uni=corpus_idx["idf_uni"],
        default_idf=corpus_idx["default_idf"],
        token_budget=token_budget,
    )

    brief, est_tokens = _render_continuation_brief(
        chat_meta=chat_meta,
        archetype_name=profile.name,
        original_goal=fsm.original_goal,
        topic_tags=topic_tags,
        anti_goals=fsm.anti_goals,
        locked_decisions=fsm.locked_decisions,
        open_loops=fsm.open_loops,
        linked_canvases=linked_canvases,
        sampled_turns=sampled_turns,
        middle_keyframes=middle_keyframes,
        related_sessions=related_sessions,
        psochic_summary=psochic_radar["summary"],
        token_budget=token_budget,
    )

    engine_norm = (engine or "paragon").strip().lower()
    # Zero-LLM v5.7 chronological packet (part of the default continue_chat contract)
    v57_packet = ""
    v57_mode = "PASS_THROUGH"
    v57_stats: dict[str, Any] = {}
    semantic_state = ""
    try:
        from .continue_v57 import build_v57_packet, extract_semantic_state

        v57_turns = [
            (int(t.get("idx", i)), str(t.get("role") or "user"), str(t.get("text") or ""))
            for i, t in enumerate(clean_turns)
        ]
        v57_packet, v57_mode, v57_stats = build_v57_packet(
            str(chat_meta.get("title") or cid),
            v57_turns,
            token_budget=token_budget,
        )
        if "semantic_state" in v57_stats:
            semantic_state = str(v57_stats.pop("semantic_state") or "")
        elif v57_packet:
            semantic_state = extract_semantic_state(v57_packet, max_per_bucket=2)
        else:
            semantic_state = ""
    except Exception:
        pass

    out_brief = v57_packet if (engine_norm == "v57" and v57_packet) else brief
    out_est_tokens = int(v57_stats.get("v57_tok", est_tokens)) if (engine_norm == "v57" and v57_packet) else est_tokens

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    res_cc: dict[str, Any] = {
        "found": True,
        "engine": engine_norm,
        "chat": chat_meta,
        "alternate_matches": alternates,
        "archetype": profile.name,
        "archetype_features": archetype_features,
        "session_mode": fsm.session_mode,
        "original_goal": fsm.original_goal,
        "topic_tags": topic_tags,
        "anti_goals": fsm.anti_goals,
        "locked_decisions": fsm.locked_decisions,
        "open_loops": fsm.open_loops,
        "psochic_radar": psochic_radar,
        "dialogue_fsm": {
            "act_counts": fsm.act_counts,
            "state_transitions": fsm.state_transitions,
        },
        "dedup_stats": dedup.stats,
        "linked_canvases": linked_canvases[:10],
        "sampling": {
            "total_turns": len(clean_turns),
            "raw_turns": stored_msgs,
            "middle_arc_summary": middle_keyframes,
        },
        "cross_session_reflection": {
            "related_sessions": related_sessions,
            "memory_notes": related_memories,
        },
        "continuation_brief": out_brief,
        "estimated_tokens": out_est_tokens,
        "v57_mode": v57_mode,
        "v57_stats": v57_stats,
        "semantic_state": semantic_state,
        "token_budget": token_budget,
        "latency_ms": elapsed_ms,
    }
    if engine_norm == "v57" or debug:
        res_cc["v57_packet"] = v57_packet
    if debug:
        res_cc["friction_spikes"] = psochic_radar["friction_spikes"]
        res_cc["sampling"]["turns"] = sampled_turns
    return res_cc


class ChatContinuationEngine:
    """Drop-in class wrapper compatible with ctx.chat_continuation.ChatContinuationEngine."""

    def __init__(self, con: sqlite3.Connection) -> None:
        self.con = con

    def continue_chat(
        self,
        chat_name: str,
        include_related_sessions: bool = True,
        related_limit: int = 3,
        token_budget: int = 3500,
        workspace: str | None = None,
        engine: str = "paragon",
        debug: bool = False,
    ) -> dict[str, Any]:
        return continue_chat(
            self.con,
            chat_name,
            include_related_sessions=include_related_sessions,
            related_limit=related_limit,
            token_budget=token_budget,
            workspace=workspace,
            engine=engine,
            debug=debug,
        )


ParagonChatContinuationEngine = ChatContinuationEngine


_PARABLE_EXPORTS = frozenset({
    "PARABLE_NATURAL_FACTORS",
    "analyze_clause",
    "analyze_conversation",
    "run_parable_session",
})


def __getattr__(name: str) -> Any:
    if name in _PARABLE_EXPORTS:
        from . import parable_engine as _pe
        if name == "PARABLE_NATURAL_FACTORS":
            return _pe.NATURAL_FACTORS
        return getattr(_pe, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
