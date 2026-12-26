"""
Configuration manager for Chat Context:
Handles optional cloud synchronization settings (Google Drive via rclone and Git auto-backup)
for both Canvases and Chat conversations.
"""
import copy
import json
import os
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Dict

from .db import DATA_ROOT, ROOT, get_data_root

CONFIG_PATH = DATA_ROOT / "config.json"
EXAMPLE_CONFIG_PATH = ROOT / "config.example.json"
_CONFIG_LOCK = threading.Lock()
_CONFIG_CACHE_KEY: tuple[str, int, int] | None = None
_CONFIG_CACHE_VAL: Dict[str, Any] | None = None

DEFAULT_CONFIG: Dict[str, Any] = {
    "allowed_folders": [],
    "allowed_extension_ids": [],
    "separate_canvases_db": False,
    "enable_local_plugins": False,
    "search_backend": "fractal_v7_pdx74_simd",  # "fractal_v7_pdx74_simd" | "fractal_v7_iongates" | "fractal_int8" | "fractal_pdx74" | "legacy"
    "git_sync": {
        "enabled": False,
        "remote": "origin",
        "branch": "main",
        "repo_url": ""
    },
    "gdrive_sync": {
        "enabled": False,
        "rclone_remote": "gdrive",
        "folder_name": "Canvases",
        "root_folder_id": ""
    },
    "chat_git_sync": {
        "enabled": False,
        "remote": "origin",
        "branch": "main",
        "repo_url": "",
        "export_dir": "exports/chats"
    },
    "chat_gdrive_sync": {
        "enabled": False,
        "rclone_remote": "gdrive",
        "folder_name": "AI_Chats",
        "root_folder_id": "",
        "export_dir": "exports/chats"
    },
    "drive_bridge": {
        "enabled": False,
        "default_remote": "",
        "max_file_mb": 200,
        "allowed_extensions": [".zip", ".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg", ".pdf"],
        "remotes": {}
    }
}


def load_config() -> Dict[str, Any]:
    """Loads configuration from config.json, merging with safe defaults (mtime/size-cached)."""
    global _CONFIG_CACHE_KEY, _CONFIG_CACHE_VAL
    with _CONFIG_LOCK:
        try:
            st = CONFIG_PATH.stat()
            cache_key = (str(CONFIG_PATH), st.st_mtime_ns, st.st_size)
        except OSError:
            _CONFIG_CACHE_KEY = None
            _CONFIG_CACHE_VAL = None
            return copy.deepcopy(DEFAULT_CONFIG)

        if _CONFIG_CACHE_KEY == cache_key and _CONFIG_CACHE_VAL is not None:
            return copy.deepcopy(_CONFIG_CACHE_VAL)

        cfg = copy.deepcopy(DEFAULT_CONFIG)
        try:
            user_cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig"))
            if isinstance(user_cfg, dict):
                for k, v in user_cfg.items():
                    if k in cfg and isinstance(cfg[k], dict):
                        if isinstance(v, dict):
                            cfg[k].update(v)
                    else:
                        cfg[k] = v
            else:
                raise ValueError(f"Expected JSON object in {CONFIG_PATH}, got {type(user_cfg).__name__}")
            _CONFIG_CACHE_KEY = cache_key
            _CONFIG_CACHE_VAL = copy.deepcopy(cfg)
        except Exception as e:
            _CONFIG_CACHE_KEY = None
            _CONFIG_CACHE_VAL = None
            print(f"[config] Warning: Failed to parse {CONFIG_PATH}: {e}", file=sys.stderr, flush=True)
            bak_path = CONFIG_PATH.with_name(f"{CONFIG_PATH.name}.bak")
            try:
                shutil.copy2(CONFIG_PATH, bak_path)
            except OSError as bak_err:
                print(f"[config] Warning: Failed to back up corrupt {CONFIG_PATH}: {bak_err}", file=sys.stderr, flush=True)
        return cfg


def save_config(cfg: Dict[str, Any]) -> None:
    """Atomically saves updated configuration to config.json."""
    global _CONFIG_CACHE_KEY, _CONFIG_CACHE_VAL
    with _CONFIG_LOCK:
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(cfg, indent=2)
        fd, tmp_name = tempfile.mkstemp(prefix=".config_", suffix=".tmp", dir=str(CONFIG_PATH.parent))
        fd_closed = False
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                fd_closed = True
                f.write(payload)
                f.flush()
                os.fsync(f.fileno())
            max_attempts = 5 if os.name == "nt" else 1
            for attempt in range(max_attempts):
                try:
                    os.replace(tmp_name, CONFIG_PATH)
                    break
                except PermissionError:
                    if attempt + 1 >= max_attempts:
                        raise
                    time.sleep(0.015 * (attempt + 1))
            _CONFIG_CACHE_KEY = None
            _CONFIG_CACHE_VAL = None
        except Exception:
            if not fd_closed:
                try:
                    os.close(fd)
                except OSError:
                    pass
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise


def _get_section(name: str) -> Dict[str, Any]:
    val = load_config().get(name)
    if isinstance(val, dict):
        return val
    return dict(DEFAULT_CONFIG[name])


def get_git_config() -> Dict[str, Any]:
    return _get_section("git_sync")


def get_gdrive_config() -> Dict[str, Any]:
    return _get_section("gdrive_sync")


def get_chat_git_config() -> Dict[str, Any]:
    return _get_section("chat_git_sync")


def get_chat_gdrive_config() -> Dict[str, Any]:
    return _get_section("chat_gdrive_sync")


def get_drive_bridge_config() -> Dict[str, Any]:
    return _get_section("drive_bridge")


def get_allowed_folders() -> list[Path]:
    """Return resolved read-only allowlisted folders for local file/zip serving."""
    cfg = load_config()
    raw = cfg.get("allowed_folders") or []
    roots: list[Path] = []
    seen: set[str] = set()
    candidates = list(raw) if isinstance(raw, list) else []
    # Always include local data/exports, canvases, and configured canvases_dir if they exist
    base_dir = CONFIG_PATH.parent
    candidates.extend([str(base_dir / "data" / "exports"), str(base_dir / "canvases")])
    if cfg.get("canvases_dir"):
        candidates.append(str(cfg["canvases_dir"]))
    for item in candidates:
        if not item:
            continue
        try:
            p = Path(str(item)).expanduser().resolve()
        except Exception:
            continue
        key = os.path.normcase(str(p))
        if key not in seen and p.exists() and p.is_dir():
            seen.add(key)
            roots.append(p)
    return roots


def get_search_backend() -> str:
    val = str(load_config().get("search_backend") or "fractal_v7_pdx74_simd").strip().lower()
    valid = ("fractal_v7_pdx74_simd", "fractal_v7_iongates", "fractal_int8", "fractal_pdx74", "legacy")
    return val if val in valid else "fractal_v7_pdx74_simd"
