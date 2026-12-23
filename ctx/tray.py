"""Native system tray supervisor for Chat Context (P5)."""
from __future__ import annotations

import argparse, json, os, queue, re, secrets, shutil, signal, socket, subprocess, sys, threading, time, urllib.request, webbrowser
from pathlib import Path
from typing import Any

from ctx.setup_mcp import setup_all_mcp_clients

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8767
MAX_SERVER_RESTARTS = 3
HEALTH_POLL_SECONDS = 60.0
TOKEN_FILE = REPO_ROOT / "data" / "api_token.txt"
TUNNEL_URL_RE = re.compile(r"https://[a-zA-Z0-9.-]+\.(?:trycloudflare\.com|ts\.net|ngrok(?:-free)?\.(?:app|io|dev))")
WORKSPACE_SLUG_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_HEALTH_DOT_COLORS: dict[str, tuple[int, int, int, int]] = {
    "ok": (34, 197, 94, 255),      # #22c55e
    "warn": (245, 158, 11, 255),   # #f59e0b
    "warning": (245, 158, 11, 255),
    "error": (239, 68, 68, 255),   # #ef4444
}


def get_app_version() -> str:
    """Read version from repo-root VERSION file, falling back to '2.10.0'."""
    try:
        text = (REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip()
        if text:
            return text
    except OSError:
        pass
    return "0.0.0"


APP_VERSION = get_app_version()


def get_or_create_mcp_token() -> str:
    env_token = os.environ.get("CHAT_CONTEXT_TOKEN", "").strip()
    if env_token:
        return env_token
    if TOKEN_FILE.is_file():
        token = TOKEN_FILE.read_text(encoding="utf-8").strip()
        if token:
            return token
    TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    token = secrets.token_urlsafe(24)
    TOKEN_FILE.write_text(token + "\n", encoding="utf-8")
    os.environ["CHAT_CONTEXT_TOKEN"] = token
    return token


def is_port_in_use(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.4)
        return sock.connect_ex((host, port)) == 0


def copy_to_clipboard(text: str) -> bool:
    try:
        if sys.platform == "win32":
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            subprocess.run(["clip.exe"], input=text.encode("utf-16-le"), check=True, creationflags=flags)
            return True
        if sys.platform == "darwin":
            subprocess.run(["pbcopy"], input=text.encode("utf-8"), check=True)
            return True
        for cmd in (["xclip", "-selection", "clipboard"], ["xsel", "--clipboard", "--input"]):
            if shutil.which(cmd[0]):
                subprocess.run(cmd, input=text.encode("utf-8"), check=True)
                return True
    except Exception:
        pass
    return False


def check_doctor_health() -> dict[str, Any]:
    """Run a lightweight, non-blocking EnvironmentDoctor check."""
    try:
        from ctx.env_doctor import EnvironmentDoctor
        db_path = REPO_ROOT / "data" / "chats.sqlite"
        ws = os.environ.get("CHAT_CONTEXT_WORKSPACE", "").strip()
        if ws and ws != "default":
            try:
                from ctx.workspace_router import WorkspaceRouter
                candidate = REPO_ROOT / "workspaces" / WorkspaceRouter.slugify(ws) / "chats.sqlite"
                if candidate.is_file():
                    db_path = candidate
            except Exception:
                pass
        issues = EnvironmentDoctor(db_path, REPO_ROOT).diagnose().get("issues", [])
        errors = sum(1 for i in issues if i.get("severity") == "error")
        warnings = sum(1 for i in issues if i.get("severity") in ("warning", "warn"))
        if errors:
            status = "error"
            summary = f"{errors} error(s), {warnings} warning(s)" if warnings else f"{errors} error(s)"
        elif warnings:
            status, summary = "warn", f"{warnings} warning(s)"
        else:
            status, summary = "ok", "All checks passed"
        return {"status": status, "summary": summary, "warnings": warnings, "errors": errors}
    except Exception as exc:
        return {"status": "warn", "summary": f"Doctor unavailable: {exc}", "warnings": 1, "errors": 0}


def list_available_workspaces() -> list[str]:
    """Return deduplicated workspace slugs with 'default' always first."""
    slugs: list[str] = ["default"]
    seen: set[str] = {"default"}

    def _add(slug: str) -> None:
        clean = str(slug).strip()
        if clean and clean not in seen and WORKSPACE_SLUG_RE.fullmatch(clean):
            seen.add(clean)
            slugs.append(clean)

    try:
        from ctx.workspace_router import WorkspaceRouter
        for entry in WorkspaceRouter(REPO_ROOT, REPO_ROOT / "data" / "chats.sqlite").list_workspaces():
            if isinstance(entry, dict) and entry.get("workspace"):
                _add(str(entry["workspace"]))
    except Exception:
        ws_dir = REPO_ROOT / "workspaces"
        if ws_dir.is_dir():
            for child in sorted(ws_dir.iterdir(), key=lambda p: p.name):
                if child.is_dir():
                    _add(child.name)
    return slugs


class TunnelManager:
    """Manage a local HTTPS tunnel (cloudflared > tailscale > ngrok)."""

    def __init__(self, host: str, port: int) -> None:
        self.host = host
        self.port = port
        self.process: subprocess.Popen[str] | None = None
        self.provider: str | None = None
        self.public_url: str | None = None
        self._lock = threading.Lock()
        self._stdout_queue: queue.Queue[str] = queue.Queue()
        self._reader_thread: threading.Thread | None = None

    @property
    def active(self) -> bool:
        with self._lock:
            return self.process is not None and self.process.poll() is None

    @staticmethod
    def _build_mcp_url(public_url: str, compact: bool = True) -> str:
        token = get_or_create_mcp_token()
        return f"{public_url}/mcp?mode=compact&token={token}" if compact else f"{public_url}/mcp?token={token}"

    def _drain_stdout(self, proc: subprocess.Popen[str], q: queue.Queue[str], active_event: threading.Event | None = None) -> None:
        """Continuously drain stdout so pipe buffers never deadlock; enqueue only while discovering URL."""
        try:
            stdout = getattr(proc, "stdout", None)
            if stdout is None:
                return
            for line in iter(stdout.readline, ""):
                if active_event.is_set() if active_event is not None else getattr(self, "_queue_active", False):
                    q.put(line)
        except Exception:
            pass

    def start(self, timeout: float = 15.0, compact: bool = True) -> tuple[bool, str]:
        with self._lock:
            if self.process is not None and self.process.poll() is None and self.public_url:
                return True, self._build_mcp_url(self.public_url, compact=compact)
            cloudflared, tailscale, ngrok = shutil.which("cloudflared"), shutil.which("tailscale"), shutil.which("ngrok")
            if cloudflared:
                provider, cmd = "cloudflared", [cloudflared, "tunnel", "--no-autoupdate", "--url", f"http://{self.host}:{self.port}"]
            elif tailscale:
                provider, cmd = "tailscale", [tailscale, "funnel", str(self.port)]
            elif ngrok:
                provider, cmd = "ngrok", [ngrok, "http", str(self.port), "--log=stdout"]
            else:
                self.provider = None
                return False, "No tunnel binary found (cloudflared, tailscale, or ngrok)."
            self.provider = provider
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
            proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace", creationflags=flags,
            )
            self.process = proc
            q: queue.Queue[str] = queue.Queue()
            self._stdout_queue = q
            active_event = threading.Event()
            active_event.set()
            reader = threading.Thread(
                target=self._drain_stdout,
                args=(proc, q, active_event),
                name="chat-context-tunnel-stdout",
                daemon=True,
            )
            self._reader_thread = reader
            reader.start()

        deadline, found_url = time.monotonic() + timeout, None
        try:
            while time.monotonic() < deadline:
                if provider == "ngrok":
                    try:
                        with urllib.request.urlopen("http://127.0.0.1:4040/api/tunnels", timeout=0.5) as resp:
                            for t in json.loads(resp.read().decode("utf-8")).get("tunnels", []):
                                if t.get("public_url", "").startswith("https://"):
                                    found_url = t["public_url"]
                                    break
                    except Exception:
                        pass
                    if found_url:
                        break
                try:
                    line = q.get(timeout=0.15)
                    if line:
                        m = TUNNEL_URL_RE.search(line)
                        if m:
                            found_url = m.group(0)
                            break
                except queue.Empty:
                    if proc.poll() is not None and not reader.is_alive():
                        break
        finally:
            active_event.clear()
            while not q.empty():
                try:
                    q.get_nowait()
                except queue.Empty:
                    break

        if not found_url:
            self.stop()
            return False, f"Timed out waiting for {provider} URL."
        with self._lock:
            self.public_url = found_url.rstrip("/")
            url = self.public_url
        return True, self._build_mcp_url(url, compact=compact)

    def stop(self) -> None:
        with self._lock:
            proc, self.process, self.public_url = self.process, None, None
        if proc and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                proc.kill()


def _create_tray_image(tunnel_active: bool = False, health: str = "ok") -> Any:
    """Render a 64x64 tray icon from ui/icon.png with Doctor health dot and tunnel ring."""
    from PIL import Image, ImageDraw
    icon_png = REPO_ROOT / "ui" / "icon.png"
    if icon_png.is_file():
        try:
            img = Image.open(icon_png).convert("RGBA").resize((64, 64), Image.Resampling.LANCZOS)
        except Exception:
            img = Image.new("RGBA", (64, 64), (11, 18, 32, 255))
    else:
        img = Image.new("RGBA", (64, 64), (11, 18, 32, 255))
    draw = ImageDraw.Draw(img)
    if tunnel_active:
        draw.rounded_rectangle((2, 2, 62, 62), radius=14, outline=(168, 85, 247, 255), width=3)
    dot = _HEALTH_DOT_COLORS.get(str(health).lower(), _HEALTH_DOT_COLORS["ok"])
    draw.ellipse((45, 45, 59, 59), fill=dot, outline=(11, 18, 32, 255), width=2)
    return img


class ChatContextTray:
    """System tray & headless supervisor for the Chat Context server."""

    def __init__(self, host: str = DEFAULT_HOST, port: int = DEFAULT_PORT, workspace: str | None = None) -> None:
        self.host, self.port = host, port
        self.dashboard_url = f"http://{host}:{port}"
        self.command_center_url = f"http://{host}:{port}/api/command-center"
        raw_ws = (workspace if workspace is not None else os.environ.get("CHAT_CONTEXT_WORKSPACE") or "default").strip()
        self.active_workspace: str = raw_ws if WORKSPACE_SLUG_RE.fullmatch(raw_ws) else "default"
        if workspace is not None and WORKSPACE_SLUG_RE.fullmatch(raw_ws):
            os.environ["CHAT_CONTEXT_WORKSPACE"] = self.active_workspace
        self._health_lock = threading.Lock()
        self._icon_lock = threading.Lock()
        self.health_status: dict[str, Any] = {"status": "ok", "summary": "Checking...", "warnings": 0, "errors": 0}
        self.tunnel = TunnelManager(host, port)
        self._tunnel_op_lock = threading.Lock()
        self.uvicorn_server: Any = None
        self.icon: Any = None
        self._stop_event = threading.Event()
        self._server_thread: threading.Thread | None = None
        self._health_thread: threading.Thread | None = None

    def _tooltip(self) -> str:
        with self._health_lock:
            status = self.health_status.get("status", "ok")
            ws = self.active_workspace
        return f"Chat Context v{APP_VERSION} ({ws}) — {status}"

    def _doctor_label(self) -> str:
        with self._health_lock:
            status = str(self.health_status.get("status", "ok")).upper()
            summary = self.health_status.get("summary", "")
        return f"Doctor: {status} — {summary}"

    def refresh_health(self, *_args: Any) -> dict[str, Any]:
        result = check_doctor_health()
        with self._health_lock:
            self.health_status = result
        self._refresh_icon()
        return result

    def switch_workspace(self, slug: str) -> bool:
        if not isinstance(slug, str):
            return False
        clean = slug.strip()
        if clean != "default" and not WORKSPACE_SLUG_RE.fullmatch(clean):
            return False
        with self._health_lock:
            self.active_workspace = clean
            os.environ["CHAT_CONTEXT_WORKSPACE"] = clean
        self._refresh_icon()
        self._notify("Chat Context Workspace", f"Switched to workspace '{clean}'.")
        return True

    def _run_server_supervised(self) -> None:
        import uvicorn
        restarts = 0
        while not self._stop_event.is_set():
            cfg = uvicorn.Config("ctx.server:app", host=self.host, port=self.port, log_level="warning", access_log=False)
            server = uvicorn.Server(cfg)
            server.install_signal_handlers = lambda: None
            self.uvicorn_server = server
            started_at = time.monotonic()
            try:
                server.run()
            except Exception as exc:
                if self._stop_event.is_set():
                    break
                self._notify("Chat Context Server", f"Server error: {exc}")
            if self._stop_event.is_set() or server.should_exit:
                break
            if time.monotonic() - started_at > 60.0:
                restarts = 0
            restarts += 1
            if restarts > MAX_SERVER_RESTARTS:
                self._notify("Chat Context Server", "Server halted after max auto-restarts.")
                break
            self._notify("Chat Context Server", f"Restarting server ({restarts}/{MAX_SERVER_RESTARTS})...")
            if self._stop_event.wait(1.5):
                break

    def _health_poll_loop(self) -> None:
        while not self._stop_event.is_set():
            self.refresh_health()
            if self._stop_event.wait(HEALTH_POLL_SECONDS):
                break

    def start_server(self) -> None:
        if not is_port_in_use(self.host, self.port):
            get_or_create_mcp_token()
            if self._server_thread is None or not self._server_thread.is_alive():
                self._server_thread = threading.Thread(target=self._run_server_supervised, name="chat-context-uvicorn", daemon=True)
                self._server_thread.start()
        if self._health_thread is None or not self._health_thread.is_alive():
            self._health_thread = threading.Thread(target=self._health_poll_loop, name="chat-context-health", daemon=True)
            self._health_thread.start()

    def open_dashboard(self, *_args: Any) -> None:
        webbrowser.open(f"http://{self.host}:{self.port}")

    def open_command_center(self, *_args: Any) -> None:
        webbrowser.open(f"http://{self.host}:{self.port}/api/command-center")

    def _connect_all_ai_apps_worker(self) -> None:
        try:
            summary = setup_all_mcp_clients()
            self._notify("Chat Context MCP Setup", f"Updated {summary['updated']} app(s), {summary['unchanged']} already current.")
        except Exception as exc:
            self._notify("Chat Context MCP Setup", f"Setup error: {exc}")

    def connect_all_ai_apps(self, *_args: Any) -> None:
        threading.Thread(target=self._connect_all_ai_apps_worker, name="chat-context-mcp-setup", daemon=True).start()

    def _toggle_tunnel_worker(self) -> None:
        with self._tunnel_op_lock:
            if self.tunnel.active:
                self.tunnel.stop()
                self._refresh_icon()
                self._notify("Remote Web Tunnel", "Tunnel stopped.")
                return
            ok, result = self.tunnel.start(compact=True)
            if ok:
                copied = copy_to_clipboard(result)
                self._refresh_icon()
                self._notify("Remote Web Tunnel Active", f"{result}{' (copied)' if copied else ''}")
            else:
                self._notify("Remote Web Tunnel Error", result)

    def toggle_tunnel(self, *_args: Any) -> None:
        threading.Thread(target=self._toggle_tunnel_worker, name="chat-context-tunnel-toggle", daemon=True).start()

    def quit(self, *_args: Any) -> None:
        self._stop_event.set()
        self.tunnel.stop()
        if self.uvicorn_server is not None:
            self.uvicorn_server.should_exit = True
        if self.icon is not None:
            try:
                self.icon.stop()
            except Exception:
                pass

    def _refresh_icon(self) -> None:
        with self._icon_lock:
            if self.icon is not None:
                try:
                    with self._health_lock:
                        status = str(self.health_status.get("status", "ok"))
                    self.icon.icon = _create_tray_image(self.tunnel.active, status)
                    self.icon.title = self._tooltip()
                    self.icon.update_menu()
                except Exception:
                    pass

    def _notify(self, title: str, message: str) -> None:
        with self._icon_lock:
            if self.icon is not None:
                try:
                    self.icon.notify(message, title)
                    return
                except Exception:
                    pass
        print(f"[{title}] {message}", flush=True)

    def _build_workspace_items(self, item_cls: Any) -> list[Any]:
        return [
            item_cls(
                slug, (lambda s: (lambda *_a: self.switch_workspace(s)))(slug),
                checked=(lambda s: (lambda _i: self.active_workspace == s))(slug), radio=True,
            )
            for slug in list_available_workspaces()
        ]

    def run_tray(self) -> int:
        import pystray
        from pystray import MenuItem as Item
        menu = pystray.Menu(
            Item(f"Chat Context v{APP_VERSION} (:{self.port})", None, enabled=False),
            Item(lambda _i: self._doctor_label(), None, enabled=False),
            Item("Run Doctor Check", self.refresh_health),
            pystray.Menu.SEPARATOR,
            Item("Open Dashboard", self.open_dashboard, default=True),
            Item("Open Command Center", self.open_command_center),
            Item("Workspace", pystray.Menu(lambda: self._build_workspace_items(Item))),
            pystray.Menu.SEPARATOR,
            Item(lambda _i: f"Stop Tunnel ({self.tunnel.provider})" if self.tunnel.active else "Start Remote Web Tunnel", self.toggle_tunnel, checked=lambda _i: self.tunnel.active),
            Item("Connect All AI Apps", self.connect_all_ai_apps),
            pystray.Menu.SEPARATOR,
            Item("Quit", self.quit),
        )
        with self._health_lock:
            init_health = str(self.health_status.get("status", "ok"))
        self.icon = pystray.Icon("chat-context", _create_tray_image(False, init_health), self._tooltip(), menu)
        self.start_server()
        self.icon.run()
        return 0

    def run_console(self) -> int:
        self.start_server()
        print(f"Chat Context v{APP_VERSION} running at {self.dashboard_url} [workspace={self.active_workspace}] (console mode)", flush=True)
        try:
            signal.signal(signal.SIGINT, lambda *_: self.quit())
            signal.signal(signal.SIGTERM, lambda *_: self.quit())
        except ValueError:
            pass
        while not self._stop_event.is_set():
            self._stop_event.wait(0.5)
        return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m ctx.tray")
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--workspace", default=None)
    parser.add_argument("--console", action="store_true")
    args = parser.parse_args(argv)
    tray = ChatContextTray(host=args.host, port=args.port, workspace=args.workspace)
    if args.console:
        return tray.run_console()
    try:
        import PIL, pystray  # noqa: F401
        return tray.run_tray()
    except ImportError:
        return tray.run_console()


if __name__ == "__main__":
    raise SystemExit(main())
