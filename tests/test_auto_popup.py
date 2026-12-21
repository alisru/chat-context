import unittest

from ctx.app_harness import _norm_win_title, _score_canvas_window_title
from ctx.control_panel import _check_canvas_activity_event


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
        # Underscore canvas title matches space-separated HTML <title>
        self.assertGreater(
            _score_canvas_window_title(
                "Chat Context Showcase - Google Chrome",
                title_hints=["chat_context_showcase", "app-chat-context-showcase-858ffb"],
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


if __name__ == "__main__":
    unittest.main()
