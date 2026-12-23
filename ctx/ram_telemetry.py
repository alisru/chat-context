"""Zero-dependency RAM telemetry logger for Chat Context.

Samples process Working Set (RSS) and Private Memory using OS APIs:
  - Windows: kernel32/psapi GetProcessMemoryInfo (PROCESS_MEMORY_COUNTERS_EX)
  - Linux: /proc/self/statm + /proc/self/status (VmRSS / RssAnon)
  - macOS / other: resource.getrusage fallback

Writes compact JSONL records to ``<DATA_ROOT>/data/ram_telemetry.jsonl`` with
automatic rotation (capped at 512 KB, keeping the newest 500 lines) so telemetry
itself can never grow unbounded.
"""

from __future__ import annotations

from collections import deque
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import threading
import time
from typing import Any, Iterator

from .db import DATA_ROOT

_LOG_PATH = DATA_ROOT / "data" / "ram_telemetry.jsonl"
_MAX_LOG_BYTES = 512 * 1024
_KEEP_LINES_ON_ROTATE = 500

_lock = threading.Lock()
_recent: deque[dict[str, Any]] = deque(maxlen=40)
_peak_ws_mb: float = 0.0
_peak_priv_mb: float = 0.0
_last_snapshot: dict[str, Any] = {}
_sampler_started = False


def sample_process_memory() -> dict[str, float]:
    """Return {'ws_mb': float, 'priv_mb': float} for the current process."""
    ws_mb = 0.0
    priv_mb = 0.0
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes

            class PROCESS_MEMORY_COUNTERS_EX(ctypes.Structure):
                _fields_ = [
                    ("cb", wintypes.DWORD),
                    ("PageFaultCount", wintypes.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                    ("PrivateUsage", ctypes.c_size_t),
                ]

            pmc = PROCESS_MEMORY_COUNTERS_EX()
            pmc.cb = ctypes.sizeof(pmc)
            k32 = ctypes.windll.kernel32
            k32.GetCurrentProcess.restype = wintypes.HANDLE
            handle = k32.GetCurrentProcess()
            fn = getattr(k32, "K32GetProcessMemoryInfo", None) or ctypes.windll.psapi.GetProcessMemoryInfo
            fn.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
            fn.restype = wintypes.BOOL
            ok = fn(handle, ctypes.byref(pmc), pmc.cb)
            if ok:
                ws_mb = round(pmc.WorkingSetSize / (1024 * 1024), 2)
                priv_mb = round(pmc.PrivateUsage / (1024 * 1024), 2)
        except Exception:
            pass
    elif sys.platform.startswith("linux"):
        try:
            page_size = os.sysconf("SC_PAGE_SIZE")
            parts = Path("/proc/self/statm").read_text(encoding="utf-8").split()
            if len(parts) >= 2:
                ws_mb = round((int(parts[1]) * page_size) / (1024 * 1024), 2)
            for line in Path("/proc/self/status").read_text(encoding="utf-8").splitlines():
                if line.startswith("RssAnon:"):
                    priv_mb = round(int(line.split()[1]) / 1024.0, 2)
                    break
        except Exception:
            pass
    else:
        try:
            import resource
            rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            if sys.platform == "darwin":
                ws_mb = round(rss / (1024 * 1024), 2)
            else:
                ws_mb = round(rss / 1024.0, 2)
            priv_mb = ws_mb
        except Exception:
            pass
    return {"ws_mb": ws_mb, "priv_mb": priv_mb}


def _append_jsonl(entry: dict[str, Any], log_path: Path | None = None) -> None:
    target = log_path or _LOG_PATH
    try:
        with _lock:
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists() and target.stat().st_size > _MAX_LOG_BYTES:
                lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
                tail = lines[-_KEEP_LINES_ON_ROTATE:]
                tmp = target.with_name(f"{target.name}.{os.getpid()}.{id(entry)}.tmp")
                tmp.write_text("\n".join(tail) + ("\n" if tail else ""), encoding="utf-8")
                os.replace(tmp, target)
            with target.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:
        pass


def log_ram_event(
    event: str,
    *,
    extra: dict[str, Any] | None = None,
    write_disk: bool = True,
    log_path: Path | None = None,
) -> dict[str, Any]:
    """Record a single RAM sample for ``event`` and update peaks."""
    global _peak_ws_mb, _peak_priv_mb, _last_snapshot
    mem = sample_process_memory()
    entry: dict[str, Any] = {
        "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "event": str(event),
        "ws_mb": mem["ws_mb"],
        "priv_mb": mem["priv_mb"],
    }
    if extra:
        entry.update(extra)
    with _lock:
        if mem["ws_mb"] > _peak_ws_mb:
            _peak_ws_mb = mem["ws_mb"]
        if mem["priv_mb"] > _peak_priv_mb:
            _peak_priv_mb = mem["priv_mb"]
        _last_snapshot = entry
        _recent.append(entry)
    if write_disk:
        _append_jsonl(entry, log_path=log_path)
    return entry


@contextmanager
def trace_ram_delta(
    event: str,
    *,
    extra: dict[str, Any] | None = None,
    min_abs_delta_mb: float = 0.0,
    write_disk: bool = True,
) -> Iterator[None]:
    """Context manager logging before/after RAM delta and elapsed_ms for an operation."""
    before = sample_process_memory()
    t0 = time.perf_counter()
    try:
        yield
    finally:
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        after = sample_process_memory()
        d_ws = round(after["ws_mb"] - before["ws_mb"], 2)
        d_priv = round(after["priv_mb"] - before["priv_mb"], 2)
        if max(abs(d_ws), abs(d_priv)) >= min_abs_delta_mb:
            payload: dict[str, Any] = {
                "delta_ws_mb": d_ws,
                "delta_priv_mb": d_priv,
                "elapsed_ms": elapsed_ms,
            }
            if extra:
                payload.update(extra)
            log_ram_event(event, extra=payload, write_disk=write_disk)


def get_ram_summary() -> dict[str, Any]:
    """Return live RAM sample, process peaks, and recent events."""
    cur = sample_process_memory()
    with _lock:
        peak_ws = max(_peak_ws_mb, cur["ws_mb"])
        peak_priv = max(_peak_priv_mb, cur["priv_mb"])
        recent = list(_recent)[-20:]
        last = dict(_last_snapshot) if _last_snapshot else None
    return {
        "pid": os.getpid(),
        "ws_mb": cur["ws_mb"],
        "priv_mb": cur["priv_mb"],
        "peak_ws_mb": peak_ws,
        "peak_priv_mb": peak_priv,
        "last_event": last,
        "recent_events": recent,
        "log_path": str(_LOG_PATH),
    }


_proc_cache: tuple[float, dict[str, Any]] = (0.0, {})


def list_cc_processes(*, cache_ttl_s: float = 3.0) -> dict[str, Any]:
    """Enumerate live Chat Context OS processes on demand (Windows via Get-CimInstance)."""
    global _proc_cache
    now_m = time.monotonic()
    if _proc_cache[1] and (now_m - _proc_cache[0]) < cache_ttl_s:
        return _proc_cache[1]

    procs: list[dict[str, Any]] = []
    if sys.platform == "win32":
        try:
            import subprocess
            ps = (
                "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
                "Get-CimInstance Win32_Process | "
                "Select-Object ProcessId, ParentProcessId, Name, "
                "@{n='ws_mb';e={[math]::Round($_.WorkingSetSize/1MB,2)}}, "
                "@{n='priv_mb';e={[math]::Round($_.PrivatePageCount/1MB,2)}}, "
                "CommandLine | ConvertTo-Json -Compress"
            )
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            out = subprocess.check_output(
                ["powershell", "-NoProfile", "-Command", ps],
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=8,
                creationflags=flags,
            ).strip()
            if out:
                raw = json.loads(out)
                items = raw if isinstance(raw, list) else [raw]
                by_pid: dict[int, dict[str, Any]] = {}
                cc_roots: set[int] = set()
                for it in items:
                    pid = int(it.get("ProcessId") or 0)
                    if not pid:
                        continue
                    by_pid[pid] = it
                    cmd = str(it.get("CommandLine") or "")
                    name = str(it.get("Name") or "")
                    is_py = name.lower().startswith("python")
                    role = None
                    if is_py and "ctx.embed_worker" in cmd:
                        role = "embed_worker"
                    elif is_py and "ctx.server" in cmd:
                        role = "server"
                    elif is_py and "ctx.control_panel" in cmd and "--workspace" in cmd:
                        role = "workspace_window"
                    elif is_py and "ctx.control_panel" in cmd:
                        role = "control_panel"
                    elif is_py and "ctx.mcp_server" in cmd:
                        role = "mcp_stdio"
                    elif name.lower().startswith("ngrok"):
                        role = "ngrok_tunnel"
                    if role is not None:
                        cc_roots.add(pid)
                        procs.append({
                            "pid": pid,
                            "name": name,
                            "role": role,
                            "ws_mb": float(it.get("ws_mb") or 0.0),
                            "priv_mb": float(it.get("priv_mb") or 0.0),
                        })

                # Also attribute msedgewebview2.exe child processes belonging to Chat Context
                # by walking ParentProcessId up to any Chat Context root (workspace_window / control_panel).
                def _descends_from_cc(start_pid: int) -> bool:
                    seen: set[int] = set()
                    cur_pid = start_pid
                    for _ in range(12):
                        if cur_pid in seen or cur_pid <= 0:
                            return False
                        seen.add(cur_pid)
                        parent_pid = int(by_pid.get(cur_pid, {}).get("ParentProcessId") or 0)
                        if parent_pid in cc_roots:
                            return True
                        if parent_pid not in by_pid:
                            return False
                        cur_pid = parent_pid
                    return False

                for pid, it in by_pid.items():
                    if pid in cc_roots:
                        continue
                    name = str(it.get("Name") or "")
                    if name.lower().startswith("msedgewebview2") and _descends_from_cc(pid):
                        procs.append({
                            "pid": pid,
                            "name": name,
                            "role": "webview2",
                            "ws_mb": float(it.get("ws_mb") or 0.0),
                            "priv_mb": float(it.get("priv_mb") or 0.0),
                        })
        except Exception:
            pass
    else:
        cur = sample_process_memory()
        procs.append({
            "pid": os.getpid(),
            "name": "python",
            "role": "server",
            "ws_mb": cur["ws_mb"],
            "priv_mb": cur["priv_mb"],
        })

    procs.sort(key=lambda r: (r["role"], -r["ws_mb"]))
    total_ws = round(sum(r["ws_mb"] for r in procs), 2)
    total_priv = round(sum(r["priv_mb"] for r in procs), 2)
    res = {
        "total_ws_mb": total_ws,
        "total_priv_mb": total_priv,
        "process_count": len(procs),
        "processes": procs,
        "server_summary": get_ram_summary(),
    }
    _proc_cache = (now_m, res)
    return res


def start_ram_sampler(interval_s: float = 60.0) -> bool:
    """Start a single background daemon thread that samples RAM periodically."""
    global _sampler_started
    with _lock:
        if _sampler_started:
            return False
        _sampler_started = True
    period = max(10.0, float(interval_s))

    def _loop() -> None:
        log_ram_event("startup")
        while True:
            time.sleep(period)
            log_ram_event("periodic")

    t = threading.Thread(target=_loop, name="chat-context-ram-sampler", daemon=True)
    t.start()
    return True
