"""
Multi-account Google Drive file bridge for Chat Context.

Lets MCP clients push, pull, and cross-account transfer ZIP archives and images
through dedicated per-remote bridge folders (inbox / outbox / images) via rclone,
bypassing MCP payload limits while keeping every operation jailed to configured
bridge folders and allowlisted local roots.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import zipfile
from pathlib import Path
from typing import Any, Callable

from .cloud_sync import _RCLONE_COMMON_FLAGS, _run_quiet
from .config import get_allowed_folders, get_drive_bridge_config, load_config, save_config
from .db import CANVASES_DIR, ROOT
from .sync_setup_helper import get_rclone_drive_accounts, resolve_tool, trim_gmail_label

DEFAULT_BRIDGE_FOLDER = "ChatContext_Bridge"
VALID_BUCKETS = ("inbox", "outbox", "images")
_ZIP_SKIP_DIRS = frozenset({".git", "__pycache__", "node_modules", ".venv", "venv", ".pytest_cache"})


def _rclone_bin() -> str:
    return resolve_tool("rclone") or "rclone"


def _default_runner(cmd: list[str], timeout: int = 180):
    import subprocess
    from types import SimpleNamespace
    try:
        return _run_quiet(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        return SimpleNamespace(returncode=124, stdout="", stderr=str(exc))


def _slug(text: str, max_len: int = 40) -> str:
    s = re.sub(r"[^A-Za-z0-9._-]+", "_", (text or "").strip()).strip("._-")
    return (s or "general")[:max_len]


def _is_safe_arg_token(value: str) -> bool:
    if not value or value.startswith("-"):
        return False
    return not any(ch in value for ch in ("\x00", "\n", "\r"))


def _validate_filename(filename: str) -> tuple[str | None, str]:
    raw = (filename or "").strip()
    if not raw:
        return None, "filename is required"
    if any(ch in raw for ch in ("/", "\\", "\x00", "\n", "\r", ":")):
        return None, f"Invalid filename (path separators and control characters are not allowed): {filename!r}"
    if raw in (".", "..") or ".." in raw or raw.startswith("-"):
        return None, f"Invalid filename: {filename!r}"
    return raw, ""


def _validate_bucket(bucket: str, default: str = "outbox") -> tuple[str | None, str]:
    val = (bucket or default).strip().lower()
    if val not in VALID_BUCKETS:
        return None, f"Invalid bucket {bucket!r}. Must be one of: {', '.join(VALID_BUCKETS)}"
    return val, ""


def _validate_extension(filename: str, cfg: dict[str, Any]) -> tuple[bool, str]:
    allowed = cfg.get("allowed_extensions")
    if not allowed:
        return True, ""
    norm_allowed = {str(ext).strip().lower() for ext in allowed if str(ext).strip()}
    suffix = Path(filename).suffix.lower()
    if suffix not in norm_allowed:
        return False, f"File extension {suffix or '(none)'!r} is not allowed. Allowed: {sorted(norm_allowed)}"
    return True, ""


def _resolve_remote(cfg: dict[str, Any], remote: str = "") -> tuple[str | None, dict[str, Any] | None, str]:
    remotes_map = cfg.get("remotes") if isinstance(cfg.get("remotes"), dict) else {}
    chosen = (remote or cfg.get("default_remote") or "").strip().rstrip(":")
    if not chosen:
        if len(remotes_map) == 1:
            chosen = next(iter(remotes_map.keys()))
        else:
            return None, None, "remote is required (no default_remote configured in drive_bridge)"
    if chosen in remotes_map:
        rcfg = remotes_map[chosen]
        if not isinstance(rcfg, dict):
            return None, None, f"Invalid drive_bridge configuration for remote {chosen!r}"
        return chosen, rcfg, ""

    needle = chosen.lower()
    needle_label = trim_gmail_label(chosen).lower()
    for name, rcfg in remotes_map.items():
        if not isinstance(rcfg, dict):
            continue
        candidates = {
            name.lower(),
            str(rcfg.get("alias") or "").strip().lower(),
            str(rcfg.get("account_email") or "").strip().lower(),
            str(rcfg.get("account_label") or "").strip().lower(),
            trim_gmail_label(str(rcfg.get("account_email") or "")).lower(),
        }
        candidates.discard("")
        if needle in candidates or (needle_label and needle_label in candidates):
            return name, rcfg, ""

    return None, None, (
        f"Remote {chosen!r} is not configured in drive_bridge.remotes. "
        "Run drive_bridge(mode='setup_folders', remote=...) first."
    )


def _remote_spec(remote_name: str, remote_cfg: dict[str, Any], bucket: str, filename: str = "") -> tuple[str, list[str]]:
    clean_remote = remote_name.strip().rstrip(":")
    if not _is_safe_arg_token(clean_remote) or ":" in clean_remote:
        raise ValueError(f"Invalid rclone remote name: {remote_name!r}")

    subfolders = remote_cfg.get("subfolders") if isinstance(remote_cfg.get("subfolders"), dict) else {}
    sub = str(subfolders.get(bucket, bucket)).strip().strip("/")
    if not _is_safe_arg_token(sub) or ".." in sub:
        raise ValueError(f"Invalid bucket subfolder: {sub!r}")

    root_id = str(remote_cfg.get("root_folder_id") or "").strip()
    if root_id and not _is_safe_arg_token(root_id):
        raise ValueError(f"Invalid root_folder_id: {root_id!r}")

    folder = str(remote_cfg.get("folder_name") or DEFAULT_BRIDGE_FOLDER).strip().strip("/")
    if not root_id and (not _is_safe_arg_token(folder) or ".." in folder):
        raise ValueError(f"Invalid folder_name: {folder!r}")

    flags = list(_RCLONE_COMMON_FLAGS)
    if root_id:
        flags.extend(["--drive-root-folder-id", root_id])
        rel = f"{sub}/{filename}" if filename else sub
    else:
        rel = f"{folder}/{sub}/{filename}" if filename else f"{folder}/{sub}"

    return f"{clean_remote}:{rel}", flags


def _resolve_allowed_local_path(
    local_path: str,
    expect_dir: bool = False,
    allowed_roots: list[Path] | None = None,
    root_dir: Path | None = None,
) -> tuple[Path | None, str]:
    if not (local_path or "").strip():
        return None, "local_path is required"
    try:
        target = Path(local_path).expanduser().resolve()
    except Exception as exc:
        return None, f"Invalid local_path: {exc}"

    base_root = (root_dir or ROOT).resolve()
    if allowed_roots is not None:
        roots = [p.resolve() for p in allowed_roots]
    else:
        roots = [
            *(p.resolve() for p in get_allowed_folders()),
            CANVASES_DIR.resolve(),
            (base_root / "data" / "mcp_uploads").resolve(),
        ]

    if not any(target == r or target.is_relative_to(r) for r in roots):
        return None, "local_path must be inside configured allowed_folders, canvases, or data/mcp_uploads"
    if not target.exists():
        return None, f"local_path not found: {local_path}"
    if expect_dir and not target.is_dir():
        return None, f"local_path must be a directory when zip_folder=true: {local_path}"
    if not expect_dir and not target.is_file():
        return None, f"local_path must be a file (or pass zip_folder=true for a directory): {local_path}"
    return target, ""


def _list_available_rclone_remotes(runner: Callable) -> list[str]:
    try:
        res = runner([_rclone_bin(), "listremotes"], timeout=15)
        if res.returncode != 0:
            return []
        return [line.strip().rstrip(":") for line in (res.stdout or "").splitlines() if line.strip()]
    except Exception:
        return []


def _lookup_drive_file_id(spec: str, flags: list[str], runner: Callable) -> str:
    try:
        ls_res = runner([_rclone_bin(), "lsjson", *flags, "--", spec], timeout=30)
        if ls_res.returncode == 0:
            items = json.loads(ls_res.stdout or "[]")
            if isinstance(items, list) and items:
                return str(items[0].get("ID") or "")
    except Exception:
        pass
    return ""


def _zip_directory_to_temp(src_dir: Path, tmp_dir: Path, zip_name: str, max_bytes: int) -> tuple[Path | None, str]:
    out_zip = tmp_dir / zip_name
    total_written = 0
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for dirpath, dirnames, filenames in os.walk(src_dir):
            dirnames[:] = [d for d in dirnames if d not in _ZIP_SKIP_DIRS]
            for fn in filenames:
                fp = Path(dirpath) / fn
                if fp.is_symlink():
                    continue
                rel = fp.relative_to(src_dir).as_posix()
                zf.write(fp, arcname=rel)
                total_written = out_zip.stat().st_size
                if total_written > max_bytes:
                    return None, f"Generated ZIP exceeds max_file_mb limit ({max_bytes} bytes)"
    if out_zip.stat().st_size > max_bytes:
        return None, f"Generated ZIP exceeds max_file_mb limit ({max_bytes} bytes)"
    return out_zip, ""


def list_bridge_remotes(
    cfg: dict[str, Any] | None = None,
    runner: Callable | None = None,
    account_lookup: Callable[[], dict[str, dict[str, str]]] | None = None,
) -> dict[str, Any]:
    """List configured drive_bridge remotes and any detected rclone remotes with Google account emails."""
    bridge_cfg = cfg if cfg is not None else get_drive_bridge_config()
    run = runner or _default_runner
    if account_lookup is not None:
        accounts = account_lookup() or {}
    elif runner is None:
        accounts = get_rclone_drive_accounts(_rclone_bin())
    else:
        accounts = {}

    remotes_map = bridge_cfg.get("remotes") if isinstance(bridge_cfg.get("remotes"), dict) else {}
    configured = []
    for name, rcfg in remotes_map.items():
        if not isinstance(rcfg, dict):
            continue
        live_acct = accounts.get(name) or {}
        email = str(live_acct.get("email") or rcfg.get("account_email") or "").strip()
        label = str(live_acct.get("label") or rcfg.get("account_label") or trim_gmail_label(email)).strip()
        display_name = str(live_acct.get("display_name") or rcfg.get("display_name") or "").strip()
        configured.append({
            "remote": name,
            "alias": str(rcfg.get("alias") or "").strip(),
            "account_email": email,
            "account_label": label,
            "display_name": display_name,
            "folder_name": rcfg.get("folder_name") or DEFAULT_BRIDGE_FOLDER,
            "has_root_folder_id": bool((rcfg.get("root_folder_id") or "").strip()),
            "root_folder_id": rcfg.get("root_folder_id") or "",
            "subfolders": rcfg.get("subfolders") or {b: b for b in VALID_BUCKETS},
            "is_default": name == (bridge_cfg.get("default_remote") or ""),
        })
    detected = _list_available_rclone_remotes(run)
    unconfigured = [r for r in detected if r not in remotes_map]
    unconfigured_details = []
    for r in unconfigured:
        info = accounts.get(r) or {}
        email = str(info.get("email") or "").strip()
        unconfigured_details.append({
            "remote": r,
            "account_email": email,
            "account_label": str(info.get("label") or trim_gmail_label(email)).strip(),
            "display_name": str(info.get("display_name") or "").strip(),
        })
    return {
        "ok": True,
        "enabled": bool(bridge_cfg.get("enabled", False)),
        "default_remote": bridge_cfg.get("default_remote") or "",
        "max_file_mb": int(bridge_cfg.get("max_file_mb") or 200),
        "allowed_extensions": list(bridge_cfg.get("allowed_extensions") or []),
        "configured_remotes": configured,
        "unconfigured_rclone_remotes": unconfigured,
        "unconfigured_rclone_details": unconfigured_details,
    }


def setup_bridge_folders(
    remote: str,
    folder_name: str = DEFAULT_BRIDGE_FOLDER,
    root_folder_id: str = "",
    set_default: bool = False,
    alias: str = "",
    cfg: dict[str, Any] | None = None,
    save_fn: Callable[[dict[str, Any]], None] | None = None,
    runner: Callable | None = None,
    account_lookup: Callable[[], dict[str, dict[str, str]]] | None = None,
) -> dict[str, Any]:
    """Create inbox/outbox/images bridge folders on a remote and register it in config.json."""
    clean_remote = (remote or "").strip().rstrip(":")
    if not _is_safe_arg_token(clean_remote) or ":" in clean_remote:
        return {"ok": False, "error": f"Invalid remote name: {remote!r}"}

    clean_folder = (folder_name or DEFAULT_BRIDGE_FOLDER).strip().strip("/")
    clean_root_id = (root_folder_id or "").strip()
    if clean_root_id and not _is_safe_arg_token(clean_root_id):
        return {"ok": False, "error": f"Invalid root_folder_id: {root_folder_id!r}"}
    if not clean_root_id and (not _is_safe_arg_token(clean_folder) or ".." in clean_folder):
        return {"ok": False, "error": f"Invalid folder_name: {folder_name!r}"}

    run = runner or _default_runner
    temp_rcfg = {
        "folder_name": clean_folder,
        "root_folder_id": clean_root_id,
        "subfolders": {b: b for b in VALID_BUCKETS},
    }

    created_paths: list[str] = []
    for bucket in VALID_BUCKETS:
        spec, flags = _remote_spec(clean_remote, temp_rcfg, bucket)
        res = run([_rclone_bin(), "mkdir", *flags, "--", spec], timeout=60)
        if res.returncode != 0:
            err = (res.stderr or res.stdout or "rclone mkdir failed").strip()[:400]
            return {"ok": False, "error": f"Failed to create {spec}: {err}"}
        created_paths.append(spec)

    # Try to discover the folder's Drive ID so future calls can jail to --drive-root-folder-id
    resolved_root_id = clean_root_id
    if not resolved_root_id:
        try:
            parts = [p for p in clean_folder.replace("\\", "/").split("/") if p]
            parent_spec = f"{clean_remote}:{'/'.join(parts[:-1])}" if len(parts) > 1 else f"{clean_remote}:"
            leaf_name = parts[-1] if parts else clean_folder
            ls_res = run(
                [_rclone_bin(), "lsjson", "--dirs-only", *_RCLONE_COMMON_FLAGS, "--", parent_spec],
                timeout=30,
            )
            if ls_res.returncode == 0:
                for entry in json.loads(ls_res.stdout or "[]"):
                    if isinstance(entry, dict) and entry.get("Name") == leaf_name and entry.get("ID"):
                        resolved_root_id = str(entry["ID"])
                        break
        except Exception:
            pass

    temp_rcfg["root_folder_id"] = resolved_root_id

    if account_lookup is not None:
        acct_info = (account_lookup() or {}).get(clean_remote) or {}
    elif runner is None:
        acct_info = get_rclone_drive_accounts(_rclone_bin()).get(clean_remote) or {}
    else:
        acct_info = {}

    acct_email = str(acct_info.get("email") or "").strip()
    acct_label = str(acct_info.get("label") or trim_gmail_label(acct_email)).strip()
    acct_display = str(acct_info.get("display_name") or "").strip()
    clean_alias = (alias or "").strip()
    if acct_email:
        temp_rcfg["account_email"] = acct_email
    if acct_label:
        temp_rcfg["account_label"] = acct_label
    if acct_display:
        temp_rcfg["display_name"] = acct_display
    if clean_alias:
        temp_rcfg["alias"] = clean_alias

    if cfg is not None:
        full_cfg = cfg
    else:
        full_cfg = load_config()
    bridge = full_cfg.setdefault("drive_bridge", {})
    bridge["enabled"] = True
    remotes_map = bridge.setdefault("remotes", {})
    remotes_map[clean_remote] = temp_rcfg
    if set_default or not bridge.get("default_remote"):
        bridge["default_remote"] = clean_remote

    persist = save_fn or save_config
    persist(full_cfg)

    return {
        "ok": True,
        "remote": clean_remote,
        "alias": clean_alias,
        "account_email": acct_email,
        "account_label": acct_label,
        "display_name": acct_display,
        "folder_name": clean_folder,
        "root_folder_id": resolved_root_id,
        "created": created_paths,
        "default_remote": bridge.get("default_remote"),
    }


def list_bridge_files(
    remote: str = "",
    bucket: str = "inbox",
    cfg: dict[str, Any] | None = None,
    runner: Callable | None = None,
) -> dict[str, Any]:
    """List files inside a remote's bridge bucket (inbox, outbox, or images)."""
    bridge_cfg = cfg if cfg is not None else get_drive_bridge_config()
    bkt, berr = _validate_bucket(bucket, default="inbox")
    if berr or not bkt:
        return {"ok": False, "error": berr}
    rem_name, rem_cfg, rerr = _resolve_remote(bridge_cfg, remote)
    if rerr or not rem_name or rem_cfg is None:
        return {"ok": False, "error": rerr}

    spec, flags = _remote_spec(rem_name, rem_cfg, bkt)
    run = runner or _default_runner
    res = run([_rclone_bin(), "lsjson", "--files-only", *flags, "--", spec], timeout=60)
    if res.returncode != 0:
        return {"ok": False, "error": (res.stderr or res.stdout or "rclone lsjson failed").strip()[:400]}

    try:
        raw_items = json.loads(res.stdout or "[]")
    except Exception as exc:
        return {"ok": False, "error": f"Failed to parse rclone lsjson output: {exc}"}

    files = []
    for item in raw_items if isinstance(raw_items, list) else []:
        if not isinstance(item, dict) or item.get("IsDir"):
            continue
        fid = str(item.get("ID") or "")
        files.append({
            "name": str(item.get("Name") or ""),
            "size": int(item.get("Size") or 0),
            "mod_time": str(item.get("ModTime") or ""),
            "mime_type": str(item.get("MimeType") or ""),
            "drive_id": fid,
            "drive_url": f"https://drive.google.com/file/d/{fid}/view" if fid else "",
        })
    return {
        "ok": True,
        "remote": rem_name,
        "bucket": bkt,
        "count": len(files),
        "files": files,
    }


def push_to_drive(
    local_path: str,
    remote: str = "",
    bucket: str = "outbox",
    zip_folder: bool = False,
    filename: str = "",
    cfg: dict[str, Any] | None = None,
    allowed_roots: list[Path] | None = None,
    root_dir: Path | None = None,
    runner: Callable | None = None,
) -> dict[str, Any]:
    """Upload an allowlisted local ZIP or image (or zipped folder) into a remote's bridge bucket."""
    bridge_cfg = cfg if cfg is not None else get_drive_bridge_config()
    bkt, berr = _validate_bucket(bucket, default="outbox")
    if berr or not bkt:
        return {"ok": False, "error": berr}
    rem_name, rem_cfg, rerr = _resolve_remote(bridge_cfg, remote)
    if rerr or not rem_name or rem_cfg is None:
        return {"ok": False, "error": rerr}

    src_path, perr = _resolve_allowed_local_path(
        local_path,
        expect_dir=bool(zip_folder),
        allowed_roots=allowed_roots,
        root_dir=root_dir,
    )
    if perr or src_path is None:
        return {"ok": False, "error": perr}

    max_mb = int(bridge_cfg.get("max_file_mb") or 200)
    max_bytes = max_mb * 1024 * 1024
    run = runner or _default_runner

    tmp_ctx = None
    try:
        if zip_folder:
            target_name = filename.strip() if filename.strip() else f"{src_path.name}.zip"
            if not target_name.lower().endswith(".zip"):
                target_name += ".zip"
            safe_name, ferr = _validate_filename(target_name)
            if ferr or not safe_name:
                return {"ok": False, "error": ferr}
            ext_ok, ext_err = _validate_extension(safe_name, bridge_cfg)
            if not ext_ok:
                return {"ok": False, "error": ext_err}
            tmp_ctx = tempfile.TemporaryDirectory(prefix="cc_bridge_zip_")
            upload_path, zerr = _zip_directory_to_temp(src_path, Path(tmp_ctx.name), safe_name, max_bytes)
            if zerr or upload_path is None:
                return {"ok": False, "error": zerr}
        else:
            target_name = filename.strip() if filename.strip() else src_path.name
            safe_name, ferr = _validate_filename(target_name)
            if ferr or not safe_name:
                return {"ok": False, "error": ferr}
            ext_ok, ext_err = _validate_extension(safe_name, bridge_cfg)
            if not ext_ok:
                return {"ok": False, "error": ext_err}
            size_bytes = src_path.stat().st_size
            if size_bytes > max_bytes:
                return {"ok": False, "error": f"File exceeds max_file_mb limit ({max_mb} MB)"}
            upload_path = src_path

        dest, flags = _remote_spec(rem_name, rem_cfg, bkt, safe_name)
        res = run([_rclone_bin(), "copyto", *flags, "--", str(upload_path), dest], timeout=300)
        if res.returncode != 0:
            return {"ok": False, "error": (res.stderr or res.stdout or "rclone copyto failed").strip()[:400]}

        file_id = _lookup_drive_file_id(dest, flags, run)
        return {
            "ok": True,
            "remote": rem_name,
            "bucket": bkt,
            "filename": safe_name,
            "size": upload_path.stat().st_size,
            "zipped_from_dir": bool(zip_folder),
            "drive_id": file_id,
            "drive_url": f"https://drive.google.com/file/d/{file_id}/view" if file_id else "",
        }
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


def pull_from_drive(
    remote: str = "",
    filename: str = "",
    bucket: str = "inbox",
    project_name: str = "",
    register_zip: bool = True,
    con: Any = None,
    root_dir: Path | None = None,
    cfg: dict[str, Any] | None = None,
    runner: Callable | None = None,
) -> dict[str, Any]:
    """Download a ZIP or image from a remote's bridge bucket into local data/mcp_uploads/."""
    bridge_cfg = cfg if cfg is not None else get_drive_bridge_config()
    bkt, berr = _validate_bucket(bucket, default="inbox")
    if berr or not bkt:
        return {"ok": False, "error": berr}
    rem_name, rem_cfg, rerr = _resolve_remote(bridge_cfg, remote)
    if rerr or not rem_name or rem_cfg is None:
        return {"ok": False, "error": rerr}
    safe_name, ferr = _validate_filename(filename)
    if ferr or not safe_name:
        return {"ok": False, "error": ferr}
    ext_ok, ext_err = _validate_extension(safe_name, bridge_cfg)
    if not ext_ok:
        return {"ok": False, "error": ext_err}

    base_root = (root_dir or ROOT).resolve()
    tmp_root = base_root / "data" / "tmp_bridge"
    tmp_root.mkdir(parents=True, exist_ok=True)
    max_mb = int(bridge_cfg.get("max_file_mb") or 200)
    max_bytes = max_mb * 1024 * 1024
    run = runner or _default_runner

    src_spec, flags = _remote_spec(rem_name, rem_cfg, bkt, safe_name)
    tmp_dir = Path(tempfile.mkdtemp(prefix="pull_", dir=str(tmp_root)))
    try:
        local_tmp = tmp_dir / safe_name
        res = run([_rclone_bin(), "copyto", *flags, "--", src_spec, str(local_tmp)], timeout=300)
        if res.returncode != 0:
            return {"ok": False, "error": (res.stderr or res.stdout or "rclone copyto failed").strip()[:400]}
        if not local_tmp.exists():
            return {"ok": False, "error": f"Download succeeded but file was not written: {safe_name}"}

        size_bytes = local_tmp.stat().st_size
        if size_bytes > max_bytes:
            return {"ok": False, "error": f"Downloaded file exceeds max_file_mb limit ({max_mb} MB)"}

        if safe_name.lower().endswith(".zip") and register_zip and con is not None:
            from .arm_organize import upload_zip_artifact
            reg = upload_zip_artifact(
                con,
                base_root,
                filename=safe_name,
                source_path=str(local_tmp),
                project_name=project_name or "drive_bridge",
                max_zip_mb=max_mb,
                max_uncompressed_mb=max(60, max_mb * 3),
            )
            if isinstance(reg, dict) and reg.get("error"):
                return {"ok": False, "error": reg["error"]}
            return {
                "ok": True,
                "remote": rem_name,
                "bucket": bkt,
                "filename": safe_name,
                "size": size_bytes,
                "registered_zip": True,
                "artifact": reg,
            }

        proj_slug = _slug(project_name or "drive_bridge", max_len=36)
        dest_dir = base_root / "data" / "mcp_uploads" / proj_slug
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest_file = dest_dir / safe_name
        shutil.copy2(local_tmp, dest_file)
        h = hashlib.sha256()
        with dest_file.open("rb") as _fh:
            for _chunk in iter(lambda: _fh.read(1024 * 1024), b""):
                h.update(_chunk)
        sha256 = h.hexdigest()
        return {
            "ok": True,
            "remote": rem_name,
            "bucket": bkt,
            "filename": safe_name,
            "size": size_bytes,
            "sha256": sha256,
            "local_path": str(dest_file),
            "registered_zip": False,
        }
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def transfer_between_drives(
    from_remote: str,
    to_remote: str,
    filename: str,
    from_bucket: str = "outbox",
    to_bucket: str = "inbox",
    root_dir: Path | None = None,
    cfg: dict[str, Any] | None = None,
    runner: Callable | None = None,
) -> dict[str, Any]:
    """Transfer a file between two configured Drive remotes via a safe local temp hop."""
    bridge_cfg = cfg if cfg is not None else get_drive_bridge_config()
    src_bkt, sberr = _validate_bucket(from_bucket, default="outbox")
    if sberr or not src_bkt:
        return {"ok": False, "error": f"from_bucket: {sberr}"}
    dst_bkt, dberr = _validate_bucket(to_bucket, default="inbox")
    if dberr or not dst_bkt:
        return {"ok": False, "error": f"to_bucket: {dberr}"}

    src_name, src_cfg, serr = _resolve_remote(bridge_cfg, from_remote)
    if serr or not src_name or src_cfg is None:
        return {"ok": False, "error": f"from_remote: {serr}"}
    dst_name, dst_cfg, derr = _resolve_remote(bridge_cfg, to_remote)
    if derr or not dst_name or dst_cfg is None:
        return {"ok": False, "error": f"to_remote: {derr}"}

    safe_name, ferr = _validate_filename(filename)
    if ferr or not safe_name:
        return {"ok": False, "error": ferr}
    ext_ok, ext_err = _validate_extension(safe_name, bridge_cfg)
    if not ext_ok:
        return {"ok": False, "error": ext_err}

    base_root = (root_dir or ROOT).resolve()
    tmp_root = base_root / "data" / "tmp_bridge"
    tmp_root.mkdir(parents=True, exist_ok=True)
    max_mb = int(bridge_cfg.get("max_file_mb") or 200)
    max_bytes = max_mb * 1024 * 1024
    run = runner or _default_runner

    src_spec, src_flags = _remote_spec(src_name, src_cfg, src_bkt, safe_name)
    dst_spec, dst_flags = _remote_spec(dst_name, dst_cfg, dst_bkt, safe_name)

    tmp_dir = Path(tempfile.mkdtemp(prefix="xfer_", dir=str(tmp_root)))
    try:
        local_hop = tmp_dir / safe_name
        dl_res = run([_rclone_bin(), "copyto", *src_flags, "--", src_spec, str(local_hop)], timeout=300)
        if dl_res.returncode != 0:
            return {"ok": False, "error": f"Download from {src_name} failed: {(dl_res.stderr or dl_res.stdout).strip()[:300]}"}
        if not local_hop.exists():
            return {"ok": False, "error": f"Temp hop file missing after download from {src_name}"}

        size_bytes = local_hop.stat().st_size
        if size_bytes > max_bytes:
            return {"ok": False, "error": f"File exceeds max_file_mb limit ({max_mb} MB)"}

        ul_res = run([_rclone_bin(), "copyto", *dst_flags, "--", str(local_hop), dst_spec], timeout=300)
        if ul_res.returncode != 0:
            return {"ok": False, "error": f"Upload to {dst_name} failed: {(ul_res.stderr or ul_res.stdout).strip()[:300]}"}

        file_id = _lookup_drive_file_id(dst_spec, dst_flags, run)
        return {
            "ok": True,
            "from_remote": src_name,
            "from_bucket": src_bkt,
            "to_remote": dst_name,
            "to_bucket": dst_bkt,
            "filename": safe_name,
            "size": size_bytes,
            "drive_id": file_id,
            "drive_url": f"https://drive.google.com/file/d/{file_id}/view" if file_id else "",
        }
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def delete_bridge_file(
    remote: str = "",
    filename: str = "",
    bucket: str = "outbox",
    cfg: dict[str, Any] | None = None,
    runner: Callable | None = None,
) -> dict[str, Any]:
    """Delete a single file strictly inside a configured bridge bucket."""
    bridge_cfg = cfg if cfg is not None else get_drive_bridge_config()
    bkt, berr = _validate_bucket(bucket, default="outbox")
    if berr or not bkt:
        return {"ok": False, "error": berr}
    rem_name, rem_cfg, rerr = _resolve_remote(bridge_cfg, remote)
    if rerr or not rem_name or rem_cfg is None:
        return {"ok": False, "error": rerr}
    safe_name, ferr = _validate_filename(filename)
    if ferr or not safe_name:
        return {"ok": False, "error": ferr}

    spec, flags = _remote_spec(rem_name, rem_cfg, bkt, safe_name)
    run = runner or _default_runner
    res = run([_rclone_bin(), "deletefile", *flags, "--", spec], timeout=60)
    if res.returncode != 0:
        return {"ok": False, "error": (res.stderr or res.stdout or "rclone deletefile failed").strip()[:400]}
    return {
        "ok": True,
        "deleted": True,
        "remote": rem_name,
        "bucket": bkt,
        "filename": safe_name,
    }


def dispatch_drive_bridge(
    mode: str,
    args: dict[str, Any],
    con: Any = None,
    root_dir: Path | None = None,
) -> dict[str, Any]:
    """Single MCP dispatcher for the drive_bridge tool."""
    m = (mode or "list_remotes").strip().lower()
    if m == "list_remotes":
        return list_bridge_remotes()
    if m == "setup_folders":
        return setup_bridge_folders(
            remote=str(args.get("remote") or ""),
            folder_name=str(args.get("folder_name") or DEFAULT_BRIDGE_FOLDER),
            root_folder_id=str(args.get("root_folder_id") or ""),
            set_default=bool(args.get("set_default", False)),
            alias=str(args.get("alias") or ""),
        )
    if m == "list_files":
        return list_bridge_files(
            remote=str(args.get("remote") or ""),
            bucket=str(args.get("bucket") or "inbox"),
        )
    if m == "push":
        return push_to_drive(
            local_path=str(args.get("local_path") or ""),
            remote=str(args.get("remote") or ""),
            bucket=str(args.get("bucket") or "outbox"),
            zip_folder=bool(args.get("zip_folder", False)),
            filename=str(args.get("filename") or ""),
            root_dir=root_dir,
        )
    if m == "pull":
        return pull_from_drive(
            remote=str(args.get("remote") or ""),
            filename=str(args.get("filename") or ""),
            bucket=str(args.get("bucket") or "inbox"),
            project_name=str(args.get("project_name") or ""),
            register_zip=bool(args.get("register_zip", True)),
            con=con,
            root_dir=root_dir,
        )
    if m == "transfer":
        return transfer_between_drives(
            from_remote=str(args.get("from_remote") or ""),
            to_remote=str(args.get("to_remote") or ""),
            filename=str(args.get("filename") or ""),
            from_bucket=str(args.get("from_bucket") or "outbox"),
            to_bucket=str(args.get("to_bucket") or "inbox"),
            root_dir=root_dir,
        )
    if m == "delete":
        return delete_bridge_file(
            remote=str(args.get("remote") or ""),
            filename=str(args.get("filename") or ""),
            bucket=str(args.get("bucket") or "outbox"),
        )
    return {
        "ok": False,
        "error": f"Unknown drive_bridge mode: {mode!r}. Use list_remotes, setup_folders, list_files, push, pull, transfer, or delete.",
    }
