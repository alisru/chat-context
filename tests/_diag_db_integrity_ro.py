"""Read-only SQLite integrity diagnostic for data/*.sqlite and data/*.db."""
from __future__ import annotations

import sqlite3
import unittest
from pathlib import Path

from ctx import db


class TestDiagDbIntegrityRO(unittest.TestCase):
    def test_readonly_integrity_check(self) -> None:
        data_dir = db.ROOT / "data"
        candidates = sorted(
            p for p in data_dir.glob("*")
            if p.is_file() and p.suffix.lower() in {".sqlite", ".db", ".sqlite3"}
        )
        print(f"DB_FILES_FOUND={len(candidates)}")
        for p in candidates:
            uri = f"file:{p.as_posix()}?mode=ro"
            print(f"--- CHECK {p.name} ({p.stat().st_size:,} bytes) ---")
            try:
                con = sqlite3.connect(uri, uri=True)
                try:
                    qc = con.execute("PRAGMA quick_check(10)").fetchall()
                    print(f"  quick_check={qc}")
                    for fts in ("chunks_fts", "canvases_fts", "memory_notes_fts"):
                        exists = con.execute(
                            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (fts,)
                        ).fetchone()
                        if exists:
                            try:
                                cnt = con.execute(f"SELECT COUNT(*) FROM {fts}").fetchone()[0]
                                print(f"  fts.{fts} COUNT(*)={cnt}")
                            except Exception as exc:
                                print(f"  fts.{fts} ERROR={exc!r}")
                finally:
                    con.close()
            except Exception as exc:
                print(f"  OPEN_ERROR={exc!r}")


if __name__ == "__main__":
    unittest.main()
