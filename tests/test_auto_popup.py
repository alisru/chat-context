import importlib
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import ctx.control_panel as cp_mod
from ctx.app_harness import _norm_win_title, _score_canvas_window_title
from ctx.control_panel import ProcessController, _check_canvas_activity_event, _get_fresh_app_harness


class TestAutoPopupWatcher(unittest.TestCase):
    def test_first_edit_on_clean_server_triggers_popup(self):
        cache = {"last_seq": 0, "last_event_key": None, "activity_bootstrapped": False}
        # First poll sees no active event -> bootstraps silently
        self.assertFalse(_check_canvas_activity_event(None, cache))
        self.assertTrue(cache["activity_bootstrapped"])
        # Very first edit (seq=1) MUST trigger popup (previously swallowed!)
        evt1 = {"seq": 1, "canvas_id": "c1", "updated_at": "2026-12-19T00:00:01Z", "content_hash": "aaa"}
        self.assertTrue(_check_canvas_activity_event(evt1, cache))
        # Same event repeated on next poll -> no duplicate popup
        self.assertFalse(_check_canvas_activity_event(evt1, cache))

    def test_survives_server_restart_seq_reset(self):
        cache = {"last_seq": 0, "last_event_key": None, "activity_bootstrapped": False}
        old_evt = {"seq": 5, "canvas_id": "old", "updated_at": "2026-12-19T00:00:00Z", "content_hash": "000"}
        # Bootstrap with existing old event -> no spam popup
        self.assertFalse(_check_canvas_activity_event(old_evt, cache))
        # Server restarts; _ACTIVITY_SEQ resets to 1 (1 < 5!)
        new_evt = {"seq": 1, "canvas_id": "new", "updated_at": "2026-12-19T00:05:00Z", "content_hash": "bbb"}
        self.assertTrue(_check_canvas_activity_event(new_evt, cache))
        # Re-edit same canvas with new hash -> triggers popup
        edited_evt = {"seq": 2, "canvas_id": "new", "updated_at": "2026-12-19T00:06:00Z", "content_hash": "ccc"}
        self.assertTrue(_check_canvas_activity_event(edited_evt, cache))


    def test_focus_window_title_scoring_and_normalization(self):
        self.assertEqual(_norm_win_title("chat_context_showcase"), "chat context showcase")
        # Underscore canvas title matches space-separated Canvas Harness <title>
        self.assertGreater(
            _score_canvas_window_title(
                "Chat Context Showcase — Chat Context Harness",
                title_hints=["chat_context_showcase", "app-chat-context-showcase-858ffb"],
            ),
            0,
        )
        # Normal browser tabs (not Canvas Harness) are ignored unless matched by PID
        self.assertEqual(
            _score_canvas_window_title(
                "Chat Context Showcase - Google Chrome",
                title_hints=["chat_context_showcase", "app-chat-context-showcase-858ffb"],
            ),
            0,
        )
        # A different open Canvas Harness window must NOT match a newly created canvas
        self.assertEqual(
            _score_canvas_window_title(
                "Father: 7x7x7 Epistemic Definition Matrix — Chat Context Harness",
                title_hints=["The Universal Template of Belief vs. Hypocrisy", "app-the-universal-template-4f3149"],
            ),
            0,
        )
        # Excluded windows are ignored unless matched by exact spawned PID
        self.assertEqual(
            _score_canvas_window_title(
                "Chat Context Control Panel",
                title_hints=["chat_context_showcase"],
            ),
            0,
        )
        self.assertEqual(
            _score_canvas_window_title(
                "Google Gemini - Google Chrome",
                title_hints=["chat_context_showcase"],
            ),
            0,
        )
        # PID match wins even when HTML <title> does not contain the canvas title
        self.assertGreaterEqual(
            _score_canvas_window_title(
                "Custom Dashboard",
                title_hints=["chat_context_showcase"],
                pid_match=True,
            ),
            200,
        )

    def test_app_harness_auto_reloads_when_mtime_or_size_changes(self):
        prev_stat = cp_mod._APP_HARNESS_LOADED_STAT
        try:
            cp_mod._APP_HARNESS_LOADED_STAT = None
            stat_v1 = SimpleNamespace(st_mtime_ns=1000, st_size=500)
            stat_v2 = SimpleNamespace(st_mtime_ns=2000, st_size=512)

            with patch.object(cp_mod.os, "stat", return_value=stat_v1), patch.object(
                importlib, "reload", side_effect=lambda m: m
            ) as mock_reload:
                mod1 = _get_fresh_app_harness()
                self.assertEqual(mod1.__name__, "ctx.app_harness")
                self.assertEqual(cp_mod._APP_HARNESS_LOADED_STAT, (1000, 500))
                self.assertEqual(mock_reload.call_count, 0)

                # Unchanged stat -> no reload
                _get_fresh_app_harness()
                self.assertEqual(mock_reload.call_count, 0)

            with patch.object(cp_mod.os, "stat", return_value=stat_v2), patch.object(
                importlib, "reload", side_effect=lambda m: m
            ) as mock_reload:
                # Changed stat -> reloads once and updates cached stat
                _get_fresh_app_harness()
                self.assertEqual(mock_reload.call_count, 1)
                self.assertEqual(cp_mod._APP_HARNESS_LOADED_STAT, (2000, 512))

                # Second call at same new stat -> no duplicate reload
                _get_fresh_app_harness()
                self.assertEqual(mock_reload.call_count, 1)
        finally:
            cp_mod._APP_HARNESS_LOADED_STAT = prev_stat

    def test_app_harness_force_reloads_on_server_restart(self):
        prev_stat = cp_mod._APP_HARNESS_LOADED_STAT
        try:
            # Ensure ctx.app_harness is loaded in sys.modules
            _get_fresh_app_harness()
            self.assertIn("ctx.app_harness", sys.modules)

            ctrl = ProcessController(port=18998, root_dir=Path.cwd(), on_log=lambda _m: None)
            with patch.object(ctrl, "stop_server", return_value=True), patch.object(
                ctrl, "start_server", return_value=True
            ), patch.object(cp_mod.time, "sleep", return_value=None), patch.object(
                importlib, "reload", side_effect=lambda m: m
            ) as mock_reload:
                self.assertTrue(ctrl.restart_server())
                self.assertEqual(mock_reload.call_count, 1)
        finally:
            cp_mod._APP_HARNESS_LOADED_STAT = prev_stat

    def test_app_harness_reload_error_falls_back_without_advancing_stat(self):
        prev_stat = cp_mod._APP_HARNESS_LOADED_STAT
        try:
            cp_mod._APP_HARNESS_LOADED_STAT = (1000, 500)
            stat_bad = SimpleNamespace(st_mtime_ns=3000, st_size=600)
            with patch.object(cp_mod.os, "stat", return_value=stat_bad), patch.object(
                importlib, "reload", side_effect=SyntaxError("mid-edit")
            ):
                mod = _get_fresh_app_harness()
                self.assertEqual(mod.__name__, "ctx.app_harness")
                # Stat must remain at old value so next call retries once edit finishes
                self.assertEqual(cp_mod._APP_HARNESS_LOADED_STAT, (1000, 500))
        finally:
            cp_mod._APP_HARNESS_LOADED_STAT = prev_stat


if __name__ == "__main__":
    unittest.main()
