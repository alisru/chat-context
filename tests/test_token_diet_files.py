import os
import tempfile
import unittest
from pathlib import Path

from ctx import config, db, mcp_server


class TestTokenDietFiles(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.orig_db_path = db.DB_PATH
        self.orig_cfg_path = config.CONFIG_PATH
        db.DB_PATH = self.root / "test.sqlite"
        config.CONFIG_PATH = self.root / "config.json"
        db.init_db(db.DB_PATH)

    def tearDown(self):
        db.DB_PATH = self.orig_db_path
        config.CONFIG_PATH = self.orig_cfg_path
        self._tmp.cleanup()

    def test_list_files_respects_files_only_glob_and_skips_archive_dirs(self):
        proj = self.root / "repo"
        (proj / "src").mkdir(parents=True)
        (proj / "_Archive").mkdir()
        (proj / "src" / "StatesofBelief.html").write_text("<h1>hi</h1>", encoding="utf-8")
        (proj / "_Archive" / "StatesOld.html").write_text("<h1>old</h1>", encoding="utf-8")
        for i in range(60):
            (proj / f"dir_{i:02d}").mkdir()
        config.save_config({"allowed_folders": [str(proj)]})

        # files_only hides dirs and scoped path drops allowed_folders + root
        r_fo = mcp_server._call_tool(
            "local_dev",
            {"mode": "list_files", "path": str(proj), "files_only": True},
        )
        self.assertNotIn("dirs", r_fo)
        self.assertNotIn("allowed_folders", r_fo)

        # glob auto-hides unrelated dirs, skips _Archive, and includes mtime (compact=True uses relpath)
        r_glob = mcp_server._call_tool(
            "local_dev",
            {"mode": "list_files", "path": str(proj), "glob": "*States*", "recursive": True},
        )
        self.assertNotIn("dirs", r_glob)
        rel_paths = [f["path"] for f in r_glob["files"]]
        self.assertEqual(rel_paths, ["src/StatesofBelief.html"])
        self.assertIn("mtime", r_glob["files"][0])
        self.assertNotIn("root", r_glob["files"][0])

        # browsing without glob (files_only=False) caps dirs at limit and flags dirs_truncated
        r_browse = mcp_server._call_tool(
            "local_dev",
            {"mode": "list_files", "path": str(proj), "files_only": False, "limit": 10},
        )
        self.assertEqual(len(r_browse["dirs"]), 10)
        self.assertTrue(r_browse.get("dirs_truncated"))
        self.assertGreater(r_browse["dir_count"], 10)

        # explicitly targeting _Archive un-skips it (and compact=False preserves name)
        r_arch = mcp_server._call_tool(
            "local_dev",
            {"mode": "list_files", "path": str(proj / "_Archive"), "compact": False},
        )
        self.assertEqual([f["name"] for f in r_arch["files"]], ["StatesOld.html"])

    def test_grep_files_skips_noisy_roots_when_unscoped_and_multi_root(self):
        repo = self.root / "repo"
        downloads = self.root / "downloads"
        (repo / "_Archive").mkdir(parents=True)
        downloads.mkdir()
        (repo / "live.py").write_text("TOKEN_NEEDLE = 1\n", encoding="utf-8")
        (repo / "_Archive" / "old.py").write_text("TOKEN_NEEDLE = 2\n", encoding="utf-8")
        (downloads / "dump.html").write_text("TOKEN_NEEDLE = 3\n", encoding="utf-8")
        config.save_config({"allowed_folders": [str(repo), str(downloads)]})

        r = mcp_server._call_tool(
            "local_dev",
            {"mode": "grep_files", "query": "TOKEN_NEEDLE", "files_only": True},
        )
        self.assertEqual(r["files"], [str(repo / "live.py")])
        self.assertIn(str(downloads), r.get("skipped_roots", []))

        # Explicit path into downloads still searches it
        r_dl = mcp_server._call_tool(
            "local_dev",
            {"mode": "grep_files", "path": str(downloads), "query": "TOKEN_NEEDLE", "files_only": True},
        )
        self.assertEqual(r_dl["files"], [str(downloads / "dump.html")])
        self.assertNotIn("skipped_roots", r_dl)

    def test_server_instructions_include_direct_path_first_rule(self):
        self.assertIn("direct read_file on known canonical paths first", mcp_server._SERVER_INSTRUCTIONS)
        self.assertIn("files_only=true", mcp_server._SERVER_INSTRUCTIONS)


if __name__ == "__main__":
    unittest.main()
