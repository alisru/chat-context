"""Chat Context v1.8.0 — Feature 5: Self-Healing Environment Doctor & Live Workspace Rules Mirror.

Pure Python 3.10+ stdlib module providing:
- EnvironmentDoctor: SQLite WAL/FTS5 health, atomic config.json safety, and MCP client probes.
- ProjectRulesMirror: deterministic marker-bounded sync into CLAUDE.md (<=180 lines),
  .cursor/rules/chat-context.mdc, GEMINI.md, and AGENTS.md without touching hand-written sections.
"""

from __future__ import annotations

import argparse
from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import platform
import sqlite3
import tempfile
from typing import Any, Literal
import zlib

try:
    from .storage_codec import decompress_text
except ImportError:
    def decompress_text(val: str | bytes | memoryview | None) -> str:
        if val is None:
            return ""
        if isinstance(val, str):
            return val
        if isinstance(val, memoryview):
            val = val.tobytes()
        if isinstance(val, (bytes, bytearray)):
            b = bytes(val)
            if b.startswith(b"Z6\x00\x01"):
                try:
                    return zlib.decompress(b[4:]).decode("utf-8", errors="replace")
                except zlib.error:
                    return b.decode("utf-8", errors="replace")
            return b.decode("utf-8", errors="replace")
        return str(val)

Severity = Literal["ok", "warning", "error"]
MARKER_START = "<!-- chat-context:start -->"
MARKER_END = "<!-- chat-context:end -->"


def _atomic_write_text(path: Path, content: str, encoding: str = "utf-8") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding=encoding, dir=str(path.parent),
            prefix=f".{path.name}.", suffix=".tmp", delete=False, newline="\n",
        ) as h:
            tmp_path = h.name
            h.write(content)
            h.flush()
            os.fsync(h.fileno())
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        raise


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", dir=str(path.parent),
            prefix=f".{path.name}.", suffix=".tmp", delete=False,
        ) as h:
            tmp_path = h.name
            h.write(data)
            h.flush()
            os.fsync(h.fileno())
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        raise


def _parse_tags(raw: str | None) -> list[str]:
    if not raw:
        return []
    s = raw.strip()
    if s.startswith("["):
        try:
            parsed = json.loads(s)
            if isinstance(parsed, list):
                return [str(x).strip() for x in parsed if str(x).strip()]
        except json.JSONDecodeError:
            pass
    return [p.strip() for p in s.split(",") if p.strip()]


@dataclass
class DiagnosticIssue:
    probe: str
    severity: Severity
    message: str
    fixable: bool = False
    fixed: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "probe": self.probe,
            "severity": self.severity,
            "message": self.message,
            "fixable": self.fixable,
            "fixed": self.fixed,
        }


class ClientProbe(ABC):
    name: str = "base_probe"

    @abstractmethod
    def detect(self) -> bool: ...

    @abstractmethod
    def diagnose(self) -> list[DiagnosticIssue]: ...

    @abstractmethod
    def repair(self, dry_run: bool = True) -> list[DiagnosticIssue]: ...


class SQLiteHealthProbe(ClientProbe):
    REQUIRED_FTS_TABLES = ("chunks_fts", "memory_notes_fts", "canvases_fts")
    BUSY_TIMEOUT_MS = 5000

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.name = "sqlite_health"

    def detect(self) -> bool:
        try:
            return self.db_path.exists() and self.db_path.is_file()
        except OSError:
            return False

    def diagnose(self, deep: bool = False) -> list[DiagnosticIssue]:
        if not self.detect():
            return [DiagnosticIssue(self.name, "error", f"SQLite DB not found at {self.db_path}")]
        issues: list[DiagnosticIssue] = []
        conn: sqlite3.Connection | None = None
        try:
            conn = sqlite3.connect(str(self.db_path), timeout=5.0)
            cur = conn.cursor()
            jm = str((cur.execute("PRAGMA journal_mode;").fetchone() or ["unknown"])[0]).lower()
            issues.append(
                DiagnosticIssue(self.name, "ok", "SQLite journal_mode is 'wal'.")
                if jm == "wal"
                else DiagnosticIssue(self.name, "warning", f"SQLite journal_mode is '{jm}', expected 'wal'.", fixable=True)
            )
            if deep:
                qc = [str(r[0]) for r in cur.execute("PRAGMA quick_check;").fetchall() if r]
                issues.append(
                    DiagnosticIssue(self.name, "ok", "SQLite PRAGMA quick_check passed.")
                    if qc == ["ok"]
                    else DiagnosticIssue(self.name, "error", f"SQLite quick_check failed: {'; '.join(qc)}")
                )
            else:
                cur.execute("SELECT 1").fetchone()
                issues.append(DiagnosticIssue(self.name, "ok", "SQLite connection check passed (pass ?deep=1 for quick_check)."))
            tables = {str(r[0]) for r in cur.execute("SELECT name FROM sqlite_master WHERE type='table';").fetchall()}
            req_fts = list(self.REQUIRED_FTS_TABLES)
            try:
                from .db import get_canvases_db_path, is_separate_canvases_db
                if is_separate_canvases_db() and "canvases_fts" in req_fts:
                    cv_path = get_canvases_db_path()
                    if cv_path.is_file():
                        cv_con = sqlite3.connect(str(cv_path), timeout=3.0)
                        try:
                            cv_tables = {str(r[0]) for r in cv_con.execute("SELECT name FROM sqlite_master WHERE type='table';").fetchall()}
                            tables.update(cv_tables)
                        finally:
                            cv_con.close()
            except Exception:
                pass
            missing = [t for t in req_fts if t not in tables]
            issues.append(
                DiagnosticIssue(self.name, "ok", "All required FTS5 tables present.")
                if not missing
                else DiagnosticIssue(self.name, "warning", f"Missing FTS5 table(s): {', '.join(missing)}")
            )
        except sqlite3.Error as exc:
            issues.append(DiagnosticIssue(self.name, "error", f"SQLite error: {exc}"))
        finally:
            if conn:
                conn.close()
        return issues

    def repair(self, dry_run: bool = True) -> list[DiagnosticIssue]:
        if not self.detect():
            return [DiagnosticIssue(self.name, "error", f"SQLite DB not found at {self.db_path}")]
        conn: sqlite3.Connection | None = None
        try:
            conn = sqlite3.connect(str(self.db_path), timeout=5.0)
            cur = conn.cursor()
            jm = str((cur.execute("PRAGMA journal_mode;").fetchone() or ["unknown"])[0]).lower()
            if dry_run:
                return [
                    DiagnosticIssue(
                        self.name, "warning" if jm != "wal" else "ok",
                        f"[dry-run] journal_mode={jm} -> wal",
                        fixable=(jm != "wal"),
                    )
                ]
            new_jm = str((cur.execute("PRAGMA journal_mode=WAL;").fetchone() or ["unknown"])[0]).lower()
            conn.commit()
            return [
                DiagnosticIssue(
                    self.name, "ok" if new_jm == "wal" else "error",
                    f"WAL mode {'enabled' if new_jm == 'wal' else 'failed'} (journal_mode={new_jm}).",
                    fixable=True, fixed=(new_jm == "wal"),
                )
            ]
        except sqlite3.Error as exc:
            return [DiagnosticIssue(self.name, "error", f"SQLite repair failed: {exc}", fixable=True)]
        finally:
            if conn:
                conn.close()


class ConfigSafetyProbe(ClientProbe):
    def __init__(self, config_path: str | Path) -> None:
        self.config_path = Path(config_path)
        self.name = "config_safety"

    def detect(self) -> bool:
        try:
            return self.config_path.exists() and self.config_path.is_file()
        except OSError:
            return False

    def _validate(self) -> tuple[bool, str]:
        try:
            parsed = json.loads(self.config_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            return False, f"Invalid JSON in {self.config_path}: {exc}"
        if not isinstance(parsed, dict):
            return False, f"Expected JSON object in {self.config_path}."
        return True, f"Valid JSON configuration at {self.config_path}."

    def diagnose(self) -> list[DiagnosticIssue]:
        if not self.detect():
            return [DiagnosticIssue(self.name, "warning", f"Config not found at {self.config_path}.", fixable=True)]
        ok, msg = self._validate()
        return [DiagnosticIssue(self.name, "ok" if ok else "error", msg, fixable=not ok)]

    def repair(self, dry_run: bool = True) -> list[DiagnosticIssue]:
        default_payload = json.dumps({}, indent=2) + "\n"
        if not self.detect():
            if dry_run:
                return [DiagnosticIssue(self.name, "warning", f"[dry-run] Would create {self.config_path}.", fixable=True)]
            try:
                _atomic_write_text(self.config_path, default_payload)
            except OSError as exc:
                return [DiagnosticIssue(self.name, "error", f"Config repair failed: {exc}", fixable=True)]
            return [DiagnosticIssue(self.name, "ok", f"Created {self.config_path} atomically.", fixable=True, fixed=True)]
        ok, msg = self._validate()
        if ok:
            return [DiagnosticIssue(self.name, "ok", msg)]
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        bak = self.config_path.with_name(f"{self.config_path.name}.corrupt.{stamp}.bak")
        if dry_run:
            return [DiagnosticIssue(self.name, "error", f"[dry-run] Would back up corrupt config to {bak}.", fixable=True)]
        try:
            _atomic_write_bytes(bak, self.config_path.read_bytes())
            _atomic_write_text(self.config_path, default_payload)
        except OSError as exc:
            return [DiagnosticIssue(self.name, "error", f"Config repair failed: {exc}", fixable=True)]
        return [DiagnosticIssue(self.name, "ok", f"Backed up corrupt config to {bak} and reset {self.config_path}.", fixable=True, fixed=True)]


class McpClientProbe(ClientProbe):
    MCP_IDENTIFIERS = ("chat-context", "chat_context")

    def __init__(self, client_name: str, config_paths: Sequence[str | Path]) -> None:
        self.client_name = client_name
        resolved: list[Path] = []
        for p in config_paths:
            try:
                resolved.append(Path(p).expanduser())
            except (RuntimeError, OSError):
                continue
        self.config_paths = resolved
        self.name = f"mcp_client:{client_name.lower().replace(' ', '_')}"

    def _existing(self) -> list[Path]:
        found: list[Path] = []
        for p in self.config_paths:
            try:
                if p.exists() and p.is_file():
                    found.append(p)
            except OSError:
                continue
        return found

    def detect(self) -> bool:
        return bool(self._existing())

    @classmethod
    def _has_entry(cls, payload: Any) -> bool:
        if not isinstance(payload, dict):
            return False
        maps = []
        if isinstance(payload.get("mcpServers"), dict):
            maps.append(payload["mcpServers"])
        if isinstance(payload.get("mcp"), dict) and isinstance(payload["mcp"].get("servers"), dict):
            maps.append(payload["mcp"]["servers"])
        for m in maps:
            for k, v in m.items():
                if any(i in str(k).lower() for i in cls.MCP_IDENTIFIERS):
                    return True
                if isinstance(v, dict) and any(i in json.dumps(v).lower() for i in cls.MCP_IDENTIFIERS):
                    return True
        return False

    def diagnose(self) -> list[DiagnosticIssue]:
        ex = self._existing()
        if not ex:
            return [DiagnosticIssue(self.name, "ok", f"{self.client_name}: not detected.")]
        parse_errors: list[DiagnosticIssue] = []
        for p in ex:
            try:
                if self._has_entry(json.loads(p.read_text(encoding="utf-8"))):
                    return [
                        DiagnosticIssue(self.name, "ok", f"{self.client_name}: chat-context MCP configured in {p}."),
                        *parse_errors,
                    ]
            except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                parse_errors.append(
                    DiagnosticIssue(
                        self.name,
                        "error",
                        f"{self.client_name}: failed to parse config {p}: {exc}",
                    )
                )
        if parse_errors:
            return parse_errors
        return [DiagnosticIssue(self.name, "warning", f"{self.client_name}: config found but no chat-context MCP entry.")]

    def repair(self, dry_run: bool = True) -> list[DiagnosticIssue]:
        return self.diagnose()


class EnvironmentDoctor:
    """Orchestrates SQLite, config, and MCP client probes."""

    def __init__(self, db_path: str | Path, root_dir: str | Path, probes: Sequence[ClientProbe] | None = None) -> None:
        self.db_path = Path(db_path)
        self.root_dir = Path(root_dir)
        self.config_path = self.root_dir / "config.json"
        self.probes = list(probes) if probes is not None else self._default_probes()

    def _default_probes(self) -> list[ClientProbe]:
        try:
            home: Path | None = Path.home()
        except (RuntimeError, OSError):
            home = None
        sys_name = platform.system().lower()
        cd_paths: list[Path] = []
        if sys_name == "windows":
            appdata = os.environ.get("APPDATA")
            if appdata:
                cd_paths.append(Path(appdata) / "Claude/claude_desktop_config.json")
            elif home is not None:
                cd_paths.append(home / "AppData/Roaming/Claude/claude_desktop_config.json")
        elif home is not None:
            cd_paths.append(
                home / "Library/Application Support/Claude/claude_desktop_config.json"
                if sys_name == "darwin"
                else home / ".config/Claude/claude_desktop_config.json"
            )
        cursor_paths = ([home / ".cursor/mcp.json"] if home is not None else []) + [self.root_dir / ".cursor/mcp.json"]
        claude_code_paths = ([home / ".claude.json"] if home is not None else []) + [self.root_dir / ".mcp.json"]
        gemini_paths = ([home / ".gemini/settings.json"] if home is not None else []) + [self.root_dir / ".gemini/settings.json"]
        return [
            SQLiteHealthProbe(self.db_path),
            ConfigSafetyProbe(self.config_path),
            McpClientProbe("Claude Desktop", cd_paths),
            McpClientProbe("Cursor", cursor_paths),
            McpClientProbe("Claude Code", claude_code_paths),
            McpClientProbe("Gemini CLI", gemini_paths),
        ]

    @staticmethod
    def _agg(issues: Sequence[DiagnosticIssue]) -> Severity:
        if any(i.severity == "error" for i in issues):
            return "error"
        if any(i.severity == "warning" for i in issues):
            return "warning"
        return "ok"

    def diagnose(self, deep: bool = False) -> dict[str, Any]:
        all_issues: list[DiagnosticIssue] = []
        probe_results: dict[str, Any] = {}
        for p in self.probes:
            try:
                detected = bool(p.detect())
                iss = p.diagnose(deep=deep) if isinstance(p, SQLiteHealthProbe) else p.diagnose()
            except Exception as exc:
                detected = False
                iss = [DiagnosticIssue(p.name, "error", f"Probe failed: {exc}")]
            all_issues.extend(iss)
            probe_results[p.name] = {"detected": detected, "status": self._agg(iss), "issues": [i.to_dict() for i in iss]}
        ok_count = sum(1 for i in all_issues if i.severity == "ok")
        warning_count = sum(1 for i in all_issues if i.severity == "warning")
        error_count = sum(1 for i in all_issues if i.severity == "error")
        return {
            "healthy": error_count == 0,
            "counts": {
                "ok": ok_count,
                "warning": warning_count,
                "warn": warning_count,
                "error": error_count,
                "total": len(all_issues),
            },
            "ok_count": ok_count,
            "warning_count": warning_count,
            "error_count": error_count,
            "db_path": str(self.db_path),
            "root_dir": str(self.root_dir),
            "probes": probe_results,
            "issues": [i.to_dict() for i in all_issues],
        }

    def repair(self, dry_run: bool = False) -> dict[str, Any]:
        actions: list[dict[str, Any]] = []
        for p in self.probes:
            try:
                repaired = p.repair(dry_run=dry_run)
            except Exception as exc:
                repaired = [DiagnosticIssue(p.name, "error", f"Repair failed: {exc}")]
            actions.extend(a.to_dict() for a in repaired)
        report = self.diagnose()
        report["dry_run"] = dry_run
        report["repair_actions"] = actions
        report["fixed_count"] = sum(1 for a in actions if a["fixed"])
        return report


class TargetFileAdapter(ABC):
    target_key: str = ""
    relative_path: str = ""
    max_lines: int | None = None

    def resolve_path(self, repo_path: Path) -> Path:
        return repo_path / self.relative_path

    def render_block(self, notes: Sequence[dict[str, Any]], project_tag: str = "") -> str:
        header = f"## Chat Context Memory Rules{f' ({project_tag})' if project_tag else ''}"
        lines = [MARKER_START, header]
        if not notes:
            lines.append("- No active memory notes matched.")
        else:
            for n in notes:
                title = str(n.get("title") or "Rule").strip()
                content = " ".join(decompress_text(n.get("content")).split())
                lines.append(f"- **{title}**: {content}")
        if self.max_lines is not None and len(lines) + 1 > self.max_lines:
            keep = max(3, self.max_lines - 2)
            omitted = len(lines) - keep
            lines = lines[:keep] + [f"- _({omitted} additional note(s) omitted to respect {self.max_lines}-line cap)_"]
        lines.append(MARKER_END)
        return "\n".join(lines) + "\n"

    def _truncate_block(self, rendered_block: str, max_block_lines: int) -> str:
        lines = rendered_block.rstrip("\n").splitlines()
        if len(lines) <= max_block_lines:
            return rendered_block
        if max_block_lines < 4:
            note_count = max(0, len(lines) - 3)
            return "\n".join([
                lines[0],
                lines[1],
                f"- _({note_count} additional note(s) omitted to respect {self.max_lines}-line cap)_",
                MARKER_END,
            ]) + "\n"
        keep = max(2, max_block_lines - 2)
        omitted = (len(lines) - 1) - keep
        trimmed = lines[:keep] + [
            f"- _({omitted} additional note(s) omitted to respect {self.max_lines}-line cap)_",
            MARKER_END,
        ]
        return "\n".join(trimmed) + "\n"

    def patch_content(self, existing: str, rendered_block: str) -> str:
        s_idx = existing.find(MARKER_START)
        e_raw = existing.find(MARKER_END, s_idx + len(MARKER_START)) if s_idx != -1 else -1
        if s_idx != -1 and e_raw != -1:
            e_idx = e_raw + len(MARKER_END)
            prefix = existing[:s_idx]
            suffix = existing[e_idx:].lstrip("\n")
            block = rendered_block
            if self.max_lines is not None:
                non_block = len(prefix.splitlines()) + (1 + len(suffix.splitlines()) if suffix else 0)
                block = self._truncate_block(block, self.max_lines - non_block)
            merged = prefix + block.rstrip("\n")
            return merged + ("\n\n" + suffix if suffix else "\n")
        if existing.strip():
            prefix = existing.rstrip("\n") + "\n\n"
            block = rendered_block
            if self.max_lines is not None:
                non_block = len(prefix.splitlines())
                block = self._truncate_block(block, self.max_lines - non_block)
            return prefix + block
        return rendered_block


class ClaudeMdAdapter(TargetFileAdapter):
    target_key = "claude"
    relative_path = "CLAUDE.md"
    max_lines = 180  # Safe ceiling below Claude Code's silent 200-line bottom truncation


class CursorRulesAdapter(TargetFileAdapter):
    target_key = "cursor"
    relative_path = ".cursor/rules/chat-context.mdc"
    max_lines = 450


class GeminiMdAdapter(TargetFileAdapter):
    target_key = "gemini"
    relative_path = "GEMINI.md"
    max_lines = 300


class AgentsMdAdapter(TargetFileAdapter):
    target_key = "agents"
    relative_path = "AGENTS.md"
    max_lines = 300


class ProjectRulesMirror:
    """Syncs active memory_notes into IDE rule files inside deterministic fenced markers."""

    ADAPTERS: dict[str, TargetFileAdapter] = {
        "claude": ClaudeMdAdapter(),
        "cursor": CursorRulesAdapter(),
        "gemini": GeminiMdAdapter(),
        "agents": AgentsMdAdapter(),
    }

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    def _load_notes(self, project_tag: str = "") -> list[dict[str, Any]]:
        try:
            cur = self.conn.execute(
                "SELECT id, title, content, tags, category, entity_key, workspace "
                "FROM memory_notes WHERE LOWER(COALESCE(status, 'active')) IN ('active', 'pinned') ORDER BY id ASC"
            )
            cols = [c[0] for c in cur.description]
            rows = [dict(zip(cols, r)) for r in cur.fetchall()]
        except sqlite3.OperationalError:
            return []
        for r in rows:
            r["content"] = decompress_text(r.get("content"))
        if not project_tag:
            return rows
        tag_l = project_tag.strip().lower()
        return [
            r for r in rows
            if tag_l in [t.lower() for t in _parse_tags(r.get("tags"))]
            or tag_l == str(r.get("workspace") or "").lower()
            or tag_l in str(r.get("entity_key") or "").lower()
        ]

    def sync_repo(
        self,
        repo_path: str | Path,
        project_tag: str = "",
        targets: Sequence[str] | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        root = Path(repo_path)
        notes = self._load_notes(project_tag)
        chosen = list(targets) if targets else list(self.ADAPTERS.keys())
        updated_files: list[dict[str, Any]] = []

        for key in chosen:
            adapter = self.ADAPTERS.get(key.lower())
            if adapter is None:
                continue
            target_path = adapter.resolve_path(root)
            existing = target_path.read_text(encoding="utf-8", errors="replace") if target_path.exists() else ""
            block = adapter.render_block(notes, project_tag=project_tag)
            patched = adapter.patch_content(existing, block)
            changed = patched != existing
            if changed and not dry_run:
                _atomic_write_text(target_path, patched)
            updated_files.append(
                {
                    "target": adapter.target_key,
                    "path": str(target_path),
                    "changed": changed,
                    "line_count": len(patched.splitlines()),
                    "max_lines": adapter.max_lines,
                }
            )
        return {
            "repo_path": str(root),
            "project_tag": project_tag,
            "notes_synced": len(notes),
            "dry_run": dry_run,
            "files": updated_files,
        }


def run_doctor(
    db_path: str | Path | None = None,
    root_dir: str | Path | None = None,
    *,
    fix: bool = False,
    dry_run: bool = False,
    probes: Sequence[ClientProbe] | None = None,
) -> dict[str, Any]:
    """Run EnvironmentDoctor safely on any environment and return structured ok/warn/error counts."""
    try:
        if root_dir is None:
            try:
                from .db import ROOT as _default_root
                resolved_root = Path(_default_root)
            except (ImportError, AttributeError, OSError):
                resolved_root = Path(__file__).resolve().parent.parent
        else:
            resolved_root = Path(root_dir)

        if db_path is None:
            if root_dir is None:
                try:
                    from .db import DB_PATH as _default_db
                    resolved_db = Path(_default_db)
                except (ImportError, AttributeError, OSError):
                    resolved_db = resolved_root / "data" / "chats.sqlite"
            else:
                resolved_db = resolved_root / "data" / "chats.sqlite"
        else:
            resolved_db = Path(db_path)

        doc = EnvironmentDoctor(resolved_db, resolved_root, probes=probes)
        return doc.repair(dry_run=dry_run) if (fix or dry_run) else doc.diagnose()
    except (OSError, ValueError, TypeError, RuntimeError, sqlite3.Error) as exc:
        issue = DiagnosticIssue("env_doctor", "error", f"Doctor failed: {exc}").to_dict()
        return {
            "healthy": False,
            "counts": {"ok": 0, "warning": 0, "warn": 0, "error": 1, "total": 1},
            "ok_count": 0,
            "warning_count": 0,
            "error_count": 1,
            "db_path": str(db_path or ""),
            "root_dir": str(root_dir or ""),
            "probes": {"env_doctor": {"detected": False, "status": "error", "issues": [issue]}},
            "issues": [issue],
        }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Chat Context Environment Doctor")
    parser.add_argument("--db", default="data/chats.sqlite", help="Path to SQLite DB")
    parser.add_argument("--root", default=".", help="Project root directory")
    parser.add_argument("--fix", action="store_true", help="Apply safe repairs")
    parser.add_argument("--dry-run", action="store_true", help="Preview repairs without modifying files")
    args = parser.parse_args(argv)
    doc = EnvironmentDoctor(Path(args.db), Path(args.root))
    res = doc.repair(dry_run=args.dry_run) if (args.fix or args.dry_run) else doc.diagnose()
    print(json.dumps(res, indent=2))
    return 0 if res.get("healthy", False) else 1


if __name__ == "__main__":
    raise SystemExit(main())
