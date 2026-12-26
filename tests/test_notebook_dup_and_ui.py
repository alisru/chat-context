import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from ctx import db, ingest

ROOT = Path(__file__).resolve().parent.parent
CONTENT_JS = ROOT / "extension" / "chrome_extension" / "content.js"


class TestNotebookCorrelationAndSidebarUI(unittest.TestCase):
    def test_correlate_notebook_data_blocks_vol2_and_matches_chats(self):
        orig_db = db.DB_PATH
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            db.DB_PATH = Path(tmp) / "test_nb_corr.sqlite"
            try:
                db.init_db()
                con = db.connect()
                try:
                    ok1, ch_canvas = ingest.ingest_payload(con, {
                        "url": "https://gemini.google.com/app/canvaschat1",
                        "source": "gemini",
                        "title": "Action-Oriented Bible Translation Strategy - Google Gemini",
                        "messages": [{"role": "user", "text": "Lexicon planning"}],
                        "canvases": [
                            {
                                "title": "14 Plane Invariant Lexicon",
                                "type": "markdown",
                                "content": "# 14 Plane Invariant Lexicon\n\n" + ("details " * 20),
                            },
                            {
                                "title": "Operational Reflections Master",
                                "type": "markdown",
                                "content": "# Operational Reflections Master\n\n" + ("notes " * 20),
                            },
                        ],
                    })
                    self.assertTrue(ok1)

                    ok2, ch_plain = ingest.ingest_payload(con, {
                        "url": "https://gemini.google.com/app/planchat2",
                        "source": "gemini",
                        "title": "Epistemic Bible Translation Planning - Google Gemini",
                        "messages": [{"role": "user", "text": "Translation plan"}],
                    })
                    self.assertTrue(ok2)

                    ok3, nb_id = ingest.ingest_payload(con, {
                        "url": "https://notebooklm.google.com/notebook/nbtestcorr",
                        "source": "notebooklm",
                        "title": "Epistemic Bible Test Notebook",
                        "messages": [{"role": "assistant", "text": "Snapshot"}],
                        "notebook_sources": [
                            {"title": "14_PLANE_INVARIANT_LEXICON.md", "source_type": "Google Doc"},
                            {"title": "14_PLANE_INVARIANT_LEXICON_VOL_2.md", "source_type": "Google Doc"},
                            {"title": "OPERATIONAL_REFLECTIONS_MASTER_VOL_2.md", "source_type": "Google Doc"},
                            {"title": "Epistemic Bible Translation Planning - Google Gemini.md", "source_type": "Generated Text"},
                        ],
                    })
                    self.assertTrue(ok3)

                    rows = {
                        r["title"]: dict(r)
                        for r in con.execute(
                            "SELECT title, matched_canvas_id, matched_chat_id, match_score FROM notebook_sources WHERE notebook_id=?",
                            (nb_id,),
                        ).fetchall()
                    }
                    self.assertTrue(rows["14_PLANE_INVARIANT_LEXICON.md"]["matched_canvas_id"])
                    self.assertEqual(rows["14_PLANE_INVARIANT_LEXICON.md"]["matched_chat_id"], ch_canvas)
                    self.assertEqual(rows["14_PLANE_INVARIANT_LEXICON.md"]["match_score"], 1.0)

                    self.assertEqual(rows["14_PLANE_INVARIANT_LEXICON_VOL_2.md"]["matched_canvas_id"], "")
                    self.assertEqual(rows["14_PLANE_INVARIANT_LEXICON_VOL_2.md"]["matched_chat_id"], "")
                    self.assertEqual(rows["OPERATIONAL_REFLECTIONS_MASTER_VOL_2.md"]["matched_canvas_id"], "")
                    self.assertEqual(rows["OPERATIONAL_REFLECTIONS_MASTER_VOL_2.md"]["matched_chat_id"], "")

                    self.assertEqual(rows["Epistemic Bible Translation Planning - Google Gemini.md"]["matched_canvas_id"], "")
                    self.assertEqual(rows["Epistemic Bible Translation Planning - Google Gemini.md"]["matched_chat_id"], ch_plain)
                    self.assertEqual(rows["Epistemic Bible Translation Planning - Google Gemini.md"]["match_score"], 1.0)
                finally:
                    con.close()
            finally:
                db.DB_PATH = orig_db

    def test_content_js_syntax_and_notebook_ui_contracts(self):
        src = CONTENT_JS.read_text(encoding="utf-8")
        # Contextual Upload chat label + no hardcoded reset back to Upload .md on timeout
        self.assertIn("type === 'canvases' ? '📄 Upload .md' : '📄 Upload chat'", src)
        self.assertNotIn("setTimeout(() => { nlmBtn.textContent = '📄 Upload .md'; }, 2600);", src)
        # Full canvas fetch on upload
        self.assertIn("action: 'GET_CANVAS_FULL', canvas_id: item.id", src)
        # Duplicate & update-needed button states
        self.assertIn("nlmBtn.textContent = '✓ In Notebook';", src)
        self.assertIn("nlmBtn.textContent = '↻ Update in Notebook';", src)
        self.assertIn("Delete old \"${prevSourceTitle}\" from Sources", src)
        # Mockup card layout: .md suffix after truncated title, md/size badges in footer-meta
        self.assertIn("ctx-card-title-text", src)
        self.assertIn("ctx-card-title-ext", src)
        self.assertIn("ctx-card-footer-meta", src)
        self.assertIn("if (t === 'markdown' || t === 'md') return '🎨 md';", src)
        # Header wrapping to prevent right-edge clipping
        header_idx = src.index(".ctx-drawer-header {")
        self.assertIn("flex-wrap: wrap;", src[header_idx:header_idx + 220])
        # Inline canvas viewer regression: no undefined typeLabel, clear renderedId on reset/close
        self.assertNotIn("typeLabel", src)
        self.assertIn("String(cv?.type || '').toLowerCase()", src)
        self.assertIn("delete ren.dataset.renderedId;", src)
        self.assertIn("delete renderedEl.dataset.renderedId;", src)

        node = shutil.which("node")
        if node:
            chk = subprocess.run([node, "--check", str(CONTENT_JS)], capture_output=True, text=True)
            self.assertEqual(chk.returncode, 0, f"node --check failed: {chk.stderr}")


if __name__ == "__main__":
    unittest.main()
