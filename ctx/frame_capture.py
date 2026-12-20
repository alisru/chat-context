"""Headless Chromium frame & contact-sheet capture for local web viewers (e.g. S.P.E.A.R. v2 viewer.html).

Stitches multiple live canvas frames into a single compact JPEG contact sheet
with zero Pillow dependency (uses an offscreen HTML <canvas> inside Chromium)
and returns both the saved file path and an MCP image content block.
"""

from __future__ import annotations

import base64
import json
import math
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

DEFAULT_VIEWER_URL = "http://127.0.0.1:5173/viewer.html"
DEFAULT_OUT_DIR = Path(__file__).resolve().parent.parent / "data" / "exports" / "frames"

_ALLOWED_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


def _is_local_url(url: str) -> bool:
    try:
        parsed = urlparse(url)
        return parsed.scheme in ("http", "https") and (parsed.hostname or "").lower() in _ALLOWED_LOCAL_HOSTS
    except Exception:
        return False


def _safe_slug(val: str) -> str:
    s = re.sub(r"[^A-Za-z0-9_-]+", "_", (val or "frame").strip())
    return s.strip("_")[:48] or "frame"


def capture_viewer_frames(
    *,
    url: str = "",
    spell_id: str = "",
    grade: int = 0,
    frames: int = 4,
    interval_ms: int = 750,
    warmup_ms: int = 450,
    canvas_selector: str = "#simACanvas",
    return_image: bool = True,
) -> dict[str, Any]:
    target_url = (url or DEFAULT_VIEWER_URL).strip()
    if not _is_local_url(target_url):
        return {
            "ok": False,
            "error": f"Only localhost URLs are permitted for capture_frames (got {target_url!r}).",
        }

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return {
            "ok": False,
            "error": (
                "Python 'playwright' is not installed in the Chat Context environment. "
                "Install it once with: pip install playwright && playwright install chromium"
            ),
        }

    n_frames = max(1, min(int(frames or 4), 9))
    step_ms = max(150, min(int(interval_ms or 750), 5000))
    warm_ms = max(0, min(int(warmup_ms or 450), 5000))
    spell = (spell_id or "").strip()
    g_num = int(grade or 0)

    console_errors: list[str] = []
    page_errors: list[str] = []
    samples: list[dict[str, Any]] = []
    frame_data_urls: list[str] = []
    title_text = ""

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
            page.on("pageerror", lambda err: page_errors.append(str(err)))

            page.goto(target_url, wait_until="domcontentloaded", timeout=15000)
            page.wait_for_selector(canvas_selector, timeout=10000)

            # Filter and select spell if provided
            if spell:
                page.evaluate(
                    """(spellId) => {
                        const search = document.getElementById('searchInput');
                        if (search) {
                            search.value = spellId;
                            search.dispatchEvent(new Event('input', { bubbles: true }));
                        }
                        const list = document.getElementById('catalogList');
                        if (!list) return false;
                        const upper = spellId.toUpperCase();
                        const items = Array.from(list.querySelectorAll('button, li, .catalog-item, [data-id]'));
                        const exact = items.find(el => (el.textContent || '').toUpperCase().includes(upper));
                        const target = exact || items[0];
                        if (target) { target.click(); return true; }
                        return false;
                    }""",
                    spell,
                )
                page.wait_for_timeout(120)

            # Select grade (G1-G7) if provided
            if 1 <= g_num <= 7:
                page.evaluate(
                    """(g) => {
                        const sel = document.getElementById('gradeASelect');
                        if (!sel) return false;
                        const opts = Array.from(sel.options);
                        const match = opts.find(o => o.value === String(g) || o.text.includes('G' + g));
                        if (match) {
                            sel.value = match.value;
                            sel.dispatchEvent(new Event('change', { bubbles: true }));
                            return true;
                        }
                        return false;
                    }""",
                    g_num,
                )
                page.wait_for_timeout(100)

            # Reset sim so timing starts cleanly at t=0
            page.evaluate(
                """() => {
                    const btn = document.getElementById('resetSimsBtn');
                    if (btn) btn.click();
                }"""
            )
            if warm_ms > 0:
                page.wait_for_timeout(warm_ms)

            title_text = page.evaluate(
                """() => {
                    const lbl = document.getElementById('simALabel');
                    const t = document.getElementById('selTitle');
                    return (lbl && lbl.textContent) || (t && t.textContent) || document.title || '';
                }"""
            ).strip()

            t0 = time.monotonic()
            for idx in range(n_frames):
                if idx > 0:
                    page.wait_for_timeout(step_ms)
                elapsed_s = round(time.monotonic() - t0 + (warm_ms / 1000.0), 2)
                snap = page.evaluate(
                    """(sel) => {
                        const canvas = document.querySelector(sel);
                        if (!canvas) return null;
                        let dataUrl = '';
                        try { dataUrl = canvas.toDataURL('image/png'); } catch (e) { dataUrl = ''; }
                        const statsEl = document.getElementById('simAStats');
                        const teleEl = document.getElementById('simATelemetry');
                        return {
                            dataUrl,
                            w: canvas.width || 640,
                            h: canvas.height || 360,
                            stats: statsEl ? (statsEl.textContent || '').trim() : '',
                            telemetry: teleEl ? (teleEl.textContent || '').replace(/\\s+/g, ' ').trim() : '',
                        };
                    }""",
                    canvas_selector,
                )
                if not snap or not snap.get("dataUrl"):
                    continue
                frame_data_urls.append(snap["dataUrl"])
                samples.append({
                    "frame": idx + 1,
                    "t_s": elapsed_s,
                    "stats": snap.get("stats", ""),
                    "telemetry": snap.get("telemetry", "")[:220],
                })

            if not frame_data_urls:
                return {
                    "ok": False,
                    "error": f"No canvas frames captured from selector {canvas_selector!r}.",
                    "console_errors": console_errors[:10],
                    "page_errors": page_errors[:10],
                }

            # Stitch frames into a crisp JPEG contact sheet right inside Chromium
            cols = 1 if len(frame_data_urls) == 1 else (2 if len(frame_data_urls) <= 4 else 3)
            rows = math.ceil(len(frame_data_urls) / cols)
            sheet_b64 = page.evaluate(
                """async ({urls, labels, title, cols, rows}) => {
                    const loadImg = (src) => new Promise((resolve, reject) => {
                        const img = new Image();
                        img.onload = () => resolve(img);
                        img.onerror = reject;
                        img.src = src;
                    });
                    const imgs = await Promise.all(urls.map(loadImg));
                    const tileW = Math.min(640, imgs[0].naturalWidth || 640);
                    const aspect = (imgs[0].naturalHeight || 360) / (imgs[0].naturalWidth || 640);
                    const tileH = Math.round(tileW * aspect);
                    const pad = 8;
                    const headerH = title ? 30 : 0;
                    const footerH = 22;

                    const out = document.createElement('canvas');
                    out.width = cols * tileW + (cols + 1) * pad;
                    out.height = headerH + rows * (tileH + footerH) + (rows + 1) * pad;
                    const ctx = out.getContext('2d');
                    ctx.fillStyle = '#0b1020';
                    ctx.fillRect(0, 0, out.width, out.height);

                    if (title) {
                        ctx.fillStyle = '#f8fafc';
                        ctx.font = 'bold 14px ui-monospace, Consolas, monospace';
                        ctx.fillText(title, pad + 2, 20);
                    }

                    for (let i = 0; i < imgs.length; i++) {
                        const c = i % cols;
                        const r = Math.floor(i / cols);
                        const x = pad + c * (tileW + pad);
                        const y = headerH + pad + r * (tileH + footerH + pad);
                        ctx.drawImage(imgs[i], x, y, tileW, tileH);
                        ctx.strokeStyle = '#334155';
                        ctx.lineWidth = 1;
                        ctx.strokeRect(x, y, tileW, tileH);
                        ctx.fillStyle = '#0f172a';
                        ctx.fillRect(x, y + tileH, tileW, footerH);
                        ctx.fillStyle = '#7dd3fc';
                        ctx.font = '12px ui-monospace, Consolas, monospace';
                        ctx.fillText(labels[i] || '', x + 6, y + tileH + 15);
                    }
                    return out.toDataURL('image/jpeg', 0.84).split(',')[1];
                }""",
                {
                    "urls": frame_data_urls,
                    "labels": [f"t={s['t_s']:.2f}s  |  {s['stats']}" for s in samples],
                    "title": f"{title_text}  ({len(samples)} frames)" if title_text else "",
                    "cols": cols,
                    "rows": rows,
                },
            )
        finally:
            browser.close()

    jpeg_bytes = base64.b64decode(sheet_b64)
    DEFAULT_OUT_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    fname = f"{ts}_{_safe_slug(spell or 'viewer')}_g{g_num or 'auto'}.jpg"
    out_file = DEFAULT_OUT_DIR / fname
    out_file.write_bytes(jpeg_bytes)

    summary: dict[str, Any] = {
        "ok": True,
        "path": str(out_file),
        "size_bytes": len(jpeg_bytes),
        "url": target_url,
        "spell_id": spell,
        "grade": g_num or None,
        "title": title_text,
        "frames": len(samples),
        "samples": samples,
        "console_errors": console_errors[:10],
        "page_errors": page_errors[:10],
    }

    if return_image:
        summary["_mcp_content"] = [
            {"type": "text", "text": json.dumps(summary, ensure_ascii=False)},
            {"type": "image", "data": sheet_b64, "mimeType": "image/jpeg"},
        ]

    return summary
