"""One-time backfill: apply the current secret redaction to text stored before the patterns existed.

    python -m ctx.scrub_secrets --dry-run            # counts only; never prints secret text
    python -m ctx.scrub_secrets                      # scrub the default DB (backup written first)
    python -m ctx.scrub_secrets --db other.sqlite    # repeatable, e.g. a separate canvases DB
    python -m ctx.scrub_secrets --files canvases     # also rewrite on-disk canvas copies (repeatable)

Stop the server first if you can. A .pre-scrub.bak copy is made unless --no-backup; delete it once
you have checked the result, because it still contains the old text.
"""
from __future__ import annotations

import argparse
import shutil
import sqlite3
from pathlib import Path

from .ingest import redact_secrets

_TARGETS = (
    ("messages", "rowid", "text"),
    ("chunks", "id", "text"),
    ("canvases", "rowid", "title"),
    ("canvases", "rowid", "content"),
    ("memory_notes", "id", "title"),
    ("memory_notes", "id", "content"),
    ("scribe_entries", "rowid", "text"),
)
_TEXT_SUFFIXES = {".md", ".txt", ".html", ".json", ".py", ".js", ".css", ".csv"}


def _has_col(con: sqlite3.Connection, table: str, col: str) -> bool:
    try:
        return col in {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
    except sqlite3.Error:
        return False


def scrub_db(path: str | Path, dry_run: bool = False, backup: bool = True, vacuum: bool = True) -> dict:
    path = Path(path)
    if not path.is_file():
        print(f"skip (not found): {path}")
        return {}
    if backup and not dry_run:
        shutil.copy2(path, str(path) + ".pre-scrub.bak")
    con = sqlite3.connect(str(path), timeout=60)
    changed: dict[str, int] = {}
    try:
        con.execute("PRAGMA secure_delete=ON")
        for table, key, col in _TARGETS:
            if not _has_col(con, table, col):
                continue
            updates = []
            for rid, val in con.execute(f"SELECT {key}, {col} FROM {table} WHERE {col} IS NOT NULL"):
                if isinstance(val, str):
                    new = redact_secrets(val)
                    if new != val:
                        updates.append((new, rid))
            if updates:
                changed[f"{table}.{col}"] = len(updates)
                if not dry_run:
                    con.executemany(f"UPDATE {table} SET {col}=? WHERE {key}=?", updates)
        if not dry_run and changed:
            if any(k.startswith("chunks.") for k in changed):
                try:
                    con.execute("INSERT INTO chunks_fts(chunks_fts) VALUES('rebuild')")
                except sqlite3.Error as e:
                    print(f"warning: chunks_fts rebuild failed ({e}); run a full reindex")
            con.commit()
            if vacuum:
                try:
                    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                    con.execute("VACUUM")
                except sqlite3.Error as e:
                    print(f"warning: VACUUM skipped ({e}); freed pages may still hold old text")
    finally:
        con.close()
    return changed


def scrub_files(root: str | Path, dry_run: bool = False) -> int:
    n = 0
    for p in Path(root).rglob("*"):
        try:
            if not p.is_file() or p.suffix.lower() not in _TEXT_SUFFIXES or p.stat().st_size > 5_000_000:
                continue
            raw = p.read_bytes().decode("utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        new = redact_secrets(raw)
        if new != raw:
            n += 1
            if not dry_run:
                p.write_bytes(new.encode("utf-8"))
    return n


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", action="append", default=[], help="SQLite file (repeatable); default: ctx.db.DB_PATH")
    ap.add_argument("--files", action="append", default=[], help="Folder of on-disk copies to scrub (repeatable)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-backup", action="store_true")
    ap.add_argument("--no-vacuum", action="store_true")
    a = ap.parse_args(argv)
    dbs = list(a.db)
    if not dbs:
        from .db import DB_PATH
        dbs = [str(DB_PATH)]
    verb = "would change" if a.dry_run else "changed"
    for d in dbs:
        res = scrub_db(d, a.dry_run, not a.no_backup, not a.no_vacuum)
        print(f"{d}: " + (", ".join(f"{k}={v}" for k, v in res.items()) or "nothing to scrub") + f" ({verb})")
    for f in a.files:
        print(f"{f}: {scrub_files(f, a.dry_run)} file(s) {verb}")
    if not a.dry_run and not a.no_backup:
        print("Reminder: delete the *.pre-scrub.bak copies after verifying; they still contain the old text.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
