"""Zero-Signup Tunnel Manager & Opt-In Write-Time Memory Hook Pipeline.

Chat Context v2.0.0 — Features R4 + R5.
Pure Python 3.10+ standard library implementation with zero external dependencies.
"""

from __future__ import annotations

import abc
import copy
from dataclasses import dataclass, field
import os
from pathlib import Path
import re
import shutil
import subprocess
from typing import Any, Iterable, Literal
from urllib.parse import quote

__all__ = [
    "TunnelManager",
    "HookResult",
    "MemoryHook",
    "SecretScanHook",
    "SchemaValidatorHook",
    "GitAutoCommitHook",
    "MemoryHookPipeline",
]


# ============================================================================
# Part 1: Zero-Signup Tunnel Manager (Feature R4)
# ============================================================================

_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")

_PUBLIC_TUNNEL_URL_RE = re.compile(
    r"https://[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?"
    r"\.(?:trycloudflare\.com|ts\.net|zrok\.io|ngrok-free\.app|ngrok\.app|ngrok\.io)"
    r"(?::\d{1,5})?"
    r"(?:/[^\s|\"'<>)\]]*)?",
    re.IGNORECASE,
)

_PROVIDER_ALIASES: dict[str, str] = {
    "cloudflare": "cloudflare_quick",
    "cloudflared": "cloudflare_quick",
    "cloudflare_quick": "cloudflare_quick",
    "tailscale": "tailscale_funnel",
    "tailscale_funnel": "tailscale_funnel",
    "zrok": "zrok",
    "ngrok": "ngrok",
}


class TunnelManager:
    """Detect local tunnel binaries, build non-interactive launch commands,
    and parse public HTTPS URLs from tunnel stdout/stderr streams.
    """

    DEFAULT_PORT: int = 8767

    @staticmethod
    def detect_providers() -> dict[str, Any]:
        """Detect installed tunnel binaries and recommend a zero-signup provider."""
        binaries: dict[str, tuple[str, bool]] = {
            "cloudflare_quick": ("cloudflared", True),
            "tailscale_funnel": ("tailscale", True),
            "zrok": ("zrok", False),
            "ngrok": ("ngrok", False),
        }

        providers: dict[str, dict[str, Any]] = {}
        available: list[str] = []

        for provider_key, (binary_name, zero_signup) in binaries.items():
            binary_path = shutil.which(binary_name)
            is_available = binary_path is not None
            providers[provider_key] = {
                "binary": binary_name,
                "available": is_available,
                "path": binary_path,
                "zero_signup": zero_signup,
            }
            if is_available:
                available.append(provider_key)

        if providers["cloudflare_quick"]["available"]:
            recommended = "cloudflare_quick"
            recommended_installed = True
        elif providers["tailscale_funnel"]["available"]:
            recommended = "tailscale_funnel"
            recommended_installed = True
        else:
            recommended = "cloudflare_quick"
            recommended_installed = False

        return {
            "providers": providers,
            "available": available,
            "recommended": recommended,
            "recommended_installed": recommended_installed,
        }

    @staticmethod
    def build_launch_command(
        provider: str,
        port: int = DEFAULT_PORT,
        token: str = "",
    ) -> dict[str, Any]:
        """Build a non-interactive tunnel CLI command and MCP endpoint metadata."""
        if not isinstance(port, int) or isinstance(port, bool) or not (1 <= port <= 65535):
            raise ValueError(f"Invalid port: {port!r}. Expected integer in 1..65535.")

        normalized = _PROVIDER_ALIASES.get(provider.strip().lower())
        if normalized is None:
            supported = ", ".join(sorted({"cloudflare_quick", "tailscale_funnel", "zrok", "ngrok"}))
            raise ValueError(f"Unsupported tunnel provider {provider!r}. Supported: {supported}.")

        local_url = f"http://127.0.0.1:{port}"
        encoded_token = quote(token, safe="") if token else ""
        mcp_endpoint_suffix = (
            f"/mcp?mode=compact&token={encoded_token}"
            if encoded_token
            else "/mcp?mode=compact"
        )

        if normalized == "cloudflare_quick":
            command = ["cloudflared", "tunnel", "--url", local_url]
            zero_signup = True
            setup_notes = [
                "Zero-signup ephemeral HTTPS tunnel via Cloudflare Quick Tunnels.",
                "No account or API key required; URL rotates on each restart.",
                "Watch stderr for the assigned https://<random>.trycloudflare.com URL.",
                f"Append {mcp_endpoint_suffix} to the public URL for MCP clients.",
            ]
        elif normalized == "tailscale_funnel":
            command = ["tailscale", "funnel", str(port)]
            zero_signup = True
            setup_notes = [
                "Exposes the local port on your stable https://<machine>.<tailnet>.ts.net hostname.",
                "Requires Tailscale to be running with Funnel enabled for your tailnet.",
                "Use `tailscale funnel --bg` if you prefer detached background execution.",
                f"Append {mcp_endpoint_suffix} to the public URL for MCP clients.",
            ]
        elif normalized == "zrok":
            command = ["zrok", "share", "public", "--headless", local_url]
            zero_signup = False
            setup_notes = [
                "Requires a one-time `zrok enable <token>` in your environment.",
                "Runs non-interactively via `--headless` and prints an https://<share>.share.zrok.io URL.",
                f"Append {mcp_endpoint_suffix} to the public URL for MCP clients.",
            ]
        else:
            command = ["ngrok", "http", str(port), "--log=stdout"]
            zero_signup = False
            setup_notes = [
                "Requires an ngrok account and `ngrok config add-authtoken <token>`.",
                f"Append {mcp_endpoint_suffix} to the assigned forwarding URL for MCP clients.",
            ]

        return {
            "provider": normalized,
            "port": port,
            "local_url": local_url,
            "command": command,
            "mcp_endpoint_suffix": mcp_endpoint_suffix,
            "zero_signup": zero_signup,
            "setup_notes": setup_notes,
        }

    @staticmethod
    def parse_public_url(log_line: str) -> str | None:
        """Extract a public tunnel HTTPS URL from a single stdout/stderr log line."""
        if not log_line or not isinstance(log_line, str):
            return None

        cleaned = _ANSI_ESCAPE_RE.sub("", log_line)
        match = _PUBLIC_TUNNEL_URL_RE.search(cleaned)
        if not match:
            return None

        url = match.group(0).rstrip(".,;:!?")
        if url.endswith("/"):
            url = url.rstrip("/")
        return url

    @classmethod
    def build_mcp_url(cls, public_url: str, token: str = "") -> str:
        """Combine a parsed public tunnel URL with the compact MCP endpoint suffix."""
        base = public_url.strip().rstrip("/")
        encoded_token = quote(token, safe="") if token else ""
        suffix = f"/mcp?mode=compact&token={encoded_token}" if encoded_token else "/mcp?mode=compact"
        return f"{base}{suffix}"


# ============================================================================
# Part 2: Opt-In Write-Time Memory Hook Pipeline (Feature R5)
# ============================================================================


@dataclass
class HookResult:
    """Structured outcome returned by a single ``MemoryHook`` execution."""

    allowed: bool = True
    record: dict[str, Any] | None = None
    warnings: list[str] = field(default_factory=list)
    blocked_reason: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)


class MemoryHook(abc.ABC):
    """Abstract base class for pluggable pre-write and post-write memory hooks."""

    phase: Literal["pre_write", "post_write"] = "pre_write"

    def __init__(self, *, enabled: bool = True, name: str | None = None) -> None:
        self.enabled = enabled
        self.name = name or self.__class__.__name__

    @abc.abstractmethod
    def execute(
        self,
        record: dict[str, Any],
        context: dict[str, Any] | None = None,
    ) -> HookResult:
        """Run hook logic against a memory record and optional runtime context."""


class SecretScanHook(MemoryHook):
    """Detect and optionally redact or block secrets before saving memory notes."""

    phase: Literal["pre_write", "post_write"] = "pre_write"
    VALID_MODES: frozenset[str] = frozenset({"redact", "block", "warn"})

    DEFAULT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
        (
            "private_key",
            re.compile(
                r"-----BEGIN\s+(?:[A-Z0-9 ]+\s+)?PRIVATE KEY-----"
                r"(?:[\s\S]*?-----END\s+(?:[A-Z0-9 ]+\s+)?PRIVATE KEY-----|[\s\S]*)"
            ),
        ),
        ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b")),
        ("github_token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b")),
        ("api_secret_key", re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b")),
        ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
        ("bearer_token", re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{16,}\b")),
    )

    def __init__(
        self,
        *,
        mode: Literal["redact", "block", "warn"] = "redact",
        enabled: bool = True,
        extra_patterns: Iterable[tuple[str, re.Pattern[str] | str]] | None = None,
        fields_to_scan: Iterable[str] | None = None,
        redaction_template: str = "[REDACTED:{label}]",
    ) -> None:
        super().__init__(enabled=enabled)
        if mode not in self.VALID_MODES:
            raise ValueError(
                f"Invalid SecretScanHook mode {mode!r}. Expected one of {sorted(self.VALID_MODES)}."
            )
        self.mode: Literal["redact", "block", "warn"] = mode
        self.redaction_template = redaction_template
        self.fields_to_scan: frozenset[str] | None = (
            frozenset(fields_to_scan) if fields_to_scan is not None else None
        )

        patterns: list[tuple[str, re.Pattern[str]]] = list(self.DEFAULT_PATTERNS)
        if extra_patterns:
            for label, pat in extra_patterns:
                compiled = re.compile(pat) if isinstance(pat, str) else pat
                patterns.append((label, compiled))
        self._patterns: tuple[tuple[str, re.Pattern[str]], ...] = tuple(patterns)

    def _scan_value(
        self,
        value: Any,
        field_path: str,
        findings: list[tuple[str, str]],
        _seen: set[int] | None = None,
        _depth: int = 0,
        _max_depth: int = 32,
    ) -> Any:
        if _seen is None:
            _seen = set()

        if isinstance(value, str):
            updated = value
            for label, pattern in self._patterns:
                if pattern.search(updated):
                    findings.append((field_path, label))
                    if self.mode == "redact":
                        replacement = self.redaction_template.format(label=label)
                        updated = pattern.sub(replacement, updated)
            return updated

        if _depth >= _max_depth:
            return value

        if isinstance(value, list):
            obj_id = id(value)
            if obj_id in _seen:
                return value
            _seen.add(obj_id)
            try:
                return [
                    self._scan_value(item, f"{field_path}[{idx}]", findings, _seen, _depth + 1, _max_depth)
                    for idx, item in enumerate(value)
                ]
            finally:
                _seen.discard(obj_id)

        if isinstance(value, dict):
            obj_id = id(value)
            if obj_id in _seen:
                return value
            _seen.add(obj_id)
            try:
                return {
                    k: self._scan_value(v, f"{field_path}.{k}", findings, _seen, _depth + 1, _max_depth)
                    for k, v in value.items()
                }
            finally:
                _seen.discard(obj_id)

        return value

    def execute(
        self,
        record: dict[str, Any],
        context: dict[str, Any] | None = None,
    ) -> HookResult:
        if not self.enabled or not isinstance(record, dict):
            return HookResult(allowed=True, record=record)

        working = copy.deepcopy(record)
        findings: list[tuple[str, str]] = []

        for key, val in list(working.items()):
            if self.fields_to_scan is not None and key not in self.fields_to_scan:
                continue
            working[key] = self._scan_value(val, str(key), findings)

        if not findings:
            return HookResult(allowed=True, record=working)

        unique_findings = list(dict.fromkeys(findings))
        summary = ", ".join(f"{label} in '{path}'" for path, label in unique_findings)

        if self.mode == "block":
            reason = f"Secret detected and write blocked: {summary}."
            return HookResult(
                allowed=False,
                record=record,
                warnings=[reason],
                blocked_reason=reason,
                metadata={"findings": unique_findings, "mode": self.mode},
            )

        if self.mode == "redact":
            warning = f"Redacted potential secret(s): {summary}."
            return HookResult(
                allowed=True,
                record=working,
                warnings=[warning],
                metadata={"findings": unique_findings, "mode": self.mode},
            )

        warning = f"Potential secret(s) detected (not redacted): {summary}."
        return HookResult(
            allowed=True,
            record=record,
            warnings=[warning],
            metadata={"findings": unique_findings, "mode": self.mode},
        )


class SchemaValidatorHook(MemoryHook):
    """Validate memory note schema, status enum, non-empty text, and length bounds."""

    phase: Literal["pre_write", "post_write"] = "pre_write"
    VALID_STATUSES: frozenset[str] = frozenset({"active", "superseded", "archived"})

    def __init__(
        self,
        *,
        required_fields: Iterable[str] = ("title", "content"),
        valid_statuses: Iterable[str] = ("active", "superseded", "archived"),
        max_title_length: int = 256,
        max_content_length: int = 50_000,
        enabled: bool = True,
    ) -> None:
        super().__init__(enabled=enabled)
        self.required_fields: tuple[str, ...] = tuple(required_fields)
        self.valid_statuses: frozenset[str] = frozenset(valid_statuses)
        self.max_title_length = max_title_length
        self.max_content_length = max_content_length

    def execute(
        self,
        record: dict[str, Any],
        context: dict[str, Any] | None = None,
    ) -> HookResult:
        if not self.enabled:
            return HookResult(allowed=True, record=record)

        if not isinstance(record, dict):
            return HookResult(
                allowed=False,
                record=record,
                blocked_reason="Memory record must be a dictionary.",
            )

        errors: list[str] = []

        for req_field in self.required_fields:
            if req_field not in record:
                errors.append(f"Missing required field '{req_field}'.")
                continue
            value = record[req_field]
            if not isinstance(value, str):
                errors.append(f"Field '{req_field}' must be a string.")
            elif not value.strip():
                errors.append(f"Field '{req_field}' must be non-empty text.")

        title = record.get("title")
        if isinstance(title, str) and len(title) > self.max_title_length:
            errors.append(
                f"Field 'title' exceeds maximum length of {self.max_title_length} characters "
                f"(got {len(title)})."
            )

        content = record.get("content")
        if isinstance(content, str) and len(content) > self.max_content_length:
            errors.append(
                f"Field 'content' exceeds maximum length of {self.max_content_length} characters "
                f"(got {len(content)})."
            )

        if "status" in record:
            status = record["status"]
            if not isinstance(status, str) or status not in self.valid_statuses:
                allowed_list = ", ".join(sorted(self.valid_statuses))
                errors.append(
                    f"Invalid 'status' value {status!r}. Expected one of: {allowed_list}."
                )

        if errors:
            reason = " ".join(errors)
            return HookResult(
                allowed=False,
                record=record,
                warnings=errors,
                blocked_reason=reason,
                metadata={"errors": errors},
            )

        return HookResult(allowed=True, record=record)


class GitAutoCommitHook(MemoryHook):
    """Opt-in post-write hook that commits updated memory files in a Git repo."""

    phase: Literal["pre_write", "post_write"] = "post_write"

    def __init__(
        self,
        *,
        repo_dir: str | os.PathLike[str] | None = None,
        enabled: bool = False,
        dry_run: bool = True,
        commit_prefix: str = "ctx(memory):",
        timeout_seconds: float = 15.0,
    ) -> None:
        super().__init__(enabled=enabled)
        self.repo_dir: Path | None = Path(repo_dir) if repo_dir is not None else None
        self.dry_run = dry_run
        self.commit_prefix = commit_prefix.strip()
        self.timeout_seconds = timeout_seconds

    @staticmethod
    def _resolve_target_dir(
        default_dir: Path | None,
        context: dict[str, Any] | None,
    ) -> Path | None:
        if context:
            ctx_dir = context.get("repo_dir") or context.get("target_dir")
            if ctx_dir is not None:
                return Path(ctx_dir)
        return default_dir

    def _is_git_repo(self, directory: Path) -> bool:
        if not directory.exists() or not directory.is_dir():
            return False
        if shutil.which("git") is None:
            return False
        try:
            proc = subprocess.run(
                ["git", "-C", str(directory), "rev-parse", "--is-inside-work-tree"],
                capture_output=True,
                text=True,
                timeout=self.timeout_seconds,
                check=False,
            )
            return proc.returncode == 0 and proc.stdout.strip().lower() == "true"
        except (OSError, subprocess.SubprocessError):
            return False

    def _build_commit_message(self, record: dict[str, Any]) -> str:
        raw_title = str(record.get("title", "update memory note")).strip()
        single_line = re.sub(r"\s+", " ", raw_title)[:72] or "update memory note"
        return f"{self.commit_prefix} {single_line}".strip()

    @staticmethod
    def _extract_target_files(context: dict[str, Any] | None) -> list[str]:
        if not context:
            return []
        files = context.get("files")
        if isinstance(files, (list, tuple)) and files:
            return [str(f) for f in files]
        file_path = context.get("file_path")
        if file_path:
            return [str(file_path)]
        return []

    def execute(
        self,
        record: dict[str, Any],
        context: dict[str, Any] | None = None,
    ) -> HookResult:
        if not self.enabled:
            return HookResult(
                allowed=True,
                record=record,
                metadata={"committed": False, "reason": "disabled"},
            )

        target_dir = self._resolve_target_dir(self.repo_dir, context)
        if target_dir is None:
            warning = "GitAutoCommitHook skipped: no target directory configured."
            return HookResult(
                allowed=True,
                record=record,
                warnings=[warning],
                metadata={"committed": False, "reason": "no_target_dir"},
            )

        if not self._is_git_repo(target_dir):
            warning = f"GitAutoCommitHook skipped: '{target_dir}' is not a Git repository."
            return HookResult(
                allowed=True,
                record=record,
                warnings=[warning],
                metadata={"committed": False, "reason": "not_a_git_repo"},
            )

        paths_to_add = self._extract_target_files(context)
        if not paths_to_add:
            warning = "GitAutoCommitHook skipped: no explicit target files specified."
            return HookResult(
                allowed=True,
                record=record,
                warnings=[warning],
                metadata={"committed": False, "reason": "no_target_files"},
            )
        commit_message = self._build_commit_message(record)
        add_cmd = ["git", "-C", str(target_dir), "add", "--", *paths_to_add]
        commit_cmd = ["git", "-C", str(target_dir), "commit", "--only", "-m", commit_message, "--", *paths_to_add]

        if self.dry_run:
            return HookResult(
                allowed=True,
                record=record,
                metadata={
                    "committed": False,
                    "dry_run": True,
                    "commands": [add_cmd, commit_cmd],
                },
            )

        try:
            add_proc = subprocess.run(
                add_cmd,
                capture_output=True,
                text=True,
                timeout=self.timeout_seconds,
                check=False,
            )
            if add_proc.returncode != 0:
                err = (add_proc.stderr or add_proc.stdout).strip()
                warning = f"GitAutoCommitHook `git add` failed: {err}"
                return HookResult(
                    allowed=True,
                    record=record,
                    warnings=[warning],
                    metadata={"committed": False, "reason": "git_add_failed", "stderr": err},
                )

            diff_proc = subprocess.run(
                ["git", "-C", str(target_dir), "diff", "--cached", "--quiet"],
                capture_output=True,
                text=True,
                timeout=self.timeout_seconds,
                check=False,
            )
            if diff_proc.returncode == 0:
                return HookResult(
                    allowed=True,
                    record=record,
                    metadata={"committed": False, "reason": "nothing_to_commit"},
                )

            commit_proc = subprocess.run(
                commit_cmd,
                capture_output=True,
                text=True,
                timeout=self.timeout_seconds,
                check=False,
            )
            if commit_proc.returncode != 0:
                err = (commit_proc.stderr or commit_proc.stdout).strip()
                warning = f"GitAutoCommitHook `git commit` failed: {err}"
                return HookResult(
                    allowed=True,
                    record=record,
                    warnings=[warning],
                    metadata={"committed": False, "reason": "git_commit_failed", "stderr": err},
                )

            return HookResult(
                allowed=True,
                record=record,
                metadata={
                    "committed": True,
                    "message": commit_message,
                    "stdout": commit_proc.stdout.strip(),
                },
            )
        except subprocess.TimeoutExpired:
            warning = f"GitAutoCommitHook timed out after {self.timeout_seconds}s."
            return HookResult(
                allowed=True,
                record=record,
                warnings=[warning],
                metadata={"committed": False, "reason": "timeout"},
            )
        except OSError as exc:
            warning = f"GitAutoCommitHook OS error: {exc}"
            return HookResult(
                allowed=True,
                record=record,
                warnings=[warning],
                metadata={"committed": False, "reason": "os_error"},
            )


class MemoryHookPipeline:
    """Ordered execution pipeline for pluggable pre-write and post-write memory hooks."""

    def __init__(self, hooks: Iterable[MemoryHook] | None = None) -> None:
        self._pre_write_hooks: list[MemoryHook] = []
        self._post_write_hooks: list[MemoryHook] = []
        if hooks:
            for hook in hooks:
                self.register(hook)

    @property
    def pre_write_hooks(self) -> tuple[MemoryHook, ...]:
        return tuple(self._pre_write_hooks)

    @property
    def post_write_hooks(self) -> tuple[MemoryHook, ...]:
        return tuple(self._post_write_hooks)

    def register(self, hook: MemoryHook) -> None:
        if not isinstance(hook, MemoryHook):
            raise TypeError(f"Expected MemoryHook instance, got {type(hook).__name__}.")
        if hook.phase == "post_write":
            self._post_write_hooks.append(hook)
        else:
            self._pre_write_hooks.append(hook)

    @classmethod
    def create_default(
        cls,
        *,
        secret_mode: Literal["redact", "block", "warn"] = "redact",
        git_repo_dir: str | os.PathLike[str] | None = None,
        git_enabled: bool = False,
        git_dry_run: bool = True,
    ) -> MemoryHookPipeline:
        return cls(
            hooks=[
                SchemaValidatorHook(),
                SecretScanHook(mode=secret_mode),
                GitAutoCommitHook(
                    repo_dir=git_repo_dir,
                    enabled=git_enabled,
                    dry_run=git_dry_run,
                ),
            ]
        )

    def run_pre_write(
        self,
        record: dict[str, Any],
        context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Execute all enabled pre-write hooks sequentially on a copy of ``record``."""
        working = copy.deepcopy(record) if isinstance(record, dict) else record
        warnings: list[str] = []
        for hook in self._pre_write_hooks:
            if not hook.enabled:
                continue
            res = hook.execute(working, context=context)
            if res.warnings:
                warnings.extend(res.warnings)
            if res.record is not None:
                working = res.record
            if not res.allowed:
                return {
                    "allowed": False,
                    "record": working,
                    "warnings": warnings,
                    "blocked_reason": res.blocked_reason or f"Blocked by {hook.name}",
                }
        return {
            "allowed": True,
            "record": working,
            "warnings": warnings,
            "blocked_reason": "",
        }

    def run_post_write(
        self,
        record: dict[str, Any],
        context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Execute all enabled post-write hooks sequentially."""
        warnings: list[str] = []
        results: list[dict[str, Any]] = []
        for hook in self._post_write_hooks:
            if not hook.enabled:
                continue
            res = hook.execute(record, context=context)
            if res.warnings:
                warnings.extend(res.warnings)
            results.append({"hook": hook.name, "metadata": res.metadata})
        return {"ok": True, "warnings": warnings, "results": results}
