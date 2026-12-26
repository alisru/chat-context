"""Programmatic tool installer and 1-click Google Drive / GitHub OAuth helpers.

Supports:
- Resolving binaries from `<ROOT>/tools/` (portable downloads) or system PATH.
- Installing `git`, `rclone`, `pandoc`, `gh`, and `ngrok` via winget / brew /
  official portable archives (with strict allowlist + ZIP-slip guards).
- 1-click Google Drive OAuth via `rclone config create <remote> drive`.
- 1-click GitHub web login (`gh auth login --web`) and Git remote wiring.
"""

from __future__ import annotations

import os
import platform
import re
import shutil
import subprocess
import tempfile
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

from .config import load_config, save_config
from .db import CANVASES_DIR, ROOT

TOOLS_DIR = ROOT / "tools"

ALLOWED_TOOLS: dict[str, dict[str, str]] = {
    "git": {
        "winget": "Git.Git",
        "brew": "git",
        "desc": "Git version control",
    },
    "rclone": {
        "winget": "Rclone.Rclone",
        "brew": "rclone",
        "desc": "Google Drive & cloud sync CLI",
    },
    "pandoc": {
        "winget": "JohnMacFarlane.Pandoc",
        "brew": "pandoc",
        "desc": "Markdown-to-Docx converter for Google Docs",
    },
    "gh": {
        "winget": "GitHub.cli",
        "brew": "gh",
        "desc": "GitHub CLI (1-click browser sign-in)",
    },
    "ngrok": {
        "winget": "Ngrok.Ngrok",
        "brew": "ngrok/ngrok/ngrok",
        "desc": "Static-URL localhost tunnel for web MCP",
    },
}

_REMOTE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")
_BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_./-]{0,63}$")


def _validate_git_url(raw_url: str) -> str:
    import ipaddress
    from urllib.parse import urlparse
    clean = (raw_url or "").strip()
    if not clean or clean.startswith("-") or any(ch in clean for ch in ("\x00", "\n", "\r")):
        raise ValueError("Invalid Git repository URL.")
    low = clean.lower()
    if low.startswith("ext::") or low.startswith("file://"):
        raise ValueError("Unsupported Git URL protocol.")
    if low.startswith(("http://", "https://", "ssh://", "git://")):
        parsed = urlparse(clean)
        host = (parsed.hostname or "").strip().lower()
        if not host or host in ("localhost", "::1"):
            raise ValueError("Internal or loopback Git host is not allowed.")
        try:
            ip = ipaddress.ip_address(host)
            if ip.is_loopback or ip.is_private or ip.is_link_local or ip.is_reserved:
                raise ValueError("Private or link-local Git host IP is not allowed.")
        except ValueError as ve:
            if "not allowed" in str(ve):
                raise
    elif not re.match(r"^[A-Za-z0-9._-]+@[A-Za-z0-9.-]+:.+$", clean):
        raise ValueError("Unsupported Git URL format.")
    return clean


def _windows_fresh_path() -> str:
    """Read current Machine + User PATH from Windows Registry so newly winget-installed tools resolve without restart."""
    if os.name != "nt":
        return os.environ.get("PATH", "")
    parts: list[str] = []
    try:
        import winreg
        for hive, subkey in (
            (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
            (winreg.HKEY_CURRENT_USER, r"Environment"),
        ):
            try:
                with winreg.OpenKey(hive, subkey) as k:
                    val, _ = winreg.QueryValueEx(k, "Path")
                    if val:
                        parts.append(os.path.expandvars(str(val)))
            except OSError:
                pass
    except Exception:
        pass
    cur = os.environ.get("PATH", "")
    if cur:
        parts.append(cur)
    return os.pathsep.join(parts)


_WIN_COMMON_PATHS: dict[str, list[str]] = {
    "gh": [r"%ProgramFiles%\GitHub CLI\gh.exe", r"%LocalAppData%\Programs\GitHub CLI\gh.exe"],
    "git": [r"%ProgramFiles%\Git\cmd\git.exe", r"%LocalAppData%\Programs\Git\cmd\git.exe"],
    "rclone": [r"%ProgramFiles%\rclone\rclone.exe", r"%LocalAppData%\rclone\rclone.exe"],
    "pandoc": [r"%ProgramFiles%\Pandoc\pandoc.exe", r"%LocalAppData%\Pandoc\pandoc.exe"],
    "ngrok": [r"%LocalAppData%\ngrok\ngrok.exe", r"%ProgramFiles%\ngrok\ngrok.exe"],
}


def resolve_tool(name: str) -> str | None:
    """Resolve an executable from `<ROOT>/tools/` first, then system PATH (including fresh Windows registry PATH)."""
    if name not in ALLOWED_TOOLS and name not in ("git", "rclone", "pandoc", "gh", "ngrok"):
        return None
    exe_names = [f"{name}.exe", name] if os.name == "nt" else [name]
    if TOOLS_DIR.is_dir():
        for exe in exe_names:
            direct = TOOLS_DIR / exe
            if direct.is_file():
                return str(direct)
            for match in TOOLS_DIR.rglob(exe):
                if match.is_file():
                    return str(match)
    found = shutil.which(name)
    if found:
        return found
    if os.name == "nt":
        fresh_path = _windows_fresh_path()
        found = shutil.which(name, path=fresh_path)
        if found:
            return found
        for raw_p in _WIN_COMMON_PATHS.get(name, []):
            cand = Path(os.path.expandvars(raw_p))
            if cand.is_file():
                return str(cand)
    return None


def _list_rclone_remotes(rclone_bin: str | None) -> list[str]:
    if not rclone_bin:
        return []
    try:
        res = subprocess.run(
            [rclone_bin, "listremotes"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
        )
        if res.returncode == 0:
            return [line.strip().rstrip(":") for line in res.stdout.splitlines() if line.strip()]
    except Exception:
        pass
    return []


def _gh_authenticated(gh_bin: str | None) -> bool:
    if not gh_bin:
        return False
    try:
        res = subprocess.run(
            [gh_bin, "auth", "status"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
        )
        return res.returncode == 0
    except Exception:
        return False


def _check_rclone_token_expired(rclone_bin: str | None, remote: str) -> tuple[bool, str]:
    """Check if the rclone remote's OAuth token is expired (`invalid_grant`)."""
    if not rclone_bin or not remote:
        return False, ""
    try:
        res = subprocess.run(
            [rclone_bin, "about", f"{remote}:", "--json"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=6,
        )
        if res.returncode == 0:
            return False, ""
        msg = (res.stderr or res.stdout or "").strip()
        low = msg.lower()
        if "invalid_grant" in low or "token expired" in low or "couldn't fetch token" in low:
            return True, msg[:240]
        return False, ""
    except Exception:
        return False, ""


def get_sync_tools_status() -> dict[str, Any]:
    """Return installed tool status, OAuth state, and active sync config."""
    cfg = load_config()
    tools: dict[str, dict[str, Any]] = {}
    for name, meta in ALLOWED_TOOLS.items():
        path = resolve_tool(name)
        tools[name] = {
            "installed": bool(path),
            "path": path or "",
            "desc": meta["desc"],
        }
    rclone_bin = tools["rclone"]["path"] or None
    remotes = _list_rclone_remotes(rclone_bin)
    gh_authed = _gh_authenticated(tools["gh"]["path"] or None)

    gd_cfg = dict(cfg.get("gdrive_sync", {}))
    has_secret = bool(gd_cfg.pop("oauth_client_secret", ""))
    gd_remote = (gd_cfg.get("rclone_remote") or (remotes[0] if remotes else "")).strip()
    gd_expired = False
    gd_err = ""
    if gd_cfg.get("enabled") and gd_remote in remotes:
        gd_expired, gd_err = _check_rclone_token_expired(rclone_bin, gd_remote)

    picker_client_id = (gd_cfg.get("oauth_client_id") or "").strip()
    if not picker_client_id and rclone_bin and gd_remote in remotes:
        try:
            dump_res = subprocess.run(
                [rclone_bin, "config", "dump"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5,
            )
            if dump_res.returncode == 0:
                import json as _json
                dumped = _json.loads(dump_res.stdout or "{}")
                picker_client_id = (dumped.get(gd_remote, {}).get("client_id") or "").strip()
        except Exception:
            pass

    return {
        "ok": True,
        "platform": platform.system().lower(),
        "tools": tools,
        "rclone_remotes": remotes,
        "rclone_remote_accounts": get_rclone_drive_accounts(rclone_bin) if (rclone_bin and remotes) else {},
        "gdrive_token_expired": gd_expired,
        "gdrive_auth_error": gd_err,
        "gdrive_picker": {
            "client_id": picker_client_id,
            "api_key": (gd_cfg.get("picker_api_key") or "").strip(),
            "has_client_secret": has_secret,
        },
        "gh_authenticated": gh_authed,
        "gdrive_sync": gd_cfg,
        "git_sync": cfg.get("git_sync", {}),
    }


def _safe_extract_zip(zip_path: Path, dest_dir: Path) -> None:
    dest_resolved = dest_dir.resolve()
    with zipfile.ZipFile(zip_path, "r") as zf:
        for member in zf.infolist():
            target = (dest_resolved / member.filename).resolve()
            if target != dest_resolved and dest_resolved not in target.parents:
                raise ValueError(f"Unsafe zip entry blocked: {member.filename}")
        zf.extractall(dest_resolved)


def _download_portable_rclone() -> str:
    sys_name = platform.system().lower()
    machine = platform.machine().lower()
    arch = "arm64" if ("arm" in machine or "aarch64" in machine) else "amd64"
    if sys_name == "windows":
        url = f"https://downloads.rclone.org/rclone-current-windows-{arch}.zip"
    elif sys_name == "darwin":
        url = f"https://downloads.rclone.org/rclone-current-osx-{arch}.zip"
    else:
        url = f"https://downloads.rclone.org/rclone-current-linux-{arch}.zip"

    TOOLS_DIR.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as td:
        zpath = Path(td) / "rclone.zip"
        urllib.request.urlretrieve(url, zpath)
        _safe_extract_zip(zpath, TOOLS_DIR)

    resolved = resolve_tool("rclone")
    if resolved and os.name != "nt":
        os.chmod(resolved, 0o755)
    if not resolved:
        raise RuntimeError("Downloaded rclone archive but executable was not found.")
    return resolved


def install_tool(tool_name: str) -> dict[str, Any]:
    """Install one of the allowlisted sync/tunnel CLI tools."""
    tool = (tool_name or "").strip().lower()
    if tool not in ALLOWED_TOOLS:
        raise ValueError(f"Unsupported tool: {tool_name}")

    existing = resolve_tool(tool)
    if existing:
        return {"ok": True, "tool": tool, "already_installed": True, "path": existing}

    meta = ALLOWED_TOOLS[tool]
    sys_name = platform.system().lower()

    if sys_name == "windows" and shutil.which("winget"):
        res = subprocess.run(
            [
                "winget",
                "install",
                "-e",
                "--id",
                meta["winget"],
                "--silent",
                "--accept-package-agreements",
                "--accept-source-agreements",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
        )
        resolved = resolve_tool(tool)
        if res.returncode == 0 and resolved:
            return {"ok": True, "tool": tool, "method": "winget", "path": resolved}
        if tool == "rclone":
            path = _download_portable_rclone()
            return {"ok": True, "tool": tool, "method": "portable_zip", "path": path}
        return {
            "ok": False,
            "tool": tool,
            "error": (res.stderr or res.stdout or "winget install failed").strip()[:400],
        }

    if sys_name == "darwin" and shutil.which("brew"):
        res = subprocess.run(
            ["brew", "install", meta["brew"]],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
        )
        resolved = resolve_tool(tool)
        if res.returncode == 0 and resolved:
            return {"ok": True, "tool": tool, "method": "brew", "path": resolved}

    if tool == "rclone":
        path = _download_portable_rclone()
        return {"ok": True, "tool": tool, "method": "portable_zip", "path": path}

    return {
        "ok": False,
        "tool": tool,
        "error": f"No automatic package manager available for {tool} on {sys_name}. Install manually and retry.",
    }


def connect_gdrive(
    remote_name: str = "gdrive",
    folder_name: str = "Canvases",
    set_primary: bool = True,
) -> dict[str, Any]:
    """Launch Google OAuth via `rclone config create` and enable gdrive_sync."""
    remote = (remote_name or "gdrive").strip().rstrip(":")
    if not _REMOTE_NAME_RE.match(remote):
        raise ValueError("Invalid remote name (use letters, numbers, _, -).")
    folder = (folder_name or "Canvases").strip() or "Canvases"

    rclone_bin = resolve_tool("rclone")
    if not rclone_bin:
        return {"ok": False, "error": "rclone is not installed yet. Click Install rclone first."}

    cfg_cur = load_config()
    gd_cur = cfg_cur.get("gdrive_sync", {})
    cid = (gd_cur.get("oauth_client_id") or "").strip()
    csec = (gd_cur.get("oauth_client_secret") or "").strip()
    if not cid or not csec:
        try:
            import json as _json
            dump_res = subprocess.run(
                [rclone_bin, "config", "dump"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=8,
            )
            if dump_res.returncode == 0:
                dumped = _json.loads(dump_res.stdout or "{}")
                for rem_cfg in dumped.values():
                    if isinstance(rem_cfg, dict) and rem_cfg.get("type") == "drive" and rem_cfg.get("client_id") and rem_cfg.get("client_secret"):
                        cid = cid or str(rem_cfg["client_id"]).strip()
                        csec = csec or str(rem_cfg["client_secret"]).strip()
                        break
        except Exception:
            pass
    # Extra hydration accounts (set_primary=False) need `drive` scope to read pre-existing Docs;
    # primary custom-client sync defaults to `drive.file` ($0 verification).
    scope_val = "drive" if (not set_primary or not cid) else "drive.file"

    remotes = _list_rclone_remotes(rclone_bin)
    if remote not in remotes:
        cmd = [rclone_bin, "config", "create", remote, "drive", "scope", scope_val]
        if cid:
            cmd.extend(["client_id", cid])
        if csec:
            cmd.extend(["client_secret", csec])
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
        )
    else:
        upd_cmd = [rclone_bin, "config", "update", remote, "scope", scope_val, "--non-interactive"]
        if cid:
            upd_cmd.extend(["client_id", cid])
        if csec:
            upd_cmd.extend(["client_secret", csec])
        subprocess.run(
            upd_cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
        res = subprocess.run(
            [rclone_bin, "config", "reconnect", f"{remote}:"],
            input="y\n\n",
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
        )
    if res.returncode != 0:
        return {
            "ok": False,
            "error": (res.stderr or res.stdout or "rclone Google sign-in failed").strip()[:400],
        }

    cfg = load_config()
    cfg.setdefault("gdrive_sync", {})
    if set_primary:
        cfg["gdrive_sync"]["enabled"] = True
        cfg["gdrive_sync"]["rclone_remote"] = remote
        cfg["gdrive_sync"]["folder_name"] = folder
        save_config(cfg)
    safe_gd_sync = dict(cfg["gdrive_sync"])
    safe_gd_sync.pop("oauth_client_secret", None)
    return {
        "ok": True,
        "remote": remote,
        "folder_name": folder,
        "set_primary": set_primary,
        "gdrive_sync": safe_gd_sync,
    }


def disconnect_gdrive_remote(remote_name: str) -> dict[str, Any]:
    """Delete an rclone Google Drive remote (`rclone config delete <remote>`)."""
    remote = (remote_name or "").strip().rstrip(":")
    if not remote or not _REMOTE_NAME_RE.match(remote):
        raise ValueError("Invalid remote name.")
    rclone_bin = resolve_tool("rclone")
    if not rclone_bin:
        return {"ok": False, "error": "rclone is not installed."}
    res = subprocess.run(
        [rclone_bin, "config", "delete", remote],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15,
    )
    if res.returncode != 0:
        return {"ok": False, "error": (res.stderr or res.stdout or "Failed to remove remote").strip()[:300]}
    cfg = load_config()
    gd_cfg = cfg.get("gdrive_sync", {})
    if (gd_cfg.get("rclone_remote") or "").strip().rstrip(":") == remote:
        gd_cfg["enabled"] = False
        cfg["gdrive_sync"] = gd_cfg
        save_config(cfg)
    return {"ok": True, "removed": remote}


_DRIVE_ACCOUNTS_CACHE: dict[str, Any] = {"ts": 0.0, "data": {}}
_DRIVE_ACCOUNTS_TTL_S = 120.0


def trim_gmail_label(email: str) -> str:
    """Trim @gmail.com / @googlemail.com suffix for compact display while keeping other domains intact."""
    raw = (email or "").strip()
    if not raw:
        return ""
    low = raw.lower()
    if low.endswith("@gmail.com"):
        return raw[:-10]
    if low.endswith("@googlemail.com"):
        return raw[:-15]
    return raw


def _fetch_drive_about_user(access_token: str) -> dict[str, str]:
    import json as _json
    url = "https://www.googleapis.com/drive/v3/about?fields=user(emailAddress,displayName)"
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {access_token}"})
    try:
        with urllib.request.urlopen(req, timeout=6) as resp:
            data = _json.loads(resp.read().decode("utf-8", errors="replace"))
            user = data.get("user") if isinstance(data, dict) else {}
            if not isinstance(user, dict):
                return {}
            email = str(user.get("emailAddress") or "").strip()
            name = str(user.get("displayName") or "").strip()
            return {
                "email": email,
                "label": trim_gmail_label(email),
                "display_name": name,
            }
    except Exception:
        return {}


def get_rclone_drive_accounts(rclone_bin: str | None = None, force_refresh: bool = False) -> dict[str, dict[str, str]]:
    """Return {remote_name: {email, label, display_name}} for all authenticated rclone Google Drive remotes."""
    import concurrent.futures
    import time as _time

    now = _time.monotonic()
    if not force_refresh and _DRIVE_ACCOUNTS_CACHE["data"] and (now - _DRIVE_ACCOUNTS_CACHE["ts"]) < _DRIVE_ACCOUNTS_TTL_S:
        return dict(_DRIVE_ACCOUNTS_CACHE["data"])

    bin_path = rclone_bin or resolve_tool("rclone")
    if not bin_path:
        return {}
    tokens = _get_rclone_drive_tokens(bin_path)
    if not tokens:
        return {}

    out: dict[str, dict[str, str]] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(6, len(tokens))) as pool:
        futs = {pool.submit(_fetch_drive_about_user, tok): rem for rem, tok in tokens}
        for fut in concurrent.futures.as_completed(futs):
            rem = futs[fut]
            try:
                info = fut.result() or {}
            except Exception:
                info = {}
            if info:
                out[rem] = info
    if out:
        _DRIVE_ACCOUNTS_CACHE["ts"] = now
        _DRIVE_ACCOUNTS_CACHE["data"] = dict(out)
    return out


def _get_rclone_drive_tokens(rclone_bin: str) -> list[tuple[str, str]]:
    """Refresh and return [(remote_name, access_token), ...] for all configured rclone Drive remotes."""
    import json as _json
    remotes = _list_rclone_remotes(rclone_bin)
    for rem in remotes:
        try:
            subprocess.run([rclone_bin, "about", f"{rem}:", "--json"], capture_output=True, timeout=6)
        except Exception:
            pass
    try:
        dump_res = subprocess.run(
            [rclone_bin, "config", "dump"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10,
        )
        if dump_res.returncode != 0:
            return []
        dumped = _json.loads(dump_res.stdout or "{}")
    except Exception:
        return []

    tokens: list[tuple[str, str]] = []
    for rem, cfg in dumped.items():
        if not isinstance(cfg, dict) or cfg.get("type") != "drive":
            continue
        raw_tok = cfg.get("token")
        if not raw_tok:
            continue
        try:
            tok_obj = _json.loads(raw_tok) if isinstance(raw_tok, str) else raw_tok
            acc = (tok_obj.get("access_token") or "").strip() if isinstance(tok_obj, dict) else ""
            if acc:
                tokens.append((rem, acc))
        except Exception:
            continue
    return tokens


def _fetch_drive_doc_text(drive_id: str, kind: str, access_token: str) -> str | None:
    """Download a Google Doc/Sheet/Slide or text file by Drive ID using an OAuth access token."""
    import json as _json
    import urllib.error
    headers = {"Authorization": f"Bearer {access_token}"}

    if kind == "file":
        meta_url = f"https://www.googleapis.com/drive/v3/files/{drive_id}?fields=mimeType,name&supportsAllDrives=true"
        try:
            with urllib.request.urlopen(urllib.request.Request(meta_url, headers=headers), timeout=10) as resp:
                meta = _json.loads(resp.read().decode("utf-8", errors="replace"))
        except Exception:
            return None
        mime = (meta.get("mimeType") or "").lower()
        if mime == "application/vnd.google-apps.document":
            kind = "document"
        elif mime == "application/vnd.google-apps.spreadsheet":
            kind = "spreadsheets"
        elif mime == "application/vnd.google-apps.presentation":
            kind = "presentation"
        elif mime.startswith("text/") or mime in ("application/json", "application/xml", "application/javascript"):
            media_url = f"https://www.googleapis.com/drive/v3/files/{drive_id}?alt=media&supportsAllDrives=true"
            try:
                with urllib.request.urlopen(urllib.request.Request(media_url, headers=headers), timeout=20) as resp:
                    return resp.read().decode("utf-8", errors="replace")
            except Exception:
                return None
        else:
            return None

    export_mimes = (
        ["text/csv", "text/plain"] if kind == "spreadsheets"
        else ["text/plain"] if kind == "presentation"
        else ["text/markdown", "text/plain"]
    )
    for em in export_mimes:
        exp_url = f"https://www.googleapis.com/drive/v3/files/{drive_id}/export?mimeType={em}"
        try:
            with urllib.request.urlopen(urllib.request.Request(exp_url, headers=headers), timeout=20) as resp:
                txt = resp.read().decode("utf-8", errors="replace").strip()
                if txt:
                    return txt
        except urllib.error.HTTPError as he:
            if he.code in (401, 403, 404):
                return None
            continue
        except Exception:
            continue
    return None


def try_hydrate_gdrive_content(stub_txt: str) -> tuple[str, str, str] | None:
    """Hydrate a single `gdrive_link` stub string at ingest time. Returns `(text, drive_id, remote)` or `None`."""
    m_id = re.search(r"^Drive ID:\s*([A-Za-z0-9_-]+)", stub_txt or "", re.MULTILINE)
    if not m_id:
        return None
    m_kind = re.search(r"^Google Workspace Artifact \(([^)]+)\)", stub_txt or "")
    drive_id = m_id.group(1).strip()
    kind = m_kind.group(1).strip().lower() if m_kind else "document"
    rclone_bin = resolve_tool("rclone")
    if not rclone_bin:
        return None
    for rem, acc in _get_rclone_drive_tokens(rclone_bin):
        txt = _fetch_drive_doc_text(drive_id, kind, acc)
        if txt and len(txt) >= 20:
            return (txt, drive_id, rem)
    return None


def hydrate_gdrive_stubs(con: Any = None) -> dict[str, Any]:
    """Replace 178-byte `gdrive_link` stubs in `canvases/` with real file contents across all connected rclone Drive remotes."""
    import json as _json
    rclone_bin = resolve_tool("rclone")
    if not rclone_bin:
        return {"ok": False, "error": "rclone is not installed."}
    tokens = _get_rclone_drive_tokens(rclone_bin)
    if not tokens:
        return {"ok": False, "error": "No authenticated rclone Google Drive remotes found."}

    hydrated = 0
    skipped = 0
    total = 0
    details: list[str] = []

    if not CANVASES_DIR.exists():
        return {"ok": True, "hydrated": 0, "skipped": 0, "total": 0}

    from .db import is_gdrive_stub
    jobs: list[tuple[Path, Path, dict[str, Any], str, str]] = []
    for meta_path in CANVASES_DIR.rglob("*.meta.json"):
        try:
            meta = _json.loads(meta_path.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            continue
        md_path = meta_path.with_name(meta_path.name[:-len(".meta.json")] + ".md")
        if not md_path.exists():
            continue
        stub_txt = md_path.read_text(encoding="utf-8", errors="replace")
        if not is_gdrive_stub(meta.get("type"), stub_txt, meta.get("id")):
            continue
        m_id = re.search(r"^Drive ID:\s*([A-Za-z0-9_-]+)", stub_txt, re.MULTILINE)
        m_kind = re.search(r"^Google Workspace Artifact \(([^)]+)\)", stub_txt)
        if not m_id:
            continue
        jobs.append((meta_path, md_path, meta, m_id.group(1).strip(), (m_kind.group(1).strip().lower() if m_kind else "document")))

    total = len(jobs)
    if total == 0:
        return {"ok": True, "total": 0, "hydrated": 0, "skipped": 0, "remotes_checked": [r for r, _ in tokens], "sample": []}

    print(f"[gdrive-hydrate] Checking {total} Drive stubs across {[r for r, _ in tokens]}...", flush=True)

    def _fetch_one(job: tuple[Path, Path, dict[str, Any], str, str]):
        meta_path, md_path, meta, drive_id, kind = job
        for rem, acc in tokens:
            txt = _fetch_drive_doc_text(drive_id, kind, acc)
            if txt and len(txt) >= 20:
                return (meta_path, md_path, meta, drive_id, rem, txt)
        return (meta_path, md_path, meta, drive_id, "", None)

    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(_fetch_one, jobs))

    for meta_path, md_path, meta, drive_id, used_remote, fetched_text in results:
        if not fetched_text:
            skipped += 1
            continue

        md_path.write_text(fetched_text, encoding="utf-8")
        meta["type"] = "markdown"
        meta["hydrated_from_gdrive_id"] = drive_id
        meta["hydrated_remote"] = used_remote
        meta_path.write_text(_json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")

        if con is not None and meta.get("id"):
            try:
                con.execute(
                    "UPDATE canvases SET content=?, type='markdown' WHERE id=?",
                    (fetched_text, str(meta["id"])),
                )
            except Exception:
                pass

        hydrated += 1
        details.append(f"{meta.get('title') or md_path.stem} ({used_remote})")

    if con is not None and hydrated > 0:
        try:
            con.commit()
        except Exception:
            pass

    print(f"[gdrive-hydrate] Done: hydrated {hydrated}/{total}, skipped {skipped}", flush=True)

    return {
        "ok": True,
        "total": total,
        "hydrated": hydrated,
        "skipped": skipped,
        "remotes_checked": [r for r, _ in tokens],
        "sample": details[:10],
    }


def browse_gdrive_folders(remote_name: str = "gdrive", path: str = "") -> dict[str, Any]:
    """List folders inside a configured Google Drive rclone remote via `rclone lsjson`."""
    remote = (remote_name or "gdrive").strip().rstrip(":")
    if not _REMOTE_NAME_RE.match(remote):
        raise ValueError("Invalid remote name.")
    rclone_bin = resolve_tool("rclone")
    if not rclone_bin:
        return {"ok": False, "error": "rclone is not installed yet.", "dirs": []}
    clean_path = (path or "").strip().strip("/")
    if (
        clean_path.startswith("-")
        or ".." in clean_path.replace("\\", "/").split("/")
        or any(ch in clean_path for ch in ("\x00", "\n", "\r"))
    ):
        return {"ok": False, "error": "Invalid Google Drive path.", "dirs": []}
    target = f"{remote}:{clean_path}" if clean_path else f"{remote}:"
    try:
        res = subprocess.run(
            [rclone_bin, "lsjson", "--dirs-only", "--", target],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
        if res.returncode != 0:
            return {
                "ok": False,
                "error": (res.stderr or res.stdout or "Could not list Google Drive folders").strip()[:300],
                "dirs": [],
            }
        import json as _json
        items = _json.loads(res.stdout or "[]")
        dirs = []
        for it in items:
            name = (it.get("Name") or "").strip()
            if not name:
                continue
            full_p = f"{clean_path}/{name}" if clean_path else name
            dirs.append({"name": name, "path": full_p, "id": it.get("ID") or ""})
        dirs.sort(key=lambda d: d["name"].lower())
        return {"ok": True, "remote": remote, "path": clean_path, "dirs": dirs}
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:300], "dirs": []}


def _parse_github_slug(repo_url: str) -> str | None:
    """Extract `owner/repo` from HTTPS or SSH GitHub URLs."""
    u = (repo_url or "").strip()
    m = re.match(r"^(?:https?://github\.com/|git@github\.com:)([^/]+/[^/]+?)(?:\.git)?/?$", u, re.IGNORECASE)
    return m.group(1) if m else None


def list_remote_git_repos(repo_url: str = "") -> dict[str, Any]:
    """List GitHub repositories via `gh repo list`, or public repos for the owner in `repo_url`."""
    gh_bin = resolve_tool("gh")
    if gh_bin and _gh_authenticated(gh_bin):
        try:
            res = subprocess.run(
                [gh_bin, "repo", "list", "--limit", "100", "--json", "nameWithOwner,url,isPrivate,defaultBranchRef"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=20,
            )
            if res.returncode == 0:
                import json as _json
                raw = _json.loads(res.stdout or "[]")
                repos = []
                for item in raw:
                    url = (item.get("url") or "").rstrip("/")
                    if url and not url.endswith(".git"):
                        url += ".git"
                    def_br = ((item.get("defaultBranchRef") or {}).get("name")) or "main"
                    repos.append({
                        "name": item.get("nameWithOwner") or "",
                        "url": url,
                        "private": bool(item.get("isPrivate")),
                        "default_branch": def_br,
                    })
                return {"ok": True, "repos": repos}
        except Exception:
            pass

    slug = _parse_github_slug(repo_url)
    owner = slug.split("/", 1)[0] if slug and "/" in slug else ""
    if owner:
        import json as _json
        from urllib.parse import quote as _url_quote
        api_url = f"https://api.github.com/users/{_url_quote(owner, safe='')}/repos?per_page=100&sort=updated"
        req = urllib.request.Request(api_url, headers={"Accept": "application/vnd.github+json", "User-Agent": "chat-context"})
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                raw = _json.loads(resp.read().decode("utf-8", errors="replace"))
                repos = []
                for item in raw:
                    clone_u = (item.get("clone_url") or "").strip()
                    if not clone_u:
                        continue
                    repos.append({
                        "name": item.get("full_name") or item.get("name") or "",
                        "url": clone_u,
                        "private": bool(item.get("private")),
                        "default_branch": item.get("default_branch") or "main",
                    })
                if repos:
                    return {"ok": True, "repos": repos, "owner": owner}
        except Exception as exc:
            return {"ok": False, "error": f"Could not list repos for {owner}: {str(exc)[:200]}", "repos": []}

    return {"ok": False, "error": "Enter a GitHub URL or sign into gh to list repositories.", "repos": []}


def browse_remote_git(repo_url: str, branch: str = "", path: str = "") -> dict[str, Any]:
    """List branches and folders at `path` inside a remote Git repository."""
    clean_url = (repo_url or "").strip()
    if not clean_url:
        return {"ok": False, "error": "Enter or select a Git repository URL first."}
    try:
        clean_url = _validate_git_url(clean_url)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}

    git_bin = resolve_tool("git")
    branches: list[str] = []
    if git_bin:
        try:
            env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
            ls_res = subprocess.run(
                [git_bin, "ls-remote", "--heads", "--", clean_url],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                timeout=15,
            )
            if ls_res.returncode == 0:
                for line in ls_res.stdout.splitlines():
                    parts = line.split("\t", 1)
                    if len(parts) == 2 and parts[1].startswith("refs/heads/"):
                        branches.append(parts[1][len("refs/heads/"):])
        except Exception:
            pass

    clean_branch = (branch or "").strip() or (branches[0] if branches else "main")
    if not _BRANCH_RE.match(clean_branch) or ".." in clean_branch:
        return {"ok": False, "error": "Invalid Git branch name.", "branches": branches}
    clean_path = (path or "").strip().strip("/")
    if ".." in clean_path.split("/") or any(ch in clean_path for ch in ("\x00", "\n", "\r")):
        return {"ok": False, "error": "Invalid repository path.", "branches": branches}
    dirs: list[dict[str, str]] = []
    api_ok = False

    # Fast path for GitHub repos: Contents API (instant even on huge repos)
    slug = _parse_github_slug(clean_url)
    if slug:
        import json as _json
        from urllib.parse import quote as _url_quote
        gh_bin = resolve_tool("gh")
        if gh_bin and _gh_authenticated(gh_bin):
            try:
                enc_path_gh = "/".join(_url_quote(seg, safe="") for seg in clean_path.split("/") if seg)
                api_path = f"repos/{slug}/contents/{enc_path_gh}" if enc_path_gh else f"repos/{slug}/contents"
                if clean_branch:
                    api_path += f"?ref={_url_quote(clean_branch, safe='')}"
                res = subprocess.run(
                    [gh_bin, "api", api_path],
                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=12,
                )
                if res.returncode == 0:
                    items = _json.loads(res.stdout or "[]")
                    if isinstance(items, list):
                        for it in items:
                            if it.get("type") == "dir":
                                dirs.append({"name": it.get("name", ""), "path": it.get("path", "")})
                        api_ok = True
            except Exception:
                pass
        if not api_ok:
            from urllib.parse import quote as _url_quote
            enc_path = "/".join(_url_quote(seg, safe="") for seg in clean_path.split("/") if seg)
            api_url = (
                f"https://api.github.com/repos/{slug}/contents/{enc_path}?ref={_url_quote(clean_branch, safe='')}"
                if enc_path else
                f"https://api.github.com/repos/{slug}/contents?ref={_url_quote(clean_branch, safe='')}"
            )
            req = urllib.request.Request(api_url, headers={"Accept": "application/vnd.github+json", "User-Agent": "chat-context"})
            try:
                with urllib.request.urlopen(req, timeout=10) as resp:
                    items = _json.loads(resp.read().decode("utf-8", errors="replace"))
                    if isinstance(items, list):
                        for it in items:
                            if it.get("type") == "dir":
                                dirs.append({"name": it.get("name", ""), "path": it.get("path", "")})
                        api_ok = True
            except Exception:
                pass

    # Fallback: plain `git` treeless shallow fetch + ls-tree (for private repos without gh, or non-GitHub hosts)
    if not api_ok and git_bin:
        import hashlib as _hashlib
        try:
            env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
            cache_dir = ROOT / "data" / "git_tree_cache" / _hashlib.sha1(clean_url.encode("utf-8")).hexdigest()[:12]
            cache_dir.mkdir(parents=True, exist_ok=True)
            if not (cache_dir / "HEAD").exists():
                subprocess.run([git_bin, "init", "--bare"], cwd=str(cache_dir), capture_output=True, timeout=10)
                subprocess.run([git_bin, "remote", "add", "--", "origin", clean_url], cwd=str(cache_dir), capture_output=True, timeout=10)
            else:
                subprocess.run([git_bin, "remote", "set-url", "--", "origin", clean_url], cwd=str(cache_dir), capture_output=True, timeout=10)

            fetch_res = subprocess.run(
                [git_bin, "fetch", "--depth", "1", "--filter=blob:none", "--", "origin", clean_branch],
                cwd=str(cache_dir),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                timeout=25,
            )
            if fetch_res.returncode == 0:
                target_ref = f"FETCH_HEAD:{clean_path}" if clean_path else "FETCH_HEAD"
                tree_res = subprocess.run(
                    [git_bin, "-c", "core.quotepath=false", "ls-tree", "-d", "--name-only", target_ref],
                    cwd=str(cache_dir),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=10,
                )
                if tree_res.returncode == 0:
                    for line in tree_res.stdout.splitlines():
                        name = line.strip()
                        if not name:
                            continue
                        full_p = f"{clean_path}/{name}" if clean_path else name
                        dirs.append({"name": name, "path": full_p})
        except Exception as exc:
            return {
                "ok": False,
                "error": f"Timed out or failed reading repo tree: {str(exc)[:200]}",
                "branches": branches,
            }

    dirs.sort(key=lambda d: d["name"].lower())
    return {
        "ok": True,
        "repo_url": clean_url,
        "branch": clean_branch,
        "branches": branches,
        "path": clean_path,
        "dirs": dirs,
        "empty_repo": (not branches and not dirs),
    }


def connect_git(
    action: str = "connect",
    repo_url: str = "",
    branch: str = "main",
    subpath: str = "",
) -> dict[str, Any]:
    """Authenticate GitHub CLI (`gh auth login --web`) or wire Git sync to a remote repo & optional subfolder."""
    act = (action or "connect").strip().lower()
    if act == "auth":
        gh_bin = resolve_tool("gh")
        if not gh_bin:
            return {"ok": False, "error": "GitHub CLI (gh) is not installed yet. Click Install gh first."}
        if _gh_authenticated(gh_bin):
            return {"ok": True, "gh_authenticated": True}

        if os.name == "nt":
            subprocess.Popen(
                [gh_bin, "auth", "login", "--web", "--hostname", "github.com", "--git-protocol", "https"],
                creationflags=subprocess.CREATE_NEW_CONSOLE,
            )
            return {
                "ok": True,
                "pending": True,
                "code": "",
                "url": "https://github.com/login/device",
                "message": "Opened GitHub CLI login window. Copy the one-time code shown there and press Enter to open GitHub.",
            }

        import threading as _threading
        import time as _time
        import webbrowser as _webbrowser

        proc = subprocess.Popen(
            [gh_bin, "auth", "login", "--web", "--hostname", "github.com", "--git-protocol", "https"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        try:
            if proc.stdin:
                proc.stdin.write("\n\n")
                proc.stdin.flush()
        except Exception:
            pass

        lines: list[str] = []
        found = {"code": "", "url": ""}

        def _reader() -> None:
            assert proc.stdout is not None
            for raw in proc.stdout:
                lines.append(raw)
                m_code = re.search(r"\b([A-Z0-9]{4}-[A-Z0-9]{4})\b", raw)
                if m_code and not found["code"]:
                    found["code"] = m_code.group(1)
                m_url = re.search(r"(https://github\.com/login/device\S*)", raw)
                if m_url and not found["url"]:
                    found["url"] = m_url.group(1).rstrip(".,)")
            try:
                proc.wait(timeout=300)
            except Exception:
                pass

        t = _threading.Thread(target=_reader, daemon=True)
        t.start()

        deadline = _time.monotonic() + 8.0
        while _time.monotonic() < deadline and not (found["code"] and found["url"]):
            if proc.poll() is not None:
                break
            _time.sleep(0.15)

        if proc.poll() is not None and proc.returncode != 0 and not found["code"]:
            return {
                "ok": False,
                "error": ("".join(lines) or "gh auth login failed").strip()[:400],
            }

        login_url = found["url"] or "https://github.com/login/device"
        try:
            _webbrowser.open(login_url)
        except Exception:
            pass

        return {
            "ok": True,
            "pending": True,
            "code": found["code"],
            "url": login_url,
        }

    git_bin = resolve_tool("git")
    if not git_bin:
        return {"ok": False, "error": "git is not installed yet. Click Install git first."}

    clean_branch = (branch or "main").strip() or "main"
    if not _BRANCH_RE.match(clean_branch) or ".." in clean_branch:
        raise ValueError("Invalid Git branch name.")
    clean_url = (repo_url or "").strip()
    if clean_url:
        clean_url = _validate_git_url(clean_url)
    clean_subpath = (subpath or "").strip().strip("/")
    if ".." in clean_subpath.split("/") or any(ch in clean_subpath for ch in ("\x00", "\n", "\r")):
        raise ValueError("Invalid repository subpath.")

    CANVASES_DIR.mkdir(parents=True, exist_ok=True)
    if not (CANVASES_DIR / ".git").exists():
        subprocess.run([git_bin, "init"], cwd=str(CANVASES_DIR), capture_output=True, timeout=15)

    if clean_url:
        remotes_res = subprocess.run(
            [git_bin, "remote"],
            cwd=str(CANVASES_DIR),
            capture_output=True,
            text=True,
            timeout=10,
        )
        existing_remotes = remotes_res.stdout.splitlines()
        cmd = [git_bin, "remote", "set-url" if "origin" in existing_remotes else "add", "origin", clean_url]
        subprocess.run(cmd, cwd=str(CANVASES_DIR), capture_output=True, timeout=10)

        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
        verify_res = subprocess.run(
            [git_bin, "ls-remote", "--heads", "--", clean_url],
            cwd=str(CANVASES_DIR),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=15,
        )
        if verify_res.returncode != 0:
            err = (verify_res.stderr or verify_res.stdout or "authentication or network error").strip()[:300]
            return {
                "ok": False,
                "error": f"Saved remote, but could not access repo ({err}). Sign in with gh or configure git credentials/SSH.",
            }
    else:
        remotes_res = subprocess.run(
            [git_bin, "remote", "get-url", "origin"],
            cwd=str(CANVASES_DIR),
            capture_output=True,
            text=True,
            timeout=10,
        )
        if remotes_res.returncode != 0 or not remotes_res.stdout.strip():
            return {"ok": False, "error": "Enter or pick a Git repository URL first."}
        clean_url = remotes_res.stdout.strip()

    cfg = load_config()
    cfg.setdefault("git_sync", {})
    cfg["git_sync"]["enabled"] = True
    cfg["git_sync"]["remote"] = "origin"
    cfg["git_sync"]["branch"] = clean_branch
    cfg["git_sync"]["repo_url"] = clean_url
    cfg["git_sync"]["subpath"] = clean_subpath
    cfg["git_sync"].pop("local_path", None)
    cfg["git_sync"].pop("repo_root", None)
    save_config(cfg)
    return {"ok": True, "verified": True, "git_sync": cfg["git_sync"]}
