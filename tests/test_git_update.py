import subprocess
import tempfile
import unittest
from pathlib import Path

from ctx import self_dev


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=True,
    )


class TestGitUpdate(unittest.TestCase):
    def _init_repos(self, td: str) -> tuple[Path, Path, Path]:
        base = Path(td)
        bare = base / "origin.git"
        work_a = base / "work_a"
        work_b = base / "work_b"
        _git(base, "init", "--bare", "-b", "main", str(bare))
        _git(base, "clone", str(bare), str(work_a))
        for repo in (work_a,):
            _git(repo, "config", "user.email", "test@example.com")
            _git(repo, "config", "user.name", "Test")
            (repo / "app.py").write_text("V = 1\n", encoding="utf-8")
            (repo / "requirements.txt").write_text("fastapi==0.1\n", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "initial")
            _git(repo, "push", "-u", "origin", "main")
        _git(base, "clone", str(bare), str(work_b))
        _git(work_b, "config", "user.email", "test@example.com")
        _git(work_b, "config", "user.name", "Test")
        return bare, work_a, work_b

    def test_clean_behind_and_ff_apply_detects_requirements_change(self):
        with tempfile.TemporaryDirectory() as td:
            _bare, work_a, work_b = self._init_repos(td)
            # Push a newer commit from work_a modifying requirements.txt
            (work_a / "app.py").write_text("V = 2\n", encoding="utf-8")
            (work_a / "requirements.txt").write_text("fastapi==0.2\n", encoding="utf-8")
            _git(work_a, "add", ".")
            _git(work_a, "commit", "-m", "upgrade")
            _git(work_a, "push", "origin", "main")

            chk = self_dev.check_git_update(work_b)
            self.assertTrue(chk["ok"])
            self.assertTrue(chk["update_available"])
            self.assertEqual(chk["behind"], 1)
            self.assertFalse(chk["dirty"])

            res = self_dev.apply_git_update(work_b)
            self.assertTrue(res["ok"])
            self.assertTrue(res["updated"])
            self.assertTrue(res["requirements_changed"])
            self.assertIn("V = 2", (work_b / "app.py").read_text(encoding="utf-8"))

    def test_dirty_tree_refused(self):
        with tempfile.TemporaryDirectory() as td:
            _bare, _work_a, work_b = self._init_repos(td)
            (work_b / "app.py").write_text("V = 999\n", encoding="utf-8")
            res = self_dev.apply_git_update(work_b)
            self.assertFalse(res["ok"])
            self.assertFalse(res["updated"])
            self.assertTrue(res.get("dirty"))

    def test_diverged_branches_refused_ff_only(self):
        with tempfile.TemporaryDirectory() as td:
            _bare, work_a, work_b = self._init_repos(td)
            # Remote commit from work_a
            (work_a / "app.py").write_text("V = 2\n", encoding="utf-8")
            _git(work_a, "add", ".")
            _git(work_a, "commit", "-m", "remote commit")
            _git(work_a, "push", "origin", "main")
            # Local diverged commit in work_b
            (work_b / "other.py").write_text("X = 1\n", encoding="utf-8")
            _git(work_b, "add", ".")
            _git(work_b, "commit", "-m", "local commit")

            res = self_dev.apply_git_update(work_b)
            self.assertFalse(res["ok"])
            self.assertFalse(res["updated"])
            # Local history untouched
            self.assertIn("V = 1", (work_b / "app.py").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
