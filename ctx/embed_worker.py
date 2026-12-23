"""Isolated ONNX embedding worker subprocess for Chat Context.

Runs `BAAI/bge-small-en-v1.5` in a separate short-lived process communicating
over stdin/stdout JSON-lines. When the worker exits after idle timeout or parent
shutdown, the OS reclaims 100% of onnxruntime's C++ heap pages so the main
`ctx.server` process stays lean (~65-110 MB WS) permanently.
"""

from __future__ import annotations

import base64
import json
import os
import sys
import threading
import time

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("OMP_NUM_THREADS", "1")
os.environ.setdefault("CHAT_CONTEXT_IN_PROCESS_EMBED", "1")

import numpy as np  # noqa: E402

IDLE_EXIT_SECONDS = float(os.environ.get("CHAT_CONTEXT_EMBED_IDLE_SECONDS", "60") or 60.0)


def main() -> int:
    from ctx.embed import embed_texts

    last_active = time.monotonic()
    in_flight = 0
    state_lock = threading.Lock()
    stop_flag = threading.Event()

    def _idle_watchdog() -> None:
        while not stop_flag.is_set():
            time.sleep(5.0)
            with state_lock:
                idle_ok = (in_flight == 0) and ((time.monotonic() - last_active) >= IDLE_EXIT_SECONDS)
            if idle_ok:
                os._exit(0)

    threading.Thread(target=_idle_watchdog, name="embed-worker-idle", daemon=True).start()

    out = sys.stdout
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        with state_lock:
            last_active = time.monotonic()
        try:
            req = json.loads(line)
        except Exception as exc:
            out.write(json.dumps({"ok": False, "error": f"bad_json: {exc}"}) + "\n")
            out.flush()
            continue

        op = str(req.get("op") or "").strip().lower()
        if op == "quit":
            out.write(json.dumps({"ok": True, "bye": True}) + "\n")
            out.flush()
            break
        if op == "ping":
            out.write(json.dumps({"ok": True, "pong": True}) + "\n")
            out.flush()
            continue
        if op == "embed":
            texts = req.get("texts") or []
            with state_lock:
                in_flight += 1
                last_active = time.monotonic()
            try:
                vecs = np.asarray(embed_texts(texts), dtype=np.float32)
                if vecs.ndim == 1:
                    vecs = vecs.reshape(1, -1)
                b64 = base64.b64encode(np.ascontiguousarray(vecs).tobytes()).decode("ascii")
                resp = {
                    "ok": True,
                    "n": int(vecs.shape[0]),
                    "dim": int(vecs.shape[1]) if vecs.ndim == 2 else 384,
                    "b64": b64,
                }
            except Exception as exc:
                resp = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
            finally:
                with state_lock:
                    in_flight = max(0, in_flight - 1)
                    last_active = time.monotonic()
            out.write(json.dumps(resp) + "\n")
            out.flush()
            continue

        out.write(json.dumps({"ok": False, "error": f"unknown_op: {op}"}) + "\n")
        out.flush()

    stop_flag.set()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
