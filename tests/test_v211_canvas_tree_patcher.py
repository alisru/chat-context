import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from ctx import server
from ctx.canvas_tree import (
    get_canvas_node,
    get_canvas_outline,
    list_pending_canvas_patches,
    patch_canvas_node,
)
from ctx.db import connect, init_db


class TestCanvasTreePatcher(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.db_path = Path(self.td.name) / "canvas_tree.sqlite"
        init_db(self.db_path)
        self.con = connect(self.db_path)
        self.con.execute(
            "INSERT INTO chats (id, source, title, started, updated, n_msgs, workspace) VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("c1", "gemini", "Canvas Tree Test", "2026-12-15T00:00:00Z", "2026-12-15T00:00:00Z", 2, "default"),
        )
        self.md_doc = (
            "# Architecture Spec\n"
            "Intro paragraph kept untouched.\n\n"
            "## Section 1: Storage\n"
            "SQLite WAL + FTS5.\n\n"
            "## Section 2: Patcher\n"
            "Old brute force rewrite.\n\n"
            "## Section 3: Footer\n"
            "Final frozen invariants.\n"
        )
        self.con.execute(
            "INSERT INTO canvases (id, chat_id, title, content, type, workspace, updated) VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("cv-tree-1", "c1", "Architecture Spec", self.md_doc, "markdown", "default", "2026-12-15T00:00:00Z"),
        )
        self.con.commit()

        self._orig_overrides = server.app.dependency_overrides.copy()
        server.app.dependency_overrides[server.get_con] = lambda: self.con
        self.client = TestClient(server.app)

    def tearDown(self):
        server.app.dependency_overrides = self._orig_overrides
        self.con.close()
        self.td.cleanup()

    def test_outline_get_node_and_surgical_patch_with_live_event(self):
        # 1. Outline
        out = get_canvas_outline(self.con, canvas_id="cv-tree-1")
        self.assertTrue(out["ok"])
        self.assertEqual(out["node_count"], 4)
        titles = [n["title"] for n in out["nodes"]]
        self.assertEqual(
            titles,
            ["Architecture Spec", "Section 1: Storage", "Section 2: Patcher", "Section 3: Footer"],
        )

        # 2. Fetch single node
        node = get_canvas_node(self.con, canvas_id="cv-tree-1", node_id="n2")
        self.assertTrue(node["ok"])
        self.assertIn("Old brute force rewrite.", node["content"])
        self.assertNotIn("Final frozen invariants.", node["content"])

        # 3. Optimistic hash mismatch must fail without mutating
        bad = patch_canvas_node(
            self.con,
            canvas_id="cv-tree-1",
            node_id="n2",
            new_content="## Section 2: Patcher\nShould not write.",
            expected_hash="wrong_hash",
        )
        self.assertIn("error", bad)

        # 4. Surgical replace with matching hash
        patched = patch_canvas_node(
            self.con,
            canvas_id="cv-tree-1",
            node_id="n2",
            new_content="## Section 2: Patcher\nSurgical sparse diff commit active.\n",
            expected_hash=node["sha256"],
            push_live=True,
        )
        self.assertTrue(patched["ok"])
        self.assertTrue(patched["pushed_live"])
        self.assertGreaterEqual(patched["patch_seq"], 1)

        # 5. Untouched sections stay byte-for-byte intact
        n0 = get_canvas_node(self.con, canvas_id="cv-tree-1", node_id="n0")
        n1 = get_canvas_node(self.con, canvas_id="cv-tree-1", node_id="n1")
        n2_after = get_canvas_node(self.con, canvas_id="cv-tree-1", node_id="n2")
        n3 = get_canvas_node(self.con, canvas_id="cv-tree-1", node_id="n3")
        self.assertIn("Intro paragraph kept untouched.", n0["content"])
        self.assertIn("SQLite WAL + FTS5.", n1["content"])
        self.assertIn("Surgical sparse diff commit active.", n2_after["content"])
        self.assertIn("Final frozen invariants.", n3["content"])

        # 6. Pending patch event queue delivers live update to extension
        pending = list_pending_canvas_patches(self.con, since_seq=0)
        self.assertEqual(len(pending["patches"]), 1)
        self.assertEqual(pending["patches"][0]["canvas_id"], "cv-tree-1")
        self.assertIn("Surgical sparse diff commit active.", pending["patches"][0]["content"])

        # 7. REST API endpoints work end-to-end
        r_out = self.client.get("/api/canvas/cv-tree-1/outline")
        self.assertEqual(r_out.status_code, 200)
        self.assertEqual(r_out.json()["node_count"], 4)

        r_pend = self.client.get("/api/canvas-patches/pending?since_seq=0")
        self.assertEqual(r_pend.status_code, 200)
        self.assertEqual(len(r_pend.json()["patches"]), 1)


if __name__ == "__main__":
    unittest.main()
