"""Chat Context v2.0.0 — Feature R1: Process-Pinned Hard Workspace Isolation.

Provides ``WorkspaceRouter`` for process-level workspace pinning, safe
filesystem slugging, isolated SQLite database routing, read-only workspace
discovery, and atomic per-workspace capture toggles.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import threading
import time
from typing import Any

ENV_WORKSPACE_PIN = "CHAT_CONTEXT_WORKSPACE"
DEFAULT_WORKSPACE = "default"
MAX_SLUG_LENGTH = 48

_DISALLOWED_SLUG_CHARS = re.compile(r"[^a-z0-9_-]+")
_COLLAPSE_DASHES = re.compile(r"-{2,}")
_WINDOWS_RESERVED_NAMES: frozenset[str] = frozenset(
    {
        "con",
        "prn",
        "aux",
        "nul",
        *(f"com{i}" for i in range(1, 10)),
        *(f"lpt{i}" for i in range(1, 10)),
    }
)
_CHAT_COUNT_CACHE_LOCK = threading.Lock()
_CHAT_COUNT_CACHE: dict[tuple[str, int, int, int, int], int] = {}
_CHAT_COUNT_CACHE_MAX = 256


@dataclass(frozen=True, slots=True)
class WorkspaceInfo:
    """Metadata snapshot for a single Chat Context workspace."""

    workspace: str
    db_path: str
    exists: bool
    size_bytes: int
    chat_count: int
    pinned: bool
    capture_enabled: bool

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class WorkspaceRouter:
    """Routes Chat Context storage with optional process-pinned isolation."""

    def __init__(self, root_dir: Path, default_db_path: Path) -> None:
        self.root_dir: Path = Path(root_dir).resolve()
        self.default_db_path: Path = Path(default_db_path).resolve()
        self.workspaces_dir: Path = self.root_dir / "workspaces"
        self.prefs_path: Path = self.root_dir / "data" / "workspace_prefs.json"

        self._prefs_lock = threading.Lock()
        raw_pin = os.environ.get(ENV_WORKSPACE_PIN, "").strip()
        if raw_pin:
            cleaned_pin = _COLLAPSE_DASHES.sub(
                "-", _DISALLOWED_SLUG_CHARS.sub("-", raw_pin.lower())
            ).strip("-_")
            if not cleaned_pin:
                raise ValueError(f"Invalid {ENV_WORKSPACE_PIN} pin: {raw_pin!r}")
            if len(cleaned_pin) > MAX_SLUG_LENGTH:
                raise ValueError(
                    f"Invalid {ENV_WORKSPACE_PIN} pin (exceeds {MAX_SLUG_LENGTH} chars): {raw_pin!r}"
                )
            pinned = self.slugify(raw_pin)
            if not pinned or (pinned == DEFAULT_WORKSPACE and raw_pin.lower() != DEFAULT_WORKSPACE):
                raise ValueError(f"Invalid {ENV_WORKSPACE_PIN} pin: {raw_pin!r}")
            self.pinned_workspace: str | None = pinned
        else:
            self.pinned_workspace = None

    @staticmethod
    def slugify(name: str) -> str:
        """Convert an arbitrary workspace/project name into a safe slug."""
        if not isinstance(name, str):
            return DEFAULT_WORKSPACE

        cleaned = name.strip().lower()
        if not cleaned:
            return DEFAULT_WORKSPACE

        slug = _DISALLOWED_SLUG_CHARS.sub("-", cleaned)
        slug = _COLLAPSE_DASHES.sub("-", slug)
        slug = slug.strip("-_")
        if len(slug) > MAX_SLUG_LENGTH:
            slug = slug[:MAX_SLUG_LENGTH].rstrip("-_")

        if not slug:
            return DEFAULT_WORKSPACE
        if slug in _WINDOWS_RESERVED_NAMES:
            slug = f"ws-{slug}"
        return slug

    def resolve_workspace(self, requested: str | None = None) -> tuple[str, bool]:
        """Resolve the effective workspace and whether a pin override occurred."""
        normalized_req: str | None = None
        if isinstance(requested, str) and requested.strip():
            normalized_req = self.slugify(requested)

        if self.pinned_workspace is not None:
            was_override = bool(
                normalized_req is not None
                and normalized_req != self.pinned_workspace
            )
            return self.pinned_workspace, was_override

        effective = normalized_req or DEFAULT_WORKSPACE
        return effective, False

    def get_db_path(self, workspace: str | None = None, *, create_dirs: bool = True) -> Path:
        """Return the SQLite database path for the resolved workspace."""
        effective, _ = self.resolve_workspace(workspace)
        if effective == DEFAULT_WORKSPACE:
            if create_dirs:
                self.default_db_path.parent.mkdir(parents=True, exist_ok=True)
            return self.default_db_path

        if self.workspaces_dir.is_symlink():
            raise ValueError("Unsafe workspaces root symlink")
        ws_root = self.workspaces_dir.resolve()
        if not ws_root.is_relative_to(self.root_dir):
            raise ValueError(f"Workspaces root escapes app root: {ws_root}")
        ws_dir = self.workspaces_dir / effective
        if ws_dir.is_symlink():
            raise ValueError(f"Unsafe workspace symlink: {effective!r}")
        db_path = ws_dir / "chats.sqlite"
        if db_path.is_symlink():
            raise ValueError(f"Unsafe workspace database symlink: {effective!r}")
        resolved_db = db_path.resolve()
        expected_db = ws_root / effective / "chats.sqlite"
        if resolved_db != expected_db:
            raise ValueError(
                f"Workspace path escapes or redirects outside canonical location: {effective!r}"
            )
        if create_dirs:
            db_path.parent.mkdir(parents=True, exist_ok=True)
        return db_path

    def list_workspaces(self) -> list[dict[str, Any]]:
        """List ``'default'`` and all existing named workspaces with metadata."""
        prefs = self._load_prefs()
        capture_map = self._extract_capture_map(prefs)

        entries: list[WorkspaceInfo] = [
            self._inspect_workspace(
                slug=DEFAULT_WORKSPACE,
                db_path=self.default_db_path,
                capture_map=capture_map,
            )
        ]

        try:
            ws_dir_ok = self.workspaces_dir.is_dir() and not self.workspaces_dir.is_symlink()
        except OSError:
            ws_dir_ok = False

        if ws_dir_ok:
            ws_root = self.workspaces_dir.resolve()
            try:
                children = sorted(self.workspaces_dir.iterdir(), key=lambda p: p.name)
            except OSError:
                children = []
            for child in children:
                try:
                    if child.is_symlink() or not child.is_dir():
                        continue
                    slug = self.slugify(child.name)
                    if slug != child.name or slug == DEFAULT_WORKSPACE:
                        continue
                    db_path = child / "chats.sqlite"
                    if db_path.is_symlink() or not db_path.is_file():
                        continue
                    if db_path.resolve() != (ws_root / slug / "chats.sqlite"):
                        continue
                except (OSError, ValueError):
                    continue
                entries.append(
                    self._inspect_workspace(
                        slug=slug,
                        db_path=db_path,
                        capture_map=capture_map,
                    )
                )

        return [entry.to_dict() for entry in entries]

    def set_capture_toggle(
        self, project_or_workspace: str, enabled: bool
    ) -> dict[str, Any]:
        """Atomically persist capture on/off preference for a workspace."""
        slug = self.slugify(project_or_workspace)
        enabled_bool = bool(enabled)

        with self._prefs_lock:
            prefs = self._load_prefs(strict=True)
            capture_map = dict(self._extract_capture_map(prefs))
            capture_map[slug] = enabled_bool

            updated_at = datetime.now(timezone.utc).isoformat()
            payload: dict[str, Any] = {
                "version": 1,
                "updated_at": updated_at,
                "capture": capture_map,
            }
            self._atomic_write_json(self.prefs_path, payload)

        return {
            "workspace": slug,
            "capture_enabled": enabled_bool,
            "updated_at": updated_at,
            "prefs_path": str(self.prefs_path),
        }

    def is_capture_enabled(self, project_or_workspace: str) -> bool:
        """Return whether capture is enabled for a workspace (defaults to True)."""
        slug = self.slugify(project_or_workspace)
        prefs = self._load_prefs()
        capture_map = self._extract_capture_map(prefs)
        return bool(capture_map.get(slug, True))

    def _inspect_workspace(
        self,
        slug: str,
        db_path: Path,
        capture_map: dict[str, bool],
    ) -> WorkspaceInfo:
        exists = db_path.is_file()
        size_bytes = 0
        chat_count = 0

        if exists:
            try:
                size_bytes = db_path.stat().st_size
            except OSError:
                size_bytes = 0
            chat_count = self._safe_chat_count(db_path)

        return WorkspaceInfo(
            workspace=slug,
            db_path=str(db_path),
            exists=exists,
            size_bytes=size_bytes,
            chat_count=chat_count,
            pinned=(self.pinned_workspace == slug),
            capture_enabled=bool(capture_map.get(slug, True)),
        )

    @staticmethod
    def _safe_chat_count(db_path: Path) -> int:
        """Read ``COUNT(*) FROM chats`` in strict read-only mode with stat-based caching."""
        try:
            resolved = db_path.resolve()
            st = resolved.stat()
            wal_path = resolved.with_name(resolved.name + "-wal")
            try:
                wal_st = wal_path.stat()
                wal_sig = (wal_st.st_mtime_ns, wal_st.st_size)
            except OSError:
                wal_sig = (0, 0)
            cache_key = (str(resolved), st.st_mtime_ns, st.st_size, wal_sig[0], wal_sig[1])
        except OSError:
            return 0

        with _CHAT_COUNT_CACHE_LOCK:
            cached = _CHAT_COUNT_CACHE.get(cache_key)
        if cached is not None:
            return cached

        conn: sqlite3.Connection | None = None
        try:
            uri = f"{resolved.as_uri()}?mode=ro"
            conn = sqlite3.connect(uri, uri=True, timeout=1.0)
            conn.execute("PRAGMA query_only = ON")
            row = conn.execute("SELECT COUNT(*) FROM chats").fetchone()
            count = int(row[0]) if row and row[0] is not None else 0
            with _CHAT_COUNT_CACHE_LOCK:
                if len(_CHAT_COUNT_CACHE) >= _CHAT_COUNT_CACHE_MAX:
                    _CHAT_COUNT_CACHE.clear()
                _CHAT_COUNT_CACHE[cache_key] = count
            return count
        except (sqlite3.Error, OSError, ValueError):
            return 0
        finally:
            if conn is not None:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass

    def _load_prefs(self, *, strict: bool = False) -> dict[str, Any]:
        if not self.prefs_path.exists():
            return {}
        if not self.prefs_path.is_file():
            if strict:
                raise RuntimeError(f"Refusing to overwrite non-file prefs path: {self.prefs_path}")
            return {}
        try:
            raw = self.prefs_path.read_text(encoding="utf-8")
            data = json.loads(raw)
            if not isinstance(data, dict):
                if strict:
                    raise RuntimeError(
                        f"Refusing to overwrite unexpected prefs format in {self.prefs_path}"
                    )
                return {}
            return data
        except (OSError, json.JSONDecodeError) as exc:
            if strict:
                raise RuntimeError(
                    f"Refusing to overwrite unreadable workspace prefs {self.prefs_path}: {exc}"
                ) from exc
            return {}

    @classmethod
    def _extract_capture_map(cls, prefs: dict[str, Any]) -> dict[str, bool]:
        raw_capture = prefs.get("capture")
        if isinstance(raw_capture, dict):
            return {
                cls.slugify(str(k)): bool(v)
                for k, v in raw_capture.items()
                if isinstance(k, str)
            }
        return {
            cls.slugify(str(k)): bool(v)
            for k, v in prefs.items()
            if isinstance(k, str) and isinstance(v, bool)
        }

    @staticmethod
    def _atomic_write_json(target: Path, payload: dict[str, Any]) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        serialized = json.dumps(payload, indent=2, sort_keys=True) + "\n"
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=target.parent,
                prefix=f".{target.name}.",
                suffix=".tmp",
                delete=False,
            ) as tmp_file:
                tmp_path = Path(tmp_file.name)
                tmp_file.write(serialized)
                tmp_file.flush()
                os.fsync(tmp_file.fileno())
            for attempt in range(5):
                try:
                    os.replace(tmp_path, target)
                    break
                except PermissionError:
                    if os.name != "nt" or attempt == 4:
                        raise
                    time.sleep(0.01 * (attempt + 1))
            tmp_path = None
        finally:
            if tmp_path is not None and tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
