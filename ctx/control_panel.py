"""
Native Desktop Control Panel for Chat Context (zero extra dependencies, built on tkinter).

Opens a standalone dark-mode desktop controller window — does NOT auto-open a browser.
Lets you:
  - See live status of Chat Context Server (port 8767), ngrok tunnel, and chat/canvas counts
  - Start, Stop, and Restart the Chat Context server (even if started externally)
  - Start, Stop, and Restart ngrok tunnel (respecting data/ngrok_url.txt)
  - Watch live stdout/stderr server logs in real time
  - Watch live MCP Canvas activity (save_canvas / patch_canvas_node) and pop up the
    active Canvas on demand (or automatically when "Auto-Popup on AI Edit" is ticked)
"""

from __future__ import annotations

import argparse
import importlib
import json
import os
import platform
import queue
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any, Callable

DEFAULT_PORT = 8767
ROOT_DIR = Path(__file__).resolve().parent.parent

_APP_HARNESS_RELOAD_LOCK = threading.Lock()
_APP_HARNESS_LOADED_STAT: tuple[int, int] | None = None


def _get_fresh_app_harness(*, force: bool = False):
    """Return ctx.app_harness, reloading it when ctx/app_harness.py changes on disk or force=True."""
    global _APP_HARNESS_LOADED_STAT
    pkg = __package__ or "ctx"
    mod_name = f"{pkg}.app_harness"
    with _APP_HARNESS_RELOAD_LOCK:
        was_loaded = mod_name in sys.modules
        mod = sys.modules[mod_name] if was_loaded else importlib.import_module(mod_name)
        mod_file = getattr(mod, "__file__", None)
        cur_stat: tuple[int, int] | None = None
        if mod_file:
            try:
                st = os.stat(mod_file)
                cur_stat = (int(st.st_mtime_ns), int(st.st_size))
            except OSError:
                cur_stat = None

        need_reload = False
        if force and was_loaded:
            need_reload = True
        elif (
            was_loaded
            and cur_stat is not None
            and _APP_HARNESS_LOADED_STAT is not None
            and cur_stat != _APP_HARNESS_LOADED_STAT
        ):
            need_reload = True

        if need_reload:
            try:
                mod = importlib.reload(mod)
                if cur_stat is not None:
                    _APP_HARNESS_LOADED_STAT = cur_stat
            except Exception as exc:
                # Keep previous working module if app_harness.py is transiently invalid mid-edit
                print(f"[control_panel] app_harness reload failed: {exc}", flush=True)
        elif cur_stat is not None and _APP_HARNESS_LOADED_STAT is None:
            _APP_HARNESS_LOADED_STAT = cur_stat
        return mod


def _reload_app_harness_if_loaded() -> bool:
    """Force-reload ctx.app_harness if it is already cached in this Control Panel process."""
    pkg = __package__ or "ctx"
    mod_name = f"{pkg}.app_harness"
    if mod_name not in sys.modules:
        return False
    try:
        _get_fresh_app_harness(force=True)
        return True
    except Exception as exc:
        print(f"[control_panel] app_harness forced reload failed: {exc}", flush=True)
        return False

def mask_log_secrets(line: str, api_token: str = "", show_api_key: bool = False) -> str:
    """Mask query tokens, Bearer tokens, and exact API_TOKEN matches in Console log lines."""
    if show_api_key or not line:
        return line
    from .self_dev import mask_secrets_in_log
    return mask_secrets_in_log(line, api_token=api_token)


def _read_current_api_token(root_dir: Path) -> str:
    from .self_dev import _read_current_api_token as _sd_read_token
    return _sd_read_token(root_dir)


def _write_masked_console_snapshot(root_dir: Path, lines: list[str], api_token: str = "") -> None:
    """Atomically write the last 500 ALWAYS-MASKED console lines to data/console_masked.log."""
    from .self_dev import mask_secrets_in_log
    out_path = root_dir / "data" / "console_masked.log"
    try:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        tail = [mask_secrets_in_log(ln, api_token=api_token) for ln in lines[-500:]]
        tmp_path = out_path.with_suffix(".log.tmp")
        tmp_path.write_text("\n".join(tail) + ("\n" if tail else ""), encoding="utf-8")
        os.replace(tmp_path, out_path)
    except Exception:
        pass


# ── Pure Process / Status Controller (testable headless without GUI) ─────────

def is_port_open(port: int = DEFAULT_PORT, host: str = "127.0.0.1", timeout: float = 0.35) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def fetch_json(url: str, timeout: float = 1.0) -> dict[str, Any] | None:
    try:
        req = urllib.request.Request(url, headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status == 200:
                return json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception:
        return None
    return None


def find_listening_pids(port: int = DEFAULT_PORT) -> list[int]:
    """Find PIDs listening on TCP `port` (Windows & Unix)."""
    pids: set[int] = set()
    system = platform.system().lower()
    try:
        if system == "windows":
            out = subprocess.check_output(
                ["netstat", "-ano", "-p", "TCP"],
                text=True,
                errors="ignore",
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            pat = re.compile(rf"^\s*TCP\s+\S+:{port}\s+\S+\s+LISTENING\s+(\d+)\s*$", re.I)
            for line in out.splitlines():
                m = pat.match(line)
                if m:
                    pid = int(m.group(1))
                    if pid > 0 and pid != os.getpid():
                        pids.add(pid)
        else:
            out = subprocess.check_output(
                ["lsof", "-ti", f"tcp:{port}", "-sTCP:LISTEN"],
                text=True,
                errors="ignore",
            )
            for tok in out.split():
                if tok.isdigit():
                    pid = int(tok)
                    if pid > 0 and pid != os.getpid():
                        pids.add(pid)
    except Exception:
        pass
    return sorted(pids)


def terminate_pid(pid: int) -> bool:
    if pid <= 0 or pid == os.getpid():
        return False
    system = platform.system().lower()
    try:
        if system == "windows":
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                check=False,
            )
            return True
        os.kill(pid, signal.SIGTERM)
        return True
    except Exception:
        return False


def find_chromium_binary() -> str | None:
    system = platform.system().lower()
    candidates: list[str] = []
    if system == "windows":
        pf = os.environ.get("ProgramFiles", r"C:\Program Files")
        pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
        local = os.environ.get("LOCALAPPDATA", "")
        candidates.extend([
            os.path.join(pf86, "Microsoft", "Edge", "Application", "msedge.exe"),
            os.path.join(pf, "Microsoft", "Edge", "Application", "msedge.exe"),
            os.path.join(pf, "Google", "Chrome", "Application", "chrome.exe"),
            os.path.join(pf86, "Google", "Chrome", "Application", "chrome.exe"),
            os.path.join(local, "Google", "Chrome", "Application", "chrome.exe"),
            os.path.join(pf, "BraveSoftware", "Brave-Browser", "Application", "brave.exe"),
            os.path.join(local, "BraveSoftware", "Brave-Browser", "Application", "brave.exe"),
        ])
    elif system == "darwin":
        candidates.extend([
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
            "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
        ])
    else:
        for name in ("google-chrome", "chromium", "chromium-browser", "microsoft-edge", "brave-browser"):
            found = shutil.which(name)
            if found:
                candidates.append(found)
    for c in candidates:
        if c and os.path.isfile(c):
            return c
    return None


def has_pywebview() -> bool:
    """Return True if pywebview (`import webview`) is available in this Python environment."""
    try:
        import webview  # noqa: F401
        return True
    except Exception:
        return False


def _window_python_exe() -> str:
    """Prefer pythonw.exe on Windows so spawned native windows show no console flash."""
    exe = sys.executable
    if platform.system().lower() == "windows" and exe.lower().endswith("python.exe"):
        cand = exe[:-10] + "pythonw.exe"
        if os.path.isfile(cand):
            return cand
    return exe


def _apply_windows_app_icon(hwnd: int | None = None, title: str = "Chat Context", ico_path: Path | None = None) -> None:
    """Apply ui/icon.ico to a native Windows window (titlebar + taskbar)."""
    if platform.system().lower() != "windows":
        return
    try:
        import ctypes

        if ico_path is None:
            ico_path = Path(__file__).resolve().parent.parent / "ui" / "icon.ico"
        if not ico_path.is_file():
            return
        user32 = ctypes.windll.user32
        target_hwnd = hwnd or user32.FindWindowW(None, title)
        if not target_hwnd:
            return
        IMAGE_ICON = 1
        LR_LOADFROMFILE = 0x0010
        WM_SETICON = 0x0080
        ICON_SMALL = 0
        ICON_BIG = 1
        hicon_small = user32.LoadImageW(None, str(ico_path), IMAGE_ICON, 16, 16, LR_LOADFROMFILE)
        hicon_big = user32.LoadImageW(None, str(ico_path), IMAGE_ICON, 32, 32, LR_LOADFROMFILE)
        if hicon_small:
            user32.SendMessageW(target_hwnd, WM_SETICON, ICON_SMALL, hicon_small)
        if hicon_big:
            user32.SendMessageW(target_hwnd, WM_SETICON, ICON_BIG, hicon_big)
    except Exception:
        pass


def run_pywebview_window(
    url: str,
    title: str = "Chat Context",
    width: int = 1220,
    height: int = 820,
    x: int | None = None,
    y: int | None = None,
    maximized: bool = False,
    background_color: str = "#0b1220",
) -> int:
    """Launch a standalone native WebView2/pywebview window (zero browser tabs/address bar)."""
    if platform.system().lower() == "windows":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("chat_context.desktop.app")
        except Exception:
            pass

    import webview

    ico_path = Path(__file__).resolve().parent.parent / "ui" / "icon.ico"
    role = "canvas" if "/app/" in (url or "") else ("tabs" if "/tabs" in (url or "") else "workspace")
    create_kwargs: dict[str, Any] = {
        "width": int(width),
        "height": int(height),
        "background_color": background_color,
        "maximized": bool(maximized),
    }
    if x is not None and y is not None:
        create_kwargs["x"] = int(x)
        create_kwargs["y"] = int(y)
    try:
        win = webview.create_window(title, url, **create_kwargs)
    except TypeError:
        create_kwargs.pop("maximized", None)
        win = webview.create_window(title, url, **create_kwargs)

    def _capture_pywebview_bounds() -> None:
        try:
            save_window_bounds(
                role,
                {
                    "x": int(getattr(win, "x", 0) or 0),
                    "y": int(getattr(win, "y", 0) or 0),
                    "width": int(getattr(win, "width", width) or width),
                    "height": int(getattr(win, "height", height) or height),
                    "maximized": False,
                },
                ROOT_DIR,
            )
        except Exception:
            pass

    def _on_shown() -> None:
        native_hwnd = None
        try:
            if getattr(win, "native", None) is not None and hasattr(win.native, "Handle"):
                native_hwnd = int(win.native.Handle.ToInt64())
        except Exception:
            native_hwnd = None
        _apply_windows_app_icon(hwnd=native_hwnd, title=title, ico_path=ico_path)

    try:
        win.events.shown += _on_shown
        win.events.closing += _capture_pywebview_bounds
    except Exception:
        pass

    start_kwargs: dict[str, Any] = {}
    if ico_path.is_file():
        start_kwargs["icon"] = str(ico_path)
    try:
        webview.start(**start_kwargs)
    except TypeError:
        webview.start()
    return 0


def _canvas_event_key(evt: dict[str, Any] | None) -> tuple[Any, ...] | None:
    """Build a restart-safe identity tuple for a canvas activity event."""
    if not isinstance(evt, dict):
        return None
    cid = str(evt.get("canvas_id") or "").strip()
    if not cid:
        return None
    return (
        int(evt.get("seq") or 0),
        str(evt.get("updated_at") or ""),
        cid,
        str(evt.get("content_hash") or ""),
    )


def _check_canvas_activity_event(
    evt: dict[str, Any] | None,
    state_cache: dict[str, Any],
) -> bool:
    """Return True if evt represents a new canvas edit after bootstrap (survives server seq resets)."""
    evt_key = _canvas_event_key(evt)
    if not state_cache.get("activity_bootstrapped"):
        state_cache["activity_bootstrapped"] = True
        state_cache["last_event_key"] = evt_key
        if evt_key is not None:
            state_cache["last_seq"] = evt_key[0]
        return False
    if evt_key is not None and evt_key != state_cache.get("last_event_key"):
        state_cache["last_event_key"] = evt_key
        state_cache["last_seq"] = evt_key[0]
        return True
    return False


def _resolve_dev_runner_info(root_dir: Path) -> tuple[Path, int]:
    """Return (dev_runner_dir, port) from config.json with safe defaults."""
    import urllib.parse

    dr_dir = root_dir.parent / "dev_runner_mcp"
    dr_port = 8770
    cfg_path = root_dir / "config.json"
    if cfg_path.is_file():
        try:
            cfg = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
            if isinstance(cfg, dict):
                raw_dir = str(cfg.get("dev_runner_dir") or "").strip()
                if raw_dir:
                    dr_dir = Path(raw_dir)
                raw_url = str(cfg.get("dev_runner_url") or "").strip()
                if raw_url:
                    parsed = urllib.parse.urlparse(raw_url)
                    if parsed.port:
                        dr_port = int(parsed.port)
        except Exception:
            pass
    return dr_dir, dr_port


def _is_tcp_port_open(port: int, host: str = "127.0.0.1", timeout: float = 0.25) -> bool:
    import socket

    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def start_dev_runner_process(root_dir: Path, log_cb: Callable[[str], None] | None = None) -> subprocess.Popen | None:
    """Launch companion dev_runner_mcp as a detached independent process."""
    dr_dir, _ = _resolve_dev_runner_info(root_dir)
    if not dr_dir.is_dir():
        if log_cb:
            log_cb(f"[dev-runner] Folder not found: {dr_dir}")
        return None
    bat = dr_dir / "start_dev_runner.bat"
    venv_py = dr_dir / ".venv" / "Scripts" / "python.exe"
    server_py = dr_dir / "server.py"
    if bat.is_file() and platform.system().lower() == "windows":
        cmd = ["cmd.exe", "/c", str(bat)]
    elif venv_py.is_file() and server_py.is_file():
        cmd = [str(venv_py), str(server_py)]
    elif server_py.is_file():
        cmd = [sys.executable, str(server_py)]
    else:
        if log_cb:
            log_cb(f"[dev-runner] No start_dev_runner.bat or server.py found in {dr_dir}")
        return None

    kwargs: dict[str, Any] = {
        "cwd": str(dr_dir),
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "stdin": subprocess.DEVNULL,
    }
    if platform.system().lower() == "windows":
        flags = (
            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        )
        kwargs["creationflags"] = flags
    else:
        kwargs["start_new_session"] = True
    try:
        proc = subprocess.Popen(cmd, **kwargs)
        if log_cb:
            log_cb(f"[dev-runner] Started independent process (PID {proc.pid}) from {dr_dir}")
        return proc
    except Exception as exc:
        if log_cb:
            log_cb(f"[dev-runner] Failed to start: {exc}")
        return None


def stop_dev_runner_process(proc: subprocess.Popen | None, log_cb: Callable[[str], None] | None = None) -> bool:
    """Stop the tracked dev_runner_mcp process without affecting Chat Context."""
    if proc is None or proc.poll() is not None:
        if log_cb:
            log_cb("[dev-runner] No managed Dev Runner process is running.")
        return False
    pid = proc.pid
    try:
        proc.terminate()
        proc.wait(timeout=2.5)
    except Exception:
        terminate_pid(pid)
    if log_cb:
        log_cb(f"[dev-runner] Stopped process (PID {pid}).")
    return True


_UI_WINDOW_MODES: dict[str, str] = {
    "webview2": "WebView2 (Standalone)",
    "app_shared": "App Window (Shared Browser)",
    "app_isolated": "App Window (Isolated Profile)",
    "browser": "Browser Tab",
}
_UI_MODE_LABELS: dict[str, str] = {v: k for k, v in _UI_WINDOW_MODES.items()}


def get_ui_window_mode(root_dir: Path | None = None) -> str:
    """Return configured UI window mode from env or config.json (default 'webview2')."""
    env_mode = os.environ.get("CHAT_CONTEXT_UI_MODE", "").strip().lower()
    if env_mode in _UI_WINDOW_MODES:
        return env_mode
    base = root_dir or ROOT_DIR
    cfg_path = base / "config.json"
    if cfg_path.is_file():
        try:
            cfg = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
            if isinstance(cfg, dict):
                raw = str(cfg.get("ui_window_mode") or "").strip().lower()
                if raw in _UI_WINDOW_MODES:
                    return raw
        except Exception:
            pass
    return "webview2"


def set_ui_window_mode(root_dir: Path | None, mode: str) -> str:
    """Persist ``ui_window_mode`` into config.json and return the normalized mode."""
    norm = str(mode or "").strip().lower()
    if norm not in _UI_WINDOW_MODES:
        norm = "webview2"
    base = root_dir or ROOT_DIR
    if base == ROOT_DIR:
        try:
            from .config import load_config, save_config
            cfg = load_config()
            if not isinstance(cfg, dict):
                cfg = {}
            cfg["ui_window_mode"] = norm
            save_config(cfg)
            return norm
        except Exception as exc:
            print(f"[control_panel] set_ui_window_mode via config failed: {exc}", flush=True)
    cfg_path = base / "config.json"
    cfg = {}
    if cfg_path.is_file():
        try:
            loaded = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
            if isinstance(loaded, dict):
                cfg = loaded
        except Exception:
            cfg = {}
    cfg["ui_window_mode"] = norm
    tmp_p = cfg_path.with_suffix(".tmp")
    tmp_p.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp_p, cfg_path)
    return norm


_WINDOW_BOUNDS_LOCK = threading.Lock()
_LAST_SAVED_BOUNDS: dict[str, dict[str, Any]] = {}


def _window_bounds_path(root_dir: Path | None = None) -> Path:
    return (root_dir or ROOT_DIR) / "data" / "window_bounds.json"


def _get_virtual_screen_bounds() -> tuple[int, int, int, int]:
    """Return (vx, vy, vw, vh) for the combined desktop virtual screen."""
    if platform.system().lower() == "windows":
        try:
            import ctypes
            u = ctypes.windll.user32
            vx = int(u.GetSystemMetrics(76))  # SM_XVIRTUALSCREEN
            vy = int(u.GetSystemMetrics(77))  # SM_YVIRTUALSCREEN
            vw = int(u.GetSystemMetrics(78))  # SM_CXVIRTUALSCREEN
            vh = int(u.GetSystemMetrics(79))  # SM_CYVIRTUALSCREEN
            if vw > 0 and vh > 0:
                return vx, vy, vw, vh
        except Exception:
            pass
    return 0, 0, 1920, 1080


def _normalize_window_bounds(bounds: dict[str, Any]) -> dict[str, Any] | None:
    try:
        w = max(360, int(bounds.get("width") or 0))
        h = max(260, int(bounds.get("height") or 0))
        x = int(bounds.get("x"))
        y = int(bounds.get("y"))
        maximized = bool(bounds.get("maximized", False))
    except (TypeError, ValueError):
        return None
    vx, vy, vw, vh = _get_virtual_screen_bounds()
    w = min(w, max(640, vw))
    h = min(h, max(480, vh))
    # Keep at least 120px horizontally and 60px vertically visible on the virtual screen
    max_x = vx + vw - 120
    max_y = vy + vh - 60
    min_x = vx - w + 120
    min_y = vy
    x = max(min_x, min(x, max_x))
    y = max(min_y, min(y, max_y))
    return {"x": x, "y": y, "width": w, "height": h, "maximized": maximized}


def load_window_bounds(role: str, root_dir: Path | None = None) -> dict[str, Any] | None:
    p = _window_bounds_path(root_dir)
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return None
        raw = data.get(role)
        if not isinstance(raw, dict):
            return None
        return _normalize_window_bounds(raw)
    except Exception:
        return None


def save_window_bounds(role: str, bounds: dict[str, Any], root_dir: Path | None = None) -> None:
    norm = _normalize_window_bounds(bounds)
    if not norm:
        return
    with _WINDOW_BOUNDS_LOCK:
        if _LAST_SAVED_BOUNDS.get(role) == norm:
            return
        p = _window_bounds_path(root_dir)
        data: dict[str, Any] = {}
        if p.is_file():
            try:
                loaded = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data = loaded
            except Exception:
                data = {}
        if data.get(role) == norm:
            _LAST_SAVED_BOUNDS[role] = dict(norm)
            return
        data[role] = norm
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
            os.replace(tmp, p)
            _LAST_SAVED_BOUNDS[role] = dict(norm)
        except Exception:
            pass


def _list_chat_context_hwnds_win32() -> set[int]:
    if platform.system().lower() != "windows":
        return set()
    try:
        import ctypes
        from ctypes import wintypes
        u = ctypes.windll.user32
        EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        found: set[int] = set()

        def _cb(hwnd: int, _lparam: int) -> bool:
            if not u.IsWindowVisible(hwnd):
                return True
            n = u.GetWindowTextLengthW(hwnd)
            if n <= 0:
                return True
            buf = ctypes.create_unicode_buffer(n + 1)
            u.GetWindowTextW(hwnd, buf, n + 1)
            wt = buf.value.strip().lower()
            if wt == "chat context" or wt == "virtual tab landscape" or wt.endswith("chat context harness"):
                cbuf = ctypes.create_unicode_buffer(64)
                u.GetClassNameW(hwnd, cbuf, 64)
                if "chrome_widgetwin" in cbuf.value.lower():
                    found.add(int(hwnd))
            return True

        u.EnumWindows(EnumWindowsProc(_cb), 0)
        return found
    except Exception:
        return set()


def _snapshot_open_window_bounds_win32(root_dir: Path | None = None) -> dict[str, dict[str, Any]]:
    """Read live rects of open Main Workspace & topmost Canvas Harness windows and persist changes."""
    captured: dict[str, dict[str, Any]] = {}
    if platform.system().lower() != "windows":
        return captured
    try:
        import ctypes
        from ctypes import wintypes

        class POINT(ctypes.Structure):
            _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

        class RECT(ctypes.Structure):
            _fields_ = [
                ("left", ctypes.c_long),
                ("top", ctypes.c_long),
                ("right", ctypes.c_long),
                ("bottom", ctypes.c_long),
            ]

        class WINDOWPLACEMENT(ctypes.Structure):
            _fields_ = [
                ("length", wintypes.UINT),
                ("flags", wintypes.UINT),
                ("showCmd", wintypes.UINT),
                ("ptMinPosition", POINT),
                ("ptMaxPosition", POINT),
                ("rcNormalPosition", RECT),
            ]

        u = ctypes.windll.user32
        EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def _cb(hwnd: int, _lparam: int) -> bool:
            if not u.IsWindowVisible(hwnd) or u.IsIconic(hwnd):
                return True
            cbuf = ctypes.create_unicode_buffer(64)
            u.GetClassNameW(hwnd, cbuf, 64)
            if "chrome_widgetwin" not in cbuf.value.lower():
                return True
            n = u.GetWindowTextLengthW(hwnd)
            if n <= 0:
                return True
            buf = ctypes.create_unicode_buffer(n + 1)
            u.GetWindowTextW(hwnd, buf, n + 1)
            wt = buf.value.strip().lower()
            role = ""
            if wt == "chat context":
                role = "workspace"
            elif wt == "virtual tab landscape":
                role = "tabs"
            elif wt.endswith("chat context harness"):
                role = "canvas"
            if not role or role in captured:
                return True
            maximized = bool(u.IsZoomed(hwnd))
            rect = RECT()
            if maximized:
                wp = WINDOWPLACEMENT()
                wp.length = ctypes.sizeof(WINDOWPLACEMENT)
                if u.GetWindowPlacement(hwnd, ctypes.byref(wp)):
                    rect = wp.rcNormalPosition
                else:
                    u.GetWindowRect(hwnd, ctypes.byref(rect))
            else:
                if not u.GetWindowRect(hwnd, ctypes.byref(rect)):
                    return True
            w = int(rect.right - rect.left)
            h = int(rect.bottom - rect.top)
            if w < 300 or h < 200:
                return True
            b = {
                "x": int(rect.left),
                "y": int(rect.top),
                "width": w,
                "height": h,
                "maximized": maximized,
            }
            captured[role] = b
            save_window_bounds(role, b, root_dir)
            return True

        u.EnumWindows(EnumWindowsProc(_cb), 0)
    except Exception:
        pass
    return captured


def focus_standalone_window_win32(title_exact: str = "Virtual Tab Landscape") -> bool:
    """Focus an existing standalone Chat Context window by exact title (never matches browser tabs)."""
    if platform.system().lower() != "windows":
        return False
    needle = (title_exact or "").strip().lower()
    if not needle:
        return False
    try:
        import ctypes
        from ctypes import wintypes

        u = ctypes.WinDLL("user32", use_last_error=True)
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        u.EnumWindows.argtypes = [EnumWindowsProc, wintypes.LPARAM]
        u.IsWindowVisible.argtypes = [wintypes.HWND]
        u.IsIconic.argtypes = [wintypes.HWND]
        u.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        u.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        u.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        u.GetForegroundWindow.restype = wintypes.HWND
        u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        u.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
        u.BringWindowToTop.argtypes = [wintypes.HWND]
        u.SetForegroundWindow.argtypes = [wintypes.HWND]
        u.SetWindowPos.argtypes = [
            wintypes.HWND, wintypes.HWND,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.UINT,
        ]
        u.keybd_event.argtypes = [wintypes.BYTE, wintypes.BYTE, wintypes.DWORD, ctypes.c_size_t]
        has_switch = hasattr(u, "SwitchToThisWindow")
        if has_switch:
            u.SwitchToThisWindow.argtypes = [wintypes.HWND, wintypes.BOOL]
        k.GetCurrentThreadId.restype = wintypes.DWORD

        matched: list[int] = []

        @EnumWindowsProc
        def _cb(hwnd, _lp):
            if not u.IsWindowVisible(hwnd):
                return True
            ln = u.GetWindowTextLengthW(hwnd)
            if ln <= 0:
                return True
            buf = ctypes.create_unicode_buffer(ln + 1)
            u.GetWindowTextW(hwnd, buf, ln + 1)
            wt = buf.value.strip().lower()
            if wt == needle:
                matched.append(int(hwnd))
            return True

        u.EnumWindows(_cb, 0)
        if not matched:
            return False

        hwnd_val = matched[0]
        hwnd = wintypes.HWND(hwnd_val)
        if u.IsIconic(hwnd):
            u.ShowWindow(hwnd, 9)  # SW_RESTORE
        fg_hwnd = u.GetForegroundWindow()
        fg_tid = u.GetWindowThreadProcessId(fg_hwnd, None) if fg_hwnd else 0
        tgt_tid = u.GetWindowThreadProcessId(hwnd, None)
        cur_tid = k.GetCurrentThreadId()
        att_fg = bool(fg_tid and fg_tid != cur_tid and u.AttachThreadInput(fg_tid, cur_tid, True))
        att_tgt = bool(tgt_tid and tgt_tid != cur_tid and tgt_tid != fg_tid and u.AttachThreadInput(tgt_tid, cur_tid, True))
        ok_top = False
        ok_notop = False
        try:
            HWND_TOPMOST = wintypes.HWND(-1)
            HWND_NOTOPMOST = wintypes.HWND(-2)
            SWP_FLAGS = 0x0002 | 0x0001 | 0x0040
            ok_top = bool(u.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_FLAGS))
            ok_notop = bool(u.SetWindowPos(hwnd, HWND_NOTOPMOST, 0, 0, 0, 0, SWP_FLAGS))
            u.BringWindowToTop(hwnd)
            ok_fg = bool(u.SetForegroundWindow(hwnd))
            if not ok_fg or int(u.GetForegroundWindow() or 0) != hwnd_val:
                u.keybd_event(0x12, 0, 0, 0)
                u.SetForegroundWindow(hwnd)
                u.keybd_event(0x12, 0, 0x0002, 0)
            if int(u.GetForegroundWindow() or 0) != hwnd_val and has_switch:
                u.SwitchToThisWindow(hwnd, True)
        finally:
            if att_tgt:
                u.AttachThreadInput(tgt_tid, cur_tid, False)
            if att_fg:
                u.AttachThreadInput(fg_tid, cur_tid, False)
        return int(u.GetForegroundWindow() or 0) == hwnd_val or (ok_top and ok_notop)
    except Exception:
        return False


def open_app_popup(
    url: str,
    width: int = 1220,
    height: int = 820,
    profile_dir: Path | None = None,
    title: str = "Chat Context",
    prefer_pywebview: bool = True,
    mode: str | None = None,
) -> subprocess.Popen | None:
    """Open a specific Canvas/App URL in a standalone window or browser tab.

    Modes (persisted as ``ui_window_mode`` in ``config.json``):
      - ``webview2``: pywebview native WebView2 window (zero browser chrome).
      - ``app_shared``: Chromium ``--app=`` window sharing your open browser profile (low RAM).
      - ``app_isolated``: Chromium ``--app=`` window with its own ``--user-data-dir`` profile.
      - ``browser``: Regular tab in your default system browser.
    """
    eff_mode = (mode or get_ui_window_mode(ROOT_DIR)).strip().lower()
    if eff_mode not in _UI_WINDOW_MODES:
        eff_mode = "webview2"
    if not prefer_pywebview and eff_mode == "webview2":
        eff_mode = "app_shared"

    if eff_mode == "browser":
        webbrowser.open(url)
        return None

    role = "canvas" if "/app/" in (url or "") else ("tabs" if "/tabs" in (url or "") else "workspace")
    saved_bounds = load_window_bounds(role, ROOT_DIR)
    pos_x: int | None = None
    pos_y: int | None = None
    maximized = False
    if saved_bounds:
        width = int(saved_bounds["width"])
        height = int(saved_bounds["height"])
        pos_x = int(saved_bounds["x"])
        pos_y = int(saved_bounds["y"])
        maximized = bool(saved_bounds.get("maximized", False))

    kwargs: dict[str, Any] = {
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if platform.system().lower() == "windows":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    if eff_mode == "webview2" and has_pywebview():
        cmd = [
            _window_python_exe(),
            "-m",
            "ctx.control_panel",
            "--workspace",
            "--url",
            url,
            "--title",
            title,
            "--width",
            str(int(width)),
            "--height",
            str(int(height)),
        ]
        if pos_x is not None and pos_y is not None:
            cmd.extend(["--x", str(pos_x), "--y", str(pos_y)])
        if maximized:
            cmd.append("--maximized")
        return subprocess.Popen(cmd, cwd=str(ROOT_DIR), **kwargs)

    browser = find_chromium_binary()
    if browser:
        pre_hwnds = _list_chat_context_hwnds_win32() if platform.system().lower() == "windows" else set()
        cmd = [browser, f"--app={url}", f"--window-size={width},{height}", "--new-window"]
        if pos_x is not None and pos_y is not None:
            cmd.append(f"--window-position={pos_x},{pos_y}")
        if eff_mode == "app_isolated":
            import tempfile
            eff_profile = profile_dir or (Path(tempfile.gettempdir()) / "chat_context_app_window_profile")
            eff_profile.mkdir(parents=True, exist_ok=True)
            cmd.extend([
                f"--user-data-dir={eff_profile}",
                "--no-first-run",
                "--no-default-browser-check",
            ])
        proc = subprocess.Popen(cmd, cwd=str(ROOT_DIR), **kwargs)
        ico_path = ROOT_DIR / "ui" / "icon.ico"
        if platform.system().lower() == "windows" and (ico_path.is_file() or saved_bounds):
            _apply_window_icon_win32_async(
                title,
                ico_path,
                pid=proc.pid,
                bounds=saved_bounds,
                ignore_hwnds=pre_hwnds,
                role=role,
            )
        return proc
    else:
        webbrowser.open(url)
        return None


def _set_window_aumid_and_icon_win32(hwnd: int, ico_path: Path, *, aumid: str = "ChatContext.Workspace", display_name: str = "Chat Context") -> bool:
    """Bind a unique AppUserModelID + crisp .ico resource to a Chromium --app= window.

    Uses ``shell32.SHGetPropertyStoreForWindow`` so Windows ungroups the window
    from Edge/Chrome and keeps the crisp multi-size ``ui/icon.ico`` taskbar icon
    even in low-RAM shared-browser mode.
    """
    try:
        import ctypes
        from ctypes import wintypes

        class GUID(ctypes.Structure):
            _fields_ = [
                ("Data1", wintypes.DWORD),
                ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_ubyte * 8),
            ]

        class PROPERTYKEY(ctypes.Structure):
            _fields_ = [("fmtid", GUID), ("pid", wintypes.DWORD)]

        class PROPVARIANT(ctypes.Structure):
            _fields_ = [
                ("vt", wintypes.USHORT),
                ("wReserved1", wintypes.WORD),
                ("wReserved2", wintypes.WORD),
                ("wReserved3", wintypes.WORD),
                ("pwszVal", wintypes.LPWSTR),
                ("_pad", ctypes.c_size_t),
            ]

        def _make_pkey(pid: int) -> PROPERTYKEY:
            # {9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3}
            g = GUID(
                0x9F4C2855, 0x9F79, 0x4B39,
                (ctypes.c_ubyte * 8)(0xA8, 0xD0, 0xE1, 0xD4, 0x2D, 0xE1, 0xD5, 0xF3),
            )
            return PROPERTYKEY(g, pid)

        IID_IPropertyStore = GUID(
            0x886D8EEB, 0x8CF2, 0x4446,
            (ctypes.c_ubyte * 8)(0x8D, 0x02, 0xCD, 0xBA, 0x1D, 0xBD, 0xCF, 0x99),
        )
        VT_LPWSTR = 31

        shell32 = ctypes.windll.shell32
        shell32.SHGetPropertyStoreForWindow.argtypes = [wintypes.HWND, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)]
        shell32.SHGetPropertyStoreForWindow.restype = ctypes.c_long

        pstore = ctypes.c_void_p()
        hr = shell32.SHGetPropertyStoreForWindow(wintypes.HWND(hwnd), ctypes.byref(IID_IPropertyStore), ctypes.byref(pstore))
        if hr != 0 or not pstore.value:
            return False

        # IPropertyStore vtable: 0=QI, 1=AddRef, 2=Release, 3=GetCount, 4=GetAt, 5=GetValue, 6=SetValue, 7=Commit
        vtable = ctypes.cast(pstore, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        SetValue = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(PROPERTYKEY), ctypes.POINTER(PROPVARIANT))(vtable[6])
        Commit = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p)(vtable[7])
        Release = ctypes.WINFUNCTYPE(wintypes.ULONG, ctypes.c_void_p)(vtable[2])

        try:
            # Set RelaunchIconResource (pid 3) and RelaunchDisplayNameResource (pid 4)
            # BEFORE AppUserModel.ID (pid 5) per Windows Shell docs.
            pairs = [
                (3, f"{ico_path.resolve()},0"),
                (4, display_name),
                (5, aumid),
            ]
            for pid, val in pairs:
                pk = _make_pkey(pid)
                pv = PROPVARIANT()
                pv.vt = VT_LPWSTR
                pv.pwszVal = val
                SetValue(pstore, ctypes.byref(pk), ctypes.byref(pv))
            Commit(pstore)
            return True
        finally:
            Release(pstore)
    except Exception:
        return False


def _apply_window_icon_win32_async(
    title_match: str,
    ico_path: Path,
    *,
    pid: int = 0,
    bounds: dict[str, Any] | None = None,
    ignore_hwnds: set[int] | None = None,
    role: str = "workspace",
) -> None:
    """Apply crisp multi-size ui/icon.ico + unique AppUserModelID (and optional saved bounds once) to a Chromium --app= window."""
    def _worker() -> None:
        try:
            import ctypes
            from ctypes import wintypes

            user32 = ctypes.windll.user32
            IMAGE_ICON = 1
            LR_LOADFROMFILE = 0x0010
            WM_SETICON = 0x0080
            ICON_SMALL = 0
            ICON_BIG = 1
            SM_CXSMICON = 49
            SM_CYSMICON = 50
            SM_CXICON = 11
            SM_CYICON = 12

            user32.LoadImageW.argtypes = [
                wintypes.HINSTANCE,
                wintypes.LPCWSTR,
                wintypes.UINT,
                ctypes.c_int,
                ctypes.c_int,
                wintypes.UINT,
            ]
            user32.LoadImageW.restype = wintypes.HANDLE

            ico_str = str(ico_path.resolve()) if ico_path and ico_path.is_file() else ""
            h_small = None
            h_big = None
            if ico_str:
                sm_w = user32.GetSystemMetrics(SM_CXSMICON) or 16
                sm_h = user32.GetSystemMetrics(SM_CYSMICON) or 16
                h_small = user32.LoadImageW(None, ico_str, IMAGE_ICON, sm_w, sm_h, LR_LOADFROMFILE)
                # Load the 256px frame for ICON_BIG so Windows taskbar always downscales crisply
                h_big = user32.LoadImageW(None, ico_str, IMAGE_ICON, 256, 256, LR_LOADFROMFILE)
                if not h_big:
                    lg_w = user32.GetSystemMetrics(SM_CXICON) or 32
                    lg_h = user32.GetSystemMetrics(SM_CYICON) or 32
                    h_big = user32.LoadImageW(None, ico_str, IMAGE_ICON, lg_w, lg_h, LR_LOADFROMFILE)

            class _RECT(ctypes.Structure):
                _fields_ = [
                    ("left", ctypes.c_long),
                    ("top", ctypes.c_long),
                    ("right", ctypes.c_long),
                    ("bottom", ctypes.c_long),
                ]

            EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
            needle = (title_match or "Chat Context").strip().lower()
            aumid_done: set[int] = set()
            ignored = set(ignore_hwnds or ())
            bounds_applied = False

            # Re-apply across several seconds because Chromium overwrites WM_SETICON
            # once the page favicon finishes loading.
            for delay in (0.4, 0.8, 1.5, 2.5, 4.0):
                time.sleep(delay)

                def _cb(hwnd: int, _lparam: int) -> bool:
                    nonlocal bounds_applied
                    if not user32.IsWindowVisible(hwnd):
                        return True
                    length = user32.GetWindowTextLengthW(hwnd)
                    if length <= 0:
                        return True
                    buf = ctypes.create_unicode_buffer(length + 1)
                    user32.GetWindowTextW(hwnd, buf, length + 1)
                    wtitle = buf.value.strip().lower()
                    # Match exact Main Workspace title OR Canvas Harness popup suffix
                    # (never touches normal Brave/Chrome tabs like "Chat Context ... - Brave").
                    is_match = (
                        wtitle == needle
                        or wtitle.endswith("chat context harness")
                    )
                    if is_match:
                        cbuf = ctypes.create_unicode_buffer(64)
                        user32.GetClassNameW(hwnd, cbuf, 64)
                        if "chrome_widgetwin" in cbuf.value.lower():
                            if ico_str and int(hwnd) not in aumid_done:
                                _set_window_aumid_and_icon_win32(int(hwnd), ico_path, aumid="ChatContext.App")
                                aumid_done.add(int(hwnd))
                            if h_small:
                                user32.SendMessageW(hwnd, WM_SETICON, ICON_SMALL, h_small)
                            if h_big:
                                user32.SendMessageW(hwnd, WM_SETICON, ICON_BIG, h_big)
                            if bounds and not bounds_applied and int(hwnd) not in ignored:
                                try:
                                    tx = int(bounds["x"])
                                    ty = int(bounds["y"])
                                    tw = int(bounds["width"])
                                    th = int(bounds["height"])
                                    if role == "canvas":
                                        for oh in ignored:
                                            rc = _RECT()
                                            if user32.GetWindowRect(oh, ctypes.byref(rc)):
                                                if abs(int(rc.left) - tx) < 12 and abs(int(rc.top) - ty) < 12:
                                                    tx += 28
                                                    ty += 28
                                                    break
                                    user32.MoveWindow(hwnd, tx, ty, tw, th, True)
                                    if bounds.get("maximized"):
                                        user32.ShowWindow(hwnd, 3)  # SW_MAXIMIZE
                                    bounds_applied = True
                                except Exception:
                                    pass
                    return True

                user32.EnumWindows(EnumWindowsProc(_cb), 0)
        except Exception:
            pass

    threading.Thread(target=_worker, name="cc-apply-win-icon", daemon=True).start()


def detect_live_ngrok_url() -> str:
    data = fetch_json("http://127.0.0.1:4040/api/tunnels", timeout=0.4)
    if not data:
        return ""
    tunnels = data.get("tunnels") or []
    for t in tunnels:
        pub = str(t.get("public_url") or "")
        if pub.startswith("https://"):
            return pub.rstrip("/")
    for t in tunnels:
        pub = str(t.get("public_url") or "")
        if pub:
            return pub.rstrip("/")
    return ""


def read_configured_ngrok_domain(root_dir: Path = ROOT_DIR) -> str:
    for rel in ("data/ngrok_url.txt", "data/tunnel_url.txt"):
        p = root_dir / rel
        if p.is_file():
            try:
                val = p.read_text(encoding="utf-8").strip().splitlines()[0].strip()
                if val:
                    val = re.sub(r"^https?://", "", val).strip("/")
                    return val
            except Exception:
                pass
    return ""


class ProcessController:
    """Manages Chat Context server + ngrok processes and streams logs."""

    def __init__(
        self,
        *,
        port: int = DEFAULT_PORT,
        root_dir: Path = ROOT_DIR,
        on_log: Callable[[str], None] | None = None,
    ) -> None:
        self.port = int(port)
        self.root_dir = Path(root_dir)
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._on_log = on_log or (lambda _line: None)
        self._lock = threading.Lock()
        self.server_proc: subprocess.Popen | None = None
        self.ngrok_proc: subprocess.Popen | None = None
        self.auto_start_tunnel: bool = True

    def _log(self, msg: str) -> None:
        ts = time.strftime("%H:%M:%S")
        self._on_log(f"[{ts}] {msg}")

    def _python_exe(self) -> str:
        venv_py = self.root_dir / ".venv" / "Scripts" / "python.exe"
        if venv_py.is_file():
            return str(venv_py)
        venv_unix = self.root_dir / ".venv" / "bin" / "python"
        if venv_unix.is_file():
            return str(venv_unix)
        exe = sys.executable
        if exe.lower().endswith("pythonw.exe"):
            cand = exe[:-11] + "python.exe"
            if os.path.isfile(cand):
                return cand
        return exe

    def is_managed_server_alive(self) -> bool:
        return self.server_proc is not None and self.server_proc.poll() is None

    def server_state(self) -> dict[str, Any]:
        managed_alive = self.is_managed_server_alive()
        port_up = is_port_open(self.port)
        status_json = fetch_json(f"{self.base_url}/api/control-panel/status", timeout=2.5) if port_up else None
        if managed_alive and port_up:
            state = "running"
            pid = self.server_proc.pid if self.server_proc else None
        elif managed_alive and not port_up:
            state = "starting"
            pid = self.server_proc.pid if self.server_proc else None
        elif port_up:
            state = "external"
            now_pid = time.monotonic()
            cached_pid = getattr(self, "_cached_ext_pid", None)
            cached_ts = float(getattr(self, "_cached_ext_pid_ts", 0.0))
            if cached_pid is not None and (now_pid - cached_ts) < 30.0:
                pid = cached_pid
            else:
                pids = find_listening_pids(self.port)
                pid = pids[0] if pids else None
                self._cached_ext_pid = pid
                self._cached_ext_pid_ts = now_pid
        else:
            state = "stopped"
            pid = None
            self._cached_ext_pid = None
            self._cached_ext_pid_ts = 0.0
        return {
            "state": state,
            "pid": pid,
            "port_up": port_up,
            "status": status_json,
        }

    def start_server(self, with_tunnel: bool | None = None) -> bool:
        want_tunnel = self.auto_start_tunnel if with_tunnel is None else bool(with_tunnel)
        started_or_up = False
        with self._lock:
            if self.is_managed_server_alive():
                self._log(f"Server already running (PID {self.server_proc.pid}).")
                started_or_up = True
            elif is_port_open(self.port):
                pids = find_listening_pids(self.port)
                self._log(f"Port {self.port} is already active (external PID {pids or 'unknown'}). Click Restart to take over.")
                started_or_up = True
        if started_or_up:
            if want_tunnel and not detect_live_ngrok_url():
                self.start_ngrok()
            return True
        with self._lock:
            py = self._python_exe()
            env = os.environ.copy()
            env["PYTHONUNBUFFERED"] = "1"
            env["CHAT_CONTEXT_PORT"] = str(self.port)
            env["CHAT_CONTEXT_NO_BROWSER"] = "1"
            kwargs: dict[str, Any] = {
                "cwd": str(self.root_dir),
                "stdout": subprocess.PIPE,
                "stderr": subprocess.STDOUT,
                "text": True,
                "bufsize": 1,
                "env": env,
            }
            if platform.system().lower() == "windows":
                kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            self._log(f"Starting Chat Context server: {py} -m ctx.server")
            proc = subprocess.Popen([py, "-m", "ctx.server"], **kwargs)
            self.server_proc = proc
            t = threading.Thread(target=self._pump_output, args=(proc, "server"), daemon=True)
            t.start()
        try:
            from .self_dev import write_server_state
            write_server_state("running", reason="server started", port=self.port, root_dir=self.root_dir)
        except Exception:
            pass
        if want_tunnel and not detect_live_ngrok_url():
            threading.Thread(target=self.start_ngrok, daemon=True).start()
        return True

    def stop_server(self) -> bool:
        stopped_any = False
        with self._lock:
            proc = self.server_proc
            self.server_proc = None
        if proc is not None and proc.poll() is None:
            pid = proc.pid
            self._log(f"Stopping managed server (PID {pid})...")
            try:
                proc.terminate()
                proc.wait(timeout=3.5)
            except Exception:
                terminate_pid(pid)
            stopped_any = True

        # Also stop any external listener still holding the port
        ext_pids = find_listening_pids(self.port)
        for pid in ext_pids:
            self._log(f"Stopping external process on port {self.port} (PID {pid})...")
            terminate_pid(pid)
            stopped_any = True

        if stopped_any:
            deadline = time.time() + 4.0
            while time.time() < deadline and is_port_open(self.port):
                time.sleep(0.2)
            self._log("Server stopped." if not is_port_open(self.port) else f"Warning: port {self.port} still busy.")
        else:
            self._log("Server is already stopped.")
        try:
            from .self_dev import write_server_state
            write_server_state("stopped", reason="server stopped", port=self.port, root_dir=self.root_dir)
        except Exception:
            pass
        return True

    def restart_server(self) -> bool:
        self._log("Restarting Chat Context server...")
        try:
            from .self_dev import read_restart_signal, write_server_state
            sig = read_restart_signal(self.root_dir) or {}
            write_server_state(
                "restarting",
                reason=str(sig.get("reason") or "restart requested"),
                restart_seq=int(sig.get("seq") or 0),
                port=self.port,
                root_dir=self.root_dir,
            )
        except Exception:
            pass
        self.stop_server()
        _reload_app_harness_if_loaded()
        time.sleep(0.35)
        return self.start_server()

    def start_ngrok(self) -> bool:
        with self._lock:
            live = detect_live_ngrok_url()
            if live:
                self._log(f"ngrok already running: {live}")
                return True
            ngrok_bin = shutil.which("ngrok")
            if not ngrok_bin:
                self._log("ngrok executable not found on PATH. Install ngrok first.")
                return False
            domain = read_configured_ngrok_domain(self.root_dir)
            cmd = [ngrok_bin, "http", str(self.port)]
            if domain:
                cmd.extend(["--url", domain])
            kwargs: dict[str, Any] = {
                "cwd": str(self.root_dir),
                "stdout": subprocess.DEVNULL,
                "stderr": subprocess.DEVNULL,
            }
            if platform.system().lower() == "windows":
                kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            self._log(f"Starting ngrok tunnel: {' '.join(cmd)}")
            self.ngrok_proc = subprocess.Popen(cmd, **kwargs)
            return True

    def stop_ngrok(self) -> bool:
        with self._lock:
            stopped = False
            if self.ngrok_proc is not None and self.ngrok_proc.poll() is None:
                pid = self.ngrok_proc.pid
                try:
                    self.ngrok_proc.terminate()
                    self.ngrok_proc.wait(timeout=2.0)
                except Exception:
                    terminate_pid(pid)
                self.ngrok_proc = None
                stopped = True
            elif platform.system().lower() != "windows":
                res = subprocess.run(["pkill", "-f", rf"ngrok http {self.port}(\s|$)"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
                if res.returncode == 0:
                    stopped = True
            self._log("ngrok tunnel stopped." if stopped else "ngrok was not running.")
            return True

    def restart_ngrok(self) -> bool:
        self._log("Restarting ngrok tunnel...")
        self.stop_ngrok()
        time.sleep(0.4)
        return self.start_ngrok()

    def restart_all(self) -> bool:
        self._log("Full restart: stopping tunnel and Chat Context server...")
        self.stop_ngrok()
        self.stop_server()
        _reload_app_harness_if_loaded()
        time.sleep(0.4)
        ok_srv = self.start_server()
        if ok_srv:
            deadline = time.time() + 10.0
            while time.time() < deadline and not is_port_open(self.port):
                time.sleep(0.2)
        ok_ng = self.start_ngrok()
        return bool(ok_srv and ok_ng)

    def shutdown_all(self) -> bool:
        self._log("Shutting down tunnel and Chat Context server/MCP...")
        try:
            self.stop_ngrok()
        except Exception as e:
            self._log(f"Tunnel shutdown warning: {e}")
        try:
            self.stop_server()
        except Exception as e:
            self._log(f"Server shutdown warning: {e}")
        return True

    def _pump_output(self, proc: subprocess.Popen, label: str) -> None:
        if not proc.stdout:
            return
        try:
            quiet_re = re.compile(
                r'"(?:GET /api/(?:status|control-panel/status|organize/stamp|canvas-patches/pending|open-tabs/pending|scribe/settings|storage/settings|app/[^/]+/meta)|POST /api/(?:active-tab|open-tabs))(?:\?[^ ]*)? HTTP/[\d.]+" 200\b'
            )
            for line in proc.stdout:
                cleaned = line.rstrip("\r\n")
                if cleaned and not quiet_re.search(cleaned):
                    self._on_log(f"[{label}] {cleaned}")
        except Exception:
            pass
        code = proc.poll()
        self._log(f"Server process exited (code={code}).")


def compute_flow_rows(item_widths: list[int], max_width: int, gap_x: int = 8) -> list[list[int]]:
    """Greedily pack item indices into wrapped rows fitting max_width (never drops items)."""
    if not item_widths:
        return []
    limit = max(1, int(max_width))
    gap = max(0, int(gap_x))
    rows: list[list[int]] = []
    cur_row: list[int] = []
    cur_w = 0
    for idx, raw_w in enumerate(item_widths):
        w = max(0, int(raw_w))
        if not cur_row:
            cur_row.append(idx)
            cur_w = w
        elif cur_w + gap + w <= limit:
            cur_row.append(idx)
            cur_w += gap + w
        else:
            rows.append(cur_row)
            cur_row = [idx]
            cur_w = w
    if cur_row:
        rows.append(cur_row)
    return rows


# ── Native Dark-Mode Desktop GUI (tkinter) ───────────────────────────────────

def run_native_gui(port: int = DEFAULT_PORT, autostart: bool = False, show_console: bool = False) -> int:
    try:
        import tkinter as tk
        from tkinter import ttk
    except Exception as exc:
        print(f"[control-panel] tkinter is unavailable ({exc}). Run with --web to open the web control panel instead.")
        return 1

    BG = "#0b0f17"
    PANEL = "#111827"
    PANEL2 = "#162033"
    BORDER = "#243047"
    FG = "#e5edf7"
    MUTED = "#8b9bb4"
    CYAN = "#22d3ee"
    GREEN = "#34d399"
    RED = "#f87171"
    AMBER = "#fbbf24"

    log_q: queue.Queue[str] = queue.Queue()
    ctrl = ProcessController(port=port, on_log=lambda line: log_q.put(line))
    ver_file = ctrl.root_dir / "VERSION"
    app_ver = ver_file.read_text(encoding="utf-8").strip() if ver_file.is_file() else "0.0.0"

    def _is_pid_alive(pid: int) -> bool:
        if pid <= 0:
            return False
        if platform.system().lower() == "windows":
            try:
                out = subprocess.check_output(
                    ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                    text=True,
                    errors="ignore",
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                return str(pid) in out and "no tasks are running" not in out.lower()
            except Exception:
                return False
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False

    pid_path = ctrl.root_dir / "data" / "control_panel.pid"
    try:
        if pid_path.is_file():
            existing_raw = pid_path.read_text(encoding="utf-8").strip()
            if existing_raw.isdigit():
                existing_pid = int(existing_raw)
                if existing_pid != os.getpid() and _is_pid_alive(existing_pid):
                    cmd_path = ctrl.root_dir / "data" / "supervisor_cmd.json"
                    cmd_path.parent.mkdir(parents=True, exist_ok=True)
                    cmd_path.write_text(
                        json.dumps({"action": "show_console" if show_console else "open_workspace", "ts": time.time()}),
                        encoding="utf-8",
                    )
                    return 0
        pid_path.parent.mkdir(parents=True, exist_ok=True)
        pid_path.write_text(str(os.getpid()), encoding="utf-8")
    except Exception:
        pass

    if platform.system().lower() == "windows":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("chat_context.desktop.app")
        except Exception:
            pass

    root = tk.Tk()
    if not show_console:
        root.withdraw()
    root.title(f"Chat Context — Console & Control Panel v{app_ver}")
    try:
        _ico_path = ctrl.root_dir / "ui" / "icon.ico"
        if _ico_path.is_file():
            root.iconbitmap(default=str(_ico_path))
            root.after(50, lambda: _apply_windows_app_icon(title=root.title(), ico_path=_ico_path))
            if platform.system().lower() == "windows":
                def _bind_tk_aumid() -> None:
                    try:
                        import ctypes
                        top_hwnd = int(root.wm_frame(), 16) if root.wm_frame() else 0
                        if not top_hwnd:
                            top_hwnd = int(ctypes.windll.user32.GetParent(int(root.winfo_id())) or 0)
                        if not top_hwnd:
                            top_hwnd = int(root.winfo_id())
                        _set_window_aumid_and_icon_win32(top_hwnd, _ico_path, aumid="ChatContext.App")
                    except Exception:
                        pass
                root.after(120, _bind_tk_aumid)
    except Exception:
        pass
    _saved_console = load_window_bounds("console", ctrl.root_dir)
    if _saved_console:
        root.geometry(f"{_saved_console['width']}x{_saved_console['height']}+{_saved_console['x']}+{_saved_console['y']}")
        if _saved_console.get("maximized"):
            try:
                root.state("zoomed")
            except Exception:
                pass
    else:
        root.geometry("980x680")
    root.minsize(820, 560)
    root.configure(bg=BG)

    _console_cfg_timer: dict[str, Any] = {"id": None}

    def _save_console_bounds() -> None:
        try:
            st = str(root.state())
            if st == "iconic" or not root.winfo_viewable():
                return
            maximized = st == "zoomed"
            if maximized:
                prev = load_window_bounds("console", ctrl.root_dir) or {"x": 80, "y": 60, "width": 980, "height": 680}
                save_window_bounds("console", {**prev, "maximized": True}, ctrl.root_dir)
                return
            save_window_bounds(
                "console",
                {
                    "x": int(root.winfo_x()),
                    "y": int(root.winfo_y()),
                    "width": int(root.winfo_width()),
                    "height": int(root.winfo_height()),
                    "maximized": False,
                },
                ctrl.root_dir,
            )
        except Exception:
            pass

    def _on_console_configure(evt) -> None:
        if evt.widget is not root:
            return
        if _console_cfg_timer["id"] is not None:
            try:
                root.after_cancel(_console_cfg_timer["id"])
            except Exception:
                pass
        _console_cfg_timer["id"] = root.after(450, _save_console_bounds)

    root.bind("<Configure>", _on_console_configure)

    state_cache: dict[str, Any] = {
        "canvases": [],
        "selected_canvas_id": "",
        "last_seq": 0,
        "last_event_key": None,
        "activity_bootstrapped": False,
        "mcp_url": f"http://127.0.0.1:{port}/mcp",
    }

    def run_bg(fn: Callable[[], Any]) -> None:
        threading.Thread(target=fn, daemon=True).start()

    def make_btn(parent, text: str, cmd: Callable[[], Any], bg: str = PANEL2, fg: str = FG) -> tk.Button:
        return tk.Button(
            parent,
            text=text,
            command=cmd,
            bg=bg,
            fg=fg,
            activebackground=CYAN,
            activeforeground="#06101a",
            relief="flat",
            bd=0,
            padx=10,
            pady=5,
            font=("Segoe UI", 9, "bold"),
            cursor="hand2",
        )

    # ── Top Header & Server Controls ──
    top = tk.Frame(root, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
    top.pack(fill="x", padx=10, pady=(10, 6))

    row1 = tk.Frame(top, bg=PANEL)
    row1.pack(fill="x", padx=12, pady=(10, 4))

    btn_bar = tk.Frame(row1, bg=PANEL)
    btn_bar.pack(side="right")
    make_btn(btn_bar, "Start", lambda: run_bg(ctrl.start_server), bg="#14532d", fg="#bbf7d0").pack(side="left", padx=3)
    make_btn(btn_bar, "Restart", lambda: run_bg(ctrl.restart_server), bg="#1e3a5f", fg="#bae6fd").pack(side="left", padx=3)
    make_btn(btn_bar, "Stop", lambda: run_bg(ctrl.stop_server), bg="#7f1d1d", fg="#fecaca").pack(side="left", padx=3)

    srv_dot = tk.Label(row1, text="●", bg=PANEL, fg=RED, font=("Segoe UI", 14))
    srv_dot.pack(side="left")
    tk.Label(row1, text="Chat Context Console", bg=PANEL, fg="#ffffff", font=("Segoe UI", 12, "bold")).pack(side="left", padx=(6, 6))
    tk.Label(row1, text=f"v{app_ver}", bg=PANEL2, fg="#a5b4fc", padx=7, pady=2, font=("Consolas", 9, "bold")).pack(side="left", padx=(0, 10))

    status_row = tk.Frame(top, bg=PANEL)
    status_row.pack(fill="x", padx=12, pady=(0, 6))
    srv_status_lbl = tk.Label(status_row, text="Checking server...", bg=PANEL2, fg=MUTED, padx=8, pady=3, font=("Consolas", 9, "bold"))
    srv_status_lbl.pack(side="left", padx=(0, 8))
    counts_lbl = tk.Label(status_row, text="—", bg=PANEL2, fg=CYAN, padx=8, pady=3, font=("Consolas", 9))
    counts_lbl.pack(side="left", padx=(0, 6))
    disk_lbl = tk.Label(status_row, text="Disk: —", bg=PANEL2, fg=AMBER, padx=8, pady=3, font=("Consolas", 9))
    disk_lbl.pack(side="left")

    def make_flow_row(parent, *, bg: str = PANEL, gap_x: int = 8, gap_y: int = 4, right_gap: int = 12):
        """Create a Tkinter container that wraps left widgets and an optional right group cleanly."""
        frame = tk.Frame(parent, bg=bg)
        left_items: list[dict[str, Any]] = []
        right_box: list[Any] = [None]
        state: dict[str, Any] = {"last_sig": None, "job": None}

        def _relayout() -> None:
            state["job"] = None
            try:
                avail_w = int(frame.winfo_width())
            except Exception:
                return
            if avail_w <= 1:
                avail_w = max(320, int(root.winfo_width()) - 60)
            active_left = [it for it in left_items if it["visible"]]
            left_widths = [max(1, int(it["widget"].winfo_reqwidth())) for it in active_left]
            left_heights = [max(1, int(it["widget"].winfo_reqheight())) for it in active_left]
            r_widget = right_box[0]
            r_w = max(1, int(r_widget.winfo_reqwidth())) if r_widget is not None else 0
            r_h = max(1, int(r_widget.winfo_reqheight())) if r_widget is not None else 0
            sig = (avail_w, tuple(left_widths), tuple(left_heights), r_w, r_h)
            if sig == state["last_sig"]:
                return
            state["last_sig"] = sig

            for it in left_items:
                if not it["visible"]:
                    it["widget"].place_forget()

            rows = compute_flow_rows(left_widths, avail_w, gap_x=gap_x)
            y = 0
            row_metrics: list[tuple[int, int, int]] = []
            for r_idx, row in enumerate(rows):
                row_h = max(left_heights[i] for i in row)
                x = 0
                for pos, i in enumerate(row):
                    if pos > 0:
                        x += gap_x
                    w = left_widths[i]
                    h = left_heights[i]
                    active_left[i]["widget"].place(x=x, y=y + (row_h - h) // 2)
                    x += w
                row_metrics.append((y, row_h, x))
                y += row_h + (gap_y if r_idx < len(rows) - 1 else 0)

            total_h = y
            if r_widget is not None:
                if row_metrics and (row_metrics[-1][2] + right_gap + r_w) <= avail_w:
                    last_y, last_h, _last_x = row_metrics[-1]
                    band_h = max(last_h, r_h)
                    if band_h > last_h:
                        for i in rows[-1]:
                            w_i = active_left[i]["widget"]
                            cur_x = int(w_i.place_info().get("x", 0))
                            w_i.place(x=cur_x, y=last_y + (band_h - left_heights[i]) // 2)
                        total_h = last_y + band_h
                    r_x = max(row_metrics[-1][2] + right_gap, avail_w - r_w)
                    r_widget.place(x=r_x, y=last_y + (band_h - r_h) // 2)
                else:
                    r_y = (total_h + gap_y) if row_metrics else 0
                    r_widget.place(x=0, y=r_y)
                    total_h = r_y + r_h

            frame.configure(height=max(1, total_h))

        def _schedule(_evt=None) -> None:
            if _evt is not None and _evt.widget is not frame:
                return
            if state["job"] is None:
                state["job"] = frame.after_idle(_relayout)

        def _add_left(widget, *, visible: bool = True) -> None:
            left_items.append({"widget": widget, "visible": bool(visible)})
            state["last_sig"] = None
            _schedule()

        def _set_right(widget) -> None:
            right_box[0] = widget
            state["last_sig"] = None
            _schedule()

        def _set_visible(widget, visible: bool) -> None:
            changed = False
            for it in left_items:
                if it["widget"] is widget and it["visible"] != bool(visible):
                    it["visible"] = bool(visible)
                    changed = True
            if changed:
                state["last_sig"] = None
                _schedule()

        def _refresh() -> None:
            state["last_sig"] = None
            _schedule()

        frame.pack_propagate(False)
        frame.bind("<Configure>", _schedule)
        return {
            "frame": frame,
            "add_left": _add_left,
            "set_right": _set_right,
            "set_visible": _set_visible,
            "refresh": _refresh,
        }

    # Row 2: Tunnel & Quick Actions
    row2_flow = make_flow_row(top, bg=PANEL, gap_x=8, gap_y=4)
    row2 = row2_flow["frame"]
    row2.pack(fill="x", padx=12, pady=(0, 8))

    right2 = tk.Frame(row2, bg=PANEL)
    make_btn(right2, "Restart Tunnel", lambda: run_bg(ctrl.restart_ngrok), bg="#1e3a5f", fg="#bae6fd").pack(side="left", padx=(0, 6))
    make_btn(right2, "Full Restart", lambda: run_bg(ctrl.restart_all), bg="#3b0764", fg="#e9d5ff").pack(side="left", padx=(0, 6))
    make_btn(right2, "Open Main Workspace ↗", lambda: open_app_popup(f"{ctrl.base_url}/"), bg="#1e3a5f", fg="#bae6fd").pack(side="left")

    tunnel_lbl = tk.Label(row2, text="Tunnel: Offline (local :8767)", bg=PANEL2, fg=MUTED, padx=8, pady=3, font=("Consolas", 9))
    row2_flow["add_left"](tunnel_lbl)
    row2_flow["set_right"](right2)

    def _build_mcp_url_map() -> dict[str, str]:
        pub = (state_cache.get("mcp_url") or f"{ctrl.base_url}/mcp").rstrip("/")
        if pub.endswith("/mcp"):
            pub_base = pub[:-4]
        else:
            pub_base = pub
        api_tok = _get_api_token()
        tok_q = f"?token={api_tok}" if api_tok else ""
        return {
            "Full Admin (/mcp)": f"{pub_base}/mcp{tok_q}",
            "Chats Only (/mcp/chats)": f"{pub_base}/mcp/chats{tok_q}",
            "Canvases (/mcp/canvases)": f"{pub_base}/mcp/canvases{tok_q}",
            "Files (/mcp/files)": f"{pub_base}/mcp/files{tok_q}",
            "Git (/mcp/git)": f"{pub_base}/mcp/git{tok_q}",
            "Read-Only (/mcp/readonly)": f"{pub_base}/mcp/readonly{tok_q}",
            "Dev Runner (/mcp/dev)": f"{pub_base}/mcp/dev{tok_q}",
        }

    mcp_url_labels_default = [
        "Full Admin (/mcp)",
        "Chats Only (/mcp/chats)",
        "Canvases (/mcp/canvases)",
        "Files (/mcp/files)",
        "Git (/mcp/git)",
        "Read-Only (/mcp/readonly)",
        "Dev Runner (/mcp/dev)",
    ]
    mcp_choice_var = tk.StringVar(value=mcp_url_labels_default[0])

    def _copy_mcp_option(label: str, tier_key: str) -> None:
        choices = _build_mcp_url_map()
        url = choices.get(label) or next(iter(choices.values()), state_cache["mcp_url"])
        root.clipboard_clear()
        root.clipboard_append(url)
        mcp_choice_var.set(label)
        mcp_menu_btn.configure(text=f"Copied {tier_key}! ✓")
        log_q.put(f"[ui] Copied {label}: {url}")
        root.after(1500, lambda: mcp_menu_btn.configure(text="Copy MCP URL ▾"))

    def _open_mcp_menu() -> None:
        mcp_menu = tk.Menu(
            root,
            tearoff=0,
            bg="#111827",
            fg="#e5edf7",
            activebackground="#1e3a5f",
            activeforeground="#ffffff",
            bd=1,
            relief="flat",
            font=("Segoe UI", 9, "bold"),
        )
        items = [
            ("⚡ Full Admin (/mcp)", "Full Admin (/mcp)", "/mcp"),
            ("💬 Chats Only (/mcp/chats)", "Chats Only (/mcp/chats)", "/mcp/chats"),
            ("📄 Canvases (/mcp/canvases)", "Canvases (/mcp/canvases)", "/mcp/canvases"),
            ("📁 Files (/mcp/files)", "Files (/mcp/files)", "/mcp/files"),
            ("🔀 Git (/mcp/git)", "Git (/mcp/git)", "/mcp/git"),
            (None, None, None),
            ("🔒 Read-Only (/mcp/readonly)", "Read-Only (/mcp/readonly)", "/mcp/readonly"),
            ("🛠️ Dev Runner (/mcp/dev)", "Dev Runner (/mcp/dev)", "/mcp/dev"),
        ]
        for text_lbl, key_lbl, short_lbl in items:
            if text_lbl is None:
                mcp_menu.add_separator()
                continue
            mcp_menu.add_command(
                label=text_lbl,
                command=lambda k=key_lbl, s=short_lbl: _copy_mcp_option(k, s),
            )
        try:
            x = mcp_menu_btn.winfo_rootx()
            y = mcp_menu_btn.winfo_rooty() + mcp_menu_btn.winfo_height() + 2
            mcp_menu.tk_popup(x, y)
        finally:
            mcp_menu.grab_release()

    def copy_dev_runner_url() -> None:
        _copy_mcp_option("Dev Runner (/mcp/dev)", "/mcp/dev")

    row2_btns_flow = make_flow_row(top, bg=PANEL, gap_x=6, gap_y=4)
    row2_btns = row2_btns_flow["frame"]
    row2_btns.pack(fill="x", padx=12, pady=(0, 8))
    mcp_menu_btn = tk.Button(
        row2_btns,
        text="Copy MCP URL ▾",
        command=_open_mcp_menu,
        bg=PANEL2,
        fg=FG,
        activebackground=CYAN,
        activeforeground="#06101a",
        relief="flat",
        bd=0,
        highlightthickness=1,
        highlightbackground=BORDER,
        padx=10,
        pady=5,
        font=("Segoe UI", 9, "bold"),
        cursor="hand2",
    )
    row2_btns_flow["add_left"](mcp_menu_btn)
    row2_btns_flow["add_left"](make_btn(row2_btns, "Start Tunnel", lambda: run_bg(ctrl.start_ngrok)))
    row2_btns_flow["add_left"](make_btn(row2_btns, "Stop Tunnel", lambda: run_bg(ctrl.stop_ngrok)))

    # Row 2b: Optional companion Dev Runner (:8770) independent process control
    dr_dir_init, dr_port_init = _resolve_dev_runner_info(ctrl.root_dir)
    dev_runner_state: dict[str, Any] = {"proc": None, "last_probe": 0.0, "port": dr_port_init, "dir": dr_dir_init}
    row_dev_flow = make_flow_row(top, bg=PANEL, gap_x=6, gap_y=4)
    row_dev = row_dev_flow["frame"]
    row_dev.pack(fill="x", padx=12, pady=(0, 8))
    dr_badge = tk.Frame(row_dev, bg=PANEL)
    dr_dot = tk.Label(dr_badge, text="●", bg=PANEL, fg=MUTED, font=("Segoe UI", 11))
    dr_dot.pack(side="left")
    dr_lbl = tk.Label(dr_badge, text=f"Dev Runner (:{dr_port_init}): STOPPED", bg=PANEL2, fg=MUTED, padx=8, pady=3, font=("Consolas", 9))
    dr_lbl.pack(side="left", padx=(4, 2))

    def _start_dev_runner() -> None:
        if dev_runner_state["proc"] is not None and dev_runner_state["proc"].poll() is None:
            log_q.put(f"[dev-runner] Already running (PID {dev_runner_state['proc'].pid}).")
            return
        dev_runner_state["proc"] = start_dev_runner_process(ctrl.root_dir, log_cb=log_q.put)
        dev_runner_state["last_probe"] = 0.0

    def _stop_dev_runner() -> None:
        stopped = stop_dev_runner_process(dev_runner_state["proc"], log_cb=log_q.put)
        if stopped:
            dev_runner_state["proc"] = None
        dev_runner_state["last_probe"] = 0.0

    row_dev_flow["add_left"](dr_badge)
    row_dev_flow["add_left"](make_btn(row_dev, "Start Dev", lambda: run_bg(_start_dev_runner), bg="#14532d", fg="#bbf7d0"))
    row_dev_flow["add_left"](make_btn(row_dev, "Stop Dev", lambda: run_bg(_stop_dev_runner), bg="#7f1d1d", fg="#fecaca"))
    row_dev_flow["add_left"](make_btn(row_dev, "Copy Dev URL", copy_dev_runner_url))

    # Row 3: MCP Self-Dev & Git Checkpoint Safety
    from .self_dev import (
        git_checkpoint,
        git_rollback_to,
        load_self_dev_config,
        read_restart_signal,
        save_self_dev_config,
    )
    sd_cfg = load_self_dev_config(ctrl.root_dir)
    row3_flow = make_flow_row(top, bg=PANEL, gap_x=8, gap_y=5)
    row3 = row3_flow["frame"]
    row3.pack(fill="x", padx=12, pady=(0, 10))

    allow_write_var = tk.BooleanVar(value=bool(sd_cfg.get("allow_local_write", False)))
    allow_restart_var = tk.BooleanVar(value=bool(sd_cfg.get("allow_mcp_restart", False)))
    auto_git_var = tk.BooleanVar(value=bool(sd_cfg.get("auto_git_checkpoint", True)))

    def sync_self_dev_cfg() -> None:
        folders = list(load_self_dev_config(ctrl.root_dir).get("writable_folders") or [])
        root_str = str(ctrl.root_dir.resolve())
        if allow_write_var.get() and root_str not in folders:
            folders.append(root_str)
        save_self_dev_config(
            {
                "allow_local_write": bool(allow_write_var.get()),
                "allow_mcp_restart": bool(allow_restart_var.get()),
                "auto_git_checkpoint": bool(auto_git_var.get()),
                "writable_folders": folders,
            },
            root_dir=ctrl.root_dir,
        )
        log_q.put(
            f"[dev-safety] Updated: MCP Edits={'ON' if allow_write_var.get() else 'OFF'} | "
            f"MCP Restart={'ON' if allow_restart_var.get() else 'OFF'} | "
            f"Auto Git Commit={'ON' if auto_git_var.get() else 'OFF'}"
        )

    right3 = tk.Frame(row3, bg=PANEL)
    make_btn(right3, "Git Checkpoint Now", lambda: run_bg(do_git_checkpoint), bg="#1e293b", fg="#a5f3fc").pack(side="left", padx=(0, 6))
    make_btn(right3, "Revert Last Checkpoint", lambda: run_bg(do_git_rollback), bg="#451a03", fg="#fde68a").pack(side="left")

    quit_to_bg_var = tk.BooleanVar(value=True)

    safety_lbl = tk.Label(row3, text="MCP Dev Safety:", bg=PANEL, fg=MUTED, font=("Segoe UI", 8, "bold"))
    row3_flow["add_left"](safety_lbl)
    for lbl, var in [
        ("Allow MCP File Edits", allow_write_var),
        ("Allow MCP Restart", allow_restart_var),
        ("Auto Git Checkpoint", auto_git_var),
    ]:
        cb = tk.Checkbutton(
            row3,
            text=lbl,
            variable=var,
            command=sync_self_dev_cfg,
            bg=PANEL,
            fg=FG,
            selectcolor=BG,
            activebackground=PANEL,
            activeforeground=CYAN,
            font=("Segoe UI", 8),
        )
        row3_flow["add_left"](cb)
    quit_cb = tk.Checkbutton(
        row3,
        text="Quit to background",
        variable=quit_to_bg_var,
        bg=PANEL,
        fg=FG,
        selectcolor=BG,
        activebackground=PANEL,
        activeforeground=CYAN,
        font=("Segoe UI", 8),
    )
    row3_flow["add_left"](quit_cb)

    def _pin_detected_extension() -> None:
        ext_id = str(state_cache.get("unpinned_ext_id") or "").strip().lower()
        if not ext_id:
            return
        from tkinter import messagebox
        ok_confirm = messagebox.askyesno(
            "Pin Chrome Extension ID",
            f"Allow and pin this Chrome extension ID in data/config.json?\n\n{ext_id}\n\n"
            "Only click Yes if this ID matches Chat Context Sync in chrome://extensions.",
            parent=root,
        )
        if not ok_confirm:
            return

        def _do_pin() -> None:
            try:
                tok = _get_api_token()
                payload = json.dumps({"extension_id": ext_id}).encode("utf-8")
                headers = {"Content-Type": "application/json", "Accept": "application/json"}
                if tok:
                    headers["Authorization"] = f"Bearer {tok}"
                req = urllib.request.Request(
                    f"{ctrl.base_url}/api/security/pin-extension-id",
                    data=payload,
                    headers=headers,
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=5) as resp:
                    data = json.loads(resp.read().decode("utf-8", errors="replace"))
                if data.get("ok"):
                    log_q.put(f"[security] Pinned Chrome extension ID {ext_id} in data/config.json.")
                    root.after(0, lambda: _sync_pin_ext_btn(data.get("unpinned_extension_ids") or []))
                else:
                    log_q.put(f"[security] Failed to pin extension ID: {data}")
            except Exception as exc:
                log_q.put(f"[security] Failed to pin extension ID {ext_id}: {exc}")

        run_bg(_do_pin)

    pin_ext_btn = make_btn(row3, "Pin Ext", _pin_detected_extension, bg="#451a03", fg="#fde68a")
    row3_flow["add_left"](pin_ext_btn, visible=False)
    row3_flow["set_right"](right3)

    def _sync_pin_ext_btn(unpinned_ids: list[str]) -> None:
        cleaned = [str(x).strip().lower() for x in (unpinned_ids or []) if str(x).strip()]
        if cleaned:
            eid = cleaned[0]
            state_cache["unpinned_ext_id"] = eid
            pin_ext_btn.configure(text=f"Pin Ext ({eid[:8]}...)")
            row3_flow["set_visible"](pin_ext_btn, True)
            row3_flow["refresh"]()
        else:
            state_cache["unpinned_ext_id"] = ""
            row3_flow["set_visible"](pin_ext_btn, False)

    def do_git_checkpoint() -> None:
        res = git_checkpoint(ctrl.root_dir, "chore(checkpoint): manual Control Panel snapshot")
        if res.get("ok"):
            if res.get("committed"):
                log_q.put(f"[git] Checkpoint committed: {res.get('commit_hash')} — {res.get('message')}")
            else:
                log_q.put(f"[git] Working tree already clean at {res.get('commit_hash') or 'HEAD'}")
        else:
            log_q.put(f"[git] Checkpoint failed: {res.get('error')}")

    def do_git_rollback() -> None:
        res = git_rollback_to(ctrl.root_dir)
        if res.get("ok"):
            log_q.put(f"[git] Reverted working tree cleanly to checkpoint {res.get('restored_to')}. Click Restart if needed.")
        else:
            log_q.put(f"[git] Rollback failed: {res.get('error')}")

    # ── Middle Split: Left = Canvases & Auto-Popup, Right = Live Server Logs ──
    # Full-width Live Server & MCP Console (Canvases live in Main Workspace)
    right = tk.Frame(root, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
    right.pack(fill="both", expand=True, padx=10, pady=(0, 10))

    rhead_flow = make_flow_row(right, bg=PANEL, gap_x=8, gap_y=4)
    rhead = rhead_flow["frame"]
    rhead.pack(fill="x", padx=10, pady=(10, 6))
    rhead_title = tk.Label(rhead, text="Live Server & MCP Console", bg=PANEL, fg="#ffffff", font=("Segoe UI", 10, "bold"))
    rhead_flow["add_left"](rhead_title)
    rhead_right = tk.Frame(rhead, bg=PANEL)

    _token_cache: dict[str, Any] = {"mtime_ns": -1, "token": ""}

    def _get_api_token() -> str:
        tok_path = ctrl.root_dir / "data" / "api_token.txt"
        try:
            st_mtime_ns = tok_path.stat().st_mtime_ns if tok_path.is_file() else -1
        except OSError:
            st_mtime_ns = -1
        if not _token_cache["token"] or st_mtime_ns != _token_cache["mtime_ns"]:
            _token_cache["mtime_ns"] = st_mtime_ns
            _token_cache["token"] = _read_current_api_token(ctrl.root_dir)
        return str(_token_cache["token"] or "")

    raw_log_lines: list[str] = []
    max_log_lines = 5000
    snapshot_state: dict[str, Any] = {"dirty": False, "last_flush": 0.0}

    show_api_key_var = tk.BooleanVar(value=False)

    log_frame = tk.Frame(right, bg=PANEL)
    log_frame.pack(fill="both", expand=True, padx=10, pady=(0, 10))

    log_txt = tk.Text(
        log_frame,
        bg="#070a11",
        fg="#cbd5e1",
        insertbackground=CYAN,
        relief="flat",
        bd=0,
        highlightthickness=1,
        highlightbackground=BORDER,
        font=("Consolas", 9),
        wrap="word",
        state="disabled",
    )
    sb_log = tk.Scrollbar(log_frame, orient="vertical", command=log_txt.yview)
    log_txt.configure(yscrollcommand=sb_log.set)
    log_txt.pack(side="left", fill="both", expand=True)
    sb_log.pack(side="right", fill="y")

    def render_all_logs() -> None:
        show_key = bool(show_api_key_var.get())
        api_tok = _get_api_token()
        at_bottom = log_txt.yview()[1] >= 0.99
        log_txt.configure(state="normal")
        log_txt.delete("1.0", "end")
        if raw_log_lines:
            masked = [mask_log_secrets(ln, api_token=api_tok, show_api_key=show_key) for ln in raw_log_lines]
            log_txt.insert("end", "\n".join(masked) + "\n")
        if at_bottom:
            log_txt.see("end")
        log_txt.configure(state="disabled")

    def clear_logs() -> None:
        raw_log_lines.clear()
        snapshot_state["dirty"] = False
        _write_masked_console_snapshot(ctrl.root_dir, raw_log_lines, api_token=_get_api_token())
        log_txt.configure(state="normal")
        log_txt.delete("1.0", "end")
        log_txt.configure(state="disabled")

    update_lbl = tk.Label(rhead, text="", bg=PANEL, fg=MUTED, font=("Segoe UI", 8))
    rhead_flow["add_left"](update_lbl, visible=False)

    def _set_update_ui(text: str, fg_color: str = MUTED, can_update: bool = False) -> None:
        def _apply() -> None:
            update_lbl.configure(text=text, fg=fg_color)
            rhead_flow["set_visible"](update_lbl, bool(text))
            rhead_flow["refresh"]()
            update_btn.configure(state="normal" if can_update else "disabled")
        root.after(0, _apply)

    def do_check_update(silent: bool = False) -> None:
        from .self_dev import check_git_update
        if not silent:
            _set_update_ui("Checking updates...", MUTED, False)
        res = check_git_update(ctrl.root_dir)
        if not res.get("ok"):
            if not silent:
                err = str(res.get("error") or "Update check failed")
                log_q.put(f"[update] {err}")
                _set_update_ui("Update check failed", RED, False)
            return
        behind = int(res.get("behind") or 0)
        dirty = bool(res.get("dirty"))
        warn = str(res.get("fetch_warning") or "")
        if behind > 0:
            note = f"Update available ({behind} behind)" + (" — dirty tree" if dirty else "")
            _set_update_ui(note, AMBER, not dirty)
            log_q.put(f"[update] {note} on {res.get('branch')} ({res.get('upstream')}).")
        else:
            if not silent:
                msg = "Up to date" if not warn else "Check incomplete (offline?)"
                _set_update_ui(msg, GREEN if not warn else MUTED, False)
                log_q.put(f"[update] {msg}" + (f": {warn}" if warn else f" ({res.get('branch')})"))
            elif warn:
                _set_update_ui("", MUTED, False)

    def do_apply_update() -> None:
        from .self_dev import apply_git_update
        _set_update_ui("Updating...", CYAN, False)
        res = apply_git_update(ctrl.root_dir)
        if not res.get("ok"):
            err = str(res.get("error") or "Update failed")
            log_q.put(f"[update] Failed: {err}")
            _set_update_ui("Update failed", RED, False)
            return
        if not res.get("updated"):
            log_q.put("[update] Already up to date.")
            _set_update_ui("Up to date", GREEN, False)
            return
        msg = f"Updated {res.get('prev_head')} -> {res.get('new_head')}"
        if res.get("requirements_changed"):
            msg += " (requirements.txt changed — run pip install -r requirements.txt)"
        log_q.put(f"[update] {msg}. Restarting server...")
        _set_update_ui(f"Updated to {res.get('new_head')}", GREEN, False)
        ctrl.restart_server()

    make_btn(rhead_right, "Check Update", lambda: run_bg(lambda: do_check_update(silent=False))).pack(side="left", padx=(0, 4))
    update_btn = make_btn(rhead_right, "Update", lambda: run_bg(do_apply_update), bg="#064e3b", fg="#6ee7b7")
    update_btn.configure(state="disabled")
    update_btn.pack(side="left", padx=(0, 4))
    make_btn(rhead_right, "Clear Logs", clear_logs).pack(side="left", padx=(0, 6))
    tk.Checkbutton(
        rhead_right,
        text="Show API key",
        variable=show_api_key_var,
        command=render_all_logs,
        bg=PANEL,
        fg=MUTED,
        selectcolor=BG,
        activebackground=PANEL,
        activeforeground=FG,
        font=("Segoe UI", 8),
    ).pack(side="left")
    rhead_flow["set_right"](rhead_right)
    run_bg(lambda: do_check_update(silent=True))

    # Background status poller thread (keeps tkinter UI 100% responsive)
    status_q: queue.Queue[dict[str, Any]] = queue.Queue()
    stop_event = threading.Event()

    init_sig = read_restart_signal(ctrl.root_dir)
    last_restart_seq = int(init_sig.get("seq", 0)) if init_sig else 0

    def status_worker() -> None:
        nonlocal last_restart_seq
        while not stop_event.is_set():
            # Check for supervised MCP restart request
            sig = read_restart_signal(ctrl.root_dir)
            if sig and int(sig.get("seq", 0)) > last_restart_seq:
                last_restart_seq = int(sig.get("seq", 0))
                cfg_now = load_self_dev_config(ctrl.root_dir)
                if cfg_now.get("allow_mcp_restart"):
                    reason = sig.get("reason") or "MCP request"
                    cp_hash = sig.get("checkpoint_hash") or ""
                    extra = f" (git checkpoint {cp_hash})" if cp_hash else ""
                    log_q.put(f"[mcp] Supervised restart #{last_restart_seq}: {reason}{extra}")
                    ctrl.restart_server()
                else:
                    log_q.put(f"[mcp] Ignored restart request #{last_restart_seq} (Allow MCP Restart is OFF)")

            # Process Web Harness supervisor commands (atomic claim via rename prevents read+unlink race)
            cmd_path = ctrl.root_dir / "data" / "supervisor_cmd.json"
            if cmd_path.is_file():
                claimed_path = cmd_path.with_suffix(".processing")
                try:
                    os.replace(cmd_path, claimed_path)
                    raw_cmd = json.loads(claimed_path.read_text(encoding="utf-8"))
                    claimed_path.unlink(missing_ok=True)
                    act_name = str(raw_cmd.get("action") or "").strip().lower()
                    if act_name == "start_server":
                        ctrl.start_server()
                    elif act_name == "restart_server":
                        ctrl.restart_server()
                    elif act_name == "stop_server":
                        ctrl.stop_server()
                    elif act_name == "start_ngrok":
                        ctrl.start_ngrok()
                    elif act_name == "restart_ngrok":
                        ctrl.restart_ngrok()
                    elif act_name == "stop_ngrok":
                        ctrl.stop_ngrok()
                    elif act_name == "restart_all":
                        ctrl.restart_all()
                    elif act_name == "shutdown_all":
                        root.after(0, lambda: shutdown_app(force=True))
                        return
                    elif act_name == "relaunch_workspace":
                        new_mode = str(raw_cmd.get("mode") or get_ui_window_mode(ctrl.root_dir)).strip().lower()
                        if new_mode in _UI_WINDOW_MODES:
                            set_ui_window_mode(ctrl.root_dir, new_mode)
                        else:
                            new_mode = get_ui_window_mode(ctrl.root_dir)
                        log_q.put(f"[ui] Switching Main Workspace to: {_UI_WINDOW_MODES[new_mode]}")
                        old_p = main_app_proc.get("proc")
                        main_app_proc["proc"] = None
                        if old_p is not None and old_p.poll() is None:
                            try:
                                if platform.system().lower() == "windows":
                                    subprocess.run(
                                        ["taskkill", "/F", "/T", "/PID", str(old_p.pid)],
                                        stdout=subprocess.DEVNULL,
                                        stderr=subprocess.DEVNULL,
                                        timeout=5,
                                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                                    )
                                else:
                                    old_p.terminate()
                            except Exception:
                                pass
                        def _launch_new_ui(m: str = new_mode) -> None:
                            new_p = open_app_popup(f"{ctrl.base_url}/", width=1360, height=860, mode=m)
                            main_app_proc["proc"] = new_p
                            if new_p is not None and m in ("webview2", "app_isolated"):
                                def _watch_new(p: subprocess.Popen = new_p) -> None:
                                    p.wait()
                                    if main_app_proc.get("proc") is p:
                                        root.after(0, shutdown_app)
                                threading.Thread(target=_watch_new, daemon=True).start()
                            else:
                                log_q.put("[ui] Opened in shared browser / tab mode (Console stays hidden; click Console in workspace to show).")
                        root.after(250, _launch_new_ui)
                    elif act_name == "open_workspace":
                        def _open_ws() -> None:
                            ui_mode = get_ui_window_mode(ctrl.root_dir)
                            old_p = main_app_proc.get("proc")
                            if old_p is not None and old_p.poll() is None:
                                try:
                                    old_p.terminate()
                                except Exception:
                                    pass
                            import tempfile
                            prof = Path(tempfile.gettempdir()) / "chat_context_app_window_profile" if ui_mode == "app_isolated" else None
                            new_p = open_app_popup(f"{ctrl.base_url}/", width=1360, height=860, profile_dir=prof, mode=ui_mode)
                            if new_p is not None:
                                main_app_proc["proc"] = new_p
                        root.after(0, _open_ws)
                    elif act_name == "show_console":
                        def _show_front() -> None:
                            root.deiconify()
                            root.state("normal")
                            if platform.system().lower() == "windows":
                                root.after(80, _bind_tk_aumid)
                            try:
                                root.attributes("-topmost", True)
                            except Exception:
                                pass
                            root.lift()
                            root.focus_force()
                            root.after(150, lambda: _clear_topmost())
                        def _clear_topmost() -> None:
                            try:
                                root.attributes("-topmost", False)
                            except Exception:
                                pass
                        root.after(0, _show_front)
                except Exception as e:
                    log_q.put(f"[supervisor] Command error: {e}")

            info = ctrl.server_state()
            info["ngrok_url"] = detect_live_ngrok_url()

            now_ts = time.time()
            if (now_ts - dev_runner_state["last_probe"]) >= 3.0:
                dev_runner_state["last_probe"] = now_ts
                _, dr_port = _resolve_dev_runner_info(ctrl.root_dir)
                dev_runner_state["port"] = dr_port
                dev_runner_state["alive"] = _is_tcp_port_open(dr_port)
            info["dev_runner_port"] = dev_runner_state.get("port")
            info["dev_runner_alive"] = bool(dev_runner_state.get("alive"))

            # When attached to an external (already-running) server, tail data/server_console.log
            log_file = ctrl.root_dir / "data" / "server_console.log"
            if info["state"] == "external" and log_file.is_file():
                try:
                    fsize = log_file.stat().st_size
                    off = state_cache.get("ext_log_offset")
                    if off is None:
                        start_pos = max(0, fsize - 16000)
                        with open(log_file, "r", encoding="utf-8", errors="replace") as lf:
                            lf.seek(start_pos)
                            chunk = lf.read()
                            state_cache["ext_log_offset"] = lf.tell()
                        lines = chunk.splitlines()[-120:]
                        if lines:
                            log_q.put("[console] Attached to running server log (last session):")
                            for ln in lines:
                                log_q.put(f"[server] {ln}")
                    elif fsize > off:
                        with open(log_file, "r", encoding="utf-8", errors="replace") as lf:
                            lf.seek(off)
                            chunk = lf.read()
                            state_cache["ext_log_offset"] = lf.tell()
                        for ln in chunk.splitlines():
                            if ln.strip():
                                log_q.put(f"[server] {ln}")
                    elif fsize < off:
                        state_cache["ext_log_offset"] = fsize
                except Exception:
                    pass
            elif info["state"] == "running":
                state_cache["ext_log_offset"] = None

            status_q.put(info)
            stop_event.wait(2.0)

    threading.Thread(target=status_worker, daemon=True).start()

    def ui_tick() -> None:
        # Drain logs in a single widget update and cap Tk Text widget line count to prevent unbounded RAM growth
        new_shown_lines: list[str] = []
        drained = 0
        api_tok_tick: str | None = None
        show_key_tick = bool(show_api_key_var.get())
        while drained < 80:
            try:
                line = log_q.get_nowait()
            except queue.Empty:
                break
            if api_tok_tick is None:
                api_tok_tick = _get_api_token()
            if line and not re.match(r"^(?:\[server\]\s+)?\[\d{2}:\d{2}:\d{2}\]", line):
                line = f"[{time.strftime('%H:%M:%S')}] {line}"
            raw_log_lines.append(line)
            if len(raw_log_lines) > max_log_lines:
                del raw_log_lines[:-max_log_lines]
            snapshot_state["dirty"] = True
            new_shown_lines.append(
                mask_log_secrets(line, api_token=api_tok_tick, show_api_key=show_key_tick)
            )
            drained += 1

        if new_shown_lines:
            log_txt.configure(state="normal")
            log_txt.insert("end", "\n".join(new_shown_lines) + "\n")
            try:
                total_lines = int(str(log_txt.index("end-1c")).split(".")[0])
                if total_lines > max_log_lines:
                    excess = total_lines - max_log_lines
                    log_txt.delete("1.0", f"{excess + 1}.0")
            except Exception:
                pass
            log_txt.see("end")
            log_txt.configure(state="disabled")

        if snapshot_state["dirty"] and (time.time() - snapshot_state["last_flush"]) >= 2.0:
            snapshot_state["dirty"] = False
            snapshot_state["last_flush"] = time.time()
            _write_masked_console_snapshot(
                ctrl.root_dir,
                raw_log_lines,
                api_token=api_tok_tick if api_tok_tick is not None else _get_api_token(),
            )

        # Drain latest status snapshot
        latest_info = None
        while True:
            try:
                latest_info = status_q.get_nowait()
            except queue.Empty:
                break

        if latest_info is not None:
            st = latest_info["state"]
            pid = latest_info["pid"]
            if st == "running":
                srv_dot.configure(fg=GREEN)
                srv_status_lbl.configure(text=f"RUNNING (PID {pid})", fg=GREEN)
            elif st == "external":
                srv_dot.configure(fg=CYAN)
                srv_status_lbl.configure(text=f"RUNNING (External PID {pid or '?'})", fg=CYAN)
            elif st == "starting":
                srv_dot.configure(fg=AMBER)
                srv_status_lbl.configure(text="STARTING...", fg=AMBER)
            else:
                srv_dot.configure(fg=RED)
                srv_status_lbl.configure(text="STOPPED", fg=RED)

            ng = latest_info.get("ngrok_url") or ""
            st_json = latest_info.get("status")
            if st_json:
                counts = st_json.get("counts") or {}
                idx_files = int(counts.get("indexed_files", 0) or 0)
                if idx_files > 0:
                    counts_lbl.configure(text=f"{counts.get('chats', 0)} chats · {counts.get('canvases', 0)} canvases · {idx_files} files")
                else:
                    counts_lbl.configure(text=f"{counts.get('chats', 0)} chats · {counts.get('canvases', 0)} canvases")
                st_disk = st_json.get("storage") or {}
                if st_disk:
                    disk_lbl.configure(text=f"Disk: {st_disk.get('total_human', '0 B')} ({st_disk.get('media_files', 0)} imgs)")
                pub = st_json.get("public_base_url") or ng or ctrl.base_url
                state_cache["mcp_url"] = pub.rstrip("/") + "/mcp"
                if st_json.get("tunnel_detected") or ng:
                    shown = (ng or pub).replace("https://", "").replace("http://", "")
                    tunnel_lbl.configure(text=f"Tunnel: {shown}", fg=GREEN)
                else:
                    tunnel_lbl.configure(text=f"Tunnel: Offline (local :{port})", fg=MUTED)
                row2_flow["refresh"]()

                _sync_pin_ext_btn(st_json.get("unpinned_extension_ids") or [])

                recent = st_json.get("recent_canvases") or []
                if [c.get("id") for c in recent] != [c.get("id") for c in state_cache.get("canvases", [])]:
                    state_cache["canvases"] = recent

                try:
                    _snapshot_open_window_bounds_win32(ctrl.root_dir)
                except Exception:
                    pass

                evt = st_json.get("active_event")
                if _check_canvas_activity_event(evt, state_cache):
                    cid = evt.get("canvas_id", "")
                    title = evt.get("title", cid)
                    action = evt.get("action", "updated")
                    log_q.put(f"[mcp] Canvas {action}: {title} ({cid})")
                    state_cache["selected_canvas_id"] = cid
                    state_cache["canvases"] = recent
                    open_viewers = set(st_json.get("open_viewers") or [])
                    auto_pop = bool(load_self_dev_config(ctrl.root_dir).get("auto_popup_on_edit", False))
                    if auto_pop and cid:
                        focused = False
                        # Always try focusing an existing Canvas Harness window first —
                        # do not rely solely on open_viewers heartbeat, which can be stale.
                        try:
                            focus_canvas_window_win32 = _get_fresh_app_harness().focus_canvas_window_win32
                            popup_pids = state_cache.get("popup_pids") or {}
                            known_pid = popup_pids.get(cid)
                            ui_mode = get_ui_window_mode(ctrl.root_dir)
                            use_pids = None if ui_mode == "app_shared" else ([known_pid] if known_pid else None)
                            focused = focus_canvas_window_win32(
                                title_hint=title,
                                canvas_id=cid,
                                pids=use_pids,
                                bypass_throttle=True,
                            )
                            if focused:
                                log_q.put(f"[mcp] Focused existing canvas window for {cid}.")
                            elif cid in open_viewers:
                                log_q.put(f"[popup] No matching window focused for {cid}; falling back to auto-open.")
                        except Exception as focus_err:
                            log_q.put(f"[popup] Focus failed for {cid}: {focus_err}")
                        if not focused:
                            try:
                                p_pop = open_app_popup(f"{ctrl.base_url}/app/{cid}", title=title)
                                if p_pop is not None:
                                    spawned_popups[:] = [p for p in spawned_popups if p.poll() is None]
                                    spawned_popups.append(p_pop)
                                    state_cache.setdefault("popup_pids", {})[cid] = p_pop.pid
                                log_q.put(f"[popup] Auto-opened canvas window: {title} ({cid})")
                                # In Shared Browser mode, Chromium often spawns the new --app window
                                # behind the active window due to Windows foreground lock; force-focus once.
                                def _bring_new_popup_front(_t: str = title, _c: str = cid) -> None:
                                    try:
                                        focus_canvas_window_win32 = _get_fresh_app_harness().focus_canvas_window_win32
                                        for _delay in (0.7, 1.0):
                                            time.sleep(_delay)
                                            if focus_canvas_window_win32(title_hint=_t, canvas_id=_c, bypass_throttle=True):
                                                break
                                    except Exception:
                                        pass
                                threading.Thread(target=_bring_new_popup_front, name="cc-focus-popup", daemon=True).start()
                            except Exception as pop_err:
                                log_q.put(f"[popup] Failed to auto-open {cid}: {pop_err}")
            else:
                if st in ("running", "external", "starting"):
                    # Keep last good counts/disk on transient status timeout while PID is still live
                    if counts_lbl.cget("text") in ("—", "Server offline"):
                        counts_lbl.configure(text="Status pending...")
                else:
                    counts_lbl.configure(text="Server offline")
                    disk_lbl.configure(text="Disk: —")
                if ng:
                    tunnel_lbl.configure(text=f"Tunnel: {ng.replace('https://', '')}", fg=AMBER)
                    state_cache["mcp_url"] = ng.rstrip("/") + "/mcp"
                else:
                    tunnel_lbl.configure(text=f"Tunnel: Offline (local :{port})", fg=MUTED)
                    state_cache["mcp_url"] = f"{ctrl.base_url}/mcp"

        dr_port = latest_info.get("dev_runner_port") if latest_info is not None else dev_runner_state.get("port")
        if dr_port is not None:
            alive = bool(latest_info.get("dev_runner_alive")) if latest_info is not None else bool(dev_runner_state.get("alive"))
            if alive:
                dr_dot.configure(fg=GREEN)
                dr_lbl.configure(text=f"Dev Runner (:{dr_port}): RUNNING", fg=GREEN)
            else:
                dr_dot.configure(fg=MUTED)
                dr_lbl.configure(text=f"Dev Runner (:{dr_port}): STOPPED", fg=MUTED)

        root.after(200, ui_tick)

    main_app_proc: dict[str, subprocess.Popen | None] = {"proc": None}
    spawned_popups: list[subprocess.Popen] = []
    tray_state: dict[str, Any] = {"icon": None}

    def _restore_console() -> None:
        def _bring() -> None:
            root.deiconify()
            root.state("normal")
            if platform.system().lower() == "windows":
                root.after(80, _bind_tk_aumid)
            try:
                root.attributes("-topmost", True)
            except Exception:
                pass
            root.lift()
            root.focus_force()
            root.after(150, lambda: _drop_topmost())
        def _drop_topmost() -> None:
            try:
                root.attributes("-topmost", False)
            except Exception:
                pass
        root.after(0, _bring)

    def _open_main_workspace_from_tray() -> None:
        def _launch() -> None:
            ui_mode = get_ui_window_mode(ctrl.root_dir)
            import tempfile
            prof = Path(tempfile.gettempdir()) / "chat_context_app_window_profile" if ui_mode == "app_isolated" else None
            new_p = open_app_popup(f"{ctrl.base_url}/", width=1360, height=860, profile_dir=prof, mode=ui_mode)
            if new_p is not None:
                main_app_proc["proc"] = new_p
        root.after(0, _launch)

    def _start_win32_tray_fallback() -> Any | None:
        """Zero-dependency native Windows system tray icon via Shell_NotifyIconW."""
        if platform.system().lower() != "windows":
            return None
        try:
            import ctypes
            from ctypes import wintypes

            user32 = ctypes.windll.user32
            shell32 = ctypes.windll.shell32
            kernel32 = ctypes.windll.kernel32

            LRESULT = ctypes.c_ssize_t
            WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

            user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
            user32.DefWindowProcW.restype = LRESULT
            user32.CreateWindowExW.argtypes = [
                wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
            ]
            user32.CreateWindowExW.restype = wintypes.HWND
            user32.LoadImageW.argtypes = [
                wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT,
                ctypes.c_int, ctypes.c_int, wintypes.UINT,
            ]
            user32.LoadImageW.restype = wintypes.HANDLE

            class WNDCLASSW(ctypes.Structure):
                _fields_ = [
                    ("style", wintypes.UINT),
                    ("lpfnWndProc", WNDPROC),
                    ("cbClsExtra", ctypes.c_int),
                    ("cbWndExtra", ctypes.c_int),
                    ("hInstance", wintypes.HINSTANCE),
                    ("hIcon", wintypes.HICON),
                    ("hCursor", wintypes.HANDLE),
                    ("hbrBackground", wintypes.HBRUSH),
                    ("lpszMenuName", wintypes.LPCWSTR),
                    ("lpszClassName", wintypes.LPCWSTR),
                ]

            class NOTIFYICONDATAW(ctypes.Structure):
                _fields_ = [
                    ("cbSize", wintypes.DWORD),
                    ("hWnd", wintypes.HWND),
                    ("uID", wintypes.UINT),
                    ("uFlags", wintypes.UINT),
                    ("uCallbackMessage", wintypes.UINT),
                    ("hIcon", wintypes.HICON),
                    ("szTip", ctypes.c_wchar * 128),
                ]

            WM_TRAY = 0x0414
            WM_CLOSE = 0x0010
            WM_DESTROY = 0x0002
            WM_NULL = 0x0000
            WM_LBUTTONUP = 0x0202
            WM_LBUTTONDBLCLK = 0x0203
            WM_RBUTTONUP = 0x0205
            NIM_ADD = 0x00000000
            NIM_DELETE = 0x00000002
            NIF_MESSAGE = 0x00000001
            NIF_ICON = 0x00000002
            NIF_TIP = 0x00000004
            MF_STRING = 0x00000000
            MF_SEPARATOR = 0x00000800
            TPM_LEFTALIGN = 0x0000
            TPM_BOTTOMALIGN = 0x0020
            TPM_RETURNCMD = 0x0100
            TPM_RIGHTBUTTON = 0x0002

            state: dict[str, Any] = {"hwnd": None, "nid": None}

            def _show_menu(hwnd: int) -> None:
                hmenu = user32.CreatePopupMenu()
                if not hmenu:
                    return
                try:
                    user32.AppendMenuW(hmenu, MF_STRING, 1001, "Open Main Workspace")
                    user32.AppendMenuW(hmenu, MF_STRING, 1002, "Open Console")
                    user32.AppendMenuW(hmenu, MF_SEPARATOR, 0, None)
                    user32.AppendMenuW(hmenu, MF_STRING, 1003, "Quit")
                    pt = wintypes.POINT()
                    user32.GetCursorPos(ctypes.byref(pt))
                    user32.SetForegroundWindow(hwnd)
                    cmd = user32.TrackPopupMenu(
                        hmenu,
                        TPM_LEFTALIGN | TPM_BOTTOMALIGN | TPM_RETURNCMD | TPM_RIGHTBUTTON,
                        pt.x, pt.y, 0, hwnd, None,
                    )
                    user32.PostMessageW(hwnd, WM_NULL, 0, 0)
                    if cmd == 1001:
                        _open_main_workspace_from_tray()
                    elif cmd == 1002:
                        _restore_console()
                    elif cmd == 1003:
                        root.after(0, lambda: shutdown_app(force=True))
                finally:
                    user32.DestroyMenu(hmenu)

            @WNDPROC
            def _wnd_proc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
                if msg == WM_TRAY:
                    ev = lparam & 0xFFFF
                    if ev in (WM_LBUTTONDBLCLK, WM_LBUTTONUP):
                        _open_main_workspace_from_tray()
                    elif ev == WM_RBUTTONUP:
                        _show_menu(hwnd)
                    return 0
                if msg == WM_CLOSE:
                    user32.DestroyWindow(hwnd)
                    return 0
                if msg == WM_DESTROY:
                    user32.PostQuitMessage(0)
                    return 0
                return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

            class _Win32TrayHandle:
                def stop(self) -> None:
                    try:
                        if state.get("nid") is not None:
                            shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(state["nid"]))
                            state["nid"] = None
                        if state.get("hwnd"):
                            user32.PostMessageW(state["hwnd"], WM_CLOSE, 0, 0)
                    except Exception:
                        pass

            def _thread_main() -> None:
                hinst = kernel32.GetModuleHandleW(None)
                cls_name = f"ChatContextTray_{os.getpid()}"
                wc = WNDCLASSW()
                wc.lpfnWndProc = _wnd_proc
                wc.hInstance = hinst
                wc.lpszClassName = cls_name
                user32.RegisterClassW(ctypes.byref(wc))
                hwnd = user32.CreateWindowExW(0, cls_name, "Chat Context Tray", 0, 0, 0, 0, 0, None, None, hinst, None)
                if not hwnd:
                    return
                state["hwnd"] = hwnd
                hicon = None
                ico_path = ctrl.root_dir / "ui" / "icon.ico"
                if ico_path.is_file():
                    hicon = user32.LoadImageW(None, str(ico_path), 1, 16, 16, 0x0010 | 0x0040)
                if not hicon:
                    hicon = user32.LoadIconW(None, 32512)
                nid = NOTIFYICONDATAW()
                nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
                nid.hWnd = hwnd
                nid.uID = 1
                nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
                nid.uCallbackMessage = WM_TRAY
                nid.hIcon = hicon
                nid.szTip = f"Chat Context v{app_ver}"[:127]
                state["nid"] = nid
                shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid))
                msg = wintypes.MSG()
                while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                    user32.TranslateMessage(ctypes.byref(msg))
                    user32.DispatchMessageW(ctypes.byref(msg))
                if state.get("nid") is not None:
                    shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(state["nid"]))
                    state["nid"] = None

            threading.Thread(target=_thread_main, daemon=True, name="chat-context-win32-tray").start()
            return _Win32TrayHandle()
        except Exception as exc:
            log_q.put(f"[tray] Win32 tray fallback failed: {exc}")
            return None

    def _ensure_tray_icon() -> bool:
        if tray_state["icon"] is not None:
            return True
        try:
            import pystray
            from PIL import Image, ImageDraw
            _icon_png = ctrl.root_dir / "ui" / "icon.png"
            if _icon_png.is_file():
                img = Image.open(_icon_png).convert("RGBA").resize((64, 64), Image.Resampling.LANCZOS)
            else:
                img = Image.new("RGBA", (64, 64), (11, 18, 32, 255))
                draw = ImageDraw.Draw(img)
                draw.rounded_rectangle([6, 6, 58, 58], radius=14, fill=(34, 211, 238, 255))
                draw.rounded_rectangle([18, 18, 46, 46], radius=6, fill=(11, 18, 32, 255))
            menu = pystray.Menu(
                pystray.MenuItem("Open Main Workspace", lambda _icon, _item: _open_main_workspace_from_tray(), default=True),
                pystray.MenuItem("Open Console", lambda _icon, _item: _restore_console()),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Quit", lambda _icon, _item: root.after(0, lambda: shutdown_app(force=True))),
            )
            icon = pystray.Icon("chat_context_console", img, f"Chat Context v{app_ver}", menu)
            tray_state["icon"] = icon
            threading.Thread(target=icon.run, daemon=True).start()
            return True
        except Exception:
            win_tray = _start_win32_tray_fallback()
            if win_tray is not None:
                tray_state["icon"] = win_tray
                return True
            tray_state["icon"] = None
            return False

    def shutdown_app(force: bool = False) -> None:
        stop_event.set()
        icon = tray_state.get("icon")
        if icon is not None:
            tray_state["icon"] = None
            try:
                icon.stop()
            except Exception:
                pass
        for pop in list(spawned_popups):
            try:
                if pop is not None and pop.poll() is None:
                    pop.terminate()
            except Exception:
                pass
        spawned_popups.clear()
        mp = main_app_proc.get("proc")
        if force and mp is not None and mp.poll() is None:
            try:
                mp.terminate()
            except Exception:
                pass
        _write_masked_console_snapshot(ctrl.root_dir, raw_log_lines, api_token=_get_api_token())
        ctrl.shutdown_all()
        try:
            root.destroy()
        except Exception:
            pass

    def _is_main_workspace_window_open() -> bool:
        mp = main_app_proc.get("proc")
        if mp is not None and mp.poll() is None:
            return True
        if platform.system().lower() == "windows":
            try:
                import ctypes
                from ctypes import wintypes
                u = ctypes.windll.user32
                EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
                found = False

                def _cb(hwnd: int, _lparam: int) -> bool:
                    nonlocal found
                    if not u.IsWindowVisible(hwnd):
                        return True
                    n = u.GetWindowTextLengthW(hwnd)
                    if n <= 0:
                        return True
                    buf = ctypes.create_unicode_buffer(n + 1)
                    u.GetWindowTextW(hwnd, buf, n + 1)
                    if buf.value.strip().lower() == "chat context":
                        cbuf = ctypes.create_unicode_buffer(64)
                        u.GetClassNameW(hwnd, cbuf, 64)
                        if "chrome_widgetwin" in cbuf.value.lower():
                            found = True
                            return False
                    return True

                u.EnumWindows(EnumWindowsProc(_cb), 0)
                return found
            except Exception:
                return False
        return False

    def on_close() -> None:
        _save_console_bounds()
        # When "Quit to background" is checked and Main Workspace is still open,
        # hide Console cleanly instead of killing the server; click Console in the
        # Main Workspace anytime to restore it. When unchecked, shut everything down.
        if quit_to_bg_var.get() and _is_main_workspace_window_open():
            root.withdraw()
            return
        shutdown_app(force=not quit_to_bg_var.get())

    root.protocol("WM_DELETE_WINDOW", on_close)

    log_q.put(f"Chat Context Console v{app_ver} ready.")
    log_q.put(f"Main Workspace: {ctrl.base_url}/ — click Console in Main Workspace anytime to focus this log window.")
    _ensure_tray_icon()

    def _boot_main_workspace() -> None:
        try:
            if autostart and not is_port_open(port):
                ctrl.start_server()
            # Wait up to 15s for the server port to come up before launching Main Workspace
            deadline = time.time() + 15.0
            while time.time() < deadline and not is_port_open(port):
                time.sleep(0.25)
            if is_port_open(port):
                ui_mode = get_ui_window_mode(ctrl.root_dir)
                log_q.put(f"[ui] Opening Main Workspace ({_UI_WINDOW_MODES[ui_mode]}): {ctrl.base_url}/")
                import tempfile
                prof = Path(tempfile.gettempdir()) / "chat_context_app_window_profile" if ui_mode == "app_isolated" else None
                proc = open_app_popup(f"{ctrl.base_url}/", width=1360, height=860, profile_dir=prof, mode=ui_mode)
                main_app_proc["proc"] = proc
                if proc is not None and ui_mode in ("webview2", "app_isolated"):
                    proc.wait()
                    # Only shut down if this process is still the active Main Workspace
                    # (not replaced by a live Switch Window Now relaunch).
                    if main_app_proc.get("proc") is proc:
                        root.after(0, shutdown_app)
                else:
                    # In shared-browser / tab mode, the launched process hands off to the browser
                    # and exits immediately — keep Console alive so the server stays running.
                    if proc is None:
                        log_q.put("[ui] Opened in browser (Console stays hidden; click Console in workspace to show).")
                    else:
                        log_q.put("[ui] Opened in shared browser app window (Console stays hidden; click Console in workspace to show).")
            else:
                log_q.put(f"[ui] Server did not open port {port} in time; showing Console.")
                root.after(0, _restore_console)
        except Exception as exc:
            log_q.put(f"[ui] Failed to boot Main Workspace: {exc}")
            root.after(0, _restore_console)

    if not show_console:
        run_bg(_boot_main_workspace)
    elif autostart and not is_port_open(port):
        run_bg(ctrl.start_server)

    root.after(150, ui_tick)
    try:
        root.mainloop()
    finally:
        try:
            if pid_path.is_file() and pid_path.read_text(encoding="utf-8").strip() == str(os.getpid()):
                pid_path.unlink(missing_ok=True)
        except Exception:
            pass
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Chat Context Native Desktop Control Panel")
    parser.add_argument("--port", type=int, default=int(os.environ.get("CHAT_CONTEXT_PORT", DEFAULT_PORT)))
    parser.add_argument("--autostart", action="store_true", default=True, help="Automatically start ctx.server if stopped (default: on)")
    parser.add_argument("--no-autostart", dest="autostart", action="store_false", help="Do not auto-start ctx.server on launch")
    parser.add_argument("--console", action="store_true", help="Keep the Console window in the foreground instead of launching Main Workspace first")
    parser.add_argument("--canvas", default="", help="Directly pop up a specific canvas_id")
    parser.add_argument("--web", action="store_true", help="Open web-based /control-panel popup instead of native GUI")
    parser.add_argument("--workspace", action="store_true", help="Launch a standalone native pywebview window for --url")
    parser.add_argument("--url", default="", help="Target URL for --workspace mode")
    parser.add_argument("--title", default="Chat Context", help="Window title for --workspace mode")
    parser.add_argument("--width", type=int, default=1220, help="Window width for --workspace mode")
    parser.add_argument("--height", type=int, default=820, help="Window height for --workspace mode")
    parser.add_argument("--x", type=int, default=None, help="Window X position for --workspace mode")
    parser.add_argument("--y", type=int, default=None, help="Window Y position for --workspace mode")
    parser.add_argument("--maximized", action="store_true", help="Open --workspace window maximized")
    args = parser.parse_args()

    if args.workspace and args.url:
        if has_pywebview():
            return run_pywebview_window(args.url, title=args.title, width=args.width, height=args.height, x=args.x, y=args.y, maximized=args.maximized)
        open_app_popup(args.url, width=args.width, height=args.height, title=args.title, prefer_pywebview=False)
        return 0
    if args.canvas:
        open_app_popup(f"http://127.0.0.1:{args.port}/app/{args.canvas}")
        return 0
    if args.web:
        open_app_popup(f"http://127.0.0.1:{args.port}/control-panel")
        return 0
    return run_native_gui(port=args.port, autostart=args.autostart, show_console=args.console)


if __name__ == "__main__":
    raise SystemExit(main())
