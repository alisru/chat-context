import tempfile
import unittest
from pathlib import Path

from ctx import db, skills_library
from ctx.storage_codec import compress_text


class TestV261SkillsArchiveMiner(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.root = Path(self._td.name)
        self.db_path = self.root / "chats.sqlite"
        self.skills_dir = self.root / "skills"
        self.agent_dir = self.root / "agent_claude"
        db.init_db(self.db_path)
        self.con = db.connect(self.db_path)

        self.con.execute(
            "INSERT INTO chats(id, source, title, url, updated) VALUES(?,?,?,?,?)",
            ("c1", "gemini", "Dialectical Lab Skill", "https://gemini.google.com/app/s1", "2026-12-10T10:00:00"),
        )
        self.con.execute(
            "INSERT INTO chats(id, source, title, url, updated) VALUES(?,?,?,?,?)",
            ("c2", "gemini", "Recursive Brain Skill", "https://gemini.google.com/app/s2", "2026-12-11T10:00:00"),
        )

        canvas_skill = (
            "---\n"
            "name: dialectical-discovery-lab\n"
            "description: Invent, research, and benchmark genuinely new methods via a 10-agent lab.\n"
            "---\n\n"
            "# Instructions\n"
            "Run Phase 1 opposition mapping, Phase 2 alien-domain synthesis, and Phase 3 toy benchmarks.\n"
        )
        placeholder_canvas = (
            "---\n"
            "name: my-skill\n"
            "description: Example placeholder skill from documentation.\n"
            "---\n\n"
            "# Instructions\n"
            "Do not mine placeholder example templates from docs.\n"
        )
        chat_turn_skill = (
            "Here is the SKILL.md for your recursive brain:\n\n"
            "```markdown\n"
            "---\n"
            "name: recursive-brain-7x7x7\n"
            "description: Operate a persistent 7x7x7 recursive working brain with sparse diff commits.\n"
            "---\n\n"
            "# Workflow\n"
            "Initialize 343 addressable Q.q.c cells, track negative space, and lock accountability.\n"
            "```\n"
        )

        self.con.executemany(
            "INSERT INTO canvases(id, chat_id, title, content, type, updated) VALUES(?,?,?,?,?,?)",
            [
                ("cv1", "c1", "SKILL.md", canvas_skill, "markdown", "2026-12-10T10:05:00"),
                ("cv_placeholder", "c1", "Example", placeholder_canvas, "markdown", "2026-12-10T10:06:00"),
            ],
        )
        # Store compressed assistant message to verify zlib decompression works cleanly
        self.con.execute(
            "INSERT INTO messages(chat_id, idx, role, text) VALUES(?,?,?,?)",
            ("c2", 0, "assistant", compress_text(chat_turn_skill)),
        )
        # Index chunk in chunks + chunks_fts (mirrors embed.py / ingest.py)
        cur = self.con.execute(
            "INSERT INTO chunks(chat_id, idx, text) VALUES(?,?,?)",
            ("c2", 0, chat_turn_skill),
        )
        self.con.execute(
            "INSERT INTO chunks_fts(rowid, text) VALUES(?, ?)",
            (cur.lastrowid, chat_turn_skill),
        )
        self.con.commit()

    def tearDown(self):
        try:
            self.con.close()
        except Exception:
            pass
        self._td.cleanup()

    def test_01_list_skills_mines_canvases_and_chat_turns_and_skips_placeholders(self):
        res = skills_library.list_skills(
            include_local_agents=False,
            include_archive=True,
            skills_dir=self.skills_dir,
            db_path=self.db_path,
        )
        names = {s["slug"]: s["source"] for s in res["skills"]}
        self.assertEqual(names.get("dialectical-discovery-lab"), "archive:canvas")
        self.assertEqual(names.get("recursive-brain-7x7x7"), "archive:chat")
        self.assertNotIn("my-skill", names)

    def test_02_get_skill_returns_verbatim_archive_content(self):
        res = skills_library.get_skill(
            "recursive-brain-7x7x7",
            include_local_agents=False,
            include_archive=True,
            skills_dir=self.skills_dir,
            db_path=self.db_path,
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["source"], "archive:chat")
        self.assertIn("343 addressable Q.q.c cells", res["content"])

    def test_03_library_takes_precedence_over_archive_and_sync_works(self):
        skills_library.save_skill_to_library(
            name="dialectical-discovery-lab",
            content="---\nname: dialectical-discovery-lab\ndescription: Local library override version.\n---\n\n# Local Override\nCustom local instructions with sufficient body length.\n",
            skills_dir=self.skills_dir,
        )
        res = skills_library.list_skills(
            include_local_agents=False,
            include_archive=True,
            skills_dir=self.skills_dir,
            db_path=self.db_path,
        )
        by_slug = {s["slug"]: s for s in res["skills"]}
        self.assertEqual(by_slug["dialectical-discovery-lab"]["source"], "library")

        sync_res = skills_library.sync_skills_to_local_agents(
            targets=[str(self.agent_dir)],
            include_archive=True,
            skills_dir=self.skills_dir,
            db_path=self.db_path,
        )
        self.assertTrue(sync_res["ok"])
        self.assertEqual(sync_res["synced_count"], 2)
        self.assertTrue((self.agent_dir / "recursive-brain-7x7x7" / "SKILL.md").is_file())


if __name__ == "__main__":
    unittest.main()
