import os
import subprocess
import tempfile
import unittest
from pathlib import Path


class TestSelfDevAndGitCheckpoints(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self._tmp.name) / "repo"
        self.repo.mkdir()
        (self.repo / "hello.py").write_text("def greet():\n    return 'hello'\n", encoding="utf-8")

        self._orig_cfg = os.environ.get("CHAT_CONTEXT_SELF_DEV_CONFIG")
        self._orig_sig = os.environ.get("CHAT_CONTEXT_RESTART_SIGNAL")
        os.environ["CHAT_CONTEXT_SELF_DEV_CONFIG"] = str(self.repo / "data" / "self_dev_config.json")
        os.environ["CHAT_CONTEXT_RESTART_SIGNAL"] = str(self.repo / "data" / "restart_request.json")

    def tearDown(self):
        if self._orig_cfg is None:
            os.environ.pop("CHAT_CONTEXT_SELF_DEV_CONFIG", None)
        else:
            os.environ["CHAT_CONTEXT_SELF_DEV_CONFIG"] = self._orig_cfg
        if self._orig_sig is None:
            os.environ.pop("CHAT_CONTEXT_RESTART_SIGNAL", None)
        else:
            os.environ["CHAT_CONTEXT_RESTART_SIGNAL"] = self._orig_sig
        self._tmp.cleanup()

    def test_disabled_by_default(self):
        from ctx.self_dev import patch_local_file, request_server_restart

        r1 = patch_local_file(
            path="hello.py",
            old_text="return 'hello'",
            new_text="return 'hi'",
            root_dir=self.repo,
        )
        self.assertFalse(r1["ok"])
        self.assertIn("disabled", r1["error"].lower())

        r2 = request_server_restart(reason="test", root_dir=self.repo)
        self.assertFalse(r2["ok"])
        self.assertIn("disabled", r2["error"].lower())

    def test_git_auto_checkpoint_patch_and_rollback(self):
        from ctx.self_dev import git_rollback_to, patch_local_file, save_self_dev_config

        save_self_dev_config(
            {
                "allow_local_write": True,
                "auto_git_checkpoint": True,
                "writable_folders": [str(self.repo)],
            },
            root_dir=self.repo,
        )

        # Patch hello.py -> should auto-init git, record checkpoint ref, and apply edit
        res = patch_local_file(
            path="hello.py",
            old_text="return 'hello'",
            new_text="return 'updated'",
            reason="improve greeting",
            root_dir=self.repo,
        )
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["checkpoint"]["ok"])
        self.assertTrue(res["checkpoint"]["checkpointed"])
        self.assertFalse(res["checkpoint"]["committed"])
        cp_ref = res["checkpoint"]["checkpoint_ref"]
        cp_oid = res["checkpoint"]["checkpoint_oid"]
        self.assertTrue(cp_ref.startswith("refs/chat-context/checkpoints/"))
        self.assertTrue(cp_oid)
        self.assertIn("return 'updated'", (self.repo / "hello.py").read_text(encoding="utf-8"))

        # Verify checkpoint ref exists off branch log and .gitignore excludes data/
        refs_out = subprocess.check_output(["git", "for-each-ref", "refs/chat-context/checkpoints"], cwd=str(self.repo), text=True)
        self.assertIn(cp_ref, refs_out)
        log = subprocess.check_output(["git", "log", "--all", "--oneline", "-n", "3"], cwd=str(self.repo), text=True)
        self.assertIn("chore(checkpoint): pre-MCP edit hello.py", log)
        branch_log = subprocess.run(["git", "log", "--oneline", "-n", "3"], cwd=str(self.repo), capture_output=True, text=True)
        self.assertNotEqual(branch_log.returncode, 0)

        # Rollback restores original pre-MCP file cleanly using full checkpoint OID
        rb = git_rollback_to(self.repo, cp_oid)
        self.assertTrue(rb["ok"], rb)
        self.assertIn("return 'hello'", (self.repo / "hello.py").read_text(encoding="utf-8"))

    def test_server_state_waiting_room_tracking(self):
        from ctx.self_dev import read_server_state, write_server_state

        base = Path(self._tmp.name)
        missing = read_server_state(base)
        self.assertEqual(missing["state"], "unknown")
        self.assertFalse(missing["wait"])

        restarting = write_server_state("restarting", reason="hotfix", restart_seq=41, port=8767, root_dir=base)
        self.assertEqual(restarting["state"], "restarting")
        rs = read_server_state(base)
        self.assertTrue(rs["wait"])
        self.assertTrue(rs["retry"])
        self.assertIn("wait and retry", rs["message"].lower())

        write_server_state("stopped", reason="manual stop", port=8767, root_dir=base)
        st = read_server_state(base)
        self.assertFalse(st["wait"])
        self.assertFalse(st["retry"])
        self.assertIn("do not wait", st["message"].lower())

        write_server_state("running", reason="booted", port=8767, root_dir=base)
        run = read_server_state(base)
        self.assertEqual(run["state"], "running")
        self.assertFalse(run["wait"])
        self.assertTrue(run["retry"])

    def test_wait_for_server_ready_stopped_vs_restarting(self):
        from ctx.self_dev import wait_for_server_ready, write_server_state

        base = Path(self._tmp.name)
        write_server_state("stopped", reason="off", port=1, root_dir=base)
        off = wait_for_server_ready(max_wait_s=0.2, poll_interval_s=0.05, port=1, root_dir=base)
        self.assertFalse(off["ok"])
        self.assertEqual(off["state"], "stopped")
        self.assertFalse(off["wait"])
        self.assertFalse(off["retry"])

        write_server_state("restarting", reason="reboot", restart_seq=44, port=1, root_dir=base)
        busy = wait_for_server_ready(max_wait_s=0.2, poll_interval_s=0.05, port=1, root_dir=base)
        self.assertFalse(busy["ok"])
        self.assertEqual(busy["state"], "restarting")
        self.assertTrue(busy["wait"])
        self.assertTrue(busy["retry"])

    def test_syntax_error_auto_rollback_and_path_guard(self):
        from ctx.self_dev import patch_local_file, save_self_dev_config

        save_self_dev_config(
            {
                "allow_local_write": True,
                "auto_git_checkpoint": False,
                "writable_folders": [str(self.repo)],
            },
            root_dir=self.repo,
        )

        # Bad Python syntax must roll back automatically
        bad = patch_local_file(
            path="hello.py",
            old_text="return 'hello'",
            new_text="return ((broken syntax",
            root_dir=self.repo,
        )
        self.assertFalse(bad["ok"])
        self.assertTrue(bad.get("rolled_back"))
        self.assertIn("return 'hello'", (self.repo / "hello.py").read_text(encoding="utf-8"))

        # Path traversal outside writable_folders is rejected
        esc = patch_local_file(
            path="../outside.py",
            old_text="a",
            new_text="b",
            root_dir=self.repo,
        )
        self.assertFalse(esc["ok"])
        self.assertIn("outside", esc["error"].lower())

        # Protected data/ path is rejected
        (self.repo / "data").mkdir(exist_ok=True)
        (self.repo / "data" / "secret.txt").write_text("secret", encoding="utf-8")
        prot = patch_local_file(
            path="data/secret.txt",
            old_text="secret",
            new_text="hacked",
            root_dir=self.repo,
        )
        self.assertFalse(prot["ok"])
        self.assertIn("protected", prot["error"].lower())

    def test_restart_signal_and_readonly_block(self):
        from ctx.mcp_server import handle_readonly_jsonrpc
        from ctx.self_dev import read_restart_signal, request_server_restart, save_self_dev_config

        save_self_dev_config(
            {"allow_mcp_restart": True, "auto_git_checkpoint": True},
            root_dir=self.repo,
        )
        r = request_server_restart(reason="apply hotfix", root_dir=self.repo)
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["seq"], 1)

        sig = read_restart_signal(self.repo)
        self.assertIsNotNone(sig)
        self.assertEqual(sig["seq"], 1)
        self.assertEqual(sig["reason"], "apply hotfix")

        # Read-only MCP share keys MUST reject self-dev and git_push tools with -32003
        fake_key = {"id": "k1", "label": "ro", "scopes": ["canvases"], "allowed_mcp_tools": ["list_canvases", "get_canvas"]}
        for tool_name in ("patch_local_file", "request_server_restart", "git_push"):
            resp = handle_readonly_jsonrpc(
                {"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": tool_name, "arguments": {}}},
                fake_key,
            )
            self.assertIn("error", resp)
            self.assertEqual(resp["error"]["code"], -32003)

    def test_git_push_safe_non_force_and_tiers(self):
        from ctx.mcp_server import _check_tier_permission
        from ctx.self_dev import git_push, git_repo_info

        # Init local repo with a commit and NO remote
        subprocess.run(["git", "init"], cwd=str(self.repo), check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(self.repo), check=True)
        subprocess.run(["git", "config", "user.name", "Test User"], cwd=str(self.repo), check=True)
        subprocess.run(["git", "add", "hello.py"], cwd=str(self.repo), check=True)
        subprocess.run(["git", "commit", "-m", "initial"], cwd=str(self.repo), check=True, capture_output=True)

        no_rem = git_push(self.repo)
        self.assertFalse(no_rem["ok"])
        self.assertIn("no git remote", no_rem["message"].lower())

        # Create bare remote and attach as origin
        bare = Path(self._tmp.name) / "remote.git"
        subprocess.run(["git", "init", "--bare", str(bare)], check=True, capture_output=True)
        subprocess.run(["git", "remote", "add", "origin", str(bare)], cwd=str(self.repo), check=True)

        info = git_repo_info(self.repo)
        self.assertTrue(info["has_remote"])
        self.assertIn("origin", info["remotes"])

        # First push without set_upstream=True flags needs_upstream cleanly
        need_up = git_push(self.repo)
        self.assertFalse(need_up["ok"])
        self.assertTrue(need_up.get("needs_upstream"))
        self.assertEqual(need_up["remote"], "origin")

        # First push with set_upstream=True succeeds and sets tracking branch
        ok_up = git_push(self.repo, set_upstream=True)
        self.assertTrue(ok_up["ok"], ok_up)
        self.assertTrue(ok_up.get("set_upstream"))
        self.assertEqual(ok_up["remote"], "origin")

        # Make another commit -> ahead should be 1, then push succeeds -> ahead back to 0
        (self.repo / "hello.py").write_text("def greet():\n    return 'v2'\n", encoding="utf-8")
        subprocess.run(["git", "add", "hello.py"], cwd=str(self.repo), check=True)
        subprocess.run(["git", "commit", "-m", "v2"], cwd=str(self.repo), check=True, capture_output=True)
        info_ahead = git_repo_info(self.repo)
        self.assertEqual(info_ahead["ahead"], 1)

        ok_push = git_push(self.repo)
        self.assertTrue(ok_push["ok"], ok_push)
        self.assertEqual(git_repo_info(self.repo)["ahead"], 0)

        # Tier permissions: git_push allowed ONLY on /mcp/git, blocked elsewhere
        self.assertTrue(_check_tier_permission("git", "git_push", {})[0])
        self.assertTrue(_check_tier_permission("git", "git", {"mode": "push"})[0])
        self.assertFalse(_check_tier_permission("files", "git_push", {})[0])
        self.assertFalse(_check_tier_permission("canvases", "git_push", {})[0])
        self.assertFalse(_check_tier_permission("chats", "git_push", {})[0])

    def test_git_commit_selective_files_and_guards(self):
        from ctx.self_dev import git_commit

        subprocess.run(["git", "init"], cwd=str(self.repo), check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(self.repo), check=True)
        subprocess.run(["git", "config", "user.name", "Test User"], cwd=str(self.repo), check=True)
        (self.repo / "keep_old.py").write_text("x = 1\n", encoding="utf-8")
        (self.repo / "drop_me.py").write_text("y = 1\n", encoding="utf-8")
        subprocess.run(["git", "add", "-A"], cwd=str(self.repo), check=True)
        subprocess.run(["git", "commit", "-m", "initial"], cwd=str(self.repo), check=True, capture_output=True)

        # Validation guards: empty list, non-list, traversal, .git, root
        self.assertFalse(git_commit(self.repo, message="bad", files=[])["ok"])
        self.assertFalse(git_commit(self.repo, message="bad", files="hello.py")["ok"])  # type: ignore[arg-type]
        self.assertFalse(git_commit(self.repo, message="bad", files=["../outside.py"])["ok"])
        self.assertFalse(git_commit(self.repo, message="bad", files=[".git/config"])["ok"])
        self.assertFalse(git_commit(self.repo, message="bad", files=["."])["ok"])

        # Prepare: modify hello.py + keep_old.py (pre-staged), add new_a.py + new_b.py, delete drop_me.py
        (self.repo / "hello.py").write_text("def greet():\n    return 'hi'\n", encoding="utf-8")
        (self.repo / "keep_old.py").write_text("x = 2\n", encoding="utf-8")
        subprocess.run(["git", "add", "keep_old.py"], cwd=str(self.repo), check=True)
        (self.repo / "new_a.py").write_text("a = 1\n", encoding="utf-8")
        (self.repo / "new_b.py").write_text("b = 1\n", encoding="utf-8")
        (self.repo / "drop_me.py").unlink()

        # Commit ONLY hello.py, new_a.py, and deleted drop_me.py (leaving staged keep_old.py + untracked new_b.py)
        res = git_commit(self.repo, message="selective", files=["hello.py", "new_a.py", "drop_me.py"])
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["committed"])
        self.assertFalse(res["clean"])
        self.assertEqual(res["files"], ["hello.py", "new_a.py", "drop_me.py"])

        show = subprocess.run(["git", "show", "--name-only", "--format=", "HEAD"], cwd=str(self.repo), check=True, capture_output=True, text=True)
        committed_names = {ln.strip() for ln in show.stdout.splitlines() if ln.strip()}
        self.assertEqual(committed_names, {"hello.py", "new_a.py", "drop_me.py"})

        st = subprocess.run(["git", "status", "--porcelain"], cwd=str(self.repo), check=True, capture_output=True, text=True)
        self.assertIn("M  keep_old.py", st.stdout)
        self.assertIn("?? new_b.py", st.stdout)

        # Clean path with no changes reports committed=False and clean=False
        noop = git_commit(self.repo, message="noop", files=["hello.py"])
        self.assertTrue(noop["ok"])
        self.assertFalse(noop["committed"])
        self.assertFalse(noop["clean"])

        # Absolute path inside repo works; omitting files commits everything remaining
        full_res = git_commit(self.repo, message="rest")
        self.assertTrue(full_res["ok"], full_res)
        self.assertTrue(full_res["committed"])
        self.assertTrue(full_res["clean"])

    def test_create_if_missing_atomic_and_guards(self):
        from ctx.self_dev import patch_local_file, save_self_dev_config

        save_self_dev_config(
            {
                "allow_local_write": True,
                "auto_git_checkpoint": True,
                "writable_folders": [str(self.repo)],
            },
            root_dir=self.repo,
        )

        # Missing file is still rejected by default
        rej = patch_local_file(
            path="sub/new_mod.py",
            new_text="VALUE = 1\n",
            root_dir=self.repo,
        )
        self.assertFalse(rej["ok"])
        self.assertIn("not found", rej["error"].lower())

        # old_text or expected_sha256 rejected when creating a missing file
        bad_arg = patch_local_file(
            path="sub/new_mod.py",
            old_text="foo",
            new_text="VALUE = 1\n",
            create_if_missing=True,
            root_dir=self.repo,
        )
        self.assertFalse(bad_arg["ok"])

        # Bad syntax on new file rolls back by removing the created file
        bad_syn = patch_local_file(
            path="sub/bad_new.py",
            new_text="def broken(:\n",
            create_if_missing=True,
            root_dir=self.repo,
        )
        self.assertFalse(bad_syn["ok"])
        self.assertTrue(bad_syn.get("rolled_back"))
        self.assertFalse((self.repo / "sub" / "bad_new.py").exists())

        # Valid new file creation succeeds inside nested directory with checkpoint
        ok = patch_local_file(
            path="sub/new_mod.py",
            new_text="VALUE = 42\n",
            create_if_missing=True,
            reason="add new module",
            root_dir=self.repo,
        )
        self.assertTrue(ok["ok"], ok)
        self.assertTrue(ok.get("created"))
        self.assertTrue(ok["new_sha256"])
        self.assertEqual((self.repo / "sub" / "new_mod.py").read_text(encoding="utf-8"), "VALUE = 42\n")

        # Path traversal and sensitive data/ paths stay blocked
        esc = patch_local_file(
            path="../escape_new.py",
            new_text="x = 1\n",
            create_if_missing=True,
            root_dir=self.repo,
        )
        self.assertFalse(esc["ok"])
        self.assertIn("outside", esc["error"].lower())

        prot = patch_local_file(
            path="data/new_secret.txt",
            new_text="secret\n",
            create_if_missing=True,
            root_dir=self.repo,
        )
        self.assertFalse(prot["ok"])
        self.assertIn("protected", prot["error"].lower())


class TestHierarchicalSpanSlicer(unittest.TestCase):
    def test_word_zoom_and_default_size(self):
        from ctx.self_dev import slice_match_span

        words = [f"w{i}" for i in range(40)]
        text = " ".join(words)
        target = "w20"
        start = text.index(target)
        res = slice_match_span(text, start, start + len(target), zoom="word", size=2)
        self.assertEqual(res["zoom"], "word")
        self.assertEqual(res["span_size"], 2)
        self.assertEqual(res["snippet"], "w18 w19 w20 w21 w22")
        self.assertTrue(res["truncated"])
        self.assertEqual(res["full_chars"], len(text))

        # size <= 0 defaults to 12 words on each side
        res_def = slice_match_span(text, start, start + len(target), zoom="word", size=0)
        self.assertEqual(res_def["span_size"], 12)
        toks = res_def["snippet"].split()
        self.assertEqual(len(toks), 25)
        self.assertIn("w20", toks)

    def test_sentence_zoom_preserves_decimals_and_abbrevs(self):
        from ctx.self_dev import slice_match_span

        text = (
            "First intro sentence. "
            "Dr. Smith measured pi at 3.14, e.g. with laser target calibration! "
            "Final closing remark."
        )
        target = "laser target"
        start = text.index(target)
        res0 = slice_match_span(text, start, start + len(target), zoom="sentence", size=0)
        self.assertEqual(
            res0["snippet"],
            "Dr. Smith measured pi at 3.14, e.g. with laser target calibration!",
        )
        self.assertTrue(res0["truncated"])

        res1 = slice_match_span(text, start, start + len(target), zoom="sentence", size=1)
        self.assertEqual(res1["snippet"], text)
        self.assertFalse(res1["truncated"])

    def test_line_block_turn_and_empty_safety(self):
        from ctx.self_dev import slice_match_span

        lines = [f"line {i}" for i in range(10)]
        text = "\n".join(lines)
        start = text.index("line 5")
        end = start + len("line 5")

        r_line = slice_match_span(text, start, end, zoom="line", size=0)
        self.assertEqual(r_line["snippet"], "line 5")
        self.assertTrue(r_line["truncated"])

        r_block = slice_match_span(text, start, end, zoom="block", size=0)
        self.assertEqual(r_block["span_size"], 2)
        self.assertEqual(r_block["snippet"], "line 3\nline 4\nline 5\nline 6\nline 7")

        r_turn = slice_match_span(text, start, end, zoom="turn", size=0)
        self.assertEqual(r_turn["snippet"], text)
        self.assertFalse(r_turn["truncated"])

        r_empty = slice_match_span("", 0, 5, zoom="sentence", size=1)
        self.assertEqual(r_empty["snippet"], "")
        self.assertEqual(r_empty["full_chars"], 0)
        self.assertFalse(r_empty["truncated"])

        r_oob = slice_match_span("short text", -5, 999, zoom="word", size=2)
        self.assertEqual(r_oob["snippet"], "short text")

    def test_filter_matching_messages_span_modes(self):
        from ctx.arm_organize import filter_matching_messages

        msg_text = (
            "Background setup sentence. "
            "Alpha beta gamma delta target_token epsilon zeta eta theta. "
            "Unrelated trailing sentence."
        )
        msgs = [{"idx": 0, "role": "user", "ts": "2026-12-18T00:00:00Z", "text": msg_text}]

        # Default span="turn" is unchanged
        turn_out = filter_matching_messages(msgs, query="target_token", match_mode="exact")
        self.assertEqual(len(turn_out), 1)
        self.assertEqual(turn_out[0]["text"], msg_text)
        self.assertNotIn("span", turn_out[0])

        # word span with regex
        word_out = filter_matching_messages(
            msgs, query=r"target_\w+", match_mode="regex", span="word", span_size=1
        )
        self.assertEqual(len(word_out), 1)
        self.assertEqual(word_out[0]["text"], "delta target_token epsilon")
        self.assertEqual(word_out[0]["span"], "word")
        self.assertEqual(word_out[0]["span_size"], 1)
        self.assertEqual(word_out[0]["full_chars"], len(msg_text))
        self.assertTrue(word_out[0]["truncated"])

        # invalid regex falls back safely to literal substring
        bad_rx_out = filter_matching_messages(
            msgs, query="[target_token", match_mode="regex", span="word", span_size=1
        )
        self.assertEqual(bad_rx_out, [])

        # sentence span with keyword
        sent_out = filter_matching_messages(
            msgs, query="gamma epsilon", match_mode="keyword", span="sentence", span_size=0
        )
        self.assertEqual(len(sent_out), 1)
        self.assertEqual(sent_out[0]["span"], "sentence")
        self.assertIn("target_token", sent_out[0]["text"])
        self.assertNotIn("Background setup", sent_out[0]["text"])


class TestAtomicBatchPatch(unittest.TestCase):
    def setUp(self):
        import json
        self._tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self._tmp.name).resolve()
        (self.repo / "data").mkdir(parents=True, exist_ok=True)
        (self.repo / "data" / "self_dev_config.json").write_text(
            json.dumps({
                "allow_local_write": True,
                "auto_git_checkpoint": False,
                "writable_folders": [str(self.repo)],
            }),
            encoding="utf-8",
        )
        (self.repo / "a.py").write_text(
            "ALPHA = 1\nBETA = 2\nGAMMA = 3\nDELTA = 4\n",
            encoding="utf-8",
        )
        (self.repo / "b.json").write_text(
            json.dumps({"name": "demo", "version": 1}, indent=2),
            encoding="utf-8",
        )

    def tearDown(self):
        self._tmp.cleanup()

    def test_multi_hunk_bottom_up_single_file(self):
        from ctx.self_dev import patch_local_file

        res = patch_local_file(
            path="a.py",
            edits=[
                {"old_text": "ALPHA = 1", "new_text": "ALPHA = 10\nEXTRA = 11", "mode": "replace"},
                {"old_text": "BETA = 2\n", "mode": "delete"},
                {"old_text": "GAMMA = 3", "new_text": "# before gamma\n", "mode": "insert_before"},
                {"old_text": "DELTA = 4", "new_text": "\nEPSILON = 5", "mode": "insert_after"},
            ],
            root_dir=self.repo,
        )
        self.assertTrue(res["ok"], res)
        content = (self.repo / "a.py").read_text(encoding="utf-8")
        self.assertEqual(
            content,
            "ALPHA = 10\nEXTRA = 11\n# before gamma\nGAMMA = 3\nDELTA = 4\nEPSILON = 5\n",
        )

    def test_overlap_rejected_no_modification(self):
        from ctx.self_dev import patch_local_file

        orig = (self.repo / "a.py").read_text(encoding="utf-8")
        res = patch_local_file(
            path="a.py",
            edits=[
                {"old_text": "ALPHA = 1\nBETA = 2", "new_text": "X = 1"},
                {"old_text": "BETA = 2\nGAMMA = 3", "new_text": "Y = 2"},
            ],
            root_dir=self.repo,
        )
        self.assertFalse(res["ok"])
        self.assertIn("overlap", res["error"].lower())
        self.assertEqual((self.repo / "a.py").read_text(encoding="utf-8"), orig)

    def test_multi_hunk_syntax_error_leaves_file_untouched(self):
        from ctx.self_dev import patch_local_file

        orig = (self.repo / "a.py").read_text(encoding="utf-8")
        res = patch_local_file(
            path="a.py",
            edits=[
                {"old_text": "ALPHA = 1", "new_text": "ALPHA = 10"},
                {"old_text": "GAMMA = 3", "new_text": "def broken(:\n"},
            ],
            root_dir=self.repo,
        )
        self.assertFalse(res["ok"])
        self.assertIn("syntax", res["error"].lower())
        self.assertEqual((self.repo / "a.py").read_text(encoding="utf-8"), orig)

    def test_batch_multi_file_atomic_and_syntax_rollback(self):
        from ctx.self_dev import patch_local_files_batch

        orig_a = (self.repo / "a.py").read_text(encoding="utf-8")
        orig_b = (self.repo / "b.json").read_text(encoding="utf-8")

        # Invalid JSON in second file prevents modifying first file too
        bad = patch_local_files_batch(
            [
                {"path": "a.py", "old_text": "ALPHA = 1", "new_text": "ALPHA = 99"},
                {"path": "b.json", "old_text": '"version": 1', "new_text": '"version": '},
            ],
            root_dir=self.repo,
        )
        self.assertFalse(bad["ok"])
        self.assertEqual((self.repo / "a.py").read_text(encoding="utf-8"), orig_a)
        self.assertEqual((self.repo / "b.json").read_text(encoding="utf-8"), orig_b)

        # Valid multi-file batch updates both atomically
        good = patch_local_files_batch(
            [
                {"path": "a.py", "edits": [{"old_text": "ALPHA = 1", "new_text": "ALPHA = 99"}]},
                {"path": "b.json", "old_text": '"version": 1', "new_text": '"version": 2'},
            ],
            root_dir=self.repo,
        )
        self.assertTrue(good["ok"], good)
        self.assertEqual(good["count"], 2)
        self.assertIn("ALPHA = 99", (self.repo / "a.py").read_text(encoding="utf-8"))
        self.assertIn('"version": 2', (self.repo / "b.json").read_text(encoding="utf-8"))

    def test_batch_same_file_hunks_merge(self):
        from ctx.self_dev import patch_local_files_batch

        # Multiple hunks for the SAME file in one batch merge into one multi-hunk edit
        res = patch_local_files_batch(
            [
                {"path": "a.py", "old_text": "ALPHA = 1", "new_text": "ALPHA = 99"},
                {"path": "a.py", "old_text": "GAMMA = 3", "new_text": "GAMMA = 33"},
            ],
            root_dir=self.repo,
        )
        self.assertTrue(res["ok"], res)
        content = (self.repo / "a.py").read_text(encoding="utf-8")
        self.assertIn("ALPHA = 99", content)
        self.assertIn("GAMMA = 33", content)

        # Mixed modes (line ranges) for one file are rejected with guidance
        bad = patch_local_files_batch(
            [
                {"path": "a.py", "old_text": "ALPHA = 99", "new_text": "ALPHA = 100"},
                {"path": "a.py", "start_line": 1, "end_line": 1, "new_text": "X = 1"},
            ],
            root_dir=self.repo,
        )
        self.assertFalse(bad["ok"])
        self.assertIn("edits", bad["error"])

    def test_single_hunk_backwards_compat(self):
        from ctx.self_dev import patch_local_file

        res = patch_local_file(
            path="a.py",
            old_text="DELTA = 4",
            new_text="DELTA = 40",
            root_dir=self.repo,
        )
        self.assertTrue(res["ok"], res)
        self.assertIn("DELTA = 40", (self.repo / "a.py").read_text(encoding="utf-8"))

    def test_waiting_room_elapsed_wait_fast_fail_and_mid_restart_recovery(self):
        import http.server
        import socketserver
        import threading
        import time
        from ctx.self_dev import wait_for_server_ready, write_server_state

        base = Path(self._tmp.name)

        # 1. Stopped fails fast without waiting
        write_server_state("stopped", reason="off", port=1, root_dir=base)
        t0 = time.monotonic()
        off = wait_for_server_ready(max_wait_s=1.0, poll_interval_s=0.1, port=1, root_dir=base)
        elapsed_off = time.monotonic() - t0
        self.assertFalse(off["ok"])
        self.assertEqual(off["state"], "stopped")
        self.assertFalse(off["wait"])
        self.assertFalse(off["retry"])
        self.assertLess(elapsed_off, 0.4)

        # 2. Restarting on closed port waits roughly max_wait_s
        write_server_state("restarting", reason="reboot", restart_seq=47, port=1, root_dir=base)
        t1 = time.monotonic()
        busy = wait_for_server_ready(max_wait_s=0.5, poll_interval_s=0.1, port=1, root_dir=base)
        elapsed_busy = time.monotonic() - t1
        self.assertFalse(busy["ok"])
        self.assertEqual(busy["state"], "restarting")
        self.assertTrue(busy["wait"])
        self.assertTrue(busy["retry"])
        self.assertGreaterEqual(elapsed_busy, 0.42)

        # 3. Port opening mid-restart recovers to running
        class _Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"ok":true}')
            def log_message(self, *_args):
                return

        httpd = socketserver.TCPServer(("127.0.0.1", 0), _Handler)
        port = httpd.server_address[1]
        write_server_state("restarting", reason="booting", restart_seq=48, port=port, root_dir=base)

        def _serve_later():
            time.sleep(0.25)
            httpd.serve_forever()

        srv_thread = threading.Thread(target=_serve_later, daemon=True)
        srv_thread.start()
        try:
            t2 = time.monotonic()
            rec = wait_for_server_ready(max_wait_s=2.0, poll_interval_s=0.1, port=port, root_dir=base)
            elapsed_rec = time.monotonic() - t2
            self.assertTrue(rec["ok"], rec)
            self.assertEqual(rec["state"], "running")
            self.assertFalse(rec["wait"])
            self.assertGreaterEqual(elapsed_rec, 0.18)
            self.assertLess(elapsed_rec, 1.5)
        finally:
            httpd.shutdown()
            httpd.server_close()


if __name__ == "__main__":
    unittest.main()
