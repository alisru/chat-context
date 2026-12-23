"""Zero-dependency unified diff & 3-way merge engine for Chat Context Canvases and files.

Used by both the Canvas Harness UI (Diff viewer / .patch export) and MCP tools
(so AIs can inspect base/ours/theirs, auto-merge non-overlapping edits, and
resolve conflicts cleanly with full context).
"""

from __future__ import annotations

import difflib
from typing import Any


def compute_unified_diff(
    old_text: str,
    new_text: str,
    *,
    from_label: str = "before",
    to_label: str = "after",
    context_lines: int = 3,
) -> dict[str, Any]:
    """Return unified diff text plus added/removed line counts and structured hunks."""
    old_lines = (old_text or "").replace("\r\n", "\n").splitlines()
    new_lines = (new_text or "").replace("\r\n", "\n").splitlines()
    diff_lines = list(
        difflib.unified_diff(
            old_lines,
            new_lines,
            fromfile=from_label,
            tofile=to_label,
            n=max(0, int(context_lines)),
            lineterm="",
        )
    )
    added = 0
    removed = 0
    for ln in diff_lines:
        if ln.startswith("+") and not ln.startswith("+++"):
            added += 1
        elif ln.startswith("-") and not ln.startswith("---"):
            removed += 1
    return {
        "from_label": from_label,
        "to_label": to_label,
        "has_changes": bool(diff_lines),
        "added_lines": added,
        "removed_lines": removed,
        "old_line_count": len(old_lines),
        "new_line_count": len(new_lines),
        "unified_diff": "\n".join(diff_lines),
    }


def three_way_merge(
    base_text: str,
    ours_text: str,
    theirs_text: str,
    *,
    ours_label: str = "ours (current)",
    theirs_label: str = "theirs (incoming)",
) -> dict[str, Any]:
    """Perform a line-based 3-way merge using Python's built-in difflib.

    - Non-overlapping changes from either side merge automatically.
    - Identical changes on both sides deduplicate cleanly.
    - Overlapping divergent edits emit standard Git conflict markers AND return
      structured conflict objects containing base, ours, and theirs text so an
      AI or human can read every side and resolve them accurately.
    """
    _eol = "\r\n" if ("\r\n" in (base_text or "") or "\r\n" in (ours_text or "")) else "\n"
    base = (base_text or "").replace("\r\n", "\n").splitlines()
    ours = (ours_text or "").replace("\r\n", "\n").splitlines()
    theirs = (theirs_text or "").replace("\r\n", "\n").splitlines()

    def _changes_by_base(target: list[str]) -> list[tuple[int, int, list[str]]]:
        use_autojunk = (len(base) + len(target)) > 5000
        sm = difflib.SequenceMatcher(a=base, b=target, autojunk=use_autojunk)
        out: list[tuple[int, int, list[str]]] = []
        for tag, i1, i2, j1, j2 in sm.get_opcodes():
            if tag != "equal":
                out.append((i1, i2, target[j1:j2]))
        return out

    ours_ops = _changes_by_base(ours)
    theirs_ops = _changes_by_base(theirs)

    merged: list[str] = []
    conflicts: list[dict[str, Any]] = []
    auto_merged_hunks = 0

    pos = 0
    oi = 0
    ti = 0

    def _overlaps(a: tuple[int, int, list[str]], b: tuple[int, int, list[str]]) -> bool:
        a1, a2, _ = a
        b1, b2, _ = b
        if a1 == a2 and b1 == b2:
            return a1 == b1
        if a1 == a2:
            return b1 <= a1 <= b2
        if b1 == b2:
            return a1 <= b1 <= a2
        return max(a1, b1) < min(a2, b2)

    while oi < len(ours_ops) or ti < len(theirs_ops):
        if ti >= len(theirs_ops):
            o1, o2, orep = ours_ops[oi]
            merged.extend(base[pos:o1])
            merged.extend(orep)
            pos = o2
            oi += 1
            auto_merged_hunks += 1
        elif oi >= len(ours_ops):
            t1, t2, trep = theirs_ops[ti]
            merged.extend(base[pos:t1])
            merged.extend(trep)
            pos = t2
            ti += 1
            auto_merged_hunks += 1
        else:
            o = ours_ops[oi]
            t = theirs_ops[ti]
            if _overlaps(o, t):
                c_start = min(o[0], t[0])
                c_end = max(o[1], t[1])
                o_cluster = [o]
                t_cluster = [t]
                oi += 1
                ti += 1
                expanded = True
                while expanded:
                    expanded = False
                    while oi < len(ours_ops) and ours_ops[oi][0] < c_end:
                        o_cluster.append(ours_ops[oi])
                        if ours_ops[oi][1] > c_end:
                            c_end = ours_ops[oi][1]
                        oi += 1
                        expanded = True
                    while ti < len(theirs_ops) and theirs_ops[ti][0] < c_end:
                        t_cluster.append(theirs_ops[ti])
                        if theirs_ops[ti][1] > c_end:
                            c_end = theirs_ops[ti][1]
                        ti += 1
                        expanded = True
                if c_start > pos:
                    merged.extend(base[pos:c_start])
                ours_slice: list[str] = []
                cur_p = c_start
                for op in o_cluster:
                    if op[0] > cur_p:
                        ours_slice.extend(base[cur_p:op[0]])
                    ours_slice.extend(op[2])
                    cur_p = max(cur_p, op[1])
                if cur_p < c_end:
                    ours_slice.extend(base[cur_p:c_end])
                theirs_slice: list[str] = []
                cur_p = c_start
                for op in t_cluster:
                    if op[0] > cur_p:
                        theirs_slice.extend(base[cur_p:op[0]])
                    theirs_slice.extend(op[2])
                    cur_p = max(cur_p, op[1])
                if cur_p < c_end:
                    theirs_slice.extend(base[cur_p:c_end])
                base_slice = base[c_start:c_end]
                if ours_slice == theirs_slice:
                    merged.extend(ours_slice)
                    auto_merged_hunks += 1
                else:
                    cid = len(conflicts) + 1
                    conflicts.append({
                        "conflict_id": cid,
                        "base_start_line": c_start + 1,
                        "base_end_line": c_end,
                        "base": "\n".join(base_slice),
                        "ours": "\n".join(ours_slice),
                        "theirs": "\n".join(theirs_slice),
                    })
                    merged.append(f"<<<<<<< {ours_label}")
                    merged.extend(ours_slice)
                    merged.append("=======")
                    merged.extend(theirs_slice)
                    merged.append(f">>>>>>> {theirs_label}")
                pos = max(pos, c_end)
            elif o[1] <= t[0]:
                o1, o2, orep = o
                merged.extend(base[pos:o1])
                merged.extend(orep)
                pos = o2
                oi += 1
                auto_merged_hunks += 1
            else:
                t1, t2, trep = t
                merged.extend(base[pos:t1])
                merged.extend(trep)
                pos = t2
                ti += 1
                auto_merged_hunks += 1

    merged.extend(base[pos:])
    return {
        "has_conflicts": bool(conflicts),
        "conflict_count": len(conflicts),
        "auto_merged_hunks": auto_merged_hunks,
        "merged_content": _eol.join(merged),
        "conflicts": conflicts,
        "resolution_hint": (
            "Review each conflict's base/ours/theirs text, produce the resolved merged content, "
            "and retry save/patch_node with the latest expected_hash."
            if conflicts
            else "All non-overlapping changes merged cleanly with zero conflicts."
        ),
    }
