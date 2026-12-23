"""
Background debounced cloud sync worker for Canvases:
1. Git: commits and pushes chat_context/canvases/ to configured remote/branch.
2. Google Drive: copies chat_context/canvases/ to configured rclone remote as native Google Docs.
Settings are loaded dynamically from config.json via ctx.config.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from .config import get_git_config, get_gdrive_config
from .sync_setup_helper import resolve_tool
from .db import CANVASES_DIR, DATA_ROOT, ROOT

SYNC_DELAY = 180  # seconds of quiet after auto-edits before batch-pushing to Git/Drive
MAX_WORKING_FILES = 10  # keep copies of the last 10 working canvases cached locally
BATCH_FLUSH_COUNT = 5   # auto-flush if 5+ dirty working files accumulate
GDOCS_STAGING_DIR = DATA_ROOT / "drawing_board" / "gdocs_staging"
WORKING_CACHE_DIR = DATA_ROOT / "data" / "working_cache"
SYNC_QUEUE_PATH = DATA_ROOT / "data" / "sync_queue.json"
_SYNC_STATE_LOCK = threading.Lock()

_RCLONE_COMMON_FLAGS = [
    "--contimeout", "15s",
    "--timeout", "60s",
    "--retries", "1",
    "--low-level-retries", "1",
    "--tpslimit", "1",
    "--tpslimit-burst", "1",
    "--drive-pacer-min-sleep", "1000ms",
    "--drive-pacer-burst", "3",
]


def _run_quiet(cmd, **kwargs):
    """Run subprocess without flashing a console window on Windows."""
    creationflags = kwargs.pop("creationflags", 0)
    if sys.platform == "win32":
        creationflags |= getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.run(cmd, creationflags=creationflags, **kwargs)


def _atomic_write_json(path: Path, payload: dict) -> None:
    """Atomically write JSON to disk via temp file + os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.stem}_", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2, ensure_ascii=False)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _build_rclone_copyto_cmd(
    src: Path,
    dest: str,
    root_folder_id: str = "",
    import_docx: bool = False,
) -> list[str]:
    if dest.startswith("-") or any(ch in dest for ch in ("\x00", "\n", "\r")):
        raise ValueError(f"Invalid rclone destination: {dest!r}")
    if root_folder_id and (root_folder_id.startswith("-") or any(ch in root_folder_id for ch in ("\x00", "\n", "\r"))):
        raise ValueError(f"Invalid root_folder_id: {root_folder_id!r}")
    cmd = [(resolve_tool("rclone") or "rclone"), "copyto"]
    if import_docx:
        cmd.extend(["--drive-import-formats", "docx"])
    cmd.extend(_RCLONE_COMMON_FLAGS)
    if root_folder_id:
        cmd.extend(["--drive-root-folder-id", root_folder_id])
    cmd.extend(["--", str(src), dest])
    return cmd


def _strip_frontmatter(raw_text: str) -> str:
    """Strip optional YAML frontmatter so cache and sync compute identical content hashes."""
    if raw_text.startswith("---"):
        return re.sub(r"^---\s*\n.*?\n---\s*\n+", "", raw_text, flags=re.S)
    return raw_text


class CanvasCloudSync:
    def __init__(self):
        self._timer = None
        self._rate_limit_timer = None
        self._lock = threading.Lock()
        self._changed_titles = set()
        self._changed_paths = set()
        self._pending_titles = set()
        self._pending_paths = set()
        self._synced_hashes: dict[str, dict[str, str]] = {"git": {}, "gdrive": {}}
        self._failed_paths: dict[str, dict[str, str]] = {"git": {}, "gdrive": {}}
        self._dirty_entries = {}
        self._rate_limit_until = 0.0
        self._is_syncing = False
        self.last_sync_time = None
        self.last_sync_status = "idle"
        self._load_state()

    def _load_state(self):
        """Loads persistent per-backend sync hashes and dirty working queue from disk."""
        try:
            if SYNC_QUEUE_PATH.exists():
                state = json.loads(SYNC_QUEUE_PATH.read_text(encoding="utf-8"))
                raw_hashes = state.get("synced_hashes") or {}
                if isinstance(raw_hashes, dict) and (
                    isinstance(raw_hashes.get("git"), dict) or isinstance(raw_hashes.get("gdrive"), dict)
                ):
                    self._synced_hashes = {
                        "git": dict(raw_hashes.get("git") or {}),
                        "gdrive": dict(raw_hashes.get("gdrive") or {}),
                    }
                elif isinstance(raw_hashes, dict):
                    # Migrate legacy flat map into gdrive hashes without poisoning git
                    self._synced_hashes = {"git": {}, "gdrive": dict(raw_hashes)}

                raw_failed = state.get("failed_paths") or {}
                if isinstance(raw_failed, dict) and (
                    isinstance(raw_failed.get("git"), dict) or isinstance(raw_failed.get("gdrive"), dict)
                ):
                    self._failed_paths = {
                        "git": dict(raw_failed.get("git") or {}),
                        "gdrive": dict(raw_failed.get("gdrive") or {}),
                    }

                self._dirty_entries = state.get("dirty") or {}
                for rel_p, info in self._dirty_entries.items():
                    title = info.get("title") or Path(rel_p).stem
                    self._failed_paths["git"].setdefault(rel_p, title)
                    self._failed_paths["gdrive"].setdefault(rel_p, title)
        except Exception as err:
            print(f"[canvas-sync] Warning loading sync queue: {err}", flush=True)

    def _save_state(self):
        """Persists sync hashes and dirty working queue to disk (caller holds _lock)."""
        try:
            payload = {
                "synced_hashes": self._synced_hashes,
                "failed_paths": self._failed_paths,
                "dirty": self._dirty_entries,
                "updated_at": time.time(),
            }
            _atomic_write_json(SYNC_QUEUE_PATH, payload)
        except Exception as err:
            print(f"[canvas-sync] Warning saving sync queue: {err}", flush=True)

    def _cache_working_file(self, canvas_title: str, rel_path: str):
        """Saves a working snapshot (rolling max MAX_WORKING_FILES) and records its content hash."""
        if not rel_path:
            return
        canvases_root = CANVASES_DIR.resolve()
        src = (canvases_root / rel_path).resolve()
        if not src.is_relative_to(canvases_root) or not src.exists():
            return
        try:
            raw_text = src.read_text(encoding="utf-8", errors="replace")
            clean_text = _strip_frontmatter(raw_text)
            content_hash = hashlib.sha1(clean_text.encode("utf-8", errors="replace")).hexdigest()

            WORKING_CACHE_DIR.mkdir(parents=True, exist_ok=True)
            path_key = hashlib.sha1(rel_path.encode("utf-8")).hexdigest()[:8]
            safe_stem = re.sub(r'[\\/*?:"<>|]', '_', src.stem)[:70].strip() or "canvas"
            cache_file = WORKING_CACHE_DIR / f"{path_key}_{safe_stem}.md"
            cache_file.write_text(raw_text, encoding="utf-8")

            self._dirty_entries[rel_path] = {
                "title": canvas_title,
                "sha1": content_hash,
                "cached_file": cache_file.name,
                "updated_at": time.time(),
            }

            # Prune rolling working cache to MAX_WORKING_FILES (10)
            cached = sorted(
                WORKING_CACHE_DIR.glob("*.md"),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            for stale in cached[MAX_WORKING_FILES:]:
                try:
                    stale.unlink(missing_ok=True)
                except Exception:
                    pass

            self._save_state()
        except Exception as err:
            print(f"[canvas-sync] Working cache error for '{canvas_title}': {err}", flush=True)

    def flush_on_startup(self):
        """Flushes any leftover dirty working files from a previous run shortly after startup."""
        with self._lock:
            if not self._dirty_entries:
                return
            titles = [v.get("title") or Path(p).stem for p, v in self._dirty_entries.items()]
            paths = list(self._dirty_entries.keys())
        if paths:
            print(f"[canvas-sync] Resuming {len(paths)} cached working file(s) from previous session...", flush=True)
            t = threading.Timer(4.0, lambda: self._run_sync(titles, paths))
            t.daemon = True
            t.start()

    def _schedule_rate_limit_retry_locked(self, delay_s: float = 66.0) -> None:
        """Schedule a single deduplicated retry timer after Drive rate-limit cooldown (caller holds _lock)."""
        if self._rate_limit_timer is not None and self._rate_limit_timer.is_alive():
            return
        t = threading.Timer(delay_s, self.retry_failed)
        t.daemon = True
        self._rate_limit_timer = t
        t.start()

    def retry_failed(self):
        """Retries only previously failed/dirty uploads without stealing pending debounced edits."""
        with self._lock:
            self._rate_limit_timer = None
            if self._is_syncing:
                return
            for rel_p, info in self._dirty_entries.items():
                title = info.get("title") or Path(rel_p).stem
                self._failed_paths["git"].setdefault(rel_p, title)
                self._failed_paths["gdrive"].setdefault(rel_p, title)

            combined_failed: dict[str, str] = {}
            combined_failed.update(self._failed_paths["git"])
            combined_failed.update(self._failed_paths["gdrive"])
            if not combined_failed:
                return

            now = time.time()
            if now < self._rate_limit_until:
                wait_s = int(self._rate_limit_until - now) + 1
                print(f"[canvas-sync] Google Drive cooldown active ({wait_s}s left); skipping retry.", flush=True)
                self._schedule_rate_limit_retry_locked(max(1.0, float(wait_s)))
                return

            paths = list(combined_failed.keys())
            titles = list(dict.fromkeys(combined_failed.values()))
        if titles or paths:
            print(f"[canvas-sync] Retrying {len(paths)} cached/pending canvas upload(s)", flush=True)
            threading.Thread(target=self._run_sync, args=(titles, paths), daemon=True).start()

    def _is_already_synced_locked(self, rel_path: str, content_hash: str) -> bool:
        """Return True when content_hash is already synced to every enabled backend with no pending failure (caller holds _lock)."""
        if not rel_path or not content_hash:
            return False
        git_enabled = bool(get_git_config().get("enabled", False))
        gdrive_enabled = bool(get_gdrive_config().get("enabled", False))
        if not git_enabled and not gdrive_enabled:
            return False
        if git_enabled and (
            self._synced_hashes["git"].get(rel_path) != content_hash
            or rel_path in self._failed_paths["git"]
        ):
            return False
        if gdrive_enabled and (
            self._synced_hashes["gdrive"].get(rel_path) != content_hash
            or rel_path in self._failed_paths["gdrive"]
        ):
            return False
        return True

    def add_change(self, canvas_title: str, rel_path: str = ""):
        """Register & locally cache a changed canvas without starting a debounced timer."""
        with self._lock:
            if rel_path:
                content_hash = self._hash_canvas_file(rel_path)
                if content_hash and self._is_already_synced_locked(rel_path, content_hash):
                    return
            self._changed_titles.add(canvas_title)
            if rel_path:
                self._changed_paths.add(rel_path)
                self._cache_working_file(canvas_title, rel_path)

    def notify_change(self, canvas_title: str, rel_path: str = ""):
        """Caches working copy immediately and batches Git/Drive push (every 3m or 5+ dirty files)."""
        flush_now = False
        titles: list[str] = []
        paths: list[str] = []
        with self._lock:
            if rel_path:
                content_hash = self._hash_canvas_file(rel_path)
                if content_hash and self._is_already_synced_locked(rel_path, content_hash):
                    return
            self._changed_titles.add(canvas_title)
            if rel_path:
                self._changed_paths.add(rel_path)
                self._cache_working_file(canvas_title, rel_path)
            if self._timer:
                self._timer.cancel()
                self._timer = None

            if len(self._dirty_entries) >= BATCH_FLUSH_COUNT:
                titles = list(self._changed_titles)
                paths = list(self._changed_paths)
                self._changed_titles.clear()
                self._changed_paths.clear()
                flush_now = True
                print(f"[canvas-sync] {len(self._dirty_entries)} working files cached; batch-syncing now.", flush=True)
            else:
                self._timer = threading.Timer(SYNC_DELAY, self._on_timer)
                self._timer.daemon = True
                self._timer.start()
                print(f"[canvas-sync] Cached working copy for '{canvas_title}' (batch push in {SYNC_DELAY}s)", flush=True)

        if flush_now and (titles or paths):
            threading.Thread(target=self._run_sync, args=(titles, paths), daemon=True).start()

    def trigger_immediate(self):
        """Triggers an immediate sync of all dirty cached files, cancelling any pending debounced timer."""
        with self._lock:
            if self._timer:
                self._timer.cancel()
                self._timer = None
            for rel_p, info in self._dirty_entries.items():
                self._changed_paths.add(rel_p)
                if info.get("title"):
                    self._changed_titles.add(info["title"])
            titles = list(self._changed_titles)
            paths = list(self._changed_paths)
            self._changed_titles.clear()
            self._changed_paths.clear()

        if titles or paths:
            threading.Thread(target=self._run_sync, args=(titles, paths), daemon=True).start()

    def _on_timer(self):
        with self._lock:
            titles = list(self._changed_titles)
            paths = list(self._changed_paths)
            self._changed_titles.clear()
            self._changed_paths.clear()
            self._timer = None

        if titles or paths:
            threading.Thread(target=self._run_sync, args=(titles, paths), daemon=True).start()

    def _hash_canvas_file(self, rel_p: str) -> str:
        canvases_root = CANVASES_DIR.resolve()
        src = (canvases_root / rel_p).resolve()
        if not src.is_relative_to(canvases_root) or not src.is_file():
            return ""
        try:
            raw_text = src.read_text(encoding="utf-8", errors="replace")
            clean_text = _strip_frontmatter(raw_text)
            return hashlib.sha1(clean_text.encode("utf-8", errors="replace")).hexdigest()
        except Exception:
            return ""

    def _run_sync(self, titles, paths=None):
        with self._lock:
            if self._is_syncing:
                self._pending_titles.update(titles or [])
                if paths:
                    self._pending_paths.update(paths)
                print(f"[canvas-sync] Sync already in progress, queued {len(titles or [])} canvas(es) for follow-up", flush=True)
                return
            self._is_syncing = True

        self.last_sync_status = "syncing"
        print(f"[canvas-sync] Starting sync for: {titles or 'all canvases'}", flush=True)

        git_ok = True
        gdrive_ok = True
        target_paths = list(paths or [])

        try:
            git_cfg = get_git_config()
            gdrive_cfg = get_gdrive_config()
            git_enabled = bool(git_cfg.get("enabled", False))
            gdrive_enabled = bool(gdrive_cfg.get("enabled", False))

            # --- 1. Git Auto-Commit and Push ---
            if git_enabled:
                git_remote = str(git_cfg.get("remote", "origin") or "").strip()
                git_branch = str(git_cfg.get("branch", "main") or "").strip()
                git_repo_url = (git_cfg.get("repo_url") or "").strip()
                custom_sub = (git_cfg.get("subpath") or "").strip().strip("/")
                git_bin = resolve_tool("git") or "git"

                _bad_git_cfg = (
                    not git_remote or git_remote.startswith("-") or ".." in git_remote
                    or not git_branch or git_branch.startswith("-") or ".." in git_branch
                    or (git_repo_url and (git_repo_url.startswith("-") or git_repo_url.lower().startswith("ext::")))
                    or ".." in custom_sub.replace("\\", "/").split("/")
                    or any(ch in f"{git_remote}{git_branch}{git_repo_url}{custom_sub}" for ch in ("\x00", "\n", "\r"))
                )
                if _bad_git_cfg:
                    print("[canvas-sync] Invalid Git sync config values; skipping Git sync.", flush=True)
                    git_enabled = False
                    git_ok = False
                elif custom_sub and git_repo_url:
                    git_repo_dir = (ROOT / "data" / "git_sync_repo").resolve()
                    git_dest_dir = (git_repo_dir / custom_sub).resolve()
                    if not git_dest_dir.is_relative_to(git_repo_dir):
                        print("[canvas-sync] Git sync subpath escapes repo root; skipping Git sync.", flush=True)
                        git_enabled = False
                        git_ok = False
                    else:
                        git_add_target = custom_sub
                        if not (git_repo_dir / ".git").exists():
                            git_repo_dir.parent.mkdir(parents=True, exist_ok=True)
                            _run_quiet(
                                [git_bin, "clone", "--depth", "1", "--branch", git_branch, "--", git_repo_url, str(git_repo_dir)],
                                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=45,
                            )
                            if not (git_repo_dir / ".git").exists():
                                _run_quiet([git_bin, "init"], cwd=git_repo_dir, capture_output=True, timeout=15)
                                _run_quiet([git_bin, "remote", "add", "--", git_remote, git_repo_url], cwd=git_repo_dir, capture_output=True, timeout=10)
                        else:
                            _run_quiet([git_bin, "remote", "set-url", "--", git_remote, git_repo_url], cwd=git_repo_dir, capture_output=True, timeout=10)
                else:
                    git_repo_dir = CANVASES_DIR
                    git_dest_dir = CANVASES_DIR
                    git_add_target = "."

                if not git_enabled:
                    pass
                elif not (git_repo_dir / ".git").exists():
                    print(f"[canvas-sync] Git sync is enabled, but {git_repo_dir} is not a git repo.", flush=True)
                    git_ok = False
                else:
                    try:
                        # Auto-banlist oversized canvases (> max_file_mb, default 25 MB; GitHub warns at 50 MB / blocks at 100 MB)
                        max_git_mb = float(git_cfg.get("max_file_mb", 25) or 25)
                        max_git_bytes = int(max(1.0, max_git_mb) * 1024 * 1024)

                        if git_dest_dir != CANVASES_DIR:
                            git_dest_dir.mkdir(parents=True, exist_ok=True)
                            for fpath in CANVASES_DIR.rglob("*"):
                                if not fpath.is_file() or ".git" in fpath.parts:
                                    continue
                                try:
                                    if fpath.stat().st_size > max_git_bytes:
                                        continue
                                except OSError:
                                    continue
                                rel_p = fpath.relative_to(CANVASES_DIR)
                                dst_p = git_dest_dir / rel_p
                                dst_p.parent.mkdir(parents=True, exist_ok=True)
                                st_src = fpath.stat()
                                st_dst = dst_p.stat() if dst_p.exists() else None
                                if st_dst is None or st_src.st_mtime_ns != st_dst.st_mtime_ns or st_src.st_size != st_dst.st_size:
                                    shutil.copy2(fpath, dst_p)

                        gi_path = git_repo_dir / ".gitignore"
                        existing_gi = set(gi_path.read_text(encoding="utf-8", errors="replace").splitlines()) if gi_path.exists() else set()
                        new_ignores = []
                        for fpath in git_dest_dir.rglob("*"):
                            if not fpath.is_file() or ".git" in fpath.parts:
                                continue
                            try:
                                fsize = fpath.stat().st_size
                            except OSError:
                                continue
                            if fsize > max_git_bytes:
                                rel_gi = fpath.relative_to(git_repo_dir).as_posix()
                                if rel_gi not in existing_gi:
                                    new_ignores.append(rel_gi)
                                    existing_gi.add(rel_gi)
                                    print(f"[canvas-sync] Git banlisted oversized file ({fsize / (1024*1024):.1f} MB > {max_git_mb:.0f} MB): {rel_gi}", flush=True)
                        if new_ignores:
                            header = "" if "# Auto-ignored oversized canvases" in existing_gi else "\n# Auto-ignored oversized canvases\n"
                            with open(gi_path, "a", encoding="utf-8") as gf:
                                gf.write(header + "\n".join(new_ignores) + "\n")
                            for rel_gi in new_ignores:
                                _run_quiet([git_bin, "rm", "--cached", "--ignore-unmatch", "--", rel_gi], cwd=git_repo_dir, capture_output=True, timeout=10)

                        status_res = _run_quiet(
                            [git_bin, "status", "--porcelain", "--", git_add_target],
                            cwd=git_repo_dir,
                            capture_output=True,
                            text=True,
                            encoding="utf-8",
                            errors="replace",
                            timeout=15,
                        )
                        status_lines = [ln for ln in status_res.stdout.splitlines() if ln.strip()]
                        has_changes = bool(status_lines)
                        if has_changes and target_paths:
                            only_meta_changes = all(
                                ln[3:].strip().strip('"').lower().endswith(".meta.json")
                                for ln in status_lines
                                if len(ln) > 3
                            )
                            if only_meta_changes:
                                with self._lock:
                                    all_targets_synced = all(
                                        self._synced_hashes["git"].get(rp) == self._hash_canvas_file(rp)
                                        and rp not in self._failed_paths["git"]
                                        for rp in target_paths
                                    )
                                if all_targets_synced:
                                    print("[canvas-sync] Git: only unchanged .meta.json timestamps touched; skipping commit/push.", flush=True)
                                    has_changes = False
                                    git_ok = True
                        pre_push_hashes = {
                            rp: self._hash_canvas_file(rp)
                            for rp in target_paths
                        }
                        if has_changes:
                            _run_quiet(
                                [git_bin, "add", git_add_target],
                                cwd=git_repo_dir,
                                check=True,
                                capture_output=True,
                                timeout=15,
                            )
                            if titles:
                                title_summary = titles[0] if len(titles) == 1 else f"{len(titles)} canvases ({', '.join(titles[:2])})"
                                commit_msg = f"auto(canvas): update {title_summary}"
                            else:
                                commit_msg = "auto(canvas): sync canvases"

                            commit_res = _run_quiet(
                                [git_bin, "commit", "-m", commit_msg],
                                cwd=git_repo_dir,
                                capture_output=True,
                                text=True,
                                encoding="utf-8",
                                errors="replace",
                                timeout=20,
                            )
                            if commit_res.returncode == 0:
                                print(f"[canvas-sync] Git committed: {commit_msg}", flush=True)
                                # Pre-push version check: fetch remote and rebase if remote is ahead
                                fetch_res = _run_quiet(
                                    [git_bin, "fetch", git_remote, git_branch],
                                    cwd=git_repo_dir, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=25,
                                )
                                if fetch_res.returncode == 0:
                                    behind_res = _run_quiet(
                                        [git_bin, "rev-list", "--count", f"HEAD..{git_remote}/{git_branch}"],
                                        cwd=git_repo_dir, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10,
                                    )
                                    if behind_res.returncode == 0 and int((behind_res.stdout or "0").strip() or 0) > 0:
                                        print(f"[canvas-sync] Remote {git_remote}/{git_branch} is ahead; rebasing before push...", flush=True)
                                        reb = _run_quiet(
                                            [git_bin, "pull", "--rebase", "--autostash", git_remote, git_branch],
                                            cwd=git_repo_dir, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
                                        )
                                        if reb.returncode != 0:
                                            _run_quiet([git_bin, "rebase", "--abort"], cwd=git_repo_dir, capture_output=True, timeout=10)
                                            print("[canvas-sync] Git rebase conflict; aborted push to protect remote changes.", flush=True)
                                            git_ok = False
                                            push_res = None
                                        else:
                                            push_res = _run_quiet(
                                                [git_bin, "push", git_remote, git_branch],
                                                cwd=git_repo_dir, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=45,
                                            )
                                    else:
                                        push_res = _run_quiet(
                                            [git_bin, "push", git_remote, git_branch],
                                            cwd=git_repo_dir, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=45,
                                        )
                                else:
                                    push_res = _run_quiet(
                                        [git_bin, "push", git_remote, git_branch],
                                        cwd=git_repo_dir, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=45,
                                    )
                                if push_res is not None:
                                    if push_res.returncode == 0:
                                        print(f"[canvas-sync] Git pushed to {git_remote}/{git_branch} successfully", flush=True)
                                        git_ok = True
                                    else:
                                        print(f"[canvas-sync] Git push failed: {push_res.stderr.strip()}", flush=True)
                                        git_ok = False
                            else:
                                commit_out = commit_res.stdout.strip() or commit_res.stderr.strip()
                                print(f"[canvas-sync] Git commit note: {commit_out}", flush=True)
                                if "nothing to commit" not in commit_out.lower():
                                    git_ok = False
                        else:
                            print(f"[canvas-sync] Git: working tree clean for {git_remote}/{git_branch}, nothing to commit", flush=True)
                            git_ok = True
                    except FileNotFoundError:
                        print("[canvas-sync] Git CLI not found on system PATH. Install git or run 'python setup_sync.py'.", flush=True)
                        git_ok = False
                    except Exception as e:
                        print(f"[canvas-sync] Git error: {e}", flush=True)
                        git_ok = False

                with self._lock:
                    if git_ok:
                        for rel_p in target_paths:
                            sha = pre_push_hashes.get(rel_p) or (self._dirty_entries.get(rel_p) or {}).get("sha1") or self._hash_canvas_file(rel_p)
                            if sha:
                                self._synced_hashes["git"][rel_p] = sha
                            self._failed_paths["git"].pop(rel_p, None)
                    else:
                        for rel_p in target_paths:
                            info = self._dirty_entries.get(rel_p)
                            self._failed_paths["git"][rel_p] = (info.get("title") if info else None) or Path(rel_p).stem
                    self._save_state()
            else:
                with self._lock:
                    for rel_p in target_paths:
                        self._failed_paths["git"].pop(rel_p, None)
                print("[canvas-sync] Git sync is disabled in config.json. Skipping.", flush=True)

            # --- 2. Google Drive Sync as Native Google Docs (ONLY changed files) ---
            if gdrive_enabled:
                if CANVASES_DIR.exists():
                    rclone_remote = str(gdrive_cfg.get("rclone_remote", "gdrive") or "").strip().strip(":")
                    folder_name = str(gdrive_cfg.get("folder_name", "Canvases") or "").strip().strip("/")
                    root_folder_id = str(gdrive_cfg.get("root_folder_id", "") or "").strip()
                    if (
                        not rclone_remote
                        or rclone_remote.startswith("-")
                        or folder_name.startswith("-")
                        or ".." in folder_name.replace("\\", "/").split("/")
                        or (root_folder_id and root_folder_id.startswith("-"))
                        or any(ch in f"{rclone_remote}{folder_name}{root_folder_id}" for ch in ("\x00", "\n", "\r"))
                    ):
                        print("[canvas-sync] Invalid Google Drive sync config values; skipping Drive sync.", flush=True)
                        gdrive_ok = False
                        continue_drive = False
                    else:
                        continue_drive = True
                    target_dest = f"{rclone_remote}:{folder_name}"

                    if continue_drive and target_paths:
                        GDOCS_STAGING_DIR.mkdir(parents=True, exist_ok=True)
                        canvases_root = CANVASES_DIR.resolve()
                        staging_root = GDOCS_STAGING_DIR.resolve()
                        files_to_sync = []
                        max_gdrive_kb = float(gdrive_cfg.get("max_file_kb", 2048) or 2048)
                        max_gdrive_bytes = int(max(32.0, max_gdrive_kb) * 1024)
                        state_changed = False
                        for rel_p in target_paths:
                            md_file = (canvases_root / rel_p).resolve()
                            if not md_file.is_relative_to(canvases_root) or not md_file.exists():
                                with self._lock:
                                    self._failed_paths["gdrive"].pop(rel_p, None)
                                    if rel_p not in self._failed_paths["git"] and self._dirty_entries.pop(rel_p, None) is not None:
                                        state_changed = True
                                continue
                            try:
                                fsize = md_file.stat().st_size
                            except OSError:
                                fsize = 0
                            if fsize > max_gdrive_bytes:
                                print(f"[canvas-sync] Skipping oversized file for Drive ({fsize / 1024:.0f} KB > {max_gdrive_kb:.0f} KB): {rel_p}", flush=True)
                                with self._lock:
                                    self._failed_paths["gdrive"].pop(rel_p, None)
                                    if rel_p not in self._failed_paths["git"] and self._dirty_entries.pop(rel_p, None) is not None:
                                        state_changed = True
                                continue
                            rel = md_file.relative_to(canvases_root)
                            docx_file = (staging_root / rel.parent / (rel.stem + ".docx")).resolve()
                            if not docx_file.is_relative_to(staging_root):
                                continue
                            docx_file.parent.mkdir(parents=True, exist_ok=True)
                            raw_text = md_file.read_text(encoding="utf-8", errors="replace")
                            clean_text = _strip_frontmatter(raw_text)

                            content_hash = hashlib.sha1(clean_text.encode("utf-8", errors="replace")).hexdigest()
                            with self._lock:
                                already_synced = (
                                    self._synced_hashes["gdrive"].get(rel_p) == content_hash
                                    and rel_p not in self._failed_paths["gdrive"]
                                )
                            if already_synced:
                                with self._lock:
                                    if rel_p not in self._failed_paths["git"] and self._dirty_entries.pop(rel_p, None) is not None:
                                        state_changed = True
                                continue

                            # Extract authentic metadata title: check .meta.json sidecar first
                            real_title = ""
                            meta_file = md_file.with_name(md_file.stem + ".meta.json")
                            if meta_file.exists():
                                try:
                                    meta_data = json.loads(meta_file.read_text(encoding="utf-8"))
                                    real_title = (meta_data.get("title") or "").strip()
                                except Exception:
                                    pass

                            # Fallback to legacy frontmatter if sidecar not present
                            if not real_title:
                                fm = re.search(r"^---\s*\n(.*?)\n---", raw_text, flags=re.S)
                                if fm:
                                    tm = re.search(r"^title:\s*[\"']?(.*?)[\"']?$", fm.group(1), flags=re.M)
                                    if tm:
                                        real_title = tm.group(1).strip()
                            if not real_title:
                                real_title = rel.stem

                            try:
                                p_res = _run_quiet(
                                    [(resolve_tool("pandoc") or "pandoc"), "-f", "markdown", "-t", "docx", "-o", str(docx_file)],
                                    input=clean_text,
                                    capture_output=True,
                                    text=True,
                                    encoding="utf-8",
                                    errors="replace",
                                    timeout=60,
                                )
                                if p_res.returncode != 0:
                                    print(f"[canvas-sync] Pandoc failed for {md_file.name} (rc={p_res.returncode}): {p_res.stderr.strip()}", flush=True)
                                    with self._lock:
                                        self._failed_paths["gdrive"][rel_p] = real_title
                                        state_changed = True
                                    gdrive_ok = False
                                else:
                                    files_to_sync.append((rel_p, docx_file, real_title, content_hash))
                            except Exception as err:
                                print(f"[canvas-sync] Pandoc conversion error for {md_file.name}: {err}", flush=True)
                                with self._lock:
                                    self._failed_paths["gdrive"][rel_p] = real_title
                                    state_changed = True
                                gdrive_ok = False

                        if state_changed:
                            with self._lock:
                                self._save_state()

                        for idx, (rel_p, d_file, real_title, content_hash) in enumerate(files_to_sync):
                            with self._lock:
                                rate_limited = time.time() < self._rate_limit_until
                                if rate_limited:
                                    self._failed_paths["gdrive"][rel_p] = real_title
                                    self._schedule_rate_limit_retry_locked(max(1.0, self._rate_limit_until - time.time() + 1.0))
                            if rate_limited:
                                gdrive_ok = False
                                continue
                            if idx > 0:
                                time.sleep(1.5)
                            rel_in_staging = d_file.relative_to(staging_root)
                            folder_part = rel_in_staging.parent.as_posix() if rel_in_staging.parent.name else ""
                            file_dest = f"{target_dest}/{folder_part}" if folder_part else target_dest

                            # Google Drive supports colons, slashes, and full punctuation in doc names
                            gdrive_filename = f"{real_title}.docx" if real_title else d_file.name
                            safe_gdrive_filename = gdrive_filename.replace("/", " ∕ ").replace("\\", " ∖ ")
                            target_remote_file = f"{file_dest}/{safe_gdrive_filename}"

                            cmd = _build_rclone_copyto_cmd(
                                d_file,
                                target_remote_file,
                                root_folder_id=root_folder_id,
                                import_docx=True,
                            )
                            try:
                                res = _run_quiet(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
                                if res.returncode == 0:
                                    print(f"[canvas-sync] Synced changed canvas to Google Drive: '{real_title}'", flush=True)
                                    with self._lock:
                                        self._synced_hashes["gdrive"][rel_p] = content_hash
                                        self._failed_paths["gdrive"].pop(rel_p, None)
                                        if rel_p not in self._failed_paths["git"]:
                                            self._dirty_entries.pop(rel_p, None)
                                        self._save_state()
                                else:
                                    err_msg = res.stderr.strip()
                                    if "conversionUnsupportedConversionPath" in err_msg:
                                        raw_name = (real_title if real_title else rel_p).replace("/", " ∕ ").replace("\\", " ∖ ")
                                        if not raw_name.lower().endswith((".md", ".csv", ".txt", ".json")):
                                            raw_name += ".md"
                                        raw_src = (canvases_root / rel_p).resolve()
                                        if not raw_src.is_relative_to(canvases_root):
                                            gdrive_ok = False
                                            continue
                                        raw_cmd = _build_rclone_copyto_cmd(
                                            raw_src,
                                            f"{file_dest}/{raw_name}",
                                            root_folder_id=root_folder_id,
                                            import_docx=False,
                                        )
                                        fb_res = _run_quiet(raw_cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
                                        if fb_res.returncode == 0:
                                            print(f"[canvas-sync] Uploaded '{real_title}' as raw file '{raw_name}'", flush=True)
                                            with self._lock:
                                                self._synced_hashes["gdrive"][rel_p] = content_hash
                                                self._failed_paths["gdrive"].pop(rel_p, None)
                                                if rel_p not in self._failed_paths["git"]:
                                                    self._dirty_entries.pop(rel_p, None)
                                                self._save_state()
                                            continue
                                    with self._lock:
                                        self._failed_paths["gdrive"][rel_p] = real_title
                                        if "rateLimitExceeded" in err_msg or "RATE_LIMIT_EXCEEDED" in err_msg:
                                            self._rate_limit_until = time.time() + 65
                                            self._schedule_rate_limit_retry_locked(66.0)
                                        self._save_state()
                                    gdrive_ok = False
                                    if "rateLimitExceeded" in err_msg or "RATE_LIMIT_EXCEEDED" in err_msg:
                                        print(f"[canvas-sync] Google Drive shared quota limit hit on '{real_title}' — pausing Drive uploads for 65s.", flush=True)
                                    else:
                                        print(f"[canvas-sync] Error syncing '{real_title}': {err_msg}", flush=True)
                            except Exception as e:
                                print(f"[canvas-sync] Failed to sync '{real_title}': {e}", flush=True)
                                with self._lock:
                                    self._failed_paths["gdrive"][rel_p] = real_title
                                    self._save_state()
                                gdrive_ok = False
                    else:
                        print("[canvas-sync] No specific canvas path queued, skipping Google Drive bulk touch.", flush=True)
            else:
                with self._lock:
                    for rel_p in target_paths:
                        self._failed_paths["gdrive"].pop(rel_p, None)
                        if not git_enabled or (git_ok and rel_p not in self._failed_paths["git"]):
                            self._dirty_entries.pop(rel_p, None)
                    self._save_state()
                print("[canvas-sync] Google Drive sync is disabled in config.json. Skipping.", flush=True)

        finally:
            with self._lock:
                self._is_syncing = False
                has_pending = bool(self._pending_titles or self._pending_paths)
                if has_pending:
                    next_titles = list(self._pending_titles)
                    next_paths = list(self._pending_paths)
                    self._pending_titles.clear()
                    self._pending_paths.clear()

            self.last_sync_time = time.time()
            self.last_sync_status = "ok" if (git_ok and gdrive_ok) else "partial_or_error"

            if has_pending:
                print(f"[canvas-sync] Running queued follow-up sync for {len(next_titles)} canvas(es)...", flush=True)
                threading.Thread(target=self._run_sync, args=(next_titles, next_paths), daemon=True).start()


cloud_sync = CanvasCloudSync()


def sha256_text(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def three_way_merge(base: str, local: str, remote: str) -> tuple[str, bool]:
    """Deterministic line-level 3-way merge. Returns (merged_text, has_conflict)."""
    if local == remote:
        return local, False
    if local == base:
        return remote, False
    if remote == base:
        return local, False

    import difflib
    base_lines = base.splitlines(keepends=True)
    local_lines = local.splitlines(keepends=True)
    remote_lines = remote.splitlines(keepends=True)

    # Fast non-overlapping hunk merge using SequenceMatcher opcodes
    sm_l = difflib.SequenceMatcher(None, base_lines, local_lines)
    sm_r = difflib.SequenceMatcher(None, base_lines, remote_lines)
    l_ops = [op for op in sm_l.get_opcodes() if op[0] != "equal"]
    r_ops = [op for op in sm_r.get_opcodes() if op[0] != "equal"]

    # If edits don't overlap in base coordinates, apply both cleanly
    overlaps = False
    for _, l1, l2, _, _ in l_ops:
        for _, r1, r2, _, _ in r_ops:
            if l1 == l2 and r1 == r2:
                hit = (l1 == r1)
            elif l1 == l2:
                hit = (r1 < l1 < r2)
            elif r1 == r2:
                hit = (l1 < r1 < l2)
            else:
                hit = (l1 < r2 and r1 < l2)
            if hit:
                overlaps = True
                break
        if overlaps:
            break

    if not overlaps:
        merged = []
        all_ops = sorted(
            [("L", *op) for op in l_ops] + [("R", *op) for op in r_ops],
            key=lambda x: (x[2], x[3]),
        )
        pos = 0
        for side, _tag, i1, i2, j1, j2 in all_ops:
            merged.extend(base_lines[pos:i1])
            src_lines = local_lines if side == "L" else remote_lines
            merged.extend(src_lines[j1:j2])
            pos = i2
        merged.extend(base_lines[pos:])
        return "".join(merged), False

    conflict_text = (
        "<<<<<<< LOCAL\n"
        + local.rstrip("\n") + "\n"
        + "=======\n"
        + remote.rstrip("\n") + "\n"
        + ">>>>>>> REMOTE\n"
    )
    return conflict_text, True


def update_sync_state(rel_path: str, base_sha: str, local_sha: str, remote_sha: str = "") -> None:
    state_file = ROOT / "data" / "sync_state.json"
    with _SYNC_STATE_LOCK:
        data = {}
        if state_file.exists():
            try:
                data = json.loads(state_file.read_text(encoding="utf-8"))
            except Exception:
                data = {}
        data[rel_path] = {"base": base_sha, "local": local_sha, "remote": remote_sha}
        _atomic_write_json(state_file, data)


def is_remote_drive_newer(rclone_remote: str, remote_path: str, local_file: Path) -> bool:
    """Check via rclone lsf if remote Drive file has a newer mtime than local_file."""
    if not local_file.exists():
        return False
    clean_remote = (rclone_remote or "").strip().rstrip(":")
    clean_path = (remote_path or "").strip().lstrip("/")
    if (
        not clean_remote
        or clean_remote.startswith("-")
        or clean_path.startswith("-")
        or ".." in clean_path.replace("\\", "/").split("/")
        or any(ch in f"{clean_remote}{clean_path}" for ch in ("\x00", "\n", "\r"))
    ):
        return False
    try:
        res = _run_quiet(
            [(resolve_tool("rclone") or "rclone"), "lsf", "--format", "t", "--", f"{clean_remote}:{clean_path}"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15,
        )
        if res.returncode != 0 or not res.stdout.strip():
            return False
        import datetime as _dt
        ts_str = res.stdout.strip().splitlines()[0].strip()
        remote_dt = _dt.datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
        if remote_dt.tzinfo is None:
            remote_dt = remote_dt.replace(tzinfo=_dt.timezone.utc)
        local_mtime = _dt.datetime.fromtimestamp(local_file.stat().st_mtime, tz=_dt.timezone.utc)
        return remote_dt > local_mtime
    except Exception:
        return False
