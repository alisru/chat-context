import json
import tempfile
import threading
import unittest
from pathlib import Path

from ctx import self_dev


class TestEditLedgerAndLocking(unittest.TestCase):
    def _setup_repo(self, td: str) -> tuple[Path, Path]:
        root = Path(td)
        data_dir = root / "data"
        src_dir = root / "src"
        data_dir.mkdir(parents=True, exist_ok=True)
        src_dir.mkdir(parents=True, exist_ok=True)
        cfg = {
            "allow_local_write": True,
            "allow_mcp_restart": False,
            "auto_git_checkpoint": False,
            "writable_folders": [str(src_dir)],
        }
        (data_dir / "self_dev_config.json").write_text(json.dumps(cfg), encoding="utf-8")
        target = src_dir / "shared.py"
        target.write_text("ALPHA = 1\nBETA = 2\nGAMMA = 3\n", encoding="utf-8")
        return root, target

    def test_concurrent_edits_serialize_and_chain_in_ledger(self):
        with tempfile.TemporaryDirectory() as td:
            root, target = self._setup_repo(td)
            barrier = threading.Barrier(2)
            results: dict[str, dict] = {}

            def worker(agent: str, old: str, new: str):
                barrier.wait()
                results[agent] = self_dev.patch_local_file(
                    path=str(target),
                    old_text=old,
                    new_text=new,
                    reason=f"update by {agent}",
                    agent_id=agent,
                    root_dir=root,
                )

            t1 = threading.Thread(target=worker, args=("agent-alpha", "ALPHA = 1", "ALPHA = 10"))
            t2 = threading.Thread(target=worker, args=("agent-beta", "BETA = 2", "BETA = 20"))
            t1.start()
            t2.start()
            t1.join(timeout=10)
            t2.join(timeout=10)

            self.assertTrue(results["agent-alpha"]["ok"], results["agent-alpha"])
            self.assertTrue(results["agent-beta"]["ok"], results["agent-beta"])

            final_text = target.read_text(encoding="utf-8")
            self.assertIn("ALPHA = 10", final_text)
            self.assertIn("BETA = 20", final_text)
            self.assertIn("GAMMA = 3", final_text)

            ledger = self_dev.read_edit_ledger(limit=10, path=str(target), root_dir=root)
            self.assertTrue(ledger["ok"])
            self.assertEqual(ledger["count"], 2)
            newest, oldest = ledger["entries"][0], ledger["entries"][1]
            self.assertEqual({oldest["agent_id"], newest["agent_id"]}, {"agent-alpha", "agent-beta"})
            self.assertEqual(oldest["sha_after"], newest["sha_before"])

    def test_expected_sha_conflict_rejected_without_ledger_entry(self):
        with tempfile.TemporaryDirectory() as td:
            root, target = self._setup_repo(td)
            res = self_dev.patch_local_file(
                path=str(target),
                old_text="ALPHA = 1",
                new_text="ALPHA = 99",
                expected_sha256="0" * 64,
                agent_id="stale-agent",
                root_dir=root,
            )
            self.assertFalse(res["ok"])
            self.assertIn("mismatch", res["error"])
            self.assertIn("current_sha256", res)
            self.assertIn("ALPHA = 1", target.read_text(encoding="utf-8"))

            ledger = self_dev.read_edit_ledger(limit=10, root_dir=root)
            self.assertEqual(ledger["count"], 0)

    def test_staging_queue_fast_path_auto_stage_apply_and_drop(self):
        with tempfile.TemporaryDirectory() as td:
            root, target = self._setup_repo(td)

            # 1. Fast path: applies directly when idle and no pending staged edits
            fast = self_dev.patch_local_file(
                path=str(target),
                old_text="GAMMA = 3",
                new_text="GAMMA = 30",
                agent_id="fast-agent",
                root_dir=root,
            )
            self.assertTrue(fast["ok"])
            self.assertNotEqual(fast.get("status"), "staged")
            self.assertIn("GAMMA = 30", target.read_text(encoding="utf-8"))

            # 2. Explicit stage=True parks first edit
            s1 = self_dev.patch_local_file(
                path=str(target),
                old_text="ALPHA = 1",
                new_text="ALPHA = 100",
                agent_id="claude-staged",
                stage=True,
                root_dir=root,
            )
            self.assertTrue(s1["ok"])
            self.assertEqual(s1["status"], "staged")
            self.assertIn("ALPHA = 1", target.read_text(encoding="utf-8"))

            # 3. Second edit to the same file auto-stages behind s1 instead of skipping ahead
            s2 = self_dev.patch_local_file(
                path=str(target),
                old_text="BETA = 2",
                new_text="BETA = 200",
                agent_id="gemini-queued",
                root_dir=root,
            )
            self.assertTrue(s2["ok"])
            self.assertEqual(s2["status"], "staged")
            self.assertEqual(len(s2["pending_for_file"]), 2)
            self.assertIn("BETA = 2", target.read_text(encoding="utf-8"))

            # 4. list_staged_edits shows both pending edits
            listed = self_dev.list_staged_edits(path=str(target), root_dir=root)
            self.assertEqual(listed["count"], 2)

            # 5. apply_staged_edit applies s1 and records original agent_id in edit_ledger.jsonl
            applied = self_dev.apply_staged_edit(staged_id=s1["staged_id"], root_dir=root)
            self.assertTrue(applied["ok"])
            self.assertIn("ALPHA = 100", target.read_text(encoding="utf-8"))
            ledger = self_dev.read_edit_ledger(limit=5, path=str(target), root_dir=root)
            self.assertEqual(ledger["entries"][0]["agent_id"], "claude-staged")

            # 6. drop_staged_edit removes s2 cleanly
            dropped = self_dev.drop_staged_edit(staged_id=s2["staged_id"], root_dir=root)
            self.assertTrue(dropped["ok"])
            self.assertEqual(self_dev.list_staged_edits(path=str(target), root_dir=root)["count"], 0)


if __name__ == "__main__":
    unittest.main()
