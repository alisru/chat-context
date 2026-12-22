"""Tests for dependency-less PDF/DOCX/HTML document exporter (ctx/doc_export.py)."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
import zipfile
from pathlib import Path

from ctx.doc_export import DEFAULT_DOCS_EXPORT_DIR, export_document

SAMPLE_MD = """# Test Resume
Coonabarabran, NSW, Australia
Bluesky: https://bsky.app/profile/judgement-bot.bsky.social

---

## Experience
### Lead Developer - Alethekanon
- Built an automated **AI moral auditing** bot.
- Link: [Chat Context](https://github.com/alisru/chat-context)
"""


class TestDocExport(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(dir=str(DEFAULT_DOCS_EXPORT_DIR.parent))
        self.out_dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_builtin_pdf_valid_and_has_uri(self) -> None:
        out = self.out_dir / "sample_builtin.pdf"
        res = export_document(content=SAMPLE_MD, title="Sample", fmt="pdf", out_path=str(out), engine="builtin")
        self.assertTrue(res.get("ok"), res)
        self.assertEqual(res.get("engine"), "builtin")
        raw = out.read_bytes()
        self.assertTrue(raw.startswith(b"%PDF-1.4"))
        self.assertIn(b"https://bsky.app/profile/judgement-bot.bsky.social", raw)
        self.assertIn(b"https://github.com/alisru/chat-context", raw)

    def test_auto_pdf_succeeds(self) -> None:
        out = self.out_dir / "sample_auto.pdf"
        res = export_document(content=SAMPLE_MD, title="Sample Auto", fmt="pdf", out_path=str(out), engine="auto")
        self.assertTrue(res.get("ok"), res)
        self.assertIn(res.get("engine"), ("browser", "builtin"))
        raw = out.read_bytes()
        self.assertTrue(raw.startswith(b"%PDF-"))
        self.assertGreater(len(raw), 500)

    def test_builtin_docx_valid_ooxml(self) -> None:
        out = self.out_dir / "sample_builtin.docx"
        res = export_document(content=SAMPLE_MD, title="Sample DOCX", fmt="docx", out_path=str(out), engine="builtin")
        self.assertTrue(res.get("ok"), res)
        self.assertEqual(res.get("engine"), "builtin")
        with zipfile.ZipFile(out, "r") as zf:
            names = set(zf.namelist())
            self.assertIn("[Content_Types].xml", names)
            self.assertIn("word/document.xml", names)
            self.assertIn("word/_rels/document.xml.rels", names)
            doc_xml = zf.read("word/document.xml").decode("utf-8")
            rels_xml = zf.read("word/_rels/document.xml.rels").decode("utf-8")
            self.assertIn("Test Resume", doc_xml)
            self.assertIn("https://bsky.app/profile/judgement-bot.bsky.social", rels_xml)

    def test_auto_docx_succeeds(self) -> None:
        out = self.out_dir / "sample_auto.docx"
        res = export_document(content=SAMPLE_MD, title="Sample Auto DOCX", fmt="docx", out_path=str(out), engine="auto")
        self.assertTrue(res.get("ok"), res)
        self.assertIn(res.get("engine"), ("pandoc", "builtin"))
        self.assertTrue(zipfile.is_zipfile(out))

    def test_export_from_canvas_db(self) -> None:
        con = sqlite3.connect(":memory:")
        con.row_factory = sqlite3.Row
        con.execute("CREATE TABLE canvases (id TEXT PRIMARY KEY, title TEXT, content TEXT, type TEXT)")
        con.execute(
            "INSERT INTO canvases (id, title, content, type) VALUES (?, ?, ?, ?)",
            ("cv-1", "Canvas Resume", SAMPLE_MD, "markdown"),
        )
        out = self.out_dir / "from_canvas.pdf"
        res = export_document(con=con, canvas_id="cv-1", fmt="pdf", out_path=str(out), engine="builtin")
        self.assertTrue(res.get("ok"), res)
        self.assertEqual(res.get("canvas_id"), "cv-1")
        self.assertTrue(out.read_bytes().startswith(b"%PDF-1.4"))

    def test_blocks_path_traversal(self) -> None:
        res = export_document(
            content=SAMPLE_MD,
            title="Bad",
            fmt="pdf",
            out_path="C:\\Windows\\System32\\evil.pdf",
            engine="builtin",
        )
        self.assertFalse(res.get("ok"))
        self.assertIn("outside allowed", str(res.get("error", "")).lower())


if __name__ == "__main__":
    unittest.main()
