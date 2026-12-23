"""Chrome Native Messaging stdio host for Chat Context v2.4.0+ auto-wake."""
from __future__ import annotations

import argparse
import json
import os
import socket
import struct
import subprocess
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8767
WAKE_TIMEOUT_SECONDS = 15.0
TRAY_BOOT_LOG = PROJECT_ROOT / "data" / "tray_boot.log"
HOST_NAME = "com.chatcontext.host"


def _configure_binary_stdio() -> None:
    if sys.platform == "win32":
        import msvcrt
        for stream in (sys.stdin, sys.stdout):
            try:
                msvcrt.setmode(stream.fileno(), os.O_BINARY)
            except (AttributeError, OSError, ValueError):
                pass


def _read_msg() -> tuple[str, dict | str | None]:
    """Read a length-prefixed Native Messaging JSON frame.

    Returns:
        ("eof", None) on clean EOF,
        ("ok", dict) on valid JSON object,
        ("error", reason) on malformed length/UTF-8/JSON.
    """
    raw_len = sys.stdin.buffer.read(4)
    if not raw_len:
        return ("eof", None)
    if len(raw_len) < 4:
        return ("error", "Truncated message length header")
    msg_len = struct.unpack("<I", raw_len)[0]
    if msg_len == 0 or msg_len > 1024 * 1024:
        return ("error", f"Invalid message length: {msg_len}")
    data = sys.stdin.buffer.read(msg_len)
    if len(data) < msg_len:
        return ("error", "Truncated message payload")
    try:
        parsed = json.loads(data.decode("utf-8"))
    except UnicodeDecodeError:
        return ("error", "Invalid UTF-8 in message payload")
    except json.JSONDecodeError as exc:
        return ("error", f"Malformed JSON: {exc.msg}")
    if not isinstance(parsed, dict):
        return ("error", "Message payload must be a JSON object")
    return ("ok", parsed)


def _write_msg(obj: dict) -> None:
    encoded = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    sys.stdout.buffer.write(struct.pack("<I", len(encoded)))
    sys.stdout.buffer.write(encoded)
    sys.stdout.buffer.flush()


def _port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.3)
        return s.connect_ex((DEFAULT_HOST, port)) == 0


def _resolve_python() -> str:
    if sys.platform == "win32":
        candidates = [
            PROJECT_ROOT / ".venv" / "Scripts" / "pythonw.exe",
            PROJECT_ROOT / ".venv" / "Scripts" / "python.exe",
        ]
    else:
        candidates = [
            PROJECT_ROOT / ".venv" / "bin" / "python",
            PROJECT_ROOT / ".venv" / "bin" / "python3",
        ]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return sys.executable


def _wake_server(port: int = DEFAULT_PORT, timeout: float = WAKE_TIMEOUT_SECONDS) -> bool:
    if _port_open(port):
        return True
    exe = _resolve_python()
    env = os.environ.copy()
    env["PYTHONPATH"] = str(PROJECT_ROOT)
    env["PYTHONUTF8"] = "1"

    TRAY_BOOT_LOG.parent.mkdir(parents=True, exist_ok=True)
    log_fh = None
    try:
        log_fh = open(TRAY_BOOT_LOG, "a", encoding="utf-8", errors="replace")
        kwargs: dict = {
            "cwd": str(PROJECT_ROOT),
            "env": env,
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": log_fh,
            "close_fds": True,
        }
        if sys.platform == "win32":
            no_win = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            new_grp = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
            kwargs["creationflags"] = no_win | new_grp
        else:
            kwargs["start_new_session"] = True
        subprocess.Popen([exe, "-B", "-m", "ctx.tray", "--port", str(port)], **kwargs)
    except OSError:
        return False
    finally:
        if log_fh is not None:
            try:
                log_fh.close()
            except OSError:
                pass

    deadline = time.monotonic() + max(0.5, float(timeout))
    while time.monotonic() < deadline:
        if _port_open(port):
            return True
        time.sleep(0.25)
    return _port_open(port)


def install_native_host(extension_id: str | None = None) -> dict:
    """Generate the Native Messaging wrapper script and Chrome manifest in data/."""
    data_dir = PROJECT_ROOT / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    exe = _resolve_python()

    if sys.platform == "win32":
        wrapper_path = data_dir / "native_host.bat"
        wrapper_path.write_text(
            f'@echo off\r\n"{exe}" -B -m ctx.native_host %*\r\n',
            encoding="utf-8",
        )
    else:
        wrapper_path = data_dir / "native_host.sh"
        wrapper_path.write_text(
            f'#!/usr/bin/env bash\nexec "{exe}" -B -m ctx.native_host "$@"\n',
            encoding="utf-8",
        )
        try:
            wrapper_path.chmod(0o755)
        except OSError:
            pass

    ext_id = (extension_id or os.environ.get("CHAT_CONTEXT_EXTENSION_ID") or "").strip().lower()
    if not ext_id or len(ext_id) != 32 or not all("a" <= ch <= "p" for ch in ext_id):
        return {
            "ok": False,
            "error": (
                "Valid 32-character Chrome extension_id (a-p) is required; "
                "Chrome Native Messaging rejects wildcard allowed_origins."
            ),
        }
    allowed_origins = [f"chrome-extension://{ext_id}/"]
    manifest_path = data_dir / f"{HOST_NAME}.json"
    manifest = {
        "name": HOST_NAME,
        "description": "Chat Context auto-wake native messaging host",
        "path": str(wrapper_path),
        "type": "stdio",
        "allowed_origins": allowed_origins,
    }
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return {"ok": True, "manifest": str(manifest_path), "wrapper": str(wrapper_path)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--install", action="store_true")
    parser.add_argument("--extension-id", default=None)
    args, _unknown = parser.parse_known_args(argv)

    if args.install:
        res = install_native_host(extension_id=args.extension_id)
        print(json.dumps(res), flush=True)
        return 0

    _configure_binary_stdio()
    status, payload = _read_msg()
    if status == "eof":
        return 0
    if status == "error":
        _write_msg({"ok": False, "error": str(payload)})
        return 0

    assert isinstance(payload, dict)
    action = payload.get("action", "wake")
    if action in ("wake", "get_port"):
        ok = _wake_server(DEFAULT_PORT)
        _write_msg({"ok": ok, "port": DEFAULT_PORT})
    else:
        _write_msg({"ok": False, "error": f"Unknown action: {action}"})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
