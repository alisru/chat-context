import concurrent.futures
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from ctx import server
from ctx.app_harness import (
    compute_content_hash,
    record_canvas_version,
    save_hosted_canvas,
)
from ctx.canvas_tree import (
    get_canvas_node,
    patch_canvas_node,
)
from ctx.db import connect, init_db


class TestCanvasHistoricalAnchorAndConcurrency(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.db_path = Path(self.td.name) / "canvas_anchor_conc.sqlite"
        init_db(self.db_path)
        self.con = connect(self.db_path)
        self.con.execute(
            "INSERT INTO chats (id, source, title, started, updated, n_msgs, workspace) VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("c1", "gemini", "Concurrency Test", "2026-12-23T00:00:00Z", "2026-12-23T00:00:00Z", 2, "default"),
        )
        self.base_doc = (
            "# Spec\n"
            "Overview text.\n\n"
            "## Section A\n"
            "The system supports collaborative editing.\n\n"
            "## Section B\n"
            "Original section B body.\n\n"
            "## Section C\n"
            "Original section C body.\n"
        )
        self.con.execute(
            "INSERT INTO canvases (id, chat_id, title, content, type, workspace, updated) VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("cv-anc-1", "c1", "Anchor Spec", self.base_doc, "markdown", "default", "2026-12-23T00:00:00Z"),
        )
        self.con.commit()
        self.v1 = record_canvas_version(
            self.con,
            canvas_id="cv-anc-1",
            title="Anchor Spec",
            content=self.base_doc,
            note="v1 baseline",
            editor_agent="agent-init",
        )
        self.base_doc_hash = compute_content_hash(self.base_doc)

    def tearDown(self):
        self.con.close()
        self.td.cleanup()

    def _read_body(self, con=None, cid="cv-anc-1"):
        c = con or self.con
        row = c.execute("SELECT content FROM canvases WHERE id = ?", (cid,)).fetchone()
        return str(row[0] if row else "")

    def test_historical_anchor_rebases_one_to_one_replacement_without_resurrecting_old_text(self):
        # Agent B rewords the sentence ("supports" -> "enables", "system" -> "platform", "collaborative" -> "shared")
        r_b = patch_canvas_node(
            self.con,
            canvas_id="cv-anc-1",
            anchor_text="The system supports collaborative editing.",
            new_content="The platform enables shared editing.",
            mode="replace",
            record_version=True,
            version_note="reword section A",
            editor_agent="agent-b",
        )
        self.assertTrue(r_b["ok"], r_b)

        # Agent A prepared an insertion against v1 after "supports"
        r_a = patch_canvas_node(
            self.con,
            canvas_id="cv-anc-1",
            anchor_text="supports",
            new_content=" highly reliable",
            mode="insert_after",
            base_version=self.v1,
            expected_doc_hash=self.base_doc_hash,
            record_version=True,
            version_note="insert qualifier",
            editor_agent="agent-a",
        )
        self.assertTrue(r_a["ok"], r_a)
        self.assertTrue(r_a.get("rebased"))
        self.assertEqual(r_a["rebase_info"][0]["rebase_reason"], "historical_anchor_rebased")
        self.assertEqual(r_a["rebase_info"][0]["displaced_anchor"], "supports")
        self.assertEqual(r_a["rebase_info"][0]["mapped_text"], "enables")

        final = self._read_body()
        self.assertIn("The platform enables highly reliable shared editing.", final)
        # Displaced wording must NOT be resurrected
        self.assertNotIn("supports", final)
        self.assertNotIn("The system", final)

    def test_historical_anchor_abstains_on_deleted_ambiguous_or_modified_replace(self):
        # 1. Deleted anchor abstains with conflict
        r_del = patch_canvas_node(
            self.con,
            canvas_id="cv-anc-1",
            anchor_text="The system supports collaborative editing.",
            new_content="",
            mode="delete",
            record_version=True,
            editor_agent="agent-b",
        )
        self.assertTrue(r_del["ok"], r_del)

        r_ins_deleted = patch_canvas_node(
            self.con,
            canvas_id="cv-anc-1",
            anchor_text="supports",
            new_content=" reliably",
            mode="insert_after",
            base_version=self.v1,
        )
        self.assertFalse(r_ins_deleted.get("ok", True))
        self.assertTrue(r_ins_deleted.get("conflict"))
        self.assertEqual(r_ins_deleted.get("reason"), "anchor_deleted")

        # 2. Ambiguous repeated anchor in live doc abstains
        dup_doc = "# Dup\nfoo alpha bar\nfoo beta bar\n"
        self.con.execute(
            "INSERT INTO canvases (id, chat_id, title, content, type, workspace, updated) VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("cv-dup", "c1", "Dup Doc", dup_doc, "markdown", "default", "2026-12-23T00:00:00Z"),
        )
        self.con.commit()
        r_amb = patch_canvas_node(
            self.con,
            canvas_id="cv-dup",
            anchor_text="foo",
            new_content="baz",
            mode="insert_after",
        )
        self.assertFalse(r_amb.get("ok", True))
        self.assertTrue(r_amb.get("conflict"))
        self.assertEqual(r_amb.get("reason"), "ambiguous_anchor")
        self.assertEqual(r_amb.get("candidate_count"), 2)

        # Supplying context_after disambiguates cleanly
        r_disamb = patch_canvas_node(
            self.con,
            canvas_id="cv-dup",
            anchor_text="foo",
            context_after=" beta",
            new_content=" super",
            mode="insert_after",
        )
        self.assertTrue(r_disamb["ok"], r_disamb)
        self.assertIn("foo super beta bar", self._read_body(cid="cv-dup"))

        # 3. Modified anchor under mode='replace' abstains (must not silently clobber)
        mod_doc = "# Mod\nAlpha original word omega.\n"
        self.con.execute(
            "INSERT INTO canvases (id, chat_id, title, content, type, workspace, updated) VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("cv-mod", "c1", "Mod Doc", mod_doc, "markdown", "default", "2026-12-23T00:00:00Z"),
        )
        self.con.commit()
        v_mod = record_canvas_version(self.con, canvas_id="cv-mod", title="Mod Doc", content=mod_doc, note="v1")
        r_m1 = patch_canvas_node(
            self.con,
            canvas_id="cv-mod",
            anchor_text="original",
            new_content="updated",
            mode="replace",
            record_version=True,
        )
        self.assertTrue(r_m1["ok"], r_m1)
        r_m2 = patch_canvas_node(
            self.con,
            canvas_id="cv-mod",
            anchor_text="original",
            new_content="conflicting",
            mode="replace",
            base_version=v_mod,
        )
        self.assertFalse(r_m2.get("ok", True))
        self.assertTrue(r_m2.get("conflict"))
        self.assertEqual(r_m2.get("reason"), "anchor_modified")
        self.assertIn("Alpha updated word omega.", self._read_body(cid="cv-mod"))

    def test_cross_section_reorientation_and_slice_vs_doc_hash(self):
        # Agent B inserts a brand-new section before Section B, shifting node IDs
        r_b = patch_canvas_node(
            self.con,
            canvas_id="cv-anc-1",
            node_title="Section B",
            new_content="## Section A2\nInserted section shifting indices.\n",
            mode="insert_before",
            record_version=True,
            editor_agent="agent-b",
        )
        self.assertTrue(r_b["ok"], r_b)

        # Agent A still holds stale expected_doc_hash from v1 and old node_id="n2" (Section B)
        r_a = patch_canvas_node(
            self.con,
            canvas_id="cv-anc-1",
            node_id="n2",
            node_title="Section B",
            new_content="## Section B\nUpdated section B body.\n",
            mode="replace",
            expected_doc_hash=self.base_doc_hash,
            base_version=self.v1,
            record_version=True,
            editor_agent="agent-a",
        )
        self.assertTrue(r_a["ok"], r_a)
        self.assertTrue(r_a.get("rebased"))
        self.assertEqual(r_a["rebase_info"][0]["rebase_reason"], "unrelated_section_changed")

        final = self._read_body()
        self.assertIn("Inserted section shifting indices.", final)
        self.assertIn("Updated section B body.", final)
        self.assertIn("Original section C body.", final)

        # Passing full doc_sha256 into slice-scoped expected_hash MUST fail with hash_mismatch
        cur_doc_hash = r_a["doc_sha256"]
        n_c = get_canvas_node(self.con, canvas_id="cv-anc-1", node_title="Section C")
        self.assertTrue(n_c["ok"])
        self.assertNotEqual(n_c["sha256"], cur_doc_hash)

        bad_slice = patch_canvas_node(
            self.con,
            canvas_id="cv-anc-1",
            node_id=n_c["node_id"],
            new_content="## Section C\nShould fail.",
            expected_hash=cur_doc_hash,
        )
        self.assertFalse(bad_slice.get("ok", True))
        self.assertTrue(bad_slice.get("conflict"))
        self.assertEqual(bad_slice.get("reason"), "hash_mismatch")

    def test_operation_id_idempotent_replay_and_canvas_conflict(self):
        r1 = patch_canvas_node(
            self.con,
            canvas_id="cv-anc-1",
            anchor_text="Original section B body.",
            new_content="Original section B body. [once]",
            mode="replace",
            operation_id="op-unique-1",
            record_version=True,
        )
        self.assertTrue(r1["ok"], r1)

        # Retry with the exact same operation_id must replay without applying twice
        r2 = patch_canvas_node(
            self.con,
            canvas_id="cv-anc-1",
            anchor_text="Original section B body.",
            new_content="Original section B body. [once]",
            mode="replace",
            operation_id="op-unique-1",
            record_version=True,
        )
        self.assertTrue(r2["ok"], r2)
        self.assertTrue(r2.get("idempotent_replay"))
        self.assertEqual(self._read_body().count("[once]"), 1)

        # Reusing operation_id on a different canvas must conflict
        self.con.execute(
            "INSERT INTO canvases (id, chat_id, title, content, type, workspace, updated) VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("cv-other", "c1", "Other", "# Other\nbody\n", "markdown", "default", "2026-12-23T00:00:00Z"),
        )
        self.con.commit()
        r_bad = patch_canvas_node(
            self.con,
            canvas_id="cv-other",
            anchor_text="body",
            new_content="changed",
            mode="replace",
            operation_id="op-unique-1",
        )
        self.assertFalse(r_bad.get("ok", True))
        self.assertTrue(r_bad.get("conflict"))
        self.assertEqual(r_bad.get("reason"), "operation_id_conflict")

    def test_stale_save_hosted_canvas_rejected_with_http_409(self):
        # Advance canvas with a surgical patch
        r_patch = patch_canvas_node(
            self.con,
            canvas_id="cv-anc-1",
            node_title="Section C",
            new_content="## Section C\nNewer patched C body.\n",
            mode="replace",
            record_version=True,
        )
        self.assertTrue(r_patch["ok"], r_patch)

        # Stale full-document save using v1 doc hash must be rejected
        stale_hash_res = save_hosted_canvas(
            self.con,
            canvas_id="cv-anc-1",
            title="Anchor Spec",
            content=self.base_doc + "\nStale overwrite\n",
            expected_doc_hash=self.base_doc_hash,
        )
        self.assertFalse(stale_hash_res.get("ok", True))
        self.assertTrue(stale_hash_res.get("conflict"))
        self.assertEqual(stale_hash_res.get("reason"), "hash_mismatch")

        # Stale full-document save using v1 base_version_num must also be rejected
        stale_ver_res = save_hosted_canvas(
            self.con,
            canvas_id="cv-anc-1",
            title="Anchor Spec",
            content=self.base_doc + "\nStale overwrite\n",
            base_version_num=self.v1,
        )
        self.assertFalse(stale_ver_res.get("ok", True))
        self.assertTrue(stale_ver_res.get("conflict"))
        self.assertEqual(stale_ver_res.get("reason"), "version_mismatch")

        # Verify patched content survived untouched
        self.assertIn("Newer patched C body.", self._read_body())
        self.assertNotIn("Stale overwrite", self._read_body())

        # REST endpoints return 409 on conflict
        orig_overrides = server.app.dependency_overrides.copy()
        server.app.dependency_overrides[server.get_con] = lambda: self.con
        try:
            client = TestClient(server.app)
            rp = client.post(
                "/api/canvas/cv-anc-1/patch-node",
                json={
                    "node_title": "Section C",
                    "new_content": "## Section C\nBad save",
                    "expected_doc_hash": self.base_doc_hash,
                    "base_version": self.v1,
                },
            )
            self.assertEqual(rp.status_code, 409, rp.text)

            rp_missing_ver = client.post(
                "/api/canvas/cv-anc-1/patch-node",
                json={
                    "node_title": "Section B",
                    "new_content": "## Section B\nBad save",
                    "expected_doc_hash": self.base_doc_hash,
                    "base_version": 999,
                },
            )
            self.assertEqual(rp_missing_ver.status_code, 409, rp_missing_ver.text)

            rs = client.post(
                "/api/apps/save",
                json={
                    "canvas_id": "cv-anc-1",
                    "title": "Anchor Spec",
                    "content": self.base_doc,
                    "expected_doc_hash": self.base_doc_hash,
                },
            )
            self.assertEqual(rs.status_code, 409, rs.text)
        finally:
            server.app.dependency_overrides = orig_overrides

    def test_multi_connection_concurrent_disjoint_and_same_anchor_patches(self):
        # 6 separate SQLite connections concurrently patching disjoint lines/sections
        multi_doc = "# Multi\n" + "\n".join(
            f"## S{i}\nLine {i} initial.\n" for i in range(6)
        )
        self.con.execute(
            "INSERT INTO canvases (id, chat_id, title, content, type, workspace, updated) VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("cv-conc", "c1", "Concurrent Spec", multi_doc, "markdown", "default", "2026-12-23T00:00:00Z"),
        )
        self.con.commit()
        v0 = record_canvas_version(self.con, canvas_id="cv-conc", title="Concurrent Spec", content=multi_doc, note="v1")
        h0 = compute_content_hash(multi_doc)

        barrier = threading.Barrier(6)

        def _worker(i: int):
            wcon = connect(self.db_path)
            try:
                barrier.wait(timeout=5)
                return patch_canvas_node(
                    wcon,
                    canvas_id="cv-conc",
                    node_title=f"S{i}",
                    new_content=f"## S{i}\nLine {i} updated by worker {i}.\n",
                    mode="replace",
                    expected_doc_hash=h0,
                    base_version=v0,
                    operation_id=f"conc-op-{i}",
                    record_version=True,
                    editor_agent=f"worker-{i}",
                )
            finally:
                wcon.close()

        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
            results = list(ex.map(_worker, range(6)))

        for i, res in enumerate(results):
            self.assertTrue(res.get("ok"), f"worker {i} failed: {res}")

        final_doc = self._read_body(cid="cv-conc")
        for i in range(6):
            self.assertIn(f"Line {i} updated by worker {i}.", final_doc)

        # Simultaneous same-anchor insertions on separate connections: both must survive deterministically
        sa_doc = "# Same\nAnchor: TARGET end.\n"
        self.con.execute(
            "INSERT INTO canvases (id, chat_id, title, content, type, workspace, updated) VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("cv-same", "c1", "Same Anchor", sa_doc, "markdown", "default", "2026-12-23T00:00:00Z"),
        )
        self.con.commit()
        b2 = threading.Barrier(2)

        def _insert_worker(tag: str):
            wcon = connect(self.db_path)
            try:
                b2.wait(timeout=5)
                return patch_canvas_node(
                    wcon,
                    canvas_id="cv-same",
                    anchor_text="TARGET",
                    new_content=f" [{tag}]",
                    mode="insert_after",
                    record_version=True,
                    editor_agent=tag,
                )
            finally:
                wcon.close()

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
            r_pair = list(ex.map(_insert_worker, ["A", "B"]))

        self.assertTrue(all(r.get("ok") for r in r_pair), r_pair)
        sa_final = self._read_body(cid="cv-same")
        self.assertIn("[A]", sa_final)
        self.assertIn("[B]", sa_final)

    def test_disk_backed_file_not_modified_on_conflict_and_rollback(self):
        fp = Path(self.td.name) / "canvas_disk.md"
        orig = "# Disk\nBody line.\n"
        fp.write_text(orig, encoding="utf-8", newline="")
        # Wait: _is_safe_canvas_disk_path may reject tempdir outside allowed folders,
        # so verify conflict path leaves disk untouched regardless.
        self.con.execute(
            "INSERT INTO canvases (id, chat_id, title, content, type, file_path, workspace, updated) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            ("cv-disk", "c1", "Disk Doc", orig, "markdown", str(fp), "default", "2026-12-23T00:00:00Z"),
        )
        self.con.commit()
        res = patch_canvas_node(
            self.con,
            canvas_id="cv-disk",
            node_id="n0",
            new_content="# Disk\nShould never write.",
            expected_hash="deadbeefdeadbeef",
        )
        self.assertTrue(res.get("conflict"))
        self.assertEqual(fp.read_text(encoding="utf-8"), orig)

        # Verify SQLite lock contention waits/succeeds cleanly without partial commit
        locked_evt = threading.Event()
        holder_done = threading.Event()
        holder_err: list[Exception] = []

        def _hold_briefly():
            ext_con = sqlite3.connect(str(self.db_path), timeout=0.5)
            try:
                ext_con.execute("PRAGMA journal_mode=WAL")
                ext_con.execute("BEGIN IMMEDIATE")
                ext_con.execute("SELECT id FROM canvases LIMIT 1").fetchall()
                locked_evt.set()
                threading.Event().wait(0.15)
                ext_con.rollback()
            except Exception as exc:
                holder_err.append(exc)
                locked_evt.set()
            finally:
                ext_con.close()
                holder_done.set()

        t = threading.Thread(target=_hold_briefly)
        t.start()
        self.assertTrue(locked_evt.wait(timeout=2))
        wcon = connect(self.db_path)
        try:
            rp = patch_canvas_node(
                wcon,
                canvas_id="cv-anc-1",
                anchor_text="Overview text.",
                new_content="Overview text updated after lock.",
                mode="replace",
            )
        finally:
            wcon.close()
        t.join(timeout=2)
        self.assertEqual(holder_err, [])
        self.assertTrue(holder_done.is_set())
        self.assertTrue(rp.get("ok"), rp)
        self.assertIn("Overview text updated after lock.", self._read_body())


if __name__ == "__main__":
    unittest.main()
