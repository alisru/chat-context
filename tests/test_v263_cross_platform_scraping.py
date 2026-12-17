"""v2.6.3 tests: cross-platform ChatGPT/Claude canvas & skill scraping, typing, and harvesting."""
import sqlite3
import tempfile
import unittest
from pathlib import Path

from ctx import db as ctx_db
from ctx import ingest as ctx_ingest
from ctx import skills_library


class TestV263CrossPlatformScraping(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.db_path = self.tmp_dir / "chat_context.db"
        self.skills_dir = self.tmp_dir / "skills"
        self.canvases_dir = self.tmp_dir / "canvases"
        self.canvases_dir.mkdir(parents=True, exist_ok=True)
        self._orig_canvases_dir = ctx_ingest.CANVASES_DIR
        ctx_ingest.CANVASES_DIR = self.canvases_dir
        self.con = ctx_db.connect(self.db_path)
        ctx_db.init_db(self.db_path)

    def tearDown(self):
        self.con.close()
        ctx_ingest.CANVASES_DIR = self._orig_canvases_dir
        self._tmp.cleanup()

    def test_ingest_auto_classifies_yaml_canvas_as_skill_and_updates_type(self):
        skill_body = (
            "---\n"
            "name: convergence-test\n"
            'description: "Execute the five-phase structural judgement protocol."\n'
            "---\n\n"
            "# Convergence Test\n\n"
            "Run the five-phase judgement protocol on any claim or institution.\n"
        )
        # First ingest with legacy generic type 'markdown' -> should auto-upgrade to 'skill'
        payload = {
            "id": "claude-abc123",
            "source": "claude",
            "title": "Test Auto Skill Type",
            "url": "https://claude.ai/chat/abc123",
            "messages": [{"role": "user", "text": "show skill"}, {"role": "assistant", "text": "here it is"}],
            "canvases": [{"id": "claude-pane-conv", "title": "convergence-test", "type": "markdown", "content": skill_body}],
        }
        ok, _ = ctx_ingest.ingest_payload(self.con, payload)
        self.assertTrue(ok)
        row = self.con.execute("SELECT type, title FROM canvases WHERE chat_id='claude-abc123'").fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row["type"], "skill")

        # Simulate legacy DB row stored as 'markdown' and verify re-ingest updates type to 'skill'
        self.con.execute("UPDATE canvases SET type='markdown' WHERE chat_id='claude-abc123'")
        self.con.commit()
        ok2, _ = ctx_ingest.ingest_payload(self.con, payload)
        self.assertTrue(ok2)
        row2 = self.con.execute("SELECT type FROM canvases WHERE chat_id='claude-abc123'").fetchone()
        self.assertEqual(row2["type"], "skill")

    def test_ingest_ref_never_clobbers_full_document_or_skill(self):
        payload = {
            "id": "chatgpt-wb-test",
            "source": "chatgpt",
            "title": "Create test canvas",
            "url": "https://chatgpt.com/c/wb-test",
            "messages": [{"role": "user", "text": "test"}, {"role": "assistant", "text": "[[CANVAS: Test Workspace]]"}],
            "canvases": [
                {
                    "id": "chatgpt-wb-62841",
                    "title": "Test Workspace",
                    "type": "document",
                    "content": "# Test Workspace\n\nThis is the inline editable version.\n\n- [ ] Edit text inline\n",
                },
                {
                    "id": "chatgpt-file-test-workspace",
                    "title": "Test Workspace",
                    "type": "file_ref",
                    "content": "Downloadable ChatGPT file: test-workspace.md (Document) — longer stub text to test priority",
                },
            ],
        }
        ok, _ = ctx_ingest.ingest_payload(self.con, payload)
        self.assertTrue(ok)
        rows = self.con.execute("SELECT type, content FROM canvases WHERE chat_id='chatgpt-wb-test'").fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["type"], "document")
        self.assertIn("- [ ] Edit text inline", rows[0]["content"])

    def test_harvest_from_payload_claude_skill_and_skips_refs(self):
        claude_skill_md = (
            "---\n"
            "name: test-skill\n"
            'description: "A harmless test skill for checking how skills look in the Claude interface."\n'
            "---\n\n"
            "# Test Skill\n\n"
            "This is a minimal test skill with no real function.\n"
        )
        payload = {
            "id": "claude-aad3e1d9",
            "source": "claude",
            "title": "Test skill UI",
            "canvases": [
                {
                    "id": "claude-skill-test-skill",
                    "title": "test-skill",
                    "type": "skill",
                    "content": claude_skill_md,
                },
                {
                    "id": "claude-ref-other-1",
                    "title": "other-skill.md",
                    "type": "skill_ref",
                    "content": "Claude Skill card (Skill): other-skill.md — open side pane to capture full body",
                },
            ],
            "messages": [
                {
                    "role": "assistant",
                    "text": "```markdown\n---\nname: my-skill\ndescription: \"Placeholder example in prose only.\"\n---\n\nBody text that is long enough to pass length checks easily.\n```",
                }
            ],
        }
        res = skills_library.harvest_from_payload(payload, skills_dir=self.skills_dir)
        self.assertEqual(res["harvested_count"], 1)
        self.assertEqual(res["harvested"][0]["slug"], "test-skill")
        self.assertTrue((self.skills_dir / "test-skill" / "SKILL.md").is_file())
        self.assertFalse((self.skills_dir / "other-skill-md").exists())
        self.assertFalse((self.skills_dir / "my-skill").exists())

        # Longer edited version of the explicit skill card should update cleanly
        longer_md = claude_skill_md + "\n## Expected response\nKeep the reply to one or two plain sentences.\n"
        payload["canvases"][0]["content"] = longer_md
        res2 = skills_library.harvest_from_payload(payload, skills_dir=self.skills_dir)
        self.assertEqual(res2["harvested_count"], 1)
        saved = (self.skills_dir / "test-skill" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("Expected response", saved)

    def test_content_js_has_v263_cross_platform_extractors(self):
        js_path = Path(__file__).resolve().parent.parent / "extension" / "chrome_extension" / "content.js"
        js = js_path.read_text(encoding="utf-8")
        for needle in (
            "function extractChatGPTCanvases()",
            "function extractClaudeCanvases()",
            'data-client-defined-widget="writing_block"',
            'data-testid="chatgpt-writing-block"',
            "data-markdown-copy-text",
            'data-testid="chat-side-pane"',
            'data-skill-file-viewer="true"',
            "data-skill-description",
            "#wiggle-file-content",
            'data-testid="file-card-block"',
            "canvases: extractCanvases()",
        ):
            self.assertIn(needle, js, f"Missing expected v2.6.3 selector/function in content.js: {needle}")


if __name__ == "__main__":
    unittest.main()
