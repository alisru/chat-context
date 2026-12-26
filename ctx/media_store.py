"""
Media Storage, Per-Category Storage Options, Live Size Breakdown, and In-App Image Converter.

Stores harvested AI-generated chat images as content-addressed files in
`data/media/<sha256[:16]>.<ext>` (keeping `chats.sqlite` lean and fast), with:
  - Original format preserved by default (PNG / JPEG / WebP / GIF / SVG)
  - Optional WebP compression on ingest (when Pillow is available)
  - Built-in single-image & batch converter (PNG <-> JPEG <-> WebP)
  - Per-category storage toggles (canvases, user images, AI images, ZIP uploads, auto-scribe)
  - Live disk-usage breakdown across SQLite DBs, vectors, media, uploads, and backups
"""

from __future__ import annotations

import base64
import hashlib
import html as _html
import io
import json
import os
import re
import tempfile
import time
from datetime import datetime, timezone


def _atomic_write_bytes(dest: Path, data: bytes) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=dest.parent, prefix=f".{dest.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, dest)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
from pathlib import Path
from typing import Any

try:
    from .db import DATA_ROOT as ROOT_DIR
except Exception:
    ROOT_DIR = Path(__file__).resolve().parent.parent

DEFAULT_STORAGE_SETTINGS: dict[str, Any] = {
    "store_canvases": True,
    "store_user_images": False,
    "store_ai_images": True,
    "store_zip_uploads": True,
    "store_auto_scribe": False,
    "image_format_mode": "original",  # "original" | "webp"
    "image_webp_quality": 85,
    "max_image_mb": 15,
}

_MIME_TO_EXT = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/svg+xml": ".svg",
    "image/bmp": ".bmp",
    "image/avif": ".avif",
}

_EXT_TO_MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".svg": "image/svg+xml",
    ".bmp": "image/bmp",
    ".avif": "image/avif",
}


def _data_dir(root_dir: Path | None = None) -> Path:
    env_dir = os.environ.get("CHAT_CONTEXT_DATA_DIR")
    if env_dir:
        return Path(env_dir)
    if root_dir:
        return Path(root_dir) / "data"
    env_db = os.environ.get("CHAT_CONTEXT_DB")
    if env_db:
        return Path(env_db).resolve().parent
    return ROOT_DIR / "data"


def get_media_dir(root_dir: Path | None = None) -> Path:
    d = _data_dir(root_dir) / "media"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _settings_path(root_dir: Path | None = None) -> Path:
    return _data_dir(root_dir) / "storage_settings.json"


def has_pillow() -> bool:
    try:
        import PIL.Image  # noqa: F401
        return True
    except Exception:
        return False


def format_bytes(n: int) -> str:
    val = float(max(0, int(n or 0)))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if val < 1024.0 or unit == "TB":
            return f"{val:.0f} {unit}" if unit == "B" else f"{val:.2f} {unit}"
        val /= 1024.0
    return f"{val:.2f} TB"


def load_storage_settings(root_dir: Path | None = None) -> dict[str, Any]:
    cfg = dict(DEFAULT_STORAGE_SETTINGS)
    p = _settings_path(root_dir)
    if p.is_file():
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                cfg.update(raw)
        except Exception:
            pass
    cfg["pillow_available"] = has_pillow()
    return cfg


def save_storage_settings(updates: dict[str, Any], root_dir: Path | None = None) -> dict[str, Any]:
    cfg = load_storage_settings(root_dir)
    cfg.pop("pillow_available", None)
    for k in DEFAULT_STORAGE_SETTINGS:
        if k in updates:
            val = updates[k]
            if k in ("image_webp_quality", "max_image_mb"):
                try:
                    val = int(val)
                except Exception:
                    continue
                if k == "image_webp_quality":
                    val = max(20, min(100, val))
                elif k == "max_image_mb":
                    val = max(1, min(100, val))
            elif k == "image_format_mode":
                val = "webp" if str(val).lower() == "webp" else "original"
            else:
                val = bool(val)
            cfg[k] = val
    p = _settings_path(root_dir)
    _atomic_write_bytes(p, json.dumps(cfg, indent=2).encode("utf-8"))
    cfg["pillow_available"] = has_pillow()
    return cfg


def ensure_media_schema(con) -> None:
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS media_assets (
            id TEXT PRIMARY KEY,
            chat_id TEXT DEFAULT '',
            role TEXT DEFAULT 'unknown',
            source_url TEXT DEFAULT '',
            mime_type TEXT NOT NULL,
            original_mime TEXT DEFAULT '',
            ext TEXT NOT NULL,
            width INTEGER DEFAULT 0,
            height INTEGER DEFAULT 0,
            byte_size INTEGER DEFAULT 0,
            sha256 TEXT NOT NULL,
            rel_path TEXT NOT NULL,
            alt_text TEXT DEFAULT '',
            workspace TEXT DEFAULT 'default',
            created TEXT NOT NULL
        )
        """
    )
    con.execute("CREATE INDEX IF NOT EXISTS idx_media_chat ON media_assets(chat_id)")
    con.execute("CREATE INDEX IF NOT EXISTS idx_media_sha ON media_assets(sha256)")
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS media_chat_links (
            media_id TEXT NOT NULL,
            chat_id TEXT NOT NULL,
            role TEXT DEFAULT 'unknown',
            alt_text TEXT DEFAULT '',
            created TEXT NOT NULL,
            PRIMARY KEY (media_id, chat_id)
        )
        """
    )
    con.execute("CREATE INDEX IF NOT EXISTS idx_media_chat_links_chat ON media_chat_links(chat_id)")
    con.commit()


def _detect_mime_from_bytes(raw: bytes, hint_mime: str = "", hint_name: str = "") -> tuple[str, str]:
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png", ".png"
    if raw.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", ".jpg"
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp", ".webp"
    if raw[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif", ".gif"
    if raw.startswith(b"BM"):
        return "image/bmp", ".bmp"
    head = raw[:512].lstrip()
    head_low = head.lower()
    if (
        head_low.startswith(b"<svg")
        or head_low.startswith(b"<!doctype svg")
        or (head_low.startswith(b"<?xml") and b"<svg" in head_low)
    ):
        return "image/svg+xml", ".svg"

    hm = (hint_mime or "").split(";")[0].strip().lower()
    if hm in _MIME_TO_EXT:
        return hm, _MIME_TO_EXT[hm]
    ext = Path(hint_name or "").suffix.lower()
    if ext in _EXT_TO_MIME:
        return _EXT_TO_MIME[ext], ".jpg" if ext == ".jpeg" else ext
    return "image/png", ".png"


def _probe_dimensions(raw: bytes) -> tuple[int, int]:
    try:
        from PIL import Image
        with Image.open(io.BytesIO(raw)) as im:
            return int(im.width), int(im.height)
    except Exception:
        return 0, 0


def convert_image_bytes(raw: bytes, target_format: str, quality: int = 85) -> tuple[bytes, str, str]:
    """Convert image bytes to png, jpg, or webp using Pillow. Returns (new_bytes, mime, ext)."""
    fmt = (target_format or "").strip().lower()
    if fmt == "jpeg":
        fmt = "jpg"
    if fmt not in ("png", "jpg", "webp"):
        raise ValueError(f"Unsupported target format: {target_format} (choose png, jpg, or webp)")
    try:
        from PIL import Image
    except ImportError as exc:
        raise RuntimeError("Pillow (PIL) is required for image conversion. Install with: pip install Pillow") from exc

    q = max(20, min(100, int(quality or 85)))
    with Image.open(io.BytesIO(raw)) as im:
        out = io.BytesIO()
        if fmt == "jpg":
            if im.mode in ("RGBA", "LA", "P"):
                bg = Image.new("RGB", im.size, (255, 255, 255))
                im_rgba = im.convert("RGBA")
                bg.paste(im_rgba, mask=im_rgba.split()[-1])
                bg.save(out, format="JPEG", quality=q, optimize=True)
            else:
                im.convert("RGB").save(out, format="JPEG", quality=q, optimize=True)
            return out.getvalue(), "image/jpeg", ".jpg"
        if fmt == "webp":
            im.save(out, format="WEBP", quality=q, method=4)
            return out.getvalue(), "image/webp", ".webp"
        # png
        im.save(out, format="PNG", optimize=True)
        return out.getvalue(), "image/png", ".png"


def save_media_asset(
    con,
    *,
    raw_bytes: bytes,
    chat_id: str = "",
    role: str = "unknown",
    source_url: str = "",
    mime_hint: str = "",
    filename_hint: str = "",
    alt_text: str = "",
    workspace: str = "default",
    root_dir: Path | None = None,
) -> dict[str, Any]:
    ensure_media_schema(con)
    cfg = load_storage_settings(root_dir)

    role_norm = (role or "unknown").strip().lower()
    if role_norm in ("assistant", "model", "ai"):
        role_norm = "assistant"
        if not cfg.get("store_ai_images", True):
            return {"ok": True, "skipped": True, "reason": "store_ai_images is disabled"}
    else:
        return {"ok": True, "skipped": True, "reason": "only ai-generated images are stored"}

    if not raw_bytes:
        return {"ok": False, "error": "Empty image payload"}

    max_bytes = int(cfg.get("max_image_mb", 15)) * 1024 * 1024
    if len(raw_bytes) > max_bytes:
        return {
            "ok": False,
            "skipped": True,
            "error": f"Image exceeds max_image_mb limit ({format_bytes(len(raw_bytes))} > {cfg.get('max_image_mb', 15)} MB)",
        }

    orig_mime, ext = _detect_mime_from_bytes(raw_bytes, mime_hint, filename_hint)
    final_bytes = raw_bytes
    final_mime = orig_mime

    # Optional WebP compression on ingest (skip SVG & GIF so animations/vectors stay intact)
    if (
        cfg.get("image_format_mode") == "webp"
        and orig_mime not in ("image/webp", "image/svg+xml", "image/gif")
        and has_pillow()
    ):
        try:
            final_bytes, final_mime, ext = convert_image_bytes(
                raw_bytes, "webp", quality=int(cfg.get("image_webp_quality", 85))
            )
        except Exception:
            # Keep original format cleanly on any conversion error
            final_bytes = raw_bytes
            final_mime = orig_mime

    sha = hashlib.sha256(final_bytes).hexdigest()
    media_id = f"img-{sha[:16]}"
    media_dir = get_media_dir(root_dir)
    fname = f"{sha[:16]}{ext}"
    file_path = media_dir / fname
    rel_path = f"media/{fname}"
    w, h = _probe_dimensions(final_bytes)
    now = datetime.now(timezone.utc).isoformat()
    import time as _time
    import sqlite3 as _sqlite3

    def _exec_media_writes() -> None:
        if not file_path.exists():
            _atomic_write_bytes(file_path, final_bytes)
        con.execute(
            """
            INSERT INTO media_assets
                (id, chat_id, role, source_url, mime_type, original_mime, ext, width, height, byte_size, sha256, rel_path, alt_text, workspace, created)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                chat_id = CASE WHEN media_assets.chat_id = '' THEN excluded.chat_id ELSE media_assets.chat_id END,
                alt_text = CASE WHEN media_assets.alt_text = '' THEN excluded.alt_text ELSE media_assets.alt_text END
            """,
            (
                media_id,
                chat_id or "",
                role_norm,
                (source_url or "")[:1000],
                final_mime,
                orig_mime,
                ext,
                w,
                h,
                len(final_bytes),
                sha,
                rel_path,
                (alt_text or "")[:500],
                workspace or "default",
                now,
            ),
        )
        if chat_id:
            con.execute(
                """
                INSERT INTO media_chat_links (media_id, chat_id, role, alt_text, created)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(media_id, chat_id) DO UPDATE SET
                    alt_text = CASE WHEN media_chat_links.alt_text = '' THEN excluded.alt_text ELSE media_chat_links.alt_text END
                """,
                (media_id, chat_id, role_norm, (alt_text or "")[:500], now),
            )
        con.commit()

    last_err: Exception | None = None
    for attempt in range(6):
        try:
            _exec_media_writes()
            last_err = None
            break
        except _sqlite3.OperationalError as exc:
            last_err = exc
            if "locked" not in str(exc).lower() or attempt == 5:
                raise
            try:
                con.rollback()
            except Exception:
                pass
            _time.sleep(0.08 * (2 ** attempt))
    if last_err is not None:
        raise last_err
    return {
        "ok": True,
        "id": media_id,
        "chat_id": chat_id or "",
        "role": role_norm,
        "mime_type": final_mime,
        "original_mime": orig_mime,
        "ext": ext,
        "width": w,
        "height": h,
        "byte_size": len(final_bytes),
        "size_human": format_bytes(len(final_bytes)),
        "url": f"/api/media/{media_id}/file",
    }


def list_media_assets(
    con,
    *,
    chat_id: str = "",
    role: str = "",
    limit: int = 120,
) -> list[dict[str, Any]]:
    ensure_media_schema(con)
    clauses = []
    params: list[Any] = []
    if chat_id:
        clauses.append("(m.chat_id = ? OR m.id IN (SELECT media_id FROM media_chat_links WHERE chat_id = ?))")
        params.extend([chat_id, chat_id])
    if role and role != "all":
        clauses.append("m.role = ?")
        params.append(role)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    try:
        rows = con.execute(
            f"""
            SELECT m.id, m.chat_id, m.role, m.source_url, m.mime_type, m.original_mime, m.ext, m.width, m.height,
                   m.byte_size, m.sha256, m.rel_path, m.alt_text, m.workspace, m.created,
                   COALESCE(c.title, '') AS chat_title
            FROM media_assets m
            LEFT JOIN chats c ON c.id = m.chat_id
            {where}
            ORDER BY m.created DESC
            LIMIT ?
            """,
            (*params, max(1, min(int(limit or 120), 500))),
        ).fetchall()
    except Exception:
        rows = con.execute(
            f"""
            SELECT m.id, m.chat_id, m.role, m.source_url, m.mime_type, m.original_mime, m.ext, m.width, m.height,
                   m.byte_size, m.sha256, m.rel_path, m.alt_text, m.workspace, m.created,
                   '' AS chat_title
            FROM media_assets m
            {where}
            ORDER BY m.created DESC
            LIMIT ?
            """,
            (*params, max(1, min(int(limit or 120), 500))),
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["size_human"] = format_bytes(d.get("byte_size", 0))
        d["url"] = f"/api/media/{d['id']}/file"
        out.append(d)
    return out


def convert_stored_media(
    con,
    *,
    media_id: str = "all",
    target_format: str = "webp",
    quality: int = 85,
    root_dir: Path | None = None,
) -> dict[str, Any]:
    ensure_media_schema(con)
    fmt = (target_format or "webp").strip().lower()
    if fmt == "jpeg":
        fmt = "jpg"
    if fmt not in ("png", "jpg", "webp"):
        return {"ok": False, "error": f"Unsupported target format: {target_format}"}
    if not has_pillow():
        return {"ok": False, "error": "Pillow is not installed. Run: pip install Pillow"}

    if media_id and media_id != "all":
        rows = con.execute("SELECT * FROM media_assets WHERE id = ?", (media_id,)).fetchall()
    else:
        rows = con.execute("SELECT * FROM media_assets").fetchall()

    data_root = _data_dir(root_dir)
    media_dir = get_media_dir(root_dir)
    converted = 0
    skipped = 0
    bytes_before = 0
    bytes_after = 0
    errors: list[str] = []

    for r in rows:
        d = dict(r)
        if d["mime_type"] in ("image/svg+xml", "image/gif"):
            skipped += 1
            continue
        if d["ext"].lstrip(".") == fmt:
            skipped += 1
            continue
        data_root_resolved = data_root.resolve()
        old_path = (data_root_resolved / d["rel_path"]).resolve()
        if not old_path.is_relative_to(data_root_resolved) or not old_path.is_file():
            skipped += 1
            continue
        try:
            raw = old_path.read_bytes()
            bytes_before += len(raw)
            new_bytes, new_mime, new_ext = convert_image_bytes(raw, fmt, quality=quality)
            bytes_after += len(new_bytes)
            new_sha = hashlib.sha256(new_bytes).hexdigest()
            new_fname = f"{new_sha[:16]}{new_ext}"
            new_path = media_dir / new_fname
            _atomic_write_bytes(new_path, new_bytes)
            new_rel = f"media/{new_fname}"
            con.execute(
                "UPDATE media_assets SET mime_type=?, ext=?, byte_size=?, sha256=?, rel_path=? WHERE id=?",
                (new_mime, new_ext, len(new_bytes), new_sha, new_rel, d["id"]),
            )
            # Remove old file only if no other row references it
            other = con.execute(
                "SELECT COUNT(*) FROM media_assets WHERE rel_path = ? AND id != ?",
                (d["rel_path"], d["id"]),
            ).fetchone()[0]
            if other == 0 and old_path != new_path and old_path.exists():
                old_path.unlink(missing_ok=True)
            converted += 1
        except Exception as exc:
            errors.append(f"{d['id']}: {exc}")

    con.commit()
    saved = max(0, bytes_before - bytes_after)
    return {
        "ok": True,
        "target_format": fmt,
        "converted": converted,
        "skipped": skipped,
        "bytes_before": bytes_before,
        "bytes_after": bytes_after,
        "saved_bytes": saved,
        "saved_human": format_bytes(saved),
        "errors": errors[:10],
    }


def delete_media_asset(con, media_id: str, root_dir: Path | None = None) -> bool:
    ensure_media_schema(con)
    row = con.execute("SELECT rel_path FROM media_assets WHERE id = ?", (media_id,)).fetchone()
    if not row:
        return False
    rel_path = row["rel_path"]
    con.execute("DELETE FROM media_chat_links WHERE media_id = ?", (media_id,))
    con.execute("DELETE FROM media_assets WHERE id = ?", (media_id,))
    con.commit()
    still_used = con.execute("SELECT COUNT(*) FROM media_assets WHERE rel_path = ?", (rel_path,)).fetchone()[0]
    if still_used == 0:
        data_root_resolved = _data_dir(root_dir).resolve()
        fp = (data_root_resolved / rel_path).resolve()
        if fp.is_relative_to(data_root_resolved) and fp.is_file():
            fp.unlink(missing_ok=True)
    return True


def prune_all_media(con, root_dir: Path | None = None) -> dict[str, Any]:
    ensure_media_schema(con)
    media_dir = get_media_dir(root_dir)
    removed_files = 0
    freed_bytes = 0
    for fp in media_dir.glob("*"):
        if fp.is_file():
            freed_bytes += fp.stat().st_size
            fp.unlink(missing_ok=True)
            removed_files += 1
    con.execute("DELETE FROM media_chat_links")
    con.execute("DELETE FROM media_assets")
    con.commit()
    return {
        "ok": True,
        "removed_files": removed_files,
        "freed_bytes": freed_bytes,
        "freed_human": format_bytes(freed_bytes),
    }


def _dir_size(path: Path) -> tuple[int, int]:
    if not path.exists():
        return 0, 0
    total = 0
    count = 0
    for fp in path.rglob("*"):
        if fp.is_file():
            try:
                total += fp.stat().st_size
                count += 1
            except OSError:
                pass
    return total, count


_STORAGE_STATS_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}


def compute_storage_stats(con=None, root_dir: Path | None = None, *, max_age_s: float = 0.0) -> dict[str, Any]:
    data_root = _data_dir(root_dir)
    cache_key = str(data_root)
    now_mono = time.monotonic()
    if max_age_s > 0:
        cached = _STORAGE_STATS_CACHE.get(cache_key)
        if cached and (now_mono - cached[0]) < max_age_s:
            return dict(cached[1])
    buckets: dict[str, dict[str, Any]] = {}

    # 1. Main chats.sqlite (+ WAL/SHM)
    chats_bytes = 0
    chats_files = 0
    for name in ("chats.sqlite", "chats.sqlite-wal", "chats.sqlite-shm", "canvases.sqlite", "canvases.sqlite-wal", "canvases.sqlite-shm"):
        p = data_root / name
        if p.is_file():
            chats_bytes += p.stat().st_size
            chats_files += 1
    # Also include workspace sqlite DBs
    for p in data_root.glob("chats_*.sqlite*"):
        if p.is_file():
            chats_bytes += p.stat().st_size
            chats_files += 1
    buckets["chats_db"] = {"label": "Chats & Canvases DB", "bytes": chats_bytes, "human": format_bytes(chats_bytes), "files": chats_files}

    # 2. Auto-Scribe DB
    scribe_bytes = 0
    scribe_files = 0
    for name in ("scribe.sqlite", "scribe.sqlite-wal", "scribe.sqlite-shm"):
        p = data_root / name
        if p.is_file():
            scribe_bytes += p.stat().st_size
            scribe_files += 1
    buckets["scribe_db"] = {"label": "Auto-Scribe DB", "bytes": scribe_bytes, "human": format_bytes(scribe_bytes), "files": scribe_files}

    # 3. Vector sidecars
    vec_bytes = 0
    vec_files = 0
    if data_root.exists():
        for p in data_root.iterdir():
            if p.is_file() and (p.name.startswith("fractal") or p.suffix.lower() in (".npy", ".npz", ".mmap", ".bin")):
                vec_bytes += p.stat().st_size
                vec_files += 1
            elif p.is_dir() and p.name.startswith("fractal"):
                b, c = _dir_size(p)
                vec_bytes += b
                vec_files += c
    buckets["vectors"] = {"label": "Vector Sidecars", "bytes": vec_bytes, "human": format_bytes(vec_bytes), "files": vec_files}

    # 4. Harvested Images (data/media)
    media_dir = data_root / "media"
    media_bytes, media_files = _dir_size(media_dir)
    by_ext: dict[str, int] = {}
    if media_dir.exists():
        for fp in media_dir.iterdir():
            if fp.is_file():
                e = fp.suffix.lower().lstrip(".") or "other"
                by_ext[e] = by_ext.get(e, 0) + 1
    buckets["media_images"] = {
        "label": "Harvested Images",
        "bytes": media_bytes,
        "human": format_bytes(media_bytes),
        "files": media_files,
        "by_ext": by_ext,
    }

    # 5. MCP Uploads
    up_bytes, up_files = _dir_size(data_root / "mcp_uploads")
    buckets["mcp_uploads"] = {"label": "MCP ZIP / File Uploads", "bytes": up_bytes, "human": format_bytes(up_bytes), "files": up_files}

    # 6. Backups
    bak_bytes, bak_files = _dir_size(data_root / "backups")
    buckets["backups"] = {"label": "Edit Backups", "bytes": bak_bytes, "human": format_bytes(bak_bytes), "files": bak_files}

    total_bytes = sum(b["bytes"] for b in buckets.values())
    total_files = sum(b["files"] for b in buckets.values())
    res_stats = {
        "ok": True,
        "data_dir": str(data_root),
        "total_bytes": total_bytes,
        "total_human": format_bytes(total_bytes),
        "total_files": total_files,
        "buckets": buckets,
        "settings": load_storage_settings(root_dir),
    }
    _STORAGE_STATS_CACHE[cache_key] = (now_mono, res_stats)
    return dict(res_stats)


def render_media_manager_html() -> str:
    return r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Chat Context — Media, Converter &amp; Storage</title>
<style>
  :root {
    --bg: #0b0f17;
    --panel: #111827;
    --panel2: #162033;
    --border: #243047;
    --text: #e5edf7;
    --muted: #8b9bb4;
    --cyan: #22d3ee;
    --emerald: #34d399;
    --amber: #fbbf24;
    --red: #f87171;
  }
  * { box-sizing: border-box; }
  body { margin: 0; background: var(--bg); color: var(--text); font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; min-height: 100vh; }
  header {
    position: sticky; top: 0; z-index: 20;
    background: rgba(11, 15, 23, 0.92); backdrop-filter: blur(10px);
    border-bottom: 1px solid var(--border); padding: 12px 20px;
    display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px;
  }
  .brand { font-weight: 800; font-size: 15px; display: flex; align-items: center; gap: 10px; }
  .pill { font-size: 11px; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; padding: 3px 8px; border-radius: 999px; border: 1px solid rgba(34,211,238,0.4); background: rgba(34,211,238,0.1); color: var(--cyan); }
  .btn { appearance: none; border: 1px solid var(--border); background: var(--panel2); color: var(--text); padding: 6px 11px; border-radius: 7px; font-size: 12px; font-weight: 600; cursor: pointer; text-decoration: none; display: inline-flex; align-items: center; gap: 6px; }
  .btn:hover { border-color: var(--cyan); color: #fff; }
  .btn-primary { background: var(--cyan); color: #05111b; border-color: var(--cyan); }
  .btn-danger { background: rgba(248,113,113,0.15); border-color: rgba(248,113,113,0.45); color: #fecaca; }
  main { max-width: 1240px; margin: 0 auto; padding: 18px 20px 48px; display: flex; flex-direction: column; gap: 18px; }
  .card { background: var(--panel); border: 1px solid var(--border); border-radius: 12px; padding: 16px; }
  .card h2 { margin: 0 0 12px; font-size: 14px; color: #fff; display: flex; align-items: center; justify-content: space-between; gap: 8px; }
  .stats-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(175px, 1fr)); gap: 10px; }
  .stat { background: var(--bg); border: 1px solid var(--border); border-radius: 9px; padding: 11px 12px; }
  .stat-lbl { font-size: 11px; color: var(--muted); }
  .stat-val { font-size: 18px; font-weight: 800; color: var(--cyan); font-family: ui-monospace, SFMono-Regular, Menlo, monospace; margin-top: 4px; }
  .stat-sub { font-size: 11px; color: var(--muted); margin-top: 2px; }
  .toggles { display: grid; grid-template-columns: repeat(auto-fill, minmax(220px, 1fr)); gap: 10px; }
  .tog { display: flex; align-items: center; gap: 8px; background: var(--bg); border: 1px solid var(--border); border-radius: 8px; padding: 9px 11px; font-size: 12px; cursor: pointer; }
  .tog input { accent-color: var(--cyan); }
  .row { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; margin-top: 12px; }
  select, input[type="number"] { background: var(--bg); border: 1px solid var(--border); color: var(--text); border-radius: 7px; padding: 6px 9px; font-size: 12px; }
  .gallery { display: grid; grid-template-columns: repeat(auto-fill, minmax(240px, 1fr)); gap: 12px; }
  .img-card { background: var(--bg); border: 1px solid var(--border); border-radius: 10px; overflow: hidden; display: flex; flex-direction: column; }
  .img-thumb { width: 100%; height: 165px; object-fit: contain; background: #060910; border-bottom: 1px solid var(--border); }
  .img-body { padding: 10px; display: flex; flex-direction: column; gap: 6px; font-size: 11px; }
  .img-meta { color: var(--muted); font-family: ui-monospace, SFMono-Regular, Menlo, monospace; display: flex; justify-content: space-between; }
  .img-actions { display: flex; flex-wrap: wrap; gap: 5px; margin-top: 4px; }
  .mini { padding: 3px 7px; font-size: 10px; border-radius: 5px; }
  .toast { position: fixed; right: 18px; bottom: 18px; background: #0f2433; border: 1px solid var(--cyan); color: #fff; padding: 9px 14px; border-radius: 8px; font-size: 12px; display: none; z-index: 60; }
</style>
</head>
<body>
<header>
  <div class="brand">
    <span>Media, Converter &amp; Storage</span>
    <span class="pill" id="total-pill">Loading...</span>
  </div>
  <div style="display:flex;gap:8px;flex-wrap:wrap;">
    <a class="btn" href="/">&larr; Dashboard</a>
    <a class="btn" href="/control-panel">Control Panel</a>
    <a class="btn" href="/apps">Apps Shelf</a>
  </div>
</header>

<main>
  <section class="card">
    <h2>
      <span>Disk Storage Breakdown</span>
      <button class="btn" id="refresh-btn">Refresh</button>
    </h2>
    <div id="stats-grid" class="stats-grid"></div>
  </section>

  <section class="card">
    <h2><span>What Chat Context Stores</span></h2>
    <div class="toggles">
      <label class="tog"><input type="checkbox" id="opt-canvases" /> <span>Canvases &amp; Hosted Apps</span></label>
      <label class="tog"><input type="checkbox" id="opt-ai-img" /> <span>AI-Generated Images</span></label>
      <label class="tog"><input type="checkbox" id="opt-zips" /> <span>MCP ZIP &amp; File Uploads</span></label>
      <label class="tog"><input type="checkbox" id="opt-scribe" /> <span>Auto-Scribe (scribe.sqlite)</span></label>
    </div>
    <div class="row">
      <label style="font-size:12px;color:var(--muted);">Default Image Format:
        <select id="opt-fmt">
          <option value="original">Original Format (PNG / JPG / etc.)</option>
          <option value="webp">Compress to WebP on Ingest</option>
        </select>
      </label>
      <label style="font-size:12px;color:var(--muted);">WebP Quality:
        <input type="number" id="opt-q" min="20" max="100" value="85" style="width:68px;" />
      </label>
      <label style="font-size:12px;color:var(--muted);">Max Image (MB):
        <input type="number" id="opt-maxmb" min="1" max="100" value="15" style="width:68px;" />
      </label>
      <button class="btn btn-primary" id="save-opts-btn">Save Storage Options</button>
    </div>
  </section>

  <section class="card">
    <h2>
      <span>In-App Image Converter &amp; Harvested Gallery</span>
      <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
        <input type="search" id="gal-filter" placeholder="Filter chat / alt text..." style="background:var(--bg);border:1px solid var(--border);color:var(--text);border-radius:7px;padding:5px 9px;font-size:12px;" />
        <select id="gal-role">
          <option value="all">All Roles</option>
          <option value="assistant">AI Generated</option>
          <option value="user">User Uploaded</option>
        </select>
        <select id="batch-fmt">
          <option value="webp">WebP (smallest)</option>
          <option value="png">PNG (lossless)</option>
          <option value="jpg">JPEG</option>
        </select>
        <button class="btn btn-primary" id="batch-convert-btn">Convert All Stored Images</button>
        <button class="btn btn-danger" id="prune-btn">Prune All Images</button>
      </div>
    </h2>
    <div id="gallery" class="gallery"></div>
    <div id="gallery-empty" style="display:none;color:var(--muted);font-size:12px;padding:18px 0;">
      No harvested images yet. Normal chat sync and backfill automatically capture visible images when enabled above (reload the Chrome extension once after updates).
    </div>
  </section>
</main>
<div id="media-lightbox" style="display:none;position:fixed;inset:0;background:rgba(5,8,14,0.92);z-index:100;align-items:center;justify-content:center;padding:24px;flex-direction:column;gap:12px;">
  <img id="lb-img" src="" alt="" style="max-width:92vw;max-height:76vh;object-fit:contain;border-radius:8px;border:1px solid var(--border);background:#000;" />
  <div id="lb-meta" style="color:var(--text);font-size:12px;text-align:center;"></div>
  <div style="display:flex;gap:8px;flex-wrap:wrap;">
    <a class="btn" id="lb-dl-orig" href="#">Original</a>
    <a class="btn" id="lb-dl-png" href="#">PNG</a>
    <a class="btn" id="lb-dl-jpg" href="#">JPG</a>
    <a class="btn" id="lb-dl-webp" href="#">WebP</a>
    <button class="btn btn-primary" id="lb-close">Close (Esc)</button>
  </div>
</div>
<div id="toast" class="toast"></div>

<script>
function toast(msg) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.style.display = "block";
  clearTimeout(window.__mt);
  window.__mt = setTimeout(() => { el.style.display = "none"; }, 2600);
}
function esc(s) {
  return String(s || "").replace(/[&<>"']/g, c => ({ "&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;" }[c]));
}
let __allMediaItems = [];
function openMediaLightbox(it) {
  const lb = document.getElementById("media-lightbox");
  document.getElementById("lb-img").src = it.url;
  const dims = (it.width && it.height) ? ` &bull; ${it.width}x${it.height}` : "";
  const chatTxt = it.chat_title || it.chat_id || "unlinked";
  document.getElementById("lb-meta").innerHTML = `<strong>${esc(it.alt_text || it.id)}</strong><br>${esc((it.role || "unknown").toUpperCase())} &bull; ${esc(it.size_human)}${dims} &bull; Chat: ${esc(chatTxt)}`;
  document.getElementById("lb-dl-orig").href = `${it.url}?download=1`;
  document.getElementById("lb-dl-png").href = `${it.url}?fmt=png&download=1`;
  document.getElementById("lb-dl-jpg").href = `${it.url}?fmt=jpg&download=1`;
  document.getElementById("lb-dl-webp").href = `${it.url}?fmt=webp&download=1`;
  lb.style.display = "flex";
}
function closeMediaLightbox() {
  document.getElementById("media-lightbox").style.display = "none";
}
document.getElementById("lb-close").addEventListener("click", closeMediaLightbox);
document.getElementById("media-lightbox").addEventListener("click", (e) => {
  if (e.target.id === "media-lightbox") closeMediaLightbox();
});
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") closeMediaLightbox();
});

function renderGallery() {
  const q = (document.getElementById("gal-filter")?.value || "").trim().toLowerCase();
  const role = document.getElementById("gal-role")?.value || "all";
  const items = __allMediaItems.filter(it => {
    if (role !== "all" && it.role !== role) return false;
    if (!q) return true;
    return [it.alt_text, it.chat_title, it.chat_id, it.id].some(v => String(v || "").toLowerCase().includes(q));
  });
  const gal = document.getElementById("gallery");
  const emp = document.getElementById("gallery-empty");
  if (!items.length) {
    gal.innerHTML = "";
    emp.style.display = "block";
    return;
  }
  emp.style.display = "none";
  gal.innerHTML = items.map((it, i) => `
    <div class="img-card">
      <button type="button" class="lb-open-btn" data-idx="${i}" style="all:unset;cursor:zoom-in;display:block;">
        <img class="img-thumb" src="${esc(it.url)}" loading="lazy" alt="${esc(it.alt_text || it.id)}" />
      </button>
      <div class="img-body">
        <div class="img-meta">
          <span>${esc((it.ext || "").replace(".", "").toUpperCase())} &bull; ${esc(it.size_human)}</span>
          <span>${esc((it.role || "unknown").toUpperCase())}</span>
        </div>
        <div style="color:#fff;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">${esc(it.alt_text || it.id)}</div>
        ${it.chat_id ? `<a class="chat-jump" data-cid="${esc(it.chat_id)}" href="/?chat=${encodeURIComponent(it.chat_id)}" style="color:var(--cyan);font-size:10.5px;text-decoration:none;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">💬 ${esc(it.chat_title || it.chat_id)}</a>` : ""}
        <div class="img-actions">
          <a class="btn mini" href="${esc(it.url)}?download=1">Original</a>
          <a class="btn mini" href="${esc(it.url)}?fmt=png&download=1">PNG</a>
          <a class="btn mini" href="${esc(it.url)}?fmt=jpg&download=1">JPG</a>
          <a class="btn mini" href="${esc(it.url)}?fmt=webp&download=1">WebP</a>
          <button class="btn btn-danger mini del-btn" data-id="${esc(it.id)}">Del</button>
        </div>
      </div>
    </div>
  `).join("");

  gal.querySelectorAll(".lb-open-btn").forEach(btn => {
    btn.addEventListener("click", () => {
      const idx = Number(btn.getAttribute("data-idx"));
      if (items[idx]) openMediaLightbox(items[idx]);
    });
  });
  gal.querySelectorAll(".chat-jump").forEach(a => {
    a.addEventListener("click", (e) => {
      const cid = a.getAttribute("data-cid");
      if (cid && window.parent && window.parent !== window && typeof window.parent.__ccOpenChatFromIframe === "function") {
        e.preventDefault();
        window.parent.__ccOpenChatFromIframe(cid);
      }
    });
  });
  gal.querySelectorAll(".del-btn").forEach(btn => {
    btn.addEventListener("click", async () => {
      const id = btn.getAttribute("data-id");
      await fetch("/api/media/" + encodeURIComponent(id), { method: "DELETE" });
      toast("Deleted " + id);
      loadAll();
    });
  });
}

async function loadAll() {
  const [sRes, mRes] = await Promise.all([
    fetch("/api/storage/stats", { cache: "no-store" }),
    fetch("/api/media?limit=300", { cache: "no-store" })
  ]);
  const stats = await sRes.json();
  const media = await mRes.json();

  document.getElementById("total-pill").textContent = `Total: ${stats.total_human || "0 B"} (${stats.total_files || 0} files)`;

  const buckets = stats.buckets || {};
  document.getElementById("stats-grid").innerHTML = Object.values(buckets).map(b => `
    <div class="stat">
      <div class="stat-lbl">${esc(b.label)}</div>
      <div class="stat-val">${esc(b.human)}</div>
      <div class="stat-sub">${b.files || 0} file(s)</div>
    </div>
  `).join("");

  const cfg = stats.settings || {};
  document.getElementById("opt-canvases").checked = !!cfg.store_canvases;
  document.getElementById("opt-ai-img").checked = !!cfg.store_ai_images;
  document.getElementById("opt-zips").checked = !!cfg.store_zip_uploads;
  document.getElementById("opt-scribe").checked = !!cfg.store_auto_scribe;
  document.getElementById("opt-fmt").value = cfg.image_format_mode || "original";
  document.getElementById("opt-q").value = cfg.image_webp_quality || 85;
  document.getElementById("opt-maxmb").value = cfg.max_image_mb || 15;

  __allMediaItems = media.items || [];
  renderGallery();
}

document.getElementById("gal-filter")?.addEventListener("input", renderGallery);
document.getElementById("gal-role")?.addEventListener("change", renderGallery);

document.getElementById("refresh-btn").addEventListener("click", loadAll);

document.getElementById("save-opts-btn").addEventListener("click", async () => {
  const payload = {
    store_canvases: document.getElementById("opt-canvases").checked,
    store_user_images: false,
    store_ai_images: document.getElementById("opt-ai-img").checked,
    store_zip_uploads: document.getElementById("opt-zips").checked,
    store_auto_scribe: document.getElementById("opt-scribe").checked,
    image_format_mode: document.getElementById("opt-fmt").value,
    image_webp_quality: Number(document.getElementById("opt-q").value || 85),
    max_image_mb: Number(document.getElementById("opt-maxmb").value || 15),
  };
  const res = await fetch("/api/storage/settings", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (res.ok) toast("Storage options saved");
  else toast("Failed to save options");
  loadAll();
});

document.getElementById("batch-convert-btn").addEventListener("click", async () => {
  const target_format = document.getElementById("batch-fmt").value;
  const quality = Number(document.getElementById("opt-q").value || 85);
  toast("Converting images to " + target_format.toUpperCase() + "...");
  const res = await fetch("/api/media/convert", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ media_id: "all", target_format, quality }),
  });
  const data = await res.json();
  if (!res.ok || data.error) toast(data.error || "Conversion failed");
  else toast(`Converted ${data.converted} image(s), saved ${data.saved_human}`);
  loadAll();
});

document.getElementById("prune-btn").addEventListener("click", async () => {
  if (!confirm("Delete all harvested images in data/media/?")) return;
  const res = await fetch("/api/media/prune", { method: "POST" });
  const data = await res.json();
  toast(`Pruned ${data.removed_files || 0} images (freed ${data.freed_human || "0 B"})`);
  loadAll();
});

loadAll();
</script>
</body>
</html>
"""
