"""Chat Context v2.0.0 — Bidirectional 3-Way SHA-256 Diff3 Canvas Sync.

Pure Python 3.10+ stdlib implementation of line-level 3-way merge (diff3),
SQLite sync-state tracking, canvas reconciliation, and local folder scanning.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from difflib import SequenceMatcher
import hashlib
from pathlib import Path
import sqlite3
from typing import Any

SUPPORTED_EXTENSIONS: frozenset[str] = frozenset({".md", ".txt"})


def _utc_now_iso() -> str:
    """Return the current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat()


def _normalize_key(value: str) -> str:
    """Normalize a filename stem or canvas title for fallback matching."""
    return "".join(ch.lower() for ch in value if ch.isalnum())


def sha256_text(text: str) -> str:
    """Return the lowercase hexadecimal SHA-256 digest of a UTF-8 string."""
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()


@dataclass(frozen=True)
class _Edit:
    """A non-equal diff opcode expressed against base line indices."""

    base_start: int
    base_end: int
    lines: list[str]


def _extract_edits(base_lines: list[str], target_lines: list[str]) -> list[_Edit]:
    """Extract sorted, non-overlapping non-equal edits from base -> target."""
    matcher = SequenceMatcher(None, base_lines, target_lines, autojunk=False)
    edits: list[_Edit] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag != "equal":
            edits.append(_Edit(base_start=i1, base_end=i2, lines=target_lines[j1:j2]))
    return edits


def _spans_overlap(a1: int, a2: int, b1: int, b2: int) -> bool:
    """Return True iff two base-coordinate edit spans genuinely overlap."""
    if a1 == a2 and b1 == b2:
        return a1 == b1
    if a1 == a2:
        return b1 < a1 < b2
    if b1 == b2:
        return a1 < b1 < a2
    return a1 < b2 and b1 < a2


def _reconstruct_chunk(
    base_lines: list[str],
    edits: list[_Edit],
    cluster_start: int,
    cluster_end: int,
) -> list[str]:
    """Apply a side's edit group onto base_lines[cluster_start:cluster_end]."""
    chunk: list[str] = []
    pos = cluster_start
    for edit in edits:
        if edit.base_start > pos:
            chunk.extend(base_lines[pos : edit.base_start])
        chunk.extend(edit.lines)
        pos = edit.base_end
    if pos < cluster_end:
        chunk.extend(base_lines[pos:cluster_end])
    return chunk


def _format_conflict_block(
    local_chunk: list[str],
    remote_chunk: list[str],
) -> list[str]:
    """Emit standard 3-way conflict markers for a conflicting span."""
    block: list[str] = ["<<<<<<< LOCAL\n"]
    if local_chunk:
        block.extend(local_chunk)
        if not local_chunk[-1].endswith(("\n", "\r")):
            block.append("\n")
    block.append("=======\n")
    if remote_chunk:
        block.extend(remote_chunk)
        if not remote_chunk[-1].endswith(("\n", "\r")):
            block.append("\n")
    block.append(">>>>>>> REMOTE\n")
    return block


def merge3(base: str, local: str, remote: str) -> dict[str, Any]:
    """Perform a pure-Python line-level 3-way merge using SequenceMatcher opcodes."""
    if local == remote:
        return {
            "merged_text": local,
            "has_conflicts": False,
            "conflict_count": 0,
            "conflicts": [],
        }
    if local == base:
        return {
            "merged_text": remote,
            "has_conflicts": False,
            "conflict_count": 0,
            "conflicts": [],
        }
    if remote == base:
        return {
            "merged_text": local,
            "has_conflicts": False,
            "conflict_count": 0,
            "conflicts": [],
        }

    base_lines = base.splitlines(keepends=True)
    local_lines = local.splitlines(keepends=True)
    remote_lines = remote.splitlines(keepends=True)

    local_edits = _extract_edits(base_lines, local_lines)
    remote_edits = _extract_edits(base_lines, remote_lines)

    merged_lines: list[str] = []
    conflicts: list[dict[str, Any]] = []
    base_cursor = 0
    li = 0
    ri = 0

    while li < len(local_edits) or ri < len(remote_edits):
        if ri >= len(remote_edits):
            le = local_edits[li]
            merged_lines.extend(base_lines[base_cursor : le.base_start])
            merged_lines.extend(le.lines)
            base_cursor = le.base_end
            li += 1
            continue

        if li >= len(local_edits):
            re_edit = remote_edits[ri]
            merged_lines.extend(base_lines[base_cursor : re_edit.base_start])
            merged_lines.extend(re_edit.lines)
            base_cursor = re_edit.base_end
            ri += 1
            continue

        le = local_edits[li]
        re_edit = remote_edits[ri]

        if not _spans_overlap(
            le.base_start, le.base_end, re_edit.base_start, re_edit.base_end
        ):
            if (le.base_start, le.base_end) <= (re_edit.base_start, re_edit.base_end):
                merged_lines.extend(base_lines[base_cursor : le.base_start])
                merged_lines.extend(le.lines)
                base_cursor = le.base_end
                li += 1
            else:
                merged_lines.extend(base_lines[base_cursor : re_edit.base_start])
                merged_lines.extend(re_edit.lines)
                base_cursor = re_edit.base_end
                ri += 1
            continue

        cluster_start = min(le.base_start, re_edit.base_start)
        cluster_end = max(le.base_end, re_edit.base_end)
        l_group: list[_Edit] = [le]
        r_group: list[_Edit] = [re_edit]
        li += 1
        ri += 1

        expanded = True
        while expanded:
            expanded = False
            while li < len(local_edits) and _spans_overlap(
                local_edits[li].base_start,
                local_edits[li].base_end,
                cluster_start,
                cluster_end,
            ):
                nxt = local_edits[li]
                l_group.append(nxt)
                if nxt.base_start < cluster_start:
                    cluster_start = nxt.base_start
                if nxt.base_end > cluster_end:
                    cluster_end = nxt.base_end
                li += 1
                expanded = True

            while ri < len(remote_edits) and _spans_overlap(
                remote_edits[ri].base_start,
                remote_edits[ri].base_end,
                cluster_start,
                cluster_end,
            ):
                nxt = remote_edits[ri]
                r_group.append(nxt)
                if nxt.base_start < cluster_start:
                    cluster_start = nxt.base_start
                if nxt.base_end > cluster_end:
                    cluster_end = nxt.base_end
                ri += 1
                expanded = True

        merged_lines.extend(base_lines[base_cursor:cluster_start])
        local_chunk = _reconstruct_chunk(base_lines, l_group, cluster_start, cluster_end)
        remote_chunk = _reconstruct_chunk(base_lines, r_group, cluster_start, cluster_end)

        if local_chunk == remote_chunk:
            merged_lines.extend(local_chunk)
        else:
            merged_lines.extend(_format_conflict_block(local_chunk, remote_chunk))
            conflicts.append(
                {
                    "base_start": cluster_start,
                    "base_end": cluster_end,
                    "local": "".join(local_chunk),
                    "remote": "".join(remote_chunk),
                }
            )

        base_cursor = cluster_end

    if base_cursor < len(base_lines):
        merged_lines.extend(base_lines[base_cursor:])

    return {
        "merged_text": "".join(merged_lines),
        "has_conflicts": bool(conflicts),
        "conflict_count": len(conflicts),
        "conflicts": conflicts,
    }


@dataclass(frozen=True)
class SyncStateRow:
    """In-memory representation of a row in the ``sync_state`` table."""

    canvas_id: str
    file_path: str
    base_sha256: str
    local_sha256: str
    remote_sha256: str
    gdoc_rev_id: str
    base_text: str
    updated_at: str


class ThreeWayCanvasSync:
    """SQLite-backed 3-way SHA-256 diff3 synchronizer for Chat Context canvases."""

    def __init__(self, con: sqlite3.Connection) -> None:
        self.con = con

    def ensure_schema(self) -> None:
        """Idempotently create the ``sync_state`` table and supporting index."""
        self.con.execute(
            """
            CREATE TABLE IF NOT EXISTS sync_state (
                canvas_id TEXT PRIMARY KEY,
                file_path TEXT,
                base_sha256 TEXT,
                local_sha256 TEXT,
                remote_sha256 TEXT,
                gdoc_rev_id TEXT DEFAULT '',
                base_text TEXT DEFAULT '',
                updated_at TEXT NOT NULL
            )
            """
        )
        self.con.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_sync_state_file_path
            ON sync_state (file_path)
            """
        )
        self.con.commit()

    def _get_state(self, canvas_id: str) -> SyncStateRow | None:
        cur = self.con.execute(
            """
            SELECT canvas_id, file_path, base_sha256, local_sha256,
                   remote_sha256, gdoc_rev_id, base_text, updated_at
            FROM sync_state
            WHERE canvas_id = ?
            """,
            (canvas_id,),
        )
        row = cur.fetchone()
        if row is None:
            return None
        return SyncStateRow(
            canvas_id=row[0],
            file_path=row[1] or "",
            base_sha256=row[2] or "",
            local_sha256=row[3] or "",
            remote_sha256=row[4] or "",
            gdoc_rev_id=row[5] or "",
            base_text=row[6] or "",
            updated_at=row[7] or "",
        )

    def _upsert_state(
        self,
        *,
        canvas_id: str,
        file_path: str,
        base_sha256: str,
        local_sha256: str,
        remote_sha256: str,
        gdoc_rev_id: str,
        base_text: str,
        updated_at: str,
    ) -> None:
        self.con.execute(
            """
            INSERT INTO sync_state (
                canvas_id, file_path, base_sha256, local_sha256,
                remote_sha256, gdoc_rev_id, base_text, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(canvas_id) DO UPDATE SET
                file_path = excluded.file_path,
                base_sha256 = excluded.base_sha256,
                local_sha256 = excluded.local_sha256,
                remote_sha256 = excluded.remote_sha256,
                gdoc_rev_id = excluded.gdoc_rev_id,
                base_text = excluded.base_text,
                updated_at = excluded.updated_at
            """,
            (
                canvas_id,
                file_path,
                base_sha256,
                local_sha256,
                remote_sha256,
                gdoc_rev_id,
                base_text,
                updated_at,
            ),
        )
        self.con.commit()

    def reconcile_canvas(
        self,
        canvas_id: str,
        local_text: str,
        remote_text: str,
        file_path: str = "",
        gdoc_rev_id: str = "",
        commit_state: bool = True,
    ) -> dict[str, Any]:
        """Reconcile local and remote versions of a canvas against stored base state.

        When ``commit_state=False``, the computed ``sync_state`` row is returned under
        ``pending_state`` instead of being written immediately, allowing two-phase callers
        to persist/push the merged content first and then call ``commit_reconcile_state()``.
        """
        self.ensure_schema()

        def _finalize(state_kwargs: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
            if commit_state:
                self._upsert_state(**state_kwargs)
            else:
                payload["pending_state"] = state_kwargs
            return payload

        local_text = "" if local_text is None else local_text
        remote_text = "" if remote_text is None else remote_text

        existing = self._get_state(canvas_id)
        eff_file_path = file_path or (existing.file_path if existing else "")
        eff_gdoc_rev_id = gdoc_rev_id or (existing.gdoc_rev_id if existing else "")

        local_sha = sha256_text(local_text)
        remote_sha = sha256_text(remote_text)
        now = _utc_now_iso()

        if local_sha == remote_sha:
            return _finalize(
                {
                    "canvas_id": canvas_id,
                    "file_path": eff_file_path,
                    "base_sha256": local_sha,
                    "local_sha256": local_sha,
                    "remote_sha256": remote_sha,
                    "gdoc_rev_id": eff_gdoc_rev_id,
                    "base_text": local_text,
                    "updated_at": now,
                },
                {
                    "canvas_id": canvas_id,
                    "action": "noop",
                    "merged_text": local_text,
                    "has_conflicts": False,
                    "conflict_count": 0,
                    "conflicts": [],
                    "base_sha256": local_sha,
                    "local_sha256": local_sha,
                    "remote_sha256": remote_sha,
                    "merged_sha256": local_sha,
                    "file_path": eff_file_path,
                    "gdoc_rev_id": eff_gdoc_rev_id,
                    "updated_at": now,
                },
            )

        if existing is None or not existing.base_sha256:
            base_text = ""
            base_sha = sha256_text("")
        else:
            base_text = existing.base_text
            base_sha = existing.base_sha256

        local_changed = local_sha != base_sha
        remote_changed = remote_sha != base_sha

        if local_changed and not remote_changed:
            return _finalize(
                {
                    "canvas_id": canvas_id,
                    "file_path": eff_file_path,
                    "base_sha256": local_sha,
                    "local_sha256": local_sha,
                    "remote_sha256": local_sha,
                    "gdoc_rev_id": eff_gdoc_rev_id,
                    "base_text": local_text,
                    "updated_at": now,
                },
                {
                    "canvas_id": canvas_id,
                    "action": "push_local",
                    "merged_text": local_text,
                    "has_conflicts": False,
                    "conflict_count": 0,
                    "conflicts": [],
                    "base_sha256": local_sha,
                    "local_sha256": local_sha,
                    "remote_sha256": remote_sha,
                    "merged_sha256": local_sha,
                    "file_path": eff_file_path,
                    "gdoc_rev_id": eff_gdoc_rev_id,
                    "updated_at": now,
                },
            )

        if remote_changed and not local_changed:
            return _finalize(
                {
                    "canvas_id": canvas_id,
                    "file_path": eff_file_path,
                    "base_sha256": remote_sha,
                    "local_sha256": remote_sha,
                    "remote_sha256": remote_sha,
                    "gdoc_rev_id": eff_gdoc_rev_id,
                    "base_text": remote_text,
                    "updated_at": now,
                },
                {
                    "canvas_id": canvas_id,
                    "action": "pull_remote",
                    "merged_text": remote_text,
                    "has_conflicts": False,
                    "conflict_count": 0,
                    "conflicts": [],
                    "base_sha256": remote_sha,
                    "local_sha256": local_sha,
                    "remote_sha256": remote_sha,
                    "merged_sha256": remote_sha,
                    "file_path": eff_file_path,
                    "gdoc_rev_id": eff_gdoc_rev_id,
                    "updated_at": now,
                },
            )

        base_text_valid = sha256_text(base_text) == base_sha
        if base_text_valid:
            merge_result = merge3(base_text, local_text, remote_text)
        else:
            # Stored base_sha256 exists, but base_text is missing or mismatched;
            # cannot safely diff against an inaccurate base (e.g. delete vs modify).
            local_lines = local_text.splitlines(keepends=True)
            remote_lines = remote_text.splitlines(keepends=True)
            conflict_block = "".join(_format_conflict_block(local_lines, remote_lines))
            merge_result = {
                "merged_text": conflict_block,
                "has_conflicts": True,
                "conflict_count": 1,
                "conflicts": [
                    {
                        "base_start": 0,
                        "base_end": 0,
                        "local": local_text,
                        "remote": remote_text,
                    }
                ],
            }
        merged_text: str = merge_result["merged_text"]
        merged_sha = sha256_text(merged_text)
        has_conflicts: bool = merge_result["has_conflicts"]
        conflict_count: int = merge_result["conflict_count"]
        conflicts: list[dict[str, Any]] = merge_result["conflicts"]

        if not has_conflicts:
            return _finalize(
                {
                    "canvas_id": canvas_id,
                    "file_path": eff_file_path,
                    "base_sha256": merged_sha,
                    "local_sha256": merged_sha,
                    "remote_sha256": merged_sha,
                    "gdoc_rev_id": eff_gdoc_rev_id,
                    "base_text": merged_text,
                    "updated_at": now,
                },
                {
                    "canvas_id": canvas_id,
                    "action": "merged_clean",
                    "merged_text": merged_text,
                    "has_conflicts": False,
                    "conflict_count": 0,
                    "conflicts": [],
                    "base_sha256": merged_sha,
                    "local_sha256": local_sha,
                    "remote_sha256": remote_sha,
                    "merged_sha256": merged_sha,
                    "file_path": eff_file_path,
                    "gdoc_rev_id": eff_gdoc_rev_id,
                    "updated_at": now,
                },
            )

        preserved_base_sha = existing.base_sha256 if existing else ""
        preserved_base_text = existing.base_text if existing else ""
        return _finalize(
            {
                "canvas_id": canvas_id,
                "file_path": eff_file_path,
                "base_sha256": preserved_base_sha,
                "local_sha256": local_sha,
                "remote_sha256": remote_sha,
                "gdoc_rev_id": eff_gdoc_rev_id,
                "base_text": preserved_base_text,
                "updated_at": now,
            },
            {
                "canvas_id": canvas_id,
                "action": "conflict",
                "merged_text": merged_text,
                "has_conflicts": True,
                "conflict_count": conflict_count,
                "conflicts": conflicts,
                "base_sha256": preserved_base_sha,
                "local_sha256": local_sha,
                "remote_sha256": remote_sha,
                "merged_sha256": merged_sha,
                "file_path": eff_file_path,
                "gdoc_rev_id": eff_gdoc_rev_id,
                "updated_at": now,
            },
        )

    def commit_reconcile_state(self, result: dict[str, Any]) -> bool:
        """Persist deferred ``pending_state`` from ``reconcile_canvas(..., commit_state=False)``."""
        pending = result.get("pending_state") if isinstance(result, dict) else None
        if not isinstance(pending, dict):
            return False
        self.ensure_schema()
        self._upsert_state(**pending)
        return True

    def _load_sync_state_indexes(
        self,
    ) -> tuple[dict[str, SyncStateRow], dict[str, SyncStateRow]]:
        by_path: dict[str, SyncStateRow] = {}
        by_id: dict[str, SyncStateRow] = {}
        cur = self.con.execute(
            """
            SELECT canvas_id, file_path, base_sha256, local_sha256,
                   remote_sha256, gdoc_rev_id, base_text, updated_at
            FROM sync_state
            """
        )
        for row in cur.fetchall():
            state = SyncStateRow(
                canvas_id=row[0],
                file_path=row[1] or "",
                base_sha256=row[2] or "",
                local_sha256=row[3] or "",
                remote_sha256=row[4] or "",
                gdoc_rev_id=row[5] or "",
                base_text=row[6] or "",
                updated_at=row[7] or "",
            )
            by_id[state.canvas_id] = state
            if state.file_path:
                by_path[state.file_path] = state
                try:
                    by_path[str(Path(state.file_path).resolve())] = state
                except OSError:
                    pass
        return by_path, by_id

    def _load_canvases_indexes(
        self,
    ) -> tuple[dict[str, tuple[str, str]], dict[str, tuple[str, str]], dict[str, tuple[str, str]]]:
        by_path: dict[str, tuple[str, str]] = {}
        by_id: dict[str, tuple[str, str]] = {}
        by_title: dict[str, tuple[str, str]] = {}

        from .db import find_table_schema, resolve_canvas_content
        cv_schema = find_table_schema(self.con, "canvases")
        if not cv_schema:
            return by_path, by_id, by_title

        cols = {
            row[1]
            for row in self.con.execute(f'PRAGMA "{cv_schema}".table_info(canvases)').fetchall()
        }
        id_col = "id" if "id" in cols else ("canvas_id" if "canvas_id" in cols else None)
        if id_col is None:
            return by_path, by_id, by_title

        title_col = "title" if "title" in cols else None
        content_col = "content" if "content" in cols else ("text" if "text" in cols else None)
        path_col = "file_path" if "file_path" in cols else ("path" if "path" in cols else None)
        hash_col = next(
            (c for c in ("sha256", "content_sha256", "content_hash") if c in cols),
            None,
        )

        select_cols = [
            id_col,
            title_col or "''",
            content_col or "''",
            path_col or "''",
            hash_col or "''",
        ]
        cur = self.con.execute(f"SELECT {', '.join(select_cols)} FROM canvases")
        for row in cur.fetchall():
            cid = str(row[0])
            title = str(row[1] or "")
            fpath = str(row[3] or "")
            content = resolve_canvas_content(fpath, row[2])
            stored_hash = str(row[4] or "")
            canvas_sha = stored_hash if stored_hash else sha256_text(content)
            entry = (cid, canvas_sha)

            by_id[cid] = entry
            if fpath:
                by_path[fpath] = entry
                try:
                    by_path[str(Path(fpath).resolve())] = entry
                except OSError:
                    pass
            if title:
                norm = _normalize_key(title)
                if norm and norm not in by_title:
                    by_title[norm] = entry

        return by_path, by_id, by_title

    def scan_local_folder(self, folder_path: Path) -> dict[str, Any]:
        """Scan a local folder for ``.md`` and ``.txt`` files and compare against DB state."""
        self.ensure_schema()

        root = Path(folder_path)
        if not root.exists() or not root.is_dir():
            return {
                "folder": str(root),
                "scanned_count": 0,
                "unchanged": [],
                "local_modified": [],
                "new_local_files": [],
            }

        sync_by_path, sync_by_id = self._load_sync_state_indexes()
        canvas_by_path, canvas_by_id, canvas_by_title = self._load_canvases_indexes()

        files = sorted(
            p
            for p in root.rglob("*")
            if p.is_file() and p.suffix.lower() in SUPPORTED_EXTENSIONS
        )

        unchanged: list[dict[str, Any]] = []
        local_modified: list[dict[str, Any]] = []
        new_local_files: list[dict[str, Any]] = []

        root_resolved = root.resolve()
        for path in files:
            try:
                resolved_path = path.resolve()
                if not resolved_path.is_relative_to(root_resolved):
                    continue
                resolved_str = str(resolved_path)
                raw_str = str(path)
                rel_str = str(path.relative_to(root))
                stem = path.stem
                norm_stem = _normalize_key(stem)

                text = path.read_text(encoding="utf-8", errors="replace")
                current_sha = sha256_text(text)
                size_bytes = path.stat().st_size
            except OSError:
                continue

            state = (
                sync_by_path.get(resolved_str)
                or sync_by_path.get(raw_str)
                or sync_by_path.get(rel_str)
                or sync_by_id.get(stem)
            )
            if state is not None:
                expected_sha = state.base_sha256 or state.local_sha256
                record = {
                    "file_path": raw_str,
                    "relative_path": rel_str,
                    "canvas_id": state.canvas_id,
                    "local_sha256": current_sha,
                    "base_sha256": expected_sha,
                    "size_bytes": size_bytes,
                }
                if current_sha == expected_sha:
                    unchanged.append(record)
                else:
                    local_modified.append(record)
                continue

            canvas_match = (
                canvas_by_path.get(resolved_str)
                or canvas_by_path.get(raw_str)
                or canvas_by_path.get(rel_str)
                or canvas_by_id.get(stem)
                or (canvas_by_title.get(norm_stem) if norm_stem else None)
            )
            if canvas_match is not None:
                canvas_id, canvas_sha = canvas_match
                record = {
                    "file_path": raw_str,
                    "relative_path": rel_str,
                    "canvas_id": canvas_id,
                    "local_sha256": current_sha,
                    "base_sha256": canvas_sha,
                    "size_bytes": size_bytes,
                }
                if current_sha == canvas_sha:
                    unchanged.append(record)
                else:
                    local_modified.append(record)
                continue

            new_local_files.append(
                {
                    "file_path": raw_str,
                    "relative_path": rel_str,
                    "canvas_id": None,
                    "local_sha256": current_sha,
                    "base_sha256": None,
                    "size_bytes": size_bytes,
                }
            )

        return {
            "folder": str(root),
            "scanned_count": len(unchanged) + len(local_modified) + len(new_local_files),
            "unchanged_count": len(unchanged),
            "local_modified_total": len(local_modified),
            "new_local_files_total": len(new_local_files),
            "local_modified": local_modified[:100],
            "new_local_files": new_local_files[:100],
            "truncated": len(local_modified) > 100 or len(new_local_files) > 100,
        }
