"""Zero-friction MCP client configurator for Chat Context.

Safely backs up existing client configs (`.bak`) and atomically merges the
`"chat-context"` stdio server entry into Claude Desktop (standard + Windows MSIX),
Antigravity, Cursor, Windsurf, Claude Code, Gemini CLI, Cline, Roo Code, Kilo Code,
VS Code (Copilot MCP), and LM Studio.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
import shutil
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SERVER_KEY = "chat-context"
PROJECT_ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class ClientTarget:
    id: str
    name: str
    config_path: Path
    is_msix: bool = False


def resolve_python_executable(project_root: Path = PROJECT_ROOT) -> Path:
    """Return the absolute path to `.venv\\Scripts\\python.exe` (or POSIX/sys.executable fallback)."""
    if sys.platform == "win32":
        candidates = [
            project_root / ".venv" / "Scripts" / "python.exe",
            project_root / ".venv" / "Scripts" / "pythonw.exe",
            Path(sys.executable),
            Path(sys.executable).with_name("python.exe"),
        ]
    else:
        candidates = [
            project_root / ".venv" / "bin" / "python",
            project_root / ".venv" / "bin" / "python3",
            Path(sys.executable),
        ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    return Path(sys.executable).resolve()


def build_server_entry(
    project_root: Path = PROJECT_ROOT,
    *,
    target_id: str | None = None,
    python_exe: Path | None = None,
) -> dict[str, Any]:
    resolved_exe = python_exe if python_exe is not None else resolve_python_executable(project_root)
    entry: dict[str, Any] = {
        "command": str(resolved_exe),
        "args": ["-B", "-m", "ctx.mcp_server"],
        "env": {
            "PYTHONPATH": str(project_root.resolve()),
            "PYTHONUTF8": "1",
        },
    }
    if target_id == "vscode":
        entry["type"] = "stdio"
    return entry


def _top_servers_key(target: ClientTarget) -> str:
    return "servers" if target.id == "vscode" else "mcpServers"


def _discover_claude_desktop_targets() -> list[ClientTarget]:
    targets: list[ClientTarget] = []
    home = Path.home()
    if sys.platform == "win32":
        appdata = Path(os.environ.get("APPDATA") or (home / "AppData" / "Roaming"))
        targets.append(
            ClientTarget(
                id="claude-desktop",
                name="Claude Desktop",
                config_path=appdata / "Claude" / "claude_desktop_config.json",
            )
        )
        local_appdata = Path(os.environ.get("LOCALAPPDATA") or (home / "AppData" / "Local"))
        packages_dir = local_appdata / "Packages"
        if packages_dir.is_dir():
            for pkg in sorted(packages_dir.glob("Claude_*")):
                if pkg.is_dir():
                    targets.append(
                        ClientTarget(
                            id=f"claude-desktop-msix-{pkg.name}",
                            name=f"Claude Desktop (MSIX: {pkg.name})",
                            config_path=pkg / "LocalCache" / "Roaming" / "Claude" / "claude_desktop_config.json",
                            is_msix=True,
                        )
                    )
    elif sys.platform == "darwin":
        targets.append(
            ClientTarget(
                id="claude-desktop",
                name="Claude Desktop",
                config_path=home / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json",
            )
        )
    else:
        xdg_config = Path(os.environ.get("XDG_CONFIG_HOME") or (home / ".config"))
        targets.append(
            ClientTarget(
                id="claude-desktop",
                name="Claude Desktop",
                config_path=xdg_config / "Claude" / "claude_desktop_config.json",
            )
        )
    return targets


def _pick_vscode_user_dir() -> Path:
    home = Path.home()
    appdata = Path(os.environ.get("APPDATA") or (home / "AppData" / "Roaming"))
    xdg_config = Path(os.environ.get("XDG_CONFIG_HOME") or (home / ".config"))
    candidates = [
        appdata / "Code" / "User",
        home / "Library" / "Application Support" / "Code" / "User",
        xdg_config / "Code" / "User",
    ]
    for c in candidates:
        if c.is_dir():
            return c
    return candidates[0] if sys.platform == "win32" else (candidates[1] if sys.platform == "darwin" else candidates[2])


def get_client_targets() -> list[ClientTarget]:
    home = Path.home()
    vsc_user = _pick_vscode_user_dir()
    targets = _discover_claude_desktop_targets()
    targets.extend(
        [
            ClientTarget(id="antigravity", name="Antigravity", config_path=home / ".gemini" / "antigravity" / "mcp_config.json"),
            ClientTarget(id="cursor", name="Cursor", config_path=home / ".cursor" / "mcp.json"),
            ClientTarget(id="windsurf", name="Windsurf", config_path=home / ".codeium" / "windsurf" / "mcp_config.json"),
            ClientTarget(id="claude-code", name="Claude Code", config_path=home / ".claude.json"),
            ClientTarget(id="gemini-cli", name="Gemini CLI", config_path=home / ".gemini" / "settings.json"),
            ClientTarget(id="cline", name="Cline (VS Code)", config_path=vsc_user / "globalStorage" / "saoudrizwan.claude-dev" / "settings" / "cline_mcp_settings.json"),
            ClientTarget(id="roo-code", name="Roo Code (VS Code)", config_path=vsc_user / "globalStorage" / "rooveterinaryinc.roo-cline" / "settings" / "mcp_settings.json"),
            ClientTarget(id="kilo-code", name="Kilo Code (VS Code)", config_path=vsc_user / "globalStorage" / "kilocode.kilo-code" / "settings" / "mcp_settings.json"),
            ClientTarget(id="vscode", name="VS Code (Copilot MCP)", config_path=vsc_user / "mcp.json"),
            ClientTarget(id="lm-studio", name="LM Studio", config_path=home / ".lmstudio" / "mcp.json"),
        ]
    )
    return targets


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    fd_closed = False
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            fd_closed = True
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except Exception:
        if not fd_closed:
            try:
                os.close(fd)
            except OSError:
                pass
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def _backup_file(path: Path, *, force_timestamped: bool = False) -> Path | None:
    if not path.is_file():
        return None
    backup_path = path.with_name(f"{path.name}.bak")
    if force_timestamped:
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        ts_path = path.with_name(f"{path.name}.{ts}.bak")
        shutil.copy2(path, ts_path)
        return ts_path
    if not backup_path.exists():
        shutil.copy2(path, backup_path)
        return backup_path
    return None


def _load_json_object(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    raw = path.read_text(encoding="utf-8-sig").strip()
    if not raw:
        return {}
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise ValueError(f"Expected top-level JSON object in {path}, got {type(parsed).__name__}")
    return parsed


def _client_is_present(target: ClientTarget) -> bool:
    if target.config_path.is_file():
        return True
    if target.is_msix:
        return len(target.config_path.parents) > 3 and target.config_path.parents[3].is_dir()
    if target.id == "claude-code":
        return (Path.home() / ".claude").is_dir()
    return target.config_path.parent.is_dir()


def get_mcp_client_status(project_root: Path = PROJECT_ROOT) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    python_exe = resolve_python_executable(project_root)
    for target in get_client_targets():
        expected = build_server_entry(project_root, target_id=target.id, python_exe=python_exe)
        top_key = _top_servers_key(target)
        config_exists = target.config_path.is_file()
        installed = _client_is_present(target)
        configured = False
        up_to_date = False
        error: str | None = None
        if config_exists:
            try:
                data = _load_json_object(target.config_path)
                servers = data.get(top_key)
                if isinstance(servers, dict) and SERVER_KEY in servers:
                    configured = True
                    entry = servers[SERVER_KEY]
                    entry_env = entry.get("env") if isinstance(entry, dict) else None
                    env_ok = isinstance(entry_env, dict) and all(
                        entry_env.get(k) == v for k, v in expected["env"].items()
                    )
                    up_to_date = (
                        isinstance(entry, dict)
                        and entry.get("command") == expected["command"]
                        and entry.get("args") == expected["args"]
                        and env_ok
                        and (target.id != "vscode" or entry.get("type") == expected.get("type"))
                    )
            except Exception as exc:
                error = str(exc)
        results.append(
            {
                "id": target.id,
                "name": target.name,
                "config_path": str(target.config_path),
                "installed": installed,
                "config_exists": config_exists,
                "configured": configured,
                "up_to_date": up_to_date,
                "error": error,
            }
        )
    return results


def setup_client(
    target: ClientTarget,
    *,
    project_root: Path = PROJECT_ROOT,
    create_missing: bool = False,
    dry_run: bool = False,
    python_exe: Path | None = None,
) -> dict[str, Any]:
    present = _client_is_present(target)
    if not present and not create_missing:
        return {"id": target.id, "name": target.name, "config_path": str(target.config_path), "status": "skipped", "reason": "client not detected"}

    entry = build_server_entry(project_root, target_id=target.id, python_exe=python_exe)
    top_key = _top_servers_key(target)
    try:
        data = _load_json_object(target.config_path)
    except Exception as exc:
        bak_path: Path | None = None
        bak_status = "backup failed"
        try:
            bak_path = _backup_file(target.config_path, force_timestamped=True)
            bak_status = f"backed up original to {bak_path.name}" if bak_path else "no original file to back up"
        except OSError as bak_exc:
            print(f"[setup_mcp] Warning: Failed to back up {target.config_path}: {bak_exc}", file=sys.stderr)
        return {
            "id": target.id,
            "name": target.name,
            "config_path": str(target.config_path),
            "status": "error",
            "reason": f"invalid JSON ({exc}); {bak_status}",
            "backup_path": str(bak_path) if bak_path else None,
        }

    servers = data.get(top_key)
    if servers is None:
        servers = {}
        data[top_key] = servers
    elif not isinstance(servers, dict):
        return {"id": target.id, "name": target.name, "config_path": str(target.config_path), "status": "error", "reason": f"'{top_key}' is {type(servers).__name__}, expected object"}

    existing = servers.get(SERVER_KEY)
    merged_entry = dict(entry)
    if isinstance(existing, dict) and isinstance(existing.get("env"), dict):
        merged_env = dict(existing["env"])
        merged_env.update(entry["env"])
        merged_entry["env"] = merged_env

    if existing == merged_entry:
        return {"id": target.id, "name": target.name, "config_path": str(target.config_path), "status": "unchanged", "backup_path": None}

    if dry_run:
        return {"id": target.id, "name": target.name, "config_path": str(target.config_path), "status": "would_update", "entry": merged_entry}

    backup_path = _backup_file(target.config_path)
    servers[SERVER_KEY] = merged_entry
    _atomic_write_json(target.config_path, data)
    return {"id": target.id, "name": target.name, "config_path": str(target.config_path), "status": "updated", "backup_path": str(backup_path) if backup_path else None}


def remove_client(target: ClientTarget) -> dict[str, Any]:
    if not target.config_path.is_file():
        return {"id": target.id, "name": target.name, "status": "unchanged"}
    try:
        data = _load_json_object(target.config_path)
    except Exception as exc:
        return {"id": target.id, "name": target.name, "status": "error", "reason": str(exc)}
    top_key = _top_servers_key(target)
    servers = data.get(top_key)
    if not isinstance(servers, dict) or SERVER_KEY not in servers:
        return {"id": target.id, "name": target.name, "status": "unchanged"}
    _backup_file(target.config_path)
    del servers[SERVER_KEY]
    _atomic_write_json(target.config_path, data)
    return {"id": target.id, "name": target.name, "status": "removed"}


def setup_all_mcp_clients(
    *,
    project_root: Path = PROJECT_ROOT,
    create_missing: bool = False,
    dry_run: bool = False,
    client_ids: list[str] | None = None,
) -> dict[str, Any]:
    targets = get_client_targets()
    if client_ids:
        wanted = set(client_ids)
        targets = [t for t in targets if t.id in wanted]
    python_exe = resolve_python_executable(project_root)
    results = [
        setup_client(t, project_root=project_root, create_missing=create_missing, dry_run=dry_run, python_exe=python_exe)
        for t in targets
    ]
    return {
        "updated": sum(1 for r in results if r["status"] == "updated"),
        "unchanged": sum(1 for r in results if r["status"] == "unchanged"),
        "skipped": sum(1 for r in results if r["status"] == "skipped"),
        "errors": sum(1 for r in results if r["status"] == "error"),
        "command": str(python_exe),
        "clients": results,
    }


# Backward-compatible alias used by ctx/server.py:/api/setup-mcp
configure_all = setup_all_mcp_clients


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    parser = argparse.ArgumentParser(prog="python -m ctx.setup_mcp", description="Configure Chat Context MCP server across AI apps.")
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--create-missing", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--client", action="append", dest="clients")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if args.status:
        status = get_mcp_client_status()
        print(json.dumps(status, indent=2) if args.json else "\n".join(f"[{i['name']}] {i['config_path']} (configured={i['configured']})" for i in status))
        return 0
    summary = setup_all_mcp_clients(create_missing=args.create_missing, dry_run=args.dry_run, client_ids=args.clients)
    print(json.dumps(summary, indent=2) if args.json else f"Updated={summary['updated']} Unchanged={summary['unchanged']} Skipped={summary['skipped']} Errors={summary['errors']}")
    return 1 if summary["errors"] > 0 else 0


if __name__ == "__main__":
    raise SystemExit(main())
