"""Tests for v2.6.2 unified skills/ auto-harvesting & Gemini Skill Card scraping."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from ctx import db as ctx_db
from ctx import mcp_server, skills_library
from ctx.server import app


class TestV262SkillsAutoHarvest(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.root = Path(self._td.name)
        self.db_path = self.root / "context.sqlite"
        self.lib_dir = self.root / "skills"
        self.bundled_dir = self.root / "mcp_skill_pack" / "skills"
        self.claude_dir = self.root / "claude_skills"

        ctx_db.init_db(self.db_path)
        con = ctx_db.connect(self.db_path)
        con.execute(
            "INSERT INTO chats (id, source, title, url, updated) VALUES (?, ?, ?, ?, ?)",
            ("gemini-cook1", "gemini", "Cookoff Audit", "https://gemini.google.com/app/cook1", "2026-12-11T00:00:00Z"),
        )
        # 1. Archived YAML canvas
        yaml_canvas = (
            "---\nname: yaml-canvas-skill\ndescription: Extracted directly from a YAML frontmatter canvas.\n---\n\n"
            "# Instructions\nRun step one, step two, and verify all outputs thoroughly.\n"
        )
        con.execute(
            "INSERT INTO canvases (id, chat_id, title, type, content, updated) VALUES (?, ?, ?, ?, ?, ?)",
            ("cv-yaml-1", "gemini-cook1", "yaml-canvas-skill", "markdown", yaml_canvas, "2026-12-11T00:00:00Z"),
        )
        con.execute(
            "INSERT INTO canvases_fts (rowid, title, content) SELECT rowid, title, content FROM canvases WHERE id='cv-yaml-1'"
        )

        # 2. Scraped Gemini inline Skill Card (NO YAML frontmatter!)
        card_body = (
            "# Iterative Agent Refinement\n\n"
            "Multi-generation evolutionary critique-rewrite-vote loop across numbered corpora.\n\n"
            "## Steps\n1. Dispatch 10 agents in 2 parallel waves of 5.\n2. Run blind peer grading.\n"
        )
        con.execute(
            "INSERT INTO canvases (id, chat_id, title, type, content, updated) VALUES (?, ?, ?, ?, ?, ?)",
            ("skill-card-1", "gemini-cook1", "iterative-agent-refinement", "markdown", card_body, "2026-12-11T01:00:00Z"),
        )

        # 3. Archived assistant turn with fenced SKILL.md
        fenced_msg = (
            "Here is your saved skill:\n\n```markdown\n---\n"
            "name: fenced-chat-skill\n"
            "description: Extracted from a fenced markdown block in an assistant turn.\n"
            "---\n\n# Workflow\nAlways run verification checks before shipping any patch.\n```\n"
        )
        con.execute(
            "INSERT INTO messages (chat_id, idx, role, text) VALUES (?, ?, ?, ?)",
            ("gemini-cook1", 1, "assistant", fenced_msg),
        )
        con.execute(
            "INSERT INTO chunks (chat_id, idx, text) VALUES (?, ?, ?)",
            ("gemini-cook1", 1, fenced_msg),
        )
        con.execute(
            "INSERT INTO chunks_fts (rowid, text) SELECT id, text FROM chunks WHERE chat_id='gemini-cook1'"
        )
        con.commit()
        con.close()

    def tearDown(self):
        self._td.cleanup()

    def test_harvest_all_skills_materializes_all_sources(self):
        # Bundled MCP skill + resource
        (self.bundled_dir / "mcp-recall" / "scripts").mkdir(parents=True)
        (self.bundled_dir / "mcp-recall" / "SKILL.md").write_text(
            "---\nname: mcp-recall\ndescription: Recall past chats via MCP.\n---\n\nUse search_chats first.\n",
            encoding="utf-8",
        )
        (self.bundled_dir / "mcp-recall" / "scripts" / "helper.py").write_text("print('ok')\n", encoding="utf-8")

        # Local Claude agent skill
        (self.claude_dir / "browser-qa").mkdir(parents=True)
        (self.claude_dir / "browser-qa" / "SKILL.md").write_text(
            "---\nname: browser-qa\ndescription: Verify UI in headless browser.\n---\n\nLaunch headless Chrome and assert DOM.\n",
            encoding="utf-8",
        )

        # Pre-existing manual edit in library that must NOT be clobbered when overwrite=False
        (self.lib_dir / "browser-qa").mkdir(parents=True)
        (self.lib_dir / "browser-qa" / "SKILL.md").write_text(
            "---\nname: browser-qa\ndescription: My custom edited version.\n---\n\nCustom manual instructions kept intact.\n",
            encoding="utf-8",
        )

        res = skills_library.harvest_all_skills(
            overwrite=False,
            skills_dir=self.lib_dir,
            db_path=self.db_path,
            bundled_dir=self.bundled_dir,
            agent_dirs={"claude": self.claude_dir},
        )

        self.assertTrue(res["ok"])
        self.assertEqual(res["harvested_count"], 4)
        self.assertEqual(res["total_in_library"], 5)

        self.assertTrue((self.lib_dir / "mcp-recall" / "SKILL.md").is_file())
        self.assertTrue((self.lib_dir / "mcp-recall" / "scripts" / "helper.py").is_file())
        self.assertTrue((self.lib_dir / "yaml-canvas-skill" / "SKILL.md").is_file())
        self.assertTrue((self.lib_dir / "iterative-agent-refinement" / "SKILL.md").is_file())
        self.assertTrue((self.lib_dir / "fenced-chat-skill" / "SKILL.md").is_file())

        card_md = (self.lib_dir / "iterative-agent-refinement" / "SKILL.md").read_text(encoding="utf-8")
        self.assertTrue(card_md.startswith("---\nname: iterative-agent-refinement\ndescription:"))
        self.assertIn("Dispatch 10 agents", card_md)

        self.assertIn(
            "Custom manual instructions kept intact.",
            (self.lib_dir / "browser-qa" / "SKILL.md").read_text(encoding="utf-8"),
        )

    def test_harvest_from_payload_realtime_ingest(self):
        payload = {
            "id": "gemini-live-1",
            "source": "gemini",
            "canvases": [
                {
                    "id": "skill-card-evolutionary-feature-tournament",
                    "title": "evolutionary-feature-tournament",
                    "type": "skill",
                    "content": "Clean-room generative feature tournament graded blindly by 3 Cold Kanon Critics with PURSUE/CULL verdicts.",
                }
            ],
            "messages": [
                {"role": "user", "text": "Save my tournament skill"},
                {
                    "role": "assistant",
                    "text": (
                        "Saved!\n```markdown\n---\nname: size-weighted-bug-swarm\n"
                        "description: 10-agent LOC-weighted overlapping bug finder synced with CHANGELOG.md.\n"
                        "---\n\nPartition repo into 10 shards by file size and dispatch 2 waves of 5.\n```"
                    ),
                },
            ],
        }

        res = skills_library.harvest_from_payload(payload, skills_dir=self.lib_dir)
        self.assertTrue(res["ok"])
        self.assertEqual(res["harvested_count"], 2)
        self.assertTrue((self.lib_dir / "evolutionary-feature-tournament" / "SKILL.md").is_file())
        self.assertTrue((self.lib_dir / "size-weighted-bug-swarm" / "SKILL.md").is_file())

    def test_api_and_mcp_harvest_skills(self):
        client = TestClient(app)
        r = client.post("/api/skills/harvest", json={"overwrite": False, "include_local_agents": False, "include_archive": False})
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertTrue(body["ok"])
        self.assertIn("skills_dir", body)

        tool_names = [t["name"] for t in mcp_server.TOOLS]
        self.assertEqual(len(tool_names), 65)
        self.assertIn("list_skills", tool_names)


if __name__ == "__main__":
    unittest.main()
