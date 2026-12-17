"""Headless unit tests for P5 Native System Tray Supervisor (ctx/tray.py & start_tray.pyw)."""
from __future__ import annotations

import io
import os
import py_compile
import subprocess
import tempfile
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from ctx import tray

REPO_ROOT = Path(__file__).resolve().parent.parent


class _FakeProcess:
    """Minimal subprocess.Popen stand-in for headless tunnel tests."""

    def __init__(self, lines: list[str]) -> None:
        self.stdout = io.StringIO("".join(lines))
        self._returncode: int | None = None
        self.terminated = False
        self.killed = False

    def poll(self) -> int | None:
        return self._returncode

    def terminate(self) -> None:
        self.terminated = True
        self._returncode = 0

    def wait(self, timeout: float | None = None) -> int:
        if self._returncode is None:
            self._returncode = 0
        return self._returncode

    def kill(self) -> None:
        self.killed = True
        self._returncode = -9


class TestV260TrayP5(unittest.TestCase):
    def setUp(self) -> None:
        self._orig_ws = os.environ.get("CHAT_CONTEXT_WORKSPACE")
        self._orig_tok = os.environ.get("CHAT_CONTEXT_TOKEN")

    def tearDown(self) -> None:
        if self._orig_ws is None:
            os.environ.pop("CHAT_CONTEXT_WORKSPACE", None)
        else:
            os.environ["CHAT_CONTEXT_WORKSPACE"] = self._orig_ws
        if self._orig_tok is None:
            os.environ.pop("CHAT_CONTEXT_TOKEN", None)
        else:
            os.environ["CHAT_CONTEXT_TOKEN"] = self._orig_tok

    def test_01_get_app_version_matches_version_file(self) -> None:
        expected = (REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip()
        self.assertTrue(expected)
        self.assertEqual(tray.get_app_version(), expected)
        self.assertEqual(tray.APP_VERSION, expected)

    def test_02_check_doctor_health_contract(self) -> None:
        result = tray.check_doctor_health()
        self.assertIsInstance(result, dict)
        self.assertIn(result.get("status"), ("ok", "warn", "error"))
        self.assertIn("summary", result)
        self.assertIsInstance(result["summary"], str)
        self.assertIn("warnings", result)
        self.assertIsInstance(result["warnings"], int)
        self.assertIn("errors", result)
        self.assertIsInstance(result["errors"], int)

        from ctx.env_doctor import EnvironmentDoctor
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            real_doc = EnvironmentDoctor(root / "missing.sqlite", root, probes=[])
            real_diag = real_doc.diagnose()
            self.assertIn("healthy", real_diag)
            self.assertIn("counts", real_diag)

        fake_doc = MagicMock()
        fake_doc.diagnose.return_value = {
            "healthy": False,
            "counts": {"ok": 1, "warning": 1, "warn": 1, "error": 1, "total": 3},
            "ok_count": 1,
            "warning_count": 1,
            "error_count": 1,
            "issues": [
                {"probe": "config_safety", "severity": "ok", "message": "ok", "fixable": False, "fixed": False},
                {"probe": "mcp_client:cursor", "severity": "warning", "message": "minor", "fixable": False, "fixed": False},
                {"probe": "sqlite_health", "severity": "error", "message": "major", "fixable": False, "fixed": False},
            ],
        }
        with patch("ctx.env_doctor.EnvironmentDoctor", return_value=fake_doc):
            err_res = tray.check_doctor_health()
        self.assertEqual(err_res["status"], "error")
        self.assertEqual(err_res["errors"], 1)
        self.assertEqual(err_res["warnings"], 1)

    def test_03_list_available_workspaces_default_first(self) -> None:
        workspaces = tray.list_available_workspaces()
        self.assertIsInstance(workspaces, list)
        self.assertGreaterEqual(len(workspaces), 1)
        self.assertEqual(workspaces[0], "default")
        self.assertEqual(len(workspaces), len(set(workspaces)))

    def test_04_tunnel_manager_cloudflared_compact_and_stop(self) -> None:
        fake_proc = _FakeProcess(
            [
                "2026-12-11T10:00:00Z INF Starting quick tunnel\n",
                "2026-12-11T10:00:01Z INF +---------------------------------------------------+\n",
                "2026-12-11T10:00:01Z INF |  https://alpha-demo-123.trycloudflare.com         |\n",
            ]
        )

        def fake_which(name: str) -> str | None:
            return "/usr/bin/cloudflared" if name == "cloudflared" else None

        tm = tray.TunnelManager("127.0.0.1", 8767)
        with (
            patch("ctx.tray.shutil.which", side_effect=fake_which),
            patch("ctx.tray.subprocess.Popen", return_value=fake_proc) as popen_mock,
            patch("ctx.tray.get_or_create_mcp_token", return_value="test-tok-xyz"),
        ):
            ok, url = tm.start(timeout=2.0, compact=True)
            self.assertTrue(ok)
            self.assertEqual(
                url,
                "https://alpha-demo-123.trycloudflare.com/mcp?mode=compact&token=test-tok-xyz",
            )
            self.assertTrue(tm.active)
            self.assertEqual(tm.provider, "cloudflared")
            popen_mock.assert_called_once()

            ok2, full_url = tm.start(timeout=2.0, compact=False)
            self.assertTrue(ok2)
            self.assertEqual(
                full_url,
                "https://alpha-demo-123.trycloudflare.com/mcp?token=test-tok-xyz",
            )

        tm.stop()
        self.assertTrue(fake_proc.terminated)
        self.assertFalse(tm.active)
        self.assertIsNone(tm.public_url)

    def test_05_tunnel_manager_missing_binaries(self) -> None:
        tm = tray.TunnelManager("127.0.0.1", 8767)
        with (
            patch("ctx.tray.shutil.which", return_value=None),
            patch("ctx.tray.subprocess.Popen") as popen_mock,
        ):
            ok, msg = tm.start(timeout=1.0, compact=True)
        self.assertFalse(ok)
        self.assertIsInstance(msg, str)
        self.assertTrue(len(msg) > 0)
        self.assertFalse(tm.active)
        popen_mock.assert_not_called()

    def test_05b_tunnel_manager_timeout_and_kill_on_stop(self) -> None:
        class _HangingProcess(_FakeProcess):
            def wait(self, timeout: float | None = None) -> int:
                raise subprocess.TimeoutExpired(cmd="cloudflared", timeout=timeout or 3.0)

        hanging_proc = _HangingProcess(["2026-12-11T10:00:00Z INF booting without url\n"])
        tm = tray.TunnelManager("127.0.0.1", 8767)
        with (
            patch("ctx.tray.shutil.which", side_effect=lambda n: "/usr/bin/cloudflared" if n == "cloudflared" else None),
            patch("ctx.tray.subprocess.Popen", return_value=hanging_proc),
        ):
            ok, msg = tm.start(timeout=0.05, compact=True)

        self.assertFalse(ok)
        self.assertIn("Timed out", msg)
        self.assertTrue(hanging_proc.terminated)
        self.assertTrue(hanging_proc.killed)
        self.assertFalse(tm.active)
        self.assertIsNone(tm.public_url)

    def test_06_tray_switch_workspace_valid_and_invalid(self) -> None:
        app = tray.ChatContextTray(host="127.0.0.1", port=8767)
        with patch.object(app, "_notify"):
            self.assertTrue(app.switch_workspace("work"))
            self.assertEqual(app.active_workspace, "work")
            self.assertEqual(os.environ.get("CHAT_CONTEXT_WORKSPACE"), "work")

            for bad_slug in ("../evil", "", "   ", "bad/path", "space slug", "a\\b"):
                self.assertFalse(app.switch_workspace(bad_slug), f"Expected False for {bad_slug!r}")
                self.assertEqual(app.active_workspace, "work")

    def test_07_tray_refresh_health(self) -> None:
        app = tray.ChatContextTray(host="127.0.0.1", port=8767)
        fake_health = {"status": "warn", "summary": "1 warning(s)", "warnings": 1, "errors": 0}
        with patch("ctx.tray.check_doctor_health", return_value=fake_health):
            res = app.refresh_health()
        self.assertEqual(res, fake_health)
        self.assertEqual(app.health_status, fake_health)

    def test_08_tray_open_dashboard_and_command_center(self) -> None:
        app = tray.ChatContextTray(host="127.0.0.1", port=8769)
        with patch("ctx.tray.webbrowser.open") as open_mock:
            app.open_dashboard()
            app.open_command_center()
        self.assertEqual(open_mock.call_count, 2)
        open_mock.assert_any_call("http://127.0.0.1:8769")
        open_mock.assert_any_call("http://127.0.0.1:8769/api/command-center")

    def test_09_tray_run_tray_headless_mocked_gui(self) -> None:
        fake_pystray = types.ModuleType("pystray")

        class _FakeMenu:
            SEPARATOR = "---"

            def __init__(self, *items) -> None:
                self.items = items

        class _FakeIcon:
            def __init__(self, name, icon, title, menu) -> None:
                self.name = name
                self.icon = icon
                self.title = title
                self.menu = menu
                self.ran = False

            def run(self) -> None:
                self.ran = True

            def stop(self) -> None:
                pass

            def update_menu(self) -> None:
                pass

            def notify(self, message, title=None) -> None:
                pass

        fake_pystray.Menu = _FakeMenu
        fake_pystray.MenuItem = lambda *args, **kwargs: (args, kwargs)
        fake_pystray.Icon = _FakeIcon

        fake_pil = types.ModuleType("PIL")
        fake_image_mod = types.ModuleType("PIL.Image")
        fake_draw_mod = types.ModuleType("PIL.ImageDraw")
        fake_image_mod.new = lambda *args, **kwargs: MagicMock()
        fake_draw_mod.Draw = lambda _img: MagicMock()
        fake_pil.Image = fake_image_mod
        fake_pil.ImageDraw = fake_draw_mod

        app = tray.ChatContextTray(host="127.0.0.1", port=8767)
        with (
            patch.dict(
                sys.modules,
                {
                    "pystray": fake_pystray,
                    "PIL": fake_pil,
                    "PIL.Image": fake_image_mod,
                    "PIL.ImageDraw": fake_draw_mod,
                },
            ),
            patch.object(app, "start_server") as start_srv,
        ):
            rc = app.run_tray()

        self.assertEqual(rc, 0)
        start_srv.assert_called_once()
        self.assertIsNotNone(app.icon)
        self.assertTrue(app.icon.ran)

    def test_10_start_tray_pyw_exists_and_compiles(self) -> None:
        launcher = REPO_ROOT / "start_tray.pyw"
        self.assertTrue(launcher.is_file(), f"Missing launcher: {launcher}")
        py_compile.compile(str(launcher), doraise=True)


if __name__ == "__main__":
    unittest.main()
