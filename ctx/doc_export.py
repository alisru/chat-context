"""Dependency-less PDF & DOCX document exporter for Chat Context canvases and raw text.

Export engines:
- PDF:
  1. `browser`: Headless Microsoft Edge / Google Chrome / Chromium `--print-to-pdf`
     (zero Python dependencies, crisp typography, clickable links).
  2. `pandoc`: Optional Pandoc CLI (if installed and explicitly requested or available).
  3. `builtin`: Pure-Python stdlib PDF 1.4 writer (Helvetica, word-wrap, multi-page,
     and clickable /URI link annotations) so PDF export never fails even offline/bare.
- DOCX:
  1. `pandoc`: Optional Pandoc CLI via `sync_setup_helper.resolve_tool("pandoc")`.
  2. `builtin`: Pure-Python stdlib OOXML (.docx) generator using `zipfile` + XML
     (headings, bold runs, bullets, dividers, and clickable external hyperlinks).
- HTML:
  Clean, print-ready standalone HTML with `@page` CSS.
"""

from __future__ import annotations

import html as _html
import os
import re
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as _xml_esc

from .db import ROOT

DEFAULT_DOCS_EXPORT_DIR = ROOT / "data" / "exports" / "docs"

_URL_RE = re.compile(r"(https?://[^\s<>)\]]+)")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")
_INLINE_TOKEN_RE = re.compile(
    r"(\[[^\]]+\]\(https?://[^)\s]+\)|https?://[^\s<>)\]]+|\*\*[^*]+\*\*|`[^`]+`)"
)
_XML_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _strip_xml_ctrl(s: str) -> str:
    return _XML_CTRL_RE.sub("", s or "")


def _is_safe_docx_url(url: str) -> bool:
    cleaned = _strip_xml_ctrl(url).strip().lower()
    return cleaned.startswith(("http://", "https://", "mailto:"))


def _safe_slug(name: str, fallback: str = "document") -> str:
    clean = re.sub(r"[^A-Za-z0-9._-]+", "_", (name or "").strip()).strip("._-")
    return clean[:80] or fallback


def _resolve_output_path(out_path: str, title: str, ext: str) -> Path:
    DEFAULT_DOCS_EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    if not (out_path or "").strip():
        return (DEFAULT_DOCS_EXPORT_DIR / f"{_safe_slug(title)}.{ext}").resolve()

    raw = Path(out_path.strip())
    if not raw.is_absolute():
        cand = (DEFAULT_DOCS_EXPORT_DIR / raw).resolve()
    else:
        cand = raw.resolve()

    # Ensure extension matches requested format
    if cand.suffix.lower() != f".{ext}":
        cand = cand.with_suffix(f".{ext}")

    # Security: confine writes to DEFAULT_DOCS_EXPORT_DIR or configured allowed_folders
    allowed_roots: list[Path] = [DEFAULT_DOCS_EXPORT_DIR.resolve(), (ROOT / "data" / "exports").resolve()]
    try:
        from .config import get_allowed_folders
        for f in get_allowed_folders():
            allowed_roots.append(Path(f).resolve())
    except Exception:
        pass

    if not any(cand == r or cand.is_relative_to(r) for r in allowed_roots):
        raise ValueError(
            f"Output path {cand} is outside allowed export folders. "
            f"Leave out_path blank to save under {DEFAULT_DOCS_EXPORT_DIR}."
        )
    cand.parent.mkdir(parents=True, exist_ok=True)
    return cand


def _detect_type(content: str, artifact_type: str = "") -> str:
    t = (artifact_type or "").strip().lower()
    if t in ("html", "markdown", "md", "text", "txt"):
        return "markdown" if t == "md" else ("text" if t == "txt" else t)
    head = (content or "").lstrip()[:200].lower()
    if head.startswith("<!doctype html") or head.startswith("<html"):
        return "html"
    return "markdown"


# ---------------------------------------------------------------------------
# Markdown -> Print-Ready HTML
# ---------------------------------------------------------------------------

def _inline_md_to_html(text: str) -> str:
    parts: list[str] = []
    pos = 0
    for m in _INLINE_TOKEN_RE.finditer(text):
        if m.start() > pos:
            parts.append(_html.escape(text[pos : m.start()]))
        tok = m.group(0)
        if tok.startswith("["):
            lm = _MD_LINK_RE.match(tok)
            if lm:
                lbl, url = lm.group(1), lm.group(2)
                parts.append(f'<a href="{_html.escape(url, quote=True)}">{_html.escape(lbl)}</a>')
            else:
                parts.append(_html.escape(tok))
        elif tok.startswith("http://") or tok.startswith("https://"):
            url = tok.rstrip(".,;:")
            trail = tok[len(url) :]
            parts.append(f'<a href="{_html.escape(url, quote=True)}">{_html.escape(url)}</a>{_html.escape(trail)}')
        elif tok.startswith("**") and tok.endswith("**"):
            parts.append(f"<strong>{_html.escape(tok[2:-2])}</strong>")
        elif tok.startswith("`") and tok.endswith("`"):
            parts.append(f"<code>{_html.escape(tok[1:-1])}</code>")
        else:
            parts.append(_html.escape(tok))
        pos = m.end()
    if pos < len(text):
        parts.append(_html.escape(text[pos:]))
    return "".join(parts)


def markdown_to_html_body(md_text: str) -> str:
    lines = (md_text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out: list[str] = []
    in_ul = False
    in_ol = False
    in_code = False
    code_buf: list[str] = []

    def close_lists() -> None:
        nonlocal in_ul, in_ol
        if in_ul:
            out.append("</ul>")
            in_ul = False
        if in_ol:
            out.append("</ol>")
            in_ol = False

    for raw_line in lines:
        line = raw_line.rstrip()
        stripped = line.strip()

        if stripped.startswith("```"):
            close_lists()
            if not in_code:
                in_code = True
                code_buf = []
            else:
                out.append("<pre><code>" + _html.escape("\n".join(code_buf)) + "</code></pre>")
                in_code = False
                code_buf = []
            continue

        if in_code:
            code_buf.append(raw_line)
            continue

        if not stripped:
            close_lists()
            continue

        if re.match(r"^([-*_])\1{2,}$", stripped):
            close_lists()
            out.append("<hr />")
            continue

        hm = re.match(r"^(#{1,4})\s+(.*)$", stripped)
        if hm:
            close_lists()
            lvl = len(hm.group(1))
            out.append(f"<h{lvl}>{_inline_md_to_html(hm.group(2).strip())}</h{lvl}>")
            continue

        bm = re.match(r"^[-*]\s+(.*)$", stripped)
        if bm:
            if in_ol:
                out.append("</ol>")
                in_ol = False
            if not in_ul:
                out.append("<ul>")
                in_ul = True
            out.append(f"<li>{_inline_md_to_html(bm.group(1).strip())}</li>")
            continue

        om = re.match(r"^\d+[.)]\s+(.*)$", stripped)
        if om:
            if in_ul:
                out.append("</ul>")
                in_ul = False
            if not in_ol:
                out.append("<ol>")
                in_ol = True
            out.append(f"<li>{_inline_md_to_html(om.group(1).strip())}</li>")
            continue

        close_lists()
        out.append(f"<p>{_inline_md_to_html(stripped)}</p>")

    if in_code and code_buf:
        out.append("<pre><code>" + _html.escape("\n".join(code_buf)) + "</code></pre>")
    close_lists()
    return "\n".join(out)


def render_styled_html(content: str, title: str = "Document", artifact_type: str = "") -> str:
    kind = _detect_type(content, artifact_type)
    if kind == "html":
        return content
    body = markdown_to_html_body(content)
    safe_title = _html.escape(title or "Document")
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<title>{safe_title}</title>
<style>
  @page {{
    size: A4;
    margin: 13mm 15mm;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
    font-size: 10pt;
    line-height: 1.42;
    color: #1a202c;
    margin: 0;
    padding: 0;
    max-width: 100%;
  }}
  h1 {{
    font-size: 18pt;
    font-weight: 700;
    color: #0f172a;
    margin: 0 0 4px 0;
    letter-spacing: 0.02em;
  }}
  h2 {{
    font-size: 11pt;
    font-weight: 700;
    color: #1e3a5f;
    text-transform: uppercase;
    letter-spacing: 0.06em;
    border-bottom: 1.25px solid #cbd5e1;
    padding-bottom: 3px;
    margin: 14px 0 6px 0;
    page-break-after: avoid;
    break-after: avoid;
  }}
  h3 {{
    font-size: 10.2pt;
    font-weight: 700;
    color: #0f172a;
    margin: 9px 0 2px 0;
    page-break-after: avoid;
    break-after: avoid;
  }}
  h4 {{
    font-size: 9.8pt;
    font-weight: 600;
    color: #334155;
    margin: 6px 0 2px 0;
  }}
  p {{
    margin: 0 0 5px 0;
  }}
  ul, ol {{
    margin: 2px 0 7px 0;
    padding-left: 18px;
  }}
  li {{
    margin-bottom: 3px;
  }}
  a {{
    color: #1d4ed8;
    text-decoration: none;
    word-break: break-word;
  }}
  hr {{
    border: none;
    border-top: 1px solid #cbd5e1;
    margin: 10px 0;
  }}
  code {{
    font-family: Consolas, "Courier New", monospace;
    font-size: 9pt;
    background: #f1f5f9;
    padding: 1px 4px;
    border-radius: 3px;
  }}
  pre {{
    background: #f8fafc;
    border: 1px solid #e2e8f0;
    padding: 8px 10px;
    border-radius: 4px;
    overflow-x: auto;
    font-size: 8.8pt;
  }}
  pre code {{
    background: none;
    padding: 0;
  }}
</style>
</head>
<body>
{body}
</body>
</html>
"""


# ---------------------------------------------------------------------------
# Headless Browser Discovery (Chrome / Edge / Chromium)
# ---------------------------------------------------------------------------

def find_headless_browser() -> str | None:
    """Locate Microsoft Edge, Google Chrome, Brave, or Chromium for --print-to-pdf."""
    env_bin = os.environ.get("CHAT_CONTEXT_PDF_BROWSER", "").strip()
    if env_bin and Path(env_bin).is_file():
        return env_bin

    candidates: list[str] = []
    if os.name == "nt":
        for root_env in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
            base = os.environ.get(root_env, "")
            if not base:
                continue
            candidates.extend([
                os.path.join(base, "Microsoft", "Edge", "Application", "msedge.exe"),
                os.path.join(base, "Google", "Chrome", "Application", "chrome.exe"),
                os.path.join(base, "BraveSoftware", "Brave-Browser", "Application", "brave.exe"),
                os.path.join(base, "Chromium", "Application", "chrome.exe"),
            ])
        for name in ("msedge.exe", "chrome.exe", "chromium.exe"):
            found = shutil.which(name)
            if found:
                candidates.append(found)
    else:
        for name in (
            "google-chrome",
            "google-chrome-stable",
            "chromium",
            "chromium-browser",
            "microsoft-edge",
            "microsoft-edge-stable",
            "brave-browser",
        ):
            found = shutil.which(name)
            if found:
                candidates.append(found)
        for mac_path in (
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
            "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
        ):
            candidates.append(mac_path)

    for c in candidates:
        if c and Path(c).is_file():
            return str(Path(c).resolve())
    return None


def _export_pdf_browser(html_str: str, out_file: Path, browser_bin: str) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="cc_pdf_") as tmpdir:
        tmp_html = Path(tmpdir) / "doc.html"
        tmp_pdf = Path(tmpdir) / "doc.pdf"
        tmp_html.write_text(html_str, encoding="utf-8")
        file_uri = tmp_html.as_uri()

        last_err = ""
        for headless_flag in ("--headless=new", "--headless"):
            cmd = [
                browser_bin,
                headless_flag,
                "--disable-gpu",
                "--no-sandbox",
                "--disable-extensions",
                "--no-first-run",
                "--no-pdf-header-footer",
                f"--print-to-pdf={tmp_pdf}",
                file_uri,
            ]
            try:
                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=35,
                    creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                )
                if tmp_pdf.is_file() and tmp_pdf.stat().st_size > 200:
                    data = tmp_pdf.read_bytes()
                    if data.startswith(b"%PDF"):
                        _atomic_write_bytes(out_file, data)
                        return {
                            "ok": True,
                            "engine": "browser",
                            "browser": Path(browser_bin).name,
                            "path": str(out_file),
                            "bytes": len(data),
                        }
                last_err = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()[:300]
            except Exception as exc:
                last_err = str(exc)[:300]

        return {"ok": False, "error": f"Browser print-to-pdf failed: {last_err}"}


# ---------------------------------------------------------------------------
# Pure-Python Zero-Dependency PDF 1.4 Fallback Writer
# ---------------------------------------------------------------------------

def _pdf_escape(s: str) -> str:
    # Keep basic Latin-1 printable characters for Type1 Helvetica
    safe = (
        s.replace("\u2014", "-")
        .replace("\u2013", "-")
        .replace("\u2018", "'")
        .replace("\u2019", "'")
        .replace("\u201c", '"')
        .replace("\u201d", '"')
        .replace("\u2022", "-")
    )
    safe = safe.encode("latin-1", errors="replace").decode("latin-1")
    return safe.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _wrap_text(text: str, max_chars: int) -> list[str]:
    words = text.split()
    if not words:
        return [""]
    lines: list[str] = []
    cur = words[0]
    for w in words[1:]:
        if len(cur) + 1 + len(w) <= max_chars:
            cur += " " + w
        else:
            lines.append(cur)
            cur = w
    lines.append(cur)
    return lines


def _export_pdf_builtin(md_text: str, out_file: Path) -> dict[str, Any]:
    """Generate a clean multi-page PDF 1.4 document with Helvetica fonts and clickable URIs."""
    page_w, page_h = 595.28, 841.89  # A4 in pt
    margin_x = 46.0
    margin_top = 48.0
    margin_bottom = 46.0

    # Parse markdown into layout blocks: (kind, text, urls)
    blocks: list[tuple[str, str, list[str]]] = []
    for raw in (md_text or "").replace("\r\n", "\n").split("\n"):
        s = raw.strip()
        if not s:
            blocks.append(("blank", "", []))
            continue
        if re.match(r"^([-*_])\1{2,}$", s):
            blocks.append(("hr", "", []))
            continue
        urls = [m.group(2) for m in _MD_LINK_RE.finditer(s)]
        plain = _MD_LINK_RE.sub(r"\1 (\2)", s)
        for m in _URL_RE.finditer(plain):
            u = m.group(1).rstrip(".,;:")
            if u not in urls:
                urls.append(u)
        plain = re.sub(r"\*\*([^*]+)\*\*", r"\1", plain)
        plain = re.sub(r"`([^`]+)`", r"\1", plain)

        hm = re.match(r"^(#{1,4})\s+(.*)$", plain)
        if hm:
            blocks.append((f"h{len(hm.group(1))}", hm.group(2).strip(), urls))
        elif re.match(r"^[-*]\s+(.*)$", plain):
            blocks.append(("li", "- " + re.sub(r"^[-*]\s+", "", plain), urls))
        else:
            blocks.append(("p", plain, urls))

    pages_ops: list[list[str]] = [[]]
    pages_annots: list[list[tuple[float, float, float, float, str]]] = [[]]
    y = page_h - margin_top

    def new_page() -> None:
        nonlocal y
        pages_ops.append([])
        pages_annots.append([])
        y = page_h - margin_top

    for kind, text, urls in blocks:
        if kind == "blank":
            y -= 5.0
            continue
        if kind == "hr":
            if y < margin_bottom + 14:
                new_page()
            y -= 4.0
            pages_ops[-1].append(f"0.78 0.82 0.88 RG 0.8 w {margin_x:.1f} {y:.1f} m {page_w - margin_x:.1f} {y:.1f} l S")
            y -= 8.0
            continue

        if kind == "h1":
            font, size, leading, max_c, color = "F2", 16.0, 21.0, 58, "0.06 0.09 0.16 rg"
            y -= 2.0
        elif kind == "h2":
            font, size, leading, max_c, color = "F2", 11.0, 15.0, 76, "0.12 0.23 0.37 rg"
            y -= 8.0
        elif kind == "h3":
            font, size, leading, max_c, color = "F2", 10.0, 14.0, 84, "0.06 0.09 0.16 rg"
            y -= 5.0
        elif kind == "li":
            font, size, leading, max_c, color = "F1", 9.5, 13.0, 88, "0.10 0.13 0.17 rg"
        else:
            font, size, leading, max_c, color = "F1", 9.5, 13.0, 92, "0.10 0.13 0.17 rg"

        indent = 10.0 if kind == "li" else 0.0
        wrapped = _wrap_text(text, max_c)
        for idx, line in enumerate(wrapped):
            if y - leading < margin_bottom:
                new_page()
            x = margin_x + (indent if idx == 0 else (indent + 7.0 if kind == "li" else 0.0))
            pages_ops[-1].append(
                f"BT {color} /{font} {size:.1f} Tf 1 0 0 1 {x:.1f} {y:.1f} Tm ({_pdf_escape(line)}) Tj ET"
            )
            for u in urls:
                if u in line:
                    pages_annots[-1].append((x, y - 2.0, page_w - margin_x, y + size, u))
            y -= leading

        if kind == "h2":
            pages_ops[-1].append(
                f"0.80 0.84 0.89 RG 0.6 w {margin_x:.1f} {y + 3.0:.1f} m {page_w - margin_x:.1f} {y + 3.0:.1f} l S"
            )
            y -= 4.0

    # Assemble PDF objects
    objs: list[bytes] = []

    def add_obj(body: bytes) -> int:
        objs.append(body)
        return len(objs)

    f1_id = add_obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    f2_id = add_obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>")

    pages_placeholder_id = add_obj(b"")  # filled after pages are created
    page_ids: list[int] = []

    for ops, annots in zip(pages_ops, pages_annots):
        stream = ("\n".join(ops)).encode("latin-1", errors="replace")
        content_id = add_obj(
            f"<< /Length {len(stream)} >>\nstream\n".encode("ascii") + stream + b"\nendstream"
        )
        annot_ids: list[int] = []
        for x1, y1, x2, y2, uri in annots:
            a_body = (
                f"<< /Type /Annot /Subtype /Link /Rect [{x1:.1f} {y1:.1f} {x2:.1f} {y2:.1f}] "
                f"/Border [0 0 0] /A << /Type /Action /S /URI /URI ({_pdf_escape(uri)}) >> >>"
            ).encode("latin-1", errors="replace")
            annot_ids.append(add_obj(a_body))

        annots_entry = (
            f" /Annots [{' '.join(f'{aid} 0 R' for aid in annot_ids)}]" if annot_ids else ""
        )
        page_body = (
            f"<< /Type /Page /Parent {pages_placeholder_id} 0 R "
            f"/MediaBox [0 0 {page_w:.2f} {page_h:.2f}] "
            f"/Resources << /Font << /F1 {f1_id} 0 R /F2 {f2_id} 0 R >> >> "
            f"/Contents {content_id} 0 R{annots_entry} >>"
        ).encode("ascii")
        page_ids.append(add_obj(page_body))

    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    objs[pages_placeholder_id - 1] = (
        f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>"
    ).encode("ascii")
    catalog_id = add_obj(f"<< /Type /Catalog /Pages {pages_placeholder_id} 0 R >>".encode("ascii"))

    buf = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: list[int] = [0]
    for idx, body in enumerate(objs, start=1):
        offsets.append(len(buf))
        buf.extend(f"{idx} 0 obj\n".encode("ascii"))
        buf.extend(body)
        buf.extend(b"\nendobj\n")

    xref_pos = len(buf)
    buf.extend(f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets[1:]:
        buf.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    buf.extend(
        f"trailer\n<< /Size {len(objs) + 1} /Root {catalog_id} 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode(
            "ascii"
        )
    )

    data = bytes(buf)
    _atomic_write_bytes(out_file, data)
    return {
        "ok": True,
        "engine": "builtin",
        "path": str(out_file),
        "bytes": len(data),
        "pages": len(page_ids),
    }


# ---------------------------------------------------------------------------
# DOCX Export (Optional Pandoc + Pure-Python Stdlib OOXML Fallback)
# ---------------------------------------------------------------------------

def _find_pandoc() -> str | None:
    try:
        from .sync_setup_helper import resolve_tool
        p = resolve_tool("pandoc")
        if p:
            return p
    except Exception:
        pass
    return shutil.which("pandoc")


def _export_docx_pandoc(content: str, artifact_type: str, out_file: Path, pandoc_bin: str) -> dict[str, Any]:
    in_fmt = "html" if _detect_type(content, artifact_type) == "html" else "markdown"
    with tempfile.TemporaryDirectory(prefix="cc_docx_") as tmpdir:
        tmp_docx = Path(tmpdir) / "doc.docx"
        cmd = [pandoc_bin, "-f", in_fmt, "-t", "docx", "-o", str(tmp_docx)]
        try:
            proc = subprocess.run(
                cmd,
                input=content.encode("utf-8"),
                capture_output=True,
                timeout=30,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
            if proc.returncode == 0 and tmp_docx.is_file() and tmp_docx.stat().st_size > 100:
                data = tmp_docx.read_bytes()
                _atomic_write_bytes(out_file, data)
                return {
                    "ok": True,
                    "engine": "pandoc",
                    "pandoc": pandoc_bin,
                    "path": str(out_file),
                    "bytes": len(data),
                }
            err = (proc.stderr or proc.stdout or b"").decode("utf-8", errors="replace").strip()[:300]
            return {"ok": False, "error": f"Pandoc failed: {err}"}
        except Exception as exc:
            return {"ok": False, "error": f"Pandoc error: {exc}"}


def _export_docx_builtin(md_text: str, title: str, out_file: Path) -> dict[str, Any]:
    """Build a valid OOXML .docx archive using only Python stdlib (zipfile + XML)."""
    rels: list[tuple[str, str]] = []
    rel_counter = 2  # rId1 is styles.xml

    def register_link(url: str) -> str:
        nonlocal rel_counter
        cleaned_url = _strip_xml_ctrl(url)
        rid = f"rId{rel_counter}"
        rel_counter += 1
        rels.append((rid, cleaned_url))
        return rid

    def inline_runs_xml(text: str, base_rpr: str = "") -> str:
        def _clean_esc(s: str) -> str:
            return _xml_esc(_strip_xml_ctrl(s))
        parts: list[str] = []
        pos = 0
        for m in _INLINE_TOKEN_RE.finditer(text):
            if m.start() > pos:
                chunk = _clean_esc(text[pos : m.start()])
                parts.append(f'<w:r>{base_rpr}<w:t xml:space="preserve">{chunk}</w:t></w:r>')
            tok = m.group(0)
            if tok.startswith("["):
                lm = _MD_LINK_RE.match(tok)
                if lm:
                    lbl, url = lm.group(1), _strip_xml_ctrl(lm.group(2))
                    if _is_safe_docx_url(url):
                        rid = register_link(url)
                        parts.append(
                            f'<w:hyperlink r:id="{rid}" w:history="1">'
                            f'<w:r><w:rPr><w:color w:val="1D4ED8"/><w:u w:val="single"/></w:rPr>'
                            f'<w:t xml:space="preserve">{_clean_esc(lbl)}</w:t></w:r></w:hyperlink>'
                        )
                    else:
                        parts.append(f'<w:r>{base_rpr}<w:t xml:space="preserve">{_clean_esc(lbl)}</w:t></w:r>')
                else:
                    parts.append(f'<w:r>{base_rpr}<w:t xml:space="preserve">{_clean_esc(tok)}</w:t></w:r>')
            elif tok.startswith("http://") or tok.startswith("https://"):
                url = _strip_xml_ctrl(tok.rstrip(".,;:"))
                trail = tok[len(tok.rstrip(".,;:")) :]
                if _is_safe_docx_url(url):
                    rid = register_link(url)
                    parts.append(
                        f'<w:hyperlink r:id="{rid}" w:history="1">'
                        f'<w:r><w:rPr><w:color w:val="1D4ED8"/><w:u w:val="single"/></w:rPr>'
                        f'<w:t xml:space="preserve">{_clean_esc(url)}</w:t></w:r></w:hyperlink>'
                    )
                else:
                    parts.append(f'<w:r>{base_rpr}<w:t xml:space="preserve">{_clean_esc(url)}</w:t></w:r>')
                if trail:
                    parts.append(f'<w:r>{base_rpr}<w:t xml:space="preserve">{_clean_esc(trail)}</w:t></w:r>')
            elif tok.startswith("**") and tok.endswith("**"):
                parts.append(
                    f'<w:r><w:rPr><w:b/></w:rPr><w:t xml:space="preserve">{_clean_esc(tok[2:-2])}</w:t></w:r>'
                )
            elif tok.startswith("`") and tok.endswith("`"):
                parts.append(
                    f'<w:r><w:rPr><w:rFonts w:ascii="Consolas" w:hAnsi="Consolas"/></w:rPr>'
                    f'<w:t xml:space="preserve">{_clean_esc(tok[1:-1])}</w:t></w:r>'
                )
            pos = m.end()
        if pos < len(text):
            chunk = _clean_esc(text[pos:])
            parts.append(f'<w:r>{base_rpr}<w:t xml:space="preserve">{chunk}</w:t></w:r>')
        return "".join(parts)

    body_xml: list[str] = []
    for raw in (md_text or "").replace("\r\n", "\n").split("\n"):
        s = raw.strip()
        if not s:
            continue
        if re.match(r"^([-*_])\1{2,}$", s):
            body_xml.append(
                '<w:p><w:pPr><w:pBdr><w:bottom w:val="single" w:sz="6" w:space="1" w:color="CBD5E1"/></w:pBdr>'
                '<w:spacing w:before="80" w:after="100"/></w:pPr></w:p>'
            )
            continue
        hm = re.match(r"^(#{1,4})\s+(.*)$", s)
        if hm:
            lvl = len(hm.group(1))
            txt = hm.group(2).strip()
            if lvl == 1:
                body_xml.append(
                    f'<w:p><w:pPr><w:pStyle w:val="Heading1"/><w:spacing w:before="0" w:after="60"/></w:pPr>'
                    f'{inline_runs_xml(txt, "<w:rPr><w:b/><w:sz w:val=\"34\"/><w:color w:val=\"0F172A\"/></w:rPr>")}</w:p>'
                )
            elif lvl == 2:
                body_xml.append(
                    '<w:p><w:pPr><w:pStyle w:val="Heading2"/>'
                    '<w:pBdr><w:bottom w:val="single" w:sz="6" w:space="2" w:color="CBD5E1"/></w:pBdr>'
                    '<w:spacing w:before="200" w:after="80"/></w:pPr>'
                    f'{inline_runs_xml(txt.upper(), "<w:rPr><w:b/><w:sz w:val=\"22\"/><w:color w:val=\"1E3A5F\"/></w:rPr>")}</w:p>'
                )
            else:
                body_xml.append(
                    f'<w:p><w:pPr><w:pStyle w:val="Heading3"/><w:spacing w:before="140" w:after="40"/></w:pPr>'
                    f'{inline_runs_xml(txt, "<w:rPr><w:b/><w:sz w:val=\"21\"/><w:color w:val=\"0F172A\"/></w:rPr>")}</w:p>'
                )
            continue

        bm = re.match(r"^[-*]\s+(.*)$", s)
        if bm:
            body_xml.append(
                '<w:p><w:pPr><w:ind w:left="360" w:hanging="180"/><w:spacing w:before="20" w:after="50"/></w:pPr>'
                f'<w:r><w:t xml:space="preserve">- </w:t></w:r>{inline_runs_xml(bm.group(1).strip())}</w:p>'
            )
            continue

        body_xml.append(
            f'<w:p><w:pPr><w:spacing w:before="20" w:after="70"/></w:pPr>{inline_runs_xml(s)}</w:p>'
        )

    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        "<w:body>"
        + "".join(body_xml)
        + '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/>'
        '<w:pgMar w:top="850" w:right="900" w:bottom="850" w:left="900"/></w:sectPr>'
        "</w:body></w:document>"
    )

    styles_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:docDefaults><w:rPrDefault><w:rPr>'
        '<w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:cs="Calibri"/>'
        '<w:sz w:val="20"/><w:color w:val="1A202C"/>'
        "</w:rPr></w:rPrDefault></w:docDefaults>"
        '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style>'
        '<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/></w:style>'
        '<w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/></w:style>'
        '<w:style w:type="paragraph" w:styleId="Heading3"><w:name w:val="heading 3"/></w:style>'
        "</w:styles>"
    )

    doc_rels_items = [
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
    ]
    for rid, url in rels:
        safe_url = _strip_xml_ctrl(url)
        if not _is_safe_docx_url(safe_url):
            continue
        doc_rels_items.append(
            f'<Relationship Id="{rid}" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" '
            f'Target="{_xml_esc(safe_url)}" TargetMode="External"/>'
        )
    doc_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        + "".join(doc_rels_items)
        + "</Relationships>"
    )

    root_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
        "</Relationships>"
    )

    content_types_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
        "</Types>"
    )

    with tempfile.TemporaryDirectory(prefix="cc_docx_builtin_") as tmpdir:
        tmp_docx = Path(tmpdir) / "doc.docx"
        with zipfile.ZipFile(tmp_docx, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("[Content_Types].xml", content_types_xml)
            zf.writestr("_rels/.rels", root_rels_xml)
            zf.writestr("word/document.xml", document_xml)
            zf.writestr("word/styles.xml", styles_xml)
            zf.writestr("word/_rels/document.xml.rels", doc_rels_xml)
        data = tmp_docx.read_bytes()
        _atomic_write_bytes(out_file, data)
        return {
            "ok": True,
            "engine": "builtin",
            "path": str(out_file),
            "bytes": len(data),
            "hyperlinks": len(rels),
        }


def _atomic_write_bytes(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".cc_exp_", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp_name, target)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


# ---------------------------------------------------------------------------
# Public Entry Point
# ---------------------------------------------------------------------------

def export_document(
    *,
    con=None,
    canvas_id: str = "",
    content: str = "",
    title: str = "",
    artifact_type: str = "",
    fmt: str = "pdf",
    out_path: str = "",
    engine: str = "auto",
) -> dict[str, Any]:
    """Export a saved canvas or raw Markdown/HTML content to PDF, DOCX, or HTML."""
    fmt_clean = (fmt or "pdf").strip().lower().lstrip(".")
    if fmt_clean not in ("pdf", "docx", "html"):
        return {"ok": False, "error": f"Unsupported format {fmt!r}. Use 'pdf', 'docx', or 'html'."}

    eng = (engine or "auto").strip().lower()
    if eng not in ("auto", "browser", "pandoc", "builtin"):
        return {"ok": False, "error": f"Unsupported engine {engine!r}. Use 'auto', 'browser', 'pandoc', or 'builtin'."}

    src_text = content or ""
    src_title = (title or "").strip()
    src_type = (artifact_type or "").strip()

    if canvas_id and not src_text:
        if con is None:
            return {"ok": False, "error": "Database connection required when loading by canvas_id."}
        try:
            row = con.execute(
                "SELECT id, title, content, type, file_path FROM canvases WHERE id = ?",
                (canvas_id.strip(),),
            ).fetchone()
            row_file_path = row["file_path"] if row else None
        except Exception:
            row = con.execute(
                "SELECT id, title, content, type FROM canvases WHERE id = ?",
                (canvas_id.strip(),),
            ).fetchone()
            row_file_path = None
        if not row:
            return {"ok": False, "error": f"Canvas not found: {canvas_id}"}
        from .db import resolve_canvas_content
        from .storage_codec import decompress_text
        src_title = src_title or str(row["title"] or row["id"])
        raw_content = resolve_canvas_content(row_file_path, row["content"])
        src_text = decompress_text(raw_content) if isinstance(raw_content, (bytes, bytearray, memoryview)) else str(raw_content or "")
        src_type = src_type or str(row["type"] or "")

    if not src_text.strip():
        return {"ok": False, "error": "Nothing to export: provide canvas_id or non-empty content."}

    src_title = src_title or "document"
    try:
        dest = _resolve_output_path(out_path, src_title, fmt_clean)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}

    if fmt_clean == "html":
        html_str = render_styled_html(src_text, title=src_title, artifact_type=src_type)
        data = html_str.encode("utf-8")
        _atomic_write_bytes(dest, data)
        return {
            "ok": True,
            "format": "html",
            "engine": "builtin",
            "title": src_title,
            "canvas_id": canvas_id or "",
            "path": str(dest),
            "bytes": len(data),
        }

    if fmt_clean == "pdf":
        html_str = render_styled_html(src_text, title=src_title, artifact_type=src_type)
        browser_bin = find_headless_browser()
        if eng in ("auto", "browser") and browser_bin:
            res = _export_pdf_browser(html_str, dest, browser_bin)
            if res.get("ok"):
                res.update({"format": "pdf", "title": src_title, "canvas_id": canvas_id or ""})
                return res
            if eng == "browser":
                return res
        elif eng == "browser":
            return {"ok": False, "error": "No Chrome/Edge/Chromium binary found for headless print-to-pdf."}

        res = _export_pdf_builtin(src_text, dest)
        res.update({"format": "pdf", "title": src_title, "canvas_id": canvas_id or ""})
        return res

    # fmt_clean == "docx"
    pandoc_bin = _find_pandoc()
    if eng in ("auto", "pandoc") and pandoc_bin:
        res = _export_docx_pandoc(src_text, src_type, dest, pandoc_bin)
        if res.get("ok"):
            res.update({"format": "docx", "title": src_title, "canvas_id": canvas_id or ""})
            return res
        if eng == "pandoc":
            return res
    elif eng == "pandoc":
        return {"ok": False, "error": "Pandoc is not installed. Install pandoc or use engine='auto'/'builtin'."}

    res = _export_docx_builtin(src_text, src_title, dest)
    res.update({"format": "docx", "title": src_title, "canvas_id": canvas_id or ""})
    return res
